from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Literal, cast
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
import pytest
from fastapi import HTTPException
from starlette.requests import ClientDisconnect, Request
from starlette.responses import Response
from starlette.types import Message, Scope

from mod_web_auth import ModWebUser
from node_auth import NodeApiScope
from web_api.notification_models import MAX_SAFE_INTEGER
from web_api.transfers import Transfer, TransferRegistry
from web_dash.backend import ModWebDashboardBackend
from web_dash.download_progress import DownloadStreamingResponse, retry_path
from web_dash.nicegui_protocols import ModWebFastApiApp, ModWebRouteUi
from web_dash.service import ModWebService
from web_dash.types import ModWebNodeLink


@pytest.fixture
def backend() -> ModWebDashboardBackend:
    return ModWebDashboardBackend()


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
    node_name="review", label="Review", url="/mod-web/nodes/review", api_base_url="https://node.example/api/node",
    api_url="/api/node-proxy/review/apps", is_current=False,
)


@pytest.fixture
def service(backend: ModWebDashboardBackend) -> ModWebService:
    return ModWebService(backend=backend)


def _request() -> Request:
    return Request({
        "type": "http", "headers": [], "method": "GET",
        "path": "/api/node-proxy/review/apps/game/mods/download", "query_string": b"access_token=private",
    })


def test_retry_retains_validated_selections_only() -> None:
    request = _request()
    path = retry_path(request, {"mod_name": ["a b", "c"]})
    assert path == "/api/node-proxy/review/apps/game/mods/download?mod_name=a+b&mod_name=c"
    request.scope["method"] = "POST"
    assert retry_path(request, None) is None


def test_unknown_length_never_invalidates_transfer_snapshots() -> None:
    async def exercise() -> None:
        registry = TransferRegistry()
        transfer = _start_download(registry)
        with pytest.raises(ValueError):
            transfer.begin(None, offset=MAX_SAFE_INTEGER + 1)
        transfer.begin(None, offset=MAX_SAFE_INTEGER)
        with pytest.raises(ValueError):
            transfer.advance(1)
        transfer.finish("failed", "Transfer too large.")
        item, = registry.snapshot(42).items
        assert item.progress.transferred == MAX_SAFE_INTEGER

    asyncio.run(exercise())


@pytest.mark.parametrize(("path", "parameters"), [
    ("mods/download", {}),
    ("names/download", {}),
    ("configs/roots/{root_id}/download", {"root_id": "config"}),
    ("saves/{save_id:path}/download", {"save_id": "world"}),
    ("mods/{mod_name}/download", {"mod_name": "mod"}),
    ("factorio/mod-settings/download", {}),
])
def test_download_routes_use_the_long_preparation_timeout(
    service: ModWebService, path: str, parameters: dict[str, str],
) -> None:
    routes: dict[str, Callable[..., Awaitable[object]]] = {}

    def register_get(path: str) -> Callable[[Callable[..., Awaitable[object]]], Callable[..., Awaitable[object]]]:
        def register(handler: Callable[..., Awaitable[object]]) -> Callable[..., Awaitable[object]]:
            routes[path] = handler
            return handler

        return register

    app = Mock(spec=ModWebFastApiApp, exception_handlers={})
    app.get.side_effect = register_get
    upstream = Mock(spec=aiohttp.ClientResponse, status=200, headers={}, content_length=0, content_disposition=None)
    upstream.content.iter_chunked = lambda _size: _chunks()
    context = AsyncMock()
    context.__aenter__.return_value = upstream
    session = Mock(spec=aiohttp.ClientSession)
    session.get.return_value = context

    async def exercise() -> None:
        response = cast(Response, await routes[f"/api/node-proxy/{{node_name}}/apps/{{app_name}}/{path}"](
            node_name="review", app_name="game", request=_request(), **parameters,
        ))
        await response(_scope(), _receive, AsyncMock())

    with (
        patch.object(service._backend, "register_node_api_routes"),
        patch.object(service, "_require_http_user", return_value=_USER),
        patch.object(service, "_remote_node_link", return_value=_NODE),
        patch.object(service, "_remote_token", return_value="review") as token,
        patch.object(service, "_remote_http_client", AsyncMock(return_value=session)),
    ):
        service._register_routes(nicegui_app=cast(ModWebFastApiApp, app), ui=cast(ModWebRouteUi, Mock()))
        asyncio.run(exercise())
    timeout = cast(aiohttp.ClientTimeout, session.get.call_args.kwargs["timeout"])
    assert timeout.connect == timeout.sock_connect == 15.0
    assert timeout.sock_read == 600.0
    assert timeout.total is None
    context.__aexit__.assert_awaited_once()
    if path == "names/download":
        assert token.call_args.kwargs["scopes"] == (NodeApiScope.MODS_DOWNLOAD,)


def test_stream_progress_counts_only_sent_bytes_and_finishes_immediately() -> None:
    async def exercise() -> None:
        registry = TransferRegistry()
        transfer = _start_download(registry)
        close = AsyncMock()
        response = DownloadStreamingResponse(
            _chunks(b"aaaa", b"bbbbbb", b"cccccccccc"), headers={}, media_type=None, close_upstream=close,
            transfer=transfer, total_bytes=20,
        )
        before_send: list[int] = []
        notifications: list[bool] = []
        with registry.subscribe(42) as changed:
            changed.clear()
            await asyncio.wait_for(changed.wait(), timeout=1)
            assert transfer.visible
            changed.clear()

            async def send(message: Message) -> None:
                if message["type"] == "http.response.body":
                    before_send.append(transfer.transferred)
                    notifications.append(changed.is_set())
                    changed.clear()

            await response(_scope(), _receive, send)
            assert changed.is_set()
        assert before_send == [0, 4, 10, 20]
        assert notifications == [False] * 4
        close.assert_awaited_once()
        assert registry.snapshot(42).items[0].phase == "succeeded"

    with patch("web_api.transfers.DISPLAY_DELAY", 0):
        asyncio.run(exercise())


def test_concurrent_progress_coalesces_and_delivers_the_last_chunk_before_a_stall() -> None:
    async def exercise() -> None:
        registry = TransferRegistry()
        with registry.subscribe(42) as changed:
            first = _start_download(registry)
            second = _start_download(registry)
            first.begin(None)
            second.begin(20)
            changed.clear()
            await asyncio.wait_for(changed.wait(), timeout=1)
            changed.clear()
            first.advance(1)
            first.advance(2)
            second.advance(4)
            assert not changed.is_set()
            await asyncio.wait_for(changed.wait(), timeout=1)
            assert [item.progress.transferred for item in registry.snapshot(42).items] == [3, 4]
            first.finish("succeeded")
            second.finish("failed")

    with patch("web_api.transfers.DISPLAY_DELAY", 0), patch("web_api.transfers.UPDATE_INTERVAL", 0):
        asyncio.run(exercise())


@pytest.mark.parametrize("total_bytes", [None, 0])
def test_unknown_length_and_empty_downloads_finish_normally(total_bytes: int | None) -> None:
    async def exercise() -> None:
        transfer = _start_download(TransferRegistry())
        close = AsyncMock()
        response = DownloadStreamingResponse(
            _chunks(*(b"data",) if total_bytes is None else ()), headers={}, media_type=None, close_upstream=close,
            transfer=transfer, total_bytes=total_bytes,
        )
        await response(_scope(), _receive, AsyncMock())
        assert transfer.phase == "succeeded"
        assert transfer.transferred == (4 if total_bytes is None else 0)
        close.assert_awaited_once()

    asyncio.run(exercise())


@pytest.mark.parametrize("content_range", ["bytes 3-5/10", "bytes 3-5/*", None])
def test_bounded_and_multipart_ranges_count_the_requested_response(content_range: str | None) -> None:
    async def exercise() -> None:
        transfer = _start_download(TransferRegistry())
        response = DownloadStreamingResponse(
            _chunks(b"abc"), status_code=206, headers={"Content-Range": content_range} if content_range else {},
            media_type="application/zip" if content_range else "multipart/byteranges; boundary=parts",
            close_upstream=AsyncMock(), transfer=transfer, total_bytes=3,
        )
        assert (transfer.transferred, transfer.total) == (0, 3)
        await response(_scope(), _receive, AsyncMock())
        assert transfer.phase == "succeeded" and transfer.transferred == 3

    asyncio.run(exercise())


@pytest.mark.parametrize("body", [b"ab", b"abcd"])
def test_incorrect_range_body_never_sends_a_successful_final_frame(body: bytes) -> None:
    async def exercise() -> None:
        transfer = _start_download(TransferRegistry())
        send = AsyncMock()
        close = AsyncMock()
        response = DownloadStreamingResponse(
            _chunks(body), status_code=206, headers={"Content-Range": "bytes 7-9/10"},
            media_type=None, close_upstream=close, transfer=transfer, total_bytes=None,
        )
        with pytest.raises(RuntimeError, match="declared length"):
            await response(_scope(), _receive, send)
        assert transfer.phase == "failed"
        close.assert_awaited_once()
        for call in send.await_args_list:
            message = call.args[0]
            assert message["type"] != "http.response.body" or message["more_body"]

    asyncio.run(exercise())


@pytest.mark.parametrize("failure", ["upstream", "send", "cancel", "headers", "final_send", "disconnect"])
def test_interrupted_download_closes_and_releases_slot(failure: str) -> None:
    async def exercise() -> None:
        registry = TransferRegistry()
        transfer = _start_download(registry)
        close = AsyncMock()

        async def content() -> AsyncIterator[bytes]:
            yield b"data"
            if failure == "upstream":
                raise RuntimeError("Upstream connection lost")
            if failure == "disconnect":
                await asyncio.Event().wait()

        async def send(message: Message) -> None:
            if failure == "headers" and message["type"] == "http.response.start":
                raise OSError("Browser connection lost")
            if message["type"] != "http.response.body":
                return
            if failure == "cancel":
                raise asyncio.CancelledError
            if failure == "send" or (failure == "final_send" and not message.get("more_body")):
                raise OSError("Browser connection lost")

        response = DownloadStreamingResponse(
            content(), headers={}, media_type=None, close_upstream=close, transfer=transfer, total_bytes=4,
        )
        if failure == "disconnect":
            await response(_scope("2.0"), AsyncMock(return_value={"type": "http.disconnect"}), send)
        else:
            expected = asyncio.CancelledError if failure == "cancel" else RuntimeError if failure == "upstream" else ClientDisconnect
            with pytest.raises(expected):
                await response(_scope(), _receive, send)
        close.assert_awaited_once()
        assert registry.snapshot(42).items[0].phase == "failed"
        transfer.finish("succeeded")
        assert transfer.phase == "failed"

    asyncio.run(exercise())


@pytest.mark.parametrize("failure", ["connection", "http", "token", "cancel"])
def test_preparation_failures_release_the_transfer_and_close_received_responses(
    backend: ModWebDashboardBackend, service: ModWebService, failure: Literal["connection", "http", "token", "cancel"],
) -> None:
    upstream = Mock(spec=aiohttp.ClientResponse, status=503)
    upstream.text = AsyncMock(return_value='{"detail": "node unavailable"}')
    context = AsyncMock()
    context.__aenter__.return_value = upstream
    if failure == "connection":
        context.__aenter__.side_effect = aiohttp.ClientConnectionError("connection failed")
    elif failure == "cancel":
        context.__aenter__.side_effect = asyncio.CancelledError
    session = Mock(spec=aiohttp.ClientSession)
    session.get.return_value = context
    with (
        patch.object(service, "_remote_http_client", AsyncMock(return_value=session)),
        patch.object(service, "_remote_token", side_effect=RuntimeError("no signing secret") if failure == "token" else None,
                     return_value="review"),
        pytest.raises(asyncio.CancelledError if failure == "cancel" else RuntimeError),
    ):
        asyncio.run(service._remote_stream_response_async(
            node=_NODE, app_name="game", path="/apps/game/mods/mod/download", user=_USER,
            scopes=(NodeApiScope.MODS_DOWNLOAD,), request=_request(),
        ))
    assert backend.transfers.snapshot(42).items[0].phase == "failed"
    if failure == "http":
        context.__aexit__.assert_awaited_once()
    else:
        context.__aexit__.assert_not_awaited()


@pytest.mark.parametrize("close_fails", [False, True])
def test_cached_download_releases_slot_and_closes_upstream_once(
    backend: ModWebDashboardBackend, service: ModWebService, close_fails: bool,
) -> None:
    upstream = Mock(spec=aiohttp.ClientResponse, status=304, headers={"ETag": '"cached"'}, content_length=None)
    context = AsyncMock()
    context.__aenter__.return_value = upstream
    if close_fails:
        context.__aexit__.side_effect = RuntimeError("close failed")
    session = Mock(spec=aiohttp.ClientSession)
    session.get.return_value = context
    with (
        patch.object(service, "_remote_http_client", AsyncMock(return_value=session)),
        patch.object(service, "_remote_token", return_value="review"),
    ):
        async def prepare() -> Response:
            return await service._remote_stream_response_async(
                node=_NODE, app_name="game", path="/apps/game/mods/mod/download", user=_USER,
                scopes=(NodeApiScope.MODS_DOWNLOAD,), request=_request(),
            )

        if close_fails:
            with pytest.raises(RuntimeError, match="close failed"):
                asyncio.run(prepare())
        else:
            response = asyncio.run(prepare())
            assert response.status_code == 304
            assert response.headers["ETag"] == '"cached"'
    context.__aexit__.assert_awaited_once()
    items = backend.transfers.snapshot(42).items
    if close_fails:
        assert items[0].phase == "failed"
    else:
        assert not items


@pytest.mark.parametrize("spec", ["2.0", "2.4"])
def test_cancel_after_first_chunk_aborts_body_and_closes_node_once(spec: str) -> None:
    async def exercise() -> None:
        registry = TransferRegistry()
        transfer = _start_download(registry)
        delivered = asyncio.Event()
        close = AsyncMock()

        async def parts() -> AsyncIterator[bytes]:
            yield b"first"
            delivered.set()
            await asyncio.Event().wait()

        response = DownloadStreamingResponse(
            parts(), headers={}, media_type=None, close_upstream=close,
            transfer=transfer, filename="💾 world.zip", total_bytes=10,
        )
        task = asyncio.create_task(response(_scope(spec), _receive, AsyncMock()))
        await asyncio.wait_for(delivered.wait(), timeout=1)
        registry.cancel(42, transfer.id)
        with pytest.raises(HTTPException) as cancelling:
            _start_download(registry, resume=transfer.id)
        assert cancelling.value.status_code == 409
        with pytest.raises(ClientDisconnect):
            await asyncio.wait_for(task, timeout=1)
        with pytest.raises(HTTPException) as cancelled:
            _start_download(registry, resume=transfer.id)
        assert cancelled.value.status_code == 409
        assert transfer.phase == "cancelled" and transfer.transferred == 5
        assert transfer.label == "💾 world.zip"
        close.assert_awaited_once()

    asyncio.run(exercise())
