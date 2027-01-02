"""Shared contracts and page responses for standalone browser pages."""

from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import aclosing
from pathlib import Path
from posixpath import normpath
from typing import Protocol, cast
from urllib.parse import unquote, urlencode, urlsplit

from fastapi import HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from starlette.routing import compile_path
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from _api_forms import MAX_JSON_FORM_BYTES, NO_STORE_HEADERS, PrivateFormRoute
from _async_utils import run_blocking
from _http_server import event_stream_lifetime
from apps._artwork import ARTWORK_ROUTE, ARTWORK_UPLOAD
from apps._blueprint_files import MAX_BLUEPRINT_FILES
from apps._blueprint_models import BLUEPRINTS_ROUTE
from .browser_contracts import (
    BROWSER_UTILITY_DIALOGS as BROWSER_UTILITY_DIALOGS,
    FRONTEND_ROOT as FRONTEND_ROOT,
    MAP_ERROR_REPORT_PATH,
    NODE_PROXY_BASE,
    PORTAL_CONNECTION_REPORT_PATH,
    BrowserDeployment as BrowserDeployment,
    BrowserIdentity as BrowserIdentity,
    BrowserPinnedUtility as BrowserPinnedUtility,
    BrowserUtilityDialog as BrowserUtilityDialog,
    BrowserUtilityIcon as BrowserUtilityIcon,
    BrowserUtilityLink as BrowserUtilityLink,
)
from .frontend_assets import PageAssets, preload_links
from .status_content import http_error_configuration, status_svg_markup
from .status_models import StatusPageConfiguration, StatusPageDocument, StatusPageLink
from .status_pages import status_page_response
from .user_settings_models import UserSettingsProfile

BROWSER_NO_STORE_HEADERS = NO_STORE_HEADERS
ARTWORK_PREFIX = "/api/workspace/{node_name}/{app_name}" + ARTWORK_ROUTE
BLUEPRINTS_PREFIX = "/api/workspace/{node_name}/{app_name}" + BLUEPRINTS_ROUTE
CONFIGS_PREFIX = "/api/workspace/{node_name}/{app_name}/configs"
MOD_SETTINGS_UPLOAD = "/mod-settings/upload"
MODS_PREFIX = "/api/workspace/{node_name}/{app_name}/mods"
SAVES_PREFIX = "/api/workspace/{node_name}/{app_name}/saves"
WORKSPACE_UPLOAD_SUFFIX = "/upload"
BINARY_FILE: dict[str, object] = {"type": "string", "format": "binary"}


def _upload_schema(*, max_files: int | None = None) -> dict[str, object]:
    upload: dict[str, object] = BINARY_FILE
    if max_files != 1:
        upload = {"type": "array", "items": BINARY_FILE}
        if max_files is not None:
            upload.update(minItems=1, maxItems=max_files)
    schema = {"type": "object", "required": ["upload"], "properties": {"upload": upload}}
    return {"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": schema}}}}


MULTIPART_UPLOAD = _upload_schema()
BLUEPRINT_UPLOAD = _upload_schema(max_files=MAX_BLUEPRINT_FILES)
SINGLE_FILE_UPLOAD = _upload_schema(max_files=1)
_UPLOAD_PATHS = tuple(compile_path(path)[0] for path in (
    ARTWORK_PREFIX + ARTWORK_UPLOAD,
    BLUEPRINTS_PREFIX + WORKSPACE_UPLOAD_SUFFIX, MODS_PREFIX + WORKSPACE_UPLOAD_SUFFIX,
    SAVES_PREFIX + WORKSPACE_UPLOAD_SUFFIX, CONFIGS_PREFIX + MOD_SETTINGS_UPLOAD,
))
MAX_BROWSER_JSON_BYTES = MAX_JSON_FORM_BYTES
SIGN_IN_PATH = "/auth/signin"
CURRENCY_PREFIX = "/api/currency"
DISCORD_TIME_PREFIX = "/api/discord-time"
STANDARD_DRINKS_PREFIX = "/api/standard-drinks"
UNITS_PREFIX = "/api/units"
USER_SETTINGS_PATH = "/mod-web/settings"
_AUTH_ACTION_PATHS = frozenset({
    SIGN_IN_PATH, "/auth/login", "/auth/dev-login", "/auth/logout", "/auth/error", "/auth/discord/callback",
})


class EventStream(StreamingResponse):
    """Allow Portal to close an idle browser feed without aborting other responses."""

    def __init__(self, request: Request, events: AsyncGenerator[str]) -> None:
        super().__init__(
            events,
            media_type="text/event-stream",
            headers={**BROWSER_NO_STORE_HEADERS, "X-Accel-Buffering": "no"},
        )
        self._request = request
        self._events = events

    async def stream_response(self, send: Send) -> None:
        # A failed send leaves the generator suspended at yield with its subscriptions open.
        async with aclosing(self._events):
            with event_stream_lifetime(self._request) as lifetime:
                await super().stream_response(send)
        if lifetime is not None and lifetime.cancelled_caught:
            await send({"type": "http.response.body", "body": b"", "more_body": False})


class BrowserFormRoute(PrivateFormRoute):
    """Keep submitted values out of validation responses, including malformed secrets."""

    def validation_detail(self, error: RequestValidationError) -> object:
        return [
            {"loc": issue["loc"], "type": issue["type"], "msg": issue["msg"]}
            for issue in cast(Sequence[Mapping[str, object]], error.errors())
        ]


class UtilityBackend(Protocol):
    def authorize_utility(self, request: Request) -> object: ...


class ProfileUtilityBackend(UtilityBackend, Protocol):
    def utility_profile(self, request: Request) -> UserSettingsProfile: ...


def calculation_access(backend: UtilityBackend | None) -> Callable[[Request], Awaitable[None]]:
    """Check a calculator request without loading account settings for every keystroke."""
    async def authorize(request: Request) -> None:
        if backend is None:
            raise RuntimeError("Utility backend is not configured.")
        require_same_origin(request)
        await run_blocking(backend.authorize_utility, request)

    return authorize


def safe_next_path(next_path: str | None) -> str:
    """Keep browser return destinations local and outside authentication actions."""
    if not next_path:
        return "/"
    decoded = unquote(next_path)
    if (
        not next_path.startswith("/")
        or decoded.startswith("//")
        or any(character == "\\" or ord(character) < 32 or ord(character) == 127 for character in decoded)
        or normpath(urlsplit(decoded).path) in _AUTH_ACTION_PATHS
    ):
        return "/"
    return next_path


def sign_in_url(next_path: str = "/", *, remember: bool = False) -> str:
    query = {"next_path": safe_next_path(next_path)}
    if remember:
        query["remember"] = "true"
    return f"{SIGN_IN_PATH}?{urlencode(query)}"


def browser_log_url(url: str) -> str:
    """Exclude query parameters and fragments that can contain browser credentials."""
    return urlsplit(url)._replace(query="", fragment="").geturl()


def browser_request_path(request: Request) -> str:
    """Preserve a local page destination, including its original query string."""
    url = getattr(request, "url", None)
    path = getattr(url, "path", None)
    if isinstance(path, str) and path.startswith("/") and not path.startswith("//"):
        query = getattr(url, "query", None)
        return f"{path}?{query}" if isinstance(query, str) and query else path
    return "/"


class BrowserBodyLimitMiddleware:
    """Bound editor JSON before FastAPI buffers and validates it, including chunked requests."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    @staticmethod
    def _limits_json_body(scope: Mapping[str, object]) -> bool:
        if scope.get("type") != "http":
            return False
        method = scope["method"]
        path = scope["path"]
        if not isinstance(path, str):
            raise TypeError("ASGI request path must be a string.")
        if method == "POST":
            if path in (
                "/api/users", "/api/network/reports", PORTAL_CONNECTION_REPORT_PATH, MAP_ERROR_REPORT_PATH,
            ) or path.startswith(
                (
                    "/api/app-installer/", "/api/chat/", STANDARD_DRINKS_PREFIX + "/",
                    CURRENCY_PREFIX + "/", DISCORD_TIME_PREFIX + "/", UNITS_PREFIX + "/",
                )
            ):
                return True
            if any(pattern.fullmatch(path) for pattern in _UPLOAD_PATHS):
                return False
        elif method == "PUT":
            if path == "/api/user-settings" or path.startswith(("/api/aliases/users/", NODE_PROXY_BASE + "/")):
                return True
        else:
            return False
        return path != "/api/mirrors/upload" and path.startswith(("/api/monitor/", "/api/workspace/", "/api/mirrors/"))

    @staticmethod
    def _body_chunk(message: Mapping[str, object]) -> bytes:
        chunk = message.get("body", b"")
        if not isinstance(chunk, bytes):
            raise TypeError("ASGI request body must be bytes.")
        return chunk

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not self._limits_json_body(scope):
            await self.app(scope, receive, send)
            return
        chunks: list[bytes] = []
        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = self._body_chunk(message)
            size += len(chunk)
            if size > MAX_BROWSER_JSON_BYTES:
                await JSONResponse(
                    {"detail": "Request body is too large."},
                    status_code=413,
                    headers={"Cache-Control": "no-store"},
                )(scope, receive, send)
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        delivered = False

        async def replay() -> Message:
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": b"".join(chunks), "more_body": False}

        await self.app(scope, replay, send)


async def no_browser_cache(response: Response) -> None:
    response.headers.update(BROWSER_NO_STORE_HEADERS)


def frontend_access_error(
    request: Request,
    *,
    authorize: Callable[[Request], object],
    frontend_root: Path = FRONTEND_ROOT,
) -> HTMLResponse | RedirectResponse | None:
    """Check access before rendering a page or redirecting a legacy link."""
    try:
        authorize(request)
    except HTTPException as error:
        if error.status_code == 401:
            return RedirectResponse(
                sign_in_url(browser_request_path(request)), status_code=303, headers=BROWSER_NO_STORE_HEADERS
            )
        return status_page_response(
            StatusPageDocument(page=http_error_configuration(status_code=error.status_code, exception=error)),
            status_code=error.status_code, headers=error.headers, frontend_root=frontend_root,
        )
    return None


def frontend_page(
    request: Request,
    *,
    authorize: Callable[[Request], object] | None,
    title: str,
    assets: PageAssets | None = None,
    frontend_root: Path = FRONTEND_ROOT,
) -> HTMLResponse | FileResponse | RedirectResponse:
    if authorize is not None:
        denied = frontend_access_error(request, authorize=authorize, frontend_root=frontend_root)
        if denied is not None:
            return denied
    index = frontend_root / "index.html"
    if not index.is_file():
        return status_page_response(
            StatusPageDocument(page=StatusPageConfiguration(
                title="Web interface unavailable",
                support_text="The web interface is not ready yet. Please try again later.",
                badge_text="503",
                badge_tone="warn",
                icon_markup=status_svg_markup("generic_error.svg"),
                detail_text=(f"{title} frontend has not been built.\n"
                             "Run pnpm --dir frontend install and pnpm --dir frontend build before starting Portal."),
                retry_url=browser_request_path(request),
                actions=(StatusPageLink(label="Home", url="/mod-web"),),
            )),
            status_code=503, frontend_root=frontend_root,
        )
    response = FileResponse(index, headers=BROWSER_NO_STORE_HEADERS)
    if assets and (links := preload_links(frontend_root, assets, request)):
        response.headers["Link"] = links
    return response


def require_same_origin(request: Request) -> str:
    origin = str(request.base_url).rstrip("/")
    supplied = request.headers.get("origin")
    if supplied is not None and supplied != origin:
        raise HTTPException(403, "Requests must use the same origin.")
    return origin
