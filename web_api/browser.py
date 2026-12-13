"""Shared contracts and page responses for standalone browser pages."""

from collections.abc import Callable
from html import escape
from pathlib import Path
from urllib.parse import urlencode

from fastapi import HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mod_web_theme import BadgeTone

FRONTEND_ROOT = Path(__file__).resolve().parents[1] / "frontend" / "dist"
MAX_BROWSER_JSON_BYTES = 2 * 1024 * 1024


class BrowserBodyLimitMiddleware:
    """Bound editor JSON before FastAPI buffers and validates it, including chunked requests."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not (
            (scope["method"] == "POST" and scope["path"] == "/api/network/reports")
            or (scope["method"] == "PUT" and scope["path"].startswith("/api/aliases/users/"))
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


class BrowserUtilityLink(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    label: str
    href: str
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


async def no_browser_cache(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def frontend_page(
    request: Request,
    *,
    authorize: Callable[[Request], object],
    title: str,
    frontend_root: Path = FRONTEND_ROOT,
) -> HTMLResponse | FileResponse | RedirectResponse:
    try:
        authorize(request)
    except HTTPException as error:
        if error.status_code == 401:
            next_path = request.url.path
            if request.url.query:
                next_path += f"?{request.url.query}"
            return RedirectResponse(f"/auth/login?{urlencode({'next_path': next_path})}", status_code=303)
        return HTMLResponse(
            f"<h1>{escape(title)} unavailable</h1><p>{escape(str(error.detail))}</p>",
            status_code=error.status_code,
        )
    index = frontend_root / "index.html"
    if not index.is_file():
        return HTMLResponse(
            f"<h1>{escape(title)} frontend has not been built</h1>"
            "<p>Run <code>pnpm --dir frontend install</code> and "
            "<code>pnpm --dir frontend build</code> before starting Portal.</p>",
            status_code=503,
        )
    return FileResponse(index, headers={"Cache-Control": "no-store"})


def require_same_origin(request: Request) -> str:
    origin = str(request.base_url).rstrip("/")
    supplied = request.headers.get("origin")
    if supplied is not None and supplied != origin:
        raise HTTPException(403, "Requests must use the same origin.")
    return origin
