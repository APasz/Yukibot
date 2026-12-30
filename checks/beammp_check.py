import asyncio
import json
import subprocess
import sys
import unittest
import zipfile
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import AsyncMock, Mock, patch

import hikari

from _discord import App_Bound
from apps._config import Mod_Config, ModPlacement, ModType
from apps._tailer import Tailer
from apps.beammp import BeamMP, Matchers, Mod_BeamMP, Players, Receiver


class BeamMpLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.app = object.__new__(BeamMP)
        self.stop_tail = AsyncMock()
        self.terminate = AsyncMock()
        self.drain = AsyncMock()

    def setUp(self) -> None:
        self.app.name = "beammp_test"
        self.app._running = True
        self.app._players = Players(self.app)
        self.app._tail = Mock(spec=Tailer, stop=self.stop_tail)
        self.app._terminate = self.terminate
        self.app._drain_stderr_task = self.drain

    async def test_early_exit_fails_startup_and_retains_exit_code(self) -> None:
        self.app._std_launch = AsyncMock()
        self.app.process = Mock(spec=subprocess.Popen, poll=Mock(return_value=3))
        async with asyncio.timeout(1):
            with self.assertRaisesRegex(RuntimeError, "exited during startup"):
                await self.app.start()
        self.assertEqual(self.app.consume_unexpected_stop_exit_code(), 3)
        self.assertIsNone(self.app.process)
        self.terminate.assert_not_awaited()
        self.assertFalse(self.app.is_started)

    async def test_startup_failure_terminates_before_closing_output(self) -> None:
        self.app._std_launch = AsyncMock()
        self.app._tail_matchers = set()
        self.app.file_stdout = Path("stdout.log")
        self.app.process = Mock(spec=subprocess.Popen, stdout=StringIO(), poll=Mock(return_value=None))
        with patch("apps.beammp.Tailer") as tail:
            tail.return_value = Mock(spec=Tailer, start=AsyncMock(side_effect=OSError("reader failed")), stop=self.stop_tail)
            self.stop_tail.side_effect = self.terminate.assert_awaited_once
            with self.assertRaisesRegex(OSError, "reader failed"):
                await self.app.start()
        self.stop_tail.assert_awaited_once()
        self.assertIsNone(self.app._tail)
        self.assertFalse(self.app.is_started)

    async def test_unexpected_exit_stops_readers_and_resets_player_count(self) -> None:
        self.app.settings = Mock(app=Mock(max_player=8))
        process = Mock(spec=subprocess.Popen, stdin=StringIO(), poll=Mock(return_value=None))
        self.app.process = process
        players = self.app._players
        await players.start()
        task = players._players_task
        assert task is not None
        await players.match_player_count("[CHAT] (2) <Alice> Total Players: 7")
        self.assertIsNone(await self.app.player_count())
        await players.match_player_count("Total Players:             3")
        self.assertEqual(await self.app.player_count(), (3, 8))
        process.poll.return_value = 1
        await self.app.handle_unexpected_stop()
        self.assertTrue(task.done())
        self.stop_tail.assert_awaited_once()
        self.terminate.assert_not_awaited()
        self.assertIsNone(self.app.process)
        self.assertEqual(self.app.consume_unexpected_stop_exit_code(), 1)
        self.assertIsNone(await self.app.player_count())
        await players.start()
        self.assertIsNone(await self.app.player_count())
        await players.stop()

    async def test_stop_sends_exit_and_eof_before_waiting_for_shutdown(self) -> None:
        # Like BeamMP, the child needs EOF to finish its console loop.
        command = "import sys; sys.exit(0 if sys.stdin.read() == 'exit\\n' else 1)"
        self.app.graceful_stop_timeout_seconds = 3
        with subprocess.Popen([sys.executable, "-c", command], stdin=subprocess.PIPE, text=True) as process:
            self.app.process = process
            try:
                self.assertTrue(await self.app.stop())
                self.assertEqual(process.returncode, 0)
            finally:
                if process.poll() is None:
                    process.kill()
        self.terminate.assert_not_awaited()
        self.drain.assert_awaited_once()
        self.stop_tail.assert_awaited_once()
        self.assertIsNone(self.app.process)
        self.assertIsNone(self.app._tail)
        self.assertFalse(self.app.is_started)

    async def test_stop_falls_back_after_timeout_with_readers_active(self) -> None:
        self.app.graceful_stop_timeout_seconds = 4
        wait = Mock(side_effect=subprocess.TimeoutExpired("BeamMP", 4))
        self.app.process = Mock(spec=subprocess.Popen, stdin=Mock(), poll=Mock(return_value=None), wait=wait)
        self.terminate.side_effect = self.stop_tail.assert_not_awaited
        await self.app.stop()
        wait.assert_called_once_with(4)
        self.terminate.assert_awaited_once()
        self.stop_tail.assert_awaited_once()

    async def test_timeout_includes_a_blocked_console(self) -> None:
        self.app.graceful_stop_timeout_seconds = 0.1
        closed = Event()
        stdin = Mock(close=Mock(side_effect=lambda: closed.wait(2)))
        process = Mock(spec=subprocess.Popen, stdin=stdin, poll=Mock(return_value=None))
        self.app.process = process
        self.terminate.side_effect = closed.set
        try:
            await self.app.stop()
            self.terminate.assert_awaited_once()
            process.wait.assert_not_called()
        finally:
            closed.set()

    async def test_stop_handles_console_closing_during_exit(self) -> None:
        stdin = Mock(write=Mock(side_effect=BrokenPipeError))
        for exit_code in (None, 0):
            with self.subTest(exit_code=exit_code):
                self.terminate.reset_mock()
                poll = Mock(side_effect=(None, exit_code))
                self.app.process = Mock(spec=subprocess.Popen, stdin=stdin, poll=poll)
                await self.app.stop()
                if exit_code is None:
                    self.terminate.assert_awaited_once()
                else:
                    self.terminate.assert_not_awaited()
                    self.assertIsNone(self.app.process)

    async def test_kill_skips_console_and_grace_period(self) -> None:
        process = Mock(spec=subprocess.Popen, stdin=Mock())
        self.app.process = process
        await self.app.kill()
        process.stdin.write.assert_not_called()
        process.wait.assert_not_called()
        self.terminate.assert_awaited_once()
        self.stop_tail.assert_awaited_once()


class BeamMpChatTests(unittest.IsolatedAsyncioTestCase):
    async def test_chat_cannot_trigger_player_session_notices(self) -> None:
        app = object.__new__(BeamMP)
        app.friendly = "Beta"
        matcher = Matchers(app)
        line = "[30/12/26 14:58:57] [INFO] Joe is now synced!"
        with (
            patch.object(app, "cfg", Mock(relay_notice_player_session=True), create=True),
            patch("apps.beammp.DC_Relay.add") as add,
            patch("apps.beammp.DC_Bound") as message,
        ):
            await matcher.match_transient("[30/12/26 14:58:57] [CHAT] (0) <Alice> " + line)
            add.assert_not_called()
            await matcher.match_transient(line)
            add.assert_called_once()
            self.assertEqual(message.call_args.args[2], "Joe")

    async def test_multiline_chat_is_one_console_line(self) -> None:
        app = Mock(spec=BeamMP)
        app.process = Mock(stdin=StringIO())
        payload = App_Bound(Mock(spec=hikari.TextableChannel), "hello\r\nworld", "Finch\nA")
        await Receiver(app).send(payload)
        self.assertEqual(app.process.stdin.getvalue(), "say Finch A: hello world\n")

    async def test_chat_skips_the_console_during_shutdown(self) -> None:
        app = object.__new__(BeamMP)
        app.name = "beammp_test"
        stdin = StringIO()
        app.process = Mock(stdin=stdin)
        payload = App_Bound(Mock(spec=hikari.TextableChannel), "hello", "Finch")
        await Receiver(app).send(payload)
        self.assertEqual(stdin.getvalue(), "")


class BeamMpModMetadataTests(unittest.TestCase):
    def test_prefers_package_metadata_for_mod_details(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            filename = "opaque-download-name.zip"
            with zipfile.ZipFile(directory / filename, "w") as archive:
                archive.writestr(
                    "mod_info/ABC123/info.json",
                    json.dumps(
                        {
                            "title": "Repository Vehicle Pack",
                            "version_string": "2.4.1",
                            "resource_url": "https://www.beamng.com/resources/example.1234/",
                        }
                    ),
                )
                archive.writestr(
                    "levels/example/info.json",
                    json.dumps({"title": "Bundled Level", "version": "1.0"}),
                )
            mod = Mod_BeamMP(Mod_Config(name=filename, directory=directory))
            for placement in ModPlacement:
                with self.subTest(placement=placement):
                    mod.cfg.mod_type = ModType.CLIENT if placement is ModPlacement.CLIENT_ONLY else ModType.REGULAR
                    mod.move_to_placement(placement)
                    mod.sync_metadata()
                    self.assertEqual(mod.native_metadata_id(), "ABC123")
                    self.assertEqual(mod.friendly, "Repository Vehicle Pack")
                    self.assertEqual(mod.version, "2.4.1")
                    self.assertEqual(len(mod.cfg.mod_pages), 1)
                    self.assertEqual(mod.cfg.mod_pages[0].url, "https://www.beamng.com/resources/example.1234/")

    def test_uses_single_level_metadata_when_package_metadata_is_absent(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            filename = "download.zip"
            with zipfile.ZipFile(directory / filename, "w") as archive:
                archive.writestr(
                    "levels/coastal_run/info.json",
                    json.dumps({"title": "Coastal Run", "version": "1.7"}),
                )
            mod = Mod_BeamMP(Mod_Config(name=filename, directory=directory))

            mod.sync_metadata()

        self.assertEqual(mod.friendly, "Coastal Run")
        self.assertEqual(mod.version, "1.7")

    def test_multiple_content_entries_fall_back_to_filename(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            filename = "mixed-content_3.2.0.zip"
            with zipfile.ZipFile(directory / filename, "w") as archive:
                archive.writestr("levels/first/info.json", json.dumps({"title": "First"}))
                archive.writestr("vehicles/second/info.json", json.dumps({"Name": "Second"}))
            mod = Mod_BeamMP(Mod_Config(name=filename, directory=directory))

            mod.sync_metadata()

        self.assertEqual(mod.friendly, "Mixed Content 3.2.0")
        self.assertEqual(mod.version, "3.2.0")


if __name__ == "__main__":
    unittest.main()
