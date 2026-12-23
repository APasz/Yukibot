"""Authenticate before reading large bodies, and re-authorise every reviewed operation."""

from collections.abc import Callable

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from starlette.datastructures import UploadFile

from _api_forms import PrivateFormRoute
from _audit import audit_log
from _security import Power_Level
from apps._app import App
from apps._save_models import (
    MAX_SAVE_FILES, SaveAction, SaveApply, SaveCatalogue, SaveId, SavePreview, SaveResult, SaveSelection, UploadId,
)
from node_auth import SAVE_SELECTION_SCOPES, NodeApiScope
from .downloads import NodeDownloadStore
from .request_auth import NodeRequestContext
from .route_contracts import NodeAuthenticatedRouteService
from .saves import NodeSaveService, policy_for, require_download, save_errors
from .storage_service import NodeStorageService


def register_save_routes(
    api: FastAPI, *, auth: NodeAuthenticatedRouteService, resolve_app: Callable[[str], App],
    saves: NodeSaveService, storage: NodeStorageService, downloads: NodeDownloadStore, api_prefix: str,
) -> None:
    router = APIRouter(prefix=f"{api_prefix}/apps/{{app_name}}/saves", route_class=PrivateFormRoute)

    async def access(
        request: Request, app_name: str, *scopes: NodeApiScope,
    ) -> tuple[App, NodeRequestContext, int]:
        context = auth.require_access(request, None, app_name=app_name, scopes=scopes)
        app = resolve_app(app_name)
        policy_for(app)
        level = app.save_file_write_level if NodeApiScope.SAVES_WRITE in scopes else Power_Level.user
        context = auth.require_actor(await auth.require_actor_level(context, level))
        return app, context, context.require_actor_user_id()

    @router.get("/catalogue")
    async def catalogue(request: Request, app_name: str) -> SaveCatalogue:
        app, _, actor = await access(request, app_name, NodeApiScope.SAVES_READ)
        with save_errors():
            return await saves.catalogue(app, actor)

    @router.get("/download")
    async def download(request: Request, app_name: str, save_id: SaveId, portable: bool = True) -> Response:
        app, context, _ = await access(request, app_name, NodeApiScope.SAVES_DOWNLOAD)
        require_download(app)
        with save_errors():
            return await downloads.response(
                request=request, context=context,
                build=lambda: storage.build_save_download_response(app=app, save_id=save_id, portable=portable),
            )

    @router.post("/upload")
    async def upload(request: Request, app_name: str) -> SavePreview:
        app, _, actor = await access(request, app_name, NodeApiScope.SAVES_WRITE)
        saves.check_write(app)
        async with request.form(max_files=MAX_SAVE_FILES, max_fields=0) as form:
            files: list[UploadFile] = []
            for key, value in form.multi_items():
                if key != "upload" or not isinstance(value, UploadFile):
                    raise HTTPException(422, "Send files as repeated upload fields.")
                files.append(value)
            with save_errors():
                return await saves.inspect(app, actor, files)

    @router.post("/upload/{upload_id}/apply")
    async def apply(request: Request, app_name: str, upload_id: UploadId, payload: SaveApply) -> SaveResult:
        app, _, actor = await access(request, app_name, NodeApiScope.SAVES_WRITE)
        with save_errors():
            result = await saves.apply(app, actor, upload_id, payload)
        audit_log("save.imported", actor_user_id=actor, node_name=auth.node_name, app_name=app_name,
                  upload_id=upload_id, replacements=payload.replace_ids, destination=payload.destination.model_dump())
        return result

    @router.post("/upload/{upload_id}/discard")
    async def discard(request: Request, app_name: str, upload_id: UploadId) -> SaveResult:
        app, _, actor = await access(request, app_name, NodeApiScope.SAVES_WRITE)
        return await saves.discard(app, actor, upload_id)

    @router.post("/delete")
    async def delete(request: Request, app_name: str, payload: SaveSelection) -> SaveResult:
        app, _, actor = await access(request, app_name, NodeApiScope.SAVES_WRITE)
        with save_errors():
            result = await saves.change(app, actor, payload, SaveAction.DELETE)
        audit_log("save.file_deleted", actor_user_id=actor, node_name=auth.node_name, app_name=app_name, save_id=payload.id)
        return result

    @router.post("/select")
    async def select(request: Request, app_name: str, payload: SaveSelection) -> SaveResult:
        app, _, actor = await access(request, app_name, *SAVE_SELECTION_SCOPES)
        with save_errors():
            result = await saves.change(app, actor, payload, SaveAction.SELECT)
        audit_log("save.selected", actor_user_id=actor, node_name=auth.node_name, app_name=app_name, save_id=payload.id)
        return result

    api.include_router(router)
