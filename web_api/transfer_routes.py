"""Private, same-account transfer snapshots and explicit cancellation."""

import asyncio
from collections.abc import AsyncGenerator, Callable
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse

from _async_utils import run_blocking
from .browser import EventStream, no_browser_cache, require_same_origin
from .transfers import HEARTBEAT_SECONDS, TransferRegistry, TransferSnapshot

if TYPE_CHECKING:
    from mod_web_auth import ModWebUser


def create_transfer_router(
    transfers: TransferRegistry | None = None, authorize: Callable[[Request], ModWebUser] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/transfers", tags=["transfers"], dependencies=[Depends(no_browser_cache)])

    async def account(request: Request) -> int:
        if authorize is None:
            raise RuntimeError("Transfer authentication is not configured.")
        return (await run_blocking(authorize, request)).discord_id

    def registry() -> TransferRegistry:
        if transfers is None:
            raise RuntimeError("Transfer tracking is not configured.")
        return transfers

    @router.get("", operation_id="transfer_snapshot")
    async def snapshot(request: Request) -> TransferSnapshot:
        return registry().snapshot(await account(request))

    async def updates(request: Request, owner: int) -> AsyncGenerator[str]:
        tracker = registry()
        first = True
        delivered = None
        with tracker.subscribe(owner) as changed:
            while True:
                try:
                    async with asyncio.timeout(HEARTBEAT_SECONDS):
                        await changed.wait()
                except TimeoutError:
                    pass
                try:
                    if await account(request) != owner:
                        raise HTTPException(403)
                except HTTPException as error:
                    if error.status_code not in {401, 403}:
                        raise
                    yield f"event: {'signed-out' if error.status_code == 401 else 'forbidden'}\ndata: {{}}\n\n"
                    return
                if changed.is_set():
                    changed.clear()
                    latest = tracker.latest_result(owner)
                    full = first or latest is not delivered
                    event = "snapshot" if full else "active"
                    payload = tracker.snapshot(owner, include_recent=full)
                    first = False
                    delivered = latest
                    yield f"event: {event}\ndata: {payload.model_dump_json()}\n\n"
                else:
                    yield "event: heartbeat\ndata: {}\n\n"

    @router.get("/events", response_class=StreamingResponse, operation_id="transfer_events")
    async def events(request: Request) -> EventStream:
        return EventStream(request, updates(request, await account(request)))

    @router.post("/{transfer_id}/cancel", operation_id="cancel_transfer", status_code=204)
    async def cancel(request: Request, transfer_id: str) -> Response:
        require_same_origin(request)
        registry().cancel(await account(request), transfer_id)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    return router
