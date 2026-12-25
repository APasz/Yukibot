import asyncio
import time
import unittest
import zipfile
import xml.etree.ElementTree as ET
from collections.abc import Iterator, Sequence
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from types import SimpleNamespace
from typing import Any, Never, cast
from unittest.mock import AsyncMock, MagicMock, call, patch

import config
from _discord import Fileish, OutboundRelayFormatter, RelayMessageReferenceKind, RelayOutboundFormatOptions
from _mod_ops import ModArchiveEntry, _write_mod_archive, download_entries
from _security import Power_Level
from _utils import Utilities
from apps._config import (
    App_Config,
    AppVersion,
    Mod_Config,
    ModDownloadBlockReason,
    ModPageLink,
    ModPlacement,
    ModType,
)
from apps._console import ConsoleResponseSource, execute_console_action
from apps._mod import Mod_Manager
from apps._tailer import Tailer
from apps._telnet import TelnetClient
from apps._updater import AppUpdateState, AppUpdateStatus
from apps.sevendays import (
    Activities as SevenDaysActivities,
)
from apps.sevendays import (
    Matchers,
    Mod_7D2D,
    Players,
    Provider_Time,
    Receiver,
    SEVENDAYS_PLAYER_SNAPSHOT_MAX_AGE_SECONDS,
    SevenDays,
    SevenDaysAdminAddRequest,
    _candidate_sevendays_logs,
    _discover_sevendays_runtime_log,
    _ensure_managed_serverconfig,
    _preferred_sevendays_runtime_log,
    _read_serverconfig_value,
    _sevendays_telnet_port,
    detect_sevendays_version,
    extract_sevendays_save_archive,
    inspect_sevendays_save_archive,
    parse_admin_add_value,
    parse_gamestat_value,
)
from apps._sandbox_models import SevenDaysSandboxOption, SevenDaysSandboxOptionsSnapshot
from apps._save_models import TerrainImport
from apps.sevendays.horde import VagrantStormSnapshot, vagrant_storms_disable_vanilla
from apps.sevendays.platform_config import SevenDaysPlatformConfig
from checks.rar_helpers import stored_rar


class _RecordingActivityManager:
    def __init__(self) -> None:
        self.registered: list[object] = []
        self.deregistered: list[object] = []

    def register(self, provider: object) -> None:
        self.registered.append(provider)

    def deregister(self, provider: object) -> None:
        self.deregistered.append(provider)


class _SevenDaysActivityAppStub:
    def __init__(self, activity_manager: _RecordingActivityManager) -> None:
        self.activity_manager = activity_manager
        self.name = "sevendays_alpha"
        self._tail_matchers: set[object] = set()
        self._console_response_matchers: set[object] = set()
        self._console_response_resetters: set[object] = set()
        self.providers: list[object] = []

    def set_activity_providers(self, providers: Sequence[object]) -> None:
        self.providers = list(providers)

    def register_enabled_activity_providers(self) -> None:
        for provider in self.providers:
            self.activity_manager.register(provider)

    def deregister_activity_providers(self) -> None:
        for provider in self.providers:
            self.activity_manager.deregister(provider)


class SevenDaysModUploadTests(unittest.IsolatedAsyncioTestCase):
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.mods_dir: Path
        self.manager: Mod_Manager
        self.archive_path: Path

    def setUp(self) -> None:
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name)
        apps_dir = root / "apps"
        app_dir = apps_dir / "sevendays"
        self.mods_dir = app_dir / "Mods"
        self.mods_dir.mkdir(parents=True)
        app_cfg = App_Config(
            name="sevendays_alpha",
            instance_key="alpha",
            friendly_name="7D2D",
            directory=app_dir,
            apps_dir=apps_dir,
            mods_dir=self.mods_dir,
            join_host="127.0.0.1",
            scope="sevendays",
        )
        Mod_Manager._instances.clear()
        self.addCleanup(Mod_Manager._instances.clear)
        self.manager = Mod_Manager(app_cfg, mod_cls=Mod_7D2D, db_path=root / "mods.jsonl")
        self.archive_path = root / "Honk To Open 12374 1.0.zip"
        with zipfile.ZipFile(self.archive_path, "w") as archive:
            archive.writestr(
                "HonkToOpen\\ModInfo.xml",
                '<xml><Name value="HonkToOpen" /><DisplayName value="Honk To Open" />'
                '<Version value="1.0" /></xml>',
            )
            archive.writestr("HonkToOpen\\HonkToOpen.dll", b"dll-data")
            archive.writestr("HonkToOpen\\Config/settings.xml", "<settings />")

    async def test_upload_extracts_windows_paths_and_survives_reload(self) -> None:
        mod = await self.manager.add(self.archive_path)

        self.assertEqual(mod.name, self.archive_path.stem)
        self.assertEqual(mod.storage_path, self.mods_dir / self.archive_path.stem)
        self.assertTrue(mod.exists())
        self.assertEqual(mod.friendly, "Honk To Open")
        self.assertEqual(mod.version, "1.0")
        self.assertEqual((mod.storage_path / "HonkToOpen.dll").read_bytes(), b"dll-data")
        self.assertTrue((mod.storage_path / "Config/settings.xml").is_file())

        await self.manager.reload_mods()

        reloaded = self.manager.get(mod.name)
        self.assertEqual(reloaded.storage_path, mod.storage_path)
        self.assertEqual(reloaded.version, "1.0")
        self.assertTrue(reloaded.exists())

    async def test_client_upload_extracts_windows_paths_and_marks_modinfo(self) -> None:
        mod = await self.manager.add(self.archive_path, placement=ModPlacement.CLIENT_ONLY)

        self.assertTrue(mod.storage_path.is_dir())
        self.assertTrue((mod.storage_path / "ModInfo.xml.client").is_file())
        self.assertFalse((mod.storage_path / "ModInfo.xml").exists())
        self.assertTrue((mod.storage_path / "HonkToOpen.dll").is_file())
        self.assertIs(mod.cfg.placement, ModPlacement.CLIENT_ONLY)

        await self.manager.reload_mods()

        self.assertIs(self.manager.get(mod.name).cfg.placement, ModPlacement.CLIENT_ONLY)

    async def test_rar_upload_installs_for_server_and_client_and_survives_reload(self) -> None:
        source = self.archive_path.with_suffix(".rar")
        with zipfile.ZipFile(self.archive_path) as archive:
            source.write_bytes(stored_rar(tuple((member.filename, archive.read(member)) for member in archive.infolist())).getvalue())
        for placement in (ModPlacement.SERVER_ENABLED, ModPlacement.CLIENT_ONLY):
            with self.subTest(placement=placement):
                mod = await self.manager.add(source, placement=placement)
                self.assertEqual(mod.friendly, "Honk To Open")
                self.assertEqual(mod.version, "1.0")
                self.assertEqual((mod.storage_path / "HonkToOpen.dll").read_bytes(), b"dll-data")
                await self.manager.reload_mods()
                reloaded = self.manager.get(mod.name)
                self.assertIs(reloaded.cfg.placement, placement)
                self.assertTrue(reloaded.exists())
                await self.manager.remove(mod.name)

    async def test_upload_rejects_existing_extraction_directory(self) -> None:
        existing = self.mods_dir / self.archive_path.stem
        existing.mkdir()
        mod_info = existing / "ModInfo.xml"
        mod_info.write_text("<original />", encoding="utf-8")

        with self.assertRaisesRegex(FileExistsError, "physical representation"):
            await self.manager.add(self.archive_path)

        self.assertEqual(mod_info.read_text(), "<original />")
        self.assertFalse((existing / "HonkToOpen.dll").exists())

    async def test_upload_rejects_reserved_placement_marker_in_archive_stem(self) -> None:
        source = self.archive_path.rename(self.archive_path.with_name("HonkToOpen.disabled.zip"))

        with self.assertRaisesRegex(ValueError, "reserved placement marker"):
            await self.manager.add(source)

    async def test_invalid_uploads_leave_no_installation_and_allow_retry(self) -> None:
        original_archive = self.archive_path.read_bytes()
        invalid_archives: tuple[dict[str, bytes], ...] = (
            {},
            {"HonkToOpen/HonkToOpen.dll": b"dll-data"},
            {"HonkToOpen/ModInfo.xml": b"<xml>"},
            {"HonkToOpen/ModInfo.xml": b"\xff"},
            {"HonkToOpen/ModInfo.xml/": b""},
            {
                "HonkToOpen/ModInfo.xml": b"<xml />",
                "HonkToOpen/ModInfo.xml.client": b"<xml />",
            },
            {"..\\outside.txt": b"unsafe"},
        )
        for entries in invalid_archives:
            with self.subTest(entries=tuple(entries)):
                with zipfile.ZipFile(self.archive_path, "w") as archive:
                    for name, contents in entries.items():
                        archive.writestr(name, contents)

                with self.assertRaises(ValueError):
                    await self.manager.add(self.archive_path)

                self.assertFalse((self.mods_dir / self.archive_path.stem).exists())
                self.assertEqual(tuple(self.mods_dir.iterdir()), ())
                self.assertEqual(self.manager.index, {})
                self.assertEqual(self.manager.db_path.read_text(), "")

        self.archive_path.write_bytes(original_archive)
        mod = await self.manager.add(self.archive_path)
        self.assertTrue(mod.exists())


def _save_app(directory: Path, *, running: bool = False) -> SevenDays:
    app = object.__new__(SevenDays)
    app._profile_storage_lock = Lock()
    app.directory = directory
    app.check_running = lambda: running
    return app


class SevenDaysGameStatParsingTests(unittest.TestCase):
    def test_builtin_mods_are_not_downloadable(self) -> None:
        mod = Mod_7D2D(Mod_Config(name="0_TFP_Harmony", directory=Path(".")))

        self.assertFalse(mod.downloadable)
        self.assertEqual(mod.cfg.mod_type, ModType.BUILTIN)
        self.assertEqual(mod.cfg.download_block_reason, ModDownloadBlockReason.BUILTIN)

    def test_manager_detects_disabled_mod_by_modinfo_suffix(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            apps_dir = root / "apps"
            app_dir = apps_dir / "sevendays"
            mods_dir = app_dir / "Mods"
            mod_dir = mods_dir / "ExampleMod"
            mod_dir.mkdir(parents=True)
            (mod_dir / "ModInfo.xml.disabled").write_text("<mod />", encoding="utf-8")
            app_cfg = App_Config(
                name="sevendays_alpha",
                instance_key="alpha",
                friendly_name="7D2D",
                directory=app_dir,
                apps_dir=apps_dir,
                mods_dir=mods_dir,
                join_host="127.0.0.1",
                scope="sevendays",
            )
            Mod_Manager._instances.clear()
            manager = Mod_Manager(app_cfg, mod_cls=Mod_7D2D, db_path=root / "mods.jsonl")

            try:
                asyncio.run(manager.reload_mods())
            finally:
                Mod_Manager._instances.clear()

            mod = manager.get("ExampleMod")
            entries = download_entries(
                manager,
                (mod.name,),
                default_enabled_only=False,
            )

            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0].source_path, mod_dir)

        self.assertFalse(mod.cfg.enabled)
        self.assertEqual(mod.path, mod_dir)

    def test_disable_renames_modinfo_xml_instead_of_the_mod_folder(self) -> None:
        with TemporaryDirectory() as tmp:
            mods_dir = Path(tmp) / "Mods"
            mod_dir = mods_dir / "ExampleMod"
            mod_dir.mkdir(parents=True)
            mod_info = mod_dir / "ModInfo.xml"
            mod_info.write_text("<mod />", encoding="utf-8")
            mod = Mod_7D2D(Mod_Config(name="ExampleMod", directory=mods_dir))

            asyncio.run(mod.disable())

            self.assertTrue(mod_dir.exists())
            self.assertFalse(mod_info.exists())
            self.assertTrue((mod_dir / "ModInfo.xml.disabled").exists())
            self.assertFalse(mod.cfg.enabled)

    def test_client_classification_renames_modinfo_xml_instead_of_the_mod_folder(self) -> None:
        with TemporaryDirectory() as tmp:
            mods_dir = Path(tmp) / "Mods"
            mod_dir = mods_dir / "ExampleMod"
            mod_dir.mkdir(parents=True)
            mod_info = mod_dir / "ModInfo.xml"
            mod_info.write_text("<mod />", encoding="utf-8")
            mod = Mod_7D2D(
                Mod_Config(
                    name="ExampleMod",
                    directory=mods_dir,
                    mod_type=ModType.CLIENT,
                )
            )

            mod.sync_metadata()

            self.assertTrue(mod_dir.exists())
            self.assertFalse(mod_info.exists())
            self.assertTrue((mod_dir / "ModInfo.xml.client").exists())
            self.assertFalse((mods_dir / "ExampleMod.client").exists())
            self.assertIs(mod.cfg.placement, ModPlacement.CLIENT_ONLY)
            self.assertEqual(mod.storage_path, mod_dir)

    def test_client_pack_download_strips_modinfo_client_marker(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            mods_dir = root / "Mods"
            mod_dir = mods_dir / "ExampleMod"
            mod_dir.mkdir(parents=True)
            (mod_dir / "ModInfo.xml.client").write_text("<mod />", encoding="utf-8")
            (mod_dir / "Config" / "settings.xml").parent.mkdir()
            (mod_dir / "Config" / "settings.xml").write_text("<settings />", encoding="utf-8")
            mod = Mod_7D2D(
                Mod_Config(
                    name="ExampleMod",
                    directory=mods_dir,
                    placement=ModPlacement.CLIENT_ONLY,
                    mod_type=ModType.CLIENT,
                )
            )
            entries = (ModArchiveEntry.from_mod(mod),)

            archive_path = root / "client-pack.zip"
            _write_mod_archive(entries, archive_path)

            with zipfile.ZipFile(archive_path) as archive:
                names = set(archive.namelist())

            self.assertIn("ExampleMod/ModInfo.xml", names)
            self.assertIn("ExampleMod/Config/settings.xml", names)
            self.assertNotIn("ExampleMod/ModInfo.xml.client", names)

    def test_disabled_mod_download_strips_modinfo_disabled_marker(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            mods_dir = root / "Mods"
            mod_dir = mods_dir / "ExampleMod"
            mod_dir.mkdir(parents=True)
            (mod_dir / "ModInfo.xml.disabled").write_text("<mod />", encoding="utf-8")
            (mod_dir / "Config" / "settings.xml").parent.mkdir()
            (mod_dir / "Config" / "settings.xml").write_text("<settings />", encoding="utf-8")
            mod = Mod_7D2D(
                Mod_Config(
                    name="ExampleMod",
                    directory=mods_dir,
                    placement=ModPlacement.SERVER_DISABLED,
                )
            )
            entries = (ModArchiveEntry.from_mod(mod),)

            archive_path = root / "disabled-mod.zip"
            _write_mod_archive(entries, archive_path)

            with zipfile.ZipFile(archive_path) as archive:
                names = set(archive.namelist())

            self.assertIn("ExampleMod/ModInfo.xml", names)
            self.assertIn("ExampleMod/Config/settings.xml", names)
            self.assertNotIn("ExampleMod/ModInfo.xml.disabled", names)

    def test_detect_version_reads_modinfo_xml(self) -> None:
        with TemporaryDirectory() as tmp:
            mods_dir = Path(tmp) / "Mods"
            mod_dir = mods_dir / "ExampleMod"
            mod_dir.mkdir(parents=True)
            (mod_dir / "ModInfo.xml").write_text(
                """<?xml version="1.0" encoding="UTF-8" ?>
<xml>
    <Version value="1.2.3.4" />
</xml>""",
                encoding="utf-8",
            )
            mod = Mod_7D2D(Mod_Config(name="ExampleMod", directory=mods_dir))

            self.assertEqual(mod.detect_version(), "1.2.3.4")

    def test_detect_friendly_reads_display_name_from_modinfo_xml(self) -> None:
        with TemporaryDirectory() as tmp:
            mods_dir = Path(tmp) / "Mods"
            mod_dir = mods_dir / "ExampleMod"
            mod_dir.mkdir(parents=True)
            (mod_dir / "ModInfo.xml").write_text(
                """<?xml version="1.0" encoding="UTF-8" ?>
<xml>
    <DisplayName value="Better Loot" />
</xml>""",
                encoding="utf-8",
            )
            mod = Mod_7D2D(Mod_Config(name="ExampleMod", directory=mods_dir))

            mod.sync_metadata()

            self.assertEqual(mod.friendly, "Better Loot")

    def test_detect_description_reads_description_from_modinfo_xml(self) -> None:
        with TemporaryDirectory() as tmp:
            mods_dir = Path(tmp) / "Mods"
            mod_dir = mods_dir / "ExampleMod"
            mod_dir.mkdir(parents=True)
            (mod_dir / "ModInfo.xml").write_text(
                """<?xml version="1.0" encoding="UTF-8" ?>
<xml>
    <Description value="Adds better loot to world containers." />
</xml>""",
                encoding="utf-8",
            )
            mod = Mod_7D2D(Mod_Config(name="ExampleMod", directory=mods_dir))

            self.assertEqual(mod.description, "Adds better loot to world containers.")

    def test_sync_metadata_adds_supported_modinfo_website_as_mod_page(self) -> None:
        cases = (
            ("https://www.nexusmods.com/7daystodie/mods/123", "NexusMods"),
            (
                "https://7daystodiemods.com/mods/craftfromcontainerplus",
                "7D2Dmods",
            ),
        )
        for website, expected_name in cases:
            with self.subTest(website=website), TemporaryDirectory() as tmp:
                mods_dir = Path(tmp) / "Mods"
                mod_dir = mods_dir / "ExampleMod"
                mod_dir.mkdir(parents=True)
                (mod_dir / "ModInfo.xml").write_text(
                    f'<xml><Website value="{website}" /></xml>',
                    encoding="utf-8",
                )
                mod = Mod_7D2D(Mod_Config(name="ExampleMod", directory=mods_dir))

                mod.sync_metadata()

                self.assertEqual(
                    mod.cfg.mod_pages,
                    (ModPageLink(name=expected_name, url=website),),
                )

    def test_sync_metadata_reads_website_from_disabled_modinfo(self) -> None:
        with TemporaryDirectory() as tmp:
            mods_dir = Path(tmp) / "Mods"
            mod_dir = mods_dir / "ExampleMod"
            mod_dir.mkdir(parents=True)
            website = "https://7daystodie.nexusmods.com/mods/456"
            (mod_dir / "ModInfo.xml.disabled").write_text(
                f'<xml><Website value="{website}" /></xml>',
                encoding="utf-8",
            )
            mod = Mod_7D2D(Mod_Config(name="ExampleMod", directory=mods_dir))

            mod.sync_metadata()

            self.assertFalse(mod.cfg.enabled)
            self.assertEqual(
                mod.cfg.mod_pages,
                (ModPageLink(name="NexusMods", url=website),),
            )

    def test_sync_metadata_preserves_existing_page_for_detected_provider(self) -> None:
        with TemporaryDirectory() as tmp:
            mods_dir = Path(tmp) / "Mods"
            mod_dir = mods_dir / "ExampleMod"
            mod_dir.mkdir(parents=True)
            (mod_dir / "ModInfo.xml").write_text(
                '<xml><Website value="https://www.nexusmods.com/7daystodie/mods/123" /></xml>',
                encoding="utf-8",
            )
            existing_page = ModPageLink(
                name="NexusMods",
                url="https://www.nexusmods.com/7daystodie/mods/456",
            )
            mod = Mod_7D2D(
                Mod_Config(name="ExampleMod", directory=mods_dir, mod_pages=(existing_page,))
            )

            mod.sync_metadata()

            self.assertEqual(mod.cfg.mod_pages, (existing_page,))

    def test_sync_metadata_ignores_non_project_modinfo_websites(self) -> None:
        websites = (
            "https://www.nexusmods.com/skyrimspecialedition/mods/123",
            "https://www.nexusmods.com/7daystodie/users/123",
            "https://7daystodiemods.com/",
            "https://7daystodiemods.com/about",
            "https://example.com/example-mod",
            "http://www.nexusmods.com/7daystodie/mods/123",
        )
        for website in websites:
            with self.subTest(website=website), TemporaryDirectory() as tmp:
                mods_dir = Path(tmp) / "Mods"
                mod_dir = mods_dir / "ExampleMod"
                mod_dir.mkdir(parents=True)
                (mod_dir / "ModInfo.xml").write_text(
                    f'<xml><Website value="{website}" /></xml>',
                    encoding="utf-8",
                )
                mod = Mod_7D2D(Mod_Config(name="ExampleMod", directory=mods_dir))

                mod.sync_metadata()

                self.assertEqual(mod.cfg.mod_pages, ())

    def test_detect_sevendays_version_from_log(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_path = root / "server_stdout.log"
            log_path.write_text(
                "2025-06-14T09:47:42 0.030 INF Version: V 1.4 (b8) Compatibility Version: V 1.4, Build: LinuxServer 64 Bit\n",
                encoding="utf-8",
            )

            version = detect_sevendays_version(directory=root, server_log=log_path)

        self.assertEqual(version, AppVersion(main="1.4", build=8))

    def test_detect_sevendays_version_accepts_spaced_build_suffix(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_path = root / "server_stdout.log"
            log_path.write_text(
                "2026-06-26T10:01:00 0.030 INF Version: V 3.0 B259 Compatibility Version: V 3.0\n",
                encoding="utf-8",
            )

            version = detect_sevendays_version(directory=root, server_log=log_path)

        self.assertEqual(version, AppVersion(main="3.0", build=259))

    def test_detect_sevendays_version_accepts_meaton_34_build(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            log_path = root / "server_stdout.log"
            log_path.write_text(
                "2026-12-02T17:22:00 0.030 INF Version: V 3.4.0 (b10) "
                "Compatibility Version: V 3.4.0, Build: LinuxServer 64 Bit\n"
            )
            self.assertEqual(
                detect_sevendays_version(directory=root, server_log=log_path),
                AppVersion(main="3.4.0", build=10),
            )

    def test_version_detection_stops_reading_once_the_version_is_found(self) -> None:
        def lines() -> Iterator[str]:
            yield "2026-06-26T10:01:00 0.030 INF Version: V 2.6 (b14) Compatibility Version: V 2.6\n"
            self.fail("Version detection must not consume the remaining log after finding its version.")

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            log_path = root / "server_stdout.log"
            log_path.touch()
            with patch.object(Path, "open", return_value=nullcontext(lines())):
                version = detect_sevendays_version(directory=root, server_log=log_path)
        self.assertEqual(version, AppVersion(main="2.6", build=14))

    def test_candidate_sevendays_logs_include_timestamped_output_logs(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_dir = root / "7DaysToDieServer_Data"
            log_dir.mkdir()
            older = log_dir / "output_log__2026-06-17__02-27-35.txt"
            newer = log_dir / "output_log__2026-06-17__03-27-35.txt"
            older.write_text("older", encoding="utf-8")
            newer.write_text("newer", encoding="utf-8")

            candidates = _candidate_sevendays_logs(directory=root, server_log=None)

        self.assertIn(newer, candidates)
        self.assertIn(older, candidates)
        self.assertLess(candidates.index(newer), candidates.index(older))

    def test_candidate_sevendays_logs_include_root_timestamped_output_logs(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime_log = root / "output_log__2026-06-27__06-40-00.txt"
            runtime_log.write_text("current", encoding="utf-8")

            candidates = _candidate_sevendays_logs(directory=root, server_log=None)

        self.assertIn(runtime_log, candidates)

    def test_telnet_port_is_read_from_serverconfig(self) -> None:
        with TemporaryDirectory() as tmp:
            serverconfig = Path(tmp) / "serverconfig.xml"
            serverconfig.write_text(
                '<ServerSettings><property name="TelnetEnabled" value="true" />'
                '<property name="TelnetPort" value="18081" /></ServerSettings>',
                encoding="utf-8",
            )

            port = _sevendays_telnet_port(serverconfig)

        self.assertEqual(port, 18081)

    def test_serverconfig_snapshot_uses_known_good_cache_for_truncated_xml_during_update(
        self,
    ) -> None:
        with TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            serverconfig = app_dir / "serverconfig.xml"
            serverconfig.write_text(
                '<ServerSettings><property name="ServerPort" value="26900" /></ServerSettings>',
                encoding="utf-8",
            )
            app = object.__new__(SevenDays)
            app.directory = app_dir
            cached = app._load_serverconfig_snapshot()
            serverconfig.write_text(
                '<ServerSettings><property name="ServerPort" value="27000">',
                encoding="utf-8",
            )
            status = AppUpdateStatus(state=AppUpdateState.RUNNING, summary="Updating")
            app.updater = MagicMock(status=MagicMock(return_value=status))

            snapshot = app._load_serverconfig_snapshot()

        self.assertIs(snapshot, cached)

    def test_serverconfig_snapshot_raises_for_malformed_xml_outside_update(self) -> None:
        with TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            serverconfig = app_dir / "serverconfig.xml"
            serverconfig.write_text(
                '<ServerSettings><property name="ServerPort" value="26900" /></ServerSettings>',
                encoding="utf-8",
            )
            app = object.__new__(SevenDays)
            app.directory = app_dir
            app._load_serverconfig_snapshot()
            serverconfig.write_text(
                '<ServerSettings><property name="ServerPort" value="27000">',
                encoding="utf-8",
            )

            with self.assertRaises(ET.ParseError):
                app._load_serverconfig_snapshot()

    def test_serverconfig_snapshot_raises_for_malformed_xml_without_cache(self) -> None:
        with TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            (app_dir / "serverconfig.xml").write_text(
                '<ServerSettings><property name="ServerPort" value="27000">',
                encoding="utf-8",
            )
            app = object.__new__(SevenDays)
            app.directory = app_dir
            app._serverconfig_cache = None
            status = AppUpdateStatus(state=AppUpdateState.RUNNING, summary="Updating")
            app.updater = MagicMock(status=MagicMock(return_value=status))

            with self.assertRaises(ET.ParseError):
                app._load_serverconfig_snapshot()

    def test_disabled_telnet_is_rejected(self) -> None:
        with TemporaryDirectory() as tmp:
            serverconfig = Path(tmp) / "serverconfig.xml"
            serverconfig.write_text(
                '<ServerSettings><property name="TelnetEnabled" value="false" /></ServerSettings>',
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "must be enabled"):
                _sevendays_telnet_port(serverconfig)

    def test_server_port_is_kept_in_sync_with_the_join_port(self) -> None:
        with TemporaryDirectory() as tmp:
            serverconfig = Path(tmp) / "serverconfig.xml"
            serverconfig.write_text(
                '<ServerSettings><property name="ServerPort" value="27000" /></ServerSettings>',
                encoding="utf-8",
            )

            _ensure_managed_serverconfig(serverconfig, join_port=26900)

            self.assertEqual(_read_serverconfig_value(serverconfig, "ServerPort"), "26900")

    def test_detect_sevendays_version_from_timestamped_output_log(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_dir = root / "7DaysToDieServer_Data"
            log_dir.mkdir()
            log_path = log_dir / "output_log__2026-06-17__02-27-35.txt"
            log_path.write_text(
                "2026-06-17T02:27:35 0.030 INF Version: V 2.0 (b1) Compatibility Version: V 2.0\n",
                encoding="utf-8",
            )

            version = detect_sevendays_version(directory=root, server_log=None)

        self.assertEqual(version, AppVersion(main="2.0", build=1))

    def test_preferred_sevendays_runtime_log_prefers_launch_created_timestamped_log(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_dir = root / "7DaysToDieServer_Data"
            log_dir.mkdir()
            older = log_dir / "output_log__2026-06-17__02-27-35.txt"
            newer = log_dir / "output_log__2026-06-17__03-27-35.txt"
            older.write_text("older", encoding="utf-8")
            newer.write_text("newer", encoding="utf-8")

            preferred = _preferred_sevendays_runtime_log(
                directory=root,
                server_log=None,
                previous_timestamped_logs={older},
            )

        self.assertEqual(preferred, newer)

    def test_app_config_parses_save_file_write_level_override(self) -> None:
        cfg = App_Config(
            name="sevendays_alpha",
            instance_key="alpha",
            directory=Path("/srv/7d2d"),
            apps_dir=Path("/srv/apps"),
            scope="sevendays",
            save_file_write_level_override=Power_Level.admin,
        )

        self.assertEqual(cfg.save_file_write_level_override, Power_Level.admin)

    def test_save_file_roots_default_to_managed_userdata_folder_without_a_redirect(self) -> None:
        with TemporaryDirectory() as temp_dir:
            app_dir = Path(temp_dir)
            (app_dir / "serverconfig.xml").write_text(
                """<?xml version="1.0"?>
<ServerSettings>
    <property name="GameWorld" value="Navezgane" />
    <property name="GameName" value="AlphaWorld" />
</ServerSettings>
""",
                encoding="utf-8",
            )
            app = object.__new__(SevenDays)
            app.directory = app_dir

            roots = app.save_file_roots

            self.assertEqual(len(roots), 1)
            self.assertEqual(roots[0].path, app_dir / "userdata" / "Saves" / "Navezgane" / "AlphaWorld")
            self.assertTrue(app.supports_save_files)

    def test_save_file_roots_use_redirected_userdata_folder(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app_dir = root / "server"
            userdata_dir = root / "userdata"
            app_dir.mkdir()
            userdata_dir.mkdir()
            (app_dir / "serverconfig.xml").write_text(
                f"""<?xml version="1.0"?>
<ServerSettings>
    <property name="UserDataFolder" value="{userdata_dir.as_posix()}" />
    <property name="GameWorld" value="Navezgane" />
    <property name="GameName" value="AlphaWorld" />
</ServerSettings>
""",
                encoding="utf-8",
            )
            app = object.__new__(SevenDays)
            app.directory = app_dir

            roots = app.save_file_roots

            self.assertEqual(len(roots), 1)
            self.assertEqual(roots[0].path, userdata_dir / "Saves" / "Navezgane" / "AlphaWorld")
            self.assertTrue(app.supports_save_files)

    def test_list_save_files_discovers_redirected_saves_without_current_game_selection(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app_dir = root / "server"
            userdata_dir = root / "userdata"
            alpha_save_dir = userdata_dir / "Saves" / "Navezgane" / "AlphaWorld"
            bravo_save_dir = userdata_dir / "Saves" / "Pregen10k" / "BravoWorld"
            app_dir.mkdir()
            alpha_save_dir.mkdir(parents=True)
            bravo_save_dir.mkdir(parents=True)
            (app_dir / "serverconfig.xml").write_text(
                f"""<?xml version="1.0"?>
<ServerSettings>
    <property name="UserDataFolder" value="{userdata_dir.as_posix()}" />
</ServerSettings>
""",
                encoding="utf-8",
            )
            app = object.__new__(SevenDays)
            app.directory = app_dir

            saves = app.list_save_files()

            self.assertEqual(
                tuple((save.root_label, save.label) for save in saves),
                (("Navezgane", "AlphaWorld"), ("Pregen10k", "BravoWorld")),
            )
            self.assertTrue(app.supports_save_files)

    def test_delete_save_file_protects_redirected_configured_save(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app_dir = root / "server"
            userdata_dir = root / "userdata"
            save_dir = userdata_dir / "Saves" / "Navezgane" / "AlphaWorld"
            app_dir.mkdir()
            save_dir.mkdir(parents=True)
            (save_dir / "region.dat").write_text("save-data", encoding="utf-8")
            (app_dir / "serverconfig.xml").write_text(
                f"""<?xml version="1.0"?>
<ServerSettings>
    <property name="UserDataFolder" value="{userdata_dir.as_posix()}" />
    <property name="GameWorld" value="Navezgane" />
    <property name="GameName" value="AlphaWorld" />
</ServerSettings>
""",
                encoding="utf-8",
            )
            app = _save_app(app_dir)

            save_id = next(save.id for save in app.list_save_files() if save.label == "AlphaWorld")
            with self.assertRaisesRegex(ValueError, "Select another save"):
                app.delete_save_file(file_id=save_id)
            self.assertTrue(save_dir.exists())

    def test_delete_generated_world_requires_its_saves_to_be_deleted_first(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app_dir = root / "server"
            userdata_dir = root / "userdata"
            save_dir = userdata_dir / "Saves" / "Wizefoco Mountains" / "AlphaWorld"
            generated_world_dir = userdata_dir / "GeneratedWorlds" / "Wizefoco Mountains"
            app_dir.mkdir()
            save_dir.mkdir(parents=True)
            generated_world_dir.mkdir(parents=True)
            (save_dir / "main.ttw").write_text("save-data", encoding="utf-8")
            (generated_world_dir / "GenerationInfo.txt").write_text("world-data", encoding="utf-8")
            (app_dir / "serverconfig.xml").write_text(
                f'''<?xml version="1.0"?>
<ServerSettings>
    <property name="UserDataFolder" value="{userdata_dir.as_posix()}" />
</ServerSettings>
''',
                encoding="utf-8",
            )
            app = _save_app(app_dir)

            saves = app.list_save_files()
            save_id = next(save.id for save in saves if save.label == "AlphaWorld")
            world_id = next(save.id for save in saves if save.label == "Wizefoco Mountains")

            with self.assertRaisesRegex(ValueError, "Delete the saves"):
                app.delete_save_file(file_id=world_id)
            app.delete_save_file(file_id=save_id)
            deleted_world = app.delete_save_file(file_id=world_id)

            self.assertEqual(deleted_world.label, "Wizefoco Mountains")
            self.assertFalse(generated_world_dir.exists())

    def test_sevendays_save_archive_inspection_accepts_direct_save_contents(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive_path = root / "Archive.zip"
            destination = root / "extracted"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("main.ttw", "main")
                archive.writestr("ConfigsDump/events.xml", "<events />")

            inspection = extract_sevendays_save_archive(archive_path=archive_path, destination=destination)

            self.assertEqual(inspection.content_prefix, ())
            self.assertIsNone(inspection.game_world)
            self.assertIsNone(inspection.game_name)
            self.assertEqual((destination / "main.ttw").read_text(encoding="utf-8"), "main")
            self.assertFalse((destination / "Archive" / "main.ttw").exists())

    def test_sevendays_save_archive_inspection_accepts_game_folder_layer(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive_path = root / "woabewbies.zip"
            destination = root / "extracted"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("woabewbies/main.ttw", "main")
                archive.writestr("woabewbies/Region/r.0.0.7rg", "region")

            inspection = extract_sevendays_save_archive(archive_path=archive_path, destination=destination)

            self.assertEqual(inspection.content_prefix, ("woabewbies",))
            self.assertIsNone(inspection.game_world)
            self.assertEqual(inspection.game_name, "woabewbies")
            self.assertEqual((destination / "main.ttw").read_text(encoding="utf-8"), "main")
            self.assertFalse((destination / "woabewbies" / "main.ttw").exists())

    def test_sevendays_save_archive_inspection_accepts_world_and_game_folder_layers(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive_path = root / "Wizefoco Mountains.zip"
            destination = root / "extracted"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("Wizefoco Mountains/woabewbies/main.ttw", "main")
                archive.writestr("Wizefoco Mountains/woabewbies/Player/player.ttp", "player")

            inspection = extract_sevendays_save_archive(archive_path=archive_path, destination=destination)

            self.assertEqual(inspection.content_prefix, ("Wizefoco Mountains", "woabewbies"))
            self.assertEqual(inspection.game_world, "Wizefoco Mountains")
            self.assertEqual(inspection.game_name, "woabewbies")
            self.assertEqual((destination / "main.ttw").read_text(encoding="utf-8"), "main")
            self.assertFalse((destination / "Wizefoco Mountains" / "woabewbies" / "main.ttw").exists())

    def test_sevendays_save_archive_inspection_accepts_portable_generated_world_bundle(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive_path = root / "portable-world.zip"
            save_destination = root / "save"
            generated_world_destination = root / "generated-world"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("Saves/Wizefoco Mountains/woabewbies/main.ttw", "main")
                archive.writestr("Saves/Wizefoco Mountains/woabewbies/Player/player.ttp", "player")
                archive.writestr("GeneratedWorlds/Wizefoco Mountains/GenerationInfo.txt", "world")
                archive.writestr("GeneratedWorlds/Wizefoco Mountains/prefabs.xml", "<prefabs />")

            inspection = inspect_sevendays_save_archive(archive_path)
            extracted = extract_sevendays_save_archive(
                archive_path=archive_path,
                destination=save_destination,
                generated_world_destination=generated_world_destination,
                inspection=inspection,
            )

            self.assertEqual(extracted.game_world, "Wizefoco Mountains")
            self.assertEqual(extracted.game_name, "woabewbies")
            self.assertEqual(extracted.generated_world, "Wizefoco Mountains")
            self.assertTrue(extracted.includes_generated_world)
            self.assertEqual((save_destination / "main.ttw").read_text(encoding="utf-8"), "main")
            self.assertEqual(
                (generated_world_destination / "GenerationInfo.txt").read_text(encoding="utf-8"), "world"
            )

    def test_sevendays_save_archive_inspection_accepts_generated_world_without_save(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive_path = root / "fresh-world.zip"
            generated_world_destination = root / "generated-world"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("Wizefoco Mountains/GenerationInfo.txt", "world")
                archive.writestr("Wizefoco Mountains/prefabs.xml", "<prefabs />")

            inspection = extract_sevendays_save_archive(
                archive_path=archive_path,
                generated_world_destination=generated_world_destination,
            )

            self.assertFalse(inspection.includes_save)
            self.assertEqual(inspection.game_world, "Wizefoco Mountains")
            self.assertIsNone(inspection.game_name)
            self.assertEqual(
                (generated_world_destination / "GenerationInfo.txt").read_text(encoding="utf-8"), "world"
            )

    def test_sevendays_save_archive_does_not_mistake_generated_world_regions_for_a_save(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive_path = root / "fresh-world.zip"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("GeneratedWorlds/Wizefoco Mountains/GenerationInfo.txt", "world")
                archive.writestr("GeneratedWorlds/Wizefoco Mountains/region/r.0.0.7rg", "region")

            inspection = inspect_sevendays_save_archive(archive_path)

            self.assertFalse(inspection.includes_save)
            self.assertTrue(inspection.includes_generated_world)
            self.assertEqual(inspection.game_world, "Wizefoco Mountains")

    def test_sevendays_save_archive_inspection_rejects_multiple_save_roots(self) -> None:
        with TemporaryDirectory() as temp_dir:
            archive_path = Path(temp_dir) / "bad.zip"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("Alpha/main.ttw", "main")
                archive.writestr("Bravo/main.ttw", "main")

            with self.assertRaisesRegex(ValueError, "multiple save roots"):
                inspect_sevendays_save_archive(archive_path)

    def test_upload_save_file_requires_stopped_server(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app_dir = root / "server"
            userdata_dir = root / "userdata"
            save_dir = userdata_dir / "Saves" / "Navezgane" / "AlphaWorld"
            archive_path = root / "upload.zip"
            app_dir.mkdir()
            save_dir.mkdir(parents=True)
            (app_dir / "serverconfig.xml").write_text(
                f"""<?xml version="1.0"?>
<ServerSettings>
    <property name="UserDataFolder" value="{userdata_dir.as_posix()}" />
</ServerSettings>
""",
                encoding="utf-8",
            )
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("AlphaWorld/main.ttw", "save-data")
            app = _save_app(app_dir, running=True)

            prepared = app.prepare_save_archive(archive_path, directory=root, name=archive_path.name)
            with self.assertRaisesRegex(ValueError, "Stop the server"):
                prepared.install(TerrainImport(world="Navezgane", save="Example"), {})

    def test_upload_save_file_rejects_replacing_an_existing_save(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app_dir = root / "server"
            userdata_dir = root / "userdata"
            save_dir = userdata_dir / "Saves" / "Navezgane" / "AlphaWorld"
            archive_path = root / "upload.zip"
            app_dir.mkdir()
            save_dir.mkdir(parents=True)
            (save_dir / "old.txt").write_text("old", encoding="utf-8")
            (app_dir / "serverconfig.xml").write_text(
                f"""<?xml version="1.0"?>
<ServerSettings>
    <property name="UserDataFolder" value="{userdata_dir.as_posix()}" />
</ServerSettings>
""",
                encoding="utf-8",
            )
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("Wizefoco Mountains/woabewbies/main.ttw", "main")
                archive.writestr("Wizefoco Mountains/woabewbies/Region/r.0.0.7rg", "region")
            app = _save_app(app_dir)

            prepared = app.prepare_save_archive(archive_path, directory=root, name=archive_path.name)
            with self.assertRaisesRegex(ValueError, "requires new"):
                prepared.install(prepared.suggested, {app.list_save_files()[0].id: "a" * 64})

            self.assertEqual((save_dir / "old.txt").read_text(encoding="utf-8"), "old")

    def test_upload_new_save_file_creates_requested_world_and_save_directory(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app_dir = root / "server"
            userdata_dir = root / "userdata"
            archive_path = root / "upload.zip"
            app_dir.mkdir()
            (app_dir / "serverconfig.xml").write_text(
                f"""<?xml version="1.0"?>
<ServerSettings>
    <property name="UserDataFolder" value="{userdata_dir.as_posix()}" />
</ServerSettings>
""",
                encoding="utf-8",
            )
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("ImportedSave/main.ttw", "save-data")
            app = _save_app(app_dir)

            prepared = app.prepare_save_archive(archive_path, directory=root, name=archive_path.name)
            prepared.install(TerrainImport(world="RWG", save="ImportedSave"), {})
            uploaded = next(entry for entry in app.list_save_files() if entry.role.value == "save")
            self.assertEqual(uploaded.root_label, "RWG")
            self.assertEqual(uploaded.label, "ImportedSave")
            self.assertEqual((userdata_dir / "Saves" / "RWG" / "ImportedSave" / "main.ttw").read_text(), "save-data")

    def test_upload_portable_world_archive_creates_new_save_and_generated_world(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app_dir = root / "server"
            userdata_dir = root / "userdata"
            save_dir = userdata_dir / "Saves" / "Wizefoco Mountains" / "woabewbies"
            generated_world_dir = userdata_dir / "GeneratedWorlds" / "Wizefoco Mountains"
            archive_path = root / "portable-world.zip"
            app_dir.mkdir()
            (app_dir / "serverconfig.xml").write_text(
                f'''<?xml version="1.0"?>
<ServerSettings>
    <property name="UserDataFolder" value="{userdata_dir.as_posix()}" />
</ServerSettings>
''',
                encoding="utf-8",
            )
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("Saves/Wizefoco Mountains/woabewbies/main.ttw", "save-data")
                archive.writestr("GeneratedWorlds/Wizefoco Mountains/GenerationInfo.txt", "world-data")
            app = _save_app(app_dir)

            prepared = app.prepare_save_archive(archive_path, directory=root, name=archive_path.name)
            prepared.install(prepared.suggested, {})
            uploaded = next(entry for entry in app.list_save_files() if entry.role.value == "save")
            self.assertEqual(uploaded.label, "woabewbies")
            self.assertEqual((save_dir / "main.ttw").read_text(encoding="utf-8"), "save-data")
            self.assertEqual(
                (generated_world_dir / "GenerationInfo.txt").read_text(encoding="utf-8"), "world-data"
            )

    def test_download_generated_world_save_creates_portable_archive(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app_dir = root / "server"
            userdata_dir = root / "userdata"
            save_dir = userdata_dir / "Saves" / "Wizefoco Mountains" / "woabewbies"
            generated_world_dir = userdata_dir / "GeneratedWorlds" / "Wizefoco Mountains"
            archive_path = root / "portable-world.zip"
            app_dir.mkdir()
            save_dir.mkdir(parents=True)
            generated_world_dir.mkdir(parents=True)
            (save_dir / "main.ttw").write_text("save-data", encoding="utf-8")
            (generated_world_dir / "GenerationInfo.txt").write_text("world-data", encoding="utf-8")
            (app_dir / "serverconfig.xml").write_text(
                f'''<?xml version="1.0"?>
<ServerSettings>
    <property name="UserDataFolder" value="{userdata_dir.as_posix()}" />
</ServerSettings>
''',
                encoding="utf-8",
            )
            app = object.__new__(SevenDays)
            app.directory = app_dir
            app.name = "sevendays_test"
            save_id = app.save_file_roots[0].id + "/woabewbies"

            with patch("apps.sevendays.File_Utils.compress", new=AsyncMock(return_value=archive_path)) as compress:
                filename, downloaded_archive_path = asyncio.run(app.download_save_archive(save_id))

            self.assertEqual(filename, "sevendays_test_Wizefoco Mountains_woabewbies.zip")
            self.assertEqual(downloaded_archive_path, archive_path)
            compress.assert_awaited_once_with(
                (save_dir, generated_world_dir),
                "sevendays_test_Wizefoco Mountains_woabewbies.zip",
                arc_base=userdata_dir,
                unique_output=True,
                follow_links=False,
            )

    def test_upload_generated_world_without_save_leaves_fresh_save_path_empty(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app_dir = root / "server"
            userdata_dir = app_dir / "userdata"
            generated_world_dir = userdata_dir / "GeneratedWorlds" / "Wizefoco Mountains"
            archive_path = root / "fresh-world.zip"
            app_dir.mkdir()
            (app_dir / "serverconfig.xml").write_text(
                '''<?xml version="1.0"?>
<ServerSettings>
</ServerSettings>
''',
                encoding="utf-8",
            )
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("GeneratedWorlds/Wizefoco Mountains/GenerationInfo.txt", "world-data")
            app = _save_app(app_dir)

            prepared = app.prepare_save_archive(archive_path, directory=root, name=archive_path.name)
            prepared.install(prepared.suggested, {})
            uploaded = next(entry for entry in app.list_save_files() if entry.role.value == "terrain")
            self.assertEqual(uploaded.label, "Wizefoco Mountains")
            self.assertEqual((generated_world_dir / "GenerationInfo.txt").read_text(encoding="utf-8"), "world-data")
            self.assertFalse((userdata_dir / "Saves" / "Wizefoco Mountains" / "FreshSave").exists())
            self.assertIn(
                f'name="UserDataFolder" value="{userdata_dir.as_posix()}"',
                (app_dir / "serverconfig.xml").read_text(encoding="utf-8"),
            )

    def test_upload_new_save_file_rejects_existing_save_directory(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app_dir = root / "server"
            userdata_dir = root / "userdata"
            save_dir = userdata_dir / "Saves" / "RWG" / "ImportedSave"
            archive_path = root / "upload.zip"
            app_dir.mkdir()
            save_dir.mkdir(parents=True)
            (save_dir / "main.ttw").write_text("existing", encoding="utf-8")
            (app_dir / "serverconfig.xml").write_text(
                f"""<?xml version="1.0"?>
<ServerSettings>
    <property name="UserDataFolder" value="{userdata_dir.as_posix()}" />
</ServerSettings>
""",
                encoding="utf-8",
            )
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("ImportedSave/main.ttw", "replacement")
            app = _save_app(app_dir)

            prepared = app.prepare_save_archive(archive_path, directory=root, name=archive_path.name)
            with self.assertRaisesRegex(FileExistsError, "already exists"):
                prepared.install(TerrainImport(world="RWG", save="ImportedSave"), {})
            self.assertEqual((save_dir / "main.ttw").read_text(encoding="utf-8"), "existing")

    def test_parse_gamestat_value_returns_none_for_empty_value(self) -> None:
        self.assertIsNone(parse_gamestat_value(""))

    def test_parse_gamestat_value_parses_python_literals(self) -> None:
        self.assertEqual(parse_gamestat_value("42"), 42)
        self.assertEqual(parse_gamestat_value("3.5"), 3.5)
        self.assertEqual(parse_gamestat_value("True"), True)
        self.assertEqual(parse_gamestat_value("'hello'"), "hello")

    def test_parse_gamestat_value_preserves_bare_identifier_as_string(self) -> None:
        self.assertEqual(parse_gamestat_value("XPOnly"), "XPOnly")

    def test_parse_admin_add_value_supports_pipe_separator(self) -> None:
        self.assertEqual(
            parse_admin_add_value("EOS_123456789 | 0"),
            SevenDaysAdminAddRequest(subject="EOS_123456789", permission_level=0),
        )

    def test_parse_admin_add_value_supports_trailing_level(self) -> None:
        self.assertEqual(
            parse_admin_add_value("Alice 100"),
            SevenDaysAdminAddRequest(subject="Alice", permission_level=100),
        )

    def test_parse_admin_add_value_rejects_missing_level(self) -> None:
        with self.assertRaises(ValueError):
            parse_admin_add_value("Alice")


class SevenDaysRelayFormattingTests(unittest.IsolatedAsyncioTestCase):
    def test_outbound_formatter_appends_public_urls_for_attachments(self) -> None:
        payload = SimpleNamespace(
            urls=set(),
            files={Fileish("/tmp/cat.png", "cat.png")},
            reference_kind=RelayMessageReferenceKind.NONE,
        )

        with patch(
            "_discord.Utilities.linkify", return_value=("https://public.example/uploads/cat.png", Path("/tmp/cat.png"))
        ):
            formatted = OutboundRelayFormatter.format_payload(
                cast(Any, payload),
                RelayOutboundFormatOptions(base_content="look"),
            )

        self.assertEqual(formatted, "look https://public.example/uploads/cat.png")


class SevenDaysConsoleActionTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _sandbox_matcher() -> tuple[Matchers, list[SevenDaysSandboxOptionsSnapshot]]:
        snapshots: list[SevenDaysSandboxOptionsSnapshot] = []
        app = cast(SevenDays, SimpleNamespace(
            name="sevendays_alpha", cfg=SimpleNamespace(version=AppVersion(main="3.4.0")),
            _tail_matchers=set(), _console_response_matchers=set(),
            _console_response_resetters=set(),
            save_sandbox_options_snapshot=snapshots.append,
        ))
        return Matchers(app), snapshots

    def _console_app(self, *, version: AppVersion | None = None) -> SevenDays:
        app = cast(SevenDays, object.__new__(SevenDays))
        app._profile_storage_lock = Lock()
        app.name = "sevendays_test"
        app.friendly = "7D2D Test"
        app.cfg = SimpleNamespace(version=version)
        app._relay = SimpleNamespace(send=AsyncMock(return_value=True))
        return app

    async def test_raw_console_command_sends_telnet_command(self) -> None:
        app = self._console_app()
        action = next(action for action in app.console_actions if action.key == "raw_command")

        result = await execute_console_action(
            app=app,
            is_running=lambda: True,
            action=action,
            raw_value="mem",
        )

        app._relay.send.assert_awaited_once_with("mem")
        self.assertEqual(result.summary, "7D2D Test: console command sent.")
        self.assertEqual(result.source, ConsoleResponseSource.TELNET)

    async def test_set_blood_moon_day_sends_validated_day(self) -> None:
        versions = (
            AppVersion(main="1.4", build=8),
            AppVersion(main="2.6", build=14),
            AppVersion(main="3.5.0", build=10),
            AppVersion(main="3.5.0", build=16),
        )
        for version in versions:
            with self.subTest(version=version.display_value):
                app = self._console_app(version=version)
                action = next(action for action in app.console_actions if action.key == "set_blood_moon_day")
                self.assertEqual(action.power_level, Power_Level.sudo)
                assert action.parameter is not None
                self.assertEqual(action.parameter.value_type_name, "int")

                for raw_value, day in ((" 42 ", 42), ("1", 1), ("2147483647", 2147483647)):
                    with self.subTest(raw_value=raw_value):
                        app._relay.send.reset_mock()
                        result = await execute_console_action(
                            app=app, is_running=lambda: True, action=action, raw_value=raw_value,
                        )
                        app._relay.send.assert_awaited_once_with(
                            (f"setgamestat BloodMoonDay {day}", "getgamestat BloodMoonDay"),
                        )
                        self.assertEqual(result.summary, f"7D2D Test: Blood Moon day {day} requested.")
                        self.assertEqual(result.source, ConsoleResponseSource.TELNET)

    async def test_set_blood_moon_day_rejects_invalid_input_before_sending(self) -> None:
        app = self._console_app()
        action = next(action for action in app.console_actions if action.key == "set_blood_moon_day")
        invalid_values = (None, "", "0", "-1", "1.5", "day", "2147483648", "9" * 10_000, "42\nshutdown", "²")
        for raw_value in invalid_values:
            with self.subTest(raw_value=raw_value), self.assertRaises(ValueError):
                await execute_console_action(
                    app=app, is_running=lambda: True, action=action, raw_value=raw_value,
                )
        app._relay.send.assert_not_awaited()

    async def test_set_blood_moon_day_requires_running_server(self) -> None:
        app = self._console_app()
        action = next(action for action in app.console_actions if action.key == "set_blood_moon_day")
        with self.assertRaisesRegex(RuntimeError, "is not running"):
            await execute_console_action(
                app=app, is_running=lambda: False, action=action, raw_value="42",
            )
        app._relay.send.assert_not_awaited()

    async def test_set_blood_moon_day_reports_failed_send(self) -> None:
        app = self._console_app()
        app._relay.send.return_value = False
        action = next(action for action in app.console_actions if action.key == "set_blood_moon_day")
        with self.assertRaisesRegex(RuntimeError, "Failed to send console command"):
            await execute_console_action(
                app=app, is_running=lambda: True, action=action, raw_value="42",
            )

    async def test_set_blood_moon_day_readback_refreshes_the_game_time_detail(self) -> None:
        app = self._console_app(version=AppVersion(main="2.6"))
        app._tail_matchers = set()
        app._console_response_matchers = set()
        app._console_response_resetters = set()
        clock = Provider_Time(app)
        await clock.match_time("Day 10, 12:00")
        await clock.match_stats("GameStat.BloodMoonDay = 14")
        await clock.match_stats("GameStat.BloodMoonWarning = 8")
        await clock.match_stats("GameStat.DayLightLength = 18")
        self.assertIn("BMD: 14", await clock.detail() or "")

        async def send(commands: str | tuple[str, ...]) -> bool:
            if "getgamestat BloodMoonDay" in commands:
                await clock.match_stats("GameStat.BloodMoonDay = 42")
            return True

        app._relay.send.side_effect = send
        action = next(action for action in app.console_actions if action.key == "set_blood_moon_day")
        await execute_console_action(app=app, is_running=lambda: True, action=action, raw_value="42")

        self.assertIn("BMD: 42", await clock.detail() or "")

    async def test_shutdown_sends_saveworld_before_shutdown(self) -> None:
        app = self._console_app()
        action = next(action for action in app.console_actions if action.key == "shutdown")

        result = await execute_console_action(
            app=app,
            is_running=lambda: True,
            action=action,
            raw_value=None,
        )

        self.assertEqual(
            app._relay.send.await_args_list,
            [
                call("saveworld"),
                call("shutdown"),
            ],
        )
        self.assertEqual(result.summary, "7D2D Test: world save and shutdown requested.")
        self.assertEqual(result.source, ConsoleResponseSource.TELNET)

    async def test_getsandboxoptions_sends_telnet_command_for_supported_versions(self) -> None:
        app = self._console_app(version=AppVersion(main="3.0", build=259))
        action = next(action for action in app.console_actions if action.key == "getsandboxoptions")

        result = await execute_console_action(
            app=app,
            is_running=lambda: True,
            action=action,
            raw_value=None,
        )

        app._relay.send.assert_awaited_once_with(("getsandboxoptions", "gettime"))
        self.assertEqual(result.summary, "7D2D Test: sandbox options requested.")
        self.assertEqual(result.text, "Sandbox options are written to the 7D2D stdout feed.")
        self.assertEqual(result.source, ConsoleResponseSource.TELNET)

    def test_sandbox_options_version_gate_prioritises_semver_over_build(self) -> None:
        supported_versions: tuple[AppVersion, ...] = (
            AppVersion(main="3.0.1"),
            AppVersion(main="3.1.0", build=4),
            AppVersion(main="4.0.0", build=1),
        )

        for version in supported_versions:
            with self.subTest(version=version.display_value):
                app = self._console_app(version=version)

                self.assertTrue(app.supports_sevendays_sandbox_options)
                self.assertIn("getsandboxoptions", {action.key for action in app.console_actions})

    async def test_startup_sandbox_options_request_is_version_gated(self) -> None:
        unsupported_app = self._console_app(version=AppVersion(main="3.0", build=258))
        await unsupported_app._request_startup_sandbox_options(delay_seconds=0.0, max_attempts=1)
        unsupported_app._relay.send.assert_not_awaited()

        supported_app = self._console_app(version=AppVersion(main="3.0", build=259))
        await supported_app._request_startup_sandbox_options(delay_seconds=0.0, max_attempts=1)
        supported_app._relay.send.assert_awaited_once_with(("getsandboxoptions", "gettime"))

    def test_supports_sevendays_sandbox_options_is_version_gated_not_file_gated(self) -> None:
        with TemporaryDirectory() as temp_dir:
            app = cast(SevenDays, object.__new__(SevenDays))
            app.directory = Path(temp_dir)
            app.cfg = App_Config(
                name="sevendays_alpha",
                instance_key="alpha",
                directory=Path(temp_dir),
                apps_dir=Path(temp_dir),
                scope="sevendays",
                version=AppVersion(main="3.0", build=259),
            )

            self.assertTrue(app.supports_sevendays_sandbox_options)
            self.assertFalse(app.sandbox_options_path.is_file())

    async def test_sandbox_options_matcher_persists_parsed_stdout_dump(self) -> None:
        with TemporaryDirectory() as temp_dir:
            app = cast(SevenDays, object.__new__(SevenDays))
            app.name = "sevendays_alpha"
            app.directory = Path(temp_dir)
            app.cfg = App_Config(
                name=app.name,
                instance_key="alpha",
                directory=Path(temp_dir),
                apps_dir=Path(temp_dir),
                scope="sevendays",
                version=AppVersion(main="3.0", build=259),
            )
            app._tail_matchers = set()
            app._console_response_matchers = set()
            app._console_response_resetters = set()
            matcher = Matchers(app)

            with patch.object(app, "save_sandbox_options_snapshot", wraps=app.save_sandbox_options_snapshot) as save:
                await matcher.match_sandbox_options("2026-06-26T10:17:36 2575.058 INF Sandbox Code: AACK")
                await matcher.match_sandbox_options("2026-06-26T10:17:36 2575.058 INF Sandbox Options:")
                await matcher.match_sandbox_options("2026-06-26T10:17:36 2575.058 INF *** GENERAL ***")
                await matcher.match_sandbox_options(
                    "2026-06-26T10:17:36 2575.058 INF Option BlockDamage: 10/200% (default: 7/100%)"
                )
                save.assert_not_called()
                await matcher.match_sandbox_options("Day 42, 12:00")
                await matcher.match_sandbox_options("Day 42, 12:01")
                save.assert_called_once()

            snapshot = app.load_sandbox_options_snapshot()

        self.assertEqual(snapshot.sandbox_code, "AACK")
        self.assertEqual(snapshot.app_version, "3.0:259")
        self.assertEqual(
            snapshot.options,
            (
                SevenDaysSandboxOption(
                    section="General",
                    key="BlockDamage",
                    value_index=10,
                    value_label="200%",
                    default_index=7,
                    default_label="100%",
                ),
            ),
        )

        self.assertIn(matcher.match_sandbox_options, app._console_response_matchers)

    async def test_sandbox_options_dump_rejects_chat_and_clears_removed_overrides(self) -> None:
        matcher, snapshots = self._sandbox_matcher()
        for prefix in ("", "2026-12-03T10:00:00 123.4 INF "):
            await matcher.match_sandbox_options(f"{prefix}Sandbox Code: AACK")
            await matcher.match_sandbox_options(f"{prefix}Sandbox Options:")
            await matcher.match_sandbox_options(f"{prefix}*** GENERAL ***")
            await matcher.match_sandbox_options(f"{prefix}Option BloodMoonWarning: 0/None (default: 1/Morning)")
            await matcher.match_sandbox_options(f"{prefix}Chat: 'APasz': Option BlockDamage: 10/200% (default: 7/100%)")
            await matcher.match_sandbox_options(f"{prefix}Day 42, 12:00")
            snapshot = snapshots[-1]
            self.assertEqual([option.key for option in snapshot.options], ["BloodMoonWarning"])

            await matcher.match_sandbox_options(f"{prefix}Sandbox Code:")
            await matcher.match_sandbox_options(f"{prefix}Sandbox Options:")
            await matcher.match_sandbox_options(f"{prefix}Day 42, 12:01")
            snapshot = snapshots[-1]
            self.assertIsNone(snapshot.sandbox_code)
            self.assertEqual(snapshot.options, ())
            self.assertEqual(SevenDaysSandboxOptionsSnapshot.model_validate_json(snapshot.model_dump_json()), snapshot)

    async def test_sandbox_options_header_always_starts_a_new_dump(self) -> None:
        matcher, snapshots = self._sandbox_matcher()
        await matcher.match_sandbox_options("Sandbox Code: AACK")
        for expected_code in ("AACK", None):
            await matcher.match_sandbox_options("Sandbox Options:")
            await matcher.match_sandbox_options("Option BloodMoonWarning: 0/None (default: 1/Morning)")
            await matcher.match_sandbox_options("Day 42, 12:00")
            self.assertEqual(len(snapshots[-1].options), 1)
            self.assertEqual(snapshots[-1].sandbox_code, expected_code)

    async def test_interrupted_sandbox_dump_discards_its_code(self) -> None:
        matcher, snapshots = self._sandbox_matcher()
        await matcher.match_sandbox_options("Sandbox Code: AACK")
        await matcher.match_sandbox_options("Sandbox Options:")
        await matcher.match_sandbox_options("Option BloodMoonWarning: 0/None (default: 1/Morning)")
        await matcher.match_sandbox_options("Sandbox Options:")
        await matcher.match_sandbox_options("Day 42, 12:00")
        self.assertEqual(len(snapshots), 1)
        self.assertIsNone(snapshots[0].sandbox_code)
        self.assertEqual(snapshots[0].options, ())
        await matcher.match_sandbox_options("Sandbox Code: AACL")
        with self.assertLogs("apps.sevendays", level="ERROR"):
            await matcher.match_sandbox_options("Day 42, 12:01")
        self.assertFalse(matcher.sandbox.active)
        self.assertEqual(len(snapshots), 1)

    async def test_invalid_sandbox_dumps_do_not_replace_the_saved_snapshot(self) -> None:
        matcher, snapshots = self._sandbox_matcher()
        for invalid in (
            "  - Invalid code -",
            "Option BloodMoonWarning: malformed",
            "option BloodMoonWarning: malformed",
            "OPTION\tBloodMoonWarning: malformed",
            "***    ***",
            "Day 42, 24:00",
            "Day 42, 12:60",
            "Option BloodMoonWarning: 0/ (default: 1/Morning)",
        ):
            with self.subTest(invalid=invalid):
                await matcher.match_sandbox_options("Sandbox Code: AACK")
                await matcher.match_sandbox_options("Sandbox Options:")
                with self.assertLogs("apps.sevendays", level="ERROR"):
                    await matcher.match_sandbox_options(invalid)
                await matcher.match_sandbox_options("Day 42, 12:00")
                self.assertEqual(snapshots, [])
        await matcher.match_sandbox_options("Sandbox Options:")
        await matcher.match_sandbox_options("Day 42, 12:00")
        self.assertEqual(len(snapshots), 1)

    async def test_cancelled_reader_finishes_its_save_before_a_replacement_can_save(self) -> None:
        matcher, snapshots = self._sandbox_matcher()
        first_started = Event()
        release_first = Event()

        def save(snapshot: SevenDaysSandboxOptionsSnapshot) -> None:
            if snapshot.sandbox_code == "AACK":
                first_started.set()
                if not release_first.wait(timeout=2):
                    raise TimeoutError("Test did not release the first sandbox write")
            snapshots.append(snapshot)

        matcher.app.save_sandbox_options_snapshot = save
        writes: list[asyncio.Task[None]] = []
        try:
            await matcher.match_sandbox_options("Sandbox Code: AACK")
            await matcher.match_sandbox_options("Sandbox Options:")
            first = asyncio.create_task(matcher.match_sandbox_options("Day 42, 12:00"))
            writes.append(first)
            async with asyncio.timeout(2):
                while not first_started.is_set():
                    await asyncio.sleep(0.005)
            first.cancel()
            matcher.reset_console_state()
            await matcher.match_sandbox_options("Sandbox Code: AACL")
            await matcher.match_sandbox_options("Sandbox Options:")
            second = asyncio.create_task(matcher.match_sandbox_options("Day 42, 12:01"))
            writes.append(second)
            await asyncio.sleep(0)
            self.assertFalse(first.done())
            self.assertFalse(second.done())
            release_first.set()
            with self.assertRaises(asyncio.CancelledError):
                await first
            await second
            self.assertEqual([snapshot.sandbox_code for snapshot in snapshots], ["AACK", "AACL"])
        finally:
            release_first.set()
            await asyncio.gather(*writes, return_exceptions=True)

    def test_sandbox_options_snapshot_round_trips_json(self) -> None:
        snapshot = SevenDaysSandboxOptionsSnapshot(
            schema_version=1, generated_at=datetime(2026, 6, 26, 10, 17, 36),
            sandbox_code="AACK",
            app_version="3.0:259",
            options=(
                SevenDaysSandboxOption(
                    section="General",
                    key="BlockDamage",
                    value_index=10,
                    value_label="200%",
                    default_index=7,
                    default_label="100%",
                ),
            ),
        )

        parsed = SevenDaysSandboxOptionsSnapshot.model_validate_json(snapshot.model_dump_json())

        self.assertEqual(parsed, snapshot)


class SevenDaysPlayerTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _players() -> Players:
        relay = MagicMock(spec=TelnetClient)
        relay.send.return_value = True
        relay.reader = None
        app = cast(SevenDays, SimpleNamespace(
            name="sevendays_udl", _tail_matchers=set(), _console_response_matchers=set(),
            _console_response_resetters=set(),
            _relay=relay, _tail=None, check_running=lambda: True,
            cfg=SimpleNamespace(version=AppVersion(main="2.6")), mods=None,
            save_sandbox_options_snapshot=MagicMock(),
            relay_notice_player_death_enabled=False,
        ))
        return Players(app)

    def _clock(self, app: SevenDays | None = None) -> Provider_Time:
        if app is None:
            app = self._players().app
        clock = Provider_Time(app)
        app._matchers = Matchers(app, on_sandbox_options=clock.update_sandbox_options)
        return clock

    @staticmethod
    async def _reply(clock: Provider_Time, line: str) -> None:
        for matcher in clock.app._console_response_matchers:
            await matcher(line)

    @staticmethod
    async def _wait_for_count(players: Players, expected: tuple[int, int]) -> None:
        async def wait() -> None:
            while await players.count() != expected:
                await asyncio.sleep(0.01)

        await asyncio.wait_for(wait(), timeout=2)

    async def test_parses_capacity_from_server_preferences_and_telnet_banner(self) -> None:
        for line in (
            "GamePref.ServerMaxPlayerCount = 8",
            "Max players: 8",
            "2026-11-20T10:15:00 123 INF GamePref.ServerMaxPlayerCount = 8",
        ):
            with self.subTest(line=line):
                players = self._players()
                await players.match_players(line)
                await players.match_players("2026-11-20T10:15:00 123 INF Total of 2 in the game")
                self.assertEqual(await players.count(), (2, 8))

    async def test_ignores_chat_and_unrelated_numbers(self) -> None:
        players = self._players()
        await players.match_players("GamePref.ServerMaxPlayerCount = 8")
        for line in (
            "Chat: 'APasz': Total of 99 in the game",
            "2026-11-20T10:15:00 123 INF Chat: 'APasz': Total of 99 in the game",
            "Total of -1 in the game",
            "GamePref.ServerReservedSlots = 2",
        ):
            await players.match_players(line)
        self.assertIsNone(await players.count())
        await players.match_players("Total of 0 in the game")
        self.assertEqual(await players.count(), (0, 8))

    async def test_player_names_publish_with_the_completed_count_and_replace_previous_players(self) -> None:
        players = self._players()
        players.app._players = players
        await players.match_players("Max players: 4")
        await players.match_players("0. id=177, CustardCreamTV, pos=(1, 2, 3), rot=(0, 0, 0)")
        self.assertEqual(players.connected_player_names(), ())
        await players.match_players("Total of 1 in the game")
        self.assertEqual(await players.count(), (1, 4))
        self.assertEqual(SevenDays.connected_player_names(players.app), ("CustardCreamTV",))
        await players.match_players("0. id=200, Bea, pos=(1, 2, 3), rot=(0, 0, 0)")
        self.assertEqual(players.connected_player_names(), ("CustardCreamTV",))
        await players.match_players("Total of 1 in the game")
        self.assertEqual(players.connected_player_names(), ("Bea",))
        await players.match_players("Total of 0 in the game")
        self.assertEqual(players.connected_player_names(), ())
        self.assertEqual(await players.count(), (0, 4))

    async def test_positions_publish_only_with_a_complete_player_list(self) -> None:
        players = self._players()
        try:
            await players.start(save=Path("/test-save"))
            await players.match_players("0. id=177, Zoë, the Builder, pos=(-100.25, 72.5, 2.5e2), rot=(0, 0, 0)")
            self.assertIsNone(players.map_snapshot(save=Path("/test-save")))
            await players.match_players("Total of 1 in the game")
            snapshot = players.map_snapshot(save=Path("/test-save"))
            assert snapshot is not None
            self.assertEqual(snapshot.players[0].name, "Zoë, the Builder")
            self.assertEqual(snapshot.players[0].entity_id, 177)
            assert snapshot.players[0].position is not None
            self.assertEqual(snapshot.players[0].position.model_dump(), {"x": -100.25, "z": 250.0})
            await players.match_players("Total of 2 in the game")
            self.assertIsNone(players.map_snapshot(save=Path("/test-save")))
        finally:
            await players.stop()

    async def test_invalid_positions_preserve_player_names_without_plotting_bad_coordinates(self) -> None:
        players = self._players()
        try:
            await players.start(save=Path("/test-save"))
            for position in ("nan, 2, 3", "1, inf, 3", "1, 2, -inf", "1, 2", "1, 2, 3, 4", "bad, 2, 3"):
                with self.subTest(position=position):
                    await players.match_players(f"0. id=177, Alice <3, pos=({position})")
                    await players.match_players("Total of 1 in the game")
                    snapshot = players.map_snapshot(save=Path("/test-save"))
                    assert snapshot is not None
                    self.assertIsNone(snapshot.players[0].position)
                    self.assertEqual(players.connected_player_names(), ("Alice <3",))
        finally:
            await players.stop()

    async def test_position_snapshots_expire_and_require_a_running_connected_server(self) -> None:
        players = self._players()
        try:
            await players.start(save=Path("/test-save"))
            await players.match_players("0. id=177, Alice, pos=(1, 2, 3)")
            await players.match_players("Total of 1 in the game")
            snapshot = players.map_snapshot(save=Path("/test-save"))
            assert snapshot is not None
            players._snapshot = replace(snapshot, updated_at=time.monotonic() - SEVENDAYS_PLAYER_SNAPSHOT_MAX_AGE_SECONDS)
            self.assertIsNone(players.map_snapshot(save=Path("/test-save")))
            players._snapshot = snapshot
            players.app._relay.is_connected = False
            self.assertIsNone(players.map_snapshot(save=Path("/test-save")))
            players.app._relay.is_connected = True
            players.app.check_running = lambda: False
            self.assertIsNone(players.map_snapshot(save=Path("/test-save")))
            players.app.check_running = lambda: True
            self.assertIsNotNone(players.map_snapshot(save=Path("/test-save")))
        finally:
            await players.stop()
        self.assertIsNone(players.map_snapshot(save=Path("/test-save")))

    async def test_position_snapshots_stay_with_the_running_save_until_restart(self) -> None:
        players = self._players()
        try:
            await players.start(save=Path("/test-save"))
            await players.start(save=Path("/next-save"))
            await players.match_players("0. id=177, Alice, pos=(1, 2, 3)")
            await players.match_players("Total of 1 in the game")
            self.assertIsNone(players.map_snapshot(save=Path("/next-save")))
            self.assertIsNotNone(players.map_snapshot(save=Path("/test-save")))
            await players.stop()
            await players.start(save=Path("/next-save"))
            await players.match_players("0. id=177, Alice, pos=(1, 2, 3)")
            await players.match_players("Total of 1 in the game")
            self.assertIsNotNone(players.map_snapshot(save=Path("/next-save")))
        finally:
            await players.stop()

    async def test_player_names_preserve_punctuation_unicode_and_duplicate_names(self) -> None:
        players = self._players()
        for line in (
            "2026-11-22T10:15:00 123 INF 0. id=177, Zoë, the Builder, pos=(1, 2, 3), rot=(0, 0, 0)",
            "1. id=178, Alice & Bob <3, pos=(1, 2, 3), rot=(0, 0, 0)",
            "2. id=179, Alice & Bob <3, pos=(1, 2, 3), rot=(0, 0, 0)",
            "Total of 3 in the game",
        ):
            await players.match_players(line)
        self.assertEqual(
            players.connected_player_names(),
            ("Alice & Bob <3", "Alice & Bob <3", "Zoë, the Builder"),
        )

    async def test_incomplete_or_noncontiguous_player_lists_do_not_publish_stale_names(self) -> None:
        players = self._players()
        for row in (
            "0. id=177, CustardCreamTV, pos=(1, 2, 3)",
            "2. id=177, CustardCreamTV, pos=(1, 2, 3)",
        ):
            with self.subTest(row=row):
                await players.match_players(row)
                await players.match_players("Total of 2 in the game")
                self.assertEqual(players.connected_player_names(), ())
        await players.match_players("0. id=177, CustardCreamTV, pos=(1, 2, 3)")
        await players.match_players("Total of 1 in the game")
        await players.match_players("Chat: 'APasz': 0. id=100, Fake, pos=(1, 2, 3)")
        await players.match_players("2026-11-22T10:15:00 123 INF Chat: 'APasz': 0. id=100, Fake, pos=(1, 2, 3)")
        self.assertEqual(players.connected_player_names(), ("CustardCreamTV",))
        await players.match_players("Total of 1 in the game")
        self.assertEqual(players.connected_player_names(), ())

    async def test_polling_preserves_startup_counts_and_is_idempotent(self) -> None:
        players = self._players()
        await players.match_players("GamePref.ServerMaxPlayerCount = 8")
        await players.match_players("Total of 2 in the game")
        try:
            await players.start(save=None)
            task = players._players_task
            await players.start(save=None)
            self.assertIs(players._players_task, task)
            await asyncio.sleep(0)
            self.assertEqual(await players.count(), (2, 8))
        finally:
            await players.stop()
        self.assertIsNone(await players.count())

    async def test_failed_player_poll_clears_both_names_and_count(self) -> None:
        players = self._players()
        for line in (
            "Max players: 4",
            "0. id=177, CustardCreamTV, pos=(1, 2, 3)",
            "Total of 1 in the game",
        ):
            await players.match_players(line)
        self.assertEqual(players.connected_player_names(), ("CustardCreamTV",))
        players._running = True

        async def fail_send(command: str) -> bool:
            self.assertEqual(command, "listplayers")
            players._running = False
            return False

        players.app._relay.send.side_effect = fail_send
        with patch("apps.sevendays.asyncio.sleep", new=AsyncMock()):
            await players._listplayers()
        self.assertIsNone(await players.count())
        self.assertEqual(players.connected_player_names(), ())

    async def test_reads_telnet_player_replies_without_replaying_chat_matchers(self) -> None:
        players = self._players()
        reader = asyncio.StreamReader()
        players.app._relay.reader = reader
        chat_matcher = AsyncMock()
        players.app._tail_matchers.add(chat_matcher)
        try:
            await players.start(save=None, read_telnet=True)
            reader.feed_data(
                b"Max players: 8\nChat: 'APasz': hello\n"
                b"0. id=177, CustardCreamTV, pos=(1, 2, 3)\n"
                b"1. id=178, APasz, pos=(1, 2, 3)\nTotal of 2 in the game\n"
            )
            await self._wait_for_count(players, (2, 8))
            self.assertEqual(players.connected_player_names(), ("APasz", "CustardCreamTV"))
            players.app._relay.send.assert_awaited_with("listplayers")
            chat_matcher.assert_not_awaited()
        finally:
            await players.stop()
        self.assertIsNone(players._response_tail)
        self.assertIsNone(await players.count())
        self.assertEqual(players.connected_player_names(), ())

    async def test_file_log_mode_routes_time_and_horde_replies_without_replaying_chat(self) -> None:
        players = self._players()
        clock = self._clock(players.app)
        reader = asyncio.StreamReader()
        players.app._relay.reader = reader
        chat = AsyncMock()
        players.app._tail_matchers.add(chat)
        try:
            await players.start(save=None, read_telnet=True)
            reader.feed_data(
                b"Max players: 8\nTotal of 2 in the game\nDay 14, 18:30\n"
                b"GameStat.BloodMoonDay = 14\nGameStat.BloodMoonWarning = 8\n"
                b"GameStat.DayLightLength = 18\n"
                b"GameStat.ZombieHordeMeter = True\nChat: 'APasz': hello\n"
            )
            async with asyncio.timeout(2):
                while await clock.get() != "!D14/H18" or clock.stats.get("DayLightLength") != 18:
                    await asyncio.sleep(0.01)
            self.assertEqual(await players.count(), (2, 8))
            chat.assert_not_awaited()
            second = asyncio.StreamReader()
            players.app._relay.reader = second
            await players._sync_response_reader()
            self.assertIsNone(await clock.get())
            self.assertEqual(clock.stats, {})
            second.feed_data(
                b"GameStat.BloodMoonDay = 14\nGameStat.BloodMoonWarning = 8\n"
                b"GameStat.DayLightLength = 18\nDay 15, 02:00\n"
            )
            async with asyncio.timeout(2):
                while await clock.get() != "!D15/H02":
                    await asyncio.sleep(0.01)
            second.feed_data(b"Day 15, 04:00\n")
            async with asyncio.timeout(2):
                while await clock.get() != "D15/H04":
                    await asyncio.sleep(0.01)
        finally:
            await players.stop()

    async def test_time_parser_accepts_timestamped_logs_and_ignores_chat(self) -> None:
        clock = self._clock()
        await self._reply(clock, "2026-11-20T10:00:00 123 INF Day 14, 18:30")
        self.assertEqual(await clock.get(), "D14/H18")
        await self._reply(clock, "Chat: 'APasz': Day 99, 12:00")
        await self._reply(clock, "Chat: 'APasz': INF Day 99, 12:00")
        self.assertEqual(await clock.get(), "D14/H18")
        await self._reply(clock, "2026-11-20T10:00:00 123 INF GameStat.BloodMoonDay = 14")
        await self._reply(clock, "Chat: 'APasz': INF GameStat.BloodMoonDay = 99")
        self.assertEqual(clock.stats["BloodMoonDay"], 14)
        with self.assertLogs("apps.sevendays", level="ERROR"):
            await self._reply(clock, "Day 14, 25:99")
        self.assertIsNone(await clock.get())

    async def test_clock_expires_without_replies_and_recovers(self) -> None:
        clock = self._clock()
        with patch("apps.sevendays.time.monotonic", return_value=100.0) as monotonic:
            await self._reply(clock, "Day 43, 02:00")
            monotonic.return_value = 115.0
            self.assertEqual(await clock.get(), "D43/H02")
            monotonic.return_value = 115.001
            self.assertIsNone(await clock.get())
            self.assertIsNone(await clock.detail())
            await self._reply(clock, "Day 43, 02:01")
            self.assertEqual(await clock.get(), "D43/H02")

    async def test_horde_schedule_expires_independently_of_the_clock(self) -> None:
        clock = self._clock()
        stats = ("BloodMoonDay = 42", "DayLightLength = 18", "BloodMoonWarning = 8")
        with patch("apps.sevendays.time.monotonic", return_value=100.0) as monotonic:
            for stat in stats:
                await self._reply(clock, f"GameStat.{stat}")
            await self._reply(clock, "Day 43, 02:00")
            self.assertEqual(await clock.get(), "!D43/H02")
            monotonic.return_value = 281.0
            await self._reply(clock, "GameStat.ZombieHordeMeter = True")
            await self._reply(clock, "Day 43, 02:30")
            self.assertEqual(await clock.get(), "D43/H02")
            self.assertEqual(await clock.detail(), "Day: 43\nHour: 2\nHorde Status Unknown")
            for stat in stats:
                await self._reply(clock, f"GameStat.{stat}")
            self.assertEqual(await clock.get(), "!D43/H02")

    async def test_malformed_activity_replies_do_not_stop_the_console_reader(self) -> None:
        players = self._players()
        clock = self._clock(players.app)
        clock.app.cfg.version = AppVersion(main="3.4.0")
        clock._vagrant_enabled = True
        clock._vagrant_disable_vanilla = True
        reader = asyncio.StreamReader()
        players.app._relay.reader = reader
        try:
            await players.start(save=None, read_telnet=True)
            with self.assertLogs("apps.sevendays", level="ERROR") as errors:
                reader.feed_data(
                    b"Day 42, 25:99\nGameStat.BloodMoonDay = []\n"
                    b"[VagrantStorms] phase=Active, unsupported format\n"
                    b"Sandbox Options:\nOption BloodMoonWarning: 3/Unknown (default: 1/Morning)\n"
                    b"Day 43, 02:00\n"
                    + self._vagrant_status("Active", horde_active=True).encode() + b"\n"
                )
                async with asyncio.timeout(2):
                    while await clock.get() != "!D43/H02":
                        await asyncio.sleep(0.01)
            self.assertEqual(len(errors.records), 4)
            self.assertIsNotNone(players._response_tail)
            assert players._response_tail is not None
            self.assertTrue(players._response_tail.is_running)
        finally:
            await players.stop()

    async def test_blood_moon_warning_follows_the_announced_schedule(self) -> None:
        clock = self._clock()
        await self._reply(clock, "GameStat.BloodMoonDay = 14")
        await self._reply(clock, "GameStat.ZombieHordeMeter = False")
        for warning, hour, expected in ((8, 7, "D14/H07"), (8, 8, "!D14/H08"), (-1, 22, "D14/H22")):
            await self._reply(clock, f"GameStat.BloodMoonWarning = {warning}")
            await self._reply(clock, f"Day 14, {hour:02d}:00")
            self.assertEqual(await clock.get(), expected)

    async def test_time_tooltip_shows_next_blood_moon_until_warning_and_active_horde(self) -> None:
        clock = self._clock()
        for line in (
            "GameStat.BloodMoonDay = 120",
            "GameStat.BloodMoonWarning = 8",
            "GameStat.DayLightLength = 18",
        ):
            await self._reply(clock, line)
        for day, game_time, alert, detail in (
            (114, "05:00", False, "BMD: 120"),
            (120, "07:59", False, "BMD: 120"),
            (120, "08:00", True, "BM Warning"),
            (120, "21:59", True, "BM Warning"),
            (120, "22:00", True, "BM Active"),
            (121, "02:00", True, "BM Active"),
        ):
            with self.subTest(day=day, game_time=game_time):
                await self._reply(clock, f"Day {day}, {game_time}")
                hour = int(game_time.split(":", 1)[0])
                self.assertEqual(await clock.detail(), f"Day: {day}\nHour: {hour}\n{detail}")
                self.assertEqual(await clock.get(), f"{'!' if alert else ''}D{day}/H{hour:02d}")
        await self._reply(clock, "Day 121, 04:00")
        self.assertIsNone(await clock.detail())
        await self._reply(clock, "GameStat.BloodMoonDay = 126")
        self.assertEqual(await clock.detail(), "Day: 121\nHour: 4\nBMD: 126")

    async def test_time_tooltip_omits_disabled_or_completed_blood_moon_schedule(self) -> None:
        clock = self._clock()
        await self._reply(clock, "Day 114, 05:00")
        await self._reply(clock, "GameStat.DayLightLength = 18")
        for scheduled_day in (0, -1, 113):
            with self.subTest(scheduled_day=scheduled_day):
                await self._reply(clock, f"GameStat.BloodMoonDay = {scheduled_day}")
                self.assertIsNone(await clock.detail())

    async def test_next_blood_moon_tooltip_rejects_invalid_and_stale_days(self) -> None:
        clock = self._clock()
        with patch("apps.sevendays.time.monotonic", return_value=100.0) as monotonic:
            await self._reply(clock, "Day 114, 05:00")
            for value in ("True", "120.0", "'120'", "None"):
                with self.subTest(value=value):
                    await self._reply(clock, f"GameStat.BloodMoonDay = {value}")
                    self.assertEqual(await clock.detail(), "Day: 114\nHour: 5\nHorde Status Unknown")
            await self._reply(clock, "GameStat.BloodMoonDay = 120")
            self.assertEqual(await clock.detail(), "Day: 114\nHour: 5\nBMD: 120")
            monotonic.return_value = 281.0
            await self._reply(clock, "Day 114, 05:30")
            await self._reply(clock, "GameStat.ZombieHordeMeter = True")
            self.assertEqual(await clock.detail(), "Day: 114\nHour: 5\nHorde Status Unknown")
            await self._reply(clock, "GameStat.BloodMoonDay = 121")
            self.assertEqual(await clock.detail(), "Day: 114\nHour: 5\nBMD: 121")
            clock.reset_console_state()
            self.assertIsNone(await clock.detail())
            await self._reply(clock, "Day 114, 05:30")
            self.assertEqual(await clock.detail(), "Day: 114\nHour: 5\nHorde Status Unknown")

    async def test_blood_moon_continues_after_midnight_until_dawn(self) -> None:
        clock = self._clock()
        for line in (
            "GameStat.BloodMoonDay = 42",
            "GameStat.BloodMoonWarning = 8",
            "GameStat.DayLightLength = 18",
        ):
            await self._reply(clock, line)
        for day, game_time, expected in (
            (42, "07:59", "D42/H07"),
            (42, "08:00", "!D42/H08"),
            (42, "23:59", "!D42/H23"),
            (43, "00:00", "!D43/H00"),
            (43, "02:00", "!D43/H02"),
            (43, "03:59", "!D43/H03"),
            (43, "04:00", "D43/H04"),
            (44, "02:00", "D44/H02"),
        ):
            with self.subTest(day=day, game_time=game_time):
                await self._reply(clock, f"Day {day}, {game_time}")
                self.assertEqual(await clock.get(), expected)

    async def test_blood_moon_dawn_follows_daylight_length(self) -> None:
        clock = self._clock()
        await self._reply(clock, "GameStat.BloodMoonDay = 42")
        for daylight_length, hour, active in (
            (0, 21, True), (0, 22, False),
            (12, 9, True), (12, 10, False),
            (16, 5, True), (16, 6, False),
            (18, 3, True), (18, 4, False),
            (20, 1, True), (20, 2, False),
            (22, 0, False), (23, 0, False), (24, 0, False),
        ):
            with self.subTest(daylight_length=daylight_length, hour=hour):
                await self._reply(clock, f"GameStat.DayLightLength = {daylight_length}")
                await self._reply(clock, f"Day 43, {hour:02d}:00")
                expected = f"{'!' if active else ''}D43/H{hour:02d}"
                self.assertEqual(await clock.get(), expected)

    async def test_disabled_warning_still_shows_an_active_blood_moon(self) -> None:
        clock = self._clock()
        for line in (
            "GameStat.BloodMoonDay = 42",
            "GameStat.BloodMoonWarning = -1",
            "GameStat.DayLightLength = 18",
        ):
            await self._reply(clock, line)
        for day, hour, active in ((42, 21, False), (42, 22, True), (43, 2, True), (43, 4, False)):
            with self.subTest(day=day, hour=hour):
                await self._reply(clock, f"Day {day}, {hour:02d}:00")
                self.assertEqual(await clock.get(), f"{'!' if active else ''}D{day}/H{hour:02d}")

    async def test_sandbox_daylight_uses_version_specific_horde_hours(self) -> None:
        for version in ("3.0", "3.1", "3.4"):
            clock = self._clock()
            clock.app.cfg.version = AppVersion(main=version)
            await self._reply(clock, "GameStat.BloodMoonDay = 42")
            await self._reply(clock, "GameStat.BloodMoonWarning = -1")
            for daylight_length, dusk, dawn in (
                (0, 22, 4), (6, 15, 9), (8, 16, 8), (12, 18, 6),
                (16, 20, 4), (17, 20, 3), (18, 22, 4), (20, 22, 2),
                (22, 22, 0), (23, 23, 0), (24, 22, 4),
            ):
                await self._reply(clock, f"GameStat.DayLightLength = {daylight_length}")
                boundary_cases = [
                    (42, dusk - 1, False), (42, dusk, True),
                    (43, dawn, False),
                ]
                if dawn > 0:
                    boundary_cases.append((43, dawn - 1, True))
                for day, hour, active in boundary_cases:
                    with self.subTest(version=version, daylight_length=daylight_length, day=day, hour=hour):
                        await self._reply(clock, f"Day {day}, {hour:02d}:00")
                        self.assertEqual(await clock.get(), f"{'!' if active else ''}D{day}/H{hour:02d}")

    async def test_blood_moon_requires_known_valid_daylight_length_after_midnight(self) -> None:
        clock = self._clock()
        await self._reply(clock, "GameStat.BloodMoonDay = 42")
        await self._reply(clock, "GameStat.BloodMoonWarning = 8")
        await self._reply(clock, "Day 43, 02:00")
        self.assertEqual(await clock.get(), "D43/H02")
        for value in ("True", "18.0", "'18'", "-1", "25"):
            with self.subTest(value=value):
                await self._reply(clock, f"GameStat.DayLightLength = {value}")
                self.assertEqual(await clock.get(), "D43/H02")
                self.assertEqual(await clock.detail(), "Day: 43\nHour: 2\nHorde Status Unknown")

    async def test_sandbox_warning_uses_current_option_instead_of_legacy_stat(self) -> None:
        for version in ("3.1.0", "3.4.0"):
            clock = self._clock()
            clock.app.cfg.version = AppVersion(main=version, build=10)
            await self._reply(clock, "GameStat.BloodMoonDay = 42")
            await self._reply(clock, "GameStat.DayLightLength = 18")
            await self._reply(clock, "GameStat.BloodMoonWarning = 8")
            for index, label, hour, alert, detail in (
                (2, "Evening", 8, False, "BMD: 42"),
                (2, "Evening", 17, False, "BMD: 42"),
                (2, "Evening", 18, True, "BM Warning"),
                (0, "None", 18, False, "BMD: 42"),
                (0, "None", 22, True, "BM Active"),
                (1, "Morning", 7, False, "BMD: 42"),
                (1, "Morning", 8, True, "BM Warning"),
            ):
                with self.subTest(version=version, index=index, hour=hour):
                    await self._reply(clock, "Sandbox Options:")
                    await self._reply(clock,
                        f"2026-12-02T17:00:00 12.0 INF Option BloodMoonWarning: {index}/{label} (default: 1/Morning)"
                    )
                    await self._reply(clock, f"Day 42, {hour:02d}:00")
                    self.assertEqual(await clock.get(), f"{'!' if alert else ''}D42/H{hour:02d}")
                    self.assertEqual(await clock.detail(), f"Day: 42\nHour: {hour}\n{detail}" if detail else None)

    @staticmethod
    def _vagrant_status(phase: str, *, horde_active: bool | None) -> str:
        return (
            f"[VagrantStorms] phase={phase}, active={phase == 'Active'}, anchor=[desert], "
            f"bloodMoonActive={'' if horde_active is None else horde_active}, bmPlayers=2, parties=1"
            " | nomad_clock day=42: pine_forest=FALLEN desert=d49 "
        )

    async def test_vagrant_storms_tracks_random_and_permanent_hordes(self) -> None:
        clock = self._clock()
        clock._vagrant_enabled = True
        clock._vagrant_disable_vanilla = True
        await self._reply(clock, "GameStat.BloodMoonDay = 49")
        await self._reply(clock, "Day 42, 12:00")
        for phase, horde_active, expected_detail in (
            ("Idle", False, None),
            ("Warning", False, "VagrantStorms Warning"),
            ("Active", True, "VagrantStorms Active"),
            ("Idle", True, "VagrantStorms Active"),
            ("Idle", False, None),
        ):
            with self.subTest(phase=phase, horde_active=horde_active):
                await self._reply(clock, self._vagrant_status(phase, horde_active=horde_active))
                self.assertEqual(await clock.get(), f"{'!' if expected_detail else ''}D42/H12")
                self.assertEqual(
                    await clock.detail(), f"Day: 42\nHour: 12\n{expected_detail}" if expected_detail else None,
                )

    async def test_vagrant_storms_respects_disabled_vanilla_and_reported_active_state(self) -> None:
        clock = self._clock()
        clock._vagrant_enabled = True
        for line in ("GameStat.BloodMoonDay = 42", "GameStat.BloodMoonWarning = 8", "GameStat.DayLightLength = 18"):
            await self._reply(clock, line)
        for disable_vanilla, hour, horde_active, expected in (
            (True, 18, False, "D42/H18"),
            (True, 23, False, "D42/H23"),
            (False, 18, False, "!D42/H18"),
            (False, 23, False, "D42/H23"),
            (False, 23, True, "!D42/H23"),
        ):
            with self.subTest(disable_vanilla=disable_vanilla, hour=hour, horde_active=horde_active):
                clock._vagrant_disable_vanilla = disable_vanilla
                await self._reply(clock, f"Day 42, {hour:02d}:00")
                await self._reply(clock, self._vagrant_status("Idle", horde_active=horde_active))
                self.assertEqual(await clock.get(), expected)

    async def test_vagrant_storms_rejects_stale_missing_or_invalid_state(self) -> None:
        clock = self._clock()
        clock._vagrant_enabled = True
        clock._vagrant_disable_vanilla = True
        await self._reply(clock, "Day 42, 12:00")
        self.assertEqual(await clock.detail(), "Day: 42\nHour: 12\nHorde Status Unknown")
        await self._reply(clock, self._vagrant_status("Active", horde_active=True))
        assert clock._vagrant_snapshot is not None
        clock._vagrant_snapshot = replace(clock._vagrant_snapshot, observed_at=time.monotonic() - 16)
        self.assertEqual(await clock.get(), "D42/H12")
        self.assertEqual(await clock.detail(), "Day: 42\nHour: 12\nHorde Status Unknown")
        await self._reply(clock, self._vagrant_status("Idle", horde_active=None))
        self.assertEqual(await clock.get(), "D42/H12")
        for invalid in (
            self._vagrant_status("Unknown", horde_active=True),
            self._vagrant_status("Active", horde_active=True).replace("active=True", "active=False"),
            "[VagrantStorms] phase=Active, unsupported format",
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    VagrantStormSnapshot.from_console(invalid)
                with self.assertLogs("apps.sevendays", level="ERROR"):
                    await self._reply(clock, invalid)
                self.assertIsNone(clock._vagrant_snapshot)

    async def test_vagrant_storms_shows_only_upcoming_vanilla_blood_moon_days(self) -> None:
        clock = self._clock()
        clock._vagrant_enabled = True
        clock._vagrant_disable_vanilla = False
        for line in (
            "GameStat.BloodMoonDay = 42",
            "GameStat.BloodMoonWarning = 8",
            "GameStat.DayLightLength = 18",
        ):
            await self._reply(clock, line)
        for day, hour, horde_active, detail in (
            (41, 12, False, "BMD: 42"),
            (42, 7, False, "BMD: 42"),
            (42, 8, False, "BM Warning"),
            (42, 22, True, "BM Active"),
            (42, 23, False, None),
            (43, 2, False, None),
        ):
            with self.subTest(day=day, hour=hour):
                await self._reply(clock, f"Day {day}, {hour:02d}:00")
                await self._reply(clock, self._vagrant_status("Idle", horde_active=horde_active))
                self.assertEqual(
                    await clock.detail(), f"Day: {day}\nHour: {hour}\n{detail}" if detail else None,
                )
        await self._reply(clock, "GameStat.BloodMoonDay = 49")
        self.assertEqual(await clock.detail(), "Day: 43\nHour: 2\nBMD: 49")

    async def test_horde_matcher_ignores_chat_and_unrequested_mod_replies(self) -> None:
        clock = self._clock()
        clock.app.cfg.version = AppVersion(main="3.4.0")
        await self._reply(clock, self._vagrant_status("Active", horde_active=True))
        self.assertIsNone(clock._vagrant_snapshot)
        clock._vagrant_enabled = True
        clock._vagrant_disable_vanilla = True
        await self._reply(clock, f"Chat: 'APasz': {self._vagrant_status('Active', horde_active=True)}")
        await self._reply(clock, f"Chat: 'APasz': INF {self._vagrant_status('Active', horde_active=True)}")
        await self._reply(clock, "Chat: 'APasz': Option BloodMoonWarning: 2/Evening (default: 1/Morning)")
        self.assertIsNone(clock._vagrant_snapshot)
        self.assertIsNone(clock._sandbox_warning_hour)

    async def test_polls_vagrant_status_only_for_an_enabled_native_mod(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "Config").mkdir()
            (root / "Config/vagrantstorms.xml").write_text(
                '<config><set name="disable_vanilla_bloodmoon" value="true" /></config>'
            )
            mod = MagicMock(spec=Mod_7D2D)
            mod.metadata_fallback_id.return_value = "vagrantstorms"
            mod.enabled_path = root
            for enabled in (False, True):
                with self.subTest(enabled=enabled):
                    clock = self._clock()
                    manager = MagicMock(spec=Mod_Manager)
                    manager.list_mods.return_value = [mod] if enabled else []
                    clock.app.mods = manager
                    clock.app._relay.send.side_effect = asyncio.CancelledError
                    with self.assertRaises(asyncio.CancelledError):
                        await clock._get_time()
                    clock.app._relay.send.assert_awaited_once_with(
                        ("gettime", "vagrantstorm status") if enabled else "gettime"
                    )
                    manager.list_mods.assert_called_once_with(state=True)
                    self.assertIsNone(clock._vagrant_snapshot)
                    self.assertFalse(clock._vagrant_enabled)
                    self.assertIsNone(clock._vagrant_disable_vanilla)

    async def test_invalid_mod_configuration_keeps_clock_and_live_horde_polling(self) -> None:
        clock = self._clock()
        mod = MagicMock(spec=Mod_7D2D)
        mod.metadata_fallback_id.return_value = "vagrantstorms"
        manager = MagicMock(spec=Mod_Manager)
        manager.list_mods.return_value = [mod]
        clock.app.mods = manager

        async def send(commands: str | Sequence[str]) -> bool:
            self.assertEqual(commands, ("gettime", "vagrantstorm status"))
            self.assertTrue(clock._vagrant_enabled)
            self.assertIsNone(clock._vagrant_disable_vanilla)
            await self._reply(clock, "Day 42, 12:00")
            await self._reply(clock, self._vagrant_status("Idle", horde_active=False))
            self.assertEqual(await clock.detail(), "Day: 42\nHour: 12\nHorde Status Unknown")
            await self._reply(clock, self._vagrant_status("Active", horde_active=True))
            self.assertEqual(await clock.get(), "!D42/H12")
            raise asyncio.CancelledError

        clock.app._relay.send.side_effect = send
        with patch("apps.sevendays.vagrant_storms_disable_vanilla", side_effect=ValueError("invalid setting")):
            with self.assertLogs("apps.sevendays", level="ERROR"):
                with self.assertRaises(asyncio.CancelledError):
                    await clock._get_time()
        self.assertIsNone(await clock.get())
        self.assertFalse(clock._vagrant_enabled)

    async def test_invalid_mod_metadata_does_not_stop_clock_polling(self) -> None:
        clock = self._clock()
        mod = MagicMock(spec=Mod_7D2D)
        mod.name = "broken-mod"
        mod.metadata_fallback_id.side_effect = ValueError("invalid ModInfo.xml")
        manager = MagicMock(spec=Mod_Manager)
        manager.list_mods.return_value = [mod]
        clock.app.mods = manager

        async def send(commands: str | Sequence[str]) -> bool:
            self.assertEqual(commands, "gettime")
            self.assertIsNone(clock._vagrant_enabled)
            await self._reply(clock, "Day 42, 12:00")
            self.assertEqual(await clock.get(), "D42/H12")
            self.assertEqual(await clock.detail(), "Day: 42\nHour: 12\nHorde Status Unknown")
            raise asyncio.CancelledError

        clock.app._relay.send.side_effect = send
        with self.assertLogs("apps.sevendays", level="ERROR"):
            with self.assertRaises(asyncio.CancelledError):
                await clock._get_time()
        self.assertIsNone(await clock.get())

    def test_vagrant_detection_continues_after_invalid_unrelated_mod_metadata(self) -> None:
        clock = self._clock()
        broken = MagicMock(spec=Mod_7D2D)
        broken.name = "broken-mod"
        broken.metadata_fallback_id.side_effect = ValueError("invalid ModInfo.xml")
        vagrant = MagicMock(spec=Mod_7D2D)
        vagrant.metadata_fallback_id.return_value = "vagrantstorms"
        manager = MagicMock(spec=Mod_Manager)
        manager.list_mods.return_value = [broken, vagrant]
        clock.app.mods = manager
        with (
            self.assertLogs("apps.sevendays", level="ERROR"),
            patch("apps.sevendays.vagrant_storms_disable_vanilla", return_value=True),
        ):
            clock._load_vagrant_storms()
        self.assertTrue(clock._vagrant_enabled)
        self.assertTrue(clock._vagrant_disable_vanilla)

    async def test_gamestat_poll_shutdown_clears_sandbox_state(self) -> None:
        for version in ("2.6", "3.1.0", "3.4.0"):
            with self.subTest(version=version):
                clock = self._clock()
                clock.app.cfg.version = AppVersion(main=version)
                clock.app._relay.send.side_effect = asyncio.CancelledError
                with self.assertRaises(asyncio.CancelledError):
                    await clock._getgamestats()
                clock.app._relay.send.assert_awaited_once_with("getgamestat")
                self.assertEqual(clock.stats, {})
                self.assertIsNone(clock._sandbox_warning_hour)
                self.assertIsNone(clock._sandbox_code)

    async def test_sandbox_warning_refreshes_when_the_runtime_code_changes(self) -> None:
        for version in ("3.1.0", "3.4.0"):
            with self.subTest(version=version):
                clock = self._clock()
                clock.app.cfg.version = AppVersion(main=version)
                await self._reply(clock, "GameStat.SandboxCode = AACK")
                clock.app._relay.send.assert_awaited_once_with(("getsandboxoptions", "gettime"))
                await self._reply(clock, "GameStat.SandboxCode = AACK")
                self.assertEqual(clock.app._relay.send.await_count, 1)
                await self._reply(clock, "Sandbox Code: AACK")
                await self._reply(clock, "Sandbox Options:")
                await self._reply(clock, "Day 42, 12:00")
                await self._reply(clock, "GameStat.SandboxCode = AACK")
                self.assertEqual(clock.app._relay.send.await_count, 1)
                self.assertEqual(clock._sandbox_warning_hour, 8)
                await self._reply(clock, "GameStat.SandboxCode = AACL")
                self.assertEqual(clock.app._relay.send.await_count, 2)
                self.assertIsNone(clock._sandbox_warning_hour)
                clock.app._relay.send.return_value = False
                await self._reply(clock, "GameStat.SandboxCode = AACP")
                self.assertIsNone(clock._sandbox_code)
                clock.app._relay.send.return_value = True
                await self._reply(clock, "GameStat.SandboxCode = AACP")
                self.assertEqual(clock._sandbox_code, "AACP")

    async def test_sandbox_warning_returns_to_default_when_an_override_is_removed(self) -> None:
        clock = self._clock()
        clock.app.cfg.version = AppVersion(main="3.4.0")
        await self._reply(clock, "Sandbox Options:")
        await self._reply(clock, "Option BloodMoonWarning: 0/None (default: 1/Morning)")
        await self._reply(clock, "Day 42, 12:00")
        self.assertEqual(clock._sandbox_warning_hour, -1)
        await self._reply(clock, "2026-12-02T17:00:00 12.0 INF Sandbox Options:")
        self.assertEqual(clock._sandbox_warning_hour, -1)
        await self._reply(clock, "Day 42, 12:00")
        self.assertEqual(clock._sandbox_warning_hour, 8)
        await self._reply(clock, "Sandbox Options:")
        with self.assertLogs("apps.sevendays", level="ERROR"):
            await self._reply(clock, "Option BloodMoonWarning: 3/Unknown (default: 1/Morning)")
            await self._reply(clock, "Day 42, 12:00")
        self.assertIsNone(clock._sandbox_warning_hour)

    async def test_sandbox_warning_is_published_only_after_the_complete_dump(self) -> None:
        clock = self._clock()
        clock.app.cfg.version = AppVersion(main="3.4.0")
        for stat in ("BloodMoonDay = 42", "DayLightLength = 18"):
            await self._reply(clock, f"GameStat.{stat}")
        await self._reply(clock, "Day 42, 12:00")
        await self._reply(clock, "Sandbox Options:")
        await self._reply(clock, "Option BloodMoonWarning: 0/None (default: 1/Morning)")
        await self._reply(clock, "Day 42, 12:00")
        for _ in range(2):
            await self._reply(clock, "Sandbox Options:")
            self.assertEqual(await clock.get(), "D42/H12")
            await self._reply(clock, "Option BloodMoonWarning: 0/None (default: 1/Morning)")
            self.assertEqual(await clock.get(), "D42/H12")
            await self._reply(clock, "Day 42, 12:00")
            self.assertEqual(await clock.get(), "D42/H12")
        await self._reply(clock, "Sandbox Options:")
        await self._reply(clock, "Day 42, 12:00")
        self.assertEqual(await clock.get(), "!D42/H12")

    async def test_sandbox_warning_uses_the_same_validated_options_as_the_saved_dump(self) -> None:
        clock = self._clock()
        clock.app.cfg.version = AppVersion(main="3.4.0")
        for stat in ("BloodMoonDay = 42", "DayLightLength = 18"):
            await self._reply(clock, f"GameStat.{stat}")
        for option in (
            "Option   BloodMoonWarning: 2/Evening (default: 1/Morning)",
            "option bloodmoonwarning: 2/Evening (default: 1/Morning)",
        ):
            with self.subTest(option=option):
                await self._reply(clock, "Sandbox Options:")
                await self._reply(clock, option)
                await self._reply(clock, "Day 42, 12:00")
                self.assertEqual(clock._sandbox_warning_hour, 18)
                self.assertEqual(await clock.get(), "D42/H12")
        await self._reply(clock, "Sandbox Options:")
        with self.assertLogs("apps.sevendays", level="ERROR"):
            await self._reply(clock, "Option BloodMoonWarning: 2/ (default: 1/Morning)")
        await self._reply(clock, "Day 42, 12:00")
        self.assertIsNone(clock._sandbox_warning_hour)

    async def test_sandbox_warning_ignores_a_completed_dump_for_an_old_runtime_code(self) -> None:
        clock = self._clock()
        clock.app.cfg.version = AppVersion(main="3.4.0")
        await self._reply(clock, "GameStat.SandboxCode = AACK")
        await self._reply(clock, "Sandbox Code: AACK")
        await self._reply(clock, "Sandbox Options:")
        await self._reply(clock, "Option BloodMoonWarning: 0/None (default: 1/Morning)")
        await self._reply(clock, "GameStat.SandboxCode = AACL")
        await self._reply(clock, "Day 42, 12:00")
        self.assertIsNone(clock._sandbox_warning_hour)
        self.assertIsNotNone(clock._sandbox_requested_at)
        await self._reply(clock, "Sandbox Code: AACL")
        await self._reply(clock, "Sandbox Options:")
        await self._reply(clock, "Day 42, 12:00")
        self.assertEqual(clock._sandbox_warning_hour, 8)
        self.assertIsNone(clock._sandbox_requested_at)

    async def test_missing_sandbox_reply_is_retried_after_the_request_expires(self) -> None:
        clock = self._clock()
        clock.app.cfg.version = AppVersion(main="3.4.0")
        with patch("apps.sevendays.time.monotonic", return_value=100.0) as monotonic:
            await self._reply(clock, "GameStat.SandboxCode = AACK ")
            await self._reply(clock, "GameStat.SandboxCode = AACK")
            self.assertEqual(clock.app._relay.send.await_count, 1)
            monotonic.return_value = 116.0
            await self._reply(clock, "GameStat.SandboxCode = AACK")
            self.assertEqual(clock.app._relay.send.await_count, 2)
        await self._reply(clock, "Sandbox Code: AACK")
        await self._reply(clock, "Sandbox Options:")
        await self._reply(clock, "Day 42, 12:00")
        self.assertEqual(clock._sandbox_warning_hour, 8)

    async def test_reconnect_discards_an_incomplete_sandbox_dump(self) -> None:
        players = self._players()
        clock = self._clock(players.app)
        clock.app.cfg.version = AppVersion(main="3.4.0")
        players.app._relay.reader = asyncio.StreamReader()
        try:
            await players.start(save=None, read_telnet=True)
            async with asyncio.timeout(2):
                while players._response_tail is None:
                    await asyncio.sleep(0)
            await self._reply(clock, "GameStat.SandboxCode = AACK")
            await self._reply(clock, "Sandbox Code: AACK")
            await self._reply(clock, "Sandbox Options:")
            self.assertTrue(clock.app._matchers.sandbox.active)
            players.app._relay.reader = asyncio.StreamReader()
            await players._sync_response_reader()
            self.assertFalse(clock.app._matchers.sandbox.active)
            self.assertTrue(clock._stats_refresh_requested.is_set())
            await self._reply(clock, "Day 42, 12:00")
            self.assertIsNone(clock._sandbox_warning_hour)
            clock.app.save_sandbox_options_snapshot.assert_not_called()
        finally:
            await players.stop()

    async def test_reconnect_requests_game_stats_without_waiting_for_the_next_minute(self) -> None:
        clock = self._clock()
        task = asyncio.create_task(clock._getgamestats())
        try:
            async with asyncio.timeout(2):
                while clock.app._relay.send.await_count != 1:
                    await asyncio.sleep(0)
                clock.reset_console_state()
                while clock.app._relay.send.await_count != 2:
                    await asyncio.sleep(0)
            self.assertEqual(clock.app._relay.send.await_args_list, [call("getgamestat"), call("getgamestat")])
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

    async def test_file_log_cannot_refresh_live_console_state(self) -> None:
        clock = self._clock()
        app = clock.app
        with patch("apps.sevendays.DC_Relay.add"):
            for line in (
                "2026-12-03T10:00:00 123.4 INF Day 42, 12:00",
                "2026-12-03T10:00:00 123.4 INF GameStat.BloodMoonDay = 42",
                "2026-12-03T10:00:00 123.4 INF Sandbox Options:",
            ):
                for matcher in app._tail_matchers:
                    await matcher(line)
        self.assertIsNone(await clock.get())
        self.assertEqual(clock.stats, {})
        self.assertFalse(app._matchers.sandbox.active)

    async def test_invalid_sandbox_reply_does_not_publish_a_default_warning(self) -> None:
        clock = self._clock()
        clock.app.cfg.version = AppVersion(main="3.4.0")
        for stat in ("BloodMoonDay = 42", "DayLightLength = 18"):
            await self._reply(clock, f"GameStat.{stat}")
        for invalid in ("  - Invalid code -", "Option BloodMoonWarning: malformed"):
            with self.subTest(invalid=invalid):
                await self._reply(clock, "Sandbox Options:")
                with self.assertLogs("apps.sevendays", level="ERROR"):
                    await self._reply(clock, invalid)
                await self._reply(clock, "Day 42, 12:00")
                self.assertEqual(await clock.get(), "D42/H12")
                self.assertEqual(await clock.detail(), "Day: 42\nHour: 12\nHorde Status Unknown")

    def test_vagrant_storms_configuration_uses_mod_defaults_and_validates_booleans(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.assertFalse(vagrant_storms_disable_vanilla(root))
            (root / "Config").mkdir()
            pointer = root / "Config/vagrantstorms.xml"
            pointer.write_text("<config />")
            self.assertFalse(vagrant_storms_disable_vanilla(root))
            for raw, expected in (("true", True), ("false", False)):
                pointer.write_text(f'<config><set name="disable_vanilla_bloodmoon" value="{raw}" /></config>')
                self.assertEqual(vagrant_storms_disable_vanilla(root), expected)
            pointer.write_text('<config><set name="disable_vanilla_bloodmoon" value="invalid" /></config>')
            with self.assertRaises(ValueError):
                vagrant_storms_disable_vanilla(root)

    async def test_reconnect_replaces_the_telnet_reply_reader(self) -> None:
        players = self._players()
        old_reader = asyncio.StreamReader()
        players.app._relay.reader = old_reader
        try:
            await players.start(save=None, read_telnet=True)
            old_reader.feed_data(
                b"Max players: 8\n0. id=177, CustardCreamTV, pos=(1, 2, 3)\nTotal of 1 in the game\n"
            )
            await self._wait_for_count(players, (1, 8))
            self.assertEqual(players.connected_player_names(), ("CustardCreamTV",))
            new_reader = asyncio.StreamReader()
            players.app._relay.reader = new_reader
            await players._sync_response_reader()
            self.assertIsNone(await players.count())
            self.assertEqual(players.connected_player_names(), ())
            new_reader.feed_data(b"Max players: 16\nTotal of 3 in the game\n")
            old_reader.feed_data(b"Total of 99 in the game\n")
            await self._wait_for_count(players, (3, 16))
            await asyncio.sleep(0.05)
            self.assertEqual(await players.count(), (3, 16))
        finally:
            await players.stop()

    async def test_stream_log_mode_rebinds_the_primary_reader_after_reconnect(self) -> None:
        players = self._players()
        first = asyncio.StreamReader()
        second = asyncio.StreamReader()
        players.app._relay.reader = first
        tail = Tailer(lambda: True, first)
        players.app._tail = tail
        try:
            await tail.start(players.app._tail_matchers | players.app._console_response_matchers)
            await players.start(save=None)
            first.feed_data(b"Max players: 8\nTotal of 1 in the game\n")
            await self._wait_for_count(players, (1, 8))
            players.app._relay.reader = second
            await players._sync_response_reader()
            self.assertIsNone(players._response_tail)
            self.assertIs(players.app._tail, tail)
            self.assertIsNone(await players.count())
            second.feed_data(b"Total of 2 in the game\n")
            first.feed_data(b"Total of 99 in the game\n")
            await self._wait_for_count(players, (2, 8))
        finally:
            await players.stop()
            await tail.stop()

    async def test_stream_log_mode_keeps_a_single_telnet_reader(self) -> None:
        players = self._players()
        players.app._relay.reader = asyncio.StreamReader()
        try:
            await players.start(save=None, read_telnet=False)
            await asyncio.sleep(0)
            self.assertIsNone(players._response_tail)
            await players.match_players("Max players: 8")
            await players.match_players("Total of 1 in the game")
            self.assertEqual(await players.count(), (1, 8))
        finally:
            await players.stop()


class SevenDaysActivityTests(unittest.IsolatedAsyncioTestCase):
    async def test_shutdown_cancels_all_pollers_before_waiting_for_cleanup(self) -> None:
        app = _SevenDaysActivityAppStub(_RecordingActivityManager())
        activities = SevenDaysActivities(cast(SevenDays, app))
        started = (asyncio.Event(), asyncio.Event())
        cancelled = (asyncio.Event(), asyncio.Event())

        async def worker(index: int) -> None:
            started[index].set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled[index].set()
                await cancelled[1 - index].wait()

        activities.time_provider.task_funcs = (partial(worker, 0), partial(worker, 1))
        await activities.start()
        async with asyncio.timeout(2):
            await asyncio.gather(*(event.wait() for event in started))
            await activities.stop()
        self.assertTrue(all(event.is_set() for event in cancelled))
        self.assertEqual(activities.tasks, set())
    async def test_sevendays_activities_track_started_tasks_and_deregister_provider(self) -> None:
        activity_manager = _RecordingActivityManager()

        async def background_worker() -> Never:
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

        app = _SevenDaysActivityAppStub(activity_manager)
        activities = SevenDaysActivities(cast(Any, app))
        provider = activities.providers[0]
        provider.task_funcs = [background_worker]

        await activities.start()

        self.assertEqual(activity_manager.registered, [provider])
        self.assertEqual(len(activities.tasks), 1)

        await activities.stop()

        self.assertEqual(activity_manager.deregistered, [provider])
        self.assertEqual(activities.tasks, set())

    def test_outbound_formatter_uses_percent_encoded_public_urls_for_attachments(self) -> None:
        payload = SimpleNamespace(
            urls=set(),
            files={Fileish("/tmp/cat pic.png", "cat pic.png")},
            reference_kind=RelayMessageReferenceKind.NONE,
        )

        with patch(
            "_discord.Utilities.linkify",
            return_value=("https://public.example/uploads/cat%20pic.png", Path("/tmp/cat pic.png")),
        ):
            formatted = OutboundRelayFormatter.format_payload(
                cast(Any, payload),
                RelayOutboundFormatOptions(base_content="look"),
            )

        self.assertEqual(formatted, "look https://public.example/uploads/cat%20pic.png")

    def test_linkify_percent_encodes_attachment_file_names(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "cat pic.png"
            source.write_text("meow", encoding="utf-8")
            upload_dir = root / "uploads"
            upload_dir.mkdir()

            with (
                patch.object(config, "DIR_UPLOAD", upload_dir),
                patch.object(config, "PUBLIC_UPLOADS_BASE_URL", "https://public.example/uploads/"),
            ):
                link, uploaded = Utilities.linkify(source)

        self.assertEqual(link, "https://public.example/uploads/cat%20pic.png")
        self.assertEqual(uploaded, source)

    def test_outbound_formatter_prefixes_reply_indicator(self) -> None:
        payload = SimpleNamespace(
            urls=set(),
            files=set(),
            reference_kind=RelayMessageReferenceKind.REPLY,
        )

        formatted = OutboundRelayFormatter.format_payload(
            cast(Any, payload),
            RelayOutboundFormatOptions(
                base_content="look",
                reference_renderer=lambda kind: "reply;" if kind is RelayMessageReferenceKind.REPLY else None,
            ),
        )

        self.assertEqual(formatted, "reply; look")

    async def test_receiver_appends_public_urls_for_attachments(self) -> None:
        app = SimpleNamespace(_relay=SimpleNamespace(send=AsyncMock()))
        receiver = Receiver(cast(Any, app))
        payload = SimpleNamespace(
            alias="Erin",
            content_demojised="look",
            urls=set(),
            files={Fileish("/tmp/cat.png", "cat.png")},
            reference_kind=RelayMessageReferenceKind.NONE,
        )

        with patch(
            "_discord.Utilities.linkify", return_value=("https://public.example/uploads/cat.png", Path("/tmp/cat.png"))
        ):
            await receiver.send(cast(Any, payload))

        sent_command = app._relay.send.await_args.args[0]
        self.assertEqual(sent_command, 'say "Erin: look https://public.example/uploads/cat.png"')

    async def test_receiver_prefixes_forward_indicator(self) -> None:
        app = SimpleNamespace(_relay=SimpleNamespace(send=AsyncMock()))
        receiver = Receiver(cast(Any, app))
        payload = SimpleNamespace(
            alias="Erin",
            content_demojised="look",
            urls=set(),
            files=set(),
            reference_kind=RelayMessageReferenceKind.FORWARD,
        )

        await receiver.send(cast(Any, payload))

        sent_command = app._relay.send.await_args.args[0]
        self.assertEqual(sent_command, 'say "Erin: forwarded; look"')

    async def test_receiver_quotes_embedded_double_quotes(self) -> None:
        app = SimpleNamespace(_relay=SimpleNamespace(send=AsyncMock()))
        receiver = Receiver(cast(Any, app))
        payload = SimpleNamespace(
            alias='Erin "Admin"',
            content_demojised='say "hi"',
            urls=set(),
            files=set(),
            reference_kind=RelayMessageReferenceKind.NONE,
        )

        await receiver.send(cast(Any, payload))

        sent_command = app._relay.send.await_args.args[0]
        self.assertEqual(sent_command, 'say "Erin \'Admin\': say \'hi\'"')


class SevenDaysRelayMatcherTests(unittest.IsolatedAsyncioTestCase):
    async def test_version_reports_preserve_known_builds_until_a_new_version_is_reported(self) -> None:
        for current, line, expected in (
            (None, "INF GamePref.GameVersion = V 2.6", AppVersion(main="2.6")),
            (AppVersion(main="2.5", build=9), "INF GamePref.GameVersion = V 2.6", AppVersion(main="2.6")),
            (
                AppVersion(main="2.6", build=14),
                "INF GamePref.GameVersion = V 2.6",
                AppVersion(main="2.6", build=14),
            ),
            (
                AppVersion(main="3.0", build=259),
                "INF GamePref.GameVersion = V 3.0",
                AppVersion(main="3.0", build=259),
            ),
            (
                AppVersion(main="2.6", build=14),
                "INF Version: V 2.6 (b15) Compatibility Version: V 2.6",
                AppVersion(main="2.6", build=15),
            ),
        ):
            with self.subTest(current=current, line=line), TemporaryDirectory() as temp:
                root = Path(temp)
                app = cast(SevenDays, object.__new__(SevenDays))
                app.cfg = App_Config(
                    name="sevendays_demo", instance_key="demo", directory=root, apps_dir=root,
                    scope="sevendays", version=current,
                )
                app._tail_matchers = set()
                app._console_response_matchers = set()
                app._console_response_resetters = set()
                app._instance_config_change_handler = None
                matcher = Matchers(app)

                await matcher.match_version(line)

                self.assertEqual(app.cfg.version, expected)

    async def test_match_death_relays_player_death(self) -> None:
        app = cast(Any, object.__new__(SevenDays))
        app.name = "sevendays_demo"
        app.scope = "sevendays"
        app.cfg = SimpleNamespace(relay_notice_player_death=True)
        app._tail_matchers = set()
        app._console_response_matchers = set()
        app._console_response_resetters = set()
        app._server_ready = asyncio.Event()
        matcher = Matchers(app)

        with patch("apps.sevendays.DC_Relay.add") as add_mock:
            await matcher.match_death("2026-05-27T22:07:40 8405.351 INF GMSG: Player 'asdblackmea' died")

        add_mock.assert_called_once()
        relayed_message = add_mock.call_args.args[0]
        self.assertEqual(relayed_message.player, "asdblackmea")
        self.assertEqual(relayed_message.content, "asdblackmea died")

    async def test_match_ready_sets_server_ready_event(self) -> None:
        app = cast(Any, object.__new__(SevenDays))
        app.name = "sevendays_demo"
        app.scope = "sevendays"
        app._tail_matchers = set()
        app._console_response_matchers = set()
        app._console_response_resetters = set()
        app._server_ready = asyncio.Event()
        app._startup_error = None
        matcher = Matchers(app)
        matcher.reset_startup(SevenDaysPlatformConfig.parse("platform=Steam\ncrossplatform=NONE\n"))

        await matcher.match_ready("2026-05-23T11:19:12 8.590 INF StartAsServer")
        self.assertFalse(app._server_ready.is_set())
        await matcher.match_ready("2026-05-23T11:19:52 48.590 INF StartGame done")
        self.assertFalse(app._server_ready.is_set())
        await matcher.match_ready("INF [Steamworks.NET] GameServer.LogOn successful")

        self.assertTrue(app._server_ready.is_set())

    async def test_start_waits_for_ready_signal_before_marking_app_running(self) -> None:
        app = cast(Any, object.__new__(SevenDays))
        app._profile_storage_lock = Lock()
        app._maintenance_lock = asyncio.Lock()
        app.name = "sevendays_demo"
        app.directory = Path("/tmp/sevendays_demo")
        app.server_log = None
        app.file_stdout = Path("/tmp/sevendays_stdout.log")
        app.process = SimpleNamespace(stdout=object())
        app._server_ready = asyncio.Event()
        app._telnet_startup_error = None
        app._tail_matchers = {AsyncMock()}
        app._console_response_matchers = {AsyncMock()}
        app._console_response_resetters = set()
        app._std_launch = AsyncMock()
        app._configure_telnet_client = AsyncMock()
        app._prepare_startup_platform_config = AsyncMock()
        app.check_running = lambda: True
        relay_reader = object()
        app._relay = SimpleNamespace(
            setup=AsyncMock(return_value=relay_reader),
            connected_event=asyncio.Event(),
        )
        call_order: list[str] = []

        async def wait_for_ready_event(*args: object, **kwargs: object) -> None:
            self.assertFalse(app._running)
            self.assertEqual(args, (app._server_ready,))
            self.assertEqual(kwargs["timeout_seconds"], 900.0)
            self.assertEqual(kwargs["ready_label"], "server readiness")
            self.assertTrue(callable(kwargs["failure_reason"]))
            call_order.append("ready")

        async def start_players(*, save: Path | None, read_telnet: bool) -> None:
            self.assertIsNone(save)
            self.assertFalse(read_telnet)
            call_order.append("players")

        async def start_activities() -> None:
            call_order.append("activities")

        app.wait_for_ready_event = wait_for_ready_event
        app._players = SimpleNamespace(start=AsyncMock(side_effect=start_players))
        app._activities = SimpleNamespace(start=AsyncMock(side_effect=start_activities))
        app._running = False
        app.cfg = SimpleNamespace(join_port=26900)

        tailer = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
        with (
            patch("apps.sevendays.Tailer", return_value=tailer) as tailer_cls,
            patch("apps.sevendays._discover_sevendays_runtime_log", new=AsyncMock(return_value=None)),
        ):
            result = await SevenDays.start(app)

        self.assertTrue(result)
        self.assertTrue(app._running)
        self.assertEqual(call_order, ["ready", "players", "activities"])
        app._std_launch.assert_awaited_once()
        app._relay.setup.assert_awaited_once()
        tailer.start.assert_awaited_once_with(app._tail_matchers | app._console_response_matchers)
        tailer_cls.assert_called_once()
        tailer_args = tailer_cls.call_args.args
        self.assertEqual(tailer_args[1:], (relay_reader, app.file_stdout))

    async def test_start_retains_launch_log_and_save_when_settings_change_during_startup(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            serverconfig_path = root / "serverconfig.xml"
            serverconfig_path.write_text(
                '<ServerSettings><property name="GameWorld" value="Kotavu County" />'
                '<property name="GameName" value="The Leg" /></ServerSettings>', encoding="utf-8",
            )
            log_dir = root / "7DaysToDieServer_Data"
            log_dir.mkdir(parents=True)
            older_runtime_log = log_dir / "output_log__2026-06-17__02-27-35.txt"
            older_runtime_log.write_text("old\n", encoding="utf-8")
            runtime_log = log_dir / "output_log__2026-06-17__03-27-35.txt"
            app = cast(Any, object.__new__(SevenDays))
            app._profile_storage_lock = Lock()
            app._maintenance_lock = asyncio.Lock()
            app.name = "sevendays_demo"
            app.directory = root
            app.server_log = None
            app.file_stdout = root / "stdout.log"
            app.process = SimpleNamespace(stdout=object())
            app._server_ready = asyncio.Event()
            app._telnet_startup_error = None
            app._tail_matchers = {AsyncMock()}
            app._console_response_matchers = {AsyncMock()}
            app._console_response_resetters = set()
            app._std_launch = AsyncMock(
                side_effect=lambda: runtime_log.write_text("INF Version: V 2.0 (b1)\n", encoding="utf-8")
            )
            app.check_running = lambda: True
            app._configure_telnet_client = AsyncMock()
            app._prepare_startup_platform_config = AsyncMock()
            app._relay = SimpleNamespace(
                setup=AsyncMock(return_value=object()),
                connected_event=asyncio.Event(),
            )
            def select_next_save(*_args: object, **_kwargs: object) -> None:
                serverconfig_path.write_text(
                    serverconfig_path.read_text(encoding="utf-8").replace('value="The Leg"', 'value="Next Save"'),
                    encoding="utf-8",
                )

            app.wait_for_ready_event = AsyncMock(side_effect=select_next_save)
            app._players = SimpleNamespace(start=AsyncMock())
            app._activities = SimpleNamespace(start=AsyncMock())
            app._running = False
            app.cfg = SimpleNamespace(join_port=26900)

            tailer = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
            with (
                patch("apps.sevendays.Tailer", return_value=tailer) as tailer_cls,
                patch("apps.sevendays.File_Utils.link") as link_mock,
            ):
                result = await SevenDays.start(app)
            redirected_config = serverconfig_path.read_text(encoding="utf-8")

        self.assertTrue(result)
        tailer_cls.assert_called_once()
        tailer.start.assert_awaited_once_with(app._tail_matchers)
        self.assertEqual(tailer_cls.call_args.args[1:], (runtime_log, app.file_stdout))
        app._players.start.assert_awaited_once_with(
            save=root / "userdata" / "Saves" / "Kotavu County" / "The Leg", read_telnet=True,
        )
        link_mock.assert_called_once_with(runtime_log, app.file_stdout.with_name(runtime_log.name))
        self.assertIn(f'name="UserDataFolder" value="{(root / "userdata").as_posix()}"', redirected_config)
        self.assertIn('name="ServerPort" value="26900"', redirected_config)

    async def test_start_rejects_telnet_bind_failure_and_terminates_process(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime_log = root / "output_log__2026-06-27__06-40-00.txt"
            app = cast(Any, object.__new__(SevenDays))
            app._profile_storage_lock = Lock()
            app._maintenance_lock = asyncio.Lock()
            app.name = "sevendays_demo"
            app.directory = root
            app.server_log = None
            app.file_stdout = root / "stdout.log"
            app._server_ready = asyncio.Event()
            app._telnet_startup_error = None
            app._tail_matchers = set()
            app._console_response_matchers = set()
            app._console_response_resetters = set()
            app._configure_telnet_client = AsyncMock()
            app._prepare_startup_platform_config = AsyncMock()
            app._std_launch = AsyncMock(
                side_effect=lambda: runtime_log.write_text("INF StartAsServer\n", encoding="utf-8")
            )
            app.check_running = lambda: True
            app._relay = SimpleNamespace(setup=AsyncMock(), teardown=AsyncMock())
            app._players = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
            app._activities = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
            app._running = False
            app._terminate = AsyncMock()

            async def record_telnet_failure(*_args: object, **_kwargs: object) -> None:
                app._telnet_startup_error = "INF Error in Telnet.ctor: Address already in use"

            app.wait_for_ready_event = AsyncMock(side_effect=record_telnet_failure)
            tailer = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
            with (
                patch("apps.sevendays.Tailer", return_value=tailer),
                patch("apps.sevendays.File_Utils.link"),
            ):
                with self.assertRaisesRegex(RuntimeError, "Telnet failed to start"):
                    await SevenDays.start(app)

        app._relay.setup.assert_not_awaited()
        app._relay.teardown.assert_awaited_once()
        app._terminate.assert_awaited_once()

    async def test_discover_runtime_log_waits_for_delayed_timestamped_log(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_dir = root / "7DaysToDieServer_Data"
            log_dir.mkdir(parents=True)
            older_runtime_log = log_dir / "output_log__2026-06-17__02-27-35.txt"
            older_runtime_log.write_text("old\n", encoding="utf-8")
            runtime_log = log_dir / "output_log__2026-06-17__03-27-35.txt"

            async def create_runtime_log(_seconds: float) -> None:
                runtime_log.write_text("INF Version: V 2.0 (b1)\n", encoding="utf-8")

            with patch("apps.sevendays.asyncio.sleep", new=AsyncMock(side_effect=create_runtime_log)):
                discovered = await _discover_sevendays_runtime_log(
                    directory=root,
                    server_log=None,
                    previous_timestamped_logs={older_runtime_log},
                    check_running=lambda: True,
                    timeout_seconds=1.0,
                    poll_seconds=0.0,
                )

        self.assertEqual(discovered, runtime_log)

    async def test_discover_runtime_log_uses_changed_static_log(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime_log = root / "server_stdout.log"
            runtime_log.write_text("old\n", encoding="utf-8")
            previous_signature = runtime_log.stat()
            baseline = {
                runtime_log: (
                    previous_signature.st_dev,
                    previous_signature.st_ino,
                    previous_signature.st_mtime_ns,
                    previous_signature.st_size,
                )
            }

            runtime_log.write_text("current runtime output\n", encoding="utf-8")
            discovered = await _discover_sevendays_runtime_log(
                directory=root,
                server_log=runtime_log,
                previous_log_signatures=baseline,
                check_running=lambda: True,
                timeout_seconds=0.0,
                poll_seconds=0.0,
            )

        self.assertEqual(discovered, runtime_log)

    async def test_discover_runtime_log_does_not_reuse_previous_timestamped_log(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime_log = root / "7DaysToDieServer_Data" / "output_log__2026-06-17__02-27-35.txt"
            runtime_log.parent.mkdir(parents=True)
            runtime_log.write_text("INF Version: V 2.0 (b1)\n", encoding="utf-8")

            discovered = await _discover_sevendays_runtime_log(
                directory=root,
                server_log=None,
                previous_timestamped_logs={runtime_log},
                check_running=lambda: True,
                timeout_seconds=0.0,
                poll_seconds=0.0,
            )

        self.assertIsNone(discovered)

    async def test_stop_terminates_when_telnet_send_and_polling_cleanup_fail(self) -> None:
        app = cast(Any, object.__new__(SevenDays))
        app.name = "sevendays_demo"
        app._running = True
        app._relay = SimpleNamespace(
            send=AsyncMock(side_effect=BrokenPipeError("closed")),
            teardown=AsyncMock(),
        )
        app._players = SimpleNamespace(stop=AsyncMock(side_effect=RuntimeError("poll failed")))
        app._activities = SimpleNamespace(stop=AsyncMock())
        app._tail = SimpleNamespace(stop=AsyncMock())
        app._terminate = AsyncMock()

        result = await SevenDays.stop(app)

        self.assertTrue(result)
        app._activities.stop.assert_awaited_once()
        app._tail.stop.assert_awaited_once()
        app._relay.teardown.assert_awaited_once()
        app._terminate.assert_awaited_once()

    async def test_kill_terminates_when_polling_cleanup_fails(self) -> None:
        app = cast(Any, object.__new__(SevenDays))
        app.name = "sevendays_demo"
        app._running = True
        app._relay = SimpleNamespace(teardown=AsyncMock())
        app._players = SimpleNamespace(stop=AsyncMock(side_effect=RuntimeError("poll failed")))
        app._activities = SimpleNamespace(stop=AsyncMock())
        app._tail = None
        app._terminate = AsyncMock()

        result = await SevenDays.kill(app)

        self.assertTrue(result)
        app._activities.stop.assert_awaited_once()
        app._relay.teardown.assert_awaited_once()
        app._terminate.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
