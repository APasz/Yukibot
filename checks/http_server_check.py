"""Uvicorn lifecycle on a separate event loop."""

from __future__ import annotations

import asyncio
import socket
import threading
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import httpx2
import pytest
from fastapi import FastAPI, Request
from starlette.types import Message

from _http_server import ThreadedHttpServer
from web_api.browser import EventStream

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
        async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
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


def test_browser_stream_releases_subscriber_when_send_fails() -> None:
    async def exercise() -> None:
        closed = asyncio.Event()

        async def updates() -> AsyncGenerator[str]:
            try:
                yield "data: ready\n\n"
            finally:
                closed.set()

        async def send(message: Message) -> None:
            if message["type"] == "http.response.body":
                raise BrokenPipeError

        response = EventStream(Request({"type": "http", "app": FastAPI()}), updates())
        with pytest.raises(BrokenPipeError):
            await response.stream_response(send)
        assert closed.is_set()

    asyncio.run(exercise())


def test_shutdown_finishes_idle_browser_stream_before_lifespan_cleanup() -> None:
    closed = threading.Event()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        yield
        assert closed.is_set()

    async def updates() -> AsyncGenerator[str]:
        try:
            yield "data: ready\n\n"
            await asyncio.Event().wait()
        finally:
            closed.set()

    app = FastAPI(lifespan=lifespan)

    @app.get("/events")
    async def events(request: Request) -> EventStream:
        return EventStream(request, updates())

    async def exercise() -> None:
        server = ThreadedHttpServer("test", lambda: app, startup_timeout=5)
        with socket.socket() as listener:
            listener.bind((_HOST, 0))
            port = listener.getsockname()[1]
        await server.start(host=_HOST, port=port)
        try:
            async with httpx2.AsyncClient(trust_env=False) as client:
                async with client.stream("GET", f"http://{_HOST}:{port}/events") as response:
                    lines = response.aiter_lines()
                    assert await anext(lines) == "data: ready"
                    await asyncio.wait_for(server.stop(), timeout=3)
                    assert [line async for line in lines] == [""]
        finally:
            await server.stop()

    asyncio.run(exercise())


def test_shutdown_propagates_lifespan_failure() -> None:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        yield
        raise ValueError("failed cleanup")

    async def exercise() -> None:
        server = ThreadedHttpServer("test", lambda: FastAPI(lifespan=lifespan), startup_timeout=5)
        await server.start(host=_HOST, port=0)
        with pytest.raises(RuntimeError, match="Failed to stop test"):
            await server.stop()
        await server.stop()

    asyncio.run(exercise())
