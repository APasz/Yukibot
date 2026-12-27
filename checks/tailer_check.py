from __future__ import annotations

import asyncio
import contextlib
import io
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from apps._tailer import Tailer


class TailerTests(unittest.IsolatedAsyncioTestCase):
    async def test_stop_only_closes_readers_opened_by_the_tailer(self) -> None:
        for stream in (io.StringIO(), io.BytesIO()):
            with self.subTest(stream=type(stream)), stream:
                tailer = Tailer(lambda: True, stream)
                self.assertIs(tailer._get_reader(), stream)
                await tailer.stop()
                self.assertFalse(stream.closed)

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "server.log"
            path.touch()
            tailer = Tailer(lambda: True, path)
            reader = tailer._get_reader()
            assert isinstance(reader, io.TextIOBase)
            await tailer.stop()
            self.assertTrue(reader.closed)

    async def test_start_can_reject_an_inactive_app_without_waiting(self) -> None:
        for alive in (False, asyncio.Event()):
            with self.subTest(alive=alive):
                tailer = Tailer(lambda: alive, io.StringIO())
                with self.assertRaisesRegex(RuntimeError, "inactive app"):
                    await asyncio.wait_for(tailer.start(set(), wait_for_app=False), timeout=1)
                self.assertIsNone(tailer._read_task)

    async def test_default_start_still_waits_for_the_app_ready_event(self) -> None:
        ready = asyncio.Event()
        tailer = Tailer(lambda: ready, io.StringIO())
        start = asyncio.create_task(tailer.start(set()))
        try:
            await asyncio.sleep(0)
            self.assertFalse(start.done())
            ready.set()
            await asyncio.wait_for(start, timeout=1)
            self.assertTrue(tailer.is_running)
        finally:
            start.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await start
            await tailer.stop()

    async def test_burst_keeps_only_the_latest_lines_in_order(self) -> None:
        reader = asyncio.StreamReader()
        tailer = Tailer(lambda: True, reader)
        total = tailer._HISTORY_LIMIT + 2
        done = asyncio.Event()

        async def match(line: str) -> None:
            if line == str(total - 1):
                done.set()

        reader.feed_data("".join(f"{index}\n" for index in range(total)).encode())
        await tailer.start({match})
        try:
            await asyncio.wait_for(done.wait(), timeout=5)
            self.assertEqual(tailer.specific_lines(0, 2), ["2", "3"])
            self.assertEqual(tailer.recent_lines(2), [str(total - 2), str(total - 1)])
            self.assertEqual(tailer.recent_lines(0), [])
            self.assertEqual(len(tailer.specific_lines(0, -1)), tailer._HISTORY_LIMIT - 1)
        finally:
            await tailer.stop()

    async def test_replacing_stream_reader_preserves_output_and_cached_lines(self) -> None:
        with TemporaryDirectory() as tmp:
            output = Path(tmp) / "stdout.log"
            first = asyncio.StreamReader()
            second = asyncio.StreamReader()
            lines: list[str] = []

            async def match(line: str) -> None:
                lines.append(line)

            tailer = Tailer(lambda: True, first, output)
            try:
                await tailer.start({match})
                first.feed_data(b"before reconnect\n")
                await self._wait_for_lines(lines, expected_count=1)
                await tailer.replace_stream_reader(second)
                first.feed_data(b"obsolete reader\n")
                second.feed_data(b"after reconnect\n")
                await self._wait_for_lines(lines, expected_count=2)
                task = tailer._read_task
                await tailer.replace_stream_reader(second)
                self.assertIs(tailer._read_task, task)

                assert task is not None
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
                self.assertFalse(tailer.is_running)
                await tailer.replace_stream_reader(second)
                second.feed_data(b"after recovery\n")
                await self._wait_for_lines(lines, expected_count=3)
                self.assertTrue(tailer.is_running)
                self.assertEqual(tailer.recent_lines(), lines)
                self.assertEqual(output.read_text(), "before reconnect\nafter reconnect\nafter recovery\n")
            finally:
                await tailer.stop()
            self.assertFalse(tailer.is_running)

    async def test_event_stream_dispatches_complete_records_without_log_history(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.ndjson"
            record = '{"name":"雪"}'
            encoded = record.encode()
            split = encoded.index("雪".encode()) + 1
            path.write_bytes(b"{}\n" + encoded[:split])
            lines: list[str] = []

            async def match(line: str) -> None:
                lines.append(line)

            tailer = Tailer(lambda: True, path, event_stream=True)
            try:
                await tailer.start({match})
                await self._wait_for_lines(lines, expected_count=1)
                await asyncio.sleep(0.15)
                self.assertEqual(lines, ["{}"])
                with path.open("ab") as stream:
                    stream.write(encoded[split:] + b"\n")
                await self._wait_for_lines(lines, expected_count=2)
                self.assertEqual(lines, ["{}", record])
                self.assertEqual(tailer.recent_lines(), [])
            finally:
                await tailer.stop()

    async def test_matcher_changes_apply_to_the_next_record_without_replaying_events(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.ndjson"
            path.write_text("one\ntwo\n", encoding="utf-8")
            tailer = Tailer(lambda: True, path, event_stream=True)
            lines: list[str] = []

            async def first(line: str) -> None:
                lines.append(f"first {line}")
                tailer.unregister_matcher(first)
                tailer.register_matcher(rest)

            async def rest(line: str) -> None:
                lines.append(f"rest {line}")

            try:
                await tailer.start({first})
                await self._wait_for_lines(lines, expected_count=2)
                await tailer.start({rest})
                with path.open("a", encoding="utf-8") as stream:
                    stream.write("three\n")
                await self._wait_for_lines(lines, expected_count=3)
                self.assertEqual(lines, ["first one", "rest two", "rest three"])
            finally:
                await tailer.stop()

    async def test_live_path_reader_follows_rotation_and_truncation(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "server.log"
            path.write_text("before rotation\n", encoding="utf-8")
            tailer = Tailer(lambda: True, path)
            lines: list[str] = []

            async def match(line: str) -> None:
                lines.append(line)

            await tailer.start({match})
            try:
                await self._wait_for_lines(lines, expected_count=1)
                path.rename(path.with_suffix(".old"))
                path.write_text("after rotation\n", encoding="utf-8")
                await self._wait_for_lines(lines, expected_count=2)
                path.write_text("short\n", encoding="utf-8")
                await self._wait_for_lines(lines, expected_count=3)
                self.assertEqual(lines, ["before rotation", "after rotation", "short"])
            finally:
                await tailer.stop()

    async def test_restarting_path_tailer_reopens_file_from_start(self) -> None:
        with TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "server.log"
            log_path.write_text("first\n", encoding="utf-8")

            first_lines: list[str] = []

            async def first_matcher(line: str) -> None:
                first_lines.append(line)

            first_tailer = Tailer(lambda: True, log_path)
            await first_tailer.start({first_matcher})
            await self._wait_for_lines(first_lines, expected_count=1)
            await first_tailer.stop()

            log_path.write_text("second\n", encoding="utf-8")
            second_lines: list[str] = []

            async def second_matcher(line: str) -> None:
                second_lines.append(line)

            second_tailer = Tailer(lambda: True, log_path)
            self.assertIsNot(first_tailer, second_tailer)

            await second_tailer.start({second_matcher})
            await self._wait_for_lines(second_lines, expected_count=1)
            await second_tailer.stop()

        self.assertEqual(first_lines, ["first"])
        self.assertEqual(second_lines, ["second"])

    async def test_bad_event_does_not_stop_following_events_or_log_the_payload(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.ndjson"
            path.write_text('{"private":true}\n{"ok":true}\n', encoding="utf-8")
            lines: list[str] = []

            async def match(line: str) -> None:
                if "private" in line:
                    raise ValueError(line)
                lines.append(line)

            tailer = Tailer(lambda: True, path, event_stream=True)
            with self.assertLogs("apps._tailer", level="ERROR") as captured:
                try:
                    await tailer.start({match})
                    await self._wait_for_lines(lines, expected_count=1)
                    self.assertTrue(tailer.is_running)
                finally:
                    await tailer.stop()
            self.assertEqual(lines, ['{"ok":true}'])
            self.assertNotIn("private", " ".join(captured.output))
            self.assertIn("ValueError", " ".join(captured.output))

    def test_stop_cancels_foreign_loop_tasks_without_cross_loop_await(self) -> None:
        with TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "server.log"
            log_path.write_text("", encoding="utf-8")

            tailer_ready = threading.Event()
            tailer_holder: dict[str, Tailer] = {}

            def run_tailer_loop() -> None:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)

                async def run_tailer() -> None:
                    tailer = Tailer(lambda: True, log_path)
                    tailer_holder["tailer"] = tailer
                    await tailer.start(set())
                    reader = tailer._read_task
                    assert reader is not None
                    tailer_ready.set()
                    await reader

                try:
                    loop.run_until_complete(run_tailer())
                except asyncio.CancelledError:
                    pass
                finally:
                    loop.close()

            thread = threading.Thread(target=run_tailer_loop)
            thread.start()
            self.assertTrue(tailer_ready.wait(timeout=1.0))

            tailer = tailer_holder["tailer"]
            asyncio.run(tailer.stop())

            thread.join(timeout=1.0)
            self.assertFalse(thread.is_alive())

    @staticmethod
    async def _wait_for_lines(lines: list[str], *, expected_count: int, timeout_seconds: float = 2.0) -> None:
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        while len(lines) < expected_count and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.05)
        if len(lines) < expected_count:
            raise AssertionError(f"Expected {expected_count} tailed lines, received {len(lines)}: {lines}")


if __name__ == "__main__":
    unittest.main()
