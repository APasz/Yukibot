"""Read game releases and start a reviewed operation on the owning node."""

from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Request

from _api_forms import PrivateFormRoute
from apps._update_models import ReleaseRefresh, UpdateCatalogue, UpdateCommand, UpdateStarted
from .browser import require_same_origin

if TYPE_CHECKING:
    from web_dash.workspace import ModWebWorkspaceMixin


def create_update_router(backend: "ModWebWorkspaceMixin | None" = None) -> APIRouter:
    router = APIRouter(
        prefix="/api/workspace/{node_name}/{app_name}/update", tags=["update"],
        route_class=PrivateFormRoute,
    )

    def service() -> "ModWebWorkspaceMixin":
        if backend is None:
            raise RuntimeError("Workspace backend is not configured.")
        return backend

    @router.get("/catalogue", operation_id="workspace_update_catalogue")
    async def catalogue(
        request: Request, node_name: str, app_name: str, refresh: ReleaseRefresh = "auto",
    ) -> UpdateCatalogue:
        return await service().update_catalogue(request, node_name, app_name, refresh=refresh)

    @router.post("/start", operation_id="workspace_update_start", dependencies=[Depends(require_same_origin)])
    async def start(
        request: Request, node_name: str, app_name: str, payload: UpdateCommand,
    ) -> UpdateStarted:
        return await service().start_update(request, node_name, app_name, payload)

    return router
