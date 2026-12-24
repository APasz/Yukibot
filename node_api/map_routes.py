"""Authenticated node endpoints for rendered maps."""

# pyright: reportUnusedFunction=false

from collections.abc import Callable
from typing import Annotated, NamedTuple

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request, Response

from _api_forms import PrivateFormRoute
from _async_utils import run_blocking_owned
from _security import MAP_READ_ACCESS, MAP_WRITE_ACCESS
from apps._app import App
from apps._map_models import (
    AnnotationId, MapAnnotation, MapAnnotationDraft, MapAnnotationEdit, MapAnnotationList, MapAnnotationSelection,
    MapAsset, MapManifest, MapPath, MapPlayerList, MapTileIndexResponse, MapTileName, MapTileRange, MapWorldId,
    MapWorldSettings, MapZoom,
)
from mod_web_auth import ModWebUser
from node_auth import NodeApiScope
from .map_service import InvalidAnnotationStore, NodeMapService
from .request_auth import NodeRequestContext
from .route_contracts import NodeAuthenticatedRouteService


class _Grant(NamedTuple):
    app: App
    context: NodeRequestContext


def _asset_response(asset: MapAsset, media_type: str) -> Response:
    content, etag = asset
    headers = {"Cache-Control": "private, no-cache", "ETag": etag, "X-Content-Type-Options": "nosniff"}
    if content is None:
        return Response(status_code=304, headers=headers)
    return Response(content, media_type=media_type, headers=headers)


async def _execute[**P, T](fn: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    try:
        return await run_blocking_owned(fn, *args, **kwargs)
    except FileNotFoundError as error:
        raise HTTPException(404, "This map or tile is unavailable for the configured save.") from error
    except InvalidAnnotationStore as error:
        raise HTTPException(500, "The map annotation file is invalid. Ask an admin to check it.") from error
    except ValueError as error:
        raise HTTPException(400, "Invalid map data or coordinates.") from error
    except OSError as error:
        raise HTTPException(503, "Map data is temporarily unavailable.") from error


def register_map_routes(
    nicegui_app: FastAPI, *, auth: NodeAuthenticatedRouteService, resolve_app: Callable[[str], App],
    map_annotation_creator_name: Callable[[App, int, ModWebUser | None], str | None],
    maps: NodeMapService, api_prefix: str,
) -> None:
    prefix = f"{api_prefix}/apps/{{app_name}}/map"
    router = APIRouter(prefix=prefix, route_class=PrivateFormRoute)
    tiles = APIRouter(prefix=prefix)

    async def access(request: Request, app_name: str) -> _Grant:
        write = request.method == "POST"
        scope = NodeApiScope.MAP_WRITE if write else NodeApiScope.MAP_READ
        context = auth.require_access(request, None, app_name=app_name, scopes=(scope,))
        level = MAP_WRITE_ACCESS if write else MAP_READ_ACCESS
        context = await auth.require_actor_level(auth.require_actor(context), level)
        return _Grant(resolve_app(app_name), context)

    @router.get(MapPath.MANIFEST)
    async def manifest(grant: Annotated[_Grant, Depends(access)]) -> MapManifest:
        return await _execute(maps.provider(grant.app).manifest)

    @router.get(MapPath.SETTINGS)
    async def settings(grant: Annotated[_Grant, Depends(access)], world_name: MapWorldId) -> MapWorldSettings:
        return await _execute(maps.provider(grant.app).settings, world_name)

    @router.get(MapPath.PLAYERS)
    async def players(grant: Annotated[_Grant, Depends(access)], world_name: MapWorldId) -> MapPlayerList:
        return await _execute(maps.provider(grant.app).players, world_name)

    @tiles.get(MapPath.INDEX, response_model=MapTileIndexResponse)
    async def tile_index(
        grant: Annotated[_Grant, Depends(access)], world_name: MapWorldId, area: Annotated[MapTileRange, Query()],
        if_none_match: Annotated[str | None, Header()] = None,
    ) -> Response:
        asset = await _execute(maps.provider(grant.app).viewport, world_name, area, if_none_match)
        return _asset_response(asset, "application/json")

    @tiles.get(MapPath.TILE, response_class=Response)
    async def tile(
        grant: Annotated[_Grant, Depends(access)], world_name: MapWorldId, zoom: MapZoom, tile_name: MapTileName,
        if_none_match: Annotated[str | None, Header()] = None,
    ) -> Response:
        asset = await _execute(maps.provider(grant.app).tile, world_name, zoom, tile_name, if_none_match)
        return _asset_response(asset, "image/png")

    @router.get(MapPath.ANNOTATIONS)
    async def annotations(grant: Annotated[_Grant, Depends(access)], world_name: MapWorldId) -> MapAnnotationList:
        app, context = grant
        return await _execute(maps.annotations, app, world_name, context.require_actor_user_id())

    @router.post(MapPath.ANNOTATIONS)
    async def create(
        grant: Annotated[_Grant, Depends(access)], world_name: MapWorldId,
        payload: MapAnnotationDraft,
    ) -> MapAnnotation:
        app, context = grant
        actor = context.require_actor_user_id()
        return await _execute(
            maps.change_annotation, app, world_name, actor, payload,
            creator_name=map_annotation_creator_name(app, actor, context.web_user),
        )

    @router.post(MapPath.EDIT)
    async def edit(
        grant: Annotated[_Grant, Depends(access)], world_name: MapWorldId,
        annotation_id: AnnotationId, payload: MapAnnotationEdit,
    ) -> MapAnnotation:
        app, context = grant
        return await _execute(
            maps.change_annotation, app, world_name, context.require_actor_user_id(), payload, annotation_id=annotation_id,
        )

    @router.post(MapPath.DELETE)
    async def delete(
        grant: Annotated[_Grant, Depends(access)], world_name: MapWorldId,
        annotation_id: AnnotationId, payload: MapAnnotationSelection,
    ) -> MapAnnotation:
        app, context = grant
        return await _execute(
            maps.change_annotation, app, world_name, context.require_actor_user_id(), payload, annotation_id=annotation_id,
        )

    nicegui_app.include_router(router)
    nicegui_app.include_router(tiles)
