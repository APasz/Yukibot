"""Authenticated Portal routes for the standalone system monitor."""

from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    RedirectResponse,
    StreamingResponse,
)

from _async_utils import run_blocking
from node_api.system import (
    NodeRestartScheduleState,
    NodeSystemActionResult,
    NodeSystemCapabilities,
    NodeSystemHistory,
    NodeSystemLogTail,
)

from .browser import (
    BROWSER_NO_STORE_HEADERS,
    FRONTEND_ROOT,
    frontend_page,
    no_browser_cache,
    require_same_origin,
)
from .monitor_models import (
    MonitorAction,
    MonitorConfig,
    MonitorEdit,
    MonitorEditor,
    MonitorLog,
    MonitorRestarts,
    MonitorSection,
    OperationDetail,
    ScheduleChange,
)

if TYPE_CHECKING:
    from web_dash.monitoring import ModWebMonitoringMixin


def create_monitor_router(
    backend: "ModWebMonitoringMixin | None" = None,
    *,
    frontend_root: Path = FRONTEND_ROOT,
) -> APIRouter:
    router = APIRouter(tags=["monitor"], dependencies=[Depends(no_browser_cache)])
    prefix = "/api/monitor/{node_name}"
    writes = [Depends(require_same_origin)]

    def service() -> "ModWebMonitoringMixin":
        if backend is None:
            raise RuntimeError("Monitoring backend is not configured.")
        return backend

    @router.get(
        "/mod-web/nodes/{node_name}/system",
        include_in_schema=False,
        response_model=None,
    )
    def page(
        request: Request, node_name: str
    ) -> HTMLResponse | FileResponse | RedirectResponse:
        return frontend_page(
            request,
            authorize=lambda req: service().monitor_access(req, node_name),
            title="Node monitoring",
            frontend_root=frontend_root,
        )

    @router.get(prefix + "/config", operation_id="monitor_config")
    async def configuration(request: Request, node_name: str) -> MonitorConfig:
        return await service().monitor_config(request, node_name)

    @router.get(prefix + "/events", include_in_schema=False)
    async def events(
        request: Request, node_name: str, operations: bool = False
    ) -> StreamingResponse:
        access = await run_blocking(
            service().monitor_access, request, node_name, operator=operations
        )
        return StreamingResponse(
            service().monitor_events(request, access, operations=operations),
            media_type="text/event-stream",
            headers={**BROWSER_NO_STORE_HEADERS, "X-Accel-Buffering": "no"},
        )

    @router.get(prefix + "/history", operation_id="monitor_history")
    async def history(request: Request, node_name: str) -> NodeSystemHistory:
        async with service().monitor_request(
            request, node_name, operator=False
        ) as access:
            return await service().monitor_history(access)

    @router.get(prefix + "/capabilities", operation_id="monitor_capabilities")
    async def capabilities(request: Request, node_name: str) -> NodeSystemCapabilities:
        async with service().monitor_request(request, node_name) as access:
            return await service().monitor_capabilities(access)

    @router.get(prefix + "/restarts", operation_id="monitor_restarts")
    async def restarts(request: Request, node_name: str) -> MonitorRestarts:
        async with service().monitor_request(request, node_name) as access:
            return await service().monitor_restarts(access)

    @router.post(
        prefix + "/actions", operation_id="monitor_action", dependencies=writes
    )
    async def action(
        request: Request, node_name: str, payload: MonitorAction
    ) -> NodeSystemActionResult:
        async with service().monitor_request(request, node_name) as access:
            return await service().monitor_action(access, payload)

    @router.post(
        prefix + "/schedules", operation_id="monitor_schedule", dependencies=writes
    )
    async def schedule(
        request: Request, node_name: str, payload: ScheduleChange
    ) -> NodeRestartScheduleState:
        async with service().monitor_request(request, node_name) as access:
            return await service().monitor_schedule(access, payload)

    @router.get(prefix + "/settings/{section}", operation_id="monitor_settings")
    async def settings(
        request: Request, node_name: str, section: MonitorSection
    ) -> MonitorEditor:
        async with service().monitor_request(request, node_name) as access:
            return await service().monitor_editor(access, section)

    @router.put(prefix + "/settings", operation_id="monitor_save", dependencies=writes)
    async def save(
        request: Request, node_name: str, payload: MonitorEdit
    ) -> MonitorEditor:
        async with service().monitor_request(request, node_name) as access:
            return await service().monitor_editor(access, payload.section, payload)

    @router.get(prefix + "/logs", operation_id="monitor_logs")
    async def logs(request: Request, node_name: str) -> tuple[MonitorLog, ...]:
        async with service().monitor_request(request, node_name) as access:
            return await service().monitor_logs(access)

    @router.get(prefix + "/log", operation_id="monitor_log")
    async def log(request: Request, node_name: str, path: str) -> NodeSystemLogTail:
        async with service().monitor_request(request, node_name) as access:
            return await service().monitor_log(access, path)

    @router.get(prefix + "/operations/{operation_id}", operation_id="monitor_detail")
    async def detail(
        request: Request, node_name: str, operation_id: str
    ) -> OperationDetail:
        async with service().monitor_request(request, node_name) as access:
            return await service().monitor_detail(access, operation_id)

    @router.post(
        prefix + "/operations/{operation_id}/cancel",
        operation_id="monitor_cancel",
        dependencies=writes,
    )
    async def cancel(
        request: Request, node_name: str, operation_id: str
    ) -> OperationDetail:
        async with service().monitor_request(request, node_name) as access:
            return await service().monitor_detail(access, operation_id, cancel=True)

    return router
