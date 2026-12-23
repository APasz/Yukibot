"""Portal transport for the Configs workspace and the transitional NiceGUI editor."""

from typing import Literal, assert_never
from urllib.parse import quote, urlencode

from fastapi import Request, Response
from pydantic import BaseModel

from apps._config_models import ConfigCreate, ConfigRead, ConfigSelection, ConfigWrite, NodeFactorioModSettings
from mod_web_auth import ModWebUser
from node_auth import NodeApiScope
from .app_properties import node_request
from .constants import _REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT
from .service_base import ModWebServiceSupport
from .types import ModWebNodeLink
from .workspace import ModWebWorkspaceMixin

type ConfigRequest = Literal["catalogue", "mod-settings", "reset-mod-settings"] | ConfigCreate | ConfigRead

_MUTATION_PATHS = {
    ConfigCreate: "configs/create",
    ConfigWrite: "configs/write",
    ConfigSelection: "configs/delete",
}


def _path(app_name: str, suffix: str) -> str:
    return f"/apps/{quote(app_name, safe='')}/{suffix}"


async def request_config[T: BaseModel](
    backend: ModWebServiceSupport, node: ModWebNodeLink, app_name: str, user: ModWebUser,
    action: ConfigRequest, result: type[T],
) -> T:
    method: Literal["GET", "POST", "DELETE"] = "GET"
    payload = None
    match action:
        case ConfigCreate() | ConfigSelection():
            method = "POST"
            payload = action.model_dump(mode="json")
            suffix = _MUTATION_PATHS[type(action)]
        case ConfigRead():
            suffix = f"configs/file?{urlencode({'file_id': action.id})}"
        case "catalogue":
            suffix = "configs/catalogue"
        case "mod-settings" | "reset-mod-settings":
            suffix = "factorio/mod-settings"
            if action == "reset-mod-settings":
                method = "DELETE"
        case _:
            assert_never(action)
    scope = NodeApiScope.CONFIGS_READ if method == "GET" else NodeApiScope.CONFIGS_WRITE
    with node_request():
        data = await backend._remote_json_async(
            node=node, user=user, app_name=app_name, path=_path(app_name, suffix), scopes=(scope,),
            method=method, json_payload=payload,
            passthrough_errors=True,
        )
        return result.model_validate(data)


class ModWebConfigsMixin(ModWebWorkspaceMixin):
    async def config_request[T: BaseModel](
        self, request: Request, node_name: str, app_name: str, action: ConfigRequest, result: type[T],
    ) -> T:
        user, node = await self.workspace_access(request, node_name)
        return await request_config(self, node, app_name, user, action, result)

    async def config_download(
        self, request: Request, node_name: str, app_name: str, *,
        target: Literal["configs/download", "factorio/mod-settings/download"], query: dict[str, str],
    ) -> Response:
        user, node = await self.workspace_access(request, node_name)
        with node_request():
            return await self._remote_stream_response_async(
                node=node, user=user, app_name=app_name, request=request, path=_path(app_name, target),
                query=query, scopes=(NodeApiScope.CONFIGS_READ,), timeout=_REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT,
                passthrough_errors=True,
            )

    async def config_mod_settings_upload(self, request: Request, node_name: str, app_name: str) -> NodeFactorioModSettings:
        user, node = await self.workspace_access(request, node_name)
        return await self.stream_workspace_upload(
            request, node, app_name, user, scope=NodeApiScope.CONFIGS_WRITE,
            path=_path(app_name, "factorio/mod-settings/upload"), params={}, result=NodeFactorioModSettings,
        )
