"""Home contracts, shared-monitor projection, stream access and persistent recovery."""

from __future__ import annotations

import asyncio
import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import aclosing
from dataclasses import replace
from pathlib import Path
from threading import Event
from typing import Literal
from unittest.mock import Mock, patch

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

import config
from _security import Power_Level
from apps._artwork import IconImage
from apps._update_models import AppUpdateOperationKind, AppUpdateState, AppUpdateStatus, UpdateProgress
from checks.home_helpers import ENTRY, NODE, PORTAL, SNAPSHOT, SUMMARY, UPDATED
from checks.home_helpers import home as home
from mod_web_auth import ModWebUser
from node_api.app_state import (
    NodeAppEntry,
    NodeAppTransitionState,
    NodeStateStreamEvent,
)
from node_api.route_contracts import NODE_LATENCY_WARNING_MS
from node_api.service import PortalNodeLatencyProbe
from web_api.browser import BROWSER_UTILITY_DIALOGS
from web_api.home_models import HomeSnapshot, HomeUsage
from web_api.home_routes import LEGACY_UTILITIES_PATH, TRAINING_ROUTE
from web_api.workspace_shell import WorkspaceSection
from web_dash.home_frontend import _home_event
from web_dash.remote_node_monitor import (
    RemoteNodeAvailability,
    RemoteNodeMonitor,
    RemoteNodeMonitorSnapshot,
    RemoteNodeOfflineListener,
    RemoteNodeOnlineListener,
    RemoteNodeStateListener,
    RemoteNodeStateStore,
)
from web_dash.service import ModWebService


def test_new_home_routes_keep_portal_ownership(
    home: tuple[TestClient, ModWebService],
) -> None:
    _, service = home
    for profile in (config.BotProfileName.YUKI, config.BotProfileName.PORTAL):
        with patch.object(config, "ACTIVE_BOT_PROFILE", config.BOT_PROFILES[profile]):
            for path in (
                LEGACY_UTILITIES_PATH,
                TRAINING_ROUTE,
                "/api/home/config",
                "/api/home/events",
                "/api/monitor/erin/events",
                "/api/workspace/erin/example/config",
                "/api/workspace/erin/example/console/events",
            ):
                expected = None if profile is config.BotProfileName.PORTAL else path
                assert (
                    service._remote_portal_path(path, target_node_name="yuki")
                    == expected
                )


@pytest.mark.parametrize(
    ("count", "capacity", "expected"),
    [(None, 20, None), (0, 20, "0 / 20"), (2, -1, "2 / ∞"), (2, None, "2")],
)
def test_player_labels_share_existing_capacity_formatting(
    home: tuple[TestClient, ModWebService],
    count: int | None,
    capacity: int | None,
    expected: str | None,
) -> None:
    client, service = home
    entry = replace(ENTRY, player_count=count, player_capacity=capacity)
    with patch.object(
        service,
        "_remote_node_monitor_snapshot",
        return_value=replace(SNAPSHOT, app_entries=(entry,)),
    ):
        response = client.get("/api/home/config", headers={"x-test-auth": "yes"})
    assert (
        response.json()["snapshot"]["nodes"][0]["apps"][0]["player_label"] == expected
    )


def test_home_document_and_api_enforce_existing_session(
    home: tuple[TestClient, ModWebService],
) -> None:
    client, _ = home
    response = client.get("/mod-web", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/auth/signin?")
    assert client.get("/api/home/config").status_code == 401
    assert client.get("/api/home/events").status_code == 401
    for path in ("/", "/mod-web", "/mod-web/"):
        response = client.get(path, headers={"x-test-auth": "yes"})
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert "_nicegui" not in response.text and "socket.io" not in response.text


def test_home_training_video_requires_access_and_supports_seeking(
    home: tuple[TestClient, ModWebService], tmp_path: Path
) -> None:
    client, _ = home
    auth = {"x-test-auth": "yes"}
    video = tmp_path / "training.mp4"
    with patch("web_api.home_routes.TRAINING_VIDEO", video):
        assert client.get(TRAINING_ROUTE, headers=auth).status_code == 404
        video.touch()
        assert client.get(TRAINING_ROUTE, headers=auth).status_code == 404
        video.write_bytes(b"0123456789")
        assert client.get(TRAINING_ROUTE).status_code == 401
        assert client.head(TRAINING_ROUTE).status_code == 401
        head = client.head(TRAINING_ROUTE, headers=auth)
        assert head.status_code == 200
        assert head.headers["content-type"] == "video/mp4"
        assert head.headers["content-length"] == "10"
        assert head.headers["accept-ranges"] == "bytes"
        assert head.content == b""
        response = client.get(TRAINING_ROUTE, headers={**auth, "range": "bytes=3-6"})
        assert response.status_code == 206
        assert response.headers["content-range"] == "bytes 3-6/10"
        assert response.headers["cache-control"] == "no-store"
        assert response.content == b"3456"
        original = video.rename(tmp_path / "original.mp4")
        video.symlink_to(original)
        assert client.get(TRAINING_ROUTE, headers=auth).status_code == 404


def test_offline_projection_retains_apps_and_point_budgets_without_probes(
    home: tuple[TestClient, ModWebService],
) -> None:
    client, service = home
    with (
        patch.object(
            service,
            "_remote_apps_async",
            side_effect=AssertionError("Home must use its shared monitor."),
        ),
        patch.object(
            service._node_api,
            "portal_node_latency_probes_async",
            side_effect=AssertionError("No blocking probes."),
        ),
    ):
        response = client.get("/api/home/config", headers={"x-test-auth": "yes"})
    assert response.status_code == 200
    node = response.json()["snapshot"]["nodes"][0]
    assert node["availability"] == "offline"
    assert node["color_hex"] == "#1abc9c"
    assert node["system_uptime"] is None and node["bot_uptime"] is None
    assert node["updated_at"].startswith("2026-12-19")
    assert node["ram_points"] == {"available": -1, "capacity": 24}
    app = node["apps"][0]
    assert "join_address" not in app
    assert app["players"] == ["Finch", "Moss"]
    assert app["scope_label"] == "Minecraft"
    capabilities = {item["id"]: item for item in app["capabilities"]}
    assert [item["id"] for item in app["capabilities"]] == [
        "mods", "map", "settings", "saves", "configs", "console", "chat",
    ]
    assert [item["id"] for item in app["capabilities"] if item["featured"]] == ["mods", "chat"]
    assert capabilities["map"]["href"].endswith("?tab=map")
    assert capabilities["map"]["popout_href"].endswith("?popout=map")
    assert capabilities["configs"]["href"].endswith("?tab=configs")
    assert capabilities["saves"]["href"].endswith("?tab=saves")
    assert capabilities["mods"]["href"].endswith("?tab=mods")
    assert capabilities["settings"]["href"].endswith("?tab=settings")
    assert capabilities["chat"]["popout_href"].endswith("/chat/survival")
    assert capabilities["console"]["href"].endswith("?tab=console")
    assert "api_base_url" not in response.text


@pytest.mark.parametrize(
    ("level", "labels"),
    [
        (Power_Level.admin, ["Mods", "Configs", "Saves", "Settings"]),
        (Power_Level.visitor, ["Mods"]),
    ],
)
def test_developer_links_follow_workspace_access_in_api_order(
    home: tuple[TestClient, ModWebService], level: Power_Level, labels: list[str]
) -> None:
    _, service = home
    app = service._home_app_view(
        replace(ENTRY, name="test app"), level=level, node_name="test node", api=True
    )
    assert [link.label for link in app.api_links] == labels
    assert [link.href for link in app.api_links] == [
        f"/api/node-proxy/test%20node/apps/test%20app/{label.lower()}" for label in labels
    ]


@pytest.mark.parametrize(("scope", "color"), [("minecraft", "#22C55E"), ("gmod", "#1194F0")])
def test_home_app_preserves_scope_color_player_count_and_chat_link(
    home: tuple[TestClient, ModWebService], scope: str, color: str
) -> None:
    _, service = home
    icon = IconImage(revision="a" * 64, digest="b" * 64, opacity=0.7)
    app = service._home_app_view(
        replace(ENTRY, scope=scope, color_hex=None, icon=icon),
        level=Power_Level.user, node_name=NODE.node_name, api=False,
    )
    assert app.color == color
    assert app.icon == icon
    assert (app.player_count, app.player_capacity) == (2, 20)
    assert app.start_stop and app.start_stop.action == "stop"
    chat = next(tab for tab in app.capabilities if tab.id == "chat")
    assert chat.popout_href == "/mod-web/nodes/erin/chat/survival"


def test_latency_and_uptime_are_presented_without_extra_probes(
    home: tuple[TestClient, ModWebService],
) -> None:
    _, service = home
    online = replace(SNAPSHOT, availability=RemoteNodeAvailability.ONLINE)
    (header,), portal = service._home_nodes()
    for latency, high in (
        (NODE_LATENCY_WARNING_MS - 1, False),
        (NODE_LATENCY_WARNING_MS, True),
    ):
        probe = PortalNodeLatencyProbe(
            latency,
            93,
            None,
            high_latency_since_epoch_ms=int(UPDATED.timestamp() * 1000)
            if high
            else None,
        )
        snapshot = service._home_snapshot(
            ModWebUser(42, "Finch", None, None),
            api=False,
            states=((header, online),),
            portal=portal,
            latencies={NODE.node_name: probe},
            cards={},
        )
        (node,) = snapshot.nodes
        assert node.high_latency is high
        assert node.degraded_since == (UPDATED if high else None)
        assert node.latency_ms == latency
        assert node.discord_latency_ms == 93
        assert node.system_uptime == "1h 2m" and node.bot_uptime == "8m"
        updated = node.model_copy(update={"updated_at": UPDATED.replace(minute=1)})
        assert _home_event(snapshot, snapshot.model_copy(update={"nodes": (updated,)}), None) is None
        if high:
            restarted = node.model_copy(
                update={"degraded_since": UPDATED.replace(minute=1)}
            )
            assert _home_event(snapshot, snapshot.model_copy(update={"nodes": (restarted,)}), None)


@pytest.mark.parametrize("local", [True, False])
def test_portal_uses_its_own_probe_without_a_self_subscription(
    home: tuple[TestClient, ModWebService], local: bool,
) -> None:
    client, service = home
    portal = replace(PORTAL, is_current=local)
    monitoring = service._node_api.system_monitoring
    with (
        patch.object(service, "_node_links", return_value=(portal,)),
        patch.object(service, "_node_is_portal", return_value=True),
        patch.object(monitoring, "system_uptime_seconds", return_value=3720),
        patch.object(monitoring, "process_uptime_seconds", return_value=480),
        patch.object(monitoring, "build_summary") as summary,
        patch.object(service, "_remote_node_monitor_snapshot") as monitor,
        patch.object(service, "_subscribe_remote_node_monitor") as subscribe,
        patch.object(service._node_api, "portal_node_latency_probes_async") as probes,
    ):
        response = client.get("/api/home/config", headers={"x-test-auth": "yes"})
        snapshot = response.json()["snapshot"]
        (node,) = snapshot["nodes"]
        assert node["is_portal"] and node["href"] == portal.url and not node["apps"]
        assert node["probe_url"] == ("/mod-web/health" if local else portal.latency_probe_url)
        assert node["system_uptime"] == ("1h 2m" if local else None)
        assert node["bot_uptime"] == ("8m" if local else None)
        assert snapshot["usage"] == {}

        async def exercise() -> None:
            stream = service.home_events(_stream_request())
            try:
                event = await anext(stream)
                assert json.loads(event.split("data: ", 1)[1]) == snapshot
            finally:
                await stream.aclose()

        asyncio.run(exercise())
        summary.assert_not_called()
        monitor.assert_not_called()
        subscribe.assert_not_called()
        probes.assert_not_called()


def test_portal_shows_process_uptime_when_boot_time_is_unavailable(
    home: tuple[TestClient, ModWebService],
) -> None:
    _, service = home
    with (
        patch.object(service, "_node_links", return_value=(PORTAL,)),
        patch.object(service, "_node_is_portal", return_value=True),
        patch("node_api.system_service.psutil.boot_time", side_effect=RuntimeError("Missing boot time")),
        patch.object(service._node_api.system_monitoring, "process_uptime_seconds", return_value=480),
    ):
        _, portal = service._home_nodes()
    assert portal is not None and portal.system_uptime is None
    assert portal.bot_uptime == "8m"


def test_utility_bookmarks_keep_their_query(
    home: tuple[TestClient, ModWebService],
) -> None:
    client, _ = home
    for utility in BROWSER_UTILITY_DIALOGS:
        result = client.get(f"/mod-web?utility={utility}&foo=bar", follow_redirects=False)
        assert result.status_code == 303
        assert result.headers["location"] == f"/mod-web/settings?utility={utility}&foo=bar"
    unknown = client.get("/mod-web?utility=log_out", headers={"x-test-auth": "yes"}, follow_redirects=False)
    assert unknown.status_code == 200


def test_cache_round_trip_is_private_and_bound_to_the_api_origin(
    tmp_path: Path,
) -> None:
    store = RemoteNodeStateStore(root=tmp_path, node=NODE)
    store.save(SNAPSHOT)
    recovered = store.load(NODE)
    assert recovered is not None
    assert recovered.app_entries == (ENTRY,)
    assert recovered.system_summary == SUMMARY
    assert recovered.updated_at == UPDATED
    assert recovered.availability is RemoteNodeAvailability.CONNECTING
    path = next(tmp_path.iterdir())
    if os.name == "nt":
        import ntsecuritycon

        from checks.windows_acl_helpers import grant_everyone, granted_sids

        assert granted_sids(path) == granted_sids(tmp_path)
        grant_everyone(path, ntsecuritycon.FILE_READ_DATA)
        assert "S-1-1-0" in granted_sids(path)
    else:
        assert path.stat().st_mode & 0o077 == 0
        path.chmod(0o644)
    store.save(SNAPSHOT)
    if os.name == "nt":
        assert granted_sids(path) == granted_sids(tmp_path)
    else:
        assert path.stat().st_mode & 0o077 == 0
    replacement = replace(NODE, api_base_url="https://different.example/api/node")
    assert (
        RemoteNodeStateStore(root=tmp_path, node=replacement).load(replacement) is None
    )


def test_monitor_recovers_after_restart_and_retains_state_when_node_is_offline(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        store = RemoteNodeStateStore(root=tmp_path, node=NODE)
        seen = asyncio.Event()

        async def online(
            update: RemoteNodeStateListener,
            mark_online: RemoteNodeOnlineListener,
            mark_offline: RemoteNodeOfflineListener,
        ) -> None:
            mark_online()
            update(
                NodeStateStreamEvent.apps(
                    node_name=NODE.node_name, app_entries=(ENTRY,)
                )
            )
            seen.set()
            await asyncio.Event().wait()

        monitor = RemoteNodeMonitor(node=NODE, listener=online, store=store)
        monitor.start()
        await asyncio.wait_for(seen.wait(), 2)
        await monitor.close()
        recovered = asyncio.Event()

        async def offline(
            update: RemoteNodeStateListener,
            mark_online: RemoteNodeOnlineListener,
            mark_offline: RemoteNodeOfflineListener,
        ) -> None:
            mark_online()
            assert restarted.snapshot.availability is RemoteNodeAvailability.CONNECTING
            timestamp = restarted.snapshot.updated_at
            update(
                NodeStateStreamEvent.health(
                    node_name=NODE.node_name, discord_health=None
                )
            )
            assert restarted.snapshot.availability is RemoteNodeAvailability.CONNECTING
            assert restarted.snapshot.updated_at == timestamp
            # A system sample must not enable power controls on cached games.
            update(NodeStateStreamEvent.system(node_name=NODE.node_name, system_summary=SUMMARY))
            assert restarted.snapshot.availability is RemoteNodeAvailability.CONNECTING
            assert restarted.snapshot.updated_at == timestamp
            update(NodeStateStreamEvent.apps(node_name=NODE.node_name, app_entries=(ENTRY,)))
            assert restarted.snapshot.availability is RemoteNodeAvailability.ONLINE
            assert restarted.snapshot.system_summary == SUMMARY
            mark_offline(ConnectionError("Node is offline."))
            recovered.set()
            await asyncio.Event().wait()

        restarted = RemoteNodeMonitor(node=NODE, listener=offline, store=store)
        restarted.start()
        await asyncio.wait_for(recovered.wait(), 2)
        try:
            assert restarted.snapshot.availability is RemoteNodeAvailability.OFFLINE
            assert restarted.snapshot.app_entries == (ENTRY,)
            assert restarted.snapshot.updated_at is not None
            assert restarted.snapshot.last_offline_epoch_ms is not None
        finally:
            await restarted.close()

    asyncio.run(exercise())


def test_slow_home_authorization_does_not_block_other_requests(
    home: tuple[TestClient, ModWebService],
) -> None:
    client, service = home
    assert isinstance(client.app, FastAPI)

    @client.app.get("/health-test")
    def health() -> bool:
        return True

    started, release = Event(), Event()

    def slow_authorize(request: Request) -> None:
        started.set()
        if not release.wait(5):
            raise TimeoutError("Home authorisation was not released.")

    with (
        patch.object(service, "authorize_home", side_effect=slow_authorize),
        ThreadPoolExecutor(max_workers=2) as executor,
    ):
        document = executor.submit(client.get, "/mod-web")
        try:
            assert started.wait(2)
            assert (
                executor.submit(client.get, "/health-test").result(timeout=2).json()
                is True
            )
        finally:
            release.set()
        assert document.result(timeout=2).status_code == 200


def test_shutdown_finishes_an_old_cache_write_before_flushing_newer_state(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        store = RemoteNodeStateStore(root=tmp_path, node=NODE)
        started, release = Event(), Event()
        processed = asyncio.Event()
        updates: list[RemoteNodeStateListener] = []
        save = store.save

        def blocked_save(snapshot: RemoteNodeMonitorSnapshot) -> None:
            if not started.is_set():
                started.set()
                if not release.wait(5):
                    raise TimeoutError("Cache write was not released.")
            save(snapshot)

        async def listener(
            update: RemoteNodeStateListener,
            online: RemoteNodeOnlineListener,
            offline: RemoteNodeOfflineListener,
        ) -> None:
            updates.append(update)
            update(
                NodeStateStreamEvent.apps(
                    node_name=NODE.node_name, app_entries=(ENTRY,)
                )
            )
            processed.set()
            await asyncio.Event().wait()

        with (
            patch.object(store, "save", side_effect=blocked_save),
            patch("web_dash.remote_node_monitor._PERSIST_INTERVAL_SECONDS", 0.01),
        ):
            monitor = RemoteNodeMonitor(node=NODE, listener=listener, store=store)
            monitor.start()
            await asyncio.wait_for(processed.wait(), 2)
            try:
                async with asyncio.timeout(2):
                    while not started.is_set():
                        await asyncio.sleep(0.005)
                newer = replace(ENTRY, player_count=3)
                updates[0](
                    NodeStateStreamEvent.apps(
                        node_name=NODE.node_name, app_entries=(newer,)
                    )
                )
                closing = asyncio.create_task(monitor.close())
                await asyncio.sleep(0.02)
                assert not closing.done()
                release.set()
                await asyncio.wait_for(closing, 2)
                recovered = store.load(NODE)
                assert recovered is not None and recovered.app_entries == (newer,)
            finally:
                release.set()
                await monitor.close()

    asyncio.run(exercise())


def test_corrupt_cache_is_reported_and_does_not_prevent_fresh_state(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = RemoteNodeStateStore(root=tmp_path, node=NODE)
    store.save(SNAPSHOT)
    next(tmp_path.iterdir()).write_text("{broken", encoding="utf-8")

    async def exercise() -> None:
        ready = asyncio.Event()

        async def listener(
            update: RemoteNodeStateListener,
            online: RemoteNodeOnlineListener,
            offline: RemoteNodeOfflineListener,
        ) -> None:
            update(
                NodeStateStreamEvent.apps(
                    node_name=NODE.node_name, app_entries=(ENTRY,)
                )
            )
            ready.set()
            await asyncio.Event().wait()

        monitor = RemoteNodeMonitor(node=NODE, listener=listener, store=store)
        monitor.start()
        await asyncio.wait_for(ready.wait(), 2)
        await monitor.close()

    asyncio.run(exercise())
    assert "Cached node state could not be loaded" in caplog.text
    recovered = store.load(NODE)
    assert recovered is not None and recovered.app_entries == (ENTRY,)


def _stream_request() -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/home/events",
            "query_string": b"dev_api=1",
            "headers": [(b"x-test-auth", b"yes")],
        }
    )


def _home_payload(message: str, event: Literal["usage", "snapshot", "patch"]) -> str:
    prefix = f"event: {event}\ndata: "
    assert message.startswith(prefix)
    return message.removeprefix(prefix)


def test_stream_rechecks_access_and_unsubscribes(
    home: tuple[TestClient, ModWebService],
) -> None:
    _, service = home

    async def exercise() -> None:
        unsubscribe = Mock()
        request = _stream_request()
        with (
            patch.object(
                service, "_subscribe_remote_node_monitor", return_value=unsubscribe
            ),
            patch.object(
                service,
                "_require_http_user",
                side_effect=[
                    ModWebUser(42, "Finch", None, None),
                    HTTPException(401, "Expired"),
                ],
            ),
            patch("web_dash.home_frontend.HOME_HEARTBEAT_SECONDS", 0.01),
            patch("web_dash.home_frontend.HOME_UPDATE_INTERVAL_SECONDS", 0),
        ):
            stream = service.home_events(request)
            assert (await anext(stream)).startswith("event: snapshot\n")
            assert (await anext(stream)).startswith("event: signed-out\n")
            await stream.aclose()
            unsubscribe.assert_called_once_with()

    asyncio.run(exercise())


def test_home_bootstrap_ignores_only_independent_readings_and_live_timestamps(
    home: tuple[TestClient, ModWebService],
) -> None:
    _, service = home
    request = _stream_request()
    online = replace(SNAPSHOT, availability=RemoteNodeAvailability.ONLINE)
    sample = replace(
        online, updated_at=UPDATED.replace(second=12),
        system_summary=replace(SUMMARY, cpu_percent=75),
    )

    async def exercise() -> None:
        with (
            patch.object(service, "_subscribe_remote_node_monitor", return_value=Mock()),
            patch.object(service, "_remote_node_monitor_snapshot", return_value=online) as monitor,
        ):
            config = await service.home_configuration(request)
            monitor.return_value = sample
            async with aclosing(service.home_events(request, revision=config.snapshot_revision)) as stream:
                usage = HomeUsage.model_validate_json(_home_payload(await anext(stream), "usage"))
                assert usage.root[NODE.node_name].cpu_percent == 75

            monitor.return_value = SNAPSHOT
            offline = await service.home_configuration(request)
            monitor.return_value = replace(SNAPSHOT, updated_at=sample.updated_at)
            async with aclosing(service.home_events(request, revision=offline.snapshot_revision)) as stream:
                fresh = HomeSnapshot.model_validate_json(_home_payload(await anext(stream), "snapshot"))
                assert fresh.nodes[0].updated_at == sample.updated_at

    asyncio.run(exercise())


def test_home_resume_checks_access_and_identity_before_reusing_a_view(
    home: tuple[TestClient, ModWebService],
) -> None:
    _, service = home
    request = _stream_request()

    async def exercise() -> None:
        with (
            patch.object(service, "_subscribe_remote_node_monitor", return_value=Mock()),
            patch.object(service, "_remote_node_monitor_snapshot", return_value=SNAPSHOT),
        ):
            config = await service.home_configuration(request)

            async def opening(revision: str | None = config.snapshot_revision) -> str:
                async with aclosing(service.home_events(
                    request, revision=revision, resume=config.configuration_revision,
                )) as stream:
                    return await anext(stream)

            assert (await opening()).startswith("event: usage\n")
            assert (await opening(None)).startswith(f"id: {config.snapshot_revision}\nevent: snapshot\n")
            other = config.identity.model_copy(update={"user_id": "1234"})
            with patch.object(service, "browser_identity_for", return_value=other):
                assert await opening() == "event: reconfigure\ndata: {}\n\n"
            for status, event in ((401, "signed-out"), (403, "forbidden")):
                with patch.object(service, "authorize_home", side_effect=HTTPException(status)):
                    assert await opening() == f"event: {event}\ndata: {{}}\n\n"

    asyncio.run(exercise())


def test_dashboard_stream_sends_only_changed_cards_and_replaces_reordered_lists(
    home: tuple[TestClient, ModWebService],
) -> None:
    _, service = home
    other = replace(ENTRY, name="creative", friendly="Creative")
    online = replace(SNAPSHOT, availability=RemoteNodeAvailability.ONLINE, app_entries=(ENTRY, other))
    request = _stream_request()

    async def exercise() -> None:
        with (
            patch.object(service, "_subscribe_remote_node_monitor", return_value=Mock()) as subscribe,
            patch.object(service, "_remote_node_monitor_snapshot", return_value=online) as monitor,
            patch.object(service, "_user_level", return_value=Power_Level.admin) as level,
            patch("web_dash.home_frontend.HOME_UPDATE_INTERVAL_SECONDS", 0),
        ):
            config = await service.home_configuration(request)
            async with aclosing(service.home_events(request, revision=config.snapshot_revision)) as stream:
                async def update(
                    state: RemoteNodeMonitorSnapshot, event: Literal["patch", "snapshot"] = "patch"
                ) -> HomeSnapshot:
                    monitor.return_value = state
                    subscribe.call_args.kwargs["on_update"](state)
                    return HomeSnapshot.model_validate_json(_home_payload(await anext(stream), event))

                initial = HomeUsage.model_validate_json(_home_payload(await anext(stream), "usage"))
                assert initial == config.snapshot.usage
                with patch.object(service, "_home_app_view", wraps=service._home_app_view) as cards:
                    summary = replace(SUMMARY, cpu_points_available=6, cpu_percent=35)
                    sample = replace(online, system_summary=summary)
                    data = await update(sample)
                    (node,) = data.nodes
                    assert node.cpu_points and node.cpu_points.available == 6
                    assert not node.apps and "avatar_href" not in node.model_fields_set
                    assert data.usage.root[NODE.node_name].cpu_percent == 35
                    cards.assert_not_called()

                    changed = replace(other, running=False, player_count=0, connected_player_names=())
                    sample = replace(sample, app_entries=(replace(ENTRY), changed))
                    data = await update(sample)
                    (app,) = data.nodes[0].apps
                    assert app.name == changed.name and app.player_label == "0 / 20"
                    assert app.start_stop and app.start_stop.action == "start" and not app.start_stop.disabled
                    assert "usage" not in data.model_fields_set
                    assert cards.call_count == 1

                    sample = replace(sample, app_entries=(changed, ENTRY))
                    (node,) = (await update(sample, "snapshot")).nodes
                    assert [app.name for app in node.apps] == [changed.name, ENTRY.name]
                    assert node.avatar_href == "/avatar.png"
                    assert any(link.id is WorkspaceSection.CONFIGS for link in node.apps[0].api_links)
                    assert cards.call_count == 1

                    # A capacity change can block a launch without changing the app entries.
                    sample = replace(sample, system_summary=replace(summary, start_blocked_app_ids=(changed.name,)))
                    (blocked,) = (await update(sample)).nodes[0].apps
                    assert blocked.name == changed.name
                    assert blocked.start_stop and blocked.start_stop.disabled and blocked.start_stop.action is None
                    assert cards.call_count == 1

                    sample = replace(sample, system_summary=summary)
                    (unblocked,) = (await update(sample)).nodes[0].apps
                    assert unblocked == app
                    assert cards.call_count == 1

                    level.return_value = Power_Level.visitor
                    restricted = await update(sample)
                    assert len(restricted.nodes[0].apps) == 2
                    for card in restricted.nodes[0].apps:
                        assert card.start_stop is None
                        assert [link.id for link in card.api_links] == [WorkspaceSection.MODS]
                        assert all(link.id is not WorkspaceSection.CONFIGS for link in card.capabilities)
                    assert cards.call_count == 3

            # A change between the config read and subscription must supersede the bootstrap.
            async with aclosing(service.home_events(request, revision=config.snapshot_revision)) as refreshed:
                fresh = HomeSnapshot.model_validate_json(_home_payload(await anext(refreshed), "snapshot"))
                assert fresh.nodes[0].apps == restricted.nodes[0].apps

    asyncio.run(asyncio.wait_for(exercise(), 3))


@pytest.mark.parametrize("coalesced", [False, True])
def test_reconnecting_node_never_reuses_the_previous_stream_reading(
    home: tuple[TestClient, ModWebService],
    coalesced: bool,
) -> None:
    _, service = home
    online = replace(SNAPSHOT, availability=RemoteNodeAvailability.ONLINE)
    slow = PortalNodeLatencyProbe(
        NODE_LATENCY_WARNING_MS, None, None, captured_at_epoch_ms=1000
    )
    after_recovery = replace(slow, captured_at_epoch_ms=3000, high_latency_since_epoch_ms=1000)
    healthy = PortalNodeLatencyProbe(3, None, None, captured_at_epoch_ms=4000)
    recovered = replace(online, last_offline_epoch_ms=2000)

    async def exercise() -> None:
        with (
            patch.object(
                service, "_subscribe_remote_node_monitor", return_value=Mock()
            ) as subscribe,
            patch.object(
                service, "_remote_node_monitor_snapshot", return_value=online
            ) as monitor,
            patch.object(
                service._node_api,
                "portal_node_latency_probes_async",
                side_effect=[
                    {NODE.node_name: slow},
                    {NODE.node_name: slow},  # The shared probe cache predates recovery.
                    {NODE.node_name: after_recovery},
                    {NODE.node_name: healthy},
                ],
            ),
            patch.object(
                service, "_node_role_color_hex", return_value="#123456"
            ) as color,
            patch("web_dash.home_frontend.HOME_UPDATE_INTERVAL_SECONDS", 0),
            patch.object(service._node_api, "portal_latency_refresh_delay", return_value=0.1),
        ):
            stream = service.home_events(_stream_request())
            try:
                assert '"latency_ms":null' in await anext(stream)
                assert '"high_latency":true' in await anext(stream)
                notify = subscribe.call_args.kwargs["on_update"]
                monitor.return_value = SNAPSHOT
                notify(SNAPSHOT)
                if not coalesced:
                    assert '"availability":"offline"' in await anext(stream)
                monitor.return_value = recovered
                notify(recovered)
                assert '"high_latency":false' in await anext(stream)
                renewed = await anext(stream)
                assert '"high_latency":true' in renewed and '"degraded_since":null' in renewed
                assert '"latency_ms":3' in await anext(stream)
                color.assert_called_once_with(node_name=NODE.node_name)
            finally:
                await stream.aclose()

    asyncio.run(asyncio.wait_for(exercise(), 3))


@pytest.mark.parametrize("entries", [(replace(ENTRY, node="wrong"),), (ENTRY, ENTRY)])
def test_cache_rejects_inconsistent_apps(
    tmp_path: Path, entries: tuple[NodeAppEntry, ...]
) -> None:
    store = RemoteNodeStateStore(root=tmp_path, node=NODE)
    store.save(SNAPSHOT)
    path = next(tmp_path.iterdir())
    data = json.loads(path.read_bytes())
    data["app_entries"] = [entry.to_mapping() for entry in entries]
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        store.load(NODE)


def test_changed_api_origin_replaces_state_without_disrupting_other_subscribers(
    home: tuple[TestClient, ModWebService], tmp_path: Path
) -> None:
    _, service = home
    replacement = replace(NODE, api_base_url="https://new.example/api/node")

    async def exercise() -> None:
        with (
            patch("web_dash.streams.Path", return_value=tmp_path),
            patch.object(service, "_remote_node_state_stream_listener"),
        ):
            first = service._ensure_remote_node_monitor(NODE)
            unsubscribe = first.subscribe(Mock())
            second = service._ensure_remote_node_monitor(replacement)
            assert second is not first
            assert service._ensure_remote_node_monitor(replacement) is second
            assert service._take_remote_node_monitors(active_nodes=(replacement,)) == ()
            unsubscribe()
            assert service._take_remote_node_monitors(active_nodes=(replacement,)) == (
                first,
            )
            await first.close()
            await second.close()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("running", "transition", "state"),
    [
        (False, NodeAppTransitionState.NONE, "disabled"),
        (True, NodeAppTransitionState.NONE, "running"),
        (True, NodeAppTransitionState.STOPPING, "stopping"),
    ],
)
def test_home_reports_live_runtime_while_an_app_is_being_disabled(
    home: tuple[TestClient, ModWebService],
    running: bool,
    transition: NodeAppTransitionState,
    state: str,
) -> None:
    _, service = home
    view = service._home_app_view(
        replace(ENTRY, enabled=False, running=running, transition_state=transition),
        level=Power_Level.admin,
        node_name=NODE.node_name,
        api=False,
    )
    assert view.state == state
    assert not view.api_links


def test_home_shows_live_verification_without_exposing_provider_output(home: tuple[TestClient, ModWebService]) -> None:
    _, service = home
    status = AppUpdateStatus(
        state=AppUpdateState.RUNNING, operation_kind=AppUpdateOperationKind.VERIFY,
        summary="private summary", detail="private detail", log_lines=("private log",),
    )
    view = service._home_app_view(
        replace(ENTRY, update_progress=UpdateProgress.current(status)),
        level=Power_Level.visitor, node_name=NODE.node_name, api=False,
    )
    assert view.update and view.update.label == "Verify / repair" and view.update.percent is None
    assert "private" not in view.model_dump_json()


def test_system_samples_reuse_cards_without_hiding_acl_or_point_changes(
    home: tuple[TestClient, ModWebService],
) -> None:
    _, service = home

    async def exercise() -> None:
        online = replace(SNAPSHOT, availability=RemoteNodeAvailability.ONLINE)
        probe_started = asyncio.Event()
        probe_closed = asyncio.Event()

        async def slow_latency() -> dict[str, PortalNodeLatencyProbe]:
            probe_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                probe_closed.set()
            return {}

        with (
            patch.object(
                service, "_subscribe_remote_node_monitor", return_value=Mock()
            ),
            patch.object(
                service, "_remote_node_monitor_snapshot", return_value=online
            ) as monitor,
            patch.object(
                service, "_home_app_view", wraps=service._home_app_view
            ) as cards,
            patch.object(
                service, "_user_level", return_value=Power_Level.admin
            ) as level,
            patch.object(
                service._node_api,
                "portal_node_latency_probes_async",
                side_effect=slow_latency,
            ),
            patch("web_dash.home_frontend.HOME_HEARTBEAT_SECONDS", 0.01),
            patch("web_dash.home_frontend.HOME_UPDATE_INTERVAL_SECONDS", 0),
        ):
            stream = service.home_events(_stream_request())
            try:
                initial = await anext(stream)
                assert "/survival/configs" in initial
                await probe_started.wait()
                monitor.return_value = replace(
                    online,
                    updated_at=UPDATED.replace(second=10),
                    system_summary=replace(
                        SUMMARY, uptime_seconds=3730, bot_uptime_seconds=490
                    ),
                )
                assert (await anext(stream)).startswith("event: heartbeat")
                monitor.return_value = replace(
                    online, system_summary=replace(SUMMARY, cpu_percent=0)
                )
                event = await anext(stream)
                assert event.startswith("event: usage")
                assert json.loads(event.split("data: ", 1)[1]) == {
                    NODE.node_name: {
                        "cpu_percent": 0,
                        "ram_percent": 20,
                        "storage_percent": None,
                    }
                }
                assert cards.call_count == 1
                monitor.return_value = replace(
                    online, system_summary=replace(SUMMARY, cpu_points_available=3)
                )
                assert '"available":3' in await anext(stream)
                assert cards.call_count == 1
                level.return_value = Power_Level.visitor
                restricted = await anext(stream)
                assert restricted.startswith("event: snapshot")
                assert "/survival/configs" not in restricted
                assert cards.call_count == 2
            finally:
                await stream.aclose()
            assert probe_closed.is_set()

    async def run() -> None:
        await asyncio.wait_for(exercise(), 2)

    asyncio.run(run())
