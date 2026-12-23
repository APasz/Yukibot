"""Authenticated game-node API for raw text configs."""

from collections.abc import Callable

from fastapi import APIRouter, FastAPI, Request, Response

from _api_forms import PrivateFormRoute
from _security import Power_Level
from apps._app import App
from apps._config_models import (
    ConfigCatalogue, ConfigCreate, ConfigDeleted, ConfigDocument, ConfigId, ConfigRootId, ConfigSelection, ConfigWrite,
)
from node_auth import NodeApiScope
from .configs import NodeConfigService
from .downloads import NodeDownloadStore
from .request_auth import NodeRequestContext
from .route_contracts import NodeAuthenticatedRouteService


def register_config_routes(
    api: FastAPI, *, auth: NodeAuthenticatedRouteService, resolve_app: Callable[[str], App],
    configs: NodeConfigService, downloads: NodeDownloadStore, api_prefix: str,
) -> None:
    router = APIRouter(prefix=f"{api_prefix}/apps/{{app_name}}/configs", route_class=PrivateFormRoute)

    async def access(request: Request, app_name: str, scope: NodeApiScope) -> tuple[App, int, NodeRequestContext]:
        context = auth.require_access(request, None, app_name=app_name, scopes=(scope,))
        context = auth.require_actor(await auth.require_actor_level(context, Power_Level.visitor))
        return resolve_app(app_name), context.require_actor_user_id(), context

    @router.get("/catalogue")
    async def catalogue(request: Request, app_name: str) -> ConfigCatalogue:
        app, actor, _ = await access(request, app_name, NodeApiScope.CONFIGS_READ)
        return await configs.catalogue(app, actor)

    @router.get("/file")
    async def read(request: Request, app_name: str, file_id: ConfigId) -> ConfigDocument:
        app, actor, _ = await access(request, app_name, NodeApiScope.CONFIGS_READ)
        return await configs.read(app, actor, file_id)

    @router.get("/download")
    async def download(
        request: Request, app_name: str, root_id: ConfigRootId, relative_path: ConfigId | None = None,
    ) -> Response:
        app, actor, context = await access(request, app_name, NodeApiScope.CONFIGS_READ)
        files, root = await configs.download_root(app, actor, root_id)
        return await downloads.response(
            request=request, context=context, build=lambda: configs.download(app, files, root, relative_path),
        )

    @router.post("/write")
    async def write(request: Request, app_name: str, payload: ConfigWrite) -> ConfigDocument:
        app, actor, _ = await access(request, app_name, NodeApiScope.CONFIGS_WRITE)
        return await configs.write(app, actor, payload)

    @router.post("/create")
    async def create(request: Request, app_name: str, payload: ConfigCreate) -> ConfigDocument:
        app, actor, _ = await access(request, app_name, NodeApiScope.CONFIGS_WRITE)
        return await configs.create(app, actor, payload)

    @router.post("/delete")
    async def delete(request: Request, app_name: str, payload: ConfigSelection) -> ConfigDeleted:
        app, actor, _ = await access(request, app_name, NodeApiScope.CONFIGS_WRITE)
        return await configs.delete(app, actor, payload)

    api.include_router(router)
