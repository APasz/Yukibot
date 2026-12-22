from __future__ import annotations

import errno
import io
import os
import re
import select
import signal
import struct
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent, indent
from threading import Thread
from typing import Literal
from unittest.mock import patch

import rupdater


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True

    def fileno(self) -> int:
        return 1


@patch.dict(os.environ, TERM="xterm-256color")
class RupdaterStatusTests(unittest.TestCase):
    def test_slow_warning_is_logged_once_per_stage_without_escape_sequences(self) -> None:
        terminal = io.StringIO()
        with patch.object(time, "monotonic", return_value=100) as clock:
            status = rupdater._UpdaterStatus(terminal)
            status.set_stage(rupdater.UpdateStage.RESTART, "wakusei")
            with self.assertLogs(rupdater.log, level="WARNING") as messages:
                clock.return_value = 121
                status._render()
                status._render()
            self.assertEqual(len(messages.output), 1)
            self.assertIn("waiting for the restart command", messages.output[0])
            self.assertEqual(terminal.getvalue().count("taking longer than usual"), 1)
            self.assertNotIn("\x1b", terminal.getvalue())

            status.set_stage(rupdater.UpdateStage.RESTART, "kousei")
            clock.return_value = 142
            with self.assertLogs(rupdater.log, level="WARNING") as messages:
                status._render()
            self.assertIn("kousei", messages.output[0])

    def test_footer_keeps_elapsed_time_and_slow_indicator_on_narrow_terminals(self) -> None:
        terminal = _Terminal()
        with (
            redirect_stderr(_Terminal()),
            patch.object(os, "get_terminal_size", return_value=os.terminal_size((42, 12))),
            patch.object(time, "monotonic", return_value=100) as clock,
        ):
            status = rupdater._UpdaterStatus(terminal)
            status.set_stage(rupdater.UpdateStage.RESTART, "wakusei (1/3)")
            clock.return_value = 132
            with self.assertLogs(rupdater.log, level="WARNING"):
                status._render()
            text = list(re.finditer(r"\x1b\[33m([^\x1b]+)", terminal.getvalue()))[-1].group(1)
            self.assertLessEqual(len(text), 41)
            self.assertIn("SLOW", text)
            self.assertTrue(text.endswith("32s"))
            self.assertIn("\x1b[1;11r", terminal.getvalue())
            self.assertIn("\x1b[12;1H", terminal.getvalue())
            status.__exit__(None, None, None)
            self.assertTrue(terminal.getvalue().endswith("\x1b[r\x1b8"))

    def test_footer_is_suspended_while_waiting_for_release_input(self) -> None:
        terminal = _Terminal()
        with (
            redirect_stderr(_Terminal()),
            patch.object(os, "get_terminal_size", return_value=os.terminal_size((100, 24))),
            patch.object(time, "monotonic", return_value=100) as clock,
        ):
            status = rupdater._UpdaterStatus(terminal)
            status.set_stage(rupdater.UpdateStage.RELEASE_MESSAGE)
            before = terminal.getvalue()
            self.assertEqual(before, "")
            clock.return_value = 10000
            with patch.object(rupdater.log, "warning") as warning:
                status._render()
            self.assertEqual(terminal.getvalue(), before)
            warning.assert_not_called()
            status.__exit__(None, None, None)

    def test_minimizing_terminal_restores_scroll_region_until_it_can_fit_the_footer(self) -> None:
        terminal = _Terminal()
        with (
            redirect_stderr(_Terminal()),
            patch.object(os, "get_terminal_size", return_value=os.terminal_size((80, 24))) as size,
        ):
            status = rupdater._UpdaterStatus(terminal)
            status.set_stage(rupdater.UpdateStage.TRANSFER, "wakusei")
            size.return_value = os.terminal_size((80, 2))
            status._render()
            self.assertTrue(terminal.getvalue().endswith("\x1b[r\x1b8"))
            size.return_value = os.terminal_size((80, 20))
            status._render()
            self.assertIn("\x1b[1;19r", terminal.getvalue())
            status.__exit__(None, None, None)

    def test_resize_finishes_partial_output_and_scrolls_a_fresh_line(self) -> None:
        terminal = _Terminal()
        with (
            redirect_stderr(_Terminal()),
            patch.object(os, "get_terminal_size", return_value=os.terminal_size((80, 24))) as size,
        ):
            status = rupdater._UpdaterStatus(terminal)
            status.set_stage(rupdater.UpdateStage.TRANSFER)
            status.write(terminal, "Partial output")
            offset = terminal.tell()
            size.return_value = os.terminal_size((80, 30))
            status._render()
            resize_output = terminal.getvalue()[offset:]
            self.assertTrue(resize_output.startswith("\n"))
            self.assertIn("\x1b[1;29r\x1b[29;1H\n", resize_output)
            status.__exit__(None, None, None)

    def test_interrupted_start_stops_refresh_before_restoring_the_terminal(self) -> None:
        terminal = _Terminal()
        start = Thread.start

        def interrupted_start(thread: Thread) -> None:
            start(thread)
            raise KeyboardInterrupt

        with (
            redirect_stderr(_Terminal()),
            patch.object(os, "get_terminal_size", return_value=os.terminal_size((80, 24))),
            patch.object(Thread, "start", interrupted_start),
        ):
            status = rupdater._UpdaterStatus(terminal)
            try:
                with self.assertRaises(KeyboardInterrupt):
                    status.__enter__()
                assert status._thread is not None
                self.assertFalse(status._thread.is_alive())
                self.assertTrue(terminal.getvalue().endswith("\x1b[r\x1b8"))
            finally:
                status.__exit__(None, None, None)

    def test_status_failure_keeps_stderr_available_for_diagnostics(self) -> None:
        stdout, stderr = io.StringIO(), io.StringIO()
        status = rupdater._UpdaterStatus(stdout)
        status._render_error = OSError("status display unavailable")
        with self.assertRaisesRegex(OSError, "status display unavailable"):
            status.write(stdout, "Regular output")
        status.write(stderr, "Error details")
        self.assertEqual(stderr.getvalue(), "Error details")

    def test_redraw_waits_for_a_complete_output_line(self) -> None:
        terminal = _Terminal()
        with (
            redirect_stderr(_Terminal()),
            patch.object(os, "get_terminal_size", return_value=os.terminal_size((60, 10))),
        ):
            status = rupdater._UpdaterStatus(terminal)
            status.set_stage(rupdater.UpdateStage.TRANSFER)
            status.write(terminal, "x" * 60)
            offset = terminal.tell()
            status._render()
            self.assertEqual(terminal.getvalue()[offset:], "")
            status.write(terminal, "YZ\n")
            status._render()
            self.assertIn("\x1b[10;1H", terminal.getvalue()[offset:])
            status.__exit__(None, None, None)

    def test_slow_warning_remains_visible_after_partial_output(self) -> None:
        terminal = _Terminal()
        with (
            redirect_stderr(_Terminal()),
            patch.object(os, "get_terminal_size", return_value=os.terminal_size((80, 24))),
            patch.object(time, "monotonic", return_value=100) as clock,
        ):
            status = rupdater._UpdaterStatus(terminal)
            status.set_stage(rupdater.UpdateStage.RESTART, "wakusei")
            status.write(terminal, "Stopping apps...")
            offset = terminal.tell()
            clock.return_value = 121
            with self.assertLogs(rupdater.log, level="WARNING"):
                status._render()
            self.assertTrue(terminal.getvalue()[offset:].startswith("\n"))
            self.assertIn("SLOW", terminal.getvalue()[offset:])
            status.__exit__(None, None, None)

    def test_status_control_sequences_do_not_enter_the_log(self) -> None:
        terminal = _Terminal()
        with TemporaryDirectory() as directory:
            root = Path(directory)

            def update() -> int:
                rupdater._set_stage(rupdater.UpdateStage.TRANSFER, "wakusei (1/3)")
                print("Ordinary output")
                print("Diagnostic output", file=sys.stderr)
                rupdater._report_command(["ssh", "example.invalid", "true"])
                return 0

            with (
                patch.object(rupdater, "REPO_ROOT", root),
                patch.object(rupdater, "main", side_effect=update),
                patch.object(os, "get_terminal_size", return_value=os.terminal_size((100, 24))),
                redirect_stdout(terminal), redirect_stderr(terminal),
            ):
                self.assertEqual(rupdater.run_logged(), 0)
            log_text = (root / rupdater.UPDATER_LOG_RELATIVE_PATH).read_text()
            self.assertIn("Stage: wakusei (1/3): Transferring files", log_text)
            self.assertIn("Ordinary output", log_text)
            self.assertIn("Diagnostic output", log_text)
            self.assertIn("ssh example.invalid true", log_text)
            self.assertNotIn("ssh example.invalid true", terminal.getvalue())
            self.assertIn("\x1b[24;1H", terminal.getvalue())
            self.assertNotIn("\x1b", log_text)
            self.assertNotIn(rupdater.STATUS_SPINNER[0], log_text)


@unittest.skipUnless(os.name == "posix", "Requires a POSIX pseudo-terminal")
class RupdaterPtyTests(unittest.TestCase):
    def _run_in_terminal(
        self, update: str, *, action: Literal["resize", "prompt", "interrupt", "observe"] = "resize",
    ) -> tuple[str, str, int]:
        import fcntl
        import pty
        import termios

        with TemporaryDirectory() as directory:
            master, slave = pty.openpty()
            process: subprocess.Popen[bytes] | None = None
            try:
                fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 100, 0, 0))
                script = dedent("""\
                    import sys
                    from pathlib import Path
                    from unittest.mock import patch
                    import rupdater
                """) + "\ndef update():\n" + indent(dedent(update), "    ") + "\n" + dedent("""\
                    with (
                        patch.object(rupdater, "REPO_ROOT", Path(sys.argv[1])),
                        patch.object(rupdater, "main", side_effect=update),
                        patch.object(rupdater.UpdateStage.RESTART, "slow_after", 0),
                    ):
                        sys.exit(rupdater.run_logged())
                """)
                process = subprocess.Popen(
                    [sys.executable, "-c", script, directory],
                    cwd=rupdater.REPO_ROOT, stdin=slave, stdout=slave, stderr=slave,
                    env={**os.environ, "TERM": "xterm-256color"}, start_new_session=True,
                )
                os.close(slave)
                slave = -1
                # A full test run can allocate a PTY above select()'s descriptor limit.
                poller = select.poll()
                poller.register(master, select.POLLIN)
                output = bytearray()
                deadline = time.monotonic() + 8
                acted = False
                resized = False
                while True:
                    if time.monotonic() > deadline:
                        self.fail(f"Terminal probe timed out: {output.decode(errors='replace')}")
                    if not poller.poll(100):
                        continue
                    try:
                        chunk = os.read(master, 65536)
                    except OSError as error:
                        if error.errno == errno.EIO:
                            break
                        raise
                    if not chunk:
                        break
                    output.extend(chunk)
                    marker = b"Release commit message: " if action == "prompt" else b"quiet command started"
                    if marker in output and not acted:
                        if action == "prompt":
                            os.write(master, b"Release terminal status\n")
                        elif action == "interrupt":
                            process.send_signal(signal.SIGINT)
                        elif action == "resize":
                            fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 12, 60, 0, 0))
                            resized = True
                        acted = True
                return_code = process.wait(timeout=2)
                text = output.decode("utf-8", errors="replace")
                self.assertTrue(acted, text)
                if resized:
                    self.assertIn("\x1b[1;11r", text)
                    self.assertIn("\x1b[12;1H", text)
                return text, (Path(directory) / rupdater.UPDATER_LOG_RELATIVE_PATH).read_text(), return_code
            finally:
                if process is not None and process.poll() is None:
                    process.send_signal(signal.SIGINT)
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                os.close(master)
                if slave >= 0:
                    os.close(slave)

    def test_spinner_updates_during_quiet_command_and_follows_terminal_resize(self) -> None:
        output, log_text, code = self._run_in_terminal("""
            rupdater._set_stage(rupdater.UpdateStage.RESTART, "wakusei (1/3)")
            rupdater.run_checked([sys.executable, "-c", "import time; print('quiet command started', flush=True); time.sleep(1.2); print('command finished')"], password=None)
            return 0
        """)
        self.assertEqual(code, 0, output)
        self.assertIn("command finished", output)
        self.assertIn("SLOW", output)
        self.assertGreater(sum(output.count(frame) for frame in rupdater.STATUS_SPINNER), 6)
        self.assertIn("\x1b[r\x1b8", output)
        self.assertEqual(log_text.count("taking longer than usual"), 1)
        self.assertNotIn("\x1b", log_text)

    def test_release_message_input_remains_usable(self) -> None:
        output, log_text, code = self._run_in_terminal("""
            assert rupdater.prompt_release_message() == "Release terminal status"
            return 0
        """, action="prompt")
        self.assertEqual(code, 0, output)
        self.assertIn("Stage: Waiting for release message", log_text)
        self.assertIn("\x1b[r\x1b8Release commit message: ", output)
        self.assertIn("Release commit message:", log_text)
        self.assertIn("\x1b[r\x1b8", output)

    def test_interrupt_restores_the_terminal_and_stops_the_command(self) -> None:
        output, log_text, code = self._run_in_terminal("""
            rupdater._set_stage(rupdater.UpdateStage.RESTART, "wakusei")
            rupdater.run_checked([sys.executable, "-c", "import time; print('quiet command started', flush=True); time.sleep(30)"], password=None)
            return 0
        """, action="interrupt")
        self.assertEqual(code, 130, output)
        self.assertIn("Updater interrupted", log_text)
        self.assertIn("\x1b[r\x1b8", output)

    def test_failure_restores_the_terminal_and_keeps_the_traceback(self) -> None:
        output, log_text, code = self._run_in_terminal("""
            print("quiet command started")
            raise RuntimeError("Deployment failed")
        """, action="observe")
        self.assertEqual(code, 1, output)
        self.assertIn("RuntimeError: Deployment failed", log_text)
        self.assertIn("Updater failed (exit status 1)", output)
        self.assertIn("\x1b[r\x1b8", output)


if __name__ == "__main__":
    unittest.main()
