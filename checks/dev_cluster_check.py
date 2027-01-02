from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import unittest
from functools import cached_property
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import MappingProxyType
from unittest.mock import Mock, call, patch

import requests

from _authority import AUTHORITY_HEALTH_PATH
from dev_cluster import (
    ClusterMember,
    ClusterPorts,
    ClusterProcessRecord,
    DevClusterManager,
    _ConsolePrinter,
    _run_repl,
    build_process_environment,
    load_dotenv_values,
    main,
    merged_environment,
    parse_args,
    settings_from_environment,
)
from restart_state import DEV_CLUSTER_RESTART_EXIT_CODE, process_restart_exit_code


_BASE_ENV = MappingProxyType({
    "DATA_AUTHORITY_TOKEN": "authority-token",
    "BOT_TOKEN": "yuki-token",
    "ERIN_BOT_TOKEN": "erin-token",
    "MOD_WEB_DISCORD_CLIENT_ID": "discord-client-id",
})
_SETTINGS = settings_from_environment(env=_BASE_ENV, env_file=Path(".env"))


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
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
        try:
            record = ClusterProcessRecord.capture(ClusterMember.PORTAL, process.pid)
            self.assertTrue(record.is_running())
            self.assertIsNone(process.poll())
        finally:
            process.terminate()
            process.wait(timeout=5)
        self.assertFalse(record.is_running())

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
    def test_build_process_environment_for_yuki_sets_local_authority_and_node_api(self) -> None:
        env = build_process_environment(
            base_env=_BASE_ENV,
            settings=_SETTINGS,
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
            base_env=_BASE_ENV,
            settings=_SETTINGS,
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
            base_env=_BASE_ENV,
            settings=_SETTINGS,
            member=ClusterMember.PORTAL,
        )

        self.assertEqual(env["BOT_PROFILE"], "portal")
        self.assertEqual(env["BOT_TOKEN"], "")
        self.assertEqual(env["NODE_API_PORT"], "")
        self.assertEqual(env["NODE_API_PUBLIC_BASE_URL"], "")
        self.assertEqual(env["PUBLIC_BASE_URL"], "http://127.0.0.1:3180")

    def test_build_process_environment_for_reina_uses_its_own_identity_and_remote_authority(self) -> None:
        base_env = {
            **_BASE_ENV,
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


class _RecordingPrinter(_ConsolePrinter):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def line(self, text: str) -> None:
        self.lines.append(text)

    def process_line(self, member: ClusterMember, line: str) -> None:
        self.lines.append(f"{member.value}:{line}")


class DevClusterManagerTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("dev_cluster._STATE_DIRECTORY", root))
        process = self.enterContext(patch("dev_cluster.psutil.Process"))
        process.return_value.create_time.return_value = 123.0

    @cached_property
    def manager(self) -> DevClusterManager:
        return DevClusterManager(base_env=_BASE_ENV, settings=_SETTINGS, printer=_RecordingPrinter())

    def test_missing_reina_token_cannot_stop_an_existing_process(self) -> None:
        manager = self.manager
        for operation in (manager.start, manager.restart):
            with self.subTest(operation=operation.__name__):
                with (
                    patch.object(manager, "_stop_recorded_member") as cleanup,
                    patch.object(manager, "stop") as stop,
                    patch("dev_cluster.subprocess.Popen") as launch,
                    self.assertRaisesRegex(ValueError, "REINA_BOT_TOKEN"),
                ):
                    operation(ClusterMember.REINA)
                cleanup.assert_not_called()
                stop.assert_not_called()
                launch.assert_not_called()

    def test_invalid_commands_do_not_stop_the_cluster(self) -> None:
        manager = Mock(spec=DevClusterManager)
        manager.status_lines.return_value = ()
        printer = _RecordingPrinter()
        with patch("builtins.input", side_effect=["start 'reina", "quit portal", "status", "quit"]):
            self.assertEqual(_run_repl(manager, printer), 0)
        self.assertEqual(sum(line.startswith("Error:") for line in printer.lines), 2)
        manager.status_lines.assert_called_once_with()
        manager.stop_all.assert_not_called()

    def test_start_all_only_starts_configured_members(self) -> None:
        for reina_token in (None, "reina-token"):
            with self.subTest(reina_token=reina_token):
                env = dict(_BASE_ENV)
                if reina_token is not None:
                    env["REINA_BOT_TOKEN"] = reina_token
                settings = settings_from_environment(env=env, env_file=Path(".env"))
                manager = DevClusterManager(base_env=env, settings=settings)
                with patch.object(manager, "_wait_for_authority"), patch.object(manager, "start") as start:
                    manager.start_all()
                self.assertEqual(
                    [invocation.args[0] for invocation in start.call_args_list],
                    [ClusterMember.YUKI, ClusterMember.ERIN]
                    + ([ClusterMember.REINA] if reina_token else [])
                    + [ClusterMember.PORTAL],
                )

    def test_start_and_restart_all_wait_for_yuki_before_clients(self) -> None:
        for restart in (False, True):
            printer = _RecordingPrinter()
            manager = DevClusterManager(base_env=_BASE_ENV, settings=_SETTINGS, printer=printer)
            launches: list[ClusterMember] = []
            responses = iter([requests.ConnectionError(), False, True])

            def probe(path: str, *, timeout: float) -> dict[str, bool]:
                self.assertEqual(launches, [ClusterMember.YUKI])
                self.assertEqual(path, AUTHORITY_HEALTH_PATH)
                self.assertGreater(timeout, 0)
                response = next(responses)
                if isinstance(response, Exception):
                    raise response
                return {"ready": response, "user_settings_revision_checks": True}

            with (
                self.subTest(restart=restart),
                patch.object(manager, "restart" if restart else "start", side_effect=launches.append),
                patch("dev_cluster.AuthorityClient.get_json", side_effect=probe) as health,
                patch("dev_cluster.sleep"),
            ):
                manager.start_all(restart=restart)
                self.assertEqual(health.call_count, 3)
                self.assertEqual(tuple(launches), manager.members)
                self.assertFalse(printer.lines)

    def test_authority_timeout_warns_and_still_starts_clients(self) -> None:
        printer = _RecordingPrinter()
        manager = DevClusterManager(base_env=_BASE_ENV, settings=_SETTINGS, printer=printer)
        with (
            patch.object(manager, "start") as start,
            patch("dev_cluster.AuthorityClient.get_json", side_effect=requests.Timeout),
            patch("dev_cluster.monotonic", side_effect=[0, 0, 60, 60]),
            patch("dev_cluster.sleep"),
        ):
            manager.start_all()
        self.assertEqual(start.call_count, len(manager.members))
        self.assertIn("Continuing startup", printer.lines[-1])

    def test_status_and_stop_ignore_recycled_pids_and_other_process_groups(self) -> None:
        member = ClusterMember.PORTAL
        manager = self.manager
        record = ClusterProcessRecord(member, 4321, 123.0)
        with (
            patch("dev_cluster.psutil.Process") as process,
            patch("dev_cluster.os.getpgid", return_value=record.pid, create=True) as group,
            patch("dev_cluster.os.killpg", create=True) as killpg,
        ):
            process.return_value.create_time.return_value = record.created_at
            manager._write_process_record(record)
            self.assertIn("portal running pid=4321 (unmanaged)", manager.status_lines())
            for timestamp, pgid in ((124.0, record.pid), (record.created_at, 9999)):
                process.return_value.create_time.return_value = timestamp
                group.return_value = pgid
                manager._write_process_record(record)
                self.assertIn("portal stopped", manager.status_lines())
                manager.stop(member)
                self.assertIsNone(manager._load_process_record(member))
            killpg.assert_not_called()

    def test_late_exit_cannot_clear_or_restart_a_replacement(self) -> None:
        member = ClusterMember.PORTAL
        manager = self.manager
        process = Mock(pid=1111)
        process.wait.return_value = DEV_CLUSTER_RESTART_EXIT_CODE
        with (
            patch("dev_cluster.threading.Thread"),
            patch("dev_cluster.subprocess.Popen", return_value=process) as launch,
        ):
            manager.start(member)
            replacement = ClusterProcessRecord(member, process.pid, 124.0)
            manager._write_process_record(replacement)
            manager._watch_exit(manager._processes[member])
            self.assertEqual(manager._load_process_record(member), replacement)
            launch.assert_called_once()

    def test_stop_reports_unavailable_process_group_support(self) -> None:
        manager = self.manager
        with (
            patch("dev_cluster.os.killpg", None, create=True),
            self.assertRaisesRegex(NotImplementedError, "POSIX process groups"),
        ):
            manager._terminate_process_group(ClusterProcessRecord(ClusterMember.PORTAL, 4321, 123.0))

    def test_shutdown_attempts_every_stop_after_a_failure(self) -> None:
        with (
            patch.object(self.manager, "stop", side_effect=[OSError("busy")] + [None] * (len(ClusterMember) - 1)) as stop,
            self.assertRaisesRegex(OSError, "busy"),
        ):
            self.manager.stop_all()
        self.assertEqual([call.args[0] for call in stop.call_args_list], list(reversed(tuple(ClusterMember))))

    def test_stop_all_blocks_restart_requests_from_members_still_waiting_to_stop(self) -> None:
        process = Mock(pid=2222)
        process.wait.return_value = DEV_CLUSTER_RESTART_EXIT_CODE
        process.poll.return_value = DEV_CLUSTER_RESTART_EXIT_CODE
        member = ClusterMember.YUKI
        original_stop = self.manager.stop

        def stop(target: ClusterMember) -> None:
            if target is ClusterMember.PORTAL:
                self.manager._watch_exit(self.manager._processes[member])
            original_stop(target)

        with (
            patch("dev_cluster.threading.Thread"),
            patch("dev_cluster.subprocess.Popen", return_value=process) as launch,
            patch.object(self.manager, "stop", side_effect=stop),
        ):
            self.manager.start(member)
            self.manager.stop_all()
            launch.assert_called_once()
            self.assertIsNone(self.manager._load_process_record(member))

    def test_unconfirmed_kill_preserves_record_and_prevents_duplicate_launch(self) -> None:
        record = ClusterProcessRecord(ClusterMember.PORTAL, 4321, 123.0)
        self.manager._write_process_record(record)
        with (
            patch("dev_cluster._STOP_TIMEOUT_SECONDS", 0),
            patch("dev_cluster._KILL_TIMEOUT_SECONDS", 0),
            patch.object(ClusterProcessRecord, "is_running", return_value=True),
            patch("dev_cluster.os.killpg") as killpg,
            patch("dev_cluster.subprocess.Popen") as launch,
            self.assertRaisesRegex(TimeoutError, "still running"),
        ):
            self.manager.start(record.member)
        launch.assert_not_called()
        self.assertEqual(killpg.call_args_list, [call(record.pid, signal.SIGTERM), call(record.pid, signal.SIGKILL)])
        self.assertEqual(self.manager._load_process_record(record.member), record)

    def test_stop_uses_recorded_process_when_member_is_untracked(self) -> None:
        record = ClusterProcessRecord(ClusterMember.PORTAL, 4321, 123.0)
        self.manager._write_process_record(record)
        with (
            patch.object(ClusterProcessRecord, "is_running", side_effect=[True, False]),
            patch("dev_cluster.os.killpg") as killpg,
        ):
            self.manager.stop(record.member)
        killpg.assert_called_once_with(record.pid, signal.SIGTERM)
        self.assertIsNone(self.manager._load_process_record(record.member))

    def test_start_replaces_an_unmanaged_process(self) -> None:
        stale = ClusterProcessRecord(ClusterMember.PORTAL, 1111, 123.0)
        self.manager._write_process_record(stale)
        with (
            patch.object(ClusterProcessRecord, "is_running", side_effect=[True, False]),
            patch("dev_cluster.os.killpg") as killpg,
            patch("dev_cluster.subprocess.Popen", return_value=Mock(pid=2222)),
            patch("dev_cluster.threading.Thread"),
        ):
            self.manager.start(stale.member)
        killpg.assert_called_once_with(stale.pid, signal.SIGTERM)
        self.assertEqual(self.manager._load_process_record(stale.member), ClusterProcessRecord(stale.member, 2222, 123.0))

    def test_failed_launch_reaps_the_child_and_clears_its_record(self) -> None:
        member = ClusterMember.PORTAL
        process = Mock(pid=2222)
        with (
            patch("dev_cluster.subprocess.Popen", return_value=process),
            patch("dev_cluster.threading.Thread") as thread,
        ):
            thread.return_value.start.side_effect = RuntimeError("thread unavailable")
            with self.assertRaisesRegex(RuntimeError, "thread unavailable"):
                self.manager.start(member)
        process.kill.assert_called_once_with()
        process.wait.assert_called_once_with()
        self.assertNotIn(member, self.manager._processes)
        self.assertIsNone(self.manager._load_process_record(member))

    def test_debug_mode_adds_project_debug_argument_to_member_commands(self) -> None:
        manager = DevClusterManager(
            base_env=_BASE_ENV,
            settings=_SETTINGS,
            command=("python", "main.py"),
            debug=True,
        )

        self.assertEqual(manager._command, ("python", "main.py", "-debug"))

    def test_requested_restart_replaces_only_the_exiting_member(self) -> None:
        for member in ClusterMember:
            env = {**_BASE_ENV, "REINA_BOT_TOKEN": "reina-token"}
            manager = DevClusterManager(
                base_env=env, settings=settings_from_environment(env=env, env_file=None), printer=_RecordingPrinter()
            )
            first = Mock(pid=1111)
            replacement = Mock(pid=2222)
            replacement.poll.return_value = None
            with (
                self.subTest(member=member),
                patch("dev_cluster.threading.Thread"),
                patch("dev_cluster.subprocess.Popen", side_effect=[first, replacement]) as launch,
            ):
                manager.start(member)
                with patch.dict(os.environ, launch.call_args.kwargs["env"], clear=True):
                    first.wait.return_value = process_restart_exit_code()
                self.assertEqual(first.wait.return_value, DEV_CLUSTER_RESTART_EXIT_CODE)
                manager._watch_exit(manager._processes[member])
                self.assertEqual(launch.call_count, 2)
                self.assertEqual(launch.call_args_list[0], launch.call_args_list[1])
                self.assertEqual(manager._load_process_record(member), ClusterProcessRecord(member, replacement.pid, 123.0))
                self.assertIn(f"{member.value:<6} running pid=2222", manager.status_lines())

    def test_normal_exit_failure_and_manual_stop_do_not_relaunch(self) -> None:
        member = ClusterMember.PORTAL
        for code in (0, 1, -signal.SIGTERM, DEV_CLUSTER_RESTART_EXIT_CODE):
            manager = self.manager
            process = Mock(pid=1111)
            process.poll.return_value = None if code == DEV_CLUSTER_RESTART_EXIT_CODE else code
            process.wait.return_value = code
            with (
                self.subTest(code=code),
                patch("dev_cluster.threading.Thread"),
                patch("dev_cluster.subprocess.Popen", return_value=process) as launch,
                patch.object(manager, "_terminate_process_group") as terminate,
            ):
                manager.start(member)
                running = manager._processes[member]
                if code == DEV_CLUSTER_RESTART_EXIT_CODE:
                    terminate.side_effect = lambda _: manager._watch_exit(running)
                    manager.stop(member)
                    terminate.assert_called_once()
                else:
                    manager._watch_exit(running)
                launch.assert_called_once()
                self.assertIsNone(manager._load_process_record(member))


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


def test_real_members_keep_their_own_restart_state(tmp_path: Path) -> None:
    """Run two short-lived members with the same working directory and no Discord access."""
    env = {
        "BOT_TOKEN": "test",
        "ERIN_BOT_TOKEN": "test",
        "DATA_AUTHORITY_TOKEN": "test",
        "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
    }
    script = """
from datetime import datetime
import os
import restart_state as state

member = os.environ['BOT_PROFILE']
if not state.PENDING_PROCESS_RESTART_KIND_PATH.exists():
    state.mark_pending_process_restart(state.RestartKind.MANUAL_BOT)
    state.RESTART_MESSAGE_PATH.write_text(member)
    raise SystemExit(state.process_restart_exit_code())
assert state.record_process_start(datetime.now()).kind == state.RestartKind.MANUAL_BOT
assert state.RESTART_MESSAGE_PATH.read_text() == member
"""
    finished = {member: Event() for member in (ClusterMember.YUKI, ClusterMember.ERIN)}

    class Printer(_RecordingPrinter):
        def process_line(self, member: ClusterMember, line: str) -> None:
            super().process_line(member, line)
            if line.startswith("exited with code"):
                finished[member].set()

    printer = Printer()
    manager = DevClusterManager(
        base_env=env, settings=settings_from_environment(env=env, env_file=None),
        command=(sys.executable, "-c", script), cwd=tmp_path, printer=printer,
    )
    with patch("dev_cluster._STATE_DIRECTORY", tmp_path / "records"):
        try:
            for member in finished:
                manager.start(member)
            for member, event in finished.items():
                assert event.wait(5), printer.lines
                assert f"{member.value}:exited with code 0" in printer.lines, printer.lines
                assert manager._load_process_record(member) is None
            assert len(list(tmp_path.rglob("restart_type_sentinel.json"))) == len(finished)
        finally:
            manager.stop_all()


class DevClusterLifecycleTests(unittest.TestCase):
    @cached_property
    def manager(self) -> Mock:
        return Mock(spec=DevClusterManager)

    def setUp(self) -> None:
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("dev_cluster._STATE_DIRECTORY", root))
        self.enterContext(patch("dev_cluster._ConsolePrinter", return_value=_RecordingPrinter()))
        self.enterContext(patch("dev_cluster.merged_environment", return_value=_BASE_ENV))
        self.enterContext(patch("dev_cluster.DevClusterManager", self.manager))
        self.enterContext(patch("dev_cluster.signal.signal"))

    def test_second_launcher_exits_before_start_or_cleanup_and_lock_is_reusable(self) -> None:
        def second_launch(_prompt: str) -> str:
            for args in ([], ["--no-start"]):
                self.assertEqual(main(args), 1)
            self.manager.assert_called_once()
            self.manager.return_value.stop_all.assert_not_called()
            return "quit"

        with patch("builtins.input", side_effect=second_launch):
            self.assertEqual(main([]), 0)
        self.manager.return_value.start_all.assert_called_once_with()
        self.manager.return_value.stop_all.assert_called_once_with()
        with patch("builtins.input", side_effect=EOFError):
            self.assertEqual(main(["--no-start"]), 0)
        self.assertEqual(self.manager.return_value.stop_all.call_count, 2)

    def test_signal_during_start_unwinds_before_stopping_members(self) -> None:
        signals = self.enterContext(patch("dev_cluster.signal.signal"))

        def interrupt() -> None:
            handlers = dict(invocation.args for invocation in signals.call_args_list)
            try:
                handlers[signal.SIGTERM](signal.SIGTERM, None)
            finally:
                self.manager.return_value.stop_all.assert_not_called()

        self.manager.return_value.start_all.side_effect = interrupt
        with self.assertRaises(SystemExit) as context:
            main([])
        self.assertEqual(context.exception.code, 128 + signal.SIGTERM)
        self.manager.return_value.stop_all.assert_called_once_with()

    def test_start_failure_still_cleans_up_partial_cluster(self) -> None:
        self.manager.return_value.start_all.side_effect = OSError("launch failed")
        with self.assertRaisesRegex(OSError, "launch failed"):
            main([])
        self.manager.return_value.stop_all.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
