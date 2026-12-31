from __future__ import annotations

import json
import logging
import os
import stat
import traceback
import uuid
from contextlib import nullcontext, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO, Final, Self

from file_locking import exclusive_file_lock
from host_platform import IS_WINDOWS

LOG_SESSION_COUNT: Final[int] = 3
LOG_SESSION_ID: Final[str] = uuid.uuid4().hex


@dataclass(frozen=True, slots=True)
class LogTail:
    lines: tuple[str, ...]
    truncated: bool

    @classmethod
    def from_bytes(cls, data: bytes, *, max_lines: int, truncated: bool) -> Self:
        # Split physical lines before decoding. JSON strings may contain Unicode line separators.
        lines = data.splitlines()
        return cls(
            lines=tuple(line.decode("utf-8", errors="replace") for line in lines[-max_lines:]),
            truncated=truncated or len(lines) > max_lines,
        )


def read_log_tail(
    path: Path | BinaryIO, *, max_lines: int, max_bytes: int | None = None, end: int | None = None,
) -> LogTail:
    """Read backwards from EOF or a snapshot boundary, leaving borrowed handles open."""
    if max_lines < 1:
        raise ValueError("Log tail line limit must be at least 1.")
    if max_bytes is not None and max_bytes < 1:
        raise ValueError("Log tail byte limit must be at least 1.")
    if end is not None and end < 0:
        raise ValueError("Log tail end must not be negative.")
    source = path.open("rb") if isinstance(path, Path) else nullcontext(path)
    with source as handle:
        position = handle.seek(0, os.SEEK_END) if end is None else end
        start = max(0, position - max_bytes) if max_bytes is not None else 0
        chunks: list[bytes] = []
        newline_count = 0
        while position > start and newline_count <= max_lines:
            read_size = min(8192, position - start)
            position -= read_size
            handle.seek(position)
            chunk = handle.read(read_size)
            if end is not None and len(chunk) != read_size:
                raise OSError("The log was truncated while reading the snapshot.")
            if not chunk:
                break
            chunks.append(chunk)
            newline_count += chunk.count(b"\n")

    return LogTail.from_bytes(b"".join(reversed(chunks)), max_lines=max_lines, truncated=position > 0)


class HumanLogFormatter(logging.Formatter):
    """Format operator logs while omitting tracebacks explicitly marked as routine."""

    _SUPPRESS_TRACEBACK_ATTRIBUTE: Final[str] = "_yukibot_suppress_traceback"

    def format(self, record: logging.LogRecord) -> str:
        if not getattr(record, self._SUPPRESS_TRACEBACK_ATTRIBUTE, False):
            return super().format(record)

        original_exc_info = record.exc_info
        original_exc_text = record.exc_text
        record.exc_info = None
        record.exc_text = None
        try:
            return super().format(record)
        finally:
            record.exc_info = original_exc_info
            record.exc_text = original_exc_text


class SessionRotatingFileHandler(logging.FileHandler):
    """Keep the current session log and a fixed number of prior sessions."""

    _closed: bool = False  # Set by logging.Handler.close().

    def __init__(
        self,
        filename: str | os.PathLike[str],
        mode: str = "w",
        encoding: str | None = None,
        delay: bool = False,
        errors: str | None = None,
        session_count: int = LOG_SESSION_COUNT,
        legacy_path: str | os.PathLike[str] | None = None,
        current_link_path: str | os.PathLike[str] | None = None,
    ) -> None:
        if mode != "w":
            raise ValueError("SessionRotatingFileHandler only supports write mode.")
        if session_count < 1:
            raise ValueError("session_count must be at least 1.")

        file_path = Path(filename)
        file_path.parent.mkdir(parents=True, exist_ok=True)
        link_path = None if current_link_path is None else Path(current_link_path)
        legacy = None if legacy_path is None else Path(legacy_path)
        if link_path is not None or legacy is not None:
            self._check_log_paths(file_path, link_path, legacy, session_count)
        # Individual renames are atomic, but overlapping rotations can overwrite
        # the same archive. Hold the lock through opening the new session.
        needs_lock = session_count > 1 or legacy is not None or link_path is not None
        with exclusive_file_lock(file_path.parent / ".rotation.lock") if needs_lock else nullcontext():
            previous_link = self._current_link(link_path, file_path, legacy)
            if legacy is not None and (legacy != link_path or previous_link is None):
                self._migrate_legacy_log(legacy, file_path, session_count=session_count)
            self._rotate_session_logs(file_path, session_count=session_count)
            if link_path is not None:
                self._ensure_current_log_link(link_path, file_path, previous_link)
            # A delayed open must preserve any records written since rotation.
            if session_count > 1:
                mode = "a"
            super().__init__(file_path, mode=mode, encoding=encoding, delay=delay, errors=errors)

    def emit(self, record: logging.LogRecord) -> None:
        # FileHandler reopens append-mode files even after logging.shutdown().
        if not self._closed:
            super().emit(record)

    @staticmethod
    def _session_path(file_path: Path, session_index: int) -> Path:
        if session_index == 0:
            return file_path
        return file_path.with_name(f"{file_path.stem}.{session_index}{file_path.suffix}")

    @classmethod
    def _check_log_paths(cls, current: Path, link: Path | None, legacy: Path | None, count: int) -> None:
        """Reject overlapping log names before migration or rotation can overwrite one."""
        # Resolve only parents so a symlink to the log remains a distinct entry.
        def entries(path: Path, sessions: int) -> set[Path]:
            base = path.parent.resolve() / path.name
            return {cls._session_path(base, index) for index in range(sessions)}

        active = entries(current, count)
        old = entries(legacy, count) if legacy is not None else set[Path]()
        if not active.isdisjoint(old):
            raise ValueError("Legacy logs must be separate from current logs and their archives.")
        if link is not None and link != legacy and not entries(link, 1).isdisjoint(active | old):
            raise ValueError("The current-log link must be separate from the log and its archives.")

    @classmethod
    def _rotate_session_logs(cls, file_path: Path, *, session_count: int) -> None:
        # Another profile may already have rotated any of these sessions.
        for index in range(session_count - 1, 0, -1):
            with suppress(FileNotFoundError):
                cls._session_path(file_path, index - 1).replace(cls._session_path(file_path, index))

    @classmethod
    def _migrate_legacy_log(cls, legacy: Path, current: Path, *, session_count: int) -> None:
        if legacy.is_file(follow_symlinks=False):
            if current.exists():
                raise RuntimeError(f"Cannot migrate {legacy}: {current} already exists.")
            legacy.replace(current)
        for index in range(session_count - 1, 0, -1):
            source = cls._session_path(legacy, index)
            if not source.is_file(follow_symlinks=False):
                continue
            archive = cls._session_path(current, index)
            with suppress(FileNotFoundError):
                if archive.exists():
                    source.unlink()
                else:
                    source.replace(archive)

    @staticmethod
    def _current_link(link: Path | None, current: Path, legacy: Path | None) -> os.stat_result | None:
        """Recognise an existing shortcut before treating a regular file as a legacy log."""
        if link is None:
            return None
        active = None
        if link == legacy or IS_WINDOWS:
            with suppress(FileNotFoundError):
                active = current.stat()
        try:
            existing = link.lstat()
        except FileNotFoundError:
            return None
        if stat.S_ISLNK(existing.st_mode):
            return existing
        if stat.S_ISREG(existing.st_mode):
            if active is None and link == legacy:
                return None
            if IS_WINDOWS and active is not None and os.path.samestat(existing, active):
                return existing
        raise RuntimeError(f"Cannot create current-log link: {link} already exists.")

    @staticmethod
    def _ensure_current_log_link(link_path: Path, file_path: Path, previous: os.stat_result | None) -> None:
        """Reuse an equivalent link and never remove a concurrent replacement."""
        link_path.parent.mkdir(parents=True, exist_ok=True)
        target = None if IS_WINDOWS else Path(os.path.relpath(file_path, link_path.parent))
        if previous is not None:
            with suppress(FileNotFoundError):
                if os.path.samestat(previous, link_path.lstat()):
                    # A symlink follows the name across rotations. A hard link follows the archive.
                    if target is not None and link_path.readlink() == target:
                        return
                    link_path.unlink()
        try:
            if target is None:
                # Same-volume hard links work without the Windows symlink privilege.
                file_path.touch()
                link_path.hardlink_to(file_path)
            else:
                link_path.symlink_to(target)
        except FileExistsError as exc:
            if target is None:
                matches = os.path.samestat(link_path.lstat(), file_path.stat())
            else:
                # A delayed handler may not have opened its target yet.
                matches = link_path.is_symlink() and link_path.resolve() == file_path.resolve()
            if not matches:
                raise RuntimeError(f"Cannot create current-log link: {link_path} already exists.") from exc


class MachineJsonFormatter(logging.Formatter):
    """Serialize log records as UTC JSON Lines with session context."""

    def __init__(self, *, node_name: str | None = None, bot_profile: str | None = None) -> None:
        super().__init__()
        self._node_name = node_name
        self._bot_profile = bot_profile

    def format(self, record: logging.LogRecord) -> str:
        event: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "session_id": LOG_SESSION_ID,
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "source": {
                "file": record.pathname,
                "line": record.lineno,
                "function": record.funcName,
            },
            "process_id": record.process,
            "thread_name": record.threadName,
        }
        if self._node_name is not None:
            event["node_name"] = self._node_name
        if self._bot_profile is not None:
            event["bot_profile"] = self._bot_profile

        exception = self._format_exception(record)
        if exception is not None:
            event["exception"] = exception
        return json.dumps(event, ensure_ascii=False, separators=(",", ":"), default=str)

    @staticmethod
    def _format_exception(record: logging.LogRecord) -> dict[str, str] | None:
        exc_info = record.exc_info
        if not isinstance(exc_info, tuple):
            return None

        exception_type, exception, exception_traceback = exc_info
        if exception_type is None or exception is None:
            return None
        return {
            "type": f"{exception_type.__module__}.{exception_type.__qualname__}",
            "message": str(exception),
            "traceback": "".join(
                traceback.format_exception(exception_type, exception, exception_traceback)
            ).rstrip(),
        }
