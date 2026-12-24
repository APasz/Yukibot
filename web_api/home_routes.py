"""Standalone Home document, initial state and authenticated event stream."""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated, Protocol

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    RedirectResponse,
    StreamingResponse,
)

from _async_utils import run_blocking
from user_preferences import ModWebUserPlateAction

from .browser import (
    BROWSER_NO_STORE_HEADERS,
    BROWSER_UTILITY_DIALOGS,
    FRONTEND_ROOT,
    USER_SETTINGS_PATH,
    browser_request_path,
    frontend_page,
    no_browser_cache,
    sign_in_url,
)
from .home_models import HomeConfiguration

LEGACY_UTILITIES_PATH = "/mod-web/legacy-utilities"
type DeveloperApiQuery = Annotated[str | None, Query(max_length=16)]


class HomeBackend(Protocol):
    def signed_in(self, request: Request) -> bool: ...
    def authorize_home(self, request: Request) -> object: ...
    async def home_configuration(self, request: Request) -> HomeConfiguration: ...
    def home_events(self, request: Request) -> AsyncIterator[str]: ...


def _utility_bookmark(request: Request) -> bool:
    utility = request.query_params.get("utility")
    return utility == ModWebUserPlateAction.SETTINGS or utility in BROWSER_UTILITY_DIALOGS


def _redirect_bookmark(request: Request, path: str) -> RedirectResponse:
    query = request.url.query
    return RedirectResponse(f"{path}?{query}" if query else path, status_code=303, headers=BROWSER_NO_STORE_HEADERS)


def create_home_router(
    backend: HomeBackend | None = None, *, frontend_root: Path = FRONTEND_ROOT
) -> APIRouter:
    router = APIRouter(tags=["home"], dependencies=[Depends(no_browser_cache)])

    def service() -> HomeBackend:
        if backend is None:
            raise RuntimeError("Home backend is not configured.")
        return backend

    @router.api_route(LEGACY_UTILITIES_PATH, methods=["GET", "HEAD"], include_in_schema=False)
    async def legacy_bookmark(request: Request) -> RedirectResponse:
        if not await run_blocking(service().signed_in, request):
            return RedirectResponse(
                sign_in_url(browser_request_path(request)), status_code=303, headers=BROWSER_NO_STORE_HEADERS
            )
        return _redirect_bookmark(request, USER_SETTINGS_PATH if _utility_bookmark(request) else "/mod-web")

    @router.get("/", response_model=None, include_in_schema=False)
    @router.get("/mod-web", response_model=None, include_in_schema=False)
    @router.get("/mod-web/", response_model=None, include_in_schema=False)
    async def page(request: Request) -> HTMLResponse | FileResponse | RedirectResponse:
        if _utility_bookmark(request):
            return _redirect_bookmark(request, USER_SETTINGS_PATH)
        return await run_blocking(
            frontend_page,
            request,
            authorize=service().authorize_home,
            title="Dashboard",
            frontend_root=frontend_root,
        )

    @router.get("/api/home/config", operation_id="home_configuration")
    async def configuration(
        request: Request, dev_api: DeveloperApiQuery = None
    ) -> HomeConfiguration:
        return await service().home_configuration(request)

    @router.get("/api/home/events", include_in_schema=False)
    async def events(
        request: Request, dev_api: DeveloperApiQuery = None
    ) -> StreamingResponse:
        await run_blocking(service().authorize_home, request)
        return StreamingResponse(
            service().home_events(request),
            media_type="text/event-stream",
            headers={**BROWSER_NO_STORE_HEADERS, "X-Accel-Buffering": "no"},
        )

    return router
