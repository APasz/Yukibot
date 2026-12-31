from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from dev_cluster import (
    ClusterMember,
    ClusterPorts,
    ClusterProcessRecord,
    DevClusterManager,
    _install_signal_handlers,
    _run_repl,
    build_process_environment,
    load_dotenv_values,
    merged_environment,
    parse_args,
    settings_from_environment,
)


class DevClusterDotenvTests(unittest.TestCase):
    def test_load_dotenv_values_parses_spacing_and_quotes(self) -> None:
        with TemporaryDirectory() as temp_dir:
            env_file = Path(temp_dir) / ".env"
            env_file.write_text(
                '\n'.join(
                    [
                        "# comment",
                        " BOT_TOKEN = yuki-token ",
                        "ERIN_BOT_TOKEN='erin-token'",
                        'export DATA_AUTHORITY_TOKEN = "authority-secret"',
                    ]
                ),
                encoding="utf-8",
            )

            values = load_dotenv_values(env_file)

        self.assertEqual(
            values,
            {
                "BOT_TOKEN": "yuki-token",
                "ERIN_BOT_TOKEN": "erin-token",
                "DATA_AUTHORITY_TOKEN": "authority-secret",
            },
        )

    def test_load_dotenv_values_rejects_invalid_line(self) -> None:
        with TemporaryDirectory() as temp_dir:
            env_file = Path(temp_dir) / ".env"
            env_file.write_text("BROKEN LINE", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "KEY=VALUE"):
                load_dotenv_values(env_file)

    def test_dotenv_supports_comments_interpolation_and_multiline_values(self) -> None:
        with TemporaryDirectory() as temporary:
            env_file = Path(temporary) / ".env"
            env_file.write_text(
                "HOST=example.test\n"
                "PUBLIC_BASE_URL=https://${HOST} # local development\n"
                'ERIN_BOT_TOKEN="erin#token" # keep the hash inside quotes\n'
                "VOICE_TARGETS='{\n  \"123\": {}\n}'\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                values = load_dotenv_values(env_file)
        self.assertEqual(values["PUBLIC_BASE_URL"], "https://example.test")
        self.assertEqual(values["ERIN_BOT_TOKEN"], "erin#token")
        self.assertEqual(json.loads(values["VOICE_TARGETS"]), {"123": {}})

    def test_dotenv_can_be_disabled_without_discarding_process_environment(self) -> None:
        with patch.dict(os.environ, {"BOT_TOKEN": "configured-token"}, clear=True):
            self.assertEqual(merged_environment(env_file=None), {"BOT_TOKEN": "configured-token"})


class DevClusterSettingsTests(unittest.TestCase):
    def test_pid_probe_keeps_a_running_process_alive(self) -> None:
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.assertTrue(DevClusterManager._pid_exists(process.pid))
            self.assertIsNone(process.poll())
        finally:
            process.terminate()
            process.wait(timeout=5)
        self.assertFalse(DevClusterManager._pid_exists(process.pid))

    def test_settings_from_environment_uses_expected_token_fallbacks(self) -> None:
        settings = settings_from_environment(
            env={
                "BOT_TOKEN": "yuki-token",
                "ERIN_BOT_TOKEN": "erin-token",
                "DATA_AUTHORITY_TOKEN": "authority-token",
            },
            env_file=Path(".env"),
        )

        self.assertEqual(settings.yuki_token, "yuki-token")
        self.assertEqual(settings.erin_token, "erin-token")
        self.assertEqual(settings.authority_token, "authority-token")

    def test_sister_token_aliases_and_canonical_precedence_match(self) -> None:
        for canonical in (False, True):
            with self.subTest(canonical=canonical):
                env = {
                    "BOT_TOKEN": "yuki-token",
                    "DATA_AUTHORITY_TOKEN": "authority-token",
                    "BOT_TOKEN_ERIN": "legacy-erin",
                    "BOT_TOKEN_REINA": "legacy-reina",
                }
                if canonical:
                    env.update(ERIN_BOT_TOKEN="canonical-erin", REINA_BOT_TOKEN="canonical-reina")
                settings = settings_from_environment(env=env, env_file=Path(".env"))
                prefix = "canonical" if canonical else "legacy"
                self.assertEqual(settings.bot_token(ClusterMember.ERIN), f"{prefix}-erin")
                self.assertEqual(settings.bot_token(ClusterMember.REINA), f"{prefix}-reina")

    def test_all_discord_bots_share_startup_channel_fallback_and_allow_overrides(self) -> None:
        base_env = {
            "BOT_TOKEN": "yuki-token", "ERIN_BOT_TOKEN": "erin-token", "REINA_BOT_TOKEN": "reina-token",
            "DATA_AUTHORITY_TOKEN": "authority-token", "STARTED_CHANNEL": "123456789012345678",
        }
        for override in (None, "987654321098765432"):
            with self.subTest(override=override):
                env = dict(base_env)
                if override is not None:
                    env.update(
                        YUKI_STARTED_CHANNEL=override,
                        ERIN_STARTED_CHANNEL=override,
                        REINA_STARTED_CHANNEL=override,
                    )
                settings = settings_from_environment(env=env, env_file=Path(".env"))
                for member in ClusterMember:
                    process_env = build_process_environment(base_env=env, settings=settings, member=member)
                    expected = (override or base_env["STARTED_CHANNEL"]) if member.has_discord_bot else ""
                    self.assertEqual(process_env["STARTED_CHANNEL"], expected, member.value)

    def test_settings_from_environment_requires_erin_token(self) -> None:
        with self.assertRaisesRegex(ValueError, "Erin bot token"):
            settings_from_environment(
                env={
                    "BOT_TOKEN": "yuki-token",
                    "DATA_AUTHORITY_TOKEN": "authority-token",
                },
                env_file=Path(".env"),
            )

    def test_reina_is_optional_in_the_dev_cluster(self) -> None:
        env = {
            "BOT_TOKEN": "yuki-token",
            "ERIN_BOT_TOKEN": "erin-token",
            "DATA_AUTHORITY_TOKEN": "authority-token",
        }
        settings = settings_from_environment(env=env, env_file=Path(".env"))
        self.assertNotIn(ClusterMember.REINA, settings.members)
        with self.assertRaisesRegex(ValueError, "REINA_BOT_TOKEN"):
            settings.bot_token(ClusterMember.REINA)

        env["REINA_BOT_TOKEN"] = "reina-token"
        settings = settings_from_environment(env=env, env_file=Path(".env"))
        self.assertIn(ClusterMember.REINA, settings.members)
        self.assertEqual(settings.bot_token(ClusterMember.REINA), "reina-token")

    def test_enabled_members_must_use_distinct_ports(self) -> None:
        env = {
            "BOT_TOKEN": "yuki-token",
            "ERIN_BOT_TOKEN": "erin-token",
            "DATA_AUTHORITY_TOKEN": "authority-token",
            "DEV_CLUSTER_REINA_NODE_API_PORT": "8083",
        }
        settings_from_environment(env=env, env_file=Path(".env"))
        env["REINA_BOT_TOKEN"] = "reina-token"
        with self.assertRaisesRegex(ValueError, "erin.*reina.*8083"):
            settings_from_environment(env=env, env_file=Path(".env"))

    def test_process_records_reject_unsafe_pids(self) -> None:
        for pid in (True, False, 0, -1):
            with self.subTest(pid=pid), self.assertRaisesRegex(ValueError, "positive integer"):
                ClusterProcessRecord.from_json({"member": "reina", "pid": pid})


class DevClusterEnvironmentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base_env = {
            "DATA_AUTHORITY_TOKEN": "authority-token",
            "BOT_TOKEN": "yuki-token",
            "ERIN_BOT_TOKEN": "erin-token",
            "MOD_WEB_DISCORD_CLIENT_ID": "discord-client-id",
        }
        self.settings = settings_from_environment(env=self.base_env, env_file=Path(".env"))

    def test_build_process_environment_for_yuki_sets_local_authority_and_node_api(self) -> None:
        env = build_process_environment(
            base_env=self.base_env,
            settings=self.settings,
            member=ClusterMember.YUKI,
        )

        self.assertEqual(env["BOT_PROFILE"], "yuki")
        self.assertEqual(env["NODE_NAME"], "yuki")
        self.assertEqual(env["BOT_TOKEN"], "yuki-token")
        self.assertEqual(env["PUBLIC_BASE_URL"], "http://127.0.0.1:3180")
        self.assertEqual(env["MOD_WEB_PUBLIC_BASE_URL"], "http://127.0.0.1:3180")
        self.assertEqual(env["NODE_API_PUBLIC_BASE_URL"], "http://127.0.0.1:8082")
        self.assertEqual(env["NODE_API_PORT"], "8082")
        self.assertEqual(env["DATA_AUTHORITY_HOST"], "http://127.0.0.1:8081")
        self.assertEqual(env["DATA_AUTHORITY_BIND_PORT"], "8081")
        self.assertEqual(env["INDEV"], "true")

    def test_build_process_environment_for_erin_clears_local_authority_binding(self) -> None:
        env = build_process_environment(
            base_env=self.base_env,
            settings=self.settings,
            member=ClusterMember.ERIN,
        )

        self.assertEqual(env["BOT_PROFILE"], "erin")
        self.assertEqual(env["BOT_TOKEN"], "erin-token")
        self.assertEqual(env["NODE_API_PUBLIC_BASE_URL"], "http://127.0.0.1:8083")
        self.assertEqual(env["NODE_API_PORT"], "8083")
        self.assertEqual(env["DATA_AUTHORITY_BIND_HOST"], "")
        self.assertEqual(env["DATA_AUTHORITY_BIND_PORT"], "")
        self.assertEqual(env["STARTED_CHANNEL"], "")

    def test_build_process_environment_for_portal_clears_bot_and_node_api_settings(self) -> None:
        env = build_process_environment(
            base_env=self.base_env,
            settings=self.settings,
            member=ClusterMember.PORTAL,
        )

        self.assertEqual(env["BOT_PROFILE"], "portal")
        self.assertEqual(env["BOT_TOKEN"], "")
        self.assertEqual(env["NODE_API_PORT"], "")
        self.assertEqual(env["NODE_API_PUBLIC_BASE_URL"], "")
        self.assertEqual(env["PUBLIC_BASE_URL"], "http://127.0.0.1:3180")

    def test_build_process_environment_for_reina_uses_its_own_identity_and_remote_authority(self) -> None:
        base_env = {
            **self.base_env,
            "REINA_BOT_TOKEN": "reina-token",
            "REINA_STARTED_CHANNEL": "123456789012345678",
            "DEV_CLUSTER_REINA_NODE_API_PORT": "9084",
        }
        settings = settings_from_environment(env=base_env, env_file=Path(".env"))
        env = build_process_environment(base_env=base_env, settings=settings, member=ClusterMember.REINA)

        self.assertEqual(env["BOT_PROFILE"], "reina")
        self.assertEqual(env["NODE_NAME"], "reina")
        self.assertEqual(env["BOT_TOKEN"], "reina-token")
        self.assertEqual(env["NODE_API_PORT"], "9084")
        self.assertEqual(env["NODE_API_PUBLIC_BASE_URL"], "http://127.0.0.1:9084")
        self.assertEqual(env["DATA_AUTHORITY_HOST"], "http://127.0.0.1:8081")
        self.assertEqual(env["DATA_AUTHORITY_BIND_HOST"], "")
        self.assertEqual(env["DATA_AUTHORITY_BIND_PORT"], "")
        self.assertEqual(env["STARTED_CHANNEL"], "123456789012345678")
        self.assertEqual(
            json.loads(env["DEV_CLUSTER_NODE_LINKS_JSON"]),
            [
                {"node_name": member.value, "label": member.value.title(), "node_api_public_base_url": url}
                for member, url in (
                    (ClusterMember.YUKI, "http://127.0.0.1:8082"),
                    (ClusterMember.ERIN, "http://127.0.0.1:8083"),
                    (ClusterMember.REINA, "http://127.0.0.1:9084"),
                )
            ],
        )

    def test_cluster_ports_build_node_api_base_url_for_members(self) -> None:
        ports = ClusterPorts()

        self.assertEqual(ports.node_api_base_url(ClusterMember.YUKI), "http://127.0.0.1:8082")
        self.assertEqual(ports.node_api_base_url(ClusterMember.ERIN), "http://127.0.0.1:8083")
        self.assertEqual(ports.node_api_base_url(ClusterMember.REINA), "http://127.0.0.1:8084")
        with self.assertRaisesRegex(ValueError, "does not expose"):
            ports.node_api_base_url(ClusterMember.PORTAL)


class _RecordingPrinter:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def line(self, text: str) -> None:
        self.lines.append(text)

    def process_line(self, member: ClusterMember, line: str) -> None:
        self.lines.append(f"{member.value}:{line}")


class DevClusterManagerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base_env = {
            "DATA_AUTHORITY_TOKEN": "authority-token",
            "BOT_TOKEN": "yuki-token",
            "ERIN_BOT_TOKEN": "erin-token",
        }
        self.settings = settings_from_environment(env=self.base_env, env_file=Path(".env"))

    def test_missing_reina_token_cannot_stop_an_existing_process(self) -> None:
        manager = DevClusterManager(base_env=self.base_env, settings=self.settings)
        for operation in (manager.start, manager.restart):
            with self.subTest(operation=operation.__name__):
                with (
                    patch.object(manager, "_cleanup_member_record") as cleanup,
                    patch.object(manager, "stop") as stop,
                    patch("dev_cluster.subprocess.Popen") as launch,
                    self.assertRaisesRegex(ValueError, "REINA_BOT_TOKEN"),
                ):
                    operation(ClusterMember.REINA)
                cleanup.assert_not_called()
                stop.assert_not_called()
                launch.assert_not_called()

    def test_repl_recovers_from_malformed_quoted_commands(self) -> None:
        manager = Mock(members=self.settings.members)
        printer = _RecordingPrinter()
        with patch("builtins.input", side_effect=["start 'reina", "quit"]):
            self.assertEqual(_run_repl(manager, printer), 0)
        self.assertTrue(any(line.startswith("Error:") for line in printer.lines))
        manager.stop_all.assert_called_once_with()

    def test_start_all_only_starts_configured_members(self) -> None:
        for reina_token in (None, "reina-token"):
            with self.subTest(reina_token=reina_token):
                env = dict(self.base_env)
                if reina_token is not None:
                    env["REINA_BOT_TOKEN"] = reina_token
                settings = settings_from_environment(env=env, env_file=Path(".env"))
                manager = DevClusterManager(base_env=env, settings=settings)
                with patch.object(manager, "start") as start:
                    manager.start_all()
                self.assertEqual(
                    [invocation.args[0] for invocation in start.call_args_list],
                    [ClusterMember.YUKI, ClusterMember.ERIN]
                    + ([ClusterMember.REINA] if reina_token else [])
                    + [ClusterMember.PORTAL],
                )

    def test_stop_reports_unavailable_process_group_support(self) -> None:
        manager = DevClusterManager(base_env=self.base_env, settings=self.settings, printer=_RecordingPrinter())
        with (
            patch("dev_cluster.os.killpg", None, create=True),
            self.assertRaisesRegex(NotImplementedError, "POSIX process groups"),
        ):
            manager._terminate_process_group(member=ClusterMember.PORTAL, pid=4321)

    def test_stop_uses_recorded_stale_process_when_member_is_untracked(self) -> None:
        with TemporaryDirectory() as temp_dir:
            printer = _RecordingPrinter()
            manager = DevClusterManager(base_env=self.base_env, settings=self.settings, printer=printer)
            record = ClusterProcessRecord(member=ClusterMember.PORTAL, pid=4321)

            with patch("dev_cluster._STATE_DIRECTORY", Path(temp_dir)):
                manager._write_process_record(record)
                with (
                    patch.object(manager, "_pid_exists", side_effect=[True, False]),
                    patch("dev_cluster.os.killpg") as killpg_mock,
                ):
                    manager.stop(ClusterMember.PORTAL)

        killpg_mock.assert_called_once_with(4321, signal.SIGTERM)
        self.assertIn("Stopping stale portal process group (pid 4321).", printer.lines)

    def test_start_cleans_stale_record_before_launching_new_process(self) -> None:
        with TemporaryDirectory() as temp_dir:
            printer = _RecordingPrinter()
            manager = DevClusterManager(base_env=self.base_env, settings=self.settings, printer=printer)
            stale_record = ClusterProcessRecord(member=ClusterMember.PORTAL, pid=1111)
            fake_process = SimpleNamespace(pid=2222, stdout=[], poll=lambda: None)
            fake_thread = SimpleNamespace(start=lambda: None)

            with patch("dev_cluster._STATE_DIRECTORY", Path(temp_dir)):
                manager._write_process_record(stale_record)
                with (
                    patch.object(manager, "_pid_exists", side_effect=[True, True, False]),
                    patch("dev_cluster.os.killpg") as killpg_mock,
                    patch("dev_cluster.subprocess.Popen", return_value=fake_process),
                    patch("dev_cluster.threading.Thread", return_value=fake_thread),
                ):
                    manager.start(ClusterMember.PORTAL)
                next_record = manager._load_process_record(ClusterMember.PORTAL)

        killpg_mock.assert_called_once_with(1111, signal.SIGTERM)
        self.assertIsNotNone(next_record)
        assert next_record is not None
        self.assertEqual(next_record.pid, 2222)
        self.assertIn("Found stale portal process from an earlier run (pid 1111); stopping it.", printer.lines)

    def test_process_exiting_during_start_does_not_leave_a_stale_record(self) -> None:
        with TemporaryDirectory() as temporary:
            manager = DevClusterManager(base_env=self.base_env, settings=self.settings, printer=_RecordingPrinter())
            process = SimpleNamespace(pid=2222, stdout=[], poll=lambda: 1)
            thread = Mock()
            thread.start.side_effect = lambda: manager._clear_process_record(ClusterMember.PORTAL, expected_pid=2222)
            with (
                patch("dev_cluster._STATE_DIRECTORY", Path(temporary)),
                patch("dev_cluster.subprocess.Popen", return_value=process),
                patch("dev_cluster.threading.Thread", return_value=thread),
            ):
                manager.start(ClusterMember.PORTAL)
                self.assertIsNone(manager._load_process_record(ClusterMember.PORTAL))

    def test_debug_mode_adds_project_debug_argument_to_member_commands(self) -> None:
        manager = DevClusterManager(
            base_env=self.base_env,
            settings=self.settings,
            command=("python", "main.py"),
            debug=True,
        )

        self.assertEqual(manager._command, ("python", "main.py", "-debug"))


class DevClusterArgumentTests(unittest.TestCase):
    def test_env_file_selection_matches_the_application_and_cli_takes_precedence(self) -> None:
        for selected, expected in (("custom.env", Path("custom.env")), ("", None)):
            with self.subTest(selected=selected), patch.dict(os.environ, {"YUKIBOT_ENV_FILE": selected}):
                self.assertEqual(parse_args([]).env_file, expected)
                self.assertEqual(parse_args(["--env-file", "explicit.env"]).env_file, Path("explicit.env"))

    def test_debug_argument_is_available(self) -> None:
        args = parse_args(["--debug", "--no-start"])

        self.assertTrue(args.debug)
        self.assertTrue(args.no_start)


class DevClusterSignalHandlerTests(unittest.TestCase):
    def test_install_signal_handlers_stops_all_processes_on_sigterm(self) -> None:
        manager = Mock()
        printer = _RecordingPrinter()
        handlers: dict[int, object] = {}

        def _capture(signum: int, handler: object) -> None:
            handlers[signum] = handler

        with patch("dev_cluster.signal.signal", side_effect=_capture):
            _install_signal_handlers(manager, printer)

        handler = handlers[int(signal.SIGTERM)]
        with self.assertRaises(SystemExit) as context:
            handler(int(signal.SIGTERM), None)

        self.assertEqual(context.exception.code, 128 + int(signal.SIGTERM))
        manager.stop_all.assert_called_once_with()
        self.assertIn("SIGTERM received; stopping all processes.", printer.lines)


if __name__ == "__main__":
    unittest.main()
