"""Mod inventory, mutation, upload, and metadata operations for the node API."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import shutil
import tempfile
import time
from threading import Event
from uuid import uuid4
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Literal, Protocol, cast

from fastapi import HTTPException, UploadFile

import apps._node_api as app_node_api
import apps.factorio.node_api as factorio_node_api
import config
from . import mod as mod_contracts
from _async_utils import run_blocking, run_blocking_cancellable, run_blocking_owned
from _file import File_Utils, MOD_UPLOAD_STAGING_PREFIX
from _mod_ops import RunningAppModMutationError, require_app_stopped_for_mod_mutation
from _security import Access_Control, Power_Level
from _utils import Utilities
from apps._app import App, ConfigT
from apps._config import (
    BulkLauncherMetadataDiscovery,
    BulkLauncherMetadataEntry,
    BulkLauncherMetadataStatus,
    KnownModPageProvider,
    LauncherMetadataDiscovery,
    LauncherMetadataResolution,
    ModDownloadBlockReason,
    ModPageDiscovery,
    ModPlacement,
    ModType,
    known_mod_page_providers,
)
from apps._launcher_metadata import (
    BulkLauncherMetadataTarget,
    discover_bulk_launcher_metadata,
    discover_launcher_metadata,
    discover_mod_pages,
    resolve_launcher_metadata,
    resolve_launcher_metadata_resolution,
)
from apps._mod import Mod, Mod_Manager, ModUploadRollbackError, RunningModClassificationError
from apps._mod_catalog import ModAction, ModCatalog, ModInventoryEntry, ModSourceKind
from apps._mod_metadata import ModIdentity, ModIdentityKind, ScopeModMetadataStore
from apps._mod_models import ModReference
from apps.factorio import FactorioModPortalCandidate, FactorioVanillaMod
from apps.sevendays import Mod_7D2D
from apps.sevendays.mod_upload import PreparedModComponent, prepare_mod_archive
from apps.gmod import Gmod
from apps.factorio.node_api import (
    FactorioModUpdateApplyResult,
    NodeModDependencyResolutionResult,
    NodeModPortalVersionList,
    NodeModUpdateCheckResult,
    NodeModUpdateDependency,
)
from .app_state import NodeAppRuntimeSummary
from .client_pack import NodeClientPackService
from .mod_files import artifact_state, installation_state, reviewed_mod
from .operations import (
    NodeOperationKind,
    NodeOperationProgress,
    NodeOperationRecord,
    NodeOperationResourceConflict,
    NodeOperationService,
    NodeOperationState,
)
from .upload import persist_upload_to_temp, validated_upload_filename

_MOD_INVENTORY_CACHE_TTL_SECONDS = 5.0
_BULK_METADATA_RESULT_TTL_SECONDS = 60 * 60
_MOD_UPLOAD_PREVIEW_TTL_SECONDS = 30 * 60

log = logging.getLogger(__name__)
traffic_log = logging.getLogger(config.LOGGER_TRAFFIC)

class ModUploadPaths(Protocol):
    async def __call__(
        self,
        *,
        app: App,
        upload_sources: Sequence[app_node_api.NodeModUploadSource],
        actor_user_id: int,
        placement: ModPlacement,
    ) -> mod_contracts.NodeModUploadBatchResult: ...


def _remote_identity(reference: ModReference) -> ModIdentity:
    return ModIdentity(kind=ModIdentityKind.PROVIDER, namespace=reference.source.value, value=reference.source_key)


def _description_store(app: App) -> ScopeModMetadataStore:
    return ScopeModMetadataStore.for_scope(app.cfg.apps_dir, app.scope or app.name)


def _annotated_entries(app: App, entries: Iterable[ModInventoryEntry]) -> Iterable[ModInventoryEntry]:
    """Overlay shared descriptions without mutating cached source snapshots."""
    store = None
    for entry in entries:
        if entry.reference.source is not ModSourceKind.LOCAL:
            if store is None:
                store = _description_store(app)
                store.refresh()
            shared = store.resolve((_remote_identity(entry.reference),))
            if shared and shared.description:
                overrides = entry.metadata_overrides.model_copy(update={"description": shared.description})
                entry = replace(entry, description=shared.description, metadata_overrides=overrides)
        yield entry


def _http_exception(status_code: int, detail: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail=detail)


def _get_mod_or_404(manager: Mod_Manager, mod_name: str) -> Mod:
    try:
        return manager.get(mod_name)
    except ModuleNotFoundError as xcp:
        raise _http_exception(404, str(xcp)) from xcp


def supports_bundle_inspection(manager: Mod_Manager) -> bool:
    return issubclass(manager.mod_cls, Mod_7D2D)


def _mod_directory_times(app: App) -> tuple[int | None, ...]:
    """Detect files arriving between discovery and the end of provider lookups."""
    manager = app.mods
    if not isinstance(manager, Mod_Manager):
        return ()
    times: list[int | None] = []
    for folder in dict.fromkeys((manager.folder, manager.client_folder)):
        if folder is not None:
            try:
                times.append(folder.stat().st_mtime_ns)
            except FileNotFoundError:
                times.append(None)
    return tuple(times)


def _local_stamp(
    app: App, mods: tuple[mod_contracts.NodeModEntry, ...] = (), *, pack_stamp: tuple[str, ...] | None = None,
) -> tuple[str, ...]:
    """Include untracked candidates, reusing any artifact trees already walked for this inventory."""
    manager = app.mods
    if not isinstance(manager, Mod_Manager) or len(app.has_mod_catalog.sources) != 1:
        return ()
    known = {Path(mod.source_path): mod.artifact_revision for mod in mods if mod.artifact_revision}
    stamps = [artifact_state(path)[1] for path in (manager.db_path, manager.shared_metadata.path)]
    for folder in dict.fromkeys((manager.folder, manager.client_folder)):
        if folder is None or not folder.is_dir():
            continue
        stamps.append(str(folder))
        stamps.extend(known.get(path) or artifact_state(path)[1] for path in sorted(folder.iterdir()))
    stamps.extend(NodeClientPackService.source_stamp(app) if pack_stamp is None else pack_stamp)
    return tuple(stamps)


async def _edit_target(
    manager: Mod_Manager, name: str, reviewed: mod_contracts.NodeModEntry | None,
) -> Mod:
    if reviewed is None:
        await manager.reload_mods()
        return _get_mod_or_404(manager, name)
    return await run_blocking(reviewed_mod, manager, reviewed)


def _needs_launcher_metadata(mod: Mod) -> bool:
    if mod.mod_type.classification_locked:
        return False
    platforms = mod.cfg.platforms
    if platforms.modrinth is None or platforms.curseforge is None:
        return True
    providers = known_mod_page_providers(mod.cfg.mod_pages)
    return KnownModPageProvider.MODRINTH not in providers or (
        platforms.curseforge.page_url is not None and KnownModPageProvider.CURSEFORGE not in providers
    )


class _BulkMetadataCancellationRequested(Exception):
    """Raised when a bulk metadata operation reaches a safe stop boundary."""


@dataclass(frozen=True, slots=True)
class _StagedModUpload:
    app_name: str
    actor_user_id: int
    placement: ModPlacement
    directory: Path
    components: tuple[PreparedModComponent, ...]
    existing_targets: Mapping[str, tuple[str, str]]
    expires_at: float


@dataclass(frozen=True, slots=True)
class _ModUploadInventory:
    by_name: Mapping[str, Mod]
    by_native_id: Mapping[str, tuple[Mod, ...]]


@dataclass(frozen=True, slots=True)
class _UploadTarget:
    component: PreparedModComponent
    existing: Mod | None
    state: tuple[str, str] | None
    preview: mod_contracts.NodeModUploadComponent


class NodeModService:
    """Owns node-side mod inventory, mutations, uploads, and metadata workflows."""

    def __init__(
        self,
        *,
        node_name: Callable[[], str],
        require_acl: Callable[[], Access_Control],
        build_runtime_summary: Callable[[App], Awaitable[NodeAppRuntimeSummary]],
        invalidate_client_pack_content: Callable[[App], None],
        invalidate_mod_inventory: Callable[[str], None],
        upload_mod_paths: ModUploadPaths,
        operations: NodeOperationService,
    ) -> None:
        self._node_name = node_name
        self._require_acl = require_acl
        self._build_runtime_summary = build_runtime_summary
        self._invalidate_client_pack_content = invalidate_client_pack_content
        self._invalidate_mod_inventory = invalidate_mod_inventory
        self._upload_mod_paths_callback = upload_mod_paths
        self._operations = operations
        self._inventory_cache: dict[str, mod_contracts.TimedModInventory] = {}
        self._scope_locks: dict[str, asyncio.Lock] = {}
        self._inventory_cache_locks: dict[str, asyncio.Lock] = {}
        self._gmod_workshop_mutation_locks: dict[str, asyncio.Lock] = {}
        self._staged_mod_uploads: dict[str, _StagedModUpload] = {}
        self._mod_upload_locks: dict[str, asyncio.Lock] = {}

    def scope_lock(self, app: App) -> asyncio.Lock:
        """Serialize filesystem changes with discovery across instances sharing game metadata."""
        scope = getattr(app, "scope", None) or app.name
        return self._lock_for_app(locks=self._scope_locks, app_key=scope.casefold())

    def actor_level(self, actor_user_id: int) -> Power_Level:
        return self._require_acl().level_of(actor_user_id)

    def invalidate_inventory(self, app_name: str) -> None:
        self._inventory_cache.pop(app_name.casefold(), None)

    def invalidate_mod_content(self, app: App) -> None:
        self._invalidate_mod_inventory(app.name)
        self._invalidate_client_pack_content(app)

    async def refresh_inventory_source(
        self,
        *,
        app: App,
        source: ModSourceKind,
        actor_user_id: int,
    ) -> mod_contracts.NodeModList:
        """Refresh one source and return its updated aggregate Mods view."""

        await mod_contracts.require_mod_permission(self._require_acl(), actor_user_id, Power_Level.sudo)
        try:
            app.has_mod_catalog.source(source)
        except LookupError as xcp:
            raise _http_exception(404, str(xcp)) from xcp
        self._invalidate_mod_inventory(app.name)
        return await self._refresh_source_inventory(app=app, source=source)

    async def update_gmod_workshop_collection(
        self,
        *,
        app: App,
        update: mod_contracts.NodeGmodWorkshopCollectionUpdateRequest,
        actor_user_id: int,
    ) -> mod_contracts.NodeModList:
        """Persist a GMod collection source setting, then refresh only that source."""

        return await self._mutate_gmod_workshop_source(
            app=app,
            actor_user_id=actor_user_id,
            mutation=lambda gmod: gmod.update_workshop_collection(update.collection_id or None),
            refresh_workshop_source=True,
        )

    async def update_gmod_workshop_auto_update(
        self,
        *,
        app: App,
        update: mod_contracts.NodeGmodWorkshopAutoUpdateRequest,
        actor_user_id: int,
    ) -> mod_contracts.NodeModList:
        """Persist auto-update state and rebuild its view without a Steam refresh."""

        return await self._mutate_gmod_workshop_source(
            app=app,
            actor_user_id=actor_user_id,
            mutation=lambda gmod: gmod.update_workshop_auto_update(update.enabled),
            refresh_workshop_source=False,
        )

    async def update_gmod_workshop_client_content(
        self,
        *,
        app: App,
        update: mod_contracts.NodeGmodWorkshopClientContentUpdateRequest,
        actor_user_id: int,
    ) -> mod_contracts.NodeModList:
        """Persist explicit client content, synchronise Lua, and refresh the source."""

        return await self._mutate_gmod_workshop_source(
            app=app,
            actor_user_id=actor_user_id,
            mutation=lambda gmod: gmod.update_client_content_workshop_ids(update.item_ids),
            refresh_workshop_source=True,
        )

    async def add_gmod_workshop_client_content(
        self,
        *,
        app: App,
        add: mod_contracts.NodeGmodWorkshopClientContentAddRequest,
        actor_user_id: int,
    ) -> mod_contracts.NodeModList:
        """Add one explicit Workshop client-content item and refresh its source."""

        return await self._mutate_gmod_workshop_source(
            app=app,
            actor_user_id=actor_user_id,
            mutation=lambda gmod: gmod.add_client_content_workshop_item(add.item_reference),
            refresh_workshop_source=True,
        )

    async def remove_gmod_workshop_client_content(
        self,
        *,
        app: App,
        item_id: str,
        actor_user_id: int,
    ) -> mod_contracts.NodeModMutationResult:
        """Remove one explicit Workshop client-content item through its mod-row action."""

        await self._mutate_gmod_workshop_source(
            app=app,
            actor_user_id=actor_user_id,
            mutation=lambda gmod: gmod.remove_client_content_workshop_item(item_id),
            refresh_workshop_source=True,
        )
        normalised_item_id = item_id.strip()
        return mod_contracts.NodeModMutationResult(
            app_name=app.name,
            app_friendly=app.friendly,
            node=self._node_name(),
            mod_name=normalised_item_id,
            action=mod_contracts.NodeModMutationAction.DELETE,
            message=f"Removed Workshop client content {normalised_item_id}.",
            mod=None,
        )

    async def update_gmod_workshop_item_client_required(
        self,
        *,
        app: App,
        item_id: str,
        update: mod_contracts.NodeGmodWorkshopClientRequirementUpdateRequest,
        actor_user_id: int,
    ) -> mod_contracts.NodeModMutationResult:
        """Set the client-download requirement for one collection-mounted item."""

        await self._mutate_gmod_workshop_source(
            app=app,
            actor_user_id=actor_user_id,
            mutation=lambda gmod: gmod.update_workshop_item_client_required(item_id, update.client_required),
            refresh_workshop_source=True,
        )
        normalised_item_id = item_id.strip()
        message = (
            f"Workshop item {normalised_item_id} now requires client content."
            if update.client_required
            else f"Workshop item {normalised_item_id} is now optional for clients."
        )
        return mod_contracts.NodeModMutationResult(
            app_name=app.name,
            app_friendly=app.friendly,
            node=self._node_name(),
            mod_name=normalised_item_id,
            action=mod_contracts.NodeModMutationAction.UPDATE_CLIENT_REQUIRED,
            message=message,
            mod=None,
        )

    async def start_bulk_metadata_discovery(
        self,
        *,
        app: App,
        discovery_request: mod_contracts.NodeBulkLauncherMetadataRequest,
        actor_user_id: int,
    ) -> NodeOperationRecord:
        """Queue a durable discovery operation for the selected app's mods."""

        await self._require_bulk_metadata_permission(actor_user_id)
        operation = self._create_bulk_metadata_operation(
            app=app,
            actor_user_id=actor_user_id,
            kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
            summary="Queued to scan mod metadata.",
        )
        task: asyncio.Task[None] | None = None
        try:
            task = asyncio.create_task(
                self._run_bulk_metadata_discovery(
                    operation_id=operation.operation_id,
                    app=app,
                    discovery_request=discovery_request,
                ),
                name=f"mod-metadata-discovery-{operation.operation_id}",
            )
            self._operations.track_task(
                operation_id=operation.operation_id,
                task=cast(asyncio.Task[object], task),
            )
        except Exception as xcp:
            if task is not None:
                task.cancel()
            self._operations.finish(
                operation_id=operation.operation_id,
                state=NodeOperationState.FAILED,
                summary="Metadata discovery could not be started.",
                detail=type(xcp).__name__,
            )
            raise
        return operation

    async def start_bulk_metadata_apply(
        self,
        *,
        app: App,
        apply_request: mod_contracts.NodeBulkLauncherMetadataApplyRequest,
        actor_user_id: int,
    ) -> NodeOperationRecord:
        """Queue a durable apply operation from a retained discovery artifact."""

        await self._require_bulk_metadata_permission(actor_user_id)
        discovery = self._bulk_metadata_discovery_for_operation(
            app=app,
            operation_id=apply_request.discovery_operation_id,
        )
        selected_entries = self._selected_bulk_metadata_entries(
            discovery=discovery,
            apply_request=apply_request,
        )
        operation = self._create_bulk_metadata_operation(
            app=app,
            actor_user_id=actor_user_id,
            kind=NodeOperationKind.MOD_METADATA_APPLY,
            summary="Queued to apply mod metadata.",
        )
        task: asyncio.Task[None] | None = None
        try:
            task = asyncio.create_task(
                self._run_bulk_metadata_apply(
                    operation_id=operation.operation_id,
                    app=app,
                    apply_request=apply_request,
                    discovery=discovery,
                    selected_entries=selected_entries,
                ),
                name=f"mod-metadata-apply-{operation.operation_id}",
            )
            self._operations.track_task(
                operation_id=operation.operation_id,
                task=cast(asyncio.Task[object], task),
            )
        except Exception as xcp:
            if task is not None:
                task.cancel()
            self._operations.finish(
                operation_id=operation.operation_id,
                state=NodeOperationState.FAILED,
                summary="Metadata apply could not be started.",
                detail=type(xcp).__name__,
            )
            raise
        return operation

    async def bulk_metadata_discovery_result(
        self,
        *,
        app: App,
        operation_id: str,
        actor_user_id: int,
    ) -> BulkLauncherMetadataDiscovery:
        """Return the app-owned discovery result after authorisation."""

        await self._require_bulk_metadata_permission(actor_user_id)
        return self._bulk_metadata_discovery_for_operation(
            app=app,
            operation_id=operation_id,
        )

    async def bulk_metadata_apply_result(
        self,
        *,
        app: App,
        operation_id: str,
        actor_user_id: int,
    ) -> mod_contracts.NodeBulkLauncherMetadataApplyResult:
        """Return the app-owned apply result after authorisation."""

        await self._require_bulk_metadata_permission(actor_user_id)
        operation = self._bulk_metadata_operation_for_app(
            app=app,
            operation_id=operation_id,
            kind=NodeOperationKind.MOD_METADATA_APPLY,
        )
        if operation.state is not NodeOperationState.SUCCEEDED:
            raise _http_exception(409, "Bulk metadata apply has not completed successfully.")
        try:
            result = self._operations.get_result(operation_id=operation.operation_id)
        except LookupError as xcp:
            raise _http_exception(
                409,
                "Bulk metadata apply result is unavailable; run the apply again.",
            ) from xcp
        try:
            return mod_contracts.NodeBulkLauncherMetadataApplyResult.model_validate_json(
                result.payload_json
            )
        except ValueError as xcp:
            raise RuntimeError("Retained bulk metadata apply result is invalid.") from xcp

    async def cancel_bulk_metadata_operation(
        self,
        *,
        operation_id: str,
        actor_user_id: int,
    ) -> None:
        """Request cancellation through the operation's safe executor path."""

        await self._require_bulk_metadata_permission(actor_user_id)
        try:
            operation = self._operations.get(operation_id)
        except LookupError as xcp:
            raise LookupError("Bulk metadata operation was not found.") from xcp
        if operation.kind is NodeOperationKind.MOD_METADATA_DISCOVERY:
            self._operations.hard_cancel(operation_id=operation.operation_id)
        elif operation.kind is NodeOperationKind.MOD_METADATA_APPLY:
            self._operations.request_cancellation(operation_id=operation.operation_id)
        else:
            raise LookupError("Bulk metadata operation was not found.")

    def cancel_pending(self) -> None:
        """Stop local metadata work while preserving partial apply state safely."""

        self._operations.hard_cancel_pending(
            kind=NodeOperationKind.MOD_METADATA_DISCOVERY
        )
        self._operations.cancel_pending(kind=NodeOperationKind.MOD_METADATA_APPLY)

    async def build_mod_list(self, app: App) -> mod_contracts.NodeModList:
        async with self.scope_lock(app):
            inventory, app_stats = await asyncio.gather(
                self.inventory(app),
                self._build_runtime_summary(app),
            )
        traffic_log.info(
            "Node API built mod list: node=%s app=%s mods=%s",
            self._node_name(),
            app.name,
            len(inventory.mods),
        )
        return self._mod_list_from_inventory(app=app, inventory=inventory, app_stats=app_stats)

    @staticmethod
    def upload_limits() -> mod_contracts.NodeModUploadLimits:
        return mod_contracts.NodeModUploadLimits(
            max_bytes=config.NODE_API_MOD_UPLOAD_MAX_BYTES,
            max_extracted_bytes=config.NODE_API_MOD_ARCHIVE_LIMITS.extracted_bytes,
            max_file_bytes=config.NODE_API_MOD_ARCHIVE_LIMITS.file_bytes,
        )

    def _mod_list_from_inventory(
        self,
        *,
        app: App,
        inventory: mod_contracts.TimedModInventory,
        app_stats: NodeAppRuntimeSummary,
    ) -> mod_contracts.NodeModList:
        return mod_contracts.NodeModList(
            app_name=app.name,
            app_friendly=app.friendly,
            node=self._node_name(),
            summary=inventory.summary,
            mods=inventory.mods,
            app_stats=app_stats,
            source_statuses=inventory.source_statuses,
            upload_limits=self.upload_limits(),
        )

    @staticmethod
    def _lock_for_app(*, locks: dict[str, asyncio.Lock], app_key: str) -> asyncio.Lock:
        """Return the retained lock for one canonical application key."""

        lock = locks.get(app_key)
        if lock is None:
            lock = asyncio.Lock()
            locks[app_key] = lock
        return lock

    async def _refresh_source_inventory(
        self,
        *,
        app: App,
        source: ModSourceKind,
    ) -> mod_contracts.NodeModList:
        """Refresh and cache one source without reloading unrelated sources."""

        app_key = app.name.casefold()
        lock = self._lock_for_app(locks=self._inventory_cache_locks, app_key=app_key)
        async with lock:
            try:
                inventory = await self._refresh_inventory(app, source=source)
            except LookupError as xcp:
                raise _http_exception(404, str(xcp)) from xcp
            self._inventory_cache[app_key] = inventory
        app_stats = await self._build_runtime_summary(app)
        return self._mod_list_from_inventory(app=app, inventory=inventory, app_stats=app_stats)

    async def _rebuild_inventory_without_source_refresh(
        self,
        *,
        app: App,
    ) -> mod_contracts.NodeModList:
        """Rebuild the aggregate view from retained source snapshots only."""

        app_key = app.name.casefold()
        lock = self._lock_for_app(locks=self._inventory_cache_locks, app_key=app_key)
        async with lock:
            inventory = await run_blocking(self._inventory_from_catalog, app=app, catalog=app.has_mod_catalog)
            self._inventory_cache[app_key] = inventory
        app_stats = await self._build_runtime_summary(app)
        return self._mod_list_from_inventory(app=app, inventory=inventory, app_stats=app_stats)

    async def _mutate_gmod_workshop_source(
        self,
        *,
        app: App,
        actor_user_id: int,
        mutation: Callable[[Gmod], object],
        refresh_workshop_source: bool,
    ) -> mod_contracts.NodeModList:
        """Apply one sudo-only GMod source mutation and update its inventory."""

        await mod_contracts.require_mod_permission(self._require_acl(), actor_user_id, Power_Level.sudo)
        gmod = self._require_gmod_workshop_app(app)
        app_key = app.name.casefold()
        mutation_lock = self._lock_for_app(locks=self._gmod_workshop_mutation_locks, app_key=app_key)
        async with mutation_lock:
            self._invalidate_mod_inventory(app.name)
            try:
                mutation(gmod)
            except (TypeError, ValueError) as xcp:
                raise _http_exception(400, str(xcp)) from xcp
            if refresh_workshop_source:
                return await self._refresh_source_inventory(app=app, source=ModSourceKind.STEAM_WORKSHOP)
            return await self._rebuild_inventory_without_source_refresh(app=app)

    @staticmethod
    async def local_inventory_unchanged(app: App, inventory: mod_contracts.TimedModInventory) -> bool:
        """Prove a local snapshot is current without unpacking mods or calling providers."""
        return bool(inventory.local_stamp) and await run_blocking(_local_stamp, app) == inventory.local_stamp

    async def inventory(self, app: App, *, fresh: bool = False) -> mod_contracts.TimedModInventory:
        app_key = app.name.casefold()
        now = time.monotonic()
        cached = self._inventory_cache.get(app_key)
        if not fresh and cached is not None and now - cached.captured_at_seconds < _MOD_INVENTORY_CACHE_TTL_SECONDS:
            return cached
        lock = self._lock_for_app(locks=self._inventory_cache_locks, app_key=app_key)
        async with lock:
            now = time.monotonic()
            cached = self._inventory_cache.get(app_key)
            if not fresh and cached is not None and now - cached.captured_at_seconds < _MOD_INVENTORY_CACHE_TTL_SECONDS:
                return cached
            # A review bypasses the TTL, but an unchanged filesystem stamp still
            # proves the local snapshot current. Remote sources have no such stamp.
            if cached is not None and await self.local_inventory_unchanged(app, cached):
                inventory = replace(cached, captured_at_seconds=time.monotonic())
            else:
                inventory = await self._refresh_inventory(app)
            self._inventory_cache[app_key] = inventory
            return inventory

    async def _refresh_inventory(
        self, app: App, *, source: ModSourceKind | None = None,
    ) -> mod_contracts.TimedModInventory:
        catalog = app.has_mod_catalog
        before = await run_blocking(_mod_directory_times, app)
        try:
            if source is None:
                await catalog.refresh()
            else:
                await catalog.refresh_source(source, invalidate=True)
        except RunningModClassificationError as error:
            raise _http_exception(409, str(error)) from error
        inventory = await run_blocking(self._inventory_from_catalog, app=app, catalog=catalog)
        if inventory.local_stamp and before != await run_blocking(_mod_directory_times, app):
            return replace(inventory, local_stamp=())
        return inventory

    def _inventory_from_catalog(
        self,
        *,
        app: App,
        catalog: ModCatalog,
    ) -> mod_contracts.TimedModInventory:
        """Materialise a node inventory from an already refreshed catalog."""

        entries = catalog.list_entries()
        gmod_workshop_state = (
            mod_contracts.NodeGmodWorkshopSourceState.from_source_state(app.workshop_source.source_state)
            if isinstance(app, Gmod)
            else None
        )
        mods = tuple(self._inventory_entry_to_node_entry(entry) for entry in _annotated_entries(app, entries))
        statuses = tuple(
            mod_contracts.NodeModSourceStatus.from_source_status(
                status,
                gmod_workshop_state=(
                    gmod_workshop_state
                    if status.source is ModSourceKind.STEAM_WORKSHOP
                    else None
                ),
            )
            for status in catalog.source_statuses
        )
        digest = hashlib.sha256()
        for mod in mods:
            digest.update(json.dumps(mod.to_mapping(), sort_keys=True).encode())
            digest.update(mod.artifact_revision.encode())
        for status in statuses:
            digest.update(json.dumps(status.to_mapping(), sort_keys=True).encode())
        pack_stamp = NodeClientPackService.source_stamp(app) if isinstance(app.mods, Mod_Manager) else ()
        for stamp in pack_stamp:
            digest.update(stamp.encode())
        return mod_contracts.TimedModInventory(
            captured_at_seconds=time.monotonic(),
            summary=mod_contracts.NodeModSummary(
                total_count=len(entries),
                enabled_count=sum(
                    1 for entry in entries if entry.placement is ModPlacement.SERVER_ENABLED
                ),
                disabled_count=sum(
                    1 for entry in entries if entry.placement is ModPlacement.SERVER_DISABLED
                ),
                coremod_count=sum(
                    1 for entry in entries if entry.mod_type.is_protected
                ),
                downloadable_count=sum(1 for entry in entries if entry.downloadable),
                non_downloadable_count=sum(1 for entry in entries if not entry.downloadable),
                client_only_count=sum(
                    1 for entry in entries if entry.placement is ModPlacement.CLIENT_ONLY
                ),
                client_pack_eligible_count=sum(
                    1 for entry in entries if entry.client_pack_eligible
                ),
            ),
            mods=mods,
            source_statuses=statuses,
            revision=digest.hexdigest(),
            local_stamp=_local_stamp(app, mods, pack_stamp=pack_stamp),
        )

    @staticmethod
    def _require_gmod_workshop_app(app: App) -> Gmod:
        if not isinstance(app, Gmod):
            raise _http_exception(404, f"{app.friendly} does not expose a GMod Workshop source.")
        return app

    async def upload_mod_file(
        self,
        *,
        app: App,
        upload: UploadFile,
        upload_name: str | None,
        actor_user_id: int,
        placement: ModPlacement = ModPlacement.SERVER_ENABLED,
    ) -> mod_contracts.NodeModUploadResult:
        result = await self.upload_mod_files(
            app=app,
            uploads=[upload],
            upload_names=None if upload_name is None else [upload_name],
            actor_user_id=actor_user_id,
            placement=placement,
            require_single_component=True,
        )
        return self._single_mod_upload_result(result)

    async def upload_mod_files(
        self,
        *,
        app: App,
        uploads: Sequence[UploadFile],
        upload_names: Sequence[str] | None,
        actor_user_id: int,
        placement: ModPlacement = ModPlacement.SERVER_ENABLED,
        require_single_component: bool = False,
    ) -> mod_contracts.NodeModUploadBatchResult:
        manager = self.require_mod_upload_allowed(app=app, placement=placement)
        if supports_bundle_inspection(manager):
            preview = await self.inspect_mod_uploads(
                app=app, uploads=uploads, upload_names=upload_names, actor_user_id=actor_user_id, placement=placement,
            )
            names = tuple(component.name for component in preview.components if component.status == "new")
            if not names:
                await self.discard_mod_upload(app=app, actor_user_id=actor_user_id, upload_id=preview.upload_id)
                raise _http_exception(409, "All uploaded components are already installed or protected.")
            if require_single_component and len(names) != 1:
                await self.discard_mod_upload(app=app, actor_user_id=actor_user_id, upload_id=preview.upload_id)
                raise _http_exception(400, "Use the batch upload endpoint to install a bundle containing multiple new mods.")
            return await self.apply_mod_upload(app=app, actor_user_id=actor_user_id, upload_id=preview.upload_id, names=names)
        upload_sources = self._resolve_mod_upload_requests(uploads=uploads, upload_names=upload_names)
        if sum(upload.size or 0 for upload in uploads) > config.NODE_API_MOD_UPLOAD_MAX_BYTES:
            raise _http_exception(413, "The selected mod files exceed the mod upload limit.")
        temp_paths: list[Path] = []
        try:
            resolved_sources: list[app_node_api.NodeModUploadSource] = []
            for upload_request in upload_sources:
                temp_path = await persist_upload_to_temp(upload_request.upload, max_bytes=config.NODE_API_MOD_UPLOAD_MAX_BYTES)
                temp_paths.append(temp_path)
                resolved_sources.append(
                    app_node_api.NodeModUploadSource(
                        source_path=temp_path,
                        upload_name=upload_request.upload_name,
                    )
                )
            return await self.upload_mod_paths(
                app=app,
                upload_sources=resolved_sources,
                actor_user_id=actor_user_id,
                placement=placement,
                consume_sources=True,
            )
        finally:
            for temp_path in temp_paths:
                temp_path.unlink(missing_ok=True)

    @staticmethod
    def _mod_upload_inventory(manager: Mod_Manager) -> _ModUploadInventory:
        """Keep folder names and native identities in distinct namespaces."""
        by_name: dict[str, Mod] = {}
        by_native_id: dict[str, list[Mod]] = {}
        for mod in manager.index.values():
            name = mod.name.casefold()
            if name in by_name:
                raise ValueError(f"Installed mods have conflicting folder names: {mod.name}")
            by_name[name] = mod
            if native_id := mod.cfg.native_id:
                by_native_id.setdefault(native_id.casefold(), []).append(mod)
        return _ModUploadInventory(by_name, {key: tuple(mods) for key, mods in by_native_id.items()})

    @staticmethod
    def require_mod_upload_allowed(*, app: App, placement: ModPlacement, inspect: bool = False) -> Mod_Manager:
        """Reject unavailable uploads before receiving or preparing large files."""
        if app.mods is None:
            raise _http_exception(409, f"{app.friendly} does not support mods.")
        manager = app.has_mod_manager
        if inspect and not supports_bundle_inspection(manager):
            raise _http_exception(400, "Bundle inspection is available for 7D2D mods.")
        if placement is ModPlacement.SERVER_DISABLED:
            raise _http_exception(400, "New mod uploads cannot start server-disabled.")
        if placement is ModPlacement.CLIENT_ONLY and not app.mod_capabilities.supports_client_only:
            raise _http_exception(409, f"{app.friendly} does not support client-only mods.")
        require_app_stopped_for_mod_mutation(app)
        return manager

    @staticmethod
    def _installed_upload_component(component: PreparedModComponent, installed: _ModUploadInventory) -> Mod | None:
        by_name = installed.by_name.get(component.name.casefold())
        native_matches = installed.by_native_id.get((component.native_id or "").casefold(), ())
        if len(native_matches) > 1:
            raise ValueError(f"Multiple installed mods share the uploaded native identity: {component.native_id}")
        by_identity = native_matches[0] if native_matches else None
        if by_name is not None and by_identity is not None and by_name is not by_identity:
            raise ValueError(f"Uploaded mod folder and metadata identify different installed mods: {component.name}")
        if by_name and component.native_id and by_name.cfg.native_id and by_identity is None:
            raise ValueError(f"Remove {by_name.name!r} before reusing its folder for a different mod.")
        return by_name or by_identity

    def _resolve_upload_targets(
        self, manager: Mod_Manager, components: Sequence[PreparedModComponent], placement: ModPlacement,
    ) -> tuple[_UploadTarget, ...]:
        """Resolve the same installation, protection and path rules at preview and apply time."""
        installed = self._mod_upload_inventory(manager)
        candidates: list[tuple[PreparedModComponent, Mod, Mod | None]] = []
        for component in components:
            existing = self._installed_upload_component(component, installed)
            candidate = (
                existing if existing is not None and existing.name == component.name
                else manager.new_upload_mod(component.name, placement=placement)
            )
            candidates.append((component, candidate, existing))
        conflicts = manager.upload_conflicts(candidate for _, candidate, existing in candidates if existing is None)
        return tuple(
            _UploadTarget(
                component=component,
                existing=existing,
                state=installation_state(existing) if existing is not None else None,
                preview=self._mod_upload_component_preview(component, candidate, existing, component.name in conflicts),
            )
            for component, candidate, existing in candidates
        )

    @staticmethod
    def _mod_upload_component_preview(
        component: PreparedModComponent, candidate: Mod, existing: Mod | None, conflict: bool,
    ) -> mod_contracts.NodeModUploadComponent:
        installed_version = None if existing is None else existing.detect_version()
        status: mod_contracts.NodeModUploadComponentStatus
        if candidate.default_mod_type().classification_locked or existing is not None and existing.mod_type.classification_locked:
            status = "protected"
        elif existing is not None:
            version_changed = (
                component.version is not None and installed_version is not None
                and component.version != installed_version
            )
            status = "update" if version_changed else "existing"
        else:
            status = "existing" if conflict else "new"
        return mod_contracts.NodeModUploadComponent(
            name=component.name, size_bytes=component.size_bytes, status=status,
            version=component.version, installed_version=installed_version,
        )

    async def cleanup_mod_uploads(self, apps: Iterable[App] = ()) -> None:
        apps = tuple(apps)
        for upload_id, staged in tuple(self._staged_mod_uploads.items()):
            lock = self._lock_for_app(locks=self._mod_upload_locks, app_key=staged.app_name)
            if not lock.locked() and staged.expires_at <= time.monotonic():
                self._staged_mod_uploads.pop(upload_id)
                await self._remove_mod_upload_directory(staged.directory)
        active_directories = {staged.directory for staged in self._staged_mod_uploads.values()}
        cutoff = time.time() - _MOD_UPLOAD_PREVIEW_TTL_SECONDS
        for app in apps:
            manager = app.mods
            if manager is None or self._lock_for_app(locks=self._mod_upload_locks, app_key=app.name).locked():
                continue
            root = self._mod_upload_staging_root(manager)
            if not root.is_dir():
                continue
            for pointer in root.iterdir():
                try:
                    expired = pointer.name.startswith(MOD_UPLOAD_STAGING_PREFIX) and not pointer.is_symlink() and pointer.is_dir() and pointer not in active_directories and pointer.stat().st_mtime <= cutoff
                except FileNotFoundError:
                    continue
                if expired:
                    await self._remove_mod_upload_directory(pointer)

    @staticmethod
    async def _remove_mod_upload_directory(directory: Path) -> None:
        """Keep failed cleanup from hiding transfer errors or committed installations."""
        try:
            await run_blocking_owned(shutil.rmtree, directory)
        except FileNotFoundError:
            pass
        except OSError:
            log.exception("Could not remove mod upload staging directory: %s", directory)

    @staticmethod
    def _mod_upload_staging_root(manager: Mod_Manager, *, create: bool = False) -> Path:
        root = manager.folder.parent / ".yukibot/mod-uploads"
        if create:
            root.mkdir(parents=True, exist_ok=True)
            if root.stat().st_dev != manager.folder.stat().st_dev:
                raise ValueError("The app and Mods directory must share a filesystem for atomic mod installation.")
        return root

    async def inspect_mod_uploads(
        self, *, app: App, uploads: Sequence[UploadFile], upload_names: Sequence[str] | None,
        actor_user_id: int, placement: ModPlacement,
    ) -> mod_contracts.NodeModUploadPreview:
        manager = self.require_mod_upload_allowed(app=app, placement=placement, inspect=True)
        requests = self._resolve_mod_upload_requests(uploads=uploads, upload_names=upload_names)
        await self.cleanup_mod_uploads((app,))
        lock = self._lock_for_app(locks=self._mod_upload_locks, app_key=app.name)
        async with lock:
            for upload_id, previous in tuple(self._staged_mod_uploads.items()):
                if previous.app_name == app.name and previous.actor_user_id == actor_user_id:
                    self._staged_mod_uploads.pop(upload_id)
                    await self._remove_mod_upload_directory(previous.directory)
            destination = self._mod_upload_staging_root(manager, create=True)
            directory = Path(tempfile.mkdtemp(prefix=MOD_UPLOAD_STAGING_PREFIX, dir=destination))
            components: list[PreparedModComponent] = []
            cancelled = Event()
            try:
                received_bytes = 0
                extracted_bytes = 0
                file_count = 0
                member_count = 0
                for index, request in enumerate(requests):
                    stream = request.upload.file
                    stream.seek(0, 2)
                    received_bytes += stream.tell()
                    if received_bytes > config.NODE_API_MOD_UPLOAD_MAX_BYTES:
                        raise _http_exception(413, "The selected mod files exceed the mod upload limit.")
                    remaining = config.NODE_API_MOD_ARCHIVE_LIMITS.extracted_bytes - extracted_bytes
                    if remaining <= 0 or file_count >= config.NODE_API_MOD_ARCHIVE_LIMITS.file_count or member_count >= config.NODE_API_MOD_ARCHIVE_LIMITS.member_count:
                        raise ValueError("The selected mod archives exceed their extraction limits.")
                    archive_directory = directory / str(index)
                    archive_directory.mkdir()
                    limits = config.NODE_API_MOD_ARCHIVE_LIMITS
                    prepared = await run_blocking_cancellable(
                        cancelled, prepare_mod_archive, stream, request.upload_name, archive_directory,
                        limits=replace(limits, extracted_bytes=remaining, file_count=limits.file_count - file_count, member_count=limits.member_count - member_count), cancelled=cancelled,
                        validate_root=Mod_7D2D._validate_archive_root,
                    )
                    components.extend(prepared.components)
                    extracted_bytes += prepared.extracted_bytes
                    file_count += prepared.file_count
                    member_count += prepared.member_count
                if len({component.name.casefold() for component in components}) != len(components):
                    raise ValueError("The selected archives contain duplicate mod names.")
                native_ids = [component.native_id.casefold() for component in components if component.native_id]
                if len(set(native_ids)) != len(native_ids):
                    raise ValueError("The selected archives contain duplicate native mod identities.")
                await manager.reload_mods()
                targets = await run_blocking(self._resolve_upload_targets, manager, components, placement)
                preview = mod_contracts.NodeModUploadPreview(
                    upload_id=uuid4().hex,
                    components=tuple(target.preview for target in targets),
                    expires_at=datetime.now(timezone.utc) + timedelta(seconds=_MOD_UPLOAD_PREVIEW_TTL_SECONDS),
                )
                self._staged_mod_uploads[preview.upload_id] = _StagedModUpload(
                    app_name=app.name, actor_user_id=actor_user_id, placement=placement,
                    directory=directory, components=tuple(components),
                    existing_targets={
                        target.component.name: target.state for target in targets if target.state is not None
                    },
                    expires_at=time.monotonic() + _MOD_UPLOAD_PREVIEW_TTL_SECONDS,
                )
                return preview
            except BaseException:
                await self._remove_mod_upload_directory(directory)
                raise
            finally:
                for upload in uploads:
                    await upload.close()

    def _require_staged_upload(self, app: App, actor_user_id: int, upload_id: str) -> _StagedModUpload:
        staged = self._staged_mod_uploads.get(upload_id)
        if staged is None or staged.app_name != app.name or staged.actor_user_id != actor_user_id:
            raise _http_exception(404, "The staged mod upload was not found. Upload the archive again.")
        if staged.expires_at <= time.monotonic():
            raise _http_exception(410, "The mod upload preview expired. Upload the archive again.")
        return staged

    async def discard_mod_upload(self, *, app: App, actor_user_id: int, upload_id: str) -> None:
        async with self._lock_for_app(locks=self._mod_upload_locks, app_key=app.name):
            staged = self._require_staged_upload(app, actor_user_id, upload_id)
            self._staged_mod_uploads.pop(upload_id)
            await self._remove_mod_upload_directory(staged.directory)

    async def apply_mod_upload(
        self, *, app: App, actor_user_id: int, upload_id: str, names: tuple[str, ...],
        replace_names: tuple[str, ...] = (),
    ) -> mod_contracts.NodeModUploadBatchResult:
        async with self._lock_for_app(locks=self._mod_upload_locks, app_key=app.name):
            staged = self._require_staged_upload(app, actor_user_id, upload_id)
            try:
                selection = mod_contracts.NodeModUploadSelection(names=names, replace_names=replace_names)
            except ValueError as xcp:
                raise _http_exception(400, str(xcp)) from xcp
            selected_names = frozenset(selection.names)
            replacement_names = frozenset(selection.replace_names)
            require_app_stopped_for_mod_mutation(app)
            manager = app.has_mod_manager
            await manager.reload_mods()
            selected = tuple(component for component in staged.components if component.name in selected_names)
            if len(selected) != len(selected_names):
                raise _http_exception(400, "Select one or more components from this upload.")
            try:
                targets = await run_blocking(self._resolve_upload_targets, manager, selected, staged.placement)
            except ValueError as error:
                raise _http_exception(409, str(error)) from error
            sources: list[tuple[str, Path]] = []
            replacements: list[str] = []
            override_coremod = False
            for target in targets:
                component, existing, preview = target.component, target.existing, target.preview
                if target.state != staged.existing_targets.get(component.name):
                    raise _http_exception(409, f"The installed mod changed since this preview. Upload the archive again: {component.name}")
                if preview.status == "protected":
                    raise _http_exception(409, f"Protected mod components cannot be replaced: {component.name}")
                if preview.status != "new" and component.name not in replacement_names:
                    raise _http_exception(409, f"Mod is already installed. Select it explicitly for replacement: {component.name}")
                if preview.status != "new" and existing is None:
                    raise _http_exception(409, f"Mod has an unrecognised physical representation: {component.name}")
                target_name = component.name if existing is None else existing.name
                sources.append((target_name, component.directory))
                if existing is not None:
                    replacements.append(existing.name)
                    override_coremod = override_coremod or existing.is_coremod_type
            if len({name.casefold() for name, _directory in sources}) != len(sources):
                raise _http_exception(400, "Multiple uploaded components would replace the same installed mod.")
            if override_coremod:
                await mod_contracts.require_mod_permission(self._require_acl(), actor_user_id, Power_Level.sudo)
            require_app_stopped_for_mod_mutation(app)
            replacement_folders = frozenset(replacements)
            try:
                for name, directory in sources:
                    placement = manager.index[name].cfg.placement if name in replacement_folders else staged.placement
                    Mod_7D2D.set_archive_placement(directory, placement)
                mods = await manager.add_prepared_batch(
                    tuple(sources), placement=staged.placement,
                    replace_names=tuple(replacements), override_coremod=override_coremod,
                )
            except ModUploadRollbackError as xcp:
                recovery = staged.directory.with_name(f"recovery-{staged.directory.name}")
                staged.directory.rename(recovery)
                self._staged_mod_uploads.pop(upload_id)
                log.exception("Mod upload requires manual recovery: %s", recovery)
                self.invalidate_mod_content(app)
                raise _http_exception(
                    500, f"Mod installation and rollback failed. Files preserved for manual recovery at {recovery}"
                ) from xcp
            finally:
                for component in selected:
                    if component.directory.exists():
                        Mod_7D2D.set_archive_placement(component.directory, ModPlacement.SERVER_ENABLED)
            self._staged_mod_uploads.pop(upload_id)
            try:
                self.invalidate_mod_content(app)
            finally:
                await self._remove_mod_upload_directory(staged.directory)
            entries = await run_blocking(self._mod_entries, mods)
            return mod_contracts.NodeModUploadBatchResult(
                app_name=app.name, app_friendly=app.friendly, node=self._node_name(),
                mods=entries, message=self._mod_upload_message(app=app, mods=entries),
            )

    async def upload_mod_path(
        self,
        *,
        app: App,
        source_path: Path,
        upload_name: str,
        actor_user_id: int,
        placement: ModPlacement = ModPlacement.SERVER_ENABLED,
    ) -> mod_contracts.NodeModUploadResult:
        result = await self.upload_mod_paths(
            app=app,
            upload_sources=[app_node_api.NodeModUploadSource(source_path=source_path, upload_name=upload_name)],
            actor_user_id=actor_user_id,
            placement=placement,
            require_single_component=True,
        )
        return self._single_mod_upload_result(result)

    async def install_mod_from_link(
        self,
        *,
        app: App,
        url: str,
        actor_user_id: int,
        selected_mod_ids: Sequence[str] | None = None,
        version: str | None = None,
    ) -> mod_contracts.NodeModUploadBatchResult:
        return await factorio_node_api.install_mod_from_link(
            app=app,
            url=url,
            actor_user_id=actor_user_id,
            upload_mod_paths=self._upload_mod_paths_callback,
            selected_mod_ids=selected_mod_ids,
            version=version,
        )

    async def resolve_mod_link_dependencies(
        self,
        *,
        app: App,
        url: str,
        version: str | None = None,
    ) -> NodeModDependencyResolutionResult:
        return await factorio_node_api.resolve_mod_link_dependencies(
            app=app,
            node_name=self._node_name(),
            url=url,
            version=version,
        )

    async def list_mod_link_versions(
        self,
        *,
        app: App,
        url: str,
    ) -> NodeModPortalVersionList:
        return await factorio_node_api.list_mod_link_versions(app=app, node_name=self._node_name(), url=url)

    async def list_installed_mod_versions(
        self,
        *,
        app: App,
        mod_name: str,
    ) -> NodeModPortalVersionList:
        return await factorio_node_api.list_installed_mod_versions(
            app=app,
            node_name=self._node_name(),
            mod_name=mod_name,
        )

    async def _factorio_mod_versions(self, *, app: App, url: str) -> NodeModPortalVersionList:
        return await factorio_node_api.factorio_mod_versions(app=app, node_name=self._node_name(), url=url)

    @staticmethod
    def _factorio_installed_mod_ids(app: App) -> frozenset[str]:
        return frozenset(factorio_node_api.factorio_installed_mods_by_id(app))

    @staticmethod
    def _factorio_vanilla_mods(app: App) -> Mapping[str, FactorioVanillaMod]:
        return factorio_node_api.factorio_vanilla_mods_by_id(app)

    @staticmethod
    def _factorio_installed_mods_by_id(app: App) -> Mapping[str, Mod]:
        return factorio_node_api.factorio_installed_mods_by_id(app)

    async def check_mod_update(
        self,
        *,
        app: App,
        mod_name: str,
        version: str | None = None,
    ) -> NodeModUpdateCheckResult:
        return await factorio_node_api.check_mod_update(
            app=app,
            node_name=self._node_name(),
            mod_name=mod_name,
            version=version,
        )

    async def update_mod(
        self,
        *,
        app: App,
        mod_name: str,
        actor_user_id: int,
        version: str | None = None,
    ) -> mod_contracts.NodeModUploadBatchResult:
        update_result: FactorioModUpdateApplyResult = await factorio_node_api.update_mod(
            app=app,
            node_name=self._node_name(),
            mod_name=mod_name,
            version=version,
        )
        old_mod = update_result.old_mod
        added_mods = update_result.added_mods
        update_check = update_result.update_check
        dependency_actions = update_result.dependency_actions

        traffic_log.info(
            "Node API mod updated: node=%s app=%s old_mod=%s new_mod=%s actor=%s",
            self._node_name(),
            app.name,
            old_mod.name,
            ",".join(updated_mod.name for updated_mod in added_mods),
            actor_user_id,
        )
        self.invalidate_mod_content(app)
        updated_entries = await run_blocking(self._mod_entries, added_mods)
        dependency_change_count = len(dependency_actions)
        dependency_suffix = (
            ""
            if dependency_change_count == 0
            else f" Updated {dependency_change_count} required dependenc{'ies' if dependency_change_count != 1 else 'y'}."
        )
        return mod_contracts.NodeModUploadBatchResult(
            app_name=app.name,
            app_friendly=app.friendly,
            node=self._node_name(),
            message=(
                f"Updated `{old_mod.friendly}` from {update_check.current_version} "
                f"to {update_check.latest_version}.{dependency_suffix}"
            ),
            mods=updated_entries,
        )

    async def check_installed_update(
        self,
        *,
        app: App,
        mod: Mod,
        version: str | None = None,
    ) -> NodeModUpdateCheckResult:
        return await factorio_node_api.check_factorio_mod_update(
            app=app,
            node_name=self._node_name(),
            mod=mod,
            version=version,
        )

    @staticmethod
    def _factorio_dependency_update_entry(
        *,
        candidate: FactorioModPortalCandidate,
        installed_mod: Mod | None,
        vanilla_mod: FactorioVanillaMod | None = None,
    ) -> NodeModUpdateDependency:
        return factorio_node_api.factorio_dependency_update_entry(
            candidate=candidate,
            installed_mod=installed_mod,
            vanilla_mod=vanilla_mod,
        )

    @staticmethod
    def _factorio_dependency_update_summary(
        dependencies: Iterable[NodeModUpdateDependency],
    ) -> str | None:
        return factorio_node_api.factorio_dependency_update_summary(dependencies)

    @staticmethod
    def _factorio_mod_update_page_url(mod: Mod) -> str:
        try:
            return factorio_node_api.factorio_mod_update_page_url(mod)
        except ValueError as xcp:
            raise _http_exception(400, str(xcp)) from xcp

    async def upload_mod_paths(
        self,
        *,
        app: App,
        upload_sources: Sequence[app_node_api.NodeModUploadSource],
        actor_user_id: int,
        placement: ModPlacement = ModPlacement.SERVER_ENABLED,
        consume_sources: bool = False,
        require_single_component: bool = False,
    ) -> mod_contracts.NodeModUploadBatchResult:
        try:
            manager = self.require_mod_upload_allowed(app=app, placement=placement)
        except RunningAppModMutationError as error:
            raise _http_exception(409, str(error)) from error
        resolved_upload_sources = self._validated_mod_upload_sources(upload_sources)
        if supports_bundle_inspection(manager):
            uploads: list[UploadFile] = []
            try:
                for source in resolved_upload_sources:
                    uploads.append(UploadFile(source.source_path.open("rb"), filename=source.upload_name))
                return await self.upload_mod_files(
                    app=app, uploads=uploads, upload_names=None, actor_user_id=actor_user_id,
                    placement=placement, require_single_component=require_single_component,
                )
            finally:
                for upload in uploads:
                    await upload.close()
        try:
            await manager.reload_mods()
            target = manager.folder
            if placement is ModPlacement.CLIENT_ONLY and manager.client_folder is not None:
                target = manager.client_folder
                target.mkdir(parents=True, exist_ok=True)
            # Finish cross-device copies in staging so installation only needs a rename.
            staging = target if target.is_mount() else target.parent
            with tempfile.TemporaryDirectory(prefix=MOD_UPLOAD_STAGING_PREFIX, dir=staging) as temp_dir:
                def stage() -> tuple[Path, ...]:
                    paths: list[Path] = []
                    transfer = File_Utils.move if consume_sources else File_Utils.copy
                    for source in resolved_upload_sources:
                        destination = Path(temp_dir) / source.upload_name
                        transfer(source.source_path, destination, False)
                        paths.append(destination)
                    return tuple(paths)

                staged = await run_blocking_owned(stage)
                require_app_stopped_for_mod_mutation(app)
                uploaded_mods = await manager.add_batch(staged, placement=placement)
        except ModUploadRollbackError as xcp:
            self.invalidate_mod_content(app)
            log.exception("Mod upload requires manual recovery for %s", app.name)
            raise _http_exception(500, "Mod installation and rollback failed. Manual recovery is required.") from xcp
        except RunningAppModMutationError as xcp:
            raise _http_exception(409, str(xcp)) from xcp
        except FileNotFoundError as xcp:
            raise _http_exception(404, str(xcp)) from xcp
        except FileExistsError as xcp:
            raise _http_exception(409, str(xcp)) from xcp
        except ValueError as xcp:
            raise _http_exception(400, str(xcp)) from xcp
        except Exception as xcp:
            raise _http_exception(500, f"Mod upload failed: {xcp}") from xcp

        traffic_log.info(
            "Node API mods uploaded: node=%s app=%s mods=%s actor=%s",
            self._node_name(),
            app.name,
            ",".join(mod.name for mod in uploaded_mods),
            actor_user_id,
        )
        self.invalidate_mod_content(app)
        mod_entries = await run_blocking(self._mod_entries, uploaded_mods)
        return mod_contracts.NodeModUploadBatchResult(
            app_name=app.name,
            app_friendly=app.friendly,
            node=self._node_name(),
            message=self._mod_upload_message(app=app, mods=mod_entries),
            mods=mod_entries,
        )

    async def mutate_mod(
        self,
        *,
        app: App,
        mod_name: str,
        action: mod_contracts.NodeModMutationAction,
        actor_user_id: int,
    ) -> mod_contracts.NodeModMutationResult:
        if action is mod_contracts.NodeModMutationAction.UPDATE_CLIENT_REQUIRED:
            await mod_contracts.require_mod_permission(
                self._require_acl(), actor_user_id,
                mod_contracts.required_mod_mutation_level(action),
            )
            raise _http_exception(
                400,
                "Client requirement changes are only available through the GMod Workshop source.",
            )
        try:
            manager: Mod_Manager = app.has_mod_manager
            await manager.reload_mods()
            mod = _get_mod_or_404(manager, mod_name)
        except ValueError as error:
            raise _http_exception(409, str(error)) from error
        return await self.mutate_local(app=app, mod=mod, action=action, actor_user_id=actor_user_id)

    async def mutate_local(
        self, *, app: App, mod: Mod, action: mod_contracts.NodeModMutationAction, actor_user_id: int,
        persist: bool = True,
    ) -> mod_contracts.NodeModMutationResult:
        """Apply to the exact installation from a validated inventory."""
        manager = app.has_mod_manager
        try:
            override_protected_mod: bool = mod.is_protected and action in {
                mod_contracts.NodeModMutationAction.ENABLE,
                mod_contracts.NodeModMutationAction.DISABLE,
                mod_contracts.NodeModMutationAction.DELETE,
            }
            await mod_contracts.require_mod_permission(
                self._require_acl(), actor_user_id,
                mod_contracts.required_mod_mutation_level(action, is_protected=override_protected_mod),
            )
            if action in {
                mod_contracts.NodeModMutationAction.ENABLE,
                mod_contracts.NodeModMutationAction.DISABLE,
                mod_contracts.NodeModMutationAction.DELETE,
            }:
                mod.require_file_mutation()
            result_message: str
            result_mod_entry: mod_contracts.NodeModEntry | None

            if action in {mod_contracts.NodeModMutationAction.ENABLE, mod_contracts.NodeModMutationAction.DISABLE}:
                enable = action is mod_contracts.NodeModMutationAction.ENABLE
                if not mod.server_loadable:
                    verb = "enabled" if enable else "disabled"
                    raise _http_exception(409, f"Client-only mod cannot be {verb} on the server: {mod.name}")
                require_app_stopped_for_mod_mutation(app)
                updated_mod = await manager.set_enabled(mod, enable, override_coremod=override_protected_mod, persist=persist)
                result_message = f"{'Enabled' if enable else 'Disabled'} {updated_mod.friendly}."
                result_mod_entry = await run_blocking(self._mod_entry, updated_mod) if persist else None
            elif action is mod_contracts.NodeModMutationAction.TOGGLE_COREMOD:
                if mod.mod_type.classification_locked:
                    raise _http_exception(409, f"{mod.mod_type.label} mods cannot be converted to or from coremods.")
                updated_mod = await manager.set_coremod(mod, not mod.is_coremod_type)
                coremod_text: Literal["enabled", "disabled"] = "enabled" if updated_mod.is_coremod_type else "disabled"
                result_message = f"Coremod {coremod_text} for {updated_mod.friendly}."
                result_mod_entry = await run_blocking(self._mod_entry, updated_mod)
            elif action is mod_contracts.NodeModMutationAction.TOGGLE_DOWNLOAD_BLOCK:
                reason: ModDownloadBlockReason | None = (
                    ModDownloadBlockReason.OTHER if mod.downloadable else mod.default_download_block_reason()
                )
                updated_mod = await manager.set_download_block_reason(mod, reason)
                blocked_text: Literal["blocked from download", "download-enabled"] = (
                    "blocked from download" if updated_mod.download_block_label is not None else "download-enabled"
                )
                result_message = f"{updated_mod.friendly} is now {blocked_text}."
                result_mod_entry = await run_blocking(self._mod_entry, updated_mod)
            elif action is mod_contracts.NodeModMutationAction.DELETE:
                require_app_stopped_for_mod_mutation(app)
                await manager.remove(
                    mod,
                    override_coremod=override_protected_mod, persist=persist,
                )
                result_message = f"Deleted {mod.friendly}."
                result_mod_entry = None
            else:
                raise ValueError(f"Unsupported mod mutation action: {action}")
        except (RunningAppModMutationError, ValueError) as xcp:
            raise _http_exception(409, str(xcp)) from xcp

        traffic_log.info(
            "Node API mod mutated: node=%s app=%s mod=%s action=%s actor=%s",
            self._node_name(),
            app.name,
            mod.name,
            action.value,
            actor_user_id,
        )
        if persist:
            self.invalidate_mod_content(app)
        return mod_contracts.NodeModMutationResult(
            app_name=app.name,
            app_friendly=app.friendly,
            node=self._node_name(),
            mod_name=mod.name,
            action=action,
            message=result_message,
            mod=result_mod_entry,
        )

    async def _metadata_target(self, app: App, mod_name: str, actor_user_id: int) -> Mod:
        await mod_contracts.require_mod_permission(
            self._require_acl(), actor_user_id,
            mod_contracts.required_mod_mutation_level(mod_contracts.NodeModMutationAction.UPDATE_PROPERTIES),
        )
        async with self.scope_lock(app):
            return await _edit_target(app.has_mod_manager, mod_name, None)

    async def find_mod_pages(
        self,
        *,
        app: App[ConfigT],
        mod_name: str,
        resolve_request: mod_contracts.NodeModPageResolveRequest,
        actor_user_id: int,
    ) -> ModPageDiscovery:
        mod = await self._metadata_target(app, mod_name, actor_user_id)
        version = app.cfg.version
        try:
            return await discover_mod_pages(
                scope=app.scope,
                existing_mod_pages=resolve_request.mod_pages,
                local_path=mod.storage_path,
                local_filename=mod.name,
                friendly_name=mod.friendly,
                detected_version=mod.version,
                game_version=None if version is None else version.main,
                loader=None if version is None else version.loader,
                providers=resolve_request.providers,
            )
        except (OSError, ValueError) as xcp:
            raise _http_exception(409, str(xcp)) from xcp

    @staticmethod
    def _bulk_launcher_metadata_targets(
        *,
        manager: Mod_Manager,
        discovery_request: mod_contracts.NodeBulkLauncherMetadataRequest,
    ) -> tuple[BulkLauncherMetadataTarget, ...]:
        mods = (
            tuple(_get_mod_or_404(manager, mod_name) for mod_name in discovery_request.mod_names)
            if discovery_request.mod_names
            else tuple(manager.list_mods())
        )
        return tuple(
            BulkLauncherMetadataTarget(
                mod_name=mod.name,
                friendly_name=mod.friendly,
                local_path=mod.storage_path,
                existing_mod_pages=mod.cfg.mod_pages,
                existing_platforms=mod.cfg.platforms,
            )
            for mod in mods
            if _needs_launcher_metadata(mod)
        )

    async def _run_bulk_metadata_discovery(
        self,
        *,
        operation_id: str,
        app: App,
        discovery_request: mod_contracts.NodeBulkLauncherMetadataRequest,
    ) -> None:
        started_at = time.monotonic()
        try:
            self._operations.begin(
                operation_id=operation_id,
                progress=NodeOperationProgress(
                    summary="Scanning mod metadata.",
                    phase="discovering",
                ),
            )
            self._raise_if_bulk_metadata_cancellation_requested(operation_id)
            async with self.scope_lock(app):
                manager: Mod_Manager = app.has_mod_manager
                await manager.reload_mods()
                self._raise_if_bulk_metadata_cancellation_requested(operation_id)
                targets = self._bulk_launcher_metadata_targets(
                    manager=manager,
                    discovery_request=discovery_request,
                )
            self._operations.update_active(
                operation_id=operation_id,
                progress=NodeOperationProgress(
                    summary="Scanning mod metadata.",
                    phase="discovering",
                    detail=f"Looking up {len(targets)} mod candidates.",
                    progress_percent=0.0,
                ),
            )
            discovery = await discover_bulk_launcher_metadata(
                scope=app.scope,
                targets=targets,
            )
            self._raise_if_bulk_metadata_cancellation_requested(operation_id)
            exact_count = len(discovery.exact_entries)
            self._operations.finish(
                operation_id=operation_id,
                state=NodeOperationState.SUCCEEDED,
                summary="Metadata discovery is ready for review.",
                detail=(
                    f"Found {exact_count} exact matches from {len(discovery.entries)} candidates."
                ),
                progress_percent=100.0,
                result_payload_json=discovery.model_dump_json(),
                result_ttl_seconds=_BULK_METADATA_RESULT_TTL_SECONDS,
            )
            log.info(
                "Bulk mod metadata discovery completed: node=%s app=%s operation=%s exact=%s "
                "unmatched=%s provider_errors=%s elapsed=%.2fs",
                self._node_name(),
                app.name,
                operation_id,
                exact_count,
                len(discovery.entries) - exact_count,
                len(discovery.provider_errors),
                time.monotonic() - started_at,
            )
        except _BulkMetadataCancellationRequested:
            self._finish_bulk_metadata_discovery_cancelled(operation_id=operation_id)
            log.info(
                "Bulk mod metadata discovery cancelled: node=%s app=%s operation=%s elapsed=%.2fs",
                self._node_name(),
                app.name,
                operation_id,
                time.monotonic() - started_at,
            )
        except asyncio.CancelledError:
            self._finish_bulk_metadata_discovery_cancelled(operation_id=operation_id)
            raise
        except HTTPException as xcp:
            self._finish_bulk_metadata_failure(
                operation_id=operation_id,
                summary="Metadata discovery failed.",
                detail=str(xcp.detail),
            )
        except (OSError, ValueError) as xcp:
            self._finish_bulk_metadata_failure(
                operation_id=operation_id,
                summary="Metadata discovery failed.",
                detail=str(xcp),
            )
        except Exception as xcp:
            log.exception(
                "Bulk mod metadata discovery failed unexpectedly: node=%s app=%s operation=%s",
                self._node_name(),
                app.name,
                operation_id,
            )
            self._finish_bulk_metadata_failure(
                operation_id=operation_id,
                summary="Metadata discovery failed.",
                detail=type(xcp).__name__,
            )

    async def _run_bulk_metadata_apply(
        self,
        *,
        operation_id: str,
        app: App,
        apply_request: mod_contracts.NodeBulkLauncherMetadataApplyRequest,
        discovery: BulkLauncherMetadataDiscovery,
        selected_entries: tuple[BulkLauncherMetadataEntry, ...],
    ) -> None:
        applied_mod_names: list[str] = []
        applied_type_mod_names: list[str] = []
        started_at = time.monotonic()
        try:
            self._operations.begin(
                operation_id=operation_id,
                progress=NodeOperationProgress(
                    summary="Applying mod metadata.",
                    phase="applying",
                    progress_percent=0.0,
                ),
            )
            self._raise_if_bulk_metadata_cancellation_requested(operation_id)
            async with self.scope_lock(app):
                manager: Mod_Manager = app.has_mod_manager
                await manager.reload_mods()
                self._raise_if_bulk_metadata_cancellation_requested(operation_id)
                type_selection_names = frozenset(
                    apply_request.apply_suggested_type_mod_names
                )
                selected_count = len(selected_entries)
                for position, entry in enumerate(selected_entries, start=1):
                    self._raise_if_bulk_metadata_cancellation_requested(operation_id)
                    apply_suggested_mod_type = entry.mod_name in type_selection_names
                    await manager.apply_discovered_launcher_metadata(
                        entry.mod_name,
                        entry,
                        apply_suggested_mod_type=apply_suggested_mod_type,
                    )
                    applied_mod_names.append(entry.mod_name)
                    if apply_suggested_mod_type:
                        applied_type_mod_names.append(entry.mod_name)
                    self._operations.update_active(
                        operation_id=operation_id,
                        progress=NodeOperationProgress(
                            summary=f"Applied metadata for {entry.friendly_name}.",
                            phase="applying",
                            detail=f"Applied {position} of {selected_count} selected mods.",
                            progress_percent=(position * 100.0) / selected_count,
                        ),
                        log_line=f"Applied metadata for {entry.friendly_name}.",
                    )
                    self._raise_if_bulk_metadata_cancellation_requested(operation_id)
            result = mod_contracts.NodeBulkLauncherMetadataApplyResult(
                discovery=discovery,
                applied_mod_names=tuple(applied_mod_names),
                applied_type_mod_names=tuple(applied_type_mod_names),
            )
            self._operations.finish(
                operation_id=operation_id,
                state=NodeOperationState.SUCCEEDED,
                summary="Metadata changes applied.",
                detail=f"Applied metadata to {len(applied_mod_names)} selected mods.",
                result_reference=apply_request.discovery_operation_id,
                progress_percent=100.0,
                result_payload_json=result.model_dump_json(),
                result_ttl_seconds=_BULK_METADATA_RESULT_TTL_SECONDS,
            )
            traffic_log.info(
                "Node API bulk mod metadata applied: node=%s app=%s count=%s",
                self._node_name(),
                app.name,
                len(applied_mod_names),
            )
            log.info(
                "Bulk mod metadata apply completed: node=%s app=%s operation=%s applied=%s "
                "types_updated=%s elapsed=%.2fs",
                self._node_name(),
                app.name,
                operation_id,
                len(applied_mod_names),
                len(applied_type_mod_names),
                time.monotonic() - started_at,
            )
        except _BulkMetadataCancellationRequested:
            self._finish_bulk_metadata_apply_cancelled(
                operation_id=operation_id,
                applied_count=len(applied_mod_names),
                selected_count=len(selected_entries),
            )
            log.info(
                "Bulk mod metadata apply cancelled: node=%s app=%s operation=%s "
                "applied_before_cancel=%s elapsed=%.2fs",
                self._node_name(),
                app.name,
                operation_id,
                len(applied_mod_names),
                time.monotonic() - started_at,
            )
        except asyncio.CancelledError:
            self._finish_bulk_metadata_apply_cancelled(
                operation_id=operation_id,
                applied_count=len(applied_mod_names),
                selected_count=len(selected_entries),
            )
            raise
        except HTTPException as xcp:
            self._finish_bulk_metadata_failure(
                operation_id=operation_id,
                summary="Metadata apply failed.",
                detail=str(xcp.detail),
            )
        except (OSError, ValueError) as xcp:
            self._finish_bulk_metadata_failure(
                operation_id=operation_id,
                summary="Metadata apply failed.",
                detail=str(xcp),
            )
        except Exception as xcp:
            log.exception(
                "Bulk mod metadata apply failed unexpectedly: node=%s app=%s operation=%s",
                self._node_name(),
                app.name,
                operation_id,
            )
            self._finish_bulk_metadata_failure(
                operation_id=operation_id,
                summary="Metadata apply failed.",
                detail=type(xcp).__name__,
            )
        finally:
            if applied_mod_names:
                self.invalidate_mod_content(app)

    async def _require_bulk_metadata_permission(self, actor_user_id: int) -> None:
        await mod_contracts.require_mod_permission(
            self._require_acl(), actor_user_id,
            mod_contracts.required_mod_mutation_level(
                mod_contracts.NodeModMutationAction.UPDATE_PROPERTIES
            ),
        )

    def _create_bulk_metadata_operation(
        self,
        *,
        app: App,
        actor_user_id: int,
        kind: NodeOperationKind,
        summary: str,
    ) -> NodeOperationRecord:
        try:
            return self._operations.create(
                kind=kind,
                node_name=self._node_name(),
                subject=app.friendly,
                requested_by_user_id=actor_user_id,
                app_name=app.name,
                progress=NodeOperationProgress(summary=summary),
                resource_keys=(f"mod-metadata:{app.name.casefold()}",),
            )
        except NodeOperationResourceConflict as xcp:
            raise _http_exception(
                409,
                "Another bulk metadata operation is already running for this app.",
            ) from xcp

    def _bulk_metadata_operation_for_app(
        self,
        *,
        app: App,
        operation_id: str,
        kind: NodeOperationKind,
    ) -> NodeOperationRecord:
        try:
            operation = self._operations.get(operation_id)
        except LookupError as xcp:
            raise _http_exception(404, "Bulk metadata operation was not found.") from xcp
        if (
            operation.kind is not kind
            or operation.app_name is None
            or operation.app_name.casefold() != app.name.casefold()
        ):
            raise _http_exception(404, "Bulk metadata operation was not found.")
        return operation

    def _bulk_metadata_discovery_for_operation(
        self,
        *,
        app: App,
        operation_id: str,
    ) -> BulkLauncherMetadataDiscovery:
        operation = self._bulk_metadata_operation_for_app(
            app=app,
            operation_id=operation_id,
            kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
        )
        if operation.state is not NodeOperationState.SUCCEEDED:
            raise _http_exception(
                409,
                "Bulk metadata discovery has not completed successfully.",
            )
        try:
            result = self._operations.get_result(operation_id=operation.operation_id)
        except LookupError as xcp:
            raise _http_exception(
                409,
                "Bulk metadata discovery is unavailable; run discovery again.",
            ) from xcp
        try:
            return BulkLauncherMetadataDiscovery.model_validate_json(result.payload_json)
        except ValueError as xcp:
            raise RuntimeError(
                "Retained bulk metadata discovery result is invalid."
            ) from xcp

    @staticmethod
    def _selected_bulk_metadata_entries(
        *,
        discovery: BulkLauncherMetadataDiscovery,
        apply_request: mod_contracts.NodeBulkLauncherMetadataApplyRequest,
    ) -> tuple[BulkLauncherMetadataEntry, ...]:
        type_selection_names = frozenset(
            apply_request.apply_suggested_type_mod_names
        )
        entries_by_name = {entry.mod_name: entry for entry in discovery.entries}
        selected_entries: list[BulkLauncherMetadataEntry] = []
        for mod_name in apply_request.mod_names:
            entry = entries_by_name.get(mod_name)
            if entry is None or entry.status is not BulkLauncherMetadataStatus.EXACT:
                raise _http_exception(
                    409,
                    "Bulk metadata apply selections must be exact matches from the discovery.",
                )
            selected_entries.append(entry)
        invalid_type_selection_names = tuple(
            entry.mod_name
            for entry in selected_entries
            if entry.mod_name in type_selection_names
            and (
                entry.suggested_mod_type is None
                or entry.suggested_mod_type is ModType.REGULAR
            )
        )
        if invalid_type_selection_names:
            raise _http_exception(
                409,
                "Bulk metadata type selections require non-Regular suggestions: "
                + ", ".join(invalid_type_selection_names),
            )
        return tuple(selected_entries)

    def _raise_if_bulk_metadata_cancellation_requested(
        self,
        operation_id: str,
    ) -> None:
        if self._operations.cancellation_requested(operation_id=operation_id):
            raise _BulkMetadataCancellationRequested

    def _finish_bulk_metadata_discovery_cancelled(self, *, operation_id: str) -> None:
        self._operations.finish(
            operation_id=operation_id,
            state=NodeOperationState.CANCELLED,
            summary="Metadata discovery cancelled.",
        )

    def _finish_bulk_metadata_apply_cancelled(
        self,
        *,
        operation_id: str,
        applied_count: int,
        selected_count: int,
    ) -> None:
        self._operations.finish(
            operation_id=operation_id,
            state=NodeOperationState.CANCELLED,
            summary="Metadata apply cancelled.",
            detail=(
                f"Applied {applied_count} of {selected_count} selected metadata entries "
                "before cancellation."
            ),
        )

    def _finish_bulk_metadata_failure(
        self,
        *,
        operation_id: str,
        summary: str,
        detail: str,
    ) -> None:
        self._operations.finish(
            operation_id=operation_id,
            state=NodeOperationState.FAILED,
            summary=summary,
            detail=detail,
        )

    async def resolve_mod_launcher_metadata(
        self,
        *,
        app: App[ConfigT],
        mod_name: str,
        resolve_request: mod_contracts.NodeModMetadataResolveRequest,
        actor_user_id: int,
    ) -> LauncherMetadataDiscovery:
        mod = await self._metadata_target(app, mod_name, actor_user_id)
        version = app.cfg.version
        try:
            return await discover_launcher_metadata(
                scope=app.scope,
                mod_pages=resolve_request.mod_pages,
                existing_urls=resolve_request.existing_launcher_urls,
                local_path=mod.storage_path,
                local_filename=mod.name,
                game_version=None if version is None else version.main,
                loader=None if version is None else version.loader,
                providers=resolve_request.providers,
            )
        except (OSError, ValueError) as xcp:
            raise _http_exception(409, str(xcp)) from xcp

    async def fetch_mod_launcher_metadata(
        self,
        *,
        app: App,
        mod_name: str,
        fetch_request: mod_contracts.NodeModMetadataFetchRequest,
        actor_user_id: int,
    ) -> LauncherMetadataResolution:
        mod = await self._metadata_target(app, mod_name, actor_user_id)
        try:
            return await resolve_launcher_metadata_resolution(
                scope=app.scope,
                urls=fetch_request.launcher_urls,
                local_filename=mod.name,
                local_path=mod.storage_path,
                providers=fetch_request.providers,
            )
        except ValueError as xcp:
            raise _http_exception(409, str(xcp)) from xcp

    async def update_description(
        self, *, app: App, entry: mod_contracts.NodeModEntry, actor_user_id: int, description: str | None,
    ) -> None:
        await mod_contracts.require_mod_permission(
            self._require_acl(), actor_user_id,
            mod_contracts.required_mod_mutation_level(mod_contracts.NodeModMutationAction.UPDATE_PROPERTIES),
        )

        def save() -> None:
            if entry.source is ModSourceKind.LOCAL:
                manager = app.has_mod_manager
                mod = reviewed_mod(manager, entry)
                manager.shared_metadata.save_description(mod.metadata_identities(scope=manager.scope), description)
                mod.cfg.metadata_overrides = mod.cfg.metadata_overrides.model_copy(update={"description": description or None})
            else:
                _description_store(app).save_description((_remote_identity(entry.reference),), description)

        try:
            await run_blocking_owned(save)
        except OSError as error:
            log.exception("Failed to save mod description for %s/%s", app.name, entry.id)
            raise _http_exception(500, "Could not write the shared mod description.") from error
        except (ValueError, RuntimeError) as error:
            raise _http_exception(409, "Could not save the description. Refresh the catalogue and retry.") from error
        finally:
            self._invalidate_mod_inventory(app.name)
        traffic_log.info(
            "Node API mod description updated: node=%s app=%s mod=%s actor=%s",
            self._node_name(), app.name, entry.name, actor_user_id,
        )

    async def update_mod_properties(
        self,
        *,
        app: App,
        mod_name: str,
        update: mod_contracts.NodeModPropertiesUpdateRequest,
        actor_user_id: int,
        reviewed: mod_contracts.NodeModEntry | None = None,
    ) -> mod_contracts.NodeModMutationResult:
        manager: Mod_Manager = app.has_mod_manager
        mod = await _edit_target(manager, mod_name, reviewed)
        await mod_contracts.require_mod_permission(
            self._require_acl(), actor_user_id,
            mod_contracts.required_mod_mutation_level(mod_contracts.NodeModMutationAction.UPDATE_PROPERTIES),
        )
        if mod.is_builtin:
            raise _http_exception(409, "Built-in mod properties cannot be changed.")
        if update.mod_type is ModType.CLIENT and not app.mod_capabilities.supports_client_only:
            raise _http_exception(409, f"{app.friendly} does not support client-only mods.")
        try:
            platforms = None
            if "launcher_urls" in update.model_fields_set:
                platforms = await resolve_launcher_metadata(
                    scope=app.scope,
                    urls=update.launcher_urls,
                    local_filename=mod.name,
                    local_path=mod.storage_path,
                )
                mod = (
                    _get_mod_or_404(manager, mod_name) if reviewed is None
                    else await run_blocking(reviewed_mod, manager, reviewed)
                )
            updated_mod = await manager.update_properties(
                mod,
                mod_type=update.mod_type,
                download_block_reason=update.download_block_reason,
                metadata_overrides=update.metadata_overrides,
                mod_pages=update.mod_pages,
                client_pack=update.client_pack or mod.cfg.client_pack,
                platforms=platforms,
            )
        except ValueError as xcp:
            raise _http_exception(409, str(xcp)) from xcp

        traffic_log.info(
            "Node API mod properties updated: node=%s app=%s mod=%s actor=%s",
            self._node_name(),
            app.name,
            mod.name,
            actor_user_id,
        )
        self.invalidate_mod_content(app)
        return mod_contracts.NodeModMutationResult(
            app_name=app.name,
            app_friendly=app.friendly,
            node=self._node_name(),
            mod_name=mod.name,
            action=mod_contracts.NodeModMutationAction.UPDATE_PROPERTIES,
            message=f"Updated properties for {updated_mod.friendly}.",
            mod=await run_blocking(self._mod_entry, updated_mod),
        )

    async def update_mod_notes(
        self,
        *,
        app: App,
        mod_name: str,
        notes: str | None,
        actor_user_id: int,
        reviewed: mod_contracts.NodeModEntry | None = None,
    ) -> mod_contracts.NodeModMutationResult:
        manager: Mod_Manager = app.has_mod_manager
        mod = await _edit_target(manager, mod_name, reviewed)
        await mod_contracts.require_mod_permission(self._require_acl(), actor_user_id, Power_Level.admin)
        try:
            updated_mod = await manager.update_notes(mod, notes=notes)
        except ValueError as xcp:
            raise _http_exception(409, str(xcp)) from xcp
        self._invalidate_mod_inventory(app.name)
        return mod_contracts.NodeModMutationResult(
            app_name=app.name,
            app_friendly=app.friendly,
            node=self._node_name(),
            mod_name=mod.name,
            action=mod_contracts.NodeModMutationAction.UPDATE_NOTES,
            message=f"Updated notes for {updated_mod.friendly}.",
            mod=await run_blocking(self._mod_entry, updated_mod),
        )

    def _resolve_mod_upload_requests(
        self,
        *,
        uploads: Sequence[UploadFile],
        upload_names: Sequence[str] | None,
    ) -> tuple[mod_contracts.ResolvedModUploadFile, ...]:
        if not uploads:
            raise _http_exception(400, "At least one mod upload is required.")
        if upload_names is not None and len(upload_names) != len(uploads):
            raise _http_exception(400, "Mod upload filenames must match the number of uploads.")
        resolved_uploads: list[mod_contracts.ResolvedModUploadFile] = []
        for index, upload in enumerate(uploads):
            resolved_upload_name = self._validated_upload_filename(
                (upload.filename or "") if upload_names is None else upload_names[index],
                kind="Mod",
            )
            resolved_uploads.append(
                mod_contracts.ResolvedModUploadFile(
                    upload=upload,
                    upload_name=resolved_upload_name,
                )
            )
        return tuple(resolved_uploads)

    @staticmethod
    def _validated_upload_filename(filename: str, *, kind: str) -> str:
        try:
            return validated_upload_filename(filename, kind=kind)
        except ValueError as xcp:
            raise _http_exception(400, str(xcp)) from xcp

    def _validated_mod_upload_sources(
        self,
        upload_sources: Sequence[app_node_api.NodeModUploadSource],
    ) -> tuple[app_node_api.NodeModUploadSource, ...]:
        if not upload_sources:
            raise _http_exception(400, "At least one mod upload is required.")
        resolved_sources: list[app_node_api.NodeModUploadSource] = []
        for upload_source in upload_sources:
            resolved_sources.append(
                app_node_api.NodeModUploadSource(
                    source_path=upload_source.source_path,
                    upload_name=self._validated_upload_filename(upload_source.upload_name, kind="Mod"),
                )
            )
        return tuple(resolved_sources)

    @staticmethod
    def _mod_upload_message(*, app: App, mods: Sequence[mod_contracts.NodeModEntry]) -> str:
        if len(mods) == 1:
            return f"Uploaded mod `{mods[0].friendly}` for {app.friendly}."
        return f"Uploaded {len(mods)} mods for {app.friendly}."

    @staticmethod
    def _single_mod_upload_result(
        result: mod_contracts.NodeModUploadBatchResult,
    ) -> mod_contracts.NodeModUploadResult:
        if len(result.mods) != 1:
            raise ValueError("Exactly one uploaded mod is required.")
        return mod_contracts.NodeModUploadResult(
            app_name=result.app_name,
            app_friendly=result.app_friendly,
            node=result.node,
            message=result.message,
            mod=result.mods[0],
        )

    @classmethod
    def _mod_entries(cls, mods: Iterable[Mod]) -> tuple[mod_contracts.NodeModEntry, ...]:
        return tuple(cls._mod_entry(mod) for mod in mods)

    @staticmethod
    def _mod_entry(mod: Mod) -> mod_contracts.NodeModEntry:
        return NodeModService._inventory_entry_to_node_entry(ModInventoryEntry.from_local_mod(mod))

    @staticmethod
    def _inventory_entry_to_node_entry(entry: ModInventoryEntry) -> mod_contracts.NodeModEntry:
        artifact = entry.artifact
        if artifact is None:
            size_bytes = 0
            artifact_revision = ""
            size_text = "Remote"
            archive_name = entry.name
            source_path = f"{entry.reference.source.value}:{entry.reference.source_key}"
        else:
            size_bytes, artifact_revision = artifact_state(artifact.path)
            size_text = Utilities.humanise_bytes(size_bytes)
            archive_name = artifact.archive_name
            source_path = str(artifact.path)
        return mod_contracts.NodeModEntry(
            name=entry.name,
            friendly=entry.friendly,
            client_path=None if entry.client_path is None else str(entry.client_path),
            enabled=entry.enabled,
            placement=entry.placement,
            server_loadable=entry.server_loadable,
            client_pack_eligible=entry.client_pack_eligible,
            archive_name=archive_name,
            source_path=source_path,
            description=entry.description,
            notes=entry.notes,
            mod_type=entry.mod_type,
            coremod=entry.coremod,
            downloadable=entry.downloadable,
            download_block_reason=(
                None if entry.download_block_reason is None else entry.download_block_reason.value
            ),
            download_block_label=entry.download_block_label,
            origin=entry.origin,
            version=entry.version,
            added=entry.added.isoformat(sep=" ", timespec="seconds"),
            size_bytes=size_bytes,
            size_text=size_text,
            mod_pages=entry.mod_pages,
            metadata_overrides=entry.metadata_overrides,
            client_pack=entry.client_pack,
            platforms=entry.platforms,
            source=entry.reference.source,
            source_key=entry.reference.source_key,
            available_actions=tuple(
                action for action in ModAction if action in entry.available_actions
            ),
            artifact_available=entry.artifact_available,
            artifact_revision=artifact_revision,
            client_required=entry.client_required,
            title_truncated=entry.title_truncated,
        )
