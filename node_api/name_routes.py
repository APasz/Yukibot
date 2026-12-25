"""Node access to mod-provided name groups and saved client files."""

from collections.abc import Callable

from fastapi import APIRouter, FastAPI, Request, Response

from _api_forms import PrivateFormRoute
from apps._app import App
from apps._names import NAMES_DOWNLOAD_SUFFIX, NAMES_ROUTE, NameGroup, NameGroupId, NodeNameGroups, NodeNameGroupUpdate
from node_auth import NodeApiScope
from .downloads import NodeDownloadStore
from .names import NodeNameService
from .route_contracts import NodeAuthenticatedRouteService


def register_name_routes(
    api: FastAPI, *, auth: NodeAuthenticatedRouteService, resolve_app: Callable[[str], App],
    names: NodeNameService, downloads: NodeDownloadStore, api_prefix: str,
) -> None:
    router = APIRouter(prefix=f"{api_prefix}/apps/{{app_name}}{NAMES_ROUTE}", route_class=PrivateFormRoute)

    @router.get("")
    async def groups(app_name: str, request: Request, access_token: str | None = None) -> NodeNameGroups:
        context = auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.CONFIGS_READ,))
        app = resolve_app(app_name)
        await auth.require_actor_level(context, app.lowest_config_file_read_level)
        return NodeNameGroups(groups=await names.groups(app))

    @router.put("/{group_id}")
    async def save(
        app_name: str, group_id: NameGroupId, payload: NodeNameGroupUpdate, request: Request,
        access_token: str | None = None,
    ) -> NameGroup:
        context = auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.CONFIGS_WRITE,))
        actor = auth.require_actor(context).require_actor_user_id()
        return await names.save(app=resolve_app(app_name), group_id=group_id, update=payload, actor_user_id=actor)

    @router.get(NAMES_DOWNLOAD_SUFFIX)
    async def download(app_name: str, request: Request, access_token: str | None = None) -> Response:
        context = auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.MODS_DOWNLOAD,))
        app = resolve_app(app_name)
        return await downloads.response(request=request, context=context, build=lambda: names.download(app))

    api.include_router(router)
