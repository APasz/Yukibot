from __future__ import annotations

from typing import TYPE_CHECKING, Literal, NoReturn, Protocol, overload
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from _async_utils import run_blocking
from _security import BLUEPRINT_ACCESS
from apps._config import (
    KnownModPageProvider,
    ModPageLink,
    known_mod_page_provider_for_url,
)
from apps._mod_catalog import ModSourceKind
from mirror_service import MirrorService
from node_api.app_state import NodeAppMutationRequest, NodeAppMutationResult
from node_api.chat_service import WebChatRelayPublisher
from node_api.realtime_service import NodeRealtimeService
from user_preferences import ModWebUserSettings
from web_api.about_routes import AboutConfiguration
from web_api.browser import BrowserIdentity, browser_request_path
from web_api.signin_routes import SignInConfiguration, SignInNode
from web_api.status_models import StatusRecoveryState

from .app_control_contracts import AppMutationHandler, LoadingButtonHandler
from .backend import ModWebDashboardBackend
from .constants import _APP_LIST_API_QUERY_PARAM, _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS
from .node_transport import NodeHttpTransport
from .page_data import AppPageModelBuilder
from .remote_node_monitor import (
    RemoteNodeMonitor,
    RemoteNodeMonitorSnapshot,
    node_state_source,
)
from .runtime_imports import (
    Access_Control,
    App_Manager,
    Awaitable,
    BadgeTone,
    Callable,
    ConfigCatalogue,
    GatewayBot,
    ManagedApp,
    Mapping,
    ModWebAuthService,
    ModWebUser,
    NodeApiScope,
    NodeApiService,
    NodeAppEntry,
    NodeAppInstallerSettingsMutationResult,
    NodeAppInstallerSettingsState,
    NodeAppRuntimeSummary,
    NodeAppStateStreamEvent,
    NodeBlueprintList,
    NodeBlueprintMutationResult,
    NodeCapacityMutationResult,
    NodeConsoleActionExecutionResult,
    NodeConsoleActionList,
    NodeConsoleStdoutSnapshot,
    NodeDiscordSettingsMutationResult,
    NodeDiskManagementState,
    NodeDiskSettingsMutationResult,
    NodeFactorioModSettings,
    NodeFontSourceSettingsMutationResult,
    NodeModEntry,
    NodeModList,
    NodeModMutationResult,
    NodeRestartScheduleState,
    NodeRestartState,
    NodeSaveList,
    NodeSettingList,
    NodeSettingMutationResult,
    NodeSettingsActionResult,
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
    aiohttp,
    config,
    requests,
    threading,
)
from .stream_broker import (
    ConsoleStreamKey,
    RemoteAppStreamKey,
    RemoteChatStreamKey,
    SharedAsyncStreamBroker,
)
from .types import (
    ModWebAppTabDefinition,
    ModWebBasePageModel,
    ModWebConsoleStdoutUpdate,
    ModWebDirectUploadTarget,
    ModWebModSortOrder,
    ModWebNodeLink,
    ModWebOverviewPageModel,
    ModWebPageModel,
    ModWebSearchOption,
    RemoteChatBrokerEvent,
    _ModWebBadgeSpec,
    _ModWebStatusPageConfig,
)
from .utils import _http_exception

if TYPE_CHECKING:
    from nicegui.element import Element
    from nicegui.elements.checkbox import Checkbox
    from nicegui.elements.dialog import Dialog
    from nicegui.elements.html import Html
    from nicegui.elements.label import Label
    from nicegui.elements.tooltip import Tooltip

    from .nicegui_protocols import AsyncRefresh


class BrowserIdentityPresenter(Protocol):
    def __call__(self, user: ModWebUser, *, settings: ModWebUserSettings | None = None) -> BrowserIdentity: ...


class RemoteAppMutation(Protocol):
    async def __call__(
        self, node: ModWebNodeLink, app_name: str, mutation: NodeAppMutationRequest, user: ModWebUser,
        timeout_seconds: float = ...,
    ) -> NodeAppMutationResult: ...


class ModWebServiceSupport:
    def __init__(self, *, backend: ModWebDashboardBackend | None = None) -> None:
        self._backend = backend if backend is not None else ModWebDashboardBackend()
        self._mirrors = MirrorService(config.MIRROR_STORAGE_ROOT) if config.mirror_hosting_enabled() else None
        self._shutting_down = False
        self._node_transport = NodeHttpTransport(context=self, backend=self._backend)
        self._remote_node_monitors: dict[str, RemoteNodeMonitor] = {}
        self._remote_node_monitors_lock = threading.RLock()
        self._remote_app_state_broker: SharedAsyncStreamBroker[
            RemoteAppStreamKey, NodeAppStateStreamEvent
        ] = SharedAsyncStreamBroker(
            merge_for_replay=NodeRealtimeService.merge_app_state_stream_events,
        )
        self._remote_chat_broker: SharedAsyncStreamBroker[
            RemoteChatStreamKey, RemoteChatBrokerEvent
        ] = SharedAsyncStreamBroker()
        self._console_stdout_broker: SharedAsyncStreamBroker[
            ConsoleStreamKey, ModWebConsoleStdoutUpdate
        ] = SharedAsyncStreamBroker()

    @staticmethod
    def _empty_config_list(*, app_name: str, app_friendly: str, node_name: str) -> ConfigCatalogue:
        return ConfigCatalogue(
            app_name=app_name,
            app_friendly=app_friendly,
            node=node_name,
            configs=(),
        )

    @staticmethod
    def _app_list_api_actions_enabled(request: Request | str) -> bool:
        query = (
            dict(parse_qsl(urlsplit(request).query, keep_blank_values=True))
            if isinstance(request, str) else request.query_params
        )
        value = query.get(_APP_LIST_API_QUERY_PARAM)
        if value is None:
            return False
        return value.strip().casefold() in {"1", "true", "yes", "on"}

    @classmethod
    def _app_list_view_url(cls, url: str, *, show_api_actions: bool) -> str:
        return cls._request_url_with_query_values(
            url, param_name=_APP_LIST_API_QUERY_PARAM, values=("1",) if show_api_actions else ()
        )

    @staticmethod
    def _request_url_with_query_values(url: str, *, param_name: str, values: tuple[str, ...]) -> str:
        parts = urlsplit(url)
        query_items = [
            (key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != param_name
        ]
        query_items.extend((param_name, value) for value in values)
        query = urlencode(query_items)
        return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))

    _request_path = staticmethod(browser_request_path)

    def _mod_web_bot(self) -> GatewayBot | None:
        manager: App_Manager | None = self._manager
        if manager is None:
            return None
        if manager.bot is not None:
            return manager.bot
        for app in manager.apps.values():
            return app.bot
        return None

    def _take_remote_node_monitors(
        self, *, active_nodes: tuple[ModWebNodeLink, ...] | None = None
    ) -> tuple[RemoteNodeMonitor, ...]:
        """Detach unreferenced sources after a registry change, or all monitors at shutdown."""
        active = {node_state_source(node) for node in active_nodes or ()}
        with self._remote_node_monitors_lock:
            return tuple(
                self._remote_node_monitors.pop(key)
                for key in self._remote_node_monitors.keys() - active
                if active_nodes is None or not self._remote_node_monitors[key].has_subscribers
            )

    @staticmethod
    def _absolute_node_api_base_url(api_base_url: str) -> str:
        parsed = urlsplit(api_base_url)
        if parsed.scheme and parsed.netloc:
            return api_base_url.rstrip("/")
        if api_base_url.startswith("/"):
            return f"{config.MOD_WEB_SERVER.public_base_url.rstrip('/')}{api_base_url.rstrip('/')}"
        raise RuntimeError(f"Node API base URL must be absolute or root-relative, got {api_base_url!r}.")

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
        json_payload: Mapping[str, object] | None = None,
        timeout: float | tuple[float, float] = _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
        request: Request | None = None,
        if_none_match: str | None = None,
        passthrough_errors: bool = False,
    ) -> StarletteResponse:
        return await self._node_transport.stream_response(
            node=node,
            app_name=app_name,
            path=path,
            scopes=scopes,
            user=user,
            query=query,
            json_payload=json_payload,
            timeout=timeout,
            request=request,
            if_none_match=if_none_match,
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
    def __getattr__(self, name: Literal["_action_link"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_app_footprint_value"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_absolute_node_api_base_url"]) -> Callable[..., str]: ...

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
    def __getattr__(self, name: Literal["_attach_badge_tooltip"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_attach_html_tooltip"]) -> Callable[..., tuple[Tooltip, Html]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_authorised_page_user"]
    ) -> Callable[..., Awaitable[ModWebUser | None]]: ...

    @overload
    def __getattr__(self, name: Literal["_mirror_service"]) -> Callable[..., MirrorService]: ...

    @overload
    def __getattr__(self, name: Literal["_render_skip_link"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_user_utility_launcher"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_badge"]) -> Callable[..., Label]: ...

    @overload
    def __getattr__(self, name: Literal["_badge_class_name"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_badge_spec"]) -> Callable[..., Element]: ...

    @overload
    def __getattr__(self, name: Literal["_badge_link"]) -> Callable[..., Element]: ...

    @overload
    def __getattr__(self, name: Literal["_build_async_refreshable_updater"]) -> Callable[..., AsyncRefresh]: ...

    @overload
    def __getattr__(
        self, name: Literal["_overview_model_from_local_page_data"]
    ) -> Callable[..., ModWebOverviewPageModel]: ...

    @overload
    def __getattr__(self, name: Literal["_page_model_from_local_page_data"]) -> Callable[..., ModWebPageModel]: ...

    @overload
    def __getattr__(self, name: Literal["_current_node_link"]) -> Callable[..., ModWebNodeLink]: ...

    @overload
    def __getattr__(self, name: Literal["_chat_player_count_badge"]) -> Callable[..., _ModWebBadgeSpec | None]: ...

    @overload
    def __getattr__(self, name: Literal["_chat_room_app"]) -> Callable[..., object | None]: ...

    @overload
    def __getattr__(self, name: Literal["_config_card_description"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_create_remote_app_state_subscription"]) -> Callable[..., Callable[[], None]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_create_remote_console_stdout_subscription"]
    ) -> Callable[..., Callable[[], None]]: ...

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
    def __getattr__(self, name: Literal["_flat_tab_card_classes"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_friendly_remote_node_error_text"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_hero_badge_row_classes"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_hero_card_classes"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_hero_card_style"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_hero_header_main_classes"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_hero_title_classes"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_is_builtin_mod"]) -> Callable[..., bool]: ...

    @overload
    def __getattr__(
        self, name: Literal["_known_bot_snapshots"]
    ) -> Callable[..., tuple[config.BotMetadataSnapshot, ...]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_known_bot_snapshot_for_node"]
    ) -> Callable[..., config.BotMetadataSnapshot | None]: ...

    @overload
    def __getattr__(self, name: Literal["_model_with_runtime_state"]) -> Callable[..., ModWebBasePageModel]: ...

    @overload
    def __getattr__(self, name: Literal["_mutate_app"]) -> AppMutationHandler: ...

    @overload
    def __getattr__(self, name: Literal["_mutate_mod"]) -> Callable[..., Awaitable[NodeModMutationResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_run_with_loading_button"]
    ) -> LoadingButtonHandler: ...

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
    def __getattr__(self, name: Literal["_node_bot_avatar_uri"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_node_bot_user_id"]) -> Callable[..., int | None]: ...

    @overload
    def __getattr__(self, name: Literal["_persist_uploaded_file"]) -> Callable[..., Awaitable[Path]]: ...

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
    def __getattr__(self, name: Literal["_register_timer_cleanup"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_app_mutation_async"]
    ) -> RemoteAppMutation: ...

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
        self, name: Literal["_remote_config_list_async"]
    ) -> Callable[..., Awaitable[ConfigCatalogue]]: ...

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
    def __getattr__(
        self, name: Literal["_remote_execute_console_action_async"]
    ) -> Callable[..., Awaitable[NodeConsoleActionExecutionResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_mod_list_async"]
    ) -> Callable[..., Awaitable[NodeModList]]: ...

    @overload
    def __getattr__(self, name: Literal["_remote_node_link"]) -> Callable[..., ModWebNodeLink]: ...

    @overload
    def __getattr__(self, name: Literal["_node_is_portal"]) -> Callable[[ModWebNodeLink], bool]: ...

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
    def __getattr__(
        self, name: Literal["_remote_blueprint_upload_async"]
    ) -> Callable[..., Awaitable[NodeBlueprintMutationResult]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_save_list_async"]
    ) -> Callable[..., Awaitable[NodeSaveList]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_setting_list_async"]
    ) -> Callable[..., Awaitable[NodeSettingList]]: ...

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
    def __getattr__(self, name: Literal["_render_chat_section"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_config_editor"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(
        self, name: Literal["_render_console_editor"]
    ) -> Callable[..., Callable[[ModWebBasePageModel], None] | None]: ...

    @overload
    def __getattr__(self, name: Literal["_render_error_page"]) -> Callable[..., NoReturn]: ...

    @overload
    def __getattr__(self, name: Literal["_render_forbidden_page"]) -> Callable[..., NoReturn]: ...

    @overload
    def __getattr__(self, name: Literal["_render_flat_tab_empty_state"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(
        self, name: Literal["_render_flat_tab_header"]
    ) -> Callable[..., tuple[Label | None, Label | None]]: ...

    @overload
    def __getattr__(self, name: Literal["status_recovery"]) -> Callable[[Request, str, str | None], Awaitable[StatusRecoveryState]]: ...

    @overload
    def __getattr__(self, name: Literal["browser_identity"]) -> Callable[[Request], BrowserIdentity]: ...

    @overload
    def __getattr__(self, name: Literal["browser_identity_for"]) -> BrowserIdentityPresenter: ...

    @overload
    def __getattr__(self, name: Literal["about_configuration"]) -> Callable[[Request], AboutConfiguration]: ...

    @overload
    def __getattr__(self, name: Literal["dev_error_page"]) -> Callable[[str], _ModWebStatusPageConfig]: ...

    @overload
    def __getattr__(self, name: Literal["sign_in_configuration"]) -> Callable[[str], SignInConfiguration]: ...

    @overload
    def __getattr__(self, name: Literal["sign_in_nodes"]) -> Callable[[], Awaitable[tuple[SignInNode, ...]]]: ...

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
    def __getattr__(self, name: Literal["_render_node_mods_page"]) -> Callable[..., Awaitable[None]]: ...

    @overload
    def __getattr__(self, name: Literal["_render_app_workspace"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_node_error_is_transient"]
    ) -> Callable[[BaseException], bool]: ...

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
    def __getattr__(self, name: Literal["_replace_browser_search_query"]) -> Callable[..., None]: ...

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
    def __getattr__(self, name: Literal["_set_optional_badge_state"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_settings_card_description"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_start_download"]) -> Callable[..., Awaitable[None]]: ...

    @overload
    def __getattr__(self, name: Literal["_system_cpu_entry"]) -> Callable[..., tuple[str, BadgeTone]]: ...

    @overload
    def __getattr__(self, name: Literal["_system_ram_entry"]) -> Callable[..., tuple[str, BadgeTone]]: ...

    @overload
    def __getattr__(self, name: Literal["_system_storage_entry"]) -> Callable[..., tuple[str, BadgeTone]]: ...

    @overload
    def __getattr__(self, name: Literal["_tab_section_body_classes"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_warn_page_section_load_failure"]) -> Callable[..., None]: ...

    @overload
    def __getattr__(self, name: Literal["_user_avatar_markup"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_user_avatar_uri"]) -> Callable[..., str]: ...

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

    def signed_in(self, request: Request) -> bool:
        return self._auth.enabled and self._auth.current_user(request) is not None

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

    async def workspace_access(
        self, request: Request, node_name: str, *, level: Power_Level = Power_Level.visitor
    ) -> tuple[ModWebUser, ModWebNodeLink]:
        def resolve() -> tuple[ModWebUser, ModWebNodeLink]:
            user = self._require_http_user(request=request, required_level=level)
            return user, self._remote_node_link(node_name)

        return await run_blocking(resolve)

    def _require_http_user(self, *, request: Request, required_level: Power_Level) -> ModWebUser:
        if not self._auth.enabled:
            raise _http_exception(503, "Discord OAuth is not configured for the mod web UI.")
        user: ModWebUser | None = self._auth.current_user(request)
        if user is None:
            raise _http_exception(401, "Discord login is required.")
        if self._acl is None:
            raise _http_exception(503, "Mod web permissions are not available.")
        self._require_user_level(user=user, required_level=required_level)
        return user

    def _user_has_level(self, user: ModWebUser, required_level: Power_Level) -> bool:
        return self._backend.user_has_level(user_id=user.discord_id, required_level=required_level)

    def _can_use_blueprints(self, user: ModWebUser, app: NodeAppEntry) -> bool:
        return app.supports_blueprints and self._user_has_level(user, BLUEPRINT_ACCESS)

    def _require_user_level(self, *, user: ModWebUser, required_level: Power_Level) -> None:
        if not self._user_has_level(user, required_level):
            raise _http_exception(
                403,
                f"Insufficient level: {self._user_level(user).name.title()} < {required_level.name.title()}",
            )

    def _user_level(self, user: ModWebUser) -> Power_Level:
        return self._backend.user_level(user_id=user.discord_id)

    def _user_level_label(self, user: ModWebUser) -> str:
        return self._user_level(user).name.title()

    def _user_level_tone(self, user: ModWebUser) -> BadgeTone:
        level: Power_Level = self._user_level(user)
        if level >= Power_Level.sudo:
            return "red"
        if level >= Power_Level.admin:
            return "purple"
        if level >= Power_Level.user:
            return "black"
        return "grey"


__all__: tuple[str, ...] = ("ModWebServiceSupport",)
