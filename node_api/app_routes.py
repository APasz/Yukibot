"""HTTP registration for app summaries, runtime state, and app control."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Body, FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import Response
from pydantic import ValidationError

from _async_utils import run_blocking
from apps._app import App
from apps._update_models import ReleaseRefresh, UpdateCatalogue
from _api_forms import NO_STORE_HEADERS
from .app_state import (
    NodeAppMutationService,
    NODE_APP_MUTATION_ADAPTER,
    NodeAppTokenRequest,
    NodeAppRuntimeSummary,
    required_app_mutation_scope,
)
from .mod_service import NodeModService
from .process import NodeAppProcessSummary
from .realtime_service import NodeRealtimeService
from .route_contracts import (
    HttpExceptionFactory,
    NodeAuthenticatedRouteService,
)
from node_auth import NodeApiScope

_INVALID_APP_MUTATION_REQUEST = "App mutation request is invalid."


def register_app_routes(
    nicegui_app: FastAPI,
    *,
    auth: NodeAuthenticatedRouteService,
    resolve_app: Callable[[str], App],
    mod_service: NodeModService,
    build_cached_runtime_summary: Callable[[App], Awaitable[NodeAppRuntimeSummary]],
    build_process_summary: Callable[[App], NodeAppProcessSummary],
    mutations: NodeAppMutationService,
    realtime: NodeRealtimeService,
    api_prefix: str,
    http_exception: HttpExceptionFactory,
    traffic_log: logging.Logger,
) -> None:
    """Register app catalogue extensions, runtime, and app-control endpoints."""
    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/process")
    async def _process_summary(
        app_name: str, request: Request, response: Response, access_token: str | None = None
    ) -> NodeAppProcessSummary:
        auth.require_access(
            request, access_token, app_name=app_name, scopes=(NodeApiScope.APPS_READ,)
        )
        response.headers["Cache-Control"] = "no-store"
        return await run_blocking(build_process_summary, resolve_app(app_name))

    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/mods")
    async def _list_mods(app_name: str, request: Request, access_token: str | None = None) -> dict[str, object]:
        traffic_log.info("Node API mods list request: node=%s app=%s", auth.node_name, app_name)
        auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.MODS_READ,))
        app = resolve_app(app_name)
        return (await mod_service.build_mod_list(app)).to_mapping()

    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/runtime")
    async def _runtime_summary(
        app_name: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info(
            "Node API runtime summary request: node=%s app=%s",
            auth.node_name,
            app_name,
        )
        auth.require_access(request, access_token, app_name=app_name, scopes=(NodeApiScope.MODS_READ,))
        app = resolve_app(app_name)
        return (await build_cached_runtime_summary(app)).to_mapping()

    @nicegui_app.websocket(f"{api_prefix}/apps/{{app_name}}/state/stream")
    async def _app_state_stream(
        websocket: WebSocket,
        app_name: str,
        access_token: str | None = None,
    ) -> None:
        traffic_log.info(
            "Node API app state stream request: node=%s app=%s",
            auth.node_name,
            app_name,
        )
        auth.require_websocket_token_access(
            websocket=websocket,
            access_token=access_token,
            app_name=app_name,
            scopes=(NodeApiScope.APPS_READ, NodeApiScope.MODS_READ),
        )
        try:
            app = resolve_app(app_name)
        except HTTPException as xcp:
            raise auth.websocket_exception_from_http(xcp) from xcp
        await realtime.serve_app_state_stream(websocket, app)

    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/update/catalogue")
    async def _update_catalogue(
        app_name: str, request: Request, response: Response, refresh: ReleaseRefresh = "auto",
    ) -> UpdateCatalogue:
        context = auth.require_access(request, None, app_name=app_name, scopes=(NodeApiScope.APP_MANAGE,))
        actor = auth.require_actor(context).require_actor_user_id()
        response.headers.update(NO_STORE_HEADERS)
        return await mutations.update_catalogue(resolve_app(app_name), actor, refresh=refresh)

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/mutate")
    async def _mutate_app(
        app_name: str,
        request: Request,
        payload: Annotated[object, Body()],
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info("Node API app mutation request: node=%s app=%s", auth.node_name, app_name)
        if not isinstance(payload, dict):
            raise http_exception(400, _INVALID_APP_MUTATION_REQUEST)
        try:
            mutation_request = NODE_APP_MUTATION_ADAPTER.validate_python(payload)
        except ValidationError:
            # Pydantic error details retain submitted input, which may be a secret token.
            raise http_exception(400, _INVALID_APP_MUTATION_REQUEST) from None
        required_scope = required_app_mutation_scope(mutation_request.action)
        context = auth.require_access(
            request,
            access_token,
            app_name=app_name,
            scopes=(required_scope,),
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        app = resolve_app(app_name)
        try:
            result = await mutations.mutate(
                app=app,
                mutation=mutation_request,
                actor_user_id=actor_user_id,
            )
        except PermissionError as error:
            raise http_exception(403, str(error)) from None
        except ValueError as error:
            detail = (
                _INVALID_APP_MUTATION_REQUEST
                if isinstance(error, ValidationError) or isinstance(mutation_request, NodeAppTokenRequest)
                else str(error)
            )
            raise http_exception(400, detail) from None
        return result.to_mapping()
