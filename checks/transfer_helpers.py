"""Streaming responses, request scopes and local transfer servers."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from typing import cast

from aiohttp import web
from starlette.types import Message, Scope

from mod_web_auth import ModWebUser
from web_api.transfers import Transfer, TransferRegistry
from web_dash.types import ModWebNodeLink


def _start_download(registry: TransferRegistry, *, owner: int = 42, resume: str | None = None) -> Transfer:
    return registry.download(owner, node="review", app="game", label="mod.zip", retry_path=None, resume=resume)


async def _chunks(*chunks: bytes) -> AsyncIterator[bytes]:
    for chunk in chunks:
        yield chunk


async def _receive() -> Message:
    await asyncio.Event().wait()
    raise AssertionError("Unexpected receive completion")


def _scope(spec_version: str = "2.4") -> Scope:
    return {"type": "http", "asgi": {"spec_version": spec_version}}


_USER = ModWebUser(discord_id=42, username="review", global_name=None, avatar_hash=None)
_NODE = ModWebNodeLink(
    node_name="review",
    label="Review",
    url="/mod-web/nodes/review",
    api_base_url="https://node.example/api/node",
    api_url="/api/node-proxy/review/apps",
    is_current=False,
)


@asynccontextmanager
async def _serve(application: web.Application) -> AsyncGenerator[str, None]:
    runner = web.AppRunner(application, shutdown_timeout=1.0)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = cast(tuple[str, int], runner.addresses[0])[1]
        yield f"http://127.0.0.1:{port}"
    finally:
        await runner.cleanup()
