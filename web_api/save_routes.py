"""Browser API for save management."""

from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Request, Response

from apps._save_models import SaveApply, SaveCatalogue, SaveId, SavePreview, SaveResult, SaveSelection, UploadId
from .browser import (
    BrowserFormRoute, WORKSPACE_UPLOAD_SUFFIX, MULTIPART_UPLOAD, SAVES_PREFIX, no_browser_cache, require_same_origin,
)

if TYPE_CHECKING:
    from web_dash.app_saves import ModWebSavesMixin


def create_save_router(backend: "ModWebSavesMixin | None" = None) -> APIRouter:
    router = APIRouter(
        prefix=SAVES_PREFIX, tags=["saves"], route_class=BrowserFormRoute, dependencies=[Depends(no_browser_cache)],
    )
    write = [Depends(require_same_origin)]

    def service() -> "ModWebSavesMixin":
        if backend is None:
            raise RuntimeError("Workspace backend is not configured.")
        return backend

    @router.get("/catalogue", operation_id="workspace_saves")
    async def catalogue(request: Request, node_name: str, app_name: str) -> SaveCatalogue:
        return await service().save_request(request, node_name, app_name, "catalogue", SaveCatalogue)

    @router.get("/download", operation_id="workspace_download_save", response_class=Response)
    async def download(
        request: Request, node_name: str, app_name: str, save_id: SaveId, portable: bool = True,
    ) -> Response:
        return await service().save_download(request, node_name, app_name, save_id, portable)

    @router.post(WORKSPACE_UPLOAD_SUFFIX, operation_id="workspace_inspect_save", dependencies=write, openapi_extra=MULTIPART_UPLOAD)
    async def upload(request: Request, node_name: str, app_name: str) -> SavePreview:
        return await service().save_upload(request, node_name, app_name)

    @router.post("/upload/{upload_id}/apply", operation_id="workspace_apply_save", dependencies=write)
    async def apply(
        request: Request, node_name: str, app_name: str, upload_id: UploadId, payload: SaveApply,
    ) -> SaveResult:
        return await service().save_request(request, node_name, app_name, f"upload/{upload_id}/apply", SaveResult, payload)

    @router.post("/upload/{upload_id}/discard", operation_id="workspace_discard_save", dependencies=write)
    async def discard(request: Request, node_name: str, app_name: str, upload_id: UploadId) -> SaveResult:
        return await service().save_request(request, node_name, app_name, f"upload/{upload_id}/discard", SaveResult)

    @router.post("/select", operation_id="workspace_select_save", dependencies=write)
    async def select(request: Request, node_name: str, app_name: str, payload: SaveSelection) -> SaveResult:
        return await service().save_request(request, node_name, app_name, "select", SaveResult, payload)

    @router.post("/delete", operation_id="workspace_delete_save", dependencies=write)
    async def delete(request: Request, node_name: str, app_name: str, payload: SaveSelection) -> SaveResult:
        return await service().save_request(request, node_name, app_name, "delete", SaveResult, payload)

    return router
