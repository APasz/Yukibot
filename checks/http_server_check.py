"""Uvicorn lifecycle on a separate event loop."""

from __future__ import annotations

import asyncio
import socket
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI

from _http_server import ThreadedHttpServer

_HOST = "127.0.0.1"


def test_server_reports_bind_failure_before_returning() -> None:
    async def exercise(port: int) -> None:
        server = ThreadedHttpServer("test", FastAPI, startup_timeout=5)
        with pytest.raises(RuntimeError, match="Failed to start test"):
            await server.start(host=_HOST, port=port)
        await server.start(host=_HOST, port=0)
        await server.stop()

    with socket.socket() as listener:
        listener.bind((_HOST, 0))
        listener.listen()
        asyncio.run(exercise(listener.getsockname()[1]))


@pytest.mark.parametrize("cancel", [True, False], ids=("cancel", "timeout"))
def test_interrupted_startup_cleans_up_and_allows_retry(cancel: bool) -> None:
    async def exercise() -> None:
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        closed = threading.Event()
        threads: list[threading.Thread] = []

        @asynccontextmanager
        async def lifespan(_: FastAPI) -> AsyncIterator[None]:
            threads.append(threading.current_thread())
            try:
                if len(threads) == 1:
                    loop.call_soon_threadsafe(entered.set)
                    await asyncio.sleep(3)
                yield
            finally:
                closed.set()

        server = ThreadedHttpServer("test", lambda: FastAPI(lifespan=lifespan), startup_timeout=0.5)
        start = asyncio.create_task(server.start(host=_HOST, port=0))
        try:
            await asyncio.wait_for(entered.wait(), timeout=2)
            if cancel:
                start.cancel()
            with pytest.raises(asyncio.CancelledError if cancel else TimeoutError):
                await start
            assert closed.is_set()
            assert not threads[0].is_alive()
            await server.start(host=_HOST, port=0)
            assert len(threads) == 2
        finally:
            await server.stop()

    asyncio.run(exercise())


def test_shutdown_propagates_lifespan_failure() -> None:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        raise ValueError("failed cleanup")

    async def exercise() -> None:
        server = ThreadedHttpServer("test", lambda: FastAPI(lifespan=lifespan), startup_timeout=5)
        await server.start(host=_HOST, port=0)
        with pytest.raises(RuntimeError, match="Failed to stop test"):
            await server.stop()
        await server.stop()

    asyncio.run(exercise())
