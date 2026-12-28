"""Instance-owned captures and explicit game log sources."""

from __future__ import annotations

import gzip
import hashlib
import logging
import os
import re
import shutil
import stat
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from fnmatch import fnmatchcase
from pathlib import Path
from typing import BinaryIO, ClassVar, Protocol

from pydantic import BaseModel, ConfigDict, Field


log = logging.getLogger(__name__)
CAPTURES = ("stdout.log", "errout.log")
LOG_PREVIEW_BYTES = 256 * 1024
STEAM_UPDATE_LOG = "steamcmd-update.log"
_HISTORY = "captures"
_TIMESTAMP = "%Y%m%dT%H%M%S%fZ"
_CAPTURE = re.compile(
    r"(?P<timestamp>[0-9]{8}T[0-9]{12}Z)-(?:"
    + "|".join(map(re.escape, CAPTURES))
    + r")(?:\.gz)?"
)


class LogSource(StrEnum):
    CAPTURE = "Yukibot"
    GAME = "Game"
    MOD = "Mods"
    CRASH = "Crash reports"
    UPDATE = "Updates"


class InstanceLogs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    retention_days: int = Field(default=14, ge=1, le=36500, strict=True)
    retention_bytes: int = Field(default=1024**3, ge=1, strict=True)
    root_only: frozenset[LogSource] = Field(default_factory=frozenset)


@dataclass(frozen=True, slots=True)
class LogPattern:
    """Only the filename can contain wildcards. Paths are relative to the game directory."""

    pattern: str
    source: LogSource = LogSource.GAME
    historical: bool = False


class LogInfo(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    id: str
    name: str
    source: LogSource
    size: int
    modified: float
    active: bool
    historical: bool


class LogListing(BaseModel):
    files: tuple[LogInfo, ...]


class LogPreview(BaseModel):
    lines: tuple[str, ...]
    truncated: bool


@dataclass(frozen=True, slots=True)
class InstanceLog:
    info: LogInfo
    root: Path
    relative: Path
    identity: tuple[int, int]

    def open(self) -> BinaryIO:
        with _directory(self.root, self.relative.parent) as parent:
            fd = os.open(
                self.relative.name,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=parent,
            )
        try:
            current = os.fstat(fd)
            if (
                not stat.S_ISREG(current.st_mode)
                or (current.st_dev, current.st_ino) != self.identity
                or current.st_size < self.info.size
            ):
                raise FileNotFoundError("The log changed. Refresh the list.")
            return os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise


@contextmanager
def _directory(root: Path, relative: Path) -> Generator[int]:
    """Pin each directory while descending so a replaced symlink cannot redirect reads."""
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Log directory escapes its root.")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        for part in relative.parts:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _matches(
    root: Path, rule: LogPattern, running: bool, active_game_log: Path | None
) -> Iterator[InstanceLog]:
    pattern = Path(rule.pattern)
    try:
        with _directory(root, pattern.parent) as parent:
            names = os.listdir(parent) if "*" in pattern.name else (pattern.name,)
            for name in names:
                if (
                    (name != pattern.name and not fnmatchcase(name, pattern.name))
                    or not name.isprintable()
                    or "\\" in name
                ):
                    continue
                if (
                    rule.source is LogSource.CAPTURE
                    and rule.historical
                    and not _CAPTURE.fullmatch(name)
                ):
                    continue
                try:
                    attrs = os.stat(name, dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(attrs.st_mode):
                    continue
                relative = pattern.parent / name
                identity = attrs.st_dev, attrs.st_ino
                key = f"{rule.source}/{relative}/{attrs.st_dev}/{attrs.st_ino}"
                active = (
                    running
                    and not rule.historical
                    and rule.source is not LogSource.UPDATE
                )
                if rule.source is LogSource.GAME and active_game_log is not None:
                    active = running and root / relative == active_game_log
                info = LogInfo(
                    id=hashlib.blake2s(os.fsencode(key), digest_size=12).hexdigest(),
                    name=name,
                    source=rule.source,
                    size=attrs.st_size,
                    modified=attrs.st_mtime,
                    active=active,
                    historical=rule.historical and not active,
                )
                yield InstanceLog(info, root, relative, identity)
    except FileNotFoundError, NotADirectoryError:
        return


class LogProvider(Protocol):
    game_log_patterns: ClassVar[tuple[LogPattern, ...]]
    directory: Path
    dir_log: Path
    server_log: Path | None
    active_game_log: Path | None

    def check_running(self) -> bool: ...


def _rules(app: LogProvider) -> Iterator[tuple[Path, LogPattern]]:
    for filename in CAPTURES:
        yield app.dir_log, LogPattern(filename, LogSource.CAPTURE)
    yield app.dir_log, LogPattern(f"{_HISTORY}/*", LogSource.CAPTURE, historical=True)
    yield app.dir_log, LogPattern(STEAM_UPDATE_LOG, LogSource.UPDATE)
    for rule in app.game_log_patterns:
        yield app.directory, rule
    if app.server_log is None or "*" in app.server_log.name:
        return
    for root in (app.directory, app.dir_log):
        if app.server_log.is_relative_to(root):
            relative = app.server_log.relative_to(root)
            if ".." not in relative.parts and relative.name:
                yield root, LogPattern(str(relative))
            return


def instance_logs(
    app: LogProvider, *, restricted: frozenset[LogSource]
) -> tuple[InstanceLog, ...]:
    """Apply the most restrictive policy when multiple sources refer to one file."""
    files: dict[tuple[int, int], InstanceLog] = {}
    running = app.check_running()
    for root, rule in _rules(app):
        for item in _matches(root, rule, running, app.active_game_log):
            if item.identity not in files or rule.source in restricted:
                files[item.identity] = item
    return tuple(
        sorted(
            (item for item in files.values() if item.info.source not in restricted),
            key=lambda item: (-item.info.modified, item.info.name),
        )
    )


def rotate_captures(directory: Path) -> None:
    """Move only closed captures out of the way before the next launch truncates them."""
    timestamp = datetime.now(UTC).strftime(_TIMESTAMP)
    with _directory(directory, Path()) as parent:
        for name in CAPTURES:
            try:
                size = _capture_size(parent, name)
            except FileNotFoundError:
                continue
            if size is None:
                raise OSError(f"Unsafe capture file: {name}")
            if not size:
                continue
            try:
                os.mkdir(_HISTORY, mode=0o700, dir_fd=parent)
            except FileExistsError:
                pass
            with _directory(directory, Path(_HISTORY)) as history:
                os.rename(
                    name, f"{timestamp}-{name}", src_dir_fd=parent, dst_dir_fd=history
                )


def _capture_size(parent: int, name: str) -> int | None:
    attrs = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not stat.S_ISREG(attrs.st_mode) or attrs.st_nlink != 1:
        return None
    return attrs.st_size


def maintain_captures(directory: Path, settings: InstanceLogs) -> None:
    """Compress staged sessions atomically and keep the newest archives within both limits."""
    history = directory / _HISTORY
    if not history.exists():
        return
    cutoff = (datetime.now(UTC) - timedelta(days=settings.retention_days)).strftime(
        _TIMESTAMP
    )
    remaining = settings.retention_bytes
    with _directory(directory, Path(_HISTORY)) as parent:
        names = set(os.listdir(parent))
        for name in sorted(names, reverse=True):
            match = _CAPTURE.fullmatch(name)
            if not match:
                continue
            try:
                size = _capture_size(parent, name)
                if size is None:
                    continue
                if match["timestamp"] < cutoff or remaining <= 0:
                    os.unlink(name, dir_fd=parent)
                    continue
                if name.endswith(".gz"):
                    # A crash after replace can leave both files. The original will republish this archive.
                    original = name.removesuffix(".gz")
                    if original in names and _capture_size(parent, original) is not None:
                        continue
                else:
                    size = _compress_capture(parent, name)
                    name += ".gz"
                remaining -= size
                if remaining < 0:
                    os.unlink(name, dir_fd=parent)
            except OSError:
                log.exception("Could not maintain archived capture %s", name)


def _compress_capture(parent: int, name: str) -> int:
    stage = f".{name}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    try:
        fd = os.open(stage, flags, 0o600, dir_fd=parent)
    except FileExistsError:
        # Maintenance is serialised per instance. A partial stage can survive a process exit.
        if _capture_size(parent, stage) is None:
            raise
        os.unlink(stage, dir_fd=parent)
        fd = os.open(stage, flags, 0o600, dir_fd=parent)
    try:
        with (
            os.fdopen(fd, "wb") as target,
            os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent), "rb") as source,
        ):
            with gzip.GzipFile(filename=name, fileobj=target, mode="wb", compresslevel=1) as compressed:
                shutil.copyfileobj(source, compressed)
            size = target.tell()
        os.replace(stage, name + ".gz", src_dir_fd=parent, dst_dir_fd=parent)
    except BaseException:
        try:
            os.unlink(stage, dir_fd=parent)
        except FileNotFoundError:
            pass
        raise
    os.unlink(name, dir_fd=parent)
    return size
