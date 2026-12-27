import asyncio
import contextlib
import enum
import inspect
import logging
import os
from asyncio import StreamReader
from collections import deque
from collections.abc import Awaitable, Callable
from io import BufferedIOBase, TextIOBase
from itertools import islice
from pathlib import Path
from typing import IO

import config
from _async_utils import run_blocking, run_blocking_owned

log = logging.getLogger(__name__)

type AppAliveResult = bool | asyncio.Event | Awaitable[bool | asyncio.Event]
type _Reader = StreamReader | TextIOBase | BufferedIOBase
type TailPointer = Path | _Reader | IO[str] | IO[bytes]


class TailReaderKind(enum.StrEnum):
    PATH = "path"
    STREAM = "stream"
    TEXT = "text"
    BINARY = "binary"


class Tailer:
    _TASK_STOP_TIMEOUT_SECONDS = 1.0
    _HISTORY_LIMIT = 5_000

    def __init__(
        self,
        app_alive: Callable[[], AppAliveResult],
        pointer: TailPointer,
        output: Path | None = None,
        *,
        event_stream: bool = False,
    ) -> None:
        if not callable(app_alive):
            raise TypeError("Tailer.app_alive must be a callable that returns a bool | Awaitable[bool] | Event")  # pyright: ignore[reportUnreachable]
        self.app_alive = app_alive
        if event_stream and (not isinstance(pointer, Path) or output is not None):
            raise ValueError("Event streams require a file path and cannot be copied to a log.")
        self._event_stream = event_stream

        if isinstance(pointer, Path):
            self._pointer_kind = TailReaderKind.PATH
        elif isinstance(pointer, StreamReader):
            self._pointer_kind = TailReaderKind.STREAM
        elif isinstance(pointer, TextIOBase):
            self._pointer_kind = TailReaderKind.TEXT
        elif isinstance(pointer, BufferedIOBase):
            self._pointer_kind = TailReaderKind.BINARY
        else:
            raise TypeError(f"Unsupported tail pointer: {type(pointer)!r}")

        self._pointer: Path | _Reader = pointer
        self.reader: TextIOBase | None = None
        self.output = output
        self._read_task: asyncio.Task[None] | None = None
        self._matchers: dict[str, Callable[[str], Awaitable[None]]] = {}
        self._log = deque[str](maxlen=self._HISTORY_LIMIT)
        self._running = False

    async def _resolve_app_alive(self) -> bool | asyncio.Event:
        result = self.app_alive()
        if inspect.isawaitable(result):
            return await result
        return result

    async def start(
        self,
        matchers: set[Callable[[str], Awaitable[None]]],
        *,
        wait_for_app: bool = True,
    ) -> None:
        log.info(f"{__name__}.start")
        for matcher in matchers:
            self.register_matcher(matcher)
        if self.is_running:
            return
        self._log.clear()
        self._close_path_reader()

        while True:
            ready = await self._resolve_app_alive()
            if ready is True or (isinstance(ready, asyncio.Event) and ready.is_set()):
                break
            if not wait_for_app:
                raise RuntimeError("Cannot start a tailer for an inactive app.")
            if isinstance(ready, asyncio.Event):
                await ready.wait()
                break
            await asyncio.sleep(1)

        if not self._read_task or self._read_task.done():
            self._read_task = asyncio.create_task(self._reader_loop())
        self._running = True

    async def stop(self) -> None:
        log.info(f"{__name__}.stop")
        await self._stop_reader()
        self._read_task = None
        self._running = False
        self._close_path_reader()

    @property
    def is_running(self) -> bool:
        return self._running and self._read_task is not None and not self._read_task.done()

    async def replace_stream_reader(self, reader: StreamReader) -> None:
        """Rebind a stream tail without losing cached lines or truncating its output."""
        if self._pointer_kind is not TailReaderKind.STREAM:
            raise TypeError("Only stream tailers can replace their reader.")
        if reader is self._pointer and self.is_running:
            return
        await self._stop_reader()
        self._pointer = reader
        if self._running:
            self._read_task = asyncio.create_task(self._reader_loop(append_output=True))

    def recent_lines(self, count: int = 50) -> list[str]:
        latest = list(islice(reversed(self._log), count))
        latest.reverse()
        return latest

    def specific_lines(self, start: int = 0, end: int = 50) -> list[str]:
        bounds = slice(max(0, start), end).indices(len(self._log))
        return list(islice(self._log, *bounds))

    def _close_path_reader(self) -> None:
        # Only path readers belong to us. Cancelling a worker's readline does not
        # release a borrowed pipe's lock, so closing it here can freeze the loop.
        if self.reader is not None:
            with contextlib.suppress(OSError, ValueError):
                self.reader.close()
            self.reader = None

    def _refresh_path_reader_if_needed(self) -> None:
        if self.reader is None or not isinstance(self._pointer, Path):
            return
        try:
            path_stat = self._pointer.stat()
            reader_stat = os.fstat(self.reader.fileno())
            reader_position = self.reader.tell()
        except (OSError, ValueError):
            return

        path_replaced = (reader_stat.st_dev, reader_stat.st_ino) != (path_stat.st_dev, path_stat.st_ino)
        path_truncated = reader_position > path_stat.st_size
        if not path_replaced and not path_truncated:
            return

        log.info(
            "Tailer reopening path after file change: path=%s replaced=%s truncated=%s",
            self._pointer,
            path_replaced,
            path_truncated,
        )
        self._close_path_reader()

    async def _stop_reader(self) -> None:
        task = self._read_task
        if task is None or task.done():
            return
        task_loop = task.get_loop()
        if task_loop.is_closed():
            log.warning("Tailer reader loop already closed before cancellation.")
            return
        async with asyncio.timeout(self._TASK_STOP_TIMEOUT_SECONDS):
            if task_loop is asyncio.get_running_loop():
                task.cancel()
                await asyncio.wait((task,))
            else:
                task_loop.call_soon_threadsafe(task.cancel)
                while not task.done():
                    await asyncio.sleep(0.05)

    def _get_reader(self) -> _Reader | None:
        if not isinstance(self._pointer, Path):
            return self._pointer
        if self.reader is None:
            try:
                self.reader = self._pointer.open("r", encoding=config.STR_ENCODE, errors="replace")
            except OSError as exc:
                log.debug("Tailer failed to open path %s: %s", self._pointer, exc)
        return self.reader

    @staticmethod
    def _read_event(reader: TextIOBase) -> str:
        """An append can span writes, even through a UTF-8 character. Wait for the line terminator."""
        position = reader.tell()
        line = reader.readline()
        if line and not line.endswith("\n"):
            reader.seek(position)
            return ""
        return line

    async def _reader_loop(self, *, append_output: bool = False) -> None:
        stdout: TextIOBase | None = None
        if self.output is not None:
            self.output.parent.mkdir(parents=True, exist_ok=True)
            stdout = self.output.open("a" if append_output else "w", encoding=config.STR_ENCODE, buffering=1)
        try:
            while True:
                reader = self._get_reader()
                if reader is None:
                    await asyncio.sleep(0.1)
                    continue
                if isinstance(reader, StreamReader):
                    # Buffered asyncio streams can return many lines without yielding.
                    await asyncio.sleep(0)
                    line = (await reader.readline()).decode(config.STR_ENCODE, "replace")
                elif isinstance(reader, BufferedIOBase):
                    line = (await run_blocking(reader.readline)).decode(config.STR_ENCODE, "replace")
                elif self._event_stream:
                    line = await run_blocking_owned(self._read_event, reader)
                elif reader is self.reader:
                    line = await run_blocking_owned(reader.readline)
                else:
                    line = await run_blocking(reader.readline)

                if not line:
                    self._refresh_path_reader_if_needed()
                    await asyncio.sleep(0.1)
                    continue

                line = line.strip(" \r\n\t")
                if not self._event_stream:
                    if not config.SILENT_DEBUG:
                        log.debug("Tailer line: %r", line)
                    self._log.append(line)

                if stdout is not None:
                    stdout.write(f"{line}\n")

                for func, matcher in self._matchers.items():
                    if not config.SILENT_DEBUG:
                        log.debug("Running matcher: %s", func)
                    try:
                        await matcher(line)
                    except Exception as exc:
                        if not self._event_stream:
                            raise
                        # A failed handler must not stop later events or log private payloads.
                        log.error("Event handler failed: matcher=%s error=%s", func, type(exc).__name__)

        except Exception:
            log.exception("Error in Tailer reader loop")
        finally:
            self._close_path_reader()
            if stdout is not None:
                stdout.close()

    @property
    def reader_type(self) -> str:
        return self._pointer_kind.value

    def register_matcher(self, func: Callable[[str], Awaitable[None]]) -> None:
        name = f"{func.__module__}.{func.__qualname__}"
        if self._matchers.get(name) == func:
            return
        if name in self._matchers:
            log.warning(f"Matcher {name} already registered — overwriting")
        # Keep the current dispatch stable across awaits without copying on every line.
        self._matchers = self._matchers | {name: func}

    def unregister_matcher(self, func: Callable[[str], Awaitable[None]]) -> None:
        name = f"{func.__module__}.{func.__qualname__}"
        if name in self._matchers:
            self._matchers = {key: matcher for key, matcher in self._matchers.items() if key != name}
            log.debug("Matcher %s deregistered", name)


# AiviA APasz
