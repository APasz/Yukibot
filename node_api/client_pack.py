"""Client-pack assembly, publication, and configuration for node API apps."""

from __future__ import annotations

import asyncio
import json
import logging
import struct
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from time import perf_counter
from threading import Event

from fastapi.responses import FileResponse

import authority_service
import config
from _async_utils import run_blocking, run_blocking_cancellable, wait_with_deferred_cancellation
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
)
from _mod_ops import (
    download_entries as build_mod_download_entries,
)
from _security import Access_Control, Power_Level
from apps._app import App, ConfigT
from apps._config import (
    ClientPackConfig,
    ClientPackKubeJsScript,
    ClientPackMetadataConfig,
    ClientPackModSnapshot,
    ClientPackNameChange,
    ClientPackPolicy,
    ModType,
    append_client_pack_name_changes,
)
from apps._mod import Mod, RunningModClassificationError
from apps._mod_models import CLIENT_PACK_KUBEJS_SCRIPT_ROOTS
from apps.minecraft import Minecraft
from apps.minecraft.pack_export import (
    MinecraftPackExportError,
    MinecraftPackSpec,
    PackFormat,
    PackPurpose,
    client_pack_kubejs_entries,
    discover_client_pack_kubejs_scripts,
    export_minecraft_pack,
    preflight_minecraft_pack,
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


@dataclass(frozen=True, slots=True)
class _ClientPackHashCache:
    source_fingerprint: str
    content_hash: str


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
        self._client_pack_hash_cache: dict[str, _ClientPackHashCache] = {}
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
    def publication_context(cls, app: App) -> str:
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
    ) -> str:
        expected_file_hashes = (
            undead_legacy_client_file_hashes(app.directory)
            if isinstance(app, SevenDays) and app.undead_legacy_installation is not None else None
        )
        format_name = self.publication_context(app)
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
    ) -> str:
        fingerprint = client_pack_source_fingerprint(
            entries, format_name=format_name, expected_file_hashes=expected_file_hashes, cancelled=cancelled,
        )
        cached = self._client_pack_hash_cache.get(app_name)
        if cached is not None and cached.source_fingerprint == fingerprint:
            self._log.debug("Client-pack hash cache hit: app=%s", app_name)
            return cached.content_hash

        self._client_pack_hash_cache.pop(app_name, None)
        content_hash = client_pack_content_hash(
            entries, format_name=format_name, expected_file_hashes=expected_file_hashes, cancelled=cancelled,
        )
        if client_pack_source_fingerprint(
            entries, format_name=format_name, expected_file_hashes=expected_file_hashes, cancelled=cancelled,
        ) != fingerprint:
            raise ClientPackValidationError("Client-pack source files changed while hashing; retry publication.")
        self._client_pack_hash_cache[app_name] = _ClientPackHashCache(fingerprint, content_hash)
        return content_hash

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
        return discover_client_pack_kubejs_scripts(
            app.directory,
            excluded_paths=frozenset(app.cfg.client_pack_excluded_kubejs_scripts),
        )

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
        roots = [cls._preview_overrides_dir(app)]
        if isinstance(app, Minecraft):
            roots.extend(app.directory / "kubejs" / name for name in CLIENT_PACK_KUBEJS_SCRIPT_ROOTS)
        folders = tuple(
            artifact_state(root)[1] for root in roots if root is not None and root.is_dir() and any(root.iterdir())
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
        include_servers_dat: bool | None = None,
        include_options_txt: bool | None = None,
    ) -> _PackEntries:
        metadata = self.metadata(app)
        if metadata is not None and (include_servers_dat is False or include_options_txt is False):
            metadata = metadata.model_copy(
                update={
                    "include_servers_dat": metadata.include_servers_dat and include_servers_dat is not False,
                    "include_options_txt": metadata.include_options_txt and include_options_txt is not False,
                }
            )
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
        if not include_kubejs_scripts:
            return entries
        return (
            *entries,
            *client_pack_kubejs_entries(
                app.directory,
                excluded_paths=frozenset(app.cfg.client_pack_excluded_kubejs_scripts),
            ),
        )

    def default_mod_snapshots(self, app: App) -> tuple[ClientPackModSnapshot, ...]:
        entries = build_client_pack_entries(
            app.has_mod_manager, ClientPackSelection(), client_overrides_dir=None,
        )
        if isinstance(app, SevenDays) and (installation := app.undead_legacy_installation) is not None:
            entries = (
                *(ModArchiveEntry.from_mod(app.has_mod_manager.get(name)) for name in installation.mod_names),
                *entries,
            )
        snapshots: list[ClientPackModSnapshot] = []
        for entry in entries:
            if isinstance(entry, ModArchiveEntry):
                mod = app.has_mod_manager.get(entry.mod_name)
                snapshots.append(ClientPackModSnapshot(name=mod.name, friendly=mod.friendly, version=mod.version))
        return tuple(sorted(snapshots, key=lambda mod: mod.friendly.casefold()))

    def automated_changelog(self, app: App[ConfigT]) -> str:
        if not app.mod_capabilities.supports_client_pack:
            return ""
        try:
            current = self.default_mod_snapshots(app)
        except Exception as xcp:
            self._log.warning("Client-pack automated changelog failed: app=%s error=%s", app.name, xcp)
            return f"Automated client-pack changelog is unavailable: {xcp}"
        mod_changelog = self._automated_changelog_text(
            current=current,
            published=app.cfg.client_pack_published_mods,
            has_published_pack=app.cfg.client_pack_published_hash is not None,
        )
        name_changes: tuple[ClientPackNameChange, ...] = app.cfg.client_pack_name_changes
        if not name_changes:
            return mod_changelog
        if mod_changelog == "No automated client-pack changes detected.":
            mod_changelog = ""
        return append_client_pack_name_changes(mod_changelog, name_changes)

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
            excluded_kubejs_scripts: tuple[str, ...] | None = None
            if update.metadata is not None and not isinstance(app, Minecraft):
                raise http_exception(409, "Client-pack metadata is only supported for Minecraft apps.")
            if update.kubejs_scripts is not None:
                if not isinstance(app, Minecraft):
                    raise http_exception(
                        409,
                        "KubeJS client-pack scripts are only supported for Minecraft apps.",
                    )
                discovered_paths = {script.relative_path for script in await run_blocking(self.kubejs_scripts, app)}
                submitted_paths = {script.relative_path for script in update.kubejs_scripts}
                if submitted_paths != discovered_paths:
                    raise http_exception(
                        409,
                        "KubeJS scripts changed since the client-pack configuration was loaded; reload and try again.",
                    )
                excluded_kubejs_scripts = tuple(
                    sorted(
                        (script.relative_path for script in update.kubejs_scripts if not script.included),
                        key=str.casefold,
                    )
                )
            cfg = app.cfg
            previous_scripts = cfg.client_pack_excluded_kubejs_scripts
            previous_metadata = cfg.client_pack_metadata
            previous_dirty = cfg.client_pack_content_dirty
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
            inventory_loaded_at = perf_counter()
            try:
                entries = await run_blocking(
                    self.entries, selection=None, app=app, include_kubejs_scripts=True,
                )
                entries_built_at = perf_counter()
                content_hash = await self.content_hash(app=app, entries=entries)
                content_hashed_at = perf_counter()
                snapshots = await run_blocking(self.default_mod_snapshots, app)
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
            if not entries:
                raise http_exception(409, "The client pack has no content to publish.")
            try:
                await self._preflight_curseforge_client_pack(app=app, entries=entries)
            except (MinecraftPackExportError, ValueError) as xcp:
                self._log.warning(
                    "Client-pack CurseForge preflight rejected publication: app=%s actor=%s error=%s",
                    app.name,
                    actor_user_id,
                    xcp,
                )
                raise http_exception(409, f"CurseForge client-pack preflight failed: {xcp}") from xcp
            # Hashing and launcher checks can outlive both the reviewed files and the actor's access.
            if confirm_review is not None:
                await confirm_review()
            validated_at = perf_counter()
            try:
                version = app.publish_client_pack(
                    content_hash,
                    changelog=update.changelog,
                    mods=snapshots,
                )
            except ValueError as xcp:
                raise http_exception(400, str(xcp)) from xcp
            published_at = perf_counter()
        self._invalidate_app_state(app.name)
        self._log.info(
            "Client-pack published: app=%s version=%s entries=%s actor=%s "
            "wait_ms=%.1f reload_ms=%.1f prepare_ms=%.1f hash_ms=%.1f validate_ms=%.1f "
            "persist_ms=%.1f total_ms=%.1f",
            app.name, version, len(entries), actor_user_id,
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

    async def _preflight_curseforge_client_pack(
        self,
        *,
        app: App[ConfigT],
        entries: _PackEntries,
    ) -> None:
        if not isinstance(app, Minecraft):
            return
        await preflight_minecraft_pack(
            entries,
            self._minecraft_pack_spec(
                app=app,
                purpose=PackPurpose.CLIENT,
                pack_format=PackFormat.CURSEFORGE,
                version_id=app.cfg.client_pack_published_version or app.next_client_pack_version,
            ),
        )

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
        self, app: App, request: NodeDownloadRequest,
    ) -> tuple[_PackEntries, _PackEntries]:
        """Return the published inputs for verification and the requested subset for export."""
        published = self.entries(None, app=app, include_kubejs_scripts=True)
        if (
            not request.mod_names
            and request.include_kubejs_scripts
            and request.include_servers_dat
            and request.include_options_txt
            and all(
                not isinstance(entry, ModArchiveEntry) or entry.client_pack_policy is ClientPackPolicy.REQUIRED
                for entry in published
            )
        ):
            return published, published

        selection = ClientPackSelection(
            selected_mod_names=frozenset(request.mod_names),
            supplied=request.selected_only or bool(request.mod_names),
        )
        return published, self.entries(
            selection,
            app=app,
            include_kubejs_scripts=request.include_kubejs_scripts,
            include_servers_dat=request.include_servers_dat,
            include_options_txt=request.include_options_txt,
        )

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
            entries: _PackEntries
            try:
                if pack_purpose is PackPurpose.CLIENT:
                    published_entries, entries = await run_blocking(self._client_download_entries, app, request)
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
            if not entries:
                detail = self.empty_archive_detail(request)
                self._log.warning(
                    "Node API archive request had no paths: app=%s enabled_only=%s selected=%s",
                    app.name,
                    request.enabled_only,
                    len(selected_mod_names) if selected_mod_names is not None else 0,
                )
                raise http_exception(404, detail)

        current_hash: str | None = None
        generated_pack_version: str | None = None
        if pack_purpose is PackPurpose.CLIENT:
            try:
                current_hash = await self.content_hash(app=app, entries=published_entries)
            except ClientPackValidationError as xcp:
                raise http_exception(400, str(xcp)) from xcp
            if app.cfg.client_pack_current_hash != current_hash:
                app.record_client_pack_content_hash(current_hash)
                self._invalidate_mod_inventory(app.name)
                self._invalidate_app_state(app.name)
            if app.cfg.client_pack_published_hash != current_hash:
                raise http_exception(
                    409,
                    "Client pack content has changed; publish or regenerate it before download.",
                )
            elif app.cfg.client_pack_published_version is None:
                raise http_exception(
                    409,
                    "Client pack version metadata is missing; publish the client pack again.",
                )
            else:
                generated_pack_version = app.cfg.client_pack_published_version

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
        except (MinecraftPackExportError, ValueError) as xcp:
            raise http_exception(400, str(xcp)) from xcp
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
        excluded_names: set[str] = set()
        if metadata is not None:
            if not metadata.include_options_txt:
                excluded_names.add("options.txt")
            if not metadata.include_servers_dat:
                excluded_names.add("servers.dat")
        return tuple(
            ArchiveEntry(
                source_path=file_path,
                archive_path=PurePosixPath("overrides") / file_path.relative_to(overrides_dir),
            )
            for file_path in sorted(
                (path for path in overrides_dir.rglob("*") if path.is_file()),
                key=lambda path: path.as_posix(),
            )
            if file_path.parent != overrides_dir or file_path.name.casefold() not in excluded_names
        )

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

    @classmethod
    def _automated_changelog_text(
        cls,
        *,
        current: tuple[ClientPackModSnapshot, ...],
        published: tuple[ClientPackModSnapshot, ...],
        has_published_pack: bool,
    ) -> str:
        if not current and not published:
            return "No automated client-pack changes detected."
        current_by_name = {snapshot.name.casefold(): snapshot for snapshot in current}
        published_by_name = {snapshot.name.casefold(): snapshot for snapshot in published}
        matched_pairs: list[tuple[ClientPackModSnapshot, ClientPackModSnapshot]] = []
        current_unmatched_keys = set(current_by_name)
        published_unmatched_keys = set(published_by_name)
        for key in sorted(current_unmatched_keys & published_unmatched_keys):
            matched_pairs.append((published_by_name[key], current_by_name[key]))
            current_unmatched_keys.remove(key)
            published_unmatched_keys.remove(key)

        current_unmatched = tuple(current_by_name[key] for key in current_unmatched_keys)
        published_unmatched = tuple(published_by_name[key] for key in published_unmatched_keys)
        current_by_friendly = cls._unique_by_friendly(current_unmatched)
        published_by_friendly = cls._unique_by_friendly(published_unmatched)
        for friendly_key in sorted(current_by_friendly.keys() & published_by_friendly.keys()):
            before = published_by_friendly[friendly_key]
            after = current_by_friendly[friendly_key]
            matched_pairs.append((before, after))
            current_unmatched_keys.remove(after.name.casefold())
            published_unmatched_keys.remove(before.name.casefold())

        added = tuple(
            current_by_name[key]
            for key in sorted(
                current_unmatched_keys,
                key=lambda item: current_by_name[item].friendly.casefold(),
            )
        )
        removed = tuple(
            published_by_name[key]
            for key in sorted(
                published_unmatched_keys,
                key=lambda item: published_by_name[item].friendly.casefold(),
            )
        )
        updated = tuple(
            (before, after)
            for before, after in sorted(matched_pairs, key=lambda item: item[1].friendly.casefold())
            if before.version != after.version or before.name != after.name or before.friendly != after.friendly
        )

        lines: list[str] = []
        if not published and not has_published_pack:
            lines.append("Initial client pack contents:")
            lines.extend(f"- {cls._snapshot_label(snapshot)}" for snapshot in current)
            return "\n".join(lines)
        if not published and has_published_pack:
            lines.append("Published mod snapshot will be tracked after the next publish.")
            lines.append("Current default client pack contents:")
            lines.extend(f"- {cls._snapshot_label(snapshot)}" for snapshot in current)
            return "\n".join(lines)
        if added:
            lines.append("Added mods:")
            lines.extend(f"- {cls._snapshot_label(snapshot)}" for snapshot in added)
        if removed:
            if lines:
                lines.append("")
            lines.append("Removed mods:")
            lines.extend(f"- {cls._snapshot_label(snapshot)}" for snapshot in removed)
        if updated:
            if lines:
                lines.append("")
            lines.append("Updated mods:")
            lines.extend(f"- {cls._update_label(before, after)}" for before, after in updated)
        return "\n".join(lines) if lines else "No automated client-pack changes detected."

    @staticmethod
    def _unique_by_friendly(
        snapshots: Sequence[ClientPackModSnapshot],
    ) -> dict[str, ClientPackModSnapshot]:
        friendly_counts: dict[str, int] = {}
        for snapshot in snapshots:
            key = snapshot.friendly.casefold()
            friendly_counts[key] = friendly_counts.get(key, 0) + 1
        return {
            snapshot.friendly.casefold(): snapshot
            for snapshot in snapshots
            if friendly_counts[snapshot.friendly.casefold()] == 1
        }

    @staticmethod
    def _snapshot_label(snapshot: ClientPackModSnapshot) -> str:
        return snapshot.friendly if snapshot.version is None else f"{snapshot.friendly} ({snapshot.version})"

    @classmethod
    def _update_label(cls, before: ClientPackModSnapshot, after: ClientPackModSnapshot) -> str:
        changes: list[str] = []
        if before.version != after.version:
            changes.append(f"{before.version or 'unknown'} -> {after.version or 'unknown'}")
        if before.name != after.name:
            changes.append(f"file {before.name} -> {after.name}")
        if before.friendly != after.friendly:
            changes.append(f"name {before.friendly} -> {after.friendly}")
        return cls._snapshot_label(after) if not changes else f"{after.friendly}: {'; '.join(changes)}"
