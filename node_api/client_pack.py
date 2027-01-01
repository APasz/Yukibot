"""Client-pack assembly, publication, and configuration for node API apps."""

from __future__ import annotations

import asyncio
import json
import logging
import struct
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from time import perf_counter
from threading import Event

from fastapi.responses import FileResponse
from pydantic import ValidationError

import authority_service
import config
from _async_utils import run_blocking, run_blocking_cancellable, run_blocking_owned, wait_with_deferred_cancellation
from _authority import AuthorityResource, read_json_object
from _mod_ops import (
    ArchiveDataEntry,
    ArchiveEntry,
    ClientPackSelection,
    ClientPackValidationError,
    ModArchiveEntry,
    NonDownloadableModError,
    WritableArchiveEntry,
    build_admin_pack_entries,
    build_client_pack_entries,
    build_server_pack_entries,
    client_pack_content_hash,
    client_pack_source_fingerprint,
    compress_mod_archive_entries,
    require_downloadable,
    select_client_pack_mods,
)
from _mod_ops import (
    download_entries as build_mod_download_entries,
)
from _security import Access_Control, Power_Level
from archive_safety import check_archive_cancelled
from apps._app import App, ConfigT
from apps._client_pack_changelog import client_pack_changelog
from apps._config import (
    App_Config,
    ClientPackConfig,
    ClientPackKubeJsScript,
    ClientPackMetadataConfig,
    ClientPackModSnapshot,
    ClientPackPolicy,
    ModType,
    normalise_client_pack_mod_snapshots,
)
from apps._launcher_metadata import fetch_curseforge_files
from apps._launcher_models import CurseForgeModMetadata
from apps._mod import Mod, RunningModClassificationError
from apps._mod_models import LauncherFileReview, ModPackPreview, normalise_client_pack_changelog
from apps._mod_workspace import ModPackSelection, ModPublishRequest
from apps.minecraft import Minecraft, Minecraft_Config
from apps.minecraft.client_dependencies import ClientDependencies
from apps.minecraft.pack_export import (
    MinecraftPackExportError,
    MinecraftPackSpec,
    PackFormat,
    PackPurpose,
    client_pack_kubejs_entries,
    client_pack_kubejs_roots,
    discover_client_pack_kubejs_scripts,
    export_minecraft_pack,
    preflight_minecraft_pack,
    review_launcher_file,
    updated_kubejs_exclusions,
)
from apps.sevendays import SevenDays
from apps.sevendays.client_pack import (
    build_sevendays_client_pack_entries,
    build_undead_legacy_client_pack_entries,
    undead_legacy_client_file_hashes,
)
from apps.sevendays.installation import UNDEAD_LEGACY_MANIFEST
from apps.sevendays.platform_config import PLATFORM_CONFIG_NAME
from .app_state import ClientPackFilePreview
from .mod import (
    NodeClientPackConfigUpdateRequest,
    NodeClientPackPublishRequest,
    NodeDownloadFile,
    NodeDownloadRequest,
    NodeModEntry,
    require_mod_permission,
)
from .mod_files import artifact_state, reviewed_mod
from .route_contracts import HttpExceptionFactory

type _PackEntries = tuple[WritableArchiveEntry, ...]
type _CurseForgeFiles = tuple[CurseForgeModMetadata, ...]
_LAUNCHER_RETRY_SECONDS = 60
_RELEASE_CHANGED = "The client pack changed. Reload it and try again."


def _with_curseforge_files(entries: _PackEntries, files: _CurseForgeFiles) -> _PackEntries:
    """Supplement old file references without modifying the administrator's saved links."""
    if not files:
        return entries
    by_id = {(file.project_id, file.file_id): file for file in files}
    updated: list[WritableArchiveEntry] = []
    for entry in entries:
        if isinstance(entry, ModArchiveEntry) and (ref := entry.platforms.curseforge):
            if not ref.sha1 and (file := by_id.get((ref.project_id, ref.file_id))):
                entry = replace(entry, platforms=entry.platforms.model_copy(update={"curseforge": file}))
        updated.append(entry)
    return tuple(updated)


def _excluded_overrides(settings: ClientPackMetadataConfig | NodeDownloadRequest | None) -> set[str]:
    excluded: set[str] = set()
    if settings is None:
        return excluded
    if not settings.include_options_txt:
        excluded.add("overrides/options.txt")
    if not settings.include_servers_dat:
        excluded.add("overrides/servers.dat")
    return excluded


@dataclass(frozen=True, slots=True)
class _ClientPackSnapshot:
    source_fingerprint: str
    content_hash: str


@dataclass(frozen=True, slots=True)
class _PreparedPack:
    entries: _PackEntries
    default_mods: tuple[ClientPackModSnapshot, ...]
    changelog: str
    substitutes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _LauncherReview:
    revision: str
    files: _CurseForgeFiles
    checks: tuple[LauncherFileReview, ...]
    retry_at: float | None


class NodeClientPackService:
    """Owns client-pack configuration plus mod archive assembly and downloads."""

    @staticmethod
    def inclusion_level(mod_type: ModType) -> Power_Level:
        return Power_Level.sudo if mod_type is ModType.YUKIBOT else Power_Level.admin

    def __init__(
        self,
        *,
        node_name: Callable[[], str],
        require_acl: Callable[[], Access_Control],
        http_exception: HttpExceptionFactory,
        invalidate_app_state: Callable[[str], None],
        invalidate_mod_inventory: Callable[[str], None],
    ) -> None:
        self._node_name = node_name
        self._require_acl = require_acl
        self._http_exception = http_exception
        self._invalidate_app_state = invalidate_app_state
        self._invalidate_mod_inventory = invalidate_mod_inventory
        self._client_pack_locks: dict[str, asyncio.Lock] = {}
        self._client_pack_hash_cache: dict[str, _ClientPackSnapshot] = {}
        self._launcher_reviews: dict[str, _LauncherReview] = {}
        self._client_pack_hash_locks: dict[str, asyncio.Lock] = {}
        self._log = logging.getLogger(__name__)

    def _client_pack_lock(self, app_name: str) -> asyncio.Lock:
        return self._app_lock(self._client_pack_locks, app_name)

    @staticmethod
    def _app_lock(locks: dict[str, asyncio.Lock], app_name: str) -> asyncio.Lock:
        lock = locks.get(app_name)
        if lock is None:
            lock = asyncio.Lock()
            locks[app_name] = lock
        return lock

    @classmethod
    def publication_context(cls, app: App, substitutes: tuple[str, ...] = ()) -> str:
        """Use the same release metadata for workspace reviews and persisted content hashes."""
        version = app.cfg.version
        metadata = cls.metadata(app)
        hash_context_payload: dict[str, object] = {
            "app_version": None if version is None else version.model_dump(mode="json", exclude_none=True),
            "name": metadata.name if metadata is not None else app.friendly,
            "summary": metadata.description if metadata is not None else app.cfg.notes,
        }
        if isinstance(app, Minecraft):
            hash_context_payload["author"] = getattr(app.cfg, "pack_author", "Yukibot")
        if substitutes:
            hash_context_payload["substitutes"] = substitutes
        if metadata is not None and app.cfg.client_pack_metadata is not None:
            hash_context_payload["filename_template"] = metadata.filename_template
            hash_context_payload["include_servers_dat"] = metadata.include_servers_dat
            hash_context_payload["include_options_txt"] = metadata.include_options_txt
        return json.dumps(hash_context_payload, sort_keys=True)

    async def content_hash(
        self,
        *,
        app: App[ConfigT],
        entries: _PackEntries,
        substitutes: tuple[str, ...] = (),
    ) -> str:
        return (await self._content_snapshot(app=app, entries=entries, substitutes=substitutes)).content_hash

    async def _content_snapshot(
        self, *, app: App[ConfigT], entries: _PackEntries, substitutes: tuple[str, ...],
    ) -> _ClientPackSnapshot:
        expected_file_hashes = (
            undead_legacy_client_file_hashes(app.directory)
            if isinstance(app, SevenDays) and app.undead_legacy_installation is not None else None
        )
        format_name = self.publication_context(app, substitutes)
        async with self._app_lock(self._client_pack_hash_locks, app.name):
            try:
                cancelled = Event()
                return await run_blocking_cancellable(
                    cancelled, self._cached_content_hash,
                    app_name=app.name,
                    entries=entries,
                    format_name=format_name,
                    expected_file_hashes=expected_file_hashes,
                    cancelled=cancelled,
                )
            except OSError as xcp:
                raise ClientPackValidationError(f"Client-pack source could not be read: {xcp}") from xcp

    def _cached_content_hash(
        self,
        *,
        app_name: str,
        entries: _PackEntries,
        format_name: str,
        expected_file_hashes: Mapping[PurePosixPath, str] | None,
        cancelled: Event,
    ) -> _ClientPackSnapshot:
        fingerprint = client_pack_source_fingerprint(
            entries, format_name=format_name, expected_file_hashes=expected_file_hashes, cancelled=cancelled,
        )
        cached = self._client_pack_hash_cache.get(app_name)
        if cached is not None and cached.source_fingerprint == fingerprint:
            self._log.debug("Client-pack hash cache hit: app=%s", app_name)
            return cached

        self._client_pack_hash_cache.pop(app_name, None)
        content_hash = client_pack_content_hash(
            entries, format_name=format_name, expected_file_hashes=expected_file_hashes, cancelled=cancelled,
        )
        if client_pack_source_fingerprint(
            entries, format_name=format_name, expected_file_hashes=expected_file_hashes, cancelled=cancelled,
        ) != fingerprint:
            raise ClientPackValidationError("Client-pack source files changed while hashing; retry publication.")
        snapshot = _ClientPackSnapshot(fingerprint, content_hash)
        self._client_pack_hash_cache[app_name] = snapshot
        return snapshot

    @staticmethod
    def overrides_dir(app: App[ConfigT]) -> Path | None:
        if not app.mod_capabilities.include_client_overrides:
            return None
        configured_dir = app.cfg.client_overrides_dir
        if configured_dir is not None:
            resolved_configured_dir = configured_dir.resolve()
            if resolved_configured_dir.is_dir():
                return resolved_configured_dir

        fallback_dir = (app.directory / ".yukibot" / "client-overrides").resolve()
        fallback_existed = fallback_dir.is_dir()
        try:
            fallback_dir.mkdir(parents=True, exist_ok=True)
        except OSError as xcp:
            raise ClientPackValidationError(f"Client overrides directory could not be created: {fallback_dir}") from xcp
        if not fallback_existed:
            logging.getLogger(__name__).warning(
                "Created fallback client overrides directory: app=%s configured_path=%s path=%s",
                app.name,
                configured_dir,
                fallback_dir,
            )
        return fallback_dir

    @staticmethod
    def kubejs_scripts(app: App[ConfigT]) -> tuple[ClientPackKubeJsScript, ...]:
        if not isinstance(app, Minecraft):
            return ()
        try:
            return discover_client_pack_kubejs_scripts(
                app.directory,
                excluded_paths=frozenset(app.cfg.client_pack_excluded_kubejs_scripts),
            )
        except ClientPackValidationError as error:
            # Keep app listings available. Saving exclusions and publishing still require a complete scan.
            logging.getLogger(__name__).warning("KubeJS files unavailable: app=%s error=%s", app.name, error)
            return ()

    def listing_files(
        self, app: App,
    ) -> tuple[tuple[ClientPackKubeJsScript, ...], tuple[ClientPackFilePreview, ...]]:
        return self.kubejs_scripts(app), self.file_previews(app)

    @staticmethod
    def metadata(app: App[ConfigT]) -> ClientPackMetadataConfig | None:
        if not isinstance(app, Minecraft):
            return None
        if app.cfg.client_pack_metadata is not None:
            return app.cfg.client_pack_metadata
        return ClientPackMetadataConfig(name=app.friendly, description=app.cfg.notes or "")

    @staticmethod
    def _preview_overrides_dir(app: App[ConfigT]) -> Path | None:
        if not app.mod_capabilities.include_client_overrides:
            return None
        configured_dir = app.cfg.client_overrides_dir
        if configured_dir is not None and configured_dir.is_dir():
            return configured_dir.resolve()
        fallback_dir = app.directory / ".yukibot" / "client-overrides"
        return fallback_dir.resolve() if fallback_dir.is_dir() else None

    @classmethod
    def source_stamp(cls, app: App[ConfigT]) -> tuple[str, ...]:
        """Track pack inputs outside the mod inventory without creating fallback directories."""
        overrides = cls._preview_overrides_dir(app)
        folders = (artifact_state(overrides)[1],) if overrides is not None and any(overrides.iterdir()) else ()
        if isinstance(app, Minecraft):
            return folders + tuple(
                artifact_state(root, follow_file_links=False)[1] for root in client_pack_kubejs_roots(app.directory)
            )
        if isinstance(app, SevenDays):
            # Both inputs affect the generated client layout independently of the Mods folder.
            files = (PLATFORM_CONFIG_NAME, UNDEAD_LEGACY_MANIFEST)
            return folders + tuple(artifact_state(app.directory / path)[1] for path in files)
        return folders

    @classmethod
    def _options_txt_preview(cls, app: App) -> str:
        overrides_dir = cls._preview_overrides_dir(app)
        if overrides_dir is None:
            return "No client overrides directory exists, so overrides/options.txt will not be added."
        options_path = overrides_dir / "options.txt"
        if options_path.is_symlink() or not options_path.is_file():
            return "No regular options.txt file exists in client overrides."
        try:
            return options_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            logging.getLogger(__name__).warning("Could not read %s", options_path, exc_info=True)
            return "Could not read options.txt in client overrides."

    def file_previews(self, app: App[ConfigT]) -> tuple[ClientPackFilePreview, ...]:
        metadata = self.metadata(app)
        if metadata is None:
            return ()
        previews: list[ClientPackFilePreview] = []
        if metadata.include_servers_dat:
            server_address = app.cfg.join_direct_ip_address or app.cfg.join_address
            if server_address is None:
                text = "No join address is configured, so overrides/servers.dat will not be generated."
            else:
                server_name = self._minecraft_servers_dat_server_name(self._node_label())
                text = f"Minecraft servers.dat entry\nname={server_name}\nip={server_address}\n"
            previews.append(ClientPackFilePreview(
                path="overrides/servers.dat", display_name="servers.dat", content_text=text,
            ))
        if metadata.include_options_txt:
            previews.append(ClientPackFilePreview(
                path="overrides/options.txt", display_name="options.txt", content_text=self._options_txt_preview(app),
            ))
        return tuple(previews)

    def entries(
        self,
        selection: ClientPackSelection | None,
        *,
        app: App[ConfigT],
        include_kubejs_scripts: bool,
    ) -> _PackEntries:
        metadata = self.metadata(app)
        entries = (
            *build_client_pack_entries(app.has_mod_manager, selection, client_overrides_dir=None),
            *self._override_entries(app=app, metadata=metadata),
        )
        if isinstance(app, SevenDays) and app.undead_legacy_installation is not None:
            return build_undead_legacy_client_pack_entries(
                app.directory, app.has_mod_manager, entries, game_version=app.cfg.version,
            )
        if isinstance(app, SevenDays):
            return build_sevendays_client_pack_entries(
                app.directory, entries, game_version=app.cfg.version,
                branch_id=app.cfg.steam_update.selected_branch if app.cfg.steam_update is not None else None,
            )
        if not isinstance(app, Minecraft):
            return entries
        if metadata is not None:
            entries = (
                *entries,
                *self._minecraft_extra_entries(app=app, metadata=metadata),
            )
        return entries + self._kubejs_entries(app) if include_kubejs_scripts else entries

    @staticmethod
    def _kubejs_entries(app: Minecraft) -> tuple[ArchiveEntry, ...]:
        return client_pack_kubejs_entries(
            app.directory, excluded_paths=frozenset(app.cfg.client_pack_excluded_kubejs_scripts),
        )

    @staticmethod
    def pack_selection(
        app: Minecraft, selection: ClientPackSelection, *, preview: bool = False,
        dependencies: ClientDependencies | None = None,
    ) -> ModPackSelection:
        mods = select_client_pack_mods(app.has_mod_manager, selection)
        if dependencies is None:
            dependencies = app.check_mods("client", mode="selection").dependencies
        try:
            return dependencies.resolve(mods, preview=preview)
        except ClientPackValidationError as error:
            if selection.supplied:
                raise
            raise ClientPackValidationError(f"Change the client pack defaults. {error}") from error

    @classmethod
    def default_mod_snapshots(
        cls, app: App, *, dependencies: ClientDependencies | None = None,
    ) -> tuple[ClientPackModSnapshot, ...]:
        manager = app.has_mod_manager
        if isinstance(app, Minecraft):
            resolved = cls.pack_selection(app, ClientPackSelection(), dependencies=dependencies)
            selected = set(resolved.selected)
            mods = [
                mod for mod in manager.list_mods(sort_by_added=False)
                if mod.name in selected or (mod.cfg.client_pack.policy is ClientPackPolicy.REQUIRED and mod.client_pack_eligible)
            ]
        else:
            mods = select_client_pack_mods(manager, ClientPackSelection())
        if isinstance(app, SevenDays) and (installation := app.undead_legacy_installation) is not None:
            mods.extend(manager.get(name) for name in installation.mod_names)
        try:
            return normalise_client_pack_mod_snapshots(
                ClientPackModSnapshot(name=mod.name, friendly=mod.friendly, version=mod.version) for mod in mods
            )
        except ValueError as error:
            raise ClientPackValidationError(str(error)) from error

    def preview_changelog(self, app: App, update: NodeClientPackPublishRequest) -> ModPackPreview:
        try:
            current = self.default_mod_snapshots(app) if update.include_automatic else None
        except (ClientPackValidationError, ModuleNotFoundError, NonDownloadableModError, OSError) as error:
            self._log.warning("Client-pack changelog unavailable: app=%s error=%s", app.name, error)
            return ModPackPreview(automation="unavailable", changelog=update.changelog)
        return client_pack_changelog(app.cfg, current, update.changelog, include_automatic=update.include_automatic)

    async def _curseforge_files(self, app: App, entries: _PackEntries) -> _CurseForgeFiles:
        """Keep only the IDs still needed by this pack. Reuse the last preview during publication."""
        if not isinstance(app.cfg, Minecraft_Config):
            return ()
        needed = {
            (ref.project_id, ref.file_id) for entry in entries
            if isinstance(entry, ModArchiveEntry) and (ref := entry.platforms.curseforge) and not ref.sha1
        }
        review = self._launcher_reviews.get(app.name)
        cached = review.files if review else ()
        known = {
            (file.project_id, file.file_id): file
            for file in (*app.cfg.client_pack_curseforge_files, *cached)
            if (file.project_id, file.file_id) in needed
        }
        missing = {file_id for _, file_id in needed.difference(known)}
        if missing:
            for file in (await fetch_curseforge_files(missing)).values():
                if (file.project_id, file.file_id) in needed:
                    known[file.project_id, file.file_id] = file
        return tuple(known.values())

    async def preview_pack(
        self, app: App, update: ModPublishRequest, *, confirm_review: Callable[[], Awaitable[None]],
    ) -> ModPackPreview:
        preview = await run_blocking_owned(self.preview_changelog, app, update)
        if not isinstance(app, Minecraft):
            return preview
        # Typing release notes changes the changelog but not the reviewed catalogue.
        cached = self._launcher_reviews.get(app.name)
        if cached and cached.revision == update.revision and (cached.retry_at is None or perf_counter() < cached.retry_at):
            return preview.model_copy(update={"launcher_files": cached.checks})

        def all_choices() -> _PackEntries:
            return tuple(ModArchiveEntry.from_mod(mod) for mod in select_client_pack_mods(app.has_mod_manager, None))

        cancelled = Event()

        def review(entries: _PackEntries) -> tuple[LauncherFileReview, ...]:
            checks: list[LauncherFileReview] = []
            for entry in entries:
                check_archive_cancelled(cancelled)
                if isinstance(entry, ModArchiveEntry):
                    checks.append(review_launcher_file(entry))
            return tuple(checks)

        try:
            entries = await run_blocking_owned(all_choices)
            files = await self._curseforge_files(app, entries)
            checks = await run_blocking_cancellable(cancelled, review, _with_curseforge_files(entries, files))
        except OSError as error:
            raise self._http_exception(409, "Cannot read the installed files. Refresh the mod list.") from error
        except (ValueError, ModuleNotFoundError, NonDownloadableModError) as error:
            raise self._http_exception(409, str(error)) from error
        await confirm_review()
        unresolved = any(check.curseforge == "unverified" for check in checks)
        retry_at = perf_counter() + _LAUNCHER_RETRY_SECONDS if unresolved else None
        self._launcher_reviews[app.name] = _LauncherReview(update.revision, files, checks, retry_at)
        return preview.model_copy(update={"launcher_files": checks})

    async def _load_mods(self, app: App, reviewed: tuple[NodeModEntry, ...] | None) -> None:
        manager = app.has_mod_manager
        if reviewed is None:
            try:
                await manager.reload_mods()
            except RunningModClassificationError as error:
                raise self._http_exception(409, str(error)) from error
            return

        def verify() -> None:
            for entry in reviewed:
                reviewed_mod(manager, entry)

        await run_blocking(verify)

    async def update_config(
        self,
        *,
        app: App[ConfigT],
        update: NodeClientPackConfigUpdateRequest,
        actor_user_id: int,
        reviewed: tuple[NodeModEntry, ...] | None = None,
    ) -> dict[str, object]:
        acl = self._require_acl()
        http_exception = self._http_exception
        if not app.mod_capabilities.supports_client_pack:
            raise http_exception(400, f"{app.friendly} does not support client pack generation.")
        manager = app.has_mod_manager
        await require_mod_permission(acl, actor_user_id, Power_Level.admin)
        started_at = perf_counter()
        async with self._client_pack_lock(app.name):
            lock_acquired_at = perf_counter()
            await self._load_mods(app, reviewed)
            inventory_loaded_at = perf_counter()
            cfg = app.cfg
            previous_scripts = cfg.client_pack_excluded_kubejs_scripts
            excluded_kubejs_scripts: tuple[str, ...] | None = None
            if update.metadata is not None and not isinstance(app, Minecraft):
                raise http_exception(409, "Client-pack metadata is only supported for Minecraft apps.")
            if update.kubejs_scripts is not None:
                if not isinstance(app, Minecraft):
                    raise http_exception(
                        409,
                        "KubeJS client-pack files are only supported for Minecraft apps.",
                    )
                try:
                    excluded_kubejs_scripts = await run_blocking(
                        updated_kubejs_exclusions, app.directory, update.kubejs_scripts, previous_scripts,
                    )
                except ClientPackValidationError as error:
                    raise http_exception(409, str(error)) from error
            previous_metadata = cfg.client_pack_metadata
            previous_configs: dict[str, ClientPackConfig] = {}
            changes: dict[str, ClientPackConfig] = {}
            required_level = Power_Level.admin
            cancelled = False
            try:
                for item in update.mods:
                    mod = manager.get(item.mod_name)
                    previous = mod.cfg.client_pack
                    if previous == item.client_pack:
                        continue
                    if previous.included_in_client != item.client_pack.included_in_client:
                        required_level = max(required_level, self.inclusion_level(mod.mod_type))
                    previous_configs[item.mod_name] = previous
                    changes[item.mod_name] = item.client_pack
                if required_level > Power_Level.admin:
                    await require_mod_permission(acl, actor_user_id, required_level)
                if changes:
                    # Defer disconnects until both the mod database and instance settings are saved.
                    cancelled = await wait_with_deferred_cancellation(
                        asyncio.create_task(manager.update_client_pack_configs(changes))
                    )
                elif (
                    (excluded_kubejs_scripts is None or excluded_kubejs_scripts == previous_scripts)
                    and (update.metadata is None or update.metadata == previous_metadata)
                ):
                    return {"app_name": app.name, "updated_count": 0, "message": "Client-pack settings are unchanged."}
            except (ModuleNotFoundError, ValueError) as xcp:
                raise http_exception(409, str(xcp)) from xcp

            previous_dirty = cfg.client_pack_content_dirty
            try:
                if excluded_kubejs_scripts is not None:
                    cfg.client_pack_excluded_kubejs_scripts = excluded_kubejs_scripts
                if update.metadata is not None:
                    cfg.client_pack_metadata = update.metadata
                cfg.client_pack_content_dirty = True
                app.persist_instance_config_overrides()
            except Exception:
                cfg.client_pack_excluded_kubejs_scripts = previous_scripts
                cfg.client_pack_metadata = previous_metadata
                cfg.client_pack_content_dirty = previous_dirty
                if previous_configs:
                    await wait_with_deferred_cancellation(
                        asyncio.create_task(manager.update_client_pack_configs(previous_configs))
                    )
                raise
        self._invalidate_app_state(app.name)
        self._invalidate_mod_inventory(app.name)
        if cancelled:
            raise asyncio.CancelledError
        self._log.info(
            "Node API client-pack configuration updated: node=%s app=%s mods=%s actor=%s "
            "wait_ms=%.1f reload_ms=%.1f total_ms=%.1f",
            self._node_name(),
            app.name,
            len(changes),
            actor_user_id,
            (lock_acquired_at - started_at) * 1000,
            (inventory_loaded_at - lock_acquired_at) * 1000,
            (perf_counter() - started_at) * 1000,
        )
        return {
            "app_name": app.name,
            "updated_count": len(changes),
            "message": (
                f"Updated client-pack configuration for {len(changes)} mods."
                if changes else "Updated client-pack settings."
            ),
        }

    def _prepare_publication(self, app: App, update: NodeClientPackPublishRequest) -> _PreparedPack:
        """Validate the final notes before assembling, hashing or checking the pack with providers."""
        dependencies = None
        substitutes: tuple[str, ...] = ()
        if isinstance(app, Minecraft):
            check = app.check_mods("client")
            if blocker := check.blocker:
                raise ClientPackValidationError(blocker)
            dependencies = check.dependencies
            substitutes = check.substitutes.active
        snapshots = self.default_mod_snapshots(app, dependencies=dependencies)
        preview = client_pack_changelog(app.cfg, snapshots, update.changelog, include_automatic=update.include_automatic)
        try:
            normalise_client_pack_changelog(preview.changelog, required=True)
        except ValueError as error:
            raise self._http_exception(400, str(error)) from error
        entries = self.entries(selection=None, app=app, include_kubejs_scripts=True)
        if not entries:
            raise ClientPackValidationError("The client pack has no content to publish.")
        return _PreparedPack(entries, snapshots, preview.changelog, substitutes)

    async def publish_config(
        self,
        *,
        app: App,
        update: NodeClientPackPublishRequest,
        actor_user_id: int,
        confirm_review: Callable[[], Awaitable[None]] | None = None,
    ) -> dict[str, object]:
        acl = self._require_acl()
        http_exception = self._http_exception
        if not app.mod_capabilities.supports_client_pack:
            raise http_exception(400, f"{app.friendly} does not support client pack generation.")
        await require_mod_permission(acl, actor_user_id, Power_Level.admin)
        started_at = perf_counter()
        async with self._client_pack_lock(app.name):
            lock_acquired_at = perf_counter()
            if confirm_review is None:
                await self._load_mods(app, None)
            version_before_review = app.cfg.version
            inventory_loaded_at = perf_counter()
            try:
                pack = await run_blocking_owned(self._prepare_publication, app, update)
                files = await self._curseforge_files(app, pack.entries)
                entries = _with_curseforge_files(pack.entries, files)
                entries_built_at = perf_counter()
                content_hash = await self.content_hash(app=app, entries=entries, substitutes=pack.substitutes)
                content_hashed_at = perf_counter()
            except (
                ClientPackValidationError,
                ModuleNotFoundError,
                NonDownloadableModError,
            ) as xcp:
                self._log.warning(
                    "Client-pack publication rejected: app=%s actor=%s error=%s",
                    app.name,
                    actor_user_id,
                    xcp,
                )
                raise http_exception(409, str(xcp)) from xcp
            try:
                await self._preflight_launcher_packs(app=app, entries=entries)
            except MinecraftPackExportError as xcp:
                self._log.warning(
                    "Launcher preflight rejected publication: app=%s actor=%s error=%s",
                    app.name,
                    actor_user_id,
                    xcp,
                )
                raise http_exception(409, str(xcp)) from xcp
            # Hashing and launcher checks can outlive both the reviewed files and the actor's access.
            if confirm_review is not None:
                await confirm_review()
            elif app.cfg.version != version_before_review:
                raise http_exception(409, "The server version changed. Review the client pack and publish again.")
            validated_at = perf_counter()

            def configure_release(cfg: App_Config) -> None:
                if isinstance(cfg, Minecraft_Config):
                    if files != cfg.client_pack_curseforge_files:
                        cfg.client_pack_curseforge_files = files
                    if pack.substitutes != cfg.client_pack_published_substitutes:
                        cfg.client_pack_published_substitutes = pack.substitutes

            try:
                version = app.publish_client_pack(
                    content_hash,
                    changelog=pack.changelog,
                    include_automatic=False,
                    mods=pack.default_mods,
                    configure_release=configure_release,
                )
            except ValueError as error:
                if isinstance(error, ValidationError):
                    message = error.errors(include_input=False)[0]["msg"].removeprefix("Value error, ")
                    raise http_exception(400, message) from error
                raise http_exception(400, str(error)) from error
            published_at = perf_counter()
            self._launcher_reviews.pop(app.name, None)
        self._invalidate_app_state(app.name)
        self._log.info(
            "Client-pack published: app=%s version=%s entries=%s actor=%s "
            "wait_ms=%.1f reload_ms=%.1f prepare_ms=%.1f hash_ms=%.1f validate_ms=%.1f "
            "persist_ms=%.1f total_ms=%.1f",
            app.name, version, len(pack.entries), actor_user_id,
            (lock_acquired_at - started_at) * 1000,
            (inventory_loaded_at - lock_acquired_at) * 1000,
            (entries_built_at - inventory_loaded_at) * 1000,
            (content_hashed_at - entries_built_at) * 1000,
            (validated_at - content_hashed_at) * 1000,
            (published_at - validated_at) * 1000,
            (published_at - started_at) * 1000,
        )
        return {
            "app_name": app.name,
            "published_version": version,
            "message": f"Published client pack version {version}.",
        }

    async def _preflight_launcher_packs(
        self,
        *,
        app: App[ConfigT],
        entries: _PackEntries,
    ) -> None:
        if not isinstance(app, Minecraft):
            return
        for format, name in ((PackFormat.CURSEFORGE, "CurseForge"), (PackFormat.MODRINTH, "Modrinth")):
            try:
                spec = self._minecraft_pack_spec(
                    app=app, purpose=PackPurpose.CLIENT, pack_format=format,
                    version_id=app.cfg.client_pack_published_version or app.next_client_pack_version,
                )
                await preflight_minecraft_pack(entries, spec)
            except ValueError as error:
                raise MinecraftPackExportError(f"{name} client-pack preflight failed: {error}") from error

    def _minecraft_pack_spec(
        self,
        *,
        app: App[ConfigT],
        purpose: PackPurpose,
        pack_format: PackFormat,
        version_id: str,
    ) -> MinecraftPackSpec:
        version = app.cfg.version
        if version is None:
            raise MinecraftPackExportError("Minecraft version metadata is required for launcher pack exports.")
        client_pack_metadata = self.metadata(app) if purpose is PackPurpose.CLIENT else None
        return MinecraftPackSpec(
            purpose=purpose,
            format=pack_format,
            name=(client_pack_metadata.name if client_pack_metadata is not None else app.friendly),
            version_id=version_id,
            minecraft_version=version.semantic_main,
            loader=version.loader,
            loader_version=version.framework,
            author=getattr(app.cfg, "pack_author", "Yukibot"),
            summary=(
                client_pack_metadata.description or None
                if client_pack_metadata is not None
                else app.cfg.notes
            ),
        )

    async def single_mod_download_file(
        self,
        *,
        app: App,
        mod: Mod,
        http_exception: HttpExceptionFactory,
    ) -> NodeDownloadFile:
        if not mod.path.exists():
            self._log.warning(
                "Node API single mod missing: app=%s mod=%s path=%s",
                app.name,
                mod.name,
                mod.path,
            )
            raise http_exception(404, f"Mod file is missing: {mod.name}")
        if mod.path.is_file():
            return NodeDownloadFile(path=mod.path, filename=mod.name, is_archive=False)
        if mod.path.is_dir():
            archive_path = await compress_mod_archive_entries(
                (ModArchiveEntry.from_mod(mod),),
                self.single_mod_archive_name(app=app, mod=mod),
                unique_output=True,
            )
            self._log.info(
                "Node API zipped directory mod: app=%s mod=%s source=%s archive=%s",
                app.name,
                mod.name,
                mod.path,
                archive_path,
            )
            return NodeDownloadFile(
                path=archive_path,
                filename=self.single_mod_archive_name(app=app, mod=mod),
                is_archive=True,
            )
        self._log.warning(
            "Node API single mod path is unsupported: app=%s mod=%s path=%s",
            app.name,
            mod.name,
            mod.path,
        )
        raise http_exception(404, f"Mod path is neither a file nor a directory: {mod.name}")

    def _client_download_entries(
        self, app: App, request: NodeDownloadRequest, *, dependencies: ClientDependencies | None = None,
    ) -> tuple[_PackEntries, _PackEntries]:
        """Return the published inputs for verification and the requested subset for export."""
        kubejs = self._kubejs_entries(app) if isinstance(app, Minecraft) else ()
        base = self.entries(None, app=app, include_kubejs_scripts=False)
        if isinstance(app.cfg, Minecraft_Config):
            base = _with_curseforge_files(base, app.cfg.client_pack_curseforge_files)
        published = base + kubejs
        if (
            not request.mod_names
            and request.include_servers_dat
            and request.include_options_txt
            and all(
                not isinstance(entry, ModArchiveEntry) or entry.client_pack_policy is ClientPackPolicy.REQUIRED
                for entry in base
            )
        ):
            return published, published if request.include_kubejs_scripts else base

        selection = ClientPackSelection(
            selected_mod_names=frozenset(request.mod_names),
            supplied=request.selected_only or bool(request.mod_names),
        )
        if not isinstance(app, Minecraft):
            return published, self.entries(selection, app=app, include_kubejs_scripts=False)

        # Select from the verified inputs. A second scan could add unreviewed overrides.
        mod_names = set(self.pack_selection(app, selection, dependencies=dependencies).selected)
        excluded = _excluded_overrides(request)

        def included(entry: WritableArchiveEntry) -> bool:
            if isinstance(entry, ModArchiveEntry):
                return entry.client_pack_policy is ClientPackPolicy.REQUIRED or entry.mod_name in mod_names
            return not excluded or entry.archive_path.as_posix().casefold() not in excluded

        selected = tuple(entry for entry in base if included(entry))
        return published, selected + kubejs if request.include_kubejs_scripts else selected

    async def build_mod_download_response(
        self,
        *,
        app: App[ConfigT],
        request: NodeDownloadRequest,
        reviewed: tuple[NodeModEntry, ...] | None = None,
    ) -> FileResponse:
        http_exception = self._http_exception
        async with self._client_pack_lock(app.name):
            await self._load_mods(app, reviewed)

            capabilities = app.mod_capabilities
            pack_purpose = request.resolved_pack_purpose
            published_hash = app.cfg.client_pack_published_hash
            published_version = app.cfg.client_pack_published_version
            server_version = app.cfg.version
            if pack_purpose is PackPurpose.CLIENT:
                if not capabilities.supports_client_pack:
                    raise http_exception(400, f"{app.friendly} does not support client pack generation.")
                if app.cfg.client_pack_content_dirty:
                    raise http_exception(409, "Client pack configuration has unpublished changes.")
                if request.pack_format is not PackFormat.GENERIC_ZIP and not capabilities.supports_launcher_formats:
                    raise http_exception(400, f"{app.friendly} does not support launcher pack formats.")
            elif pack_purpose is None and not capabilities.supports_raw_download:
                raise http_exception(400, f"{app.friendly} does not support raw mod downloads.")

            if request.mod_name is not None:
                try:
                    mod = app.has_mod_manager.get(request.mod_name)
                except ModuleNotFoundError as error:
                    raise http_exception(404, str(error)) from error
                try:
                    require_downloadable(mod)
                except NonDownloadableModError as xcp:
                    self._log.warning(
                        "Node API blocked single mod download: app=%s mod=%s reason=%s",
                        app.name,
                        mod.name,
                        xcp,
                    )
                    raise http_exception(403, str(xcp)) from xcp
                download = await self.single_mod_download_file(
                    app=app,
                    mod=mod,
                    http_exception=http_exception,
                )
                self._log.info(
                    "Node API sending single mod: app=%s mod=%s path=%s archive=%s",
                    app.name,
                    mod.name,
                    download.path,
                    download.is_archive,
                )
                return FileResponse(path=download.path, filename=download.filename)

            selected_mod_names: tuple[str, ...] | None = (
                request.mod_names if request.selected_only or request.mod_names else None
            )
            if request.excluded_only:
                if not request.selected_only:
                    raise http_exception(400, "Excluded mod selection requires selected-only mode.")
                if pack_purpose is not None:
                    raise http_exception(
                        400,
                        "Excluded mod selection is only supported for raw mod downloads.",
                    )
                excluded_names = frozenset(request.mod_names)
                for excluded_name in excluded_names:
                    try:
                        require_downloadable(app.has_mod_manager.get(excluded_name))
                    except (KeyError, ModuleNotFoundError, NonDownloadableModError) as xcp:
                        raise http_exception(400, f"Invalid excluded mod selection: {excluded_name}") from xcp
                selected_mod_names = tuple(
                    mod.name
                    for mod in app.has_mod_manager.list_mods()
                    if mod.downloadable and mod.name not in excluded_names
                )

            published_entries: _PackEntries = ()
            substitutes: tuple[str, ...] = ()
            entries: _PackEntries
            try:
                if pack_purpose is PackPurpose.CLIENT:
                    dependencies = None
                    if isinstance(app, Minecraft) and any(
                        rule.requirement.target == "client" for rule in app.cfg.dependency_substitutes
                    ):
                        check = await run_blocking_owned(app.check_mods, "client", mode="selection")
                        dependencies = check.dependencies
                        substitutes = check.substitutes.active
                    published_entries, entries = await run_blocking_owned(
                        self._client_download_entries, app, request, dependencies=dependencies,
                    )
                elif pack_purpose is PackPurpose.SERVER:
                    entries = build_server_pack_entries(app.has_mod_manager)
                elif pack_purpose is PackPurpose.ADMIN:
                    entries = build_admin_pack_entries(app.has_mod_manager)
                else:
                    entries = build_mod_download_entries(
                        app.has_mod_manager,
                        selected_mod_names,
                        default_enabled_only=request.enabled_only,
                    )
            except NonDownloadableModError as xcp:
                raise http_exception(403, str(xcp)) from xcp
            except ClientPackValidationError as xcp:
                raise http_exception(400, str(xcp)) from xcp
            except ModuleNotFoundError as xcp:
                raise http_exception(404, str(xcp)) from xcp
            if not entries and not (published_entries and request.pack_format.allows_empty_selection(pack_purpose)):
                detail = self.empty_archive_detail(request)
                self._log.warning(
                    "Node API archive request had no paths: app=%s enabled_only=%s selected=%s",
                    app.name,
                    request.enabled_only,
                    len(selected_mod_names) if selected_mod_names is not None else 0,
                )
                raise http_exception(404, detail)

        snapshot: _ClientPackSnapshot | None = None
        generated_pack_version: str | None = None

        def release_changed() -> bool:
            return (
                app.cfg.client_pack_content_dirty
                or app.cfg.client_pack_published_hash != published_hash
                or app.cfg.client_pack_published_version != published_version
                or app.cfg.version != server_version
            )

        if pack_purpose is PackPurpose.CLIENT:
            try:
                snapshot = await self._content_snapshot(app=app, entries=published_entries, substitutes=substitutes)
            except ClientPackValidationError as xcp:
                raise http_exception(400, str(xcp)) from xcp
            if release_changed():
                raise http_exception(409, _RELEASE_CHANGED)
            current_hash = snapshot.content_hash
            if app.cfg.client_pack_current_hash != current_hash:
                app.record_client_pack_content_hash(current_hash)
                self._invalidate_mod_inventory(app.name)
                self._invalidate_app_state(app.name)
            if app.cfg.client_pack_published_hash != current_hash:
                raise http_exception(
                    409,
                    "Client pack content has changed; publish or regenerate it before download.",
                )
            if published_version is None:
                raise http_exception(
                    409,
                    "Client pack version metadata is missing; publish the client pack again.",
                )
            generated_pack_version = published_version

        archive_name = self.archive_name(
            app=app,
            entries=entries,
            request=request,
            client_pack_version=generated_pack_version,
        )
        try:
            if pack_purpose is not None:
                version = app.cfg.version
                if version is None and request.pack_format is not PackFormat.GENERIC_ZIP:
                    raise http_exception(
                        400,
                        "Minecraft version metadata is required for launcher pack exports.",
                    )
                if version is None:
                    archive_path = await compress_mod_archive_entries(
                        entries,
                        archive_name,
                        unique_output=True,
                    )
                else:
                    archive_path = await export_minecraft_pack(
                        entries,
                        self._minecraft_pack_spec(
                            app=app,
                            purpose=pack_purpose,
                            pack_format=request.pack_format,
                            version_id=generated_pack_version or version.semantic_main,
                        ),
                        archive_name,
                        unique_output=True,
                    )
            else:
                archive_path = await compress_mod_archive_entries(
                    entries,
                    archive_name,
                    unique_output=True,
                )
        except ValueError as xcp:
            raise http_exception(400, str(xcp)) from xcp
        if snapshot is not None and isinstance(app, Minecraft):
            # Provider requests and compression run outside the pack lock. A fallback must
            # never distribute a replacement JAR that arrived after the release check.
            valid = False
            try:
                cancelled = Event()
                fingerprint = await run_blocking_cancellable(
                    cancelled, client_pack_source_fingerprint, published_entries,
                    format_name=self.publication_context(app, substitutes), cancelled=cancelled,
                )
                valid = fingerprint == snapshot.source_fingerprint and not release_changed()
            except (OSError, ClientPackValidationError) as error:
                raise http_exception(409, _RELEASE_CHANGED) from error
            finally:
                if not valid:
                    archive_path.unlink(missing_ok=True)
            if not valid:
                raise http_exception(409, _RELEASE_CHANGED)
        self._log.info(
            "Node API sending mod archive: app=%s enabled_only=%s selected=%s entries=%s archive=%s",
            app.name,
            request.enabled_only,
            len(selected_mod_names) if selected_mod_names is not None else 0,
            len(entries),
            archive_path,
        )
        return FileResponse(path=archive_path, filename=archive_name)

    def archive_name(
        self,
        *,
        app: App[ConfigT],
        entries: _PackEntries,
        request: NodeDownloadRequest,
        client_pack_version: str | None = None,
    ) -> str:
        if request.resolved_pack_purpose is PackPurpose.CLIENT:
            metadata = self.metadata(app)
            version = app.cfg.version
            if metadata is not None and version is not None:
                pack_version = client_pack_version or app.cfg.client_pack_published_version or version.semantic_main
                format_name = {
                    PackFormat.MODRINTH: "modrinth",
                    PackFormat.CURSEFORGE: "curseforge",
                    PackFormat.GENERIC_ZIP: "generic",
                }[request.pack_format]
                stem = metadata.filename_stem(
                    app_name=app.name,
                    version=pack_version,
                    minecraft_version=version.semantic_main,
                    format_name=format_name,
                )
                return f"{stem}{request.pack_format.suffix}"
        if request.resolved_pack_purpose is not None:
            suffix = f"{request.resolved_pack_purpose.value}_pack"
        elif request.selected_only or request.mod_names:
            suffix = "selected_mods" if len(entries) != 1 else "selected_mod"
        elif request.enabled_only:
            suffix = "enabled_mods" if len(entries) != 1 else "enabled_mod"
        else:
            suffix = "mods"
        app_name = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in app.friendly.strip())
        base_name = app_name.strip("_") or app.name
        if request.resolved_pack_purpose is not None and request.pack_format is not PackFormat.GENERIC_ZIP:
            suffix = f"{suffix}_{request.pack_format.value}"
        return f"{base_name}_{suffix}{request.pack_format.suffix}"

    @staticmethod
    def empty_archive_detail(request: NodeDownloadRequest) -> str:
        if request.resolved_pack_purpose is PackPurpose.CLIENT:
            return "No client-pack-eligible mods found."
        if request.resolved_pack_purpose is PackPurpose.SERVER:
            return "No enabled server-pack mods found."
        if request.resolved_pack_purpose is PackPurpose.ADMIN:
            return "No admin-pack mods found."
        if request.selected_only or request.mod_names:
            return "No selected downloadable mods found."
        if request.enabled_only:
            return "No enabled downloadable mods found."
        return "No downloadable mods found."

    @staticmethod
    def single_mod_archive_name(*, app: App, mod: Mod) -> str:
        app_name = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in app.friendly.strip())
        mod_name = "".join(char if char.isalnum() or char in {"-", "_", "."} else "_" for char in mod.friendly.strip())
        base_app_name = app_name.strip("_") or app.name
        base_mod_name = mod_name.strip("_") or mod.name
        return f"{base_app_name}_{base_mod_name}.zip"

    def _override_entries(
        self,
        *,
        app: App,
        metadata: ClientPackMetadataConfig | None,
    ) -> tuple[ArchiveEntry, ...]:
        overrides_dir = self.overrides_dir(app)
        if overrides_dir is None:
            return ()
        if not overrides_dir.is_dir():
            raise ClientPackValidationError(f"Client overrides directory is missing: {overrides_dir}")
        excluded = _excluded_overrides(metadata)
        files = (path for path in overrides_dir.rglob("*") if path.is_file())
        entries: list[ArchiveEntry] = []
        for path in sorted(files, key=Path.as_posix):
            destination = PurePosixPath("overrides") / path.relative_to(overrides_dir)
            if not excluded or destination.as_posix().casefold() not in excluded:
                entries.append(ArchiveEntry(source_path=path, archive_path=destination))
        return tuple(entries)

    def _minecraft_extra_entries(
        self,
        *,
        app: Minecraft,
        metadata: ClientPackMetadataConfig,
    ) -> tuple[ArchiveDataEntry, ...]:
        if not metadata.include_servers_dat:
            return ()
        server_address = app.cfg.join_direct_ip_address or app.cfg.join_address
        if server_address is None:
            self._log.warning(
                "Skipping generated servers.dat because %s has no join address.",
                app.name,
            )
            return ()
        return (
            ArchiveDataEntry(
                archive_path=PurePosixPath("overrides/servers.dat"),
                content=self._minecraft_servers_dat_content(
                    server_name=self._minecraft_servers_dat_server_name(self._node_label()),
                    server_address=server_address,
                ),
            ),
        )

    def _node_label(self) -> str:
        node_name = self._node_name()
        node_key = node_name.casefold()
        for snapshot in self._known_bot_snapshots():
            mod_web = snapshot.features.mod_web
            if mod_web is not None and mod_web.node_name.casefold() == node_key and snapshot.profile.label:
                return snapshot.profile.label
        if node_key == config.ACTIVE_BOT_PROFILE.name.value.casefold():
            return config.ACTIVE_BOT_PROFILE.name.value.title()
        return self._normalised_node_label(node_name)

    @staticmethod
    def _normalised_node_label(node_name: str) -> str:
        text = node_name.strip()
        return "Node" if not text else text.title() if text.casefold() == text else text

    def _known_bot_snapshots(self) -> tuple[config.BotMetadataSnapshot, ...]:
        snapshots: list[config.BotMetadataSnapshot] = []
        try:
            snapshots.extend(config.load_bot_configuration(Path("configuration.json")).known_bots.values())
        except Exception as xcp:
            self._log.warning("Node API failed to load local bot registry: %s", xcp)
        cache_path = authority_service.authority_cache_path(AuthorityResource.BOTS)
        if cache_path.exists():
            try:
                raw_cache = read_json_object(cache_path)
                snapshots.extend(
                    config.BotMetadataSnapshot.model_validate(snapshot)
                    for snapshot in raw_cache.values()
                    if isinstance(snapshot, dict)
                )
            except Exception as xcp:
                self._log.warning("Node API failed to load cached bot registry: %s", xcp)
        return tuple({snapshot.profile.id: snapshot for snapshot in snapshots}.values())

    @staticmethod
    def _minecraft_servers_dat_server_name(node_label: str) -> str:
        base = "".join(character for character in node_label.strip() if character.isalnum()) or "Node"
        return f"{base}Server"

    @staticmethod
    def _minecraft_servers_dat_content(*, server_name: str, server_address: str) -> bytes:
        def tag_name(name: str) -> bytes:
            encoded = name.encode("utf-8")
            return struct.pack(">H", len(encoded)) + encoded

        def string_tag(name: str, value: str) -> bytes:
            encoded = value.encode("utf-8")
            return b"\x08" + tag_name(name) + struct.pack(">H", len(encoded)) + encoded

        server_compound = string_tag("name", server_name) + string_tag("ip", server_address) + b"\x00"
        servers_list = b"\x09" + tag_name("servers") + b"\x0a" + struct.pack(">i", 1) + server_compound
        return b"\x0a" + tag_name("") + servers_list + b"\x00"
