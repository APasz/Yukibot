# pyright: reportUnusedFunction=false

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from typing import Literal, cast
from urllib.parse import quote, urlencode, urlsplit

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import Response as StarletteResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

import config
from _async_utils import run_blocking
from _security import Access_Control, Power_Level
from apps._names import NAMES_DOWNLOAD_ROUTE
from apps._recipe_models import ITEM_ICON_SUFFIX, RECIPES_ROUTE
from apps.minecraft.pack_export import PackFormat, PackPurpose
from computercraft_mirror import COMPUTERCRAFT_MIRROR_INSTALLER
from font_assets import font_assets
from mirror_models import MirrorError, MirrorRevisionUnavailable
from mod_web_auth import ModWebAuthError, ModWebSessionPersistence
from node_api.mod import (
    mod_download_scopes,
    reject_download_publication,
    required_mod_download_level,
)
from node_api.settings import NodeSettingWriteRequest
from node_auth import NodeApiScope
from web_api.about_routes import create_about_router
from web_api.users_routes import create_users_router
from web_api.aliases_routes import create_aliases_router
from web_api.app_installer_routes import create_app_installer_router
from web_api.artwork_routes import create_artwork_router
from web_api.blueprint_routes import create_blueprint_router
from web_api.browser import (
    BROWSER_NO_STORE_HEADERS,
    BrowserBodyLimitMiddleware,
    BrowserFormRoute,
    browser_log_url,
    safe_next_path,
    sign_in_url,
)
from web_api.browser_contracts import MAP_ERROR_REPORT_PATH, PORTAL_CONNECTION_REPORT_PATH
from web_api.chat_routes import create_chat_router
from web_api.config_routes import create_config_router
from web_api.currency_routes import create_currency_router
from web_api.discord_time_routes import create_discord_time_router
from web_api.frontend_assets import ASSET_PREFIX, IMMUTABLE_CACHE_CONTROL
from web_api.generation_routes import create_generation_router
from web_api.home_routes import create_home_router
from web_api.map_routes import create_map_router
from web_api.mirrors_routes import create_mirrors_router
from web_api.mod_routes import create_mod_router
from web_api.monitor_routes import create_monitor_router
from web_api.name_routes import create_name_router
from web_api.network_bandwidth import (
    PORTAL_BANDWIDTH_PREFIX,
    create_bandwidth_transfer_router,
)
from web_api.network_routes import create_network_router
from web_api.preview_routes import create_preview_router
from web_api.properties_routes import create_properties_router
from web_api.recipe_routes import create_recipe_router
from web_api.save_routes import create_save_router
from web_api.signin_routes import create_signin_router
from web_api.standard_drinks_routes import create_standard_drinks_router
from web_api.status_models import StatusPageError
from web_api.status_pages import STATUS_PAGE_HEADER
from web_api.status_routes import create_status_router
from web_api.transfer_routes import create_transfer_router
from web_api.unit_routes import create_unit_router
from web_api.update_routes import create_update_router
from web_api.user_settings_routes import create_user_settings_router
from web_api.workspace_routes import create_workspace_router

from .app_configs import ModWebConfigsMixin
from .app_installer import ModWebAppInstallerMixin
from .app_maps import ModWebMapsMixin
from .app_mods import ModWebModsMixin
from .app_names import ModWebNamesMixin
from .app_properties import ModWebPropertiesMixin, node_request
from .app_saves import ModWebSavesMixin
from .avatars import FALLBACK_AVATAR_PATH, fallback_avatar_revision, fallback_avatar_svg
from .chat import ModWebChatMixin
from .constants import (
    _PORTAL_HEALTH_PATH,
    _PORTAL_NODE_LATENCIES_PATH,
    _REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT,
    _SAME_ORIGIN_NODE_PROXY_BASE,
    log,
    traffic_log,
)
from .home_frontend import ModWebHomeFrontendMixin
from .mirrors import ModWebMirrorsMixin
from .monitoring import ModWebMonitoringMixin
from .network_service import ModWebNetworkMixin
from .status_aliases import ModWebStatusAliasesMixin
from .status_pages import ModWebStatusPagesMixin
from .status_user_settings import ModWebStatusUserSettingsMixin
from .user_plate import DEV_PREVIEWS_LEVEL
from .utils import _http_exception

_REPLACED_DOCUMENT_HEADERS = frozenset({
    b"content-length", b"content-type", b"content-encoding", b"transfer-encoding",
    b"etag", b"last-modified", b"content-range", b"accept-ranges", b"cache-control",
    STATUS_PAGE_HEADER.lower().encode("ascii"),
})


class _ModWebClientMapErrorReport(BaseModel):
    context: str
    message: str
    stack: str | None = None
    page_path: str | None = None
    app_name: str | None = None
    node_name: str | None = None
    map_api_url: str | None = None
    public_map_url: str | None = None

    model_config = ConfigDict(str_strip_whitespace=False)


class _ModWebConnectionReport(BaseModel):
    event: Literal["initial", "reconnected"]
    reconnect_attempts: int = Field(ge=0, le=100000)
    outage_ms: float = Field(ge=0, allow_inf_nan=False)
    effective_type: Literal["slow-2g", "2g", "3g", "4g"] | None = None
    downlink_mbps: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    rtt_ms: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    save_data: bool | None = None
    transport: Literal["websocket", "polling", "webtransport"] | None = None

    model_config = ConfigDict(extra="forbid", strict=True)


class _ModWebGZipMiddleware(GZipMiddleware):
    _EXCLUDED_PATH_PREFIXES: tuple[str, ...] = (
        "/mod-web/assets/fonts/",
        ASSET_PREFIX,
    )
    _EXCLUDED_API_SUFFIXES = ("/download", "/mods/archive", "/logs/archive", RECIPES_ROUTE + ITEM_ICON_SUFFIX)

    @classmethod
    def _should_skip_compression(cls, path: str) -> bool:
        # Both hops must preserve byte offsets, Content-Length and ETags for resumable files.
        if path.startswith(cls._EXCLUDED_PATH_PREFIXES):
            return True
        if not path.startswith(("/api/node/", "/api/workspace/", f"{_SAME_ORIGIN_NODE_PROXY_BASE}/")):
            return False
        return path.endswith(cls._EXCLUDED_API_SUFFIXES) or ("/map/worlds/" in path and "/tiles/" in path)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            path = scope.get("path")
            if isinstance(path, str) and self._should_skip_compression(path):
                await self.app(scope, receive, send)
                return
        await super().__call__(scope, receive, send)


class ModWebRoutesMixin(
    ModWebNetworkMixin,
    ModWebStatusAliasesMixin,
    ModWebStatusPagesMixin,
    ModWebStatusUserSettingsMixin,
    ModWebAppInstallerMixin,
    ModWebMirrorsMixin,
    ModWebHomeFrontendMixin,
    ModWebMonitoringMixin,
    ModWebChatMixin,
    ModWebPropertiesMixin,
    ModWebConfigsMixin,
    ModWebMapsMixin,
    ModWebNamesMixin,
    ModWebSavesMixin,
    ModWebModsMixin,
):
    @staticmethod
    def _is_self_redirect_target(*, request: Request, location: str) -> bool:
        if not location:
            return False
        target = urlsplit(location)
        url = request.url
        if (target.scheme or target.netloc) and (target.scheme, target.netloc) != (url.scheme, url.netloc):
            return False
        return (target.path or "/") == url.path and target.query == url.query

    def _is_page_request(self, request: Request) -> bool:
        return self._should_render_framework_error_page(
            method=request.method, path=request.url.path, accept_header=request.headers.get("accept"),
        )

    async def _portal_redirect(self, request: Request) -> StarletteResponse | None:
        if config.DATA_AUTHORITY_MODE is not config.DataAuthorityMode.REMOTE:
            return None
        redirect = await run_blocking(self._remote_portal_redirect, request)
        if redirect is None:
            return None
        location = redirect.headers["location"]
        target = browser_log_url(location)
        if self._is_self_redirect_target(request=request, location=location):
            traffic_log.warning(
                "Remote mod web redirect loop avoided: method=%s path=%s target=%s",
                request.method, request.url.path, target,
            )
            return await self._build_framework_error_response(
                request=request, status_code=310,
                exception=RuntimeError("Remote mod web attempted to redirect this request back to the same URL."),
            )
        traffic_log.info(
            "Remote mod web redirect: method=%s path=%s target=%s", request.method, request.url.path, target,
        )
        redirect.headers.update(BROWSER_NO_STORE_HEADERS)
        return redirect

    async def _replace_error_document(
        self, request: Request, status: int, headers: Headers,
    ) -> StarletteResponse | None:
        if STATUS_PAGE_HEADER in headers or not headers.get("content-type", "").startswith("text/html"):
            return None
        replacement = await self._build_framework_error_response(
            request=request, status_code=status, exception=RuntimeError("The page could not finish loading."),
        )
        replacement.raw_headers.extend(
            (key, value) for key, value in headers.raw if key.lower() not in _REPLACED_DOCUMENT_HEADERS
        )
        return replacement

    def _portal_middleware(self, app: ASGIApp) -> ASGIApp:
        """Keep streaming sends and disconnects on the original ASGI connection."""
        async def handle(scope: Scope, receive: Receive, send: Send) -> None:
            if scope["type"] != "http":
                await app(scope, receive, send)
                return

            path, method = cast(str, scope["path"]), cast(str, scope["method"])
            is_node = path.startswith("/api/node")
            is_portal = config.ACTIVE_BOT_PROFILE.name is config.BotProfileName.PORTAL
            if is_portal and path.startswith("/api/") and not is_node:
                await app(scope, receive, send)
                return

            request = Request(scope, receive)
            if method in ("GET", "HEAD") and not is_node and path != _PORTAL_HEALTH_PATH:
                redirect = await self._portal_redirect(request)
                if redirect is not None:
                    await redirect(scope, receive, send)
                    return

            replaced = False

            async def send_response(message: Message) -> None:
                nonlocal replaced
                if replaced:
                    return
                if message["type"] == "http.response.start":
                    status = cast(int, message["status"])
                    if is_node or path == "/" or path.startswith("/mod-web"):
                        traffic_log.info("Mod web request: method=%s path=%s status=%s", method, path, status)
                    if status >= 400 and self._is_page_request(request):
                        replacement = await self._replace_error_document(request, status, Headers(scope=message))
                        if replacement is not None:
                            replaced = True
                            await replacement(scope, receive, send)
                            return
                await send(message)

            await app(scope, receive, send_response)

        return handle

    def authorize_dev_previews(self, request: Request) -> None:
        self._require_http_user(request=request, required_level=DEV_PREVIEWS_LEVEL)

    def register_routes(self, app: FastAPI) -> None:
        """Mount browser and node endpoints on the host application."""
        app.add_middleware(_ModWebGZipMiddleware, minimum_size=500, compresslevel=6)
        app.add_middleware(BrowserBodyLimitMiddleware)
        app.include_router(create_network_router(self))
        app.include_router(create_home_router(self))
        app.include_router(create_chat_router(self))
        app.include_router(create_transfer_router(self._backend.transfers, self.authorize_utility))
        app.include_router(create_workspace_router(self))
        app.include_router(create_properties_router(self))
        app.include_router(create_mod_router(self))
        app.include_router(create_config_router(self))
        app.include_router(create_map_router(self))
        app.include_router(create_update_router(self))
        app.include_router(create_artwork_router(self))
        app.include_router(create_blueprint_router(self))
        app.include_router(create_generation_router(self))
        app.include_router(create_recipe_router(self))
        app.include_router(create_name_router(self))
        app.include_router(create_save_router(self))
        app.include_router(create_monitor_router(self))
        app.include_router(create_preview_router(
            self.authorize_dev_previews, self.dev_error_page, self.preview_chat_messages,
        ))
        app.include_router(create_status_router(self.status_recovery))
        app.include_router(create_aliases_router(self))
        app.include_router(create_users_router(self))
        app.include_router(create_user_settings_router(self))
        app.include_router(create_standard_drinks_router(self))
        app.include_router(create_currency_router(self))
        app.include_router(create_discord_time_router(self))
        app.include_router(create_unit_router(self))
        app.include_router(create_app_installer_router(self))
        if config.mirror_hosting_enabled():
            app.include_router(create_mirrors_router(self))
        app.include_router(create_about_router(self.about_configuration))
        app.include_router(create_signin_router(
            self.signed_in, self.sign_in_configuration, self.sign_in_nodes
        ))
        app.include_router(
            create_bandwidth_transfer_router(
                self._node_api.bandwidth, prefix=PORTAL_BANDWIDTH_PREFIX
            )
        )

        app.add_middleware(self._portal_middleware)

        @app.exception_handler(StatusPageError)
        async def _status_page_error(request: Request, exception: StatusPageError) -> StarletteResponse:
            return await self._build_framework_error_response(
                request=request, status_code=exception.status_code, exception=exception,
            )

        @app.exception_handler(StarletteHTTPException)
        async def _http_error(request: Request, exception: StarletteHTTPException) -> StarletteResponse:
            if not self._is_page_request(request):
                return await http_exception_handler(request, exception)
            return await self._build_framework_error_response(
                request=request, status_code=exception.status_code, exception=exception,
            )

        @app.exception_handler(RequestValidationError)
        async def _validation_error(request: Request, exception: RequestValidationError) -> StarletteResponse:
            if not self._is_page_request(request):
                return await request_validation_exception_handler(request, exception)
            return await self._build_framework_error_response(request=request, status_code=422, exception=exception)

        @app.exception_handler(Exception)
        async def _unexpected_error(request: Request, exception: Exception) -> StarletteResponse:
            if not self._is_page_request(request):
                raise exception
            return await self._build_framework_error_response(request=request, status_code=500, exception=exception)

        self._backend.register_node_api_routes(app)

        @app.get(_PORTAL_HEALTH_PATH)
        async def _portal_health() -> StarletteResponse:
            return StarletteResponse(
                content='{"ok":true}',
                media_type="application/json",
                headers={"Cache-Control": "no-store"},
            )

        @app.post(PORTAL_CONNECTION_REPORT_PATH)
        def _connection_report(report: _ModWebConnectionReport, request: Request) -> dict[str, bool]:
            user = self._require_http_user(request=request, required_level=Power_Level.visitor)
            log.info(
                "Browser connection ready (client-reported): user=%s event=%s transport=%s reconnect_attempts=%s "
                "outage_ms=%.0f effective_type=%s downlink_mbps=%s rtt_ms=%s save_data=%s",
                user.discord_id, report.event, report.transport, report.reconnect_attempts, report.outage_ms,
                report.effective_type, report.downlink_mbps, report.rtt_ms, report.save_data,
            )
            return {"ok": True}

        @app.get(_PORTAL_NODE_LATENCIES_PATH)
        async def _portal_node_latencies(request: Request) -> dict[str, object]:
            if config.ACTIVE_BOT_PROFILE.name is not config.BotProfileName.PORTAL:
                raise _http_exception(404, "Portal node latency measurements are only available on Portal.")
            await run_blocking(self._require_http_user, request=request, required_level=Power_Level.visitor)
            probes = await self._node_api.portal_node_latency_probes_async()
            return {
                "node": config.MOD_WEB_SERVER.node_name,
                "latencies": {node_name: probe.latency_ms for node_name, probe in probes.items()},
                "discord_latencies": {node_name: probe.discord_latency_ms for node_name, probe in probes.items()},
                "discord_service_states": {
                    node_name: probe.discord_service_state.value if probe.discord_service_state is not None else None
                    for node_name, probe in probes.items()
                },
            }

        @app.api_route(FALLBACK_AVATAR_PATH, methods=["GET", "HEAD"], include_in_schema=False)
        def _fallback_avatar(level: str, revision: str) -> StarletteResponse:
            role = Power_Level.__members__.get(level)
            if role is None or revision != fallback_avatar_revision(role):
                raise _http_exception(404, "Avatar not found.")
            return StarletteResponse(
                fallback_avatar_svg(role),
                media_type="image/svg+xml",
                headers={
                    "Cache-Control": IMMUTABLE_CACHE_CONTROL,
                    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
                },
            )

        @app.get("/mod-web/assets/fonts/{asset_path:path}")
        def _font_asset(asset_path: str) -> FileResponse:
            requested_path = font_assets.fonts_root / asset_path
            try:
                resolved_path = requested_path.resolve(strict=True)
            except FileNotFoundError as xcp:
                raise _http_exception(404, "Font asset not found.") from xcp
            fonts_root = font_assets.fonts_root.resolve()
            try:
                resolved_path.relative_to(fonts_root)
            except ValueError as xcp:
                raise _http_exception(404, "Font asset not found.") from xcp
            if resolved_path.suffix.casefold() not in {".woff", ".woff2"} or not resolved_path.is_file():
                raise _http_exception(404, "Font asset not found.")
            return FileResponse(
                path=resolved_path,
                filename=resolved_path.name,
                headers={"Cache-Control": IMMUTABLE_CACHE_CONTROL},
            )

        def login_destination(next_path: str | None, show_api_actions: bool | None) -> str:
            destination = safe_next_path(next_path)
            if self._auth.bypass_enabled and show_api_actions is not None:
                destination = self._app_list_view_url(destination, show_api_actions=show_api_actions)
            return destination

        @app.get("/auth/login")
        def _login(
            next_path: str | None = None, remember: bool = False, show_api_actions: bool | None = None
        ) -> RedirectResponse:
            if not self._auth.enabled:
                return RedirectResponse(sign_in_url(next_path or "/"), status_code=303, headers=BROWSER_NO_STORE_HEADERS)
            return self._auth.login_redirect(
                next_path=login_destination(next_path, show_api_actions),
                persistence=ModWebSessionPersistence.from_remembered(remember),
            )

        @app.get("/auth/dev-login")
        def _dev_login(
            level: str, next_path: str | None = None, remember: bool = False, show_api_actions: bool | None = None
        ) -> RedirectResponse:
            if not self._auth.bypass_enabled:
                raise _http_exception(404, "Dev login is not available.")
            dev_level = Access_Control.parse_level(level)
            if dev_level is None:
                raise _http_exception(400, f"Unknown dev login level: {level}")
            return self._auth.dev_login_response(
                level=dev_level,
                next_path=login_destination(next_path, show_api_actions),
                persistence=ModWebSessionPersistence.from_remembered(remember),
            )

        @app.get("/auth/discord/callback")
        async def _discord_callback(
            request: Request,
            code: str | None = None,
            state: str | None = None,
            error: str | None = None,
        ) -> RedirectResponse:
            try:
                return await self._auth.callback_response(request=request, code=code, state=state, error=error)
            except ModWebAuthError as xcp:
                log.warning("Mod web Discord OAuth callback rejected: %s", xcp)
                retry = {"detail": str(xcp)[:500]}
                if xcp.next_path is not None:
                    retry["next_path"] = xcp.next_path
                if xcp.persistence is not None:
                    retry["remember"] = str(xcp.persistence is ModWebSessionPersistence.REMEMBERED).lower()
                error_url = f"/auth/error?{urlencode(retry)}"
                return RedirectResponse(error_url, status_code=303, headers=BROWSER_NO_STORE_HEADERS)

        @app.get("/auth/logout")
        def _logout(request: Request) -> RedirectResponse:
            self._auth.logout_request(request)
            return self._auth.logout_response()

        @app.post(MAP_ERROR_REPORT_PATH)
        def _client_map_error_report(
            payload: _ModWebClientMapErrorReport,
            request: Request,
        ) -> dict[str, bool]:
            user = self._require_http_user(request=request, required_level=Power_Level.visitor)
            log.warning(
                ("Map client error: user=%s(%s) node=%s app=%s context=%s page=%s map_api=%s public_map=%s message=%s"),
                self._web_display_name(user),
                user.discord_id,
                payload.node_name,
                payload.app_name,
                payload.context,
                payload.page_path,
                payload.map_api_url,
                payload.public_map_url,
                payload.message,
            )
            if payload.stack:
                log.warning("Map client error stack:\n%s", payload.stack)
            return {"ok": True}

        app.include_router(self._node_proxy_router())

        if config.mirror_hosting_enabled():
            mirrors = self._mirror_service()

            @app.get("/mirror/v1/installer.lua")
            def _computercraft_mirror_installer() -> StarletteResponse:
                return StarletteResponse(
                    content=COMPUTERCRAFT_MIRROR_INSTALLER,
                    media_type="text/plain",
                    headers={"Cache-Control": "no-cache"},
                )

            @app.get("/mirror/v1/projects/{project_id}/manifest.json")
            def _mirror_manifest(project_id: str) -> FileResponse:
                try:
                    manifest_path = mirrors.manifest_path(project_id)
                except MirrorError as xcp:
                    raise _http_exception(404, "Mirror project was not found.") from xcp
                if manifest_path is None:
                    raise _http_exception(404, "Mirror snapshot was not found.")
                return FileResponse(
                    path=manifest_path,
                    media_type="application/json",
                    headers={"Cache-Control": "no-cache"},
                )

            @app.get("/mirror/v1/projects/{project_id}/files/{relative_path:path}")
            def _mirror_file(project_id: str, relative_path: str, revision: str | None = None) -> FileResponse:
                try:
                    file_path = mirrors.file_path(
                        project_id=project_id,
                        relative_path=relative_path,
                        revision=revision,
                    )
                except MirrorRevisionUnavailable as xcp:
                    raise _http_exception(409, "Mirror snapshot changed; fetch a new manifest and retry.") from xcp
                except MirrorError as xcp:
                    raise _http_exception(404, "Mirror project was not found.") from xcp
                if file_path is None:
                    raise _http_exception(404, "Mirror file was not found.")
                cache_control = IMMUTABLE_CACHE_CONTROL if revision is not None else "no-cache"
                return FileResponse(
                    path=file_path,
                    media_type="application/octet-stream",
                    headers={"Cache-Control": cache_control},
                )

    def _node_proxy_router(self) -> APIRouter:
        """Preserve same-origin links with the workspace's session and node checks."""
        async def handle_node_errors() -> AsyncIterator[None]:
            with node_request():
                yield

        router = APIRouter(
            prefix=f"{_SAME_ORIGIN_NODE_PROXY_BASE}/{{node_name}}/apps",
            dependencies=[Depends(handle_node_errors, scope="function")],
            route_class=BrowserFormRoute,
        )

        async def download(
            request: Request, node_name: str, app_name: str, suffix: str, *,
            scopes: tuple[NodeApiScope, ...], level: Power_Level = Power_Level.visitor,
            query: Mapping[str, object] | None = None,
        ) -> StarletteResponse:
            user, node = await self.workspace_access(request, node_name, level=level)
            return await self._remote_stream_response_async(
                node=node, user=user, app_name=app_name, request=request,
                path=f"/apps/{quote(app_name, safe='')}/{suffix}", scopes=scopes, query=query,
                timeout=_REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT,
            )

        @router.get("")
        async def _proxy_apps(node_name: str, request: Request) -> dict[str, object]:
            user, node = await self.workspace_access(request, node_name, level=Power_Level.user)
            apps = await self._remote_apps_async(node, user)
            return {"node": node.node_name, "apps": [entry.to_mapping() for entry in apps]}

        @router.get("/{app_name}/mods")
        async def _proxy_mods(node_name: str, app_name: str, request: Request) -> dict[str, object]:
            user, node = await self.workspace_access(request, node_name)
            mods = await self._remote_mod_list_async(node, app_name, user)
            return mods.to_mapping()

        @router.get("/{app_name}/mods/download")
        async def _proxy_mods_download(
            node_name: str,
            app_name: str,
            request: Request,
            enabled_only: bool = False,
            selected_only: bool = False,
            excluded_only: bool = False,
            client_pack: bool = False,
            pack_purpose: PackPurpose | None = None,
            pack_format: PackFormat = PackFormat.GENERIC_ZIP,
            include_kubejs_scripts: bool = True,
            include_servers_dat: bool = True,
            include_options_txt: bool = True,
        ) -> StarletteResponse:
            reject_download_publication(request.query_params)
            mod_names = tuple(request.query_params.getlist("mod_name"))
            query = self._download_query(
                enabled_only=enabled_only,
                selected_only=selected_only,
                excluded_only=excluded_only,
                mod_names=mod_names,
                client_pack=client_pack,
                pack_purpose=pack_purpose,
                pack_format=pack_format,
                include_kubejs_scripts=include_kubejs_scripts,
                include_servers_dat=include_servers_dat,
                include_options_txt=include_options_txt,
            )
            return await download(
                request, node_name, app_name, "mods/download", scopes=mod_download_scopes(pack_purpose),
                level=required_mod_download_level(pack_purpose), query=query,
            )

        router.add_api_route("/{app_name}" + NAMES_DOWNLOAD_ROUTE, self.download_names, methods=["GET"])

        @router.get("/{app_name}/configs")
        async def _proxy_configs(node_name: str, app_name: str, request: Request) -> dict[str, object]:
            user, node = await self.workspace_access(request, node_name)
            app_entry = await self._remote_app_entry_async(node, app_name, user)
            self._require_user_level(user=user, required_level=app_entry.config_read_level)
            configs = await self._remote_config_list_async(node, app_name, user)
            return configs.model_dump(mode="json")

        @router.get("/{app_name}/configs/roots/{root_id}/download")
        async def _proxy_config_root_download(
            node_name: str,
            app_name: str,
            root_id: str,
            request: Request,
        ) -> StarletteResponse:
            return await download(
                request, node_name, app_name, "configs/download",
                scopes=(NodeApiScope.CONFIGS_READ,), query={"root_id": root_id},
            )

        @router.get("/{app_name}/saves")
        async def _proxy_saves(node_name: str, app_name: str, request: Request) -> dict[str, object]:
            user, node = await self.workspace_access(request, node_name, level=Power_Level.user)
            saves = await self._remote_save_list_async(node, app_name, user)
            return saves.to_mapping()

        @router.get("/{app_name}/saves/{save_id:path}/download")
        async def _proxy_save_download(
            node_name: str,
            app_name: str,
            save_id: str,
            request: Request,
        ) -> StarletteResponse:
            return await download(
                request, node_name, app_name, f"saves/{quote(save_id, safe='/')}/download",
                scopes=(NodeApiScope.SAVES_DOWNLOAD,), level=Power_Level.user,
            )

        @router.get("/{app_name}/settings")
        async def _proxy_settings(node_name: str, app_name: str, request: Request) -> dict[str, object]:
            _, settings = await self._workspace_setting_list(request, node_name, app_name)
            return settings.to_mapping()

        @router.put("/{app_name}/settings/{setting_key}")
        async def _proxy_setting_write(
            node_name: str,
            app_name: str,
            setting_key: str,
            payload: dict[str, object],
            request: Request,
        ) -> dict[str, object]:
            user, node = await self.workspace_access(request, node_name, level=Power_Level.user)
            try:
                change = NodeSettingWriteRequest.model_validate(payload)
            except ValidationError:
                raise _http_exception(400, "Setting value is invalid.") from None
            updated = await self._remote_setting_write_async(node, app_name, setting_key, change.value, user)
            if updated.app_name != app_name or updated.setting_key.casefold() != setting_key.casefold():
                raise ValueError("The node returned a different setting.")
            return updated.to_mapping()

        @router.post("/{app_name}/settings/save")
        async def _proxy_settings_save(node_name: str, app_name: str, request: Request) -> dict[str, object]:
            user, node = await self.workspace_access(request, node_name, level=Power_Level.user)
            result = await self._remote_settings_save_async(node, app_name, user)
            return result.to_mapping()

        @router.post("/{app_name}/settings/reload")
        async def _proxy_settings_reload(node_name: str, app_name: str, request: Request) -> dict[str, object]:
            user, node = await self.workspace_access(request, node_name, level=Power_Level.user)
            result = await self._remote_settings_reload_async(node, app_name, user)
            return result.to_mapping()

        @router.get("/{app_name}/mods/{mod_name}/download")
        async def _proxy_mod_download(
            node_name: str,
            app_name: str,
            mod_name: str,
            request: Request,
        ) -> StarletteResponse:
            return await download(
                request, node_name, app_name, f"mods/{quote(mod_name, safe='')}/download",
                scopes=(NodeApiScope.MODS_DOWNLOAD,),
            )

        @router.get("/{app_name}/factorio/mod-settings/download")
        async def _proxy_factorio_mod_settings_download(
            node_name: str,
            app_name: str,
            request: Request,
        ) -> StarletteResponse:
            return await download(
                request, node_name, app_name, "factorio/mod-settings/download", scopes=(NodeApiScope.CONFIGS_READ,),
            )

        return router
