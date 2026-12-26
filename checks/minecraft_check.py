from __future__ import annotations

import asyncio
import json
import threading
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, Never, cast
from unittest.mock import AsyncMock, Mock, call, patch

import config
from _relay_embeds import build_app_lifecycle_embed
from apps._console import ConsoleResponseSource, execute_console_action
from apps.minecraft import recipes
from apps._config import Mod_Config, ModType
from apps.minecraft import (
    Activities as MinecraftActivities,
)
from apps.minecraft import (
    Minecraft,
    Minecraft_Config,
    Mod_MC,
    Players,
    _detect_minecraft_mod_version,
    _squaremap_internal_webserver_port,
)


_MAP_ENDPOINTS = {
    "PUBLIC_BASE_URL": "https://maps.example.com",
    "PUBLIC_ADDR": "play.example.com",
    "PUBLIC_IP": "",
}


class _RecordingActivityManager:
    def __init__(self) -> None:
        self.registered: list[object] = []
        self.deregistered: list[object] = []

    def register(self, provider: object) -> None:
        self.registered.append(provider)

    def deregister(self, provider: object) -> None:
        self.deregistered.append(provider)


class MinecraftConsoleActionTests(unittest.IsolatedAsyncioTestCase):
    def _console_app(self) -> Minecraft:
        app = cast(Minecraft, object.__new__(Minecraft))
        app.friendly = "Minecraft Test"
        app.cfg = SimpleNamespace(rcon_requires_online_players=False)
        app._relay = SimpleNamespace(send=AsyncMock(side_effect=["saved", "stopped"]))
        return app

    async def test_stop_server_sends_save_all_before_stop(self) -> None:
        app = self._console_app()
        action = next(action for action in app.console_actions if action.key == "stop_server")

        result = await execute_console_action(
            app=app,
            is_running=lambda: True,
            action=action,
            raw_value=None,
        )

        self.assertEqual(
            app._relay.send.await_args_list,
            [
                call("save-all"),
                call("stop"),
            ],
        )
        self.assertEqual(result.summary, "Minecraft Test: save-all and stop requested.")
        self.assertEqual(result.text, "stopped")
        self.assertEqual(result.source, ConsoleResponseSource.RCON)


class MinecraftRuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.app = object.__new__(Minecraft)
        self.app.name = "minecraft_demo"
        self.app._activities = SimpleNamespace(stop=AsyncMock())
        self.app._players = SimpleNamespace(stop=AsyncMock())
        self.app._relay = SimpleNamespace(is_connected=False, teardown=AsyncMock())
        self.app._terminate = AsyncMock()
        self.app._drain_stderr_task = AsyncMock()

    async def test_player_polling_preserves_log_events_received_during_startup(self) -> None:
        players = Players(self.app)
        players.reset_session()
        players.note_uuid("Alice", "12345678-1234-1234-1234-123456789abc")
        await players.start()
        try:
            self.assertTrue(players.has_seen("Alice"))
        finally:
            await players.stop()
        self.assertFalse(players.has_seen("Alice"))

    async def test_early_exit_retains_exit_code_instead_of_waiting_for_readiness(self) -> None:
        self.app.process = Mock()
        self.app.process.poll.return_value = 2
        with self.assertRaisesRegex(RuntimeError, "exited during startup"):
            await asyncio.wait_for(self.app._start_runtime(), 1)
        self.assertIsNone(self.app.process)
        self.assertEqual(self.app.consume_unexpected_stop_exit_code(), 2)
        self.app._relay.teardown.assert_awaited_once()
        self.app._terminate.assert_not_awaited()

    async def test_stop_discards_relay_even_without_a_log_reader(self) -> None:
        self.assertTrue(await self.app.stop())
        self.app._terminate.assert_awaited_once()
        self.app._relay.teardown.assert_awaited_once()

    async def test_graceful_stop_releases_the_socket_before_restart(self) -> None:
        self.app._relay.is_connected = True
        self.app._tail = tail = SimpleNamespace(stop=AsyncMock())
        with patch("apps.minecraft._request_graceful_stop", new_callable=AsyncMock) as request:
            self.assertFalse(await self.app.stop())
        request.assert_awaited_once_with(self.app)
        self.app._terminate.assert_not_awaited()
        self.app._relay.teardown.assert_awaited_once()
        tail.stop.assert_awaited_once()
        self.assertIsNone(self.app._tail)


class MinecraftModVersionDetectionTests(unittest.TestCase):
    def test_detects_versions_from_current_sample_file_names(self) -> None:
        cases = {
            "ChatImage-1.4.7+1.20.1+forge.jar": "1.4.7",
            "cloth-config-11.1.136-forge.jar": "11.1.136",
            "appleskin-forge-mc1.20.1-2.5.1.jar": "2.5.1",
            "chat_heads-0.13.18-forge-1.20.jar": "0.13.18",
            "Controlling-forge-1.20.1-12.0.2.jar": "12.0.2",
            "Jade-1.20.1-Forge-11.13.1.jar": "11.13.1",
            "modelfix-1.15.jar": "1.15",
            "modernfix-forge-5.23.1+mc1.20.1.jar": "5.23.1",
            "comforts-forge-6.4.0+1.20.1.jar": "6.4.0",
            "fallingleaves-1.20.1-2.1.2.jar": "2.1.2",
            "MouseTweaks-forge-mc1.20.1-2.25.1.jar": "2.25.1",
            "NoChatReports-FORGE-1.20.1-v2.2.2.jar": "2.2.2",
            "Searchables-forge-1.20.1-1.0.3.jar": "1.0.3",
            "bellsandwhistles-0.4.5-1.20.x-Create6.0+.jar": "0.4.5",
        }

        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(_detect_minecraft_mod_version(name), expected)

    def test_detects_human_friendly_names_from_current_sample_file_names(self) -> None:
        cases = {
            "ChatImage-1.4.7+1.20.1+forge.jar": "Chat Image",
            "cloth-config-11.1.136-forge.jar": "Cloth Config",
            "NoChatReports-FORGE-1.20.1-v2.2.2.jar": "No Chat Reports",
            "bellsandwhistles-0.4.5-1.20.x-Create6.0+.jar": "Bellsandwhistles",
        }

        for name, expected in cases.items():
            with self.subTest(name=name):
                mod = Mod_MC(Mod_Config(name=name, directory=Path(".")))
                mod.sync_metadata()
                self.assertEqual(mod.friendly, expected)

    def test_prefers_embedded_mod_display_names_across_supported_loaders(self) -> None:
        metadata_cases = {
            "forge.jar": (
                "META-INF/mods.toml",
                'modLoader="javafml"\n[[mods]]\nmodId="example"\ndisplayName="Forge Display Name"\n',
                "Forge Display Name",
            ),
            "neoforge.jar": (
                "META-INF/neoforge.mods.toml",
                'modLoader="javafml"\n[[mods]]\nmodId="example"\ndisplayName="NeoForge Display Name"\n',
                "NeoForge Display Name",
            ),
            "fabric.jar": (
                "fabric.mod.json",
                json.dumps({"schemaVersion": 1, "id": "example", "name": "Fabric Display Name"}),
                "Fabric Display Name",
            ),
            "quilt.jar": (
                "quilt.mod.json",
                json.dumps(
                    {
                        "quilt_loader": {
                            "id": "example",
                            "metadata": {"name": "Quilt Display Name"},
                        }
                    }
                ),
                "Quilt Display Name",
            ),
        }

        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            for filename, (metadata_path, metadata_text, expected) in metadata_cases.items():
                with self.subTest(filename=filename):
                    mod_path = directory / filename
                    with zipfile.ZipFile(mod_path, "w") as archive:
                        archive.writestr(metadata_path, metadata_text)
                    mod = Mod_MC(Mod_Config(name=filename, directory=directory))
                    mod.sync_metadata()
                    self.assertEqual(mod.friendly, expected)

    def test_prefers_embedded_version_over_filename_version(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            filename = "bellsandwhistles-0.4.5-1.20.x-Create6.0+.jar"
            mod_path = directory / filename
            with zipfile.ZipFile(mod_path, "w") as archive:
                archive.writestr(
                    "META-INF/mods.toml",
                    'modLoader="javafml"\n[[mods]]\nmodId="bellsandwhistles"\n'
                    'version="0.4.3-1.20.x"\ndisplayName="Create: Bells & Whistles"\n',
                )

            mod = Mod_MC(Mod_Config(name=filename, directory=directory))
            mod.sync_metadata()

            self.assertEqual(mod.friendly, "Create: Bells & Whistles")
            self.assertEqual(mod.cfg.version, "0.4.3-1.20.x")

    def test_reads_version_and_homepage_across_supported_loaders(self) -> None:
        metadata_cases = {
            "forge.jar": (
                "META-INF/mods.toml",
                'modLoader="javafml"\n[[mods]]\nmodId="example"\nversion="2.1.0"\n'
                'displayName="Forge Example"\ndisplayURL="https://modrinth.com/mod/example"\n',
                "2.1.0",
                "https://modrinth.com/mod/example",
            ),
            "fabric.jar": (
                "fabric.mod.json",
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "id": "example",
                        "version": "3.2.1",
                        "name": "Fabric Example",
                        "contact": {"homepage": "https://example.com/fabric"},
                    }
                ),
                "3.2.1",
                "https://example.com/fabric",
            ),
            "quilt.jar": (
                "quilt.mod.json",
                json.dumps(
                    {
                        "quilt_loader": {
                            "id": "example",
                            "version": "4.3.2",
                            "metadata": {
                                "name": "Quilt Example",
                                "contact": {"homepage": "https://github.com/example/quilt"},
                            },
                        }
                    }
                ),
                "4.3.2",
                "https://github.com/example/quilt",
            ),
        }

        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            for filename, (metadata_path, metadata_text, version, homepage) in metadata_cases.items():
                with self.subTest(filename=filename):
                    with zipfile.ZipFile(directory / filename, "w") as archive:
                        archive.writestr(metadata_path, metadata_text)
                    mod = Mod_MC(Mod_Config(name=filename, directory=directory))

                    mod.sync_metadata()

                    self.assertEqual(mod.version, version)
                    self.assertEqual(len(mod.cfg.mod_pages), 1)
                    self.assertEqual(mod.cfg.mod_pages[0].url, homepage)

    def test_reads_description_across_supported_loaders(self) -> None:
        metadata_cases = {
            "forge.jar": (
                "META-INF/mods.toml",
                'modLoader="javafml"\n[[mods]]\nmodId="example"\ndescription="Forge example description."\n',
                "Forge example description.",
            ),
            "fabric.jar": (
                "fabric.mod.json",
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "id": "example",
                        "name": "Fabric Example",
                        "description": "Fabric example description.",
                    }
                ),
                "Fabric example description.",
            ),
            "quilt.jar": (
                "quilt.mod.json",
                json.dumps(
                    {
                        "quilt_loader": {
                            "id": "example",
                            "metadata": {
                                "name": "Quilt Example",
                                "description": "Quilt example description.",
                            },
                        }
                    }
                ),
                "Quilt example description.",
            ),
        }

        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            for filename, (metadata_path, metadata_text, description) in metadata_cases.items():
                with self.subTest(filename=filename):
                    with zipfile.ZipFile(directory / filename, "w") as archive:
                        archive.writestr(metadata_path, metadata_text)
                    mod = Mod_MC(Mod_Config(name=filename, directory=directory))

                    mod.sync_metadata()

                    self.assertEqual(mod.description, description)

    def test_resolves_forge_version_placeholder_from_jar_manifest(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            filename = "example-forge-1.20.1-1.4.2.jar"
            with zipfile.ZipFile(directory / filename, "w") as archive:
                archive.writestr(
                    "META-INF/mods.toml",
                    'modLoader="javafml"\n[[mods]]\nmodId="example"\n'
                    'version="${file.jarVersion}"\ndisplayName="Example"\n',
                )
                archive.writestr(
                    "META-INF/MANIFEST.MF",
                    "Manifest-Version: 1.0\nImplementation-Version: 7.6.5\n",
                )
            mod = Mod_MC(Mod_Config(name=filename, directory=directory))

            mod.sync_metadata()

        self.assertEqual(mod.version, "7.6.5")

    def test_falls_back_to_filename_when_embedded_version_is_unresolved(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            filename = "example-forge-1.20.1-1.4.2.jar"
            with zipfile.ZipFile(directory / filename, "w") as archive:
                archive.writestr(
                    "META-INF/mods.toml",
                    'modLoader="javafml"\n[[mods]]\nmodId="example"\n'
                    'version="${file.jarVersion}"\ndisplayName="Example"\n',
                )
            mod = Mod_MC(Mod_Config(name=filename, directory=directory))

            mod.sync_metadata()

        self.assertEqual(mod.version, "1.4.2")

    def test_reads_metadata_from_disabled_mod_archive(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            filename = "example-forge-1.20.1-1.0.0.jar"
            disabled_path = (directory / filename).with_suffix(".disabled")
            with zipfile.ZipFile(disabled_path, "w") as archive:
                archive.writestr(
                    "META-INF/mods.toml",
                    'modLoader="javafml"\n[[mods]]\nmodId="example"\ndisplayName="Disabled Example"\n',
                )

            mod = Mod_MC(Mod_Config(name=filename, directory=directory, enabled=False))
            mod.sync_metadata()

            self.assertEqual(mod.friendly, "Disabled Example")
            self.assertFalse(mod.cfg.enabled)

    def test_malformed_embedded_metadata_falls_back_to_filename(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            filename = "FallbackName-forge-1.20.1-1.0.0.jar"
            mod_path = directory / filename
            with zipfile.ZipFile(mod_path, "w") as archive:
                archive.writestr("META-INF/mods.toml", "this is not = valid toml [[[")

            mod = Mod_MC(Mod_Config(name=filename, directory=directory))
            mod.sync_metadata()

            self.assertEqual(mod.friendly, "Fallback Name")

    def test_squaremap_mod_uses_server_side_classification(self) -> None:
        mod = Mod_MC(Mod_Config(name="squaremap-forge-mc1.20.1-1.2.0.jar", directory=Path(".")))
        mod.sync_metadata()

        self.assertIs(mod.mod_type, ModType.SERVER)
        self.assertIsNone(mod.cfg.download_block_reason)

    def test_started_embed_includes_squaremap_link(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            app = object.__new__(Minecraft)
            app.name = "minecraft_alpha"
            app.friendly = "Minecraft Alpha"
            app.scope = "minecraft"
            app.directory = directory
            app.manage_embed_color = 0x22C55E
            app.mods = cast(
                Any,
                SimpleNamespace(
                    list_mods=lambda state=None: [
                    Mod_MC(Mod_Config(name="squaremap-forge-mc1.20.1-1.2.0.jar", directory=directory / "mods"))
                    ]
                ),
            )
            app.cfg = Minecraft_Config(
                name=app.name,
                instance_key="alpha",
                friendly_name=app.friendly,
                directory=directory,
                apps_dir=directory,
                scope="minecraft",
                join_host="play.example.com",
                join_port=25565,
            )

            with patch.dict(vars(config), _MAP_ENDPOINTS):
                embed = build_app_lifecycle_embed(app, started=True)

        self.assertEqual(
            embed.description,
            "Join: `play.example.com:25565`\n[Squaremap](https://maps.example.com/squaremap/?world=minecraft_overworld)",
        )

    def test_started_embed_omits_squaremap_link_when_mod_is_disabled(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            app = object.__new__(Minecraft)
            app.name = "minecraft_alpha"
            app.friendly = "Minecraft Alpha"
            app.scope = "minecraft"
            app.directory = directory
            app.manage_embed_color = 0x22C55E
            disabled_squaremap_mod = Mod_MC(
                Mod_Config(
                    name="squaremap-forge-mc1.20.1-1.2.0.jar",
                    directory=directory / "mods",
                    enabled=False,
                )
            )
            app.mods = cast(
                Any,
                SimpleNamespace(
                    list_mods=lambda state=None: [] if state is True else [disabled_squaremap_mod]
                ),
            )
            app.cfg = Minecraft_Config(
                name=app.name,
                instance_key="alpha",
                friendly_name=app.friendly,
                directory=directory,
                apps_dir=directory,
                scope="minecraft",
                join_host="play.example.com",
                join_port=25565,
            )

            with patch.dict(vars(config), _MAP_ENDPOINTS):
                embed = build_app_lifecycle_embed(app, started=True)

        self.assertEqual(embed.description, "Join: `play.example.com:25565`")


class MinecraftBackgroundTaskCancellationTests(unittest.TestCase):
    def test_delete_save_file_protects_current_world_directory(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            world_dir = root / "world"
            world_dir.mkdir()
            (world_dir / "level.dat").write_text("save-data", encoding="utf-8")
            app = cast(Any, object.__new__(Minecraft))
            app.directory = root
            app.settings = None
            app.check_running = lambda: False

            with self.assertRaisesRegex(ValueError, "Select another save"):
                app.delete_save_file(file_id="world/world")
            self.assertTrue(world_dir.exists())

    def test_migrate_legacy_yukibot_data_copies_recipe_book_and_item_registry(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            legacy_recipe_book_path = directory / "yukibot" / "recipes.json"
            legacy_recipe_book_path.parent.mkdir(parents=True)
            legacy_recipe_book_path.write_text('{"schema_version":1,"mutations":[]}\n', encoding="utf-8")
            legacy_item_registry_path = directory / "yukibot" / "registries" / "items.json"
            legacy_item_registry_path.parent.mkdir(parents=True)
            legacy_item_registry_path.write_text(
                '{"schema_version":1,"generated_at_epoch_ms":1,"item_ids":["minecraft:stone"]}\n',
                encoding="utf-8",
            )
            recipes.migrate_legacy_data(directory)

            self.assertEqual(
                (directory / ".yukibot" / "recipes.json").read_text(encoding="utf-8"),
                legacy_recipe_book_path.read_text(encoding="utf-8"),
            )
            self.assertEqual(
                (directory / ".yukibot" / "registries" / "items.json").read_text(encoding="utf-8"),
                legacy_item_registry_path.read_text(encoding="utf-8"),
            )

    def test_squaremap_internal_webserver_port_reads_enabled_configuration(self) -> None:
        with TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.yml"
            config_path.write_text(
                "settings:\n  internal-webserver:\n    enabled: true\n    port: 18080\n",
                encoding="utf-8",
            )

            self.assertEqual(_squaremap_internal_webserver_port(config_path), 18080)

    def test_squaremap_internal_webserver_port_omits_disabled_listener(self) -> None:
        with TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.yml"
            config_path.write_text(
                "settings:\n  internal-webserver:\n    enabled: false\n    port: 18080\n",
                encoding="utf-8",
            )

            self.assertIsNone(_squaremap_internal_webserver_port(config_path))

    def test_squaremap_internal_webserver_port_rejects_a_non_file_config(self) -> None:
        with TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.yml"
            config_path.mkdir()

            with self.assertRaisesRegex(ValueError, "config is not a file"):
                _squaremap_internal_webserver_port(config_path)

    def test_cancel_background_task_handles_foreign_event_loop(self) -> None:
        app = object.__new__(Minecraft)
        app.name = "minecraft_alpha"

        task_ready = threading.Event()
        task_holder: dict[str, asyncio.Task[object]] = {}

        def run_task_loop() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

            async def wait_forever() -> None:
                current_task = asyncio.current_task()
                if current_task is None:
                    raise RuntimeError("Expected the background task to be available.")
                task_holder["task"] = current_task
                task_ready.set()
                await asyncio.Future()

            task = loop.create_task(wait_forever())
            try:
                loop.run_until_complete(task)
            except asyncio.CancelledError:
                pass
            finally:
                loop.close()

        thread = threading.Thread(target=run_task_loop)
        thread.start()
        self.assertTrue(task_ready.wait(timeout=1.0))

        task = task_holder["task"]
        asyncio.run(app._cancel_background_task(task, label="test background task", timeout_seconds=1.0))

        thread.join(timeout=1.0)
        self.assertFalse(thread.is_alive())
        self.assertTrue(task.done())


class MinecraftActivityTests(unittest.IsolatedAsyncioTestCase):
    async def test_minecraft_activities_stop_deregisters_registered_provider(self) -> None:
        activity_manager = _RecordingActivityManager()

        async def background_worker() -> Never:
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

        async def cancel_background_task(
            task: asyncio.Task[None],
            *,
            label: str,
            timeout_seconds: float = 5.0,
        ) -> None:
            del label, timeout_seconds
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        app = SimpleNamespace(
            activity_manager=activity_manager,
            _cancel_background_task=cancel_background_task,
            name="minecraft_alpha",
            providers=[],
        )
        app.set_activity_providers = lambda providers: setattr(app, "providers", list(providers))
        app.register_enabled_activity_providers = lambda: [activity_manager.register(provider) for provider in app.providers]
        app.deregister_activity_providers = lambda: [
            activity_manager.deregister(provider) for provider in app.providers
        ]
        activities = MinecraftActivities(cast(Any, app))
        provider = activities.providers[0]
        provider.task_funcs = [background_worker]

        await activities.start()
        await activities.stop()

        self.assertEqual(activity_manager.registered, [provider])
        self.assertEqual(activity_manager.deregistered, [provider])
        self.assertEqual(activities.tasks, set())


if __name__ == "__main__":
    unittest.main()
