"""Standalone Settings page and authenticated account preferences API."""

from pathlib import Path
from typing import Annotated, Protocol

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from .browser import (
    FRONTEND_ROOT,
    USER_SETTINGS_PATH,
    frontend_page,
    no_browser_cache,
    require_same_origin,
)
from .user_settings_models import (
    UserSettingsConfiguration,
    UserSettingsProfile,
    UserSettingsSaveResult,
    UserSettingsTimezoneOption,
)


class UserSettingsBackend(Protocol):
    def authorize_user_settings(self, request: Request) -> None: ...
    async def user_settings_configuration(
        self, request: Request, next_path: str | None = None
    ) -> UserSettingsConfiguration: ...
    async def save_browser_user_settings(
        self, request: Request, payload: UserSettingsProfile
    ) -> UserSettingsSaveResult: ...
    async def user_settings_timezones(self, request: Request, query: str) -> tuple[UserSettingsTimezoneOption, ...]: ...


def create_user_settings_router(
    backend: UserSettingsBackend | None = None,
    *,
    frontend_root: Path = FRONTEND_ROOT,
) -> APIRouter:
    router = APIRouter(tags=["user-settings"], dependencies=[Depends(no_browser_cache)])

    def service() -> UserSettingsBackend:
        if backend is None:
            raise RuntimeError("User settings backend is not configured.")
        return backend

    @router.get(USER_SETTINGS_PATH, response_model=None, include_in_schema=False)
    async def page(request: Request) -> HTMLResponse | FileResponse | RedirectResponse:
        return frontend_page(
            request,
            authorize=service().authorize_user_settings,
            title="Settings",
            frontend_root=frontend_root,
        )

    @router.get("/api/user-settings/config", operation_id="user_settings_configuration")
    async def configuration(
        request: Request,
        next_path: Annotated[str | None, Query(max_length=4096)] = None,
    ) -> UserSettingsConfiguration:
        return await service().user_settings_configuration(request, next_path)

    @router.put("/api/user-settings", operation_id="save_browser_user_settings")
    async def save(request: Request, payload: UserSettingsProfile) -> UserSettingsSaveResult:
        require_same_origin(request)
        return await service().save_browser_user_settings(request, payload)

    @router.get("/api/user-settings/timezones", operation_id="user_settings_timezones")
    async def timezones(
        request: Request,
        query: Annotated[str, Query(max_length=128)] = "",
    ) -> tuple[UserSettingsTimezoneOption, ...]:
        return await service().user_settings_timezones(request, query)

    return router
