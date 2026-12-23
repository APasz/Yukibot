"""Node API composition root."""

from __future__ import annotations

import asyncio
import logging
import math
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, cast
from urllib.parse import quote, urlencode

import requests
from fastapi import FastAPI, UploadFile
from fastapi.responses import FileResponse
from starlette.middleware.cors import CORSMiddleware

import apps._node_api as app_node_api
import apps.factorio.node_api as factorio_node_api
import apps.minecraft.node_api as minecraft_node_api
import apps.satisfactory.node_api as satisfactory_node_api
import authority_service
import identity
from chat_contracts import CHAT_HISTORY_LIMIT
import config
from _async_utils import run_blocking
from apps._name_files import supports_name_groups
from _file import File_Utils
from _manager import App_Manager, app_scope_from_name
from _security import Access_Control, Power_Level
from _sys import Stats_System
from apps._app import App, AppActivityProviderEntry, ConfigT
from apps._config import (
    AppTitleFont,
    BulkLauncherMetadataDiscovery,
    LauncherMetadataDiscovery,
    LauncherMetadataResolution,
    ModPageDiscovery,
    ModPlacement,
)
from apps._steam import SteamGameServerLoginTokenStatus
from apps._updater import AppUpdateOperationKind
from apps._config_models import FactorioGenerationRevision, NodeFactorioModSettings
from apps.factorio.node_api import (
    NodeFactorioGenerationState,
    NodeFactorioGenerationUpdateRequest,
    NodeFactorioMapExchangeImportRequest,
    NodeFactorioMapExchangeString,
)
from apps.satisfactory.node_api import (
    NodeBlueprintList,
    NodeBlueprintMutationResult,
)
from mod_web_auth import ModWebAuthService, ModWebUser
from node_auth import NodeApiScope
from web_api.network_bandwidth import NetworkBandwidthService

from . import (
    app_game_service,
    app_installer,
    app_operations,
    app_state,
    app_update_service,
    chat_service,
    client_pack,
    map_service,
    mod_service,
    node_service,
    operation_service,
    operations,
    relay,
    storage_service,
    system,
    system_service,
)
from . import (
    mod as mod_contracts,
)
from .app_installer_routes import register_app_installer_routes
from .app_routes import register_app_routes
from .app_state import (
    _ALL_NODE_STATE_TOPICS,
    NodeAppActivityProviderEntry,
    NodeAppEntry,
    NodeAppFootprintSnapshot,
    NodeAppResourcePointSummary,
    NodeAppRuntimeSummary,
    NodeAppStateStreamEvent,
    NodeAppTransitionState,
    NodeStateStreamEvent,
    NodeStateTopic,
    _NodeAppPlayerSnapshot,
)
from .bandwidth_routes import register_bandwidth_routes
from .chat_routes import register_chat_routes
from .console import (
    NodeConsoleActionExecutionResult,
    NodeConsoleActionList,
    NodeConsoleStdoutSnapshot,
)
from .console_routes import register_console_routes
from .core_routes import register_core_routes
from .downloads import NodeDownloadStore
from .map_routes import register_map_routes
from .mod_routes import register_mod_routes
from .node_routes import register_node_management_routes
from .operations_routes import register_operation_routes
from .realtime_service import NodeRealtimeService
from .request_auth import NodeRequestAuth
from .route_contracts import (
    NODE_DISCORD_HEARTBEAT_LATENCY_HEADER,
    NODE_DISCORD_SERVICE_STATE_HEADER,
    PORTAL_NODE_LATENCY_REFRESH_INTERVAL_SECONDS,
    DiscordHealthSnapshot,
    DiscordServiceState,
    high_node_latency,
)
from .settings import (
    NodeSettingList,
    NodeSettingMutationResult,
    NodeSettingsActionResult,
)
from .settings_routes import register_settings_routes
from .profile_routes import register_profile_routes
from .config_routes import register_config_routes
from .configs import NodeConfigService
from .save_routes import register_save_routes
from .saves import NodeSaveService
from .storage_routes import register_storage_routes
from .system_routes import register_system_routes
from .upload import NodeApiRequestBodyLimitMiddleware

if TYPE_CHECKING:
    from _manager import App_Manager
    from apps.factorio.node_api import (
        NodeModDependencyResolutionResult,
        NodeModPortalVersionList,
        NodeModUpdateCheckResult,
    )


_NODE_API_PREFIX = "/api/node"
_NODE_TOKEN_TTL_SECONDS = 15 * 60
_NODE_RESTART_DELAY_SECONDS = 0.25
_APP_PLAYER_COUNT_TIMEOUT_SECONDS = 1.5
_PORTAL_NODE_LATENCY_TIMEOUT_SECONDS = 4.0
_LATENCY_HISTORY_GRACE_SECONDS = 2 * PORTAL_NODE_LATENCY_REFRESH_INTERVAL_SECONDS
_APP_FOOTPRINT_CACHE_TTL_SECONDS = 60.0
_APP_TRANSITION_TTL_SECONDS = 15.0
_NODE_APP_ENTRY_CACHE_TTL_SECONDS = 5.0
_NODE_SYSTEM_SUMMARY_CACHE_TTL_SECONDS = 1.0
_LIVE_APP_RUNTIME_CACHE_TTL_SECONDS = 0.5
_FULL_APP_RUNTIME_CACHE_TTL_SECONDS = 2.0
_LOCAL_APP_RUNTIME_SUBSCRIPTION_INTERVAL_SECONDS = 0.75
_LOCAL_NODE_STATE_SUBSCRIPTION_INTERVAL_SECONDS = 2.0
_NODE_SYSTEM_LOG_MAX_LINES = 500


@dataclass(frozen=True, slots=True)
class PortalNodeLatencyProbe:
    """Portal's current HTTP and Discord latency observations for one node."""

    latency_ms: int | None
    discord_latency_ms: int | None
    discord_service_state: DiscordServiceState | None
    captured_at_epoch_ms: int | None = None
    high_latency_since_epoch_ms: int | None = None


@dataclass(frozen=True, slots=True)
class _PortalNodeLatencyBatch:
    targets: tuple[tuple[str, str], ...]
    refresh_after_seconds: float
    task: asyncio.Task[dict[str, PortalNodeLatencyProbe]]

    def recent_readings(
        self, targets: tuple[tuple[str, str], ...], now: float,
    ) -> Mapping[str, PortalNodeLatencyProbe] | None:
        """Keep history only for unchanged node endpoints and short gaps between samples."""
        if (
            not self.task.done()
            or self.task.cancelled()
            or self.task.exception() is not None
            or now > self.refresh_after_seconds + _LATENCY_HISTORY_GRACE_SECONDS
        ):
            return None
        readings = self.task.result()
        if targets == self.targets:
            return readings
        unchanged = set(self.targets).intersection(targets)
        return {name: readings[name] for name, _ in unchanged if name in readings}


log = logging.getLogger(__name__)
traffic_log = logging.getLogger(config.LOGGER_TRAFFIC)


def _is_executor_shutdown_error(error: BaseException) -> bool:
    return isinstance(
        error, RuntimeError
    ) and "cannot schedule new futures after shutdown" in str(error)


def _steam_login_token_status(app: App) -> SteamGameServerLoginTokenStatus | None:
    try:
        status = app.steam_game_server_login_token_status
    except (OSError, ValueError) as error:
        # A damaged server config must remain accessible for repair through the app listing.
        log.warning("Steam login token status unavailable: app=%s error=%s", app.name, type(error).__name__)
        return None
    return _validated_token_status(status, app=app)


def _validated_token_status(value: object, *, app: App) -> SteamGameServerLoginTokenStatus | None:
    """Reject an adapter returning a raw credential before building a public app entry."""
    if value is None or isinstance(value, SteamGameServerLoginTokenStatus):
        return value
    raise TypeError(
        f"{type(app).__name__}.steam_game_server_login_token_status must return "
        "SteamGameServerLoginTokenStatus or None."
    )


class NodeApiService:
    def __init__(self) -> None:
        self._manager: App_Manager | None = None
        self.bandwidth = NetworkBandwidthService()
        self._downloads = NodeDownloadStore()
        self._discord_health_lock = threading.RLock()
        self._discord_service_state: DiscordServiceState | None = None
        self._discord_health: DiscordHealthSnapshot | None = None
        self._portal_node_latency_lock = threading.Lock()
        self._portal_node_latency_batch: _PortalNodeLatencyBatch | None = None
        self._portal_node_latency_tasks: set[asyncio.Task[dict[str, PortalNodeLatencyProbe]]] = set()
        self._acl: Access_Control | None = None
        self.request_auth: NodeRequestAuth = NodeRequestAuth(
            node_name=lambda: self.node_name,
            http_exception=_http_exception,
            logger=log,
        )
        self._app_footprint_cache: dict[str, NodeAppFootprintSnapshot] = {}
        self._app_state_cache = app_state.NodeAppStateCache(
            app_entry_ttl_seconds=_NODE_APP_ENTRY_CACHE_TTL_SECONDS,
            live_runtime_ttl_seconds=_LIVE_APP_RUNTIME_CACHE_TTL_SECONDS,
            full_runtime_ttl_seconds=_FULL_APP_RUNTIME_CACHE_TTL_SECONDS,
        )
        self.system_monitoring = system_service.NodeSystemMonitoringService(
            node_name=lambda: self.node_name,
            http_exception=_http_exception,
            logger=log,
            summary_cache_ttl_seconds=_NODE_SYSTEM_SUMMARY_CACHE_TTL_SECONDS,
            history_retention_seconds=system.SYSTEM_HISTORY_RETENTION_SECONDS,
            history_interval_seconds=system.SYSTEM_HISTORY_INTERVAL_SECONDS,
            max_log_lines=_NODE_SYSTEM_LOG_MAX_LINES,
        )
        self.node_management = node_service.NodeManagementService(
            node_name=lambda: self.node_name,
            http_exception=_http_exception,
            invalidate_state_caches=lambda: self._invalidate_state_caches(),
            logger=log,
            restart_delay_seconds=_NODE_RESTART_DELAY_SECONDS,
        )
        self._system_history_task: asyncio.Task[None] | None = None
        self.operations = operations.NodeOperationService(
            database_path=config.node_operation_database_path(
                config.MOD_WEB_SERVER.node_name
            )
        )
        self._app_update_operations = app_update_service.NodeAppUpdateOperationService(
            node_name=lambda: self.node_name,
            require_acl=self._require_acl,
            http_exception=_http_exception,
            invalidate_state_caches=lambda app_name: self._invalidate_state_caches(
                app_name=app_name
            ),
            operations=self.operations,
        )
        self._app_mutations = app_state.NodeAppMutationService(
            node_name=lambda: self.node_name,
            require_manager=self._require_manager,
            require_acl=self._require_acl,
            http_exception=_http_exception,
            invalidate_state_caches=lambda app_name: self._invalidate_state_caches(
                app_name=app_name
            ),
            invalidate_mod_inventory=self._invalidate_mod_inventory,
            build_property_entry=self.build_property_entry,
            build_runtime_summary=lambda app: self.build_app_runtime_summary(app),
            build_live_runtime_summary=lambda app: self.build_live_app_runtime_summary(
                app
            ),
            transition_ttl_seconds=_APP_TRANSITION_TTL_SECONDS,
            app_update_operations=self._app_update_operations,
        )
        self._app_state_subscriptions = app_state.NodeAppStateSubscriptionService(
            node_name=lambda: self.node_name,
            is_shutting_down=lambda: self._shutting_down,
            resolve_app=lambda app_name: self._resolve_app(app_name),
            build_live_runtime_summary=lambda app: self.build_live_app_runtime_summary(
                app
            ),
            list_apps=lambda: self.list_apps(),
            build_system_summary=lambda: self.system_monitoring.build_summary(),
            stream_system_summary=NodeRealtimeService.stream_system_summary,
            discord_health=lambda: self._discord_service_health()[1],
            app_runtime_interval_seconds=_LOCAL_APP_RUNTIME_SUBSCRIPTION_INTERVAL_SECONDS,
            node_state_interval_seconds=_LOCAL_NODE_STATE_SUBSCRIPTION_INTERVAL_SECONDS,
        )
        self.chat = chat_service.NodeChatService(
            http_exception=_http_exception,
            history_limit=CHAT_HISTORY_LIMIT,
            build_live_runtime_summary=lambda app: self.build_live_app_runtime_summary(
                app
            ),
            app_runtime_subscriptions=self._app_state_subscriptions,
        )
        self.relay_tts = relay.NodeRelayTTSService(
            node_name=lambda: self.node_name,
            http_exception=_http_exception,
            traffic_logger=traffic_log,
        )
        self._client_packs = client_pack.NodeClientPackService(
            node_name=lambda: self.node_name,
            require_acl=self._require_acl,
            http_exception=_http_exception,
            invalidate_app_state=lambda app_name: self._invalidate_state_caches(
                app_name=app_name
            ),
            invalidate_mod_inventory=self._invalidate_mod_inventory,
        )
        self._app_operations = app_operations.NodeAppOperationsService(
            node_name=lambda: self.node_name,
            require_acl=self._require_acl,
            http_exception=_http_exception,
            runtime_http_exception=self._runtime_http_exception,
            runtime_loop=lambda: self._manager.runtime_loop if self._manager is not None else None,
            traffic_log=traffic_log,
            invalidate_app_state=lambda app_name: self._invalidate_state_caches(app_name=app_name),
        )
        self.realtime = NodeRealtimeService(
            node_name=lambda: self.node_name,
            discord_service_state=lambda: self._discord_service_health()[0],
            discord_heartbeat_latency_ms=self._discord_heartbeat_latency_ms,
            subscriptions=self._app_state_subscriptions,
            list_apps=lambda: self.list_apps(),
            build_live_app_runtime_summary=lambda app: self.build_live_app_runtime_summary(
                app
            ),
            build_system_summary=lambda: self.system_monitoring.build_summary(),
            discord_health=lambda: self._discord_service_health()[1],
            build_console_stdout_snapshot=lambda app, max_lines: self._app_operations.build_console_stdout_snapshot(
                app=app,
                max_lines=max_lines,
            ),
        )
        self._app_installer = app_installer.NodeAppInstallerService(
            node_name=lambda: self.node_name,
            invalidate_state_caches=self._invalidate_state_caches,
            scope_policy=lambda: self._require_manager().app_installer_settings(),
            require_manager=self._require_manager,
            require_acl=self._require_acl,
            require_available=self.node_management.require_app_installer_available,
            operations=self.operations,
        )
        self.app_games = app_game_service.NodeAppGameService(
            node_name=lambda: self.node_name,
            require_acl=self._require_acl,
            http_exception=_http_exception,
            traffic_log=traffic_log,
            invalidate_client_pack_content=self._invalidate_client_pack_content,
            client_pack_lock=self._client_packs._client_pack_lock,
        )
        self._factorio = factorio_node_api.FactorioNodeApiService(
            node_name=lambda: self.node_name,
            invalidate_app_state=lambda app_name: self._invalidate_state_caches(
                app_name=app_name
            ),
            http_exception=_http_exception,
            traffic_log=traffic_log,
        )
        self._satisfactory_blueprints = (
            satisfactory_node_api.SatisfactoryBlueprintService(
                node_name=lambda: self.node_name,
                can_sudo=lambda actor_user_id: (
                    self._acl is not None
                    and self._acl.can(actor_user_id, Power_Level.sudo)
                ),
                require_sudo=lambda actor_user_id: self._require_acl().can(
                    actor_user_id, Power_Level.sudo
                ),
                display_name_for_user=lambda user_id: (
                    identity.Name_Cache().cached_display_name(
                        user_id,
                        f"User {user_id}",
                    )
                ),
                http_exception=_http_exception,
                traffic_log=traffic_log,
            )
        )
        self.saves = NodeSaveService(
            manager=self._require_manager, acl=self._require_acl, operations=self._app_operations,
            invalidate=self._saves_changed,
        )
        self.configs = NodeConfigService(
            node_name=lambda: self.node_name, manager=self._require_manager, acl=self._require_acl,
            invalidate=self._invalidate_client_pack_content,
            client_pack_lock=self._client_packs._client_pack_lock,
        )
        self.storage = storage_service.NodeStorageService(
            runtime_loop=lambda: self._manager.runtime_loop if self._manager is not None else None,
            node_name=lambda: self.node_name,
            http_exception=_http_exception,
            runtime_http_exception=self._runtime_http_exception,
            traffic_log=traffic_log,
        )
        self.maps = map_service.NodeMapService(
            node_name=lambda: self.node_name,
            http_exception=_http_exception,
            logger=log,
        )
        self._mod_service = mod_service.NodeModService(
            node_name=lambda: self.node_name,
            require_acl=self._require_acl,
            build_runtime_summary=lambda app: self.build_cached_app_runtime_summary(
                app
            ),
            invalidate_client_pack_content=self._invalidate_client_pack_content,
            invalidate_mod_inventory=self._invalidate_mod_inventory,
            upload_mod_paths=self._upload_mod_paths_for_mod_service,
            operations=self.operations,
        )
        self.operation_api = operation_service.NodeOperationApiService(
            operations=self.operations,
            policies=(
                operation_service.NodeOperationKindPolicy(
                    kind=operations.NodeOperationKind.APP_INSTALL,
                    kind_label="App install",
                    read_scope=NodeApiScope.APP_MANAGE,
                    cancel_scope=NodeApiScope.APP_MANAGE,
                    required_level=Power_Level.sudo,
                    cancellation_handler=self._cancel_app_install_operation,
                ),
                operation_service.NodeOperationKindPolicy(
                    kind=operations.NodeOperationKind.APP_UPDATE,
                    kind_label="App update",
                    read_scope=NodeApiScope.APP_MANAGE,
                    cancel_scope=NodeApiScope.APP_MANAGE,
                    required_level=Power_Level.sudo,
                    target_scope=operation_service.NodeOperationTargetScope.APP,
                    cancellable_states=frozenset(
                        {operations.NodeOperationState.QUEUED}
                    ),
                    cancellation_handler=self._cancel_app_update_operation,
                ),
                operation_service.NodeOperationKindPolicy(
                    kind=operations.NodeOperationKind.APP_VERIFY,
                    kind_label=AppUpdateOperationKind.VERIFY.display_label,
                    read_scope=NodeApiScope.APP_MANAGE,
                    cancel_scope=NodeApiScope.APP_MANAGE,
                    required_level=Power_Level.sudo,
                    target_scope=operation_service.NodeOperationTargetScope.APP,
                    cancellable_states=frozenset(
                        {operations.NodeOperationState.QUEUED}
                    ),
                    cancellation_handler=self._cancel_app_update_operation,
                ),
                operation_service.NodeOperationKindPolicy(
                    kind=operations.NodeOperationKind.MOD_METADATA_DISCOVERY,
                    kind_label="Mod metadata discovery",
                    read_scope=NodeApiScope.MODS_WRITE,
                    cancel_scope=NodeApiScope.MODS_WRITE,
                    required_level=Power_Level.sudo,
                    target_scope=operation_service.NodeOperationTargetScope.APP,
                    cancellation_handler=self._cancel_bulk_metadata_operation,
                ),
                operation_service.NodeOperationKindPolicy(
                    kind=operations.NodeOperationKind.MOD_METADATA_APPLY,
                    kind_label="Mod metadata apply",
                    read_scope=NodeApiScope.MODS_WRITE,
                    cancel_scope=NodeApiScope.MODS_WRITE,
                    required_level=Power_Level.sudo,
                    target_scope=operation_service.NodeOperationTargetScope.APP,
                    cancellation_handler=self._cancel_bulk_metadata_operation,
                ),
            ),
        )
        self.realtime.set_operation_stream(self.operation_api)
        self._routes_registered = False
        self._shutting_down = False

    @property
    def node_name(self) -> str:
        return config.MOD_WEB_SERVER.node_name

    @property
    def api_base_url(self) -> str:
        return config.MOD_WEB_SERVER.node_api_base_url

    @property
    def app_installer(self) -> app_installer.NodeAppInstallerService:
        """The node-local app installation domain service."""

        return self._app_installer

    async def _cancel_app_install_operation(
        self,
        operation_id: str,
        actor_user_id: int,
    ) -> None:
        """Delegate generic operation cancellation to the installer service."""

        await self._app_installer.cancel_install(
            job_id=operation_id,
            actor_user_id=actor_user_id,
        )

    async def _cancel_app_update_operation(
        self,
        operation_id: str,
        actor_user_id: int,
    ) -> None:
        """Request safe, cooperative cancellation of app updater work."""

        await self._app_update_operations.cancel(
            operation_id=operation_id,
            actor_user_id=actor_user_id,
        )

    async def _cancel_bulk_metadata_operation(
        self,
        operation_id: str,
        actor_user_id: int,
    ) -> None:
        """Delegate generic cancellation to the mod metadata executor."""

        await self._mod_service.cancel_bulk_metadata_operation(
            operation_id=operation_id,
            actor_user_id=actor_user_id,
        )

    def set_manager(self, manager: App_Manager) -> None:
        self._manager = manager
        self.system_monitoring.set_manager(manager)
        self.node_management.set_manager(manager)
        self.chat.set_manager(manager)
        self._invalidate_state_caches()

    def set_discord_service_state(self, state: DiscordServiceState | None) -> None:
        """Record command-service availability without affecting node liveness."""

        with self._discord_health_lock:
            self._discord_service_state = state
            self._discord_health = None

    def set_discord_health(self, health: DiscordHealthSnapshot) -> None:
        """Record a detailed Discord health observation for diagnostic clients."""

        with self._discord_health_lock:
            self._discord_service_state = health.service_state
            self._discord_health = health

    def _discord_service_health(
        self,
    ) -> tuple[DiscordServiceState | None, DiscordHealthSnapshot | None]:
        with self._discord_health_lock:
            return (self._discord_service_state, self._discord_health)

    def _invalidate_state_caches(self, *, app_name: str | None = None) -> None:
        self._app_state_cache.invalidate(app_name)
        self.system_monitoring.invalidate_summary_cache()

    def _saves_changed(self, app: App) -> None:
        self._invalidate_state_caches(app_name=app.name)
        self._invalidate_mod_inventory(app.name)

    def _invalidate_mod_inventory(self, app_name: str) -> None:
        self._mod_service.invalidate_inventory(app_name)

    async def _upload_mod_paths_for_mod_service(
        self,
        *,
        app: App,
        upload_sources: Sequence[app_node_api.NodeModUploadSource],
        actor_user_id: int,
        placement: ModPlacement,
    ) -> mod_contracts.NodeModUploadBatchResult:
        return await self.upload_mod_paths(
            app=app,
            upload_sources=upload_sources,
            actor_user_id=actor_user_id,
            placement=placement,
        )

    def set_acl(self, acl: Access_Control) -> None:
        self._acl = acl
        self.request_auth.set_acl(acl)
        self.node_management.set_acl(acl)

    def set_web_auth(self, web_auth: ModWebAuthService) -> None:
        self.request_auth.set_web_auth(web_auth)

    def begin_shutdown(self) -> None:
        self._shutting_down = True
        with self._portal_node_latency_lock:
            self._portal_node_latency_batch = None
            latency_tasks = tuple(self._portal_node_latency_tasks)
            self._portal_node_latency_tasks.clear()
        for task in latency_tasks:
            loop = task.get_loop()
            if not task.done() and not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(task.cancel)
                except RuntimeError:
                    if not loop.is_closed():
                        raise
        self.maps.close()
        self._downloads.close()
        self.saves.close()
        history_task = self._system_history_task
        self._system_history_task = None
        self._app_mutations.cancel_pending()
        self._app_update_operations.cancel_pending()
        self._app_installer.cancel_pending()
        self._mod_service.cancel_pending()
        self._app_state_subscriptions.close()
        if history_task is not None:
            history_task.cancel()
            try:
                self.system_monitoring.flush_history(force=True)
            except OSError:
                log.exception("Unable to flush node history on shutdown")

    def start_background_tasks(self) -> None:
        self._shutting_down = False
        task = self._system_history_task
        if task is None or task.done():
            self._system_history_task = asyncio.get_running_loop().create_task(
                self._sample_system_history()
            )

    async def _sample_system_history(self) -> None:
        try:
            try:
                await run_blocking(self.system_monitoring.open_storage, Path(".yukibot/monitoring"))
            except (ValueError, OSError):
                log.exception("Node monitoring persistence unavailable: node=%s", self.node_name)
            while not self._shutting_down:
                try:
                    await run_blocking(self.system_monitoring.sample_history)
                except Exception:
                    log.exception("Node history sampling failed: node=%s", self.node_name)
                try:
                    await self.app_installer.cleanup_download_cache()
                    await self._downloads.cleanup()
                    await self.saves.cleanup()
                    await self._mod_service.cleanup_mod_uploads(self._manager.apps.values() if self._manager is not None else ())
                except Exception:
                    log.exception(
                        "Node API periodic cleanup failed: node=%s", self.node_name
                    )
                await asyncio.sleep(system.SYSTEM_HISTORY_INTERVAL_SECONDS)
        except asyncio.CancelledError:
            raise

    def register_routes(self, nicegui_app: FastAPI) -> None:
        if self._routes_registered:
            return

        nicegui_app.add_middleware(
            NodeApiRequestBodyLimitMiddleware,
            max_bytes=config.NODE_API_UPLOAD_MAX_BYTES,
            mod_max_bytes=config.NODE_API_MOD_UPLOAD_MAX_BYTES,
            save_max_bytes=config.NODE_API_SAVE_UPLOAD_MAX_BYTES,
            api_prefix=_NODE_API_PREFIX,
        )
        nicegui_app.add_middleware(
            CORSMiddleware,
            allow_origins=("*",),
            allow_methods=("GET", "POST"),
            allow_headers=("Authorization",),
            expose_headers=(
                "Content-Encoding",
                NODE_DISCORD_HEARTBEAT_LATENCY_HEADER,
                NODE_DISCORD_SERVICE_STATE_HEADER,
            ),
        )

        register_core_routes(
            nicegui_app,
            auth=self.request_auth,
            list_apps=self.list_apps,
            resolve_app=self._resolve_app,
            build_live_app_entry=self.build_live_app_entry,
            build_property_entry=self.build_property_entry,
            node_ping_headers=self._node_ping_headers,
            realtime=self.realtime,
            relay_tts=self.relay_tts,
            api_prefix=_NODE_API_PREFIX,
            traffic_log=traffic_log,
        )

        register_bandwidth_routes(
            nicegui_app,
            auth=self.request_auth,
            service=self.bandwidth,
            api_prefix=_NODE_API_PREFIX,
        )

        register_system_routes(
            nicegui_app,
            auth=self.request_auth,
            monitoring=self.system_monitoring,
            management=self.node_management,
            api_prefix=_NODE_API_PREFIX,
            max_log_lines=_NODE_SYSTEM_LOG_MAX_LINES,
            http_exception=_http_exception,
            traffic_log=traffic_log,
        )

        register_node_management_routes(
            nicegui_app,
            auth=self.request_auth,
            management=self.node_management,
            api_prefix=_NODE_API_PREFIX,
            http_exception=_http_exception,
            traffic_log=traffic_log,
        )

        register_chat_routes(
            nicegui_app,
            auth=self.request_auth,
            resolve_app=self._resolve_app,
            chat=self.chat,
            api_prefix=_NODE_API_PREFIX,
            history_limit=CHAT_HISTORY_LIMIT,
            traffic_log=traffic_log,
        )

        register_app_routes(
            nicegui_app,
            auth=self.request_auth,
            resolve_app=self._resolve_app,
            mod_service=self._mod_service,
            build_cached_runtime_summary=self.build_cached_app_runtime_summary,
            build_process_summary=self.system_monitoring.build_app_process_summary,
            games=self.app_games,
            mutations=self._app_mutations,
            realtime=self.realtime,
            downloads=self._downloads,
            api_prefix=_NODE_API_PREFIX,
            http_exception=_http_exception,
            traffic_log=traffic_log,
        )

        register_app_installer_routes(
            nicegui_app,
            auth=self.request_auth,
            installer=self.app_installer,
            api_prefix=_NODE_API_PREFIX,
            http_exception=_http_exception,
            traffic_log=traffic_log,
        )

        register_operation_routes(
            nicegui_app,
            auth=self.request_auth,
            operation_api=self.operation_api,
            realtime=self.realtime,
            api_prefix=_NODE_API_PREFIX,
            http_exception=_http_exception,
            traffic_log=traffic_log,
        )

        register_map_routes(
            nicegui_app,
            auth=self.request_auth,
            resolve_app=self._resolve_app,
            map_annotation_creator_name=self._map_annotation_creator_name,
            maps=self.maps,
            api_prefix=_NODE_API_PREFIX,
            traffic_log=traffic_log,
        )

        downloads = self._downloads
        register_mod_routes(
            nicegui_app,
            auth=self.request_auth,
            resolve_app=self._resolve_app,
            mod_service=self._mod_service,
            operation_api=self.operation_api,
            client_packs=self._client_packs,
            api_prefix=_NODE_API_PREFIX,
            traffic_log=traffic_log,
            downloads=downloads,
        )

        register_config_routes(
            nicegui_app, auth=self.request_auth, resolve_app=self._resolve_app, configs=self.configs,
            downloads=downloads, api_prefix=_NODE_API_PREFIX,
        )
        register_save_routes(
            nicegui_app, auth=self.request_auth, resolve_app=self._resolve_app, saves=self.saves,
            storage=self.storage, downloads=downloads, api_prefix=_NODE_API_PREFIX,
        )
        register_storage_routes(
            nicegui_app,
            auth=self.request_auth,
            resolve_app=self._resolve_app,
            storage=self.storage,
            factorio=self._factorio,
            blueprints=self._satisfactory_blueprints,
            api_prefix=_NODE_API_PREFIX,
            traffic_log=traffic_log,
            downloads=downloads,
        )

        register_settings_routes(
            nicegui_app,
            auth=self.request_auth,
            resolve_app=self._resolve_app,
            operations=self._app_operations,
            api_prefix=_NODE_API_PREFIX,
            traffic_log=traffic_log,
        )

        register_profile_routes(
            nicegui_app, auth=self.request_auth, resolve_app=self._resolve_app,
            operations=self._app_operations, api_prefix=_NODE_API_PREFIX,
        )

        register_console_routes(
            nicegui_app,
            auth=self.request_auth,
            resolve_app=self._resolve_app,
            operations=self._app_operations,
            realtime=self.realtime,
            api_prefix=_NODE_API_PREFIX,
            http_exception=_http_exception,
            traffic_log=traffic_log,
        )

        @nicegui_app.get(f"{_NODE_API_PREFIX}/{{missing_path:path}}")
        async def _missing_node_api_route(missing_path: str) -> dict[str, object]:
            if self._should_log_missing_route_warning(missing_path):
                log.warning(
                    "Node API route not found: /%s/%s",
                    _NODE_API_PREFIX.strip("/"),
                    missing_path,
                )
            raise _http_exception(
                404,
                f"Unknown node API route: /{_NODE_API_PREFIX.strip('/')}/{missing_path}",
            )

        self._routes_registered = True

    async def list_apps(self) -> tuple[NodeAppEntry, ...]:
        return await self._app_state_cache.list_entries(
            build_entries=lambda: self._build_app_entries(),
            node_name=self.node_name,
        )

    async def _build_app_entries(self) -> tuple[NodeAppEntry, ...]:
        manager = self._manager
        if manager is None:
            if config.ACTIVE_BOT_PROFILE.name is config.BotProfileName.PORTAL:
                return ()
            raise _http_exception(503, "App manager is not available yet.")
        apps = tuple(
            sorted(manager.apps.values(), key=lambda item: item.friendly.casefold())
        )
        pending_entries = await asyncio.gather(
            *(self._build_live_app_entry(app) for app in apps),
            return_exceptions=True,
        )
        entries: list[NodeAppEntry] = []
        for app, entry_or_error in zip(apps, pending_entries, strict=True):
            if manager.apps.get(app.name) is not app:
                continue
            if isinstance(entry_or_error, BaseException):
                raise entry_or_error
            entries.append(entry_or_error)
        return tuple(entries)

    async def build_live_app_entry(self, app: App) -> NodeAppEntry:
        return await self._app_state_cache.app_entry(
            app, build_entry=lambda app: self._build_live_app_entry(app)
        )

    async def _build_live_app_entry(self, app: App) -> NodeAppEntry:
        player_snapshot = await self._app_player_snapshot(app)
        return self.build_app_entry(
            app,
            transition_state=self._app_mutations.transition_state(app.name),
            player_count=None
            if player_snapshot is None
            else player_snapshot.player_count,
            player_capacity=None
            if player_snapshot is None
            else player_snapshot.player_capacity,
            connected_player_names=()
            if player_snapshot is None
            else player_snapshot.connected_player_names,
        )

    def build_property_entry(self, app: App[ConfigT]) -> NodeAppEntry:
        """Read current configuration without polling players or scanning client packs."""
        configs = app.config_files(Power_Level.root, discover=False)
        app_scope = getattr(app, "scope", None)
        relay_notice_player_session = getattr(
            app, "relay_notice_player_session_enabled", None
        )
        relay_notice_player_death = getattr(
            app, "relay_notice_player_death_enabled", None
        )
        relay_notice_progress = getattr(app, "relay_notice_progress_enabled", None)
        relay_advancements_enabled = getattr(app, "relay_advancements_enabled", None)
        rcon_requires_online_players = getattr(
            app, "rcon_requires_online_players_enabled", None
        )
        return NodeAppEntry(
            name=app.name,
            friendly=app.friendly,
            node=self.node_name,
            running=app.check_running(),
            enabled=app.cfg.enabled,
            supports_mods=getattr(app, "mod_catalog", None) is not None,
            client_pack_published_version=app.cfg.client_pack_published_version,
            supports_saves=app.supports_save_files,
            supports_configs=bool(configs.roots),
            supports_settings=app.supports_settings,
            supports_console_actions=bool(
                getattr(app, "supports_console_actions", False)
            ),
            supports_chat=app.supports_chat_relay,
            color_hex=self.app_color_hex(app.manage_embed_color),
            join_address=app.cfg.join_address,
            join_direct_ip_address=app.cfg.join_direct_ip_address,
            scope=app_scope
            if isinstance(app_scope, str)
            else app_scope_from_name(app.name),
            install_profile=app.install_profile,
            config_read_level=configs.lowest_read_level,
            config_write_level=configs.default_write_level,
            save_write_level=app.save_file_write_level,
            resource_points=NodeAppResourcePointSummary.from_profile(app.cfg.resource_points),
            title_font_preset=getattr(
                app.cfg, "title_font_preset", AppTitleFont.AUTO.value
            ),
            notes=getattr(app.cfg, "notes", None),
            lifecycle_notice_started=getattr(app.cfg, "lifecycle_notice_started", True),
            lifecycle_notice_stopped=getattr(app.cfg, "lifecycle_notice_stopped", True),
            lifecycle_notice_crashed=getattr(app.cfg, "lifecycle_notice_crashed", True),
            relay_notice_player_session=relay_notice_player_session,
            relay_notice_player_death=relay_notice_player_death,
            relay_notice_progress=relay_notice_progress,
            relay_notice_progress_label=(
                getattr(app, "relay_progress_notice_term", None)
                if relay_notice_progress is not None
                else None
            ),
            relay_advancements_enabled=relay_advancements_enabled,
            relay_advancement_term=(
                getattr(app, "relay_advancement_term", None)
                if relay_advancements_enabled is not None
                else None
            ),
            factorio_chat_relay_use_shout=(
                getattr(app.cfg, "factorio_chat_relay_use_shout", True)
                if app.scope == "factorio"
                else None
            ),
            rcon_requires_online_players=rcon_requires_online_players,
            steam_game_server_login_token_status=_steam_login_token_status(app),
            activity_providers=self._activity_provider_entries(app.activity_provider_entries),
        )

    def build_app_entry(
        self,
        app: App[ConfigT],
        *,
        transition_state: NodeAppTransitionState | None = None,
        player_count: int | None = None,
        player_capacity: int | None = None,
        connected_player_names: tuple[str, ...] = (),
    ) -> NodeAppEntry:
        update_info = getattr(app, "update_info", None)
        update_status = getattr(app, "update_status", None)
        return replace(
            self.build_property_entry(app),
            transition_state=(
                self._app_mutations.transition_state(app.name)
                if transition_state is None
                else transition_state
            ),
            player_count=player_count,
            player_capacity=player_capacity,
            connected_player_names=connected_player_names,
            supports_blueprints=bool(getattr(app, "supports_blueprints", False)),
            supports_updates=update_info is not None,
            steam_update_supported=app.steam_update_supported,
            supports_sevendays_sandbox_options=bool(
                getattr(app, "supports_sevendays_sandbox_options", False)
            ),
            supports_names=supports_name_groups(app),
            client_pack_content_dirty=app.cfg.client_pack_content_dirty,
            client_pack_next_version=app.next_client_pack_version,
            client_pack_published_changelog=app.cfg.client_pack_published_changelog,
            client_pack_releases=app.client_pack_releases,
            client_pack_kubejs_scripts=self._client_packs.kubejs_scripts(app),
            client_pack_metadata=self._client_packs.metadata(app),
            client_pack_file_previews=self._client_packs.file_previews(app),
            client_pack_automated_changelog=self._client_packs.automated_changelog(app),
            runtime_fault=getattr(app, "runtime_fault", None),
            update_info=update_info,
            update_status=update_status,
            map_url=app.public_map_url,
            supports_map=app.supports_map,
        )

    @staticmethod
    def _activity_provider_entries(
        entries: Sequence[AppActivityProviderEntry],
    ) -> tuple[NodeAppActivityProviderEntry, ...]:
        return tuple(
            NodeAppActivityProviderEntry(
                provider_id=entry.provider_id,
                label=entry.label,
                enabled=entry.enabled,
                current_value=entry.current_value,
                detail_value=entry.detail_value,
            )
            for entry in entries
        )

    @staticmethod
    def minecraft_item_icon_placeholder_svg(item_id: str) -> str:
        return minecraft_node_api.minecraft_item_icon_placeholder_svg(item_id)

    @staticmethod
    def app_color_hex(color: int | None) -> str | None:
        if color is None:
            return None
        if color < 0 or color > 0xFFFFFF:
            raise ValueError(
                f"App colour must be between 0x000000 and 0xFFFFFF, got {color!r}."
            )
        return f"#{color:06X}"

    @staticmethod
    def _app_footprint_paths(app: App[ConfigT]) -> tuple[Path, ...]:
        candidates: list[Path] = [app.directory]
        for optional_path in (
            app.cfg.mods_dir,
            app.cfg.client_mods_dir,
            app.cfg.client_overrides_dir,
            app.cfg.settings_pointer,
            app.cfg.server_log_file,
        ):
            if optional_path is not None:
                candidates.append(optional_path)
        candidates.extend(root.path for root in app.config_file_roots)

        resolved_candidates = sorted(
            {candidate.resolve(strict=False) for candidate in candidates},
            key=lambda path: (len(path.parts), str(path).casefold()),
        )
        included_paths: list[Path] = []
        for candidate in resolved_candidates:
            if any(
                candidate == included or candidate.is_relative_to(included)
                for included in included_paths
            ):
                continue
            included_paths.append(candidate)
        return tuple(included_paths)

    @staticmethod
    def _calculate_app_footprint_size_bytes(paths: tuple[Path, ...]) -> int:
        return sum(File_Utils.pointer_size(path) for path in paths)

    def _app_footprint_size_bytes(self, app: App) -> int:
        paths = self._app_footprint_paths(app)
        now = time.time()
        cached = self._app_footprint_cache.get(app.name)
        if (
            cached is not None
            and cached.paths == paths
            and now - cached.measured_at_seconds < _APP_FOOTPRINT_CACHE_TTL_SECONDS
        ):
            return cached.size_bytes

        size_bytes = self._calculate_app_footprint_size_bytes(paths)
        self._app_footprint_cache[app.name] = NodeAppFootprintSnapshot(
            paths=paths,
            measured_at_seconds=now,
            size_bytes=size_bytes,
        )
        return size_bytes

    async def build_app_runtime_summary(
        self,
        app: App[ConfigT],
        *,
        include_storage: bool = True,
        include_footprint: bool = True,
    ) -> NodeAppRuntimeSummary:
        player_count: int | None = None
        player_capacity: int | None = None
        connected_player_names: tuple[str, ...] = ()
        player_snapshot = await self._app_player_snapshot(app)
        if player_snapshot is not None:
            player_count = player_snapshot.player_count
            player_capacity = player_snapshot.player_capacity
            connected_player_names = player_snapshot.connected_player_names
        transition_state = self._app_mutations.transition_state(app.name)

        storage_percent: int | None = None
        storage_free_bytes: int | None = None
        storage_total_bytes: int | None = None
        footprint_bytes: int | None = None
        activity_providers: tuple[NodeAppActivityProviderEntry, ...] = ()
        if include_storage:
            try:
                system_stats = Stats_System()
                storage_disk = system_stats.disk_snapshot_for_path(
                    app.directory, refresh=True
                )
            except Exception as xcp:
                log.warning(
                    "Node API storage stats failed: node=%s app=%s error=%s",
                    self.node_name,
                    app.name,
                    xcp,
                )
            else:
                if storage_disk is not None:
                    storage_percent = storage_disk.percent
                    storage_free_bytes = storage_disk.free_bytes
                    storage_total_bytes = storage_disk.total_bytes
        if include_footprint and not config.IS_SHUTTINGDOWN and not self._shutting_down:
            try:
                footprint_bytes = await run_blocking(
                    self._app_footprint_size_bytes, app
                )
            except Exception as xcp:
                if not (config.IS_SHUTTINGDOWN and _is_executor_shutdown_error(xcp)):
                    log.warning(
                        "Node API footprint stats failed: node=%s app=%s error=%s",
                        self.node_name,
                        app.name,
                        xcp,
                    )
        try:
            activity_providers = self._activity_provider_entries(await app.activity_provider_entries_with_values())
        except Exception as xcp:
            log.warning(
                "Node API activity provider snapshot failed: node=%s app=%s error=%s",
                self.node_name,
                app.name,
                xcp,
            )

        version = app.version_display
        if version == "none":
            version = None

        return NodeAppRuntimeSummary(
            running=app.check_running(),
            enabled=app.cfg.enabled,
            version=version,
            transition_state=transition_state,
            player_count=player_count,
            player_capacity=player_capacity,
            relay_support=app.chat_relay_support,
            version_source=app.version_source,
            storage_percent=storage_percent,
            storage_free_bytes=storage_free_bytes,
            storage_total_bytes=storage_total_bytes,
            footprint_bytes=footprint_bytes,
            runtime_fault=getattr(app, "runtime_fault", None),
            connected_player_names=connected_player_names,
            activity_providers=activity_providers,
        )

    async def _build_runtime_summary_for_state_cache(
        self,
        app: App,
        *,
        include_storage: bool = True,
        include_footprint: bool = True,
    ) -> NodeAppRuntimeSummary:
        if include_storage and include_footprint:
            return await self.build_app_runtime_summary(app)
        return await self.build_app_runtime_summary(
            app,
            include_storage=include_storage,
            include_footprint=include_footprint,
        )

    async def build_cached_app_runtime_summary(self, app: App) -> NodeAppRuntimeSummary:
        return await self._app_state_cache.full_runtime_summary(
            app,
            build_summary=self._build_runtime_summary_for_state_cache,
        )

    async def build_live_app_runtime_summary(self, app: App) -> NodeAppRuntimeSummary:
        return await self._app_state_cache.live_runtime_summary(
            app,
            build_summary=self._build_runtime_summary_for_state_cache,
        )

    @staticmethod
    def _map_annotation_creator_name(
        app: App, actor_user_id: int, user: ModWebUser | None
    ) -> str | None:
        fallback_username = None if user is None else user.username
        return identity.Name_Cache().discord_fallback_name(
            actor_user_id,
            fallback_username,
            scope=app.scope,
            fallback_display_name=fallback_username,
        )

    def subscribe_local_app_runtime(
        self,
        app_name: str,
        callback: Callable[[NodeAppStateStreamEvent], None],
        *,
        include_update_state: bool = False,
    ) -> Callable[[], None]:
        """Subscribe a local consumer to one app's runtime state updates."""

        return self._app_state_subscriptions.subscribe_app_runtime(
            app_name,
            callback,
            include_update_state=include_update_state,
        )

    def subscribe_local_node_state(
        self,
        callback: Callable[[NodeStateStreamEvent], None],
        *,
        topics: frozenset[NodeStateTopic] = _ALL_NODE_STATE_TOPICS,
    ) -> Callable[[], None]:
        """Subscribe a local consumer to selected node state updates."""

        return self._app_state_subscriptions.subscribe_node_state(
            callback,
            topics=topics,
        )

    def _discord_heartbeat_latency_ms(self) -> int | None:
        if not config.ACTIVE_BOT_PROFILE.name.has_discord_bot:
            return None
        manager = self._manager
        if manager is None or manager.bot is None:
            return None
        latency_seconds = manager.bot.heartbeat_latency
        if not math.isfinite(latency_seconds):
            return None
        return round(latency_seconds * 1000)

    def _node_ping_headers(self) -> dict[str, str]:
        """Return non-sensitive node liveness metadata for the public ping route."""

        headers: dict[str, str] = {}
        discord_service_state, _ = self._discord_service_health()
        if discord_service_state is not None:
            headers[NODE_DISCORD_SERVICE_STATE_HEADER] = discord_service_state.value
        discord_latency_ms = self._discord_heartbeat_latency_ms()
        if discord_latency_ms is not None:
            headers[NODE_DISCORD_HEARTBEAT_LATENCY_HEADER] = str(discord_latency_ms)
        return headers

    async def portal_node_latency_probes_async(
        self,
    ) -> dict[str, PortalNodeLatencyProbe]:
        """Share one probe batch per refresh interval across dashboard callers."""

        if config.ACTIVE_BOT_PROFILE.name is not config.BotProfileName.PORTAL:
            return {}
        targets = await run_blocking(self._portal_node_latency_targets)
        loop = asyncio.get_running_loop()
        refresh_task: asyncio.Task[dict[str, PortalNodeLatencyProbe]] | None = None
        with self._portal_node_latency_lock:
            if self._shutting_down:
                return {}
            batch = self._portal_node_latency_batch
            now = time.monotonic()
            previous = batch.recent_readings(targets, now) if batch else None
            if batch is not None and batch.targets == targets:
                if previous is not None and now < batch.refresh_after_seconds:
                    return dict(previous)
                if not batch.task.done() and batch.task.get_loop() is loop:
                    refresh_task = batch.task
            if refresh_task is None:
                refresh_task = loop.create_task(
                    self._measure_portal_node_latencies(targets, previous=previous),
                    name="portal-node-latencies",
                )
                self._portal_node_latency_tasks.add(refresh_task)
                refresh_task.add_done_callback(self._discard_portal_node_latency_task)
                self._portal_node_latency_batch = _PortalNodeLatencyBatch(
                    targets=targets,
                    refresh_after_seconds=now + PORTAL_NODE_LATENCY_REFRESH_INTERVAL_SECONDS,
                    task=refresh_task,
                )
        return dict(await asyncio.shield(refresh_task))

    def _discard_portal_node_latency_task(self, task: asyncio.Task[dict[str, PortalNodeLatencyProbe]]) -> None:
        with self._portal_node_latency_lock:
            self._portal_node_latency_tasks.discard(task)

    async def _measure_portal_node_latencies(
        self, targets: tuple[tuple[str, str], ...], *, previous: Mapping[str, PortalNodeLatencyProbe] | None,
    ) -> dict[str, PortalNodeLatencyProbe]:
        measurements = await asyncio.gather(
            *(
                run_blocking(self._measure_node_latency_probe, ping_url)
                for _, ping_url in targets
            )
        )
        readings: dict[str, PortalNodeLatencyProbe] = {}
        for (name, _), probe in zip(targets, measurements, strict=True):
            if high_node_latency(probe.latency_ms):
                prior = previous.get(name) if previous else None
                since = prior.high_latency_since_epoch_ms if prior else None
                probe = replace(
                    probe, high_latency_since_epoch_ms=since if since is not None else probe.captured_at_epoch_ms,
                )
            readings[name] = probe
        return readings

    async def portal_node_latencies_async(self) -> dict[str, int | None]:
        probes = await self.portal_node_latency_probes_async()
        return {node_name: probe.latency_ms for node_name, probe in probes.items()}

    @staticmethod
    def _portal_node_latency_targets() -> tuple[tuple[str, str], ...]:
        targets: dict[str, tuple[str, str]] = {}
        for snapshot in authority_service.load_known_bot_snapshots():
            profile = snapshot.profile.bot_profile
            if profile is None or not profile.has_discord_bot:
                continue
            mod_web = snapshot.features.mod_web
            if mod_web is None:
                continue
            node_name = mod_web.node_name
            targets.setdefault(
                node_name.casefold(),
                (node_name, f"{mod_web.node_api_base_url.rstrip('/')}/ping"),
            )
        return tuple(targets.values())

    @staticmethod
    def _measure_node_latency_probe(ping_url: str) -> PortalNodeLatencyProbe:
        started_at = time.perf_counter()
        response: requests.Response | None = None
        try:
            response = requests.get(
                ping_url, timeout=_PORTAL_NODE_LATENCY_TIMEOUT_SECONDS, stream=True,
            )
            response.raise_for_status()
            response_headers = response.headers
        except requests.RequestException:
            return PortalNodeLatencyProbe(
                latency_ms=None,
                discord_latency_ms=None,
                discord_service_state=None,
                captured_at_epoch_ms=round(time.time() * 1000),
            )
        finally:
            if response is not None:
                response.close()
        raw_discord_service_state = response_headers.get(
            NODE_DISCORD_SERVICE_STATE_HEADER
        )
        try:
            discord_service_state = (
                DiscordServiceState(raw_discord_service_state)
                if raw_discord_service_state is not None
                else None
            )
        except ValueError:
            discord_service_state = None
        raw_discord_latency_ms = response_headers.get(
            NODE_DISCORD_HEARTBEAT_LATENCY_HEADER
        )
        try:
            discord_latency_ms = (
                int(raw_discord_latency_ms)
                if raw_discord_latency_ms is not None
                else None
            )
        except ValueError:
            discord_latency_ms = None
        if discord_latency_ms is not None and discord_latency_ms < 0:
            discord_latency_ms = None
        return PortalNodeLatencyProbe(
            latency_ms=max(1, round((time.perf_counter() - started_at) * 1000)),
            discord_latency_ms=discord_latency_ms,
            discord_service_state=discord_service_state,
            captured_at_epoch_ms=round(time.time() * 1000),
        )

    async def _app_player_snapshot(self, app: App) -> _NodeAppPlayerSnapshot | None:
        if not app.check_running():
            return None
        try:
            count_snapshot: tuple[int, int] | None = await asyncio.wait_for(
                app.player_count(), timeout=_APP_PLAYER_COUNT_TIMEOUT_SECONDS
            )
        except asyncio.TimeoutError:
            log.debug(
                "Node API player count timed out: node=%s app=%s",
                self.node_name,
                app.name,
            )
        except Exception as xcp:
            log.warning(
                "Node API player count failed: node=%s app=%s error=%s",
                self.node_name,
                app.name,
                xcp,
            )
        else:
            if count_snapshot is None:
                return None
            player_count, player_capacity = count_snapshot
            connected_player_names: tuple[str, ...] = ()
            raw_connected_player_names_reader = getattr(
                app, "connected_player_names", None
            )
            if callable(raw_connected_player_names_reader):
                connected_player_names_reader: Callable[[], tuple[str, ...]] = cast(
                    Callable[[], tuple[str, ...]],
                    raw_connected_player_names_reader,
                )
                try:
                    connected_player_names = connected_player_names_reader()
                except Exception as xcp:
                    log.warning(
                        "Node API connected player names failed: node=%s app=%s error=%s",
                        self.node_name,
                        app.name,
                        xcp,
                    )
            return _NodeAppPlayerSnapshot(
                player_count=player_count,
                player_capacity=player_capacity,
                connected_player_names=connected_player_names,
            )
        return None

    async def mutate_app(
        self,
        *,
        app: App,
        mutation: app_state.NodeAppMutationRequest,
        actor_user_id: int,
    ) -> app_state.NodeAppMutationResult:
        return await self._app_mutations.mutate(
            app=app,
            mutation=mutation,
            actor_user_id=actor_user_id,
        )

    async def build_mod_download_response(
        self,
        *,
        app: App,
        request: mod_contracts.NodeDownloadRequest,
    ) -> FileResponse:
        return await self._client_packs.build_mod_download_response(
            app=app,
            request=request,
        )

    async def start_bulk_metadata_discovery(
        self,
        *,
        app: App,
        discovery_request: mod_contracts.NodeBulkLauncherMetadataRequest,
        actor_user_id: int,
    ) -> operations.NodeOperationRecord:
        return await self._mod_service.start_bulk_metadata_discovery(
            app=app,
            discovery_request=discovery_request,
            actor_user_id=actor_user_id,
        )

    async def start_bulk_metadata_apply(
        self,
        *,
        app: App,
        apply_request: mod_contracts.NodeBulkLauncherMetadataApplyRequest,
        actor_user_id: int,
    ) -> operations.NodeOperationRecord:
        return await self._mod_service.start_bulk_metadata_apply(
            app=app,
            apply_request=apply_request,
            actor_user_id=actor_user_id,
        )

    async def bulk_metadata_discovery_result(
        self,
        *,
        app: App,
        operation_id: str,
        actor_user_id: int,
    ) -> BulkLauncherMetadataDiscovery:
        return await self._mod_service.bulk_metadata_discovery_result(
            app=app,
            operation_id=operation_id,
            actor_user_id=actor_user_id,
        )

    async def bulk_metadata_apply_result(
        self,
        *,
        app: App,
        operation_id: str,
        actor_user_id: int,
    ) -> mod_contracts.NodeBulkLauncherMetadataApplyResult:
        return await self._mod_service.bulk_metadata_apply_result(
            app=app,
            operation_id=operation_id,
            actor_user_id=actor_user_id,
        )

    async def build_mod_list(self, app: App) -> mod_contracts.NodeModList:
        return await self._mod_service.build_mod_list(app)

    async def upload_mod_file(
        self,
        *,
        app: App,
        upload: UploadFile,
        upload_name: str | None,
        actor_user_id: int,
        placement: ModPlacement = ModPlacement.SERVER_ENABLED,
    ) -> mod_contracts.NodeModUploadResult:
        return await self._mod_service.upload_mod_file(
            app=app,
            upload=upload,
            upload_name=upload_name,
            actor_user_id=actor_user_id,
            placement=placement,
        )

    async def upload_mod_files(
        self,
        *,
        app: App,
        uploads: Sequence[UploadFile],
        upload_names: Sequence[str] | None,
        actor_user_id: int,
        placement: ModPlacement = ModPlacement.SERVER_ENABLED,
    ) -> mod_contracts.NodeModUploadBatchResult:
        return await self._mod_service.upload_mod_files(
            app=app,
            uploads=uploads,
            upload_names=upload_names,
            actor_user_id=actor_user_id,
            placement=placement,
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
        return await self._mod_service.upload_mod_path(
            app=app,
            source_path=source_path,
            upload_name=upload_name,
            actor_user_id=actor_user_id,
            placement=placement,
        )

    async def install_mod_from_link(
        self,
        *,
        app: App,
        url: str,
        actor_user_id: int,
        selected_mod_ids: Sequence[str] | None = None,
        version: str | None = None,
    ) -> mod_contracts.NodeModUploadBatchResult:
        return await self._mod_service.install_mod_from_link(
            app=app,
            url=url,
            actor_user_id=actor_user_id,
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
        return await self._mod_service.resolve_mod_link_dependencies(
            app=app, url=url, version=version
        )

    async def list_mod_link_versions(
        self, *, app: App, url: str
    ) -> NodeModPortalVersionList:
        return await self._mod_service.list_mod_link_versions(app=app, url=url)

    async def list_installed_mod_versions(
        self, *, app: App, mod_name: str
    ) -> NodeModPortalVersionList:
        return await self._mod_service.list_installed_mod_versions(
            app=app, mod_name=mod_name
        )

    async def check_mod_update(
        self,
        *,
        app: App,
        mod_name: str,
        version: str | None = None,
    ) -> NodeModUpdateCheckResult:
        return await self._mod_service.check_mod_update(
            app=app, mod_name=mod_name, version=version
        )

    async def update_mod(
        self,
        *,
        app: App,
        mod_name: str,
        actor_user_id: int,
        version: str | None = None,
    ) -> mod_contracts.NodeModUploadBatchResult:
        return await self._mod_service.update_mod(
            app=app,
            mod_name=mod_name,
            actor_user_id=actor_user_id,
            version=version,
        )

    async def mutate_mod(
        self,
        *,
        app: App,
        mod_name: str,
        action: mod_contracts.NodeModMutationAction,
        actor_user_id: int,
    ) -> mod_contracts.NodeModMutationResult:
        return await self._mod_service.mutate_mod(
            app=app,
            mod_name=mod_name,
            action=action,
            actor_user_id=actor_user_id,
        )

    async def find_mod_pages(
        self,
        *,
        app: App,
        mod_name: str,
        resolve_request: mod_contracts.NodeModPageResolveRequest,
        actor_user_id: int,
    ) -> ModPageDiscovery:
        return await self._mod_service.find_mod_pages(
            app=app,
            mod_name=mod_name,
            resolve_request=resolve_request,
            actor_user_id=actor_user_id,
        )

    async def resolve_mod_launcher_metadata(
        self,
        *,
        app: App,
        mod_name: str,
        resolve_request: mod_contracts.NodeModMetadataResolveRequest,
        actor_user_id: int,
    ) -> LauncherMetadataDiscovery:
        return await self._mod_service.resolve_mod_launcher_metadata(
            app=app,
            mod_name=mod_name,
            resolve_request=resolve_request,
            actor_user_id=actor_user_id,
        )

    async def fetch_mod_launcher_metadata(
        self,
        *,
        app: App,
        mod_name: str,
        fetch_request: mod_contracts.NodeModMetadataFetchRequest,
        actor_user_id: int,
    ) -> LauncherMetadataResolution:
        return await self._mod_service.fetch_mod_launcher_metadata(
            app=app,
            mod_name=mod_name,
            fetch_request=fetch_request,
            actor_user_id=actor_user_id,
        )

    async def update_mod_properties(
        self,
        *,
        app: App,
        mod_name: str,
        update: mod_contracts.NodeModPropertiesUpdateRequest,
        actor_user_id: int,
    ) -> mod_contracts.NodeModMutationResult:
        async with self._client_packs._client_pack_lock(app.name):
            return await self._mod_service.update_mod_properties(
                app=app,
                mod_name=mod_name,
                update=update,
                actor_user_id=actor_user_id,
            )

    async def update_mod_notes(
        self,
        *,
        app: App,
        mod_name: str,
        notes: str | None,
        actor_user_id: int,
    ) -> mod_contracts.NodeModMutationResult:
        return await self._mod_service.update_mod_notes(
            app=app,
            mod_name=mod_name,
            notes=notes,
            actor_user_id=actor_user_id,
        )

    async def upload_mod_paths(
        self,
        *,
        app: App,
        upload_sources: Sequence[app_node_api.NodeModUploadSource],
        actor_user_id: int,
        placement: ModPlacement = ModPlacement.SERVER_ENABLED,
    ) -> mod_contracts.NodeModUploadBatchResult:
        return await self._mod_service.upload_mod_paths(
            app=app,
            upload_sources=upload_sources,
            actor_user_id=actor_user_id,
            placement=placement,
        )

    def factorio_generation_state(self, *, app: App) -> NodeFactorioGenerationState:
        return self._factorio.generation_state(app=app)

    def update_factorio_generation(
        self,
        *,
        app: App,
        update: NodeFactorioGenerationUpdateRequest,
    ) -> NodeFactorioGenerationState:
        return self._factorio.update_generation(app=app, update=update)

    async def import_factorio_map_exchange_string(
        self,
        *,
        app: App,
        import_request: NodeFactorioMapExchangeImportRequest,
    ) -> NodeFactorioGenerationState:
        return await self._factorio.import_map_exchange_string(
            app=app, import_request=import_request
        )

    async def sync_factorio_generation_from_running_world(
        self, *, app: App, revision: FactorioGenerationRevision,
    ) -> NodeFactorioGenerationState:
        return await self._factorio.sync_generation_from_running_world(app=app, revision=revision)

    async def export_factorio_map_exchange_string(
        self, *, app: App
    ) -> NodeFactorioMapExchangeString:
        return await self._factorio.export_map_exchange_string(app=app)

    def factorio_mod_settings_state(self, *, app: App) -> NodeFactorioModSettings:
        return self._factorio.mod_settings_state(app=app)

    def build_factorio_mod_settings_download_response(
        self, *, app: App
    ) -> FileResponse:
        return self._factorio.mod_settings_download_response(app=app)

    async def upload_factorio_mod_settings(
        self,
        *,
        app: App,
        upload: UploadFile,
        upload_name: str,
        actor_user_id: int,
    ) -> NodeFactorioModSettings:
        del actor_user_id
        return await self._factorio.upload_mod_settings(
            app=app,
            upload=upload,
            upload_name=upload_name,
        )

    def delete_factorio_mod_settings(self, *, app: App) -> NodeFactorioModSettings:
        return self._factorio.delete_mod_settings(app=app)

    def _invalidate_client_pack_content(self, app: App) -> None:
        try:
            app.invalidate_client_pack_content()
        finally:
            self._invalidate_state_caches(app_name=app.name)

    @staticmethod
    def _runtime_http_exception(
        *, app: App, action: str, error: RuntimeError
    ) -> Exception:
        detail = str(error)
        if detail == f"{app.friendly} is not running.":
            return _http_exception(409, detail)
        if detail.endswith("API is unavailable.") or detail.endswith(
            "save API is unavailable."
        ):
            return _http_exception(503, f"{action} failed: {detail}")
        return _http_exception(409, detail)

    def build_blueprint_list(
        self, app: App, *, actor_user_id: int
    ) -> NodeBlueprintList:
        return self._satisfactory_blueprints.build_list(
            app=app, actor_user_id=actor_user_id
        )

    def build_empty_blueprint_list(self, app: App) -> NodeBlueprintList:
        return self._satisfactory_blueprints.build_empty_list(app=app)

    async def upload_blueprint_files(
        self,
        *,
        app: App,
        session_name: str,
        uploads: list[UploadFile],
        actor_user_id: int,
    ) -> NodeBlueprintMutationResult:
        return await self._satisfactory_blueprints.upload_files(
            app=app,
            session_name=session_name,
            uploads=uploads,
            actor_user_id=actor_user_id,
        )

    def upload_blueprint_path(
        self,
        *,
        app: App,
        session_name: str,
        source_path: Path,
        upload_name: str,
        actor_user_id: int,
        config_source_path: Path | None = None,
        config_upload_name: str | None = None,
    ) -> NodeBlueprintMutationResult:
        return self._satisfactory_blueprints.upload_path(
            app=app,
            session_name=session_name,
            source_path=source_path,
            upload_name=upload_name,
            actor_user_id=actor_user_id,
            config_source_path=config_source_path,
            config_upload_name=config_upload_name,
        )

    def delete_blueprint_file(
        self,
        *,
        app: App,
        blueprint_id: str,
        actor_user_id: int,
    ) -> NodeBlueprintMutationResult:
        return self._satisfactory_blueprints.delete_file(
            app=app,
            blueprint_id=blueprint_id,
            actor_user_id=actor_user_id,
        )

    def build_setting_list(self, *, app: App, actor_user_id: int) -> NodeSettingList:
        return self._app_operations.build_setting_list(
            app=app, actor_user_id=actor_user_id
        )

    async def update_setting(
        self,
        *,
        app: App,
        setting_key: str,
        value: str,
        actor_user_id: int,
    ) -> NodeSettingMutationResult:
        return await self._app_operations.update_setting(
            app=app,
            setting_key=setting_key,
            value=value,
            actor_user_id=actor_user_id,
        )

    async def save_settings(
        self, *, app: App, actor_user_id: int
    ) -> NodeSettingsActionResult:
        return await self._app_operations.save_settings(
            app=app, actor_user_id=actor_user_id
        )

    async def reload_settings(
        self, *, app: App, actor_user_id: int
    ) -> NodeSettingsActionResult:
        return await self._app_operations.reload_settings(
            app=app, actor_user_id=actor_user_id
        )

    def build_console_action_list(
        self, *, app: App, actor_user_id: int
    ) -> NodeConsoleActionList:
        return self._app_operations.build_console_action_list(
            app=app, actor_user_id=actor_user_id
        )

    async def read_console_stdout(
        self,
        *,
        app: App,
        actor_user_id: int,
        max_lines: int = 200,
    ) -> NodeConsoleStdoutSnapshot:
        return await self._app_operations.read_console_stdout(
            app=app,
            actor_user_id=actor_user_id,
            max_lines=max_lines,
        )

    def build_console_stdout_snapshot(
        self,
        *,
        app: App,
        max_lines: int = 200,
    ) -> NodeConsoleStdoutSnapshot:
        return self._app_operations.build_console_stdout_snapshot(
            app=app, max_lines=max_lines
        )

    async def execute_console_action(
        self,
        *,
        app: App,
        action_key: str,
        raw_value: str | None,
        actor_user_id: int,
    ) -> NodeConsoleActionExecutionResult:
        return await self._app_operations.execute_console_action(
            app=app,
            action_key=action_key,
            raw_value=raw_value,
            actor_user_id=actor_user_id,
        )

    async def update_client_pack_config(
        self,
        *,
        app: App,
        update: mod_contracts.NodeClientPackConfigUpdateRequest,
        actor_user_id: int,
    ) -> dict[str, object]:
        return await self._client_packs.update_config(
            app=app,
            update=update,
            actor_user_id=actor_user_id,
        )

    async def publish_client_pack_config(
        self,
        *,
        app: App,
        update: mod_contracts.NodeClientPackPublishRequest,
        actor_user_id: int,
    ) -> dict[str, object]:
        return await self._client_packs.publish_config(
            app=app,
            update=update,
            actor_user_id=actor_user_id,
        )

    def apps_url(self, *, subject: str = "web", base_url: str | None = None) -> str:
        del subject
        return f"{self._base_url(base_url)}/apps"

    def ping_url(self, *, base_url: str | None = None) -> str:
        return f"{self._base_url(base_url)}/ping"

    def presence_stream_url(self, *, base_url: str | None = None) -> str:
        return f"{self._base_url(base_url)}/presence/stream"

    def map_api_url(
        self, app_name: str, *, subject: str = "web", base_url: str | None = None
    ) -> str:
        del subject
        return f"{self._base_url(base_url)}/apps/{quote(app_name, safe='')}/map"

    def list_mods_url(
        self, app_name: str, *, subject: str = "web", base_url: str | None = None
    ) -> str:
        del subject
        return f"{self._base_url(base_url)}/apps/{quote(app_name, safe='')}/mods"

    def mod_download_url(
        self,
        app_name: str,
        *,
        enabled_only: bool,
        subject: str = "web",
        base_url: str | None = None,
    ) -> str:
        del subject
        query: dict[str, str] = {"enabled_only": str(enabled_only).lower()}
        return f"{self._base_url(base_url)}/apps/{quote(app_name, safe='')}/mods/download?{urlencode(query)}"

    def mod_download_form(
        self, app_name: str, *, subject: str = "web", base_url: str | None = None
    ) -> mod_contracts.NodeModDownloadForm:
        token: str | None = self.issue_access_token(
            subject=subject,
            app_name=app_name,
            scopes=(NodeApiScope.MODS_DOWNLOAD,),
        )
        return mod_contracts.NodeModDownloadForm(
            action_url=f"{self._base_url(base_url)}/apps/{quote(app_name, safe='')}/mods/download",
            access_token=token,
        )

    def single_mod_download_url(
        self,
        app_name: str,
        mod_name: str,
        *,
        subject: str = "web",
        base_url: str | None = None,
    ) -> str:
        del subject
        return f"{self._base_url(base_url)}/apps/{quote(app_name, safe='')}/mods/{quote(mod_name, safe='')}/download"

    def list_configs_url(
        self, app_name: str, *, subject: str = "web", base_url: str | None = None
    ) -> str:
        del subject
        return f"{self._base_url(base_url)}/apps/{quote(app_name, safe='')}/configs/catalogue"

    def config_file_url(
        self,
        app_name: str,
        config_id: str,
        *,
        subject: str = "web",
        base_url: str | None = None,
    ) -> str:
        del subject
        return f"{self._base_url(base_url)}/apps/{quote(app_name, safe='')}/configs/file?{urlencode({'file_id': config_id})}"

    def config_root_download_url(
        self,
        app_name: str,
        root_id: str,
        *,
        subject: str = "web",
        base_url: str | None = None,
    ) -> str:
        del subject
        return f"{self._base_url(base_url)}/apps/{quote(app_name, safe='')}/configs/download?{urlencode({'root_id': root_id})}"

    def list_saves_url(
        self, app_name: str, *, subject: str = "web", base_url: str | None = None
    ) -> str:
        del subject
        return f"{self._base_url(base_url)}/apps/{quote(app_name, safe='')}/saves"

    def save_download_url(
        self,
        app_name: str,
        save_id: str,
        *,
        subject: str = "web",
        base_url: str | None = None,
    ) -> str:
        del subject
        return f"{self._base_url(base_url)}/apps/{quote(app_name, safe='')}/saves/{quote(save_id, safe='/')}/download"

    def list_settings_url(
        self, app_name: str, *, subject: str = "web", base_url: str | None = None
    ) -> str:
        del subject
        return f"{self._base_url(base_url)}/apps/{quote(app_name, safe='')}/settings"

    def setting_url(
        self,
        app_name: str,
        setting_key: str,
        *,
        subject: str = "web",
        writable: bool = False,
        base_url: str | None = None,
    ) -> str:
        del subject, writable
        return f"{self._base_url(base_url)}/apps/{quote(app_name, safe='')}/settings/{quote(setting_key, safe='')}"

    def issue_access_token(
        self,
        *,
        subject: str,
        app_name: str | None,
        scopes: tuple[NodeApiScope, ...],
        ttl_seconds: int = _NODE_TOKEN_TTL_SECONDS,
    ) -> str | None:
        return self.request_auth.issue_access_token(
            subject=subject,
            app_name=app_name,
            scopes=scopes,
            ttl_seconds=ttl_seconds,
        )

    def _resolve_app(self, app_name: str) -> App:
        manager = self._require_manager()
        try:
            log.debug(
                "Node API resolving app: node=%s app=%s", self.node_name, app_name
            )
            return manager.get(app_name)
        except Exception as xcp:
            log.warning(
                "Node API app not found: node=%s app=%s", self.node_name, app_name
            )
            raise _http_exception(404, f"Unknown app: {app_name}") from xcp

    def _should_log_missing_route_warning(self, missing_path: str) -> bool:
        app_name = self._missing_route_app_name(missing_path)
        if app_name is None or self._manager is None:
            return True
        app = self._manager.apps.get(app_name)
        if app is None:
            return True
        return app.check_running()

    @staticmethod
    def _missing_route_app_name(missing_path: str) -> str | None:
        parts = tuple(part for part in missing_path.split("/") if part)
        if len(parts) < 2 or parts[0] != "apps":
            return None
        return parts[1]

    def _require_manager(self) -> App_Manager:
        if self._manager is None:
            raise _http_exception(503, "App manager is not available yet.")
        return self._manager

    def _require_acl(self) -> Access_Control:
        if self._acl is None:
            raise _http_exception(503, "Mod web permissions are not available.")
        return self._acl

    def _running_blocker_name(self, app: App) -> str | None:
        manager = self._require_manager()
        blocker = manager.start_blocker(app, include_current_activity=False)
        friendly_name = blocker.blocking_app_friendly if blocker is not None else None
        if (
            blocker is None
            or not isinstance(friendly_name, str)
            or not friendly_name.strip()
        ):
            return None
        return friendly_name

    def _base_url(self, base_url: str | None) -> str:
        return (base_url or self.api_base_url).rstrip("/")


def _http_exception(status_code: int, detail: str | list[dict[str, object]]) -> Exception:
    from fastapi import HTTPException

    return HTTPException(status_code=status_code, detail=detail)
