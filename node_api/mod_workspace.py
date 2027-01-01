"""Revisioned, actor-specific Mods workspace backed by the node catalogue."""

from __future__ import annotations

import asyncio
import errno
import logging
from collections import OrderedDict
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine, Generator
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from weakref import ref

from fastapi import HTTPException
from fastapi.responses import FileResponse

from _async_utils import run_blocking, run_blocking_owned, wait_with_deferred_cancellation
from _audit import audit_log
from _file import InsufficientDiskSpaceError
from _mod_ops import ClientPackSelection, ClientPackValidationError, NonDownloadableModError
from _security import Power_Level, WORKSHOP_WRITE_ACCESS
from apps._app import App
from apps._launcher_models import LauncherLookup, LauncherLookupMode
from apps._mod_models import (
    CompatibilityTarget,
    ModAction,
    ModCompatibilityIssue,
    ModDownloadBlockReason,
    ModPlacement,
    ModSourceKind,
    ModSubstitute,
    ModType,
    launcher_provider_label,
    mod_pages_in_display_order,
)
from apps._mod_workspace import (
    FactorioModAction,
    FactorioModApply,
    FactorioModLink,
    FactorioModLookup,
    FactorioModPreview,
    FactorioModSelection,
    FactorioModUpload,
    FactorioModVersions,
    InstalledMod,
    ModBatch,
    ModCatalogue,
    ModClientRequirement,
    ModCompatibilityEdit,
    ModDescriptionEdit,
    ModEdit,
    ModFeed,
    ModNotesEdit,
    ModOutcome,
    ModPackChoices,
    ModPackEdit,
    ModPackPreview,
    ModPackSaved,
    ModPackSelection,
    ModPackSettings,
    ModProgress,
    ModPropertiesEdit,
    ModPublished,
    ModPublishRequest,
    ModRequest,
    ModResults,
    ModRow,
    ModSelection,
    ModSubstituteEdit,
    ModSubstituteOptions,
    ModUploadResult,
    WorkshopAdd,
    WorkshopAutoUpdate,
    WorkshopCollection,
    WorkshopEdit,
    WorkshopSaved,
    factorio_link_id,
)
from apps.factorio import Mod_Factorio, factorio_mod_page, mod_portal
from apps.factorio.mod_portal import ModPortal, ModState, PortalError, Resolution, UploadedRelease
from apps.factorio.portal_http import MAX_CONCURRENT_LOOKUPS
from apps.gmod import Gmod
from apps.minecraft import Minecraft
from apps.minecraft.compatibility import CheckMode, CompatibilityCheck
from apps.minecraft.pack_export import PackPurpose

from .client_pack import NodeClientPackService
from .mod import (
    NodeClientPackConfigUpdateRequest,
    NodeClientPackModConfigUpdate,
    NodeDownloadRequest,
    NodeModEntry,
    NodeModMutationAction,
    TimedModInventory,
    required_mod_download_level,
    required_mod_mutation_level,
)
from .launcher_metadata import MetadataJobs
from .mod_files import reviewed_mod
from .mod_previews import STALE_CATALOGUE, ModPreview, preview_expiry, require_preview, retain_preview
from .mod_service import NodeModService, upload_inspection

log = logging.getLogger(__name__)
_FILE_ACTIONS = frozenset({ModAction.ENABLE, ModAction.DISABLE, ModAction.DELETE})
_WORKSPACE_ACTIONS = _FILE_ACTIONS | {
    ModAction.DOWNLOAD,
    ModAction.UPDATE_PROPERTIES,
    ModAction.UPDATE_NOTES,
}
_MAX_PREVIEWS = 32


@dataclass(frozen=True, slots=True)
class _PortalPreview(ModPreview):
    state: ModState
    resolution: Resolution
    upload_id: str | None


@contextmanager
def _portal_errors() -> Generator[None]:
    try:
        yield
    except PortalError as error:
        raise HTTPException(502, str(error)) from None
    except (ValueError, OSError) as error:
        if isinstance(error, InsufficientDiskSpaceError) or (isinstance(error, OSError) and error.errno == errno.ENOSPC):
            raise HTTPException(507, "Insufficient disk space for the selected mods.") from error
        if isinstance(error, ValueError):
            raise HTTPException(409, str(error)) from error
        log.exception("Factorio mod file operation failed")
        raise HTTPException(500, "Cannot read or write the Factorio mod files.") from error


def _can_use_mod_portal(app: App, level: Power_Level) -> bool:
    return app.mod_capabilities.supports_mod_updates and app.mods is not None and level >= Power_Level.user


def _can_manage_workshop(app: App, level: Power_Level) -> bool:
    return isinstance(app, Gmod) and level >= WORKSHOP_WRITE_ACCESS


def _actions(app: App, entry: NodeModEntry, level: Power_Level, running: bool) -> dict[ModAction, str | None]:
    """Use the same policy for rendering and preflight. Missing actions are forbidden."""
    actions: dict[ModAction, str | None] = {}
    local = entry.source is ModSourceKind.LOCAL
    if (not local or entry.mod_type is ModType.BUILTIN) and level >= required_mod_mutation_level(
        NodeModMutationAction.UPDATE_PROPERTIES
    ):
        actions[ModAction.UPDATE_DESCRIPTION] = None
    if not local:
        if entry.source is ModSourceKind.STEAM_WORKSHOP and _can_manage_workshop(app, level):
            for action in entry.available_actions:
                if action in {ModAction.UPDATE_CLIENT_REQUIRED, ModAction.DELETE}:
                    actions[action] = None
        return actions
    if entry.placement is ModPlacement.SERVER_ENABLED and _can_use_mod_portal(app, level):
        actions[ModAction.CHECK_UPDATE] = None
    for action in entry.available_actions:
        if action not in _WORKSPACE_ACTIONS:
            continue
        if action is ModAction.DOWNLOAD:
            if app.mod_capabilities.supports_raw_download and entry.downloadable:
                actions[action] = None if entry.artifact_available else "File unavailable."
            continue
        if entry.mod_type is ModType.BUILTIN and action is not ModAction.UPDATE_NOTES:
            continue
        required = required_mod_mutation_level(NodeModMutationAction(action), is_protected=entry.mod_type.is_protected)
        if level < required:
            continue
        reason = None
        if action in _FILE_ACTIONS:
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
        tuple((mod.name, mod.friendly, mod.version) for mod in cfg.client_pack_published_mods),
        cfg.client_pack_name_changes,
        NodeClientPackService.publication_context(app),
        cfg.join_direct_ip_address or cfg.join_address,
        app.friendly,
        cfg.client_pack_excluded_kubejs_scripts,
        (app.cfg.java_major, app.cfg.java_revision, app.cfg.compatibility_overrides, app.cfg.dependency_substitutes,
         app.cfg.client_pack_published_substitutes)
        if isinstance(app, Minecraft) else (),
    )
    return sha256(repr(state).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class _PackReview:
    issues: tuple[ModCompatibilityIssue, ...]
    selection: ModPackSelection | None
    default_error: str | None
    expired: int
    substitutions_changed: bool


def _mod_revisions(inventory: TimedModInventory) -> dict[str, tuple[str, str]]:
    return {entry.name: entry.installation_state for entry in inventory.mods if entry.source is ModSourceKind.LOCAL}


def _checks(
    app: Minecraft, revisions: dict[str, tuple[str, str]], mode: CheckMode,
) -> tuple[CompatibilityCheck, CompatibilityCheck]:
    return (
        app.check_mods("server", revisions=revisions, mode=mode),
        app.check_mods("client", revisions=revisions, mode=mode),
    )


def _compatibility(app: Minecraft, inventory: TimedModInventory) -> _PackReview:
    server, client = _checks(app, _mod_revisions(inventory), "review")
    dependencies = client.dependencies
    default_error = None
    selection = None
    if dependencies.requires or dependencies.providers:
        try:
            selection = NodeClientPackService.pack_selection(
                app, ClientPackSelection(), dependencies=dependencies, preview=True,
            )
        except ClientPackValidationError as error:
            default_error = str(error)
    expired = server.substitutes.expired_count + client.substitutes.expired_count
    changed = (
        app.cfg.client_pack_published_hash is not None
        and client.substitutes.active != app.cfg.client_pack_published_substitutes
    )
    return _PackReview((*server.issues.values(), *client.issues.values()), selection, default_error, expired, changed)


def _substitute_options(app: Minecraft, inventory: TimedModInventory) -> ModSubstituteOptions:
    checks = _checks(app, _mod_revisions(inventory), "options")
    return ModSubstituteOptions(
        requirements=tuple(option for check in checks for option in check.substitutes.options()),
        providers={check.target: tuple(sorted(check.substitutes.providers)) for check in checks},
    )


@dataclass(frozen=True, slots=True)
class _CompatibilityUpdate:
    overrides: frozenset[str]
    rules: tuple[ModSubstitute, ...]
    changes: tuple[ModSubstituteEdit, ...] = ()
    client_changed: bool = False


def _prepare_compatibility(
    app: Minecraft, inventory: TimedModInventory, payload: ModCompatibilityEdit,
) -> _CompatibilityUpdate:
    """Validate against the reviewed catalogue before calculating the effect of the edits."""
    revisions = _mod_revisions(inventory)
    server, client = _checks(app, revisions, "edit" if payload.substitutes else "review")
    overrides = frozenset(payload.overrides)
    if overrides - server.confirmed_issues - client.confirmed_issues:
        raise ValueError("Only confirmed problems can be overridden. Review the current list.")
    if not payload.substitutes:
        return _CompatibilityUpdate(overrides, app.cfg.dependency_substitutes)

    checks: dict[CompatibilityTarget, CompatibilityCheck] = {"client": client, "server": server}
    active = {check: check.substitutes.active for check in checks.values()}
    changes: list[ModSubstituteEdit] = []
    for edit in payload.substitutes:
        if checks[edit.requirement.target].substitutes.apply(edit):
            changes.append(edit)
    changed = {check for check, previous in active.items() if previous != check.substitutes.active}
    rules = tuple(rule for check in checks.values() for rule in check.substitutes.saved.values())
    # Recheck only affected sides with approved problems. An obsolete bypass must not outlive its substitute.
    for check in changed:
        affected = overrides.intersection(check.confirmed_issues)
        if affected:
            proposed = app.check_mods(check.target, revisions=revisions, substitutes=rules)
            overrides -= affected - proposed.confirmed_issues
    return _CompatibilityUpdate(overrides, rules, tuple(changes), client in changed)


class NodeModWorkspace:
    """Review catalogue changes and hold short-lived, node-owned download plans."""

    def __init__(self, service: NodeModService, packs: NodeClientPackService) -> None:
        self.service = service
        self.packs = packs
        self.metadata = MetadataJobs(service, self._metadata_selection)
        self._progress: dict[str, Callable[[], ModProgress]] = {}
        self._previews: dict[str, _PortalPreview] = {}
        self._portal_projects: mod_portal.ProjectCache = OrderedDict()

    def _level(self, actor: int) -> Power_Level:
        level = self.service.actor_level(actor)
        if level < Power_Level.visitor:
            raise HTTPException(403, "Mod access denied.")
        return level

    async def feed(self, app: App, actor: int, known: str | None = None) -> ModFeed:
        self._level(actor)
        progress = self._progress.get(app.name)
        if progress is not None:
            return ModFeed(catalogue=None, progress=progress())
        async with self.service.scope_lock(app):
            inventory = await self.service.inventory(app)
            level = self._level(actor)
            running = app.check_running()
            revision = _revision(app, inventory, level, running)
            if known == revision:
                return ModFeed(catalogue=None, progress=None)
            can_upload = app.mods is not None and not running and level >= Power_Level.user
            can_publish = app.mod_capabilities.supports_client_pack and level >= Power_Level.admin
            review = await run_blocking_owned(_compatibility, app, inventory) if isinstance(app, Minecraft) else None
            catalogue = ModCatalogue(
                revision=revision,
                compatibility=review.issues if review else None,
                expired_substitutes=review.expired if review and can_publish else 0,
                client_selection=review.selection if review else None,
                client_default_error=review.default_error if review else None,
                sources=inventory.source_statuses,
                can_manage_workshop=_can_manage_workshop(app, level),
                mods=tuple(_row(app, entry, level, running) for entry in inventory.mods),
                capabilities=app.mod_capabilities,
                upload_limits=self.service.upload_limits() if can_upload else None,
                inspect_uploads=can_upload and upload_inspection(app.has_mod_manager) is not None,
                can_refresh=level >= Power_Level.sudo,
                can_use_mod_portal=_can_use_mod_portal(app, level),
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
                pack_dirty=app.cfg.client_pack_content_dirty or bool(review and review.substitutions_changed),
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
            raise HTTPException(412, STALE_CATALOGUE)
        return inventory, level, running

    async def _pack_inventory(self, app: App, actor: int, revision: str) -> TimedModInventory:
        if self._level(actor) < Power_Level.admin or not app.mod_capabilities.supports_client_pack:
            raise HTTPException(403, "Client-pack management is unavailable.")
        inventory, _, _ = await self._review(app, actor, revision)
        return inventory

    async def substitute_options(self, app: App, actor: int, payload: ModRequest) -> ModSubstituteOptions:
        if not isinstance(app, Minecraft):
            raise HTTPException(400, "Only Minecraft supports dependency substitutes.")
        async with self.service.scope_lock(app), self.packs._client_pack_lock(app.name):
            inventory = await self._pack_inventory(app, actor, payload.revision)
            return await run_blocking_owned(_substitute_options, app, inventory)

    async def configure_compatibility(self, app: App, actor: int, payload: ModCompatibilityEdit) -> ModPackSaved:
        if not isinstance(app, Minecraft):
            raise HTTPException(400, "Only Minecraft supports these compatibility checks.")
        async with self.service.scope_lock(app), self.packs._client_pack_lock(app.name):
            inventory = await self._pack_inventory(app, actor, payload.revision)
            try:
                update = await run_blocking_owned(_prepare_compatibility, app, inventory, payload)
            except ValueError as error:
                raise HTTPException(409, str(error)) from error
            await self._review(app, actor, payload.revision, previous=inventory)
            previous = frozenset(app.cfg.compatibility_overrides)
            overrides = update.overrides
            changed = len(overrides.symmetric_difference(previous)) + len(update.changes)
            if not changed:
                return ModPackSaved(updated_count=0, message="Compatibility overrides are unchanged.")
            with app.edit_instance_config() as cfg:
                if overrides != previous:
                    cfg.compatibility_overrides = tuple(sorted(overrides))
                if update.changes:
                    cfg.dependency_substitutes = update.rules
                if update.client_changed:
                    cfg.client_pack_content_dirty = True
            if update.client_changed:
                self.service.invalidate_mod_content(app)
            audit_log("mods.compatibility", app_name=app.name, actor_user_id=actor,
                      added=sorted(overrides.difference(previous)), removed=sorted(previous - overrides),
                      substitutes=[edit.model_dump(mode="json") for edit in update.changes])
            message = "Saved compatibility overrides."
            if update.client_changed:
                message += " Publish the client pack again."
            return ModPackSaved(updated_count=changed, message=message)

    async def configure_pack(self, app: App, actor: int, payload: ModPackEdit) -> ModPackSaved:
        async with self.service.scope_lock(app):
            inventory = await self._pack_inventory(app, actor, payload.revision)
            entries = tuple(entry for entry in inventory.mods if entry.source is ModSourceKind.LOCAL)
            by_id = {entry.id: entry for entry in entries}
            if not payload.mods.keys() <= by_id.keys():
                raise HTTPException(412, STALE_CATALOGUE)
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

    async def _pack_confirmation(self, app: App, actor: int, revision: str) -> Callable[[], Awaitable[None]]:
        """Recheck the reviewed files and actor after slow provider or filesystem work."""
        inventory = await self._pack_inventory(app, actor, revision)

        async def confirm() -> None:
            await self._review(app, actor, revision, previous=inventory)

        return confirm

    async def pack_selection(self, app: App, actor: int, payload: ModPackChoices) -> ModPackSelection:
        if not isinstance(app, Minecraft):
            raise HTTPException(400, "Only Minecraft supports client dependency checks.")
        async with self.service.scope_lock(app), self.packs._client_pack_lock(app.name):
            inventory, _, _ = await self._review(app, actor, payload.revision)
            by_id = {entry.id: entry.name for entry in inventory.mods if entry.client_pack_eligible}
            if any(key not in by_id for key in payload.ids):
                raise HTTPException(412, STALE_CATALOGUE)
            selection = ClientPackSelection(frozenset(by_id[key] for key in payload.ids), supplied=True)
            try:
                return await run_blocking_owned(self.packs.pack_selection, app, selection, preview=True)
            except (ClientPackValidationError, NonDownloadableModError) as error:
                raise HTTPException(409, str(error)) from error

    async def preview_pack(self, app: App, actor: int, payload: ModPublishRequest) -> ModPackPreview:
        async with self.service.scope_lock(app), self.packs._client_pack_lock(app.name):
            # Name edits also hold the pack lock and can change the reviewed notes.
            confirm = await self._pack_confirmation(app, actor, payload.revision)
            return await self.packs.preview_pack(app, payload, confirm_review=confirm)

    async def publish(self, app: App, actor: int, payload: ModPublishRequest) -> ModPublished:
        async with self.service.scope_lock(app):
            confirm = await self._pack_confirmation(app, actor, payload.revision)
            result = await self.packs.publish_config(
                app=app, update=payload, actor_user_id=actor, confirm_review=confirm,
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
        return self._selected_entries(app, inventory, level, running, ids, action)

    @staticmethod
    def _selected_entries(
        app: App, inventory: TimedModInventory, level: Power_Level, running: bool, ids: tuple[str, ...], action: ModAction,
    ) -> tuple[NodeModEntry, ...]:
        by_id = {entry.id: entry for entry in inventory.mods}
        selected: list[NodeModEntry] = []
        for mod_id in ids:
            entry = by_id.get(mod_id)
            if entry is None:
                raise HTTPException(412, STALE_CATALOGUE)
            actions = _actions(app, entry, level, running)
            if action not in actions:
                raise HTTPException(403, "Action unavailable for the selected mods.")
            if reason := actions[action]:
                raise HTTPException(409, reason)
            selected.append(entry)
        return tuple(selected)

    async def _metadata_selection(
        self, app: App, actor: int, revision: str, ids: tuple[str, ...] | None,
    ) -> tuple[str, tuple[NodeModEntry, ...]]:
        inventory, level, running = await self._review(app, actor, revision)
        if ids is None:
            ids = tuple(
                entry.id for entry in inventory.mods
                if entry.source is ModSourceKind.LOCAL and not entry.mod_type.classification_locked
            )
        entries = self._selected_entries(app, inventory, level, running, ids, ModAction.UPDATE_PROPERTIES)
        return inventory.revision, entries

    async def archive(self, app: App, actor: int, selection: ModSelection) -> FileResponse:
        async with self.service.scope_lock(app):
            entries = await self._select(app, actor, selection.revision, selection.ids, ModAction.DOWNLOAD)
            return await self.packs.build_mod_download_response(
                app=app,
                reviewed=entries,
                request=NodeDownloadRequest(selected_only=True, mod_names=tuple(e.name for e in entries)),
            )

    async def workshop(self, app: App, actor: int, edit: WorkshopEdit) -> WorkshopSaved:
        async with self.service.scope_lock(app):
            self.service.require_workshop(app, actor)
            await self._review(app, actor, edit.revision)
            if isinstance(edit, WorkshopCollection):
                await self.service.write_workshop(
                    app, actor, "gmod.workshop_collection_updated",
                    lambda game: game.update_workshop_collection(edit.collection_id),
                )
                return WorkshopSaved(message="Collection saved for the next server start.")
            if isinstance(edit, WorkshopAutoUpdate):
                await self.service.write_workshop(
                    app, actor, "gmod.workshop_auto_update_updated",
                    lambda game: game.update_workshop_auto_update(edit.auto_update),
                )
                return WorkshopSaved(message="Workshop auto-update saved for the next server start.")
            if isinstance(edit, WorkshopAdd):
                await self.service.write_workshop(
                    app, actor, "gmod.workshop_client_content_added",
                    lambda game: game.add_client_content_workshop_item(edit.item_reference), items=(edit.item_reference,),
                )
            else:
                await self.service.write_workshop(
                    app, actor, "gmod.workshop_client_content_updated",
                    lambda game: game.update_client_content_workshop_ids(edit.client_content_ids),
                )
            return WorkshopSaved(message="Workshop client content saved and download manifest updated.")

    async def edit(self, app: App, actor: int, edit: ModEdit) -> ModOutcome:
        change = edit.change
        metadata = self.metadata
        preview_id = None
        warning = ""
        if isinstance(change, ModPropertiesEdit):
            preview_id = change.launcher_preview_id
            if change.launcher_urls is not None:
                preview = await metadata.preview(app, actor, LauncherLookup(
                    id=edit.id, revision=edit.revision, mode=LauncherLookupMode.FETCH,
                    launcher_urls=change.launcher_urls, mod_pages=change.mod_pages,
                ))
                if preview.provider_errors:
                    warning = " ".join(
                        f"{launcher_provider_label(error.provider)} unchanged. {error.message}"
                        for error in preview.provider_errors
                    )
                    if len(preview.provider_errors) == len(change.launcher_urls.providers):
                        raise HTTPException(409, warning)
                preview_id = preview.preview_id
                change = change.model_copy(update={"mod_pages": preview.mod_pages})
        async with self.service.scope_lock(app):
            (entry,) = await self._select(app, actor, edit.revision, (edit.id,), change.action)
            if isinstance(change, ModDescriptionEdit):
                await self.service.update_description(
                    app=app, entry=entry, actor_user_id=actor, description=change.description
                )
                return ModOutcome(id=edit.id, success=True, message=f"Updated description for {entry.friendly}.")
            if isinstance(change, ModClientRequirement):
                item_id = entry.reference.source_key
                await self.service.write_workshop(
                    app, actor, "gmod.workshop_client_requirement_updated",
                    lambda game: game.update_workshop_item_client_required(item_id, change.client_required),
                    items=(item_id,),
                )
                requirement = "required" if change.client_required else "optional"
                return ModOutcome(id=edit.id, success=True, message=f"{entry.friendly} is now {requirement} for clients.")
            if isinstance(change, ModNotesEdit):
                result = await self.service.update_mod_notes(
                    app=app,
                    actor_user_id=actor,
                    mod_name=entry.name,
                    notes=change.notes,
                    reviewed=entry,
                )
            else:
                reviewed = metadata.review(app, actor, edit.revision, edit.id, preview_id) if preview_id else None
                if reviewed and change.mod_pages is None:
                    change = change.model_copy(update={"mod_pages": reviewed.pages})
                result = await self.service.update_mod_properties(
                    app=app,
                    platforms=reviewed.platforms if reviewed else None,
                    actor_user_id=actor,
                    mod_name=entry.name,
                    update=change,
                    reviewed=entry,
                )
                if preview_id:
                    metadata.discard(preview_id)
            message = f"{result.message} {warning}" if warning else result.message
            return ModOutcome(id=edit.id, success=True, message=message)

    def _portal_access(self, app: App, actor: int) -> Power_Level:
        level = self._level(actor)
        if not _can_use_mod_portal(app, level):
            if level < Power_Level.user:
                raise HTTPException(403, "User access is required for the Factorio Mod Portal.")
            raise HTTPException(404, "This instance does not support the Factorio Mod Portal.")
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

    async def _portal_target(
        self, app: App, actor: int, revision: str, target: FactorioModLink | InstalledMod,
    ) -> tuple[ModState, str]:
        async with self.service.scope_lock(app):
            self._portal_access(app, actor)
            if isinstance(target, FactorioModLink):
                await self._review(app, actor, revision)
                name = factorio_link_id(target.url)
            else:
                (entry,) = await self._select(app, actor, revision, (target.id,), ModAction.CHECK_UPDATE)
                name = await run_blocking_owned(self._installed_id, app, entry)
            return await self._portal_state(app, actor), name

    async def factorio_versions(self, app: App, actor: int, lookup: FactorioModLookup) -> FactorioModVersions:
        with _portal_errors():
            state, name = await self._portal_target(app, actor, lookup.revision, lookup.target)
            async with ModPortal.open(state, self._portal_projects) as portal:
                return await portal.versions(name)

    async def factorio_preview(self, app: App, actor: int, selection: FactorioModSelection) -> FactorioModPreview:
        upload_id = None
        target: str | tuple[UploadedRelease, ...]
        with _portal_errors():
            if isinstance(selection.target, FactorioModUpload):
                upload_id = selection.target.upload_id
                async with self.service.scope_lock(app):
                    self._portal_access(app, actor)
                    await self._review(app, actor, selection.revision)
                    target = self.service.factorio_upload(app, actor, upload_id).releases
                    state = await self._portal_state(app, actor)
            else:
                state, target = await self._portal_target(app, actor, selection.revision, selection.target)
            async with ModPortal.open(state, self._portal_projects) as portal:
                resolution = await portal.resolve(
                    target, selection.version, selection.skip, prune_skips=selection.prune_skips,
                )
        plan = resolution.plan
        if app.check_running() and not plan.blocked:
            plan = plan.model_copy(update={"blocked": "Stop the server before changing mod files."})
        if plan.blocked or not (upload_id or resolution.downloads):
            return FactorioModPreview(plan=plan, preview_id=None, expires_at=None)
        # The upload can expire or be discarded while the Portal resolves dependencies.
        remaining = self.service.factorio_upload(app, actor, upload_id).remaining if upload_id else None
        expires = preview_expiry(remaining)
        item = _PortalPreview(ref(app), actor, selection.revision, expires, state, resolution, upload_id)
        key = retain_preview(self._previews, item, limit=_MAX_PREVIEWS)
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
                raise HTTPException(412, STALE_CATALOGUE)
            if app.check_running():
                raise HTTPException(409, "Stop the server before changing mod files.")
            yield

    async def factorio_apply(
        self, app: App, actor: int, request: FactorioModApply, node_name: str,
    ) -> ModUploadResult:
        self._portal_access(app, actor)
        item = require_preview(self._previews, request.preview_id, app, actor, request.revision)
        plan = item.resolution.plan
        if (plan.skipped and not request.acknowledge_skipped) or (plan.conflicts and not request.acknowledge_conflicts):
            raise HTTPException(409, plan.warning)
        del self._previews[request.preview_id]
        with _portal_errors():
            async with self._reviewed_install(app, item):
                manager = app.has_mod_manager
                settings_dir = app.directory
            # Stage on the mods filesystem without holding the game lock during network I/O.
            upload = self.service.factorio_upload(app, actor, item.upload_id, consume=True) if item.upload_id else None
            async with self.service.stage_downloads(manager, upload) as directory:
                files = upload.releases if upload else ()
                if item.resolution.downloads:
                    await mod_portal.download(
                        directory, settings_dir, item.resolution.downloads, uploaded_bytes=sum(file.size_bytes for file in files),
                    )
                async with self._reviewed_install(app, item):
                    if files and not await run_blocking_owned(lambda: all(file.unchanged(directory) for file in files)):
                        raise HTTPException(412, "A staged ZIP file changed. Upload the files again.")
                    return await self._install_reviewed(app, item, directory, node_name, files)

    async def _install_reviewed(
        self, app: App, item: _PortalPreview, directory: Path, node_name: str, files: tuple[UploadedRelease, ...],
    ) -> ModUploadResult:
        manager = app.has_mod_manager
        plan = item.resolution.plan
        sources = {file.mod_id: directory / file.file_name for file in files}
        sources.update({name: directory / release.file_name for name, release in item.resolution.downloads.items()})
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
                # Leave external page discovery for local ZIPs to the normal catalogue refresh.
                resolve_pages=False,
                source_pages={sources[name]: factorio_mod_page(name) for name in item.resolution.downloads},
            )
        except FileExistsError:
            raise HTTPException(409, "A mod file already exists. Review the catalogue.") from None
        finally:
            self.service.invalidate_mod_content(app)
        filenames = [source.name for source in sources.values()]
        audit_log(
            "mod.file_uploaded" if files else "mod.updated" if plan.root.installed_version else "mod.link_installed",
            actor_user_id=item.actor, node_name=node_name, app_name=app.name, required_level=required.name,
            mod_name=",".join(filenames), skipped=plan.skipped,
            conflicts=[item.model_dump(mode="json") for item in plan.conflicts],
        )
        return ModUploadResult(message=f"Installed {', '.join(filenames)}.")

    async def batch(self, app: App, actor: int, batch: ModBatch) -> ModResults:
        async with self.service.scope_lock(app):
            entries = await self._select(app, actor, batch.revision, batch.ids, batch.action)
            if batch.action is not ModAction.CHECK_UPDATE:
                return await self._change_files(app, actor, entries, batch.action)
            with _portal_errors():
                state = await self._portal_state(app, actor)

        # Keep one snapshot for the whole check. Other instances can change files during portal requests.
        async with ModPortal.open(state, self._portal_projects) as portal:
            by_file = {mod.file_name: name for name, mod in state.mods.items() if mod.file_name}

            async def check(entry: NodeModEntry) -> ModOutcome:
                self._portal_access(app, actor)
                if entry.name not in by_file:
                    raise HTTPException(412, STALE_CATALOGUE)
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

    async def _change_files(
        self, app: App, actor: int, entries: tuple[NodeModEntry, ...], action: ModAction,
    ) -> ModResults:
        self._validate_file_changes(app, entries, action)
        local = tuple(entry for entry in entries if entry.source is ModSourceKind.LOCAL)
        results: dict[str, ModOutcome] = {}
        if len(local) != len(entries):
            workshop = tuple(entry for entry in entries if entry.source is ModSourceKind.STEAM_WORKSHOP)
            if action is not ModAction.DELETE or len(workshop) + len(local) != len(entries):
                raise HTTPException(403, "Unsupported mod source action.")
            ids = tuple(entry.reference.source_key for entry in workshop)
            await self.service.write_workshop(
                app, actor, "gmod.workshop_client_content_removed",
                lambda game: game.remove_client_content_workshop_items(ids), items=ids,
            )
            for entry in workshop:
                results[entry.id] = ModOutcome(
                    id=entry.id, success=True, message=f"Removed {entry.friendly} from client content.",
                )
        if local:
            batch = await self._run_batch(app, local, action, lambda entry: self._apply(app, actor, entry, action))
            if not results:
                return batch
            results.update((result.id, result) for result in batch.results)
        return ModResults(results=tuple(results[entry.id] for entry in entries))

    async def _run_batch(
        self, app: App, entries: tuple[NodeModEntry, ...], action: ModAction,
        execute: Callable[[NodeModEntry], Coroutine[object, object, ModOutcome]],
    ) -> ModResults:
        if app.name in self._progress:
            raise HTTPException(409, "A mod batch is already active for this instance.")
        results: dict[str, ModOutcome] = {}
        active: dict[str, str] = {}
        pending = iter(entries)
        dirty = False

        def progress() -> ModProgress:
            # Checks finish out of order. Report the newest worker still active at poll time.
            return ModProgress(
                action=action, completed=len(results), total=len(entries),
                current_name=next(reversed(active.values()), None),
            )

        async def worker() -> None:
            nonlocal dirty
            for entry in pending:
                key = entry.id
                active[key] = entry.friendly.strip() or entry.name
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
                except HTTPException as error:
                    result = ModOutcome(id=key, success=False, message=str(error.detail))
                except (OSError, ValueError, RuntimeError, ModuleNotFoundError):
                    log.warning("Mod operation failed for %s/%s", app.name, key, exc_info=True)
                    result = ModOutcome(id=key, success=False, message="Could not complete this action.")
                finally:
                    del active[key]
                results[key] = result

        self._progress[app.name] = progress
        try:
            if action is ModAction.CHECK_UPDATE and len(entries) > 1:
                async with asyncio.TaskGroup() as group:
                    for _ in range(min(MAX_CONCURRENT_LOOKUPS, len(entries))):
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
        mod = await run_blocking(reviewed_mod, app.has_mod_manager, entry)
        result = await self.service.mutate_local(
            app=app,
            mod=mod,
            actor_user_id=actor,
            action=NodeModMutationAction(action),
            persist=False,
        )
        return ModOutcome(id=entry.id, success=True, message=result.message)
