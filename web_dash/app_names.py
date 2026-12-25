"""Permission-aware name editor access shared by the Portal and transitional editor."""

from urllib.parse import quote

from fastapi import HTTPException, Request, Response

from _security import Power_Level
from apps._mod_models import mod_capabilities_for_scope
from apps._names import NAMES_DOWNLOAD_ROUTE, NAMES_ROUTE, NameGroup, NodeNameGroupUpdate, name_list_archive_filename
from mod_web_auth import ModWebUser
from node_api.app_state import NodeAppEntry
from node_api.mod import required_mod_download_level
from node_auth import NodeApiScope
from web_api.workspace_shell import WorkspaceNames
from .app_properties import node_request
from .constants import _REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT
from .node_access import HttpNodeAppAccess
from .service_base import ModWebServiceSupport
from .types import ModWebNodeLink
from .utils import _resolve_app_scope
from .workspace import ModWebWorkspaceMixin

_UNSUPPORTED = "No enabled naming mods provide name groups."


async def write_name_group(
    backend: ModWebServiceSupport, node: ModWebNodeLink, app_name: str, user: ModWebUser,
    group_id: str, update: NodeNameGroupUpdate, *, required_level: Power_Level,
) -> NameGroup:
    backend._require_user_level(user=user, required_level=required_level)
    with node_request():
        payload = await backend._remote_json_async(
            node=node, app_name=app_name, user=user, scopes=(NodeApiScope.CONFIGS_WRITE,), method="PUT",
            path=f"/apps/{quote(app_name, safe='')}{NAMES_ROUTE}/{quote(group_id, safe='')}",
            json_payload=update.model_dump(mode="json"), passthrough_errors=True,
        )
        saved = NameGroup.model_validate(payload)
        if saved.group_id != group_id:
            raise ValueError("The node returned a different name group.")
        return saved


class ModWebNamesMixin(ModWebWorkspaceMixin):
    async def _names_access(
        self, request: Request, node_name: str, app_name: str,
    ) -> tuple[ModWebUser, ModWebNodeLink, NodeAppEntry]:
        user, node, entry = await self._workspace_entry(request, node_name, app_name, level=Power_Level.visitor)
        if not entry.supports_names:
            raise HTTPException(404, _UNSUPPORTED)
        return user, node, entry

    async def workspace_names(self, request: Request, node_name: str, app_name: str) -> WorkspaceNames:
        user, node, entry = await self._names_access(request, node_name, app_name)
        level = self._user_level(user)
        scope = _resolve_app_scope(app_name=entry.name, app_scope=entry.scope)
        can_download = (
            mod_capabilities_for_scope(scope).requires_client_name_files
            and level >= required_mod_download_level(None)
        )
        can_read = level >= entry.config_read_level
        groups = ()
        if can_read:
            with node_request():
                groups = await HttpNodeAppAccess(reader=self, node=node, app_name=entry.name, user=user).names()
            if groups is None:
                raise HTTPException(404, _UNSUPPORTED)
        return WorkspaceNames(
            groups=groups, can_read=can_read, can_write=level >= entry.config_write_level,
            download_filename=name_list_archive_filename(entry.name) if can_download else None,
        )

    async def workspace_save_name_group(
        self, request: Request, node_name: str, app_name: str, group_id: str, update: NodeNameGroupUpdate,
    ) -> NameGroup:
        user, node, entry = await self._names_access(request, node_name, app_name)
        return await write_name_group(
            self, node, entry.name, user, group_id, update, required_level=entry.config_write_level,
        )

    async def download_names(self, request: Request, node_name: str, app_name: str) -> Response:
        user, node = await self.workspace_access(request, node_name, level=required_mod_download_level(None))
        with node_request():
            return await self._remote_stream_response_async(
                node=node, app_name=app_name, user=user, request=request,
                path=f"/apps/{quote(app_name, safe='')}{NAMES_DOWNLOAD_ROUTE}",
                scopes=(NodeApiScope.MODS_DOWNLOAD,), timeout=_REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT,
                passthrough_errors=True,
            )
