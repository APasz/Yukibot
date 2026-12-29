from __future__ import annotations

import asyncio
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
import pytest
import requests
from aiohttp import web

import config
from _authority import AuthorityClient
from checks.transfer_helpers import _serve
from http_sessions import ThreadLocalHttpSessions
from mod_web_auth import ModWebUser
from node_api.route_contracts import (
    NODE_DISCORD_HEARTBEAT_LATENCY_HEADER,
    NODE_DISCORD_SERVICE_STATE_HEADER,
    NODE_LATENCY_WARNING_MS,
    PORTAL_NODE_LATENCY_REFRESH_INTERVAL_SECONDS,
    DiscordServiceState,
)
from node_api.service import NodeApiService, PortalNodeLatencyProbe
from node_auth import NodeApiScope
from web_api.network_models import NETWORK_LIMITS
from web_dash.service import ModWebService
from web_dash.types import ModWebNodeLink


def test_http_requests_keep_capacity_when_websocket_pool_is_full() -> None:
    async def websocket_handler(request: web.Request) -> web.WebSocketResponse:
        websocket = web.WebSocketResponse()
        await websocket.prepare(request)
        async for _message in websocket:
            pass
        return websocket

    async def ping(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    async def exercise() -> None:
        application = web.Application()
        application.router.add_get("/ws", websocket_handler)
        application.router.add_get("/ping", ping)
        service = ModWebService()
        sockets: list[aiohttp.ClientWebSocketResponse] = []
        async with _serve(application) as base_url:
            try:
                streams = await service._remote_websocket_client()
                http = await service._remote_http_client()
                assert streams is await service._remote_websocket_client()
                assert http is await service._remote_http_client()
                assert streams.connector is not http.connector
                assert streams.connector is not None
                for _ in range(streams.connector.limit_per_host):
                    sockets.append(await streams.ws_connect(f"{base_url}/ws"))
                async with http.get(f"{base_url}/ping", timeout=aiohttp.ClientTimeout(total=1.0)) as response:
                    assert await response.json() == {"ok": True}
            finally:
                await asyncio.gather(*(socket.close() for socket in sockets))
                await service._close_remote_http_client()
            assert http.closed and streams.closed

    asyncio.run(exercise())


def test_async_clients_are_replaced_together_after_an_event_loop_change() -> None:
    service = ModWebService()

    async def open_clients() -> tuple[aiohttp.ClientSession, aiohttp.ClientSession]:
        return await service._remote_http_client(), await service._remote_websocket_client()

    old_http, old_streams = asyncio.run(open_clients())

    async def replace_clients() -> None:
        try:
            http, streams = await open_clients()
            assert old_http.closed and old_streams.closed
            assert http is not old_http and streams is not old_streams
            assert not http.closed and not streams.closed
        finally:
            await service._close_remote_http_client()

    asyncio.run(replace_clients())


def test_foreign_running_loop_cannot_close_the_active_http_clients() -> None:
    async def exercise() -> None:
        service = ModWebService()
        http = await service._remote_http_client()

        async def foreign_loop() -> None:
            client = await service._remote_websocket_client()
            await client.close()

        try:
            with pytest.raises(RuntimeError, match="another running event loop"):
                await asyncio.to_thread(asyncio.run, foreign_loop())
            assert not http.closed
            assert await service._remote_http_client() is http
        finally:
            await service._close_remote_http_client()

    asyncio.run(exercise())


@pytest.mark.parametrize("timeout", [0.0, -1.0, float("inf"), float("nan"), (1.0, 0.0), (0.0, 1.0)])
@pytest.mark.parametrize("streaming", [False, True])
def test_invalid_timeouts_cannot_disable_request_limits(
    timeout: float | tuple[float, float], streaming: bool,
) -> None:
    with pytest.raises(ValueError, match="positive finite"):
        ModWebService._aiohttp_client_timeout(timeout, streaming=streaming)


def test_json_deadline_expires_while_response_keeps_sending_data() -> None:
    async def trickle(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"Content-Type": "application/json"})
        await response.prepare(request)
        try:
            await response.write(b'{"value":"')
            for _ in range(20):
                await asyncio.sleep(0.02)
                await response.write(b"x")
            await response.write(b'"}')
            await response.write_eof()
        except ConnectionResetError:
            pass
        return response

    async def exercise() -> None:
        application = web.Application()
        application.router.add_post("/trickle", trickle)
        service = ModWebService()
        async with _serve(application) as base_url:
            node = ModWebNodeLink(
                node_name="test", label="Test", url="/test", api_base_url=base_url,
                api_url="/test", is_current=False,
            )
            user = ModWebUser(discord_id=42, username="test", global_name=None, avatar_hash=None)
            try:
                with patch.object(service, "_remote_token", return_value="test"):
                    with pytest.raises(RuntimeError, match="Remote node request failed"):
                        await service._remote_json_async(
                            node=node, app_name=None, path="/trickle", scopes=(NodeApiScope.APPS_READ,),
                            user=user, method="POST", timeout=0.15,
                        )
                session = await service._remote_http_client()
                async with session.post(
                    f"{base_url}/trickle", timeout=service._aiohttp_client_timeout(0.15, streaming=True),
                ) as response:
                    assert await response.json() == {"value": "x" * 20}
            finally:
                await service._close_remote_http_client()

    asyncio.run(exercise())


def test_sync_sessions_are_thread_local_and_invalidated_on_close() -> None:
    sessions = ThreadLocalHttpSessions()
    barrier = Barrier(2)

    def session_in_worker() -> requests.Session:
        session = sessions.session()
        barrier.wait(timeout=2.0)
        assert sessions.session() is session
        return session

    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(session_in_worker)
            second = workers.submit(session_in_worker)
            assert first.result(timeout=3.0) is not second.result(timeout=3.0)
        with ThreadPoolExecutor(max_workers=1) as worker:
            original = worker.submit(sessions.session).result(timeout=2.0)
            with patch.object(original, "close", wraps=original.close) as close:
                sessions.close()
                sessions.close()
                close.assert_called_once_with()
                assert worker.submit(sessions.session).result(timeout=2.0) is not original
    finally:
        sessions.close()


def test_authority_calls_reuse_connections_and_preserve_request_data() -> None:
    peers: set[tuple[str, int]] = set()

    async def handler(request: web.Request) -> web.Response:
        assert request.transport is not None
        peer = cast(tuple[str, int], request.transport.get_extra_info("peername"))
        peers.add(peer)
        assert request.headers["Authorization"] == "Bearer test-token"
        payload = await request.json() if request.method == "POST" else {"ok": True}
        return web.json_response({"data": payload})

    async def exercise() -> None:
        application = web.Application()
        application.router.add_route("*", "/{path:.*}", handler)
        sessions = ThreadLocalHttpSessions()
        async with _serve(application) as base_url:
            def requests_in_worker() -> None:
                for _ in range(5):
                    client = AuthorityClient(base_url=base_url, token="test-token", timeout=1.0)
                    assert client.get_json("/get") == {"data": {"ok": True}}
                    assert client.post_json("/post", {"value": 42}) == {"data": {"value": 42}}

            try:
                with patch("_authority._http_sessions", sessions):
                    await asyncio.to_thread(requests_in_worker)
            finally:
                sessions.close()
        assert len(peers) == 1

    asyncio.run(exercise())


@pytest.mark.parametrize(("status", "body", "error"), [
    (500, b'{"detail":"unavailable"}', requests.HTTPError),
    (200, b"invalid JSON", requests.exceptions.JSONDecodeError),
    (200, b"[]", TypeError),
])
def test_authority_closes_responses_when_http_or_json_validation_fails(
    status: int, body: bytes, error: type[Exception],
) -> None:
    response = requests.Response()
    response.status_code = status
    response._content = body
    response._content_consumed = True
    session = Mock(spec=requests.Session)
    session.get.return_value = response
    client = AuthorityClient(base_url="https://authority.example", token="test-token", timeout=1.0)
    with (
        patch("_authority._http_sessions.session", return_value=session),
        patch.object(response, "close", wraps=response.close) as close,
    ):
        with pytest.raises(error):
            client.get_json("/test")
        close.assert_called_once_with()


@pytest.fixture
def portal_service(monkeypatch: pytest.MonkeyPatch) -> NodeApiService:
    monkeypatch.setattr(config, "ACTIVE_BOT_PROFILE", config.BOT_PROFILES[config.BotProfileName.PORTAL])
    service = NodeApiService()
    monkeypatch.setattr(service, "_portal_node_latency_targets", lambda: (("yuki", "https://node.example/ping"),))
    return service


def test_probe_callers_share_inflight_work_despite_one_cancellation(portal_service: NodeApiService) -> None:
    async def exercise() -> None:
        entered = asyncio.Event()
        release = asyncio.Event()
        expected = {"yuki": PortalNodeLatencyProbe(12, 34, None)}

        async def measure(
            _targets: tuple[tuple[str, str], ...], *, previous: Mapping[str, PortalNodeLatencyProbe] | None,
        ) -> dict[str, PortalNodeLatencyProbe]:
            assert previous is None
            entered.set()
            await release.wait()
            return expected

        with patch.object(portal_service, "_measure_portal_node_latencies", side_effect=measure) as probe:
            first = asyncio.create_task(portal_service.portal_node_latency_probes_async())
            await asyncio.wait_for(entered.wait(), timeout=1.0)
            others = [asyncio.create_task(portal_service.portal_node_latency_probes_async()) for _ in range(8)]
            await asyncio.sleep(0)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            release.set()
            assert await asyncio.gather(*others) == [expected] * len(others)
            probe.assert_awaited_once()
            result = await portal_service.portal_node_latency_probes_async()
            result.clear()
            assert await portal_service.portal_node_latency_probes_async() == expected

    asyncio.run(exercise())


def test_simultaneous_dashboard_refreshes_share_one_registry_read(portal_service: NodeApiService) -> None:
    async def exercise() -> None:
        with (
            patch.object(portal_service, "_portal_node_latency_targets", return_value=()) as lookup,
            patch.object(portal_service, "_measure_portal_node_latencies", return_value={}) as measure,
        ):
            await asyncio.gather(*(portal_service.portal_node_latency_probes_async() for _ in range(20)))
            lookup.assert_called_once()
            measure.assert_awaited_once()
            lookup.return_value = (("erin", "https://replacement.example/ping"),)
            await portal_service.portal_node_latency_probes_async()
            assert measure.await_count == 2

    asyncio.run(exercise())


def test_shutdown_stops_pending_registry_lookups(portal_service: NodeApiService) -> None:
    async def exercise() -> None:
        entered = asyncio.Event()

        async def lookup(_loader: object) -> None:
            entered.set()
            await asyncio.Event().wait()

        with (
            patch("node_api.service.run_blocking", side_effect=lookup) as load,
            patch.object(portal_service, "_measure_portal_node_latencies") as measure,
        ):
            caller = asyncio.create_task(portal_service.portal_node_latency_probes_async())
            await entered.wait()
            portal_service.begin_shutdown()
            with pytest.raises(asyncio.CancelledError):
                await caller
            assert await portal_service.portal_node_latency_probes_async() == {}
            load.assert_awaited_once()
            measure.assert_not_awaited()

    asyncio.run(asyncio.wait_for(exercise(), timeout=2))


def test_probe_cache_expires_and_invalidates_changed_targets(portal_service: NodeApiService) -> None:
    now = 100.0
    first = {"yuki": PortalNodeLatencyProbe(12, 34, None)}
    second = {"yuki": PortalNodeLatencyProbe(None, None, None)}
    changed = (("yuki", "https://replacement.example/ping"),)
    with (
        patch("node_api.service.time", SimpleNamespace(monotonic=lambda: now)),
        patch.object(portal_service, "_measure_portal_node_latencies", new=AsyncMock(side_effect=[first, second, first])) as probe,
    ):
        assert asyncio.run(portal_service.portal_node_latency_probes_async()) == first
        interval = PORTAL_NODE_LATENCY_REFRESH_INTERVAL_SECONDS
        assert portal_service.portal_latency_refresh_delay() == interval
        now += interval / 2
        assert asyncio.run(portal_service.portal_node_latency_probes_async()) == first
        assert portal_service.portal_latency_refresh_delay() == interval / 2
        now += interval / 2
        assert portal_service.portal_latency_refresh_delay() == 0
        assert asyncio.run(portal_service.portal_node_latency_probes_async()) == second
        assert portal_service.portal_latency_refresh_delay() == interval
        assert asyncio.run(portal_service.portal_node_latency_probes_async()) == second
        with patch.object(portal_service, "_portal_node_latency_targets", return_value=changed):
            assert asyncio.run(portal_service.portal_node_latency_probes_async()) == first
        assert probe.await_count == 3
        assert probe.await_args is not None and probe.await_args.args == (changed,)


def test_recorders_share_fast_probes_without_speeding_up_the_dashboard(portal_service: NodeApiService) -> None:
    interval = NETWORK_LIMITS.interval_ms / 1000
    now = 100.0

    async def exercise() -> None:
        nonlocal now
        with (
            patch("node_api.service.time", SimpleNamespace(monotonic=lambda: now)),
            patch.object(portal_service, "_measure_portal_node_latencies", return_value={}) as measure,
        ):
            await portal_service.portal_node_latency_probes_async()
            now += interval
            await portal_service.portal_node_latency_probes_async()
            measure.assert_awaited_once()
            await asyncio.gather(*(
                portal_service.portal_node_latency_probes_async(interval_seconds=interval)
                for _ in range(8)
            ))
            assert measure.await_count == 2
            assert portal_service.portal_latency_refresh_delay() == PORTAL_NODE_LATENCY_REFRESH_INTERVAL_SECONDS
            now += interval
            await portal_service.portal_node_latency_probes_async()
            assert measure.await_count == 2

    asyncio.run(exercise())


def test_early_recording_poll_waits_before_reading_the_registry(portal_service: NodeApiService) -> None:
    interval = NETWORK_LIMITS.interval_ms / 1000
    now = 100.0
    cached = {"yuki": PortalNodeLatencyProbe(3, None, None, captured_at_epoch_ms=1000)}
    fresh = {"yuki": PortalNodeLatencyProbe(7, None, None, captured_at_epoch_ms=3000)}

    async def advance(seconds: float) -> None:
        nonlocal now
        now += seconds

    async def exercise() -> None:
        nonlocal now
        with (
            patch("node_api.service.time", SimpleNamespace(monotonic=lambda: now)),
            patch.object(portal_service, "_portal_node_latency_targets", wraps=portal_service._portal_node_latency_targets) as lookup,
            patch.object(portal_service, "_measure_portal_node_latencies", side_effect=[cached, fresh]) as probe,
        ):
            poll = portal_service.portal_node_latency_probes_async
            assert await poll(interval_seconds=interval) == cached
            now += interval / 2
            assert await poll(interval_seconds=interval, after_ms=999) == cached
            lookup.assert_called_once()
            with patch("node_api.service.asyncio.sleep", side_effect=advance) as sleep:
                assert await poll(interval_seconds=interval, after_ms=1000) == fresh
                sleep.assert_awaited_once_with(interval / 2)
            assert lookup.call_count == probe.await_count == 2

    asyncio.run(exercise())


def test_degraded_since_tracks_consecutive_slow_probes(portal_service: NodeApiService) -> None:
    now = 0.0
    interval = PORTAL_NODE_LATENCY_REFRESH_INTERVAL_SECONDS

    async def observe(latency: int | None, *, periods: int = 1) -> int | None:
        nonlocal now
        now += interval * periods
        probe = PortalNodeLatencyProbe(latency, None, None, captured_at_epoch_ms=int(now * 1000))
        with patch.object(portal_service, "_measure_node_latency_probe", return_value=probe):
            readings = await portal_service.portal_node_latency_probes_async()
            assert await portal_service.portal_node_latency_probes_async() == readings
            return readings["yuki"].high_latency_since_epoch_ms

    async def exercise() -> None:
        slow = NODE_LATENCY_WARNING_MS
        started = await observe(slow)
        assert started == int(now * 1000)
        assert await observe(slow + 10) == started
        targets = portal_service._portal_node_latency_targets()
        expanded = (*targets, ("erin", "https://erin.example/ping"))
        with patch.object(portal_service, "_portal_node_latency_targets", return_value=expanded):
            assert await observe(slow) == started
        assert await observe(slow) == started
        changed = (("yuki", "https://replacement.example/ping"),)
        with patch.object(portal_service, "_portal_node_latency_targets", return_value=changed):
            assert await observe(slow) == int(now * 1000)
        assert await observe(slow - 1) is None
        assert await observe(slow) == int(now * 1000)
        assert await observe(None) is None
        assert await observe(slow) == int(now * 1000)
        assert await observe(slow, periods=5) == int(now * 1000)

    with patch("node_api.service.time", SimpleNamespace(monotonic=lambda: now)):
        asyncio.run(exercise())


def test_failed_probe_batches_can_be_retried(portal_service: NodeApiService) -> None:
    expected = {"yuki": PortalNodeLatencyProbe(12, 34, None)}
    with patch.object(
        portal_service, "_measure_portal_node_latencies", new=AsyncMock(side_effect=[RuntimeError("failed"), expected]),
    ) as probe:
        with pytest.raises(RuntimeError, match="failed"):
            asyncio.run(portal_service.portal_node_latency_probes_async())
        assert asyncio.run(portal_service.portal_node_latency_probes_async()) == expected
        assert probe.await_count == 2


def test_shutdown_cancels_shared_probes_and_clears_map_stores(portal_service: NodeApiService) -> None:
    async def exercise() -> None:
        entered = asyncio.Event()

        async def measure(
            _targets: tuple[tuple[str, str], ...], *, previous: Mapping[str, PortalNodeLatencyProbe] | None,
        ) -> dict[str, PortalNodeLatencyProbe]:
            assert previous is None
            entered.set()
            await asyncio.Event().wait()
            return {}

        with (
            patch.object(portal_service, "_measure_portal_node_latencies", side_effect=measure),
            patch.object(portal_service.maps, "close") as close_maps,
        ):
            caller = asyncio.create_task(portal_service.portal_node_latency_probes_async())
            await asyncio.wait_for(entered.wait(), timeout=1.0)
            portal_service.begin_shutdown()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(caller, timeout=1.0)
            assert await portal_service.portal_node_latency_probes_async() == {}
            close_maps.assert_called_once_with()

    asyncio.run(exercise())


def test_shutdown_cancels_probe_batches_superseded_by_changed_targets(portal_service: NodeApiService) -> None:
    async def exercise() -> None:
        entered: asyncio.Queue[None] = asyncio.Queue()
        release = asyncio.Event()

        async def measure(
            _targets: tuple[tuple[str, str], ...], *, previous: Mapping[str, PortalNodeLatencyProbe] | None,
        ) -> dict[str, PortalNodeLatencyProbe]:
            assert previous is None
            entered.put_nowait(None)
            await release.wait()
            return {}

        callers: list[asyncio.Task[dict[str, PortalNodeLatencyProbe]]] = []
        with patch.object(portal_service, "_measure_portal_node_latencies", side_effect=measure):
            try:
                callers.append(asyncio.create_task(portal_service.portal_node_latency_probes_async()))
                await asyncio.wait_for(entered.get(), timeout=1.0)
                with patch.object(
                    portal_service, "_portal_node_latency_targets",
                    return_value=(("yuki", "https://replacement.example/ping"),),
                ):
                    callers.append(asyncio.create_task(portal_service.portal_node_latency_probes_async()))
                    await asyncio.wait_for(entered.get(), timeout=1.0)
                portal_service.begin_shutdown()
                done, pending = await asyncio.wait(callers, timeout=0.2)
                assert not pending
                assert all(task.cancelled() for task in done)
            finally:
                release.set()
                await asyncio.gather(*callers, return_exceptions=True)

    asyncio.run(exercise())


def test_dashboard_server_shutdown_closes_its_backend_resources() -> None:
    async def exercise() -> None:
        service = ModWebService()
        with patch.object(service._node_api.maps, "close") as close_maps:
            await service._on_shutdown()
        assert service._shutting_down
        close_maps.assert_called_once_with()

    asyncio.run(exercise())


@pytest.mark.parametrize("warmup", [True, False])
def test_portal_measures_only_the_latest_request(portal_service: NodeApiService, warmup: bool) -> None:
    peers: list[asyncio.Transport | None] = []
    now = 0.0

    async def ping(request: web.Request) -> web.Response:
        nonlocal now
        assert request.headers["Cache-Control"] == "no-cache"
        peers.append(request.transport)
        warming = warmup and len(peers) == 1
        now += 0.8 if warming else 0.015
        return web.Response(status=204, headers={
            NODE_DISCORD_HEARTBEAT_LATENCY_HEADER: "80" if warming else "259",
            NODE_DISCORD_SERVICE_STATE_HEADER: "starting" if warming else "ready",
        })

    async def exercise() -> None:
        application = web.Application()
        application.router.add_get("/ping", ping)
        async with _serve(application) as base_url:
            targets = (("erin", f"{base_url}/ping"),)
            clock = SimpleNamespace(perf_counter=lambda: now, time=lambda: now)
            with patch("node_api.service.time", clock), patch("node_api.service.NODE_LATENCY_WARMUP", warmup):
                readings = await portal_service._measure_portal_node_latencies(targets, previous=None)
        assert len(peers) == (2 if warmup else 1)
        assert peers[0] is not None and peers[0] is peers[-1]
        assert readings["erin"] == PortalNodeLatencyProbe(
            15, 259, DiscordServiceState.READY, captured_at_epoch_ms=round(now * 1000),
        )

    asyncio.run(exercise())


@pytest.mark.parametrize("statuses", [(503,), (302,), (200,), (204, 503), (204, 200)])
def test_portal_rejects_unexpected_ping_responses(
    portal_service: NodeApiService, statuses: tuple[int, ...],
) -> None:
    requests_seen = 0

    async def ping(_request: web.Request) -> web.Response:
        nonlocal requests_seen
        requests_seen += 1
        return web.Response(status=statuses[requests_seen - 1], headers={"Location": "/ping"})

    async def exercise() -> None:
        application = web.Application()
        application.router.add_get("/ping", ping)
        async with _serve(application) as base_url:
            targets = (("erin", f"{base_url}/ping"),)
            readings = await portal_service._measure_portal_node_latencies(targets, previous=None)
        assert requests_seen == len(statuses)
        probe = readings["erin"]
        assert probe.latency_ms is None and probe.discord_latency_ms is None
        assert probe.captured_at_epoch_ms is not None

    asyncio.run(exercise())


def test_timed_out_node_does_not_discard_other_readings(portal_service: NodeApiService) -> None:
    async def exercise() -> None:
        release = asyncio.Event()
        slow_requests = 0

        async def ping(request: web.Request) -> web.Response:
            nonlocal slow_requests
            if request.path == "/slow":
                slow_requests += 1
                if slow_requests == 2:
                    await release.wait()
            return web.Response(status=204)

        application = web.Application()
        application.router.add_get("/{node}", ping)
        async with _serve(application) as base_url:
            targets = tuple((name, f"{base_url}/{name}") for name in ("slow", "fast"))
            try:
                with patch("node_api.service.NODE_LATENCY_TIMEOUT_SECONDS", 0.2):
                    readings = await portal_service._measure_portal_node_latencies(targets, previous=None)
            finally:
                release.set()
        assert slow_requests == 2
        assert readings["slow"].latency_ms is None
        assert readings["fast"].latency_ms is not None

    asyncio.run(asyncio.wait_for(exercise(), timeout=2))
