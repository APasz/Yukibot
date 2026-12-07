from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, overload

from mirror_service import MirrorService
from node_api.app_installer import NodeAppInstallStatus
from node_api.app_state import NodeAppMutationAction, NodeAppMutationRequest

from apps._config import KnownModPageProvider, ModPageLink, known_mod_page_provider_for_url
from apps._mod_catalog import ModSourceKind
from apps._names import NameGroup

from .backend import ModWebDashboardBackend
from .constants import _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS
from .nicegui_protocols import AsyncRefresh, ModWebFastApiApp, ModWebRouteUi, WebChatRelayPublisher
from .node_transport import NodeHttpTransport
from .page_data import AppPageModelBuilder
from .runtime_imports import (
    Access_Control,
    App_Manager,
    Awaitable,
    BadgeTone,
    BulkLauncherMetadataDiscovery,
    Callable,
    Checkbox,
    GatewayBot,
    Html,
    Label,
    Literal,
    ManagedApp,
    Mapping,
    ModWebAuthService,
    ModWebUser,
    NodeApiService,
    NodeApiScope,
    NodeAppEntry,
    NodeAppInstallerSettingsMutationResult,
    NodeAppInstallerSettingsState,
    NodeAppMutationResult,
    NodeAppRuntimeSummary,
    NodeAppStateStreamEvent,
    NodeBlueprintList,
    NodeBlueprintMutationResult,
    NodeBulkLauncherMetadataApplyResult,
    NodeCapacityMutationResult,
    NodeConfigContent,
    NodeConfigList,
    NodeConfigMutationResult,
    NodeConsoleActionExecutionResult,
    NodeConsoleActionList,
    NodeConsoleStdoutSnapshot,
    NodeDiskManagementState,
    NodeDiskSettingsMutationResult,
    NodeDiscordSettingsMutationResult,
    NodeFactorioGenerationState,
    NodeFactorioMapExchangeString,
    NodeFactorioModSettings,
    NodeFontSourceSettingsMutationResult,
    NodeMinecraftRecipeMutationResult,
    NodeModDependencyResolutionResult,
    NodeModEntry,
    NodeModList,
    NodeModMutationResult,
    NodeModPortalVersionList,
    NodeModUpdateCheckResult,
    NodeModUploadBatchResult,
    NodeOperationView,
    NodeSaveBatchMutationResult,
    NodeRestartScheduleState,
    NodeRestartState,
    NodeSaveList,
    NodeSaveMutationResult,
    NodeSettingList,
    NodeSettingMutationResult,
    NodeSettingsActionResult,
    NodeStateStreamEvent,
    NodeSystemAction,
    NodeSystemActionResult,
    NodeSystemCapabilities,
    NodeSystemHistory,
    NodeSystemLogCatalog,
    NodeSystemLogTail,
    NodeSystemSummary,
    Path,
    Power_Level,
    RedirectResponse,
    Request,
    RestartTarget,
    StarletteResponse,
    Tooltip,
    aiohttp,
    cast,
    config,
    requests,
    threading,
)
from .stream_broker import (
    ConsoleStreamKey,
    RemoteAppStreamKey,
    RemoteChatStreamKey,
    RemoteNodeStreamKey,
    RemoteOperationStreamKey,
    SharedAsyncStreamBroker,
)
from .operation_stream import ModWebNodeOperationSnapshot
from .remote_node_monitor import RemoteNodeMonitor, RemoteNodeMonitorSnapshot
from .types import (
    ModWebConsoleStdoutUpdate,
    ModWebAppLink,
    ModWebAppTabDefinition,
    ModWebBasePageModel,
    ModWebDirectUploadTarget,
    ModWebHomeNodeSummary,
    ModWebMinecraftItemRegistrySummary,
    ModWebMinecraftRecipeBookSummary,
    ModWebModSortOrder,
    ModWebNodeAppSection,
    ModWebNodeLink,
    ModWebNodeStatus,
    ModWebOverviewPageModel,
    ModWebPageModel,
    ModWebSearchOption,
    ModWebSevenDaysSandboxOptionsSummary,
    ModWebTitleStat,
    RemoteChatBrokerEvent,
    _ModWebBadgeSpec,
    _ModWebChatSurfaceConfig,
    _ModWebKillControlState,
    _ModWebModUpdateBatchResult,
    _ModWebModUpdateCacheEntry,
    _ModWebModUpdateCacheKey,
    _ModWebStartStopControlState,
    _ModWebStatusPageConfig,
)
from .utils import _http_exception

if TYPE_CHECKING:
    from nicegui.element import Element
    from nicegui.elements.dialog import Dialog


class _AppMutationHandler(Protocol):
    async def __call__(
        self,
        *,
        model: ModWebBasePageModel,
        mutation: NodeAppMutationRequest,
        user: ModWebUser,
        timeout_seconds: float = _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
    ) -> NodeAppMutationResult: ...


class ModWebServiceSupport:
    _backend: ModWebDashboardBackend = cast(ModWebDashboardBackend, cast(object, None))
    _mirrors: MirrorService | None = None
    _startup_signal: threading.Event = cast(threading.Event, cast(object, None))
    _started: bool = False
    _routes_registered: bool = False
    _shutting_down: bool = False
    _node_transport: NodeHttpTransport = cast(NodeHttpTransport, cast(object, None))
    _remote_node_monitors: dict[str, RemoteNodeMonitor] = cast(
        dict[str, RemoteNodeMonitor], cast(object, None)
    )
    _remote_node_monitors_lock: threading.RLock = cast(
        threading.RLock, cast(object, None)
    )
    _mod_update_check_cache_lock: threading.RLock = cast(
        threading.RLock, cast(object, None)
    )
    _mod_update_check_cache: dict[
        _ModWebModUpdateCacheKey, _ModWebModUpdateCacheEntry
    ] = cast(
        dict[_ModWebModUpdateCacheKey, _ModWebModUpdateCacheEntry], cast(object, None)
    )
    _remote_node_state_broker: SharedAsyncStreamBroker[
        RemoteNodeStreamKey, NodeStateStreamEvent
    ] = cast(SharedAsyncStreamBroker[RemoteNodeStreamKey, NodeStateStreamEvent], cast(object, None))
    _remote_app_state_broker: SharedAsyncStreamBroker[
        RemoteAppStreamKey, NodeAppStateStreamEvent
    ] = cast(SharedAsyncStreamBroker[RemoteAppStreamKey, NodeAppStateStreamEvent], cast(object, None))
    _remote_operation_stream_broker: SharedAsyncStreamBroker[
        RemoteOperationStreamKey, ModWebNodeOperationSnapshot
    ] = cast(
        SharedAsyncStreamBroker[RemoteOperationStreamKey, ModWebNodeOperationSnapshot],
        cast(object, None),
    )
    _remote_chat_broker: SharedAsyncStreamBroker[
        RemoteChatStreamKey, RemoteChatBrokerEvent
    ] = cast(SharedAsyncStreamBroker[RemoteChatStreamKey, RemoteChatBrokerEvent], cast(object, None))
    _console_stdout_broker: SharedAsyncStreamBroker[
        ConsoleStreamKey, ModWebConsoleStdoutUpdate
    ] = cast(SharedAsyncStreamBroker[ConsoleStreamKey, ModWebConsoleStdoutUpdate], cast(object, None))

    def _remote_sync_http_client(self) -> requests.Session:
        return self._node_transport.sync_client()

    async def _remote_http_client(
        self, *, websocket: bool = False
    ) -> aiohttp.ClientSession:
        return await self._node_transport.http_client(websocket=websocket)

    async def _remote_websocket_client(self) -> aiohttp.ClientSession:
        return await self._remote_http_client(websocket=True)

    async def _close_remote_http_client(self) -> None:
        return await self._node_transport.close()

    async def _remote_json_async(
        self,
        *,
        node: ModWebNodeLink,
        app_name: str | None,
        path: str,
        scopes: tuple[NodeApiScope, ...],
        user: ModWebUser | None,
        method: Literal["GET", "PUT", "POST", "DELETE"] = "GET",
        json_payload: Mapping[str, object] | None = None,
        timeout: float | tuple[float, float] = _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
        passthrough_errors: bool = False,
    ) -> dict[str, object]:
        return await self._node_transport.request_json(
            node=node,
            app_name=app_name,
            path=path,
            scopes=scopes,
            user=user,
            method=method,
            json_payload=json_payload,
            timeout=timeout,
            passthrough_errors=passthrough_errors,
        )

    def _raise_if_remote_node_circuit_open(self, node: ModWebNodeLink) -> None:
        return self._node_transport.raise_if_circuit_open(node)

    def _record_remote_node_success(self, node: ModWebNodeLink) -> None:
        return self._node_transport.record_success(node)

    def _record_remote_node_failure(self, node: ModWebNodeLink) -> None:
        return self._node_transport.record_failure(node)

    async def _remote_bytes_async(
        self,
        *,
        node: ModWebNodeLink,
        app_name: str | None,
        path: str,
        scopes: tuple[NodeApiScope, ...],
        user: ModWebUser,
        timeout: float | tuple[float, float] = _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
    ) -> tuple[bytes, str | None, tuple[tuple[str, str], ...]]:
        return await self._node_transport.request_bytes(
            node=node,
            app_name=app_name,
            path=path,
            scopes=scopes,
            user=user,
            timeout=timeout,
        )

    async def _remote_stream_response_async(
        self,
        *,
        node: ModWebNodeLink,
        app_name: str | None,
        path: str,
        scopes: tuple[NodeApiScope, ...],
        user: ModWebUser,
        query: Mapping[str, object] | None = None,
        timeout: float | tuple[float, float] = _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
        request: Request | None = None,
        passthrough_errors: bool = False,
    ) -> StarletteResponse:
        return await self._node_transport.stream_response(
            node=node,
            app_name=app_name,
            path=path,
            scopes=scopes,
            user=user,
            query=query,
            timeout=timeout,
            request=request,
            passthrough_errors=passthrough_errors,
        )

    @staticmethod
    def _aiohttp_client_timeout(
        timeout: float | tuple[float, float],
        *,
        streaming: bool = False,
    ) -> aiohttp.ClientTimeout:
        return NodeHttpTransport.client_timeout(timeout, streaming=streaming)

    @staticmethod
    async def _aiohttp_response_detail(response: aiohttp.ClientResponse) -> str:
        return await NodeHttpTransport.response_detail(response)

    def _remote_token(
        self,
        *,
        node: ModWebNodeLink,
        app_name: str | None,
        scopes: tuple[NodeApiScope, ...],
        user: ModWebUser,
    ) -> str:
        return self._node_transport.user_token(
            node=node, app_name=app_name, scopes=scopes, user=user
        )

    @staticmethod
    def _remote_node_monitor_token(*, node: ModWebNodeLink) -> str:
        return NodeHttpTransport.monitor_token(node=node)

    @staticmethod
    def _portal_app_install_recovery_token(*, node: ModWebNodeLink) -> str:
        return NodeHttpTransport.recovery_token(node=node)

    @staticmethod
    def _response_detail(response: requests.Response) -> str:
        return NodeHttpTransport.sync_response_detail(response)

    @staticmethod
    def _mod_download_unavailable_label(entry: NodeModEntry) -> str:
        """Return the concise row label when a mod cannot be downloaded here."""

        if entry.download_is_policy_blocked:
            return "Blocked"
        if entry.source is not ModSourceKind.LOCAL:
            return "Remote"
        return "Unavailable"

    @staticmethod
    def _mod_client_requirement(entry: NodeModEntry) -> Literal["Required", "Optional"] | None:
        if entry.client_required:
            return "Required"
        if entry.source is ModSourceKind.SCS_SERVER_PACKAGES:
            return "Optional"
        return None

    @staticmethod
    def _mod_source_page(entry: NodeModEntry) -> ModPageLink | None:
        """Return the canonical external page for a remote mod entry."""

        if entry.source is ModSourceKind.LOCAL:
            return None
        if entry.source in (ModSourceKind.STEAM_WORKSHOP, ModSourceKind.SCS_SERVER_PACKAGES):
            return next(
                (
                    page
                    for page in entry.mod_pages
                    if known_mod_page_provider_for_url(page.url)
                    is KnownModPageProvider.STEAM_WORKSHOP
                ),
                None,
            )
        raise ValueError(f"Unsupported mod source: {entry.source!r}")

    @overload
    def __getattr__(self, name: Literal["begin_shutdown"]) -> Callable[[], None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_fake_chat_preview_control"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_on_shutdown"]) -> Callable[[], Awaitable[None]]: ...

    @overload
    def __getattr__(self, name: Literal["_map_client_stylesheet"]) -> Callable[[], str]: ...

    @overload
    def __getattr__(self, name: Literal["_map_client_script"]) -> Callable[[], str]: ...

    @overload
    def __getattr__(self, name: Literal["_action_link"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_app_action_pending_label"]) -> Callable[..., str | None]: ...

    @overload
    def __getattr__(self, name: Literal["_app_action_pending_message"]) -> Callable[..., str | None]: ...

    @overload
    def __getattr__(self, name: Literal["_app_action_completion_message"]) -> Callable[..., str | None]: ...

    @overload
    def __getattr__(
        self, name: Literal["_app_enable_disable_action"]
    ) -> Callable[..., Literal[NodeAppMutationAction.ENABLE, NodeAppMutationAction.DISABLE]]: ...

    @overload
    def __getattr__(self, name: Literal["_app_enable_disable_button_classes"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_app_enable_disable_label"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_app_footprint_value"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_app_link_from_entry"]) -> Callable[..., ModWebAppLink]: ...

    @overload
    def __getattr__(self, name: Literal["_app_link_tabs"]) -> Callable[..., tuple[ModWebAppTabDefinition, ...]]: ...

    @overload
    def __getattr__(self, name: Literal["_app_link_with_tabs"]) -> Callable[..., ModWebAppLink]: ...

    @overload
    def __getattr__(self, name: Literal["_app_list_api_actions_enabled"]) -> Callable[..., bool]: ...

    @overload
    def __getattr__(self, name: Literal["_absolute_node_api_base_url"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_app_list_view_url"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_app_page_classes"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_app_page_hero_shell_classes"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_app_runtime_state_class"]) -> Callable[..., str | None]: ...

    @overload
    def __getattr__(self, name: Literal["_app_start_blocked_local"]) -> Callable[..., bool]: ...

    @overload
    def __getattr__(self, name: Literal["_app_start_blocked_remote"]) -> Callable[..., bool]: ...

    @overload
    def __getattr__(self, name: Literal["_apply_theme"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_guarded_reload"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_attach_text_tooltip"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_attach_badge_tooltip"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_attach_html_tooltip"]) -> Callable[..., tuple[Tooltip, Html]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_authorised_page_user"]
    ) -> Callable[..., Awaitable[ModWebUser | None]]: ...

    @overload
    def __getattr__(self, name: Literal["_render_mirrors_page"]) -> Callable[..., Awaitable[None]]: ...

    @overload
    def __getattr__(self, name: Literal["_mirror_service"]) -> Callable[..., MirrorService]: ...

    @overload
    def __getattr__(self, name: Literal["_render_skip_link"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_user_transfer_overlay"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_user_utility_launcher"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_user_header_surface_style"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_badge"]) -> Callable[..., Label]: ...

    @overload
    def __getattr__(self, name: Literal["_badge_avatar"]) -> Callable[..., Element]: ...

    @overload
    def __getattr__(self, name: Literal["_badge_class_name"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_badge_spec"]) -> Callable[..., Element]: ...

    @overload
    def __getattr__(self, name: Literal["_badge_link"]) -> Callable[..., Element]: ...

    @overload
    def __getattr__(self, name: Literal["_build_app_title_stats"]) -> Callable[..., tuple[ModWebTitleStat, ...]]: ...

    @overload
    def __getattr__(self, name: Literal["_build_async_refreshable_updater"]) -> Callable[..., AsyncRefresh]: ...

    @overload
    def __getattr__(
        self, name: Literal["_build_framework_error_response"]
    ) -> Callable[..., Awaitable[StarletteResponse]]: ...

    @overload
    def __getattr__(self, name: Literal["_build_home_title_stats"]) -> Callable[..., tuple[ModWebTitleStat, ...]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_overview_model_from_local_page_data"]
    ) -> Callable[..., ModWebOverviewPageModel]: ...

    @overload
    def __getattr__(
        self, name: Literal["_build_overview_page_model"]
    ) -> Callable[..., Awaitable[ModWebOverviewPageModel]]: ...

    @overload
    def __getattr__(self, name: Literal["_build_page_model"]) -> Callable[..., Awaitable[ModWebPageModel]]: ...

    @overload
    def __getattr__(self, name: Literal["_page_model_from_local_page_data"]) -> Callable[..., ModWebPageModel]: ...

    @overload
    def __getattr__(self, name: Literal["_current_node_link"]) -> Callable[..., ModWebNodeLink]: ...

    @overload
    def __getattr__(self, name: Literal["_build_system_title_stats"]) -> Callable[..., tuple[ModWebTitleStat, ...]]: ...

    @overload
    def __getattr__(self, name: Literal["_build_node_system_stats"]) -> Callable[..., tuple[ModWebTitleStat, ...]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_build_node_system_overview_stats"]
    ) -> Callable[..., tuple[ModWebTitleStat, ...]]: ...

    @overload
    def __getattr__(self, name: Literal["_chat_player_count_badge"]) -> Callable[..., _ModWebBadgeSpec | None]: ...

    @overload
    def __getattr__(self, name: Literal["_chat_client_javascript"]) -> Callable[[], str]: ...

    @overload
    def __getattr__(self, name: Literal["_chat_room_app"]) -> Callable[..., object | None]: ...

    @overload
    def __getattr__(self, name: Literal["_config_card_description"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_console_action_count_badge_text"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_create_remote_app_state_subscription"]) -> Callable[..., Callable[[], None]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_create_remote_console_stdout_subscription"]
    ) -> Callable[..., Callable[[], None]]: ...

    @overload
    def __getattr__(self, name: Literal["_create_remote_node_state_subscription"]) -> Callable[..., Callable[[], None]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_create_remote_operation_subscription"]
    ) -> Callable[..., Callable[[], None]]: ...

    @overload
    def __getattr__(self, name: Literal["_render_operations_ui"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(
        self, name: Literal["_render_app_active_operation_summary"]
    ) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_download_base_url"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_download_feedback_message"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_download_query"]) -> Callable[..., dict[str, object]]: ...

    @overload
    def __getattr__(self, name: Literal["_default_mod_web_node_name"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_delete_selection_label"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_empty_config_list"]) -> Callable[..., NodeConfigList]: ...

    @overload
    def __getattr__(self, name: Literal["_flat_tab_card_classes"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_friendly_remote_node_error_text"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_hero_action_row_classes"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_hero_badge_row_classes"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_hero_badges_classes"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_hero_card_classes"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_hero_card_style"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_hero_header_classes"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_home_section_from_monitor_snapshot"]) -> Callable[..., ModWebNodeAppSection]: ...

    @overload
    def __getattr__(self, name: Literal["_hero_header_main_classes"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_hero_shell_classes"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_hero_support_classes"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_hero_title_classes"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(
        self, name: Literal["_kubejs_recipe_addon_labels"]
    ) -> Callable[[tuple[str, ...]], tuple[str, ...]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_home_app_sections"]
    ) -> Callable[..., Awaitable[tuple[ModWebNodeAppSection, ...]]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_home_node_summaries"]
    ) -> Callable[..., Awaitable[tuple[ModWebHomeNodeSummary, ...]]]: ...

    @overload
    def __getattr__(self, name: Literal["_interactive_badge"]) -> Callable[..., Element]: ...

    @overload
    def __getattr__(self, name: Literal["_is_builtin_mod"]) -> Callable[..., bool]: ...

    @overload
    def __getattr__(self, name: Literal["_kill_control_state"]) -> Callable[..., _ModWebKillControlState]: ...

    @overload
    def __getattr__(
        self, name: Literal["_known_bot_snapshots"]
    ) -> Callable[..., tuple[config.BotMetadataSnapshot, ...]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_known_bot_snapshot_for_node"]
    ) -> Callable[..., config.BotMetadataSnapshot | None]: ...

    @overload
    def __getattr__(self, name: Literal["_login_node_status_badge_text"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_login_node_status_badge_tone"]) -> Callable[..., BadgeTone]: ...

    @overload
    def __getattr__(
        self, name: Literal["_login_node_statuses_async"]
    ) -> Callable[..., Awaitable[tuple[ModWebNodeStatus, ...]]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_local_chat_surface_config"]
    ) -> Callable[..., Awaitable[_ModWebChatSurfaceConfig]]: ...

    @overload
    def __getattr__(self, name: Literal["_model_with_runtime_state"]) -> Callable[..., ModWebBasePageModel]: ...

    @overload
    def __getattr__(self, name: Literal["_mutate_app"]) -> _AppMutationHandler: ...

    @overload
    def __getattr__(self, name: Literal["_mutate_mod"]) -> Callable[..., Awaitable[NodeModMutationResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_start_bulk_mod_metadata_discovery"]
    ) -> Callable[..., Awaitable[NodeOperationView]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_bulk_mod_metadata_discovery_result"]
    ) -> Callable[..., Awaitable[BulkLauncherMetadataDiscovery]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_start_bulk_mod_metadata_apply"]
    ) -> Callable[..., Awaitable[NodeOperationView]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_bulk_mod_metadata_apply_result"]
    ) -> Callable[..., Awaitable[NodeBulkLauncherMetadataApplyResult]]: ...

    @overload
    def __getattr__(self, name: Literal["_node_operation"]) -> Callable[..., Awaitable[NodeOperationView]]: ...

    @overload
    def __getattr__(self, name: Literal["_node_operations"]) -> Callable[..., Awaitable[tuple[NodeOperationView, ...]]]: ...

    @overload
    def __getattr__(self, name: Literal["_cancel_node_operation"]) -> Callable[..., Awaitable[NodeOperationView]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_check_all_mod_updates"]
    ) -> Callable[..., Awaitable[_ModWebModUpdateBatchResult]]: ...

    @overload
    def __getattr__(self, name: Literal["_cached_mod_update_ids"]) -> Callable[..., frozenset[str]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_cached_mod_update_result"]
    ) -> Callable[..., NodeModUpdateCheckResult | None]: ...

    @overload
    def __getattr__(
        self, name: Literal["_run_with_loading_button"]
    ) -> Callable[..., Awaitable[None]]: ...

    @overload
    def __getattr__(self, name: Literal["_node_capacity"]) -> Callable[..., Awaitable[config.NodeCapacityProfile]]: ...

    @overload
    def __getattr__(self, name: Literal["_app_installer_settings"]) -> Callable[..., Awaitable[NodeAppInstallerSettingsState]]: ...

    @overload
    def __getattr__(self, name: Literal["_node_disk_settings"]) -> Callable[..., Awaitable[NodeDiskManagementState]]: ...

    @overload
    def __getattr__(self, name: Literal["_discord_settings"]) -> Callable[..., Awaitable[config.DiscordSettings]]: ...

    @overload
    def __getattr__(self, name: Literal["_node_font_sources"]) -> Callable[..., Awaitable[config.NodeFontSourceSettings]]: ...

    @overload
    def __getattr__(self, name: Literal["_node_badge_style"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_node_links"]) -> Callable[..., tuple[ModWebNodeLink, ...]]: ...

    @overload
    def __getattr__(self, name: Literal["_node_role_color_hex"]) -> Callable[..., str | None]: ...

    @overload
    def __getattr__(self, name: Literal["_primary_guild_bot_role_color_hex"]) -> Callable[..., str | None]: ...

    @overload
    def __getattr__(self, name: Literal["_node_bot_avatar_markup"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_node_bot_user_id"]) -> Callable[..., int | None]: ...

    @overload
    def __getattr__(self, name: Literal["_mod_web_bot"]) -> Callable[..., GatewayBot | None]: ...

    @overload
    def __getattr__(self, name: Literal["_node_text_style"]) -> Callable[..., str | None]: ...

    @overload
    def __getattr__(self, name: Literal["_on_startup"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_observe_portal_app_install_operation"]) -> Callable[..., bool]: ...

    @overload
    def __getattr__(self, name: Literal["_persist_uploaded_file"]) -> Callable[..., Awaitable[Path]]: ...

    @overload
    def __getattr__(self, name: Literal["_portal_app_install_lease_held_by_other"]) -> Callable[..., bool]: ...

    @overload
    def __getattr__(self, name: Literal["_page_tabs"]) -> Callable[..., tuple[ModWebAppTabDefinition, ...]]: ...

    @overload
    def __getattr__(self, name: Literal["_page_model_with_tabs"]) -> Callable[..., ModWebBasePageModel]: ...

    @overload
    def __getattr__(self, name: Literal["_player_count_tooltip_html"]) -> Callable[..., str | None]: ...

    @overload
    def __getattr__(self, name: Literal["_tooltip_lines_html"]) -> Callable[[tuple[str, ...]], str | None]: ...

    @overload
    def __getattr__(
        self, name: Literal["_update_node_capacity"]
    ) -> Callable[..., Awaitable[NodeCapacityMutationResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_update_app_installer_settings"]
    ) -> Callable[..., Awaitable[NodeAppInstallerSettingsMutationResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_update_node_disk_settings"]
    ) -> Callable[..., Awaitable[NodeDiskSettingsMutationResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_update_discord_settings"]
    ) -> Callable[..., Awaitable[NodeDiscordSettingsMutationResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_update_node_font_sources"]
    ) -> Callable[..., Awaitable[NodeFontSourceSettingsMutationResult]]: ...

    @overload
    def __getattr__(self, name: Literal["_refresh_runtime_model"]) -> Callable[..., Awaitable[ModWebBasePageModel]]: ...

    @overload
    def __getattr__(self, name: Literal["_register_client_cleanup"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_ui_client_is_alive"]) -> Callable[..., bool]: ...

    @overload
    def __getattr__(self, name: Literal["_resolved_app_color_hex"]) -> Callable[..., str | None]: ...

    @overload
    def __getattr__(self, name: Literal["_resolved_remote_app_entry"]) -> Callable[[NodeAppEntry], NodeAppEntry]: ...

    @overload
    def __getattr__(self, name: Literal["_register_routes"]) -> Callable[[ModWebFastApiApp, ModWebRouteUi], None]: ...

    @overload
    def __getattr__(self, name: Literal["_register_timer_cleanup"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(
        self, name: Literal["_append_minecraft_recipe_mutation"]
    ) -> Callable[..., Awaitable[NodeMinecraftRecipeMutationResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_replace_minecraft_recipe_mutation"]
    ) -> Callable[..., Awaitable[NodeMinecraftRecipeMutationResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_delete_minecraft_recipe_mutation"]
    ) -> Callable[..., Awaitable[NodeMinecraftRecipeMutationResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_subscribe_local_app_console_stdout"]
    ) -> Callable[..., Callable[[], None]]: ...

    @overload
    def __getattr__(self, name: Literal["_remote_app_entry_async"]) -> Callable[..., Awaitable[NodeAppEntry]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_app_runtime_summary_async"]
    ) -> Callable[..., Awaitable[NodeAppRuntimeSummary]]: ...

    @overload
    def __getattr__(self, name: Literal["_remote_apps_async"]) -> Callable[..., Awaitable[tuple[NodeAppEntry, ...]]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_chat_surface_config"]
    ) -> Callable[..., Awaitable[_ModWebChatSurfaceConfig]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_config_content_async"]
    ) -> Callable[..., Awaitable[NodeConfigContent]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_config_list_async"]
    ) -> Callable[..., Awaitable[NodeConfigList]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_config_write_async"]
    ) -> Callable[..., Awaitable[NodeConfigContent]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_config_create_async"]
    ) -> Callable[..., Awaitable[NodeConfigContent]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_config_delete_async"]
    ) -> Callable[..., Awaitable[NodeConfigMutationResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_factorio_generation_async"]
    ) -> Callable[..., Awaitable[NodeFactorioGenerationState]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_factorio_generation_update_async"]
    ) -> Callable[..., Awaitable[NodeFactorioGenerationState]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_factorio_map_exchange_import_async"]
    ) -> Callable[..., Awaitable[NodeFactorioGenerationState]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_factorio_generation_running_world_sync_async"]
    ) -> Callable[..., Awaitable[NodeFactorioGenerationState]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_factorio_map_exchange_export_async"]
    ) -> Callable[..., Awaitable[NodeFactorioMapExchangeString]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_factorio_mod_settings_async"]
    ) -> Callable[..., Awaitable[NodeFactorioModSettings]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_factorio_mod_settings_upload"]
    ) -> Callable[..., NodeFactorioModSettings]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_factorio_mod_settings_delete_async"]
    ) -> Callable[..., Awaitable[NodeFactorioModSettings]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_console_action_list_async"]
    ) -> Callable[..., Awaitable[NodeConsoleActionList]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_console_stdout_async"]
    ) -> Callable[..., Awaitable[NodeConsoleStdoutSnapshot]]: ...

    @overload
    def __getattr__(self, name: Literal["_direct_mod_upload_target"]) -> Callable[..., ModWebDirectUploadTarget]: ...

    @overload
    def __getattr__(self, name: Literal["_direct_save_upload_target"]) -> Callable[..., ModWebDirectUploadTarget]: ...

    @overload
    def __getattr__(self, name: Literal["_direct_inferred_save_upload_target"]) -> Callable[..., ModWebDirectUploadTarget]: ...

    @overload
    def __getattr__(self, name: Literal["_start_direct_upload_transfer"]) -> Callable[..., int]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_execute_console_action_async"]
    ) -> Callable[..., Awaitable[NodeConsoleActionExecutionResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_mod_list_async"]
    ) -> Callable[..., Awaitable[NodeModList]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_mod_source_refresh_async"]
    ) -> Callable[..., Awaitable[NodeModList]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_gmod_workshop_collection_update_async"]
    ) -> Callable[..., Awaitable[NodeModList]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_gmod_workshop_auto_update_async"]
    ) -> Callable[..., Awaitable[NodeModList]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_gmod_workshop_client_content_update_async"]
    ) -> Callable[..., Awaitable[NodeModList]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_gmod_workshop_client_content_add_async"]
    ) -> Callable[..., Awaitable[NodeModList]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_gmod_workshop_client_content_delete_async"]
    ) -> Callable[..., Awaitable[NodeModMutationResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_gmod_workshop_item_client_required_update_async"]
    ) -> Callable[..., Awaitable[NodeModMutationResult]]: ...

    @overload
    def __getattr__(self, name: Literal["_refresh_mod_source"]) -> Callable[..., Awaitable[NodeModList]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_update_gmod_workshop_collection"]
    ) -> Callable[..., Awaitable[NodeModList]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_update_gmod_workshop_auto_update"]
    ) -> Callable[..., Awaitable[NodeModList]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_update_gmod_workshop_client_content"]
    ) -> Callable[..., Awaitable[NodeModList]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_add_gmod_workshop_client_content"]
    ) -> Callable[..., Awaitable[NodeModList]]: ...

    @overload
    def __getattr__(self, name: Literal["_save_name_group"]) -> Callable[..., Awaitable[NameGroup]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_minecraft_recipe_summaries_async"]
    ) -> Callable[
        ..., Awaitable[tuple[ModWebMinecraftRecipeBookSummary, ModWebMinecraftItemRegistrySummary]]
    ]: ...

    @overload
    def __getattr__(self, name: Literal["_remote_mod_uploads_async"]) -> Callable[..., Awaitable[NodeModUploadBatchResult]]: ...

    @overload
    def __getattr__(self, name: Literal["_remote_mod_link_install"]) -> Callable[..., NodeModUploadBatchResult]: ...

    @overload
    def __getattr__(self, name: Literal["_remote_mod_link_resolve"]) -> Callable[..., NodeModDependencyResolutionResult]: ...

    @overload
    def __getattr__(self, name: Literal["_remote_mod_link_versions"]) -> Callable[..., NodeModPortalVersionList]: ...

    @overload
    def __getattr__(self, name: Literal["_remote_node_link"]) -> Callable[..., ModWebNodeLink]: ...

    @overload
    def __getattr__(self, name: Literal["_node_is_yuki"]) -> Callable[[ModWebNodeLink], bool]: ...

    @overload
    def __getattr__(self, name: Literal["_node_is_portal"]) -> Callable[[ModWebNodeLink], bool]: ...

    @overload
    def __getattr__(self, name: Literal["_node_has_discord_bot"]) -> Callable[[ModWebNodeLink], bool]: ...

    @overload
    def __getattr__(self, name: Literal["_portal_node_link"]) -> Callable[[], ModWebNodeLink | None]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_node_system_summary_async"]
    ) -> Callable[..., Awaitable[NodeSystemSummary]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_node_system_history_async"]
    ) -> Callable[..., Awaitable[NodeSystemHistory]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_node_system_log_catalog_async"]
    ) -> Callable[..., Awaitable[NodeSystemLogCatalog]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_node_system_log_tail_async"]
    ) -> Callable[..., Awaitable[NodeSystemLogTail]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_node_system_action_async"]
    ) -> Callable[[ModWebNodeLink, NodeSystemAction, bool, bool, ModWebUser], Awaitable[NodeSystemActionResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_node_system_capabilities_async"]
    ) -> Callable[[ModWebNodeLink, ModWebUser], Awaitable[NodeSystemCapabilities]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_restart_schedules_async"]
    ) -> Callable[[ModWebNodeLink, ModWebUser], Awaitable[NodeRestartScheduleState]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_restart_state_async"]
    ) -> Callable[[ModWebNodeLink, ModWebUser], Awaitable[NodeRestartState]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_update_restart_schedule_async"]
    ) -> Callable[
        [ModWebNodeLink, RestartTarget, int | None, int | None, ModWebUser], Awaitable[NodeRestartScheduleState]
    ]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_skip_restart_schedule_async"]
    ) -> Callable[[ModWebNodeLink, RestartTarget, ModWebUser], Awaitable[NodeRestartScheduleState]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_node_system_summary_or_none_async"]
    ) -> Callable[..., Awaitable[NodeSystemSummary | None]]: ...

    @overload
    def __getattr__(self, name: Literal["_overview_page_model"]) -> AppPageModelBuilder[ModWebOverviewPageModel]: ...

    @overload
    def __getattr__(self, name: Literal["_mods_page_model"]) -> AppPageModelBuilder[ModWebPageModel]: ...

    @overload
    def __getattr__(self, name: Literal["_remote_portal_redirect"]) -> Callable[..., RedirectResponse | None]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_blueprint_delete_async"]
    ) -> Callable[..., Awaitable[NodeBlueprintMutationResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_blueprint_list_async"]
    ) -> Callable[..., Awaitable[NodeBlueprintList]]: ...

    @overload
    def __getattr__(self, name: Literal["_remote_blueprint_upload"]) -> Callable[..., NodeBlueprintMutationResult]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_save_list_async"]
    ) -> Callable[..., Awaitable[NodeSaveList]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_save_delete_async"]
    ) -> Callable[..., Awaitable[NodeSaveMutationResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_save_rename_async"]
    ) -> Callable[..., Awaitable[NodeSaveMutationResult]]: ...

    @overload
    def __getattr__(self, name: Literal["_remote_save_upload"]) -> Callable[..., NodeSaveMutationResult]: ...

    @overload
    def __getattr__(self, name: Literal["_remote_inferred_save_uploads"]) -> Callable[..., NodeSaveBatchMutationResult]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_setting_list_async"]
    ) -> Callable[..., Awaitable[NodeSettingList]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_sevendays_sandbox_options_summary_async"]
    ) -> Callable[..., Awaitable[ModWebSevenDaysSandboxOptionsSummary]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_setting_write_async"]
    ) -> Callable[..., Awaitable[NodeSettingMutationResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_settings_reload_async"]
    ) -> Callable[..., Awaitable[NodeSettingsActionResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_settings_save_async"]
    ) -> Callable[..., Awaitable[NodeSettingsActionResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_node_monitor_snapshot_async"]
    ) -> Callable[..., Awaitable[tuple[tuple[NodeAppEntry, ...], NodeSystemSummary]]]: ...

    @overload
    def __getattr__(self, name: Literal["_ensure_remote_node_monitor"]) -> Callable[..., RemoteNodeMonitor]: ...

    @overload
    def __getattr__(self, name: Literal["_remote_node_monitor_snapshot"]) -> Callable[..., RemoteNodeMonitorSnapshot]: ...

    @overload
    def __getattr__(self, name: Literal["_subscribe_remote_node_monitor"]) -> Callable[..., Callable[[], None]]: ...

    @overload
    def __getattr__(self, name: Literal["_render_app_node_badge"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_about_page"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_chat_event_group"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(
        self, name: Literal["_render_chat_endpoint_badge"]
    ) -> Callable[..., tuple[Label, Tooltip, Html]]: ...

    @overload
    def __getattr__(self, name: Literal["_render_chat_page"]) -> Callable[..., Awaitable[None]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_render_chat_section"]
    ) -> Callable[..., Callable[[ModWebBasePageModel], None]]: ...

    @overload
    def __getattr__(self, name: Literal["_render_config_editor"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(
        self, name: Literal["_render_console_editor"]
    ) -> Callable[..., Callable[[ModWebBasePageModel], None] | None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_error_page"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_forbidden_page"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_flat_tab_empty_state"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(
        self, name: Literal["_render_flat_tab_header"]
    ) -> Callable[..., tuple[Label | None, Label | None]]: ...

    @overload
    def __getattr__(self, name: Literal["_render_framework_page_exception"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_home_page"]) -> Callable[..., Awaitable[None]]: ...

    @overload
    def __getattr__(self, name: Literal["_render_alias_page"]) -> Callable[..., Awaitable[None]]: ...

    @overload
    def __getattr__(self, name: Literal["_render_app_installer_page"]) -> Callable[..., Awaitable[None]]: ...

    @overload
    def __getattr__(self, name: Literal["_start_portal_app_install"]) -> Callable[..., Awaitable[NodeAppInstallStatus]]: ...

    @overload
    def __getattr__(self, name: Literal["_start_portal_app_install_recovery"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_stop_portal_app_install_recovery"]) -> Callable[..., Awaitable[None]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_render_live_title_stats"]
    ) -> Callable[..., Callable[[tuple[ModWebTitleStat, ...]], None]]: ...

    @overload
    def __getattr__(self, name: Literal["_render_mod_download_row"]) -> Callable[..., Checkbox | None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_mod_info_dialog"]) -> Callable[..., "Dialog"]: ...

    @overload
    def __getattr__(
        self, name: Literal["_mod_options"]
    ) -> Callable[[tuple[NodeModEntry, ...]], tuple[ModWebSearchOption, ...]]: ...

    @overload
    def __getattr__(self, name: Literal["_mod_type_badge_tone"]) -> Callable[..., BadgeTone]: ...

    @overload
    def __getattr__(self, name: Literal["_mod_result_count_label"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_pulse_live_value"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_mods_page"]) -> Callable[..., Awaitable[None]]: ...

    @overload
    def __getattr__(self, name: Literal["_render_node_mods_page"]) -> Callable[..., Awaitable[None]]: ...

    @overload
    def __getattr__(self, name: Literal["_render_node_system_dashboard"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_node_system_page"]) -> Callable[..., Awaitable[None]]: ...

    @overload
    def __getattr__(self, name: Literal["_render_node_unavailable_card"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_oauth_failure_page"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_overview_page"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_page"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_remote_chat_page"]) -> Callable[..., Awaitable[None]]: ...

    @overload
    def __getattr__(self, name: Literal["_render_remote_node_unavailable_page"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_node_error_is_transient"]
    ) -> Callable[[BaseException], bool]: ...

    @overload
    def __getattr__(self, name: Literal["_render_auth_setup_page"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_status_page_panel"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_blueprints_editor"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_saves_editor"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_settings_editor"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_user_header"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_apply_theme_for_user"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_request_path"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_request_url_with_query_values"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_replace_browser_search_query"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_running_value"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_require_http_user"]) -> Callable[..., ModWebUser]: ...

    @overload
    def __getattr__(self, name: Literal["_resolve_exception_handler_result"]) -> Callable[..., Awaitable[object]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_filter_mod_entries"]
    ) -> Callable[..., tuple[NodeModEntry, ...]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_sort_mod_entries"]
    ) -> Callable[[tuple[NodeModEntry, ...], ModWebModSortOrder], tuple[NodeModEntry, ...]]: ...

    @overload
    def __getattr__(self, name: Literal["_set_badge_state"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_set_element_visibility"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_run_node_presence_badges_javascript"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_set_html_tooltip_state"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_set_chat_endpoint_badge_state"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_set_optional_badge_state"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_settings_card_description"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_should_render_framework_error_page"]) -> Callable[..., bool]: ...

    @overload
    def __getattr__(self, name: Literal["_framework_http_error_config"]) -> Callable[..., _ModWebStatusPageConfig]: ...

    @overload
    def __getattr__(self, name: Literal["_start_download"]) -> Callable[..., Awaitable[None]]: ...

    @overload
    def __getattr__(self, name: Literal["_start_stop_control_state"]) -> Callable[..., _ModWebStartStopControlState]: ...

    @overload
    def __getattr__(self, name: Literal["_subscribe_local_app_state"]) -> Callable[..., Callable[[], None]]: ...

    @overload
    def __getattr__(self, name: Literal["_system_cpu_entry"]) -> Callable[..., tuple[str, BadgeTone]]: ...

    @overload
    def __getattr__(self, name: Literal["_system_bot_uptime_entry"]) -> Callable[..., tuple[str, BadgeTone]]: ...

    @overload
    def __getattr__(self, name: Literal["_system_ram_entry"]) -> Callable[..., tuple[str, BadgeTone]]: ...

    @overload
    def __getattr__(self, name: Literal["_system_ram_percent_entry"]) -> Callable[..., tuple[str, BadgeTone]]: ...

    @overload
    def __getattr__(self, name: Literal["_system_storage_entry"]) -> Callable[..., tuple[str, BadgeTone]]: ...

    @overload
    def __getattr__(self, name: Literal["_system_storage_percent_entry"]) -> Callable[..., tuple[str, BadgeTone]]: ...

    @overload
    def __getattr__(self, name: Literal["_system_uptime_entry"]) -> Callable[..., tuple[str, BadgeTone]]: ...

    @overload
    def __getattr__(self, name: Literal["_tab_section_body_classes"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_upload_mods"]) -> Callable[..., Awaitable[NodeModUploadBatchResult]]: ...

    @overload
    def __getattr__(self, name: Literal["_install_mod_link"]) -> Callable[..., Awaitable[NodeModUploadBatchResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_resolve_mod_link"]
    ) -> Callable[..., Awaitable[NodeModDependencyResolutionResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_mod_link_versions"]
    ) -> Callable[..., Awaitable[NodeModPortalVersionList]]: ...

    @overload
    def __getattr__(self, name: Literal["_warn_page_section_load_failure"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_user_avatar_markup"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_user_avatar_uri"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_user_level_label"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_user_level_tone"]) -> Callable[..., BadgeTone]: ...

    @overload
    def __getattr__(self, name: Literal["_web_chat_author_display_name"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_web_display_name"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["app_chat_path"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["app_path"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["index_path"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["node_app_chat_path"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["node_app_path"]) -> Callable[..., str]: ...

    def __getattr__(self, name: str) -> Callable[..., object]:
        raise AttributeError(name)

    @property
    def _manager(self) -> App_Manager | None:
        return self._backend.manager

    @_manager.setter
    def _manager(self, manager: App_Manager | None) -> None:
        self._backend.replace_manager(manager)

    @property
    def _acl(self) -> Access_Control | None:
        return self._backend.acl

    @_acl.setter
    def _acl(self, acl: Access_Control | None) -> None:
        self._backend.replace_acl(acl)

    @property
    def _auth(self) -> ModWebAuthService:
        return self._backend.auth

    @property
    def _node_api(self) -> NodeApiService:
        return self._backend.node_api

    @property
    def _chat_relay(self) -> WebChatRelayPublisher | None:
        return self._backend.chat_relay

    @_chat_relay.setter
    def _chat_relay(self, chat_relay: WebChatRelayPublisher | None) -> None:
        self._backend.replace_chat_relay_service(chat_relay)

    def _resolve_app(self, app_name: str) -> ManagedApp:
        return self._backend.resolve_app(app_name)

    def _managed_apps(self) -> tuple[ManagedApp, ...]:
        return self._backend.managed_apps()

    def _user_has_level(self, user: ModWebUser, required_level: Power_Level) -> bool:
        return self._backend.user_has_level(user_id=user.discord_id, required_level=required_level)

    def _require_user_level(self, *, user: ModWebUser, required_level: Power_Level) -> None:
        if not self._user_has_level(user, required_level):
            raise _http_exception(
                403,
                f"Insufficient level: {self._user_level(user).name.title()} < {required_level.name.title()}",
            )

    def _user_level(self, user: ModWebUser) -> Power_Level:
        return self._backend.user_level(user_id=user.discord_id)


__all__: tuple[str, ...] = ("ModWebServiceSupport",)
