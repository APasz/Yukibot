"""Portal transfer accounting, streaming upload boundaries and account isolation."""

import asyncio
from contextlib import ExitStack
from unittest.mock import AsyncMock, Mock, patch

import httpx2
import pytest
from fastapi import FastAPI, HTTPException, Request
from starlette.requests import ClientDisconnect
from starlette.types import Message

from checks.download_progress_check import _NODE, _USER, _start_download
from web_api.transfer_routes import create_transfer_router
from web_api.transfers import TRANSFER_LIMIT, TransferRegistry, TransferSnapshot
from web_dash.service import ModWebService
from node_auth import NodeApiScope
from pydantic import BaseModel


def _upload(*, length: int | None = 6) -> Request:
    headers = [(b"content-type", b"multipart/form-data; boundary=sample"), (b"x-upload-label", b"4%20files")]
    if length is not None:
        headers.append((b"content-length", str(length).encode()))
    return Request({"type": "http", "headers": headers}, AsyncMock(side_effect=[
        {"type": "http.request", "body": b"abc", "more_body": True},
        {"type": "http.request", "body": b"def", "more_body": False},
    ]))


def test_multi_file_request_uses_one_slot_and_review_releases_it() -> None:
    async def exercise() -> None:
        registry = TransferRegistry()
        with ExitStack() as stack:
            for _ in range(TRANSFER_LIMIT - 1):
                _, stream = stack.enter_context(registry.upload(_upload(), 42))
                assert [part async for part in stream] == [b"abc", b"def"]
            with registry.upload(_upload(), 42, review=True) as (_, body):
                assert await anext(body) == b"abc"
                with pytest.raises(HTTPException) as full:
                    _start_download(registry)
                assert full.value.status_code == 429
                _start_download(registry, owner=99).finish("succeeded")
                assert [part async for part in body] == [b"def"]
                await asyncio.sleep(0.001)
            ready = next(item for item in registry.snapshot(42).items if item.phase == "ready")
            assert ready.progress.transferred == ready.progress.total == 6
            assert ready.label == "4 files"
            _start_download(registry).finish("succeeded")
            assert not registry.snapshot(99).items

    with patch("web_api.transfers.DISPLAY_DELAY", 0):
        asyncio.run(exercise())


@pytest.mark.parametrize("length", [None, 6])
def test_streaming_upload_cannot_be_cancelled_during_processing(length: int | None) -> None:
    async def exercise() -> None:
        registry = TransferRegistry()
        with registry.subscribe(42) as updates, registry.subscribe(99) as unrelated:
            updates.clear()
            unrelated.clear()
            with registry.upload(_upload(length=length), 42) as (_, body):
                await asyncio.wait_for(updates.wait(), timeout=1)
                assert await anext(body) == b"abc"
                item, = registry.snapshot(42).items
                assert item.progress.total == length and item.progress.transferred == 3
                assert item.phase == "transferring"
                assert [part async for part in body] == [b"def"]
                assert registry.snapshot(42).items[0].phase == "processing"
                with pytest.raises(HTTPException) as stopped:
                    registry.cancel(42, item.id)
                assert stopped.value.status_code == 409
            assert not unrelated.is_set()
            assert registry.snapshot(42).items[0].phase == "succeeded"

    with patch("web_api.transfers.DISPLAY_DELAY", 0):
        asyncio.run(exercise())


def test_cancellation_interrupts_a_stalled_receive_and_rechecks_account_and_origin() -> None:
    async def exercise() -> None:
        registry = TransferRegistry()
        app = FastAPI()
        authorize = Mock(return_value=_USER)
        app.include_router(create_transfer_router(registry, authorize))

        async def stalled_upload() -> None:
            request = _upload()
            with registry.upload(request, 42) as (_, body):
                await anext(body)
                await asyncio.Event().wait()

        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
            with registry.subscribe(42) as updates:
                updates.clear()
                task = asyncio.create_task(stalled_upload())
                await asyncio.wait_for(updates.wait(), timeout=1)
                snapshot = await client.get("/api/transfers")
                assert snapshot.headers["cache-control"].startswith("no-store")
                item, = snapshot.json()["items"]
                path = f"/api/transfers/{item['id']}/cancel"
                assert (await client.post(path, headers={"Origin": "https://other.example"})).status_code == 403
                authorize.return_value = Mock(discord_id=99)
                assert (await client.get("/api/transfers")).json()["items"] == []
                assert (await client.post(path)).status_code == 404
                authorize.return_value = _USER
                assert (await client.post(path)).status_code == 204
                with pytest.raises(HTTPException) as cancelled:
                    await asyncio.wait_for(task, timeout=1)
                assert cancelled.value.status_code == 409
                assert registry.snapshot(42).items[0].phase == "cancelled"
                assert (await client.post(path)).status_code == 404

    with patch("web_api.transfers.DISPLAY_DELAY", 0):
        asyncio.run(exercise())


def test_short_success_is_quiet_and_disconnects_release_the_slot() -> None:
    async def exercise() -> None:
        registry = TransferRegistry()
        for _ in range(TRANSFER_LIMIT + 1):
            with registry.upload(_upload(), 42) as (_, body):
                assert [part async for part in body] == [b"abc", b"def"]
        assert not registry.snapshot(42).items
        disconnected = Request({"type": "http", "headers": []}, AsyncMock(return_value={"type": "http.disconnect"}))
        with pytest.raises(ClientDisconnect):
            with registry.upload(disconnected, 42) as (_, body):
                await anext(body)
        item, = registry.snapshot(42).items
        assert item.phase == "failed" and item.retry_path is None

    asyncio.run(exercise())


@pytest.mark.parametrize("revoked", [401, 403])
def test_transfer_events_omit_previous_results_and_recheck_access_before_delivery(revoked: int) -> None:
    async def exercise() -> None:
        registry = TransferRegistry()
        app = FastAPI()
        authorize = Mock(return_value=_USER)
        app.include_router(create_transfer_router(registry, authorize))
        previous = _start_download(registry)
        previous.finish("failed", "Previous download failed.")
        current = _start_download(registry)
        current.begin(100)
        events: list[str] = []

        async def send(message: Message) -> None:
            if message["type"] != "http.response.body" or not message.get("body"):
                return
            event, data = message["body"].decode().strip().splitlines()
            events.append(event)
            if len(events) == 4:
                assert data == "data: {}"
                return
            snapshot = TransferSnapshot.model_validate_json(data.removeprefix("data: "))
            if len(events) == 1:
                assert [item.id for item in snapshot.items] == [previous.id, current.id]
                current.advance(7)
            elif len(events) == 2:
                item, = snapshot.items
                assert item.id == current.id and item.progress.transferred == 7
                current.finish("failed", "Interrupted.")
            else:
                assert [item.phase for item in snapshot.items] == ["failed", "failed"]
                authorize.side_effect = HTTPException(revoked)
                _start_download(registry).finish("failed", "Private result.")

        await asyncio.wait_for(app({
            "type": "http", "asgi": {"spec_version": "2.4"}, "method": "GET",
            "path": "/api/transfers/events", "query_string": b"", "headers": [],
        }, AsyncMock(), send), timeout=2)
        assert events == [
            "event: snapshot", "event: active", "event: snapshot",
            "event: signed-out" if revoked == 401 else "event: forbidden",
        ]

    with patch("web_api.transfers.DISPLAY_DELAY", 0), patch("web_api.transfers.UPDATE_INTERVAL", 0):
        asyncio.run(exercise())


def test_workspace_proxy_streams_original_chunks_and_finishes_at_review() -> None:
    class Preview(BaseModel):
        upload_id: str

    async def exercise() -> None:
        service = ModWebService()
        registry = service._backend.transfers
        session = Mock()
        response = AsyncMock(status=200)

        async def read() -> bytes:
            assert [part async for part in session.post.call_args.kwargs["data"]] == [b"abc", b"def"]
            await asyncio.sleep(0.001)
            assert registry.snapshot(42).items[0].phase == "processing"
            return b'{"upload_id":"sample"}'

        response.read.side_effect = read
        session.post.return_value = AsyncMock()
        session.post.return_value.__aenter__.return_value = response
        with (
            patch.object(service, "_remote_http_client", AsyncMock(return_value=session)),
            patch.object(service, "_remote_token", return_value="node-token"),
        ):
            result = await service.stream_workspace_upload(
                _upload(), _NODE, "example", _USER, path="/upload", scope=NodeApiScope.MODS_WRITE,
                params={}, result=Preview, review=True,
            )
        assert result.upload_id == "sample"
        status, = registry.snapshot(42).items
        assert status.phase == "ready" and status.app == "example" and status.node == _NODE.node_name
        assert "node-token" not in status.model_dump_json()

    with patch("web_api.transfers.DISPLAY_DELAY", 0):
        asyncio.run(exercise())


@pytest.mark.parametrize("length", [0, 3, 5, 7])
def test_upload_body_must_match_its_declared_length(length: int) -> None:
    async def exercise() -> None:
        registry = TransferRegistry()
        with pytest.raises(HTTPException) as error:
            with registry.upload(_upload(length=length), 42) as (_, body):
                async for _ in body:
                    pass
        assert error.value.status_code == 400
        item, = registry.snapshot(42).items
        assert item.phase == "failed" and item.progress.transferred <= length

    asyncio.run(exercise())


@pytest.mark.parametrize("length", [b"-1", b"invalid", b"999999999999999999999999999999"])
def test_invalid_upload_length_rejected_before_receiving_body(length: bytes) -> None:
    receive = AsyncMock()
    request = Request({"type": "http", "headers": [(b"content-length", length)]}, receive)
    with pytest.raises(HTTPException) as error:
        with TransferRegistry().upload(request, 42):
            pytest.fail("Invalid length was accepted.")
    assert error.value.status_code == 400
    receive.assert_not_called()
