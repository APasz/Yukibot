from __future__ import annotations

import asyncio
import unittest
from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import Literal
from unittest.mock import AsyncMock, Mock, patch

import apps._steam as steam_metadata
import config
from apps._config import App_Config, AppVersion, SteamUpdateBranch, SteamUpdateConfig, SteamUpdatePreset
from apps._release_cache import ReleaseCache
from apps._steam import (
    STEAM_BRANCH_CACHE_TTL_SECONDS,
    load_steam_update_branches,
    parse_steam_app_info_branches,
    steam_update_preset_for_scope,
)
from apps._update_models import (
    AppUpdateBranchState,
    AppUpdateInfo,
    AppUpdateOperationKind,
    AppUpdateProviderKind,
    AppUpdateState,
    AppUpdateTarget,
    UpdateBranchConflict,
)
from apps._updater import (
    SteamAppManifestState,
    SteamCmdOutputHandler,
    SteamCmd_Update_Manager,
    UpdateGuard,
    Update_Manager,
    _command_error_text,
    _consume_steamcmd_stream,
    format_steamcmd_output,
    run_steamcmd_command,
    read_steam_app_manifest,
)
from apps.sevendays.platform_config import SevenDaysSteamUpdater
from apps._settings import SettingsConflictError
from checks.storage_helpers import concurrent_edit
from checks.update_helpers import discover_steam, reviewed_target, start_update


class _FakeApp:
    def __init__(self, temp_path: Path) -> None:
        self.friendly = "7 Days Alpha"
        self.scope = "sevendays"
        self.directory = temp_path
        self.update_guard = UpdateGuard(temp_path)
        self.dir_log = temp_path / "logs"
        self.dir_log.mkdir(parents=True, exist_ok=True)
        self.mods = None
        self.cfg = App_Config(
            name="sevendays_alpha",
            instance_key="alpha",
            friendly_name=self.friendly,
            directory=temp_path,
            apps_dir=temp_path,
            scope="sevendays",
            steam_update=SteamUpdateConfig.model_validate(
                {
                    "app_id": 294420,
                    "branches": [
                        {"branch_id": "public", "label": "Stable"},
                        {"branch_id": "latest_experimental", "label": "Experimental"},
                    ],
                    "selected_branch": "public",
                }
            ),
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


def _manifest(app: Update_Manager, branch: str = "public", build: int = 100) -> None:
    pointer = app.app.directory / "steamapps/appmanifest_294420.acf"
    pointer.parent.mkdir(exist_ok=True)
    pointer.write_text(
        f'"AppState" {{ "appid" "294420" "buildid" "{build}" "MountedConfig" {{ "betakey" "{branch}" }} }}',
        encoding="utf-8",
    )


async def _public_target(updater: SteamCmd_Update_Manager) -> AppUpdateTarget:
    _manifest(updater)
    await discover_steam(updater)
    return reviewed_target(updater)


class UpdaterTests(unittest.TestCase):
    def test_save_reservation_excludes_steam_updates_and_verification(self) -> None:
        with TemporaryDirectory() as temporary:
            app = _FakeApp(Path(temporary))
            with patch("apps._updater.config.load_bot_configuration", return_value=config.BotConfiguration()):
                updater = SteamCmd_Update_Manager(app)
            target = asyncio.run(_public_target(updater))
            with updater.reserve_save_storage():
                for kind in AppUpdateOperationKind:
                    with self.assertRaisesRegex(RuntimeError, "save change"):
                        updater._begin_selected_operation(updater.review(kind, target))
            updater._begin_selected_operation(updater.review(AppUpdateOperationKind.VERIFY, target))
            with self.assertRaisesRegex(RuntimeError, "update"):
                with updater.reserve_save_storage():
                    self.fail("An active verification must exclude save mutations.")

    def test_steam_manifest_prefers_mounted_branch_and_accepts_real_key_casing(self) -> None:
        with TemporaryDirectory() as temporary:
            pointer = Path(temporary) / "manifest.acf"
            for mounted, expected in (('"BetaKey" "v2.6"', "v2.6"), ("", "public")):
                with self.subTest(mounted=mounted):
                    pointer.write_text(
                        f'"APPSTATE" {{ "AppID" "294420" "BuildID" "123" "MountedConfig" {{ {mounted} }} '
                        '"UserConfig" { "betakey" "v3.5.0" } }', encoding="utf-8",
                    )
                    state = read_steam_app_manifest(pointer, app_id=294420)
                    self.assertEqual(state.branch_id, expected)
                    self.assertEqual(state.build_id, 123)
            pointer.write_text('"AppState" { "UserConfig" { "BetaKey" "preview" } }', encoding="utf-8")
            self.assertIsNone(read_steam_app_manifest(pointer, app_id=294420, mounted_only=True).branch_id)
            for invalid in (
                '"AppState" { "appid" "123" }',
                '"AppState" { "MountedConfig" { "betakey" "v2.6" "betakey" "public" } }',
                '"AppState" { "MountedConfig" { "BetaKey" "v2.6" "betakey" "public" } }',
            ):
                pointer.write_text(invalid, encoding="utf-8")
                with self.assertRaises(ValueError):
                    read_steam_app_manifest(pointer, app_id=294420)

    def test_sevendays_keeps_concurrent_platform_edits_during_steam_update(self) -> None:
        with TemporaryDirectory() as temporary:
            app = _FakeApp(Path(temporary))
            pointer = app.directory / "platform.cfg"
            pointer.write_bytes(b"platform=Steam\ncrossplatform=NONE\n")

            async def replace_config(**_kwargs: object) -> bool:
                pointer.write_bytes(b"platform=Steam\ncrossplatform=EOS\n")
                return True

            with patch("apps._updater.config.load_bot_configuration", return_value=config.BotConfiguration()):
                updater = SevenDaysSteamUpdater(app, maintenance_lock=asyncio.Lock())
            _manifest(updater)
            with (
                patch.object(SteamCmd_Update_Manager, "_run_steamcmd", new=AsyncMock(side_effect=replace_config)),
                concurrent_edit(pointer, b"# external\nplatform=Steam\ncrossplatform=NONE\n"),
                self.assertRaises(SettingsConflictError),
            ):
                asyncio.run(updater._install_branch(branch=SteamUpdateBranch(branch_id="public"), validate=True))

    def test_failed_or_cancelled_sevendays_updates_restore_the_original_config(self) -> None:
        async def exercise(outcome: Literal["false", "error", "cancel", "fallback"]) -> None:
            with TemporaryDirectory() as temporary:
                app = _FakeApp(Path(temporary))
                pointer = app.directory / "platform.cfg"
                original = b"# custom settings\r\nplatform=Steam\r\ncrossplatform=NONE\r\n"
                pointer.write_bytes(original)
                changed = asyncio.Event()

                async def replace_config(_updater: SteamCmd_Update_Manager, **_kwargs: object) -> bool:
                    pointer.write_bytes(b"incomplete replacement")
                    changed.set()
                    if outcome == "cancel":
                        await asyncio.Event().wait()
                    if outcome == "error":
                        raise RuntimeError("Steam failed")
                    if outcome == "fallback":
                        _manifest(_updater, "latest_experimental")
                        return True
                    return False

                with patch("apps._updater.config.load_bot_configuration", return_value=config.BotConfiguration()):
                    updater = SevenDaysSteamUpdater(app, maintenance_lock=asyncio.Lock())
                with patch.object(SteamCmd_Update_Manager, "_run_steamcmd", new=replace_config):
                    task = start_update(updater, AppUpdateOperationKind.VERIFY, await _public_target(updater))
                    async with asyncio.timeout(2):
                        await changed.wait()
                        if outcome == "cancel":
                            task.cancel()
                            with self.assertRaises(asyncio.CancelledError):
                                await task
                        elif outcome == "error":
                            with self.assertRaisesRegex(RuntimeError, "Steam failed"):
                                await task
                        elif outcome == "fallback":
                            with self.assertRaisesRegex(RuntimeError, "did not confirm"):
                                await task
                        else:
                            with self.assertRaisesRegex(RuntimeError, "did not complete"):
                                await task
                self.assertEqual(pointer.read_bytes(), original)
                self.assertEqual(updater.status().state, AppUpdateState.FAILED)
                self.assertIsNone(updater._started_info)
                if outcome == "cancel":
                    self.assertEqual(updater.status().detail, "Operation cancelled.")
        for outcome in ("false", "error", "cancel", "fallback"):
            with self.subTest(outcome=outcome):
                asyncio.run(exercise(outcome))

    def test_cancellation_waits_for_platform_write_before_restoring_identity(self) -> None:
        async def exercise() -> None:
            with TemporaryDirectory() as temporary:
                app = _FakeApp(Path(temporary))
                pointer = app.directory / "platform.cfg"
                original = b"platform=Steam\ncrossplatform=NONE\n"
                pointer.write_bytes(original)
                started, release, stopped = Event(), Event(), Event()

                def blocked_write(*_args: object, **_kwargs: object) -> None:
                    started.set()
                    try:
                        if not release.wait(3):
                            raise TimeoutError("Worker was not released")
                        pointer.write_bytes(b"platform=Steam\ncrossplatform=EOS\n")
                    finally:
                        stopped.set()

                with patch("apps._updater.config.load_bot_configuration", return_value=config.BotConfiguration()):
                    updater = SevenDaysSteamUpdater(app, maintenance_lock=asyncio.Lock())
                _manifest(updater)
                with (
                    patch.object(SteamCmd_Update_Manager, "_run_steamcmd", new=AsyncMock(return_value=True)),
                    patch("apps.sevendays.platform_config.configure_platform_file", new=blocked_write),
                ):
                    task = asyncio.create_task(updater._install_branch(branch=SteamUpdateBranch(branch_id="public"), validate=True))
                    try:
                        async with asyncio.timeout(2):
                            while not started.is_set():
                                await asyncio.sleep(0.005)
                        task.cancel()
                        await asyncio.sleep(0.02)
                        self.assertFalse(task.done())
                    finally:
                        release.set()
                        with self.assertRaises(asyncio.CancelledError):
                            await task
                self.assertTrue(stopped.is_set())
                self.assertEqual(pointer.read_bytes(), original)
        asyncio.run(exercise())

    def test_sevendays_updates_and_verification_reapply_platform_policy(self) -> None:
        async def exercise(*, branch_id: str, previous: str | None, expected: str, verify: bool) -> None:
            with TemporaryDirectory() as temporary:
                directory = Path(temporary)
                app = _FakeApp(directory)
                pointer = directory / "platform.cfg"
                if previous is not None:
                    pointer.write_text(f"platform=Steam\ncrossplatform={previous}\n", encoding="utf-8")

                async def replace_config(_updater: SteamCmd_Update_Manager, *, branch: SteamUpdateBranch, validate: bool) -> bool:
                    self.assertEqual(branch.branch_id, branch_id)
                    self.assertEqual(validate, verify)
                    pointer.write_text(
                        "platform=Steam\ncrossplatform=EOS\nbackendplatform=Kraken\n", encoding="utf-8",
                    )
                    return True

                with patch("apps._updater.config.load_bot_configuration", return_value=config.BotConfiguration()):
                    updater = SevenDaysSteamUpdater(app, maintenance_lock=asyncio.Lock())
                _manifest(updater, branch_id)
                with patch.object(SteamCmd_Update_Manager, "_run_steamcmd", new=replace_config):
                    completed = await updater._install_branch(branch=SteamUpdateBranch(branch_id=branch_id), validate=verify)
                self.assertEqual(completed.branch_id, branch_id)
                self.assertIn(f"crossplatform={expected}\n", pointer.read_text(encoding="utf-8"))
                self.assertIn("backendplatform=Kraken", pointer.read_text(encoding="utf-8"))

        for verify in (False, True):
            for branch_id, previous, expected in (
                ("v2.6", "EOS", "NONE"), ("alpha21.2", "EOS", "NONE"),
                ("v3.0", "NONE", "NONE"), ("public", "NONE", "NONE"),
                ("public", "EOS", "EOS"), ("v2.6", None, "NONE"),
            ):
                with self.subTest(branch=branch_id, previous=previous, verify=verify):
                    asyncio.run(exercise(branch_id=branch_id, previous=previous, expected=expected, verify=verify))

    def test_sevendays_changed_build_invalidates_stale_log_version(self) -> None:
        async def exercise(*, changed: bool) -> None:
            with TemporaryDirectory() as temporary:
                app = _FakeApp(Path(temporary))
                old_version = AppVersion(main="2.6", steam_build=123, steam_branch="public")
                app.cfg.version = old_version
                manifest = app.directory / "steamapps/appmanifest_294420.acf"
                manifest.parent.mkdir()
                manifest.write_text('"AppState" { "buildid" "123" "MountedConfig" {} }', encoding="utf-8")
                (app.directory / "platform.cfg").write_text("platform=Steam\ncrossplatform=NONE\n", encoding="utf-8")

                async def install(*_args: object, **_kwargs: object) -> bool:
                    if changed:
                        manifest.write_text('"AppState" { "buildid" "456" "MountedConfig" {} }', encoding="utf-8")
                    return True

                with patch("apps._updater.config.load_bot_configuration", return_value=config.BotConfiguration()):
                    updater = SevenDaysSteamUpdater(app, maintenance_lock=asyncio.Lock())
                with (
                    patch.object(SteamCmd_Update_Manager, "_run_steamcmd", new=install),
                    patch.object(app, "detect_installed_version", return_value=old_version),
                ):
                    await discover_steam(updater)
                    await start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater))
                expected = AppVersion(steam_build=456, steam_branch="public") if changed else old_version
                self.assertEqual(app.applied_versions[-1], expected)

        for changed in (False, True):
            with self.subTest(changed=changed):
                asyncio.run(exercise(changed=changed))

    def test_sevendays_does_not_rewrite_platform_config_on_launch_failure(self) -> None:
        async def exercise(app: _FakeApp) -> None:
            updater = SevenDaysSteamUpdater(app, maintenance_lock=asyncio.Lock())
            (app.directory / "platform.cfg").write_bytes(b"platform=Steam\ncrossplatform=NONE\n")
            target = await _public_target(updater)
            with (
                patch("apps._steam.asyncio.create_subprocess_exec", side_effect=FileNotFoundError),
                patch("apps.sevendays.platform_config._write_platform_config") as write,
                self.assertRaises(steam_metadata.SteamCmdLaunchError),
            ):
                await start_update(updater, AppUpdateOperationKind.UPDATE, target)
            write.assert_not_called()
            self.assertFalse(UpdateGuard(app.directory).required)

        with TemporaryDirectory() as directory:
            asyncio.run(exercise(_FakeApp(Path(directory))))

    def test_unknown_sevendays_branch_fails_before_steam_changes_files(self) -> None:
        async def exercise() -> None:
            with TemporaryDirectory() as temporary:
                app = _FakeApp(Path(temporary))
                with patch("apps._updater.config.load_bot_configuration", return_value=config.BotConfiguration()):
                    updater = SevenDaysSteamUpdater(app, maintenance_lock=asyncio.Lock())
                with patch.object(SteamCmd_Update_Manager, "_run_steamcmd", new=AsyncMock()) as install:
                    with self.assertRaisesRegex(ValueError, "Cannot determine"):
                        await updater._install_branch(branch=SteamUpdateBranch(branch_id="custom"), validate=False)
                    install.assert_not_awaited()
        asyncio.run(exercise())

    def test_sevendays_update_rejects_profile_maintenance_before_changing_files(self) -> None:
        async def exercise() -> None:
            with TemporaryDirectory() as temporary:
                app = _FakeApp(Path(temporary))
                maintenance = asyncio.Lock()
                with patch("apps._updater.config.load_bot_configuration", return_value=config.BotConfiguration()):
                    updater = SevenDaysSteamUpdater(app, maintenance_lock=maintenance)
                async with maintenance:
                    with patch.object(SteamCmd_Update_Manager, "_run_steamcmd", new=AsyncMock()) as install:
                        with self.assertRaisesRegex(RuntimeError, "maintenance"):
                            await start_update(updater, AppUpdateOperationKind.VERIFY, await _public_target(updater))
                        install.assert_not_awaited()
                    self.assertTrue(maintenance.locked())
                self.assertEqual(updater.status().state, AppUpdateState.FAILED)
                self.assertIsNone(updater._started_info)
        asyncio.run(exercise())

    def test_steamcmd_output_formats_the_reported_download(self) -> None:
        output = format_steamcmd_output(
            "\x1b[0m Update state (0x61) downloading, progress: 16.83 (2847540397 / 16916605506)\r\n"
        )

        self.assertEqual(output.text, "Downloading game files — 16.8% (2.65 GiB of 15.75 GiB)")
        self.assertEqual(output.phase, "Downloading game files")
        self.assertEqual(output.progress_percent, 16.83)

    def test_steamcmd_output_formats_phases_and_byte_units(self) -> None:
        cases = (
            ("reconfiguring, progress: 0.00 (0 / 0)", "Preparing download — 0.0%", 0.0),
            ("preallocating", "Preparing download", None),
            ("downloading, progress: 50.00 (512 / 1024)", "Downloading game files — 50.0% (512 B of 1.0 KiB)", 50.0),
            ("downloading, progress: 25.00 (1048576 / 4194304)", "Downloading game files — 25.0% (1.0 MiB of 4.0 MiB)", 25.0),
            ("verifying update, progress: 100.00", "Checking installed files — 100.0%", 100.0),
            ("staging, progress: 30.00", "Applying update — 30.0%", 30.0),
            ("waiting for network, progress: 0.00", "Waiting for network — 0.0%", 0.0),
        )
        for state, expected_text, expected_percent in cases:
            with self.subTest(state=state):
                output = format_steamcmd_output(f"Update state (0x61) {state}")
                self.assertEqual(output.text, expected_text)
                self.assertEqual(output.progress_percent, expected_percent)

    def test_steamcmd_output_preserves_errors_and_unrecognized_progress(self) -> None:
        cases = (
            ("\x1b[31mERROR! Disk write failed\x1b[0m\x07", "ERROR! Disk write failed"),
            ("\x1b]0;SteamCMD\x07Warning: retrying", "Warning: retrying"),
            ("\x1b]0;SteamCMD\x1b\\Success! App installed", "Success! App installed"),
            ("\x9b31mERROR! Login failed\x9b0m", "ERROR! Login failed"),
            ("ERROR! Update state (0x61) failed", "ERROR! Update state (0x61) failed"),
            ("Update state (0x61) downloading, progress: 50.00 ERROR! Disk full", "downloading, progress: 50.00 ERROR! Disk full"),
            ("Update state (0x61) downloading, progress: 150.00", "downloading, progress: 150.00"),
            ("Update state (0x61) waiting for connection", "waiting for connection"),
            ("\x1b[0m\x00\x07", ""),
        )
        for line, expected_text in cases:
            with self.subTest(line=line):
                output = format_steamcmd_output(line)
                self.assertEqual(output.text, expected_text)
                self.assertIsNone(output.progress_percent)

    def test_steamcmd_stream_delivers_carriage_return_progress_before_eof(self) -> None:
        async def run() -> None:
            stream = asyncio.StreamReader()
            sink: deque[str] = deque(maxlen=4)
            received: list[tuple[str, str]] = []
            first_line = asyncio.Event()

            def on_output(source: str, line: str) -> None:
                received.append((source, line))
                first_line.set()

            task = asyncio.create_task(
                _consume_steamcmd_stream(stream, source="stdout", sink=sink, on_output=on_output)
            )
            try:
                stream.feed_data(b"\x1b[0mUpdate state (0x61) downloading, progress: 16.83\r")
                await asyncio.wait_for(first_line.wait(), timeout=1)
                self.assertEqual(received, [("stdout", "Update state (0x61) downloading, progress: 16.83")])
                stream.feed_data(b"\nchecking\rapplying\nSuccess! App fully installed.")
                stream.feed_eof()
                await asyncio.wait_for(task, timeout=1)
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            self.assertEqual(list(sink), [line for _, line in received])
            self.assertEqual([line for _, line in received][1:], ["checking", "applying", "Success! App fully installed."])

        asyncio.run(run())

    def test_update_status_and_logs_share_friendly_progress_for_update_and_verify(self) -> None:
        for kind in AppUpdateOperationKind:
            with self.subTest(kind=kind), TemporaryDirectory() as temp_dir:
                app = _FakeApp(Path(temp_dir))
                with patch("apps._updater.config.load_bot_configuration", return_value=config.BotConfiguration()):
                    updater = SteamCmd_Update_Manager(app)
                updater._begin_selected_operation(updater.review(kind, asyncio.run(_public_target(updater))))
                updater._record_output_line(
                    source="stdout",
                    line="\x1b[0mUpdate state (0x61) downloading, progress: 16.83 (2847540397 / 16916605506)",
                    secrets=(),
                )
                status = updater.status()
                self.assertEqual(status.summary, "Downloading game files — 16.8% (2.65 GiB of 15.75 GiB)")
                self.assertEqual(status.detail, status.summary)
                self.assertEqual(status.log_lines, (f"stdout: {status.summary}",))
                self.assertEqual(status.progress_percent, 16.83)
                self.assertEqual(status.operation_kind, kind)
                updater._record_output_line(
                    source="stderr", line="\x1b[31mERROR! Disk write failed\x1b[0m", secrets=(),
                )
                self.assertEqual(updater.status().detail, "ERROR! Disk write failed")
                self.assertEqual(updater.status().log_lines[-1], "stderr: ERROR! Disk write failed")
                self.assertFalse(updater.status(include_logs=False).log_lines)
                updater._finish_operation()
                self.assertFalse(updater.status(include_logs=False).log_lines)
                self.assertEqual(updater.catalogue().attempt, updater.status())

    def test_steamcmd_runner_keeps_early_success_when_output_tail_rolls_over(self) -> None:
        class FakeProcess:
            def __init__(self) -> None:
                self.stdout = asyncio.StreamReader()
                self.stderr = asyncio.StreamReader()
                self.returncode = 0
                self.stdout.feed_data(b"Success! App 123 fully installed.\n")
                self.stdout.feed_data(b"\n".join(f"later output {index}".encode() for index in range(8)))
                self.stdout.feed_eof()
                self.stderr.feed_eof()

            async def wait(self) -> int:
                return self.returncode

        async def run() -> None:
            with patch(
                "apps._steam.asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=FakeProcess()),
            ):
                completed = await run_steamcmd_command(command=["steamcmd"], cwd=Path("."))
            self.assertTrue(completed)

        asyncio.run(run())

    def test_steamcmd_cancellation_waits_for_creation_and_reaps_the_worker(self) -> None:
        async def run() -> None:
            started, ready = asyncio.Event(), asyncio.Event()
            wait = AsyncMock(return_value=1)
            process = Mock(stdout=None, stderr=None, wait=wait)

            async def spawn(*_args: object, **_kwargs: object) -> Mock:
                started.set()
                await ready.wait()
                return process

            with (
                patch("apps._steam.asyncio.create_subprocess_exec", new=spawn),
                patch("apps._steam._signal_steamcmd") as signal,
            ):
                task = asyncio.create_task(run_steamcmd_command(command=["steamcmd"], cwd=Path(".")))
                await asyncio.wait_for(started.wait(), timeout=2)
                task.cancel()
                await asyncio.sleep(0)
                ready.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            signal.assert_called_once_with(process, kill=False)
            wait.assert_awaited_once()

        asyncio.run(run())

    def test_steamcmd_runner_terminates_when_its_output_sink_fails(self) -> None:
        class FakeProcess:
            def __init__(self) -> None:
                self.stdout = asyncio.StreamReader()
                self.stderr = asyncio.StreamReader()
                self.returncode: int | None = None
                self.wait_calls = 0
                self.stdout.feed_data(b"progress\n")
                self.stdout.feed_eof()
                self.stderr.feed_eof()

            async def wait(self) -> int:
                self.wait_calls += 1
                return 1

        async def run() -> None:
            process = FakeProcess()

            def reject_output(*_: str) -> None:
                raise RuntimeError("status sink failed")

            with (
                patch("apps._steam.asyncio.create_subprocess_exec", new=AsyncMock(return_value=process)),
                patch("apps._steam._signal_steamcmd") as signal,
            ):
                with self.assertRaisesRegex(RuntimeError, "status sink failed"):
                    await run_steamcmd_command(command=["steamcmd"], cwd=Path("."), on_output=reject_output)

            signal.assert_called_once_with(process, kill=False)
            self.assertEqual(process.wait_calls, 1)

        asyncio.run(run())

    def test_steamcmd_failure_redacts_both_passwords_in_command_and_output(self) -> None:
        async def run() -> None:
            stdout, stderr = asyncio.StreamReader(), asyncio.StreamReader()
            stdout.feed_data(b"login-private-branch login-private\n")
            stdout.feed_eof()
            stderr.feed_eof()
            process = Mock(stdout=stdout, stderr=stderr, returncode=1, wait=AsyncMock(return_value=1))
            command = ["steamcmd", "+login", "user", "login-private", "-betapassword", "login-private-branch"]
            with (
                patch("apps._steam.asyncio.create_subprocess_exec", new=AsyncMock(return_value=process)),
                self.assertRaises(RuntimeError) as failed,
            ):
                await run_steamcmd_command(command=command, cwd=Path("."))
            self.assertEqual(str(failed.exception).count("******"), 4)
            self.assertNotIn("login-private", str(failed.exception))
            self.assertNotIn("-branch", str(failed.exception))

        asyncio.run(run())

    def test_steamcmd_runner_requires_an_explicit_success_confirmation(self) -> None:
        async def run(line: str, expected: bool) -> None:
            stdout, stderr = asyncio.StreamReader(), asyncio.StreamReader()
            stdout.feed_data(line.encode())
            stdout.feed_eof()
            stderr.feed_eof()
            process = Mock(stdout=stdout, stderr=stderr, returncode=0, wait=AsyncMock(return_value=0))
            with patch("apps._steam.asyncio.create_subprocess_exec", new=AsyncMock(return_value=process)):
                result = await run_steamcmd_command(command=["steamcmd"], cwd=Path("."))
            self.assertEqual(result, expected)

        for line, expected in (
            ("ERROR! App was not fully installed.", False),
            ("Warning: missing Success! App confirmation.", False),
            ("  \x1b[0mSuccess! App '123' already up to date.\r", True),
            ("Success! Verified installation of app '123'.", True),
        ):
            with self.subTest(line=line):
                asyncio.run(run(line, expected))

    def test_app_update_info_round_trips_version_branch(self) -> None:
        update_info = AppUpdateInfo(
            provider_kind=AppUpdateProviderKind.STEAMCMD,
            provider_label="SteamCMD",
            selected_branch_id="v3.1.0",
            branches=(AppUpdateBranchState(branch_id="v3.1.0", label="Version 3.1.0 Stable"),),
        )

        self.assertNotIn("minecraft", update_info.model_dump())
        self.assertNotIn("opt_in", update_info.branches[0].model_dump())
        restored = AppUpdateInfo.model_validate_json(update_info.model_dump_json())

        self.assertEqual(restored, update_info)

    def test_update_info_requires_matching_minecraft_settings(self) -> None:
        info = {
            "provider_kind": "minecraft", "provider_label": "Fabric", "selected_branch_id": "0.20.1", "branches": [],
        }
        settings = {"game_version": "1.21.1", "loader": "fabric", "max_heap_gib": 4, "default_heap": False}
        AppUpdateInfo.model_validate({**info, "minecraft": settings})
        for versions in ([17, 21, 25], [25, 21], [21, 21]):
            with self.assertRaisesRegex(ValueError, "Invalid Java versions"):
                AppUpdateInfo.model_validate({**info, "minecraft": {**settings, "java_versions": versions}})
        with self.assertRaisesRegex(ValueError, "Minecraft settings"):
            AppUpdateInfo.model_validate(info)
        with self.assertRaisesRegex(ValueError, "Minecraft settings"):
            AppUpdateInfo.model_validate({**info, "provider_kind": "steamcmd", "minecraft": settings})
        with self.assertRaisesRegex(ValueError, "max_heap_gib"):
            AppUpdateInfo.model_validate({**info, "minecraft": {**settings, "max_heap_gib": True}})

    def test_steam_update_rejects_java_selection(self) -> None:
        with TemporaryDirectory() as temp_dir:
            updater = SteamCmd_Update_Manager(_FakeApp(Path(temp_dir)))
            target = asyncio.run(_public_target(updater)).model_copy(update={"java_major": 21})
            with self.assertRaisesRegex(ValueError, "Java selection"):
                updater.review(AppUpdateOperationKind.UPDATE, target)

    def test_steam_update_config_rejects_unknown_selected_branch(self) -> None:
        with self.assertRaisesRegex(ValueError, "selected steam branch"):
            SteamUpdateConfig.model_validate(
                {
                    "app_id": 294420,
                    "branches": [{"branch_id": "public", "label": "Stable"}],
                    "selected_branch": "latest_experimental",
                }
            )

    def test_steam_update_config_registers_custom_selected_branch(self) -> None:
        update_config = SteamUpdateConfig.model_validate(
            {
                "app_id": 294420,
                "branches": [{"branch_id": "public", "label": "Stable"}],
                "selected_branch": "public",
            }
        )

        next_config = update_config.with_selected_branch(" alpha_21 ", add_if_missing=True)

        self.assertEqual(next_config.selected_branch, "alpha_21")
        self.assertEqual([branch.branch_id for branch in next_config.branches], ["public", "alpha_21"])
        self.assertEqual(next_config.selected_branch_config.display_label, "alpha_21")

    def test_steam_update_preset_defines_only_app_metadata(self) -> None:
        from apps.sevendays import STEAM_UPDATE_PRESET
        from apps.sevendays.platform_config import STEAM_APP_ID

        preset = steam_update_preset_for_scope("sevendays")
        self.assertIsNotNone(preset)
        assert preset is not None
        self.assertIs(preset, STEAM_UPDATE_PRESET)
        self.assertEqual(preset.app_id, STEAM_APP_ID)

        update_config = preset.build_config(selected_branch="v3.1.0")

        self.assertEqual(update_config.selected_branch, "v3.1.0")
        self.assertEqual([branch.branch_id for branch in update_config.branches], ["public", "v3.1.0"])
        self.assertEqual(update_config.selected_branch_config.display_label, "v3.1.0")

    def test_steam_update_preset_requires_one_canonical_branch(self) -> None:
        preset = SteamUpdatePreset(
            app_id=4020,
            default_selected_branch="x86-64",
            required_selected_branch="x86-64",
        )
        legacy_config = SteamUpdateConfig(
            app_id=4020,
            branches=(
                SteamUpdateBranch(branch_id="public", label="Public"),
                SteamUpdateBranch(branch_id="X86-64", label="64-bit binaries"),
            ),
            selected_branch="public",
        )

        constrained_config = preset.normalise_config(legacy_config)

        self.assertEqual(preset.validate_selected_branch("X86-64"), "x86-64")
        self.assertEqual(constrained_config.selected_branch, "x86-64")
        self.assertEqual([branch.branch_id for branch in constrained_config.branches], ["x86-64"])
        self.assertEqual(constrained_config.selected_branch_config.display_label, "64-bit binaries")
        with self.assertRaisesRegex(ValueError, "requires branch"):
            preset.build_config(selected_branch="public")

    def test_steam_update_preset_resolves_satisfactory_app_metadata(self) -> None:
        from apps.satisfactory import STEAM_APP_ID, STEAM_UPDATE_PRESET

        preset = steam_update_preset_for_scope("satisfactory")

        self.assertIsNotNone(preset)
        assert preset is not None
        self.assertIs(preset, STEAM_UPDATE_PRESET)
        self.assertEqual(preset.app_id, STEAM_APP_ID)

    def test_steam_update_preset_resolves_ets_app_metadata(self) -> None:
        from apps.ets import STEAM_APP_ID, STEAM_UPDATE_PRESET

        preset = steam_update_preset_for_scope("ets")

        self.assertIsNotNone(preset)
        assert preset is not None
        self.assertIs(preset, STEAM_UPDATE_PRESET)
        self.assertEqual(preset.app_id, STEAM_APP_ID)
        self.assertEqual(STEAM_APP_ID, 1948160)

    def test_steamcmd_update_manager_normalises_a_required_branch_before_reporting_info(self) -> None:
        with TemporaryDirectory() as temp_dir:
            app = _FakeApp(Path(temp_dir))
            app.friendly = "GMod Alpha"
            app.scope = "gmod"
            app.cfg.steam_update = SteamUpdateConfig(
                app_id=4020,
                branches=(
                    SteamUpdateBranch(branch_id="public", label="Public"),
                    SteamUpdateBranch(branch_id="X86-64", label="64-bit binaries"),
                ),
                selected_branch="public",
            )
            updater = SteamCmd_Update_Manager(app)
            asyncio.run(discover_steam(updater))
            update_info = updater.info()

        self.assertEqual(update_info.selected_branch_id, "x86-64")
        self.assertEqual(update_info.branches[0].label, "64-bit binaries")
        self.assertFalse(update_info.allows_custom_branch)
        self.assertEqual([branch.branch_id for branch in update_info.branches], ["x86-64"])

    def test_steamcmd_update_manager_lists_version_branches_for_existing_instance(self) -> None:
        with TemporaryDirectory() as temp_dir:
            app = _FakeApp(Path(temp_dir))
            updater = SteamCmd_Update_Manager(app)

            asyncio.run(discover_steam(
                updater, SteamUpdateBranch(branch_id="public"), SteamUpdateBranch(branch_id="v3.1.0", label="Version 3.1.0 Stable"),
                SteamUpdateBranch(branch_id="alpha21.2", label="Alpha 21.2 Stable"),
            ))
            update_info = updater.info()

        branches = {branch.branch_id: branch for branch in update_info.branches}
        self.assertEqual(branches["v3.1.0"].label, "Version 3.1.0 Stable")
        self.assertEqual(branches["alpha21.2"].label, "Alpha 21.2 Stable")
        self.assertNotIn("latest_experimental", branches)
        self.assertEqual(len(branches), 3)

    def test_start_rechecks_releases_and_shutdown_after_review(self) -> None:
        async def exercise(updater: SteamCmd_Update_Manager) -> None:
            target = await _public_target(updater)
            review = updater.review(AppUpdateOperationKind.UPDATE, target)
            await discover_steam(updater, SteamUpdateBranch(branch_id="beta", build_id=101))
            with self.assertRaisesRegex(UpdateBranchConflict, "releases changed"):
                updater.start_operation(review)
            self.assertFalse(updater.app.update_guard.required)
            self.assertIsNone(updater._active_task)
            await discover_steam(updater)
            review = updater.review(AppUpdateOperationKind.UPDATE, target)
            updater.cancel_pending()
            with self.assertRaisesRegex(RuntimeError, "shutting down"):
                updater.start_operation(review)
            self.assertEqual(updater.status().state, AppUpdateState.IDLE)

        with TemporaryDirectory() as directory:
            asyncio.run(exercise(SteamCmd_Update_Manager(_FakeApp(Path(directory)))))

    def test_removed_branch_and_unavailable_metadata_require_fresh_review(self) -> None:
        async def exercise(updater: SteamCmd_Update_Manager) -> None:
            _manifest(updater)
            await discover_steam(updater)
            original = reviewed_target(updater)
            await discover_steam(updater, SteamUpdateBranch(branch_id="beta", build_id=90))
            with self.assertRaises(UpdateBranchConflict):
                start_update(updater, AppUpdateOperationKind.UPDATE, original)
            for kind in AppUpdateOperationKind:
                with self.assertRaisesRegex(UpdateBranchConflict, "unavailable"):
                    start_update(updater, kind, reviewed_target(updater))
            target = reviewed_target(updater, "beta")
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                start_update(updater, AppUpdateOperationKind.VERIFY, target)
            with self.assertRaisesRegex(RuntimeError, "downgrade"):
                start_update(updater, AppUpdateOperationKind.UPDATE, target)
            with patch("apps._steam._fetch_steam_update_branches", side_effect=TimeoutError):
                await updater.refresh()
            with self.assertRaisesRegex(RuntimeError, "Could not check"):
                start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater, "beta", confirm=True))
            self.assertIsNone(updater._active_task)

        with TemporaryDirectory() as directory:
            asyncio.run(exercise(SteamCmd_Update_Manager(_FakeApp(Path(directory)))))

    def test_steam_verify_can_change_build_but_never_branch_or_saved_target(self) -> None:
        async def exercise(updater: SteamCmd_Update_Manager) -> None:
            _manifest(updater, "latest_experimental")
            await discover_steam(
                updater, SteamUpdateBranch(branch_id="public", build_id=130),
                SteamUpdateBranch(branch_id="latest_experimental", build_id=120),
            )
            with self.assertRaisesRegex(RuntimeError, "cannot change branches"):
                start_update(updater, AppUpdateOperationKind.VERIFY, reviewed_target(updater))

            async def install(*, branch: SteamUpdateBranch, validate: bool) -> bool:
                self.assertTrue(validate)
                _manifest(updater, branch.branch_id, build=120)
                return True

            with patch.object(updater, "_run_steamcmd", new=install):
                await start_update(updater, AppUpdateOperationKind.VERIFY, reviewed_target(updater, "latest_experimental"))
            self.assertEqual(updater.info().installed_build_id, 120)
            self.assertEqual(updater.info().selected_branch_id, "public")

        with TemporaryDirectory() as directory:
            asyncio.run(exercise(SteamCmd_Update_Manager(_FakeApp(Path(directory)))))

    def test_custom_steam_update_requires_exact_installation_before_committing_credentials(self) -> None:
        async def exercise(app: _FakeApp, password: str | None) -> None:
            updater = SteamCmd_Update_Manager(app)
            await _public_target(updater)
            target = AppUpdateTarget.model_validate({
                **reviewed_target(updater, "preview", confirm=True).transport_payload(),
                "custom_branch": True, "beta_password": password,
            })
            with self.assertRaisesRegex(ValueError, "last successful custom Update"):
                start_update(updater, AppUpdateOperationKind.VERIFY, target)
            with patch.object(updater, "_run_steamcmd", new=AsyncMock(return_value=True)):
                with self.assertRaisesRegex(RuntimeError, "did not confirm"):
                    await start_update(updater, AppUpdateOperationKind.UPDATE, target)
            self.assertEqual(updater.status().state, AppUpdateState.FAILED)
            self.assertEqual(updater.status().target_branch_id, "preview")
            self.assertTrue(updater.status().custom_branch)
            self.assertEqual(updater.info().selected_branch_id, "public")
            self.assertEqual(app.persisted, 0)
            assert app.cfg.steam_update is not None
            with self.assertRaises(ValueError):
                app.cfg.steam_update.branch("preview")

            async def install(*, branch: SteamUpdateBranch, validate: bool) -> bool:
                self.assertFalse(validate)
                self.assertEqual(branch.beta_password, password)
                self.assertEqual(updater.info().selected_branch_id, "public")
                _manifest(updater, branch.branch_id)
                return True

            self.assertTrue(app.update_guard.required)
            target = target.model_copy(update={"revision": updater.info().revision})
            with patch.object(updater, "_run_steamcmd", new=install):
                await start_update(updater, AppUpdateOperationKind.UPDATE, target)
            self.assertFalse(app.update_guard.required)
            self.assertEqual(updater.status().state, AppUpdateState.SUCCEEDED)
            self.assertEqual(app.persisted, 1)
            self.assertEqual(app.cfg.steam_update.selected_branch, "preview")
            self.assertEqual(app.cfg.steam_update.selected_branch_config.beta_password, password)
            self.assertNotIn("preview", [b.branch_id for b in updater.info().branches])
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                start_update(updater, AppUpdateOperationKind.VERIFY, reviewed_target(updater, "public", confirm=True))
            if password:
                self.assertNotIn(password, updater.catalogue().model_dump_json())
                self.assertNotIn(password, repr(target))
                self.assertNotIn(password, target.model_dump_json())

        for password in (None, "sensitive"):
            with self.subTest(protected=bool(password)), TemporaryDirectory() as directory:
                asyncio.run(exercise(_FakeApp(Path(directory)), password))

    def test_hidden_verify_requires_the_last_custom_install_even_after_restart(self) -> None:
        async def exercise(root: Path) -> None:
            app = _FakeApp(root)
            updater = SteamCmd_Update_Manager(app)
            await _public_target(updater)
            custom = reviewed_target(updater, "preview", confirm=True).model_copy(update={"custom_branch": True})

            async def install(*, branch: SteamUpdateBranch, validate: bool) -> bool:
                self.assertEqual(branch.branch_id, "preview")
                _manifest(updater, "preview", 111 if validate else 110)
                return True

            with patch.object(updater, "_run_steamcmd", new=install):
                await start_update(updater, AppUpdateOperationKind.UPDATE, custom)
            assert app.cfg.steam_update is not None
            restored = _FakeApp(root)
            restored.cfg.steam_update = SteamUpdateConfig.model_validate_json(app.cfg.steam_update.model_dump_json())
            updater = SteamCmd_Update_Manager(restored)
            await discover_steam(updater, SteamUpdateBranch(branch_id="public"))
            self.assertTrue(updater.info().custom_verify_available)
            target = reviewed_target(updater, confirm=True).model_copy(update={"custom_branch": True})
            with self.assertRaisesRegex(ValueError, "last successful custom Update"):
                start_update(updater, AppUpdateOperationKind.VERIFY, target.model_copy(update={"update_branch_id": "other"}))
            with patch.object(updater, "_run_steamcmd", new=install):
                await start_update(updater, AppUpdateOperationKind.VERIFY, target)
            self.assertEqual(updater.info().installed_build_id, 111)
            self.assertFalse(updater.info().custom_verify_available)
            with self.assertRaisesRegex(ValueError, "last successful custom Update"):
                start_update(updater, AppUpdateOperationKind.VERIFY, target.model_copy(update={"revision": updater.info().revision}))
            _manifest(updater, "other", 110)
            self.assertFalse(updater.info().custom_verify_available)
            _manifest(updater, "preview", 110)
            await discover_steam(updater, SteamUpdateBranch(branch_id="preview"))
            self.assertFalse(updater.info().custom_verify_available)
            with patch.object(updater, "_run_steamcmd", new=install):
                await start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater))
            await discover_steam(updater, SteamUpdateBranch(branch_id="public"))
            self.assertFalse(updater.info().custom_verify_available)

        with TemporaryDirectory() as directory:
            asyncio.run(exercise(Path(directory)))

    def test_only_successful_update_clears_a_previous_failure(self) -> None:
        async def exercise(root: Path) -> None:
            app = _FakeApp(root)
            updater = SteamCmd_Update_Manager(app)
            target = await _public_target(updater)
            with (
                patch("apps._steam.asyncio.create_subprocess_exec", side_effect=FileNotFoundError),
                self.assertRaisesRegex(RuntimeError, "Could not start SteamCMD"),
            ):
                await start_update(updater, AppUpdateOperationKind.UPDATE, target)
            self.assertFalse(UpdateGuard(root).required)
            with (
                patch.object(updater, "_run_steamcmd", new=AsyncMock(return_value=False)),
                self.assertRaisesRegex(RuntimeError, "did not complete"),
            ):
                await start_update(updater, AppUpdateOperationKind.VERIFY, target)
            self.assertTrue(UpdateGuard(root).required)
            updater = SteamCmd_Update_Manager(_FakeApp(root))
            await discover_steam(updater)
            self.assertTrue(updater.catalogue().without_logs().info.recovery_required)
            with patch.object(updater, "_run_steamcmd", new=AsyncMock(return_value=True)):
                await start_update(updater, AppUpdateOperationKind.VERIFY, reviewed_target(updater))
                self.assertTrue(UpdateGuard(root).required)
                with (
                    patch.object(updater.app, "persist_instance_config_overrides", side_effect=OSError),
                    self.assertRaisesRegex(RuntimeError, "could not be saved"),
                ):
                    await start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater))
                self.assertTrue(UpdateGuard(root).required)
                await start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater))
            self.assertFalse(UpdateGuard(root).required)
            self.assertFalse(updater.info().recovery_required)

        with TemporaryDirectory() as directory:
            asyncio.run(exercise(Path(directory)))

    def test_concurrent_checks_share_one_discovery_and_running_reads_use_the_reviewed_installation(self) -> None:
        async def exercise(root: Path) -> None:
            updater = SteamCmd_Update_Manager(_FakeApp(root))
            _manifest(updater)
            started = asyncio.Event()
            finish = asyncio.Event()

            async def discover(**_kwargs: object) -> tuple[SteamUpdateBranch, ...]:
                started.set()
                await finish.wait()
                return (SteamUpdateBranch(branch_id="public", label="Public", build_id=101),)

            with patch("apps._steam._fetch_steam_update_branches", new=AsyncMock(side_effect=discover)) as release_check:
                first = asyncio.create_task(updater.refresh())
                await asyncio.wait_for(started.wait(), timeout=2)
                second = asyncio.create_task(updater.refresh())
                await asyncio.sleep(0)
                first.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await first
                finish.set()
                await second
                release_check.assert_awaited_once()
            target = reviewed_target(updater)
            gate = asyncio.Event()

            async def command(**_kwargs: object) -> bool:
                await gate.wait()
                return True

            with patch.object(updater, "_run_steamcmd", new=command):
                task = start_update(updater, AppUpdateOperationKind.UPDATE, target)
                with patch.object(updater, "_safe_read_installed_manifest") as read, patch.object(updater, "_discover") as check:
                    await updater.refresh()
                    for _ in range(3):
                        catalogue = updater.catalogue()
                        self.assertEqual(catalogue.revision, target.revision)
                        self.assertIsNotNone(catalogue.blocked)
                    read.assert_not_called()
                    check.assert_not_called()
                gate.set()
                await task
            self.assertFalse(updater.catalogue().info.recovery_required)

        with TemporaryDirectory() as directory:
            asyncio.run(exercise(Path(directory)))

    def test_superseded_discovery_cannot_replace_or_invalidate_a_newer_listing(self) -> None:
        async def exercise(*, fail: bool) -> None:
            cache = ReleaseCache[str]()
            started = asyncio.Event()
            finish = asyncio.Event()

            async def slow() -> str:
                started.set()
                await finish.wait()
                if fail:
                    raise TimeoutError
                return "old"

            async def latest() -> str:
                return "latest"

            pending = asyncio.create_task(cache.fetch(slow, name="old"))
            await started.wait()
            current = await asyncio.to_thread(asyncio.run, cache.fetch(latest, name="latest"))
            finish.set()
            if fail:
                with self.assertRaises(TimeoutError):
                    await pending
            else:
                self.assertEqual((await pending).value, "old")
            self.assertEqual(cache.cached(60), current)

        for fail in (False, True):
            with self.subTest(fail=fail):
                asyncio.run(exercise(fail=fail))

    def test_release_cache_uses_publisher_age_and_keeps_installation_state_live(self) -> None:
        async def exercise(root: Path) -> None:
            now = 0
            app = _FakeApp(root)
            updater = SteamCmd_Update_Manager(app)
            _manifest(updater)
            first = (SteamUpdateBranch(branch_id="public", build_id=101),)
            latest = (SteamUpdateBranch(branch_id="public", build_id=102),)
            with (
                patch("apps._release_cache.monotonic", side_effect=lambda: now),
                patch("apps._release_cache.time", side_effect=lambda: 1000 + now),
                patch("apps._steam._fetch_steam_update_branches", side_effect=[first, latest, latest, first]) as fetch,
            ):
                await updater.check_releases(manual=False)
                initial = updater.catalogue()
                self.assertEqual(initial.checked_at_unix_ms, 1_000_000)
                now = 15 * 60 - 1
                app.running = True
                _manifest(updater, build=101)
                await updater.check_releases(manual=True)
                cached = updater.catalogue()
                self.assertEqual(cached.checked_at_unix_ms, initial.checked_at_unix_ms)
                self.assertIsNotNone(cached.blocked)
                self.assertEqual(cached.info.installed_build_id, 101)
                self.assertNotEqual(cached.revision, initial.revision)
                fetch.assert_awaited_once()

                app.running = False
                now += 1
                await updater.check_releases(manual=True)
                refreshed = updater.catalogue()
                self.assertEqual(refreshed.info.branches[0].build_id, 102)
                self.assertEqual(refreshed.checked_at_unix_ms, 1_900_000)
                now += 3 * 60 * 60 - 1
                await updater.check_releases(manual=False)
                self.assertEqual(updater.catalogue(), refreshed)
                self.assertEqual(fetch.await_count, 2)
                now += 1
                await updater.check_releases(manual=False)
                self.assertEqual(fetch.await_count, 3)
                target = reviewed_target(updater)
                await updater.refresh()
                self.assertEqual(fetch.await_count, 4)
                with self.assertRaises(UpdateBranchConflict):
                    updater.review(AppUpdateOperationKind.UPDATE, target)

        with TemporaryDirectory() as directory, patch.dict(steam_metadata._STEAM_BRANCH_CACHE, clear=True):
            asyncio.run(exercise(Path(directory)))

    def test_steam_shares_public_listings_but_keeps_labels_and_private_results_local(self) -> None:
        async def exercise(root: Path) -> None:
            first = SteamCmd_Update_Manager(_FakeApp(root / "first"))
            app = _FakeApp(root / "second")
            app.cfg.steam_update = SteamUpdateConfig(
                app_id=294420, branches=(SteamUpdateBranch(branch_id="public", label="Default"),),
            )
            second = SteamCmd_Update_Manager(app)
            signed_in = _FakeApp(root / "private")
            signed_in.cfg.steam_update = SteamUpdateConfig.model_validate({
                "app_id": 294420, "login": {"username": "private", "password": "secret"},
            })
            private = SteamCmd_Update_Manager(signed_in)
            public_branches = (SteamUpdateBranch(branch_id="public", build_id=101),)
            private_branches = (SteamUpdateBranch(branch_id="beta", build_id=102),)
            with patch("apps._steam._fetch_steam_update_branches", side_effect=[public_branches, private_branches]) as fetch:
                await asyncio.gather(first.check_releases(manual=False), second.check_releases(manual=True))
                fetch.assert_awaited_once()
                self.assertEqual(first.info().branches[0].label, "Stable")
                self.assertEqual(second.info().branches[0].label, "Default")
                self.assertEqual(first.catalogue().checked_at_unix_ms, second.catalogue().checked_at_unix_ms)
                await private.check_releases(manual=False)
                await private.check_releases(manual=True)
                await first.check_releases(manual=True)
                self.assertEqual(fetch.await_count, 2)
                self.assertEqual(private.info().branches[0].branch_id, "beta")
                self.assertEqual(first.info().branches[0].branch_id, "public")
                self.assertEqual(steam_metadata.cached_steam_update_branches(294420), public_branches)

        with TemporaryDirectory() as directory, patch.dict(steam_metadata._STEAM_BRANCH_CACHE, clear=True):
            asyncio.run(exercise(Path(directory)))

    def test_steam_login_change_drops_private_releases_even_when_discovery_fails(self) -> None:
        async def exercise(root: Path) -> None:
            app = _FakeApp(root)
            anonymous = app.cfg.steam_update
            private = SteamUpdateConfig.model_validate({
                "app_id": 294420, "login": {"username": "private", "password": "secret"},
            })
            app.cfg.steam_update = private
            updater = SteamCmd_Update_Manager(app)
            hidden = SteamUpdateBranch(branch_id="private", build_id=100)
            await discover_steam(updater, hidden)
            self.assertEqual(updater.info().branches[0].branch_id, "private")

            app.cfg.steam_update = anonymous
            local = updater.catalogue()
            self.assertEqual(local.info.branches, ())
            self.assertIsNone(local.checked_at_unix_ms)
            self.assertIsNotNone(local.blocked)
            with patch("apps._steam._fetch_steam_update_branches", side_effect=TimeoutError):
                await updater.check_releases(manual=False)
            self.assertEqual(updater.info().branches, ())

            async def switch_account(**_kwargs: object) -> tuple[SteamUpdateBranch, ...]:
                app.cfg.steam_update = anonymous
                return (hidden,)

            app.cfg.steam_update = private
            with patch("apps._steam._fetch_steam_update_branches", side_effect=switch_account):
                await updater.refresh()
            self.assertIsNotNone(updater.catalogue().blocked)
            self.assertEqual(updater.info().branches, ())
            self.assertIsNone(steam_metadata.cached_steam_update_branches(294420, allow_stale=True))

        with TemporaryDirectory() as directory, patch.dict(steam_metadata._STEAM_BRANCH_CACHE, clear=True):
            asyncio.run(exercise(Path(directory)))

    def test_private_steam_catalogues_do_not_enter_the_shared_installer_cache(self) -> None:
        async def exercise(directory: Path) -> None:
            private = SteamUpdateConfig.model_validate({
                "app_id": 123, "login": {"username": "private", "password": "private-pass"},
            })
            public = SteamUpdateConfig(app_id=123)
            processes: list[Mock] = []
            for branch in ("public", "private"):
                output = f'"123" {{ "depots" {{ "branches" {{ "{branch}" {{ "buildid" "120" }} }} }} }}'
                processes.append(Mock(returncode=0, communicate=AsyncMock(return_value=(output.encode(), b""))))
            with (
                patch.dict(steam_metadata._STEAM_BRANCH_CACHE, {}, clear=True),
                patch("apps._steam.asyncio.create_subprocess_exec", side_effect=processes) as command,
            ):
                for config, expected in ((public, "public"), (private, "private"), (public, "public")):
                    results = await load_steam_update_branches(
                        config, command_prefix=("steamcmd",), working_directory=directory,
                    )
                    self.assertEqual([item.branch_id for item in results], [expected])
                self.assertEqual(command.call_count, 2)
                self.assertNotIn("private-pass", repr(private))

        with TemporaryDirectory() as directory:
            asyncio.run(exercise(Path(directory)))

    def test_pending_beta_password_is_redacted_on_failure(self) -> None:
        from apps._logs import STEAM_UPDATE_LOG

        async def exercise(app: _FakeApp) -> None:
            updater = SteamCmd_Update_Manager(app)
            _manifest(updater)
            await discover_steam(updater, SteamUpdateBranch(branch_id="preview", password_required=True))
            target = reviewed_target(updater, "preview", confirm=True)
            with self.assertRaisesRegex(ValueError, "requires a beta password"):
                start_update(updater, AppUpdateOperationKind.UPDATE, target)
            secret = "pending-secret"
            protected = AppUpdateTarget.model_validate({**target.transport_payload(), "beta_password": secret})

            async def command(*, on_output: SteamCmdOutputHandler, command: list[str], cwd: Path) -> bool:
                self.assertEqual(cwd, app.directory)
                self.assertIn(secret, command)
                on_output("stderr", f"Could not use {secret}.")
                raise RuntimeError(f"Rejected {secret}.")

            with (
                patch("apps._updater.run_steamcmd_command", new=command),
                self.assertLogs("apps._updater", level="INFO") as captured,
                self.assertRaisesRegex(RuntimeError, "Rejected") as failed,
            ):
                await start_update(updater, AppUpdateOperationKind.UPDATE, protected)
            self.assertNotIn(secret, str(failed.exception))
            self.assertNotIn(secret, str(captured.output))
            self.assertNotIn(secret, (app.dir_log / STEAM_UPDATE_LOG).read_text(encoding=config.STR_ENCODE))
            self.assertNotIn(secret, updater.catalogue().model_dump_json())
            self.assertEqual(app.persisted, 0)

        with TemporaryDirectory() as directory:
            asyncio.run(exercise(_FakeApp(Path(directory))))

    def test_steamcmd_update_manager_selects_and_persists_version_branch(self) -> None:
        with TemporaryDirectory() as temp_dir:
            app = _FakeApp(Path(temp_dir))
            updater = SteamCmd_Update_Manager(app)

            async def install(*, branch: SteamUpdateBranch, validate: bool) -> bool:
                self.assertFalse(validate)
                self.assertEqual(app.persisted, 0)
                _manifest(updater, branch.branch_id)
                return True

            async def exercise() -> None:
                await discover_steam(updater, SteamUpdateBranch(branch_id="v3.1.0", label="Version 3.1.0 Stable"))
                with patch.object(updater, "_run_steamcmd", new=install):
                    await start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater, "v3.1.0", confirm=True))

            asyncio.run(exercise())
        assert app.cfg.steam_update is not None
        self.assertEqual(app.cfg.steam_update.selected_branch, "v3.1.0")
        self.assertEqual(
            [branch.branch_id for branch in app.cfg.steam_update.branches],
            ["public", "latest_experimental", "v3.1.0"],
        )
        self.assertEqual(app.persisted, 1)
        self.assertEqual(app.cfg.steam_update.selected_branch_config.display_label, "Version 3.1.0 Stable")
        command = updater._steamcmd_command(branch=app.cfg.steam_update.selected_branch_config, validate=False)
        self.assertEqual(command[command.index("-beta") + 1], "v3.1.0")

    def test_steam_app_info_branches_are_parsed_and_cached_for_twelve_hours(self) -> None:
        app_info = '''
Steam> app_info_print 123456
"123456"
{
    "depots"
    {
        "branches"
        {
            "public"
            {
                "buildid" "100"
            }
            "experimental"
            {
                "description" "Experimental Builds"
                "buildid" "101"
                "pwdrequired" "1"
            }
        }
    }
}
Steam> quit
'''

        parsed = parse_steam_app_info_branches(app_info, app_id=123456)

        self.assertEqual(
            [(branch.branch_id, branch.label) for branch in parsed],
            [("public", None), ("experimental", "Experimental Builds")],
        )
        self.assertEqual([b.build_id for b in parsed], [100, 101])
        self.assertEqual([b.password_required for b in parsed], [False, True])
        self.assertEqual(STEAM_BRANCH_CACHE_TTL_SECONDS, 12 * 60 * 60)

        class _FakeProcess:
            returncode = 0

            async def communicate(self) -> tuple[bytes, bytes]:
                return (app_info.encode(), b"")

        async def _exercise_cache() -> tuple[tuple[SteamUpdateBranch, ...], tuple[SteamUpdateBranch, ...], tuple[SteamUpdateBranch, ...], AsyncMock]:
            update_config = SteamUpdateConfig(app_id=123456)
            now = [0.0]
            command_runner = AsyncMock(return_value=_FakeProcess())
            with (
                patch.dict("apps._steam._STEAM_BRANCH_CACHE", {}, clear=True),
                patch("apps._steam.STEAM_BRANCH_CACHE_TTL_SECONDS", 1.0),
                patch("apps._release_cache.monotonic", side_effect=lambda: now[0]),
                patch("apps._steam.asyncio.create_subprocess_exec", command_runner),
            ):
                first = await load_steam_update_branches(
                    update_config,
                    command_prefix=("steamcmd",),
                    working_directory=Path("."),
                )
                now[0] = 0.5
                second = await load_steam_update_branches(
                    update_config,
                    command_prefix=("steamcmd",),
                    working_directory=Path("."),
                )
                self.assertEqual(command_runner.await_count, 1)
                await load_steam_update_branches(
                    update_config, command_prefix=("steamcmd",), working_directory=Path("."), refresh=True,
                )
                self.assertEqual(command_runner.await_count, 2)
                now[0] = 1.5
                third = await load_steam_update_branches(
                    update_config,
                    command_prefix=("steamcmd",),
                    working_directory=Path("."),
                )
            return first, second, third, command_runner

        first, second, third, command_runner = asyncio.run(_exercise_cache())

        self.assertEqual(first, parsed)
        self.assertEqual(second, parsed)
        self.assertEqual(third, parsed)
        self.assertEqual(command_runner.await_count, 3)
        self.assertIn("+app_info_update", command_runner.await_args_list[0].args)

    def test_steam_branch_fetch_is_removed_after_all_waiters_cancel(self) -> None:
        async def _exercise() -> None:
            update_config = SteamUpdateConfig(app_id=123456)
            fetch_started = asyncio.Event()
            finish_fetch = asyncio.Event()

            async def _fetch(
                *,
                steam_update: SteamUpdateConfig,
                command_prefix: tuple[str, ...],
                working_directory: Path,
            ) -> tuple[SteamUpdateBranch, ...]:
                del steam_update, command_prefix, working_directory
                fetch_started.set()
                await finish_fetch.wait()
                return (SteamUpdateBranch(branch_id="public"),)

            with (
                patch.dict("apps._steam._STEAM_BRANCH_CACHE", {}, clear=True),
                patch("apps._steam._fetch_steam_update_branches", new=_fetch),
            ):
                waiter = asyncio.create_task(
                    load_steam_update_branches(
                        update_config,
                        command_prefix=("steamcmd",),
                        working_directory=Path("."),
                    )
                )
                await fetch_started.wait()
                waiter.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await waiter

                finish_fetch.set()
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                self.assertIsNone(steam_metadata.steam_branch_cache(update_config)._task)

        asyncio.run(_exercise())

    def test_steam_branch_discovery_terminates_on_cancellation(self) -> None:
        class _BlockingProcess:
            def __init__(self) -> None:
                self.returncode: int | None = None
                self.stdout = self.stderr = None
                self.communicate_started = asyncio.Event()
                self.wait_calls = 0

            async def communicate(self) -> tuple[bytes, bytes]:
                self.communicate_started.set()
                await asyncio.Event().wait()
                return (b"", b"")

            async def wait(self) -> int:
                self.wait_calls += 1
                self.returncode = 1
                return self.returncode

        async def _exercise(working_directory: Path) -> _BlockingProcess:
            process = _BlockingProcess()
            with (
                patch("apps._steam.asyncio.create_subprocess_exec", new=AsyncMock(return_value=process)),
                patch("apps._steam._signal_steamcmd") as signal,
            ):
                discovery = asyncio.create_task(
                    steam_metadata._fetch_steam_update_branches(
                        steam_update=SteamUpdateConfig(app_id=123456),
                        command_prefix=("steamcmd",),
                        working_directory=working_directory,
                    )
                )
                await process.communicate_started.wait()
                discovery.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await discovery
                signal.assert_called_once_with(process, kill=False)
            return process

        with TemporaryDirectory() as temp_dir:
            process = asyncio.run(_exercise(Path(temp_dir) / "steam-info"))

        self.assertEqual(process.wait_calls, 1)

    def test_steamcmd_command_error_redacts_credentials_in_command_and_output(self) -> None:
        error = _command_error_text(
            command=[
                "steamcmd",
                "+login",
                "account",
                "login-secret",
                "+app_update",
                "294420",
                "-beta",
                "alpha_21",
                "-betapassword",
                "beta-secret",
                "+quit",
            ],
            stdout_text="\x1b[0mUpdate state (0x61) downloading, progress: 16.83 (2847540397 / 16916605506)",
            stderr_text="\x1b[31mERROR! Failed to install app for login-\x1b[0msecret with beta-secret",
        )

        self.assertNotIn("login-secret", error)
        self.assertNotIn("beta-secret", error)
        self.assertIn("******", error)
        self.assertIn("Downloading game files — 16.8% (2.65 GiB of 15.75 GiB)", error)
        self.assertIn("ERROR! Failed to install app", error)
        self.assertNotIn("\x1b", error)
        self.assertNotIn("0x61", error)

    def test_verify_selected_requires_app_to_be_stopped(self) -> None:
        with TemporaryDirectory() as temp_dir:
            app = _FakeApp(Path(temp_dir))
            app.running = True
            with patch("apps._updater.config.load_bot_configuration", return_value=config.BotConfiguration()):
                updater = SteamCmd_Update_Manager(app)

            with self.assertRaisesRegex(RuntimeError, "Stop the server"):
                start_update(updater, AppUpdateOperationKind.VERIFY, asyncio.run(_public_target(updater)))

    def test_steamcmd_update_manager_uses_global_configuration_script_path(self) -> None:
        with TemporaryDirectory() as temp_dir:
            app = _FakeApp(Path(temp_dir))
            with patch(
                "apps._updater.config.load_bot_configuration",
                return_value=config.BotConfiguration(steamcmd_path="./steamcmd.sh"),
            ):
                updater = SteamCmd_Update_Manager(app)

        self.assertEqual(updater._steamcmd_command_prefix, ("bash", str(Path("steamcmd.sh").absolute())))

    def test_branch_change_and_update_share_a_reservation(self) -> None:
        async def exercise(updater: SteamCmd_Update_Manager) -> None:
            original = await _public_target(updater)
            target = reviewed_target(updater, "latest_experimental", confirm=True)
            with self.assertRaisesRegex(RuntimeError, "cannot change branches"):
                start_update(updater, AppUpdateOperationKind.VERIFY, target)
            with patch.object(updater, "_run_steamcmd", new=AsyncMock(return_value=True)):
                with self.assertRaisesRegex(RuntimeError, "did not confirm"):
                    await start_update(updater, AppUpdateOperationKind.UPDATE, target)
            self.assertEqual(updater.status().target_branch_id, target.update_branch_id)
            self.assertEqual(updater.status().state, AppUpdateState.FAILED)
            self.assertEqual(updater.info().selected_branch_id, "public")
            _manifest(updater, target.update_branch_id)
            for kind in AppUpdateOperationKind:
                with self.assertRaises(UpdateBranchConflict):
                    start_update(updater, kind, original)
            with (
                patch.object(updater, "_run_steamcmd", new=AsyncMock(return_value=True)),
                patch.object(updater.app, "persist_instance_config_overrides", side_effect=OSError("disk full")),
                self.assertRaisesRegex(RuntimeError, "could not be saved"),
            ):
                await start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater, target.update_branch_id))
            self.assertEqual(updater.info().selected_branch_id, "public")
            self.assertFalse(updater.status().running)

        with TemporaryDirectory() as directory:
            asyncio.run(exercise(SteamCmd_Update_Manager(_FakeApp(Path(directory)))))

    def test_background_verify_releases_provider_after_log_setup_failure(self) -> None:
        async def exercise(updater: SteamCmd_Update_Manager) -> None:
            finished = asyncio.Event()
            with (
                patch.object(updater, "_command_log", side_effect=OSError("log unavailable")),
                patch.object(updater, "_run_steamcmd", new_callable=AsyncMock) as command,
            ):
                target = await _public_target(updater)
                start_update(updater, AppUpdateOperationKind.VERIFY, target)
                updater.on_completion(finished.set)
                with self.assertRaisesRegex(RuntimeError, "already has an update"):
                    start_update(updater, AppUpdateOperationKind.UPDATE, target)
                await asyncio.wait_for(finished.wait(), timeout=2)
                command.assert_not_awaited()
            self.assertEqual(updater.status().state, AppUpdateState.FAILED)
            self.assertEqual(updater.status().detail, "log unavailable")
            with updater.reserve_save_storage():
                self.assertFalse(updater.status().running)

        with TemporaryDirectory() as directory:
            asyncio.run(exercise(SteamCmd_Update_Manager(_FakeApp(Path(directory)))))

    def test_shutdown_from_another_thread_stops_the_update_and_releases_storage(self) -> None:
        async def exercise(updater: SteamCmd_Update_Manager) -> None:
            started = asyncio.Event()
            finished = asyncio.Event()

            async def command(**_kwargs: object) -> bool:
                started.set()
                await asyncio.Event().wait()
                return True

            with patch.object(updater, "_run_steamcmd", new=command):
                target = await _public_target(updater)
                start_update(updater, AppUpdateOperationKind.VERIFY, target)
                updater.on_completion(finished.set)
                await asyncio.wait_for(started.wait(), timeout=2)
                await asyncio.to_thread(updater.cancel_pending)
                await asyncio.wait_for(finished.wait(), timeout=2)
            self.assertEqual(updater.status().state, AppUpdateState.FAILED)
            with updater.reserve_save_storage():
                self.assertFalse(updater.status().running)

        with TemporaryDirectory() as directory:
            asyncio.run(exercise(SteamCmd_Update_Manager(_FakeApp(Path(directory)))))

    def test_cancellation_before_background_update_starts_releases_provider(self) -> None:
        async def exercise(updater: SteamCmd_Update_Manager) -> None:
            start_update(updater, AppUpdateOperationKind.UPDATE, await _public_target(updater))
            task = updater._active_task
            assert task is not None
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(updater.status().state, AppUpdateState.FAILED)
            with updater.reserve_save_storage():
                self.assertFalse(updater.status().running)

        with TemporaryDirectory() as directory:
            asyncio.run(exercise(SteamCmd_Update_Manager(_FakeApp(Path(directory)))))

    def test_terminal_catalogue_exposes_current_launch_guard_and_releases_reservation(self) -> None:
        with TemporaryDirectory() as directory:
            app = _FakeApp(Path(directory))
            updater = SteamCmd_Update_Manager(app)
            target = asyncio.run(_public_target(updater))
            updater._begin_selected_operation(updater.review(AppUpdateOperationKind.UPDATE, target))
            app.update_guard.begin()
            updater._finish_operation(state=AppUpdateState.FAILED, summary="Failed", detail="Interrupted")
            current = updater.catalogue()
            self.assertEqual(current.attempt, updater.status())
            self.assertIsNone(current.blocked)
            self.assertTrue(current.info.recovery_required)
            self.assertNotEqual(current.revision, target.revision)
            cleared = current.info.model_copy(update={"recovery_required": False})
            self.assertEqual(cleared.revision, target.revision)

    def test_start_selected_update_sets_running_status_immediately(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                app = _FakeApp(Path(temp_dir))
                with patch("apps._updater.config.load_bot_configuration", return_value=config.BotConfiguration()):
                    updater = SteamCmd_Update_Manager(app)
                gate = asyncio.Event()

                async def _pending_run(**_kwargs: object) -> None:
                    await gate.wait()

                with patch.object(updater, "_run_started_operation", new=AsyncMock(side_effect=_pending_run)):
                    review = updater.review(AppUpdateOperationKind.UPDATE, await _public_target(updater))
                    result = updater.start_operation(review)
                    status = updater.status()
                    self.assertEqual(result.kind, AppUpdateOperationKind.UPDATE)
                    self.assertTrue(status.running)
                    self.assertEqual(status.state, AppUpdateState.RUNNING)
                    self.assertEqual(status.operation_kind, AppUpdateOperationKind.UPDATE)
                    self.assertEqual(status.progress_percent, 0.0)
                    gate.set()
                    active_task = updater._active_task
                    if active_task is not None:
                        await active_task

        asyncio.run(_run())

    def test_info_reads_installed_steam_manifest_build_and_branch(self) -> None:
        with TemporaryDirectory() as temp_dir:
            app = _FakeApp(Path(temp_dir))
            manifest_dir = app.directory / "steamapps"
            manifest_dir.mkdir(parents=True, exist_ok=True)
            manifest_dir.joinpath("appmanifest_294420.acf").write_text(
                "\n".join(
                    (
                        '"AppState"',
                        "{",
                        '    "appid" "294420"',
                        '    "buildid" "9876543"',
                        '    "MountedConfig"',
                        "    {",
                        '        "betakey" "latest_experimental"',
                        "    }",
                        "}",
                    )
                ),
                encoding=config.STR_ENCODE,
            )
            with patch("apps._updater.config.load_bot_configuration", return_value=config.BotConfiguration()):
                updater = SteamCmd_Update_Manager(app)

            update_info = updater.info()

        self.assertEqual(update_info.installed_build_id, 9876543)
        self.assertEqual(update_info.installed_branch_id, "latest_experimental")

    def test_info_reads_manifest_from_ancestor_steamapps_directory(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app_root = root / "steamapps" / "common" / "server"
            app_root.mkdir(parents=True, exist_ok=True)
            app = _FakeApp(app_root)
            root.joinpath("steamapps", "appmanifest_294420.acf").write_text(
                "\n".join(
                    (
                        '"AppState"',
                        "{",
                        '    "appid" "294420"',
                        '    "installdir" "server"',
                        '    "buildid" "13579"',
                        "}",
                    )
                ),
                encoding=config.STR_ENCODE,
            )
            with patch("apps._updater.config.load_bot_configuration", return_value=config.BotConfiguration()):
                updater = SteamCmd_Update_Manager(app)

            update_info = updater.info()

        self.assertEqual(update_info.installed_build_id, 13579)
        self.assertIsNone(update_info.installed_branch_id)

    def test_related_steam_installations_cannot_supply_the_mounted_branch(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manifest = root / "steamapps/appmanifest_294420.acf"
            manifest.parent.mkdir()
            manifest.write_text(
                '"AppState" { "installdir" "server" "MountedConfig" { "betakey" "beta" } }',
                encoding="utf-8",
            )
            for directory in (root / "other", root / "steamapps/common/other"):
                with self.subTest(directory=directory):
                    updater = SteamCmd_Update_Manager(_FakeApp(directory))
                    self.assertIsNone(updater.info().installed_branch_id)
            updater = SteamCmd_Update_Manager(_FakeApp(root / "steamapps/common/server"))
            self.assertEqual(updater.info().installed_branch_id, "beta")

    def test_safe_read_installed_manifest_logs_once_for_same_manifest(self) -> None:
        with TemporaryDirectory() as temp_dir:
            app = _FakeApp(Path(temp_dir))
            manifest_dir = app.directory / "steamapps"
            manifest_dir.mkdir(parents=True, exist_ok=True)
            manifest_dir.joinpath("appmanifest_294420.acf").write_text(
                "\n".join(
                    (
                        '"AppState"',
                        "{",
                        '    "appid" "294420"',
                        '    "buildid" "9876543"',
                        "}",
                    )
                ),
                encoding=config.STR_ENCODE,
            )
            with patch("apps._updater.config.load_bot_configuration", return_value=config.BotConfiguration()):
                updater = SteamCmd_Update_Manager(app)

            with self.assertLogs("apps._updater", level="INFO") as captured:
                updater._safe_read_installed_manifest()
                updater._safe_read_installed_manifest()

        self.assertEqual(
            [
                line
                for line in captured.output
                if "Steam app manifest loaded: app=7 Days Alpha app_id=294420 branch=None build=9876543" in line
            ],
            [
                "INFO:apps._updater:Steam app manifest loaded: app=7 Days Alpha app_id=294420 branch=None build=9876543"
            ],
        )

    def test_update_selected_persists_detected_version_with_steam_manifest_metadata(self) -> None:
        async def _run() -> None:
            with TemporaryDirectory() as temp_dir:
                app = _FakeApp(Path(temp_dir))
                manifest_dir = app.directory / "steamapps"
                manifest_dir.mkdir(parents=True, exist_ok=True)
                manifest_dir.joinpath("appmanifest_294420.acf").write_text(
                    "\n".join(
                        (
                            '"AppState"',
                            "{",
                            '    "appid" "294420"',
                            '    "buildid" "24680"',
                            '    "MountedConfig"',
                            "    {",
                            '        "betakey" "latest_experimental"',
                            "    }",
                            "}",
                        )
                    ),
                    encoding=config.STR_ENCODE,
                )
                with patch("apps._updater.config.load_bot_configuration", return_value=config.BotConfiguration()):
                    updater = SteamCmd_Update_Manager(app)
                with (
                    patch.object(updater, "_run_steamcmd", new=AsyncMock(return_value=True)),
                    patch.object(updater, "_detect_installed_version", return_value=AppVersion(main="2.0", build=8)),
                ):
                    await discover_steam(updater)
                    result = await start_update(updater, AppUpdateOperationKind.UPDATE, reviewed_target(updater, "latest_experimental"))

                self.assertEqual(
                    app.applied_versions[-1],
                    AppVersion(main="2.0", build=8, steam_build=24680, steam_branch="latest_experimental"),
                )
                self.assertEqual(
                    result.version_text,
                    "2.0:8 [Steam latest_experimental build 24680]",
                )

        asyncio.run(_run())

    def test_manifest_without_a_build_does_not_invalidate_a_build_only_version(self) -> None:
        with TemporaryDirectory() as temp_dir:
            app = _FakeApp(Path(temp_dir))
            with patch("apps._updater.config.load_bot_configuration", return_value=config.BotConfiguration()):
                updater = SteamCmd_Update_Manager(app)

            version = AppVersion(steam_branch="public", steam_build=24680)
            resolved = updater._version_with_manifest_data(
                version,
                SteamAppManifestState(app_id=294420, branch_id="latest_experimental"),
            )

        self.assertEqual(resolved, version)
