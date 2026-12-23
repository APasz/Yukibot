"""Shared contracts and page responses for standalone browser pages."""

from collections.abc import AsyncGenerator, Callable
from pathlib import Path
from posixpath import normpath
from urllib.parse import unquote, urlencode, urlsplit

from fastapi import HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from starlette.routing import compile_path
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from _api_forms import NO_STORE_HEADERS, PrivateFormRoute
from .browser_contracts import (
    FRONTEND_ROOT as FRONTEND_ROOT,
    BrowserDeployment as BrowserDeployment,
    BrowserIdentity as BrowserIdentity,
    BrowserUtilityIcon as BrowserUtilityIcon,
    BrowserUtilityLink as BrowserUtilityLink,
)

from .status_content import http_error_configuration, status_svg_markup
from .status_models import StatusPageConfiguration, StatusPageDocument, StatusPageLink
from .status_pages import status_page_response

BROWSER_NO_STORE_HEADERS = NO_STORE_HEADERS
MODS_PREFIX = "/api/workspace/{node_name}/{app_name}/mods"
SAVES_PREFIX = "/api/workspace/{node_name}/{app_name}/saves"
WORKSPACE_UPLOAD_SUFFIX = "/upload"
MULTIPART_UPLOAD = {
    "requestBody": {
        "required": True,
        "content": {"multipart/form-data": {"schema": {
            "type": "object", "required": ["upload"],
            "properties": {"upload": {"type": "array", "items": {"type": "string", "format": "binary"}}},
        }}},
    },
}
_UPLOAD_PATHS = tuple(compile_path(prefix + WORKSPACE_UPLOAD_SUFFIX)[0] for prefix in (MODS_PREFIX, SAVES_PREFIX))
MAX_BROWSER_JSON_BYTES = 2 * 1024 * 1024
SIGN_IN_PATH = "/auth/signin"
USER_SETTINGS_PATH = "/mod-web/settings"
_AUTH_ACTION_PATHS = frozenset({
    SIGN_IN_PATH, "/auth/login", "/auth/dev-login", "/auth/logout", "/auth/error", "/auth/discord/callback",
})


def event_stream(events: AsyncGenerator[str]) -> StreamingResponse:
    return StreamingResponse(
        events,
        media_type="text/event-stream",
        headers={**BROWSER_NO_STORE_HEADERS, "X-Accel-Buffering": "no"},
    )


class BrowserFormRoute(PrivateFormRoute):
    """Keep submitted values out of validation responses, including malformed secrets."""

    def validation_detail(self, error: RequestValidationError) -> object:
        return [
            {"loc": issue["loc"], "type": issue["type"], "msg": issue["msg"]}
            for issue in error.errors()
        ]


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

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] == "POST" and any(path.fullmatch(scope["path"]) for path in _UPLOAD_PATHS):
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http" or not (
            (scope["method"] == "POST" and scope["path"] == "/api/network/reports")
            or (scope["method"] == "PUT" and scope["path"].startswith("/api/aliases/users/"))
            or (scope["method"] == "PUT" and scope["path"] == "/api/user-settings")
            or (scope["method"] in {"PUT", "POST"} and scope["path"].startswith(("/api/monitor/", "/api/workspace/")))
            or (scope["method"] == "POST" and scope["path"].startswith("/api/app-installer/"))
            or (scope["method"] == "POST" and scope["path"].startswith("/api/chat/"))
            or (scope["method"] in {"POST", "PUT"} and scope["path"].startswith("/api/mirrors/") and scope["path"] != "/api/mirrors/upload")
        ):
            await self.app(scope, receive, send)
            return
        chunks: list[bytes] = []
        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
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
    return FileResponse(index, headers=BROWSER_NO_STORE_HEADERS)


def require_same_origin(request: Request) -> str:
    origin = str(request.base_url).rstrip("/")
    supplied = request.headers.get("origin")
    if supplied is not None and supplied != origin:
        raise HTTPException(403, "Requests must use the same origin.")
    return origin
