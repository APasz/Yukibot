"""HTTP frontend and API for network diagnostics."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Annotated, Protocol
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from _async_utils import run_blocking

from .network_models import (
    DEFAULT_BANDWIDTH_SIZE,
    DEFAULT_BANDWIDTH_DURATION,
    NetworkAppList,
    NetworkAppName,
    NetworkBandwidthEndpoint,
    NetworkBandwidthSelection,
    NetworkBandwidthSize,
    NetworkBandwidthDuration,
    NetworkConfiguration,
    NetworkContext,
    NetworkNodeId,
    NetworkPortalBatch,
    NetworkPortalProbe,
    NetworkReport,
    NetworkReportInput,
    NetworkReportList,
)
from .network_reports import NetworkReportStore

from .browser import FRONTEND_ROOT, BrowserIdentity, frontend_page, no_browser_cache, require_same_origin


class NetworkBackend(Protocol):
    def require_network_access(self, request: Request) -> None: ...
    def network_identity(self, request: Request) -> BrowserIdentity: ...
    def network_configuration(
        self, identity: BrowserIdentity
    ) -> NetworkConfiguration: ...
    async def network_apps(self) -> NetworkAppList: ...
    async def network_latency(self, after_ms: int | None) -> list[NetworkPortalProbe]: ...
    async def network_bandwidth_session(
        self,
        request: Request,
        target_id: str,
        origin: str,
        size_bytes: NetworkBandwidthSize = DEFAULT_BANDWIDTH_SIZE,
        duration_ms: NetworkBandwidthDuration = DEFAULT_BANDWIDTH_DURATION,
    ) -> NetworkBandwidthEndpoint:
        """Authenticate the caller and issue a grant for that user only."""
        ...
    async def network_context(
        self,
        request: Request,
        node_name: str | None = None,
        app_name: str | None = None,
    ) -> NetworkContext: ...

    @property
    def network_reports(self) -> NetworkReportStore: ...


def create_network_router(
    backend: NetworkBackend | None = None, *, frontend_root: Path = FRONTEND_ROOT
) -> APIRouter:
    router = APIRouter(tags=["network-diagnostics"], dependencies=[Depends(no_browser_cache)])

    def service() -> NetworkBackend:
        if backend is None:
            raise RuntimeError("Network diagnostics backend is not configured.")
        return backend

    @router.get("/mod-web/network", response_model=None, include_in_schema=False)
    async def page(request: Request) -> HTMLResponse | FileResponse | RedirectResponse:
        return frontend_page(
            request, authorize=service().network_identity, title="Diagnostics", frontend_root=frontend_root
        )

    @router.get("/mod-web/frontend/assets/{asset_path:path}", include_in_schema=False)
    async def asset(asset_path: str) -> FileResponse:
        root = (frontend_root / "assets").resolve()
        target = (root / asset_path).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise HTTPException(404, "Frontend asset not found.")
        return FileResponse(
            target, headers={"Cache-Control": "public, max-age=31536000, immutable"}
        )

    @router.get("/api/network/config", operation_id="network_configuration")
    async def configuration(request: Request) -> NetworkConfiguration:
        return service().network_configuration(service().network_identity(request))

    @router.get("/api/network/context", operation_id="network_context")
    async def context(
        request: Request,
        node_name: Annotated[NetworkNodeId | None, Query()] = None,
        app_name: Annotated[NetworkAppName | None, Query()] = None,
    ) -> NetworkContext:
        service().require_network_access(request)
        if (node_name is None) != (app_name is None):
            raise HTTPException(422, "Choose both a node and an app.")
        return await service().network_context(request, node_name, app_name)

    @router.get("/api/network/apps", operation_id="network_apps")
    async def apps(request: Request) -> NetworkAppList:
        service().require_network_access(request)
        return await service().network_apps()

    @router.get("/api/network/latency", operation_id="network_latency")
    async def latency(
        request: Request, after_ms: Annotated[int | None, Query(ge=0)] = None,
    ) -> NetworkPortalBatch:
        received_at = round(time.time() * 1000)
        service().require_network_access(request)
        probes = await service().network_latency(after_ms)
        return NetworkPortalBatch(
            received_at_ms=received_at, sent_at_ms=round(time.time() * 1000), probes=probes,
        )

    @router.get("/api/network/reports", operation_id="network_reports")
    async def reports(request: Request) -> NetworkReportList:
        identity = service().network_identity(request)
        return NetworkReportList(
            reports=await run_blocking(service().network_reports.list, identity)
        )

    @router.post(
        "/api/network/bandwidth/{target_id}", operation_id="network_bandwidth_session"
    )
    async def bandwidth_session(
        request: Request,
        target_id: NetworkNodeId,
        payload: NetworkBandwidthSelection | None = None,
    ) -> NetworkBandwidthEndpoint:
        origin = require_same_origin(request)
        selection = NetworkBandwidthSelection() if payload is None else payload
        return await service().network_bandwidth_session(
            request, target_id, origin, selection.size_bytes, selection.duration_ms
        )

    @router.get("/api/network/reports/{report_id}", operation_id="network_report")
    async def report(report_id: UUID, request: Request) -> NetworkReport:
        identity = service().network_identity(request)
        result = await run_blocking(service().network_reports.get, report_id, identity)
        if result is None:
            raise HTTPException(404, "Diagnostics report not found.")
        return result

    @router.post("/api/network/reports", operation_id="save_network_report")
    async def save_report(
        recording: NetworkReportInput, request: Request
    ) -> NetworkReport:
        identity = service().network_identity(request)
        require_same_origin(request)
        try:
            return await run_blocking(
                service().network_reports.save, recording, identity
            )
        except PermissionError as error:
            raise HTTPException(403, str(error)) from error

    return router
