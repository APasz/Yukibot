"""Shared instance artwork. Writes require Admin independently of Properties."""

from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, Header, Request, Response

from apps._artwork import (
    ARTWORK_BINDINGS, ARTWORK_LAYER, ARTWORK_UPLOAD, ArtworkMapping, ArtworkSlot, ArtworkState, ImageVersion, Revision,
)
from .browser import ARTWORK_PREFIX, BINARY_FILE, SINGLE_FILE_UPLOAD, BrowserFormRoute, require_same_origin

if TYPE_CHECKING:
    from web_dash.workspace import ModWebWorkspaceMixin


def create_artwork_router(backend: "ModWebWorkspaceMixin | None" = None) -> APIRouter:
    router = APIRouter(prefix=ARTWORK_PREFIX, tags=["artwork"], route_class=BrowserFormRoute)
    assets = APIRouter()
    write = [Depends(require_same_origin)]

    def service() -> "ModWebWorkspaceMixin":
        if backend is None:
            raise RuntimeError("Workspace backend is not configured.")
        return backend

    @router.get("/{slot}", operation_id="workspace_artwork")
    async def state(request: Request, node_name: str, app_name: str, slot: ArtworkSlot) -> ArtworkState:
        return await service().artwork_request(request, node_name, app_name, slot)

    @router.post(ARTWORK_UPLOAD, operation_id="workspace_upload_artwork", dependencies=write, openapi_extra=SINGLE_FILE_UPLOAD)
    async def upload(
        request: Request, node_name: str, app_name: str, slot: ArtworkSlot, revision: Revision,
    ) -> ArtworkState:
        return await service().artwork_upload(request, node_name, app_name, slot, revision)

    @router.put(ARTWORK_BINDINGS, operation_id="workspace_bind_artwork", dependencies=write)
    async def bind(request: Request, node_name: str, app_name: str, payload: ArtworkMapping) -> ArtworkState:
        return await service().artwork_request(request, node_name, app_name, ArtworkSlot.BANNER, payload)

    @router.delete("/{slot}", operation_id="workspace_reset_artwork", dependencies=write)
    async def reset(
        request: Request, node_name: str, app_name: str, slot: ArtworkSlot, revision: Revision,
    ) -> ArtworkState:
        return await service().artwork_request(request, node_name, app_name, slot, revision)

    @assets.get(
        ARTWORK_LAYER, operation_id="workspace_artwork_layer", response_class=Response,
        responses={
            200: {"content": {media: {"schema": BINARY_FILE} for media in ("image/webp", "image/svg+xml")}},
            304: {"description": "Unchanged layer"},
            404: {"description": "Layer not installed"},
            409: {"description": "Artwork needs repair"},
        },
    )
    async def layer(
        request: Request, node_name: str, app_name: str, slot: ArtworkSlot, digest: ImageVersion,
        if_none_match: Annotated[str | None, Header()] = None,
    ) -> Response:
        return await service().artwork_layer(request, node_name, app_name, slot, digest, if_none_match)

    router.include_router(assets)
    return router
