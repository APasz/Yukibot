"""Same-origin workspace access to Minecraft recipes and the KubeJS item browser."""

from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Request, Response

from apps._recipe_models import (
    ITEM_ICON_SUFFIX, ITEMS_SUFFIX, RECIPES_ROUTE, ItemRegistryState, RecipeEdit, RecipeState, ResourceId,
)
from .browser import BINARY_FILE, BrowserFormRoute, require_same_origin

if TYPE_CHECKING:
    from web_dash.workspace import ModWebWorkspaceMixin


def create_recipe_router(backend: "ModWebWorkspaceMixin | None" = None) -> APIRouter:
    router = APIRouter(
        prefix="/api/workspace/{node_name}/{app_name}" + RECIPES_ROUTE, tags=["recipes"], route_class=BrowserFormRoute,
    )
    assets = APIRouter()

    def service() -> "ModWebWorkspaceMixin":
        if backend is None:
            raise RuntimeError("Workspace backend is not configured.")
        return backend

    @router.get("", operation_id="workspace_recipes")
    async def read(request: Request, node_name: str, app_name: str) -> RecipeState:
        return await service().recipe_request(request, node_name, app_name, RecipeState)

    @router.post("", operation_id="workspace_save_recipe", dependencies=[Depends(require_same_origin)])
    async def save(request: Request, node_name: str, app_name: str, payload: RecipeEdit) -> RecipeState:
        return await service().recipe_request(request, node_name, app_name, RecipeState, payload)

    @router.get(ITEMS_SUFFIX, operation_id="workspace_recipe_items")
    async def items(request: Request, node_name: str, app_name: str) -> ItemRegistryState:
        return await service().recipe_request(request, node_name, app_name, ItemRegistryState)

    @assets.get(
        ITEM_ICON_SUFFIX, operation_id="workspace_recipe_item_icon", response_class=Response,
        responses={200: {"content": {media: {"schema": BINARY_FILE} for media in ("image/png", "image/svg+xml")}}},
    )
    async def icon(request: Request, node_name: str, app_name: str, item_id: ResourceId) -> Response:
        return await service().recipe_item_icon(request, node_name, app_name, item_id)

    router.include_router(assets)
    return router
