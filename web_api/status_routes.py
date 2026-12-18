"""Authenticated readiness checks for automatic error-page recovery."""

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from .browser import no_browser_cache
from .status_models import StatusRecoveryState


def create_status_router(
    recovery: Callable[[Request, str, str | None], Awaitable[StatusRecoveryState]] | None = None,
) -> APIRouter:
    router = APIRouter(tags=["status-pages"], dependencies=[Depends(no_browser_cache)])

    @router.get("/api/status/nodes/{node_name}", operation_id="status_recovery")
    async def node_recovery(
        request: Request,
        node_name: str,
        app_name: Annotated[str | None, Query(min_length=1, max_length=256)] = None,
    ) -> StatusRecoveryState:
        if recovery is None:
            raise RuntimeError("Status recovery is not configured.")
        return await recovery(request, node_name, app_name)

    return router
