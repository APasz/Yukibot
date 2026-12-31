"""Standalone app pages, live runtime and per-instance console routes."""

from pathlib import Path
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, Form, Request, Response
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    RedirectResponse,
)

from apps._logs import LogListing, LogPreview
from apps._player_access import AccessPlayer, PlayerLookup
from apps._sandbox_models import SandboxCodeEdit, SandboxCodeSettings
from node_api.logs import LogArchive, LogId
from apps._setting_metadata import SettingsBadRequest
from apps._setting_models import SettingReferencePage, SettingReferenceQuery, SettingReveal, SettingsEdit

from .browser import (
    BROWSER_NO_STORE_HEADERS,
    FRONTEND_ROOT,
    BrowserFormRoute,
    EventStream,
    frontend_access_error,
    frontend_page,
    no_browser_cache,
    require_same_origin,
)
from .frontend_assets import PageAssets
from .workspace_shell import (
    AppSettings,
    ConsoleCommand,
    ConsoleConfiguration,
    ConsoleResult,
    WorkspaceSandbox,
    WorkspaceShell,
)

if TYPE_CHECKING:
    from web_dash.workspace import ModWebWorkspaceMixin


def create_workspace_router(
    backend: "ModWebWorkspaceMixin | None" = None,
    *,
    frontend_root: Path = FRONTEND_ROOT,
) -> APIRouter:
    router = APIRouter(
        tags=["workspace"], route_class=BrowserFormRoute, dependencies=[Depends(no_browser_cache)]
    )

    prefix = "/api/workspace/{node_name}/{app_name}"
    assets = PageAssets("Workspace", prefix + "/config")

    def service() -> "ModWebWorkspaceMixin":
        if backend is None:
            raise RuntimeError("Workspace backend is not configured.")
        return backend

    @router.get("/apps/{app_name}", include_in_schema=False, response_model=None)
    @router.get("/app/{app_name}", include_in_schema=False, response_model=None)
    @router.get("/mods/{app_name}", include_in_schema=False, response_model=None)
    @router.get("/mod-web/apps/{app_name}", include_in_schema=False, response_model=None)
    @router.get("/mod-web/mods/{app_name}", include_in_schema=False, response_model=None)
    def legacy_page(request: Request, app_name: str) -> HTMLResponse | RedirectResponse:
        workspace = service()
        denied = frontend_access_error(
            request, authorize=workspace.authorize_workspace, frontend_root=frontend_root
        )
        if denied is not None:
            return denied
        destination = workspace.workspace_path(app_name)
        if request.url.query:
            destination += f"?{request.url.query}"
        return RedirectResponse(destination, status_code=303, headers=BROWSER_NO_STORE_HEADERS)

    @router.get(
        "/mod-web/nodes/{node_name}/mods/{app_name}", include_in_schema=False, response_model=None
    )
    def page(request: Request) -> HTMLResponse | FileResponse | RedirectResponse:
        return frontend_page(
            request,
            authorize=service().authorize_workspace,
            title="App",
            assets=assets,
            frontend_root=frontend_root,
        )

    @router.get("/mod-web/nodes/{node_name}/artwork/{app_name}", include_in_schema=False, response_model=None)
    def artwork_page(request: Request) -> HTMLResponse | FileResponse | RedirectResponse:
        return frontend_page(
            request, authorize=service().authorize_artwork, title="Artwork", assets=assets, frontend_root=frontend_root,
        )

    @router.get(assets.config, operation_id="workspace_configuration")
    async def configuration(request: Request, node_name: str, app_name: str) -> WorkspaceShell:
        return await service().workspace_configuration(request, node_name, app_name)

    @router.get(prefix + "/events", include_in_schema=False)
    async def events(
        request: Request, node_name: str, app_name: str, progress_events: bool = False,
    ) -> EventStream:
        user, node = await service().workspace_access(request, node_name)
        return EventStream(
            request, service().workspace_events(request, user, node, app_name, progress_events=progress_events)
        )

    @router.get(prefix + "/sandbox", operation_id="workspace_sandbox")
    async def sandbox(request: Request, node_name: str, app_name: str) -> WorkspaceSandbox:
        return await service().workspace_sandbox(request, node_name, app_name)

    @router.get(prefix + "/sandbox/code", operation_id="workspace_sandbox_code")
    async def sandbox_code(request: Request, node_name: str, app_name: str) -> SandboxCodeSettings:
        return await service().sandbox_code(request, node_name, app_name)

    @router.post(
        prefix + "/sandbox/code", operation_id="save_sandbox_code", dependencies=[Depends(require_same_origin)],
        responses={400: {"model": SettingsBadRequest}},
    )
    async def save_sandbox_code(
        request: Request, node_name: str, app_name: str, payload: SandboxCodeEdit,
    ) -> SandboxCodeSettings:
        return await service().sandbox_code(request, node_name, app_name, payload)

    @router.get(prefix + "/settings", operation_id="workspace_settings")
    async def settings(request: Request, node_name: str, app_name: str) -> AppSettings:
        return await service().workspace_settings(request, node_name, app_name)

    @router.post(
        prefix + "/settings/player", operation_id="workspace_player_lookup", dependencies=[Depends(require_same_origin)],
    )
    async def player_lookup(
        request: Request, node_name: str, app_name: str, payload: PlayerLookup,
    ) -> AccessPlayer:
        return await service().workspace_player_lookup(request, node_name, app_name, payload)

    @router.post(
        prefix + "/settings/references", operation_id="workspace_setting_references",
        dependencies=[Depends(require_same_origin)],
    )
    async def setting_references(
        request: Request, node_name: str, app_name: str, payload: SettingReferenceQuery,
    ) -> SettingReferencePage:
        return await service().workspace_setting_references(request, node_name, app_name, payload)

    @router.post(
        prefix + "/settings", operation_id="edit_workspace_settings", dependencies=[Depends(require_same_origin)],
        responses={400: {"model": SettingsBadRequest}},
    )
    async def edit_settings(request: Request, node_name: str, app_name: str, payload: SettingsEdit) -> AppSettings:
        return await service().workspace_settings(request, node_name, app_name, payload)

    @router.post(prefix + "/settings/reveal", operation_id="reveal_app_setting", dependencies=[Depends(require_same_origin)])
    async def reveal_setting(request: Request, node_name: str, app_name: str, payload: SettingReveal) -> str:
        return await service().reveal_app_setting(request, node_name, app_name, payload)

    @router.get(prefix + "/logs", operation_id="workspace_logs")
    async def logs(request: Request, node_name: str, app_name: str) -> LogListing:
        return await service().log_files(request, node_name, app_name)

    @router.get(prefix + "/logs/{log_id}/preview", operation_id="workspace_log_preview")
    async def preview(
        request: Request, node_name: str, app_name: str, log_id: LogId, expanded: bool = False
    ) -> LogPreview:
        return await service().preview_log(request, node_name, app_name, log_id, expanded=expanded)

    @router.get(prefix + "/logs/{log_id}/download", include_in_schema=False)
    async def download(request: Request, node_name: str, app_name: str, log_id: LogId) -> Response:
        return await service().download_logs(request, node_name, app_name, log_id)

    @router.get(prefix + "/logs/archive", include_in_schema=False)
    async def all_logs(request: Request, node_name: str, app_name: str) -> Response:
        return await service().download_logs(request, node_name, app_name, LogArchive(ids=None))

    @router.post(prefix + "/logs/archive", include_in_schema=False, dependencies=[Depends(require_same_origin)])
    async def selected_logs(
        request: Request, node_name: str, app_name: str, ids: Annotated[list[LogId], Form(min_length=1)]
    ) -> Response:
        return await service().download_logs(request, node_name, app_name, LogArchive(ids=ids))

    @router.get(prefix + "/console", operation_id="workspace_console")
    async def console(request: Request, node_name: str, app_name: str) -> ConsoleConfiguration:
        return await service().console_configuration(request, node_name, app_name)

    @router.post(
        prefix + "/console",
        operation_id="workspace_console_execute",
        dependencies=[Depends(require_same_origin)],
    )
    async def execute(
        request: Request, node_name: str, app_name: str, payload: ConsoleCommand
    ) -> ConsoleResult:
        return await service().console_execute(request, node_name, app_name, payload)

    @router.get(prefix + "/console/events", include_in_schema=False)
    async def output(request: Request, node_name: str, app_name: str) -> EventStream:
        user, node, entry = await service().console_access(request, node_name, app_name)
        return EventStream(request, service().console_events(request, user, node, entry.name))

    return router
