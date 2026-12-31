import asyncio
import json
import os
import signal
import subprocess
import tarfile
import threading
import unittest
import zipfile
from collections.abc import AsyncIterator, Callable
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, call, patch

from modmux.models import ModID, Provider

from _discord import App_Bound
from apps._app import AppVersionSource
from apps._config import (
    App_Config,
    AppVersion,
    FactorioUpdateBranch,
    FactorioUpdateConfig,
    KnownModPageProvider,
    Mod_Config,
)
from apps._console import ConsoleResponseSource, execute_console_action
from apps._generation_models import normalise_factorio_map_exchange_string
from apps._mod import Mod_Manager
from apps._platform import AppPlatform, LINUX_ARM64, LINUX_X86_64
from apps._rcon import RconClient
from apps._release_cache import ReleaseCache
from apps._tailer import Tailer
from apps._updater import UpdateGuard
from apps._update_models import (
    AppUpdateBranchState,
    AppUpdateOperationKind,
    AppUpdateProviderKind,
    AppUpdateState,
    UpdateBranchConflict,
)
from apps.factorio import (
    Factorio,
    Factorio_Updater,
    FactorioActivities,
    FactorioActivitySnapshot,
    FactorioEvolution,
    FactorioMapAge,
    FactorioModMetadata,
    FactorioSurfaceEvolution,
    Matchers,
    Mod_Factorio,
    Players,
    Provider_FactorioEvolution,
    Provider_FactorioMapAge,
    Receiver,
    _factorio_latest_headless_versions,
    _parse_factorio_bridge_evolution_snapshot,
    _parse_factorio_evolution,
    _parse_factorio_map_age,
    _parse_factorio_surface_evolutions,
    detect_factorio_version,
    ensure_factorio_config_files,
    factorio_config_path,
    factorio_mod_settings_path,
)
from apps.factorio.generation import generation_state
from apps.factorio.map_exchange import MapSnapshot
from apps.factorio.releases import (
    _ensure_factorio_binary_executable,
    _factorio_download_archive_path,
    require_factorio_release,
)
from checks.factorio_helpers import factorio_app
from checks.update_helpers import reviewed_target, start_update


async def _run_blocking_directly(
    func: Callable[..., object],
    *args: object,
    **kwargs: object,
) -> object:
    return func(*args, **kwargs)


def _write_factorio_metadata(directory: Path, version: str = "2.0.67") -> None:
    metadata = directory / "data/base/info.json"
    metadata.parent.mkdir(parents=True, exist_ok=True)
    metadata.write_text(json.dumps({"version": version}), encoding="utf-8")


class _FakeFactorioUpdateApp:
    def __init__(self, temp_path: Path) -> None:
        self.friendly = "Factorio Alpha"
        self.scope = "factorio"
        self.directory = temp_path
        self.update_guard = UpdateGuard(temp_path)
        self.dir_log = temp_path / "logs"
        self.dir_log.mkdir(parents=True, exist_ok=True)
        self.mods = None
        self.cfg = App_Config(
            name="factorio_alpha",
            instance_key="alpha",
            friendly_name=self.friendly,
            directory=temp_path,
            apps_dir=temp_path,
            scope="factorio",
        )
        self.persisted = 0
        self.applied_versions: list[AppVersion | str | None] = []
        self.running = False

    def persist_instance_config_overrides(self) -> None:
        self.persisted += 1

    def apply_version(self, version: AppVersion | str | None, *, persist: bool) -> bool:
        self.applied_versions.append(version)
        return bool(persist or version is not None)

    def check_running(self) -> bool:
        return self.running

    def detect_installed_version(self) -> AppVersion | None:
        return None


class FactorioVersionDetectionTests(unittest.TestCase):
    def test_map_exchange_string_normalisation_removes_export_line_wraps(self) -> None:
        self.assertEqual(
            normalise_factorio_map_exchange_string(">>>eA==\n<<<"),
            ">>>eA==<<<",
        )

    def test_map_exchange_string_normalisation_rejects_invalid_markers(self) -> None:
        with self.assertRaisesRegex(ValueError, "start"):
            normalise_factorio_map_exchange_string("eA==")

    def test_generation_state_reports_space_age_and_json_settings(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            map_gen_path = directory / "data" / "map-gen-settings.json"
            map_gen_path.parent.mkdir(parents=True)
            map_gen_path.write_text(
                json.dumps({"seed": 12345, "autoplace_controls": {"tungsten_ore": {"size": 2}}}),
                encoding="utf-8",
            )
            (directory / "data" / "map-settings.json").write_text(
                json.dumps(
                    {
                        "difficulty_settings": {"technology_price_multiplier": 2},
                        "asteroids": {"spawning_rate": 0.5},
                    }
                ),
                encoding="utf-8",
            )
            (directory / "data" / "space-age").mkdir()
            mod_list_path = directory / "mods" / "mod-list.json"
            mod_list_path.parent.mkdir()
            mod_list_path.write_text(json.dumps({"mods": [{"name": "space-age", "enabled": True}]}), encoding="utf-8")
            app = object.__new__(Factorio)
            app.name = "factorio_alpha"
            app.friendly = "Factorio Alpha"
            app.directory = directory
            app.process = None

            state = generation_state(app)

        self.assertTrue(state.space_age_enabled)
        self.assertFalse(state.map_exchange_available)
        self.assertFalse(state.running_world_mapgen_available)
        self.assertIsNone(state.load_error)
        assert state.form is not None
        self.assertEqual(state.form.numbers["seed"].value, 12345)
        self.assertEqual(state.form.controls["tungsten_ore"].values["size"], 2)
        self.assertEqual(state.form.numbers["difficulty_settings.technology_price_multiplier"].value, 2)
        self.assertEqual(state.form.numbers["asteroids.spawning_rate"].value, 0.5)

    @patch.object(Factorio, "yuki_bridge_enabled", True)
    def test_running_map_exchange_string_uses_yuki_bridge_mapgen_snapshot(self) -> None:
        app = object.__new__(Factorio)
        app.friendly = "Factorio Alpha"
        app.check_running = lambda: True
        app._bridge_map_snapshot = MapSnapshot(map_exchange_string=">>>eA==<<<")

        map_exchange_string = asyncio.run(app.running_map_exchange_string())

        self.assertTrue(app.running_map_exchange_available)
        self.assertEqual(map_exchange_string, ">>>eA==<<<")

    @patch.object(Factorio, "yuki_bridge_enabled", True)
    def test_running_map_exchange_string_requires_bridge_snapshot(self) -> None:
        app = object.__new__(Factorio)
        app.friendly = "Factorio Alpha"
        app.check_running = lambda: True
        app._bridge_map_snapshot = None

        self.assertFalse(app.running_map_exchange_available)
        with self.assertRaisesRegex(RuntimeError, "has not received a map generation snapshot"):
            asyncio.run(app.running_map_exchange_string())

    def test_running_map_exchange_string_requires_yuki_bridge(self) -> None:
        app = object.__new__(Factorio)
        app.friendly = "Factorio Alpha"
        app.check_running = lambda: True
        app.mods = None

        with self.assertRaisesRegex(RuntimeError, "requires yuki-bridge 1.2.0"):
            asyncio.run(app.running_map_exchange_string())

    def test_selected_save_changes_the_generated_start_command(self) -> None:
        app = object.__new__(Factorio)
        with patch("apps.factorio.config.env_opt", return_value='"secret"'), patch.object(AppPlatform, "current", return_value=LINUX_X86_64):
            command = app._factorio_start_command(
                Path("/srv/factorio/data/server-settings.json"),
                save_file="Alpha.zip",
                game_port=34197,
            )

        self.assertEqual(
            command[:3],
            ["bin/x64/factorio", "--start-server", "saves/Alpha.zip"],
        )
        self.assertIn("--port", command)
        self.assertIn("34197", command)
        self.assertEqual(command[command.index("--rcon-password") + 1], "secret")

    def test_arm_server_and_fresh_world_commands_use_the_arm_binary(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = object.__new__(Factorio)
            app.directory = root
            app.friendly = "ARM Factorio"
            commands: list[list[str]] = []

            async def create_world(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
                commands.append(command)
                (root / command[2]).write_bytes(b"fresh world")
                return subprocess.CompletedProcess(command, 0)

            with (
                patch.object(AppPlatform, "current", return_value=LINUX_ARM64),
                patch("apps.factorio.config.env_req", return_value="secret"),
                patch("apps.factorio.run_factorio_command", new=AsyncMock(side_effect=create_world)),
            ):
                command = app._factorio_start_command(root / "settings.json", save_file="ARM.zip", game_port=34197)
                asyncio.run(app._create_fresh_world("ARM.zip"))

            self.assertEqual(command[:3], ["bin/arm64/factorio", "--start-server", "saves/ARM.zip"])
            self.assertEqual(commands[0][:2], ["bin/arm64/factorio", "--create"])
            self.assertEqual(Path(commands[0][2]).name, "ARM.zip")
            self.assertTrue((root / "saves/ARM.zip").is_file())

    def test_create_fresh_world_generates_selected_save_with_map_settings(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = object.__new__(Factorio)
            app.directory = root
            app.friendly = "Factorio Alpha"

            async def run_create(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
                self.assertEqual(command[:2], ["bin/x64/factorio", "--create"])
                self.assertEqual(Path(command[2]).name, "Orbit.zip")
                self.assertIn("--map-gen-settings", command)
                self.assertIn("--map-settings", command)
                self.assertEqual(kwargs["directory"], root)
                (root / "saves").mkdir(exist_ok=True)
                (root / command[2]).write_bytes(b"fresh world")
                return subprocess.CompletedProcess(command, 0)

            with patch("apps.factorio.run_factorio_command", new=AsyncMock(side_effect=run_create)), patch.object(AppPlatform, "current", return_value=LINUX_X86_64):
                asyncio.run(app._create_fresh_world("Orbit.zip"))

            self.assertTrue((root / "saves" / "Orbit.zip").is_file())

    def test_detect_description_reads_info_json_from_factorio_archive(self) -> None:
        with TemporaryDirectory() as temp_dir:
            mods_dir = Path(temp_dir)
            archive_path = mods_dir / "example_1.0.0.zip"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr(
                    "example_1.0.0/info.json",
                    json.dumps(
                        {
                            "name": "example",
                            "version": "1.0.0",
                            "title": "Example Mod",
                            "description": "Adds example logistics helpers.",
                        }
                    ),
                )
            mod = Mod_Factorio(Mod_Config(name=archive_path.name, directory=mods_dir))

            mod.sync_metadata()

        self.assertEqual(mod.description, "Adds example logistics helpers.")

    def test_delete_save_file_removes_save_archive(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            saves_dir = root / "saves"
            save_path = saves_dir / "alpha.zip"
            saves_dir.mkdir()
            save_path.write_bytes(b"save-data")
            app = object.__new__(Factorio)
            app.directory = root
            app.check_running = lambda: False

            deleted = app.delete_save_file(file_id="saves/alpha.zip")

            self.assertEqual(deleted.id, "saves/alpha.zip")
            self.assertFalse(save_path.exists())

    def test_ensure_factorio_config_files_copies_missing_examples(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            data_dir = directory / "data"
            data_dir.mkdir()
            for filename in ("server-settings", "map-settings", "map-gen-settings"):
                (data_dir / f"{filename}.example.json").write_text(
                    json.dumps({"source": filename}),
                    encoding="utf-8",
                )

            copied = ensure_factorio_config_files(directory)

            self.assertEqual(
                tuple(path.name for path in copied),
                ("server-settings.json", "map-settings.json", "map-gen-settings.json"),
            )
            self.assertEqual(
                json.loads(factorio_config_path(directory, "map-gen-settings.json").read_text(encoding="utf-8")),
                {"source": "map-gen-settings"},
            )

    def test_ensure_factorio_config_files_does_not_overwrite_existing_config(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            data_dir = directory / "data"
            data_dir.mkdir()
            config_path = data_dir / "server-settings.json"
            config_path.write_text(json.dumps({"source": "custom"}), encoding="utf-8")
            (data_dir / "server-settings.example.json").write_text(
                json.dumps({"source": "example"}),
                encoding="utf-8",
            )

            copied = ensure_factorio_config_files(directory)

            self.assertNotIn(config_path, copied)
            self.assertEqual(json.loads(config_path.read_text(encoding="utf-8")), {"source": "custom"})

    def test_factorio_mod_settings_path_uses_mods_directory(self) -> None:
        self.assertEqual(
            factorio_mod_settings_path(Path("/srv/factorio")),
            Path("/srv/factorio/mods/mod-settings.dat"),
        )

    def test_factorio_exposes_curated_console_actions(self) -> None:
        app = factorio_app(Path("."))
        actions = app.console_actions

        self.assertEqual(
            tuple(action.key for action in actions),
            (
                "admins",
                "seed",
                "time",
                "perf_avg_frames",
                "shout",
                "raw_command",
                "server_save",
                "promote",
                "demote",
                "kick",
                "cheat",
                "command",
                "silent_command",
            ),
        )
        self.assertTrue(app.rcon_requires_online_players_enabled)
        self.assertEqual(actions[0].label, "List Admins")
        self.assertEqual(actions[0].power_level.name, "user")
        self.assertEqual(actions[5].label, "Run Command")
        self.assertEqual(actions[5].power_level.name, "sudo")

    def test_console_actions_send_rcon_commands_without_checking_player_count(self) -> None:
        cases: tuple[tuple[str, str | None, str], ...] = (
            ("raw_command", "/help", "/help"),
            ("admins", None, "/admins"),
            ("promote", "Alice", "/promote Alice"),
            ("demote", "Alice", "/demote Alice"),
            ("kick", "Alice griefing", "/kick Alice griefing"),
            ("seed", None, "/seed"),
            ("time", None, "/time"),
            ("perf_avg_frames", "10", "/perf-avg-frames 10"),
            ("server_save", None, "/server-save"),
            ("shout", "Hello factory", "/shout Hello factory"),
            ("cheat", "off", "/cheat off"),
            ("command", "game.print('hi')", "/command game.print('hi')"),
            ("silent_command", "game.print('hi')", "/silent-command game.print('hi')"),
        )
        app = factorio_app(Path("."))
        actions = {action.key: action for action in app.console_actions}
        for action_key, raw_value, expected_command in cases:
            for players in (0, 1):
                with self.subTest(action_key=action_key, players=players):
                    output = f"Response to {expected_command}"
                    send = AsyncMock(return_value=output)
                    player_count = AsyncMock(return_value=(players, 20))
                    app._relay = MagicMock(send=send)
                    app.player_count = player_count
                    result = asyncio.run(execute_console_action(
                        app=app,
                        is_running=lambda: True,
                        action=actions[action_key],
                        raw_value=raw_value,
                    ))

                    send.assert_awaited_once_with(expected_command)
                    player_count.assert_not_awaited()
                    self.assertEqual(result.source, ConsoleResponseSource.RCON)
                    self.assertEqual(result.text, output)

    def test_detect_factorio_version_from_base_info_json(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            info_path = root / "data" / "base" / "info.json"
            info_path.parent.mkdir(parents=True)
            info_path.write_text(json.dumps({"name": "base", "version": "2.0.72"}), encoding="utf-8")

            version = detect_factorio_version(directory=root)

        self.assertEqual(version, AppVersion(main="2.0.72"))

    def test_detect_factorio_version_falls_back_to_local_log(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "factorio-current.log").write_text(
                "   0.000 2025-01-01 00:00:00; Factorio 1.1.107 (build 12345, linux64, headless)\n",
                encoding="utf-8",
            )

            version = detect_factorio_version(directory=root)
            with self.assertRaisesRegex(RuntimeError, "does not match requested version"):
                require_factorio_release(root, "1.1.107")

        self.assertEqual(version, AppVersion(main="1.1.107"))

    def test_factorio_version_source_uses_installed_files(self) -> None:
        app = object.__new__(Factorio)

        self.assertIs(app.version_source, AppVersionSource.INSTALLED_FILES)

    def test_manager_ignores_factorio_metadata_files_and_uses_mod_list_state(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            apps_dir = root / "apps"
            app_dir = apps_dir / "factorio"
            mods_dir = app_dir / "mods"
            mods_dir.mkdir(parents=True)
            self._write_factorio_mod_archive(mods_dir / "example_1.0.0.zip", mod_name="example")
            (mods_dir / "mod-settings.dat").write_bytes(b"\x00")
            (mods_dir / "mod-list.json").write_text(
                json.dumps({"mods": [{"name": "example", "enabled": False}]}, indent=4),
                encoding="utf-8",
            )
            app_cfg = App_Config(
                name="factorio_alpha",
                instance_key="alpha",
                friendly_name="Factorio",
                directory=app_dir,
                apps_dir=apps_dir,
                mods_dir=mods_dir,
                join_host="127.0.0.1",
                scope="factorio",
            )
            Mod_Manager._instances.clear()
            manager = Mod_Manager(app_cfg, mod_cls=Mod_Factorio, db_path=root / "mods.jsonl")

            try:
                asyncio.run(manager.reload_mods())
            finally:
                Mod_Manager._instances.clear()

            self.assertEqual(manager.list_names(), ["example_1.0.0.zip"])
            self.assertFalse(manager.get("example_1.0.0.zip").cfg.enabled)
            self.assertEqual(manager.get("example_1.0.0.zip").cfg.version, "1.0.0")

    def test_toggle_updates_factorio_mod_list_without_renaming_archive(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            mods_dir = root / "mods"
            mods_dir.mkdir()
            archive_path = mods_dir / "example_1.0.0.zip"
            self._write_factorio_mod_archive(archive_path, mod_name="example")
            mod_list_path = mods_dir / "mod-list.json"
            mod_list_path.write_text(
                json.dumps({"mods": [{"name": "example", "enabled": True}]}, indent=4),
                encoding="utf-8",
            )
            mod = Mod_Factorio(Mod_Config(name=archive_path.name, directory=mods_dir))

            asyncio.run(mod.disable())

            payload = json.loads(mod_list_path.read_text(encoding="utf-8"))
            self.assertTrue(archive_path.exists())
            self.assertFalse((mods_dir / "example_1.0.0.disabled").exists())
            self.assertEqual(payload["mods"], [{"name": "example", "enabled": False}])
            self.assertFalse(mod.cfg.enabled)
            self.assertEqual(mod.detect_version(), "1.0.0")

    def test_detects_human_friendly_name_from_mod_id(self) -> None:
        mod = Mod_Factorio(Mod_Config(name="circuit-network-selector-wire-icons_1.0.0.zip", directory=Path(".")))

        mod.sync_metadata()

        self.assertEqual(mod.friendly, "Circuit Network Selector Wire Icons")

    def test_filename_fallback_preserves_id_and_only_reads_metadata_once_per_refresh(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod = Mod_Factorio(Mod_Config(name="example_mod.zip", directory=root))
            with patch("apps.factorio._factorio_mod_metadata_from_archive", return_value=None) as read:
                mod.sync_metadata()
                self.assertEqual(mod.factorio_mod_id, "example_mod")
                self.assertIsNone(mod.detect_version())
                read.assert_called_once()
            self._write_factorio_mod_archive(root / mod.name, mod_name="updated_mod")
            mod.sync_metadata()
            self.assertEqual(mod.factorio_mod_id, "updated_mod")

    def test_unpacked_mod_version_includes_the_patch_number(self) -> None:
        with TemporaryDirectory() as tmp:
            mod = Mod_Factorio(Mod_Config(name="example_mod_1.2.3", directory=Path(tmp)))
            mod.enabled_path.mkdir()
            self.assertEqual(mod.factorio_mod_id, "example_mod")
            self.assertEqual(mod.detect_version(), "1.2.3")

    def test_detects_title_version_and_mod_page_from_info_json(self) -> None:
        with TemporaryDirectory() as tmp:
            mods_dir = Path(tmp)
            archive_path = mods_dir / "example_9.9.9.zip"
            self._write_factorio_mod_archive(
                archive_path,
                mod_name="example",
                version="2.3.4",
                title="Example Mod",
                homepage="https://mods.factorio.com/mod/example?from=info",
            )
            mod = Mod_Factorio(Mod_Config(name=archive_path.name, directory=mods_dir))

            mod.sync_metadata()

        self.assertEqual(mod.version, "2.3.4")
        self.assertEqual(mod.friendly, "Example Mod")
        self.assertEqual(len(mod.cfg.mod_pages), 1)
        self.assertEqual(mod.cfg.mod_pages[0].name, KnownModPageProvider.FACTORIO_MODS.value)
        self.assertEqual(mod.cfg.mod_pages[0].url, "https://mods.factorio.com/mod/example")

    def test_uses_modmux_when_info_homepage_is_not_a_factorio_mod_page(self) -> None:
        with TemporaryDirectory() as tmp:
            mods_dir = Path(tmp)
            archive_path = mods_dir / "example_1.0.0.zip"
            self._write_factorio_mod_archive(
                archive_path,
                mod_name="example",
                homepage="https://example.com/example",
            )
            mod = Mod_Factorio(Mod_Config(name=archive_path.name, directory=mods_dir))
            mod.sync_metadata()
            client = MagicMock()
            client.get_mod = AsyncMock(
                return_value=SimpleNamespace(
                    slug="resolved-example",
                    id=ModID(provider=Provider.WUBE, id="resolved-example"),
                )
            )
            muxer_context = MagicMock()
            muxer_context.__aenter__ = AsyncMock(return_value=client)
            muxer_context.__aexit__ = AsyncMock(return_value=None)

            with patch("apps.factorio.Muxer", return_value=muxer_context):
                asyncio.run(Mod_Factorio.sync_external_metadata_batch((mod,)))

        client.get_mod.assert_awaited_once_with(
            Provider.WUBE,
            ModID(provider=Provider.WUBE, id="example"),
            author_resolution=False,
        )
        self.assertEqual(
            mod.cfg.mod_pages[0].url,
            "https://mods.factorio.com/mod/resolved-example",
        )

    def test_reload_removes_stale_factorio_metadata_entries_from_db(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            apps_dir = root / "apps"
            app_dir = apps_dir / "factorio"
            mods_dir = app_dir / "mods"
            mods_dir.mkdir(parents=True)
            self._write_factorio_mod_archive(mods_dir / "example_1.0.0.zip", mod_name="example")
            (mods_dir / "mod-settings.dat").write_bytes(b"\x00")
            (mods_dir / "mod-list.json").write_text(
                json.dumps({"mods": [{"name": "example", "enabled": True}]}, indent=4),
                encoding="utf-8",
            )
            db_path = root / "mods.jsonl"
            db_path.write_text(
                "\n".join(
                    (
                        json.dumps(
                            {
                                "name": "example_1.0.0.zip",
                                "directory": str(mods_dir),
                                "enabled": True,
                                "version": None,
                                "origin": "manual",
                                "coremod": False,
                                "download_block_reason": None,
                            }
                        ),
                        json.dumps(
                            {
                                "name": "mod-list.json",
                                "directory": str(mods_dir),
                                "enabled": True,
                                "version": None,
                                "origin": "manual",
                                "coremod": False,
                                "download_block_reason": None,
                            }
                        ),
                    )
                ),
                encoding="utf-8",
            )
            app_cfg = App_Config(
                name="factorio_alpha",
                instance_key="alpha",
                friendly_name="Factorio",
                directory=app_dir,
                apps_dir=apps_dir,
                mods_dir=mods_dir,
                join_host="127.0.0.1",
                scope="factorio",
            )
            Mod_Manager._instances.clear()
            manager = Mod_Manager(app_cfg, mod_cls=Mod_Factorio, db_path=db_path)

            try:
                asyncio.run(manager.reload_mods())
            finally:
                Mod_Manager._instances.clear()

            self.assertEqual(manager.list_names(), ["example_1.0.0.zip"])
            self.assertNotIn("mod-list.json", db_path.read_text(encoding="utf-8"))

    @staticmethod
    def _write_factorio_mod_archive(
        pointer: Path,
        *,
        mod_name: str,
        version: str = "1.0.0",
        title: str | None = None,
        homepage: str | None = None,
    ) -> None:
        payload: dict[str, str] = {
            "name": mod_name,
            "version": version,
            "homepage": homepage or f"https://mods.factorio.com/mod/{mod_name}",
        }
        if title is not None:
            payload["title"] = title
        with zipfile.ZipFile(pointer, "w") as archive:
            archive.writestr(f"{mod_name}_{version}/info.json", json.dumps(payload))


class FactorioUpdaterTests(unittest.TestCase):
    def test_headless_listing_is_shared_and_failed_refresh_can_retry_immediately(self) -> None:
        async def exercise(root: Path) -> None:
            first = Factorio_Updater(_FakeFactorioUpdateApp(root / "first"))
            second = Factorio_Updater(_FakeFactorioUpdateApp(root / "second"))
            _write_factorio_metadata(first.app.directory, "2.0.66")
            _write_factorio_metadata(second.app.directory, "2.0.68")
            releases = {FactorioUpdateBranch.STABLE: (2, 0, 67)}
            latest = {FactorioUpdateBranch.STABLE: (2, 0, 68)}
            with (
                patch.object(Factorio_Updater, "_release_cache", ReleaseCache[tuple[AppUpdateBranchState, ...]]()),
                patch.object(Factorio_Updater, "fetch_latest_versions", side_effect=[releases, TimeoutError, latest]) as fetch,
                patch("apps._release_cache.monotonic", return_value=0) as clock,
            ):
                await first.check_releases(manual=False)
                await second.check_releases(manual=True)
                fetch.assert_awaited_once()
                self.assertFalse(first.info().branches[0].confirm_downgrade)
                self.assertTrue(second.info().branches[0].confirm_downgrade)
                clock.return_value = 15 * 60
                await second.check_releases(manual=True)
                self.assertIsNotNone(second.catalogue().blocked)
                self.assertEqual(second.catalogue().checked_at_unix_ms, first.catalogue().checked_at_unix_ms)
                await second.check_releases(manual=False)
                self.assertIsNone(second.catalogue().blocked)
                await first.check_releases(manual=False)
                self.assertEqual(first.info().branches[0].version, "2.0.68")
                self.assertEqual(fetch.await_count, 3)

        with TemporaryDirectory() as directory, patch.object(AppPlatform, "current", return_value=LINUX_X86_64):
            asyncio.run(exercise(Path(directory)))

    def test_cancellation_finishes_the_archive_worker_before_releasing_its_lock(self) -> None:
        async def run(root: Path) -> None:
            app = _FakeFactorioUpdateApp(root)
            updater = Factorio_Updater(app)
            competing = Factorio_Updater(_FakeFactorioUpdateApp(root / "other"))
            archive = root / "release.tar.xz"
            archive.touch()
            entered = threading.Event()
            release = threading.Event()

            def install(_archive: Path, _version: str) -> None:
                entered.set()
                if not release.wait(timeout=5):
                    raise RuntimeError("Archive worker was not released.")

            with (
                patch.object(AppPlatform, "current", return_value=LINUX_X86_64),
                patch.object(updater, "fetch_latest_versions", new=AsyncMock(return_value={FactorioUpdateBranch.STABLE: (2, 1, 25)})),
                patch.object(updater, "download_release", new=AsyncMock(return_value=archive)),
                patch.object(updater, "_install_release_archive", side_effect=install),
            ):
                await updater.refresh()
                task = start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater))
                try:
                    async def started() -> None:
                        while not entered.is_set():
                            await asyncio.sleep(0.005)

                    await asyncio.wait_for(started(), timeout=5)
                    task.cancel()
                    await asyncio.sleep(0.02)
                    self.assertFalse(task.done(), "Cancellation released a running archive worker.")
                    self.assertTrue(archive.exists(), "Archive was deleted while its worker still needed it.")
                    with self.assertRaisesRegex(RuntimeError, "already in progress"):
                        competing._reserve_provider(AppUpdateOperationKind.UPDATE)
                finally:
                    release.set()
                    await asyncio.gather(task, return_exceptions=True)
                    if competing._held_scope_update_lock is not None:
                        competing._release_provider()
                self.assertEqual(app.applied_versions[-1], AppVersion(main="2.1.25"))
                self.assertEqual(updater.status().state, AppUpdateState.SUCCEEDED)
                self.assertFalse(archive.exists())
                self.assertEqual(app.persisted, 1)

        with TemporaryDirectory() as temporary:
            asyncio.run(run(Path(temporary)))

    def test_cancellation_during_release_discovery_does_not_start_installation(self) -> None:
        async def run(root: Path) -> None:
            updater = Factorio_Updater(_FakeFactorioUpdateApp(root))
            entered = asyncio.Event()

            async def discover() -> dict[FactorioUpdateBranch, tuple[int, ...]]:
                entered.set()
                await asyncio.Future[None]()
                return {}

            with (
                patch.object(AppPlatform, "current", return_value=LINUX_X86_64),
                patch.object(updater, "fetch_latest_versions", new=discover),
            ):
                task = asyncio.create_task(updater.refresh())
                await asyncio.wait_for(entered.wait(), timeout=5)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertFalse(updater.status().running)
            self.assertEqual(updater.status().state, AppUpdateState.IDLE)
            self.assertIsNone(updater._held_scope_update_lock)

        with TemporaryDirectory() as temporary:
            asyncio.run(run(Path(temporary)))

    def test_factorio_download_archive_path_uses_tmp_root_without_subdirectory(self) -> None:
        with patch.object(AppPlatform, "current", return_value=LINUX_X86_64):
            archive_path = _factorio_download_archive_path(
                tmp_dir=Path("/tmp/erinbot"),
                branch=FactorioUpdateBranch.EXPERIMENTAL,
                version_text="2.0.68",
            )

        self.assertEqual(archive_path, Path("/tmp/erinbot/factorio-experimental-linux64-2.0.68.tar.xz"))

    def test_factorio_downloads_follow_the_selected_architecture(self) -> None:
        async def chunks(_size: int) -> AsyncIterator[bytes]:
            yield b"release"

        async def download() -> None:
            with TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                updater = Factorio_Updater(_FakeFactorioUpdateApp(root))
                for target, download_target in ((LINUX_X86_64, "linux64"), (LINUX_ARM64, "linux-arm64")):
                    for branch in FactorioUpdateBranch:
                        response = SimpleNamespace(status=200, content_length=7, content=SimpleNamespace(iter_chunked=chunks))
                        get = MagicMock(return_value=nullcontext(response))
                        session = nullcontext(SimpleNamespace(get=get))
                        with (
                            self.subTest(target=target, branch=branch),
                            patch.object(AppPlatform, "current", return_value=target),
                            patch("apps.factorio.config.DIR_TMP", root),
                            patch("apps.factorio.releases.aiohttp.ClientSession", return_value=session),
                        ):
                            archive = await updater.download_release(branch=branch, version_text="2.1.25")
                            get.assert_called_once_with(
                                f"https://factorio.com/get-download/2.1.25/headless/{download_target}", allow_redirects=True,
                            )
                            self.assertEqual(archive.name, f"factorio-{branch.value}-{download_target}-2.1.25.tar.xz")
                            self.assertEqual(archive.read_bytes(), b"release")

        asyncio.run(download())

    def test_invalid_download_versions_are_rejected_before_network_or_file_access(self) -> None:
        async def download() -> None:
            with TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                updater = Factorio_Updater(_FakeFactorioUpdateApp(root))
                original_files = set(root.rglob("*"))
                with patch("apps.factorio.releases.aiohttp.ClientSession") as session:
                    for version in ("", "stable", "../2.1.25", "2.1.25/headless/linux64"):
                        with self.subTest(version=version), self.assertRaisesRegex(ValueError, "Factorio download version"):
                            await updater.download_release(branch=FactorioUpdateBranch.STABLE, version_text=version)
                session.assert_not_called()
                self.assertEqual(set(root.rglob("*")), original_files)

        asyncio.run(download())

    def test_factorio_latest_release_parser_reads_stable_and_experimental_versions(self) -> None:
        versions = _factorio_latest_headless_versions(
            {
                "stable": {"headless": "2.0.67"},
                "experimental": {"headless": "2.0.68"},
            }
        )

        self.assertEqual(versions[FactorioUpdateBranch.STABLE], (2, 0, 67))
        self.assertEqual(versions[FactorioUpdateBranch.EXPERIMENTAL], (2, 0, 68))

    def test_factorio_updater_info_defaults_to_stable_branch(self) -> None:
        with TemporaryDirectory() as temp_dir:
            app = _FakeFactorioUpdateApp(Path(temp_dir))
            updater = Factorio_Updater(app)

            releases = {FactorioUpdateBranch.STABLE: (2, 0, 67), FactorioUpdateBranch.EXPERIMENTAL: (2, 0, 68)}
            with patch.object(updater, "fetch_latest_versions", new=AsyncMock(return_value=releases)):
                asyncio.run(updater.refresh())
            update_info = updater.info()

        self.assertEqual(update_info.provider_kind, AppUpdateProviderKind.FACTORIO)
        self.assertEqual(update_info.selected_branch_id, "stable")
        self.assertEqual([branch.branch_id for branch in update_info.branches], ["stable", "experimental"])
        self.assertTrue(all(b.verify_blocked for b in update_info.branches))

    def test_factorio_missing_channel_requires_update_even_when_versions_match(self) -> None:
        latest = _factorio_latest_headless_versions({"stable": {"headless": "2.0.67"}})
        with self.assertRaisesRegex(ValueError, "headless"):
            _factorio_latest_headless_versions({"experimental": {}})

        async def exercise(app: _FakeFactorioUpdateApp) -> None:
            previous = FactorioUpdateBranch.EXPERIMENTAL
            app.cfg.factorio_update = FactorioUpdateConfig(selected_branch=previous, installed_branch=previous)
            updater = Factorio_Updater(app)
            _write_factorio_metadata(app.directory, "2.0.67")
            with patch.object(updater, "fetch_latest_versions", new=AsyncMock(return_value=latest)):
                await updater.refresh()
            with self.assertRaises(UpdateBranchConflict):
                start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater))
            target = reviewed_target(updater, "stable")
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                start_update(updater, AppUpdateOperationKind.VERIFY, target)
            with (
                patch.object(updater, "download_release", new=AsyncMock(return_value=app.directory / "test.tar.xz")),
                patch.object(updater, "_install_release_archive") as install,
            ):
                await start_update(updater, AppUpdateOperationKind.UPDATE, target)
            install.assert_called_once()
            self.assertEqual(updater.info().selected_branch_id, "stable")
            self.assertIsNone(updater.info().branches[0].verify_blocked)

        with TemporaryDirectory() as directory:
            asyncio.run(exercise(_FakeFactorioUpdateApp(Path(directory))))

    def test_factorio_review_uses_current_files_and_requires_the_binary_to_skip_installation(self) -> None:
        async def exercise(root: Path) -> None:
            app = _FakeFactorioUpdateApp(root)
            app.cfg.factorio_update = FactorioUpdateConfig(installed_branch=FactorioUpdateBranch.STABLE)
            _write_factorio_metadata(root)
            updater = Factorio_Updater(app)
            release = {FactorioUpdateBranch.STABLE: (2, 0, 67)}
            with patch.object(updater, "fetch_latest_versions", new=AsyncMock(return_value=release)):
                await updater.refresh()
            target = reviewed_target(updater)
            binary = root / "bin/x64/factorio"
            binary.parent.mkdir(parents=True)
            binary.touch()
            with patch.object(updater, "download_release", side_effect=TimeoutError) as download:
                await start_update(updater, AppUpdateOperationKind.UPDATE, target)
                download.assert_not_called()
                _write_factorio_metadata(root, "2.0.68")
                with self.assertRaises(UpdateBranchConflict):
                    start_update(updater, AppUpdateOperationKind.UPDATE, target)
                self.assertTrue(updater.info().branches[0].confirm_downgrade)
                _write_factorio_metadata(root)
                binary.unlink()
                with self.assertRaises(TimeoutError):
                    await start_update(updater, AppUpdateOperationKind.UPDATE, target)
                download.assert_awaited_once()

        with TemporaryDirectory() as directory, patch.object(AppPlatform, "current", return_value=LINUX_X86_64):
            asyncio.run(exercise(Path(directory)))

    def test_factorio_recovery_reinstalls_even_if_the_version_already_matches(self) -> None:
        async def exercise(root: Path) -> None:
            app = _FakeFactorioUpdateApp(root)
            app.cfg.factorio_update = FactorioUpdateConfig(installed_branch=FactorioUpdateBranch.STABLE)
            updater = Factorio_Updater(app)
            _write_factorio_metadata(app.directory, "2.0.66")
            release = {FactorioUpdateBranch.STABLE: (2, 0, 67)}
            with patch.object(updater, "fetch_latest_versions", new=AsyncMock(return_value=release)):
                await updater.refresh()
            with (
                patch.object(updater, "download_release", side_effect=TimeoutError),
                self.assertRaises(TimeoutError),
            ):
                await start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater))
            self.assertFalse(UpdateGuard(root).required)
            stage = root / "staged"
            binary = stage / "bin/x64/factorio"
            binary.parent.mkdir(parents=True)
            binary.write_bytes(b"server")
            _write_factorio_metadata(stage, "2.0.65")
            with (
                patch.object(AppPlatform, "current", return_value=LINUX_X86_64),
                patch.object(updater, "download_release", new=AsyncMock(return_value=root / "test.tar.xz")),
                patch.object(updater, "_extract_archive_root", return_value=stage),
                patch.object(updater, "_apply_directory_ownership"),
            ):
                with self.assertRaisesRegex(RuntimeError, "does not match requested version"):
                    await start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater))
                self.assertFalse(UpdateGuard(root).required)
                _write_factorio_metadata(stage)
                with (
                    patch.object(updater, "_overlay_directory", side_effect=OSError("disk full")),
                    self.assertRaisesRegex(OSError, "disk full"),
                ):
                    await start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater))
                self.assertTrue(UpdateGuard(root).required)
                _write_factorio_metadata(app.directory, "2.0.67")
                await start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater))
            self.assertEqual((root / "bin/x64/factorio").read_bytes(), b"server")
            self.assertFalse(UpdateGuard(root).required)

        with TemporaryDirectory() as directory:
            asyncio.run(exercise(Path(directory)))

    def test_factorio_rejects_stale_target_and_releases_scope_on_save_failure(self) -> None:
        async def exercise(app: _FakeFactorioUpdateApp) -> None:
            updater = Factorio_Updater(app)
            previous = app.cfg.factorio_update
            releases = {FactorioUpdateBranch.STABLE: (2, 0, 67), FactorioUpdateBranch.EXPERIMENTAL: (2, 0, 68)}
            with patch.object(updater, "fetch_latest_versions", new=AsyncMock(return_value=releases)):
                await updater.refresh()
                target = reviewed_target(updater, "experimental")
                _write_factorio_metadata(app.directory, "2.0.69")
                with self.assertRaises(UpdateBranchConflict):
                    start_update(updater, AppUpdateOperationKind.UPDATE, target)
                with self.assertRaisesRegex(RuntimeError, "downgrade"):
                    start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater, "experimental"))
                with (
                    patch.object(app, "persist_instance_config_overrides", side_effect=OSError("disk full")),
                    patch.object(updater, "download_release", new=AsyncMock(return_value=app.directory / "test.tar.xz")),
                    patch.object(updater, "_install_release_archive"),
                    self.assertRaisesRegex(RuntimeError, "could not be saved"),
                ):
                    await start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater, "experimental", confirm=True))
                self.assertEqual(app.cfg.factorio_update, previous)
                self.assertIsNone(updater._held_scope_update_lock)
                self.assertFalse(updater.status().running)

        with TemporaryDirectory() as temp_dir:
            asyncio.run(exercise(_FakeFactorioUpdateApp(Path(temp_dir))))

    def test_factorio_updater_update_selected_persists_installed_branch_and_version(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                app = _FakeFactorioUpdateApp(Path(temp_dir))
                app.cfg.factorio_update = FactorioUpdateConfig(selected_branch=FactorioUpdateBranch.EXPERIMENTAL)
                updater = Factorio_Updater(app)
                archive_path = app.directory / "factorio-experimental-2.0.68.tar.xz"
                archive_path.write_bytes(b"archive")
                with (
                    patch.object(
                        Factorio_Updater,
                        "fetch_latest_versions",
                        new=AsyncMock(
                            return_value={
                                FactorioUpdateBranch.STABLE: (2, 0, 67),
                                FactorioUpdateBranch.EXPERIMENTAL: (2, 0, 68),
                            }
                        ),
                    ),
                    patch.object(
                        Factorio_Updater,
                        "download_release",
                        new=AsyncMock(return_value=archive_path),
                    ),
                    patch.object(updater, "_install_release_archive") as install_mock,
                ):
                    await updater.refresh()
                    result = await start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater))

                self.assertEqual(result.version_text, "2.0.68")
                self.assertEqual(
                    app.cfg.factorio_update,
                    FactorioUpdateConfig(
                        selected_branch=FactorioUpdateBranch.EXPERIMENTAL,
                        installed_branch=FactorioUpdateBranch.EXPERIMENTAL,
                    ),
                )
                self.assertEqual(app.applied_versions[-1], AppVersion(main="2.0.68"))
                self.assertEqual(app.persisted, 1)
                install_mock.assert_called_once_with(archive_path, "2.0.68")
                self.assertEqual(updater.status().state, AppUpdateState.SUCCEEDED)

        asyncio.run(_run())

    def test_factorio_verify_selected_reinstalls_same_version(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                app = _FakeFactorioUpdateApp(Path(temp_dir))
                app.cfg.factorio_update = FactorioUpdateConfig(selected_branch=FactorioUpdateBranch.EXPERIMENTAL)
                updater = Factorio_Updater(app)
                app.cfg.factorio_update.installed_branch = FactorioUpdateBranch.EXPERIMENTAL
                _write_factorio_metadata(app.directory, "2.0.68")
                archive_path = app.directory / "factorio-experimental-2.0.68.tar.xz"
                archive_path.write_bytes(b"archive")
                with (
                    patch.object(
                        Factorio_Updater,
                        "fetch_latest_versions",
                        new=AsyncMock(
                            return_value={
                                FactorioUpdateBranch.STABLE: (2, 0, 67),
                                FactorioUpdateBranch.EXPERIMENTAL: (2, 0, 68),
                            }
                        ),
                    ),
                    patch.object(
                        Factorio_Updater,
                        "download_release",
                        new=AsyncMock(return_value=archive_path),
                    ) as download_mock,
                    patch.object(updater, "_install_release_archive") as install_mock,
                ):
                    await updater.refresh()
                    result = await start_update(updater, AppUpdateOperationKind.VERIFY, reviewed_target(updater))

                self.assertEqual(result.kind, AppUpdateOperationKind.VERIFY)
                self.assertEqual(result.version_text, "2.0.68")
                self.assertIn("Verified", result.message)
                download_mock.assert_awaited_once_with(
                    branch=FactorioUpdateBranch.EXPERIMENTAL,
                    version_text="2.0.68",
                )
                install_mock.assert_called_once_with(archive_path, "2.0.68")
                self.assertEqual(
                    app.cfg.factorio_update,
                    FactorioUpdateConfig(
                        selected_branch=FactorioUpdateBranch.EXPERIMENTAL,
                        installed_branch=FactorioUpdateBranch.EXPERIMENTAL,
                    ),
                )
                self.assertEqual(updater.status().state, AppUpdateState.SUCCEEDED)
                self.assertEqual(updater.status().operation_kind, AppUpdateOperationKind.VERIFY)

        asyncio.run(_run())

    @unittest.skipUnless(os.name == "posix", "Factorio uses POSIX file ownership.")
    def test_factorio_updater_only_changes_mismatched_ownership_after_install(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            binary = root / "bin/factorio"
            binary.parent.mkdir()
            binary.touch()
            (root / "link").symlink_to(binary)
            uid, gid = root.stat().st_uid, root.stat().st_gid
            with patch("apps.factorio.os.chown") as chown:
                with patch("apps.factorio._owner_group", return_value=(uid, gid)):
                    Factorio_Updater._apply_directory_ownership(root)
                chown.assert_not_called()
                with patch("apps.factorio._owner_group", return_value=(uid + 1, gid)):
                    Factorio_Updater._apply_directory_ownership(root)
                self.assertCountEqual(
                    chown.call_args_list,
                    [call(path, uid + 1, gid, follow_symlinks=False) for path in (root, binary.parent, binary)],
                )

    @unittest.skipUnless(os.name == "posix", "Factorio uses POSIX file links.")
    def test_factorio_overlay_preserves_local_data_and_never_writes_through_links(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source, target = root / "stage", root / "instance"
            for parent in (source, target):
                (parent / "data").mkdir(parents=True)
            local = target / "data/local"
            local.write_bytes(b"local")
            binary = target / "data/game"
            binary.write_bytes(b"old")
            sibling = root / "sibling"
            sibling.hardlink_to(binary)
            (source / "data/game").write_bytes(b"new")
            Factorio_Updater._overlay_directory(source, target)
            self.assertEqual(binary.read_bytes(), b"new")
            self.assertEqual(local.read_bytes(), b"local")
            self.assertEqual(sibling.read_bytes(), b"old")

            outside = root / "outside"
            outside.mkdir()
            (target / "data/linked").symlink_to(outside, target_is_directory=True)
            (source / "data/linked").mkdir()
            (source / "data/linked/file").touch()
            with self.assertRaisesRegex(ValueError, "symbolic link"):
                Factorio_Updater._overlay_directory(source, target)
            self.assertFalse((outside / "file").exists())

    def test_factorio_binary_permission_repair_restores_execute_bits(self) -> None:
        with TemporaryDirectory() as temp_dir:
            binary_path = Path(temp_dir) / "factorio"
            binary_path.write_text("binary", encoding="utf-8")
            binary_path.chmod(0o644)

            _ensure_factorio_binary_executable(binary_path)

            self.assertEqual(binary_path.stat().st_mode & 0o777, 0o755)

    def test_extract_archive_root_preserves_executable_mode(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive_path = root / "factorio.tar.xz"
            source_root = root / "source"
            binary_path = source_root / "factorio" / "bin" / "x64" / "factorio"
            binary_path.parent.mkdir(parents=True)
            binary_path.write_text("binary", encoding="utf-8")
            binary_path.chmod(0o755)
            with tarfile.open(archive_path, mode="w:xz") as archive:
                archive.add(source_root / "factorio", arcname="factorio")
            staging_dir = root / "staging"
            staging_dir.mkdir()

            extracted_root = Factorio_Updater._extract_archive_root(archive_path, staging_dir)
            extracted_binary = extracted_root / "bin" / "x64" / "factorio"
            self.assertEqual(extracted_binary.stat().st_mode & 0o777, 0o755)

    def test_install_release_archive_repairs_binary_permissions(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = _FakeFactorioUpdateApp(root)
            updater = Factorio_Updater(app)
            archive_path = root / "factorio.tar.xz"
            source_root = root / "source"
            source_binary = source_root / "factorio" / "bin" / "x64" / "factorio"
            source_binary.parent.mkdir(parents=True)
            source_binary.write_text("binary", encoding="utf-8")
            source_binary.chmod(0o644)
            _write_factorio_metadata(source_root / "factorio")
            with tarfile.open(archive_path, mode="w:xz") as archive:
                archive.add(source_root / "factorio", arcname="factorio")
            with (
                patch.object(AppPlatform, "current", return_value=LINUX_X86_64),
                patch.object(updater, "_apply_directory_ownership"),
            ):
                updater._install_release_archive(archive_path, "2.0.67")

            installed_binary = root / "bin" / "x64" / "factorio"
            self.assertEqual(installed_binary.stat().st_mode & 0o777, 0o755)

    def test_factorio_updater_rejects_concurrent_scope_operation(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            first = Factorio_Updater(_FakeFactorioUpdateApp(root / "first"))
            second = Factorio_Updater(_FakeFactorioUpdateApp(root / "second"))

            first._reserve_provider(AppUpdateOperationKind.UPDATE)
            try:
                with self.assertRaisesRegex(RuntimeError, "scope `factorio`"):
                    second._reserve_provider(AppUpdateOperationKind.VERIFY)
            finally:
                first._release_provider()

    def test_installing_an_arm_release_preserves_the_expected_binary_permissions(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = _FakeFactorioUpdateApp(root / "installed")
            updater = Factorio_Updater(app)
            source = root / "source/factorio/bin/arm64/factorio"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"ARM binary")
            source.chmod(0o644)
            _write_factorio_metadata(root / "source/factorio")
            archive_path = root / "arm.tar.xz"
            with tarfile.open(archive_path, "w:xz") as archive:
                archive.add(root / "source/factorio", arcname="factorio")
            with (
                patch.object(AppPlatform, "current", return_value=LINUX_ARM64),
                patch.object(updater, "_apply_directory_ownership"),
            ):
                updater._install_release_archive(archive_path, "2.0.67")
            installed = app.directory / "bin/arm64/factorio"
            self.assertEqual(installed.read_bytes(), b"ARM binary")
            self.assertEqual(installed.stat().st_mode & 0o777, 0o755)
            self.assertFalse((app.directory / "bin/x64/factorio").exists())

    def test_a_release_for_the_wrong_architecture_cannot_modify_the_installation(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = _FakeFactorioUpdateApp(root / "installed")
            updater = Factorio_Updater(app)
            installed = app.directory / "bin/arm64/factorio"
            installed.parent.mkdir(parents=True)
            installed.write_bytes(b"keep installed ARM binary")
            settings = app.directory / "settings.json"
            settings.write_bytes(b"keep settings")
            source = root / "source/factorio/bin/x64/factorio"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"wrong architecture")
            (root / "source/factorio/settings.json").write_bytes(b"replace settings")
            archive_path = root / "wrong-architecture.tar.xz"
            with tarfile.open(archive_path, "w:xz") as archive:
                archive.add(root / "source/factorio", arcname="factorio")
            with patch.object(AppPlatform, "current", return_value=LINUX_ARM64):
                with self.assertRaisesRegex(FileNotFoundError, "bin/arm64/factorio"):
                    updater._install_release_archive(archive_path, "2.0.67")
            self.assertEqual(installed.read_bytes(), b"keep installed ARM binary")
            self.assertEqual(settings.read_bytes(), b"keep settings")
            self.assertFalse((app.directory / "bin/x64").exists())

    def test_unsupported_architectures_cannot_start_an_update(self) -> None:
        with TemporaryDirectory() as temp_dir:
            updater = Factorio_Updater(_FakeFactorioUpdateApp(Path(temp_dir)))
            with patch.object(AppPlatform, "current", side_effect=ValueError("Unsupported CPU architecture: riscv64")):
                with self.assertRaisesRegex(ValueError, "Unsupported CPU architecture"):
                    updater._reserve_provider(AppUpdateOperationKind.UPDATE)
            self.assertFalse(updater.status().running)


class FactorioActivityTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_factorio_map_age_from_human_readable_output(self) -> None:
        map_age = _parse_factorio_map_age("Map age: 3 days 5 hours 17 minutes 42 seconds.")

        self.assertEqual(map_age, FactorioMapAge(total_seconds=(3 * 86_400) + (5 * 3_600) + (17 * 60) + 42))
        assert map_age is not None
        self.assertEqual(map_age.activity_text(), "D3/H05")

    def test_parse_factorio_evolution_from_console_output(self) -> None:
        evolution = _parse_factorio_evolution(
            "Evolution factor: 0.9066. (Time 20%) (Pollution 45%) (Spawner kills: 33%)"
        )

        self.assertEqual(evolution, FactorioEvolution(factor=0.9066))
        assert evolution is not None
        self.assertEqual(evolution.activity_text(), "90.7%")

    def test_parse_factorio_surface_evolutions_from_full_list_output(self) -> None:
        surface_evolutions = _parse_factorio_surface_evolutions(
            "\n".join(
                (
                    "Gleba:",
                    "Evolution factor: 0.245. (Time 10%) (Pollution 15%) (Spawner kills: 0%)",
                    "Nauvis:",
                    "Evolution factor: 0.9066. (Time 20%) (Pollution 45%) (Spawner kills: 33%)",
                    "Vulcanus: Evolution factor: 0",
                )
            )
        )

        self.assertEqual(
            surface_evolutions,
            (
                FactorioSurfaceEvolution("Nauvis", FactorioEvolution(factor=0.9066)),
                FactorioSurfaceEvolution("Gleba", FactorioEvolution(factor=0.245)),
                FactorioSurfaceEvolution("Vulcanus", FactorioEvolution(factor=0.0)),
            ),
        )

    def test_parse_factorio_bridge_evolution_from_json_output(self) -> None:
        snapshot = _parse_factorio_bridge_evolution_snapshot(
            json.dumps(
                {
                    "kind": "evolution",
                    "tick": 120,
                    "force": "player",
                    "surfaces": [
                        {
                            "surface": {"name": "gleba", "planet": "gleba"},
                            "evolution": {"total": 0.125, "pollution": 0.0, "time": 0.125, "spawner_kills": 0.0},
                        },
                        {
                            "surface": {"name": "nauvis", "planet": "nauvis"},
                            "evolution": {"total": 0.375, "pollution": 0.1, "time": 0.2, "spawner_kills": 0.075},
                        },
                    ],
                }
            )
        )

        self.assertIsNotNone(snapshot)
        assert snapshot is not None
        self.assertEqual(snapshot.primary_evolution, FactorioEvolution(factor=0.375))
        self.assertEqual(
            snapshot.surface_evolutions,
            (
                FactorioSurfaceEvolution("Nauvis", FactorioEvolution(factor=0.375)),
                FactorioSurfaceEvolution("Gleba", FactorioEvolution(factor=0.125)),
            ),
        )

    def test_bridge_evolution_rejects_malformed_totals_and_unrelated_replies(self) -> None:
        def event(total: object) -> dict[str, object]:
            return {
                "kind": "evolution",
                "surfaces": [{"surface": {"name": "nauvis"}, "evolution": {"total": total}}],
            }

        for invalid in (True, "0.1", -1, 1.01, float("inf"), 10**400):
            self.assertIsNone(_parse_factorio_bridge_evolution_snapshot(json.dumps(event(invalid))))
        for command, ok in (("say", True), ("evolution", False)):
            reply = {"kind": "command_result", "command": command, "ok": ok, "result": event(0.5)}
            self.assertIsNone(_parse_factorio_bridge_evolution_snapshot(json.dumps(reply)))

    def test_parse_factorio_bridge_evolution_from_command_result(self) -> None:
        snapshot = _parse_factorio_bridge_evolution_snapshot(
            json.dumps(
                {
                    "kind": "command_result",
                    "command": "evolution",
                    "ok": True,
                    "result": {
                        "kind": "evolution",
                        "surfaces": [
                            {
                                "surface": {"name": "nauvis", "planet": "nauvis"},
                                "evolution": {"total": 0.375},
                            }
                        ],
                    },
                }
            )
        )

        self.assertIsNotNone(snapshot)
        assert snapshot is not None
        self.assertEqual(snapshot.primary_evolution, FactorioEvolution(factor=0.375))

    async def test_activity_providers_read_cached_factorio_snapshot(self) -> None:
        app = cast(Any, object.__new__(Factorio))
        app.name = "factorio_demo"
        app._factorio_yuki_bridge_enabled = True
        app._activities = SimpleNamespace(
            snapshot=SimpleNamespace(
                map_age=FactorioMapAge(total_seconds=(2 * 86_400) + (7 * 3_600)),
                primary_evolution=FactorioEvolution(factor=0.375),
                surface_evolutions=(
                    FactorioSurfaceEvolution("Nauvis", FactorioEvolution(factor=0.375)),
                    FactorioSurfaceEvolution("Gleba", FactorioEvolution(factor=0.125)),
                ),
            )
        )

        self.assertEqual(await Provider_FactorioMapAge(app).get(), "D2/H07")
        self.assertEqual(await Provider_FactorioEvolution(app).get(), "37.5%")
        self.assertEqual(
            await Provider_FactorioEvolution(app).detail(),
            "Nauvis: 37.5%\nGleba: 12.5%",
        )

    async def test_factorio_evolution_provider_requires_yuki_bridge(self) -> None:
        app = cast(Any, object.__new__(Factorio))
        app.name = "factorio_demo"
        app._factorio_yuki_bridge_enabled = False
        app._activities = SimpleNamespace(
            snapshot=SimpleNamespace(
                primary_evolution=FactorioEvolution(factor=0.375),
                surface_evolutions=(FactorioSurfaceEvolution("Nauvis", FactorioEvolution(factor=0.375)),),
            )
        )

        self.assertIsNone(await Provider_FactorioEvolution(app).get())
        self.assertIsNone(await Provider_FactorioEvolution(app).detail())

    def test_yuki_bridge_enabled_detects_factorio_mod_by_native_mod_id(self) -> None:
        class _BridgeMod(Mod_Factorio):
            @property
            def server_loadable(self) -> bool:
                return True

        bridge_mod = object.__new__(_BridgeMod)
        bridge_mod.name = "yuki-bridge_1.2.3.zip"
        bridge_mod.cfg = Mod_Config(name=bridge_mod.name, directory=Path("."))
        bridge_mod._detected_metadata = FactorioModMetadata(name="yuki-bridge")
        bridge_mod.friendly = "Yuki Bridge"
        app = object.__new__(Factorio)
        app.mods = MagicMock(spec=Mod_Manager, list_mods=MagicMock(return_value=[bridge_mod]))

        self.assertTrue(app.yuki_bridge_enabled)

    @staticmethod
    async def _send_chat(
        content: str, *, alias: str = "DiscordUser", bridge: bool = False, shout: bool = True,
        replies: tuple[str | None, ...] | None = None,
        player_count: AsyncMock | None = None,
    ) -> AsyncMock:
        app = object.__new__(Factorio)
        app.name = "factorio_alpha"
        app.friendly = "Factorio"
        cfg = App_Config(
            name=app.name, instance_key="alpha", friendly_name=app.friendly,
            directory=Path("."), apps_dir=Path("."), scope="factorio",
            factorio_chat_relay_use_shout=shout,
            rcon_requires_online_players=False if player_count is None else None,
        )
        send = AsyncMock(return_value=None, side_effect=replies)
        app._relay = MagicMock(spec=RconClient, send=send)
        payload = App_Bound(MagicMock(), content, alias, enrich=False)
        with (
            patch.object(app, "cfg", cfg, create=True),
            patch.object(Factorio, "yuki_bridge_enabled", bridge),
            patch.object(app, "player_count", player_count),
        ):
            await Receiver(app).send(payload)
        return send

    async def test_receiver_prefers_shout_without_script_fallback(self) -> None:
        send = await self._send_chat('Hello "factory"')
        send.assert_awaited_once_with("/shout DiscordUser: Hello 'factory'")

    async def test_receiver_prefers_yuki_bridge_say_without_shout_fallback(self) -> None:
        send = await self._send_chat('Hello "factory"', bridge=True)
        send.assert_awaited_once_with('/yuki say DiscordUser|Hello "factory"')

    async def test_receiver_obeys_bridge_result_instead_of_matching_words_in_it(self) -> None:
        for ok in (True, False):
            reply = json.dumps({
                "kind": "command_result", "command": "say", "ok": ok,
                "result": {"speaker": "Error"} if ok else None,
            })
            send = await self._send_chat("Hello", bridge=True, replies=(reply, None))
            expected = [call("/yuki say DiscordUser|Hello")]
            if not ok:
                expected.append(call("/shout DiscordUser: Hello"))
            self.assertEqual(send.await_args_list, expected)

    async def test_receiver_falls_back_to_silent_command_for_failed_shout(self) -> None:
        send = await self._send_chat("Line one\nLine two", replies=("Unknown command: /shout", None))
        self.assertEqual(send.await_args_list, [
            call("/shout DiscordUser: Line one Line two"),
            call('/silent-command game.print("DiscordUser: Line one Line two", {skip=defines.print_skip.never})'),
        ])

    async def test_receiver_falls_back_to_shout_for_failed_yuki_bridge_say(self) -> None:
        send = await self._send_chat("Line one\nLine two", bridge=True, replies=("Usage: /yuki say Speaker|message", None))
        self.assertEqual(send.await_args_list, [
            call("/yuki say DiscordUser|Line one Line two"),
            call("/shout DiscordUser: Line one Line two"),
        ])

    async def test_receiver_uses_silent_command_when_shout_disabled(self) -> None:
        send = await self._send_chat("Line one\nLine two", shout=False)
        send.assert_awaited_once_with(
            '/silent-command game.print("DiscordUser: Line one Line two", {skip=defines.print_skip.never})'
        )

    async def test_repeated_chunks_are_visible_with_script_delivery(self) -> None:
        send = await self._send_chat("猫" * 332, shout=False)
        self.assertEqual(send.await_count, 2)
        self.assertEqual(send.await_args_list[0], send.await_args_list[1])
        self.assertIn("defines.print_skip.never", send.await_args_list[0].args[0])

    async def test_receiver_skips_rcon_when_player_gate_has_no_online_players(self) -> None:
        count = AsyncMock(return_value=(0, 20))
        send = await self._send_chat("Hello", player_count=count)
        send.assert_not_awaited()
        count.assert_awaited_once()

    async def test_match_player_session_updates_players_from_join_game_stdout_event(self) -> None:
        app = cast(Any, object.__new__(Factorio))
        app._tail_machers = set()
        app._players = SimpleNamespace(note_player_join_signal=MagicMock())
        matcher = Matchers(app)

        await matcher.match_player_session(
            '1278.355 Script @__yuki-bridge__/control.lua:57: [Yuki] '
            '{"event":"PlayerJoinGame"}'
        )

        app._players.note_player_join_signal.assert_called_once_with()

    async def test_match_player_session_ignores_nonexistent_leave_game_stdout_event(self) -> None:
        app = cast(Any, object.__new__(Factorio))
        app._tail_machers = set()
        app._players = SimpleNamespace(note_player_join_signal=MagicMock())
        matcher = Matchers(app)

        await matcher.match_player_session("PlayerLeaveGame player=Alice")

        app._players.note_player_join_signal.assert_not_called()

    async def test_join_while_starting_is_remembered_without_polling_early(self) -> None:
        app = object.__new__(Factorio)
        app._tail_machers = set()
        app._players = players = Players(app)
        matcher = Matchers(app)
        players.prepare_start()
        with patch.object(players, "_poll_until_idle", new_callable=AsyncMock) as poll:
            await matcher.match_player_session("PlayerJoinGame player=Test")
            await matcher.match_bridge_event(json.dumps({
                "kind": "mapgen_snapshot", "trigger": "first_player_joined", "map_exchange_string": ">>>eA==<<<",
            }))
            poll.assert_not_awaited()
            await players.start()
            try:
                await asyncio.sleep(0)
                self.assertEqual(await players.count(), (1, -1))
                poll.assert_awaited_once()
            finally:
                await players.stop()

    async def test_players_poll_fetches_max_players_once_per_session(self) -> None:
        app = cast(Any, object.__new__(Factorio))
        app.name = "factorio_demo"
        app.friendly = "Factorio"
        app.cfg = SimpleNamespace(relay_notice_player_session=False)
        app._relay = SimpleNamespace(
            send=AsyncMock(
                side_effect=(
                    "Value of option max-players is 20",
                    "Online players (1):\nAlice (online)",
                    "Online players (1):\nAlice (online)",
                )
            )
        )
        players = Players(app)
        players._running = True

        first_count = await players._poll_player_snapshot()
        second_count = await players._poll_player_snapshot()

        self.assertEqual(first_count, 1)
        self.assertEqual(second_count, 1)
        self.assertEqual(await players.count(), (1, 20))
        self.assertEqual(
            app._relay.send.await_args_list,
            [
                call("/config get max-players"),
                call("/players online"),
                call("/players online"),
            ],
        )

    async def test_players_poll_returns_to_idle_after_three_empty_snapshots(self) -> None:
        app = cast(Any, object.__new__(Factorio))
        app.name = "factorio_demo"
        app.friendly = "Factorio"
        app.cfg = SimpleNamespace(relay_notice_player_session=False)
        app.check_running = lambda: True
        app._relay = SimpleNamespace(
            send=AsyncMock(
                side_effect=(
                    "Value of option max-players is 20",
                    "Online players (0):",
                    "Online players (0):",
                    "Online players (0):",
                )
            )
        )
        players = Players(app)
        players._running = True
        players.note_player_join_signal()

        with patch("apps.factorio.asyncio.sleep", new=AsyncMock()) as sleep_mock:
            await players._poll_until_idle()

        self.assertEqual(players._online, 0)
        self.assertEqual(players._empty_poll_count, 0)
        self.assertEqual(sleep_mock.await_count, 2)
        self.assertEqual(
            app._relay.send.await_args_list,
            [
                call("/config get max-players"),
                call("/players online"),
                call("/players online"),
                call("/players online"),
            ],
        )

    async def test_factorio_activities_poll_updates_snapshot(self) -> None:
        relay = SimpleNamespace(
            send=AsyncMock(
                return_value={
                    "time": "Map age: 4 days 2 hours 0 minutes 0 seconds.",
                    "evolution": json.dumps(
                        {
                            "kind": "evolution",
                            "tick": 120,
                            "force": "player",
                            "surfaces": [
                                {"surface": {"name": "Nauvis"}, "evolution": {"total": 0.245}},
                                {"surface": {"name": "Gleba"}, "evolution": {"total": 0.125}},
                            ],
                        }
                    ),
                }
            )
        )
        app = cast(Any, object.__new__(Factorio))
        app._relay = relay
        app.check_running = lambda: True
        app.name = "factorio_demo"
        app._factorio_yuki_bridge_enabled = True
        app.register_enabled_activity_providers = MagicMock()
        app.deregister_activity_providers = MagicMock()
        app.set_activity_providers = MagicMock()
        app._cancel_background_task = AsyncMock()

        activities = FactorioActivities(app)
        self.assertEqual(len(app.set_activity_providers.call_args.args[0]), 2)

        with patch("apps.factorio.asyncio.sleep", new=AsyncMock(side_effect=asyncio.CancelledError())):
            with self.assertRaises(asyncio.CancelledError):
                await activities._poll()

        self.assertEqual(activities.snapshot.map_age, FactorioMapAge(total_seconds=(4 * 86_400) + (2 * 3_600)))
        self.assertEqual(activities.snapshot.primary_evolution, FactorioEvolution(factor=0.245))
        self.assertEqual(
            activities.snapshot.surface_evolutions,
            (
                FactorioSurfaceEvolution("Nauvis", FactorioEvolution(factor=0.245)),
                FactorioSurfaceEvolution("Gleba", FactorioEvolution(factor=0.125)),
            ),
        )
        relay.send.assert_awaited_once_with({"time": "/time", "evolution": "/yuki evolution player"})

    async def test_factorio_activities_poll_preserves_ndjson_evolution_when_bridge_tail_is_active(self) -> None:
        relay = SimpleNamespace(
            send=AsyncMock(
                return_value={
                    "time": "Map age: 4 days 2 hours 0 minutes 0 seconds.",
                    "evolution": json.dumps(
                        {
                            "kind": "evolution",
                            "tick": 120,
                            "force": "player",
                            "surfaces": [
                                {"surface": {"name": "Nauvis"}, "evolution": {"total": 0.999}},
                            ],
                        }
                    ),
                }
            )
        )
        app = cast(Any, object.__new__(Factorio))
        app._relay = relay
        app.check_running = lambda: True
        app.name = "factorio_demo"
        app._factorio_yuki_bridge_enabled = True
        app._bridge_events_tail = MagicMock(spec=Tailer, is_running=True)
        app.register_enabled_activity_providers = MagicMock()
        app.deregister_activity_providers = MagicMock()
        app.set_activity_providers = MagicMock()
        app._cancel_background_task = AsyncMock()

        activities = FactorioActivities(app)
        activities.snapshot = FactorioActivitySnapshot(
            primary_evolution=FactorioEvolution(factor=0.123),
            surface_evolutions=(FactorioSurfaceEvolution("Nauvis", FactorioEvolution(factor=0.123)),),
        )

        with patch("apps.factorio.asyncio.sleep", new=AsyncMock(side_effect=asyncio.CancelledError())):
            with self.assertRaises(asyncio.CancelledError):
                await activities._poll()

        self.assertEqual(activities.snapshot.map_age, FactorioMapAge(total_seconds=(4 * 86_400) + (2 * 3_600)))
        self.assertEqual(activities.snapshot.primary_evolution, FactorioEvolution(factor=0.123))
        self.assertEqual(
            activities.snapshot.surface_evolutions,
            (FactorioSurfaceEvolution("Nauvis", FactorioEvolution(factor=0.123)),),
        )
        relay.send.assert_awaited_once_with({"time": "/time", "evolution": "/yuki evolution player"})

    async def test_factorio_activities_skip_evolution_without_yuki_bridge(self) -> None:
        relay = SimpleNamespace(send=AsyncMock(return_value={"time": "Map age: 4 days 2 hours 0 minutes 0 seconds."}))
        app = cast(Any, object.__new__(Factorio))
        app._relay = relay
        app.check_running = lambda: True
        app.name = "factorio_demo"
        app._factorio_yuki_bridge_enabled = False
        app.register_enabled_activity_providers = MagicMock()
        app.deregister_activity_providers = MagicMock()
        app.set_activity_providers = MagicMock()
        app._cancel_background_task = AsyncMock()

        activities = FactorioActivities(app)
        self.assertEqual(len(app.set_activity_providers.call_args.args[0]), 1)

        with patch("apps.factorio.asyncio.sleep", new=AsyncMock(side_effect=asyncio.CancelledError())):
            with self.assertRaises(asyncio.CancelledError):
                await activities._poll()

        self.assertEqual(activities.snapshot.map_age, FactorioMapAge(total_seconds=(4 * 86_400) + (2 * 3_600)))
        self.assertIsNone(activities.snapshot.primary_evolution)
        self.assertEqual(activities.snapshot.surface_evolutions, ())
        relay.send.assert_awaited_once_with({"time": "/time"})

    async def test_receiver_sanitises_alias_and_message_for_each_transport(self) -> None:
        content = 'One "two"\nthree'
        shout = await self._send_chat(content, alias="Yuki\nBot")
        shout.assert_awaited_once_with("/shout Yuki Bot: One 'two' three")
        bridge = await self._send_chat(content, alias="Yuki|Bot", bridge=True)
        bridge.assert_awaited_once_with('/yuki say Yuki/Bot|One "two" three')

    async def test_receiver_preserves_full_unicode_message_and_chunk_boundaries(self) -> None:
        alias = "A" * 63 + "猫"
        prefix = "/yuki say " + "A" * 63 + "|"
        for content in (
            "🌏" * 125, "x" * 499 + "猫" * 510 + "  É|🌏", "a" * 500 + " b",
            "x" * 499 + " 🌏", "x" * 497 + " 🌏",
        ):
            send = await self._send_chat(content, alias=alias, bridge=True)
            chunks = []
            for request in send.await_args_list:
                command, = request.args
                self.assertTrue(command.startswith(prefix))
                chunk = command.removeprefix(prefix)
                self.assertTrue(0 < len(chunk.encode()) <= 500)
                self.assertEqual(chunk, chunk.rstrip())
                chunks.append(chunk)
            self.assertEqual("".join(chunks), content)

    async def test_receiver_falls_back_only_for_rejected_chunk(self) -> None:
        first, second, third = "A" * 500, "B" * 500, "C"
        send = await self._send_chat(
            first + second + third, bridge=True, replies=(None, "Usage: /yuki say Speaker|message", None, None),
        )
        self.assertEqual(send.await_args_list, [
            call(f"/yuki say DiscordUser|{first}"),
            call(f"/yuki say DiscordUser|{second}"),
            call(f"/shout DiscordUser: {second}"),
            call(f"/yuki say DiscordUser|{third}"),
        ])


class FactorioRelayMatcherTests(unittest.IsolatedAsyncioTestCase):
    async def test_unrelated_stdout_does_not_scan_the_mod_directory(self) -> None:
        app = object.__new__(Factorio)
        app._tail_machers = set()
        app.mods = MagicMock(spec=Mod_Manager, list_mods=MagicMock(return_value=[]))
        Matchers(app)
        line = "0.125 Loading sounds..."
        for callback in app._tail_machers:
            await callback(line)
        app.mods.list_mods.assert_not_called()

    async def test_stopped_bridge_reader_allows_stdout_fallback(self) -> None:
        app = self._research_matcher_app(bridge_events_tail_active=True)
        app._bridge_events_tail = MagicMock(spec=Tailer, is_running=False)
        with patch("apps.factorio.DC_Relay.add") as add:
            await Matchers(app).match_research(
                '0.125 Script @__yuki-bridge__/control.lua:57: [Yuki] '
                '{"kind":"research_finished","technology":"oil"}'
            )
        add.assert_called_once()

    def _research_matcher_app(self, *, bridge_events_tail_active: bool = False) -> Factorio:
        app = object.__new__(Factorio)
        app.name = "factorio_demo"
        app.scope = "factorio"
        app.manage_embed_color = 0xDC6B0F
        cfg = App_Config(
            name=app.name, instance_key="demo", scope=app.scope,
            directory=Path("."), apps_dir=Path("."), relay_notice_progress=True,
        )
        self.enterContext(patch.object(app, "cfg", cfg, create=True))
        self.enterContext(patch.object(Factorio, "yuki_bridge_enabled", True))
        app._tail_machers = set()
        if bridge_events_tail_active:
            app._bridge_tail_matchers = set()
            app._bridge_events_tail = MagicMock(spec=Tailer, is_running=True)
        return app

    async def test_match_error_records_factorio_startup_failure(self) -> None:
        app = cast(Any, object.__new__(Factorio))
        app.name = "factorio_demo"
        app._tail_machers = set()
        app._startup_error = None
        matcher = Matchers(app)

        await matcher.match_error(
            "   0.392 Error Util.cpp:81: Failed to load mod \"quality\": "
            "__quality__/prototypes/recycling.lua:48: attempt to perform arithmetic on field "
            "'default_icon_size' (a nil value)"
        )

        self.assertEqual(
            app._startup_error,
            "Util.cpp:81: Failed to load mod \"quality\": __quality__/prototypes/recycling.lua:48: "
            "attempt to perform arithmetic on field 'default_icon_size' (a nil value)",
        )

    async def test_match_error_records_factorio_command_line_failure(self) -> None:
        app = cast(Any, object.__new__(Factorio))
        app.name = "factorio_demo"
        app._tail_machers = set()
        app._startup_error = None
        matcher = Matchers(app)

        await matcher.match_error(
            "   0.250 Error CommandLineMultiplayer.cpp:183: require_user_verification must be enabled for public games."
        )

        self.assertEqual(
            app._startup_error,
            "CommandLineMultiplayer.cpp:183: require_user_verification must be enabled for public games.",
        )

    async def test_wait_for_startup_ready_raises_recorded_factorio_error(self) -> None:
        app = cast(Any, object.__new__(Factorio))
        app.name = "factorio_demo"
        app._startup_error = "CommandLineMultiplayer.cpp:183: require_user_verification must be enabled for public games."
        app.check_running = lambda: True
        tail = SimpleNamespace(stop=AsyncMock())
        app._tail = tail

        async def setup() -> None:
            await asyncio.sleep(60)

        app._relay = SimpleNamespace(setup=setup, teardown=AsyncMock())
        app._bridge_events_tail = None
        app._start_readers = AsyncMock()
        app._terminate = AsyncMock()

        with self.assertRaisesRegex(RuntimeError, "require_user_verification must be enabled"):
            await app._start_runtime()

        tail.stop.assert_awaited_once()
        self.assertIsNone(app._tail)

    async def test_chat_cannot_replay_events_or_relay_itself_from_bridge_stdout(self) -> None:
        app = self._research_matcher_app()
        app._players = MagicMock(spec=Players)
        matcher = Matchers(app)
        text = "[CHAT] Alice: PlayerJoinGame [RESEARCH FINISHED] electronics 1 [DIED] PVE:Bob biter"
        payload = json.dumps({"kind": "bridge_message", "speaker": "Bob", "message": text})
        line = "123.456 Script @__yuki-bridge__/control.lua:57: [Yuki] " + payload
        with patch("apps.factorio.DC_Relay.add") as add:
            await matcher.match_bridge_event(payload)
            await matcher.match_chat(line)
            for event in (line, text, '1.234 [CHAT] Bob: [Yuki] {"kind":"research_finished","technology":"oil"}'):
                await matcher.match_player_session(event)
                await matcher.match_research(event)
                await matcher.match_death(event)
            add.assert_not_called()
            app._players.note_player_join_signal.assert_not_called()
            await matcher.match_chat("1.234 " + text)
            add.assert_called_once()
            self.assertEqual(add.call_args.args[0].player, "Alice")

    async def test_match_research_relays_finished_notice(self) -> None:
        app = self._research_matcher_app()
        matcher = Matchers(app)

        with patch("apps.factorio.DC_Relay.add") as add_mock:
            await matcher.match_research(
                "891.725 Script @__events-logger__/events/research.lua:23: [RESEARCH FINISHED] electronics 1"
            )

        add_mock.assert_called_once()
        relayed_message = add_mock.call_args.args[0]
        self.assertEqual(relayed_message.player, "System")
        self.assertEqual(relayed_message.content, "Research: Electronics 1")
        self.assertIsNotNone(relayed_message.relay_embed)
        assert relayed_message.relay_embed is not None
        self.assertEqual(relayed_message.relay_embed.title, "Research")
        self.assertEqual(relayed_message.relay_embed.description, "Electronics 1")

    async def test_match_research_relays_yuki_bridge_finished_notice(self) -> None:
        app = self._research_matcher_app()
        matcher = Matchers(app)

        with patch("apps.factorio.DC_Relay.add") as add_mock:
            await matcher.match_research(
                '1278.355 Script @__yuki-bridge__/control.lua:57: [Yuki] '
                '{"technology":"bulk-inserter","localised_name":["technology-name.bulk-inserter"],'
                '"level":1,"force":"player","by_script":false,"kind":"research_finished",'
                '"tick":2840520,"mod":"yuki-bridge"}'
            )

        add_mock.assert_called_once()
        relayed_message = add_mock.call_args.args[0]
        self.assertEqual(relayed_message.player, "System")
        self.assertEqual(relayed_message.content, "Research: Bulk Inserter")
        self.assertIsNotNone(relayed_message.relay_embed)
        assert relayed_message.relay_embed is not None
        self.assertEqual(relayed_message.relay_embed.title, "Research")
        self.assertEqual(relayed_message.relay_embed.description, "Bulk Inserter")

    async def test_match_research_relays_raw_yuki_bridge_event(self) -> None:
        app = self._research_matcher_app(bridge_events_tail_active=True)
        matcher = Matchers(app)

        with patch("apps.factorio.DC_Relay.add") as add_mock:
            await matcher.match_bridge_event(
                '{"technology":"bulk-inserter","localised_name":["technology-name.bulk-inserter"],'
                '"level":1,"force":"player","by_script":false,"kind":"research_finished",'
                '"tick":2840520,"mod":"yuki-bridge"}'
            )

        add_mock.assert_called_once()
        relayed_message = add_mock.call_args.args[0]
        self.assertEqual(relayed_message.player, "System")
        self.assertEqual(relayed_message.content, "Research: Bulk Inserter")

    async def test_match_research_skips_wrapped_yuki_bridge_event_when_ndjson_tail_is_active(self) -> None:
        app = self._research_matcher_app(bridge_events_tail_active=True)
        matcher = Matchers(app)

        with patch("apps.factorio.DC_Relay.add") as add_mock:
            await matcher.match_research(
                '1278.355 Script @__yuki-bridge__/control.lua:57: [Yuki] '
                '{"technology":"bulk-inserter","localised_name":["technology-name.bulk-inserter"],'
                '"level":1,"force":"player","by_script":false,"kind":"research_finished",'
                '"tick":2840520,"mod":"yuki-bridge"}'
            )

        add_mock.assert_not_called()

    async def test_match_bridge_event_updates_evolution_snapshot_from_raw_event(self) -> None:
        app = cast(Any, object.__new__(Factorio))
        app.name = "factorio_demo"
        app.scope = "factorio"
        app.manage_embed_color = 0xDC6B0F
        app._factorio_yuki_bridge_enabled = True
        app._tail_machers = set()
        app._bridge_tail_matchers = set()
        app._bridge_events_tail = MagicMock(spec=Tailer, is_running=True)
        app._activities = FactorioActivities.__new__(FactorioActivities)
        app._activities.snapshot = FactorioActivitySnapshot(map_age=FactorioMapAge(total_seconds=90_000))
        matcher = Matchers(app)

        await matcher.match_bridge_event(
            '{"kind":"evolution","tick":1082092,"force":"player","surfaces":['
            '{"surface":{"name":"nauvis","index":1,"planet":"nauvis"},'
            '"evolution":{"total":0.06728584193305588,"pollution":0,"time":0,"spawner_kills":0}},'
            '{"surface":{"name":"vulcanus","index":2,"planet":"vulcanus"},'
            '"evolution":{"total":0,"pollution":0,"time":0,"spawner_kills":0}}'
            '],"by":"rcon","mod":"yuki-bridge"}'
        )

        self.assertEqual(app._activities.snapshot.map_age, FactorioMapAge(total_seconds=90_000))
        self.assertEqual(app._activities.snapshot.primary_evolution, FactorioEvolution(factor=0.06728584193305588))
        self.assertEqual(
            app._activities.snapshot.surface_evolutions,
            (
                FactorioSurfaceEvolution("Nauvis", FactorioEvolution(factor=0.06728584193305588)),
                FactorioSurfaceEvolution("Vulcanus", FactorioEvolution(factor=0.0)),
            ),
        )

    async def test_match_bridge_event_caches_mapgen_snapshot(self) -> None:
        app = cast(Any, object.__new__(Factorio))
        app.name = "factorio_demo"
        app._tail_machers = set()
        app._bridge_tail_matchers = set()
        matcher = Matchers(app)

        await matcher.match_bridge_event(
            '{"kind":"mapgen_snapshot","surfaces":[{"surface":{"name":"Nauvis","index":1},'
            '"map_exchange_string":">>>eA==<<<"}]}'
        )

        self.assertEqual(app._bridge_map_snapshot, MapSnapshot(map_exchange_string=">>>eA==<<<"))

    async def test_bridge_activity_ignores_players_and_unrelated_forces(self) -> None:
        app = object.__new__(Factorio)
        app._tail_machers = set()
        app._activities = MagicMock(spec=FactorioActivities)
        matcher = Matchers(app)
        for source in (
            {"by": "rcon", "force": "enemy"}, {"by": "Alice", "force": "player"},
            {"by": "rcon", "force": "player", "player_index": 1},
        ):
            await matcher.match_bridge_event(json.dumps({
                "kind": "evolution", **source,
                "surfaces": [{"surface": {"name": "nauvis"}, "evolution": {"total": 0.85}}],
            }))
        app._activities.update_evolution_snapshot.assert_not_called()

    async def test_match_research_requires_yuki_bridge(self) -> None:
        app = cast(Any, object.__new__(Factorio))
        app.name = "factorio_demo"
        app.scope = "factorio"
        app.manage_embed_color = 0xDC6B0F
        app._factorio_yuki_bridge_enabled = False
        app._tail_machers = set()
        matcher = Matchers(app)

        with patch("apps.factorio.DC_Relay.add") as add_mock:
            await matcher.match_research(
                "891.725 Script @__events-logger__/events/research.lua:23: [RESEARCH FINISHED] electronics 1"
            )

        add_mock.assert_not_called()

    async def test_match_death_requires_yuki_bridge(self) -> None:
        app = cast(Any, object.__new__(Factorio))
        app.name = "factorio_demo"
        app.scope = "factorio"
        app.manage_embed_color = 0xDC6B0F
        app._factorio_yuki_bridge_enabled = False
        app._tail_machers = set()
        matcher = Matchers(app)

        with patch("apps.factorio.DC_Relay.add") as add_mock:
            await matcher.match_death("[DIED] PVE:Yuki biter")

        add_mock.assert_not_called()


class FactorioStopTests(unittest.IsolatedAsyncioTestCase):
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.send = AsyncMock(return_value="saved")
        self.teardown = AsyncMock()
        self.stop_tail = AsyncMock()
        self.stop_bridge = AsyncMock()
        self.terminate = AsyncMock()
        self.drain = AsyncMock()
        self.app = object.__new__(Factorio)

    def setUp(self) -> None:
        app = self.app
        app.name = "factorio_demo"
        app._running = True
        app._activities = MagicMock(spec=FactorioActivities)
        app._players = MagicMock(spec=Players)
        app._relay = MagicMock(spec=RconClient, is_connected=True, send=self.send, teardown=self.teardown)
        app._tail = None
        app._bridge_events_tail = None
        app._stop_bridge_events_tail = self.stop_bridge
        app._start_readers = AsyncMock()
        app._terminate = self.terminate
        app._drain_stderr_task = self.drain
        app._lock = Path(self.enterContext(TemporaryDirectory())) / "factorio.lock"
        app.process = None

    async def test_startup_failure_tears_down_relay_and_process(self) -> None:
        self.app._startup_error = "Util.cpp:81: failed"
        self.app.check_running = lambda: True
        self.app._tail = MagicMock(spec=Tailer, stop=self.stop_tail)
        with self.assertRaisesRegex(RuntimeError, "failed"):
            await self.app._start_runtime()

        self.stop_tail.assert_awaited_once()
        self.assertIsNone(self.app._tail)
        self.stop_bridge.assert_awaited_once()
        self.teardown.assert_awaited_once()
        self.terminate.assert_awaited_once()

    async def test_partial_startup_stops_services_and_terminates_before_closing_stdout(self) -> None:
        self.app._startup_error = None
        self.app.check_running = lambda: True
        self.app._activities.start.side_effect = RuntimeError("activity startup failed")
        self.app._tail = MagicMock(spec=Tailer, stop=self.stop_tail)
        self.stop_tail.side_effect = self.terminate.assert_awaited_once

        with self.assertRaisesRegex(RuntimeError, "activity startup failed"):
            await self.app._start_runtime()

        self.assertFalse(self.app.is_started)
        self.app._players.stop.assert_awaited_once()
        self.app._activities.stop.assert_awaited_once()
        self.stop_tail.assert_awaited_once()
        self.teardown.assert_awaited_once()

    async def test_unexpected_exit_releases_runtime_and_clears_bridge_state(self) -> None:
        self.app.process = MagicMock(spec=subprocess.Popen, poll=MagicMock(return_value=7))
        self.app._tail = MagicMock(spec=Tailer, stop=self.stop_tail)
        self.app._bridge_map_snapshot = MagicMock()
        self.app._bridge_commands = frozenset({"map-exchange"})

        await self.app.handle_unexpected_stop()

        self.assertFalse(self.app.is_started)
        self.assertIsNone(self.app.process)
        self.assertEqual(self.app.consume_unexpected_stop_exit_code(), 7)
        self.assertIsNone(self.app._bridge_commands)
        self.assertIsNone(self.app._bridge_map_snapshot)
        self.app._players.stop.assert_awaited_once()
        self.app._activities.stop.assert_awaited_once()
        self.stop_tail.assert_awaited_once()
        self.stop_bridge.assert_awaited_once()
        self.teardown.assert_awaited_once()
        self.terminate.assert_not_awaited()

    async def test_cancelled_startup_cleans_up_the_outstanding_connection_attempt(self) -> None:
        started, finished = asyncio.Event(), asyncio.Event()

        async def stalled() -> None:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                finished.set()

        self.app._startup_error = None
        self.app.check_running = lambda: True
        self.app._relay.setup = stalled
        task = asyncio.create_task(self.app._start_runtime())
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(finished.is_set())
        self.stop_bridge.assert_awaited_once()
        self.teardown.assert_awaited_once()
        self.terminate.assert_awaited_once()

    async def test_process_exit_during_snapshot_cannot_signal_startup_success(self) -> None:
        self.app._startup_error = None
        self.app.check_running = MagicMock(return_value=True)
        self.app._bridge_events_tail = MagicMock(spec=Tailer, is_running=True)

        async def exit_during_snapshot() -> None:
            self.app.check_running.return_value = False

        self.app._load_startup_bridge_snapshot = exit_during_snapshot
        with self.assertRaisesRegex(RuntimeError, "exited"):
            await self.app._start_runtime()
        self.drain.assert_awaited_once()
        self.teardown.assert_awaited_once()
        self.terminate.assert_awaited_once()

    async def _stop(self, *, expect_save: bool) -> None:
        with (
            patch("apps.factorio.run_blocking", new=AsyncMock(side_effect=_run_blocking_directly)),
            patch("apps.factorio.asyncio.sleep", new=AsyncMock()) as sleep,
        ):
            self.assertTrue(await self.app.stop())
        self.stop_bridge.assert_awaited_once()
        self.teardown.assert_awaited_once()
        if expect_save:
            self.send.assert_awaited_once_with("/server-save", reconnect_on_failure=False)
            self.assertEqual(sleep.await_args_list, [call(1.0), call(0.5)])
        else:
            self.send.assert_not_awaited()
            sleep.assert_awaited_once_with(0.5)

    async def test_stop_uses_sigint_graceful_shutdown_when_process_is_running(self) -> None:
        send_signal = MagicMock()
        wait = MagicMock(return_value=0)
        self.app.process = MagicMock(
            spec=subprocess.Popen, poll=MagicMock(return_value=None), send_signal=send_signal, wait=wait,
        )
        self.app._tail = MagicMock(spec=Tailer, stop=self.stop_tail)
        await self._stop(expect_save=False)

        send_signal.assert_called_once_with(signal.SIGINT)
        wait.assert_called_once_with(30.0)
        self.terminate.assert_not_awaited()
        self.drain.assert_awaited_once()
        self.stop_tail.assert_awaited_once()
        self.assertIsNone(self.app.process)

    async def test_stop_falls_back_to_save_and_terminate_when_graceful_shutdown_times_out(self) -> None:
        wait = MagicMock(side_effect=subprocess.TimeoutExpired("factorio", 30))
        self.app.process = MagicMock(spec=subprocess.Popen, poll=MagicMock(return_value=None), wait=wait)
        await self._stop(expect_save=True)
        wait.assert_called_once_with(30.0)
        self.terminate.assert_awaited_once()

    async def test_stop_waits_after_save_request_before_terminating(self) -> None:
        await self._stop(expect_save=True)
        self.terminate.assert_awaited_once()

    async def test_stop_continues_cleanup_when_stdin_save_fallback_fails(self) -> None:
        write = MagicMock(side_effect=BrokenPipeError("closed"))
        flush = MagicMock()
        self.app._relay = MagicMock(spec=RconClient, is_connected=False, send=self.send, teardown=self.teardown)
        self.app._tail = MagicMock(spec=Tailer, stop=self.stop_tail)
        self.app.process = MagicMock(spec=subprocess.Popen, stdin=MagicMock(write=write, flush=flush))
        self.app._request_graceful_process_stop = AsyncMock(return_value=False)
        await self._stop(expect_save=False)

        write.assert_called_once_with("/server-save\n")
        flush.assert_not_called()
        self.stop_tail.assert_awaited_once()
        self.terminate.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
