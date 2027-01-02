from __future__ import annotations

import threading
from collections.abc import Awaitable, Callable, Mapping
from typing import Literal, Protocol, overload
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import aiohttp
from fastapi import Request
from fastapi.responses import RedirectResponse
from hikari.impl.gateway_bot import GatewayBot
from starlette.responses import Response as StarletteResponse

import config
from _async_utils import run_blocking
from _manager import App_Manager, ManagedApp
from _security import Access_Control, Power_Level
from apps._blueprint_models import NodeBlueprintList, NodeBlueprintMutationResult
from apps._config_models import ConfigCatalogue
from apps._mod_catalog import ModSourceKind
from mirror_service import MirrorService
from mod_web_auth import ModWebAuthService, ModWebUser
from node_api.app_installer import NodeAppInstallerSettingsMutationResult, NodeAppInstallerSettingsState
from node_api.app_state import (
    NodeAppEntry,
    NodeAppMutationRequest,
    NodeAppMutationResult,
    NodeAppRuntimeSummary,
    NodeAppStateStreamEvent,
)
from node_api.chat_service import WebChatRelayPublisher
from node_api.console import NodeConsoleActionExecutionResult, NodeConsoleActionList, NodeConsoleStdoutSnapshot
from node_api.files import NodeSaveList
from node_api.mod import NodeModEntry, NodeModList
from node_api.node import (
    NodeCapacityMutationResult,
    NodeDiscordSettingsMutationResult,
    NodeDiskManagementState,
    NodeDiskSettingsMutationResult,
    NodeFontSourceSettingsMutationResult,
)
from node_api.realtime_service import NodeRealtimeService
from node_api.service import NodeApiService
from node_api.settings import NodeSettingList, NodeSettingMutationResult, NodeSettingsActionResult
from node_api.system import (
    NodeRestartScheduleState,
    NodeRestartState,
    NodeSystemAction,
    NodeSystemActionResult,
    NodeSystemCapabilities,
    NodeSystemHistory,
    NodeSystemLogCatalog,
    NodeSystemLogTail,
    NodeSystemSummary,
)
from node_auth import NodeApiScope
from restart_targets import RestartTarget
from user_preferences import ModWebUserSettings
from web_api.about_routes import AboutConfiguration
from web_api.browser import BrowserIdentity, browser_request_path
from web_api.signin_routes import SignInConfiguration, SignInNode
from web_api.status_models import StatusPageConfiguration, StatusRecoveryState
from web_api.theme import BadgeTone

from .backend import ModWebDashboardBackend
from .constants import _APP_LIST_API_QUERY_PARAM, _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS
from .node_transport import NodeHttpTransport
from .remote_node_monitor import (
    RemoteNodeMonitor,
    RemoteNodeMonitorSnapshot,
    node_state_source,
)
from .stream_broker import (
    ConsoleStreamKey,
    RemoteAppStreamKey,
    RemoteChatStreamKey,
    SharedAsyncStreamBroker,
)
from .types import (
    ModWebConsoleStdoutUpdate,
    ModWebNodeLink,
    RemoteChatBrokerEvent,
)
from .user_plate import UserPlateLinks, available_user_plate_links
from .utils import _http_exception


class BrowserIdentityPresenter(Protocol):
    def __call__(
        self, user: ModWebUser, *, settings: ModWebUserSettings | None = None,
        links: UserPlateLinks | None = None,
    ) -> BrowserIdentity: ...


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

    def _record_remote_node_success(self, node: ModWebNodeLink) -> None:
        return self._node_transport.record_success(node)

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
    def _mod_client_requirement(entry: NodeModEntry) -> Literal["Required", "Optional"] | None:
        if entry.client_required:
            return "Required"
        if entry.source is ModSourceKind.SCS_SERVER_PACKAGES:
            return "Optional"
        return None

    @overload
    def __getattr__(self, name: Literal["begin_shutdown"]) -> Callable[[], None]: ...

    @overload
    def __getattr__(self, name: Literal["_mirror_service"]) -> Callable[..., MirrorService]: ...

    @overload
    def __getattr__(self, name: Literal["_current_node_link"]) -> Callable[..., ModWebNodeLink]: ...

    @overload
    def __getattr__(self, name: Literal["_chat_room_app"]) -> Callable[..., object | None]: ...

    @overload
    def __getattr__(self, name: Literal["_create_remote_app_state_subscription"]) -> Callable[..., Callable[[], None]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_create_remote_console_stdout_subscription"]
    ) -> Callable[..., Callable[[], None]]: ...

    @overload
    def __getattr__(self, name: Literal["_download_query"]) -> Callable[..., dict[str, object]]: ...

    @overload
    def __getattr__(self, name: Literal["_default_mod_web_node_name"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_friendly_remote_node_error_text"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(
        self, name: Literal["_known_bot_snapshots"]
    ) -> Callable[..., tuple[config.BotMetadataSnapshot, ...]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_known_bot_snapshot_for_node"]
    ) -> Callable[..., config.BotMetadataSnapshot | None]: ...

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
    def __getattr__(self, name: Literal["_node_links"]) -> Callable[..., tuple[ModWebNodeLink, ...]]: ...

    @overload
    def __getattr__(self, name: Literal["_node_role_color_hex"]) -> Callable[..., str | None]: ...

    @overload
    def __getattr__(self, name: Literal["_node_bot_avatar_uri"]) -> Callable[..., str]: ...

    @overload
    def __getattr__(self, name: Literal["_node_bot_user_id"]) -> Callable[..., int | None]: ...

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
    def __getattr__(self, name: Literal["_resolved_app_color_hex"]) -> Callable[..., str | None]: ...

    @overload
    def __getattr__(self, name: Literal["_resolved_remote_app_entry"]) -> Callable[[NodeAppEntry], NodeAppEntry]: ...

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
        self, name: Literal["_remote_console_action_list_async"]
    ) -> Callable[..., Awaitable[NodeConsoleActionList]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_console_stdout_async"]
    ) -> Callable[..., Awaitable[NodeConsoleStdoutSnapshot]]: ...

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
    def __getattr__(self, name: Literal["status_recovery"]) -> Callable[[Request, str, str | None], Awaitable[StatusRecoveryState]]: ...

    @overload
    def __getattr__(self, name: Literal["browser_identity"]) -> Callable[[Request], BrowserIdentity]: ...

    @overload
    def __getattr__(self, name: Literal["browser_identity_for"]) -> BrowserIdentityPresenter: ...

    @overload
    def __getattr__(self, name: Literal["about_configuration"]) -> Callable[[Request], AboutConfiguration]: ...

    @overload
    def __getattr__(self, name: Literal["dev_error_page"]) -> Callable[[str], StatusPageConfiguration]: ...

    @overload
    def __getattr__(self, name: Literal["sign_in_configuration"]) -> Callable[[str], SignInConfiguration]: ...

    @overload
    def __getattr__(self, name: Literal["sign_in_nodes"]) -> Callable[[], Awaitable[tuple[SignInNode, ...]]]: ...

    @overload
    def __getattr__(
        self, name: Literal["_remote_node_error_is_transient"]
    ) -> Callable[[BaseException], bool]: ...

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

    def _user_plate_links(self, user: ModWebUser) -> UserPlateLinks:
        return available_user_plate_links(
            level=self._user_level(user),
            include_mirrors=config.mirror_hosting_enabled(),
            indev=config.INDEV,
        )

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
