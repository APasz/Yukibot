"""Shared contracts and page responses for standalone browser pages."""

from collections.abc import Callable, Mapping
from html import escape
from pathlib import Path
from posixpath import normpath
from typing import Annotated, Final, Literal
from urllib.parse import unquote, urlencode, urlsplit

from fastapi import HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from deployment_metadata import parse_deployment_revision
from mod_web_theme import BadgeTone

FRONTEND_ROOT = Path(__file__).resolve().parents[1] / "frontend" / "dist"
MAX_BROWSER_JSON_BYTES = 2 * 1024 * 1024
SIGN_IN_PATH = "/auth/signin"
USER_SETTINGS_PATH = "/mod-web/settings"
BROWSER_NO_STORE_HEADERS: Final[Mapping[str, str]] = {"Cache-Control": "no-store"}
_AUTH_ACTION_PATHS = frozenset({
    SIGN_IN_PATH, "/auth/login", "/auth/dev-login", "/auth/logout", "/auth/error", "/auth/discord/callback",
})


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


class BrowserBodyLimitMiddleware:
    """Bound editor JSON before FastAPI buffers and validates it, including chunked requests."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not (
            (scope["method"] == "POST" and scope["path"] == "/api/network/reports")
            or (scope["method"] == "PUT" and scope["path"].startswith("/api/aliases/users/"))
            or (scope["method"] == "PUT" and scope["path"] == "/api/user-settings")
            or (scope["method"] == "POST" and scope["path"].startswith("/api/app-installer/"))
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


class BrowserDeployment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    revision: Annotated[str, AfterValidator(parse_deployment_revision)]
    deployed_at: AwareDatetime | None = None
    version: str | None = None


type BrowserUtilityIcon = Literal[
    "cloud_sync", "download", "settings", "network_check", "local_bar", "currency_exchange",
    "schedule", "straighten", "badge", "info", "logout",
]


class BrowserUtilityLink(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    label: str
    href: str
    icon: BrowserUtilityIcon | None = None
    new_tab: bool = False


class BrowserIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    user_id: str
    display_name: str
    is_admin: bool
    avatar_uri: str | None = None
    level_label: str | None = None
    level_tone: BadgeTone = "grey"
    utilities: tuple[BrowserUtilityLink, ...] = ()
    pinned_utilities: tuple[BrowserUtilityLink, ...] = ()
    pinned_utilities_icon_only: bool = False
    css_variables: dict[str, str] = {}


async def no_browser_cache(response: Response) -> None:
    response.headers.update(BROWSER_NO_STORE_HEADERS)


def frontend_page(
    request: Request,
    *,
    authorize: Callable[[Request], object] | None,
    title: str,
    frontend_root: Path = FRONTEND_ROOT,
) -> HTMLResponse | FileResponse | RedirectResponse:
    headers = BROWSER_NO_STORE_HEADERS
    try:
        if authorize is not None:
            authorize(request)
    except HTTPException as error:
        if error.status_code == 401:
            next_path = request.url.path
            if request.url.query:
                next_path += f"?{request.url.query}"
            return RedirectResponse(
                sign_in_url(next_path), status_code=303, headers=headers
            )
        return HTMLResponse(
            f"<h1>{escape(title)} unavailable</h1><p>{escape(str(error.detail))}</p>",
            status_code=error.status_code,
            headers=headers,
        )
    index = frontend_root / "index.html"
    if not index.is_file():
        return HTMLResponse(
            f"<h1>{escape(title)} frontend has not been built</h1>"
            "<p>Run <code>pnpm --dir frontend install</code> and "
            "<code>pnpm --dir frontend build</code> before starting Portal.</p>",
            status_code=503,
            headers=headers,
        )
    return FileResponse(index, headers=headers)


def require_same_origin(request: Request) -> str:
    origin = str(request.base_url).rstrip("/")
    supplied = request.headers.get("origin")
    if supplied is not None and supplied != origin:
        raise HTTPException(403, "Requests must use the same origin.")
    return origin
