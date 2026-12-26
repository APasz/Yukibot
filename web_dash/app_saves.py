"""Same-origin Portal transport for Saves."""

from urllib.parse import quote

from fastapi import Request, Response
from pydantic import BaseModel

from _security import Power_Level
from apps._save_models import SavePreview
from node_auth import SAVE_SELECTION_SCOPES, NodeApiScope
from .app_properties import node_request
from .constants import _REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT, _REMOTE_NODE_LONG_MUTATION_TIMEOUT_SECONDS
from .workspace import ModWebWorkspaceMixin


def _path(app_name: str, suffix: str) -> str:
    return f"/apps/{quote(app_name, safe='')}/saves/{suffix}"


class ModWebSavesMixin(ModWebWorkspaceMixin):
    async def save_request[T: BaseModel](
        self, request: Request, node_name: str, app_name: str, suffix: str, result: type[T],
        payload: BaseModel | None = None,
    ) -> T:
        user, node = await self.workspace_access(request, node_name, level=Power_Level.user)
        scopes: tuple[NodeApiScope, ...]
        if suffix == "select":
            scopes = SAVE_SELECTION_SCOPES
        elif suffix == "catalogue":
            scopes = (NodeApiScope.SAVES_READ,)
        else:
            scopes = (NodeApiScope.SAVES_WRITE,)
        with node_request():
            data = await self._remote_json_async(
                node=node, user=user, app_name=app_name, path=_path(app_name, suffix), scopes=scopes,
                method="GET" if suffix == "catalogue" else "POST",
                json_payload=payload.model_dump(mode="json") if payload else None,
                passthrough_errors=True, timeout=_REMOTE_NODE_LONG_MUTATION_TIMEOUT_SECONDS,
            )
            return result.model_validate(data)

    async def save_upload(self, request: Request, node_name: str, app_name: str) -> SavePreview:
        user, node = await self.workspace_access(request, node_name, level=Power_Level.user)
        return await self.stream_workspace_upload(
            request, node, app_name, user, scope=NodeApiScope.SAVES_WRITE,
            path=_path(app_name, "upload"), params={}, result=SavePreview, review=True,
        )

    async def save_download(
        self, request: Request, node_name: str, app_name: str, save_id: str, portable: bool,
    ) -> Response:
        user, node = await self.workspace_access(request, node_name, level=Power_Level.user)
        with node_request():
            return await self._remote_stream_response_async(
                node=node, user=user, app_name=app_name, request=request, path=_path(app_name, "download"),
                query={"save_id": save_id, "portable": str(portable).lower()}, scopes=(NodeApiScope.SAVES_DOWNLOAD,),
                timeout=_REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT, passthrough_errors=True,
            )
