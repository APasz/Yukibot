from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from starlette.types import Receive, Scope, Send

import config
import identity
from _security import Power_Level
from checks.identity_helpers import isolated_name_cache
from mod_web_auth import ModWebUser
from node_api.app_state import NodeAppEntry
from node_api.process import NodeAppProcessSummary
from node_api.route_contracts import BANDWIDTH_COOLDOWN_HEADER
from node_api.service import PortalNodeLatencyProbe
from node_api.system import NodeSystemSummary
from node_auth import NodeApiScope
from web_api.browser import BrowserIdentity
from web_api.network_bandwidth import (
    NetworkBandwidthService,
    create_bandwidth_transfer_router,
)
from web_api.network_models import (
    BANDWIDTH_LIMITS,
    MAX_BANDWIDTH_REQUEST_BYTES,
    NETWORK_LIMITS,
    NetworkBandwidthDuration,
    NetworkBandwidthGrant,
    NetworkBandwidthSize,
    NetworkContext,
    NetworkPortalProbe,
)
from web_api.network_reports import NetworkReportStore
from web_api.network_routes import create_network_router
from web_dash.remote_node_monitor import (
    RemoteNodeAvailability,
    RemoteNodeMonitorSnapshot,
)
from web_dash.service import ModWebService
from web_dash.types import ModWebNodeLink
from web_dash.user_plate import user_plate_action_icons_by_label


@pytest.mark.parametrize("level", [Power_Level.visitor, Power_Level.user, Power_Level.admin, Power_Level.sudo, Power_Level.root])
@pytest.mark.parametrize("indev", [False, True])
def test_network_account_keeps_identity_and_authorized_utilities(level: Power_Level, indev: bool, tmp_path: Path) -> None:
    service = ModWebService()
    user = ModWebUser(123, "Player", None, None)
    with (
        patch.object(service, "_require_http_user", return_value=user),
        isolated_name_cache(tmp_path) as names,
        patch.object(service, "_user_avatar_uri", return_value="https://example.invalid/avatar.png"),
        patch.object(service, "_user_level", return_value=level),
        patch.object(service, "_user_has_level", side_effect=lambda _user, required: level >= required),
        patch.object(config, "INDEV", indev),
        patch.object(config, "mirror_hosting_enabled", return_value=True),
    ):
        names.by_id[user.discord_id] = identity.UserNames(
            display_overrides=identity.DisplayNameOverrides(value="Player nickname")
        )
        account = service.network_identity(Request({"type": "http"}))
    assert account.display_name == account.display_alias == "Player nickname"
    assert account.discord_name == user.username
    assert account.avatar_uri == "https://example.invalid/avatar.png"
    assert account.level_label == level.name.title()
    utilities = {link.label: link.href for link in account.utilities}
    icons = user_plate_action_icons_by_label()
    assert ("Dev Previews" in utilities) == (indev and level is Power_Level.root)
    if "Dev Previews" in utilities:
        assert utilities["Dev Previews"] == "/mod-web/dev/previews"
        icons["Dev Previews"] = "terminal"
    assert all(link.icon == icons[link.label] for link in account.utilities)
    assert all(link.label != "Dev Previews" for link in account.pinned_utilities)
    assert utilities["Log out"] == "/auth/logout"
    for label, dialog in (
        ("Standard drinks", "standard_drinks"), ("Currency", "currency"),
        ("Discord Time", "discord_time"), ("Unit converter", "unit_converter"),
    ):
        link = next(link for link in account.utilities if link.label == label)
        assert link.dialog == dialog and not link.new_tab
        assert link.href == f"/mod-web/settings?utility={dialog}"
    assert not next(link for link in account.utilities if link.label == "Log out").new_tab
    assert ("Install App" in utilities) == (level >= Power_Level.sudo)
    assert ("Mirrors" in utilities) == (level >= Power_Level.user)


def links() -> tuple[ModWebNodeLink, ...]:
    return (
        ModWebNodeLink(
            node_name="portal",
            label="Portal",
            url="/",
            api_base_url="http://127.0.0.1:3180/api/node",
            api_url="/api/node-proxy/portal/apps",
            is_current=True,
            latency_probe_url="http://127.0.0.1:3180/api/node/ping",
        ),
        ModWebNodeLink(
            node_name="erin",
            label="Erin",
            url="/mod-web/nodes/erin",
            api_base_url="https://erin.example.invalid/api/node",
            api_url="/api/node-proxy/erin/apps",
            is_current=False,
            latency_probe_url="https://erin.example.invalid/api/node/ping",
        ),
    )


def test_portal_configuration_never_sends_browser_probes_to_its_loopback_api() -> None:
    service = ModWebService()
    identity = BrowserIdentity(user_id="one", display_name="One", is_admin=False)
    with (
        patch.object(
            config,
            "ACTIVE_BOT_PROFILE",
            SimpleNamespace(name=config.BotProfileName.PORTAL),
        ),
        patch.object(service, "_node_links", return_value=links()),
    ):
        configuration = service.network_configuration(identity)
    assert configuration.targets[0].kind == "portal"
    assert configuration.targets[0].url == "/mod-web/health"
    assert configuration.targets[1].url == "https://erin.example.invalid/api/node/ping"
    assert "/node-proxy/" not in configuration.targets[1].url


@pytest.mark.parametrize(
    ("portal_url", "node_url", "expected_ids"),
    [
        ("https://shared.invalid", "https://shared.invalid/api/node", ["yuki"]),
        ("https://SHARED.invalid", "http://shared.invalid:3181/api/node", ["yuki"]),
        ("https://portal.invalid", "https://node.invalid/api/node", ["portal", "yuki"]),
    ],
)
def test_speed_targets_hide_portal_when_a_game_node_shares_its_public_host(
    portal_url: str, node_url: str, expected_ids: list[str]
) -> None:
    service = ModWebService()
    nodes = (
        links()[0],
        replace(
            links()[1],
            node_name="yuki",
            label="Yuki",
            api_base_url=node_url,
            latency_probe_url=f"{node_url}/ping",
        ),
    )
    identity = BrowserIdentity(user_id="one", display_name="One", is_admin=False)
    with (
        patch.object(
            config,
            "ACTIVE_BOT_PROFILE",
            SimpleNamespace(name=config.BotProfileName.PORTAL),
        ),
        patch.object(
            config,
            "MOD_WEB_SERVER",
            replace(config.MOD_WEB_SERVER, public_base_url=portal_url),
        ),
        patch.object(service, "_node_links", return_value=nodes),
        patch.object(
            service,
            "_require_http_user",
            return_value=ModWebUser(123, "Player", None, None),
        ),
        patch.object(service._node_api.bandwidth, "issue") as issue,
    ):
        configuration = service.network_configuration(identity)
        assert [target.id for target in configuration.targets] == ["portal", "yuki"]
        assert configuration.bandwidth_target_ids == expected_ids
        if "portal" not in expected_ids:
            with pytest.raises(HTTPException) as hidden:
                asyncio.run(
                    service.network_bandwidth_session(
                        Request({"type": "http"}), "portal", portal_url
                    )
                )
            assert hidden.value.status_code == 404
            issue.assert_not_called()


@pytest.mark.parametrize("node_name", ["portal", "erin"])
@pytest.mark.parametrize(
    "duration",
    [NetworkBandwidthDuration.SECONDS_5, NetworkBandwidthDuration.SECONDS_20],
)
def test_bandwidth_grants_keep_the_actual_user_and_use_direct_public_destinations(
    node_name: str,
    duration: NetworkBandwidthDuration,
) -> None:
    service = ModWebService()
    user = ModWebUser(123, "Player", None, None)
    size = NetworkBandwidthSize.MIB_128
    grant = NetworkBandwidthGrant(
        token="x" * 40,
        limits=BANDWIDTH_LIMITS.model_copy(
            update={
                "max_bytes_per_direction": size.value,
                "transfer_duration_ms": duration.value,
            }
        ),
    )
    request = Request({"type": "http"})
    with (
        patch.object(
            config,
            "ACTIVE_BOT_PROFILE",
            SimpleNamespace(name=config.BotProfileName.PORTAL),
        ),
        patch.object(service, "_node_links", return_value=links()) as get_links,
        patch.object(service, "_require_http_user", return_value=user) as get_user,
        patch.object(service._node_api.bandwidth, "issue", return_value=grant) as local,
        patch.object(
            service,
            "_remote_json_async",
            AsyncMock(return_value=grant.model_dump(mode="json")),
        ) as remote,
    ):
        result = asyncio.run(
            service.network_bandwidth_session(
                request, node_name, "https://portal.invalid", size, duration
            )
        )
    get_links.assert_called_once_with()
    get_user.assert_called_once_with(request=request, required_level=Power_Level.visitor)
    if node_name == "portal":
        local.assert_called_once_with(
            actor_id="123",
            origin="https://portal.invalid",
            size_bytes=size,
            duration_ms=duration,
        )
        remote.assert_not_called()
        assert result.url == "/api/network/bandwidth/transfers"
    else:
        local.assert_not_called()
        assert remote.call_args.kwargs["user"] is user
        assert remote.call_args.kwargs["method"] == "POST"
        assert remote.call_args.kwargs["json_payload"] == {
            "origin": "https://portal.invalid",
            "size_bytes": size.value,
            "duration_ms": duration.value,
        }
        assert result.url == "https://erin.example.invalid/api/node/bandwidth"
    assert result.grant == grant


@pytest.mark.parametrize(
    ("size", "duration", "request_bytes"),
    [
        (
            NetworkBandwidthSize.MIB_64,
            NetworkBandwidthDuration.SECONDS_5,
            MAX_BANDWIDTH_REQUEST_BYTES,
        ),
        (
            NetworkBandwidthSize.MIB_32,
            NetworkBandwidthDuration.SECONDS_20,
            MAX_BANDWIDTH_REQUEST_BYTES,
        ),
        (
            NetworkBandwidthSize.MIB_32,
            NetworkBandwidthDuration.SECONDS_5,
            MAX_BANDWIDTH_REQUEST_BYTES + 1,
        ),
    ],
)
def test_bandwidth_grants_reject_incompatible_node_limits(
    size: NetworkBandwidthSize, duration: NetworkBandwidthDuration, request_bytes: int
) -> None:
    service = ModWebService()
    limits = BANDWIDTH_LIMITS.model_dump(mode="json")
    limits["max_request_bytes"] = request_bytes
    with (
        patch.object(service, "_node_links", return_value=links()),
        patch.object(
            service,
            "_require_http_user",
            return_value=ModWebUser(123, "Player", None, None),
        ),
        patch.object(
            service,
            "_remote_json_async",
            AsyncMock(return_value={"token": "x" * 40, "limits": limits}),
        ),
    ):
        with pytest.raises(HTTPException) as rejected:
            asyncio.run(
                service.network_bandwidth_session(
                    Request({"type": "http"}),
                    "erin",
                    "https://portal.invalid",
                    size,
                    duration,
                )
            )
        assert rejected.value.status_code == 503


def test_speed_test_requires_a_user_before_looking_up_nodes() -> None:
    service = ModWebService()
    application = FastAPI()
    application.include_router(create_network_router(service))
    with (
        patch.object(
            service, "_require_http_user", side_effect=HTTPException(401, "Sign in.")
        ),
        patch.object(service, "_node_links") as get_links,
        TestClient(application) as client,
    ):
        assert client.post("/api/network/bandwidth/erin").status_code == 401
        get_links.assert_not_called()


@pytest.mark.parametrize(
    (
        "node_status",
        "retry_after",
        "cooldown",
        "expected_status",
        "expected_delay",
        "expected_total",
    ),
    [
        (429, "47", "90", 429, "47", "90"),
        (429, "47", None, 429, "47", None),
        (429, "47", "46", 429, "47", None),
        (429, "47", "1.5", 429, "47", None),
        (429, None, "60", 429, None, None),
        (429, "1.5", "60", 429, None, None),
        (429, "0", "60", 429, None, None),
        (429, "9007199254740992", None, 429, None, None),
        (429, "9" * 5000, None, 429, None, None),
        (409, "12", "60", 409, None, None),
        (404, None, None, 503, None, None),
        (422, None, None, 503, None, None),
        (401, None, None, 503, None, None),
    ],
)
def test_portal_reports_remote_bandwidth_limits(
    node_status: int,
    retry_after: str | None,
    cooldown: str | None,
    expected_status: int,
    expected_delay: str | None,
    expected_total: str | None,
) -> None:
    service = ModWebService()
    application = FastAPI()
    application.include_router(create_network_router(service))
    user = ModWebUser(123, "Player", None, None)
    upstream = AsyncMock()
    headers = {"Retry-After": retry_after} if retry_after else {}
    if cooldown:
        headers[BANDWIDTH_COOLDOWN_HEADER] = cooldown
    upstream.__aenter__.return_value = SimpleNamespace(
        status=node_status,
        headers=headers,
        text=AsyncMock(return_value='{"detail":"Node rejected session."}'),
    )
    session = Mock()
    session.request.return_value = upstream
    with (
        patch.object(service, "_node_links", return_value=links()),
        patch.object(service, "_require_http_user", return_value=user) as authenticate,
        patch.object(service, "_remote_token", return_value="test"),
        patch.object(service, "_remote_http_client", return_value=session),
        TestClient(application) as client,
    ):
        response = client.post("/api/network/bandwidth/erin")
    assert response.status_code == expected_status, response.text
    assert response.headers.get("Retry-After") == expected_delay
    assert response.headers.get(BANDWIDTH_COOLDOWN_HEADER) == expected_total
    assert "Node rejected session." not in response.text
    authenticate.assert_called_once()
    session.request.assert_called_once()


def test_old_or_unreachable_nodes_cannot_break_normal_diagnostics() -> None:
    service = ModWebService()
    user = ModWebUser(123, "Player", None, None)
    with (
        patch.object(service, "_node_links", return_value=links()),
        patch.object(service, "_require_http_user", return_value=user),
        patch.object(
            service,
            "_remote_json_async",
            AsyncMock(side_effect=HTTPException(404, "Old node")),
        ),
    ):
        with pytest.raises(HTTPException) as unavailable:
            asyncio.run(
                service.network_bandwidth_session(
                    Request({"type": "http"}), "erin", "https://portal.invalid"
                )
            )
        assert unavailable.value.status_code == 503
        assert (
            len(
                service.network_configuration(
                    service.network_identity(Request({"type": "http"}))
                ).targets
            )
            == 2
        )


def test_recording_poll_checks_access_without_loading_the_profile_or_host_stats() -> None:
    service = ModWebService()
    interval = NETWORK_LIMITS.interval_ms / 1000
    fresh = {"erin": PortalNodeLatencyProbe(7, None, None, captured_at_epoch_ms=3000)}
    request = Request({"type": "http"})
    with (
        patch.object(service, "_require_http_user") as auth,
        patch.object(service, "browser_identity_for") as profile,
        patch.object(service._node_api, "portal_node_latency_probes_async", return_value=fresh) as probes,
        patch.object(service._node_api.system_monitoring, "build_summary") as summary,
    ):
        service.require_network_access(request)
        readings = asyncio.run(service.network_latency(after_ms=1000))
    assert readings == [NetworkPortalProbe(target_id="erin", captured_at_ms=3000, latency_ms=7)]
    auth.assert_called_once_with(request=request, required_level=Power_Level.visitor)
    profile.assert_not_called()
    probes.assert_awaited_once_with(interval_seconds=interval, after_ms=1000)
    summary.assert_not_called()


def test_context_preserves_capture_times_and_marks_retained_offline_metrics() -> None:
    service = ModWebService()
    nodes = links()
    summary = NodeSystemSummary(
        cpu_percent=42,
        ram_percent=65,
        ram_used_bytes=None,
        ram_total_bytes=None,
        storage_percent=None,
        storage_free_bytes=None,
        storage_total_bytes=None,
        cpu_per_core_percent=(5, 96),
        captured_at_epoch_seconds=100,
    )
    cached = RemoteNodeMonitorSnapshot(
        node=nodes[1],
        availability=RemoteNodeAvailability.OFFLINE,
        system_summary=summary,
    )
    probe = PortalNodeLatencyProbe(3, None, None, captured_at_epoch_ms=90000)
    with (
        patch.object(service, "_node_links", return_value=nodes),
        patch.object(service, "_remote_node_monitor_snapshot", return_value=cached),
        patch.object(
            service._node_api.system_monitoring, "build_summary", return_value=summary
        ),
        patch.object(
            service._node_api,
            "portal_node_latency_probes_async",
            AsyncMock(return_value={"erin": probe}),
        ),
    ):
        context = asyncio.run(service.network_context(Request({"type": "http"})))
    node = context.nodes[1]
    assert node.availability == "offline"
    assert node.captured_at_ms == 100000
    assert node.cpu_per_core_percent == [5, 96]
    assert node.portal_probe_captured_at_ms == 90000
    assert node.portal_latency_ms == 3
    assert context.observed_at_ms > node.captured_at_ms


def test_remote_nodes_preserve_the_new_portal_owned_paths() -> None:
    service = ModWebService()
    with patch.object(
        config, "ACTIVE_BOT_PROFILE", SimpleNamespace(name=config.BotProfileName.ERIN)
    ):
        for path in (
            "/mod-web/network", "/aliases", "/mod-web/aliases", "/auth/about", "/auth/about/", "/api/about/config",
            "/mod-web/frontend/assets/app-hash.js",
        ):
            assert service._remote_portal_path(path, target_node_name="erin") == path


def app_entry(*, name: str = "ul", running: bool = True) -> NodeAppEntry:
    return NodeAppEntry(
        name=name,
        friendly="Undead Legacy",
        node="erin",
        running=running,
        enabled=True,
        supports_mods=True,
        supports_configs=True,
        player_count=2,
        player_capacity=12,
    )


def test_app_discovery_lists_running_apps_and_excludes_retained_offline_state() -> None:
    service = ModWebService()
    nodes = links()
    snapshot = RemoteNodeMonitorSnapshot(
        node=nodes[1],
        availability=RemoteNodeAvailability.ONLINE,
        app_entries=(app_entry(), app_entry(name="stopped", running=False)),
    )
    with (
        patch.object(service, "_node_links", return_value=nodes),
        patch.object(service._node_api, "list_apps", AsyncMock(return_value=())),
        patch.object(
            service, "_remote_node_monitor_snapshot", return_value=snapshot
        ) as cached,
    ):
        result = asyncio.run(service.network_apps())
        assert [(app.target_id, app.app_name) for app in result.apps] == [
            ("erin", "ul")
        ]
        cached.return_value = RemoteNodeMonitorSnapshot(
            node=nodes[1],
            availability=RemoteNodeAvailability.OFFLINE,
            app_entries=snapshot.app_entries,
        )
        result = asyncio.run(service.network_apps())
        assert result.apps == [] and result.unavailable_nodes == ["Erin"]


def test_remote_process_keeps_player_credentials_and_host_context() -> None:
    service = ModWebService()
    nodes = links()
    user = ModWebUser(123, "Player", None, None)
    request = Request({"type": "http"})
    snapshot = RemoteNodeMonitorSnapshot(
        node=nodes[1],
        availability=RemoteNodeAvailability.ONLINE,
        app_entries=(app_entry(),),
    )
    process = NodeAppProcessSummary(
        state="running",
        captured_at_ms=100000,
        pid=1234,
        cpu_percent=175.5,
        memory_rss_bytes=4096,
    )
    with (
        patch.object(service, "_node_links", return_value=nodes),
        patch.object(service, "_require_http_user", return_value=user),
        patch.object(service, "_remote_node_monitor_snapshot", return_value=snapshot),
        patch.object(
            service,
            "_network_node_context",
            AsyncMock(return_value=NetworkContext(observed_at_ms=100000, nodes=[])),
        ),
        patch.object(
            service, "_remote_json_async", AsyncMock(return_value=process.model_dump())
        ) as remote,
    ):
        result = asyncio.run(service.network_context(request, "erin", "ul"))
        assert result.app is not None
        assert result.app.process.cpu_percent == 175.5 and result.app.player_count == 2
        assert remote.call_args.kwargs["user"] is user
        assert remote.call_args.kwargs["scopes"] == (NodeApiScope.APPS_READ,)
        remote.side_effect = RuntimeError("Remote node unavailable")
        unavailable = asyncio.run(service.network_context(request, "erin", "ul"))
        assert (
            unavailable.app is not None
            and unavailable.app.process.state == "unavailable"
        )
        assert unavailable.app.player_count is None
        assert unavailable.nodes == result.nodes


def test_diagnostics_routes_work_through_the_registered_dashboard_stack(
    tmp_path: Path,
) -> None:
    service = ModWebService()
    application = FastAPI()
    node = FastAPI()
    node.include_router(create_bandwidth_transfer_router(NetworkBandwidthService()))
    node_requests: list[str] = []

    async def proxy(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"].startswith("/api/node/"):
            node_requests.append(scope["path"])
            await node(scope, receive, send)
        else:
            await application(scope, receive, send)

    identity = BrowserIdentity(user_id="one", display_name="One", is_admin=False)
    store = NetworkReportStore(tmp_path / "reports")
    with (
        patch.object(service, "_network_report_store", store),
        patch.object(service, "_remote_portal_redirect", return_value=None),
        patch.object(service, "_node_links", return_value=links()),
        patch.object(config, "mirror_hosting_enabled", return_value=False),
        patch.object(
            config,
            "ACTIVE_BOT_PROFILE",
            SimpleNamespace(name=config.BotProfileName.PORTAL),
        ),
        patch.object(
            service,
            "_require_http_user",
            return_value=ModWebUser(123, "Player", None, None),
        ),
        patch.object(
            service, "network_identity", return_value=identity
        ) as authenticate,
    ):
        service.register_routes(application)
        with TestClient(proxy) as client:
            response = client.get("/api/network/config")
            assert response.status_code == 200, response.text
            assert response.json()["identity"]["user_id"] == identity.user_id
            assert response.headers["cache-control"] == "no-store"
            for path in ("/mod-web/network", "/auth/about"):
                page = client.get(path)
                assert page.status_code == 200
                assert "_nicegui" not in page.text and "socket.io" not in page.text
            about = client.get("/api/about/config")
            assert about.status_code == 200
            assert about.json()["supported_apps"] == [
                app.model_dump(mode="json") for app in service._about_supported_apps()
            ]
            assert about.headers["cache-control"] == "no-store"
            granted = client.post(
                "/api/network/bandwidth/portal",
                json={"duration_ms": NetworkBandwidthDuration.SECONDS_20.value},
            )
            assert granted.status_code == 200, granted.text
            endpoint = granted.json()
            headers = {"Authorization": f"Bearer {endpoint['grant']['token']}"}
            downloaded = client.get(
                f"{endpoint['url']}/download?size=8", headers=headers
            )
            assert downloaded.status_code == 200, downloaded.text
            assert len(downloaded.content) == 8
            uploaded = client.post(
                f"{endpoint['url']}/upload", headers=headers, content=b"12345678"
            )
            assert uploaded.status_code == 200, uploaded.text
            assert uploaded.json() == {"received_bytes": 8}
            assert (
                client.post(f"{endpoint['url']}/finish", headers=headers).status_code
                == 204
            )
            assert not node_requests
            authenticate.side_effect = HTTPException(401, "Sign in required.")
            assert client.get("/api/network/reports").status_code == 401
            assert (
                client.get("/mod-web/network", follow_redirects=False).status_code
                == 303
            )
    store.close()


def test_failed_local_catalog_does_not_hide_remote_running_apps() -> None:
    service = ModWebService()
    nodes = links()
    remote = RemoteNodeMonitorSnapshot(
        node=nodes[1],
        availability=RemoteNodeAvailability.ONLINE,
        app_entries=(app_entry(),),
    )
    with (
        patch.object(service, "_node_links", return_value=nodes),
        patch.object(
            service._node_api,
            "list_apps",
            AsyncMock(side_effect=RuntimeError("Catalogue failed")),
        ),
        patch.object(service, "_remote_node_monitor_snapshot", return_value=remote),
    ):
        result = asyncio.run(service.network_apps())
    assert [(app.target_id, app.app_name) for app in result.apps] == [("erin", "ul")]
    assert result.unavailable_nodes == ["Portal"]


def test_slow_catalog_times_out_without_blocking_healthy_nodes() -> None:
    async def wait_for_catalog() -> tuple[NodeAppEntry, ...]:
        await asyncio.Event().wait()
        raise AssertionError("The pending catalogue should have been cancelled")

    service = ModWebService()
    nodes = links()
    remote = RemoteNodeMonitorSnapshot(
        node=nodes[1],
        availability=RemoteNodeAvailability.ONLINE,
        app_entries=(app_entry(),),
    )
    with (
        patch("web_dash.network_service._APP_TELEMETRY_TIMEOUT_SECONDS", 0.01),
        patch.object(service, "_node_links", return_value=nodes),
        patch.object(service._node_api, "list_apps", side_effect=wait_for_catalog),
        patch.object(service, "_remote_node_monitor_snapshot", return_value=remote),
    ):
        result = asyncio.run(service.network_apps())
    assert result.unavailable_nodes == ["Portal"]
    assert len(result.apps) == 1


def test_local_process_sampling_survives_a_failed_catalog() -> None:
    service = ModWebService()
    user = ModWebUser(123, "Player", None, None)
    process = NodeAppProcessSummary(
        state="running", captured_at_ms=100, pid=10, memory_rss_bytes=1024
    )
    with (
        patch.object(service, "_node_links", return_value=links()),
        patch.object(service, "_require_http_user", return_value=user),
        patch.object(
            service._node_api,
            "list_apps",
            AsyncMock(side_effect=RuntimeError("Catalogue failed")),
        ),
        patch.object(service, "_resolve_app"),
        patch.object(
            service._node_api.system_monitoring,
            "build_app_process_summary",
            return_value=process,
        ),
        patch.object(
            service,
            "_network_node_context",
            AsyncMock(return_value=NetworkContext(observed_at_ms=100, nodes=[])),
        ),
    ):
        result = asyncio.run(
            service.network_context(Request({"type": "http"}), "portal", "ul")
        )
    assert result.app is not None and result.app.process == process
    assert result.app.player_count is None


def test_unknown_node_is_rejected_before_starting_measurements() -> None:
    service = ModWebService()
    with (
        patch.object(service, "_node_links", return_value=links()),
        patch.object(service, "_require_http_user"),
        patch.object(service, "_network_node_context", AsyncMock()) as context,
        patch.object(service, "_network_app_context", AsyncMock()) as process,
    ):
        with pytest.raises(HTTPException) as error:
            asyncio.run(
                service.network_context(Request({"type": "http"}), "unknown", "ul")
            )
    assert error.value.status_code == 404
    context.assert_not_called()
    process.assert_not_called()
