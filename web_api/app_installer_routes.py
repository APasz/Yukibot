"""Standalone installer page and session-authenticated Portal API."""

from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Protocol

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict

from node_api.app_install_models import (
    NodeAppInstallCatalog,
    NodeAppInstallPreflight,
    NodeAppInstallRecipe,
    NodeAppInstallRequest,
    NodeAppInstallStatus,
)
from .browser import (
    FRONTEND_ROOT,
    BrowserDeployment,
    BrowserIdentity,
    frontend_page,
    no_browser_cache,
    require_same_origin,
)


class InstallerModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class InstallerNode(InstallerModel):
    node_name: str
    label: str
    avatar_uri: str | None = None
    color_hex: str | None = None


class InstallAvailability(InstallerModel):
    blocked: bool
    recovering: bool
    operation_url: str | None = None


class InstallerConfiguration(InstallerModel):
    identity: BrowserIdentity
    deployment: BrowserDeployment | None = None
    nodes: tuple[InstallerNode, ...]
    availability: InstallAvailability


class InstallJob(InstallerModel):
    status: NodeAppInstallStatus
    running: bool
    operation_url: str
    app_url: str | None = None


class AppInstallerBackend(Protocol):
    def authorize_installer(self, request: Request) -> None: ...
    def installer_configuration(self, request: Request) -> InstallerConfiguration: ...
    def installer_availability(self, request: Request) -> InstallAvailability: ...
    async def installer_catalog(
        self, request: Request, node_name: str
    ) -> NodeAppInstallCatalog: ...
    async def installer_recipe(
        self, request: Request, node_name: str, scope: str
    ) -> NodeAppInstallRecipe: ...
    async def installer_preflight(
        self, request: Request, node_name: str, payload: NodeAppInstallRequest
    ) -> NodeAppInstallPreflight: ...
    async def installer_start(
        self, request: Request, node_name: str, payload: NodeAppInstallRequest
    ) -> InstallJob: ...
    async def installer_job(
        self, request: Request, node_name: str, job_id: str, *, cancel: bool = False
    ) -> InstallJob: ...


class _InstallerRoute(APIRoute):
    def get_route_handler(
        self,
    ) -> Callable[[Request], Coroutine[object, object, Response]]:
        handler = super().get_route_handler()

        async def safe_handler(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError:
                # FastAPI's default validation details include submitted secrets.
                raise HTTPException(
                    422,
                    "App install request is invalid. Check the server setup.",
                    headers={"Cache-Control": "no-store"},
                ) from None
            except HTTPException as error:
                error.headers = {**(error.headers or {}), "Cache-Control": "no-store"}
                raise

        return safe_handler


def create_app_installer_router(
    backend: AppInstallerBackend | None = None, *, frontend_root: Path = FRONTEND_ROOT
) -> APIRouter:
    router = APIRouter(
        tags=["app-installer"],
        dependencies=[Depends(no_browser_cache)],
        route_class=_InstallerRoute,
    )

    def service() -> AppInstallerBackend:
        if backend is None:
            raise RuntimeError("App installer backend is not configured.")
        return backend

    @router.get("/app-installer", response_model=None, include_in_schema=False)
    @router.get("/mod-web/app-installer", response_model=None, include_in_schema=False)
    async def page(request: Request) -> HTMLResponse | FileResponse | RedirectResponse:
        return frontend_page(
            request,
            authorize=service().authorize_installer,
            title="App Installer",
            frontend_root=frontend_root,
        )

    @router.get("/api/app-installer/config", operation_id="installer_configuration")
    async def configuration(request: Request) -> InstallerConfiguration:
        return service().installer_configuration(request)

    @router.get(
        "/api/app-installer/availability", operation_id="installer_availability"
    )
    async def availability(request: Request) -> InstallAvailability:
        return service().installer_availability(request)

    @router.get(
        "/api/app-installer/nodes/{node_name}/catalog", operation_id="installer_catalog"
    )
    async def catalog(request: Request, node_name: str) -> NodeAppInstallCatalog:
        return await service().installer_catalog(request, node_name)

    @router.get(
        "/api/app-installer/nodes/{node_name}/apps/{scope}",
        operation_id="installer_recipe",
    )
    async def recipe(
        request: Request, node_name: str, scope: str
    ) -> NodeAppInstallRecipe:
        return await service().installer_recipe(request, node_name, scope)

    @router.post(
        "/api/app-installer/nodes/{node_name}/preflight",
        operation_id="installer_preflight",
    )
    async def preflight(
        request: Request, node_name: str, payload: NodeAppInstallRequest
    ) -> NodeAppInstallPreflight:
        require_same_origin(request)
        return await service().installer_preflight(request, node_name, payload)

    @router.post(
        "/api/app-installer/nodes/{node_name}/jobs", operation_id="installer_start"
    )
    async def start(
        request: Request, node_name: str, payload: NodeAppInstallRequest
    ) -> InstallJob:
        require_same_origin(request)
        return await service().installer_start(request, node_name, payload)

    @router.get(
        "/api/app-installer/nodes/{node_name}/jobs/{job_id}",
        operation_id="installer_job",
    )
    async def job(request: Request, node_name: str, job_id: str) -> InstallJob:
        return await service().installer_job(request, node_name, job_id)

    @router.post(
        "/api/app-installer/nodes/{node_name}/jobs/{job_id}/cancel",
        operation_id="installer_cancel",
    )
    async def cancel(request: Request, node_name: str, job_id: str) -> InstallJob:
        require_same_origin(request)
        return await service().installer_job(request, node_name, job_id, cancel=True)

    return router
