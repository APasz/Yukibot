"""Threaded Uvicorn lifecycle shared by Portal and the standalone node API."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Generator
from concurrent.futures import Future
from contextlib import contextmanager
from socket import socket
from typing import cast

import uvicorn
from anyio import CancelScope
from fastapi import FastAPI, Request
from uvicorn.lifespan.on import LifespanOn

from _async_utils import wait_with_deferred_cancellation

log = logging.getLogger(__name__)
_GRACEFUL_SHUTDOWN_SECONDS = 5
_SHUTDOWN_TIMEOUT_SECONDS = 10.0


class _EventStreams:
    """End long-lived subscriptions on the server loop before waiting for ordinary requests."""

    def __init__(self) -> None:
        self.active: set[CancelScope] = set()
        self.closing = False

    def close(self) -> None:
        self.closing = True
        for stream in self.active:
            stream.cancel()


@contextmanager
def event_stream_lifetime(request: Request) -> Generator[CancelScope | None]:
    """Cancel this subscription when the threaded host begins draining connections."""
    app = cast(FastAPI, request.app)
    streams: object = getattr(app.state, "event_streams", None)
    if not isinstance(streams, _EventStreams):
        # Standalone ASGI hosts manage their own shutdown.
        yield None
        return
    with CancelScope() as scope:
        streams.active.add(scope)
        try:
            if streams.closing:
                scope.cancel()
            yield scope
        finally:
            streams.active.remove(scope)


class _Server(uvicorn.Server):
    """Report readiness only after lifespan startup and socket binding both succeed."""

    def __init__(self, app: FastAPI, *, name: str, host: str, port: int) -> None:
        super().__init__(
            uvicorn.Config(
                app, host=host, port=port, log_config=None, access_log=False, lifespan="on",
                timeout_graceful_shutdown=_GRACEFUL_SHUTDOWN_SECONDS,
            )
        )
        self.thread = threading.Thread(target=self._run, name=name, daemon=True)
        self.ready: Future[None] = Future()
        self.error: Exception | SystemExit | None = None
        self._startup_task: asyncio.Task[object] | None = None
        self._streams = _EventStreams()
        app.state.event_streams = self._streams

    async def shutdown(self, sockets: list[socket] | None = None) -> None:
        self._streams.close()
        await super().shutdown(sockets=sockets)

    async def startup(self, sockets: list[socket] | None = None) -> None:
        self._startup_task = asyncio.current_task()
        try:
            if not self.should_exit:
                await super().startup(sockets=sockets)
                self.ready.set_result(None)
        finally:
            self._startup_task = None

    def request_exit(self) -> None:
        self.should_exit = True
        task = self._startup_task
        if task is None:
            return
        # Uvicorn only checks should_exit after startup. Recheck on its loop so
        # a concurrent successful bind still gets a graceful shutdown.
        def cancel_startup() -> None:
            if self._startup_task is task:
                task.cancel()

        loop = task.get_loop()
        try:
            loop.call_soon_threadsafe(cancel_startup)
        except RuntimeError:
            if not loop.is_closed():
                raise

    def _run(self) -> None:
        try:
            self.run()
            if self.started and cast(LifespanOn, self.lifespan).should_exit:
                self.error = RuntimeError("ASGI lifespan shutdown failed.")
        except asyncio.CancelledError:
            if not self.should_exit:
                self.error = RuntimeError("Unexpected server cancellation.")
        except (Exception, SystemExit) as error:
            self.error = error
            log.exception("%s server failed", self.thread.name)
        finally:
            if not self.ready.done():
                self.ready.set_result(None)


class ThreadedHttpServer:
    def __init__(self, name: str, app_factory: Callable[[], FastAPI], *, startup_timeout: float) -> None:
        self._name = name
        self._app_factory = app_factory
        self._startup_timeout = startup_timeout
        self._lock = asyncio.Lock()
        self._server: _Server | None = None

    async def start(self, *, host: str, port: int) -> None:
        async with self._lock:
            current = self._server
            if current is not None and current.thread.is_alive():
                if current.should_exit:
                    raise RuntimeError(f"{self._name} is still shutting down.")
                if (current.config.host, current.config.port) != (host, port):
                    raise RuntimeError(f"{self._name} is already listening on a different address.")
                return
            server = _Server(self._app_factory(), name=self._name, host=host, port=port)
            server.thread.start()
            self._server = server
            try:
                async with asyncio.timeout(self._startup_timeout):
                    await asyncio.shield(asyncio.wrap_future(server.ready))
            except (TimeoutError, asyncio.CancelledError) as error:
                await self._stop(server)
                if isinstance(error, TimeoutError):
                    raise TimeoutError(f"Timed out while starting {self._name}.") from error
                raise
            if not server.started or server.error is not None:
                await self._stop(server)
                raise RuntimeError(f"Failed to start {self._name} on {host}:{port}.") from server.error

    async def _stop(self, server: _Server) -> None:
        server.request_exit()
        join = asyncio.create_task(asyncio.to_thread(server.thread.join, _SHUTDOWN_TIMEOUT_SECONDS))
        cancelled = await wait_with_deferred_cancellation(join)
        if server.thread.is_alive():
            raise TimeoutError(f"Timed out while stopping {self._name}.")
        self._server = None
        if cancelled:
            raise asyncio.CancelledError

    async def stop(self) -> None:
        async with self._lock:
            server = self._server
            if server is not None:
                await self._stop(server)
                if server.error is not None:
                    raise RuntimeError(f"Failed to stop {self._name}.") from server.error
