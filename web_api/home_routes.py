"""Standalone Home document, initial state and authenticated event stream."""

import stat
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Annotated, Protocol
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    RedirectResponse,
)

from _async_utils import run_blocking
from deployment_metadata import TRAINING_VIDEO_RELATIVE_PATH
from user_preferences import ModWebUserPlateAction

from .browser import (
    BROWSER_NO_STORE_HEADERS,
    BROWSER_UTILITY_DIALOGS,
    FRONTEND_ROOT,
    EventStream,
    USER_SETTINGS_PATH,
    browser_request_path,
    frontend_page,
    no_browser_cache,
    sign_in_url,
)
from .frontend_assets import PageAssets
from .home_models import HomeConfiguration, HomeRevision

LEGACY_UTILITIES_PATH = "/mod-web/legacy-utilities"
TRAINING_ROUTE = "/api/home/training.mp4"
TRAINING_VIDEO = Path(__file__).resolve().parents[1] / TRAINING_VIDEO_RELATIVE_PATH
_MAX_DEV_API_LENGTH = 16
type DeveloperApiQuery = Annotated[str | None, Query(alias="dev_api", max_length=_MAX_DEV_API_LENGTH)]


def _config_query(request: Request) -> str | None:
    value = request.query_params.get("dev_api")
    if value is None:
        return ""
    if len(value) > _MAX_DEV_API_LENGTH:
        return None
    return "dev_api=" + quote(value, safe="")


class HomeBackend(Protocol):
    def signed_in(self, request: Request) -> bool: ...
    def authorize_home(self, request: Request) -> object: ...
    async def home_configuration(self, request: Request) -> HomeConfiguration: ...
    def home_events(
        self, request: Request, *, revision: HomeRevision | None = None, resume: HomeRevision | None = None
    ) -> AsyncGenerator[str]: ...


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

    assets = PageAssets("Home", "/api/home/config", _config_query)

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
            assets=assets,
            frontend_root=frontend_root,
        )

    @router.get(assets.config, operation_id="home_configuration")
    async def configuration(
        request: Request, _dev_api: DeveloperApiQuery = None
    ) -> HomeConfiguration:
        return await service().home_configuration(request)

    @router.api_route(TRAINING_ROUTE, methods=["GET", "HEAD"], include_in_schema=False)
    def training_video(request: Request) -> FileResponse:
        service().authorize_home(request)
        try:
            info = TRAINING_VIDEO.lstat()
        except (FileNotFoundError, NotADirectoryError):
            info = None
        if info is None or not stat.S_ISREG(info.st_mode) or not info.st_size:
            raise HTTPException(404, "Training video unavailable.")
        return FileResponse(
            TRAINING_VIDEO, media_type="video/mp4", stat_result=info, headers=BROWSER_NO_STORE_HEADERS,
        )

    @router.get("/api/home/events", include_in_schema=False)
    async def events(
        request: Request, _dev_api: DeveloperApiQuery = None,
        revision: HomeRevision | None = None, resume: HomeRevision | None = None,
    ) -> EventStream:
        # A native EventSource cannot read HTTP error codes. Resumes report access
        # loss through the same signed-out/forbidden events as established feeds.
        if resume is None:
            await run_blocking(service().authorize_home, request)
        return EventStream(request, service().home_events(request, revision=revision, resume=resume))

    return router
