from __future__ import annotations

import asyncio
import logging
import re
import stat
import threading
import time
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Callable, Coroutine, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final, Literal, Protocol, TextIO, cast

import _errors
import config
from _async_utils import cancel_task_threadsafe, create_deferred_task, run_blocking, wait_with_deferred_cancellation
from _json_data import is_mapping
from _utils import Utilities
from apps._config import App_Config, AppVersion, FactorioUpdateConfig, SteamUpdateBranch, SteamUpdateConfig
from apps._logs import STEAM_UPDATE_LOG
from apps._release_cache import ReleaseSnapshot, unix_ms_now
from apps._steam import (
    SteamCmdLaunchError,
    build_steamcmd_login_arguments,
    launch_steamcmd,
    merge_steam_update_branches,
    parse_steam_keyvalues_mapping,
    steam_branch_cache,
    steam_update_preset_for_scope,
    stop_steamcmd,
)
from apps._update_models import (
    AppUpdateBranchState, AppUpdateInfo, AppUpdateOperationKind, AppUpdateProviderKind,
    AppUpdateState, AppUpdateStatus, AppUpdateTarget, UpdateBranchConflict, UpdateCatalogue,
)

log = logging.getLogger(__name__)


type SteamCmdOutputHandler = Callable[[str, str], None]

_STEAMCMD_ERROR_OUTPUT_LINE_LIMIT = 4
_UPDATE_LOG_LINES = 80
_RELEASE_CACHE_SECONDS: Final = 3 * 60 * 60
_MANUAL_REFRESH_SECONDS: Final = 15 * 60
type ReleaseListing = ReleaseSnapshot[tuple[AppUpdateBranchState, ...]]


def redact_steamcmd_output(
    *,
    text: str,
    steam_update: SteamUpdateConfig | None = None,
    additional_secrets: Sequence[str | None] = (),
) -> str:
    """Strip terminal controls and redact SteamCMD credentials and related secrets."""

    return _redact_steamcmd_text(text, _steamcmd_secrets(steam_update, additional_secrets))


def _steamcmd_secrets(steam_update: SteamUpdateConfig | None, extra: Sequence[str | None]) -> tuple[str, ...]:
    """Prepare longest-first replacements once for the entire output stream."""
    if steam_update is not None:
        extra = (*extra, steam_update.login.password, steam_update.selected_branch_config.beta_password)
    cleaned = {_clean_steamcmd_text(value) for value in extra if value}
    return tuple(sorted(cleaned - {""}, key=len, reverse=True))


def _redact_steamcmd_text(text: str, secrets: tuple[str, ...]) -> str:
    text = _clean_steamcmd_text(text)
    for secret in secrets:
        text = text.replace(secret, "******")
    return text


def resolve_steamcmd_command_prefix(steam_update: SteamUpdateConfig) -> tuple[str, ...]:
    """Resolve the executable used for one SteamCMD operation."""

    configured_command = steam_update.steamcmd_executable
    if configured_command == "steamcmd":
        configured_command = config.load_bot_configuration(config.BOT_CONFIGURATION_PATH).steamcmd_path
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

    process = await launch_steamcmd(command, cwd=cwd)
    stdout_lines: deque[str] = deque(maxlen=_STEAMCMD_ERROR_OUTPUT_LINE_LIMIT)
    stderr_lines: deque[str] = deque(maxlen=_STEAMCMD_ERROR_OUTPUT_LINE_LIMIT)
    readers = [
        asyncio.create_task(_consume_steamcmd_stream(stream, source=source, sink=sink, on_output=handle_output))
        for stream, source, sink in ((process.stdout, "stdout", stdout_lines), (process.stderr, "stderr", stderr_lines))
    ]
    try:
        await asyncio.gather(*readers)
        return_code = await process.wait()
    except BaseException:
        # gather does not stop the other pipe if a reader or a log sink fails.
        for reader in readers:
            reader.cancel()
        await wait_with_deferred_cancellation(asyncio.gather(*readers, return_exceptions=True))
        await stop_steamcmd(process)
        raise
    if return_code != 0:
        raise RuntimeError(_command_error_text(
            command=command, stdout_text="\n".join(stdout_lines), stderr_text="\n".join(stderr_lines),
        ))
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
class AppUpdateOperationResult:
    kind: AppUpdateOperationKind
    message: str
    version_text: str | None = None


@dataclass(frozen=True, slots=True)
class UpdateReview:
    """Bind a resolved target to the installation and release list that authorised it."""

    kind: AppUpdateOperationKind
    target: AppUpdateTarget
    branch: AppUpdateBranchState
    info: AppUpdateInfo
    releases: tuple[AppUpdateBranchState, ...]


class UpdateGuard:
    """Keep incomplete installations out of launch admission, including after a restart."""

    def __init__(self, directory: Path) -> None:
        self._marker = directory / ".yukibot-update-pending"
        try:
            self._marker.lstat()
        except FileNotFoundError:
            self.required = False
        except OSError:
            log.exception("Cannot inspect the update marker for %s", directory)
            self.required = True
        else:
            self.required = True

    def begin(self) -> bool:
        """Block launch before changing files. Return whether this call created the marker."""
        try:
            with self._marker.open("xb"):
                pass
        except FileExistsError:
            if not stat.S_ISREG(self._marker.lstat().st_mode):
                raise RuntimeError("The update marker must be a regular file.") from None
            self.required = True
            return False
        self.required = True
        return True

    @contextmanager
    def protect_change(self, *, unchanged_on: type[Exception]) -> Generator[None]:
        """Undo a new marker only for failures known to leave the installation untouched."""
        created = self.begin()
        try:
            yield
        except unchanged_on:
            if created:
                self.clear()
            raise

    def clear(self) -> None:
        self._marker.unlink(missing_ok=True)
        self.required = False


class UpdateManagerApp(Protocol):
    friendly: str
    scope: str
    directory: Path
    dir_log: Path

    @property
    def cfg(self) -> App_Config: ...

    @property
    def update_guard(self) -> UpdateGuard: ...

    def apply_version(self, version: AppVersion | str | None, *, persist: bool) -> bool: ...

    def check_running(self) -> bool: ...

    def detect_installed_version(self) -> AppVersion | None: ...

    def persist_instance_config_overrides(self) -> None: ...


class Update_Manager(ABC):
    def __init__(self, app: UpdateManagerApp) -> None:
        self.app = app
        self._branches: tuple[AppUpdateBranchState, ...] = ()
        self._checked_at: int | None = None
        self._discovery_error: str | None = None
        self._discovery_task: asyncio.Task[None] | None = None
        self._state_lock = threading.Lock()
        self._started_info: AppUpdateInfo | None = None
        self._changing_saves = False
        self._closing = False
        self._active_task: asyncio.Task[AppUpdateOperationResult] | None = None
        self._status: AppUpdateStatus = AppUpdateStatus(
            state=AppUpdateState.IDLE,
            summary="Ready",
        )
        self._log_tail: deque[str] = deque(maxlen=_UPDATE_LOG_LINES)

    def _mark_running_locked(
        self, kind: AppUpdateOperationKind, branch: AppUpdateBranchState, info: AppUpdateInfo, *, custom: bool,
    ) -> None:
        self._started_info = info
        self._log_tail.clear()
        self._status = AppUpdateStatus(
            state=AppUpdateState.RUNNING,
            summary=f"Starting {kind.value}...",
            operation_kind=kind,
            target_branch_id=branch.branch_id,
            custom_branch=custom,
            previous_version=info.installed_version,
            progress_percent=0.0,
            started_at_unix_ms=unix_ms_now(),
        )

    def _launch_operation(self, worker: Coroutine[object, object, AppUpdateOperationResult]) -> None:
        try:
            task = create_deferred_task(worker, name=f"update-{self.app.friendly}")
        except BaseException:
            self._finish_operation()
            raise
        with self._state_lock:
            self._active_task = task
            if self._closing:
                task.cancel()
        task.add_done_callback(self._background_done)

    def _background_done(self, task: asyncio.Task[AppUpdateOperationResult]) -> None:
        if task.cancelled():
            # A task cancelled before its first step never entered the worker.
            if self._active_task is task:
                self._finish_operation()
        else:
            error = task.exception()
            if error is not None:
                log.warning("App update task failed: app=%s error=%s", self.app.friendly, error)

    def _finish_operation(
        self,
        *,
        state: Literal[AppUpdateState.SUCCEEDED, AppUpdateState.FAILED] = AppUpdateState.FAILED,
        summary: str = "Update task stopped.",
        detail: str | None = None,
        resulting_version: str | None = None,
    ) -> None:
        """Publish the terminal state and release the frozen installation as one change."""
        with self._state_lock:
            self._release_provider()
            self._status = replace(
                self._status,
                state=state,
                resulting_version=resulting_version,
                summary=summary,
                detail=detail,
                progress_percent=100.0 if state is AppUpdateState.SUCCEEDED else None,
                finished_at_unix_ms=unix_ms_now(),
            )
            self._started_info = None
            self._active_task = None

    def cancel_pending(self) -> None:
        """Stop a node-owned update when the node is shutting down."""
        with self._state_lock:
            self._closing = True
            tasks = self._active_task, self._discovery_task
        for task in tasks:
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
            if self._started_info is not None or self._changing_saves:
                raise RuntimeError("An update or save change is already in progress.")
            self._changing_saves = True
        try:
            yield
        finally:
            with self._state_lock:
                self._changing_saves = False

    @property
    def _installation_before_operation(self) -> AppUpdateInfo:
        if self._started_info is None:
            raise RuntimeError("No update operation has been reserved.")
        return self._started_info

    def _status_snapshot(self, *, include_logs: bool) -> AppUpdateStatus:
        if include_logs and self._log_tail:
            return replace(self._status, log_lines=tuple(self._log_tail))
        return self._status

    def status(self, *, include_logs: bool = True) -> AppUpdateStatus:
        with self._state_lock:
            return self._status_snapshot(include_logs=include_logs)

    @abstractmethod
    def _cached_releases(self, max_age_seconds: int) -> ReleaseListing | None:
        raise NotImplementedError

    @abstractmethod
    async def _discover(self) -> ReleaseListing:
        raise NotImplementedError

    async def check_releases(self, *, manual: bool) -> None:
        """Reuse publisher data for browsing. Always inspect the installation separately."""
        await self._load_releases(_MANUAL_REFRESH_SECONDS if manual else _RELEASE_CACHE_SECONDS)

    async def refresh(self) -> None:
        """Submissions must always validate against a fresh publisher request."""
        await self._load_releases(0)

    async def _load_releases(self, max_age_seconds: int) -> None:
        with self._state_lock:
            if self._closing or self._started_info is not None:
                return
            task = self._discovery_task
            if task is None or task.done():
                if max_age_seconds and (cached := self._cached_releases(max_age_seconds)):
                    self._accept_releases(cached)
                    return
                task = create_deferred_task(self._check_releases(), name=f"releases-{self.app.friendly}")
                self._discovery_task = task
        await asyncio.shield(task)

    def _accept_releases(self, listing: ReleaseListing) -> None:
        self._branches = listing.value
        self._checked_at = listing.checked_at_unix_ms
        self._discovery_error = None

    async def _check_releases(self) -> None:
        try:
            listing = await self._discover()
        except Exception as error:
            log.warning("Release check failed for %s: %s", self.app.friendly, type(error).__name__)
            with self._state_lock:
                self._discovery_error = "Could not check available releases. Refresh before trying again."
        else:
            with self._state_lock:
                self._accept_releases(listing)
        finally:
            with self._state_lock:
                self._discovery_task = None

    @abstractmethod
    def info(self) -> AppUpdateInfo:
        raise NotImplementedError

    @staticmethod
    def _branch_key(branch_id: str) -> str:
        return branch_id.casefold()

    def _review_branches(
        self, installed_branch_id: str | None,
    ) -> Generator[tuple[AppUpdateBranchState, str | None]]:
        """Resolve Verify eligibility once per catalogue using only publisher-listed releases."""
        branches = self._branches
        installed = self._branch_key(installed_branch_id or "")
        known = any(self._branch_key(branch.branch_id) == installed for branch in branches)
        for branch in branches:
            reason = None
            if not known:
                reason = "Installed branch unknown or unavailable. Update to an available branch first."
            elif self._branch_key(branch.branch_id) != installed:
                reason = "Verify cannot change branches. Use Update to switch branches."
            yield branch, reason

    def _blocked(self) -> str | None:
        if self._closing:
            return "The node is shutting down."
        if self._started_info is not None:
            return f"{self.app.friendly} already has an update operation in progress."
        if self._changing_saves:
            return "A save change is in progress."
        if self.app.check_running():
            return "Stop the server before updating or verifying."
        if self._discovery_error:
            return self._discovery_error
        if self._checked_at is None:
            return "Check available releases first."
        return None

    def catalogue(self, *, busy: bool = False) -> UpdateCatalogue:
        while True:
            with self._state_lock:
                info = self._started_info
                status = self._status
                releases = self._branches
            # Keep disk inspection outside the lock. Discard reads spanning a job or release change.
            if info is None:
                info = self.info()
            with self._state_lock:
                if status is self._status and releases is self._branches:
                    status = self._status_snapshot(include_logs=True)
                    blocked = self._blocked()
                    checked_at = self._checked_at
                    break
        if busy and not blocked:
            blocked = "Another server state change is in progress."
        return UpdateCatalogue(
            info=info, revision=info.revision, checked_at_unix_ms=checked_at, blocked=blocked,
            can_view_logs=True, attempt=None if status.state is AppUpdateState.IDLE else status,
        )

    def _resolve_target(
        self, info: AppUpdateInfo, kind: AppUpdateOperationKind, target: AppUpdateTarget,
    ) -> AppUpdateBranchState:
        if (self._branch_key(target.expected_branch_id) != self._branch_key(info.selected_branch_id)
                or target.revision != info.revision):
            raise UpdateBranchConflict("The installation or releases changed. Refresh and review the target.")
        key = self._branch_key(target.update_branch_id)
        branch = next((item for item in info.branches if self._branch_key(item.branch_id) == key), None)
        if target.custom_branch:
            if not info.allows_custom_branch:
                raise ValueError("Custom branches are only available for Steam updates without a fixed branch.")
            if kind is AppUpdateOperationKind.VERIFY and not (
                info.custom_verify_available and key == self._branch_key(info.selected_branch_id)
            ):
                raise ValueError("Verify requires the exact branch and build of the last successful custom Update.")
            if branch is not None:
                raise UpdateBranchConflict("This branch is listed. Select it from the catalogue.")
            if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}", target.update_branch_id):
                raise ValueError("Invalid custom Steam branch name.")
            branch = AppUpdateBranchState(
                branch_id=target.update_branch_id, label=target.update_branch_id, confirm_downgrade=True,
            )
        if branch is None:
            raise UpdateBranchConflict("The selected branch is unavailable. Choose another branch.")
        if kind is AppUpdateOperationKind.VERIFY and branch.verify_blocked:
            raise RuntimeError(branch.verify_blocked)
        if target.beta_password is not None and info.provider_kind is not AppUpdateProviderKind.STEAMCMD:
            raise ValueError("Only Steam branches accept beta passwords.")
        if target.java_major is not None:
            if info.minecraft is None:
                raise ValueError("Java selection requires a Minecraft server.")
            if target.java_major not in info.minecraft.java_versions:
                raise ValueError(f"Java {target.java_major} is unavailable for Minecraft {info.minecraft.game_version}.")
        if branch.password_required and not branch.password_saved and target.beta_password is None:
            raise ValueError("This branch requires a beta password.")
        if branch.confirm_downgrade and not target.confirm_downgrade:
            raise RuntimeError("Confirm the possible downgrade before proceeding.")
        return branch

    def _reserve_provider(self, kind: AppUpdateOperationKind) -> None:
        """Providers with shared installation resources may reserve them here."""
        del kind

    def _release_provider(self) -> None:
        """Release any shared installation resources under the same lock as reservation."""

    def review(self, kind: AppUpdateOperationKind, target: AppUpdateTarget) -> UpdateReview:
        """Inspect files and validate the revision off the event loop under instance maintenance."""
        with self._state_lock:
            if reason := self._blocked():
                raise RuntimeError(reason)
            releases = self._branches
        info = self.info()
        return UpdateReview(kind, target, self._resolve_target(info, kind, target), info, releases)

    def _begin_selected_operation(self, review: UpdateReview) -> None:
        with self._state_lock:
            if reason := self._blocked():
                raise RuntimeError(reason)
            if review.releases != self._branches:
                raise UpdateBranchConflict("Available releases changed. Refresh and review the target.")
            self._reserve_provider(review.kind)
            self._mark_running_locked(review.kind, review.branch, review.info, custom=review.target.custom_branch)

    def start_operation(self, review: UpdateReview) -> AppUpdateOperationResult:
        """Transfer the node's maintenance reservation to the background worker."""
        self._begin_selected_operation(review)
        self._launch_operation(self._run_started_operation(kind=review.kind, branch=review.branch, target=review.target))
        return AppUpdateOperationResult(
            kind=review.kind,
            message=f"Started {review.kind.display_label.lower()} for {self.app.friendly} on {review.branch.label}.",
        )

    async def _run_started_operation(
        self, *, kind: AppUpdateOperationKind, branch: AppUpdateBranchState, target: AppUpdateTarget,
    ) -> AppUpdateOperationResult:
        try:
            result = await self._execute(kind, branch, target)
        except BaseException as error:
            # A deferred cancellation can arrive after the provider committed a successful install.
            if self._active_task is asyncio.current_task():
                self._finish_operation(
                    summary=f"{kind.display_label} failed for {self.app.friendly}.",
                    detail="Operation cancelled." if isinstance(error, asyncio.CancelledError) else str(error),
                )
            raise
        self._finish_operation(
            state=AppUpdateState.SUCCEEDED, summary=result.message, resulting_version=result.version_text,
        )
        return result

    @abstractmethod
    async def _execute(
        self, kind: AppUpdateOperationKind, branch: AppUpdateBranchState, target: AppUpdateTarget,
    ) -> AppUpdateOperationResult:
        raise NotImplementedError

    def _append_log(self, line: str) -> None:
        clean_line = line.strip()
        if not clean_line:
            return
        with self._state_lock:
            self._log_tail.append(clean_line)

    def _update_running_status(self, *, summary: str, detail: str | None, progress_percent: float | None) -> None:
        with self._state_lock:
            if self._status.state is not AppUpdateState.RUNNING:
                return
            self._status = replace(
                self._status,
                summary=summary,
                detail=detail,
                progress_percent=progress_percent,
            )

    def _commit_installation(
        self, kind: AppUpdateOperationKind, version: AppVersion | None, settings: SteamUpdateConfig | FactorioUpdateConfig | None = None,
    ) -> None:
        self._persist_installation(version, settings)
        self._clear_update_guard(kind)

    def _persist_installation(
        self, version: AppVersion | None, settings: SteamUpdateConfig | FactorioUpdateConfig | None = None,
    ) -> None:
        """Commit branch, credentials and detected version together after installation succeeds."""
        cfg = self.app.cfg
        previous = cfg.version, cfg.steam_update, cfg.factorio_update
        try:
            if isinstance(settings, SteamUpdateConfig):
                cfg.steam_update = settings
            elif isinstance(settings, FactorioUpdateConfig):
                cfg.factorio_update = settings
            if version is not None:
                self.app.apply_version(version, persist=False)
            self.app.persist_instance_config_overrides()
        except Exception:
            cfg.version, cfg.steam_update, cfg.factorio_update = previous
            raise RuntimeError("Files installed, but the instance configuration could not be saved.") from None

    def _clear_update_guard(self, kind: AppUpdateOperationKind) -> None:
        # A successful Verify may clear its own marker, never one left by a previous failure.
        if kind is AppUpdateOperationKind.UPDATE or not self._installation_before_operation.recovery_required:
            self.app.update_guard.clear()


class SteamCmd_Update_Manager(Update_Manager):
    def __init__(self, app: UpdateManagerApp) -> None:
        super().__init__(app)
        self._preset = steam_update_preset_for_scope(app.scope)
        steam_update = self._steam_update_config()
        self._steamcmd_command_prefix: tuple[str, ...] = resolve_steamcmd_command_prefix(steam_update)
        self._release_cache = steam_branch_cache(steam_update)
        self._last_logged_manifest: SteamAppManifestState | None = None
        self._log_stream: TextIO | None = None

    def _bind_account_locked(self, steam: SteamUpdateConfig) -> None:
        """A local read must never reuse releases visible only to a previous account."""
        if not self._release_cache.matches(steam):
            self._release_cache = steam_branch_cache(steam)
            self._branches = ()
            self._checked_at = None
            self._discovery_error = None

    def _cached_releases(self, max_age_seconds: int) -> ReleaseListing | None:
        self._bind_account_locked(self._steam_update_config())
        snapshot = self._release_cache.cached(max_age_seconds)
        return snapshot.map(self._available_branches) if snapshot else None

    async def _discover(self) -> ReleaseListing:
        steam = self._steam_update_config()
        with self._state_lock:
            self._bind_account_locked(steam)
            cache = self._release_cache
        snapshot = await cache.discover(
            steam, command_prefix=self._steamcmd_command_prefix, working_directory=self.app.dir_log,
        )
        if not cache.matches(self._steam_update_config()):
            raise UpdateBranchConflict("Steam application or account changed during branch discovery.")
        return snapshot.map(self._available_branches)

    def _reserve_provider(self, kind: AppUpdateOperationKind) -> None:
        if not self._release_cache.matches(self._steam_update_config()):
            raise UpdateBranchConflict("Steam application or account changed. Refresh and review the target.")

    def _available_branches(self, discovered: tuple[SteamUpdateBranch, ...]) -> tuple[AppUpdateBranchState, ...]:
        steam = self._steam_update_config()
        required = self._preset.required_selected_branch if self._preset else None
        # Saved labels and passwords are overrides, never evidence that a release still exists.
        available = merge_steam_update_branches(discovered, steam.branches, include_unlisted=False)
        return tuple(
            AppUpdateBranchState(
                branch_id=required or branch.branch_id, label=branch.display_label, build_id=branch.build_id,
                password_required=branch.password_required,
            )
            for branch in available
            if required is None or branch.branch_id.casefold() == required.casefold()
        )

    def info(self) -> AppUpdateInfo:
        steam = self._steam_update_config()
        with self._state_lock:
            self._bind_account_locked(steam)
        allows_custom = self._preset is None or self._preset.required_selected_branch is None
        manifest = self._safe_read_installed_manifest()
        installed = manifest.branch_id if manifest else None
        build = manifest.build_id if manifest else None
        passwords = {b.branch_id.casefold() for b in steam.branches if b.beta_password}
        branches: list[AppUpdateBranchState] = []
        for branch, verify_blocked in self._review_branches(installed):
            if build is not None and branch.build_id is not None:
                confirm = branch.build_id < build
            else:
                confirm = installed is None or branch.branch_id.casefold() != installed.casefold()
            branches.append(branch.model_copy(update={
                "confirm_downgrade": confirm, "password_saved": branch.branch_id.casefold() in passwords,
                "verify_blocked": verify_blocked,
            }))
        proof = steam.custom_install
        custom_verify = (
            allows_custom and proof is not None and installed is not None
            and proof.branch_id.casefold() == installed.casefold() == steam.selected_branch.casefold()
            and proof.build_id == build
            and all(branch.branch_id.casefold() != installed.casefold() for branch in branches)
        )
        version = self._version_with_manifest_data(None, manifest)
        return AppUpdateInfo(
            provider_kind=AppUpdateProviderKind.STEAMCMD, provider_label="SteamCMD", app_id=steam.app_id,
            selected_branch_id=steam.selected_branch, branches=tuple(branches),
            installed_version=version.display_value if version else None,
            installed_build_id=build, installed_branch_id=installed,
            allows_custom_branch=allows_custom, custom_verify_available=custom_verify,
            recovery_required=self.app.update_guard.required,
        )

    async def _execute(
        self, kind: AppUpdateOperationKind, branch: AppUpdateBranchState, target: AppUpdateTarget,
    ) -> AppUpdateOperationResult:
        steam = self._steam_update_config()
        try:
            selected = steam.branch(branch.branch_id)
        except ValueError:
            selected = SteamUpdateBranch(branch_id=branch.branch_id, label=branch.label)
        if target.beta_password is not None:
            selected = selected.model_copy(update={"beta_password": target.beta_password.get_secret_value()})
        try:
            with self._command_log(kind, selected):
                manifest = await self._install_branch(branch=selected, validate=kind is AppUpdateOperationKind.VERIFY)
        except Exception as error:
            detail = redact_steamcmd_output(
                text=str(error), steam_update=steam, additional_secrets=(selected.beta_password,),
            )
            if detail != str(error):
                raise RuntimeError(detail) from None
            raise
        detected = await run_blocking(self._detect_installed_version)
        version = self._version_with_manifest_data(detected, manifest)
        config = steam
        if kind is AppUpdateOperationKind.UPDATE:
            config = steam.with_selected_branch(
                selected, add_if_missing=True, custom_build_id=manifest.build_id if target.custom_branch else None,
            )
        self._commit_installation(kind, version, config)
        version_text = version.display_value if version is not None else manifest.build_label
        verb = "Verified" if kind is AppUpdateOperationKind.VERIFY else "Updated"
        message = f"{verb} {self.app.friendly} on Steam branch {branch.label}."
        if manifest.build_label:
            message += f" Steam build {manifest.build_label}."
        return AppUpdateOperationResult(
            kind=kind, message=message, version_text=version_text,
        )

    async def _install_branch(self, *, branch: SteamUpdateBranch, validate: bool) -> SteamAppManifestState:
        """SteamCMD can return success after silently falling back to public."""
        with self.app.update_guard.protect_change(unchanged_on=SteamCmdLaunchError):
            completed = await self._run_steamcmd(branch=branch, validate=validate)
        if not completed:
            raise RuntimeError(f"SteamCMD did not complete the operation for {self.app.friendly}.")
        manifest = await run_blocking(self._safe_read_installed_manifest)
        if not manifest or not manifest.branch_id or manifest.branch_id.casefold() != branch.branch_id.casefold():
            raise RuntimeError("Steam did not confirm the requested branch. Check the installed files before launch.")
        return manifest

    async def _run_steamcmd(self, *, branch: SteamUpdateBranch, validate: bool) -> bool:
        install_dir = self.app.directory
        secrets = _steamcmd_secrets(self._steam_update_config(), (branch.beta_password,))
        command = self._steamcmd_command(branch=branch, validate=validate)
        log.info(
            "Running SteamCMD: app=%s cwd=%s command=%s",
            self.app.friendly,
            install_dir,
            _display_command(command),
        )
        completed = await run_steamcmd_command(
            command=command,
            cwd=install_dir,
            on_output=lambda source, line: self._record_output_line(source=source, line=line, secrets=secrets),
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
            return version or self.app.cfg.version
        base_version = version or self.app.cfg.version
        # A stale game log must not attach a previous release name to the new build.
        if base_version is not None and manifest_state.build_id is not None and (
            base_version.steam_build not in (None, manifest_state.build_id)
            or (base_version.steam_branch and manifest_state.branch_id
                and base_version.steam_branch.casefold() != manifest_state.branch_id.casefold())
        ):
            return self._manifest_version(manifest_state)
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
        directory = self.app.directory
        app_id = self._steam_update_config().app_id
        manifest_path = find_steam_app_manifest(directory, app_id=app_id)
        if manifest_path is None:
            return None
        return read_steam_app_manifest(
            manifest_path, app_id=app_id, mounted_only=True,
            library_folder=directory.name if manifest_path.parent == directory.parent.parent else None,
        )

    def _safe_read_installed_manifest(self) -> SteamAppManifestState | None:
        try:
            manifest_state = self._read_installed_manifest()
        except Exception as xcp:
            log.warning("Failed to parse Steam app manifest for %s: %s", self.app.friendly, xcp)
            return None
        if manifest_state is not None and manifest_state != self._last_logged_manifest:
            log.info(
                "Steam app manifest loaded: app=%s app_id=%s branch=%s build=%s",
                self.app.friendly, manifest_state.app_id, manifest_state.branch_id, manifest_state.build_id,
            )
            self._last_logged_manifest = manifest_state
        return manifest_state

    def _steam_update_config(self) -> SteamUpdateConfig:
        cfg = self.app.cfg
        steam_update = cfg.steam_update
        if steam_update is None:
            raise _errors.UnsupportedUpdate(f"{self.app.friendly} does not have a Steam update configuration.")
        return steam_update if self._preset is None else self._preset.normalise_config(steam_update)

    def _record_output_line(self, *, source: str, line: str, secrets: tuple[str, ...]) -> None:
        redacted_line = _redact_steamcmd_text(line, secrets)
        output = format_steamcmd_output(redacted_line)
        clean_line = output.text
        if self._log_stream is not None:
            self._log_stream.write(f"[{source}] {redacted_line}\n")
        if not clean_line:
            return
        if output.phase is not None:
            log.debug(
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
            self._status = replace(
                self._status,
                summary=clean_line,
                detail=clean_line,
                progress_percent=(
                    output.progress_percent if output.phase is not None else self._status.progress_percent
                ),
            )

    @contextmanager
    def _command_log(self, kind: AppUpdateOperationKind, branch: SteamUpdateBranch) -> Generator[None]:
        directory = self.app.dir_log
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / STEAM_UPDATE_LOG
        if path.is_symlink():
            raise ValueError("Steam update logs cannot be symbolic links.")
        with path.open("w", encoding=config.STR_ENCODE, buffering=1) as stream:
            stream.write(f"# SteamCMD {kind.value}\n# Branch: {branch.branch_id}\n# Started: {int(time.time())}\n")
            self._log_stream = stream
            try:
                yield
            finally:
                self._log_stream = None


def _mapping(raw: object, *, label: str) -> Mapping[str, object]:
    if not is_mapping(raw):
        raise ValueError(f"{label} is invalid.")
    if not all(isinstance(key, str) for key in raw):
        raise ValueError(f"{label} key is invalid.")
    return cast(Mapping[str, object], raw)


def _command_error_text(*, command: list[str], stdout_text: str, stderr_text: str) -> str:
    redacted_text = redact_steamcmd_output(
        text=stdout_text + "\n" + stderr_text,
        additional_secrets=tuple(command[index] for index in _steamcmd_secret_indices(command)),
    )
    output_lines = [format_steamcmd_output(line).text for line in redacted_text.splitlines()]
    tail_lines = [line for line in output_lines if line][-_STEAMCMD_ERROR_OUTPUT_LINE_LIMIT:]
    tail_text = " | ".join(tail_lines)
    if tail_text:
        return f"Command failed: {_display_command(command)} [{tail_text}]"
    return f"Command failed: {_display_command(command)}"


def _steamcmd_secret_indices(command: Sequence[str]) -> Generator[int]:
    for index, part in enumerate(command):
        if part == "+login" and index + 2 < len(command) and command[index + 1].casefold() != "anonymous":
            yield index + 2
        elif part == "-betapassword" and index + 1 < len(command):
            yield index + 1


def _display_command(command: list[str]) -> str:
    parts = command.copy()
    for index in _steamcmd_secret_indices(command):
        parts[index] = "******"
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
    return int(text) or None


def read_steam_app_manifest(
    pointer: Path, *, app_id: int, mounted_only: bool = False, library_folder: str | None = None,
) -> SteamAppManifestState:
    """Read branch and build metadata for a local installation or a shared Steam library."""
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
    if library_folder is not None and _optional_text(state.get("installdir")) != library_folder:
        raise ValueError("Steam library manifest does not identify this installation.")
    build_id = _optional_positive_int(state.get("buildid"), field_name="Steam build id")
    branch_id: str | None = None
    # UserConfig may contain a pending request. Never use it to authorise or confirm an update.
    sources = ("mountedconfig",) if mounted_only else ("mountedconfig", "userconfig")
    for key in sources:
        raw_config = state.get(key)
        if raw_config is None:
            continue
        branch_id = _optional_text(casefolded_mapping(raw_config).get("betakey")) or "public"
        break
    return SteamAppManifestState(app_id=app_id, build_id=build_id, branch_id=branch_id)


def find_steam_app_manifest(directory: Path, *, app_id: int) -> Path | None:
    """Look only in the instance or its Steam library. A sibling may run the same game."""
    name = f"appmanifest_{app_id}.acf"
    local = directory / "steamapps" / name
    if local.is_file():
        return local
    common = directory.parent
    if common.name.casefold() == "common" and common.parent.name.casefold() == "steamapps":
        shared = common.parent / name
        if shared.is_file():
            return shared
    return None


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
