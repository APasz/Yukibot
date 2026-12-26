"""Revisioned, actor-specific Mods workspace backed by the node catalogue."""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import AsyncGenerator, Callable, Coroutine, Generator
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from weakref import ref

from fastapi import HTTPException
from fastapi.responses import FileResponse

from _async_utils import run_blocking, run_blocking_owned, wait_with_deferred_cancellation
from _audit import audit_log
from _file import InsufficientDiskSpaceError
from _security import Power_Level
from apps._app import App
from apps._mod_models import (
    ModAction,
    ModDownloadBlockReason,
    ModPlacement,
    ModSourceKind,
    ModType,
    mod_pages_in_display_order,
)
from apps._mod_workspace import (
    CatalogueSource,
    FactorioModAction,
    FactorioModApply,
    FactorioModLink,
    FactorioModLookup,
    FactorioModPreview,
    FactorioModSelection,
    FactorioModVersions,
    ModBatch,
    ModCatalogue,
    ModClientRequirement,
    ModDescriptionEdit,
    ModEdit,
    ModFeed,
    ModNotesEdit,
    ModOutcome,
    ModPackEdit,
    ModPackSaved,
    ModPackSettings,
    ModProgress,
    ModPublished,
    ModPublishRequest,
    ModResults,
    ModRow,
    ModSelection,
    ModUploadResult,
    factorio_link_id,
)
from apps.factorio import Mod_Factorio, factorio_mod_page, mod_portal
from apps.factorio.mod_portal import ModPortal, ModState, PortalError, Resolution
from apps.minecraft.pack_export import PackPurpose

from .client_pack import NodeClientPackService
from .mod import (
    NodeClientPackConfigUpdateRequest,
    NodeClientPackModConfigUpdate,
    NodeDownloadRequest,
    NodeGmodWorkshopClientRequirementUpdateRequest,
    NodeModEntry,
    NodeModMutationAction,
    TimedModInventory,
    required_mod_download_level,
    required_mod_mutation_level,
)
from .mod_files import reviewed_mod
from .mod_service import NodeModService, supports_bundle_inspection

log = logging.getLogger(__name__)
_STALE = "The mod catalogue changed. Review the latest inventory before retrying."
_FILE_ACTIONS = frozenset({ModAction.ENABLE, ModAction.DISABLE, ModAction.DELETE})
_WORKSPACE_ACTIONS = _FILE_ACTIONS | {
    ModAction.DOWNLOAD,
    ModAction.UPDATE_PROPERTIES,
    ModAction.UPDATE_NOTES,
    ModAction.UPDATE_CLIENT_REQUIRED,
}
_PREVIEW_LIFETIME = timedelta(minutes=15)
_MAX_PREVIEWS = 32
_MAX_UPDATE_CHECKS = 4


@dataclass(frozen=True, slots=True)
class _PortalPreview:
    app: ref[App]
    actor: int
    revision: str
    expires: datetime
    state: ModState
    resolution: Resolution


@contextmanager
def _portal_errors() -> Generator[None]:
    try:
        yield
    except PortalError as error:
        raise HTTPException(502, str(error)) from None
    except InsufficientDiskSpaceError as error:
        raise HTTPException(507, "Insufficient disk space for the selected mods.") from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    except OSError as error:
        log.exception("Factorio mod file operation failed")
        raise HTTPException(500, "Cannot read or write the Factorio mod files.") from error


def _actions(app: App, entry: NodeModEntry, level: Power_Level, running: bool) -> dict[ModAction, str | None]:
    """Use the same policy for rendering and preflight. Missing actions are forbidden."""
    actions: dict[ModAction, str | None] = {}
    local = entry.source is ModSourceKind.LOCAL
    if (not local or entry.mod_type is ModType.BUILTIN) and level >= required_mod_mutation_level(
        NodeModMutationAction.UPDATE_PROPERTIES
    ):
        actions[ModAction.UPDATE_DESCRIPTION] = None
    capabilities = app.mod_capabilities
    if (
        local
        and capabilities.supports_mod_updates
        and level >= Power_Level.user
        and entry.placement is ModPlacement.SERVER_ENABLED
    ):
        actions[ModAction.CHECK_UPDATE] = None
    for action in entry.available_actions:
        if action not in _WORKSPACE_ACTIONS:
            continue
        if action is ModAction.DOWNLOAD:
            if local and capabilities.supports_raw_download and entry.downloadable:
                actions[action] = None if entry.artifact_available else "File unavailable."
            continue
        if not local and entry.source is not ModSourceKind.STEAM_WORKSHOP:
            continue
        if entry.mod_type is ModType.BUILTIN and action is not ModAction.UPDATE_NOTES:
            continue
        required = required_mod_mutation_level(NodeModMutationAction(action), is_protected=entry.mod_type.is_protected)
        if level < required:
            continue
        reason = None
        if local and action in _FILE_ACTIONS:
            if running:
                reason = "Stop the server before changing mod files."
            elif not entry.artifact_available:
                reason = "File unavailable."
        actions[action] = reason
    return actions


def _row(app: App, entry: NodeModEntry, level: Power_Level, running: bool) -> ModRow:
    actions = _actions(app, entry, level, running)
    return ModRow(
        id=entry.id,
        source=entry.source,
        name=entry.name,
        friendly=entry.friendly,
        version=entry.version,
        title_truncated=entry.title_truncated,
        # The legacy export summary duplicates the structured order and player requirement.
        description=entry.metadata_overrides.description
        if entry.source is ModSourceKind.SCS_SERVER_PACKAGES else entry.description,
        origin=entry.origin,
        added=entry.added_at,
        size_bytes=entry.size_bytes if entry.artifact_available else None,
        mod_type=entry.mod_type,
        placement=entry.placement,
        client_required=entry.client_required,
        client_pack_eligible=entry.client_pack_eligible,
        can_change_pack_inclusion=(
            app.mod_capabilities.supports_client_pack
            and entry.source is ModSourceKind.LOCAL
            and entry.mod_type is not ModType.BUILTIN
            and level >= NodeClientPackService.inclusion_level(entry.mod_type)
        ),
        client_pack=entry.client_pack,
        download_block_reason=ModDownloadBlockReason(entry.download_block_reason)
        if entry.download_block_reason and not entry.downloadable
        else None,
        download_block_label=entry.download_block_label,
        notes=entry.notes,
        mod_pages=mod_pages_in_display_order(entry.mod_pages),
        metadata_overrides=entry.metadata_overrides,
        actions=tuple(action for action, reason in actions.items() if reason is None),
        disabled={action: reason for action, reason in actions.items() if reason is not None},
    )


def _revision(app: App, inventory: TimedModInventory, level: Power_Level, running: bool) -> str:
    cfg = app.cfg
    state = (
        inventory.revision,
        level.value,
        running,
        cfg.client_pack_content_dirty,
        cfg.client_pack_current_hash,
        cfg.client_pack_published_hash,
        cfg.client_pack_published_version,
        cfg.client_pack_published_changelog,
        cfg.client_pack_name_changes,
        NodeClientPackService.publication_context(app),
        cfg.join_direct_ip_address or cfg.join_address,
        app.friendly,
        cfg.client_pack_excluded_kubejs_scripts,
    )
    return sha256(repr(state).encode()).hexdigest()


class NodeModWorkspace:
    """Review catalogue changes and hold short-lived, node-owned download plans."""

    def __init__(self, service: NodeModService, packs: NodeClientPackService) -> None:
        self.service = service
        self.packs = packs
        self._progress: dict[str, ModProgress] = {}
        self._previews: dict[str, _PortalPreview] = {}

    def _level(self, actor: int) -> Power_Level:
        level = self.service.actor_level(actor)
        if level < Power_Level.visitor:
            raise HTTPException(403, "Mod access denied.")
        return level

    async def feed(self, app: App, actor: int, known: str | None = None) -> ModFeed:
        self._level(actor)
        progress = self._progress.get(app.name)
        if progress is not None:
            return ModFeed(catalogue=None, progress=progress)
        async with self.service.scope_lock(app):
            inventory = await self.service.inventory(app)
            level = self._level(actor)
            running = app.check_running()
            revision = _revision(app, inventory, level, running)
            if known == revision:
                return ModFeed(catalogue=None, progress=None)
            can_upload = app.mods is not None and not running and level >= Power_Level.user
            can_publish = app.mod_capabilities.supports_client_pack and level >= Power_Level.admin
            catalogue = ModCatalogue(
                revision=revision,
                sources=tuple(
                    CatalogueSource.model_validate(status, from_attributes=True) for status in inventory.source_statuses
                ),
                mods=tuple(_row(app, entry, level, running) for entry in inventory.mods),
                capabilities=app.mod_capabilities,
                upload_limits=self.service.upload_limits() if can_upload else None,
                inspect_uploads=can_upload and supports_bundle_inspection(app.has_mod_manager),
                can_refresh=level >= Power_Level.sudo,
                pack_settings=ModPackSettings(
                    metadata=NodeClientPackService.metadata(app),
                    kubejs_scripts=await run_blocking(NodeClientPackService.kubejs_scripts, app)
                    if app.mod_capabilities.supports_launcher_formats
                    else None,
                )
                if can_publish
                else None,
                can_publish_pack=can_publish,
                can_download_private_packs=app.mods is not None and level >= required_mod_download_level(PackPurpose.SERVER),
                published_version=app.cfg.client_pack_published_version,
                pack_dirty=app.cfg.client_pack_content_dirty,
            )
            return ModFeed(catalogue=catalogue, progress=None)

    async def _review(
        self,
        app: App,
        actor: int,
        revision: str,
        *,
        previous: TimedModInventory | None = None,
    ) -> tuple[TimedModInventory, Power_Level, bool]:
        self._level(actor)
        if previous is not None and await self.service.local_inventory_unchanged(app, previous):
            inventory = previous
        else:
            inventory = await self.service.inventory(app, fresh=True)
        level = self._level(actor)
        running = app.check_running()
        if revision != _revision(app, inventory, level, running):
            raise HTTPException(412, _STALE)
        return inventory, level, running

    async def _pack_inventory(self, app: App, actor: int, revision: str) -> TimedModInventory:
        if self._level(actor) < Power_Level.admin or not app.mod_capabilities.supports_client_pack:
            raise HTTPException(403, "Client-pack management is unavailable.")
        inventory, _, _ = await self._review(app, actor, revision)
        return inventory

    async def configure_pack(self, app: App, actor: int, payload: ModPackEdit) -> ModPackSaved:
        async with self.service.scope_lock(app):
            inventory = await self._pack_inventory(app, actor, payload.revision)
            entries = tuple(entry for entry in inventory.mods if entry.source is ModSourceKind.LOCAL)
            by_id = {entry.id: entry for entry in entries}
            if not payload.mods.keys() <= by_id.keys():
                raise HTTPException(412, _STALE)
            try:
                update = NodeClientPackConfigUpdateRequest(
                    mods=tuple(
                        NodeClientPackModConfigUpdate(mod_name=by_id[key].name, client_pack=config)
                        for key, config in payload.mods.items()
                    ),
                    metadata=payload.metadata,
                    kubejs_scripts=payload.kubejs_scripts,
                )
            except ValueError as error:
                raise HTTPException(422, "Invalid client-pack settings.") from error
            result = await self.packs.update_config(app=app, update=update, actor_user_id=actor, reviewed=entries)
            return ModPackSaved.model_validate(result)

    async def publish(self, app: App, actor: int, payload: ModPublishRequest) -> ModPublished:
        async with self.service.scope_lock(app):
            inventory = await self._pack_inventory(app, actor, payload.revision)

            async def confirm_review() -> None:
                await self._review(app, actor, payload.revision, previous=inventory)

            result = await self.packs.publish_config(
                app=app, update=payload, actor_user_id=actor, confirm_review=confirm_review,
            )
            return ModPublished.model_validate(result)

    async def _select(
        self,
        app: App,
        actor: int,
        revision: str,
        ids: tuple[str, ...],
        action: ModAction,
    ) -> tuple[NodeModEntry, ...]:
        inventory, level, running = await self._review(app, actor, revision)
        by_id = {entry.id: entry for entry in inventory.mods}
        selected: list[NodeModEntry] = []
        for mod_id in ids:
            entry = by_id.get(mod_id)
            if entry is None:
                raise HTTPException(412, _STALE)
            actions = _actions(app, entry, level, running)
            if action not in actions:
                raise HTTPException(403, "Action unavailable for the selected mods.")
            if reason := actions[action]:
                raise HTTPException(409, reason)
            selected.append(entry)
        return tuple(selected)

    async def archive(self, app: App, actor: int, selection: ModSelection) -> FileResponse:
        async with self.service.scope_lock(app):
            entries = await self._select(app, actor, selection.revision, selection.ids, ModAction.DOWNLOAD)
            return await self.packs.build_mod_download_response(
                app=app,
                reviewed=entries,
                request=NodeDownloadRequest(selected_only=True, mod_names=tuple(e.name for e in entries)),
            )

    async def edit(self, app: App, actor: int, edit: ModEdit) -> ModOutcome:
        async with self.service.scope_lock(app):
            change = edit.change
            (entry,) = await self._select(app, actor, edit.revision, (edit.id,), change.action)
            if isinstance(change, ModDescriptionEdit):
                await self.service.update_description(
                    app=app, entry=entry, actor_user_id=actor, description=change.description
                )
                return ModOutcome(id=edit.id, success=True, message=f"Updated description for {entry.friendly}.")
            if isinstance(change, ModClientRequirement):
                result = await self.service.update_gmod_workshop_item_client_required(
                    app=app,
                    actor_user_id=actor,
                    item_id=entry.reference.source_key,
                    update=NodeGmodWorkshopClientRequirementUpdateRequest(client_required=change.client_required),
                )
            elif isinstance(change, ModNotesEdit):
                result = await self.service.update_mod_notes(
                    app=app,
                    actor_user_id=actor,
                    mod_name=entry.name,
                    notes=change.notes,
                    reviewed=entry,
                )
            else:
                result = await self.service.update_mod_properties(
                    app=app,
                    actor_user_id=actor,
                    mod_name=entry.name,
                    update=change,
                    reviewed=entry,
                )
            return ModOutcome(id=edit.id, success=True, message=result.message)

    def _portal_access(self, app: App, actor: int) -> Power_Level:
        if not app.mod_capabilities.supports_mod_updates or app.mods is None:
            raise HTTPException(404, "This instance does not support the Factorio Mod Portal.")
        level = self._level(actor)
        if level < Power_Level.user:
            raise HTTPException(403, "User access is required for the Factorio Mod Portal.")
        return level

    async def _portal_state(self, app: App, actor: int) -> ModState:
        can_replace_coremods = self._portal_access(app, actor) >= Power_Level.sudo
        return await run_blocking_owned(ModState.read, app, can_replace_coremods=can_replace_coremods)

    @staticmethod
    def _installed_id(app: App, entry: NodeModEntry) -> str:
        mod = reviewed_mod(app.has_mod_manager, entry)
        if not isinstance(mod, Mod_Factorio):
            raise HTTPException(409, "The selected mod is not a Factorio mod.")
        return ModState.portal_id(mod)

    async def _portal_target(self, app: App, actor: int, lookup: FactorioModLookup) -> tuple[ModState, str]:
        async with self.service.scope_lock(app):
            self._portal_access(app, actor)
            if isinstance(lookup.target, FactorioModLink):
                await self._review(app, actor, lookup.revision)
                name = factorio_link_id(lookup.target.url)
            else:
                (entry,) = await self._select(app, actor, lookup.revision, (lookup.target.id,), ModAction.CHECK_UPDATE)
                name = await run_blocking_owned(self._installed_id, app, entry)
            return await self._portal_state(app, actor), name

    async def factorio_versions(self, app: App, actor: int, lookup: FactorioModLookup) -> FactorioModVersions:
        with _portal_errors():
            state, name = await self._portal_target(app, actor, lookup)
            async with ModPortal.open(state) as portal:
                return await portal.versions(name)

    async def factorio_preview(self, app: App, actor: int, selection: FactorioModSelection) -> FactorioModPreview:
        with _portal_errors():
            state, name = await self._portal_target(app, actor, selection)
            async with ModPortal.open(state) as portal:
                resolution = await portal.resolve(name, selection.version, selection.skip)
        plan = resolution.plan
        if app.check_running() and not plan.blocked:
            plan = plan.model_copy(update={"blocked": "Stop the server before changing mod files."})
        if plan.blocked or not resolution.downloads:
            return FactorioModPreview(plan=plan, preview_id=None, expires_at=None)
        now = datetime.now(UTC)
        self._previews = {
            key: item for key, item in self._previews.items() if item.expires > now and item.app() is not None
        }
        if len(self._previews) >= _MAX_PREVIEWS:
            del self._previews[next(iter(self._previews))]
        key = secrets.token_hex(16)
        expires = now + _PREVIEW_LIFETIME
        self._previews[key] = _PortalPreview(ref(app), actor, selection.revision, expires, state, resolution)
        return FactorioModPreview(plan=plan, preview_id=key, expires_at=expires)

    @asynccontextmanager
    async def _reviewed_install(self, app: App, item: _PortalPreview) -> AsyncGenerator[None]:
        """Exclude storage maintenance and other mod edits while checking or committing a plan."""
        async with self.service.scope_lock(app), AsyncExitStack() as stack:
            self._portal_access(app, item.actor)
            await self._review(app, item.actor, item.revision)
            try:
                await stack.enter_async_context(app.save_mutation_guard())
            except RuntimeError as error:
                raise HTTPException(409, "Stop the server and wait for maintenance to finish.") from error
            if await self._portal_state(app, item.actor) != item.state:
                raise HTTPException(412, _STALE)
            if app.check_running():
                raise HTTPException(409, "Stop the server before changing mod files.")
            yield

    async def factorio_apply(
        self, app: App, actor: int, request: FactorioModApply, node_name: str,
    ) -> ModUploadResult:
        self._portal_access(app, actor)
        item = self._previews.get(request.preview_id)
        if not item or item.app() is not app or item.actor != actor or item.expires <= datetime.now(UTC):
            raise HTTPException(412, "Preview unavailable. Review the mod selection again.")
        if item.revision != request.revision:
            raise HTTPException(412, _STALE)
        plan = item.resolution.plan
        if (plan.skipped and not request.acknowledge_skipped) or (plan.conflicts and not request.acknowledge_conflicts):
            raise HTTPException(409, plan.warning)
        del self._previews[request.preview_id]
        with _portal_errors():
            async with self._reviewed_install(app, item):
                manager = app.has_mod_manager
                settings_dir = app.directory
            # Stage on the mods filesystem without holding the game lock during network I/O.
            async with self.service.stage_downloads(manager) as directory:
                await mod_portal.download(directory, settings_dir, item.resolution.downloads)
                async with self._reviewed_install(app, item):
                    return await self._install_reviewed(app, item, directory, node_name)

    async def _install_reviewed(
        self, app: App, item: _PortalPreview, directory: Path, node_name: str,
    ) -> ModUploadResult:
        manager = app.has_mod_manager
        plan = item.resolution.plan
        sources = {name: directory / release.file_name for name, release in item.resolution.downloads.items()}
        replacements = {
            source: manager.index[local.file_name]
            for name, source in sources.items()
            if (local := item.state.mods.get(name)) and local.file_name
        }
        required = Power_Level.sudo if any(mod.is_coremod_type for mod in replacements.values()) else Power_Level.user
        if self._portal_access(app, item.actor) < required:
            raise HTTPException(403, "Sudo access is required to replace a coremod.")
        try:
            await manager.add_batch(
                tuple(sources.values()), placement=ModPlacement.SERVER_ENABLED, replacing=replacements,
                source_pages={source: factorio_mod_page(name) for name, source in sources.items()},
            )
        except FileExistsError:
            raise HTTPException(409, "A mod file already exists. Review the catalogue.") from None
        finally:
            self.service.invalidate_mod_content(app)
        filenames = [source.name for source in sources.values()]
        audit_log(
            "mod.updated" if plan.root.installed_version else "mod.link_installed",
            actor_user_id=item.actor, node_name=node_name, app_name=app.name, required_level=required.name,
            mod_name=",".join(filenames), skipped=plan.skipped,
            conflicts=[item.model_dump(mode="json") for item in plan.conflicts],
        )
        return ModUploadResult(message=f"Installed {', '.join(filenames)}.")

    async def batch(self, app: App, actor: int, batch: ModBatch) -> ModResults:
        async with self.service.scope_lock(app):
            entries = await self._select(app, actor, batch.revision, batch.ids, batch.action)
            if batch.action is not ModAction.CHECK_UPDATE:
                if batch.action in _FILE_ACTIONS:
                    self._validate_file_changes(app, entries, batch.action)
                return await self._run_batch(
                    app, entries, batch.action, lambda entry: self._apply(app, actor, entry, batch.action),
                )
            with _portal_errors():
                state = await self._portal_state(app, actor)

        # Keep one snapshot for the whole check. Other instances can change files during portal requests.
        async with ModPortal.open(state) as portal:
            by_file = {mod.file_name: name for name, mod in state.mods.items() if mod.file_name}

            async def check(entry: NodeModEntry) -> ModOutcome:
                self._portal_access(app, actor)
                if entry.name not in by_file:
                    raise HTTPException(412, _STALE)
                with _portal_errors():
                    resolution = await portal.resolve(by_file[entry.name])
                plan = resolution.plan
                target = plan.root.target_version
                available = target if plan.root.action is FactorioModAction.UPDATE and not plan.blocked else None
                if plan.blocked:
                    message = plan.blocked
                elif available:
                    message = f"Update {entry.friendly} from {plan.root.installed_version} to {available}."
                elif resolution.downloads:
                    message = f"Install or update dependencies for {entry.friendly}."
                else:
                    message = plan.root.reason or f"{entry.friendly} is current at {target}."
                if plan.warning:
                    message = f"{message} {plan.warning}"
                return ModOutcome(id=entry.id, success=True, message=message, available_version=available, update=plan)

            return await self._run_batch(app, entries, batch.action, check)

    async def _run_batch(
        self, app: App, entries: tuple[NodeModEntry, ...], action: ModAction,
        execute: Callable[[NodeModEntry], Coroutine[object, object, ModOutcome]],
    ) -> ModResults:
        if app.name in self._progress:
            raise HTTPException(409, "A mod batch is already active for this instance.")
        results: dict[str, ModOutcome] = {}
        pending = iter(entries)
        dirty = False

        async def worker() -> None:
            nonlocal dirty
            for entry in pending:
                try:
                    if action in _FILE_ACTIONS and entry.source is ModSourceKind.LOCAL:
                        # Keep the lock through the current mutation and persist it before cancellation.
                        mutation = asyncio.create_task(execute(entry))
                        try:
                            result = await asyncio.shield(mutation)
                        except asyncio.CancelledError:
                            with suppress(Exception):
                                await wait_with_deferred_cancellation(mutation)
                            dirty = True
                            raise
                        dirty = True
                    else:
                        result = await execute(entry)
                except (HTTPException, OSError, ValueError, RuntimeError, ModuleNotFoundError) as error:
                    log.warning("Mod operation failed for %s/%s", app.name, entry.id, exc_info=True)
                    detail = error.detail if isinstance(error, HTTPException) else "Could not complete this action."
                    result = ModOutcome(id=entry.id, success=False, message=str(detail))
                results[entry.id] = result
                self._progress[app.name] = ModProgress(action=action, completed=len(results), total=len(entries))

        self._progress[app.name] = ModProgress(action=action, completed=0, total=len(entries))
        try:
            if action is ModAction.CHECK_UPDATE and len(entries) > 1:
                async with asyncio.TaskGroup() as group:
                    for _ in range(min(_MAX_UPDATE_CHECKS, len(entries))):
                        group.create_task(worker())
            else:
                await worker()
        finally:
            self._progress.pop(app.name, None)
            if dirty:
                try:
                    await app.has_mod_manager.save_mods()
                finally:
                    self.service.invalidate_mod_content(app)
        return ModResults(results=tuple(results[entry.id] for entry in entries))

    @staticmethod
    def _validate_file_changes(app: App, entries: tuple[NodeModEntry, ...], action: ModAction) -> None:
        # Any prefix may be the last successful state after a failure or cancellation.
        projected: dict[str, bool] = {}
        for entry in entries:
            if entry.source is not ModSourceKind.LOCAL or not entry.client_pack.choice_group:
                continue
            projected[entry.name] = action is ModAction.ENABLE
            try:
                app.has_mod_manager.validate_client_pack_configuration(projected=projected)
            except ValueError as error:
                raise HTTPException(409, str(error)) from error

    async def _apply(self, app: App, actor: int, entry: NodeModEntry, action: ModAction) -> ModOutcome:
        actions = _actions(app, entry, self._level(actor), app.check_running())
        if action not in actions:
            raise HTTPException(403, "Permission changed.")
        if reason := actions[action]:
            raise HTTPException(409, reason)
        if entry.source is ModSourceKind.STEAM_WORKSHOP:
            result = await self.service.remove_gmod_workshop_client_content(
                app=app,
                actor_user_id=actor,
                item_id=entry.reference.source_key,
            )
        else:
            mod = await run_blocking(reviewed_mod, app.has_mod_manager, entry)
            result = await self.service.mutate_local(
                app=app,
                mod=mod,
                actor_user_id=actor,
                action=NodeModMutationAction(action),
                persist=False,
            )
        return ModOutcome(id=entry.id, success=True, message=result.message)
