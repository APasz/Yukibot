from __future__ import annotations

import asyncio
import json
import unittest
from functools import cached_property
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import cast
from unittest.mock import Mock, patch

from modmux.models import Provider

from _mod_ops import (
    ClientPackSelection,
    ClientPackValidationError,
    ModArchiveEntry,
    NonDownloadableModError,
    build_admin_pack_entries,
    build_client_pack_entries,
    build_server_pack_entries,
    download_entries,
    download_paths,
)
from apps._config import (
    App_Config,
    ClientPackConfig,
    ClientPackPolicy,
    KnownModPageProvider,
    Mod_Config,
    ModClassificationOverride,
    ModDownloadBlockReason,
    ModMetadataOverrides,
    ModPageLink,
    ModPlacement,
    ModType,
    known_mod_page_provider_for_url,
    mod_pages_in_display_order,
)
from apps._launcher_models import (
    BulkLauncherMetadataEntry,
    BulkLauncherMetadataStatus,
    CurseForgeModMetadata,
    ModPlatformMetadata,
    ModrinthModMetadata,
)
from apps._mod import LauncherUpdate, Mod, Mod_Manager


class _FileMod(Mod):
    async def install(self, src: Path, atomic: bool = True) -> None:
        await self._handle_drop(src, atomic)


class _DetectedServerMod(_FileMod):
    def default_mod_type(self) -> ModType:
        return ModType.SERVER

    def default_download_block_reason(self) -> ModDownloadBlockReason | None:
        return ModDownloadBlockReason.SERVER_ONLY


class _VersionedFileMod(_FileMod):
    def native_metadata_id(self) -> str:
        return self.name.split("-", 1)[0]

    def detect_version(self) -> str | None:
        stem = Path(self.name).stem
        return stem.rsplit("-", 1)[1] if "-" in stem else None

    def metadata_fallback_id(self) -> str:
        return self.native_metadata_id().casefold()


class ModManagerTests(unittest.IsolatedAsyncioTestCase):
    def test_mod_page_links_require_a_name_and_absolute_https_url(self) -> None:
        with self.assertRaises(ValueError):
            ModPageLink(name="", url="https://modrinth.com/mod/example")
        with self.assertRaises(ValueError):
            ModPageLink(name="Modrinth", url="http://modrinth.com/mod/example")

    def test_mod_page_links_normalise_unneeded_url_parts(self) -> None:
        page = ModPageLink(
            name="Modrinth",
            url=" HTTPS://MODRINTH.COM/mod/example?utm_source=discord&version=1#gallery ",
        )

        self.assertEqual(page.url, "https://modrinth.com/mod/example?version=1")

    def test_steam_workshop_mod_page_links_keep_only_identity_query(self) -> None:
        page = ModPageLink(
            name="Steam Workshop",
            url=(
                "https://steamcommunity.com/sharedfiles/filedetails/"
                "?utm_source=discord&ID=1234&searchtext=example#comments"
            ),
        )

        self.assertEqual(page.url, "https://steamcommunity.com/sharedfiles/filedetails/?id=1234")

    def test_nexusmods_mod_page_links_drop_tab_query(self) -> None:
        page = ModPageLink(
            name="NexusMods",
            url="https://www.nexusmods.com/skyrimspecialedition/mods/1?Tab=files&version=1",
        )

        self.assertEqual(page.url, "https://www.nexusmods.com/skyrimspecialedition/mods/1?version=1")

    def test_recognises_known_mod_page_providers(self) -> None:
        cases = {
            "https://modrinth.com/mod/example": KnownModPageProvider.MODRINTH,
            "https://www.curseforge.com/minecraft/mc-mods/example": KnownModPageProvider.CURSEFORGE,
            "https://www.nexusmods.com/skyrimspecialedition/mods/1": KnownModPageProvider.NEXUSMODS,
            "https://7daystodiemods.com/example": KnownModPageProvider.SEVEN_DAYS_TO_DIE_MODS,
            "https://mods.factorio.com/mod/example": KnownModPageProvider.FACTORIO_MODS,
            "https://mod.io/g/example/m/mod": KnownModPageProvider.MOD_IO,
            "https://steamcommunity.com/sharedfiles/filedetails/?id=1": KnownModPageProvider.STEAM_WORKSHOP,
            "https://www.transportfever.net/filebase/entry/1": KnownModPageProvider.TRANSPORT_FEVER_NET,
            "https://thunderstore.io/c/example/p/mod/": KnownModPageProvider.THUNDERSTORE,
            "https://www.planetminecraft.com/mod/example/": KnownModPageProvider.PLANET_MINECRAFT,
            "https://www.spigotmc.org/resources/example.1/": KnownModPageProvider.SPIGOT_MC,
            "https://hangar.papermc.io/example": KnownModPageProvider.HANGAR,
            "https://dev.bukkit.org/projects/example": KnownModPageProvider.BUKKIT,
            "https://discord.gg/example": KnownModPageProvider.DISCORD,
            "https://www.reddit.com/r/example/comments/abc123/mod_release/": KnownModPageProvider.REDDIT,
            "https://youtu.be/example": KnownModPageProvider.YOUTUBE,
            "https://www.patreon.com/example": KnownModPageProvider.PATREON,
            "https://ko-fi.com/example": KnownModPageProvider.KO_FI,
            "https://github.com/example/mod": KnownModPageProvider.GITHUB,
            "https://gitlab.com/example/mod": KnownModPageProvider.GITLAB,
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertIs(known_mod_page_provider_for_url(url), expected)

        self.assertIsNone(known_mod_page_provider_for_url("https://example.com/mod/example"))
        self.assertIsNone(known_mod_page_provider_for_url("not a URL"))

    def test_code_hosting_mod_page_providers_are_ordered_last(self) -> None:
        self.assertEqual(
            tuple(KnownModPageProvider)[-2:],
            (KnownModPageProvider.GITHUB, KnownModPageProvider.GITLAB),
        )

    def test_mod_page_display_order_prioritises_related_providers(self) -> None:
        pages = (
            ModPageLink(name="7D2Dmods", url="https://7daystodiemods.com/example"),
            ModPageLink(
                name="TransportFever.net",
                url="https://www.transportfever.net/filebase/entry/1",
            ),
            ModPageLink(name="NexusMods", url="https://www.nexusmods.com/game/mods/1"),
            ModPageLink(
                name="Steam Workshop",
                url="https://steamcommunity.com/sharedfiles/filedetails/?id=1",
            ),
            ModPageLink(name="mod.io", url="https://mod.io/g/example/m/mod"),
            ModPageLink(
                name="CurseForge",
                url="https://www.curseforge.com/minecraft/mc-mods/example",
            ),
            ModPageLink(name="Modrinth", url="https://modrinth.com/mod/example"),
        )

        ordered = mod_pages_in_display_order(pages)

        self.assertEqual(
            tuple(page.name for page in ordered),
            (
                "Modrinth",
                "CurseForge",
                "mod.io",
                "Steam Workshop",
                "NexusMods",
                "TransportFever.net",
                "7D2Dmods",
            ),
        )

    @cached_property
    def temp_path(self) -> Path:
        return Path(self.enterContext(TemporaryDirectory()))

    @property
    def apps_dir(self) -> Path:
        return self.temp_path / "apps"

    @property
    def app_dir(self) -> Path:
        return self.apps_dir / "test"

    @property
    def mods_dir(self) -> Path:
        return self.app_dir / "mods"

    @property
    def db_path(self) -> Path:
        return self.temp_path / "mods.jsonl"

    def setUp(self) -> None:
        Mod_Manager._instances.clear()
        self.addCleanup(Mod_Manager._instances.clear)
        self.mods_dir.mkdir(parents=True)

    def _build_manager(
        self,
        *,
        mod_cls: type[Mod] = _FileMod,
        client_mods_dir: Path | None = None,
    ) -> Mod_Manager:
        app_cfg = App_Config(
            name="test_app",
            instance_key="test",
            friendly_name="Test App",
            directory=self.app_dir,
            apps_dir=self.apps_dir,
            mods_dir=self.mods_dir,
            client_mods_dir=client_mods_dir,
            join_host="127.0.0.1",
            scope="test",
        )
        return Mod_Manager(app_cfg, mod_cls=mod_cls, db_path=self.db_path)

    def test_manager_cache_only_publishes_successful_constructions(self) -> None:
        with patch.object(Path, "touch", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self._build_manager()
        self.assertFalse(Mod_Manager._instances)
        manager = self._build_manager()
        self.assertTrue(self.db_path.is_file())
        self.assertIs(self._build_manager(), manager)
        with self.assertRaisesRegex(ValueError, "mod_cls"):
            self._build_manager(mod_cls=cast(type[Mod], str))

    async def test_non_path_source_fails_before_batch_lookup(self) -> None:
        manager = self._build_manager()
        with self.assertRaisesRegex(ValueError, "must be a Path"):
            await manager.add_batch((cast(Path, []),), placement=ModPlacement.SERVER_ENABLED)

    def _write_source_file(self, name: str = "example.zip") -> Path:
        source_dir = self.temp_path / "incoming"
        source_dir.mkdir(exist_ok=True)
        pointer = source_dir / name
        pointer.write_text("payload")
        return pointer

    def _insert_existing_mod(
        self,
        manager: Mod_Manager,
        name: str,
        *,
        placement: ModPlacement = ModPlacement.SERVER_ENABLED,
        mod_type: ModType = ModType.REGULAR,
        download_block_reason: ModDownloadBlockReason | None = None,
    ) -> Mod:
        mod = _FileMod(
            Mod_Config(
                name=name,
                directory=self.mods_dir,
                placement=placement,
                mod_type=mod_type,
                download_block_reason=download_block_reason,
            )
        )
        mod.storage_path.write_text("payload", encoding="utf-8")
        manager.index[mod.name] = mod
        return mod

    async def _build_client_pack_manager(self) -> Mod_Manager:
        manager = self._build_manager()
        required = await manager.add(self._write_source_file("required.zip"))
        client = await manager.add(
            self._write_source_file("client.zip"),
            placement=ModPlacement.CLIENT_ONLY,
        )
        optional_default = await manager.add(self._write_source_file("optional-default.zip"))
        optional_explicit = await manager.add(self._write_source_file("optional-explicit.zip"))
        choice_default = await manager.add(self._write_source_file("choice-default.zip"))
        choice_explicit = await manager.add(self._write_source_file("choice-explicit.zip"))
        required.cfg.client_pack = ClientPackConfig(policy=ClientPackPolicy.REQUIRED)
        client.cfg.client_pack = ClientPackConfig(policy=ClientPackPolicy.REQUIRED)
        optional_default.cfg.client_pack = ClientPackConfig(policy=ClientPackPolicy.OPTIONAL)
        optional_explicit.cfg.client_pack = ClientPackConfig(
            policy=ClientPackPolicy.OPTIONAL,
            default_selected=False,
        )
        choice_default.cfg.client_pack = ClientPackConfig(
            policy=ClientPackPolicy.ALTERNATIVE,
            choice_group="renderer",
            default_choice=True,
        )
        choice_explicit.cfg.client_pack = ClientPackConfig(
            policy=ClientPackPolicy.ALTERNATIVE,
            choice_group="renderer",
        )
        await manager.save_mods()
        return manager

    def test_upload_conflicts_scan_each_folder_once_per_review(self) -> None:
        clients = self.app_dir / "client-mods"
        clients.mkdir()
        manager = self._build_manager(client_mods_dir=clients)
        mods = tuple(
            manager.new_upload_mod(f"mod{i}.jar", placement=ModPlacement.SERVER_ENABLED) for i in range(25)
        )
        (clients / "MOD5.jar").touch()
        (self.mods_dir / "mod6.jar.disabled").touch()
        (self.mods_dir / "mod7.disabled").touch()
        (self.mods_dir / "mod8.jar.client").touch()
        (clients / "mod9.jar.client").touch()
        with patch.object(Path, "iterdir", autospec=True, side_effect=Path.iterdir) as scan:
            self.assertEqual(set(manager.upload_conflicts(mods)), {f"mod{i}.jar" for i in range(5, 10)})
            self.assertEqual(scan.call_count, 2)
        (self.mods_dir / "Mod2.jar").touch()
        self.assertIn("mod2.jar", manager.upload_conflicts(mods))

    async def test_add_persists_mod_and_lookup(self) -> None:
        manager = self._build_manager()

        added = await manager.add(self._write_source_file())

        self.assertEqual(added.name, "example.zip")
        self.assertTrue(added.cfg.enabled)
        self.assertTrue(added.path.exists())
        self.assertEqual(manager.get("example.zip").name, "example.zip")
        self.assertIn('"name":"example.zip"', self.db_path.read_text())

    def test_optional_client_pack_defaults_preserve_legacy_inclusion(self) -> None:
        legacy = ClientPackConfig.model_validate({"policy": "optional"})
        explicit_opt_out = ClientPackConfig(
            policy=ClientPackPolicy.OPTIONAL,
            default_selected=False,
        )

        self.assertTrue(legacy.default_selected)
        self.assertFalse(explicit_opt_out.default_selected)

    def test_client_pack_inclusion_is_explicitly_typed(self) -> None:
        self.assertTrue(ClientPackConfig().included_in_client)
        self.assertFalse(ClientPackConfig(included_in_client=False).included_in_client)

    def test_client_pack_inclusion_defaults_from_mod_type(self) -> None:
        regular = Mod_Config(name="regular.zip", directory=self.mods_dir)
        server = Mod_Config(name="server.zip", directory=self.mods_dir, mod_type=ModType.SERVER)
        builtin = Mod_Config(name="builtin.zip", directory=self.mods_dir, mod_type=ModType.BUILTIN)
        yukibot = Mod_Config(name="yukibot.zip", directory=self.mods_dir, mod_type=ModType.YUKIBOT)
        explicitly_excluded_server = Mod_Config(
            name="excluded-server.zip",
            directory=self.mods_dir,
            mod_type=ModType.SERVER,
            client_pack=ClientPackConfig(included_in_client=False),
        )

        self.assertTrue(regular.client_pack.included_in_client)
        self.assertTrue(server.client_pack.included_in_client)
        self.assertFalse(builtin.client_pack.included_in_client)
        self.assertFalse(yukibot.client_pack.included_in_client)
        self.assertFalse(explicitly_excluded_server.client_pack.included_in_client)

    def test_alternative_client_pack_group_id_rejects_whitespace(self) -> None:
        for group_id in ("visual options", " visual-options", "visual-options ", "visual\toptions"):
            with self.subTest(group_id=group_id), self.assertRaisesRegex(ValueError, "cannot contain whitespace"):
                ClientPackConfig(
                    policy=ClientPackPolicy.ALTERNATIVE,
                    choice_group=group_id,
                )

    def test_local_mod_lists_keep_source_order(self) -> None:
        manager = self._build_manager()
        first = self._insert_existing_mod(manager, "zulu.zip")
        self._insert_existing_mod(manager, "disabled.zip", placement=ModPlacement.SERVER_DISABLED)
        last = self._insert_existing_mod(manager, "alpha.zip")
        manager.index = dict(reversed(manager.index.items()))

        self.assertEqual(manager.list_names(), ["zulu.zip", "disabled.zip", "alpha.zip"])
        self.assertEqual(manager.list_names(True), ["zulu.zip", "alpha.zip"])
        self.assertEqual(manager.list_mods(True, sort_by_added=False), [last, first])
        self.assertEqual(list(manager.list_mods_json()), manager.list_names())

    async def test_toggle_and_reload_preserve_disabled_mod_identity(self) -> None:
        manager = self._build_manager()
        await manager.add(self._write_source_file())

        toggled = await manager.toggle("example.zip")

        self.assertFalse(toggled.cfg.enabled)
        self.assertIs(toggled.cfg.placement, ModPlacement.SERVER_DISABLED)
        self.assertEqual(toggled.path.name, "example.zip.disabled")
        self.assertTrue(toggled.path.exists())
        self.assertEqual(manager.list_names(False), ["example.zip"])

        await manager.reload_mods()

        reloaded = manager.get("example.zip")
        self.assertFalse(reloaded.cfg.enabled)
        self.assertIs(reloaded.cfg.placement, ModPlacement.SERVER_DISABLED)
        self.assertEqual(reloaded.path.name, "example.zip.disabled")
        self.assertEqual(manager.list_names(False), ["example.zip"])

    async def test_production_record_is_upgraded_once(self) -> None:
        (self.mods_dir / "alpha.jar").write_bytes(b"jar")
        self.db_path.write_text(json.dumps({
            "name": "alpha.jar", "directory": str(self.mods_dir), "added": "2026-01-02T03:04:05",
            "notes": "Keep me", "enabled": True, "placement": "server_enabled",
            "metadata_overrides": {"friendly_name": "Beta", "version": "1.0"},
            "client_pack": {"policy": "optional", "default_selected": True},
        }))
        manager = self._build_manager()
        await manager.reload_mods()
        before = self.db_path.stat()
        installation = manager.get("alpha.jar").cfg.installation_id
        self.assertEqual(json.loads(self.db_path.read_bytes())["installation_id"], str(installation))
        await manager.reload_mods()
        after = self.db_path.stat()
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))
        mod = manager.get("alpha.jar")
        self.assertEqual(mod.cfg.installation_id, installation)
        self.assertEqual(mod.cfg.notes, "Keep me")
        self.assertTrue(mod.cfg.client_pack.default_selected)
        self.assertEqual(mod.friendly, "Beta")
        self.assertEqual(mod.version, "1.0")

    async def test_corrupt_record_stops_migration_without_replacing_database(self) -> None:
        original = b'{"name":"truncated"'
        self.db_path.write_bytes(original)
        with self.assertRaisesRegex(ValueError, "Invalid mod database record"):
            await self._build_manager().reload_mods()
        self.assertEqual(self.db_path.read_bytes(), original)

    async def test_cloned_database_cannot_follow_previous_instance_paths(self) -> None:
        manager = self._build_manager()
        outside = self._write_source_file()
        cfg = Mod_Config(name=outside.name, directory=outside.parent, client_path=outside)
        self.db_path.write_text(cfg.model_dump_json())
        await manager.reload_mods()
        self.assertFalse(manager.index)
        self.assertEqual(outside.read_text(), "payload")
        for invalid in ("..", "../outside", "/absolute", "nested/name"):
            with self.subTest(name=invalid), self.assertRaisesRegex(ValueError, "Invalid mod name"):
                Mod_Config(name=invalid, directory=self.mods_dir)

    async def test_external_edit_during_discovery_is_preserved(self) -> None:
        manager = self._build_manager()
        original = await manager.add(self._write_source_file())
        (self.mods_dir / "second.zip").write_bytes(b"second")
        edited = original.cfg.model_copy(update={"notes": "external"}).model_dump_json()

        async def edit_during_refresh(_mods: tuple[Mod, ...]) -> None:
            self.db_path.write_text(edited)

        with patch.object(_FileMod, "sync_external_metadata_batch", side_effect=edit_during_refresh):
            with self.assertRaisesRegex(RuntimeError, "database changed"):
                await manager.reload_mods()
        self.assertIs(manager.get(original.name), original)
        self.assertEqual(self.db_path.read_text(), edited)

    async def test_rename_without_native_id_creates_installation(self) -> None:
        manager = self._build_manager()
        await manager.add(self._write_source_file("old.zip"))
        previous = manager.get("old.zip")
        await manager.update_notes(previous, notes="Private")
        previous.storage_path.rename(self.mods_dir / "new.zip")
        await manager.reload_mods()
        current = manager.get("new.zip")
        self.assertNotEqual(current.cfg.installation_id, previous.cfg.installation_id)
        self.assertIsNone(current.cfg.notes)

    async def test_only_unambiguous_native_rename_preserves_installation(self) -> None:
        manager = self._build_manager(mod_cls=_VersionedFileMod)
        await manager.add(self._write_source_file("alpha-1.zip"))
        previous = manager.get("alpha-1.zip")
        await manager.update_notes(previous, notes="Keep me")
        previous.storage_path.rename(self.mods_dir / "alpha-2.zip")
        await manager.reload_mods()
        current = manager.get("alpha-2.zip")
        self.assertEqual(current.cfg.installation_id, previous.cfg.installation_id)
        self.assertEqual(current.cfg.notes, "Keep me")
        self.assertEqual(current.version, "2")
        current.storage_path.rename(self.mods_dir / "alpha-3.zip")
        (self.mods_dir / "alpha-4.zip").write_bytes(b"another")
        await manager.reload_mods()
        self.assertTrue(all(mod.cfg.installation_id != current.cfg.installation_id for mod in manager.index.values()))

    async def test_native_rename_inherits_saved_settings_before_adapter_changes(self) -> None:
        manager = self._build_manager(mod_cls=_VersionedFileMod)
        original = await manager.add(self._write_source_file("alpha-1.zip"))
        original.storage_path.rename(self.mods_dir / "alpha-2.zip")

        def inspect(mod: Mod) -> None:
            if mod.name == original.name:
                mod.cfg.client_pack.included_in_client = False
                mod.cfg.metadata_overrides.origin = "stale"

        with patch.object(_VersionedFileMod, "_read_metadata", inspect):
            await manager.reload_mods()
        renamed = manager.get("alpha-2.zip")
        self.assertEqual(renamed.cfg.installation_id, original.cfg.installation_id)
        self.assertEqual(renamed.cfg.client_pack, original.cfg.client_pack)
        self.assertEqual(renamed.cfg.metadata_overrides, original.cfg.metadata_overrides)

    async def test_reload_keeps_previous_inventory_available_until_metadata_is_ready(self) -> None:
        manager = self._build_manager()
        original = await manager.add(self._write_source_file())
        inventory = manager.index
        metadata_started = asyncio.Event()
        release_metadata = asyncio.Event()

        async def sync_metadata(mods: tuple[Mod, ...]) -> None:
            self.assertEqual(tuple(mod.name for mod in mods), (original.name,))
            metadata_started.set()
            await release_metadata.wait()

        with patch.object(_FileMod, "sync_external_metadata_batch", side_effect=sync_metadata):
            reload = asyncio.create_task(manager.reload_mods())
            try:
                await asyncio.wait_for(metadata_started.wait(), timeout=1)
                self.assertIs(manager.index, inventory)
                self.assertIs(manager.get(original.name), original)
                self.assertEqual(manager.list_mods(), [original])
            finally:
                release_metadata.set()
                await reload

        self.assertIsNot(manager.index, inventory)
        self.assertIsNot(manager.get(original.name), original)
        self.assertEqual(inventory, {original.name: original})

    async def test_interrupted_reload_preserves_previous_inventory(self) -> None:
        manager = self._build_manager()
        original = await manager.add(self._write_source_file())
        inventory = manager.index
        for error in (RuntimeError("metadata failed"), asyncio.CancelledError()):
            with self.subTest(error=type(error).__name__):
                with patch.object(_FileMod, "sync_external_metadata_batch", side_effect=error):
                    with self.assertRaises(type(error)):
                        await manager.reload_mods()
                self.assertIs(manager.index, inventory)
                self.assertIs(manager.get(original.name), original)

    async def test_set_enabled_is_idempotent_when_mod_is_already_enabled(self) -> None:
        manager = self._build_manager()
        await manager.add(self._write_source_file())

        updated = await manager.set_enabled("example.zip", True)

        self.assertTrue(updated.cfg.enabled)
        self.assertTrue((self.mods_dir / "example.zip").exists())

    async def test_set_enabled_is_idempotent_when_mod_is_already_disabled(self) -> None:
        manager = self._build_manager()
        await manager.add(self._write_source_file())
        await manager.set_enabled("example.zip", False)

        updated = await manager.set_enabled("example.zip", False)

        self.assertFalse(updated.cfg.enabled)
        self.assertTrue((self.mods_dir / "example.zip.disabled").exists())

    async def test_legacy_enabled_field_derives_persisted_placement(self) -> None:
        (self.mods_dir / "legacy.zip.disabled").write_text("payload", encoding="utf-8")
        self.db_path.write_text(
            '{"name":"legacy.zip","directory":"%s","enabled":false}' % self.mods_dir,
            encoding="utf-8",
        )
        manager = self._build_manager()

        await manager.reload_mods()

        mod = manager.get("legacy.zip")
        self.assertIs(mod.cfg.placement, ModPlacement.SERVER_DISABLED)
        self.assertFalse(mod.cfg.enabled)
        self.assertIn('"placement":"server_disabled"', self.db_path.read_text(encoding="utf-8"))

    async def test_legacy_replaced_suffix_file_is_migrated(self) -> None:
        (self.mods_dir / "legacy.disabled").write_text("payload", encoding="utf-8")
        self.db_path.write_text(
            '{"name":"legacy.zip","directory":"%s","enabled":false}' % self.mods_dir,
            encoding="utf-8",
        )
        manager = self._build_manager()
        app = Mock()
        manager.bind_app(app)
        app.check_running.return_value = True
        before = self.db_path.read_bytes()
        with self.assertRaisesRegex(ValueError, "Stop test_app"):
            await manager.reload_mods()
        self.assertEqual(self.db_path.read_bytes(), before)
        self.assertTrue((self.mods_dir / "legacy.disabled").is_file())

        app.check_running.return_value = False
        await manager.reload_mods()

        mod = manager.get("legacy.zip")
        self.assertEqual(mod.path, self.mods_dir / "legacy.zip.disabled")
        self.assertFalse((self.mods_dir / "legacy.disabled").exists())

    async def test_discovers_client_only_mod_with_appended_marker(self) -> None:
        client_path = self.mods_dir / "client.zip.client"
        client_path.write_text("payload", encoding="utf-8")
        manager = self._build_manager()

        await manager.reload_mods()

        mod = manager.get("client.zip")
        self.assertIs(mod.cfg.placement, ModPlacement.CLIENT_ONLY)
        self.assertFalse(mod.cfg.enabled)
        self.assertEqual(mod.storage_path, client_path)
        self.assertNotIn(mod, manager.list_mods(True))
        self.assertNotIn(mod, manager.list_mods(False))

        with self.assertRaisesRegex(ValueError, "no server enabled state"):
            await manager.set_enabled(mod, True)

    async def test_classification_uses_configured_client_folder(self) -> None:
        folder = self.app_dir / "client-mods"
        manager = self._build_manager(client_mods_dir=folder)
        mod = await manager.add(self._write_source_file())
        await manager.update_properties(
            mod, mod_type=ModType.CLIENT, download_block_reason=None, metadata_overrides=ModMetadataOverrides(),
        )
        await manager.reload_mods()
        current = manager.get(mod.name)
        self.assertEqual(current.storage_path, folder / mod.name)
        self.assertEqual(current.storage_path.read_text(), "payload")
        self.assertEqual(current.cfg.installation_id, mod.cfg.installation_id)
        self.assertFalse(mod.enabled_path.exists())

    async def test_discovers_client_only_mod_in_separate_client_folder(self) -> None:
        client_mods_dir = self.app_dir / "client-mods"
        client_mods_dir.mkdir()
        client_path = client_mods_dir / "client.zip"
        client_path.write_text("payload", encoding="utf-8")
        manager = self._build_manager(client_mods_dir=client_mods_dir)

        await manager.reload_mods()

        mod = manager.get("client.zip")
        self.assertIs(mod.cfg.placement, ModPlacement.CLIENT_ONLY)
        self.assertIs(mod.mod_type, ModType.CLIENT)
        self.assertEqual(mod.storage_path, client_path)

    async def test_conflicting_physical_representations_fail_discovery(self) -> None:
        (self.mods_dir / "duplicate.zip").write_text("enabled", encoding="utf-8")
        (self.mods_dir / "duplicate.zip.disabled").write_text("disabled", encoding="utf-8")
        (self.mods_dir / "duplicate.zip.client").write_text("client", encoding="utf-8")
        manager = self._build_manager()

        with self.assertRaisesRegex(RuntimeError, "conflicting physical representations"):
            await manager.reload_mods()

    async def test_server_and_separate_client_representations_conflict(self) -> None:
        client_mods_dir = self.app_dir / "client-mods"
        client_mods_dir.mkdir()
        (self.mods_dir / "duplicate.zip").write_text("enabled", encoding="utf-8")
        (client_mods_dir / "duplicate.zip").write_text("client", encoding="utf-8")
        manager = self._build_manager(client_mods_dir=client_mods_dir)

        with self.assertRaisesRegex(RuntimeError, "conflicting physical representations"):
            await manager.reload_mods()

    async def test_add_and_remove_client_only_mod_in_separate_folder(self) -> None:
        client_mods_dir = self.app_dir / "client-mods"
        manager = self._build_manager(client_mods_dir=client_mods_dir)

        added = await manager.add(
            self._write_source_file("client.zip"),
            placement=ModPlacement.CLIENT_ONLY,
        )

        self.assertIs(added.cfg.placement, ModPlacement.CLIENT_ONLY)
        self.assertIs(added.mod_type, ModType.CLIENT)
        self.assertEqual(added.storage_path, client_mods_dir / "client.zip")
        self.assertTrue(added.storage_path.exists())

        removed = await manager.remove(added)

        self.assertFalse(removed.storage_path.exists())
        self.assertEqual(manager.index, {})

    async def test_remove_updates_index_and_db(self) -> None:
        manager = self._build_manager()
        await manager.add(self._write_source_file())

        removed = await manager.remove("example.zip")

        self.assertEqual(removed.name, "example.zip")
        self.assertFalse(removed.path.exists())
        self.assertEqual(manager.index, {})
        self.assertEqual(self.db_path.read_text(), "")

    async def test_set_coremod_persists_across_reload(self) -> None:
        manager = self._build_manager()
        await manager.add(self._write_source_file())

        updated = await manager.set_coremod("example.zip", True)

        self.assertTrue(updated.is_coremod_type)

        await manager.reload_mods()

        reloaded = manager.get("example.zip")
        self.assertTrue(reloaded.is_coremod_type)
        self.assertEqual(reloaded.mod_type, ModType.COREMOD)

    async def test_legacy_builtin_block_reason_migrates_to_builtin_mod_type(self) -> None:
        (self.mods_dir / "builtin.zip").write_text("payload", encoding="utf-8")
        self.db_path.write_text(
            (
                '{"name":"builtin.zip","directory":"%s","enabled":true,"version":null,"origin":"manual",'
                '"coremod":false,"download_block_reason":"builtin"}'
            )
            % self.mods_dir,
            encoding="utf-8",
        )
        manager = self._build_manager()

        await manager.reload_mods()

        reloaded = manager.get("builtin.zip")
        self.assertEqual(reloaded.cfg.mod_type, ModType.BUILTIN)

    async def test_legacy_server_only_block_reason_stays_regular_mod_type(self) -> None:
        (self.mods_dir / "server-only.zip").write_text("payload", encoding="utf-8")
        self.db_path.write_text(
            (
                '{"name":"server-only.zip","directory":"%s","enabled":true,"version":null,"origin":"manual",'
                '"coremod":false,"download_block_reason":"server_only"}'
            )
            % self.mods_dir,
            encoding="utf-8",
        )
        manager = self._build_manager()

        await manager.reload_mods()

        reloaded = manager.get("server-only.zip")
        self.assertEqual(reloaded.cfg.mod_type, ModType.REGULAR)

    async def test_set_download_block_reason_persists_across_reload(self) -> None:
        manager = self._build_manager()
        await manager.add(self._write_source_file())

        updated = await manager.set_download_block_reason("example.zip", ModDownloadBlockReason.OTHER)

        self.assertFalse(updated.downloadable)
        self.assertEqual(updated.download_block_label, "Not downloadable")

        await manager.reload_mods()

        reloaded = manager.get("example.zip")
        self.assertFalse(reloaded.downloadable)
        self.assertEqual(reloaded.download_block_reason, ModDownloadBlockReason.OTHER)

    async def test_refresh_observes_external_shared_metadata_changes(self) -> None:
        manager = self._build_manager()
        mod = await manager.add(self._write_source_file())
        await manager.set_download_block_reason(mod, ModDownloadBlockReason.OTHER)
        path = manager.shared_metadata.path
        document = json.loads(path.read_bytes())
        document["mods"][0]["friendly_name"] = "External edit"
        path.write_text(json.dumps(document))
        await manager.reload_mods()
        self.assertEqual(manager.get(mod.name).friendly, "External edit")
        with self.assertRaisesRegex(ValueError, "installation has changed"):
            await manager.remove(mod)
        path.unlink()
        await manager.reload_mods()
        self.assertTrue(manager.get(mod.name).downloadable)

    async def test_cancelled_property_write_rolls_back_placement_and_both_databases(self) -> None:
        manager = self._build_manager()
        mod = await manager.add(self._write_source_file())
        database = self.db_path.read_bytes()
        shared = manager.shared_metadata.snapshot()
        write = manager._write_mods
        loop = asyncio.get_running_loop()
        cancellation_requested = Event()

        def cancel_edit() -> None:
            edit.cancel()
            cancellation_requested.set()

        def cancel_after_write(mods: tuple[Mod, ...], *, original: bytes | None = None) -> bytes | None:
            written = write(mods, original=original)
            # A fast worker can finish before the event loop processes the cancellation.
            loop.call_soon_threadsafe(cancel_edit)
            if not cancellation_requested.wait(timeout=5):
                raise TimeoutError("The edit was not cancelled while the write was in progress.")
            return written

        with patch.object(manager, "_write_mods", side_effect=cancel_after_write):
            edit = asyncio.create_task(manager.update_properties(
                mod, mod_type=ModType.CLIENT, download_block_reason=None,
                metadata_overrides=ModMetadataOverrides(friendly_name="Changed"),
            ))
            with self.assertRaises(asyncio.CancelledError):
                await edit
        self.assertEqual(manager.shared_metadata.snapshot(), shared)
        self.assertEqual(self.db_path.read_bytes(), database)
        self.assertEqual(mod.friendly, mod.name)
        self.assertTrue(mod.enabled_path.is_file())
        self.assertFalse(mod.client_path.exists())

    async def test_platform_metadata_persists_across_reload(self) -> None:
        manager = self._build_manager()
        mod = await manager.add(self._write_source_file())
        mod.cfg.platforms = ModPlatformMetadata(
            modrinth=ModrinthModMetadata(
                page_url="https://modrinth.com/mod/example/version/version-id",
                project_id="project-slug",
                version_id="version-id",
                download_url="https://cdn.modrinth.com/data/project/version/example.zip",
            ),
            curseforge=CurseForgeModMetadata(
                page_url="https://www.curseforge.com/minecraft/mc-mods/example/files/456",
                project_id=123,
                file_id=456,
            ),
        )

        await manager.save_mods()
        await manager.reload_mods()

        reloaded = manager.get("example.zip")
        assert reloaded.cfg.platforms.modrinth is not None
        assert reloaded.cfg.platforms.curseforge is not None
        self.assertEqual(reloaded.cfg.platforms.modrinth.project_id, "project-slug")
        self.assertEqual(reloaded.cfg.platforms.curseforge.file_id, 456)

    async def test_update_properties_persists_classification_and_metadata_overrides(self) -> None:
        manager = self._build_manager()
        await manager.add(self._write_source_file())

        updated = await manager.update_properties(
            "example.zip",
            mod_type=ModType.CLIENT,
            download_block_reason=ModDownloadBlockReason.ARTIFACT,
            metadata_overrides=ModMetadataOverrides(
                friendly_name="Example Client Mod",
                version="2.4.0",
                origin="curated",
            ),
        )

        self.assertEqual(updated.mod_type, ModType.CLIENT)
        self.assertEqual(updated.friendly, "Example Client Mod")
        self.assertEqual(updated.version, "2.4.0")
        self.assertEqual(updated.origin, "curated")
        with self.assertRaises(ModuleNotFoundError):
            manager.get("Example Client Mod")
        self.assertIs(updated.cfg.placement, ModPlacement.CLIENT_ONLY)
        self.assertEqual(updated.storage_path, self.mods_dir / "example.zip.client")
        self.assertTrue(updated.storage_path.exists())
        self.assertFalse((self.mods_dir / "example.zip").exists())

        await manager.reload_mods()

        reloaded = manager.get("example.zip")
        self.assertEqual(reloaded.mod_type, ModType.CLIENT)
        self.assertIs(reloaded.cfg.placement, ModPlacement.CLIENT_ONLY)
        self.assertEqual(reloaded.storage_path, self.mods_dir / "example.zip.client")
        self.assertEqual(reloaded.download_block_reason, ModDownloadBlockReason.ARTIFACT)
        self.assertEqual(reloaded.cfg.metadata_overrides.friendly_name, "Example Client Mod")
        self.assertEqual(reloaded.version, "2.4.0")
        self.assertEqual(reloaded.origin, "curated")

    async def test_update_properties_restores_server_placement_for_non_client_type(self) -> None:
        manager = self._build_manager()
        mod = await manager.add(
            self._write_source_file(),
            placement=ModPlacement.CLIENT_ONLY,
        )

        updated = await manager.update_properties(
            mod,
            mod_type=ModType.REGULAR,
            download_block_reason=None,
            metadata_overrides=ModMetadataOverrides(),
        )

        self.assertIs(updated.cfg.placement, ModPlacement.SERVER_ENABLED)
        self.assertEqual(updated.storage_path, self.mods_dir / "example.zip")
        self.assertTrue(updated.storage_path.exists())
        self.assertFalse((self.mods_dir / "example.zip.client").exists())

    async def test_update_notes_persists_and_can_be_cleared(self) -> None:
        manager = self._build_manager()
        await manager.add(self._write_source_file())

        updated = await manager.update_notes("example.zip", notes="Install after the API mod.")

        self.assertEqual(updated.cfg.notes, "Install after the API mod.")
        await manager.reload_mods()
        self.assertEqual(manager.get("example.zip").cfg.notes, "Install after the API mod.")

        cleared = await manager.update_notes("example.zip", notes=None)

        self.assertIsNone(cleared.cfg.notes)

    async def test_update_properties_rejects_conflicting_client_representation(self) -> None:
        manager = self._build_manager()
        mod = await manager.add(self._write_source_file())
        client_path = self.mods_dir / "example.zip.client"
        client_path.write_text("conflict", encoding="utf-8")

        with self.assertRaisesRegex(RuntimeError, "multiple placements"):
            await manager.update_properties(
                mod,
                mod_type=ModType.CLIENT,
                download_block_reason=None,
                metadata_overrides=ModMetadataOverrides(),
            )

        self.assertIs(mod.mod_type, ModType.REGULAR)
        self.assertIs(mod.cfg.placement, ModPlacement.SERVER_ENABLED)
        self.assertEqual((self.mods_dir / "example.zip").read_text(encoding="utf-8"), "payload")
        self.assertEqual(client_path.read_text(encoding="utf-8"), "conflict")

    async def test_update_properties_persists_mod_page_links(self) -> None:
        manager = self._build_manager()
        await manager.add(self._write_source_file())
        mod_pages = (
            ModPageLink(name="Modrinth", url="https://modrinth.com/mod/example"),
            ModPageLink(name="CurseForge", url="https://www.curseforge.com/minecraft/mc-mods/example"),
        )

        await manager.update_properties(
            "example.zip",
            mod_type=ModType.REGULAR,
            download_block_reason=None,
            metadata_overrides=ModMetadataOverrides(),
            mod_pages=mod_pages,
        )
        await manager.reload_mods()

        self.assertEqual(manager.get("example.zip").cfg.mod_pages, mod_pages)

    async def test_apply_discovered_metadata_merges_exact_pages_without_reclassifying(self) -> None:
        manager = self._build_manager()
        mod = await manager.add(self._write_source_file())
        existing_page = ModPageLink(name="GitHub", url="https://github.com/example/mod")
        await manager.update_properties(
            mod,
            mod_type=ModType.CLIENT,
            download_block_reason=None,
            metadata_overrides=ModMetadataOverrides(),
            mod_pages=(existing_page,),
        )
        modrinth_page = ModPageLink(name="Modrinth", url="https://modrinth.com/mod/example")
        metadata = ModrinthModMetadata(
            page_url="https://modrinth.com/mod/example/version/version-id",
            project_id="project-id",
            version_id="version-id",
            download_url="https://cdn.modrinth.com/example.zip",
        )
        discovery = BulkLauncherMetadataEntry(
            mod_name=mod.name,
            friendly_name=mod.friendly,
            status=BulkLauncherMetadataStatus.EXACT,
            mod_pages=(modrinth_page,),
            platforms=ModPlatformMetadata(modrinth=metadata),
            suggested_mod_type=ModType.SERVER,
            matched_providers=(Provider.MODRINTH,),
        )

        await manager.apply_launcher_batch((LauncherUpdate(discovery, mod.installation_state()),))
        await manager.reload_mods()

        reloaded = manager.get(mod.name)
        self.assertEqual(reloaded.cfg.mod_pages, (existing_page, modrinth_page))
        self.assertEqual(reloaded.cfg.platforms.modrinth, metadata)
        self.assertIs(reloaded.mod_type, ModType.CLIENT)

    async def test_apply_discovered_metadata_can_apply_non_regular_type_suggestion(self) -> None:
        manager = self._build_manager()
        mod = await manager.add(self._write_source_file())
        metadata = ModrinthModMetadata(
            page_url="https://modrinth.com/mod/example/version/version-id",
            project_id="project-id",
            version_id="version-id",
            download_url="https://cdn.modrinth.com/example.zip",
        )
        discovery = BulkLauncherMetadataEntry(
            mod_name=mod.name,
            friendly_name=mod.friendly,
            status=BulkLauncherMetadataStatus.EXACT,
            platforms=ModPlatformMetadata(modrinth=metadata),
            suggested_mod_type=ModType.SERVER,
            matched_providers=(Provider.MODRINTH,),
        )

        app = Mock()
        manager.bind_app(app)
        app.check_running.return_value = True
        with self.assertRaisesRegex(ValueError, "Stop test_app"):
            await manager.apply_launcher_batch((LauncherUpdate(discovery, mod.installation_state(), apply_type=True),))
        self.assertIsNone(mod.cfg.platforms.modrinth)
        app.check_running.return_value = False
        await manager.apply_launcher_batch((LauncherUpdate(discovery, mod.installation_state(), apply_type=True),))
        await manager.reload_mods()
        self.assertIs(manager.get(mod.name).mod_type, ModType.SERVER)

    async def test_apply_discovered_client_type_moves_mod_to_client_placement(self) -> None:
        manager = self._build_manager()
        mod = await manager.add(self._write_source_file())
        metadata = ModrinthModMetadata(
            page_url="https://modrinth.com/mod/example/version/version-id",
            project_id="project-id",
            version_id="version-id",
            download_url="https://cdn.modrinth.com/example.zip",
        )
        discovery = BulkLauncherMetadataEntry(
            mod_name=mod.name,
            friendly_name=mod.friendly,
            status=BulkLauncherMetadataStatus.EXACT,
            platforms=ModPlatformMetadata(modrinth=metadata),
            suggested_mod_type=ModType.CLIENT,
            matched_providers=(Provider.MODRINTH,),
        )

        await manager.apply_launcher_batch((LauncherUpdate(discovery, mod.installation_state(), apply_type=True),))
        updated = manager.get(mod.name)

        self.assertIs(updated.mod_type, ModType.CLIENT)
        self.assertIs(updated.cfg.placement, ModPlacement.CLIENT_ONLY)
        self.assertEqual(updated.storage_path, self.mods_dir / "example.zip.client")
        self.assertTrue(updated.storage_path.exists())

    async def test_apply_discovered_metadata_rejects_unassignable_type_suggestions(self) -> None:
        manager = self._build_manager()
        mod = await manager.add(self._write_source_file())
        metadata = ModrinthModMetadata(
            page_url="https://modrinth.com/mod/example/version/version-id",
            project_id="project-id",
            version_id="version-id",
            download_url="https://cdn.modrinth.com/example.zip",
        )
        for suggested_type in (None, ModType.REGULAR, ModType.BUILTIN, ModType.YUKIBOT):
            with self.subTest(suggested_type=suggested_type):
                discovery = BulkLauncherMetadataEntry(
                    mod_name=mod.name,
                    friendly_name=mod.friendly,
                    status=BulkLauncherMetadataStatus.EXACT,
                    platforms=ModPlatformMetadata(modrinth=metadata),
                    suggested_mod_type=suggested_type,
                    matched_providers=(Provider.MODRINTH,),
                )
                with self.assertRaisesRegex(ValueError, "Only non-Regular"):
                    await manager.apply_launcher_batch((LauncherUpdate(discovery, mod.installation_state(), apply_type=True),))
                self.assertIs(mod.mod_type, ModType.REGULAR)
                self.assertIsNone(mod.cfg.platforms.modrinth)

    async def test_project_metadata_is_shared_across_scope_instances(self) -> None:
        first_app_dir = self.apps_dir / "first"
        second_app_dir = self.apps_dir / "second"
        first_mods_dir = first_app_dir / "mods"
        second_mods_dir = second_app_dir / "mods"
        first_mods_dir.mkdir(parents=True)
        second_mods_dir.mkdir(parents=True)
        first_source = self._write_source_file("sharedmod-1.0.zip")
        second_source = self._write_source_file("sharedmod-2.0.zip")

        def build_manager(*, name: str, app_dir: Path, mods_dir: Path) -> Mod_Manager:
            return Mod_Manager(
                App_Config(
                    name=name,
                    instance_key=name,
                    directory=app_dir,
                    apps_dir=self.apps_dir,
                    mods_dir=mods_dir,
                    join_host="127.0.0.1",
                    scope="shared-scope",
                ),
                mod_cls=_VersionedFileMod,
                db_path=self.temp_path / f"{name}.jsonl",
            )

        first = build_manager(name="first", app_dir=first_app_dir, mods_dir=first_mods_dir)
        second = build_manager(name="second", app_dir=second_app_dir, mods_dir=second_mods_dir)
        await first.add(first_source)
        await second.add(second_source)
        pages = (ModPageLink(name="GitHub", url="https://github.com/example/sharedmod"),)

        await first.update_properties(
            "sharedmod-1.0.zip",
            mod_type=ModType.CLIENT,
            download_block_reason=None,
            metadata_overrides=ModMetadataOverrides(
                friendly_name="Shared Mod",
                description="Shared description",
                version="1.0-local",
                origin="curated-first",
            ),
            mod_pages=pages,
            client_pack=ClientPackConfig(policy=ClientPackPolicy.OPTIONAL, default_selected=True),
        )
        with patch.object(_VersionedFileMod, "_read_metadata") as read_metadata:
            await second.reload_mods()
        read_metadata.assert_called_once_with()

        first_mod = first.get("sharedmod-1.0.zip")
        second_mod = second.get("sharedmod-2.0.zip")
        self.assertEqual(second_mod.friendly, "Shared Mod")
        self.assertEqual(second_mod.description, "Shared description")
        self.assertEqual(second_mod.mod_type, ModType.CLIENT)
        self.assertEqual(second_mod.cfg.placement, ModPlacement.CLIENT_ONLY)
        self.assertTrue(second_mod.client_path.exists())
        self.assertEqual(second_mod.cfg.mod_pages, pages)
        self.assertEqual(second_mod.version, "2.0")
        self.assertEqual(second_mod.origin, "manual")
        self.assertIs(second_mod.cfg.client_pack.policy, ClientPackPolicy.REQUIRED)
        self.assertEqual(first_mod.version, "1.0-local")
        self.assertEqual(first_mod.origin, "curated-first")
        self.assertIs(first_mod.cfg.client_pack.policy, ClientPackPolicy.OPTIONAL)

        shared_document = json.loads(
            (self.apps_dir / "mod-metadata;shared-scope.json").read_text(encoding="utf-8")
        )
        self.assertEqual(shared_document["mods"][0]["friendly_name"], "Shared Mod")
        for db_path in (self.temp_path / "first.jsonl", self.temp_path / "second.jsonl"):
            instance_payload = json.loads(db_path.read_text(encoding="utf-8"))
            self.assertIsNone(instance_payload["metadata_overrides"]["friendly_name"])
            self.assertIsNone(instance_payload["classification_override"])
            self.assertEqual(instance_payload["mod_pages"], [])

    async def test_running_sibling_blocks_only_affected_classification_edits(self) -> None:
        manager = self._build_manager(mod_cls=_VersionedFileMod)
        mod = await manager.add(self._write_source_file("shared-1.0.zip"))
        unrelated = await manager.add(self._write_source_file("other-1.0.zip"))
        folder = self.apps_dir / "sibling" / "mods"
        folder.mkdir(parents=True)
        sibling = Mod_Manager(
            App_Config(
                name="sibling", instance_key="sibling", scope=manager.scope,
                directory=folder.parent, apps_dir=self.apps_dir, mods_dir=folder,
            ),
            mod_cls=_VersionedFileMod,
        )
        app = Mock()
        sibling.bind_app(app)
        app.check_running.return_value = True
        sibling_path = folder / "shared-2.0.zip"
        sibling_path.write_bytes(b"running")

        with self.assertRaisesRegex(ValueError, "Stop sibling"):
            await manager.set_coremod(mod, True)
        with self.assertRaisesRegex(ValueError, "Stop sibling"):
            await manager.set_download_block_reason(mod, ModDownloadBlockReason.OTHER)
        with self.assertRaisesRegex(ValueError, "Stop sibling"):
            await manager.update_properties(
                mod, mod_type=ModType.CLIENT, download_block_reason=None, metadata_overrides=ModMetadataOverrides(),
            )
        self.assertIsNone(mod.cfg.classification_override)
        self.assertTrue(mod.enabled_path.is_file())
        self.assertFalse(manager.shared_metadata.path.exists())
        self.assertEqual(sibling.index, {})
        self.assertEqual(sibling.db_path.read_bytes(), b"")
        self.assertEqual(sibling_path.read_bytes(), b"running")
        await manager.set_coremod(unrelated, True)
        self.assertTrue(unrelated.is_coremod_type)
        for name in ("Friendly", None):
            await manager.update_properties(
                mod, mod_type=mod.mod_type, download_block_reason=None,
                metadata_overrides=ModMetadataOverrides(friendly_name=name),
            )
            self.assertIsNone(mod.cfg.classification_override)
            self.assertEqual(mod.friendly, name or mod.name)

        app.check_running.return_value = False
        await manager.update_properties(
            mod, mod_type=ModType.CLIENT, download_block_reason=None, metadata_overrides=ModMetadataOverrides(),
        )
        app.check_running.return_value = True
        with self.assertRaisesRegex(ValueError, "Stop sibling"):
            await sibling.reload_mods()
        self.assertTrue(sibling_path.is_file())
        app.check_running.return_value = False
        await sibling.reload_mods()
        self.assertTrue(sibling.get(sibling_path.name).client_path.is_file())

    async def test_legacy_instance_project_metadata_migrates_to_scope_store(self) -> None:
        mod_path = self.mods_dir / "legacy-1.0.zip"
        mod_path.write_text("payload", encoding="utf-8")
        page = ModPageLink(name="GitHub", url="https://github.com/example/legacy")
        legacy_config = Mod_Config(
            name=mod_path.name,
            directory=self.mods_dir,
            classification_override=ModClassificationOverride(mod_type=ModType.SERVER),
            metadata_overrides=ModMetadataOverrides(
                friendly_name="Legacy Shared Name",
                version="1.0-local",
                origin="legacy-instance",
            ),
            mod_pages=(page,),
        )
        self.db_path.write_text(legacy_config.model_dump_json(), encoding="utf-8")
        manager = self._build_manager(mod_cls=_VersionedFileMod)

        await manager.reload_mods()

        migrated = manager.get(mod_path.name)
        self.assertEqual(migrated.friendly, "Legacy Shared Name")
        self.assertEqual(migrated.mod_type, ModType.SERVER)
        self.assertEqual(migrated.cfg.mod_pages, (page,))
        self.assertEqual(migrated.version, "1.0-local")
        self.assertEqual(migrated.origin, "legacy-instance")
        instance_payload = json.loads(self.db_path.read_text(encoding="utf-8"))
        self.assertIsNone(instance_payload["metadata_overrides"]["friendly_name"])
        self.assertEqual(instance_payload["metadata_overrides"]["origin"], "legacy-instance")
        self.assertIsNone(instance_payload["classification_override"])
        self.assertEqual(instance_payload["mod_pages"], [])

    async def test_update_properties_persists_optional_client_pack_policy(self) -> None:
        manager = self._build_manager()
        await manager.add(self._write_source_file())

        await manager.update_properties(
            "example.zip",
            mod_type=ModType.CLIENT,
            download_block_reason=None,
            metadata_overrides=ModMetadataOverrides(),
            client_pack=ClientPackConfig(
                policy=ClientPackPolicy.OPTIONAL,
                default_selected=False,
            ),
        )
        await manager.reload_mods()

        client_pack = manager.get("example.zip").cfg.client_pack
        self.assertIs(client_pack.policy, ClientPackPolicy.OPTIONAL)
        self.assertFalse(client_pack.default_selected)

    async def test_update_client_pack_configs_persists_all_updates_in_one_operation(self) -> None:
        manager = self._build_manager()
        await manager.add(self._write_source_file("alpha.zip"))
        await manager.add(self._write_source_file("beta.zip"))
        updates = {
            "alpha.zip": ClientPackConfig(policy=ClientPackPolicy.OPTIONAL, default_selected=True),
            "beta.zip": ClientPackConfig(policy=ClientPackPolicy.REQUIRED),
        }

        updated = await manager.update_client_pack_configs(updates)
        await manager.reload_mods()

        self.assertEqual(tuple(mod.name for mod in updated), ("alpha.zip", "beta.zip"))
        self.assertEqual(manager.get("alpha.zip").cfg.client_pack, updates["alpha.zip"])
        self.assertEqual(manager.get("beta.zip").cfg.client_pack, updates["beta.zip"])

    async def test_explicit_regular_classification_overrides_detected_server_type(self) -> None:
        manager = self._build_manager(mod_cls=_DetectedServerMod)
        detected = await manager.add(self._write_source_file())
        self.assertEqual(detected.mod_type, ModType.SERVER)

        await manager.update_properties(
            detected,
            mod_type=ModType.REGULAR,
            download_block_reason=None,
            metadata_overrides=ModMetadataOverrides(),
        )
        await manager.reload_mods()

        reloaded = manager.get("example.zip")
        self.assertEqual(reloaded.mod_type, ModType.REGULAR)
        self.assertIsNone(reloaded.download_block_reason)

    async def test_client_pack_choice_group_persists_when_valid(self) -> None:
        manager = self._build_manager()
        first = await manager.add(self._write_source_file("first.zip"))
        second = await manager.add(self._write_source_file("second.zip"))
        first.cfg.client_pack = ClientPackConfig(
            policy=ClientPackPolicy.ALTERNATIVE,
            choice_group="map_renderer",
            default_choice=True,
        )
        second.cfg.client_pack = ClientPackConfig(
            policy=ClientPackPolicy.ALTERNATIVE,
            choice_group="map_renderer",
        )

        await manager.save_mods()
        await manager.reload_mods()

        self.assertEqual(manager.get("first.zip").cfg.client_pack.choice_group, "map_renderer")
        self.assertTrue(manager.get("first.zip").cfg.client_pack.default_choice)

    async def test_client_pack_uses_configured_defaults_without_submitted_selection(self) -> None:
        manager = await self._build_client_pack_manager()

        entries = build_client_pack_entries(
            manager,
            ClientPackSelection(),
            client_overrides_dir=None,
        )

        self.assertEqual(
            {entry.archive_path.as_posix() for entry in entries},
            {"required.zip", "client.zip", "optional-default.zip", "choice-default.zip"},
        )

    def test_client_pack_candidate_matrix(self) -> None:
        manager = self._build_manager()
        shared = self._insert_existing_mod(manager, "shared.zip")
        client_side = self._insert_existing_mod(manager, "client-side.zip", mod_type=ModType.CLIENT)
        client_only = self._insert_existing_mod(
            manager,
            "client-only.zip",
            placement=ModPlacement.CLIENT_ONLY,
            mod_type=ModType.CLIENT,
        )
        disabled = self._insert_existing_mod(
            manager,
            "disabled.zip",
            placement=ModPlacement.SERVER_DISABLED,
        )
        server = self._insert_existing_mod(manager, "server.zip", mod_type=ModType.SERVER)

        entries = build_client_pack_entries(
            manager,
            ClientPackSelection(),
            client_overrides_dir=None,
        )

        self.assertEqual(
            {entry.archive_path.as_posix() for entry in entries},
            {shared.name, client_side.name, client_only.name, server.name},
        )
        self.assertTrue(shared.client_pack_eligible)
        self.assertTrue(client_side.client_pack_eligible)
        self.assertTrue(client_only.client_pack_eligible)
        self.assertFalse(disabled.client_pack_eligible)
        self.assertTrue(server.client_pack_eligible)

    async def test_server_mod_is_directly_downloadable_and_can_be_included_in_client(self) -> None:
        manager = self._build_manager(mod_cls=_DetectedServerMod)
        server = await manager.add(self._write_source_file("server.zip"))

        self.assertIs(server.mod_type, ModType.SERVER)
        self.assertTrue(server.downloadable)
        self.assertTrue(server.cfg.client_pack.included_in_client)
        self.assertTrue(server.client_pack_eligible)
        self.assertEqual(
            download_paths(manager, (server.name,), default_enabled_only=False),
            (server.storage_path,),
        )

        self.assertEqual(
            tuple(
                entry.mod_name
                for entry in build_client_pack_entries(
                    manager,
                    ClientPackSelection(),
                    client_overrides_dir=None,
                )
                if isinstance(entry, ModArchiveEntry)
            ),
            (server.name,),
        )

    def test_client_pack_rejects_explicitly_selected_disabled_mod(self) -> None:
        manager = self._build_manager()
        disabled = self._insert_existing_mod(
            manager,
            "disabled.zip",
            placement=ModPlacement.SERVER_DISABLED,
        )

        with self.assertRaisesRegex(ClientPackValidationError, "not eligible.*disabled.zip"):
            build_client_pack_entries(
                manager,
                ClientPackSelection(
                    selected_mod_names=frozenset({disabled.name}),
                    supplied=True,
                ),
                client_overrides_dir=None,
            )

    def test_client_pack_rejects_duplicate_resolved_mods(self) -> None:
        manager = self._build_manager()
        selected = self._insert_existing_mod(manager, "duplicate.zip")
        manager.list_mods = Mock(return_value=[selected, selected])

        with self.assertRaisesRegex(ClientPackValidationError, "duplicate.zip"):
            build_client_pack_entries(
                manager,
                ClientPackSelection(),
                client_overrides_dir=None,
            )

    def test_client_pack_accepts_server_mod_with_legacy_server_only_reason(self) -> None:
        manager = self._build_manager()
        server = self._insert_existing_mod(
            manager,
            "server.zip",
            mod_type=ModType.SERVER,
            download_block_reason=ModDownloadBlockReason.SERVER_ONLY,
        )

        entries = build_client_pack_entries(
            manager,
            ClientPackSelection(
                selected_mod_names=frozenset({server.name}),
                supplied=True,
            ),
            client_overrides_dir=None,
        )

        self.assertIsNone(server.download_block_reason)
        self.assertEqual(len(entries), 1)
        assert isinstance(entries[0], ModArchiveEntry)
        self.assertEqual(entries[0].mod_name, server.name)

    def test_client_only_mod_requires_client_side_classification(self) -> None:
        manager = self._build_manager()
        client = self._insert_existing_mod(
            manager,
            "client.zip",
            placement=ModPlacement.CLIENT_ONLY,
            mod_type=ModType.REGULAR,
        )

        with self.assertRaisesRegex(ValueError, "requires client-side classification"):
            manager.validate_client_pack_configuration()
        with self.assertRaisesRegex(ValueError, "requires client-side classification"):
            _ = client.client_pack_eligible
        with self.assertRaisesRegex(ClientPackValidationError, "requires client-side classification"):
            build_client_pack_entries(
                manager,
                ClientPackSelection(),
                client_overrides_dir=None,
            )

    async def test_client_pack_uses_explicit_optional_and_alternative_selection(self) -> None:
        manager = await self._build_client_pack_manager()

        entries = build_client_pack_entries(
            manager,
            ClientPackSelection(
                selected_mod_names=frozenset({"optional-explicit.zip", "choice-explicit.zip"}),
                supplied=True,
            ),
            client_overrides_dir=None,
        )

        self.assertEqual(
            {entry.archive_path.as_posix() for entry in entries},
            {"required.zip", "client.zip", "optional-explicit.zip", "choice-explicit.zip"},
        )

    async def test_client_pack_rejects_multiple_explicit_alternatives(self) -> None:
        manager = await self._build_client_pack_manager()

        with self.assertRaisesRegex(ClientPackValidationError, "multiple selections"):
            build_client_pack_entries(
                manager,
                ClientPackSelection(
                    selected_mod_names=frozenset({"choice-default.zip", "choice-explicit.zip"}),
                    supplied=True,
                ),
                client_overrides_dir=None,
            )

    async def test_client_pack_does_not_bypass_download_block_for_required_file(self) -> None:
        manager = self._build_manager()
        blocked = await manager.add(self._write_source_file("blocked.zip"))
        blocked.cfg.classification_override = ModClassificationOverride(
            mod_type=ModType.CLIENT,
            download_block_reason=ModDownloadBlockReason.ARTIFACT,
        )

        with self.assertRaisesRegex(ClientPackValidationError, "must be downloadable"):
            build_client_pack_entries(
                manager,
                ClientPackSelection(),
                client_overrides_dir=None,
            )

    async def test_server_and_admin_pack_selection_respects_purpose(self) -> None:
        manager = self._build_manager()
        shared = await manager.add(self._write_source_file("shared.zip"))
        disabled = await manager.add(self._write_source_file("disabled.zip"))
        await manager.set_enabled(disabled, False)
        client = await manager.add(
            self._write_source_file("client.zip"),
            placement=ModPlacement.CLIENT_ONLY,
        )
        server = await manager.add(self._write_source_file("server.zip"))
        server.cfg.classification_override = ModClassificationOverride(
            mod_type=ModType.SERVER,
            download_block_reason=ModDownloadBlockReason.SERVER_ONLY,
        )

        server_entries = build_server_pack_entries(manager)
        admin_entries = build_admin_pack_entries(manager)

        self.assertEqual({entry.mod_name for entry in server_entries}, {shared.name, server.name})
        self.assertEqual(
            {entry.mod_name for entry in admin_entries},
            {shared.name, disabled.name, client.name, server.name},
        )

    async def test_client_pack_choice_group_requires_one_default(self) -> None:
        manager = self._build_manager()
        first = await manager.add(self._write_source_file("first.zip"))
        second = await manager.add(self._write_source_file("second.zip"))
        first.cfg.client_pack = ClientPackConfig(
            policy=ClientPackPolicy.ALTERNATIVE,
            choice_group="map_renderer",
        )
        second.cfg.client_pack = ClientPackConfig(
            policy=ClientPackPolicy.ALTERNATIVE,
            choice_group="map_renderer",
        )

        with self.assertRaisesRegex(ValueError, "exactly one default"):
            await manager.save_mods()

    async def test_remove_rejects_breaking_a_client_pack_choice_group_before_deleting_file(self) -> None:
        manager = self._build_manager()
        first = await manager.add(self._write_source_file("first.zip"))
        second = await manager.add(self._write_source_file("second.zip"))
        first.cfg.client_pack = ClientPackConfig(
            policy=ClientPackPolicy.ALTERNATIVE,
            choice_group="map_renderer",
            default_choice=True,
        )
        second.cfg.client_pack = ClientPackConfig(
            policy=ClientPackPolicy.ALTERNATIVE,
            choice_group="map_renderer",
        )
        await manager.save_mods()

        with self.assertRaisesRegex(ValueError, "at least two mods"):
            await manager.remove(second)

        self.assertTrue(second.path.exists())
        self.assertIs(manager.get(second.name), second)

    async def test_download_paths_skip_blocked_mods_for_batch_downloads(self) -> None:
        manager = self._build_manager()
        downloadable = await manager.add(self._write_source_file("downloadable.zip"))
        blocked = await manager.add(self._write_source_file("server-only.zip"))
        await manager.set_download_block_reason(blocked, ModDownloadBlockReason.OTHER)

        paths = download_paths(manager, default_enabled_only=False)

        self.assertEqual(paths, (downloadable.path,))

        entries = download_entries(manager, default_enabled_only=False)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].source_path, downloadable.storage_path)
        self.assertEqual(entries[0].archive_path.as_posix(), downloadable.logical_archive_name)
        self.assertEqual(entries[0].mod_name, downloadable.name)
        self.assertIs(entries[0].placement, ModPlacement.SERVER_ENABLED)
        self.assertIs(entries[0].mod_type, ModType.REGULAR)
        self.assertIs(entries[0].client_pack_policy, ClientPackPolicy.REQUIRED)

    async def test_download_paths_reject_blocked_direct_download(self) -> None:
        manager = self._build_manager()
        blocked = await manager.add(self._write_source_file("server-only.zip"))
        await manager.set_download_block_reason(blocked, ModDownloadBlockReason.OTHER)

        with self.assertRaises(NonDownloadableModError):
            download_paths(manager, (blocked.name,), default_enabled_only=False)


if __name__ == "__main__":
    unittest.main()
