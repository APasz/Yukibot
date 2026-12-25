"""Actor-scoped blueprint access. Authorise before parsing multipart uploads."""

from collections.abc import Callable

from fastapi import APIRouter, FastAPI, HTTPException, Request
from starlette.datastructures import UploadFile

from _api_forms import PrivateFormRoute, require_multipart_upload
from _async_utils import run_blocking_owned
from _security import BLUEPRINT_ACCESS
from apps._app import App
from apps._blueprint_files import MAX_BLUEPRINT_FILES, classify_blueprint_upload_filenames
from apps._blueprint_models import BLUEPRINTS_ROUTE, BlueprintRevision, NodeBlueprintList, NodeBlueprintMutationResult
from apps.satisfactory import Satisfactory
from apps.satisfactory.blueprints import SHARED_SESSION
from apps.satisfactory.node_api import SatisfactoryBlueprintService, blueprint_errors, require_satisfactory
from node_auth import NodeApiScope
from .route_contracts import NodeAuthenticatedRouteService


def register_blueprint_routes(
    api: FastAPI, *, auth: NodeAuthenticatedRouteService, resolve_app: Callable[[str], App],
    blueprints: SatisfactoryBlueprintService, api_prefix: str,
) -> None:
    router = APIRouter(prefix=f"{api_prefix}/apps/{{app_name}}{BLUEPRINTS_ROUTE}", route_class=PrivateFormRoute)

    async def access(request: Request, app_name: str, scope: NodeApiScope) -> tuple[Satisfactory, int]:
        context = auth.require_access(request, None, app_name=app_name, scopes=(scope,))
        actor = auth.require_actor(await auth.require_actor_level(context, BLUEPRINT_ACCESS))
        return require_satisfactory(resolve_app(app_name)), actor.require_actor_user_id()

    @router.get("")
    async def catalogue(request: Request, app_name: str) -> NodeBlueprintList:
        game, actor = await access(request, app_name, NodeApiScope.BLUEPRINTS_READ)
        return await run_blocking_owned(blueprints.build_list, app=game, actor_user_id=actor)

    @router.post("/upload")
    async def upload(request: Request, app_name: str) -> NodeBlueprintMutationResult:
        game, actor = await access(request, app_name, NodeApiScope.BLUEPRINTS_WRITE)
        require_multipart_upload(request)
        async with request.form(max_files=MAX_BLUEPRINT_FILES, max_fields=1) as form:
            files: list[UploadFile] = []
            session = SHARED_SESSION
            for key, value in form.multi_items():
                if key == "upload" and isinstance(value, UploadFile):
                    files.append(value)
                elif key == "session_name" and isinstance(value, str):
                    session = value
                else:
                    raise HTTPException(422, "Send files as repeated upload fields.")
            with blueprint_errors():
                pair = classify_blueprint_upload_filenames([item.filename or "" for item in files])
            sources = {item.filename: item.file for item in files}
            return await run_blocking_owned(
                blueprints.upload, game, pair, sources[pair.module_filename],
                sources[pair.config_filename] if pair.config_filename else None,
                session_name=session, actor_user_id=actor,
            )

    @router.delete("/{blueprint_id:path}")
    async def delete(
        request: Request, app_name: str, blueprint_id: str, revision: BlueprintRevision | None = None,
    ) -> NodeBlueprintMutationResult:
        game, actor = await access(request, app_name, NodeApiScope.BLUEPRINTS_WRITE)
        return await run_blocking_owned(
            blueprints.delete_file, app=game, blueprint_id=blueprint_id, actor_user_id=actor, revision=revision,
        )

    api.include_router(router)
