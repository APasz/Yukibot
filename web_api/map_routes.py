"""Typed same-origin map endpoints for the workspace."""

from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, Header, Query, Request, Response

from apps._map_models import (
    AnnotationId, MapAnnotation, MapAnnotationDraft, MapAnnotationEdit, MapAnnotationList, MapAnnotationSelection,
    MapManifest, MapPath, MapPlayerList, MapTileIndexResponse, MapTileName, MapTileRange, MapWorldId, MapWorldSettings,
    MapZoom,
)
from .browser import BrowserFormRoute, require_same_origin

if TYPE_CHECKING:
    from web_dash.app_maps import ModWebMapsMixin

MAP_PREFIX = "/api/workspace/{node_name}/{app_name}/map"


def create_map_router(backend: "ModWebMapsMixin | None" = None) -> APIRouter:
    router = APIRouter(prefix=MAP_PREFIX, tags=["map"], route_class=BrowserFormRoute)
    assets = APIRouter()
    write = [Depends(require_same_origin)]

    def service() -> "ModWebMapsMixin":
        if backend is None:
            raise RuntimeError("Workspace backend is not configured.")
        return backend

    @router.get(MapPath.MANIFEST, operation_id="workspace_map_manifest")
    async def manifest(request: Request, node_name: str, app_name: str) -> MapManifest:
        return await service().map_request(request, node_name, app_name, MapPath.MANIFEST, MapManifest)

    @router.get(MapPath.SETTINGS, operation_id="workspace_map_settings")
    async def settings(request: Request, node_name: str, app_name: str, world_name: MapWorldId) -> MapWorldSettings:
        path = MapPath.SETTINGS.format(world_name=world_name)
        return await service().map_request(request, node_name, app_name, path, MapWorldSettings)

    @router.get(MapPath.PLAYERS, operation_id="workspace_map_players")
    async def players(request: Request, node_name: str, app_name: str, world_name: MapWorldId) -> MapPlayerList:
        path = MapPath.PLAYERS.format(world_name=world_name)
        return await service().map_request(request, node_name, app_name, path, MapPlayerList)

    @router.get(MapPath.ANNOTATIONS, operation_id="workspace_map_annotations")
    async def annotations(request: Request, node_name: str, app_name: str, world_name: MapWorldId) -> MapAnnotationList:
        path = MapPath.ANNOTATIONS.format(world_name=world_name)
        return await service().map_request(request, node_name, app_name, path, MapAnnotationList)

    @router.post(MapPath.ANNOTATIONS, operation_id="workspace_create_map_annotation", dependencies=write)
    async def create(
        request: Request, node_name: str, app_name: str, world_name: MapWorldId, payload: MapAnnotationDraft,
    ) -> MapAnnotation:
        path = MapPath.ANNOTATIONS.format(world_name=world_name)
        return await service().map_request(request, node_name, app_name, path, MapAnnotation, payload)

    @router.post(MapPath.EDIT, operation_id="workspace_edit_map_annotation", dependencies=write)
    async def edit(
        request: Request, node_name: str, app_name: str, world_name: MapWorldId, annotation_id: AnnotationId,
        payload: MapAnnotationEdit,
    ) -> MapAnnotation:
        path = MapPath.EDIT.format(world_name=world_name, annotation_id=annotation_id)
        return await service().map_request(request, node_name, app_name, path, MapAnnotation, payload)

    @router.post(MapPath.DELETE, operation_id="workspace_delete_map_annotation", dependencies=write)
    async def delete(
        request: Request, node_name: str, app_name: str, world_name: MapWorldId, annotation_id: AnnotationId,
        payload: MapAnnotationSelection,
    ) -> MapAnnotation:
        path = MapPath.DELETE.format(world_name=world_name, annotation_id=annotation_id)
        return await service().map_request(request, node_name, app_name, path, MapAnnotation, payload)

    @assets.get(
        MapPath.INDEX, operation_id="workspace_map_index", response_model=MapTileIndexResponse,
        responses={304: {"description": "Unchanged viewport"}},
    )
    async def index(
        request: Request, node_name: str, app_name: str, world_name: MapWorldId, area: Annotated[MapTileRange, Query()],
        if_none_match: Annotated[str | None, Header()] = None,
    ) -> Response:
        path = MapPath.INDEX.format(world_name=world_name)
        return await service().map_asset(request, node_name, app_name, path, if_none_match, area)

    @assets.get(
        MapPath.TILE, operation_id="workspace_map_tile", response_class=Response,
        responses={
            200: {"content": {"image/png": {"schema": {"type": "string", "format": "binary"}}}},
            304: {"description": "Unchanged tile"},
        },
    )
    async def tile(
        request: Request, node_name: str, app_name: str, world_name: MapWorldId, zoom: MapZoom, tile_name: MapTileName,
        if_none_match: Annotated[str | None, Header()] = None,
    ) -> Response:
        path = MapPath.TILE.format(world_name=world_name, zoom=zoom, tile_name=tile_name)
        return await service().map_asset(request, node_name, app_name, path, if_none_match)

    router.include_router(assets)
    return router
