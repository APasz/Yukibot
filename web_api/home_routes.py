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
    frontend_page,
    no_browser_cache,
)
from .home_models import HomeConfiguration

LEGACY_UTILITIES_PATH = "/mod-web/legacy-utilities"
type DeveloperApiQuery = Annotated[str | None, Query(max_length=16)]


class HomeBackend(Protocol):
    def authorize_home(self, request: Request) -> object: ...
    async def home_configuration(self, request: Request) -> HomeConfiguration: ...
    def home_events(self, request: Request) -> AsyncIterator[str]: ...


def utility_redirect(request: Request) -> RedirectResponse | None:
    """Resolve dashboard and legacy bookmarks before rendering either page."""
    utility = request.query_params.get("utility")
    if not utility:
        return None
    standalone = utility == ModWebUserPlateAction.SETTINGS or utility in BROWSER_UTILITY_DIALOGS
    destination = USER_SETTINGS_PATH if standalone else LEGACY_UTILITIES_PATH
    if request.url.path == destination:
        return None
    return RedirectResponse(
        f"{destination}?{request.url.query}", status_code=303, headers=BROWSER_NO_STORE_HEADERS
    )


def create_home_router(
    backend: HomeBackend | None = None, *, frontend_root: Path = FRONTEND_ROOT
) -> APIRouter:
    router = APIRouter(tags=["home"], dependencies=[Depends(no_browser_cache)])

    def service() -> HomeBackend:
        if backend is None:
            raise RuntimeError("Home backend is not configured.")
        return backend

    @router.get("/", response_model=None, include_in_schema=False)
    @router.get("/mod-web", response_model=None, include_in_schema=False)
    @router.get("/mod-web/", response_model=None, include_in_schema=False)
    async def page(request: Request) -> HTMLResponse | FileResponse | RedirectResponse:
        if redirect := utility_redirect(request):
            return redirect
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
