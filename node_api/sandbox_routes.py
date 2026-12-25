"""Snapshot access and revision-checked Sandbox Code edits for 7 Days to Die."""

from collections.abc import Callable

from fastapi import APIRouter, FastAPI, HTTPException, Request

from _api_forms import PrivateFormRoute
from _async_utils import run_blocking
from _security import Power_Level
from apps._app import App
from apps._sandbox_models import SandboxCodeEdit, SandboxCodeSettings
from apps._setting_metadata import SettingsBadRequest
from apps.sevendays import SevenDays
from apps.sevendays.node_api import (
    SANDBOX_CODE_ROUTE, SANDBOX_OPTIONS_ROUTE, NodeSevenDaysSandboxOptionsState, has_sandbox,
)
from apps.sevendays.sandbox import SANDBOX_CODE_KEY
from node_auth import NodeApiScope
from .app_operations import NodeAppOperationsService
from .route_contracts import NodeAuthenticatedRouteService
from .settings import settings_scopes


def register_sandbox_routes(
    api: FastAPI, *, auth: NodeAuthenticatedRouteService, resolve_app: Callable[[str], App],
    operations: NodeAppOperationsService, api_prefix: str,
) -> None:
    router = APIRouter(prefix=f"{api_prefix}/apps/{{app_name}}", route_class=PrivateFormRoute)

    def game(app_name: str) -> SevenDays:
        app = resolve_app(app_name)
        if not has_sandbox(app):
            raise HTTPException(404, "This app does not support 7D2D Sandbox.")
        return app

    @router.get(SANDBOX_OPTIONS_ROUTE)
    async def options(request: Request, app_name: str) -> NodeSevenDaysSandboxOptionsState:
        auth.require_access(request, None, app_name=app_name, scopes=(NodeApiScope.MODS_READ,))
        return await run_blocking(NodeSevenDaysSandboxOptionsState.read, game(app_name))

    async def code_access(request: Request, app_name: str, *, write: bool) -> tuple[SevenDays, int]:
        context = auth.require_access(request, None, app_name=app_name, scopes=settings_scopes(write=write))
        actor = auth.require_actor(await auth.require_actor_level(context, Power_Level.user))
        return game(app_name), actor.require_actor_user_id()

    @router.get(SANDBOX_CODE_ROUTE)
    async def code(request: Request, app_name: str) -> SandboxCodeSettings:
        app, actor = await code_access(request, app_name, write=False)
        return await run_blocking(operations.sandbox_code, app, actor)

    @router.post(SANDBOX_CODE_ROUTE, responses={400: {"model": SettingsBadRequest}})
    async def save(request: Request, app_name: str, payload: SandboxCodeEdit) -> SandboxCodeSettings:
        app, actor = await code_access(request, app_name, write=True)
        await operations.save_single_setting(app, actor, SANDBOX_CODE_KEY, payload.code, revision=payload.revision)
        return await run_blocking(operations.sandbox_code, app, actor)

    api.include_router(router)
