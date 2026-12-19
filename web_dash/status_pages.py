"""StatusPages UI helpers."""

from __future__ import annotations

from dataclasses import replace
from functools import lru_cache
from typing import NoReturn, assert_never
from urllib.parse import quote

import identity

from apps._install_types import AppInstallProfile
from fastapi import HTTPException, Request
from node_api.route_contracts import high_node_latency
from starlette.exceptions import HTTPException as StarletteHTTPException
from web_api.about_routes import AboutApplication, AboutConfiguration
from web_api.browser import BrowserIdentity, BrowserUtilityLink, safe_next_path, sign_in_url
from web_api.preview_routes import (
    FRONTEND_FAILURE_PREVIEWS, HTTP_ERROR_PREVIEW_STATUSES, SIGN_IN_ERROR_PREVIEWS,
    DevPreviewConfiguration, ErrorPagePreview, FrontendFailurePreview, SignInPagePreview,
)
from web_api.status_content import exception_detail_text, http_error_configuration
from web_api.status_models import StatusPageDocument, StatusPageError
from web_api.status_pages import status_page_response
from web_api.signin_routes import (
    SignInAdministrator,
    SignInAdministratorGroup,
    SignInConfiguration,
    SignInDevelopmentLevel,
    SignInNode,
    SignInNodeState,
)

# ruff: noqa: F403, F405
from .status_support import *
from .browser import browser_deployment
from .remote_node_monitor import RemoteNodeAvailability
from .ui_helpers import ModWebUiHelpersMixin
from .utils import _app_display_name


class ModWebStatusPagesMixin(ModWebStatusFeatureSupport):
    @staticmethod
    def _fake_chat_preview_notice_source(source_kind: ChatEndpointKind) -> RelayNoticeSource:
        if source_kind is ChatEndpointKind.APP:
            return RelayNoticeSource.APP_LOG
        if source_kind is ChatEndpointKind.DISCORD_CHANNEL:
            return RelayNoticeSource.DISCORD
        if source_kind is ChatEndpointKind.WEB_SESSION:
            return RelayNoticeSource.WEB
        return RelayNoticeSource.BOT

    def _error_page_config(self, *, title: str, detail: str, app_name: str | None = None) -> _ModWebStatusPageConfig:
        return _ModWebStatusPageConfig(
            title=title,
            support_text="We could not open this view. Try again in a moment, or return home to continue.",
            badge_text="Unavailable",
            badge_tone="red",
            icon_markup=self._error_page_icon_markup(title),
            detail_text=detail,
            detail_label="Details",
            context_label=app_name,
            actions=(_ModWebLinkSpec(label="Home", url=self.index_path()),),
        )

    def _render_error_page(
        self, *, ui: ModWebUi, title: str, detail: str, app_name: str | None = None,
        exception: Exception | None = None, node_name: str | None = None,
    ) -> NoReturn:
        if isinstance(exception, StarletteHTTPException):
            raise exception
        transient = exception is not None and self._remote_node_error_is_transient(exception)
        page = self._error_page_config(title=title, detail=detail, app_name=app_name)
        if transient:
            page = replace(
                page,
                support_text="The connection was interrupted. We will reopen this page when the node is ready.",
                badge_text="Reconnecting", badge_tone="warn",
            )
        raise StatusPageError(
            page, status_code=503 if transient else 500,
            recovery_node=node_name if transient else None,
            recovery_app=app_name if transient and node_name is not None else None,
        ) from exception

    def _remote_node_error_config(
        self, *, node_name: str, exception: Exception, retry_url: str | None = None
    ) -> _ModWebStatusPageConfig:
        return _ModWebStatusPageConfig(
            title="Node reconnecting" if retry_url is not None else "Node unavailable",
            support_text=(
                "The node is restarting or temporarily offline. This page will reconnect automatically."
                if retry_url is not None else self._friendly_remote_node_error_text(exception)
            ),
            badge_text="Reconnecting" if retry_url is not None else "Unavailable",
            badge_tone="warn" if retry_url is not None else "red",
            icon_markup=self._remote_node_unavailable_icon_markup(),
            context_label=node_name,
            actions=(_ModWebLinkSpec(label="Home", url=self.index_path()),),
            retry_url=retry_url,
        )

    def _render_remote_node_unavailable_page(
        self, *, ui: ModWebUi, node_name: str, exception: Exception, retry_url: str | None = None
    ) -> NoReturn:
        if isinstance(exception, StarletteHTTPException):
            raise exception
        transient = self._remote_node_error_is_transient(exception)
        page = self._remote_node_error_config(node_name=node_name, exception=exception, retry_url=retry_url)
        page = replace(page, detail_text=self._exception_detail_text(exception), detail_label="Exception")
        raise StatusPageError(page, status_code=503, recovery_node=node_name if transient else None) from exception

    def _render_node_unavailable_card(self, *, ui: ModWebUi, message: str) -> None:
        with ui.card().classes("mod-card mod-card-empty w-full"):
            with ui.row().classes("w-full items-start gap-4 p-5 flex-wrap"):
                ui.html(self._remote_node_unavailable_icon_markup()).classes("shrink-0")
                with ui.column().classes("min-w-0 gap-1"):
                    ui.label("Node unavailable").classes("text-base font-bold mod-title-small")
                    ui.label(message).classes("text-sm mod-subtitle break-words")
                    ui.label("Will keep trying in the background.").classes(
                        "text-xs uppercase tracking-[0.18em] mod-subtitle"
                    )

    async def _build_framework_error_response(
        self, *, ui: ModWebUi, request: Request, status_code: int, exception: Exception,
    ) -> StarletteResponse:
        if isinstance(exception, StatusPageError):
            page = exception.page
            recovery_node = exception.recovery_node
        else:
            page = self._framework_http_error_config(status_code=status_code, exception=exception)
            recovery_node = None
        if page.retry_url is None and (status_code >= 500 or status_code in {408, 429}):
            page = replace(page, retry_url=self._request_path(request))
        if recovery_node is not None:
            recovery_url = f"/api/status/nodes/{quote(recovery_node, safe='')}"
            if isinstance(exception, StatusPageError) and exception.recovery_app is not None:
                recovery_url += "?" + urlencode({"app_name": exception.recovery_app})
            page = replace(page, recovery_url=recovery_url)
        account: BrowserIdentity | None = None
        try:
            user = await run_blocking(self._auth.current_user, request) if self._auth.enabled else None
            if user is not None and self._acl is not None:
                account = await run_blocking(self.browser_identity_for, user)
        except Exception:
            log.warning("Could not load account navigation for error page", exc_info=True)
        return status_page_response(
            StatusPageDocument(page=page, identity=account, deployment=browser_deployment()),
            status_code=status_code,
            headers=exception.headers if isinstance(exception, StarletteHTTPException) else None,
        )

    def _framework_http_error_config(self, *, status_code: int, exception: Exception) -> _ModWebStatusPageConfig:
        return http_error_configuration(status_code=status_code, exception=exception, home_url=self.index_path())

    @staticmethod
    def _should_render_framework_error_page(*, method: str, path: str, accept_header: str | None) -> bool:
        if method != "GET":
            return False
        if path.startswith(("/_nicegui", "/static", "/api/", "/mod-web/frontend/assets/", "/mod-web/assets/")):
            return False
        if accept_header is None:
            return False
        accept: str = accept_header.casefold()
        return "text/html" in accept

    @staticmethod
    async def _resolve_exception_handler_result(result: object) -> object:
        if inspect.isawaitable(result):
            return await cast(Awaitable[object], result)
        return result

    _exception_detail_text = staticmethod(exception_detail_text)

    @staticmethod
    def _exception_chain(exception: BaseException) -> tuple[BaseException, ...]:
        chain: list[BaseException] = []
        current = exception
        seen_ids: set[int] = set()
        while current is not None and id(current) not in seen_ids:
            chain.append(current)
            seen_ids.add(id(current))
            current: BaseException | None = current.__cause__
        return tuple[BaseException, ...](chain)

    @classmethod
    def _friendly_remote_node_error_text(cls, exception: BaseException) -> str:
        for cause in cls._exception_chain(exception):
            if isinstance(cause, RemoteNodeCircuitOpenError):
                return "This node is recovering from a recent connection failure. Retrying shortly."
            if isinstance(cause, (requests.Timeout, asyncio.TimeoutError)):
                return "This node is taking too long to respond. It may be offline or still waking up."
            if isinstance(cause, (requests.ConnectionError, aiohttp.ClientConnectionError, ConnectionError)):
                return "This node is unreachable right now. It may be offline or still waking up."

        detail: str = str(exception).strip()
        if detail.startswith("Remote node rejected the request:"):
            return "This node answered, but it rejected Yuki's request."
        if detail == "Remote node returned invalid JSON." or detail.startswith("Remote node response must be"):
            return "This node answered, but it sent back something Yuki could not understand."
        return "Yuki could not talk to this node right now. Refresh to try again in a moment."

    @classmethod
    def _remote_node_error_is_transient(cls, exception: BaseException) -> bool:
        return any(
            isinstance(
                cause,
                (
                    RemoteNodeCircuitOpenError,
                    requests.Timeout,
                    requests.ConnectionError,
                    aiohttp.ClientConnectionError,
                    asyncio.TimeoutError,
                    ConnectionError,
                ),
            )
            for cause in cls._exception_chain(exception)
        )

    @staticmethod
    def _remote_node_unavailable_icon_markup() -> str:
        return _status_svg_markup("framework_error.svg", fallback_name="generic_error.svg")

    @staticmethod
    def _generic_error_icon_markup() -> str:
        return _status_svg_markup("generic_error.svg")

    @staticmethod
    def _chat_unavailable_icon_markup() -> str:
        return _status_svg_markup("chat_unavailable.svg", fallback_name="generic_error.svg")

    @staticmethod
    def _access_denied_icon_markup() -> str:
        return _status_svg_markup("access_denied.svg", fallback_name="generic_error.svg")

    @staticmethod
    def _page_unavailable_icon_markup() -> str:
        return _status_svg_markup("page_unavailable.svg", fallback_name="generic_error.svg")

    def _error_page_icon_markup(self, title: str) -> str:
        if title == "Chat unavailable":
            return self._chat_unavailable_icon_markup()
        if title == "Page unavailable":
            return self._page_unavailable_icon_markup()
        return self._generic_error_icon_markup()

    async def _authorised_page_user(
        self, *, ui: ModWebUi, request: Request, required_level: Power_Level
    ) -> ModWebUser | None:
        user = self._auth.current_user(request) if self._auth.enabled else None
        if user is None:
            ui.navigate.to(sign_in_url(self._request_path(request)))
            return None
        if self._acl is None:
            self._render_error_page(
                ui=ui,
                title="Permissions unavailable",
                detail="The mod web UI started without Access_Control attached.",
            )
            return None
        if not self._acl.can(user.discord_id, required_level):
            self._render_forbidden_page(ui=ui, user=user, required_level=required_level)
            return None
        return user

    def signed_in(self, request: Request) -> bool:
        return self._auth.enabled and self._auth.current_user(request) is not None

    def sign_in_configuration(self, next_path: str) -> SignInConfiguration:
        administrators = self._login_administrators()
        return SignInConfiguration(
            mode=(
                "unavailable" if not self._auth.enabled
                else "development" if self._auth.bypass_enabled
                else "discord"
            ),
            next_path=safe_next_path(next_path),
            show_api_actions=self._app_list_api_actions_enabled(next_path),
            development_levels=tuple(
                SignInDevelopmentLevel(name=level.name, label=level.name.title())
                for level in self._auth.bypass_levels
            ) if self._auth.bypass_enabled else (),
            administrator_groups=tuple(
                SignInAdministratorGroup(
                    label=level.name.title(),
                    administrators=tuple(
                        SignInAdministrator(
                            display_name=administrator.display_name,
                            avatar_uri=self._login_administrator_avatar_uri(administrator),
                        )
                        for administrator in administrators if administrator.level is level
                    ),
                )
                for level in self._login_administrator_levels()
            ) if administrators else (),
            information_links=tuple(
                BrowserUtilityLink(label=action.label, href=action.url, new_tab=action.new_tab)
                for action in self._login_information_actions()
            ),
            dev_previews_href="/mod-web/dev/previews" if config.INDEV else None,
            callback_url=self._auth.redirect_url if not self._auth.enabled else None,
        )

    async def sign_in_nodes(self) -> tuple[SignInNode, ...]:
        """Expose bot-node health using shared monitors and latency probes."""
        visible_nodes = tuple(node for node in self._node_links() if not self._node_is_portal(node))
        if not visible_nodes:
            return ()
        has_online_remote = False
        for node in visible_nodes:
            if not node.is_current:
                snapshot = self._remote_node_monitor_snapshot(node=node)
                if snapshot.availability is RemoteNodeAvailability.ONLINE:
                    has_online_remote = True
        latencies = await self._node_api.portal_node_latencies_async() if has_online_remote else {}
        nodes: list[SignInNode] = []
        for node in visible_nodes:
            state: SignInNodeState
            if node.is_current:
                state = "alive"
            else:
                # A node can disconnect while shared latency probes are running.
                snapshot = self._remote_node_monitor_snapshot(node=node)
                match snapshot.availability:
                    case RemoteNodeAvailability.ONLINE:
                        latency_ms = latencies.get(node.node_name)
                        state = "degraded" if high_node_latency(latency_ms) else "alive"
                    case RemoteNodeAvailability.OFFLINE:
                        state = "down"
                    case RemoteNodeAvailability.CONNECTING:
                        state = "checking"
                    case _:
                        assert_never(snapshot.availability)
            nodes.append(SignInNode(
                name=node.node_name,
                label=node.label,
                state=state,
                avatar_uri=self._node_bot_avatar_uri(node_name=node.node_name),
            ))
        return tuple(nodes)

    def _login_administrators(self) -> tuple[_ModWebLoginAdministrator, ...]:
        if self._acl is None:
            return ()
        name_cache = identity.Name_Cache()
        administrators = tuple(
            _ModWebLoginAdministrator(
                user_id=user_id,
                display_name=name_cache.web_display_name(user_id, f"Discord user {user_id}"),
                level=level,
                avatar_hash=name_cache.discord_avatar_hash(user_id),
            )
            for user_id, level in self._acl.explicit_roles().items()
            if level >= Power_Level.admin and user_id not in _LOGIN_CONTACT_EXCLUDED_USER_IDS
        )
        return tuple(
            sorted(
                administrators,
                key=lambda administrator: (
                    -int(administrator.level),
                    administrator.display_name.casefold(),
                    administrator.user_id,
                ),
            )
        )

    @staticmethod
    def _login_administrator_levels() -> tuple[Power_Level, ...]:
        return _LOGIN_ADMINISTRATOR_LEVELS

    @staticmethod
    def _login_administrator_avatar_uri(administrator: _ModWebLoginAdministrator) -> str | None:
        return mod_web_avatars._discord_avatar_uri(
            user_id=administrator.user_id,
            avatar_hash=administrator.avatar_hash,
        )

    @staticmethod
    def _login_information_actions() -> tuple[_ModWebLinkSpec, ...]:
        actions: list[_ModWebLinkSpec] = [
            _ModWebLinkSpec(label="About", url="/auth/about"),
            _ModWebLinkSpec(label="GitHub", url=_MOD_WEB_REPOSITORY_URL, new_tab=True),
        ]
        build_sha: str | None = config.MOD_WEB_BUILD_SHA
        if build_sha is not None:
            actions.append(
                _ModWebLinkSpec(
                    label=f"Build {build_sha[:7]}",
                    url=f"{_MOD_WEB_REPOSITORY_URL}/commit/{build_sha}",
                    new_tab=True,
                )
            )
        return tuple(actions)

    def about_configuration(self, request: Request) -> AboutConfiguration:
        account: BrowserIdentity | None = None
        if self._auth.enabled and self._acl is not None:
            user = self._auth.current_user(request)
            if user is not None:
                account = self.browser_identity_for(user)
        return AboutConfiguration(
            identity=account,
            deployment=browser_deployment(),
            supported_apps=self._about_supported_apps(),
            repository_url=_MOD_WEB_REPOSITORY_URL,
        )

    @staticmethod
    @lru_cache(maxsize=1)
    def _about_supported_apps() -> tuple[AboutApplication, ...]:
        return tuple(
            AboutApplication(scope=scope.value, label=_app_display_name(scope, profile), install_profile=profile)
            for scope in config.AppScopes
            for profile in AppInstallProfile
            if profile.base_scope is None or profile.base_scope == scope
        )

    def dev_preview_configuration(self) -> DevPreviewConfiguration:
        special: dict[str, SignInPagePreview | FrontendFailurePreview] = {
            preview.url: preview for preview in (*SIGN_IN_ERROR_PREVIEWS, *FRONTEND_FAILURE_PREVIEWS)
        }
        return DevPreviewConfiguration(errors=tuple(
            special[action.url] if action.url in special else ErrorPagePreview(
                label=action.label,
                url=action.url,
                page=self._dev_error_page_config(action.url.rsplit("/", 1)[-1]),
            )
            for action in self._dev_error_preview_actions()
            if not action.url.endswith("/config-failure")
        ))

    def _dev_error_page_config(self, preview_id: str) -> _ModWebStatusPageConfig:
        for status in HTTP_ERROR_PREVIEW_STATUSES:
            if preview_id == f"framework-{status.value}":
                exception = HTTPException(status.value, f"Development preview: HTTP {status.value} ({status.phrase}).")
                page = self._framework_http_error_config(status_code=status.value, exception=exception)
                if status.value >= 500 or status.value in {408, 429}:
                    page = replace(page, retry_url=f"/mod-web/dev/error/{preview_id}")
                return page
        match preview_id:
            case "access-denied":
                return self._forbidden_page_config(current_level=Power_Level.guest, required_level=Power_Level.admin)
            case "page-unavailable" | "chat-unavailable" | "chat-stream-websocket":
                title = "Page unavailable" if preview_id == "page-unavailable" else "Chat unavailable"
                detail = (
                    "RuntimeError: Remote chat stream websocket error: preview disconnect"
                    if preview_id == "chat-stream-websocket"
                    else f"RuntimeError: This is a dev preview of the {title.lower()} surface."
                )
                return replace(
                    self._error_page_config(title=title, detail=detail, app_name="dev_preview_alpha"),
                    retry_url=f"/mod-web/dev/error/{preview_id}",
                )
            case "node-unavailable" | "remote-json-invalid" | "remote-timeout" | "remote-rejected":
                exception: Exception
                if preview_id == "node-unavailable":
                    exception = requests.ConnectionError("Dev preview simulated an offline node.")
                elif preview_id == "remote-timeout":
                    exception = requests.Timeout("Dev preview simulated a slow remote node.")
                elif preview_id == "remote-json-invalid":
                    exception = RuntimeError("Remote node returned invalid JSON.")
                else:
                    exception = RuntimeError("Remote node rejected the request: missing scope token.")
                transient = self._remote_node_error_is_transient(exception)
                retry_url = f"/mod-web/dev/error/{preview_id}"
                return replace(
                    self._remote_node_error_config(
                        node_name="erin", exception=exception, retry_url=retry_url if transient else None,
                    ),
                    retry_url=retry_url,
                    recovery_url="/api/status/nodes/erin" if transient else None,
                    detail_text=self._exception_detail_text(exception), detail_label="Exception",
                )
            case "redirect-loop":
                return self._framework_http_error_config(
                    status_code=310,
                    exception=RuntimeError("Remote mod web attempted to redirect this request back to the same URL."),
                )
            case "nicegui-exception" | "refresh-shutdown":
                detail = (
                    "cannot schedule new futures after shutdown" if preview_id == "refresh-shutdown"
                    else f"This is a dev preview of the {preview_id} page exception surface."
                )
                return replace(
                    self._framework_http_error_config(status_code=500, exception=RuntimeError(detail)),
                    retry_url=f"/mod-web/dev/error/{preview_id}",
                )
            case _:
                raise ValueError(f"Unknown error preview: {preview_id}")

    def _render_login_dev_error_preview_card(self, *, ui: ModWebUi) -> None:
        with ui.card().classes("mod-card w-full"):
            with ui.column().classes("gap-4 p-5"):
                with ui.column().classes("gap-1"):
                    ui.label("Dev Previews").classes("text-xl font-bold mod-title-small")
                    ui.label("Test notification styles and error states without breaking a live app page.").classes(
                        "text-sm mod-subtitle"
                    )
                self._action_link(
                    ui=ui, label="Inline Notice Previews", url="/mod-web/dev/inline-previews", compact=True
                )
                with ui.column().classes("gap-2"):
                    ui.label("Toast Previews").classes("mod-stat-label")

                    def _show_notification_preview(preview: _ModWebNotificationPreviewSpec) -> None:
                        for _ in range(preview.repeat_count):
                            ui.notify(
                                preview.message,
                                close_button=preview.close_button,
                                multi_line=preview.multi_line,
                                type=preview.notification_type,
                                timeout=preview.timeout_milliseconds,
                            )

                    def _notification_preview_handler(
                        preview: _ModWebNotificationPreviewSpec,
                    ) -> Callable[[object | None], None]:
                        def _handle_notification_preview(_: object | None = None) -> None:
                            _show_notification_preview(preview)

                        return _handle_notification_preview

                    with ui.row().classes("gap-2 flex-wrap"):
                        for preview in self._dev_notification_preview_actions():
                            ui.button(
                                preview.label,
                                on_click=_notification_preview_handler(preview),
                            ).classes("mod-list-button")
                ui.label("Error Page Previews").classes("mod-stat-label")
                with ui.row().classes("gap-2 flex-wrap"):
                    for action in self._dev_error_preview_actions():
                        self._action_link(
                            ui=ui,
                            label=action.label,
                            url=action.url,
                            compact=True,
                            new_tab=action.new_tab,
                        )

    @staticmethod
    def _dev_notification_preview_actions() -> tuple[_ModWebNotificationPreviewSpec, ...]:
        return (
            _ModWebNotificationPreviewSpec(
                label="Positive Toast",
                message="Positive notification preview.",
                notification_type="positive",
            ),
            _ModWebNotificationPreviewSpec(
                label="Negative Toast",
                message="Negative notification preview.",
                notification_type="negative",
            ),
            _ModWebNotificationPreviewSpec(
                label="Warning Toast",
                message="Warning notification preview.",
                notification_type="warning",
            ),
            _ModWebNotificationPreviewSpec(
                label="Info Toast",
                message="Info notification preview.",
                notification_type="info",
            ),
            _ModWebNotificationPreviewSpec(
                label="Ongoing Toast",
                message="Ongoing notification preview.",
                notification_type="ongoing",
            ),
            _ModWebNotificationPreviewSpec(
                label="Grouped Duplicate",
                message="Intentional grouped duplicate preview.",
                notification_type="info",
                repeat_count=2,
            ),
            _ModWebNotificationPreviewSpec(
                label="Long Multiline",
                message=(
                    "Long multiline notification preview for checking wrapping, spacing, and readability "
                    "when a toast contains more detail than usual."
                ),
                notification_type="warning",
                multi_line=True,
            ),
            _ModWebNotificationPreviewSpec(
                label="Persistent Dismissible",
                message="Persistent notification preview; dismiss it with the button.",
                notification_type="ongoing",
                close_button="Dismiss",
                timeout_milliseconds=0,
            ),
        )

    @staticmethod
    def _dev_error_preview_actions() -> tuple[_ModWebLinkSpec, ...]:
        return (
            _ModWebLinkSpec(label="Access Denied", url="/mod-web/dev/error/access-denied"),
            *(_ModWebLinkSpec(label=preview.label, url=preview.url) for preview in SIGN_IN_ERROR_PREVIEWS),
            _ModWebLinkSpec(label="Page Unavailable", url="/mod-web/dev/error/page-unavailable"),
            _ModWebLinkSpec(label="Chat Unavailable", url="/mod-web/dev/error/chat-unavailable"),
            _ModWebLinkSpec(label="Node Unavailable", url="/mod-web/dev/error/node-unavailable"),
            _ModWebLinkSpec(label="Remote JSON Invalid", url="/mod-web/dev/error/remote-json-invalid"),
            _ModWebLinkSpec(label="Remote Timeout", url="/mod-web/dev/error/remote-timeout"),
            _ModWebLinkSpec(label="Remote Rejected", url="/mod-web/dev/error/remote-rejected"),
            _ModWebLinkSpec(label="Redirect Loop 310", url="/mod-web/dev/error/redirect-loop"),
            *(_ModWebLinkSpec(label=f"HTTP {status.value} · {status.phrase}", url=f"/mod-web/dev/error/framework-{status.value}")
              for status in HTTP_ERROR_PREVIEW_STATUSES),
            *(_ModWebLinkSpec(label=preview.label, url=preview.url) for preview in FRONTEND_FAILURE_PREVIEWS),
            _ModWebLinkSpec(label="NiceGUI Exception", url="/mod-web/dev/error/nicegui-exception"),
            _ModWebLinkSpec(label="Refresh Shutdown", url="/mod-web/dev/error/refresh-shutdown"),
            _ModWebLinkSpec(label="Config Fail Toasts", url="/mod-web/dev/error/config-failure"),
            _ModWebLinkSpec(label="Chat Stream WS", url="/mod-web/dev/error/chat-stream-websocket"),
        )

    def _forbidden_page_config(
        self, *, current_level: Power_Level, required_level: Power_Level
    ) -> _ModWebStatusPageConfig:
        return _ModWebStatusPageConfig(
            title="Access denied",
            support_text="Your current sign-in level does not allow access to this page.",
            badge_text="Restricted",
            badge_tone="warn",
            icon_markup=self._access_denied_icon_markup(),
            detail_text=f"{current_level.name.title()} access is below {required_level.name.title()}.",
            detail_label="Required Access",
            actions=(_ModWebLinkSpec(label="Home", url=self.index_path()),),
        )

    def _render_forbidden_page(self, *, ui: ModWebUi, user: ModWebUser, required_level: Power_Level) -> NoReturn:
        current_level = self._acl.level_of(user.discord_id) if self._acl is not None else Power_Level.guest
        raise StatusPageError(
            self._forbidden_page_config(current_level=current_level, required_level=required_level), status_code=403
        )

    def _render_user_header(
        self, *, ui: ModWebUi, user: ModWebUser, requested_utility: str | None = None
    ) -> None:
        display_name: str = self._web_display_name(user)
        avatar_uri: str = self._user_avatar_uri(user)
        self._render_user_transfer_overlay(ui=ui, user=user)
        with ui.element("div").classes("w-full mod-user-header-surface").style(self._user_header_surface_style()):
            with ui.column().classes("w-full h-full justify-between gap-2"):
                with ui.row().classes("items-center gap-2 no-wrap min-w-0"):
                    ui.html(self._user_avatar_markup(avatar_uri=avatar_uri, display_name=display_name))
                    with ui.column().classes("gap-1 min-w-0"):
                        ui.label(f"{display_name}").classes("text-sm text-white break-all leading-none")
                        self._badge(ui=ui, text=self._user_level_label(user), tone=self._user_level_tone(user))
                with ui.row().classes("w-full mod-user-plate-actions"):
                    self._render_user_home_button(ui=ui, user=user)
                    self._render_user_utility_launcher(
                        ui=ui,
                        user=user,
                        requested_utility=requested_utility,
                        include_mirrors=(
                            self._user_has_level(user, Power_Level.user) and config.mirror_hosting_enabled()
                        ),
                    )

    def _render_user_home_button(self, *, ui: ModWebUi, user: ModWebUser) -> None:
        def _handle_home_click(_: object | None = None) -> None:
            self._navigate_home(ui=ui, user=user)

        home_button = ui.button("", on_click=_handle_home_click).props(
            "icon=home flat aria-label=Home"
        ).classes(
            f"{_USER_HEADER_ICON_BUTTON_CLASSES} mod-user-home-button"
        )
        ModWebUiHelpersMixin._attach_badge_tooltip(ui=ui, target=home_button, text="Home")

    def _navigate_home(self, *, ui: ModWebUi, user: ModWebUser) -> bool:
        active_upload: bool = any(
            item.kind is ModWebNotificationTrayItemKind.UPLOAD
            and item.state is ModWebNotificationTrayItemState.ACTIVE
            for item in self._backend.user_transfer_items(user_id=user.discord_id)
        )
        if active_upload:
            ui.notify(
                "An upload is still in progress. Stay on this page until it completes or fails.",
                type="warning",
            )
            return False
        ui.navigate.to(self.index_path())
        return True
