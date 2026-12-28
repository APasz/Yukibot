import asyncio
import io
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
from unittest.mock import AsyncMock, Mock, patch

import hikari

from _discord import DC_Bound, DC_Relay
from _async_utils import run_blocking
from _manager import App_Manager
from apps._app import AppRuntimeFault, AppRuntimeFaultCode, AppRuntimeFaultKind, ChatRelaySupport
from apps._config import App_Config, AppVersion
from apps._scs_truck_simulator import (
    ScsTruckSimulator,
    ScsTruckSimulatorMatchers,
    detect_scs_version,
    scs_server_config_path,
    scs_server_log_path,
    scs_server_package_paths,
)
from apps.ats import ATS, ATS_Settings
from apps.ets import ETS, ETS_Settings
from apps._tailer import Tailer
from relay_notices import AppLifecycleNotice, AppLifecycleState


class ScsTruckSimulatorSettingsTests(unittest.TestCase):
    def test_vehicle_sliders_preserve_custom_counts_above_the_last_stop(self) -> None:
        cases = (
            ("max_vehicles_total", 500),
            ("max_ai_vehicles_player", 400),
            ("max_ai_vehicles_player_spawn", 350),
        )
        for settings_type in (ATS_Settings, ETS_Settings):
            with self.subTest(game=settings_type.__name__), TemporaryDirectory() as tmp:
                path = Path(tmp) / "server_config.sii"
                path.write_text("max_players: 8\n", encoding="utf-8")
                settings = settings_type(path)
                for key, last in cases:
                    item = settings.get_setting(key)
                    assert item is not None
                    self.assertTrue(item.spec.slider)
                    stops = [int(raw) for _, raw in item.choice_items()]
                    self.assertEqual((len(stops), stops[0], stops[-1]), (7, 0, last))
                    self.assertIn(item.default, stops)
                    with self.assertRaises(ValueError):
                        item.parse_input("-1")
                    item.update(str(last + 1))
                settings.save()
                settings.load()
                for key, last in cases:
                    item = settings.get_setting(key)
                    assert item is not None
                    self.assertEqual(item.value, last + 1)


class ScsTruckSimulatorLifecycleTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _app(app_type: type[ScsTruckSimulator], directory: Path) -> ScsTruckSimulator:
        app = object.__new__(app_type)
        app.directory = directory
        app.scope = app.profile.scope
        app.name = f"{app.profile.scope}_test"
        app.friendly = app.profile.abbreviation
        app.proc_name = app.profile.process_name
        app.proc_cmd = [app.proc_name]
        app.cfg = App_Config(
            name=app.name,
            instance_key="test",
            directory=directory,
            apps_dir=directory,
            scope=app.profile.scope,
        )
        app.chat_channel = hikari.Snowflake(123)
        app.manage_embed_color = app.profile.manage_embed_color
        app.server_log = scs_server_log_path(directory, profile=app.profile)
        app.file_stdout = directory / "stdout.log"
        app.file_errout = directory / "errout.log"
        app._tail = None
        app._tail_matchers = set()
        app._matchers = ScsTruckSimulatorMatchers(app)
        app._stderr_task = None
        app._stderr_capture_started = False
        config_path = scs_server_config_path(directory, profile=app.profile)
        config_path.parent.mkdir(parents=True)
        config_path.write_text("server_config : Server {}\n", encoding="utf-8")
        for path in scs_server_package_paths(directory, profile=app.profile):
            path.write_bytes(b"exported package")
        return app

    @staticmethod
    def _set_process(app: ScsTruckSimulator, *, exit_code: int | None = None) -> Mock:
        process = Mock(spec=subprocess.Popen)
        process.poll.return_value = exit_code
        app.process = cast(subprocess.Popen[str], process)
        return process

    async def test_failed_launches_do_not_multiply_player_events_or_chat_after_restart(self) -> None:
        for app_type in (ETS, ATS):
            with self.subTest(app=app_type.__name__), TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))
                log_path = app.server_log
                assert log_path is not None
                ready = asyncio.Event()
                finished = asyncio.Event()
                player_lines: list[str] = []

                async def match(line: str) -> None:
                    if line == "ready":
                        ready.set()
                    elif "client_id" in line:
                        player_lines.append(line)
                        if "disconnected" in line:
                            finished.set()

                async def launch() -> None:
                    ready.clear()
                    log_path.write_text("ready\n", encoding="utf-8")
                    self._set_process(app)

                app._tail_matchers.add(match)
                with (
                    patch.object(app, "_std_launch", new=AsyncMock(side_effect=launch)),
                    patch("apps._scs_truck_simulator.DC_Relay.add") as relay,
                ):
                    try:
                        for _ in range(3):
                            await app.start()
                            await asyncio.wait_for(ready.wait(), timeout=2)
                            previous_tail = app._tail
                            assert previous_tail is not None
                            assert isinstance(app.process, Mock)
                            app.process.poll.return_value = 1
                            await app.handle_unexpected_stop()
                            self.assertFalse(previous_tail.is_running)
                            self.assertIsNone(previous_tail.reader)
                            self.assertIsNone(app._tail)
                            self.assertIsNone(app.process)
                            self.assertEqual(app.consume_unexpected_stop_exit_code(), 1)

                        await app.start()
                        await asyncio.wait_for(ready.wait(), timeout=2)
                        events = (
                            "00:02:49.426 : [MP] [Chat] APasz connected",
                            "00:02:49.426 : [MP] APasz connected, client_id = 10",
                            "00:03:00.000 : [MP] [Chat] Hello convoy! 🚚",
                            "00:03:01.000 : [MP] [Chat] @@qr_soci_001@@",
                            "00:03:30.323 : [MP] [Chat] APasz disconnected",
                            "00:03:30.323 : [MP] APasz disconnected, client_id = 10",
                        )
                        with log_path.open("a", encoding="utf-8") as handle:
                            handle.write("\n".join(events) + "\n")
                        await asyncio.wait_for(finished.wait(), timeout=2)
                        self.assertEqual(player_lines, [events[1], events[5]])
                        self.assertEqual(app.file_stdout.read_text().splitlines(), ["ready", *events])
                        self.assertEqual(relay.call_count, 4)
                        message = relay.call_args_list[1].args[0]
                        self.assertIs(message.player, hikari.UNDEFINED)
                        self.assertEqual(message.content, "Hello convoy! 🚚")
                        self.assertEqual(relay.call_args_list[2].args[0].content, "Let's do this!")
                    finally:
                        if isinstance(app.process, Mock):
                            app.process.poll.return_value = 0
                        await app.handle_unexpected_stop()

    async def test_start_cleans_up_a_previous_reader_before_launching(self) -> None:
        for app_type in (ETS, ATS):
            with self.subTest(app=app_type.__name__), TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))
                log_path = app.server_log
                assert log_path is not None
                log_path.write_text("", encoding="utf-8")
                with (
                    patch.object(app, "_std_launch", new=AsyncMock(side_effect=lambda: self._set_process(app))) as launch,
                ):
                    try:
                        await app.start()
                        previous_tail = app._tail
                        assert previous_tail is not None

                        async def relaunch() -> None:
                            self.assertFalse(previous_tail.is_running)
                            self.assertIsNone(app._tail)
                            self.assertIsNone(app.runtime_fault)
                            self._set_process(app)

                        app.runtime_fault = AppRuntimeFault(kind=AppRuntimeFaultKind.UNEXPECTED_EXIT, summary="Old fault")
                        launch.side_effect = relaunch
                        await app.start()
                        self.assertIsNot(app._tail, previous_tail)
                    finally:
                        await app._stop_tailer()

    async def test_expired_gslt_clean_exit_emits_one_actionable_notice_after_stderr_drains(self) -> None:
        for app_type in (ETS, ATS):
            with self.subTest(app=app_type.__name__), TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))
                log_path = app.server_log
                assert log_path is not None
                log_path.write_text("", encoding="utf-8")
                manager = object.__new__(App_Manager)

                async def launch() -> None:
                    self._set_process(app)
                    app._stderr_task = asyncio.create_task(
                        app._tee(
                            io.StringIO("*** ERROR *** : [MP] Error: Steam log on failed - code 106 .\n"),
                            app.file_errout,
                            "STDERR",
                        )
                    )

                with (
                    patch.object(app, "_std_launch", new=AsyncMock(side_effect=launch)),
                    patch("_manager.DC_Relay.add") as relay,
                ):
                    await app.start()
                    assert isinstance(app.process, Mock)
                    app.process.poll.return_value = 0
                    stopped_at = datetime.now(timezone.utc)
                    app.lifecycle_started_at = stopped_at - timedelta(seconds=10)
                    with patch("_manager.datetime") as manager_clock:
                        manager_clock.now.return_value = stopped_at
                        await manager._handle_inactive_app(app)
                        await manager._handle_inactive_app(app)

                relay.assert_called_once()
                message = cast(DC_Bound, relay.call_args.args[0])
                assert message.relay_embed is not None
                self.assertEqual(message.relay_embed.title, f"{app.friendly} Stopped Unexpectedly")
                self.assertEqual(
                    message.relay_embed.description,
                    "The Steam Game Server Login Token (GSLT) has expired.\n"
                    "Uptime: `10s`\n"
                    f"Next step: Regenerate the GSLT for {app.profile.abbreviation} "
                    f"(App ID {app.profile.steam_game_app_id}), "
                    "replace it in Properties → Steam Game Server Login Token, then restart.",
                )
                assert isinstance(message.notice, AppLifecycleNotice)
                self.assertIs(message.notice.state, AppLifecycleState.UNEXPECTED_STOP)
                assert app.runtime_fault is not None
                self.assertIs(app.runtime_fault.kind, AppRuntimeFaultKind.UNEXPECTED_EXIT)
                self.assertIs(app.runtime_fault.code, AppRuntimeFaultCode.STEAM_GAME_SERVER_LOGIN_TOKEN_EXPIRED)
                self.assertIsNone(app._tail)

    async def test_expiry_diagnosis_requires_current_launch_output_and_the_exact_steam_error(self) -> None:
        for app_type in (ETS, ATS):
            with self.subTest(app=app_type.__name__), TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))
                expired_message = "[MP] Error: Steam log on failed - code 106 .\n"
                app.file_errout.write_text(expired_message, encoding="utf-8")
                self.assertIsNone(app.diagnose_unexpected_stop())
                app._stderr_capture_started = True
                app._stderr_task = asyncio.create_task(asyncio.sleep(0))
                self.assertIsNone(app.diagnose_unexpected_stop())
                await app._stderr_task
                self.assertIsNotNone(app.diagnose_unexpected_stop())
                for line in (
                    "[MP] Error: Steam log on failed - code 6 .\n",
                    "[MP] Error: Steam log on failed - code 1060 .\n",
                    "[MP] [Chat] APasz: Steam log on failed - code 106 .\n",
                    "[MP] [Chat] APasz: [MP] Error: Steam log on failed - code 106 .\n",
                    "[MP] Session running.\n",
                ):
                    app.file_errout.write_text(line, encoding="utf-8")
                    self.assertIsNone(app.diagnose_unexpected_stop())

                app.file_errout.write_text(expired_message, encoding="utf-8")
                with patch.object(app, "_std_launch", new=AsyncMock(side_effect=RuntimeError("launch failed"))):
                    with self.assertRaisesRegex(RuntimeError, "launch failed"):
                        await app.start()
                self.assertIsNone(app.diagnose_unexpected_stop())

    async def test_failed_stderr_capture_does_not_reuse_a_previous_token_error(self) -> None:
        for app_type in (ETS, ATS):
            with self.subTest(app=app_type.__name__), TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))
                app.file_errout.write_text("[MP] Error: Steam log on failed - code 106 .\n", encoding="utf-8")
                app._stderr_capture_started = True

                async def failed_capture() -> None:
                    raise PermissionError("cannot replace stderr log")

                app._stderr_task = asyncio.create_task(failed_capture())
                with self.assertRaisesRegex(PermissionError, "cannot replace stderr log"):
                    await app._stderr_task
                with self.assertRaisesRegex(PermissionError, "cannot replace stderr log"):
                    app.diagnose_unexpected_stop()

                app._stderr_task = asyncio.create_task(asyncio.sleep(0))
                app._stderr_task.cancel()
                try:
                    await app._stderr_task
                except asyncio.CancelledError:
                    pass
                self.assertIsNone(app.diagnose_unexpected_stop())

    async def test_an_early_process_exit_fails_startup_without_hanging(self) -> None:
        for app_type in (ETS, ATS):
            with self.subTest(app=app_type.__name__), TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))
                with patch.object(
                    app, "_std_launch", new=AsyncMock(side_effect=lambda: self._set_process(app, exit_code=1))
                ):
                    with self.assertRaisesRegex(RuntimeError, "stopped before startup completed"):
                        await asyncio.wait_for(app.start(), timeout=1)
                self.assertIsNone(app.process)
                self.assertIsNone(app._tail)
                self.assertFalse(app.is_started)
                self.assertEqual(app.consume_unexpected_stop_exit_code(), 1)

    async def test_exit_between_launch_and_tailer_start_fails_without_hanging(self) -> None:
        for app_type in (ETS, ATS):
            with self.subTest(app=app_type.__name__), TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))

                async def launch() -> None:
                    process = self._set_process(app)
                    process_states = iter((None, 0))
                    process.poll.side_effect = lambda: next(process_states, 0)

                with patch.object(app, "_std_launch", new=AsyncMock(side_effect=launch)):
                    with self.assertRaisesRegex(RuntimeError, "inactive app"):
                        await asyncio.wait_for(app.start(), timeout=1)
                self.assertIsNone(app.process)
                self.assertIsNone(app._tail)
                self.assertFalse(app.is_started)

    async def test_tailer_start_failure_or_cancellation_terminates_the_launched_process(self) -> None:
        for app_type in (ETS, ATS):
            for error_type in (RuntimeError, asyncio.CancelledError):
                with self.subTest(app=app_type.__name__, error=error_type.__name__), TemporaryDirectory() as tmp:
                    app = self._app(app_type, Path(tmp))

                    async def terminate() -> None:
                        app.process = None

                    with (
                        patch.object(app, "_std_launch", new=AsyncMock(side_effect=lambda: self._set_process(app))),
                        patch.object(Tailer, "start", new=AsyncMock(side_effect=error_type("tailer start failed"))),
                        patch.object(app, "_terminate", new=AsyncMock(side_effect=terminate)) as terminate_process,
                    ):
                        with self.assertRaises(error_type):
                            await app.start()
                    terminate_process.assert_awaited_once()
                    self.assertIsNone(app.process)
                    self.assertIsNone(app._tail)
                    self.assertFalse(app.is_started)

    async def test_invalid_log_configuration_does_not_launch_a_process(self) -> None:
        for app_type in (ETS, ATS):
            with self.subTest(app=app_type.__name__), TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))
                app.server_log = None
                with patch.object(app, "_std_launch", new=AsyncMock()) as launch:
                    with self.assertRaisesRegex(RuntimeError, "requires a server log path"):
                        await app.start()
                launch.assert_not_awaited()

    async def test_failed_tailer_cleanup_still_finalises_the_process_and_stderr(self) -> None:
        for app_type in (ETS, ATS):
            with self.subTest(app=app_type.__name__), TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))
                self._set_process(app, exit_code=1)
                app._running = True
                tailer = Mock(spec=Tailer)
                tailer.stop = AsyncMock(side_effect=RuntimeError("tailer cleanup failed"))
                app._tail = cast(Tailer, tailer)
                app._stderr_task = asyncio.create_task(app._tee(io.StringIO("last error\n"), app.file_errout, "STDERR"))

                with self.assertRaisesRegex(RuntimeError, "tailer cleanup failed"):
                    await app.handle_unexpected_stop()
                self.assertIsNone(app.process)
                self.assertFalse(app.is_started)
                self.assertEqual(app.file_errout.read_text(), "last error\n")

                for shutdown in (app.stop, app.kill):
                    with patch.object(app, "_terminate", new=AsyncMock()) as terminate:
                        with self.assertRaisesRegex(RuntimeError, "tailer cleanup failed"):
                            await shutdown()
                    terminate.assert_awaited_once()

    async def test_file_based_logging_does_not_block_on_unread_stdout(self) -> None:
        for app_type in (ETS, ATS):
            with self.subTest(app=app_type.__name__), TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))
                app.cmd_cwd = app.directory
                app.cmd_start = [sys.executable, "-c", "import sys; sys.stdout.write('x' * 1048576); sys.stdout.flush()"]
                await app._launch_process()
                process = app.process
                assert process is not None
                with process:
                    try:
                        self.assertEqual(await run_blocking(process.wait, timeout=2), 0)
                        self.assertIsNone(process.stdout)
                    finally:
                        if process.poll() is None:
                            process.kill()
                        await run_blocking(process.wait, timeout=2)
                        await app.handle_unexpected_stop()

    async def test_player_notices_preserve_names_and_ignore_chat_duplicates(self) -> None:
        for app_type in (ETS, ATS):
            with self.subTest(app=app_type.__name__), TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))
                matchers = app._matchers
                player = "APasz [Truck Driver] 🚚"
                with patch("apps._scs_truck_simulator.DC_Relay.add") as relay:
                    for action in ("connected", "disconnected"):
                        await matchers.match_line(f"00:03:30.323 : [MP] [Chat] {player} {action}")
                        await matchers.match_line(
                            f"00:03:30.323 : [MP] {player} {action}, client_id = 10 (service details)"
                        )
                self.assertEqual(relay.call_count, 2)
                self.assertEqual([call.args[0].player for call in relay.call_args_list], [player, player])
                self.assertIsNone(matchers._pending_chat_timer)

    async def test_disabled_player_notices_also_suppress_their_chat_copies(self) -> None:
        for app_type in (ETS, ATS):
            with self.subTest(app=app_type.__name__), TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))
                app.cfg.relay_notice_player_session = False
                with patch("apps._scs_truck_simulator.DC_Relay.add") as relay:
                    for action in ("connected", "disconnected"):
                        await app._matchers.match_line(f"[MP] [Chat] APasz {action}")
                        await app._matchers.match_line(f"[MP] APasz {action}, client_id = 10")
                relay.assert_not_called()
                self.assertIsNone(app._matchers._pending_chat_timer)

    def test_chat_support_is_outbound_only(self) -> None:
        for app_type in (ETS, ATS):
            with self.subTest(app=app_type.__name__), TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))
                self.assertIs(app.chat_relay_support, ChatRelaySupport.OUTBOUND)
                self.assertFalse(app.supports_inbound_chat_relay)
                self.assertFalse(app.supports_relay_system_notices)

    async def test_chat_preserves_message_text_without_guessing_the_sender(self) -> None:
        messages = (
            "Hello convoy! 🚚",
            "Alice: meet at 12:30",
            "@@qr_reac_999@@",
            "@@qr_newg_001@@",
            "@@unrelated_token@@",
            "@@qr_reac_001@",
            "@@QR_REAC_001@@",
            "The token is @@qr_reac_001@@",
            "@@qr_reac_001@@ @@qr_gree_002@@",
            "Keep" + " " * 10_000 + "moving",
        )
        for app_type in (ETS, ATS):
            with self.subTest(app=app_type.__name__), TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))
                matchers = app._matchers
                with patch("apps._scs_truck_simulator.DC_Relay.add") as relay:
                    for message in messages:
                        await matchers.match_line(f"123:03:30.323 : [MP] [Chat] {message}")
                    await matchers.match_line("[MP] [Chat] No timestamp")
                self.assertEqual(relay.call_count, len(messages) + 1)
                for call, text in zip(relay.call_args_list, (*messages, "No timestamp"), strict=True):
                    message = cast(DC_Bound, call.args[0])
                    self.assertIs(message.player, hikari.UNDEFINED)
                    self.assertIsNone(message.player_id)
                    self.assertIsNone(message.notice)
                    event = DC_Relay._event_from_dc_bound(message)
                    self.assertEqual(event.room_id, app.name)
                    self.assertEqual(event.content, text)
                    self.assertIsNone(event.author.id)
                    self.assertEqual(event.author.display_name, "Unknown player")
                    self.assertIsNone(event.author.discord_user_id)

    async def test_quick_replies_are_translated_before_discord_and_web_relay(self) -> None:
        messages = (
            ("@@qr_dire_005@@", "Wrong way!"),
            ("@@qr_conv_002@@", "I'm following!"),
            ("@@qr_soci_001@@", "Let's do this!"),
            ("@@qr_serv_006@@", "Let's stop for fuel."),
            ("@@qr_reac_001@@", "Yes!"),
            ("@@qr_comp_004@@", "Nice truck!"),
            ("@@qr_gree_002@@", "Welcome."),
        )
        for app_type in (ETS, ATS):
            with self.subTest(app=app_type.__name__), TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))
                with patch("apps._scs_truck_simulator.DC_Relay.add") as relay:
                    for token, _ in messages:
                        await app._matchers.match_line(f"12:40:15.351 : [MP] [Chat] {token}")
                self.assertEqual(relay.call_count, len(messages))
                for call, (_, expected) in zip(relay.call_args_list, messages, strict=True):
                    message = cast(DC_Bound, call.args[0])
                    self.assertEqual(message.content, expected)
                    self.assertIs(message.player, hikari.UNDEFINED)
                    self.assertIsNone(message.notice)
                    event = DC_Relay._event_from_dc_bound(message)
                    self.assertEqual(event.content, expected)
                    self.assertIsNone(event.author.id)

    async def test_player_session_chat_suppression_respects_log_timestamps(self) -> None:
        cases: tuple[tuple[str | None, str | None, bool], ...] = (
            (None, None, True),
            ("00:00:00.282", "00:00:00.282", True),
            ("00:00:00.282", "00:00:00.283", True),
            ("00:00:00.282", "00:00:00.532", True),
            ("123:59:59.999", "124:00:00.000", True),
            ("12:40:15.351", "12:40:20.351", False),
            ("00:00:00.282", "00:00:00.533", False),
            ("12:40:15.351", "12:40:15.350", False),
            ("12:40:15.351", None, False),
            (None, "12:40:15.351", False),
        )
        for app_type in (ETS, ATS):
            with TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))
                for action in ("connected", "disconnected"):
                    for chat_timestamp, session_timestamp, suppress_chat in cases:
                        with self.subTest(
                            app=app_type.__name__,
                            action=action,
                            timestamps=(chat_timestamp, session_timestamp),
                        ):
                            lines = (
                                (chat_timestamp, f"[MP] [Chat] Alice {action}"),
                                (session_timestamp, f"[MP] Alice {action}, client_id = 10"),
                            )
                            with patch("apps._scs_truck_simulator.DC_Relay.add") as relay:
                                for timestamp, line in lines:
                                    await app._matchers.match_line(f"{timestamp} : {line}" if timestamp else line)
                            messages = tuple(cast(DC_Bound, call.args[0]) for call in relay.call_args_list)
                            self.assertEqual(len(messages), 1 if suppress_chat else 2)
                            self.assertIsNotNone(messages[-1].notice)
                            if not suppress_chat:
                                self.assertEqual(messages[0].content, f"Alice {action}")
                                self.assertIsNone(messages[0].notice)
                            self.assertIsNone(app._matchers._pending_chat_timestamp)
                            self.assertIsNone(app._matchers._pending_chat_timer)

    async def test_chat_ignores_empty_and_unrelated_lines(self) -> None:
        ignored_lines = (
            "[MP] [Chat] ",
            "[MP] [Chat]    ",
            "[MP] State: running; Time: 1; Players: 1",
            "[other] [MP] [Chat] Not a chat log entry",
        )
        for app_type in (ETS, ATS):
            with self.subTest(app=app_type.__name__), TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))
                matchers = app._matchers
                with patch("apps._scs_truck_simulator.DC_Relay.add") as relay:
                    for line in ignored_lines:
                        await matchers.match_line(line)
                relay.assert_not_called()

    async def test_chat_keeps_session_like_text_without_a_matching_player_event(self) -> None:
        lines = (
            "[MP] [Chat] My headset disconnected",
            "[MP] [Chat] Alice connected",
            "[MP] Bob connected, client_id = 10",
            "[MP] [Chat] Alice disconnected",
            "[MP] Alice connected, client_id = 11",
            "[MP] [Chat] Alice connected",
            "[MP] State: running; Time: 1; Players: 1",
        )
        for app_type in (ETS, ATS):
            with self.subTest(app=app_type.__name__), TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))
                app.cfg.relay_notice_player_session = False
                with patch("apps._scs_truck_simulator.DC_Relay.add") as relay:
                    for line in lines:
                        await app._matchers.match_line(line)
                self.assertEqual(
                    [call.args[0].content for call in relay.call_args_list],
                    ["My headset disconnected", "Alice connected", "Alice disconnected", "Alice connected"],
                )

    async def test_last_session_like_chat_is_delivered_without_waiting_for_another_line(self) -> None:
        for app_type in (ETS, ATS):
            with self.subTest(app=app_type.__name__), TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))
                delivered = asyncio.Event()
                with patch("apps._scs_truck_simulator.DC_Relay.add", side_effect=lambda _: delivered.set()) as relay:
                    await app._matchers.match_line("123:03:30.323 : [MP] [Chat] My headset disconnected")
                    await asyncio.wait_for(delivered.wait(), timeout=1)
                relay.assert_called_once()
                self.assertEqual(relay.call_args.args[0].content, "My headset disconnected")
                self.assertIsNone(app._matchers._pending_chat_timestamp)
                self.assertIsNone(app._matchers._pending_chat_timer)

    async def test_stopping_the_tailer_flushes_pending_chat_once_and_cancels_its_timer(self) -> None:
        for app_type in (ETS, ATS):
            with self.subTest(app=app_type.__name__), TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))
                with patch("apps._scs_truck_simulator.DC_Relay.add") as relay:
                    await app._matchers.match_line("123:03:30.323 : [MP] [Chat] My headset disconnected")
                    await app._stop_tailer()
                    await app._stop_tailer()
                relay.assert_called_once()
                self.assertEqual(relay.call_args.args[0].content, "My headset disconnected")
                self.assertIsNone(app._matchers._pending_chat_timestamp)
                self.assertIsNone(app._matchers._pending_chat_timer)

    async def test_chat_cannot_change_the_detected_version_or_create_player_notices(self) -> None:
        messages = (
            "[MP] Game version: 9.99s",
            "[ufs] Loaded pack set version 9.99.0.1 created at 1749652225",
            "[MP] fake connected, client_id = 10",
            "Hello\u2028[MP] Game version: 9.99s",
        )
        lines = tuple(f"00:03:30.323 : [MP] [Chat] {message}" for message in messages)
        for app_type in (ETS, ATS):
            with self.subTest(app=app_type.__name__), TemporaryDirectory() as tmp:
                app = self._app(app_type, Path(tmp))
                with (
                    patch.object(app, "apply_version") as apply_version,
                    patch("apps._scs_truck_simulator.DC_Relay.add") as relay,
                ):
                    for line in lines:
                        for matcher in app._tail_matchers:
                            await matcher(line)
                apply_version.assert_not_called()
                self.assertEqual(relay.call_count, len(lines))
                self.assertTrue(all(call.args[0].notice is None for call in relay.call_args_list))
                assert app.server_log is not None
                for genuine_version_line, expected_version in (
                    ("", None),
                    ("[MP] Game version: 1.55s\n", AppVersion(main="1.55s")),
                    ("[ufs] Loaded pack set version 1.55.0.3 created at 1749652225\n", AppVersion(main="1.55.0.3")),
                ):
                    app.server_log.write_text(genuine_version_line + "\n".join(lines), encoding="utf-8")
                    self.assertEqual(
                        detect_scs_version(directory=app.directory, server_log=app.server_log, profile=app.profile),
                        expected_version,
                    )


if __name__ == "__main__":
    unittest.main()
