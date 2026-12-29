from __future__ import annotations

import io
import json
import shlex
import subprocess
import sys
import tarfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from subprocess import CalledProcessError
from tempfile import TemporaryDirectory
from textwrap import dedent
from unittest.mock import MagicMock, call, patch

import config
import requests
import rupdater
from _authority import AUTHORITY_HEALTH_PATH, AuthorityClient
from deployment_metadata import TRAINING_VIDEO_RELATIVE_PATH, DeploymentMetadata
from node_auth import NodeApiScope, verify_node_token


class RupdaterSyncPlanTests(unittest.TestCase):
    def test_python_updates_skip_only_top_level_development_directories(self) -> None:
        with TemporaryDirectory() as directory, patch.object(rupdater, "REPO_ROOT", Path(directory)):
            root = Path(directory)
            runtime = (Path("apps/checks/state.py"), Path("workspace.py"))
            local = (Path("checks/state_check.py"), Path("work/example.py"))
            _commit_fixture(root, {path: b"original" for path in (*runtime, *local)})
            expected = rupdater.SyncPlan(write_files=runtime, delete_files=())
            self.assertEqual(rupdater.select_sync_plan(sync_all_tracked=True), expected)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(rupdater.select_sync_plan(sync_all_tracked=False), expected)

            for path in local:
                (root / path).write_bytes(b"changed")
            self.assertEqual(rupdater.select_sync_plan(sync_all_tracked=False), rupdater.SyncPlan((), ()))
            (root / runtime[0]).write_bytes(b"changed")
            self.assertEqual(rupdater.changed_python_plan(), rupdater.SyncPlan((runtime[0],), ()))

    def test_partial_updates_handle_each_side_of_a_move_across_development_directories(self) -> None:
        with TemporaryDirectory() as directory, patch.object(rupdater, "REPO_ROOT", Path(directory)):
            root = Path(directory)
            (root / "checks").mkdir()
            (root / "checks/retired.py").touch()
            (root / "promoted.py").touch()
            plan = rupdater.parse_changed_python_plan(
                "R  checks/retired.py\0old_module.py\0R  promoted.py\0work/prototype.py\0 D checks/old_check.py\0"
            )
            self.assertEqual(plan, rupdater.SyncPlan((Path("promoted.py"),), (Path("old_module.py"),)))

    def test_parse_changed_python_plan_rejects_empty_status_output(self) -> None:
        with self.assertRaisesRegex(RuntimeError, rupdater.NO_CHANGED_PYTHON_FILES_ERROR):
            rupdater.parse_changed_python_plan("")

    def test_select_sync_plan_returns_all_tracked_plan_when_requested(self) -> None:
        tracked_plan = rupdater.SyncPlan(write_files=(Path("main.py"),), delete_files=())

        with patch.object(rupdater, "tracked_python_sync_plan", return_value=tracked_plan):
            with patch.object(rupdater, "changed_python_plan") as changed_python_plan:
                selected_plan = rupdater.select_sync_plan(sync_all_tracked=True)

        self.assertIs(selected_plan, tracked_plan)
        changed_python_plan.assert_not_called()

    def test_select_sync_plan_falls_back_to_all_tracked_when_no_changes_exist(self) -> None:
        tracked_plan = rupdater.SyncPlan(write_files=(Path("main.py"),), delete_files=())
        stdout = io.StringIO()

        with patch.object(
            rupdater,
            "changed_python_plan",
            side_effect=RuntimeError(rupdater.NO_CHANGED_PYTHON_FILES_ERROR),
        ):
            with patch.object(rupdater, "tracked_python_sync_plan", return_value=tracked_plan):
                with redirect_stdout(stdout):
                    selected_plan = rupdater.select_sync_plan(sync_all_tracked=False)

        self.assertIs(selected_plan, tracked_plan)
        self.assertIn("falling back to syncing all tracked Python files", stdout.getvalue())

    def test_prompt_release_message_strips_input(self) -> None:
        with patch("builtins.input", return_value="  Release portal improvements  "):
            message = rupdater.prompt_release_message()

        self.assertEqual(message, "Release portal improvements")

    def test_prompt_release_message_rejects_blank_input(self) -> None:
        with patch("builtins.input", return_value="   "):
            with self.assertRaisesRegex(ValueError, "required"):
                rupdater.prompt_release_message()

    def test_commit_release_changes_skips_git_when_worktree_is_clean(self) -> None:
        with (
            patch.object(rupdater, "working_tree_status", return_value=""),
            patch.object(rupdater, "run_checked") as run_checked,
        ):
            committed = rupdater.commit_release_changes(message="Release portal improvements")

        self.assertFalse(committed)
        run_checked.assert_not_called()

    def test_commit_release_changes_stages_and_commits_dirty_worktree(self) -> None:
        with (
            patch.object(rupdater, "working_tree_status", side_effect=(" M web_dash/status_pages.py\n", "")),
            patch.object(rupdater, "run_checked") as run_checked,
        ):
            committed = rupdater.commit_release_changes(message="Release portal improvements")

        self.assertTrue(committed)
        self.assertEqual(
            run_checked.call_args_list,
            [
                call(["git", "add", "--all"], password=None),
                call(["git", "commit", "-m", "Release portal improvements"], password=None),
            ],
        )

    def test_build_deployment_metadata_uses_current_revision_and_tag(self) -> None:
        deployed_at = datetime(2026, 7, 31, 4, 30, tzinfo=timezone.utc)
        with (
            patch.object(rupdater, "release_revision", return_value="abcdef123456"),
            patch.object(rupdater, "release_version", return_value="v2026.07.31.1"),
        ):
            metadata = rupdater.build_deployment_metadata(
                target_name="portal",
                source_files=(Path("rupdater.py"), Path("web_dash/status_pages.py")),
                now=deployed_at,
            )

        self.assertEqual(metadata.revision, "abcdef123456")
        self.assertEqual(metadata.version, "v2026.07.31.1")
        self.assertEqual(metadata.target_name, "portal")
        self.assertEqual(metadata.deployed_at, deployed_at)
        self.assertEqual(
            tuple(path.as_posix() for path in metadata.source_paths),
            ("rupdater.py", "web_dash/status_pages.py"),
        )


def _arguments(
    *,
    release: bool = False,
    restart: bool = False,
    no_auto_restart: bool = False,
    check: bool = False,
    dry: bool = False,
    all_tracked: bool = False,
) -> rupdater.UpdaterArguments:
    return rupdater.UpdaterArguments(
        targets=["portal"], targets_file=Path("targets.json"), release=release, restart=restart or release,
        no_auto_restart=no_auto_restart, check=check, dry=dry, all_tracked=all_tracked,
    )


class RupdaterRestartTests(unittest.TestCase):
    # unittest creates these fixtures in setUp before each test.
    config_path: Path  # pyright: ignore[reportUninitializedInstanceVariable]
    client: MagicMock  # pyright: ignore[reportUninitializedInstanceVariable]

    def setUp(self) -> None:
        root = Path(self.enterContext(TemporaryDirectory()))
        self.config_path = root / "configuration.json"
        config.save_bot_configuration(
            self.config_path,
            config.BotConfiguration(
                steamcmd_path="custom-steamcmd",
                restart_state=config.PersistedRestartState(auto_start_apps=("stale_app",)),
            ),
        )
        self.enterContext(patch.object(config, "BOT_CONFIGURATION_PATH", self.config_path))
        self.enterContext(patch.object(config, "ACTIVE_BOT_PROFILE", config.BOT_PROFILES[config.BotProfileName.YUKI]))
        self.enterContext(patch.object(config, "NODE_NAME", "test-node"))
        self.enterContext(patch.dict(vars(config), {
            "NODE_API_TOKEN_SECRET": "test-secret",
            "LOCAL_NODE_API_BASE_URL": "http://127.0.0.1:8082/api/node",
        }))
        self.enterContext(patch.object(rupdater.time, "time", return_value=1000))
        session = self.enterContext(patch("requests.Session"))
        self.client = session.return_value.__enter__.return_value
        self.client.get.return_value.json.return_value = {"running_app_ids": ["minecraft_alpha", "factorio_alpha"]}
        self.enterContext(redirect_stdout(io.StringIO()))

    def test_restart_flag_restores_apps_by_default_and_supports_opt_out(self) -> None:
        for no_auto_restart in (False, True):
            with self.subTest(no_auto_restart=no_auto_restart):
                arguments = ["rupdater.py", "portal", "--restart"]
                if no_auto_restart:
                    arguments.append("--no-auto-restart")
                with patch("sys.argv", arguments):
                    args = rupdater.parse_args()
                self.assertTrue(args.restart)
                self.assertEqual(args.no_auto_restart, no_auto_restart)

    def test_prepare_restart_saves_running_app_ids_and_authenticates_locally(self) -> None:
        app_names = rupdater.prepare_restart_auto_start_apps(enabled=True)

        self.assertEqual(app_names, ("minecraft_alpha", "factorio_alpha"))
        loaded = config.load_bot_configuration(self.config_path)
        self.assertEqual(loaded.restart_state.auto_start_apps, app_names)
        self.assertEqual(loaded.steamcmd_path, "custom-steamcmd")
        self.assertFalse(self.client.trust_env)
        self.client.get.return_value.raise_for_status.assert_called_once()
        request = self.client.get.call_args
        self.assertEqual(request.args, ("http://127.0.0.1:8082/api/node/system",))
        self.assertEqual(request.kwargs["timeout"], rupdater.RESTART_SNAPSHOT_TIMEOUT_SECONDS)
        token = request.kwargs["headers"]["Authorization"].removeprefix("Bearer ")
        grant = verify_node_token(
            secret="test-secret", token=token, node="test-node", app=None,
            required_scopes=(NodeApiScope.APPS_READ,), now=1000,
        )
        self.assertEqual(grant.scopes, frozenset({NodeApiScope.APPS_READ}))

    def test_empty_running_list_clears_stale_restart_apps(self) -> None:
        self.client.get.return_value.json.return_value = {"running_app_ids": []}

        self.assertEqual(rupdater.prepare_restart_auto_start_apps(enabled=True), ())
        self.assertEqual(config.load_bot_configuration(self.config_path).restart_state.auto_start_apps, ())

    def test_opt_out_and_portal_clear_restart_apps_without_querying_the_api(self) -> None:
        for portal in (False, True):
            with self.subTest(portal=portal):
                profile = config.BotProfileName.PORTAL if portal else config.BotProfileName.YUKI
                config.save_restart_auto_start_apps(self.config_path, ("stale_app",))
                with patch.object(config, "ACTIVE_BOT_PROFILE", config.BOT_PROFILES[profile]):
                    self.assertEqual(rupdater.prepare_restart_auto_start_apps(enabled=portal), ())
                self.client.get.assert_not_called()
                self.assertEqual(config.load_bot_configuration(self.config_path).restart_state.auto_start_apps, ())

    def test_failed_capture_preserves_state_and_raises(self) -> None:
        self.client.get.side_effect = requests.ConnectionError("Node API unavailable")

        with self.assertRaisesRegex(requests.ConnectionError, "Node API unavailable"):
            rupdater.prepare_restart_auto_start_apps(enabled=True)
        self.assertEqual(config.load_bot_configuration(self.config_path).restart_state.auto_start_apps, ("stale_app",))

    def test_invalid_or_missing_running_list_is_rejected(self) -> None:
        for payload in ({}, {"running_app_ids": "minecraft_alpha"}, {"running_app_ids": [None]}):
            with self.subTest(payload=payload):
                self.client.get.return_value.json.return_value = payload
                with self.assertRaisesRegex(ValueError, "running_app_ids"):
                    rupdater.prepare_restart_auto_start_apps(enabled=True)
                self.assertEqual(config.load_bot_configuration(self.config_path).restart_state.auto_start_apps, ("stale_app",))


class RupdaterAuthorityReadinessTests(unittest.TestCase):
    get_health: MagicMock  # pyright: ignore[reportUninitializedInstanceVariable]
    sleep: MagicMock  # pyright: ignore[reportUninitializedInstanceVariable]
    now: float = 0.0
    pending_restart: Path  # pyright: ignore[reportUninitializedInstanceVariable]

    def setUp(self) -> None:
        self.pending_restart = Path(self.enterContext(TemporaryDirectory())) / "pending-restart.json"
        self.enterContext(patch.object(rupdater, "PENDING_PROCESS_RESTART_KIND_PATH", self.pending_restart))
        self.enterContext(patch.dict(vars(config), {
            "DATA_AUTHORITY_SERVER_ENABLED": True,
            "DATA_AUTHORITY_MODE": config.DataAuthorityMode.LOCAL,
            "DATA_AUTHORITY_ENDPOINT": config.AuthorityEndpoint(scheme="https", host="authority.invalid", port=443),
            "DATA_AUTHORITY_TOKEN": "authority-secret",
            "DATA_AUTHORITY_TIMEOUT_SECONDS": 2.0,
        }))
        self.get_health = self.enterContext(patch.object(AuthorityClient, "get_json"))
        self.get_health.return_value = {"ready": True, "user_settings_revision_checks": True}
        self.enterContext(patch.object(rupdater.time, "monotonic", side_effect=lambda: self.now))
        self.sleep = self.enterContext(patch.object(rupdater.time, "sleep", side_effect=self._advance))
        self.enterContext(redirect_stdout(io.StringIO()))

    def _advance(self, duration: float) -> None:
        self.now += duration

    @staticmethod
    def _http_error(status: int) -> requests.HTTPError:
        response = requests.Response()
        response.status_code = status
        return requests.HTTPError(response=response)

    def test_ready_authority_allows_immediate_progress(self) -> None:
        rupdater.wait_for_authority_ready()
        self.get_health.assert_called_once_with(AUTHORITY_HEALTH_PATH, timeout=2.0)
        self.sleep.assert_not_called()

    def test_non_authority_targets_do_not_probe_or_wait(self) -> None:
        with patch.object(config, "DATA_AUTHORITY_SERVER_ENABLED", False):
            rupdater.wait_for_authority_ready()
        self.get_health.assert_not_called()
        self.sleep.assert_not_called()

    def test_old_authority_cannot_pass_while_the_restart_is_pending(self) -> None:
        self.pending_restart.write_text('{"kind": "update_bot"}')

        def finish_restart(duration: float) -> None:
            self._advance(duration)
            self.pending_restart.unlink()

        self.sleep.side_effect = finish_restart
        rupdater.wait_for_authority_ready()
        self.sleep.assert_called_once_with(1.0)
        self.get_health.assert_called_once_with(AUTHORITY_HEALTH_PATH, timeout=2.0)

    def test_a_health_response_after_the_deadline_cannot_pass_readiness(self) -> None:
        def delayed_health(*_args: object, **_kwargs: object) -> dict[str, bool]:
            self._advance(3.0)
            return {"ready": True, "user_settings_revision_checks": True}

        self.get_health.side_effect = delayed_health
        with patch.object(rupdater, "AUTHORITY_READY_TIMEOUT_SECONDS", 2):
            with self.assertRaises(TimeoutError):
                rupdater.wait_for_authority_ready()

    def test_retries_startup_failures_old_servers_and_missing_capabilities_until_ready(self) -> None:
        self.get_health.side_effect = [
            requests.ConnectionError("Starting"),
            self._http_error(404),
            self._http_error(503),
            {"ready": False, "user_settings_revision_checks": True},
            {"ready": True, "user_settings_revision_checks": False},
            self.get_health.return_value,
        ]
        rupdater.wait_for_authority_ready()
        self.assertEqual(self.get_health.call_count, 6)
        self.assertEqual(self.sleep.call_args_list, [call(1.0)] * 5)

    def test_timeout_limits_requests_to_remaining_time_and_reports_the_last_failure(self) -> None:
        self.get_health.side_effect = requests.ConnectionError("Still starting")
        with patch.object(rupdater, "AUTHORITY_READY_TIMEOUT_SECONDS", 2.5):
            with self.assertRaisesRegex(TimeoutError, "within 2.5s.*Further restarts were stopped.*Still starting"):
                rupdater.wait_for_authority_ready()
        self.assertEqual(self.get_health.call_args_list, [
            call(AUTHORITY_HEALTH_PATH, timeout=2.0),
            call(AUTHORITY_HEALTH_PATH, timeout=1.5),
            call(AUTHORITY_HEALTH_PATH, timeout=0.5),
        ])
        self.assertEqual(self.sleep.call_args_list, [call(1.0), call(1.0), call(0.5)])
        self.assertEqual(self.now, 2.5)

    def test_unsupported_authority_cannot_pass_readiness(self) -> None:
        self.get_health.return_value = {"ready": True, "user_settings_revision_checks": False}
        with patch.object(rupdater, "AUTHORITY_READY_TIMEOUT_SECONDS", 1):
            with self.assertRaisesRegex(TimeoutError, "does not support revision-checked"):
                rupdater.wait_for_authority_ready()

    def test_authentication_and_other_permanent_http_errors_fail_without_waiting(self) -> None:
        for status in (400, 401, 403):
            with self.subTest(status=status):
                self.get_health.side_effect = self._http_error(status)
                with self.assertRaisesRegex(RuntimeError, f"HTTP {status}.*endpoint and authentication"):
                    rupdater.wait_for_authority_ready()
                self.sleep.assert_not_called()

    def test_malformed_health_responses_are_rejected(self) -> None:
        for payload in ({}, {"ready": "true", "user_settings_revision_checks": True}):
            with self.subTest(payload=payload):
                self.get_health.return_value = payload
                with self.assertRaisesRegex(RuntimeError, "health response is invalid"):
                    rupdater.wait_for_authority_ready()
                self.sleep.assert_not_called()

    def test_remote_probe_keeps_credentials_on_the_target(self) -> None:
        target = rupdater.RemoteTarget("authority", "example.invalid", "bot", None, PurePosixPath("/srv/yukibot"))
        session = rupdater.RemoteSession(target, Path("/tmp/authority.ssh"))
        with patch.object(rupdater, "run_remote_project_command") as run:
            rupdater.wait_for_remote_authority(session)
        self.assertEqual(run.call_args.args[0], session)
        self.assertIn("wait_for_authority_ready()", run.call_args.args[1])
        self.assertNotIn("authority-secret", run.call_args.args[1])

    def test_remote_probe_has_a_process_timeout_even_when_the_network_probe_stalls(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "rupdater.py").write_text("import time\ndef wait_for_authority_ready(): time.sleep(2)\n")
            target = rupdater.RemoteTarget("authority", "example.invalid", "bot", None, PurePosixPath("/srv/yukibot"))
            session = rupdater.RemoteSession(target, root / "authority.ssh")

            def run_locally(_session: rupdater.RemoteSession, command: str) -> None:
                script = shlex.split(command)[-1]
                result = subprocess.run(
                    [sys.executable, "-c", script], cwd=root, capture_output=True, text=True, timeout=4,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("TimeoutExpired", result.stderr)

            with (
                patch.object(rupdater, "run_remote_project_command", side_effect=run_locally),
                patch.object(rupdater, "AUTHORITY_READY_TIMEOUT_SECONDS", 0.2),
            ):
                rupdater.wait_for_remote_authority(session)


class RupdaterLoggingTests(unittest.TestCase):
    def _run_command_probe(self, script: str) -> None:
        result = subprocess.run(
            [sys.executable, "-c", dedent(script)], cwd=rupdater.REPO_ROOT,
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_parser_output_and_exit_status_are_logged_and_streams_are_restored(self) -> None:
        for arguments, return_code, expected in (
            (["--help"], 0, "Synchronise Yukibot"),
            (["--invalid-option"], 2, "unrecognized arguments"),
        ):
            with self.subTest(arguments=arguments), TemporaryDirectory() as directory:
                root = Path(directory)
                stdout, stderr = io.StringIO(), io.StringIO()
                with (
                    patch.object(rupdater, "REPO_ROOT", root),
                    patch("sys.argv", ["rupdater.py", *arguments]),
                    redirect_stdout(stdout), redirect_stderr(stderr),
                ):
                    self.assertEqual(rupdater.run_logged(), return_code)
                    self.assertIs(sys.stdout, stdout)
                    self.assertIs(sys.stderr, stderr)
                log_text = (root / rupdater.UPDATER_LOG_RELATIVE_PATH).read_text()
                self.assertIn(expected, log_text)
                self.assertIn(f"Updater finished (exit status {return_code})", log_text)

    def test_console_failure_terminates_the_command_and_its_descendants(self) -> None:
        self._run_command_probe(r'''
            import io
            import os
            import signal
            import sys
            import tempfile
            import time
            from contextlib import redirect_stdout
            from pathlib import Path
            import psutil
            import rupdater

            class BrokenConsole(io.StringIO):
                def write(self, text: str) -> int:
                    if text.startswith("child-output"):
                        raise OSError("console unavailable")
                    return super().write(text)

            with tempfile.TemporaryDirectory() as directory:
                pid_path = Path(directory) / "child.pid"
                command = [sys.executable, "-c", (
                    "import os, subprocess, sys; from pathlib import Path; "
                    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
                    "Path(sys.argv[1]).write_text(str(os.getpid()) + ' ' + str(child.pid)); "
                    "os.write(1, b'child-output'); "
                    "os.write(1, b'x' * 1048576)"
                ), str(pid_path)]
                try:
                    with redirect_stdout(BrokenConsole()):
                        try:
                            rupdater.run_checked(command, password=None)
                        except OSError as error:
                            assert str(error) == "console unavailable"
                        else:
                            raise AssertionError("console failure was swallowed")
                    for pid in map(int, pid_path.read_text().split()):
                        try:
                            process = psutil.Process(pid)
                            deadline = time.monotonic() + 3
                            while process.status() != psutil.STATUS_ZOMBIE:
                                assert time.monotonic() < deadline, "failed command was left running"
                                time.sleep(0.01)
                        except psutil.NoSuchProcess:
                            pass
                finally:
                    if pid_path.exists():
                        try:
                            os.killpg(int(pid_path.read_text().split()[0]), signal.SIGKILL)
                        except ProcessLookupError:
                            pass
        ''')

    def test_output_without_a_newline_is_forwarded_before_the_command_exits(self) -> None:
        self._run_command_probe(r'''
            import io
            import sys
            import tempfile
            from contextlib import redirect_stdout
            from pathlib import Path
            import rupdater

            with tempfile.TemporaryDirectory() as directory:
                observed = Path(directory) / "observed"

                class PromptConsole(io.StringIO):
                    def write(self, text: str) -> int:
                        if text == "child-prompt":
                            observed.touch()
                        return super().write(text)

                script = (
                    "import os, sys, time\nfrom pathlib import Path\n"
                    "os.write(1, b'child-prompt')\n"
                    "deadline = time.monotonic() + 3\nobserved = Path(sys.argv[1])\n"
                    "while not observed.exists() and time.monotonic() < deadline:\n"
                    "    time.sleep(0.01)\n"
                    "sys.exit(0 if observed.exists() else 42)"
                )
                with redirect_stdout(PromptConsole()):
                    rupdater.run_checked([sys.executable, "-c", script, str(observed)], password=None)
                assert observed.exists()
        ''')

    def test_inherited_output_pipe_does_not_keep_a_finished_command_running(self) -> None:
        self._run_command_probe(r'''
            import io
            import os
            import signal
            import sys
            import tempfile
            from contextlib import redirect_stdout
            from pathlib import Path
            import rupdater

            with tempfile.TemporaryDirectory() as directory:
                pid_path = Path(directory) / "child.pid"
                script = (
                    "import subprocess, sys; from pathlib import Path; "
                    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
                    "Path(sys.argv[1]).write_text(str(child.pid)); print('launcher finished')"
                )
                try:
                    with redirect_stdout(io.StringIO()) as output:
                        rupdater.run_checked([sys.executable, "-c", script, str(pid_path)], password=None)
                    assert "launcher finished" in output.getvalue()
                finally:
                    if pid_path.exists():
                        try:
                            os.kill(int(pid_path.read_text()), signal.SIGKILL)
                        except ProcessLookupError:
                            pass
        ''')

    def test_streaming_preserves_split_unicode_and_empty_or_text_input(self) -> None:
        for payload in (b"", "こんにちは"):
            with self.subTest(payload=payload), TemporaryDirectory() as directory:
                with (
                    patch.object(rupdater, "REPO_ROOT", Path(directory)),
                    patch.object(rupdater, "COMMAND_IO_CHUNK_BYTES", 1),
                    redirect_stdout(io.StringIO()) as output,
                ):
                    command = [sys.executable, "-c", (
                        "import os, sys; "
                        "os.write(1, b'\\xe3'); os.write(1, b'\\x81\\x82'); "
                        "print(sys.stdin.buffer.read().decode('utf-8'))"
                    )]
                    if isinstance(payload, str):
                        rupdater.run_checked(command, password=None, stdin_text=payload)
                    else:
                        rupdater.run_checked(command, password=None, stdin_bytes=payload)
                self.assertIn("あ" + (payload if isinstance(payload, str) else ""), output.getvalue())

    def test_interrupt_and_surrogate_paths_are_recorded(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)

            def interrupted() -> int:
                print("path-with-surrogate-\udcff")
                raise KeyboardInterrupt

            with (
                patch.object(rupdater, "REPO_ROOT", root),
                patch.object(rupdater, "main", side_effect=interrupted),
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(rupdater.run_logged(), 130)
            log_text = (root / rupdater.UPDATER_LOG_RELATIVE_PATH).read_text()
            self.assertIn("path-with-surrogate-\\udcff", log_text)
            self.assertIn("Updater interrupted (exit status 130)", log_text)

    def test_failure_log_keeps_the_command_output_traceback_and_previous_run(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            console = io.StringIO()
            command = [sys.executable, "-c", "import sys; print('missing-command', file=sys.stderr); sys.exit(127)"]

            def fail_update() -> int:
                rupdater.run_checked(command, password=None)
                return 0

            with (
                patch.object(rupdater, "REPO_ROOT", root),
                patch.object(rupdater, "main", side_effect=fail_update),
                redirect_stdout(console),
                redirect_stderr(console),
            ):
                self.assertEqual(rupdater.run_logged(), 1)
                log_path = root / rupdater.UPDATER_LOG_RELATIVE_PATH
                failed_log = log_path.read_text()
                self.assertIn("missing-command", failed_log)
                self.assertIn("CalledProcessError", failed_log)
                self.assertIn("exit status 127", failed_log)
                self.assertIn("Updater failed (exit status 1)", failed_log)
                self.assertIn("missing-command", console.getvalue())
                with patch.object(rupdater, "main", return_value=0):
                    self.assertEqual(rupdater.run_logged(), 0)
                self.assertEqual(log_path.with_name("rupdater.1.log").read_text(), failed_log)
                self.assertIn("Updater finished (exit status 0)", log_path.read_text())

    def test_missing_local_program_is_recorded_before_connecting(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)

            def missing_program() -> int:
                rupdater.require_program("missing-command")
                return 0

            with (
                patch.object(rupdater, "REPO_ROOT", root),
                patch.object(rupdater, "main", side_effect=missing_program),
                patch.object(rupdater.shutil, "which", return_value=None),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(rupdater.run_logged(), 1)
            self.assertIn("Required program not found on PATH: missing-command", (root / rupdater.UPDATER_LOG_RELATIVE_PATH).read_text())

    def test_captured_failures_keep_remote_error_output(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)

            def fail_capture() -> int:
                rupdater.run_captured(
                    [sys.executable, "-c", "import sys; print('remote-command: not found', file=sys.stderr); sys.exit(127)"],
                    password=None,
                )
                return 0

            with (
                patch.object(rupdater, "REPO_ROOT", root),
                patch.object(rupdater, "main", side_effect=fail_capture),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(rupdater.run_logged(), 1)
            self.assertIn("remote-command: not found", (root / rupdater.UPDATER_LOG_RELATIVE_PATH).read_text())

    def test_captured_interrupt_terminates_the_command_and_its_descendants(self) -> None:
        self._run_command_probe(r'''
            import io
            import os
            import signal
            import sys
            import tempfile
            import time
            from contextlib import redirect_stdout
            from pathlib import Path
            import psutil
            import rupdater

            def interrupted(_signal: int, _frame: object) -> None:
                raise KeyboardInterrupt

            signal.signal(signal.SIGUSR1, interrupted)
            with tempfile.TemporaryDirectory() as directory:
                pid_path = Path(directory) / "command.pids"
                script = (
                    "import os, signal, subprocess, sys, time; from pathlib import Path; "
                    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
                    "Path(sys.argv[1]).write_text(str(os.getpid()) + ' ' + str(child.pid)); "
                    "os.kill(os.getppid(), signal.SIGUSR1); time.sleep(60)"
                )
                try:
                    with redirect_stdout(io.StringIO()):
                        try:
                            rupdater.run_captured([sys.executable, "-c", script, str(pid_path)], password=None)
                        except KeyboardInterrupt:
                            pass
                        else:
                            raise AssertionError("interrupt was swallowed")
                    deadline = time.monotonic() + 3
                    for pid in map(int, pid_path.read_text().split()):
                        try:
                            process = psutil.Process(pid)
                            while process.status() != psutil.STATUS_ZOMBIE:
                                assert time.monotonic() < deadline, "interrupted command was left running"
                                time.sleep(0.01)
                        except psutil.NoSuchProcess:
                            pass
                finally:
                    if pid_path.exists():
                        for pid in map(int, pid_path.read_text().split()):
                            try:
                                os.kill(pid, signal.SIGKILL)
                            except ProcessLookupError:
                                pass
        ''')

    def test_binary_input_is_sent_without_logging_it_or_blocking_output(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            payload = b"private-archive-content\0\xff" * 32768
            script = (
                "import os, sys; "
                "os.write(1, b'x' * 131072 + b'\\n'); "
                "data = sys.stdin.buffer.read(); "
                "print('bytes received:', len(data)); "
                "print('child stderr', file=sys.stderr); "
                "print('password configured:', bool(os.environ.get('SSHPASS')))"
            )

            def send_archive() -> int:
                rupdater.run_checked([sys.executable, "-c", script], password="private-password", stdin_bytes=payload)
                return 0

            with (
                patch.object(rupdater, "REPO_ROOT", root),
                patch.object(rupdater, "main", side_effect=send_archive),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(rupdater.run_logged(), 0)
            log_text = (root / rupdater.UPDATER_LOG_RELATIVE_PATH).read_text()
            self.assertIn(f"bytes received: {len(payload)}", log_text)
            self.assertIn("child stderr", log_text)
            self.assertIn("password configured: True", log_text)
            self.assertNotIn("private-archive-content", log_text)
            self.assertNotIn("private-password", log_text)


def _frontend_fixture(root: Path) -> list[Path]:
    assets = root / "frontend" / "dist" / "assets"
    assets.mkdir(parents=True)
    files = {
        Path("frontend/package.json"): b"{}",
        Path("frontend/dist/index.html"): b'<script src="/mod-web/frontend/assets/app-new.js"></script>',
        Path("frontend/dist/assets/app-new.js"): b"export const ready = true;",
        Path("frontend/dist/assets/font.woff2"): b"\x00\xff\x01",
        Path("main.py"): b"",
        Path("rupdater.py"): b"",
        Path("deployment_metadata.py"): b"",
        Path("config.py"): b"",
        Path("pyproject.toml"): b"",
        Path("uv.lock"): b"",
    }
    for path, content in files.items():
        (root / path).write_bytes(content)
    node_modules = root / "frontend" / "node_modules"
    node_modules.mkdir()
    (node_modules / "development-only.js").write_text("not deployable")
    return sorted((path for path in files if path.is_relative_to(rupdater.FRONTEND_BUILD_DIRECTORY)), key=lambda path: path.as_posix())


def _training_video(root: Path, content: bytes = b"video") -> Path:
    video = root / TRAINING_VIDEO_RELATIVE_PATH
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(content)
    return video


def _commit_fixture(root: Path, files: dict[Path, bytes]) -> str:
    for path, content in files.items():
        destination = root / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
    commands = (
        ["git", "init", "--quiet"],
        ["git", "add", "--all"],
        [
            "git", "-c", "user.name=Updater checks", "-c", "user.email=checks@example.invalid",
            "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={root / 'no-hooks'}",
            "commit", "--quiet", "-m", "Fixture revision",
        ],
    )
    for command in commands:
        subprocess.run(command, cwd=root, check=True, capture_output=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


class RupdaterLifecycleTests(unittest.TestCase):
    """Run the real archive and manifest commands in disposable installations."""

    root: Path  # pyright: ignore[reportUninitializedInstanceVariable]
    source: Path  # pyright: ignore[reportUninitializedInstanceVariable]
    revision: str  # pyright: ignore[reportUninitializedInstanceVariable]
    prepare: MagicMock  # pyright: ignore[reportUninitializedInstanceVariable]
    restart: MagicMock  # pyright: ignore[reportUninitializedInstanceVariable]
    readiness: MagicMock  # pyright: ignore[reportUninitializedInstanceVariable]

    def setUp(self) -> None:
        self.root = Path(self.enterContext(TemporaryDirectory(prefix="updater's test ")))
        self.source = self.root / "source"
        _frontend_fixture(self.source)
        ignored = f"frontend/dist/\n/{TRAINING_VIDEO_RELATIVE_PATH}\n"
        self.revision = _commit_fixture(self.source, {Path(".gitignore"): ignored.encode()})
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(rupdater, "REPO_ROOT", self.source))
        self.enterContext(patch.object(rupdater, "require_program"))
        self.enterContext(patch.object(rupdater, "build_frontend"))
        self.enterContext(patch.object(rupdater, "open_remote_session", side_effect=rupdater.RemoteSession))
        self.enterContext(patch.object(rupdater, "close_remote_session"))
        self.enterContext(patch.object(rupdater, "ssh_shell_command", side_effect=lambda _, script: [rupdater.REMOTE_SH_PATH, "-c", script]))
        self.enterContext(patch.object(rupdater.time, "sleep"))
        self.prepare = self.enterContext(patch.object(rupdater, "prepare_remote_environments"))
        self.prepare.return_value.sync_command = "true"
        self.restart = self.enterContext(patch.object(rupdater, "restart_remote"))
        self.readiness = self.enterContext(patch.object(rupdater, "wait_for_remote_authority"))

    def _update(self, *names: str, release: bool = True, restart: bool = False, all_tracked: bool = False) -> None:
        phases = {"portal": rupdater.RestartPhase.LAST, "yuki": rupdater.RestartPhase.FIRST}
        targets = [
            rupdater.RemoteTarget(
                name, "example.invalid", "bot", None, PurePosixPath(self.root / name),
                restart_phase=phases.get(name, rupdater.RestartPhase.NORMAL),
            )
            for name in names
        ]
        args = _arguments(release=release, restart=restart, all_tracked=all_tracked)
        with (
            patch.object(rupdater, "parse_args", return_value=args),
            patch.object(rupdater, "configured_targets", return_value=targets),
        ):
            self.assertEqual(rupdater.main(), 0)

    def _active(self, name: str) -> Path:
        return self.root / name / rupdater.DEPLOYMENT_METADATA_RELATIVE_PATH

    def _pending(self, name: str) -> Path:
        return self.root / name / rupdater.PENDING_DEPLOYMENT_RELATIVE_PATH

    def _assert_partial_blocked(self, *names: str) -> None:
        self.prepare.reset_mock()
        for all_tracked in (False, True):
            with self.assertRaisesRegex(RuntimeError, "pending.*--release --restart"):
                self._update(*names, release=False, all_tracked=all_tracked)
        self.prepare.assert_not_called()

    def test_optional_video_only_updates_portal_when_content_changes(self) -> None:
        path = TRAINING_VIDEO_RELATIVE_PATH
        source = _training_video(self.source, b"first")
        installed = self.root / "portal" / path
        self._update("yuki", "portal")
        self.assertEqual(installed.read_bytes(), source.read_bytes())
        self.assertFalse((self.root / "yuki" / path).exists())
        for name in ("yuki", "portal"):
            manifest = DeploymentMetadata.from_json(self._active(name).read_text())
            self.assertEqual(path in manifest.source_paths, name == "portal")

        original = installed.stat()
        with patch.object(Path, "read_bytes", side_effect=AssertionError("Buffered unchanged video")):
            self._update("portal", release=False)
        self.assertEqual(installed.stat().st_ino, original.st_ino)
        source.write_bytes(b"other")
        self._update("portal", "yuki", release=False, all_tracked=True)
        self.assertEqual(installed.read_bytes(), source.read_bytes())
        self.assertFalse((self.root / "yuki" / path).exists())

        source.unlink()
        self._update("portal")
        self.assertEqual(installed.read_bytes(), b"other")
        self.assertIn(path, DeploymentMetadata.from_json(self._active("portal").read_text()).source_paths)

    def test_portal_asset_rejects_symlinks_before_connecting(self) -> None:
        path = self.source / TRAINING_VIDEO_RELATIVE_PATH
        path.parent.mkdir(parents=True)
        path.symlink_to(self.source / "main.py")
        self._update("yuki", release=False)
        with patch.object(rupdater, "open_remote_session") as connect:
            with self.assertRaisesRegex(ValueError, "regular file"):
                self._update("portal", release=False)
            connect.assert_not_called()

    def test_empty_video_stops_release_before_commit(self) -> None:
        _training_video(self.source, b"")
        with (
            patch.object(rupdater, "working_tree_status") as status,
            self.assertRaisesRegex(ValueError, "Empty deployment asset"),
        ):
            self._update("portal")
        status.assert_not_called()
        self.assertFalse((self.root / "portal").exists())

    def test_video_truncated_during_release_preparation_stops_before_connecting(self) -> None:
        source = _training_video(self.source)

        def truncate_video() -> str:
            source.write_bytes(b"")
            return ""

        with (
            patch.object(rupdater, "working_tree_status", side_effect=truncate_video),
            patch.object(rupdater, "open_remote_session") as connect,
            self.assertRaisesRegex(ValueError, "Empty deployment asset"),
        ):
            self._update("portal")
        connect.assert_not_called()

    def test_invalid_asset_destination_stops_all_targets_before_writes(self) -> None:
        _training_video(self.source)
        destination = self.root / "portal" / TRAINING_VIDEO_RELATIVE_PATH
        destination.mkdir(parents=True)
        with self.assertRaises(CalledProcessError):
            self._update("yuki", "portal")
        self.assertFalse((self.root / "yuki").exists())
        self.assertFalse(self._pending("portal").exists())
        self.assertTrue(destination.is_dir())
        self.restart.assert_not_called()

    def test_video_changed_after_snapshot_stops_before_writes(self) -> None:
        source = _training_video(self.source, b"original")

        def replace_video(_session: rupdater.RemoteSession, _path: Path) -> None:
            source.write_bytes(b"replaced")

        with (
            patch.object(rupdater, "remote_asset_digest", side_effect=replace_video),
            self.assertRaisesRegex(RuntimeError, "Asset changed"),
        ):
            self._update("portal")
        self.assertFalse((self.root / "portal").exists())
        self.prepare.assert_not_called()

    def test_upload_streams_the_verified_snapshot_even_if_the_source_changes(self) -> None:
        content = b"a" * rupdater.COMMAND_IO_CHUNK_BYTES + b"last chunk"
        source = _training_video(self.source, content)
        runtime = self.prepare.return_value

        def change_after_preflight(*_args: object, **_kwargs: object) -> MagicMock:
            source.write_bytes(b"later edit")
            return runtime

        self.prepare.side_effect = change_after_preflight
        with patch.object(Path, "read_bytes", side_effect=AssertionError("Buffered changed video")):
            self._update("portal")
        self.assertEqual((self.root / "portal" / TRAINING_VIDEO_RELATIVE_PATH).read_bytes(), content)

    def test_pending_write_failure_prevents_live_transfer_in_both_modes(self) -> None:
        with patch.object(rupdater, "REMOTE_MV_PATH", "/bin/false"):
            for release in (False, True):
                with self.subTest(release=release), self.assertRaises(CalledProcessError):
                    self._update("node", release=release)
                self.assertFalse((self.root / "node" / "main.py").exists())
                self.assertFalse(self._pending("node").exists())
        self.restart.assert_not_called()

    def test_invalid_pending_manifests_block_recovery_before_preflight(self) -> None:
        pending = self._pending("node")
        pending.parent.mkdir(parents=True)
        other = DeploymentMetadata(revision=self.revision, target_name="other", deployed_at=datetime.now(timezone.utc))
        empty_inventory = DeploymentMetadata(revision=self.revision, target_name="node", deployed_at=other.deployed_at)
        for raw in ("", "{invalid", other.to_json(), empty_inventory.to_json()):
            pending.write_text(raw)
            with self.subTest(raw=raw), self.assertRaises((CalledProcessError, ValueError)):
                self._update("node")
            self.assertEqual(pending.read_text(), raw)
        self.prepare.assert_not_called()

    def test_archive_cut_between_members_cannot_be_activated(self) -> None:
        send = rupdater.run_remote_shell

        def truncate(session: rupdater.RemoteSession, command: str, *, stdin_bytes: bytes | None = None) -> None:
            if stdin_bytes and not stdin_bytes.startswith(b"{"):
                with tarfile.open(fileobj=io.BytesIO(stdin_bytes)) as archive:
                    files = (member for member in archive if member.isfile())
                    next(files)
                    stdin_bytes = stdin_bytes[:next(files).offset]
            send(session, command, stdin_bytes=stdin_bytes)

        with patch.object(rupdater, "run_remote_shell", side_effect=truncate), self.assertRaises(CalledProcessError):
            self._update("node")
        self.assertEqual(list((self.root / "node").iterdir()), [self._pending("node").parent])
        self.assertTrue(self._pending("node").is_file())
        self.restart.assert_not_called()
        self._assert_partial_blocked("node")

    def test_failed_promotion_keeps_pending_and_stops_later_restarts(self) -> None:
        active = self._active("yuki")
        self.readiness.side_effect = lambda _: active.mkdir()
        with self.assertRaises(CalledProcessError):
            self._update("portal", "yuki")
        self.restart.assert_called_once()
        self.assertEqual(list(active.iterdir()), [])
        active.rmdir()
        for name in ("yuki", "portal"):
            self._assert_partial_blocked(name)
        self.readiness.side_effect = None
        self._update("yuki", "portal")
        self.assertFalse(self._pending("yuki").exists())
        self.assertTrue(active.is_file())

    def test_superseded_update_cannot_consume_a_newer_pending_manifest(self) -> None:
        for release in (True, False):
            name = "release" if release else "partial"
            pending = self._pending(name)
            newer = DeploymentMetadata(
                revision="abcdef1", target_name=name, deployed_at=datetime.now(timezone.utc),
                source_paths=(PurePosixPath("another.py"),),
            )
            self.readiness.side_effect = lambda _: pending.write_text(newer.to_json())
            with self.subTest(release=release), self.assertRaises(CalledProcessError):
                self._update(name, release=release, restart=True)
            self.assertEqual(pending.read_text(), newer.to_json())
            self.assertFalse(self._active(name).exists())
            self._assert_partial_blocked(name)

    def test_interrupted_first_install_and_retry_remember_every_attempted_file(self) -> None:
        root = self.root / "node"
        asset = Path("frontend/dist/assets/app-new.js")
        transfer = rupdater.sync_files

        def interrupt(session: rupdater.RemoteSession, archive: bytes) -> None:
            self.assertTrue(self._pending("node").is_file())
            self.assertFalse((root / "main.py").exists())
            transfer(session, archive)
            raise KeyboardInterrupt

        with patch.object(rupdater, "sync_files", side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            self._update("node")
        self.assertFalse(self._active("node").exists())
        self._assert_partial_blocked("node")
        (root / "local.py").touch()
        second = asset.with_name("second.js")
        (self.source / asset).rename(self.source / second)
        with patch.object(rupdater, "delete_remote_files", side_effect=OSError("cleanup")), self.assertRaises(OSError):
            self._update("node")
        self.assertTrue(all((root / path).is_file() for path in (asset, second)))
        self.restart.assert_not_called()
        (self.source / second).unlink()
        self._update("node")
        self.assertFalse(self._pending("node").exists())
        self.assertTrue((root / "local.py").exists())
        active = DeploymentMetadata.from_json(self._active("node").read_text())
        for path in (asset, second):
            self.assertFalse((root / path).exists())
            self.assertNotIn(path, active.source_paths)

    def test_failed_restart_preserves_production_manifest_until_successful_retry(self) -> None:
        revision = "89c25490acd2f7a033c5cd2a9f4688b6af9f9b7a"
        previous = json.dumps({
            "schema_version": 1, "target_name": "yuki", "revision": revision, "version": None,
            "deployed_at": "2026-12-01T00:00:00Z", "source_paths": ["main.py", "old.py"],
        })
        active = self._active("yuki")
        active.parent.mkdir(parents=True)
        active.write_text(previous)
        old = self.root / "yuki" / "old.py"
        old.touch()
        self.restart.side_effect = CalledProcessError(1, ["restart"])
        with self.assertRaises(CalledProcessError):
            self._update("yuki")
        self.readiness.assert_not_called()
        self.assertEqual(active.read_text(), previous)
        self.assertFalse(old.exists())
        self._assert_partial_blocked("yuki")
        self.restart.side_effect = None
        with patch.object(config, "_PROJECT_SOURCE_DIRECTORY", self.root / "yuki"):
            self.assertEqual(config.MOD_WEB_BUILD_SHA, revision)
            self._update("yuki")
            self.assertEqual(config.MOD_WEB_BUILD_SHA, self.revision)
            self.assertEqual(config.MOD_WEB_DEPLOYMENT_METADATA, DeploymentMetadata.from_json(active.read_text()))
        self.assertFalse(self._pending("yuki").exists())

    def test_failed_readiness_promotes_only_preceding_targets_and_all_can_retry(self) -> None:
        names = ("portal", "node", "yuki")
        self.readiness.side_effect = [None, TimeoutError("not ready")]
        with self.assertRaisesRegex(TimeoutError, "not ready"):
            self._update(*names)
        self.assertEqual([item.args[0].target.name for item in self.restart.call_args_list], ["yuki", "node"])
        self.assertFalse(self._pending("yuki").exists())
        self.assertTrue(self._active("yuki").exists())
        for name in ("node", "portal"):
            self.assertFalse(self._active(name).exists())
            self.assertTrue(self._pending(name).is_file())
            self._assert_partial_blocked("yuki", name)
        self.readiness.side_effect = None
        self._update(*names)
        for name in names:
            self.assertFalse(self._pending(name).exists())
            active = DeploymentMetadata.from_json(self._active(name).read_text())
            self.assertEqual((active.target_name, active.revision), (name, self.revision))
        self._update(*names, release=False)

    def test_partial_syncs_never_promote_and_dependency_failure_requires_full_recovery(self) -> None:
        self._update("node")
        active = self._active("node").read_bytes()
        extra = Path("uncommitted.py")
        (self.source / extra).touch()
        for restart in (False, True):
            self._update("node", release=False, restart=restart)
            self.assertEqual(self._active("node").read_bytes(), active)
            self.assertFalse(self._pending("node").exists())
        self.prepare.return_value.sync_command = "false"
        with self.assertRaises(CalledProcessError):
            self._update("node", release=False)
        self.assertEqual(self._active("node").read_bytes(), active)
        self._assert_partial_blocked("node")
        (self.source / extra).unlink()
        self.prepare.return_value.sync_command = "true"
        self._update("node")
        self.assertFalse((self.root / "node" / extra).exists())
        self._update("node", release=False, all_tracked=True)


class RupdaterEnvironmentTests(unittest.TestCase):
    runtime = rupdater.DeploymentRuntime((0, 14, 0), "3.14.11")

    def test_uv_updates_are_optional(self) -> None:
        for options in ([], ["--no-uv-update"]):
            with self.subTest(options=options), patch("sys.argv", ["rupdater.py", *options]):
                self.assertEqual(rupdater.parse_args().no_uv_update, bool(options))

    def test_incomplete_archives_fail_before_a_remote_change(self) -> None:
        with TemporaryDirectory() as directory, patch.object(rupdater, "REPO_ROOT", Path(directory)):
            _frontend_fixture(Path(directory))
            archive = rupdater.build_sync_archive([Path("pyproject.toml")])
            with self.assertRaisesRegex(ValueError, "uv.lock"):
                rupdater._dependency_archive(archive)

    def test_runtime_uses_the_project_interpreter_and_rejects_invalid_versions(self) -> None:
        with patch.object(rupdater, "run_captured", side_effect=["uv 0.14.0 (build)", "3.14.11\n"]):
            self.assertEqual(rupdater.DeploymentRuntime.local(), self.runtime)
        with self.assertRaisesRegex(ValueError, "uv --version"):
            rupdater._uv_version("uv 0.14.0-dev")
        with self.assertRaisesRegex(ValueError, "Python version"):
            rupdater.DeploymentRuntime((0, 14, 0), "3.14.11; exit 0")

    def test_preflight_checks_the_snapshot_and_only_installs_changes_in_staging(self) -> None:
        with TemporaryDirectory(prefix="deploy check ") as directory:
            root = Path(directory)
            _frontend_fixture(root)
            (root / "uv.lock").write_text("snapshot")
            target = rupdater.RemoteTarget("node", "example.invalid", "bot", None, PurePosixPath(root / "live"))
            with patch.object(rupdater, "REPO_ROOT", root):
                archive = rupdater.build_sync_archive([*rupdater.DEPENDENCY_FILES, Path("main.py")])
            (root / "uv.lock").write_text("edited")
            dependencies = rupdater._dependency_archive(archive)
            uv = root / ".local/bin/uv"
            uv.parent.mkdir(parents=True)
            uv.write_text(dedent("""\
                #!/bin/sh
                set -eu
                test -z "${UV_PROJECT-}${UV_WORKING_DIR-}${UV_PYTHON-}"
                test "$1 $2 $3 $4 $5" = "sync --locked --python 3.14.11 --directory"
                test "$(cat "$6/uv.lock")" = snapshot
                test -f "$6/pyproject.toml"
                test ! -e "$6/main.py"
                if [ "${7:-}" = --check ]; then
                    test "$UV_PROJECT_ENVIRONMENT" = "$PWD/live/.venv"
                    echo "probe diagnostic" >&2
                    exit "$check_status"
                fi
                test "$UV_PROJECT_ENVIRONMENT" = .venv
                touch installed
                exit "$install_status"
                """))
            uv.chmod(0o700)
            command = rupdater.build_environment_check_command(target, self.runtime)
            for check, install, expected in ((0, 1, 0), (1, 0, 0), (1, 7, 7), (2, 0, 2)):
                with self.subTest(check=check, install=install):
                    marker = root / "installed"
                    marker.unlink(missing_ok=True)
                    process = subprocess.run(
                        [rupdater.REMOTE_SH_PATH, "-c", command], input=dependencies, capture_output=True,
                        env={
                            "HOME": directory, "UV_PROJECT": "/other", "UV_PROJECT_ENVIRONMENT": "/other/venv",
                            "UV_WORKING_DIR": "/other", "UV_PYTHON": "3.13",
                            "check_status": str(check), "install_status": str(install),
                        },
                    )
                    self.assertEqual(process.returncode, expected, process.stderr)
                    self.assertEqual(marker.exists(), check == 1)
                    self.assertEqual(b"probe diagnostic" in process.stderr, check == 2)
                    self.assertFalse((root / "live").exists())
                    self.assertFalse(list(root.glob(".yukibot-preflight.*")))

    def test_shared_accounts_update_uv_once_and_all_projects_are_checked(self) -> None:
        sessions = [
            rupdater.RemoteSession(
                rupdater.RemoteTarget(name, host, "bot", None, PurePosixPath("/srv", name)), Path(name),
            )
            for name, host in (("yuki", "a"), ("erin", "b"), ("portal", "a"))
        ]
        for update in (True, False):
            with (
                self.subTest(update=update),
                patch.object(rupdater.DeploymentRuntime, "local", return_value=self.runtime),
                patch.object(rupdater, "_dependency_archive", return_value=b"snapshot"),
                patch.object(rupdater, "check_remote_tools", side_effect=[(0, 10, 4), (0, 14, 1), (0, 14, 0)]) as probe,
                patch.object(rupdater, "run_remote_shell") as run,
            ):
                rupdater.prepare_remote_environments(sessions, b"archive", update_uv=update)
                self.assertEqual(probe.call_count, 3 if update else 2)
                commands = run.call_args_list
                if update:
                    self.assertTrue(commands[0].args[1].endswith("uv self update 0.14.0"))
                    commands = commands[1:]
                self.assertEqual([item.args[0] for item in commands], sessions)
                self.assertTrue(all(item.kwargs["stdin_bytes"] == b"snapshot" for item in commands))

    def test_update_rechecks_the_uv_found_on_path(self) -> None:
        target = rupdater.RemoteTarget("node", "example.invalid", "bot", None, PurePosixPath("/srv/app"))
        session = rupdater.RemoteSession(target, Path("/tmp/example.ssh"))
        with (
            patch.object(rupdater, "run_remote_shell"),
            patch.object(rupdater, "check_remote_tools", return_value=(0, 10, 4)),
            self.assertRaisesRegex(RuntimeError, "still needs uv"),
        ):
            rupdater._update_remote_uv(session, self.runtime.uv_version)


class RupdaterFrontendTests(unittest.TestCase):
    prepare: MagicMock  # pyright: ignore[reportUninitializedInstanceVariable]

    def setUp(self) -> None:
        self.prepare = self.enterContext(patch.object(rupdater, "prepare_remote_environments"))
        self.enterContext(patch.object(rupdater, "run_remote_shell_captured", return_value=""))
        self.enterContext(patch.object(rupdater, "run_remote_shell"))

    def test_partial_updates_require_the_recorded_revision_on_every_target(self) -> None:
        with TemporaryDirectory() as directory, patch.object(rupdater, "REPO_ROOT", Path(directory)):
            root = Path(directory)
            _frontend_fixture(root)
            head = _commit_fixture(root, {})
            (root / "main.py").write_text("changed")
            targets = [
                rupdater.RemoteTarget(name, "example.invalid", "bot", None, PurePosixPath(root / name))
                for name in ("first", "second")
            ]
            sessions = [rupdater.RemoteSession(target, root / f"{target.name}.ssh") for target in targets]
            previous = [
                DeploymentMetadata(revision=revision, deployed_at=datetime.now(timezone.utc), target_name=target.name)
                for target, revision in zip(targets, (head[:7], "0" * 40), strict=True)
            ]
            for all_tracked in (False, True):
                with (
                    self.subTest(all_tracked=all_tracked),
                    patch.object(rupdater, "parse_args", return_value=_arguments(all_tracked=all_tracked, restart=True)),
                    patch.object(rupdater, "configured_targets", return_value=targets),
                    patch.object(rupdater, "build_frontend"),
                    patch.object(rupdater, "open_remote_session", side_effect=sessions),
                    patch.object(rupdater, "read_deployment_metadata", side_effect=[previous[0], None, previous[1], None]),
                    patch.object(rupdater, "run_remote_shell") as remote,
                    patch.object(rupdater, "close_remote_session") as close,
                    redirect_stdout(io.StringIO()),
                ):
                    with self.assertRaisesRegex(RuntimeError, f"second.*{head}.*--release --restart"):
                        rupdater.main()
                    self.prepare.assert_not_called()
                    remote.assert_not_called()
                    self.assertEqual(close.call_args_list, [call(session) for session in reversed(sessions)])

    def test_later_preflight_failures_prevent_all_project_writes_and_restarts(self) -> None:
        for failure_point in ("read_deployment_metadata", "prepare_remote_environments"):
            with self.subTest(failure_point=failure_point), TemporaryDirectory() as directory:
                root = Path(directory)
                assets = _frontend_fixture(root)
                targets = [
                    rupdater.RemoteTarget(name, "example.invalid", "bot", None, PurePosixPath(f"/srv/{name}"))
                    for name in ("first", "second")
                ]
                sessions = [rupdater.RemoteSession(target, root / f"{target.name}.ssh") for target in targets]
                metadata = DeploymentMetadata(
                    revision="abcdef123456", deployed_at=datetime.now(timezone.utc), target_name=targets[0].name,
                )
                with ExitStack() as stack:
                    for context in (
                        patch.object(rupdater, "REPO_ROOT", root),
                        patch.object(rupdater, "parse_args", return_value=_arguments(release=True)),
                        patch.object(rupdater, "require_program"),
                        patch.object(rupdater, "configured_targets", return_value=targets),
                        patch.object(rupdater, "build_frontend"),
                        patch.object(rupdater, "working_tree_status", return_value=""),
                        patch.object(rupdater, "tracked_project_sync_plan", return_value=rupdater.SyncPlan((Path("main.py"), *assets), ())),
                        patch.object(rupdater, "build_deployment_metadata", return_value=metadata),
                        patch.object(rupdater, "build_sync_archive", return_value=b"archive"),
                        patch.object(rupdater, "open_remote_session", side_effect=sessions),
                    ):
                        stack.enter_context(context)
                    read = stack.enter_context(patch.object(rupdater, "read_deployment_metadata", return_value=None))
                    error = RuntimeError("second target failed")
                    if failure_point == "read_deployment_metadata":
                        read.side_effect = [None, None, None, error]
                    else:
                        self.prepare.side_effect = error
                    mutations = [stack.enter_context(patch.object(rupdater, name)) for name in (
                        "sync_files", "delete_remote_files", "run_remote_project_command", "write_deployment_metadata",
                        "restart_remote", "wait_for_remote_authority",
                    )]
                    close = stack.enter_context(patch.object(rupdater, "close_remote_session"))
                    stack.enter_context(redirect_stdout(io.StringIO()))
                    with self.assertRaisesRegex(RuntimeError, "second target failed"):
                        rupdater.main()
                for mutation in mutations:
                    mutation.assert_not_called()
                self.assertEqual(close.call_args_list, [call(session) for session in reversed(sessions)])

    def test_session_cleanup_attempts_every_connection_after_a_close_failure(self) -> None:
        targets = [
            rupdater.RemoteTarget(name, "example.invalid", "bot", None, PurePosixPath(f"/srv/{name}"))
            for name in ("first", "second", "third")
        ]
        sessions = [rupdater.RemoteSession(target, Path(f"/tmp/{target.name}.ssh")) for target in targets]
        with (
            patch.object(rupdater, "parse_args", return_value=_arguments()),
            patch.object(rupdater, "require_program"),
            patch.object(rupdater, "configured_targets", return_value=targets),
            patch.object(rupdater, "build_frontend"),
            patch.object(rupdater, "frontend_runtime_files", return_value=[]),
            patch.object(rupdater, "select_sync_plan", return_value=rupdater.SyncPlan((Path("main.py"),), ())),
            patch.object(rupdater, "planned_sync_files", return_value=[Path("main.py")]),
            patch.object(rupdater, "build_sync_archive", return_value=b"archive"),
            patch.object(rupdater, "open_remote_session", side_effect=sessions),
            patch.object(rupdater, "sync_files"),
            patch.object(rupdater, "delete_remote_files"),
            patch.object(rupdater, "run_remote_project_command"),
            patch.object(rupdater, "close_remote_session", side_effect=[OSError("Close failed"), None, None]) as close,
            redirect_stdout(io.StringIO()),
        ):
            with self.assertRaisesRegex(OSError, "Close failed"):
                rupdater.main()
        self.assertEqual(close.call_args_list, [call(session) for session in reversed(sessions)])

    def test_git_snapshot_uses_committed_bytes_and_status_handles_literal_names(self) -> None:
        original = Path('日本語 [1] "file".py')
        renamed = Path('renamed -> 日本語.py')
        with TemporaryDirectory() as directory, patch.object(rupdater, "REPO_ROOT", Path(directory)):
            root = Path(directory)
            revision = _commit_fixture(root, {original: b"committed\n"})
            subprocess.run(["git", "mv", "--", str(original), str(renamed)], cwd=root, check=True, capture_output=True)
            (root / renamed).write_bytes(b"modified after commit\n")

            self.assertEqual(rupdater.tracked_python_files(), [renamed])
            self.assertEqual(rupdater.changed_python_plan(), rupdater.SyncPlan((renamed,), (original,)))
            archive = rupdater.build_sync_archive([original], revision=revision)
            with tarfile.open(fileobj=io.BytesIO(archive)) as built:
                source = built.extractfile(original.as_posix())
                assert source is not None
                self.assertEqual(source.read(), b"committed\n")

    def test_release_snapshot_refuses_to_silently_omit_export_ignored_files(self) -> None:
        with TemporaryDirectory() as directory, patch.object(rupdater, "REPO_ROOT", Path(directory)):
            revision = _commit_fixture(Path(directory), {
                Path("source.py"): b"source\n", Path(".gitattributes"): b"source.py export-ignore\n",
            })
            with self.assertRaisesRegex(ValueError, "does not match"):
                rupdater.build_sync_archive([Path("source.py")], revision=revision)

    def test_release_archive_combines_committed_sources_with_the_current_build(self) -> None:
        with TemporaryDirectory() as directory, patch.object(rupdater, "REPO_ROOT", Path(directory)):
            root = Path(directory)
            _frontend_fixture(root)
            old_asset = Path("frontend/dist/assets/old.js")
            revision = _commit_fixture(root, {old_asset: b"obsolete build"})
            (root / old_asset).unlink()
            (root / "main.py").write_bytes(b"edited after commit")
            (root / "frontend/dist/index.html").write_bytes(b"fresh index")
            new_asset = Path("frontend/dist/assets/ignored.png")
            (root / ".gitignore").write_text("frontend/dist/\n")
            (root / new_asset).write_bytes(b"fresh artwork")

            plan = rupdater.tracked_project_sync_plan()
            self.assertTrue(all(not path.is_relative_to(rupdater.FRONTEND_BUILD_DIRECTORY) for path in plan.write_files))
            files = rupdater.planned_sync_files([*plan.write_files, *rupdater.frontend_runtime_files()])
            payload = rupdater.build_sync_archive(files, revision=revision)
            (root / new_asset).write_bytes(b"edited after archiving")

            with tarfile.open(fileobj=io.BytesIO(payload)) as archive:
                names = {item.name for item in archive if item.isfile()}
                self.assertEqual(names, {path.as_posix() for path in files})
                self.assertNotIn(old_asset.as_posix(), names)
                for path, content in (
                    (Path("main.py"), b""),
                    (Path("frontend/dist/index.html"), b"fresh index"),
                    (new_asset, b"fresh artwork"),
                ):
                    source = archive.extractfile(path.as_posix())
                    assert source is not None
                    self.assertEqual(source.read(), content)

    def test_release_archive_rejects_generated_symlinks(self) -> None:
        with TemporaryDirectory() as directory, patch.object(rupdater, "REPO_ROOT", Path(directory)):
            root = Path(directory)
            revision = _commit_fixture(root, {Path("source.py"): b"source"})
            output = root / "frontend/dist"
            output.mkdir(parents=True)
            (output / "index.html").symlink_to(root / "source.py")
            with self.assertRaisesRegex(ValueError, "regular file"):
                rupdater.build_sync_archive([Path("source.py"), Path("frontend/dist/index.html")], revision=revision)

    def test_all_nodes_receive_one_archive_and_restart_in_configured_phases(self) -> None:
        for readiness_fails in (False, True):
            with self.subTest(readiness_fails=readiness_fails), TemporaryDirectory() as directory:
                root = Path(directory)
                _frontend_fixture(root)
                (root / "main.py").write_bytes(b"original snapshot\n")
                _commit_fixture(root, {})
                phases = {"portal": "last", "erin": "normal", "reina": "normal", "yuki": "first"}
                target_file = root / "targets.json"
                target_file.write_text(json.dumps({"targets": {
                    name: {
                        "host": "example.invalid", "user": "bot", "remote_root": f"/srv/{name}",
                        "restart_command": "true", "restart_phase": phase,
                    }
                    for name, phase in phases.items()
                }}))
                target_file.chmod(0o600)
                args = _arguments(restart=True)
                args.targets = []
                args.targets_file = target_file
                archives: list[bytes] = []
                connections: list[rupdater.RemoteSession] = []

                def open_session(target: rupdater.RemoteTarget, control_directory: Path) -> rupdater.RemoteSession:
                    self.assertEqual(control_directory.stat().st_mode & 0o777, 0o700)
                    session = rupdater.RemoteSession(target, rupdater.ssh_control_path(target, control_directory))
                    connections.append(session)
                    return session

                def transfer(_session: rupdater.RemoteSession, archive: bytes) -> None:
                    archives.append(archive)
                    (root / "main.py").write_bytes(b"edited during deployment\n")

                with (
                    patch.object(rupdater, "REPO_ROOT", root),
                    patch.object(rupdater, "parse_args", return_value=args),
                    patch.object(rupdater, "require_program"),
                    patch.object(rupdater, "build_frontend"),
                    patch.object(rupdater, "select_sync_plan", return_value=rupdater.SyncPlan(
                        (Path("main.py"),), (Path("main.py"), Path("old.py"), Path("old.py")),
                    )),
                    patch.object(rupdater, "build_sync_archive", wraps=rupdater.build_sync_archive) as build_archive,
                    patch.object(rupdater, "open_remote_session", side_effect=open_session),
                    patch.object(rupdater, "sync_files", side_effect=transfer),
                    patch.object(rupdater, "delete_remote_files") as delete,
                    patch.object(rupdater, "run_remote_project_command") as sync_dependencies,
                    patch.object(rupdater, "finish_target_update") as finish,
                    patch.object(rupdater, "restart_remote") as restart,
                    patch.object(rupdater, "wait_for_remote_authority") as readiness,
                    patch.object(rupdater, "close_remote_session") as close,
                    patch.object(rupdater.time, "sleep") as sleep,
                    redirect_stdout(io.StringIO()),
                ):
                    calls = MagicMock()
                    calls.attach_mock(restart, "restart")
                    calls.attach_mock(readiness, "readiness")
                    if readiness_fails:
                        readiness.side_effect = CalledProcessError(1, ["ssh", "authority-readiness"])
                        with self.assertRaises(CalledProcessError):
                            rupdater.main()
                    else:
                        self.assertEqual(rupdater.main(), 0)
                build_archive.assert_called_once()
                self.assertEqual(len(archives), len(phases))
                self.assertTrue(all(archive is archives[0] for archive in archives))
                self.assertEqual(sync_dependencies.call_args_list, [
                    call(session, self.prepare.return_value.sync_command) for session in connections
                ])
                expected_names = ["yuki"] if readiness_fails else ["yuki", "erin", "reina", "portal"]
                sessions = {session.target.name: session for session in connections}
                completed = [item.args[0] for item in finish.call_args_list]
                self.assertEqual([update.session for update in completed], [] if readiness_fails else [
                    sessions[name] for name in expected_names
                ])
                self.assertTrue(all(update.release is None for update in completed))
                self.assertEqual(calls.mock_calls, [
                    event for name in expected_names for event in (
                        call.restart(sessions[name], auto_restart_apps=True), call.readiness(sessions[name]),
                    )
                ])
                self.assertEqual(sleep.call_args_list, [] if readiness_fails else [call(5), call(5), call(5)])
                self.assertEqual(close.call_args_list, [call(session) for session in reversed(connections)])
                self.assertTrue(all(item.args[1] == [Path("old.py")] for item in delete.call_args_list))
                self.assertFalse(connections[0].control_path.parent.exists())
                with tarfile.open(fileobj=io.BytesIO(archives[0])) as built:
                    source = built.extractfile("main.py")
                    assert source is not None
                    self.assertEqual(source.read(), b"original snapshot\n")

    def test_runtime_files_include_the_complete_build_and_exclude_dependencies(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            expected = _frontend_fixture(root)
            with patch.object(rupdater, "REPO_ROOT", root):
                self.assertEqual(rupdater.frontend_runtime_files(), expected)
                archive = rupdater.build_sync_archive(expected)
            with tarfile.open(fileobj=io.BytesIO(archive)) as built:
                font = built.extractfile("frontend/dist/assets/font.woff2")
                assert font is not None
                self.assertEqual(font.read(), b"\x00\xff\x01")

    def test_old_files_are_deleted_only_after_a_successful_transfer(self) -> None:
        target = rupdater.RemoteTarget(
            name="portal", host="example.invalid", user="test",
            password=None, remote_root=PurePosixPath("/srv/yukibot"),
        )
        session = rupdater.RemoteSession(target=target, control_path=Path("/tmp/test-ssh"))
        for fails, restart, no_auto_restart in (
            (False, False, False), (True, True, False), (False, True, False), (False, True, True),
        ):
            with self.subTest(transfer_fails=fails, restart=restart, no_auto_restart=no_auto_restart), TemporaryDirectory() as directory:
                root = Path(directory)
                _frontend_fixture(root)
                _commit_fixture(root, {})
                events: list[str] = []

                def sync(_session: rupdater.RemoteSession, _archive: bytes) -> None:
                    events.append("transfer")
                    if fails:
                        raise RuntimeError("Transfer failed")

                with (
                    patch.object(rupdater, "REPO_ROOT", root),
                    patch.object(rupdater, "parse_args", return_value=_arguments(restart=restart, no_auto_restart=no_auto_restart)),
                    patch.object(rupdater, "require_program"),
                    patch.object(rupdater, "configured_targets", return_value=[target]),
                    patch.object(rupdater, "build_frontend"),
                    patch.object(rupdater, "select_sync_plan", return_value=rupdater.SyncPlan(
                        write_files=(Path("main.py"),), delete_files=(Path("frontend/dist/assets/old.js"),),
                    )),
                    patch.object(rupdater, "open_remote_session", return_value=session),
                    patch.object(rupdater, "sync_files", side_effect=sync),
                    patch.object(rupdater, "delete_remote_files", side_effect=lambda *_: events.append("delete")),
                    patch.object(rupdater, "run_remote_project_command"),
                    patch.object(rupdater, "restart_remote") as restart_remote,
                    patch.object(rupdater, "wait_for_remote_authority") as readiness,
                    patch.object(rupdater, "close_remote_session") as close,
                    redirect_stdout(io.StringIO()),
                ):
                    if fails:
                        with self.assertRaisesRegex(RuntimeError, "Transfer failed"):
                            rupdater.main()
                    else:
                        self.assertEqual(rupdater.main(), 0)
                    close.assert_called_once_with(session)
                    if restart and not fails:
                        restart_remote.assert_called_once_with(session, auto_restart_apps=not no_auto_restart)
                        readiness.assert_called_once_with(session)
                    else:
                        restart_remote.assert_not_called()
                        readiness.assert_not_called()
                self.assertEqual(events, ["transfer"] if fails else ["transfer", "delete"])

    def test_frontend_is_optional_but_incomplete_builds_fail(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with (
                patch.object(rupdater, "REPO_ROOT", root),
                patch.object(rupdater, "run_checked") as run_checked,
            ):
                rupdater.build_frontend()
                self.assertEqual(rupdater.frontend_runtime_files(), [])
                run_checked.assert_not_called()
                (root / "frontend").mkdir()
                (root / "frontend/package.json").write_text("{}")
                with self.assertRaisesRegex(RuntimeError, "did not produce"):
                    rupdater.frontend_runtime_files()
                self.assertEqual(rupdater.frontend_runtime_files(allow_missing=True), [])

    def test_build_uses_locked_dependencies_and_stops_on_failure(self) -> None:
        with (
            patch.object(rupdater, "frontend_exists", return_value=True),
            patch.object(rupdater, "require_program") as require_program,
            patch.object(rupdater, "run_checked") as run_checked,
        ):
            rupdater.build_frontend()
            self.assertEqual(require_program.call_args_list, [call("pnpm"), call("node"), call("uv")])
            self.assertEqual(run_checked.call_args_list, [
                call(["pnpm", "--dir", "frontend", "install", "--frozen-lockfile"], password=None),
                call(["pnpm", "--dir", "frontend", "build"], password=None),
            ])
            run_checked.reset_mock()
            run_checked.side_effect = CalledProcessError(1, ["pnpm", "install"])
            with self.assertRaises(CalledProcessError):
                rupdater.build_frontend()
            self.assertEqual(run_checked.call_count, 1)

    def test_missing_frontend_tools_fail_before_installing_dependencies(self) -> None:
        for missing in ("pnpm", "node", "uv"):
            with self.subTest(missing=missing):
                with (
                    patch.object(rupdater, "frontend_exists", return_value=True),
                    patch.object(rupdater.shutil, "which", side_effect=lambda name: None if name == missing else f"/usr/bin/{name}"),
                    patch.object(rupdater, "run_checked") as run_checked,
                ):
                    with self.assertRaisesRegex(RuntimeError, f"Required program not found on PATH: {missing}"):
                        rupdater.build_frontend()
                run_checked.assert_not_called()

    def test_build_failure_cannot_commit_or_contact_a_remote(self) -> None:
        with (
            patch.object(rupdater, "parse_args", return_value=_arguments(release=True)),
            patch.object(rupdater, "require_program"),
            patch.object(rupdater, "configured_targets", return_value=[]),
            patch.object(rupdater, "build_frontend", side_effect=CalledProcessError(1, ["pnpm", "build"])),
            patch.object(rupdater, "commit_release_changes") as commit,
            patch.object(rupdater, "open_remote_session") as open_remote,
        ):
            with self.assertRaises(CalledProcessError):
                rupdater.main()
        commit.assert_not_called()
        open_remote.assert_not_called()

    def test_release_build_finishes_before_the_commit(self) -> None:
        events: list[str] = []
        with TemporaryDirectory() as directory:
            root = Path(directory)

            def build() -> None:
                _frontend_fixture(root)
                events.append("built")

            def stop_at_commit(*, message: str) -> bool:
                self.assertEqual(message, "Release frontend")
                self.assertTrue((root / "frontend/dist/assets/app-new.js").is_file())
                events.append("commit")
                raise RuntimeError("Stopped before committing in test")

            with (
                patch.object(rupdater, "REPO_ROOT", root),
                patch.object(rupdater, "parse_args", return_value=_arguments(release=True)),
                patch.object(rupdater, "require_program"),
                patch.object(rupdater, "configured_targets", return_value=[]),
                patch.object(rupdater, "build_frontend", side_effect=build),
                patch.object(rupdater, "working_tree_status", return_value=" M main.py\n"),
                patch.object(rupdater, "prompt_release_message", return_value="Release frontend"),
                patch.object(rupdater, "commit_release_changes", side_effect=stop_at_commit),
                patch.object(rupdater, "open_remote_session") as open_remote,
            ):
                with self.assertRaisesRegex(RuntimeError, "Stopped before committing"):
                    rupdater.main()
                open_remote.assert_not_called()
        self.assertEqual(events, ["built", "commit"])

    def test_release_manifest_matches_archive_and_drives_stale_file_cleanup(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            assets = _frontend_fixture(root)
            stale = (Path("checks/old_check.py"), Path("work/draft.html"))
            local = (*stale, Path("checks/fixtures/sample.json"))
            revision = _commit_fixture(root, {
                Path(".gitignore"): b"frontend/dist/\n",
                **{path: b"development only" for path in local},
            })
            target = rupdater.RemoteTarget("portal", "example.invalid", "test", None, PurePosixPath("/srv/yukibot"))
            session = rupdater.RemoteSession(target, root / "portal.ssh")
            previous = DeploymentMetadata(
                revision="abcdef123456", deployed_at=datetime.now(timezone.utc), target_name=target.name,
                source_paths=(PurePosixPath("main.py"), *(PurePosixPath(path) for path in stale)),
            )
            with (
                patch.object(rupdater, "REPO_ROOT", root),
                patch.object(rupdater, "parse_args", return_value=_arguments(release=True)),
                patch.object(rupdater, "require_program"),
                patch.object(rupdater, "configured_targets", return_value=[target]),
                patch.object(rupdater, "build_frontend"),
                patch.object(rupdater, "working_tree_status", return_value=""),
                patch.object(rupdater, "commit_release_changes") as commit,
                patch.object(rupdater, "open_remote_session", return_value=session),
                patch.object(rupdater, "read_deployment_metadata", side_effect=[previous, None]),
                patch.object(rupdater, "sync_files") as sync,
                patch.object(rupdater, "delete_remote_files") as delete,
                patch.object(rupdater, "run_remote_project_command"),
                patch.object(rupdater, "write_deployment_metadata") as write_metadata,
                patch.object(rupdater, "restart_remote"),
                patch.object(rupdater, "wait_for_remote_authority"),
                patch.object(rupdater, "close_remote_session"),
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(rupdater.main(), 0)
                self.assertTrue(all(path not in rupdater.tracked_project_files() for path in assets))
            commit.assert_not_called()
            sync.assert_called_once()
            delete.assert_called_once_with(session, list(stale))
            with tarfile.open(fileobj=io.BytesIO(sync.call_args.args[1])) as archive:
                archived = {PurePosixPath(item.name) for item in archive if item.isfile()}
            self.assertTrue({PurePosixPath(path) for path in assets}.issubset(archived))
            self.assertTrue(archived.isdisjoint(PurePosixPath(path) for path in local))
            metadata = write_metadata.call_args.args[1]
            self.assertEqual(metadata.revision, revision)
            self.assertEqual(set(metadata.source_paths), archived)

    def test_previews_include_assets_for_regular_and_all_tracked_updates_without_building(self) -> None:
        target = rupdater.RemoteTarget(
            name="portal", host="example.invalid", user="test",
            password=None, remote_root=PurePosixPath("/srv/yukibot"),
        )
        for dry in (False, True):
            for all_tracked in (False, True):
                with self.subTest(dry=dry, all_tracked=all_tracked), TemporaryDirectory() as directory:
                    root = Path(directory)
                    expected = _frontend_fixture(root)
                    _training_video(root)
                    stdout = io.StringIO()
                    with (
                        patch.object(rupdater, "REPO_ROOT", root),
                        patch.object(rupdater, "parse_args", return_value=_arguments(check=not dry, dry=dry, all_tracked=all_tracked)),
                        patch.object(rupdater, "require_program"),
                        patch.object(rupdater, "configured_targets", return_value=[target]),
                        patch.object(rupdater, "select_sync_plan", return_value=rupdater.SyncPlan(write_files=(Path("main.py"),), delete_files=())),
                        patch.object(rupdater, "build_frontend") as build,
                        patch.object(rupdater, "open_remote_session") as open_remote,
                        redirect_stdout(stdout),
                    ):
                        self.assertEqual(rupdater.main(), 0)
                    build.assert_not_called()
                    open_remote.assert_not_called()
                    self.prepare.assert_not_called()
                    report = (root / "update_remotes_dry.txt").read_text() if dry else stdout.getvalue()
                    label = "Write if changed (portal only):" if dry else "write if changed:"
                    shared, marker, conditional = report.partition(label)
                    self.assertTrue(marker)
                    self.assertNotIn(str(TRAINING_VIDEO_RELATIVE_PATH), shared)
                    self.assertIn(str(TRAINING_VIDEO_RELATIVE_PATH), conditional)
                    for path in expected:
                        self.assertIn(path.as_posix(), shared)
                    self.assertNotIn("node_modules", report)
                    self.assertIn("Preview uses existing frontend assets", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
