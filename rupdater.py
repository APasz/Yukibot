from __future__ import annotations

import argparse
import codecs
import hashlib
import json
import logging
import os
import re
import selectors
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
from argparse import ArgumentParser, Namespace
from collections.abc import Collection, Iterable, Mapping
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from dataclasses import dataclass, field, fields, replace
from datetime import datetime, timezone
from enum import Enum, StrEnum
from http import HTTPStatus
from io import BytesIO, TextIOBase
from pathlib import Path, PurePosixPath
from subprocess import CompletedProcess
from threading import Event, RLock, Thread
from types import TracebackType
from typing import BinaryIO, Final, TextIO, cast

from deployment_metadata import (
    DEPLOYMENT_METADATA_RELATIVE_PATH,
    PENDING_DEPLOYMENT_RELATIVE_PATH,
    TRAINING_VIDEO_RELATIVE_PATH,
    DeploymentMetadata,
    parse_deployment_source_path,
    parse_deployment_target_name,
    unique_json_object,
)
from restart_state import PENDING_PROCESS_RESTART_KIND_PATH, RestartKind, is_process_restart_kind

REPO_ROOT: Path = Path(__file__).resolve().parent
DEFAULT_TARGETS_FILE: Final[Path] = REPO_ROOT / "rupdater.targets.json"
SSH_CONNECTION_TIMEOUT_SECONDS = 5
RESTART_INTERVAL_SECONDS: Final[int] = 5
RESTART_SNAPSHOT_TIMEOUT_SECONDS: Final[int] = 10
RESTART_SNAPSHOT_TOKEN_TTL_SECONDS: Final[int] = 60
AUTHORITY_READY_TIMEOUT_SECONDS: Final[int] = 300
AUTHORITY_READY_POLL_INTERVAL_SECONDS: Final[float] = 1.0
REMOTE_MKDIR_PATH = "/bin/mkdir"
REMOTE_CAT_PATH = "/bin/cat"
REMOTE_RM_PATH = "/bin/rm"
REMOTE_MV_PATH = "/bin/mv"
REMOTE_SH_PATH = "/bin/sh"
REMOTE_TAR_PATH = "/usr/bin/tar"
REMOTE_USER_PATH_PREFIXES: tuple[str, ...] = (
    "$HOME/.local/bin",
    "$HOME/.cargo/bin",
)
REMOTE_SYSTEM_PATH_PREFIXES: tuple[str, ...] = (
    "/usr/local/bin",
    "/usr/bin",
    "/bin",
)
DEPENDENCY_FILES: Final = (Path("pyproject.toml"), Path("uv.lock"))
ALWAYS_SYNCED_FILES: tuple[Path, ...] = (
    Path("rupdater.py"),
    Path("deployment_metadata.py"),
    Path("config.py"),
    *DEPENDENCY_FILES,
)
FRONTEND_DIRECTORY: Final[Path] = Path("frontend")
FRONTEND_BUILD_DIRECTORY: Final[Path] = FRONTEND_DIRECTORY / "dist"
TARGET_ASSETS: Final[dict[str, tuple[Path, ...]]] = {"portal": (Path(TRAINING_VIDEO_RELATIVE_PATH),)}
EXCLUDED_SOURCE_PATHS: Final = (
    Path("checks"), Path("work"), FRONTEND_BUILD_DIRECTORY,
    *(path for assets in TARGET_ASSETS.values() for path in assets),
)
REMOTE_VENV: Final = ".venv"
REMOTE_COMMAND_PATHS: Final = (REMOTE_TAR_PATH, REMOTE_MKDIR_PATH, REMOTE_CAT_PATH, REMOTE_MV_PATH, REMOTE_RM_PATH)
REMOTE_PROGRAMS: Final = ("uv", "mktemp", "wc", "xargs", "sha256sum")
UV_ENVIRONMENT_OUTDATED: Final = 1
NO_CHANGED_PYTHON_FILES_ERROR = "git status returned no changed Python files"
UPDATER_LOG_RELATIVE_PATH: Final[Path] = Path("logs/rupdater.log")
COMMAND_IO_CHUNK_BYTES: Final[int] = 64 * 1024
COMMAND_POLL_INTERVAL_SECONDS: Final[float] = 0.1
STATUS_SPINNER: Final[str] = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

log = logging.getLogger("rupdater")
log.addHandler(logging.NullHandler())
log.propagate = False


class UpdateStage(Enum):
    STARTING = ("Starting updater", 15, "local checks")
    FRONTEND_INSTALL = ("Installing frontend dependencies", 60, "pnpm install")
    FRONTEND_BUILD = ("Building frontend", 120, "the frontend build")
    RELEASE_MESSAGE = ("Waiting for release message", None, "")
    COMMIT = ("Committing release", 30, "Git")
    PLAN = ("Planning update", 30, "the file plan")
    ARCHIVE = ("Creating archive", 30, "the source archive")
    CONNECT = ("Connecting", 15, "SSH")
    CHECK = ("Checking remote", 15, "remote checks")
    ENVIRONMENT = ("Preparing Python environment", 90, "uv and locked dependencies")
    PENDING = ("Recording pending update", 15, "deployment metadata")
    TRANSFER = ("Transferring files", 60, "the archive transfer")
    DELETE = ("Removing stale files", 15, "remote file cleanup")
    DEPENDENCIES = ("Installing Python dependencies", 60, "uv sync")
    METADATA = ("Finalising update", 15, "deployment metadata")
    RESTART_WAIT = ("Waiting before next restart", None, "")
    RESTART = ("Restarting service", 20, "the restart command (the service may still be stopping apps)")
    READINESS = ("Checking authority readiness", 20, "the updated authority API")
    CLEANUP = ("Closing SSH connections", 15, "SSH cleanup")

    def __init__(self, label: str, slow_after: int | None, waiting_for: str) -> None:
        self.label = label
        self.slow_after = slow_after
        self.waiting_for = waiting_for


class _UpdaterStatus:
    """Reserve the bottom terminal row while ordinary output scrolls above it."""

    def __init__(self, terminal: TextIO) -> None:
        self._terminal = terminal
        self._lock = RLock()
        self._stopped = Event()
        self._thread: Thread | None = None
        self._stage = UpdateStage.STARTING
        self._detail = ""
        self._started_at = time.monotonic()
        self._warned = False
        self._line_open = False
        self._size: os.terminal_size | None = None
        self._render_error: OSError | None = None
        self._interactive = terminal.isatty() and sys.stderr.isatty() and os.environ.get("TERM") != "dumb"

    def __enter__(self) -> _UpdaterStatus:
        try:
            with self._lock:
                if self._interactive:
                    # Make room before reducing the scroll region, preserving prior output.
                    self._terminal.write("\n")
                self._render()
            self._thread = Thread(target=self._refresh, name="rupdater-status", daemon=True)
            self._thread.start()
        except BaseException:
            self._stop_refresh()
            self._restore_terminal()
            raise
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        self._stop_refresh()
        with self._lock:
            try:
                self.finish_line()
            finally:
                self._restore_terminal()

    def _stop_refresh(self) -> None:
        self._stopped.set()
        if self._thread is not None and self._thread.ident is not None:
            self._thread.join()

    def _restore_terminal(self) -> None:
        if self._size is not None:
            self._terminal.write(f"\x1b7\x1b[{self._size.lines};1H\x1b[2K\x1b[r\x1b8")
            self._terminal.flush()
            self._size = None

    def set_stage(self, stage: UpdateStage, detail: str = "") -> None:
        with self._lock:
            self.finish_line()
            self._stage = stage
            self._detail = detail
            self._started_at = time.monotonic()
            self._warned = False
            message = f"{detail}: {stage.label}" if detail else stage.label
            log.info("Stage: %s", message)
            if not self._interactive:
                self.write(self._terminal, message + "\n")
            if stage is UpdateStage.RELEASE_MESSAGE:
                self._restore_terminal()
                return
            self._render()

    def write(self, terminal: TextIO, text: str) -> int:
        with self._lock:
            if terminal is self._terminal and self._render_error is not None:
                raise self._render_error
            if (
                self._interactive
                and self._stage is not UpdateStage.RELEASE_MESSAGE
                and text
                and not text.startswith(("\n", "\r"))
                and os.get_terminal_size(self._terminal.fileno()) != self._size
            ):
                self._render()
            written = terminal.write(text)
            terminal.flush()
            if text:
                self._line_open = not text.endswith(("\n", "\r"))
            return written

    def finish_line(self, *, echoed: bool = False) -> None:
        """Keep cursor save/restore away from pending wraps and partial escapes."""
        with self._lock:
            if self._line_open and not echoed:
                self.write(self._terminal, "\n")
            self._line_open = False

    def _refresh(self) -> None:
        while not self._stopped.wait(COMMAND_POLL_INTERVAL_SECONDS):
            try:
                with self._lock:
                    self._render()
            except OSError as xcp:
                self._render_error = xcp
                return

    def _render(self) -> None:
        elapsed = time.monotonic() - self._started_at
        slow = self._stage.slow_after is not None and elapsed >= self._stage.slow_after
        if slow and not self._warned:
            self.finish_line()
            message = (
                f"{self._detail + ': ' if self._detail else ''}{self._stage.label} "
                f"is taking longer than usual ({elapsed:.0f}s); waiting for {self._stage.waiting_for}."
            )
            log.warning("%s", message)
            if not self._interactive:
                self.write(self._terminal, message + "\n")
            self._warned = True
        if not self._interactive or self._stage is UpdateStage.RELEASE_MESSAGE:
            return
        size = os.get_terminal_size(self._terminal.fileno())
        if size.lines < 3 or size.columns < 2:
            if self._size is not None:
                self.finish_line()
                self._restore_terminal()
            return
        if self._line_open:
            if size == self._size:
                return
            self.finish_line()
        resized = size != self._size
        if resized:
            if self._size is not None:
                self._terminal.write(f"\x1b[{min(self._size.lines, size.lines)};1H\x1b[2K")
            self._terminal.write(f"\x1b[1;{size.lines - 1}r\x1b[{size.lines - 1};1H")
            if self._size is not None:
                # Resizing can clamp the cursor onto occupied output; scroll a fresh line.
                self._terminal.write("\n")
            self._size = size
        spinner = STATUS_SPINNER[int(elapsed / COMMAND_POLL_INTERVAL_SECONDS) % len(STATUS_SPINNER)]
        text = f"{spinner} {'SLOW · ' if slow else ''}{self._detail + ' · ' if self._detail else ''}{self._stage.label}"
        text = "".join(character if character.isprintable() else " " for character in text)
        timer = f" · {elapsed:.0f}s"
        available = max(0, size.columns - 1 - len(timer))
        if len(text) > available:
            text = text[:max(0, available - 1)] + ("…" if available else "")
        text = (text + timer)[-(size.columns - 1):]
        color = "33" if slow else "36"
        self._terminal.write(f"\x1b7\x1b[{size.lines};1H\x1b[2K\x1b[{color}m{text}\x1b[0m\x1b8")
        self._terminal.flush()


def _set_stage(stage: UpdateStage, detail: str = "") -> None:
    if isinstance(sys.stdout, _LoggedOutput):
        sys.stdout.status.set_stage(stage, detail)


class _LoggedOutput(TextIOBase):
    """Mirror Python console writes, including prompts and parser errors, to the log."""

    def __init__(self, terminal: TextIO, *, status: _UpdaterStatus, error: bool = False) -> None:
        self._terminal = terminal
        self.status = status
        self._level = logging.ERROR if error else logging.INFO

    @property
    def encoding(self) -> str | None:  # pyright: ignore[reportIncompatibleVariableOverride]
        # TextIOBase's read-only property is annotated as a writable attribute.
        return self._terminal.encoding

    @property
    def errors(self) -> str | None:  # pyright: ignore[reportIncompatibleVariableOverride]
        return self._terminal.errors

    def fileno(self) -> int:
        return self._terminal.fileno()

    def isatty(self) -> bool:
        return self._terminal.isatty()

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        message = text.rstrip("\r\n")
        if message:
            log.log(self._level, message)
        return self.status.write(self._terminal, text)

    def flush(self) -> None:
        self._terminal.flush()


def _stream_command_output(process: subprocess.Popen[bytes], input_bytes: bytes | None) -> None:
    """Drain output while feeding input without pipe deadlocks or unbounded lines."""
    if process.stdout is None:
        raise RuntimeError("Command output pipe was not created.")
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    pending_input = memoryview(input_bytes if input_bytes is not None else b"")
    with selectors.DefaultSelector() as selector:
        os.set_blocking(process.stdout.fileno(), False)
        selector.register(process.stdout, selectors.EVENT_READ)
        if process.stdin is not None:
            if pending_input:
                os.set_blocking(process.stdin.fileno(), False)
                selector.register(process.stdin, selectors.EVENT_WRITE)
            else:
                process.stdin.close()
        while selector.get_map():
            events = selector.select(COMMAND_POLL_INTERVAL_SECONDS)
            for key, _ in events:
                if key.fileobj is process.stdout:
                    try:
                        chunk = os.read(key.fd, COMMAND_IO_CHUNK_BYTES)
                    except BlockingIOError:
                        continue
                    if chunk:
                        sys.stdout.write(decoder.decode(chunk))
                        sys.stdout.flush()
                    else:
                        selector.unregister(key.fileobj)
                else:
                    try:
                        written = os.write(key.fd, pending_input[:COMMAND_IO_CHUNK_BYTES])
                    except BlockingIOError:
                        continue
                    except BrokenPipeError:
                        written = len(pending_input)
                    pending_input = pending_input[written:]
                    if not pending_input:
                        selector.unregister(key.fileobj)
                        if process.stdin is not None:
                            process.stdin.close()
            if not events and process.poll() is not None:
                # A daemonised child can retain the pipe after its launcher exits.
                break
    sys.stdout.write(decoder.decode(b"", final=True))
    sys.stdout.flush()
    if isinstance(sys.stdout, _LoggedOutput):
        sys.stdout.status.finish_line()


class RestartPhase(StrEnum):
    FIRST = "first"
    NORMAL = "normal"
    LAST = "last"


@dataclass(frozen=True, slots=True)
class RemoteTarget:
    name: str
    host: str
    user: str
    password: str | None = field(repr=False)
    remote_root: PurePosixPath
    restart_command: str | None = None
    restart_phase: RestartPhase = RestartPhase.NORMAL

    @property
    def ssh_destination(self) -> str:
        return f"{self.user}@{self.host}"

    def validate(self) -> None:
        if parse_deployment_target_name(self.name) != self.name:
            raise ValueError("Deployment target names must already be lowercase and contain no surrounding whitespace.")
        if not self.host.strip():
            raise ValueError(f"{self.name} host must not be blank")
        if not self.user.strip():
            raise ValueError(f"{self.name} user must not be blank")
        for field_name, value in (("host", self.host), ("user", self.user)):
            if value.startswith("-") or "@" in value or any(character.isspace() or character == "\0" for character in value):
                raise ValueError(f"{self.name} {field_name} must not contain SSH options, whitespace, @, or NUL characters")
        if (
            not self.remote_root.is_absolute()
            or not self.remote_root.name
            or ".." in self.remote_root.parts
            or "\0" in self.remote_root.as_posix()
        ):
            raise ValueError(f"{self.name} remote_root must be a non-root absolute path without parent traversal")
        if self.restart_command is not None and not self.restart_command.strip():
            raise ValueError(f"{self.name} restart_command must not be blank when configured")
        if self.restart_command is not None and "\0" in self.restart_command:
            raise ValueError(f"{self.name} restart_command must not contain NUL characters")
        if self.password is not None and "\0" in self.password:
            raise ValueError(f"{self.name} password must not contain NUL characters")


@dataclass(frozen=True, slots=True)
class RemoteSession:
    target: RemoteTarget
    control_path: Path


@dataclass(frozen=True, slots=True)
class TargetUpdate:
    session: RemoteSession
    pending: DeploymentMetadata
    release: DeploymentMetadata | None
    delete_files: tuple[Path, ...]
    asset_payloads: Mapping[Path, BinaryIO] = field(repr=False)


@dataclass(frozen=True, slots=True)
class SyncPlan:
    write_files: tuple[Path, ...]
    delete_files: tuple[Path, ...]

    def __post_init__(self) -> None:
        for path in (*self.write_files, *self.delete_files):
            parse_deployment_source_path(path.as_posix())


@dataclass(kw_only=True)
class UpdaterArguments(Namespace):
    targets: list[str] = field(default_factory=list)
    targets_file: Path = DEFAULT_TARGETS_FILE
    check: bool = False
    restart: bool = False
    no_auto_restart: bool = False
    no_uv_update: bool = False
    dry: bool = False
    all_tracked: bool = False
    release: bool = False


def parse_args() -> UpdaterArguments:
    parser: ArgumentParser = argparse.ArgumentParser(
        description="Synchronise Yukibot source files to one or more remote hosts.",
    )
    parser.add_argument(
        "targets",
        nargs="*",
        metavar="TARGET",
        help="Targets to update. Defaults to all configured targets.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Show what would be synced without copying files.",
    )
    parser.add_argument(
        "--restart",
        action="store_true",
        help="Run each target's restart_command after syncing and restore its running apps.",
    )
    parser.add_argument(
        "--no-auto-restart",
        action="store_true",
        help="Leave managed apps stopped after restarting the bot services.",
    )
    parser.add_argument(
        "--no-uv-update",
        action="store_true",
        help="Keep the remote uv installation. The incoming Python environment must still pass preflight.",
    )
    parser.add_argument(
        "--dry",
        action="store_true",
        help="Write the planned file list to a local .txt report and skip remote actions.",
    )
    parser.add_argument(
        "--all-tracked",
        action="store_true",
        help="Sync all deployable tracked Python files plus the compiled frontend.",
    )
    parser.add_argument(
        "--release",
        action="store_true",
        help="Commit local changes, deploy that revision, record its metadata, and restart each selected target.",
    )
    parser.add_argument(
        "--targets-file",
        type=Path,
        default=DEFAULT_TARGETS_FILE,
        help="Ignored JSON file containing remote target settings (default: rupdater.targets.json).",
    )
    return parser.parse_args(namespace=UpdaterArguments())


def _target_file_path(path: Path) -> Path:
    return path if path.is_absolute() else REPO_ROOT / path


def _json_object(*, value: object, label: str, allowed_fields: set[str] | None = None) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object.")
    mapping = cast(dict[object, object], value)
    result: dict[str, object] = {}
    for key, item in mapping.items():
        if not isinstance(key, str):
            raise ValueError(f"{label} must be a JSON object with string keys.")
        result[key] = item
    if allowed_fields is not None:
        unknown_fields = set(result) - allowed_fields
        if unknown_fields:
            raise ValueError(f"{label} contains unknown fields: {', '.join(sorted(unknown_fields))}.")
    return result


def _required_target_text(*, settings: dict[str, object], target_name: str, field: str) -> str:
    value: object = settings.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Target {target_name!r} requires a non-blank {field!r} string.")
    return value.strip()


def _optional_target_text(*, settings: dict[str, object], target_name: str, field: str) -> str | None:
    value: object = settings.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"Target {target_name!r} {field!r} must be a string or null.")
    if not value.strip():
        raise ValueError(f"Target {target_name!r} {field!r} must not be blank; use null to omit it.")
    return value


def remote_targets_from_json(*, raw: object) -> dict[str, RemoteTarget]:
    payload = _json_object(value=raw, label="Target configuration", allowed_fields={"targets"})
    raw_targets: object = payload.get("targets")
    target_settings_by_name: dict[str, object] = _json_object(value=raw_targets, label="Target configuration targets")
    if not target_settings_by_name:
        raise ValueError("Target configuration must define at least one target.")

    target_fields = {field.name for field in fields(RemoteTarget)} - {"name"}
    targets: dict[str, RemoteTarget] = {}
    for target_name, raw_settings in target_settings_by_name.items():
        settings: dict[str, object] = _json_object(
            value=raw_settings,
            label=f"Target {target_name!r}",
            allowed_fields=target_fields,
        )
        raw_phase = settings.get("restart_phase", RestartPhase.NORMAL.value)
        if not isinstance(raw_phase, str):
            raise ValueError(f"Target {target_name!r} restart_phase must be a string.")
        try:
            restart_phase = RestartPhase(raw_phase)
        except ValueError as xcp:
            phases = ", ".join(phase.value for phase in RestartPhase)
            raise ValueError(f"Target {target_name!r} restart_phase must be one of: {phases}.") from xcp
        target = RemoteTarget(
            name=target_name,
            host=_required_target_text(settings=settings, target_name=target_name, field="host"),
            user=_required_target_text(settings=settings, target_name=target_name, field="user"),
            password=_optional_target_text(settings=settings, target_name=target_name, field="password"),
            remote_root=PurePosixPath(
                _required_target_text(settings=settings, target_name=target_name, field="remote_root")
            ),
            restart_command=_required_target_text(settings=settings, target_name=target_name, field="restart_command"),
            restart_phase=restart_phase,
        )
        target.validate()
        targets[target_name] = target
    return targets


def load_remote_targets(*, target_file: Path) -> dict[str, RemoteTarget]:
    resolved_path: Path = _target_file_path(target_file)
    if not resolved_path.exists():
        raise FileNotFoundError(f"Updater target configuration does not exist: {resolved_path}")
    if os.name != "nt" and resolved_path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise PermissionError(f"Updater target configuration must be owner-only (chmod 600): {resolved_path}")
    try:
        raw = cast(object, json.loads(resolved_path.read_text(encoding="utf-8"), object_pairs_hook=unique_json_object))
    except json.JSONDecodeError as xcp:
        raise ValueError(f"Updater target configuration must contain valid JSON: {resolved_path}") from xcp
    return remote_targets_from_json(raw=raw)


def require_program(name: str) -> None:
    if shutil.which(name) is None:
        raise RuntimeError(f"Required program not found on PATH: {name}")


def frontend_exists() -> bool:
    return (REPO_ROOT / FRONTEND_DIRECTORY / "package.json").is_file()


def build_frontend() -> None:
    """Build locally before selecting files or committing a release revision."""
    if not frontend_exists():
        return
    for program in ("pnpm", "node", "uv"):
        require_program(program)
    for stage, arguments in (
        (UpdateStage.FRONTEND_INSTALL, ("install", "--frozen-lockfile")),
        (UpdateStage.FRONTEND_BUILD, ("build",)),
    ):
        _set_stage(stage)
        run_checked(["pnpm", "--dir", FRONTEND_DIRECTORY.as_posix(), *arguments], password=None)


def frontend_runtime_files(*, allow_missing: bool = False) -> list[Path]:
    """Include the complete compiled output, even during Python-only updates."""
    if not frontend_exists():
        return []
    directory = REPO_ROOT / FRONTEND_BUILD_DIRECTORY
    if not (directory / "index.html").is_file():
        if allow_missing:
            return []
        raise RuntimeError("Frontend build did not produce frontend/dist/index.html.")
    return sorted(
        (path.relative_to(REPO_ROOT) for path in directory.rglob("*") if path.is_file()),
        key=lambda path: path.as_posix(),
    )


def parse_tracked_python_files(stdout: str) -> list[Path]:
    return _parse_tracked_files(stdout, label="Python files")


def _parse_tracked_files(stdout: str, *, label: str) -> list[Path]:
    if not stdout:
        raise RuntimeError(f"git ls-files returned no tracked {label}")
    files: list[Path] = []
    for record in stdout.removesuffix("\0").split("\0"):
        header, separator, name = record.partition("\t")
        header_fields = header.split()
        if not separator or len(header_fields) != 3:
            raise ValueError("Malformed NUL-delimited git ls-files record.")
        if header_fields[2] != "0":
            raise ValueError("Resolve Git merge conflicts before deploying.")
        files.append(Path(parse_deployment_source_path(name)))
    return files


def tracked_python_files() -> list[Path]:
    result: CompletedProcess[str] = subprocess.run(
        ["git", "ls-files", "--stage", "-z", "--", "*.py"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
    )
    return parse_tracked_python_files(result.stdout)


def parse_tracked_project_files(stdout: str) -> list[Path]:
    return _parse_tracked_files(stdout, label="project files")


def tracked_project_files() -> list[Path]:
    result: CompletedProcess[str] = subprocess.run(
        ["git", "ls-files", "--stage", "-z"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
    )
    return parse_tracked_project_files(result.stdout)


def planned_sync_files(source_files: list[Path]) -> list[Path]:
    files: list[Path] = []
    seen: set[Path] = set()
    project_root = REPO_ROOT.resolve()
    for path in [*source_files, *ALWAYS_SYNCED_FILES]:
        if path in seen:
            continue
        _local_sync_file(path, project_root=project_root)
        seen.add(path)
        files.append(path)
    return files


def _local_sync_file(path: Path, *, project_root: Path) -> Path:
    relative_path = parse_deployment_source_path(path.as_posix())
    local_path = project_root / relative_path
    if local_path.is_symlink() or not local_path.resolve().is_relative_to(project_root):
        raise ValueError(f"Sync source must be a regular file inside the project: {path.as_posix()}")
    if not local_path.is_file():
        raise RuntimeError(f"Required sync file does not exist: {path.as_posix()}")
    return local_path


def _append_unique_path(files: list[Path], seen: set[Path], path: Path) -> None:
    if path not in seen:
        seen.add(path)
        files.append(path)


def _deployment_sources(paths: Iterable[Path]) -> tuple[Path, ...]:
    """Keep development files and separately deployed assets out of the shared archive."""
    return tuple(path for path in paths if not any(path.is_relative_to(root) for root in EXCLUDED_SOURCE_PATHS))


def _require_asset_content(path: Path, info: os.stat_result) -> None:
    if not info.st_size:
        raise ValueError(f"Empty deployment asset: {path}")


def target_assets(target: RemoteTarget) -> tuple[Path, ...]:
    """Select optional local assets by installation, even when targets share a host."""
    assets: list[Path] = []
    for path in TARGET_ASSETS.get(target.name, ()):
        try:
            info = (REPO_ROOT / path).lstat()
        except FileNotFoundError:
            print(f"{target.name}: {path} is missing locally. Keeping any remote copy.")
            continue
        _local_sync_file(path, project_root=REPO_ROOT.resolve())
        _require_asset_content(path, info)
        assets.append(path)
    return tuple(assets)


def asset_digest(path: Path) -> str:
    """Snapshot the expected content without holding unchanged media in memory."""
    with _local_sync_file(path, project_root=REPO_ROOT.resolve()).open("rb") as source:
        digest = hashlib.file_digest(source, "sha256")
        # Release preparation can take minutes after the initial file check.
        _require_asset_content(path, os.fstat(source.fileno()))
        return digest.hexdigest()


def parse_changed_python_plan(stdout: str) -> SyncPlan:
    write_files: list[Path] = []
    delete_files: list[Path] = []
    seen_write: set[Path] = set[Path]()
    seen_delete: set[Path] = set[Path]()
    records = iter(stdout.removesuffix("\0").split("\0") if stdout else ())
    for record in records:
        if len(record) < 4 or record[2] != " ":
            raise ValueError("Malformed NUL-delimited git status record.")
        status = record[:2]
        if "U" in status or status in {"AA", "DD"}:
            raise ValueError("Resolve Git merge conflicts before deploying.")
        path = Path(parse_deployment_source_path(record[3:]))
        old_path: Path | None = None
        if "R" in status or "C" in status:
            try:
                old_path = Path(parse_deployment_source_path(next(records)))
            except StopIteration as xcp:
                raise ValueError("Git rename/copy record is missing its source path.") from xcp
        if "R" in status and old_path is not None and old_path != path:
            if old_path.suffix == ".py":
                _append_unique_path(delete_files, seen_delete, old_path)
        if "D" in status:
            if path.suffix == ".py":
                _append_unique_path(delete_files, seen_delete, path)
            continue
        if path.suffix != ".py":
            continue
        if not (REPO_ROOT / path).is_file():
            continue
        _append_unique_path(write_files, seen_write, path)
    # A change confined to development files must not trigger a full Python sync.
    if not write_files and not delete_files:
        raise RuntimeError(NO_CHANGED_PYTHON_FILES_ERROR)
    return SyncPlan(
        write_files=_deployment_sources(write_files),
        delete_files=_deployment_sources(path for path in delete_files if path not in seen_write),
    )


def parse_changed_python_files(stdout: str) -> list[Path]:
    files: list[Path] = list[Path](parse_changed_python_plan(stdout).write_files)
    if not files:
        raise RuntimeError(NO_CHANGED_PYTHON_FILES_ERROR)
    return files


def changed_python_plan() -> SyncPlan:
    result: CompletedProcess[str] = subprocess.run(
        ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", "*.py"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
    )
    return parse_changed_python_plan(result.stdout)


def tracked_python_sync_plan() -> SyncPlan:
    return SyncPlan(write_files=_deployment_sources(tracked_python_files()), delete_files=())


def tracked_project_sync_plan() -> SyncPlan:
    return SyncPlan(write_files=_deployment_sources(tracked_project_files()), delete_files=())


def select_sync_plan(*, sync_all_tracked: bool) -> SyncPlan:
    if sync_all_tracked:
        return tracked_python_sync_plan()
    try:
        return changed_python_plan()
    except RuntimeError as error:
        if str(error) != NO_CHANGED_PYTHON_FILES_ERROR:
            raise
        print("No changed Python files detected; falling back to syncing all tracked Python files.")
        return tracked_python_sync_plan()


def changed_python_files() -> list[Path]:
    return list[Path](changed_python_plan().write_files)


def dry_run_report_path() -> Path:
    return REPO_ROOT / "update_remotes_dry.txt"


def write_dry_run_report(
    assets_by_target: Mapping[str, tuple[Path, ...]], plan: SyncPlan, files: list[Path],
) -> Path:
    report_path: Path = dry_run_report_path()
    report_lines: list[str] = [
        "Planned Yukibot sync",
        f"Targets: {', '.join(assets_by_target)}",
        f"Shared write count: {len(files)}",
        f"Delete count: {len(plan.delete_files)}",
        "",
    ]
    report_lines.append("Write files:")
    report_lines.extend(path.as_posix() for path in files)
    for name, assets in assets_by_target.items():
        if assets:
            report_lines.extend(["", f"Write if changed ({name} only):"])
            report_lines.extend(path.as_posix() for path in assets)
    if plan.delete_files:
        report_lines.extend(["", "Delete files:"])
        report_lines.extend(path.as_posix() for path in plan.delete_files)
    report_path.write_text("\n".join(report_lines) + "\n", encoding="utf-8")
    return report_path


def _command_environment(password: str | None) -> dict[str, str] | None:
    if password is None:
        return None
    return {**os.environ, "SSHPASS": password}


def _report_command(command: list[str]) -> None:
    message = shlex.join(command)
    if isinstance(sys.stdout, _LoggedOutput):
        log.info("%s", message)
    else:
        print(message)


def _kill_command(process: subprocess.Popen[bytes] | subprocess.Popen[str]) -> None:
    """Reap the command and kill descendants that can retain its output pipes."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def run_checked(
    command: list[str],
    *,
    password: str | None,
    stdin_text: str | None = None,
    stdin_bytes: bytes | None = None,
    stdin_file: BinaryIO | None = None,
) -> None:
    if sum(value is not None for value in (stdin_text, stdin_bytes, stdin_file)) > 1:
        raise ValueError("stdin_text, stdin_bytes and stdin_file are mutually exclusive")
    _report_command(command)
    input_bytes = stdin_text.encode("utf-8") if stdin_text is not None else stdin_bytes
    with subprocess.Popen(
        command,
        cwd=REPO_ROOT,
        stdin=subprocess.PIPE if input_bytes is not None else stdin_file,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=False,
        env=_command_environment(password),
        start_new_session=True,
    ) as process:
        try:
            _stream_command_output(process, input_bytes)
            return_code = process.wait()
        except BaseException:
            _kill_command(process)
            raise
    if return_code:
        raise subprocess.CalledProcessError(return_code, command)


def run_captured(command: list[str], *, password: str | None) -> str:
    _report_command(command)
    with subprocess.Popen(
        command,
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=_command_environment(password),
        start_new_session=True,
    ) as process:
        try:
            stdout, stderr = process.communicate()
        except BaseException:
            _kill_command(process)
            raise
    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, command, output=stdout, stderr=stderr)
    if stdout:
        log.info("%s", stdout.rstrip("\n"))
    if stderr:
        print(stderr.rstrip("\n"), file=sys.stderr)
    return stdout


def working_tree_status() -> str:
    result: CompletedProcess[str] = subprocess.run(
        ["git", "status", "--porcelain=v1", "--untracked-files=all"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def prompt_release_message() -> str:
    _set_stage(UpdateStage.RELEASE_MESSAGE)
    print("Release commit message: ", end="", flush=True)
    try:
        message: str = input().strip()
    except EOFError as xcp:
        raise RuntimeError("A release commit message is required, but standard input is unavailable.") from xcp
    if isinstance(sys.stdout, _LoggedOutput):
        sys.stdout.status.finish_line(echoed=sys.stdin.isatty() and sys.stdout.isatty())
    if not message:
        raise ValueError("A release commit message is required.")
    return message


def commit_release_changes(*, message: str) -> bool:
    """Stage and commit every non-ignored local change for a release deployment."""
    if not message.strip():
        raise ValueError("Release commit messages must not be blank.")
    if not working_tree_status():
        return False
    run_checked(["git", "add", "--all"], password=None)
    run_checked(["git", "commit", "-m", message], password=None)
    if working_tree_status():
        raise RuntimeError("Release commit completed but the working tree is still not clean.")
    return True


def release_revision() -> str:
    result: CompletedProcess[str] = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def release_version(revision: str) -> str | None:
    result: CompletedProcess[str] = subprocess.run(
        ["git", "tag", "--points-at", revision, "--sort=-version:refname"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    versions: list[str] = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    return versions[0] if versions else None


def build_deployment_metadata(
    *,
    target_name: str,
    source_files: tuple[Path, ...],
    release: bool = True,
    now: datetime | None = None,
) -> DeploymentMetadata:
    revision = release_revision()
    return DeploymentMetadata(
        revision=revision,
        deployed_at=now or datetime.now(timezone.utc),
        target_name=target_name,
        version=release_version(revision) if release else None,
        source_paths=tuple(PurePosixPath(path) for path in source_files),
    )


def remote_file_path(target: RemoteTarget, relative_path: Path) -> PurePosixPath:
    return target.remote_root / parse_deployment_source_path(relative_path.as_posix())


def ssh_control_path(target: RemoteTarget, control_directory: Path) -> Path:
    identity = hashlib.blake2s(target.name.encode("utf-8"), digest_size=16).hexdigest()
    return control_directory / f"{identity}.ssh"


def ssh_connection_options(*, control_path: Path, use_password: bool) -> list[str]:
    options: list[str] = [
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        f"ConnectTimeout={SSH_CONNECTION_TIMEOUT_SECONDS}",
        "-o",
        "ControlMaster=auto",
        "-o",
        "ControlPersist=yes",
        "-o",
        f"ControlPath={control_path.as_posix()}",
    ]
    if use_password:
        options[:0] = ["-o", "PreferredAuthentications=password", "-o", "PubkeyAuthentication=no"]
    else:
        options.extend(("-o", "BatchMode=yes"))
    return options


def ssh_command_prefix(target: RemoteTarget, control_path: Path) -> list[str]:
    """Reuse the master when available and retain configured authentication otherwise."""
    command = [
        "ssh",
        *ssh_connection_options(control_path=control_path, use_password=target.password is not None),
    ]
    if target.password is not None:
        command[:0] = ["sshpass", "-e"]
    return command


def open_ssh_master(target: RemoteTarget, control_path: Path) -> None:
    run_checked(
        [*ssh_command_prefix(target, control_path), "-M", "-N", "-f", target.ssh_destination],
        password=target.password,
    )


def close_ssh_master(target: RemoteTarget, control_path: Path) -> None:
    if not control_path.exists():
        return

    try:
        run_checked(
            [
                "ssh",
                "-O",
                "exit",
                "-o",
                f"ControlPath={control_path.as_posix()}",
                target.ssh_destination,
            ],
            password=None,
        )
    except (OSError, subprocess.CalledProcessError) as xcp:
        print(f"Could not close SSH connection for {target.name}: {xcp}", file=sys.stderr)
    finally:
        try:
            control_path.unlink(missing_ok=True)
        except OSError as xcp:
            print(f"Could not remove SSH control socket for {target.name}: {xcp}", file=sys.stderr)


def open_remote_session(target: RemoteTarget, control_directory: Path) -> RemoteSession:
    control_path = ssh_control_path(target, control_directory)
    try:
        open_ssh_master(target, control_path)
    except BaseException:
        close_ssh_master(target, control_path)
        raise
    return RemoteSession(target=target, control_path=control_path)


def close_remote_session(session: RemoteSession) -> None:
    try:
        _set_stage(UpdateStage.CLEANUP, session.target.name)
    finally:
        close_ssh_master(session.target, session.control_path)


def _committed_sync_archive(files: list[Path], *, revision: str) -> bytes:
    paths = [parse_deployment_source_path(path.as_posix()).as_posix() for path in files]
    result = subprocess.run(
        ["git", "--literal-pathspecs", "archive", "--format=tar", revision, "--", *paths],
        cwd=REPO_ROOT, check=True, capture_output=True,
    )
    archived_paths: set[str] = set()
    try:
        with tarfile.open(fileobj=BytesIO(result.stdout), mode="r:") as archive:
            for member in archive:
                if member.isdir():
                    continue
                if not member.isfile():
                    raise ValueError(f"Release archive contains a non-regular file: {member.name}")
                archived_paths.add(parse_deployment_source_path(member.name).as_posix())
    except tarfile.TarError as xcp:
        raise ValueError("Release archive does not match the planned deployment files: invalid or empty archive.") from xcp
    if archived_paths != set(paths):
        raise ValueError("Release archive does not match the planned deployment files.")
    return result.stdout


def build_sync_archive(files: list[Path], *, revision: str | None = None) -> bytes:
    """Snapshot committed release sources alongside the locally compiled frontend."""
    committed_archive = b""
    local_files = files
    if revision is not None:
        source_files = [path for path in files if not path.is_relative_to(FRONTEND_BUILD_DIRECTORY)]
        local_files = [path for path in files if path.is_relative_to(FRONTEND_BUILD_DIRECTORY)]
        if source_files:
            committed_archive = _committed_sync_archive(source_files, revision=revision)
            if not local_files:
                return committed_archive
    archive_buffer = BytesIO(committed_archive)
    project_root = REPO_ROOT.resolve()
    with tarfile.open(fileobj=archive_buffer, mode="a" if committed_archive else "w") as archive:
        for path in local_files:
            archive.add(_local_sync_file(path, project_root=project_root), arcname=path.as_posix(), recursive=False)
    return archive_buffer.getvalue()


def ssh_shell_command(session: RemoteSession, command: str) -> list[str]:
    return [
        *ssh_command_prefix(session.target, session.control_path),
        session.target.ssh_destination,
        build_remote_shell_command(command),
    ]


def run_remote_shell(
    session: RemoteSession, command: str, *, stdin_bytes: bytes | None = None, stdin_file: BinaryIO | None = None,
) -> None:
    run_checked(
        ssh_shell_command(session, command), password=session.target.password,
        stdin_bytes=stdin_bytes, stdin_file=stdin_file,
    )


def run_remote_shell_captured(session: RemoteSession, command: str) -> str:
    return run_captured(ssh_shell_command(session, command), password=session.target.password)


def sync_files(session: RemoteSession, archive_bytes: bytes) -> None:
    # tar accepts EOF between members even when the rest of the archive was lost.
    _run_with_remote_payload(session, archive_bytes, f'{REMOTE_TAR_PATH} -xf "$payload"')


def remote_asset_digest(session: RemoteSession, path: Path) -> str | None:
    """Check the destination before any target is modified."""
    destination = remote_file_path(session.target, path)
    directories = shlex.join(
        (session.target.remote_root / parent).as_posix() for parent in reversed(path.parents) if parent.parts
    )
    command = build_remote_environment_command() + f"""
for directory in {directories}; do
    if [ -L "$directory" ] || {{ [ -e "$directory" ] && [ ! -d "$directory" ]; }}; then
        echo "Invalid asset directory: $directory" >&2
        exit 1
    fi
done
asset={shlex.quote(destination.as_posix())}
if [ -L "$asset" ] || {{ [ -e "$asset" ] && [ ! -f "$asset" ]; }}; then
    echo "Invalid asset destination: $asset" >&2
    exit 1
fi
if [ -f "$asset" ]; then sha256sum < "$asset"; fi"""
    output = run_remote_shell_captured(session, command)
    if not output:
        return None
    digest = output.partition(" ")[0]
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError(f"Invalid SHA-256 checksum for {path} on {session.target.name}.")
    return digest


def changed_asset_payloads(
    session: RemoteSession, digests: Mapping[Path, str], stack: ExitStack,
) -> dict[Path, BinaryIO]:
    """Keep verified snapshots independent of later local edits, with bounded memory."""
    payloads: dict[Path, BinaryIO] = {}
    for path, digest in digests.items():
        if remote_asset_digest(session, path) == digest:
            log.info("Unchanged %s on %s", path, session.target.name)
            continue
        payload = stack.enter_context(tempfile.TemporaryFile())
        checksum = hashlib.sha256()
        with _local_sync_file(path, project_root=REPO_ROOT.resolve()).open("rb") as source:
            while chunk := source.read(COMMAND_IO_CHUNK_BYTES):
                checksum.update(chunk)
                payload.write(chunk)
        if checksum.hexdigest() != digest:
            raise RuntimeError(f"Asset changed during deployment: {path}. Retry the update.")
        payload.seek(0)
        payloads[path] = payload
    return payloads


def sync_target_asset(session: RemoteSession, path: Path, payload: BinaryIO) -> None:
    """Replace the installed file only after receiving the full payload."""
    destination = remote_file_path(session.target, path)
    quoted = shlex.quote(destination.as_posix())
    directory = shlex.quote(destination.parent.as_posix())
    _run_with_remote_payload(
        session, payload,
        f'{REMOTE_MKDIR_PATH} -p -- {directory} && {REMOTE_MV_PATH} -fT -- "$payload" {quoted}',
    )


def _run_with_remote_payload(
    session: RemoteSession, payload: bytes | BinaryIO, command: str, *, create_root: bool = False,
) -> None:
    """Keep large manifests out of SSH arguments. Only consume a complete transfer."""
    size = len(payload) if isinstance(payload, bytes) else os.fstat(payload.fileno()).st_size
    directory = shlex.quote(DEPLOYMENT_METADATA_RELATIVE_PATH.parent.as_posix())
    cleanup = shlex.quote(f'{REMOTE_RM_PATH} -f -- "$payload"')
    script = f"""set -e
{REMOTE_MKDIR_PATH} -p -- {directory}
payload=$(mktemp {directory}/.rupdater.XXXXXXXX)
trap {cleanup} 0
{REMOTE_CAT_PATH} > "$payload"
received=$(wc -c < "$payload")
if ! [ "$received" -eq {size} ]; then
    echo "Incomplete deployment payload" >&2
    exit 1
fi
{command}"""
    project_command = build_remote_project_command(session.target, script, create_root=create_root)
    if isinstance(payload, bytes):
        run_remote_shell(session, project_command, stdin_bytes=payload)
    else:
        run_remote_shell(session, project_command, stdin_file=payload)


def delete_remote_files(session: RemoteSession, files: list[Path]) -> None:
    if not files:
        return
    paths = (parse_deployment_source_path(path.as_posix()).as_posix() for path in files)
    payload = ("\0".join(paths) + "\0").encode("utf-8", errors="surrogateescape")
    _run_with_remote_payload(session, payload, f'xargs -0 {REMOTE_RM_PATH} -f -- < "$payload"')


def build_remote_command_group(command: str) -> str:
    """Keep every command in a script behind its caller's shell prerequisites."""
    return f"{{\n{command}\n}}"


def build_remote_project_command(target: RemoteTarget, command: str, *, create_root: bool = False) -> str:
    root = shlex.quote(target.remote_root.as_posix())
    prepare = f"{REMOTE_MKDIR_PATH} -p -- {root} && " if create_root else ""
    return (
        f"{build_remote_environment_command()}{prepare}cd {root} && "
        f"{build_remote_command_group(command)}"
    )


def build_pending_restart_kind_write_command(kind: RestartKind) -> str:
    if not is_process_restart_kind(kind):
        raise ValueError(f"{kind.value!r} is not a process restart kind")
    payload: str = json.dumps({"kind": kind.value}, sort_keys=True)
    sentinel_path: str = shlex.quote(PENDING_PROCESS_RESTART_KIND_PATH.as_posix())
    return f"printf '%s\\n' {shlex.quote(payload)} > {sentinel_path}"


def prepare_restart_auto_start_apps(*, enabled: bool) -> tuple[str, ...]:
    """Run on the target to preserve its running apps before the service stops."""
    import config
    import requests

    from bot_profiles import BotProfileName
    from node_api.system import NodeSystemSummary
    from node_auth import NodeAccessGrant, NodeApiScope, issue_node_token

    app_names: tuple[str, ...] = ()
    if enabled and config.ACTIVE_BOT_PROFILE.name is not BotProfileName.PORTAL:
        headers: dict[str, str] = {}
        secret: str | None = config.NODE_API_TOKEN_SECRET
        if secret is not None:
            token = issue_node_token(
                secret=secret,
                grant=NodeAccessGrant(
                    subject="rupdater",
                    node=config.NODE_NAME,
                    app=None,
                    scopes=frozenset({NodeApiScope.APPS_READ}),
                    expires_at=int(time.time()) + RESTART_SNAPSHOT_TOKEN_TTL_SECONDS,
                ),
            )
            headers["Authorization"] = f"Bearer {token}"
        with requests.Session() as client:
            client.trust_env = False
            response = client.get(
                f"{config.LOCAL_NODE_API_BASE_URL}/system",
                headers=headers,
                timeout=RESTART_SNAPSHOT_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            payload = _json_object(value=cast(object, response.json()), label="Node system summary")
        if "running_app_ids" not in payload:
            raise ValueError("Node system summary does not include running_app_ids; refusing to restart.")
        app_names = NodeSystemSummary.from_mapping(payload).running_app_ids
    app_names = config.save_restart_auto_start_apps(config.BOT_CONFIGURATION_PATH, app_names)
    print(f"Apps to restore after restart: {', '.join(app_names) if app_names else 'none'}")
    return app_names


def wait_for_authority_ready() -> None:
    """Run on the restarted target; require its authority API before advancing the rollout."""
    import config
    import requests

    from _authority import AUTHORITY_HEALTH_PATH, AuthorityClient, AuthorityHealth

    if not config.DATA_AUTHORITY_SERVER_ENABLED:
        print("No authority service on this target; readiness check is not required.")
        return
    if config.DATA_AUTHORITY_MODE is not config.DataAuthorityMode.LOCAL:
        raise RuntimeError("Authority readiness requires local authority mode.")
    if config.DATA_AUTHORITY_ENDPOINT is None or not config.DATA_AUTHORITY_TOKEN:
        raise ValueError("Authority readiness requires an authority endpoint and DATA_AUTHORITY_TOKEN.")

    client = AuthorityClient(
        config.DATA_AUTHORITY_ENDPOINT.base_url, config.DATA_AUTHORITY_TOKEN, config.DATA_AUTHORITY_TIMEOUT_SECONDS,
    )
    print(f"Waiting up to {AUTHORITY_READY_TIMEOUT_SECONDS}s for authority readiness at {client.base_url}", flush=True)
    deadline = time.monotonic() + AUTHORITY_READY_TIMEOUT_SECONDS
    last_error = "No health response received."
    while (remaining := deadline - time.monotonic()) > 0:
        if PENDING_PROCESS_RESTART_KIND_PATH.exists():
            last_error = "The restarted process has not consumed its pending restart marker."
            time.sleep(min(AUTHORITY_READY_POLL_INTERVAL_SECONDS, remaining))
            continue
        try:
            health = AuthorityHealth.model_validate(
                client.get_json(AUTHORITY_HEALTH_PATH, timeout=min(client.timeout, remaining))
            )
        except requests.HTTPError as error:
            status = error.response.status_code if error.response is not None else None
            if status is not None and 400 <= status < 500 and status not in (
                HTTPStatus.NOT_FOUND, HTTPStatus.REQUEST_TIMEOUT, HTTPStatus.TOO_MANY_REQUESTS,
            ):
                raise RuntimeError(
                    f"Authority readiness failed with HTTP {status}; check its endpoint and authentication."
                ) from error
            last_error = f"Health endpoint returned HTTP {status}."
        except (TypeError, ValueError) as error:
            raise RuntimeError("Authority health response is invalid.") from error
        except requests.RequestException as error:
            last_error = str(error)
        else:
            if time.monotonic() >= deadline:
                last_error = "Health response arrived after the readiness deadline."
            elif health.ready and health.user_settings_revision_checks:
                print("Authority is ready; revision-checked settings saves are supported.", flush=True)
                return
            else:
                last_error = "Authority is not ready or does not support revision-checked settings saves."
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(AUTHORITY_READY_POLL_INTERVAL_SECONDS, remaining))
    raise TimeoutError(
        f"Authority did not become ready within {AUTHORITY_READY_TIMEOUT_SECONDS}s. "
        f"Further restarts were stopped. Last check: {last_error}"
    )


def build_remote_restart_command(
    target: RemoteTarget,
    kind: RestartKind = RestartKind.UPDATE_BOT,
    *,
    auto_restart_apps: bool = True,
) -> str:
    if target.restart_command is None:
        raise ValueError(f"{target.name} restart_command is not configured")
    prepare_script = (
        "from rupdater import prepare_restart_auto_start_apps; "
        f"prepare_restart_auto_start_apps(enabled={auto_restart_apps!r})"
    )
    return (
        f"uv run --no-sync python -c {shlex.quote(prepare_script)} && "
        f"{build_pending_restart_kind_write_command(kind)} && {build_remote_command_group(target.restart_command)}"
    )


def build_remote_program_check_command(program_name: str) -> str:
    quoted_program_name = shlex.quote(program_name)
    return (
        f"command -v {quoted_program_name} >/dev/null 2>&1 || "
        f"{{ echo {shlex.quote('Required program not found on remote PATH: ' + program_name)} >&2; exit 1; }}"
    )


def build_remote_command_path_check_command(command_path: str) -> str:
    quoted_command_path: str = shlex.quote(command_path)
    return (
        f"[ -x {quoted_command_path} ] || "
        f"{{ echo {shlex.quote('Required remote command is missing or not executable: ' + command_path)} >&2; exit 1; }}"
    )


def build_remote_environment_command() -> str:
    """Keep SSH account defaults from redirecting uv outside the selected project."""
    prefix = ":".join((*REMOTE_USER_PATH_PREFIXES, *REMOTE_SYSTEM_PATH_PREFIXES))
    return (
        f'export PATH="{prefix}${{PATH:+:$PATH}}"; '
        "unset UV_PROJECT UV_WORKING_DIR UV_PYTHON; "
        f"export UV_PROJECT_ENVIRONMENT={REMOTE_VENV}; "
    )


def build_remote_shell_command(command: str) -> str:
    return f"{REMOTE_SH_PATH} -c {shlex.quote(command)}"


def run_remote_project_command(session: RemoteSession, command: str) -> None:
    run_remote_shell(session, build_remote_project_command(session.target, command))


type UvVersion = tuple[int, int, int]


def _uv_version(output: str) -> UvVersion:
    match = re.fullmatch(r"uv ([0-9]+)\.([0-9]+)\.([0-9]+)(?: \([^\n]*\))?", output.strip())
    if match is None:
        raise ValueError(f"Unexpected uv --version output: {output!r}")
    return int(match[1]), int(match[2]), int(match[3])


@dataclass(frozen=True, slots=True)
class DeploymentRuntime:
    """One toolchain selection for preflight and the live sync across all targets."""

    uv_version: UvVersion
    python_version: str

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", self.python_version):
            raise ValueError(f"Unexpected project Python version: {self.python_version!r}")

    @classmethod
    def local(cls) -> DeploymentRuntime:
        uv = run_captured(["uv", "--version"], password=None)
        python = run_captured(
            ["uv", "run", "--locked", "python", "-c", "import platform; print(platform.python_version())"],
            password=None,
        )
        return cls(_uv_version(uv), python.strip())

    @property
    def sync_command(self) -> str:
        return f"uv sync --locked --python {self.python_version}"


def check_remote_tools(session: RemoteSession) -> UvVersion:
    """Check the deployment account's tools together, before updating any of them."""
    checks = (
        *(build_remote_command_path_check_command(path) for path in REMOTE_COMMAND_PATHS),
        *(build_remote_program_check_command(program) for program in REMOTE_PROGRAMS),
        "uv --version",
    )
    command = build_remote_environment_command() + "\n".join(checks)
    return _uv_version(run_remote_shell_captured(session, command))


def _update_remote_uv(session: RemoteSession, required: UvVersion) -> None:
    version = ".".join(map(str, required))
    print(f"Updating uv on {session.target.ssh_destination} to {version}")
    run_remote_shell(session, f"{build_remote_environment_command()}uv self update {version}")
    if check_remote_tools(session) < required:
        raise RuntimeError(f"{session.target.name} still needs uv {version} or newer on PATH.")


def _dependency_archive(archive_bytes: bytes) -> bytes:
    """Keep preflight tied to the exact source snapshot, even if the checkout changes."""
    pending = {path.as_posix() for path in DEPENDENCY_FILES}
    output = BytesIO()
    with (
        tarfile.TarFile(fileobj=BytesIO(archive_bytes), stream=True) as source,
        tarfile.open(fileobj=output, mode="w") as dest,
    ):
        for member in source:
            if member.name not in pending:
                continue
            if not member.isfile():
                raise ValueError(f"Expected a regular dependency file: {member.name}")
            dest.addfile(member, source.extractfile(member))
            pending.remove(member.name)
            if not pending:
                break
    if pending:
        raise ValueError(f"Missing deployment dependencies: {', '.join(sorted(pending))}")
    return output.getvalue()


def build_environment_check_command(target: RemoteTarget, runtime: DeploymentRuntime) -> str:
    """Check the live environment read-only, staging a real sync only when it needs changes."""
    # Staging beside the target preserves relative path dependencies such as ../hikari_editor.
    parent = shlex.quote(target.remote_root.parent.as_posix())
    live = shlex.quote((target.remote_root / REMOTE_VENV).as_posix())
    cleanup = shlex.quote(f'{REMOTE_RM_PATH} -rf -- "$stage"')
    sync = f'{runtime.sync_command} --directory "$stage"'
    return f"""set -e
{build_remote_environment_command()}cd {parent}
stage=$(mktemp -d .yukibot-preflight.XXXXXXXX)
trap {cleanup} 0
{REMOTE_TAR_PATH} -xf - -C "$stage"
if report=$(UV_PROJECT_ENVIRONMENT={live} {sync} --check --quiet 2>&1); then
    echo "Python environment already matches the incoming lock."
else
    status=$?
    if [ "$status" -ne {UV_ENVIRONMENT_OUTDATED} ]; then
        printf '%s\\n' "$report" >&2
        exit "$status"
    fi
    {sync}
fi"""


def prepare_remote_environments(
    sessions: Collection[RemoteSession], archive_bytes: bytes, *, update_uv: bool,
) -> DeploymentRuntime:
    runtime = DeploymentRuntime.local()
    dependencies = _dependency_archive(archive_bytes)
    # Multiple targets can share one account and its uv installation.
    accounts = {session.target.ssh_destination: session for session in sessions}
    outdated: list[RemoteSession] = []
    for account, session in accounts.items():
        _set_stage(UpdateStage.CHECK, account)
        installed = check_remote_tools(session)
        if update_uv and installed < runtime.uv_version:
            outdated.append(session)
    for session in outdated:
        _set_stage(UpdateStage.ENVIRONMENT, session.target.ssh_destination)
        _update_remote_uv(session, runtime.uv_version)
    for session in sessions:
        _set_stage(UpdateStage.ENVIRONMENT, session.target.name)
        command = build_environment_check_command(session.target, runtime)
        run_remote_shell(session, command, stdin_bytes=dependencies)
    return runtime


def _manifest_payload(metadata: DeploymentMetadata) -> bytes:
    return (metadata.to_json() + "\n").encode("utf-8")


def _require_pending_manifest(expected: DeploymentMetadata) -> str:
    """A delayed finalisation must not consume another attempt's recovery inventory."""
    path = shlex.quote(PENDING_DEPLOYMENT_RELATIVE_PATH.as_posix())
    digest = hashlib.sha256(_manifest_payload(expected)).hexdigest()
    return f"""if ! actual=$(sha256sum < {path}) || [ "${{actual%% *}}" != {digest} ]; then
    echo "Pending deployment changed on {expected.target_name}. Stopping update." >&2
    exit 1
fi
"""


def write_deployment_metadata(
    session: RemoteSession, metadata: DeploymentMetadata, *, pending: bool = False,
    expected_pending: DeploymentMetadata | None = None,
) -> None:
    """Atomically stage an inventory, or promote the final manifest in a single rename."""
    if metadata.target_name != session.target.name:
        raise ValueError(f"Cannot write {metadata.target_name!r} deployment metadata on {session.target.name!r}.")
    staged = shlex.quote(PENDING_DEPLOYMENT_RELATIVE_PATH.as_posix())
    command = _require_pending_manifest(expected_pending) if expected_pending is not None else ""
    command += f'{REMOTE_MV_PATH} -fT -- "$payload" {staged}'
    if not pending:
        active = shlex.quote(DEPLOYMENT_METADATA_RELATIVE_PATH.as_posix())
        command += f" && {REMOTE_MV_PATH} -fT -- {staged} {active}"
    _run_with_remote_payload(session, _manifest_payload(metadata), command, create_root=pending)


def read_deployment_metadata(session: RemoteSession, *, pending: bool = False) -> DeploymentMetadata | None:
    """Allow a new installation without a manifest, but reject an unreadable or empty one."""
    path = session.target.remote_root / (PENDING_DEPLOYMENT_RELATIVE_PATH if pending else DEPLOYMENT_METADATA_RELATIVE_PATH)
    command = f"""for directory in {shlex.quote(session.target.remote_root.as_posix())} {shlex.quote(path.parent.as_posix())}; do
    if [ ! -e "$directory" ] && [ ! -L "$directory" ]; then exit 0; fi
    [ -d "$directory" ] && [ -x "$directory" ] || {{ echo "Cannot access deployment directory: $directory" >&2; exit 1; }}
done
manifest={shlex.quote(path.as_posix())}
if [ -e "$manifest" ] || [ -L "$manifest" ]; then
    [ -f "$manifest" ] && [ -s "$manifest" ] || {{ echo "Invalid deployment manifest: $manifest" >&2; exit 1; }}
    {REMOTE_CAT_PATH} -- "$manifest"
fi"""
    raw_metadata = run_remote_shell_captured(session, command)
    if not raw_metadata:
        return None
    metadata = DeploymentMetadata.from_json(raw_metadata)
    if metadata.target_name != session.target.name:
        raise ValueError(
            f"Remote deployment metadata target {metadata.target_name!r} does not match {session.target.name!r}."
        )
    if pending and not metadata.source_paths:
        raise ValueError(f"{session.target.name} pending deployment has no source inventory.")
    return metadata


def stale_deployment_files(*, previous: DeploymentMetadata, current: DeploymentMetadata) -> list[Path]:
    current_paths: set[PurePosixPath] = set(current.source_paths)
    return [Path(path.as_posix()) for path in previous.source_paths if path not in current_paths]


def plan_target_update(
    session: RemoteSession, incoming: DeploymentMetadata, plan: SyncPlan, *,
    asset_digests: Mapping[Path, str], stack: ExitStack, release: bool,
) -> TargetUpdate:
    """Keep every possibly installed path recoverable across repeated interruptions."""
    active = read_deployment_metadata(session)
    pending = read_deployment_metadata(session, pending=True)
    name = session.target.name
    delete_files = list(plan.delete_files)
    # Keep installed optional files in the inventory when a checkout lacks them.
    assets = {PurePosixPath(path) for path in asset_digests}
    for path in TARGET_ASSETS.get(name, ()):
        if path not in asset_digests and any(
            previous and PurePosixPath(path) in previous.source_paths for previous in (active, pending)
        ):
            assets.add(PurePosixPath(path))
    candidate = replace(incoming, target_name=name, source_paths=(*incoming.source_paths, *assets))
    inventory = candidate
    if release:
        if active is not None:
            delete_files.extend(stale_deployment_files(previous=active, current=candidate))
        if pending is not None:
            stale = stale_deployment_files(previous=pending, current=candidate)
            delete_files.extend(stale)
            # Until cleanup succeeds the new pending file must still cover earlier attempts.
            if stale:
                inventory = replace(candidate, source_paths=(*candidate.source_paths, *(PurePosixPath(path) for path in stale)))
    elif pending is not None:
        raise RuntimeError(
            f"{name} has a pending update to {pending.revision}. "
            "Partial updates are unsafe. Run rupdater.py --release --restart."
        )
    elif active is not None and not incoming.revision.startswith(active.revision):
        raise RuntimeError(
            f"{name} is on {active.revision}, local HEAD is {incoming.revision}. "
            "Partial updates require matching revisions. Run rupdater.py --release --restart."
        )
    written = {Path(path) for path in candidate.source_paths}
    return TargetUpdate(
        session=session,
        pending=inventory,
        release=candidate if release else None,
        delete_files=tuple(path for path in dict.fromkeys(delete_files) if path not in written),
        asset_payloads=changed_asset_payloads(session, asset_digests, stack),
    )


def finish_target_update(update: TargetUpdate) -> None:
    if update.release is None:
        path = shlex.quote(PENDING_DEPLOYMENT_RELATIVE_PATH.as_posix())
        command = _require_pending_manifest(update.pending) + f"{REMOTE_RM_PATH} -- {path}"
        run_remote_project_command(update.session, command)
    else:
        activated = replace(update.release, deployed_at=datetime.now(timezone.utc))
        write_deployment_metadata(update.session, activated, expected_pending=update.pending)
        print(f"Activated release {activated.revision[:7]} on {activated.target_name}.")


def print_check_plan(
    target: RemoteTarget, files: list[Path], delete_files: tuple[Path, ...], *, assets: tuple[Path, ...],
) -> None:
    print(f"[check] {target.name} ({target.host})")
    for label, paths in (("write", files), ("write if changed", assets)):
        if paths:
            print(f"  {label}:")
            for path in paths:
                print(f"    {path.as_posix()} -> {remote_file_path(target, path).as_posix()}")
    if delete_files:
        print("  delete:")
        for path in delete_files:
            print(f"    {remote_file_path(target, path).as_posix()}")


def print_synced_files(target: RemoteTarget, files: list[Path], delete_files: list[Path]) -> None:
    print(f"Synced {target.name}: {len(files)} files written, {len(delete_files)} removed.")
    for path in files:
        log.info("Wrote %s -> %s", path.as_posix(), remote_file_path(target, path).as_posix())
    for path in delete_files:
        log.info("Deleted %s", remote_file_path(target, path).as_posix())


def restart_remote(session: RemoteSession, *, auto_restart_apps: bool = True) -> None:
    run_remote_project_command(
        session, build_remote_restart_command(session.target, auto_restart_apps=auto_restart_apps),
    )


def wait_for_remote_authority(session: RemoteSession) -> None:
    probe = "from rupdater import wait_for_authority_ready; wait_for_authority_ready()"
    # A Requests timeout limits socket inactivity, not the complete probe's duration.
    script = (
        "import subprocess, sys; "
        f"subprocess.run([sys.executable, '-c', {probe!r}], check=True, timeout={AUTHORITY_READY_TIMEOUT_SECONDS})"
    )
    run_remote_project_command(session, f"uv run --no-sync python -c {shlex.quote(script)}")


def ordered_restart_targets(targets: list[RemoteTarget]) -> list[RemoteTarget]:
    return [target for phase in RestartPhase for target in targets if target.restart_phase is phase]


def configured_targets(*, target_names: list[str], target_file: Path) -> list[RemoteTarget]:
    targets_by_name = load_remote_targets(target_file=target_file)
    selected_names = set(target_names) if target_names else set(targets_by_name)
    unknown_names = selected_names - targets_by_name.keys()
    if unknown_names:
        raise ValueError(
            f"Unknown targets: {', '.join(sorted(unknown_names))}. "
            f"Configured targets: {', '.join(targets_by_name)}."
        )
    selected: dict[tuple[str, PurePosixPath], RemoteTarget] = {}
    for name, target in targets_by_name.items():
        if name not in selected_names:
            continue
        installation = (target.ssh_destination, target.remote_root)
        if previous := selected.get(installation):
            raise ValueError(f"Targets {previous.name!r} and {name!r} refer to the same installation.")
        selected[installation] = target
    return list(selected.values())


def main() -> int:
    _set_stage(UpdateStage.STARTING)
    args = parse_args()
    require_program("git")

    targets: list[RemoteTarget] = configured_targets(target_names=args.targets, target_file=args.targets_file)
    if args.release:
        if args.check or args.dry:
            raise ValueError("--release cannot be combined with --check or --dry.")
        if not args.restart:
            raise ValueError("--release requires --restart so recorded deployment metadata matches running code.")

    preview: bool = args.check or args.dry
    if not preview:
        require_program("ssh")
        if any(target.password is not None for target in targets):
            require_program("sshpass")
    if preview:
        if frontend_exists():
            print("Preview uses existing frontend assets; deployment will rebuild them locally.")
    else:
        build_frontend()
    _set_stage(UpdateStage.PLAN)
    frontend_files: list[Path] = frontend_runtime_files(allow_missing=preview)
    assets_by_target = {target.name: target_assets(target) for target in targets}

    if args.release:
        if working_tree_status():
            release_message: str = prompt_release_message()
            _set_stage(UpdateStage.COMMIT)
            commit_release_changes(message=release_message)
        _set_stage(UpdateStage.PLAN)
        sync_plan = tracked_project_sync_plan()
    else:
        sync_plan = select_sync_plan(sync_all_tracked=args.all_tracked)
    files: list[Path] = planned_sync_files([*sync_plan.write_files, *frontend_files])
    if not args.release:
        print(f"Preparing to sync {len(files)} files")

    if args.dry:
        report_path: Path = write_dry_run_report(assets_by_target, sync_plan, files)
        print(f"Wrote dry run report to {report_path}")
        return 0

    if args.check:
        for target in targets:
            print_check_plan(target, files, sync_plan.delete_files, assets=assets_by_target[target.name])
        return 0

    _set_stage(UpdateStage.ARCHIVE)
    incoming = build_deployment_metadata(target_name=targets[0].name, source_files=tuple(files), release=args.release)
    if args.release:
        print(f"Preparing release {incoming.revision[:7]} to sync {len(files)} files")
    archive_bytes = build_sync_archive(files, revision=incoming.revision if args.release else None)
    asset_paths = {path for paths in assets_by_target.values() for path in paths}
    asset_digests = {path: asset_digest(path) for path in asset_paths}
    updates: dict[str, TargetUpdate] = {}

    with tempfile.TemporaryDirectory(prefix="yukibot-ssh-") as directory, ExitStack() as sessions:
        control_directory = Path(directory)
        for index, target in enumerate(targets, start=1):
            detail = f"{target.name} ({index}/{len(targets)})"
            _set_stage(UpdateStage.CONNECT, detail)
            print(f"==> Checking {target.name} ({target.host})")
            session = open_remote_session(target, control_directory)
            sessions.callback(close_remote_session, session)
            _set_stage(UpdateStage.CHECK, detail)
            updates[target.name] = plan_target_update(
                session, incoming, sync_plan, release=args.release, stack=sessions,
                asset_digests={path: asset_digests[path] for path in assets_by_target[target.name]},
            )

        runtime = prepare_remote_environments(
            tuple(update.session for update in updates.values()), archive_bytes, update_uv=not args.no_uv_update,
        )
        for index, target in enumerate(targets, start=1):
            detail = f"{target.name} ({index}/{len(targets)})"
            print(f"==> Updating {target.name} ({target.host})")
            update = updates[target.name]
            session = update.session
            delete_files = list(update.delete_files)
            _set_stage(UpdateStage.PENDING, detail)
            write_deployment_metadata(session, update.pending, pending=True)
            _set_stage(UpdateStage.TRANSFER, detail)
            sync_files(session, archive_bytes)
            for path, payload in update.asset_payloads.items():
                sync_target_asset(session, path, payload)
            _set_stage(UpdateStage.DELETE, detail)
            delete_remote_files(session, delete_files)
            _set_stage(UpdateStage.DEPENDENCIES, detail)
            run_remote_project_command(session, runtime.sync_command)
            if not args.restart:
                _set_stage(UpdateStage.METADATA, detail)
                finish_target_update(update)
            print_synced_files(target, [*files, *update.asset_payloads], delete_files)

        if args.restart:
            for index, target in enumerate(ordered_restart_targets(targets)):
                detail = f"{target.name} ({index + 1}/{len(targets)})"
                if index:
                    _set_stage(UpdateStage.RESTART_WAIT, detail)
                    print(f"Waiting {RESTART_INTERVAL_SECONDS}s before restarting {target.name}")
                    time.sleep(RESTART_INTERVAL_SECONDS)
                _set_stage(UpdateStage.RESTART, detail)
                update = updates[target.name]
                session = update.session
                restart_remote(session, auto_restart_apps=not args.no_auto_restart)
                _set_stage(UpdateStage.READINESS, detail)
                wait_for_remote_authority(session)
                _set_stage(UpdateStage.METADATA, detail)
                finish_target_update(update)

    return 0


def run_logged() -> int:
    """Keep deployment diagnostics locally, including failures before SSH starts."""
    from logging_support import SessionRotatingFileHandler

    log_path = REPO_ROOT / UPDATER_LOG_RELATIVE_PATH
    handler = SessionRotatingFileHandler(log_path, encoding="utf-8", errors="backslashreplace")
    handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
    previous_level = log.level
    log.setLevel(logging.INFO)
    log.addHandler(handler)
    try:
        with (
            _UpdaterStatus(sys.stdout) as status,
            redirect_stdout(_LoggedOutput(sys.stdout, status=status)),
            redirect_stderr(_LoggedOutput(sys.stderr, status=status, error=True)),
        ):
            print(f"Updater log: {log_path}")
            print(f"Command: {shlex.join(sys.argv)}")
            try:
                return_code = main()
            except SystemExit as xcp:
                if isinstance(xcp.code, int):
                    return_code = xcp.code
                else:
                    return_code = 0 if xcp.code is None else 1
                    if xcp.code is not None:
                        print(xcp.code, file=sys.stderr)
            except KeyboardInterrupt:
                print("Updater interrupted (exit status 130).", file=sys.stderr)
                return 130
            except Exception as xcp:
                if isinstance(xcp, subprocess.CalledProcessError):
                    stdout = cast(str | bytes | None, xcp.stdout)
                    stderr = cast(str | bytes | None, xcp.stderr)
                    if isinstance(stdout, str) and stdout:
                        print(stdout.rstrip("\n"), file=sys.stderr)
                    if stderr:
                        text = stderr.decode("utf-8", errors="replace") if isinstance(stderr, bytes) else stderr
                        print(text.rstrip("\n"), file=sys.stderr)
                traceback.print_exc()
                print("Updater failed (exit status 1).", file=sys.stderr)
                return 1
            print(f"Updater finished (exit status {return_code}).", file=sys.stderr if return_code else sys.stdout)
            return return_code
    finally:
        log.removeHandler(handler)
        handler.close()
        log.setLevel(previous_level)


if __name__ == "__main__":
    sys.exit(run_logged())
