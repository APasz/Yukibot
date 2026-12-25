"""Same-origin workspace access to the Factorio Generation editor and replacement previews."""

from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Request

from apps._generation_models import (
    GENERATION_ROUTE, GenerationApply, GenerationPath, GenerationPreview,
    GenerationSelection, GenerationState, GenerationUpdate, MapExchangeConsent, MapExchangeImport, MapExchangeSelection,
    MapExchangeString,
)
from .browser import BrowserFormRoute, require_same_origin

if TYPE_CHECKING:
    from web_dash.workspace import ModWebWorkspaceMixin


def create_generation_router(backend: "ModWebWorkspaceMixin | None" = None) -> APIRouter:
    router = APIRouter(
        prefix="/api/workspace/{node_name}/{app_name}" + GENERATION_ROUTE, tags=["generation"], route_class=BrowserFormRoute,
    )
    write = [Depends(require_same_origin)]

    def service() -> "ModWebWorkspaceMixin":
        if backend is None:
            raise RuntimeError("Workspace backend is not configured.")
        return backend

    @router.get(GenerationPath.SETTINGS, operation_id="workspace_generation")
    async def state(request: Request, node_name: str, app_name: str) -> GenerationState:
        return await service().generation_request(request, node_name, app_name, GenerationState)

    @router.post(GenerationPath.SETTINGS, operation_id="workspace_save_generation", dependencies=write)
    async def save(request: Request, node_name: str, app_name: str, payload: GenerationUpdate) -> GenerationState:
        return await service().generation_request(request, node_name, app_name, GenerationState, payload)

    @router.get(GenerationPath.EXCHANGE, operation_id="workspace_export_map_exchange")
    async def export(request: Request, node_name: str, app_name: str) -> MapExchangeString:
        return await service().generation_request(
            request, node_name, app_name, MapExchangeString, suffix=GenerationPath.EXCHANGE,
        )

    @router.post(GenerationPath.EXPORT, operation_id="workspace_export_live_map_exchange", dependencies=write)
    async def export_live(
        request: Request, node_name: str, app_name: str, payload: MapExchangeConsent,
    ) -> MapExchangeString:
        return await service().generation_request(
            request, node_name, app_name, MapExchangeString, payload, suffix=GenerationPath.EXPORT,
        )

    @router.post(GenerationPath.EXCHANGE, operation_id="workspace_preview_map_exchange", dependencies=write)
    async def preview_exchange(
        request: Request, node_name: str, app_name: str, payload: MapExchangeImport,
    ) -> GenerationPreview:
        return await service().generation_request(
            request, node_name, app_name, GenerationPreview, payload, suffix=GenerationPath.EXCHANGE,
        )

    @router.post(GenerationPath.RUNNING_WORLD, operation_id="workspace_preview_running_world", dependencies=write)
    async def preview_running_world(
        request: Request, node_name: str, app_name: str, payload: MapExchangeSelection,
    ) -> GenerationPreview:
        return await service().generation_request(
            request, node_name, app_name, GenerationPreview, payload, suffix=GenerationPath.RUNNING_WORLD,
        )

    @router.post(GenerationPath.REPAIR, operation_id="workspace_preview_generation_repair", dependencies=write)
    async def preview_repair(
        request: Request, node_name: str, app_name: str, payload: GenerationSelection,
    ) -> GenerationPreview:
        return await service().generation_request(
            request, node_name, app_name, GenerationPreview, payload, suffix=GenerationPath.REPAIR,
        )

    @router.post(GenerationPath.APPLY, operation_id="workspace_apply_generation", dependencies=write)
    async def apply(request: Request, node_name: str, app_name: str, payload: GenerationApply) -> GenerationState:
        return await service().generation_request(
            request, node_name, app_name, GenerationState, payload, suffix=GenerationPath.APPLY,
        )

    return router
