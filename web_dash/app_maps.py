"""Portal transport for map data. Only validated path and viewport fields go upstream."""

from urllib.parse import quote

from fastapi import Request, Response
from pydantic import BaseModel

from _security import MAP_READ_ACCESS, MAP_WRITE_ACCESS
from apps._map_models import MapTileRange
from node_auth import NodeApiScope
from .app_properties import node_request
from .workspace import ModWebWorkspaceMixin


def _path(app_name: str, suffix: str) -> str:
    return f"/apps/{quote(app_name, safe='')}/map{suffix}"


class ModWebMapsMixin(ModWebWorkspaceMixin):
    async def map_request[T: BaseModel](
        self, request: Request, node_name: str, app_name: str, suffix: str, result: type[T],
        payload: BaseModel | None = None,
    ) -> T:
        write = payload is not None
        level = MAP_WRITE_ACCESS if write else MAP_READ_ACCESS
        user, node = await self.workspace_access(request, node_name, level=level)
        scope = NodeApiScope.MAP_WRITE if write else NodeApiScope.MAP_READ
        with node_request():
            data = await self._remote_json_async(
                node=node, user=user, app_name=app_name, path=_path(app_name, suffix), scopes=(scope,),
                method="POST" if write else "GET", json_payload=payload.model_dump(mode="json") if payload else None,
                passthrough_errors=True,
            )
            return result.model_validate(data)

    async def map_asset(
        self, request: Request, node_name: str, app_name: str, suffix: str, if_none_match: str | None,
        area: MapTileRange | None = None,
    ) -> Response:
        user, node = await self.workspace_access(request, node_name, level=MAP_READ_ACCESS)
        with node_request():
            return await self._remote_stream_response_async(
                node=node, user=user, app_name=app_name, if_none_match=if_none_match, path=_path(app_name, suffix),
                query=area.model_dump() if area else None, scopes=(NodeApiScope.MAP_READ,), passthrough_errors=True,
            )
