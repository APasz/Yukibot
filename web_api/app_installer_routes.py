"""Standalone installer page and session-authenticated Portal API."""

from pathlib import Path
from typing import Protocol

from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator

from apps._install_types import (
    CredentialScope, InstallableLoader, InstallCredentialKind, MinecraftLoaderCatalog, ModdedGameVersion,
)

from node_api.app_install_models import (
    InstallAvailability as InstallAvailability,
    NodeAppInstallCatalog,
    NodeAppInstallPreflight,
    NodeAppInstallRecipe,
    NodeAppInstallRequest,
    NodeAppInstallStatus,
    NodeCredentialSource,
)
from .browser import (
    FRONTEND_ROOT,
    BrowserDeployment,
    BrowserFormRoute,
    BrowserIdentity,
    frontend_page,
    no_browser_cache,
    require_same_origin,
)
from .frontend_assets import PageAssets


class InstallerModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class InstallerNode(InstallerModel):
    node_name: str
    label: str
    avatar_uri: str | None = None
    color_hex: str | None = None


class InstallerConfiguration(InstallerModel):
    identity: BrowserIdentity
    deployment: BrowserDeployment | None = None
    nodes: tuple[InstallerNode, ...]


class InstallJob(InstallerModel):
    status: NodeAppInstallStatus
    running: bool
    app_url: str | None = None


class InstallerCredentialNode(InstallerNode):
    sources: tuple[NodeCredentialSource, ...] = ()
    unavailable_reason: str | None = None


class InstallerCredentialReference(InstallerModel):
    node_name: str = Field(min_length=1)
    app_name: str = Field(min_length=1)
    kind: InstallCredentialKind

    model_config = ConfigDict(str_strip_whitespace=True)


class InstallRequest(NodeAppInstallRequest):
    credential_source: InstallerCredentialReference | None = Field(
        default=None, validation_alias=AliasChoices("credential_source", "factorio_credential_source"),
    )

    @model_validator(mode="after")
    def _validate_credential_source(self) -> "InstallRequest":
        if self.credential_source is not None:
            scope = CredentialScope.for_kind(self.credential_source.kind)
            if self.scope.casefold() != scope:
                raise ValueError("Copied authentication must match the selected game.")
            if (scope is CredentialScope.FACTORIO) != self.public_listing:
                raise ValueError("Public listing is required only for copied Factorio authentication.")
            if self.inputs:
                raise ValueError("Choose copied credentials or manual authentication.")
        return self


class AppInstallerBackend(Protocol):
    def authorize_installer(self, request: Request) -> None: ...
    def installer_configuration(self, request: Request) -> InstallerConfiguration: ...
    async def installer_availability(self, request: Request, node_name: str) -> InstallAvailability: ...
    async def installer_catalog(
        self, request: Request, node_name: str
    ) -> NodeAppInstallCatalog: ...
    async def installer_recipe(
        self, request: Request, node_name: str, scope: str
    ) -> NodeAppInstallRecipe: ...
    async def installer_credential_sources(
        self, request: Request, scope: CredentialScope
    ) -> tuple[InstallerCredentialNode, ...]: ...
    async def installer_minecraft_loaders(
        self, request: Request, node_name: str, game_version: str, loader: InstallableLoader,
    ) -> MinecraftLoaderCatalog: ...
    async def installer_preflight(
        self, request: Request, node_name: str, payload: InstallRequest
    ) -> NodeAppInstallPreflight: ...
    async def installer_start(
        self, request: Request, node_name: str, payload: InstallRequest
    ) -> InstallJob: ...
    async def installer_job(
        self, request: Request, node_name: str, job_id: str, *, cancel: bool = False
    ) -> InstallJob: ...


class _InstallerRoute(BrowserFormRoute):
    def validation_detail(self, error: RequestValidationError) -> str:
        return "App install request is invalid. Check the server setup."


def create_app_installer_router(
    backend: AppInstallerBackend | None = None, *, frontend_root: Path = FRONTEND_ROOT
) -> APIRouter:
    router = APIRouter(
        tags=["app-installer"],
        dependencies=[Depends(no_browser_cache)],
        route_class=_InstallerRoute,
    )

    assets = PageAssets("AppInstaller", "/api/app-installer/config")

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
            assets=assets,
            frontend_root=frontend_root,
        )

    @router.get(assets.config, operation_id="installer_configuration")
    async def configuration(request: Request) -> InstallerConfiguration:
        return service().installer_configuration(request)

    @router.get(
        "/api/app-installer/nodes/{node_name}/availability", operation_id="installer_availability"
    )
    async def availability(request: Request, node_name: str) -> InstallAvailability:
        return await service().installer_availability(request, node_name)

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

    @router.get(
        "/api/app-installer/nodes/{node_name}/minecraft/{game_version}/loaders/{loader}",
        operation_id="installer_minecraft_loaders",
    )
    async def minecraft_loaders(
        request: Request, node_name: str, game_version: ModdedGameVersion, loader: InstallableLoader,
    ) -> MinecraftLoaderCatalog:
        return await service().installer_minecraft_loaders(request, node_name, game_version, loader)

    @router.get(
        "/api/app-installer/{scope}-credential-sources",
        operation_id="installer_credential_sources",
    )
    async def credential_sources(request: Request, scope: CredentialScope) -> tuple[InstallerCredentialNode, ...]:
        return await service().installer_credential_sources(request, scope)

    @router.post(
        "/api/app-installer/nodes/{node_name}/preflight",
        operation_id="installer_preflight",
    )
    async def preflight(
        request: Request, node_name: str, payload: InstallRequest
    ) -> NodeAppInstallPreflight:
        require_same_origin(request)
        return await service().installer_preflight(request, node_name, payload)

    @router.post(
        "/api/app-installer/nodes/{node_name}/jobs", operation_id="installer_start"
    )
    async def start(
        request: Request, node_name: str, payload: InstallRequest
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
