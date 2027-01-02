"""Standalone Aliases page and authenticated JSON API."""

from pathlib import Path
from typing import Protocol

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from .aliases_models import (
    AliasConfiguration,
    AliasProfile,
    AliasSaveRequest,
    AliasSaveResult,
    AliasUserId,
    alias_user_id,
)
from .browser import FRONTEND_ROOT, BrowserIdentity, frontend_page, no_browser_cache, require_same_origin
from .frontend_assets import PageAssets


class AliasesBackend(Protocol):
    def browser_identity(self, request: Request) -> BrowserIdentity: ...
    async def alias_configuration(self, request: Request) -> AliasConfiguration: ...
    async def alias_profile(self, request: Request, user_id: int) -> AliasProfile: ...
    async def save_alias_profile(
        self, request: Request, user_id: int, payload: AliasSaveRequest
    ) -> AliasSaveResult: ...


def create_aliases_router(backend: AliasesBackend | None = None, *, frontend_root: Path = FRONTEND_ROOT) -> APIRouter:
    router = APIRouter(tags=["aliases"], dependencies=[Depends(no_browser_cache)])

    assets = PageAssets("Aliases", "/api/aliases/config")

    def service() -> AliasesBackend:
        if backend is None:
            raise RuntimeError("Aliases backend is not configured.")
        return backend

    def target_id(value: str) -> int:
        try:
            return alias_user_id(value)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @router.get("/profile", response_model=None, include_in_schema=False)
    @router.get("/mod-web/profile", response_model=None, include_in_schema=False)
    @router.get("/aliases", response_model=None, include_in_schema=False)
    @router.get("/mod-web/aliases", response_model=None, include_in_schema=False)
    def page(request: Request) -> HTMLResponse | FileResponse | RedirectResponse:
        return frontend_page(
            request, authorize=service().browser_identity, title="Profile", assets=assets, frontend_root=frontend_root
        )

    @router.get(assets.config, operation_id="alias_configuration")
    async def configuration(request: Request) -> AliasConfiguration:
        return await service().alias_configuration(request)

    @router.get("/api/aliases/users/{user_id}", operation_id="alias_profile")
    async def profile(user_id: AliasUserId, request: Request) -> AliasProfile:
        return await service().alias_profile(request, target_id(user_id))

    @router.put("/api/aliases/users/{user_id}", operation_id="save_alias_profile")
    async def save(user_id: AliasUserId, payload: AliasSaveRequest, request: Request) -> AliasSaveResult:
        require_same_origin(request)
        return await service().save_alias_profile(request, target_id(user_id), payload)

    return router
