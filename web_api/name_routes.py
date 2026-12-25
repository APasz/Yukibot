"""Same-origin access to native name groups and saved client archives."""

from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Request, Response

from apps._names import NAMES_DOWNLOAD_SUFFIX, NAMES_ROUTE, NameGroup, NameGroupId, NodeNameGroupUpdate
from .browser import BINARY_FILE, BrowserFormRoute, require_same_origin
from .workspace_shell import WorkspaceNames

if TYPE_CHECKING:
    from web_dash.app_names import ModWebNamesMixin


def create_name_router(backend: "ModWebNamesMixin | None" = None) -> APIRouter:
    router = APIRouter(
        prefix="/api/workspace/{node_name}/{app_name}" + NAMES_ROUTE, tags=["names"], route_class=BrowserFormRoute,
    )

    def service() -> "ModWebNamesMixin":
        if backend is None:
            raise RuntimeError("Workspace backend is not configured.")
        return backend

    @router.get("", operation_id="workspace_names")
    async def catalogue(request: Request, node_name: str, app_name: str) -> WorkspaceNames:
        return await service().workspace_names(request, node_name, app_name)

    @router.put("/{group_id}", operation_id="workspace_save_name_group", dependencies=[Depends(require_same_origin)])
    async def save(
        request: Request, node_name: str, app_name: str, group_id: NameGroupId, payload: NodeNameGroupUpdate,
    ) -> NameGroup:
        return await service().workspace_save_name_group(request, node_name, app_name, group_id, payload)

    @router.get(
        NAMES_DOWNLOAD_SUFFIX, operation_id="workspace_download_names", response_class=Response,
        responses={status: {"content": {"application/zip": {"schema": BINARY_FILE}}} for status in (200, 206)},
    )
    async def download(request: Request, node_name: str, app_name: str) -> Response:
        return await service().download_names(request, node_name, app_name)

    return router
