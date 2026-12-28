"""Reviewed save operations shared by every instance on one node."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import logging
import shutil
import tempfile
import time
from collections.abc import AsyncGenerator, Callable, Generator, Sequence
from contextlib import asynccontextmanager, contextmanager, nullcontext
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from starlette.datastructures import UploadFile

import config
from _async_utils import run_blocking_owned, run_on_loop
from _file import InsufficientDiskSpaceError, artifact_state, require_free_disk_space
from _manager import App_Manager
from _security import Access_Control
from apps._app import App
from apps._save_files import AppSaveEntry, AppSaveEntryKind, SaveApiUnavailable
from apps._save_models import (
    FileImport, SaveAction, SaveApply, SaveCatalogue, SaveFormat, SaveKind, SavePolicy,
    SavePreview, SaveResult, SaveRow, SaveSelection,
)
from apps._save_storage import PreparedSave
from apps._save_transactions import RECOVERY_REQUIRED, SaveChangedError, SaveRecoveryError, save_state
from apps._setting_metadata import SettingsConflictError
from .app_operations import NodeAppOperationsService
from .upload import validated_upload_filename

log = logging.getLogger(__name__)
_PREVIEW_LIFETIME = timedelta(minutes=30)
_STALE = "Saves changed since the last review. Refresh before continuing."


@dataclass(frozen=True, slots=True)
class _Upload:
    app: App
    actor: int
    directory: Path
    prepared: PreparedSave | Path
    revision: str
    staged_revision: str
    expires: float


@dataclass(frozen=True, slots=True)
class _Inventory:
    """One storage snapshot. Only catalogue requests materialise every action and response row."""

    entries: tuple[AppSaveEntry, ...]
    revision: str
    policy: SavePolicy
    running: bool
    unavailable: bool
    can_write: bool
    write_blocker: str | None
    recovery_required: bool
    configured: frozenset[str]
    can_select: bool
    settings_warning: str | None
    pending: bool
    occupied_worlds: frozenset[str]

    def permissions(self, entry: AppSaveEntry) -> dict[SaveAction, str | None]:
        permitted = {SaveAction.DOWNLOAD: _download_blocker(self.policy, self.running)}
        if self.can_write and self.policy.can_delete:
            permitted[SaveAction.DELETE] = self.write_blocker
            if entry.role is SaveKind.TERRAIN and entry.world in self.occupied_worlds:
                permitted[SaveAction.DELETE] = "Delete this world's saves before deleting its terrain."
            if entry.id in self.configured:
                permitted[SaveAction.DELETE] = "Select another save in Settings or Saves before deleting this one."
        if self.can_select and entry.selection is not None:
            permitted[SaveAction.SELECT] = "Resolve pending Settings edits first." if self.pending else None
            if self.settings_warning:
                permitted[SaveAction.SELECT] = self.settings_warning
            if self.recovery_required:
                permitted[SaveAction.SELECT] = RECOVERY_REQUIRED
        return dict.fromkeys(permitted, entry.unavailable_reason) if entry.unavailable_reason else permitted

    def row(self, entry: AppSaveEntry) -> SaveRow:
        permitted = self.permissions(entry)
        return SaveRow(
            id=entry.id, name=entry.relative_path, kind=entry.role, world=entry.world,
            size_bytes=entry.size_bytes if entry.path else None, modified_at=entry.modified_at,
            configured=entry.id in self.configured, warning=entry.warning,
            actions=tuple(action for action, reason in permitted.items() if reason is None),
            disabled={action: reason for action, reason in permitted.items() if reason is not None},
        )

    def catalogue(self) -> SaveCatalogue:
        stopped = self.policy.format is SaveFormat.LIVE and not self.running
        return SaveCatalogue(
            revision=self.revision, policy=self.policy, running=self.running,
            rows=tuple(self.row(entry) for entry in self.entries),
            status="unavailable" if self.unavailable else "stopped" if stopped else "ready",
            upload_allowed=self.can_write and self.write_blocker is None,
            upload_disabled=self.write_blocker if self.can_write else None,
            max_upload_bytes=config.NODE_API_SAVE_UPLOAD_MAX_BYTES,
            max_extracted_bytes=config.NODE_API_SAVE_ARCHIVE_LIMITS.extracted_bytes,
        )

    def require_writable(self) -> None:
        if not self.can_write:
            raise HTTPException(403, "Save write access required.")
        if self.unavailable:
            raise HTTPException(503, "Save API unavailable.")
        if self.write_blocker:
            raise HTTPException(409, self.write_blocker)


def policy_for(app: App) -> SavePolicy:
    if app.save_policy is None:
        raise HTTPException(404, "This app does not support saves.")
    return app.save_policy


def _download_blocker(policy: SavePolicy, running: bool) -> str | None:
    if running and not policy.download_while_running:
        return "Stop the server before downloading saves."
    if policy.format is SaveFormat.LIVE and not running:
        return "Start the server to access live saves."
    return None


def require_download(app: App) -> None:
    if reason := _download_blocker(policy_for(app), app.check_running()):
        raise HTTPException(409, reason)


def _write_blocker(app: App, policy: SavePolicy, running: bool, recovery_required: bool) -> str | None:
    if policy.format is SaveFormat.LIVE:
        return None if running else "Start the server to access live saves."
    if running:
        return "Stop the server before changing saves."
    if recovery_required:
        return RECOVERY_REQUIRED
    if app.settings and app.settings.app.config_warning:
        return app.settings.app.config_warning
    if app.update_in_progress:
        return "Wait for the server update to finish."
    return None


@contextmanager
def save_errors() -> Generator[None]:
    try:
        yield
    except InsufficientDiskSpaceError as error:
        raise HTTPException(507, str(error)) from error
    except FileNotFoundError as error:
        raise HTTPException(404, "The selected save is no longer available.") from error
    except FileExistsError as error:
        # Only explicitly raised single-message conflicts are safe to show. OS errors may include paths.
        detail = str(error) if len(error.args) == 1 else "The destination already exists."
        raise HTTPException(409, detail) from error
    except NotADirectoryError as error:
        raise HTTPException(409, "A file blocks the save destination.") from error
    except (SaveChangedError, SaveRecoveryError) as error:
        raise HTTPException(412, str(error)) from error
    except SettingsConflictError as error:
        raise HTTPException(409, str(error)) from error
    except ValidationError:
        raise HTTPException(400, "Invalid save metadata.") from None
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    except SaveApiUnavailable as error:
        raise HTTPException(503, str(error)) from error
    except RuntimeError as error:
        raise HTTPException(409, str(error)) from error
    except OSError as error:
        if error.errno == errno.ENAMETOOLONG:
            raise HTTPException(400, "A save filename or folder path is too long.") from error
        if error.errno == errno.ENOSPC:
            raise HTTPException(507, "Insufficient disk space for this save.") from error
        log.exception("Save storage failed")
        raise HTTPException(500, "Save storage failed. Check the node log.") from error


def _capture(app: App, directory: Path, uploads: Sequence[UploadFile]) -> tuple[tuple[str, ...], PreparedSave | Path]:
    policy = policy_for(app)
    if len(uploads) != (len(policy.filenames) or 1):
        raise ValueError("Upload " + (" and ".join(policy.filenames) if policy.filenames else "one save file") + ".")
    files: list[Path] = []
    total = 0
    for upload in uploads:
        name = validated_upload_filename(upload.filename or "", kind="Save")
        path = directory / name
        if path.suffix.casefold() not in policy.extensions or path in files:
            raise ValueError("Invalid or duplicate save filename.")
        stream = upload.file
        size = stream.seek(0, 2)
        if not size:
            raise ValueError("Save files cannot be empty.")
        total += size
        if total > config.NODE_API_SAVE_UPLOAD_MAX_BYTES:
            raise HTTPException(413, "The upload exceeds the save size limit.")
        stream.seek(0)
        if policy.format in (SaveFormat.WORLD, SaveFormat.TERRAIN):
            return (name,), app.prepare_save_archive(stream, directory=directory, name=name)
        require_free_disk_space(directory, size)
        with path.open("xb") as output:
            shutil.copyfileobj(stream, output, length=1024**2)
        files.append(path)
    sources = tuple(files)
    prepared = sources[0] if policy.format is SaveFormat.LIVE else app.prepare_save_import(sources)
    return tuple(path.name for path in sources), prepared


def _files(app: App) -> tuple[tuple[AppSaveEntry, ...], frozenset[str]]:
    entries: list[AppSaveEntry] = []
    for entry in app.list_save_files():
        if entry.path is None:
            raise ValueError("Missing filesystem save location.")
        if entry.kind is AppSaveEntryKind.DIRECTORY or entry.storage_revision is None:
            size, revision = save_state(entry.path)
            entry = replace(entry, size_bytes=size, storage_revision=revision)
        entries.append(entry)
    return tuple(entries), app.configured_save_ids(entries)


def _staged_revision(directory: Path) -> str:
    return artifact_state(directory, follow_file_links=False)[1]


def _cleanup(*directories: Path) -> None:
    for directory in directories:
        try:
            shutil.rmtree(directory)
        except FileNotFoundError:
            pass
        except OSError:
            log.exception("Could not remove save staging directory: %s", directory)


class NodeSaveService:
    def __init__(
        self, *, manager: Callable[[], App_Manager], acl: Callable[[], Access_Control],
        operations: NodeAppOperationsService, invalidate: Callable[[App], None],
    ) -> None:
        self._manager = manager
        self._acl = acl
        self._operations = operations
        self._invalidate = invalidate
        self._uploads: dict[str, _Upload] = {}
        self._lock = Lock()
        self._closed = False

    def reopen(self) -> None:
        with self._lock:
            self._closed = False

    def close(self) -> None:
        with self._lock:
            self._closed = True
            uploads, self._uploads = self._uploads, {}
        for upload in uploads.values():
            _cleanup(upload.directory)

    async def cleanup(self) -> None:
        now = time.monotonic()
        with self._lock:
            expired = [key for key, upload in self._uploads.items() if now >= upload.expires]
            directories = [self._uploads.pop(key).directory for key in expired]
        if directories:
            await run_blocking_owned(_cleanup, *directories)

    def _current_upload_id(self, app: App, actor: int) -> str | None:
        return next((key for key, upload in self._uploads.items() if upload.app is app and upload.actor == actor), None)

    def _claim(self, app: App, actor: int, upload_id: str) -> _Upload:
        """Transfer exclusive ownership from the registry to apply or discard."""
        with self._lock:
            upload = self._uploads.get(upload_id)
            if upload is None or upload.app is not app or upload.actor != actor:
                raise HTTPException(404, "Unknown save upload.")
            if time.monotonic() >= upload.expires:
                raise HTTPException(410, "Save preview expired. Upload the files again.")
            return self._uploads.pop(upload_id)

    async def discard(self, app: App, actor: int, upload_id: str) -> SaveResult:
        upload = self._claim(app, actor, upload_id)
        await run_blocking_owned(_cleanup, upload.directory)
        return SaveResult(message="Discarded save upload.")

    async def catalogue(self, app: App, actor: int) -> SaveCatalogue:
        return (await self._inventory(app, actor)).catalogue()

    async def _inventory(self, app: App, actor: int) -> _Inventory:
        policy = policy_for(app)
        entries: tuple[AppSaveEntry, ...] = ()
        configured: frozenset[str] = frozenset()
        unavailable = False
        if policy.format is SaveFormat.LIVE:
            running = app.check_running()
            if running:
                try:
                    entries = await run_on_loop(self._manager().runtime_loop, app.list_save_files_async)
                except RuntimeError:
                    running = app.check_running()
                    if running:
                        log.warning("Live save listing unavailable for %s", app.name, exc_info=True)
                        unavailable = True
                else:
                    # A list returned during shutdown belongs to the old session.
                    running = app.check_running()
                    if not running:
                        entries = ()
        else:
            entries, configured = await run_blocking_owned(_files, app)
            running = app.check_running()

        level = self._acl().level_of(actor)
        manager = app.settings
        setting = manager.app.get_setting(policy.setting_key) if manager and policy.setting_key else None
        can_select = setting is not None and setting.show_in_settings and level >= setting.power_level
        warning = manager.app.config_warning if manager else None
        pending = bool(manager and can_select and not warning and manager.pending_change_count(actor))
        if len({entry.id for entry in entries}) != len(entries):
            raise ValueError("Duplicate save IDs.")
        identity = (app.name, actor, running, pending, setting.value if setting else None, tuple(
            (e.id, e.path, e.modified_at, e.changed_ns, e.storage_revision, e.id in configured) for e in entries
        ))
        recovery_required = app.save_import_pending
        return _Inventory(
            entries=entries, revision=hashlib.sha256(repr(identity).encode("utf-8", "surrogateescape")).hexdigest(),
            policy=policy, running=running, unavailable=unavailable, can_write=level >= app.save_file_write_level,
            recovery_required=recovery_required,
            write_blocker="The save API is unavailable." if unavailable else _write_blocker(app, policy, running, recovery_required),
            configured=configured, can_select=can_select, settings_warning=warning, pending=pending,
            occupied_worlds=frozenset(e.world for e in entries if e.role is SaveKind.SAVE and e.world),
        )

    @staticmethod
    def check_write(app: App) -> None:
        if reason := _write_blocker(app, policy_for(app), app.check_running(), app.save_import_pending):
            raise HTTPException(409, reason)

    async def inspect(self, app: App, actor: int, uploads: Sequence[UploadFile]) -> SavePreview:
        self.check_write(app)
        await self.cleanup()
        directory = Path(tempfile.mkdtemp(prefix="yukibot-save-", dir=config.DIR_TMP))
        try:
            filenames, prepared = await run_blocking_owned(_capture, app, directory, uploads)
            staged_revision = await run_blocking_owned(_staged_revision, directory)
            inventory = await self._inventory(app, actor)
            inventory.require_writable()
            plan = prepared if isinstance(prepared, PreparedSave) else None
            preview = SavePreview(
                upload_id=uuid4().hex, revision=inventory.revision,
                expires_at=datetime.now(timezone.utc) + _PREVIEW_LIFETIME,
                filenames=filenames,
                suggested=plan.suggested if plan else FileImport(),
                includes_save=plan.includes_save if plan else True,
                includes_terrain=plan.includes_terrain if plan else False,
                matching_terrain=plan.matching_terrain if plan else False,
            )
            with self._lock:
                if self._closed:
                    raise HTTPException(503, "The node is shutting down.")
                previous_id = self._current_upload_id(app, actor)
                previous = self._uploads.pop(previous_id) if previous_id else None
                self._uploads[preview.upload_id] = _Upload(
                    app, actor, directory, prepared, preview.revision, staged_revision, time.monotonic() + _PREVIEW_LIFETIME.total_seconds(),
                )
        except BaseException:
            await run_blocking_owned(_cleanup, directory)
            raise
        if previous:
            await run_blocking_owned(_cleanup, previous.directory)
        return preview

    @asynccontextmanager
    async def _mutation(self, app: App, actor: int, *, storage: bool = True) -> AsyncGenerator[_Inventory]:
        """Reserve storage before re-reading it so maintenance cannot invalidate the review."""
        guard = storage and policy_for(app).format is not SaveFormat.LIVE
        with self._manager().instance_maintenance(app):
            if not guard and app.save_import_pending:
                raise SaveRecoveryError(RECOVERY_REQUIRED)
            async with app.save_mutation_guard() if guard else nullcontext():
                with app.reserve_save_settings() if guard else nullcontext():
                    if guard and app.settings:
                        await run_blocking_owned(app.settings.app.check_files_current)
                    yield await self._inventory(app, actor)

    async def apply(self, app: App, actor: int, upload_id: str, request: SaveApply) -> SaveResult:
        upload = self._claim(app, actor, upload_id)
        keep = False
        try:
            # Retention must agree with the error reported to the review dialog.
            with save_errors():
                await run_on_loop(self._manager().runtime_loop, lambda: self._install(upload, request))
        except asyncio.CancelledError:
            self._invalidate(app)
            raise
        except HTTPException as error:
            if error.status_code not in (400, 409, 422):
                self._invalidate(app)
                raise
            with self._lock:
                if not self._closed and self._current_upload_id(app, actor) is None and time.monotonic() < upload.expires:
                    self._uploads[upload_id] = upload
                    keep = True
            if not keep:
                raise HTTPException(410, "This preview is no longer available. Upload the files again.") from error
            raise
        else:
            self._invalidate(app)
            return SaveResult(message="Save upload applied.")
        finally:
            if not keep:
                await run_blocking_owned(_cleanup, upload.directory)

    async def _install(self, upload: _Upload, request: SaveApply) -> None:
        app = upload.app
        async with self._mutation(app, upload.actor) as inventory:
            inventory.require_writable()
            if upload.revision != inventory.revision:
                raise HTTPException(412, "Saves changed after inspection. Upload the files again.")
            if request.revision != upload.revision:
                raise HTTPException(400, "Apply the revision from this upload's preview.")
            replace_ids = frozenset(request.replace_ids)
            if replace_ids and (
                len(replace_ids) != len(request.replace_ids) or replace_ids.difference(e.id for e in inventory.entries)
            ):
                raise HTTPException(400, "Choose distinct, existing saves to replace.")
            if await run_blocking_owned(_staged_revision, upload.directory) != upload.staged_revision:
                raise SaveChangedError("The staged files changed. Upload the files again.")
            if isinstance(upload.prepared, PreparedSave):
                replacements = {
                    entry.id: entry.storage_revision for entry in inventory.entries
                    if entry.id in replace_ids and entry.storage_revision is not None
                }
                await run_blocking_owned(upload.prepared.install, request.destination, replacements)
                return
            source = upload.prepared
            matches = frozenset(entry.id for entry in inventory.entries if entry.label == source.name)
            if not isinstance(request.destination, FileImport) or len(matches) > 1 or matches != replace_ids:
                raise HTTPException(409, "Confirm the matching live save before replacing it.")
            await app.upload_live_save(source)

    async def change(self, app: App, actor: int, request: SaveSelection, action: SaveAction) -> SaveResult:
        try:
            if action is SaveAction.DELETE:
                await run_on_loop(self._manager().runtime_loop, lambda: self._change(app, actor, request, action))
                message = "Deleted save."
            elif action is SaveAction.SELECT:
                await self._change(app, actor, request, action)
                message = "Selected save for the next start."
            else:
                raise ValueError("Unsupported save mutation.")
        except (SaveApiUnavailable, asyncio.CancelledError):
            self._invalidate(app)
            raise
        self._invalidate(app)
        return SaveResult(message=message)

    async def _change(self, app: App, actor: int, request: SaveSelection, action: SaveAction) -> None:
        async with self._mutation(app, actor, storage=action is SaveAction.DELETE) as inventory:
            if inventory.unavailable:
                raise HTTPException(503, "Save API unavailable.")
            if inventory.revision != request.revision:
                raise HTTPException(412, _STALE)
            entry = next((e for e in inventory.entries if e.id == request.id), None)
            if entry is None:
                raise HTTPException(404, "Unknown save.")
            permissions = inventory.permissions(entry)
            if action not in permissions:
                raise HTTPException(403, "This save action is not available.")
            if reason := permissions[action]:
                raise HTTPException(409, reason)
            if action is SaveAction.SELECT:
                key = inventory.policy.setting_key
                if key is None or entry.selection is None:
                    raise HTTPException(409, "This save cannot be selected.")
                await self._operations.save_single_setting(app, actor, key, entry.selection)
            else:
                await app.delete_reviewed_save_async(entry)
