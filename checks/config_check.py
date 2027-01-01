from __future__ import annotations

import json
import logging
import os
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir, closing, nullcontext
from datetime import date, datetime
from pathlib import Path, WindowsPath
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import Mock, call, patch

import hikari
from hikari import applications
from modmux.models import Provider

import authority_service
import config
import logging_support
from _json_data import decode_json
from _authority import AuthorityResource
from apps._config import (
    App_Config,
    AppVersion,
    ClientPackKubeJsScript,
    ClientPackMetadataConfig,
    ClientPackModSnapshot,
    ClientPackNameChange,
    ClientPackRelease,
    ModDistributionMode,
    mod_capabilities_for_scope,
    next_client_pack_version,
)
from bot_profiles import BotProfileName as ClusterMember
from dev_cluster import build_process_environment, settings_from_environment
from env_files import load_dotenv_values
from file_locking import exclusive_file_lock
from restart_targets import RestartTarget
from runtime_startup import require_supported_runtime


class ConfigEnvFlagTests(unittest.TestCase):
    def test_parse_env_flag_requires_explicit_true_value(self) -> None:
        self.assertTrue(config._parse_env_flag("True", var_name="INDEV"))
        self.assertFalse(config._parse_env_flag("False", var_name="INDEV"))
        self.assertFalse(config._parse_env_flag(None, var_name="INDEV"))

    def test_parse_env_flag_supports_an_enabled_default(self) -> None:
        self.assertTrue(config._parse_env_flag(None, var_name="FLAG", default=True))
        self.assertFalse(config._parse_env_flag("false", var_name="FLAG", default=True))

    def test_parse_env_flag_rejects_ambiguous_value(self) -> None:
        with self.assertRaisesRegex(ValueError, "INDEV must be a boolean flag"):
            config._parse_env_flag("development", var_name="INDEV")

    def test_node_api_token_secret_must_not_reuse_data_authority_token(self) -> None:
        with self.assertRaisesRegex(ValueError, "must be distinct"):
            config._resolve_node_api_token_secret("shared-secret", "shared-secret")

        self.assertEqual(
            config._resolve_node_api_token_secret("node-api-secret", "authority-secret"),
            "node-api-secret",
        )


class ConfigEnvLoadingTests(unittest.TestCase):
    def test_cluster_overrides_do_not_reload_values_from_the_root_env_file(self) -> None:
        base_env = {
            "BOT_TOKEN": "yuki-token",
            "ERIN_BOT_TOKEN": "erin-token",
            "REINA_BOT_TOKEN": "reina-token",
            "DATA_AUTHORITY_TOKEN": "authority-token",
            "STARTED_CHANNEL": "123456789012345678",
            "NODE_API_PORT": "9999",
            "DATA_AUTHORITY_PORT": "9998",
        }
        with TemporaryDirectory() as temporary:
            env_file = Path(temporary) / ".env"
            env_file.write_text("\n".join(f"{key}={value}" for key, value in base_env.items()), encoding="utf-8")
            settings = settings_from_environment(env=base_env, env_file=env_file)
            for member in ClusterMember:
                env = build_process_environment(base_env=base_env, settings=settings, member=member)
                with self.subTest(member=member), chdir(temporary), patch.dict(os.environ, env, clear=True):
                    loaded = config._load_env_settings()
                    self.assertEqual(loaded.bot_profile, member.value)
                    self.assertEqual(loaded.started_channel, env["STARTED_CHANNEL"] or None)
                    self.assertEqual(loaded.node_api_port, env["NODE_API_PORT"] or None)
                    self.assertIsNone(loaded.data_authority_port)
                    self.assertEqual(config._load_dotenv_env_vars(), {})

    def test_both_env_loaders_use_the_selected_file(self) -> None:
        with TemporaryDirectory() as temporary:
            env_file = Path(temporary) / "custom.env"
            env_file.write_text("BOT_PROFILE=reina\nREINA_BOT_TOKEN=custom-token\n", encoding="utf-8")
            with patch.dict(os.environ, {"YUKIBOT_ENV_FILE": str(env_file)}, clear=True):
                self.assertEqual(config._load_env_settings().bot_profile, "reina")
                self.assertEqual(config._load_dotenv_env_vars()["reina_bot_token"], "custom-token")

    def test_application_and_launcher_parse_the_same_dotenv_values(self) -> None:
        with TemporaryDirectory() as temporary:
            env_file = Path(temporary) / "custom.env"
            env_file.write_text(
                'HOST=example.test\nPUBLIC_BASE_URL=https://${HOST} # comment\nERIN_BOT_TOKEN="erin#token" # comment\n',
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"YUKIBOT_ENV_FILE": str(env_file)}, clear=True):
                launcher_values = load_dotenv_values(env_file)
                self.assertEqual(
                    config._load_dotenv_env_vars(),
                    {key.casefold(): value for key, value in launcher_values.items()},
                )
                self.assertEqual(config._load_env_settings().public_base_url, launcher_values["PUBLIC_BASE_URL"])


class AppModCapabilitiesTests(unittest.TestCase):
    def test_minecraft_supports_launcher_client_packs(self) -> None:
        capabilities = mod_capabilities_for_scope("minecraft")

        self.assertEqual(capabilities.mode, ModDistributionMode.MINECRAFT_LAUNCHER_PACK)
        self.assertTrue(capabilities.supports_client_pack)
        self.assertTrue(capabilities.supports_launcher_formats)
        self.assertTrue(capabilities.include_client_overrides)
        self.assertEqual(
            capabilities.launcher_metadata_providers,
            (Provider.MODRINTH, Provider.CURSEFORGE),
        )

    def test_client_pack_versions_are_date_based_and_sequence_same_day_releases(self) -> None:
        published_on = date(2026, 7, 4)

        self.assertEqual(next_client_pack_version(None, published_on=published_on), "2026-07-04")
        self.assertEqual(
            next_client_pack_version("2026-07-04", published_on=published_on),
            "2026-07-04.2",
        )
        self.assertEqual(
            next_client_pack_version("2026-07-04.2", published_on=published_on),
            "2026-07-04.3",
        )
        self.assertEqual(next_client_pack_version("7", published_on=published_on), "2026-07-04")

    def test_client_pack_release_normalises_and_requires_versioned_changes(self) -> None:
        release = ClientPackRelease(version=" 2026-07-04 ", changelog=" Added renderer options. ")

        self.assertEqual(release.version, "2026-07-04")
        self.assertEqual(release.changelog, "Added renderer options.")
        with self.assertRaisesRegex(ValueError, "requires a version"):
            ClientPackRelease(version="", changelog="Changes")
        with self.assertRaisesRegex(ValueError, "requires a changelog"):
            ClientPackRelease(version="2026-07-04", changelog="  ")

    def test_client_pack_kubejs_paths_are_typed_and_restricted_to_pack_folders(self) -> None:
        script = ClientPackKubeJsScript(
            relative_path=" server_scripts/recipes/custom.js ",
            included=False,
        )

        self.assertEqual(script.relative_path, "server_scripts/recipes/custom.js")
        self.assertFalse(script.included)
        for path in ("../secrets.txt", "config/common.properties", "assets/../config/private", "/data/file"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "relative KubeJS file path"):
                ClientPackKubeJsScript(relative_path=path)
        with self.assertRaisesRegex(ValueError, "example.js"):
            ClientPackKubeJsScript(relative_path="startup_scripts/example.js")

    def test_app_config_normalises_excluded_kubejs_script_paths(self) -> None:
        app_config = App_Config(
            name="minecraft_test",
            instance_key="test",
            friendly_name="Test",
            directory=Path("/tmp/minecraft-test"),
            apps_dir=Path("/tmp"),
            mods_dir=None,
            client_pack_excluded_kubejs_scripts=(
                "startup_scripts/registry.js",
                "server_scripts/events.js",
            ),
            scope="minecraft",
        )

        self.assertEqual(
            app_config.client_pack_excluded_kubejs_scripts,
            ("server_scripts/events.js", "startup_scripts/registry.js"),
        )

    def test_legacy_relay_flags_migrate_without_mutating_input(self) -> None:
        payload = {
            "name": "minecraft_test",
            "instance_key": "test",
            "friendly_name": "Test",
            "directory": Path("/tmp/minecraft-test"),
            "apps_dir": Path("/tmp"),
            "mods_dir": None,
            "scope": "minecraft",
            "relay_notice_player_joined": True,
            "relay_notice_player_left": False,
        }
        self.assertFalse(App_Config.model_validate(payload).relay_notice_player_session)
        self.assertNotIn("relay_notice_player_session", payload)
        payload["relay_notice_player_session"] = True
        self.assertTrue(App_Config.model_validate(payload).relay_notice_player_session)

    def test_app_config_rejects_removed_custom_start_command(self) -> None:
        with self.assertRaisesRegex(ValueError, "cmd_start"):
            App_Config.model_validate(
                {
                    "name": "minecraft_test",
                    "instance_key": "test",
                    "directory": Path("/tmp/minecraft-test"),
                    "apps_dir": Path("/tmp"),
                    "scope": "minecraft",
                    "cmd_start": ["bash", "run.sh"],
                }
            )

    def test_app_config_reports_duplicate_client_pack_published_mod_names(self) -> None:
        with self.assertRaisesRegex(ValueError, "Duplicate Mod"):
            App_Config(
                name="minecraft_test",
                instance_key="test",
                friendly_name="Test",
                directory=Path("/tmp/minecraft-test"),
                apps_dir=Path("/tmp"),
                mods_dir=None,
                client_pack_published_mods=(
                    ClientPackModSnapshot(name="Duplicate Mod", friendly="First"),
                    ClientPackModSnapshot(name="duplicate mod", friendly="Second"),
                ),
                scope="minecraft",
            )

    def test_client_pack_names_changes_reject_invalid_text_and_revisions(self) -> None:
        invalid_values: tuple[tuple[str, object], ...] = (
            ("group_id", "eko:\ncustom"),
            ("label", "Eko\x00names"),
            ("label", " "),
            ("original_revision", "invalid"),
            ("original_revision", b"a" * 64),
        )
        for field, value in invalid_values:
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                ClientPackNameChange.model_validate({
                    "group_id": "eko:custom", "label": "Eko names", "original_revision": "a" * 64, field: value,
                })

    def test_app_config_rejects_duplicate_names_changes(self) -> None:
        change = ClientPackNameChange(group_id="eko:custom", label="Eko names", original_revision="a" * 64)
        with self.assertRaisesRegex(ValueError, "group ids must be unique"):
            App_Config(
                name="sevendays_test", instance_key="test", directory=Path("/tmp/sevendays-test"),
                apps_dir=Path("/tmp"), scope="sevendays", client_pack_name_changes=(change, change),
            )

    def test_client_pack_metadata_validates_and_renders_filename_template(self) -> None:
        metadata = ClientPackMetadataConfig(
            name="Example Pack",
            description="Client performance and interface mods.",
            filename_template="{app_name}-{pack_name}-{version}-{minecraft_version}-{format}",
            include_servers_dat=False,
            include_options_txt=False,
        )

        self.assertFalse(metadata.include_servers_dat)
        self.assertFalse(metadata.include_options_txt)
        self.assertEqual(
            metadata.filename_stem(
                app_name="minecraft_alpha",
                version="2026-07-04.2",
                minecraft_version="1.21.1",
                format_name="modrinth",
            ),
            "minecraft_alpha-Example_Pack-2026-07-04.2-1.21.1-modrinth",
        )
        with self.assertRaisesRegex(ValueError, "unknown client-pack filename placeholder"):
            ClientPackMetadataConfig(name="Example", filename_template="{unknown}")
        with self.assertRaisesRegex(ValueError, "path separators"):
            ClientPackMetadataConfig(name="Example", filename_template="packs/{version}")

    def test_sevendays_supports_generic_client_packs_only(self) -> None:
        capabilities = mod_capabilities_for_scope("sevendays")

        self.assertTrue(capabilities.supports_client_pack)
        self.assertFalse(capabilities.supports_launcher_formats)

    def test_non_client_pack_scopes_have_explicit_modes(self) -> None:
        expected_modes = {
            "factorio": ModDistributionMode.RAW_ENABLED,
            "beammp": ModDistributionMode.SERVER_PUSH,
            "ets": ModDistributionMode.NONE,
            "ats": ModDistributionMode.NONE,
            "satisfactory": ModDistributionMode.NONE,
        }

        for scope, expected_mode in expected_modes.items():
            with self.subTest(scope=scope):
                self.assertEqual(mod_capabilities_for_scope(scope).mode, expected_mode)
                self.assertFalse(mod_capabilities_for_scope(scope).supports_client_pack)


class ConfigLoggingTests(unittest.TestCase):
    def test_windows_log_shortcut_follows_the_current_file_across_rotation(self) -> None:
        with TemporaryDirectory() as directory, patch.object(logging_support, "IS_WINDOWS", True):
            root = Path(directory)
            current = root / "app.log"
            link = root / "current.log"
            handler = logging_support.SessionRotatingFileHandler
            current.write_text("first", encoding="utf-8")
            handler._ensure_current_log_link(link, current, None)
            previous = handler._current_link(link, current, None)
            self.assertIsNotNone(previous)
            current.rename(root / "archive.log")
            current.write_text("second", encoding="utf-8")
            handler._ensure_current_log_link(link, current, previous)
            self.assertTrue(link.samefile(current))
            self.assertEqual(link.read_text(encoding="utf-8"), "second")

    @classmethod
    def setUpClass(cls) -> None:
        from runtime_startup import initialise_process

        initialise_process()

    def test_http_clients_omit_request_urls_and_wire_traces(self) -> None:
        for name in ("httpx2", "httpcore2.http11"):
            with self.subTest(logger=name):
                self.assertEqual(logging.getLogger(name).getEffectiveLevel(), logging.WARNING)

    def test_windows_runtime_is_rejected(self) -> None:
        with self.assertRaises(SystemExit) as raised:
            require_supported_runtime("nt")
        self.assertEqual(raised.exception.code, 2)

    def test_log_file_name_prefixes_development_logs_with_node_name(self) -> None:
        with patch.object(config, "INDEV", True), patch.object(config, "NODE_NAME", "portal"):
            self.assertEqual(config.log_file_name("Modules.log"), "portal-Modules.log")

    def test_log_file_name_preserves_production_log_names(self) -> None:
        with patch.object(config, "INDEV", False), patch.object(config, "NODE_NAME", "portal"):
            self.assertEqual(config.log_file_name("Modules.log"), "Modules.log")

    @staticmethod
    def _record(*, name: str, level: int, pathname: str, message: str) -> logging.LogRecord:
        return logging.LogRecord(
            name=name,
            level=level,
            pathname=pathname,
            lineno=1,
            msg=message,
            args=(),
            exc_info=None,
        )

    def test_session_log_handler_keeps_current_and_two_prior_sessions(self) -> None:
        with TemporaryDirectory() as temp_dir:
            log_directory = Path(temp_dir)
            current_path = log_directory / "user" / "System.log"
            current_link_path = log_directory / "System.log"
            first_archive_path = log_directory / "user" / "System.1.log"
            second_archive_path = log_directory / "user" / "System.2.log"
            current_link_path.write_text("current session", encoding="utf-8")
            (log_directory / "System.1.log").write_text("first prior session", encoding="utf-8")
            (log_directory / "System.2.log").write_text("discarded session", encoding="utf-8")

            handler = config.SessionRotatingFileHandler(
                current_path,
                legacy_path=current_link_path,
                current_link_path=current_link_path,
            )
            handler.close()

            self.assertEqual("", current_path.read_text(encoding="utf-8"))
            self.assertEqual("current session", first_archive_path.read_text(encoding="utf-8"))
            self.assertEqual("first prior session", second_archive_path.read_text(encoding="utf-8"))
            self.assertTrue(current_link_path.samefile(current_path))
            if os.name != "nt":
                self.assertTrue(current_link_path.is_symlink())
            self.assertFalse((log_directory / "System.1.log").exists())
            self.assertFalse((log_directory / "System.2.log").exists())

    def test_current_log_link_cannot_replace_the_log_or_its_archives(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            current = directory / "System.log"
            current.write_text("keep", encoding="utf-8")
            (directory / "user").mkdir()
            for name in (current.name, "System.1.log", "System.2.log"):
                alias = directory / "user" / ".." / name
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, "separate"):
                    config.SessionRotatingFileHandler(current, current_link_path=alias)
            self.assertEqual(current.read_text(encoding="utf-8"), "keep")

    def test_legacy_archive_cannot_be_the_active_log(self) -> None:
        with TemporaryDirectory() as directory:
            legacy = Path(directory) / "System.log"
            current = legacy.with_suffix(".1.log")
            current.write_text("current")
            with self.assertRaisesRegex(ValueError, "separate"):
                config.SessionRotatingFileHandler(current, legacy_path=legacy)
            self.assertEqual(current.read_text(), "current")

    def _write_session(self, current: Path, link: Path | None, message: str) -> None:
        with closing(config.SessionRotatingFileHandler(current, legacy_path=link, current_link_path=link)) as handler:
            handler.emit(self._record(name="test", level=logging.INFO, pathname=__file__, message=message))
            if link is not None:
                self.assertTrue(link.samefile(current))

    @staticmethod
    def _link_log(link: Path, current: Path) -> None:
        if isinstance(link, WindowsPath):
            link.hardlink_to(current)
        else:
            link.symlink_to(current)

    def test_current_log_link_follows_the_new_session_and_preserves_the_previous_one(self) -> None:
        with TemporaryDirectory() as temp_dir:
            link = Path(temp_dir) / "System.log"
            current = link.parent / "user" / link.name
            for text in ("first", "second"):
                self._write_session(current, link, text)
                self.assertEqual(link.read_text().strip(), text)
            self.assertEqual(current.with_suffix(".1.log").read_text().strip(), "first")

    def test_migration_rechecks_the_link_after_waiting_for_another_profile(self) -> None:
        with TemporaryDirectory() as directory:
            link = Path(directory) / "System.log"
            current = link.parent / "user" / link.name
            link.write_text("legacy")

            def finish_migration(_lock: Path) -> nullcontext[None]:
                with patch.object(logging_support, "exclusive_file_lock", exclusive_file_lock):
                    self._write_session(current, link, "first")
                return nullcontext()

            with patch.object(logging_support, "exclusive_file_lock", side_effect=finish_migration):
                self._write_session(current, link, "second")
            self.assertEqual(link.read_text().strip(), "second")
            self.assertEqual(current.with_suffix(".1.log").read_text().strip(), "first")
            self.assertEqual(current.with_suffix(".2.log").read_text(), "legacy")

    def test_failed_rotation_leaves_current_link_and_contents_intact(self) -> None:
        with TemporaryDirectory() as temp_dir:
            link = Path(temp_dir) / "System.log"
            current = link.parent / "user" / link.name
            handler = config.SessionRotatingFileHandler(current, legacy_path=link, current_link_path=link)
            handler.close()
            current.write_text("first", encoding="utf-8")

            with patch.object(Path, "replace", side_effect=PermissionError("busy")):
                with self.assertRaisesRegex(PermissionError, "busy"):
                    config.SessionRotatingFileHandler(current, legacy_path=link, current_link_path=link)
            self.assertTrue(link.samefile(current))
            self.assertEqual(link.read_text(encoding="utf-8"), "first")

    def test_link_collision_does_not_rotate_or_overwrite_unrelated_logs(self) -> None:
        with TemporaryDirectory() as temp_dir:
            link = Path(temp_dir) / "System.log"
            current = link.parent / "user" / link.name
            current.parent.mkdir()
            current.write_text("current", encoding="utf-8")
            link.write_text("other", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "already exists"):
                config.SessionRotatingFileHandler(current, current_link_path=link)
            self.assertEqual(link.read_text(encoding="utf-8"), "other")
            self.assertEqual(current.read_text(encoding="utf-8"), "current")

    def test_session_log_handler_tolerates_concurrent_archive_rotation(self) -> None:
        with TemporaryDirectory() as temp_dir:
            log_directory = Path(temp_dir)
            current_path = log_directory / "System.log"
            first_archive_path = log_directory / "System.1.log"
            current_path.write_text("current session", encoding="utf-8")
            first_archive_path.write_text("first prior session", encoding="utf-8")
            original_replace = Path.replace

            def _replace_after_concurrent_move(path: Path, target: Path) -> Path:
                if path == first_archive_path:
                    path.unlink()
                    raise FileNotFoundError(path)
                return original_replace(path, target)

            with patch.object(Path, "replace", new=_replace_after_concurrent_move):
                handler = config.SessionRotatingFileHandler(current_path)
            handler.close()

            self.assertEqual("current session", first_archive_path.read_text(encoding="utf-8"))

    def test_concurrent_log_creation_preserves_existing_records(self) -> None:
        with TemporaryDirectory() as directory:
            handler = config.SessionRotatingFileHandler
            rotate = handler._rotate_session_logs

            def start_other_profile(path: Path, *, session_count: int) -> None:
                rotate(path, session_count=session_count)
                path.write_text("first\n")
                if link is not None:
                    self._link_log(link, path)

            for link in (Path(directory) / "System.log", None):
                current = Path(directory) / "user" / (link.name if link else "System.jsonl")
                with self.subTest(link=link), patch.object(handler, "_rotate_session_logs", side_effect=start_other_profile):
                    self._write_session(current, link, "second")
                    self.assertEqual(current.read_text().splitlines(), ["first", "second"])

    @unittest.skipUnless(os.name == "posix", "POSIX permits rotating open files")
    def test_overlapping_rotations_keep_all_retained_sessions(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "System.jsonl"
            messages = ("one", "two", "three")
            barrier = Barrier(len(messages), timeout=5)

            def write(message: str) -> None:
                barrier.wait()
                self._write_session(path, None, message)

            with ThreadPoolExecutor(max_workers=len(messages)) as pool:
                list(pool.map(write, messages))
            records = [line for log in path.parent.glob("*.jsonl") for line in log.read_text().splitlines()]
            self.assertCountEqual(records, messages)

    def test_closed_session_handler_does_not_reopen_the_log(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "System.log"
            handler = config.SessionRotatingFileHandler(path, delay=True)
            handler.close()
            handler.emit(self._record(name="test", level=logging.INFO, pathname=__file__, message="late"))
            self.assertFalse(path.exists())

    def test_single_session_still_truncates_without_archiving(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "System.log"
            path.write_text("prior session")
            config.SessionRotatingFileHandler(path, session_count=1).close()
            self.assertEqual(path.read_bytes(), b"")
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_concurrent_unrelated_log_is_left_alone(self) -> None:
        with TemporaryDirectory() as directory:
            link = Path(directory) / "System.log"
            current = link.parent / "user" / link.name

            def create_unrelated_log(path: Path, *, session_count: int) -> None:
                del path, session_count
                link.write_text("unrelated")

            with (
                patch.object(config.SessionRotatingFileHandler, "_rotate_session_logs", side_effect=create_unrelated_log),
                self.assertRaisesRegex(RuntimeError, "already exists"),
            ):
                config.SessionRotatingFileHandler(current, current_link_path=link)
            self.assertEqual(link.read_text(), "unrelated")

    def test_session_log_handler_tolerates_concurrent_current_link_removal(self) -> None:
        with TemporaryDirectory() as temp_dir:
            log_directory = Path(temp_dir)
            current_path = log_directory / "user" / "System.log"
            current_link_path = log_directory / "System.log"
            current_path.parent.mkdir()
            current_path.touch()
            self._link_log(current_link_path, current_path)
            original_unlink = Path.unlink

            def _unlink_after_concurrent_removal(path: Path, missing_ok: bool = False) -> None:
                if path == current_link_path:
                    original_unlink(path, missing_ok=missing_ok)
                    raise FileNotFoundError(path)
                original_unlink(path, missing_ok=missing_ok)

            with patch.object(Path, "unlink", new=_unlink_after_concurrent_removal):
                handler = config.SessionRotatingFileHandler(
                    current_path,
                    current_link_path=current_link_path,
                )
            handler.close()

            self.assertTrue(current_link_path.samefile(current_path))

    def test_machine_json_formatter_uses_utc_session_context(self) -> None:
        formatter = config.MachineJsonFormatter(node_name="yuki", bot_profile="yuki")
        record = self._record(
            name="system",
            level=logging.INFO,
            pathname=str(Path(config.__file__).resolve()),
            message="Machine-readable message",
        )
        record.created = 1_784_401_200.123

        event = decode_json(formatter.format(record))
        assert isinstance(event, dict)

        timestamp = event["timestamp"]
        assert isinstance(timestamp, str)
        self.assertTrue(timestamp.endswith("Z"))
        self.assertEqual("Machine-readable message", event["message"])
        self.assertEqual("yuki", event["node_name"])
        self.assertEqual("yuki", event["bot_profile"])
        self.assertIn("session_id", event)

    def test_machine_json_formatter_ignores_non_tuple_exception_metadata(self) -> None:
        formatter = config.MachineJsonFormatter()
        record = self._record(
            name="asyncio",
            level=logging.ERROR,
            pathname=__file__,
            message="Exception in default exception handler",
        )
        setattr(record, "exc_info", True)

        event = decode_json(formatter.format(record))
        assert isinstance(event, dict)

        self.assertNotIn("exception", event)

    def test_repeated_external_logs_are_rate_limited_with_a_summary(self) -> None:
        repeat_filter = config.SuppressRepeatedExternalLogsFilter(window_seconds=60)
        first_record = self._record(
            name="hikari",
            level=logging.ERROR,
            pathname="/venv/lib/python3.14/site-packages/hikari/impl/shard.py",
            message="Gateway connection failed",
        )
        repeated_record = self._record(
            name="hikari",
            level=logging.ERROR,
            pathname="/venv/lib/python3.14/site-packages/hikari/impl/shard.py",
            message="Gateway connection failed",
        )
        summary_record = self._record(
            name="hikari",
            level=logging.ERROR,
            pathname="/venv/lib/python3.14/site-packages/hikari/impl/shard.py",
            message="Gateway connection failed",
        )

        with patch("config.monotonic", side_effect=(100.0, 101.0, 160.0)):
            self.assertTrue(repeat_filter.filter(first_record))
            self.assertFalse(repeat_filter.filter(repeated_record))
            self.assertTrue(repeat_filter.filter(summary_record))

        self.assertIn("suppressed 1 matching external log records", summary_record.getMessage())

    def test_repeated_external_log_filter_ignores_non_tuple_exception_metadata(self) -> None:
        repeat_filter = config.SuppressRepeatedExternalLogsFilter(window_seconds=60)
        record = self._record(
            name="asyncio",
            level=logging.ERROR,
            pathname="/venv/lib/python3.14/site-packages/asyncio/base_events.py",
            message="Exception in default exception handler",
        )
        setattr(record, "exc_info", True)

        self.assertTrue(repeat_filter.filter(record))

    def test_project_and_external_module_filters_route_records_by_source_path(self) -> None:
        project_record = logging.LogRecord(
            name="project",
            level=logging.INFO,
            pathname=str(Path(config.__file__).resolve()),
            lineno=1,
            msg="project message",
            args=(),
            exc_info=None,
        )
        external_record = logging.LogRecord(
            name="hikari",
            level=logging.INFO,
            pathname="/venv/lib/python3.14/site-packages/hikari/impl/shard.py",
            lineno=1,
            msg="module message",
            args=(),
            exc_info=None,
        )
        dynamic_record = logging.LogRecord(
            name="external",
            level=logging.INFO,
            pathname="<string>",
            lineno=1,
            msg="dynamic message",
            args=(),
            exc_info=None,
        )

        project_filter = config.ProjectLogFilter()
        external_filter = config.ExternalModuleLogFilter()

        self.assertTrue(project_filter.filter(project_record))
        self.assertFalse(external_filter.filter(project_record))
        self.assertFalse(project_filter.filter(external_record))
        self.assertTrue(external_filter.filter(external_record))
        self.assertFalse(project_filter.filter(dynamic_record))
        self.assertTrue(external_filter.filter(dynamic_record))

    def test_hikari_logs_use_the_dedicated_modules_file(self) -> None:
        hikari_logger = logging.getLogger("hikari")
        file_names = {
            Path(handler.baseFilename).name
            for handler in hikari_logger.handlers
            if isinstance(handler, logging.FileHandler)
        }

        self.assertIn(config.log_file_name("Modules.log"), file_names)
        self.assertIn(config.log_file_name("Modules.jsonl"), file_names)
        self.assertNotIn(config.log_file_name("System.log"), file_names)

    def test_noisy_loggers_use_dedicated_non_propagating_files(self) -> None:
        expected_files = {
            config.LOGGER_TRAFFIC: {"Traffic.log", "Traffic.jsonl"},
            config.LOGGER_TTS: {"TTS.log", "TTS.jsonl"},
            config.LOGGER_AUDIT: {"Audit.log", "Audit.jsonl"},
            config.LOGGER_TENOR: {"Tenor.log", "Tenor.jsonl"},
        }

        for logger_name, filenames in expected_files.items():
            with self.subTest(logger_name=logger_name):
                logger = logging.getLogger(logger_name)
                file_names = {
                    Path(handler.baseFilename).name
                    for handler in logger.handlers
                    if isinstance(handler, logging.FileHandler)
                }
                expected_file_names = {config.log_file_name(filename) for filename in filenames}
                self.assertTrue(expected_file_names.issubset(file_names))
                self.assertFalse(logger.propagate)

    def test_known_warning_filter_suppresses_websocket_deprecation_noise(self) -> None:
        warning_filter = config.SuppressKnownWarningsFilter()
        warning_record = logging.LogRecord(
            name="py.warnings",
            level=logging.WARNING,
            pathname=__file__,
            lineno=1,
            msg="websockets.server.WebSocketServerProtocol is deprecated",
            args=(),
            exc_info=None,
        )
        regular_record = logging.LogRecord(
            name="py.warnings",
            level=logging.WARNING,
            pathname=__file__,
            lineno=1,
            msg="some other warning",
            args=(),
            exc_info=None,
        )

        self.assertFalse(warning_filter.filter(warning_record))
        self.assertTrue(warning_filter.filter(regular_record))

    def test_expected_gateway_socket_close_keeps_log_line_without_traceback(self) -> None:
        gateway_filter = config.SuppressExpectedGatewayTracebackFilter()
        try:
            raise hikari.GatewayConnectionError("Failed to connect to server: 'Socket has closed'")
        except hikari.GatewayConnectionError:
            expected_record = logging.LogRecord(
                name="asyncio",
                level=logging.ERROR,
                pathname=__file__,
                lineno=1,
                msg="GatewayConnectionError exception in shielded future",
                args=(),
                exc_info=sys.exc_info(),
            )

        self.assertTrue(gateway_filter.filter(expected_record))
        self.assertIsNotNone(expected_record.exc_info)
        self.assertTrue(getattr(expected_record, "_yukibot_suppress_traceback"))
        self.assertNotIn(
            "hikari.errors.GatewayConnectionError",
            config.HumanLogFormatter("%(message)s").format(expected_record),
        )
        machine_event = decode_json(config.MachineJsonFormatter().format(expected_record))
        assert isinstance(machine_event, dict)
        exception = machine_event["exception"]
        assert isinstance(exception, dict)
        self.assertEqual("hikari.errors.GatewayConnectionError", exception["type"])

    def test_expected_gateway_filter_ignores_non_tuple_exception_metadata(self) -> None:
        gateway_filter = config.SuppressExpectedGatewayTracebackFilter()
        record = self._record(
            name="asyncio",
            level=logging.ERROR,
            pathname=__file__,
            message="Exception in default exception handler",
        )
        setattr(record, "exc_info", True)

        self.assertTrue(gateway_filter.filter(record))

    def test_unexpected_asyncio_gateway_error_retains_traceback(self) -> None:
        gateway_filter = config.SuppressExpectedGatewayTracebackFilter()
        try:
            raise hikari.GatewayConnectionError("Failed to connect to server: 'Connection refused'")
        except hikari.GatewayConnectionError:
            unexpected_record = logging.LogRecord(
                name="asyncio",
                level=logging.ERROR,
                pathname=__file__,
                lineno=1,
                msg="GatewayConnectionError exception in shielded future",
                args=(),
                exc_info=sys.exc_info(),
            )

        self.assertTrue(gateway_filter.filter(unexpected_record))
        self.assertIsNotNone(unexpected_record.exc_info)


class AppVersionTests(unittest.TestCase):
    def test_main_version_maximum_includes_all_builds_of_that_version(self) -> None:
        maximum = AppVersion(main="2.6")
        for version, supported in (
            (AppVersion(main="2.5", build=99), True),
            (AppVersion(main="2.6"), True),
            (AppVersion(main="2.6", build=0), True),
            (AppVersion(main="2.6", build=14), True),
            (AppVersion(main="2.7", build=1), False),
            (AppVersion(main="3.0"), False),
        ):
            with self.subTest(version=version.display_value):
                self.assertEqual(version.is_at_most(maximum), supported)

    def test_explicit_build_maximum_remains_inclusive(self) -> None:
        maximum = AppVersion(main="2.6", build=14)
        for version, supported in (
            (AppVersion(main="2.5", build=99), True),
            (AppVersion(main="2.6", build=13), True),
            (AppVersion(main="2.6", build=14), True),
            (AppVersion(main="2.6", build=15), False),
            (AppVersion(main="2.7", build=1), False),
        ):
            with self.subTest(version=version.display_value):
                self.assertEqual(version.is_at_most(maximum), supported)

    def test_display_value_supports_steam_build_only_versions(self) -> None:
        version = AppVersion(steam_branch="public", steam_build=987654)

        self.assertEqual(version.display_value, "Steam public build 987654")
        self.assertEqual(
            version.model_dump(mode="json", exclude_none=True),
            {"steam_build": 987654, "steam_branch": "public"},
        )
        with self.assertRaisesRegex(ValueError, "no semantic main version"):
            version.semantic_main
        self.assertFalse(version.is_at_least(AppVersion(main="1.0")))
        self.assertFalse(version.is_at_most(AppVersion(main="1.0")))
        with self.assertRaisesRegex(ValueError, "main version or Steam build"):
            AppVersion()

    def test_display_value_includes_steam_manifest_metadata(self) -> None:
        self.assertEqual(
            AppVersion(
                main="1.2.3",
                build=42,
                steam_branch="experimental",
                steam_build=987654,
            ).display_value,
            "1.2.3:42 [Steam experimental build 987654]",
        )


class ConfigPublicUrlTests(unittest.TestCase):
    def test_resolve_public_base_url_adds_https_for_bare_host(self) -> None:
        with patch.object(config, "INDEV", False):
            self.assertEqual(
                config.resolve_public_base_url("wakusei.apasz.com"),
                "https://wakusei.apasz.com",
            )

    def test_resolve_public_base_url_rejects_http_outside_indev(self) -> None:
        with patch.object(config, "INDEV", False):
            with self.assertRaisesRegex(ValueError, "PUBLIC_BASE_URL must use https outside INDEV."):
                config.resolve_public_base_url("http://wakusei.apasz.com")

    def test_resolve_public_base_url_allows_http_in_indev(self) -> None:
        with patch.object(config, "INDEV", True):
            self.assertEqual(
                config.resolve_public_base_url("http://127.0.0.1:3180"),
                "http://127.0.0.1:3180",
            )

    def test_resolve_public_base_url_rejects_paths(self) -> None:
        with self.assertRaisesRegex(ValueError, "PUBLIC_BASE_URL must not include a path."):
            config.resolve_public_base_url("https://wakusei.apasz.com/files")

    def test_resolve_public_uploads_base_url_uses_uploads_path(self) -> None:
        self.assertEqual(
            config.resolve_public_uploads_base_url("https://wakusei.apasz.com"),
            "https://wakusei.apasz.com/uploads/",
        )

    def test_resolve_mod_web_public_base_url_defaults_to_public_base_url(self) -> None:
        self.assertEqual(
            config.resolve_mod_web_public_base_url(
                None,
                public_base_url="https://wakusei.apasz.com",
            ),
            "https://wakusei.apasz.com",
        )

    def test_resolve_mod_web_public_base_url_preserves_explicit_url(self) -> None:
        with patch.object(config, "INDEV", True):
            self.assertEqual(
                config.resolve_mod_web_public_base_url(
                    "http://mods.apasz.com:8088",
                    public_base_url="https://wakusei.apasz.com",
                ),
                "http://mods.apasz.com:8088",
            )

    def test_resolve_mod_web_public_base_url_rejects_http_outside_indev(self) -> None:
        with patch.object(config, "INDEV", False):
            with self.assertRaisesRegex(ValueError, "MOD_WEB_PUBLIC_BASE_URL must use https outside INDEV."):
                config.resolve_mod_web_public_base_url(
                    "http://mods.apasz.com:8088",
                    public_base_url="https://wakusei.apasz.com",
                )

    def test_resolve_mod_web_public_base_url_defaults_bare_override_to_https(self) -> None:
        with patch.object(config, "INDEV", False):
            self.assertEqual(
                config.resolve_mod_web_public_base_url(
                    "10.0.0.173:3180",
                    public_base_url="https://wakusei.apasz.com",
                ),
                "https://10.0.0.173:3180",
            )

    def test_resolve_mod_web_public_base_url_defaults_bare_override_to_http_in_indev(self) -> None:
        with patch.object(config, "INDEV", True):
            self.assertEqual(
                config.resolve_mod_web_public_base_url(
                    "10.0.0.173:3180",
                    public_base_url="https://wakusei.apasz.com",
                ),
                "http://10.0.0.173:3180",
            )

    def test_parse_mod_web_build_sha_normalises_valid_commit(self) -> None:
        self.assertEqual(config.parse_mod_web_build_sha(" ABCDEF123456 "), "abcdef123456")
        self.assertIsNone(config.parse_mod_web_build_sha(None))

    def test_parse_mod_web_build_sha_rejects_invalid_commit(self) -> None:
        with self.assertRaisesRegex(ValueError, "7-40 character hexadecimal"):
            config.parse_mod_web_build_sha("not-a-commit")

    def test_resolve_node_api_base_url_uses_mod_web_host(self) -> None:
        self.assertEqual(
            config.resolve_node_api_base_url("http://mods.apasz.com:8088"),
            "http://mods.apasz.com:8088/api/node",
        )

    def test_resolve_local_node_api_base_url_prefers_dedicated_port(self) -> None:
        self.assertEqual(
            config.resolve_local_node_api_base_url(node_api_port=8088, mod_web_port=3180),
            "http://127.0.0.1:8088/api/node",
        )

    def test_resolve_local_node_api_base_url_uses_mod_web_port_without_dedicated_server(self) -> None:
        self.assertEqual(
            config.resolve_local_node_api_base_url(node_api_port=None, mod_web_port=3180),
            "http://127.0.0.1:3180/api/node",
        )

    def test_resolve_node_api_public_base_url_defaults_to_mod_web_public_base_url(self) -> None:
        self.assertEqual(
            config.resolve_node_api_public_base_url(
                None,
                mod_web_public_base_url="https://mods.apasz.com",
            ),
            "https://mods.apasz.com",
        )

    def test_resolve_node_api_public_base_url_preserves_explicit_override(self) -> None:
        with patch.object(config, "INDEV", True):
            self.assertEqual(
                config.resolve_node_api_public_base_url(
                    "http://node-api.apasz.com:8089",
                    mod_web_public_base_url="https://mods.apasz.com",
                ),
                "http://node-api.apasz.com:8089",
            )

    def test_resolve_node_api_public_base_url_rejects_http_outside_indev(self) -> None:
        with patch.object(config, "INDEV", False):
            with self.assertRaisesRegex(ValueError, "NODE_API_PUBLIC_BASE_URL must use https outside INDEV."):
                config.resolve_node_api_public_base_url(
                    "http://node-api.apasz.com:8089",
                    mod_web_public_base_url="https://mods.apasz.com",
                )

    def test_normalise_google_font_source_url_converts_specimen_page(self) -> None:
        self.assertEqual(
            config.normalise_google_font_source_url(
                "https://fonts.google.com/specimen/Black+Ops+One?preview.script=Latn"
            ),
            "https://fonts.googleapis.com/css2?family=Black+Ops+One&display=swap",
        )

    def test_normalise_google_font_source_urls_accepts_multiline_text(self) -> None:
        self.assertEqual(
            config.normalise_google_font_source_urls(
                "https://fonts.google.com/specimen/Black+Ops+One\nhttps://fonts.googleapis.com/css2?family=Roboto&display=swap"
            ),
            (
                "https://fonts.googleapis.com/css2?family=Black+Ops+One&display=swap",
                "https://fonts.googleapis.com/css2?family=Roboto&display=swap",
            ),
        )

    def test_resolve_public_addr_uses_host_from_base_url(self) -> None:
        self.assertEqual(
            config.resolve_public_addr("https://wakusei.apasz.com", public_ip="203.0.113.10"),
            "wakusei.apasz.com",
        )

    def test_resolve_public_addr_defaults_to_public_ip(self) -> None:
        self.assertEqual(
            config.resolve_public_addr(None, public_ip="203.0.113.10"),
            "203.0.113.10",
        )

    def test_build_discord_oauth_url_for_guild_install(self) -> None:
        self.assertEqual(
            config.build_discord_oauth_url(
                hikari.Snowflake(123456789012345678),
                install_type=config.OAuthInstallType.GUILD,
            ),
            "https://discord.com/oauth2/authorize?client_id=123456789012345678&integration_type=0&scope=applications.commands+bot",
        )

    def test_build_discord_oauth_url_for_user_install(self) -> None:
        self.assertEqual(
            config.build_discord_oauth_url(
                "123456789012345678",
                install_type=config.OAuthInstallType.USER,
            ),
            "https://discord.com/oauth2/authorize?client_id=123456789012345678&integration_type=1&scope=applications.commands",
        )


class ConfigProfileTests(unittest.TestCase):
    def test_parse_bot_profile_requires_env_value(self) -> None:
        with self.assertRaisesRegex(ValueError, "BOT_PROFILE must be set"):
            config._parse_bot_profile(None)

    def test_parse_bot_profile_rejects_unknown_value(self) -> None:
        with self.assertRaisesRegex(ValueError, "BOT_PROFILE must be one of: erin, portal, reina, yuki"):
            config._parse_bot_profile("nope")

    def test_parse_reina_profile(self) -> None:
        self.assertIs(config._parse_bot_profile(" Reina "), config.BotProfileName.REINA)

    def test_reina_has_the_same_capabilities_as_erin(self) -> None:
        reina = config.BOT_PROFILES[config.BotProfileName.REINA]
        erin = config.BOT_PROFILES[config.BotProfileName.ERIN]

        self.assertIs(reina.name, config.BotProfileName.REINA)
        self.assertEqual(reina.command_groups, erin.command_groups)
        self.assertEqual(reina.services, erin.services)


class ConfigDataAuthorityTests(unittest.TestCase):
    def test_only_yuki_owns_the_data_authority(self) -> None:
        for profile_name, expected in (
            (config.BotProfileName.YUKI, config.DataAuthorityMode.LOCAL),
            (config.BotProfileName.ERIN, config.DataAuthorityMode.REMOTE),
            (config.BotProfileName.REINA, config.DataAuthorityMode.REMOTE),
            (config.BotProfileName.PORTAL, config.DataAuthorityMode.REMOTE),
        ):
            with self.subTest(profile=profile_name):
                self.assertIs(config._data_authority_mode(config.BOT_PROFILES[profile_name]), expected)

    def test_erin_profile_includes_activity_service(self) -> None:
        self.assertTrue(config.BOT_PROFILES[config.BotProfileName.ERIN].has_service(config.BotService.ACTIVITY))

    def test_portal_profile_has_no_commands_or_services(self) -> None:
        profile = config.BOT_PROFILES[config.BotProfileName.PORTAL]

        self.assertEqual(profile.command_groups, ())
        self.assertEqual(profile.services, frozenset())

    def test_portal_profile_uses_remote_data_authority_mode(self) -> None:
        profile = config.BOT_PROFILES[config.BotProfileName.PORTAL]

        self.assertIs(config._data_authority_mode(profile), config.DataAuthorityMode.REMOTE)

    def test_mirror_hosting_is_restricted_to_the_portal_profile(self) -> None:
        for profile_name in config.BotProfileName:
            with self.subTest(profile=profile_name):
                with patch.object(config, "ACTIVE_BOT_PROFILE", config.BOT_PROFILES[profile_name]):
                    self.assertEqual(config.mirror_hosting_enabled(), profile_name is config.BotProfileName.PORTAL)

    def test_resolve_data_authority_endpoint_defaults_to_https_for_bare_host_without_public_hint(self) -> None:
        endpoint = config.resolve_data_authority_endpoint(
            "wakusei.apasz.com",
            None,
            mode=config.DataAuthorityMode.REMOTE,
            public_base_url="https://ignored.example",
        )

        self.assertEqual(
            endpoint,
            config.AuthorityEndpoint(scheme="https", host="wakusei.apasz.com", port=443),
        )

    def test_resolve_data_authority_endpoint_rejects_http_host_in_remote_mode(self) -> None:
        with self.assertRaisesRegex(ValueError, "Remote authority endpoints must use https."):
            config.resolve_data_authority_endpoint(
                "http://wakusei.apasz.com",
                None,
                mode=config.DataAuthorityMode.REMOTE,
                public_base_url="https://ignored.example",
            )

    def test_resolve_data_authority_endpoint_uses_public_url_base_for_yuki(self) -> None:
        endpoint = config.resolve_data_authority_endpoint(
            None,
            None,
            mode=config.DataAuthorityMode.LOCAL,
            public_base_url="http://authority.apasz.com",
            raw_public_base_url="http://authority.apasz.com",
        )

        self.assertEqual(
            endpoint,
            config.AuthorityEndpoint(scheme="http", host="authority.apasz.com", port=80),
        )

    def test_resolve_data_authority_endpoint_rejects_http_public_base_fallback_in_remote_mode(self) -> None:
        with self.assertRaisesRegex(ValueError, "Remote authority endpoints must use https."):
            config.resolve_data_authority_endpoint(
                None,
                None,
                mode=config.DataAuthorityMode.REMOTE,
                public_base_url="http://wakusei.apasz.com",
                raw_public_base_url="http://wakusei.apasz.com",
            )

    def test_resolve_data_authority_endpoint_allows_http_in_remote_mode_for_dev(self) -> None:
        endpoint = config.resolve_data_authority_endpoint(
            "http://127.0.0.1:8081",
            None,
            mode=config.DataAuthorityMode.REMOTE,
            public_base_url="https://ignored.example",
            allow_insecure_remote=True,
        )

        self.assertEqual(
            endpoint,
            config.AuthorityEndpoint(scheme="http", host="127.0.0.1", port=8081),
        )

    def test_resolve_data_authority_endpoint_requires_remote_host_or_explicit_public_url_base(self) -> None:
        self.assertIsNone(
            config.resolve_data_authority_endpoint(
                None,
                None,
                mode=config.DataAuthorityMode.REMOTE,
                public_base_url="https://ignored.example",
            )
        )

    def test_resolve_data_authority_endpoint_rejects_path_in_data_authority_host(self) -> None:
        with self.assertRaisesRegex(ValueError, "DATA_AUTHORITY_HOST must not include a path."):
            config.resolve_data_authority_endpoint(
                "https://wakusei.apasz.com/authority",
                None,
                mode=config.DataAuthorityMode.REMOTE,
                public_base_url="https://ignored.example",
            )

    def test_resolve_data_authority_server_binding_defaults_to_local_loopback(self) -> None:
        endpoint = config.AuthorityEndpoint(scheme="http", host="wakusei.apasz.com", port=80)

        binding = config.resolve_data_authority_server_binding(None, None, endpoint=endpoint)

        self.assertEqual(binding, config.AuthorityServerBinding(host="127.0.0.1", port=8081))

    def test_resolve_data_authority_server_binding_allows_override(self) -> None:
        endpoint = config.AuthorityEndpoint(scheme="http", host="wakusei.apasz.com", port=80)

        binding = config.resolve_data_authority_server_binding("127.0.0.1", 8081, endpoint=endpoint)

        self.assertEqual(binding, config.AuthorityServerBinding(host="127.0.0.1", port=8081))

    def test_resolve_data_authority_server_binding_rejects_urls(self) -> None:
        endpoint = config.AuthorityEndpoint(scheme="http", host="wakusei.apasz.com", port=80)

        with self.assertRaisesRegex(ValueError, "DATA_AUTHORITY_BIND_HOST must be a plain host or interface"):
            config.resolve_data_authority_server_binding("http://127.0.0.1", None, endpoint=endpoint)

    def test_load_authority_json_uses_local_snapshot_when_remote_and_cache_are_unavailable(self) -> None:
        with TemporaryDirectory() as tmp:
            local_path = Path(tmp) / "users.json"
            local_path.write_text('{"admin": [42]}', encoding="utf-8")

            with (
                patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
                patch.object(config, "DATA_AUTHORITY_CACHE_DIR", Path(tmp) / "cache"),
                patch.object(authority_service, "fetch_remote_resource", side_effect=TimeoutError("offline")),
            ):
                payload = authority_service.load_authority_json(AuthorityResource.USERS, local_path)

        self.assertEqual(payload, {"admin": [42]})


class BotConfigurationTests(unittest.TestCase):
    def test_default_node_capacity_profile_uses_logical_core_count_for_cpu_points(self) -> None:
        with (
            patch("config.psutil.cpu_count", return_value=8) as cpu_count,
            patch("config.psutil.virtual_memory", return_value=Mock(total=4_000 * 1024 * 1024)),
        ):
            profile = config.default_node_capacity_profile(profile=config.BOT_PROFILES[config.BotProfileName.ERIN])

        self.assertEqual(profile.cpu_points_total, 8)
        self.assertEqual(profile.cpu_points_reserved, 2)
        cpu_count.assert_called_once_with(logical=True)

    def test_default_node_capacity_profile_falls_back_to_physical_core_count(self) -> None:
        with (
            patch("config.psutil.cpu_count", side_effect=[None, 4]) as cpu_count,
            patch("config.psutil.virtual_memory", return_value=Mock(total=4_000 * 1024 * 1024)),
        ):
            profile = config.default_node_capacity_profile(profile=config.BOT_PROFILES[config.BotProfileName.ERIN])

        self.assertEqual(profile.cpu_points_total, 4)
        self.assertEqual(profile.cpu_points_reserved, 2)
        self.assertEqual(cpu_count.call_args_list, [call(logical=True), call(logical=False)])

    def test_parse_discord_activity_fields_rejects_duplicates(self) -> None:
        with self.assertRaisesRegex(ValueError, "must not contain duplicate"):
            config.parse_discord_activity_fields("ram, cpu, ram", source="Discord activity field order")

    def test_app_installer_settings_normalise_per_node_allowlist(self) -> None:
        settings = config.AppInstallerSettings(allowed_scopes=(" Satisfactory ", "SevenDays"))

        self.assertEqual(settings.allowed_scopes, ("satisfactory", "sevendays"))
        self.assertTrue(settings.allows("satisfactory"))
        self.assertFalse(settings.allows("minecraft"))

    def test_empty_app_installer_allowlist_disables_node_installs(self) -> None:
        settings = config.AppInstallerSettings(allowed_scopes=())

        self.assertFalse(settings.allows("satisfactory"))

    def test_load_bot_configuration_reads_app_installer_allowlist(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "configuration.json"
            path.write_text(
                '{"app_installer":{"allowed_scopes":["satisfactory"]}}',
                encoding="utf-8",
            )

            loaded = config.load_bot_configuration(path)

        self.assertEqual(loaded.app_installer.allowed_scopes, ("satisfactory",))

    def test_save_bot_configuration_persists_discord_settings(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "configuration.json"

            config.save_bot_configuration(
                path,
                config.BotConfiguration(
                    discord_settings=config.DiscordSettings(
                        activity=config.DiscordActivitySettings(
                            fallback_text="Watching over Erin",
                            prefix="[",
                            separator=" :: ",
                            suffix="]",
                            refresh_interval_seconds=5,
                            units_per_app=4,
                            alt_text_percentage=25,
                            fields=(
                                config.DiscordActivityField.APP,
                                config.DiscordActivityField.PLAYERS,
                            ),
                        )
                    )
                ),
            )

            loaded = config.load_bot_configuration(path)

        self.assertEqual(loaded.discord_settings.activity.fallback_text, "Watching over Erin")
        self.assertEqual(loaded.discord_settings.activity.prefix, "[")
        self.assertEqual(loaded.discord_settings.activity.separator, " :: ")
        self.assertEqual(loaded.discord_settings.activity.suffix, "]")
        self.assertEqual(loaded.discord_settings.activity.refresh_interval_seconds, 5)
        self.assertEqual(loaded.discord_settings.activity.units_per_app, 4)
        self.assertEqual(loaded.discord_settings.activity.alt_text_percentage, 25)
        self.assertEqual(
            loaded.discord_settings.activity.fields,
            (
                config.DiscordActivityField.APP,
                config.DiscordActivityField.PLAYERS,
            ),
        )

    def test_save_bot_configuration_replaces_complete_file_atomically(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "configuration.json"
            previous = config.BotConfiguration(steamcmd_path="steamcmd-old")
            updated = config.BotConfiguration(steamcmd_path="steamcmd-new")
            config.save_bot_configuration(path, previous)

            original_replace = type(path).replace

            def assert_complete_files_before_replace(temp_path: Path, destination: Path) -> Path:
                self.assertEqual(destination, path)
                self.assertEqual(
                    json.loads(destination.read_text(encoding="utf-8")),
                    previous.model_dump(mode="json", by_alias=True),
                )
                self.assertEqual(
                    json.loads(temp_path.read_text(encoding="utf-8")),
                    updated.model_dump(mode="json", by_alias=True),
                )
                return original_replace(temp_path, destination)

            with patch.object(
                type(path),
                "replace",
                autospec=True,
                side_effect=assert_complete_files_before_replace,
            ) as replace:
                config.save_bot_configuration(path, updated)

            replace.assert_called_once()
            self.assertEqual(config.load_bot_configuration(path), updated)

    def test_persisted_oauth_links_omit_unsupported_install_type_when_serialized(self) -> None:
        links = config.PersistedOAuthLinks(guild=None)

        self.assertEqual(links.supported_install_types(), (config.OAuthInstallType.GUILD,))
        self.assertEqual(links.serializable(), {"guild": None})

    def test_load_bot_configuration_reads_capitalised_oauth_key(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "configuration.json"
            path.write_text(
                ('{"OAuth":{"guild":null,"user":"https://discord.com/oauth2/authorize?client_id=123456789012345678"}}'),
                encoding="utf-8",
            )

            loaded = config.load_bot_configuration(path)

        self.assertIsNone(loaded.oauth.guild)
        self.assertEqual(
            loaded.oauth.user,
            "https://discord.com/oauth2/authorize?client_id=123456789012345678",
        )

    def test_save_bot_configuration_preserves_capitalised_oauth_key(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "configuration.json"

            config.save_bot_configuration(
                path,
                config.BotConfiguration(
                    OAuth=config.PersistedOAuthLinks(
                        guild=None,
                        user="https://discord.com/oauth2/authorize?client_id=123456789012345678",
                    )
                ),
            )

            payload = path.read_text(encoding="utf-8")

        self.assertIn('"OAuth"', payload)
        self.assertIn('"guild": null', payload)
        self.assertIn('"user": "https://discord.com/oauth2/authorize?client_id=123456789012345678"', payload)

    def test_save_bot_configuration_omits_unsupported_oauth_key(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "configuration.json"

            config.save_bot_configuration(
                path,
                config.BotConfiguration(
                    OAuth=config.PersistedOAuthLinks(guild=None),
                ),
            )

            payload = path.read_text(encoding="utf-8")

        self.assertIn('"guild": null', payload)
        self.assertNotIn('"user"', payload)

    def test_upsert_known_bot_snapshot_persists_structured_registry(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "configuration.json"
            snapshot = config.BotMetadataSnapshot(
                profile=config.BotMetadataProfile(
                    id="123456789012345678",
                    label="Erin",
                    bot_profile=config.BotProfileName.ERIN,
                ),
                features=config.BotMetadataFeatures(
                    oauth=config.PersistedOAuthLinks(guild=None, user="https://example.com/user")
                ),
            )

            config.upsert_known_bot_snapshot(path, snapshot)
            loaded = config.load_bot_configuration(path)

        self.assertIn("123456789012345678", loaded.known_bots)
        self.assertEqual(loaded.known_bots["123456789012345678"].profile.label, "Erin")
        self.assertEqual(
            loaded.known_bots["123456789012345678"].features.oauth,
            config.PersistedOAuthLinks(guild=None, user="https://example.com/user"),
        )

    def test_load_bot_configuration_reads_maintenance_restart_schedules(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "configuration.json"
            path.write_text(
                '{"maintenance":{"restart_schedules":{"bot":{"enabled":true,"hour":4,"minute":30}}}}',
                encoding="utf-8",
            )

            loaded = config.load_bot_configuration(path)

        schedule = loaded.maintenance.schedule_for(RestartTarget.BOT)
        self.assertTrue(schedule.enabled)
        self.assertEqual(schedule.interval_minutes, 24 * 60)
        self.assertIsNotNone(schedule.anchor_timestamp)
        assert schedule.anchor_timestamp is not None
        anchor_at = datetime.fromtimestamp(schedule.anchor_timestamp).astimezone()
        self.assertEqual((anchor_at.hour, anchor_at.minute), (4, 30))

    def test_load_bot_configuration_migrates_legacy_portal_restart_schedule(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "configuration.json"
            path.write_text(
                '{"maintenance":{"restart_schedules":{"portal":{"enabled":true,"hour":4,"minute":30}}}}',
                encoding="utf-8",
            )

            loaded = config.load_bot_configuration(path)
            saved_payload = path.read_text(encoding="utf-8")

        self.assertTrue(loaded.maintenance.schedule_for(RestartTarget.BOT).enabled)
        self.assertNotIn('"portal"', saved_payload)
        self.assertIn('"bot"', saved_payload)

    def test_load_bot_configuration_keeps_current_bot_restart_schedule_over_legacy_portal_schedule(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "configuration.json"
            path.write_text(
                (
                    '{"maintenance":{"restart_schedules":{'
                    '"bot":{"enabled":false},'
                    '"portal":{"enabled":true,"hour":4,"minute":30}'
                    '}}}'
                ),
                encoding="utf-8",
            )

            loaded = config.load_bot_configuration(path)

        self.assertFalse(loaded.maintenance.schedule_for(RestartTarget.BOT).enabled)

    def test_restart_schedule_migrates_aware_datetimes_to_unix_seconds(self) -> None:
        schedule = config.PersistedRestartSchedule.model_validate(
            {
                "enabled": True,
                "interval_minutes": 90,
                "anchor_at": "2026-07-01T10:00:00+10:00",
            }
        )

        expected_first_restart = datetime.fromisoformat("2026-07-01T11:30:00+10:00")
        self.assertEqual(schedule.anchor_timestamp, int(expected_first_restart.timestamp()))
        self.assertNotIn("anchor_at", schedule.model_dump(mode="json"))

    def test_load_bot_configuration_backfills_missing_node_capacity(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "configuration.json"
            path.write_text('{"maintenance":{"restart_schedules":{}}}', encoding="utf-8")

            with (
                patch("config.psutil.cpu_count", return_value=8),
                patch("config.psutil.virtual_memory", return_value=Mock(total=4_000 * 1024 * 1024)),
                patch.object(config, "ACTIVE_BOT_PROFILE", config.BOT_PROFILES[config.BotProfileName.YUKI]),
            ):
                loaded = config.load_bot_configuration(path)

            saved_payload = path.read_text(encoding="utf-8")

        self.assertEqual(loaded.node_capacity.cpu_points_total, 8)
        self.assertEqual(loaded.node_capacity.ram_points_total, 8)
        self.assertEqual(loaded.node_capacity.cpu_points_reserved, 3)
        self.assertEqual(loaded.node_capacity.ram_points_reserved, 4)
        self.assertIsNone(loaded.app_installer.allowed_scopes)
        self.assertIn('"app_installer"', saved_payload)
        self.assertIn('"node_capacity"', saved_payload)
        self.assertIn('"node_font_sources"', saved_payload)

    def test_save_bot_configuration_persists_maintenance_restart_schedules(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "configuration.json"

            config.save_bot_configuration(
                path,
                config.BotConfiguration(
                    maintenance=config.PersistedMaintenanceSettings(
                        restart_schedules={
                            RestartTarget.SYSTEM: config.PersistedRestartSchedule(
                                enabled=True,
                                interval_minutes=135,
                                anchor_timestamp=int(
                                    datetime.fromisoformat("2026-05-27T04:30:00+10:00").timestamp()
                                ),
                            )
                        }
                    )
                ),
            )

            payload = path.read_text(encoding="utf-8")

        self.assertIn('"maintenance"', payload)
        self.assertIn('"restart_schedules"', payload)
        self.assertIn('"system"', payload)
        self.assertIn('"interval_minutes": 135', payload)
        self.assertIn('"anchor_timestamp"', payload)

    def test_save_bot_configuration_persists_steamcmd_path(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "configuration.json"

            config.save_bot_configuration(
                path,
                config.BotConfiguration(steamcmd_path="bash ./steamcmd.sh"),
            )

            loaded = config.load_bot_configuration(path)
            payload = path.read_text(encoding="utf-8")

        self.assertEqual(loaded.steamcmd_path, "bash ./steamcmd.sh")
        self.assertIn('"steamcmd_path": "bash ./steamcmd.sh"', payload)

    def test_steamcmd_paths_are_relative_to_node_configuration(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(config, "BOT_CONFIGURATION_PATH", root / "configuration.json"):
                for path in ("./steamcmd.sh", "steamcmd.sh", str(root / "steamcmd.sh")):
                    with self.subTest(path=path):
                        self.assertEqual(config.steamcmd_command_prefix(path), ("bash", str(root / "steamcmd.sh")))
                self.assertEqual(config.steamcmd_command_prefix("tools/steamcmd"), (str(root / "tools/steamcmd"),))
                self.assertEqual(config.steamcmd_command_prefix("./steamcmd"), (str(root / "steamcmd"),))

    def test_steamcmd_command_prefix_keeps_binary_name_as_direct_command(self) -> None:
        self.assertEqual(
            config.steamcmd_command_prefix("steamcmd"),
            ("steamcmd",),
        )

    def test_build_local_bot_metadata_snapshot_uses_profile_and_oauth(self) -> None:
        snapshot = config.build_local_bot_metadata_snapshot(
            bot_id="123456789012345678",
            label="Yuki",
            bot_profile=config.BotProfileName.YUKI,
            oauth=config.PersistedOAuthLinks(guild="https://example.com/guild", user=None),
            mod_web=config.BotMetadataModWeb(
                node_name="yuki",
                public_base_url="http://yuki.example:3180",
                node_api_base_url="http://yuki.example:3180/api/node",
            ),
            presentation=config.BotMetadataPresentation(
                avatar_uri=" https://cdn.example.com/yuki.png?size=128 ",
                accent_color_hex=" #7C3AED ",
            ),
        )

        self.assertEqual(snapshot.profile.id, "123456789012345678")
        self.assertEqual(snapshot.profile.label, "Yuki")
        self.assertIs(snapshot.profile.bot_profile, config.BotProfileName.YUKI)
        self.assertEqual(snapshot.features.oauth, config.PersistedOAuthLinks(guild="https://example.com/guild"))
        self.assertEqual(snapshot.features.mod_web.node_name if snapshot.features.mod_web is not None else None, "yuki")
        self.assertEqual(
            snapshot.features.presentation,
            config.BotMetadataPresentation(
                avatar_uri="https://cdn.example.com/yuki.png?size=128",
                accent_color_hex="#7c3aed",
            ),
        )

    def test_sync_remote_bot_metadata_posts_structured_snapshot(self) -> None:
        snapshot = config.build_local_bot_metadata_snapshot(
            bot_id="123456789012345678",
            label="Erin",
            bot_profile=config.BotProfileName.ERIN,
            oauth=config.PersistedOAuthLinks(guild=None, user=None),
        )
        post_json = Mock(return_value={"data": snapshot.model_dump(mode="json")})
        client = Mock(post_json=post_json)

        with patch.object(authority_service, "authority_client", return_value=client):
            synced = authority_service.sync_remote_bot_metadata(snapshot)

        post_json.assert_called_once_with(
            "/authority/bots/sync",
            {"data": snapshot.model_dump(mode="json")},
        )
        self.assertEqual(synced, snapshot)

    def test_supported_oauth_install_types_parses_application_config(self) -> None:
        application = Mock()
        application.integration_types_config = {"0": {}, 1: {}}

        supported = config.supported_oauth_install_types(application)

        self.assertEqual(
            supported,
            frozenset({config.OAuthInstallType.GUILD, config.OAuthInstallType.USER}),
        )

    def test_supported_oauth_install_types_parses_hikari_enum_keys(self) -> None:
        application = Mock()
        application.integration_types_config = {
            applications.ApplicationIntegrationType.GUILD_INSTALL: {},
            applications.ApplicationIntegrationType.USER_INSTALL: {},
        }

        supported = config.supported_oauth_install_types(application)

        self.assertEqual(
            supported,
            frozenset({config.OAuthInstallType.GUILD, config.OAuthInstallType.USER}),
        )

    def test_sync_local_oauth_configuration_removes_unsupported_install_type(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "configuration.json"
            config.save_bot_configuration(
                path,
                config.BotConfiguration(
                    OAuth=config.PersistedOAuthLinks(guild=None, user="https://example.com/user"),
                ),
            )

            synced = config.sync_local_oauth_configuration(
                path,
                supported_install_types=(config.OAuthInstallType.GUILD,),
            )

        self.assertEqual(synced.oauth.supported_install_types(), (config.OAuthInstallType.GUILD,))
        self.assertIsNone(synced.oauth.guild)
        self.assertFalse(synced.oauth.supports(config.OAuthInstallType.USER))


if __name__ == "__main__":
    unittest.main()
