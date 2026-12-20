"""HTTP and WebSocket registration for app console routes."""

from __future__ import annotations

import logging
from collections.abc import Callable

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketException, status

from fastapi.responses import StreamingResponse

from _async_utils import run_blocking
from _audit import audit_log
from apps._app import App
from apps._logs import InstanceLog, LogListing, LogPreview
from .logs import LogArchive, LogId, download_archive, download_log, preview_log, select_logs
from .app_operations import NodeAppOperationsService
from .console import NodeConsoleActionExecuteRequest, NodeConsoleActionExecutionResult
from .realtime_service import NodeRealtimeService
from .route_contracts import HttpExceptionFactory, NodeAuthenticatedRouteService
from node_auth import NodeApiScope


def register_console_routes(
    nicegui_app: FastAPI,
    *,
    auth: NodeAuthenticatedRouteService,
    resolve_app: Callable[[str], App],
    operations: NodeAppOperationsService,
    realtime: NodeRealtimeService,
    api_prefix: str,
    http_exception: HttpExceptionFactory,
    traffic_log: logging.Logger,
) -> None:
    """Register per-app console action and stdout endpoints."""
    log_path = f"{api_prefix}/apps/{{app_name}}/logs"

    async def logs(request: Request, app_name: str) -> tuple[int, tuple[InstanceLog, ...]]:
        context = auth.require_access(request, None, app_name=app_name, scopes=(NodeApiScope.LOGS_READ,))
        actor = auth.require_actor(context).require_actor_user_id()
        return actor, await operations.list_logs(resolve_app(app_name), actor)

    @nicegui_app.get(log_path)
    async def list_logs(request: Request, app_name: str) -> LogListing:
        _, files = await logs(request, app_name)
        return LogListing(files=tuple(item.info for item in files))

    @nicegui_app.get(log_path + "/{log_id}/preview")
    async def preview(request: Request, app_name: str, log_id: LogId, expanded: bool = False) -> LogPreview:
        _, files = await logs(request, app_name)
        item = select_logs(files, [log_id])[0]
        return await run_blocking(preview_log, item, 500 if expanded else 100)

    @nicegui_app.get(log_path + "/{log_id}/download")
    async def download(request: Request, app_name: str, log_id: LogId) -> StreamingResponse:
        actor, files = await logs(request, app_name)
        item = select_logs(files, [log_id])[0]
        audit_log("app.log_download", actor_user_id=actor, node_name=auth.node_name, app_name=app_name, log_id=log_id)
        return await run_blocking(download_log, item)

    @nicegui_app.post(log_path + "/archive")
    async def archive(request: Request, app_name: str, payload: LogArchive) -> StreamingResponse:
        actor, files = await logs(request, app_name)
        selected = select_logs(files, payload.ids)
        audit_log(
            "app.logs_archive", actor_user_id=actor, node_name=auth.node_name, app_name=app_name, count=len(selected)
        )
        return download_archive(app_name, selected)

    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/console-actions")
    async def _list_console_actions(
        app_name: str,
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info("Node API console action list request: node=%s app=%s", auth.node_name, app_name)
        context = auth.require_access(
            request, access_token, app_name=app_name, scopes=(NodeApiScope.APP_CONTROL,)
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        app = resolve_app(app_name)
        return operations.build_console_action_list(app=app, actor_user_id=actor_user_id).to_mapping()

    @nicegui_app.post(f"{api_prefix}/apps/{{app_name}}/console-actions/{{action_key}}")
    async def _execute_console_action_route(
        app_name: str,
        action_key: str,
        payload: dict[str, object],
        request: Request,
        access_token: str | None = None,
    ) -> dict[str, object]:
        traffic_log.info(
            "Node API console action execute request: node=%s app=%s action=%s",
            auth.node_name,
            app_name,
            action_key,
        )
        context = auth.require_access(
            request, access_token, app_name=app_name, scopes=(NodeApiScope.APP_CONTROL,)
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        execute_request: NodeConsoleActionExecuteRequest = NodeConsoleActionExecuteRequest.model_validate(payload)
        app = resolve_app(app_name)
        result: NodeConsoleActionExecutionResult = await operations.execute_console_action(
            app=app,
            action_key=action_key,
            raw_value=execute_request.value,
            actor_user_id=actor_user_id,
        )
        audit_log(
            "app.console_action_executed",
            actor_user_id=actor_user_id,
            node_name=auth.node_name,
            app_name=app.name,
            console_action_key=action_key,
            required_level=operations.resolve_console_action(app, action_key).power_level.name,
            success=result.success,
        )
        return result.to_mapping()

    @nicegui_app.get(f"{api_prefix}/apps/{{app_name}}/console/stdout")
    async def _read_console_stdout_route(
        app_name: str,
        request: Request,
        access_token: str | None = None,
        max_lines: int = 200,
    ) -> dict[str, object]:
        traffic_log.info("Node API console stdout request: node=%s app=%s", auth.node_name, app_name)
        if max_lines < 1 or max_lines > 500:
            raise http_exception(400, "Console stdout line limit must be between 1 and 500.")
        context = auth.require_access(
            request, access_token, app_name=app_name, scopes=(NodeApiScope.APP_CONTROL,)
        )
        actor_user_id = auth.require_actor(context).require_actor_user_id()
        app = resolve_app(app_name)
        result = await operations.read_console_stdout(
            app=app,
            actor_user_id=actor_user_id,
            max_lines=max_lines,
        )
        return result.to_mapping()

    @nicegui_app.websocket(f"{api_prefix}/apps/{{app_name}}/console/stdout/stream")
    async def _console_stdout_stream(
        websocket: WebSocket,
        app_name: str,
        access_token: str | None = None,
        max_lines: int = 200,
    ) -> None:
        traffic_log.info("Node API console stdout stream request: node=%s app=%s", auth.node_name, app_name)
        if max_lines < 1 or max_lines > 500:
            raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION, reason="Invalid stdout line limit.")
        auth.require_websocket_token_access(
            websocket=websocket,
            access_token=access_token,
            app_name=app_name,
            scopes=(NodeApiScope.APP_CONTROL,),
        )
        try:
            app = resolve_app(app_name)
        except HTTPException as xcp:
            raise auth.websocket_exception_from_http(xcp) from xcp
        await realtime.serve_console_stdout_stream(
            websocket=websocket,
            app=app,
            max_lines=max_lines,
        )
