from __future__ import annotations

import asyncio
from contextlib import contextmanager
import enum
import logging
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Coroutine, Generator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol, assert_never, cast

from pydantic import BaseModel, ConfigDict, Field

import _errors
import config
from _async_utils import cancel_task_threadsafe, create_deferred_task, run_blocking
from _json_data import is_list, is_mapping
from _utils import Utilities
from apps._config import App_Config, AppVersion, SteamUpdateBranch, SteamUpdateConfig
from apps._logs import STEAM_UPDATE_LOG
from apps._steam import (
    build_steamcmd_login_arguments,
    cached_steam_update_branches,
    load_steam_update_branches,
    merge_steam_update_branches,
    parse_steam_keyvalues_mapping,
    steam_update_branch_cache_is_fresh,
    steam_update_preset_for_scope,
)

log = logging.getLogger(__name__)


class AppUpdateProviderKind(enum.StrEnum):
    STEAMCMD = "steamcmd"
    FACTORIO = "factorio"


class AppUpdateOperationKind(enum.StrEnum):
    UPDATE = "update"
    VERIFY = "verify"

    @property
    def display_label(self) -> str:
        match self:
            case AppUpdateOperationKind.UPDATE:
                return "Update"
            case AppUpdateOperationKind.VERIFY:
                return "Verify / repair"
            case _:
                assert_never(self)


class UpdateBranchConflict(RuntimeError):
    """The branch selection no longer matches the operator's view."""


class AppUpdateTarget(BaseModel):
    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    expected_branch_id: str = Field(min_length=1)
    update_branch_id: str = Field(min_length=1)

    def require_current(self, saved_branch_id: str) -> None:
        if self.expected_branch_id.casefold() != saved_branch_id.casefold():
            raise UpdateBranchConflict("The saved update branch changed. Review the refreshed target and try again.")


class AppUpdateState(enum.StrEnum):
    IDLE = "idle"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


type SteamCmdOutputHandler = Callable[[str, str], None]

_STEAMCMD_ERROR_OUTPUT_LINE_LIMIT = 4
_STEAM_BRANCH_REFRESH_RETRY_SECONDS = 5 * 60.0


def redact_steamcmd_output(
    *,
    text: str,
    steam_update: SteamUpdateConfig | None = None,
    additional_secrets: Sequence[str | None] = (),
) -> str:
    """Strip terminal controls and redact SteamCMD credentials and related secrets."""

    return _redact_steamcmd_text(
        text=text,
        secrets=(
            steam_update.login.password if steam_update is not None else None,
            steam_update.selected_branch_config.beta_password if steam_update is not None else None,
            *additional_secrets,
        ),
    )


def resolve_steamcmd_command_prefix(steam_update: SteamUpdateConfig) -> tuple[str, ...]:
    """Resolve the executable used for one SteamCMD operation."""

    bot_config = config.load_bot_configuration(Path("configuration.json"))
    configured_command = bot_config.steamcmd_path
    if steam_update.steamcmd_executable != "steamcmd":
        configured_command = steam_update.steamcmd_executable
    return config.steamcmd_command_prefix(configured_command)


def build_steamcmd_command(
    *,
    steam_update: SteamUpdateConfig,
    install_dir: Path,
    branch: SteamUpdateBranch,
    validate: bool,
    command_prefix: tuple[str, ...] | None = None,
) -> list[str]:
    """Build a SteamCMD app-update command without exposing credentials in logs."""

    command: list[str] = [
        *(resolve_steamcmd_command_prefix(steam_update) if command_prefix is None else command_prefix),
        "+force_install_dir",
        str(install_dir),
        *build_steamcmd_login_arguments(steam_update),
    ]
    command.extend(["+app_update", str(steam_update.app_id), "-beta", branch.branch_id])
    if branch.beta_password is not None:
        command.extend(["-betapassword", branch.beta_password])
    if validate:
        command.append("validate")
    command.append("+quit")
    return command


async def run_steamcmd_command(
    *,
    command: list[str],
    cwd: Path,
    on_output: SteamCmdOutputHandler | None = None,
) -> bool:
    """Run SteamCMD and stream its output to an optional status sink."""

    success_markers = ("Success! App", "Success! Verified")
    success_marker_seen = False

    def handle_output(source: str, line: str) -> None:
        nonlocal success_marker_seen
        if source == "stdout" and line.lstrip().startswith(success_markers):
            success_marker_seen = True
        if on_output is not None:
            on_output(source, line)

    process = await asyncio.create_subprocess_exec(
        *command,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout_lines: deque[str] = deque(maxlen=_STEAMCMD_ERROR_OUTPUT_LINE_LIMIT)
    stderr_lines: deque[str] = deque(maxlen=_STEAMCMD_ERROR_OUTPUT_LINE_LIMIT)
    try:
        await asyncio.gather(
            _consume_steamcmd_stream(process.stdout, source="stdout", sink=stdout_lines, on_output=handle_output),
            _consume_steamcmd_stream(process.stderr, source="stderr", sink=stderr_lines, on_output=handle_output),
        )
        return_code = await process.wait()
    except BaseException:
        if process.returncode is None:
            try:
                process.terminate()
                await process.wait()
            except ProcessLookupError:
                pass
        raise
    stdout_text = "\n".join(stdout_lines)
    stderr_text = "\n".join(stderr_lines)
    if return_code != 0:
        raise RuntimeError(_command_error_text(command=command, stdout_text=stdout_text, stderr_text=stderr_text))
    return success_marker_seen


async def _consume_steamcmd_stream(
    stream: asyncio.StreamReader | None,
    *,
    source: str,
    sink: deque[str],
    on_output: SteamCmdOutputHandler | None,
) -> None:
    if stream is None:
        return
    while True:
        try:
            chunk = await stream.readuntil((b"\n", b"\r"))
        except asyncio.IncompleteReadError as error:
            chunk = error.partial
        if not chunk:
            return
        line = _clean_steamcmd_text(chunk.decode(config.STR_ENCODE, errors="replace")).rstrip("\r\n")
        if not line:
            continue
        sink.append(line)
        if on_output is not None:
            on_output(source, line)


@dataclass(frozen=True, slots=True)
class AppUpdateBranchState:
    branch_id: str
    label: str
    selected: bool

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> "AppUpdateBranchState":
        branch_id = payload.get("branch_id")
        label = payload.get("label")
        selected = payload.get("selected")
        if not isinstance(branch_id, str) or not branch_id.strip():
            raise ValueError("App update branch id is invalid.")
        if not isinstance(label, str) or not label.strip():
            raise ValueError("App update branch label is invalid.")
        if not isinstance(selected, bool):
            raise ValueError("App update branch selected state is invalid.")
        return cls(branch_id=branch_id.strip(), label=label.strip(), selected=selected)

    def to_mapping(self) -> dict[str, object]:
        return {
            "branch_id": self.branch_id,
            "label": self.label,
            "selected": self.selected,
        }


@dataclass(frozen=True, slots=True)
class AppUpdateStatus:
    state: AppUpdateState
    summary: str
    operation_kind: AppUpdateOperationKind | None = None
    progress_percent: float | None = None
    detail: str | None = None
    log_lines: tuple[str, ...] = ()
    started_at_unix_ms: int | None = None
    finished_at_unix_ms: int | None = None

    @property
    def running(self) -> bool:
        return self.state is AppUpdateState.RUNNING

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> "AppUpdateStatus":
        raw_state = payload.get("state")
        summary = payload.get("summary")
        raw_operation_kind = payload.get("operation_kind")
        progress_percent = payload.get("progress_percent")
        detail = payload.get("detail")
        raw_log_lines = payload.get("log_lines", [])
        started_at_unix_ms = payload.get("started_at_unix_ms")
        finished_at_unix_ms = payload.get("finished_at_unix_ms")
        if not isinstance(raw_state, str):
            raise ValueError("App update status state is invalid.")
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("App update status summary is invalid.")
        if raw_operation_kind is not None and not isinstance(raw_operation_kind, str):
            raise ValueError("App update status operation kind is invalid.")
        if progress_percent is not None and not isinstance(progress_percent, (int, float)):
            raise ValueError("App update status progress percent is invalid.")
        if detail is not None and not isinstance(detail, str):
            raise ValueError("App update status detail is invalid.")
        if not is_list(raw_log_lines):
            raise ValueError("App update status log lines are invalid.")
        if started_at_unix_ms is not None and (
            isinstance(started_at_unix_ms, bool) or not isinstance(started_at_unix_ms, int)
        ):
            raise ValueError("App update status started timestamp is invalid.")
        if finished_at_unix_ms is not None and (
            isinstance(finished_at_unix_ms, bool) or not isinstance(finished_at_unix_ms, int)
        ):
            raise ValueError("App update status finished timestamp is invalid.")
        try:
            state = AppUpdateState(raw_state)
        except ValueError as xcp:
            raise ValueError("App update status state is invalid.") from xcp
        operation_kind: AppUpdateOperationKind | None = None
        if raw_operation_kind is not None:
            try:
                operation_kind = AppUpdateOperationKind(raw_operation_kind)
            except ValueError as xcp:
                raise ValueError("App update status operation kind is invalid.") from xcp
        log_lines: list[str] = []
        for raw_line in raw_log_lines:
            if not isinstance(raw_line, str):
                raise ValueError("App update status log lines are invalid.")
            log_lines.append(raw_line)
        progress_value = float(progress_percent) if progress_percent is not None else None
        if progress_value is not None and not 0.0 <= progress_value <= 100.0:
            raise ValueError("App update status progress percent is invalid.")
        return cls(
            state=state,
            summary=summary.strip(),
            operation_kind=operation_kind,
            progress_percent=progress_value,
            detail=detail.strip() if isinstance(detail, str) and detail.strip() else None,
            log_lines=tuple(log_lines),
            started_at_unix_ms=started_at_unix_ms,
            finished_at_unix_ms=finished_at_unix_ms,
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "state": self.state.value,
            "summary": self.summary,
            "operation_kind": self.operation_kind.value if self.operation_kind is not None else None,
            "progress_percent": self.progress_percent,
            "detail": self.detail,
            "log_lines": list(self.log_lines),
            "started_at_unix_ms": self.started_at_unix_ms,
            "finished_at_unix_ms": self.finished_at_unix_ms,
        }


@dataclass(frozen=True, slots=True)
class SteamAppManifestState:
    app_id: int
    build_id: int | None = None
    branch_id: str | None = None

    @property
    def build_label(self) -> str | None:
        if self.build_id is None:
            return None
        return str(self.build_id)


@dataclass(frozen=True, slots=True)
class AppUpdateInfo:
    provider_kind: AppUpdateProviderKind
    provider_label: str
    selected_branch_id: str
    selected_branch_label: str
    branches: tuple[AppUpdateBranchState, ...]
    supports_verify: bool = False
    app_id: int | None = None
    installed_build_id: int | None = None
    installed_branch_id: str | None = None

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> "AppUpdateInfo":
        raw_provider_kind = payload.get("provider_kind")
        provider_label = payload.get("provider_label")
        selected_branch_id = payload.get("selected_branch_id")
        selected_branch_label = payload.get("selected_branch_label")
        supports_verify = payload.get("supports_verify", False)
        app_id = payload.get("app_id")
        installed_build_id = payload.get("installed_build_id")
        installed_branch_id = payload.get("installed_branch_id")
        raw_branches = payload.get("branches")
        if not isinstance(raw_provider_kind, str):
            raise ValueError("App update provider kind is invalid.")
        if not isinstance(provider_label, str) or not provider_label.strip():
            raise ValueError("App update provider label is invalid.")
        if not isinstance(selected_branch_id, str) or not selected_branch_id.strip():
            raise ValueError("App update selected branch id is invalid.")
        if not isinstance(selected_branch_label, str) or not selected_branch_label.strip():
            raise ValueError("App update selected branch label is invalid.")
        if not isinstance(supports_verify, bool):
            raise ValueError("App update supports_verify is invalid.")
        if app_id is not None and not isinstance(app_id, int):
            raise ValueError("App update app id is invalid.")
        if installed_build_id is not None and (
            isinstance(installed_build_id, bool) or not isinstance(installed_build_id, int)
        ):
            raise ValueError("App update installed build id is invalid.")
        if installed_branch_id is not None and (
            not isinstance(installed_branch_id, str) or not installed_branch_id.strip()
        ):
            raise ValueError("App update installed branch id is invalid.")
        if not is_list(raw_branches):
            raise ValueError("App update branches are invalid.")
        try:
            provider_kind = AppUpdateProviderKind(raw_provider_kind)
        except ValueError as xcp:
            raise ValueError("App update provider kind is invalid.") from xcp
        branches = tuple(
            AppUpdateBranchState.from_mapping(_mapping(item, label="app update branch")) for item in raw_branches
        )
        return cls(
            provider_kind=provider_kind,
            provider_label=provider_label.strip(),
            selected_branch_id=selected_branch_id.strip(),
            selected_branch_label=selected_branch_label.strip(),
            branches=branches,
            supports_verify=supports_verify,
            app_id=app_id,
            installed_build_id=installed_build_id,
            installed_branch_id=installed_branch_id.strip() if isinstance(installed_branch_id, str) else None,
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "provider_kind": self.provider_kind.value,
            "provider_label": self.provider_label,
            "selected_branch_id": self.selected_branch_id,
            "selected_branch_label": self.selected_branch_label,
            "branches": [branch.to_mapping() for branch in self.branches],
            "supports_verify": self.supports_verify,
            "app_id": self.app_id,
            "installed_build_id": self.installed_build_id,
            "installed_branch_id": self.installed_branch_id,
        }


@dataclass(frozen=True, slots=True)
class AppUpdateOperationResult:
    kind: AppUpdateOperationKind
    message: str
    version_text: str | None = None
    selected_branch_id: str | None = None
    selected_branch_label: str | None = None


class UpdateManagerApp(Protocol):
    friendly: str
    scope: str
    directory: Path
    dir_log: Path

    @property
    def cfg(self) -> App_Config: ...

    @property
    def mods(self) -> object | None: ...

    def apply_version(self, version: AppVersion | str | None, *, persist: bool) -> bool: ...

    def check_running(self) -> bool: ...

    def detect_installed_version(self) -> AppVersion | None: ...

    def persist_instance_config_overrides(self) -> None: ...


class Update_Manager:
    version: tuple[int, ...] | None = None

    def __init__(self, app: UpdateManagerApp, *, base: bool = False, mods: bool = False) -> None:
        self.app = app
        self.can_base = base
        self.can_mods = mods if app.mods else False
        self._state_lock = threading.Lock()
        self._operation_running = False
        self._changing_saves = False
        self._active_task: asyncio.Task[AppUpdateOperationResult] | None = None
        self._status: AppUpdateStatus = AppUpdateStatus(
            state=AppUpdateState.IDLE,
            summary="Ready",
        )
        self._log_tail: deque[str] = deque(maxlen=80)

    def _mark_running_locked(self, kind: AppUpdateOperationKind) -> None:
        self._operation_running = True
        self._log_tail.clear()
        self._status = AppUpdateStatus(
            state=AppUpdateState.RUNNING,
            summary=f"Starting {kind.value}...",
            operation_kind=kind,
            progress_percent=0.0,
            started_at_unix_ms=_unix_ms_now(),
        )

    def _launch_operation(self, worker: Coroutine[object, object, AppUpdateOperationResult]) -> None:
        try:
            task = create_deferred_task(worker, name=f"update-{self.app.friendly}")
        except BaseException:
            self._release_operation()
            raise
        with self._state_lock:
            self._active_task = task
        task.add_done_callback(self._background_done)

    def _background_done(self, task: asyncio.Task[AppUpdateOperationResult]) -> None:
        if task.cancelled():
            # A task cancelled before its first step never entered the worker's finally block.
            if self._active_task is task:
                self._release_operation()
        else:
            error = task.exception()
            if error is not None:
                log.warning("App update task failed: app=%s error=%s", self.app.friendly, error)

    def _release_operation(self) -> None:
        with self._state_lock:
            if self._status.running:
                self._status = replace(
                    self._status, state=AppUpdateState.FAILED, summary="Update task stopped.",
                    finished_at_unix_ms=_unix_ms_now(),
                )
            self._operation_running = False
            self._active_task = None

    def _finish_operation(
        self,
        *,
        state: AppUpdateState,
        summary: str,
        detail: str | None,
        progress_percent: float | None = None,
    ) -> None:
        finished_at_unix_ms = _unix_ms_now()
        with self._state_lock:
            self._status = replace(
                self._status,
                state=state,
                summary=summary,
                detail=detail,
                progress_percent=progress_percent,
                log_lines=tuple(self._log_tail),
                finished_at_unix_ms=finished_at_unix_ms,
            )

    def cancel_pending(self) -> None:
        """Stop a node-owned update when the node is shutting down."""
        with self._state_lock:
            task = self._active_task
        if task is not None:
            cancel_task_threadsafe(task)

    def on_completion(self, callback: Callable[[], None]) -> None:
        """Invalidate cached app data once the node-owned task has settled."""
        with self._state_lock:
            task = self._active_task
        if task is None:
            callback()
        else:
            task.add_done_callback(lambda _: callback())

    @contextmanager
    def reserve_save_storage(self) -> Generator[None]:
        """Exclude update and verification without holding a thread lock across awaits."""
        with self._state_lock:
            if self._operation_running or self._changing_saves:
                raise RuntimeError("An update or save change is already in progress.")
            self._changing_saves = True
        try:
            yield
        finally:
            with self._state_lock:
                self._changing_saves = False

    def _require_update_idle(self) -> None:
        if self._changing_saves:
            raise RuntimeError("A save change is in progress.")
        if self._operation_running:
            raise RuntimeError(f"{self.app.friendly} already has an update operation in progress.")

    @property
    def supports_verify(self) -> bool:
        """Return whether this updater can verify its selected installation."""

        return False

    @staticmethod
    def stringise(version: tuple[int, ...]) -> str:
        return ".".join(map(str, version))

    @staticmethod
    def extract_version(line: str, regex: re.Pattern[str]) -> tuple[int, ...] | None:
        match = regex.search(line)
        ver = match.group(1) if match else None
        return tuple(map(int, ver.split("."))) if ver else None

    def info(self) -> AppUpdateInfo | None:
        return None

    def select_branch(self, branch_id: str) -> AppUpdateInfo:
        del branch_id
        raise _errors.UnsupportedUpdate("Branch selection is not supported")

    def status(self) -> AppUpdateStatus | None:
        return None

    def start_operation(self, kind: AppUpdateOperationKind, target: AppUpdateTarget) -> AppUpdateOperationResult:
        del kind, target
        raise _errors.UnsupportedUpdate("Background updates are not supported")

    async def update_selected(self) -> AppUpdateOperationResult:
        previous_version = self.stringise(self.version) if self.version is not None else None
        version_text = await self.base()
        if version_text is None:
            return AppUpdateOperationResult(
                kind=AppUpdateOperationKind.UPDATE,
                message=f"No new update found for {self.app.friendly}.",
            )
        if previous_version is None:
            message = f"Updated {self.app.friendly} to {version_text}."
        else:
            message = f"Updated {self.app.friendly} from {previous_version} to {version_text}."
        return AppUpdateOperationResult(
            kind=AppUpdateOperationKind.UPDATE,
            message=message,
            version_text=version_text,
        )

    async def verify_selected(self) -> AppUpdateOperationResult:
        raise _errors.UnsupportedUpdate("Verification is not supported")

    async def base(self) -> str | None:
        if not self.can_base:
            raise _errors.UnsupportedUpdate("Base updating not supported")

    async def mods(self) -> list[str] | None:
        if not self.can_mods:
            raise _errors.UnsupportedUpdate("Mod updating not supported")


class SteamCmd_Update_Manager(Update_Manager):
    @property
    def supports_verify(self) -> bool:
        return True

    def __init__(self, app: UpdateManagerApp) -> None:
        super().__init__(app, base=True, mods=False)
        steam_update = self._steam_update_config()
        self._steamcmd_command_prefix: tuple[str, ...] = resolve_steamcmd_command_prefix(steam_update)
        self._app_id: int = steam_update.app_id
        self._last_logged_manifest_signature: tuple[int, str | None, int | None] | None = None
        self._branch_refresh_task: asyncio.Task[None] | None = None
        self._next_branch_refresh_at_seconds: float = 0.0

    def info(self) -> AppUpdateInfo:
        steam_update = self._steam_update_config()
        self._schedule_branch_refresh(steam_update)
        branches = self._available_branches(steam_update)
        selected_branch = self._available_branch(branches, steam_update.selected_branch)
        installed_manifest = self._safe_read_installed_manifest()
        return AppUpdateInfo(
            provider_kind=AppUpdateProviderKind.STEAMCMD,
            provider_label="SteamCMD",
            app_id=steam_update.app_id,
            selected_branch_id=selected_branch.branch_id,
            selected_branch_label=selected_branch.display_label,
            branches=tuple(
                AppUpdateBranchState(
                    branch_id=branch.branch_id,
                    label=branch.display_label,
                    selected=branch.branch_id.casefold() == steam_update.selected_branch.casefold(),
                )
                for branch in branches
            ),
            supports_verify=self.supports_verify,
            installed_build_id=installed_manifest.build_id if installed_manifest is not None else None,
            installed_branch_id=installed_manifest.branch_id if installed_manifest is not None else None,
        )

    def select_branch(self, branch_id: str) -> AppUpdateInfo:
        with self._state_lock:
            self._require_update_idle()
            steam_update = self._steam_update_config()
            preset = steam_update_preset_for_scope(self.app.scope)
            if preset is not None:
                branch_id = preset.validate_selected_branch(branch_id)
            try:
                branch = self._available_branch(self._available_branches(steam_update), branch_id)
            except ValueError:
                branch = SteamUpdateBranch(branch_id=branch_id)
            self._save_branch_locked(steam_update, branch)
        return self.info()

    def _save_branch_locked(self, steam_update: SteamUpdateConfig, branch: SteamUpdateBranch) -> None:
        if branch.branch_id.casefold() == steam_update.selected_branch.casefold():
            return
        next_update = steam_update.with_selected_branch(branch, add_if_missing=True)
        preset = steam_update_preset_for_scope(self.app.scope)
        if preset is not None:
            next_update = preset.normalise_config(next_update)
        cfg = self._app_config()
        previous = cfg.steam_update
        cfg.steam_update = next_update
        try:
            self.app.persist_instance_config_overrides()
        except Exception:
            cfg.steam_update = previous
            raise
        log.info("Selected Steam update branch for %s: %s", self.app.friendly, branch.branch_id)

    def status(self) -> AppUpdateStatus:
        with self._state_lock:
            return self._status

    async def update_selected(self) -> AppUpdateOperationResult:
        branch = self._begin_selected_operation(AppUpdateOperationKind.UPDATE)
        return await self._run_started_operation(kind=AppUpdateOperationKind.UPDATE, branch=branch)

    async def verify_selected(self) -> AppUpdateOperationResult:
        branch = self._begin_selected_operation(AppUpdateOperationKind.VERIFY)
        return await self._run_started_operation(kind=AppUpdateOperationKind.VERIFY, branch=branch)

    async def base(self) -> str | None:
        result = await self.update_selected()
        return result.version_text

    def start_operation(self, kind: AppUpdateOperationKind, target: AppUpdateTarget) -> AppUpdateOperationResult:
        branch = self._begin_selected_operation(kind, target)
        log.info(
            "Starting Steam update task: app=%s kind=%s branch=%s",
            self.app.friendly,
            kind.value,
            branch.branch_id,
        )
        self._launch_operation(self._run_started_operation(kind=kind, branch=branch))
        return AppUpdateOperationResult(
            kind=kind,
            message=f"Started {kind.value} for {self.app.friendly} on Steam branch {branch.display_label}.",
            selected_branch_id=branch.branch_id,
            selected_branch_label=branch.display_label,
        )

    def _begin_selected_operation(
        self, kind: AppUpdateOperationKind, target: AppUpdateTarget | None = None,
    ) -> SteamUpdateBranch:
        if self.app.check_running():
            raise RuntimeError(f"{self.app.friendly} must be stopped before {kind.value}.")
        with self._state_lock:
            self._require_update_idle()
            steam_update = self._steam_update_config()
            branch_id = steam_update.selected_branch
            if target is not None:
                target.require_current(branch_id)
                branch_id = target.update_branch_id
            branches = self._available_branches(steam_update)
            try:
                branch = self._available_branch(branches, branch_id)
            except ValueError as error:
                raise UpdateBranchConflict("The selected Steam branch is no longer available.") from error
            self._save_branch_locked(steam_update, branch)
            self._mark_running_locked(kind)
            return branch

    async def _run_started_operation(
        self,
        *,
        kind: AppUpdateOperationKind,
        branch: SteamUpdateBranch,
    ) -> AppUpdateOperationResult:
        validate = kind is AppUpdateOperationKind.VERIFY
        log.info(
            "Steam update task running: app=%s kind=%s branch=%s validate=%s",
            self.app.friendly,
            kind.value,
            branch.branch_id,
            validate,
        )
        try:
            self._reset_command_log(kind=kind, branch=branch)
            completed = await self._run_steamcmd(branch=branch, validate=validate)
            if not completed:
                raise RuntimeError(f"SteamCMD did not complete {kind.value} for {self.app.friendly}.")
            manifest_state = await run_blocking(self._safe_read_installed_manifest)
            detected_version = await run_blocking(self._detect_installed_version)
            resolved_version = self._version_with_manifest_data(detected_version, manifest_state)
            version_text: str | None = None
            if resolved_version is not None:
                self.app.apply_version(resolved_version, persist=True)
                version_text = resolved_version.display_value
            steam_build_text = manifest_state.build_label if manifest_state is not None else None
            if kind is AppUpdateOperationKind.VERIFY:
                message = f"Verified {self.app.friendly} on Steam branch {branch.display_label}."
                if steam_build_text is not None:
                    message = f"{message} Steam build {steam_build_text}."
            elif version_text is not None:
                message = f"Updated {self.app.friendly} on Steam branch {branch.display_label} to {version_text}."
            elif steam_build_text is not None:
                message = f"Updated {self.app.friendly} on Steam branch {branch.display_label} to Steam build {steam_build_text}."
            else:
                message = f"Updated {self.app.friendly} on Steam branch {branch.display_label}."
            self._finish_operation(
                state=AppUpdateState.SUCCEEDED,
                summary=message,
                detail=None,
                progress_percent=100.0,
            )
            log.info(
                "Steam update task completed: app=%s kind=%s branch=%s version=%s steam_build=%s",
                self.app.friendly,
                kind.value,
                branch.branch_id,
                version_text,
                steam_build_text,
            )
            return AppUpdateOperationResult(
                kind=kind,
                message=message,
                version_text=version_text,
                selected_branch_id=branch.branch_id,
                selected_branch_label=branch.display_label,
            )
        except (Exception, asyncio.CancelledError) as xcp:
            self._finish_operation(
                state=AppUpdateState.FAILED,
                summary=f"{kind.value.title()} failed for {self.app.friendly}.",
                detail="Operation cancelled." if isinstance(xcp, asyncio.CancelledError) else str(xcp),
            )
            log.warning(
                "Steam update task failed: app=%s kind=%s branch=%s error=%s",
                self.app.friendly,
                kind.value,
                branch.branch_id,
                xcp,
            )
            raise
        finally:
            self._release_operation()

    async def _run_steamcmd(self, *, branch: SteamUpdateBranch, validate: bool) -> bool:
        install_dir = str(self.app.directory)
        steam_update = self._steam_update_config()
        command = self._steamcmd_command(branch=branch, validate=validate)
        log.info(
            "Running SteamCMD: app=%s cwd=%s command=%s",
            self.app.friendly,
            install_dir,
            _display_command(command),
        )
        completed = await run_steamcmd_command(
            command=command,
            cwd=Path(install_dir),
            on_output=lambda source, line: self._record_output_line(
                source=source,
                line=line,
                steam_update=steam_update,
            ),
        )
        log.info(
            "SteamCMD finished: app=%s success=%s",
            self.app.friendly,
            completed,
        )
        return completed

    def _steamcmd_command(self, *, branch: SteamUpdateBranch, validate: bool) -> list[str]:
        steam_update = self._steam_update_config()
        return build_steamcmd_command(
            steam_update=steam_update,
            install_dir=self.app.directory,
            branch=branch,
            validate=validate,
            command_prefix=self._steamcmd_command_prefix,
        )

    def _detect_installed_version(self) -> AppVersion | None:
        return self.app.detect_installed_version()

    def installed_manifest_version(self) -> AppVersion | None:
        """Return the installed Steam build as a version when no semantic version is available."""

        return self._manifest_version(self._safe_read_installed_manifest())

    @staticmethod
    def _manifest_version(manifest_state: SteamAppManifestState | None) -> AppVersion | None:
        if manifest_state is None or manifest_state.build_id is None:
            return None
        return AppVersion(
            steam_build=manifest_state.build_id,
            steam_branch=manifest_state.branch_id,
        )

    def _version_with_manifest_data(
        self,
        version: AppVersion | None,
        manifest_state: SteamAppManifestState | None,
    ) -> AppVersion | None:
        if manifest_state is None:
            return version
        base_version = version if version is not None else self._app_config().version
        if base_version is None:
            return self._manifest_version(manifest_state)
        if manifest_state.build_id is None and base_version.main is None:
            return base_version
        return AppVersion.model_validate(
            {
                **base_version.model_dump(),
                "steam_build": manifest_state.build_id,
                "steam_branch": manifest_state.branch_id,
            }
        )

    def _read_installed_manifest(self) -> SteamAppManifestState | None:
        manifest_path = self._installed_manifest_path()
        if manifest_path is None:
            return None
        return read_steam_app_manifest(manifest_path, app_id=self._app_id)

    def _safe_read_installed_manifest(self) -> SteamAppManifestState | None:
        try:
            manifest_state = self._read_installed_manifest()
        except Exception as xcp:
            log.warning("Failed to parse Steam app manifest for %s: %s", self.app.friendly, xcp)
            return None
        if manifest_state is not None:
            manifest_signature = (
                manifest_state.app_id,
                manifest_state.branch_id,
                manifest_state.build_id,
            )
            if manifest_signature != self._last_logged_manifest_signature:
                log.info(
                    "Steam app manifest loaded: app=%s app_id=%s branch=%s build=%s",
                    self.app.friendly,
                    manifest_state.app_id,
                    manifest_state.branch_id,
                    manifest_state.build_id,
                )
                self._last_logged_manifest_signature = manifest_signature
        return manifest_state

    def _installed_manifest_path(self) -> Path | None:
        return find_steam_app_manifest(self.app.directory, app_id=self._app_id)

    def _steam_update_config(self) -> SteamUpdateConfig:
        cfg = self._app_config()
        steam_update = cfg.steam_update
        if steam_update is None:
            raise _errors.UnsupportedUpdate(f"{self.app.friendly} does not have a Steam update configuration.")
        preset = steam_update_preset_for_scope(self.app.scope)
        return steam_update if preset is None else preset.normalise_config(steam_update)

    def _available_branches(self, steam_update: SteamUpdateConfig) -> tuple[SteamUpdateBranch, ...]:
        discovered_branches = cached_steam_update_branches(steam_update.app_id, allow_stale=True) or ()
        available_config = steam_update.model_copy(
            update={"branches": merge_steam_update_branches(discovered_branches, steam_update.branches)}
        )
        preset = steam_update_preset_for_scope(self.app.scope)
        return available_config.branches if preset is None else preset.normalise_config(available_config).branches

    def _schedule_branch_refresh(self, steam_update: SteamUpdateConfig) -> None:
        if steam_update_branch_cache_is_fresh(steam_update.app_id):
            return
        with self._state_lock:
            if time.monotonic() < self._next_branch_refresh_at_seconds:
                return
            if self._branch_refresh_task is not None and not self._branch_refresh_task.done():
                return
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            self._branch_refresh_task = loop.create_task(
                self._refresh_available_branches(steam_update),
                name=f"steam-branch-refresh-{self.app.friendly}",
            )

    async def _refresh_available_branches(self, steam_update: SteamUpdateConfig) -> None:
        try:
            await load_steam_update_branches(
                steam_update,
                command_prefix=self._steamcmd_command_prefix,
                working_directory=self.app.dir_log,
            )
        except Exception as xcp:
            with self._state_lock:
                self._next_branch_refresh_at_seconds = time.monotonic() + _STEAM_BRANCH_REFRESH_RETRY_SECONDS
            log.warning("Unable to refresh Steam branches: app=%s error=%s", self.app.friendly, xcp)
        else:
            with self._state_lock:
                self._next_branch_refresh_at_seconds = 0.0

    @staticmethod
    def _available_branch(
        branches: tuple[SteamUpdateBranch, ...],
        branch_id: str,
    ) -> SteamUpdateBranch:
        branch_key = branch_id.strip().casefold()
        for branch in branches:
            if branch.branch_id.casefold() == branch_key:
                return branch
        raise ValueError(f"Steam branch is unavailable: {branch_id}")

    def _app_config(self) -> App_Config:
        return self.app.cfg

    def _record_output_line(
        self,
        *,
        source: str,
        line: str,
        steam_update: SteamUpdateConfig,
    ) -> None:
        redacted_line = redact_steamcmd_output(text=line, steam_update=steam_update)
        output = format_steamcmd_output(redacted_line)
        clean_line = output.text
        self._append_command_log(source=source, line=redacted_line)
        if not clean_line:
            return
        if output.phase is not None:
            log.info(
                "SteamCMD progress: app=%s source=%s phase=%s progress=%s",
                self.app.friendly,
                source,
                output.phase,
                output.progress_percent,
            )
        elif source == "stderr":
            log.warning("SteamCMD stderr: app=%s line=%s", self.app.friendly, clean_line)
        elif clean_line.startswith("Success!"):
            log.info("SteamCMD success marker: app=%s line=%s", self.app.friendly, clean_line)
        with self._state_lock:
            self._log_tail.append(f"{source}: {clean_line}")
            if self._status.state is not AppUpdateState.RUNNING:
                return
            next_status = replace(
                self._status,
                summary=clean_line,
                detail=clean_line,
                log_lines=tuple(self._log_tail),
                progress_percent=(
                    output.progress_percent if output.phase is not None else self._status.progress_percent
                ),
            )
            self._status = next_status

    def _reset_command_log(self, *, kind: AppUpdateOperationKind, branch: SteamUpdateBranch) -> None:
        log_dir = self.app.dir_log
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / STEAM_UPDATE_LOG
        log_path.write_text(
            "\n".join(
                (
                    f"# SteamCMD {kind.value}",
                    f"# Branch: {branch.branch_id}",
                    f"# Started: {int(time.time())}",
                    "",
                )
            ),
            config.STR_ENCODE,
        )

    def _append_command_log(self, *, source: str, line: str) -> None:
        log_path = self.app.dir_log / STEAM_UPDATE_LOG
        with log_path.open("a", encoding=config.STR_ENCODE) as file_handle:
            file_handle.write(f"[{source}] {line}\n")


def _mapping(raw: object, *, label: str) -> Mapping[str, object]:
    if not is_mapping(raw):
        raise ValueError(f"{label} is invalid.")
    if not all(isinstance(key, str) for key in raw):
        raise ValueError(f"{label} key is invalid.")
    return cast(Mapping[str, object], raw)


def _command_error_text(*, command: list[str], stdout_text: str, stderr_text: str) -> str:
    redacted_text = _redact_steamcmd_text(
        text=stdout_text + "\n" + stderr_text,
        secrets=_steamcmd_command_secrets(command),
    )
    output_lines = [format_steamcmd_output(line).text for line in redacted_text.splitlines()]
    tail_lines = [line for line in output_lines if line][-_STEAMCMD_ERROR_OUTPUT_LINE_LIMIT:]
    tail_text = " | ".join(tail_lines)
    if tail_text:
        return f"Command failed: {_display_command(command)} [{tail_text}]"
    return f"Command failed: {_display_command(command)}"


def _redact_steamcmd_text(*, text: str, secrets: Sequence[str | None]) -> str:
    redacted_text = _clean_steamcmd_text(text)
    clean_secrets = {_clean_steamcmd_text(secret) for secret in secrets if secret}
    for secret in sorted(clean_secrets - {""}, key=len, reverse=True):
        redacted_text = redacted_text.replace(secret, "******")
    return redacted_text


def _steamcmd_command_secrets(command: Sequence[str]) -> tuple[str, ...]:
    secrets: list[str] = []
    for index, part in enumerate(command):
        if part == "+login" and index + 2 < len(command) and command[index + 1].casefold() != "anonymous":
            secrets.append(command[index + 2])
        elif part == "-betapassword" and index + 1 < len(command):
            secrets.append(command[index + 1])
    return tuple(secrets)


def _display_command(command: list[str]) -> str:
    parts = list(command)
    for index, part in enumerate(parts):
        if part == "+login" and index + 2 < len(parts):
            if parts[index + 1].casefold() != "anonymous":
                parts[index + 2] = "******"
        if part == "-betapassword" and index + 1 < len(parts):
            parts[index + 1] = "******"
    return " ".join(parts)


def _optional_text(raw: object) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("Steam manifest text value is invalid.")
    text = raw.strip()
    return text or None


def _optional_positive_int(raw: object, *, field_name: str) -> int | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(f"{field_name} is invalid.")
    text = raw.strip()
    if not text:
        return None
    if not text.isdecimal():
        raise ValueError(f"{field_name} is invalid.")
    return int(text)


def read_steam_app_manifest(pointer: Path, *, app_id: int) -> SteamAppManifestState:
    """Read the mounted branch; Steam's KeyValues identifiers are case insensitive."""
    root = parse_steam_keyvalues_mapping(
        pointer.read_text(encoding=config.STR_ENCODE), source_label=f"Steam app manifest {pointer}",
    )

    def casefolded_mapping(raw: object) -> dict[str, object]:
        source = _mapping(raw, label="Steam manifest")
        result: dict[str, object] = {}
        for key, value in source.items():
            normalised = key.casefold()
            if normalised in result:
                raise ValueError(f"Duplicate Steam manifest key: {key}.")
            result[normalised] = value
        return result

    state = casefolded_mapping(casefolded_mapping(root).get("appstate"))
    recorded_app_id = _optional_positive_int(state.get("appid"), field_name="Steam app id")
    if recorded_app_id is not None and recorded_app_id != app_id:
        raise ValueError(f"Steam manifest belongs to app {recorded_app_id}, expected {app_id}.")
    build_id = _optional_positive_int(state.get("buildid"), field_name="Steam build id")
    branch_id: str | None = None
    for key in ("mountedconfig", "userconfig"):
        raw_config = state.get(key)
        if raw_config is None:
            continue
        branch_id = _optional_text(casefolded_mapping(raw_config).get("betakey"))
        break
    return SteamAppManifestState(app_id=app_id, build_id=build_id, branch_id=branch_id or "public")


def find_steam_app_manifest(directory: Path, *, app_id: int) -> Path | None:
    return next(
        (pointer for pointer in _steam_manifest_candidates(directory, manifest_name=f"appmanifest_{app_id}.acf") if pointer.is_file()),
        None,
    )


def _steam_manifest_candidates(directory: Path, *, manifest_name: str) -> tuple[Path, ...]:
    candidates: list[Path] = [directory / "steamapps" / manifest_name]
    seen: set[Path] = set(candidates)
    for parent in directory.parents:
        if parent.name.casefold() == "steamapps":
            candidate = parent / manifest_name
            if candidate not in seen:
                candidates.append(candidate)
                seen.add(candidate)
        candidate = parent / "steamapps" / manifest_name
        if candidate not in seen:
            candidates.append(candidate)
            seen.add(candidate)
    return tuple(candidates)


_STEAMCMD_TERMINAL_ESCAPE_RE = re.compile(
    r"(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)"
    r"|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|\x1b[@-_]"
    r"|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]"
)
_STEAMCMD_STATE_PREFIX_RE = re.compile(r"^Update state \([^)]*\)\s*", re.IGNORECASE)
_STEAMCMD_PROGRESS_RE = re.compile(
    r"(?P<phase>[^,\r\n]+),\s*progress:\s*(?P<progress>\d+(?:\.\d+)?)"
    r"\s*(?:\(\s*(?P<completed>\d+)\s*/\s*(?P<total>\d+)\s*\))?",
    re.IGNORECASE,
)
_STEAMCMD_PHASE_LABELS: Mapping[str, str] = {
    "reconfiguring": "Preparing download",
    "preallocating": "Preparing download",
    "allocating": "Preparing download",
    "preparing": "Preparing download",
    "downloading": "Downloading game files",
    "downloading update": "Downloading game files",
    "validating": "Checking installed files",
    "verifying": "Checking installed files",
    "verifying update": "Checking installed files",
    "staging": "Applying update",
    "installing": "Applying update",
    "committing": "Applying update",
    "finalizing": "Applying update",
    "unpacking": "Applying update",
    "recombining": "Applying update",
}


@dataclass(frozen=True, slots=True)
class SteamCmdOutputLine:
    """Display text and optional phase progress from one SteamCMD observation."""

    text: str
    phase: str | None = None
    progress_percent: float | None = None


def _clean_steamcmd_text(text: str) -> str:
    return _STEAMCMD_TERMINAL_ESCAPE_RE.sub("", text)


def format_steamcmd_output(line: str) -> SteamCmdOutputLine:
    """Make SteamCMD status lines readable while preserving other output."""

    clean_line = _clean_steamcmd_text(line).strip()
    state_prefix = _STEAMCMD_STATE_PREFIX_RE.match(clean_line)
    if state_prefix is None:
        return SteamCmdOutputLine(text=clean_line)
    state_text = clean_line[state_prefix.end():].strip()
    match = _STEAMCMD_PROGRESS_RE.fullmatch(state_text)
    if match is None:
        phase_label = _STEAMCMD_PHASE_LABELS.get(state_text.casefold())
        return SteamCmdOutputLine(text=phase_label or state_text, phase=phase_label)
    progress_percent = float(match.group("progress"))
    if not 0 <= progress_percent <= 100:
        return SteamCmdOutputLine(text=state_text)
    phase = match.group("phase").strip()
    phase_label = _STEAMCMD_PHASE_LABELS.get(phase.casefold(), phase[:1].upper() + phase[1:])
    text = f"{phase_label} — {progress_percent:.1f}%"
    if match.group("total") is not None:
        completed, total = int(match.group("completed")), int(match.group("total"))
        if total > 0:
            completed_text, total_text = (
                Utilities.humanise_bytes(size, precision=0 if size < 1024 else 2, separator=" ")
                for size in (completed, total)
            )
            text += f" ({completed_text} of {total_text})"
    return SteamCmdOutputLine(text=text, phase=phase_label, progress_percent=progress_percent)


def _unix_ms_now() -> int:
    return int(time.time() * 1000)
