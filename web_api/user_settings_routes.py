"""Standalone Settings page and authenticated account preferences API."""

from pathlib import Path
from typing import Annotated, Protocol

from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from _async_utils import run_blocking
from timezones import MAX_TIMEZONE_LENGTH, TimezoneSelectionOption

from .browser import (
    FRONTEND_ROOT,
    USER_SETTINGS_PATH,
    BrowserFormRoute,
    UtilityBackend,
    frontend_page,
    require_same_origin,
)
from .frontend_assets import PageAssets
from .user_settings_models import (
    UserSettingsConfiguration,
    UserSettingsProfile,
    UserSettingsSaveResult,
)


class UserSettingsBackend(UtilityBackend, Protocol):
    def user_settings_configuration(self, request: Request) -> UserSettingsConfiguration: ...
    async def save_browser_user_settings(
        self, request: Request, payload: UserSettingsProfile
    ) -> UserSettingsSaveResult: ...
    def user_settings_timezones(self, request: Request, query: str) -> tuple[TimezoneSelectionOption, ...]: ...


def create_user_settings_router(
    backend: UserSettingsBackend | None = None,
    *,
    frontend_root: Path = FRONTEND_ROOT,
) -> APIRouter:
    router = APIRouter(tags=["user-settings"], route_class=BrowserFormRoute)

    assets = PageAssets("Settings", "/api/user-settings/config")

    def service() -> UserSettingsBackend:
        if backend is None:
            raise RuntimeError("User settings backend is not configured.")
        return backend

    @router.get(USER_SETTINGS_PATH, response_model=None, include_in_schema=False)
    async def page(request: Request) -> HTMLResponse | FileResponse | RedirectResponse:
        return await run_blocking(
            frontend_page,
            request,
            authorize=service().authorize_utility,
            title="Settings",
            assets=assets,
            frontend_root=frontend_root,
        )

    @router.get(assets.config, operation_id="user_settings_configuration")
    async def configuration(request: Request) -> UserSettingsConfiguration:
        return await run_blocking(service().user_settings_configuration, request)

    @router.put("/api/user-settings", operation_id="save_browser_user_settings")
    async def save(request: Request, payload: UserSettingsProfile) -> UserSettingsSaveResult:
        require_same_origin(request)
        return await service().save_browser_user_settings(request, payload)

    @router.get("/api/user-settings/timezones", operation_id="user_settings_timezones")
    async def timezones(
        request: Request,
        query: Annotated[str, Query(max_length=MAX_TIMEZONE_LENGTH)] = "",
    ) -> tuple[TimezoneSelectionOption, ...]:
        return await run_blocking(service().user_settings_timezones, request, query)

    return router
