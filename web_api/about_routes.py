"""Public About page and its read-only browser configuration."""

from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict

from apps._install_types import AppInstallProfile

from .browser import FRONTEND_ROOT, BrowserDeployment, BrowserIdentity, frontend_page, no_browser_cache
from .frontend_assets import PageAssets


class AboutApplication(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    scope: str
    label: str
    install_profile: AppInstallProfile = AppInstallProfile.STANDARD


class AboutConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    identity: BrowserIdentity | None
    deployment: BrowserDeployment | None = None
    supported_apps: tuple[AboutApplication, ...]
    repository_url: str


def create_about_router(
    configuration: Callable[[Request], AboutConfiguration] | None = None,
    *,
    frontend_root: Path = FRONTEND_ROOT,
) -> APIRouter:
    router = APIRouter(tags=["about"], dependencies=[Depends(no_browser_cache)])

    assets = PageAssets("About", "/api/about/config")

    @router.get("/auth/about", response_model=None, include_in_schema=False)
    async def page(request: Request) -> HTMLResponse | FileResponse | RedirectResponse:
        return frontend_page(request, authorize=None, title="About", assets=assets, frontend_root=frontend_root)

    @router.get(assets.config, operation_id="about_configuration")
    async def config(request: Request) -> AboutConfiguration:
        if configuration is None:
            raise RuntimeError("About backend is not configured.")
        return configuration(request)

    return router
