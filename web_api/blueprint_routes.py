"""Same-origin workspace access to Satisfactory blueprints."""

from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Request

from apps._blueprint_models import BlueprintSelection, NodeBlueprintList, NodeBlueprintMutationResult
from .browser import BLUEPRINTS_PREFIX, BLUEPRINT_UPLOAD, WORKSPACE_UPLOAD_SUFFIX, BrowserFormRoute, require_same_origin

if TYPE_CHECKING:
    from web_dash.workspace import ModWebWorkspaceMixin


def create_blueprint_router(backend: "ModWebWorkspaceMixin | None" = None) -> APIRouter:
    router = APIRouter(prefix=BLUEPRINTS_PREFIX, tags=["blueprints"], route_class=BrowserFormRoute)
    write = [Depends(require_same_origin)]

    def service() -> "ModWebWorkspaceMixin":
        if backend is None:
            raise RuntimeError("Workspace backend is not configured.")
        return backend

    @router.get("", operation_id="workspace_blueprints")
    async def catalogue(request: Request, node_name: str, app_name: str) -> NodeBlueprintList:
        return await service().blueprint_catalogue(request, node_name, app_name)

    @router.post(WORKSPACE_UPLOAD_SUFFIX, operation_id="workspace_upload_blueprint",
                 dependencies=write, openapi_extra=BLUEPRINT_UPLOAD)
    async def upload(request: Request, node_name: str, app_name: str) -> NodeBlueprintMutationResult:
        return await service().blueprint_upload(request, node_name, app_name)

    @router.post("/delete", operation_id="workspace_delete_blueprint", dependencies=write)
    async def delete(
        request: Request, node_name: str, app_name: str, payload: BlueprintSelection,
    ) -> NodeBlueprintMutationResult:
        return await service().blueprint_delete(request, node_name, app_name, payload)

    return router
