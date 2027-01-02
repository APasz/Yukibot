"""Node history, authenticated monitor endpoints and the compiled monitoring page."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, aclosing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from playwright.sync_api import Browser, Locator, expect

import config
from _security import Access_Control, Power_Level
from apps._admission import AppAdmissionSummary
from checks.browser_layout import assert_connected
from checks.home_helpers import NODE, PORTAL, SNAPSHOT, SUMMARY
from checks.home_helpers import browser as browser
from checks.home_helpers import home as home
from checks.home_helpers import home_server as home_server
from mod_web_auth import ModWebUser
from node_api.app_installer import (
    NodeAppInstallerSettingsState,
    NodeAppInstallScopeOption,
)
from node_api.node import (
    NodeDiscordSettingsMutationResult,
    NodeDiskEntry,
    NodeDiskManagementState,
)
from node_api.request_auth import NodeRequestContext
from node_api.route_contracts import NODE_LATENCY_WARNING_MS, DiscordServiceState
from node_api.service import NodeApiService, PortalNodeLatencyProbe
from node_api.system import (
    NodeRestartRecord,
    NodeRestartScheduleEntry,
    NodeRestartScheduleState,
    NodeRestartState,
    NodeSystemAction,
    NodeSystemCapabilities,
    NodeSystemDiskSummary,
    NodeSystemHistory,
    NodeSystemLogCatalog,
    NodeSystemLogEntry,
    NodeSystemLogTail,
    NodeSystemSample,
    NodeSystemSummary,
    NodeThresholds,
    UsageThreshold,
)
from node_api.system_service import compact_history
from node_auth import NodeApiScope
from restart_state import RestartKind
from restart_targets import RestartTarget
from user_preferences import DateFormat, ModWebChatSettings, ModWebUserSettings
from web_api.home_models import HomeAvailability
from web_api.monitor_models import MonitorSnapshot, ScheduleChange
from web_dash.remote_node_monitor import RemoteNodeMonitorSnapshot
from web_dash.service import ModWebService

API = "/api/monitor/erin"
DEFAULTS = NodeThresholds.defaults()
NOW = int(time.time())
STATE = replace(
    SNAPSHOT,
    availability=HomeAvailability.ONLINE,
    system_summary=replace(
        SUMMARY,
        captured_at_epoch_seconds=NOW,
        cpu_per_core_percent=(5, 15),
        storage_percent=60,
        storage_free_bytes=40 * 1024**3,
        storage_total_bytes=100 * 1024**3,
        disks=(NodeSystemDiskSummary("/", "Data", 60, 40 * 1024**3, 100 * 1024**3),),
        ram_used_bytes=4 * 1024**3,
        ram_total_bytes=20 * 1024**3,
        thresholds=DEFAULTS,
    ),
)
CAPABILITIES = NodeSystemCapabilities(
    actions=(NodeSystemAction.RESTART_PROCESS,),
    supports_node_capacity=True,
    supports_discord_settings=True,
    supports_node_font_sources=True,
    supports_app_installer_settings=True,
)
LOG = NodeSystemLogEntry("_machine/System.jsonl", 512, NOW)
SCHEDULE = NodeRestartScheduleEntry(
    RestartTarget.BOT, True, 3077, NOW, None, NOW + 3077 * 60, None
)
SCHEDULES = NodeRestartScheduleState("erin", (SCHEDULE,))


def test_telemetry_preserves_resource_point_deficits() -> None:
    monitoring = NodeApiService().system_monitoring
    manager = Mock()
    manager.admission_summary.return_value = AppAdmissionSummary(
        capacity=config.NodeCapacityProfile(
            cpu_points_total=8, ram_points_total=24, ram_points_reserved=2
        ),
        usage=config.ResourcePointSet(cpu_points=8, ram_points=23),
        running=(),
        blocked_ids=(),
    )
    monitoring.set_manager(manager)
    summary = monitoring.build_summary()
    assert summary.cpu_points_available == 0
    assert summary.ram_points_available == -1
    assert (
        NodeSystemSummary.from_mapping(summary.to_mapping()).ram_points_available == -1
    )


def test_history_compacts_during_storage_outages() -> None:
    monitoring = NodeApiService().system_monitoring
    assert STATE.system_summary
    minute = int(time.time()) // 60 * 60
    for age in (90000, 7200, 7190, 60):
        monitoring._record_sample(
            replace(STATE.system_summary, captured_at_epoch_seconds=minute - age)
        )
    monitoring.flush_history(force=True)
    history = monitoring.build_history()
    assert [
        (s.captured_at_epoch_seconds, s.interval_seconds) for s in history.samples
    ] == [
        (minute - 7190, 60),
        (minute - 60, 10),
    ]


def test_history_compaction_and_node_storage(tmp_path: Path) -> None:
    samples = tuple(NodeSystemSample(t, t % 60, None, 90) for t in range(0, 90001, 10))
    compacted = compact_history(samples, now=90000, retention=86400)
    assert len(compacted) == 18 * 12 + 5 * 60 + 361
    assert compacted[0] == NodeSystemSample(3890, 25, None, 90, 300)
    assert compacted[-362].interval_seconds == 60
    assert compacted[-1] == samples[-1]
    assert compact_history(compacted, now=90000, retention=86400) == compacted
    monitor = NodeApiService().system_monitoring
    monitor.open_storage(tmp_path)
    changes = NodeThresholds(
        cpu=UsageThreshold(warning=50, critical=80),
        ram=DEFAULTS.ram,
        storage=DEFAULTS.storage,
    )
    monitor.save_thresholds(changes)
    assert STATE.system_summary
    monitor._record_sample(STATE.system_summary)
    monitor.flush_history(force=True)
    restored = NodeApiService().system_monitoring
    restored.open_storage(tmp_path)
    assert restored.build_history() == monitor.build_history()
    assert restored.build_history().samples == (
        NodeSystemSample.from_summary(STATE.system_summary),
    )
    assert restored._thresholds == changes
    assert (
        NodeSystemSummary.from_mapping(STATE.system_summary.to_mapping())
        == STATE.system_summary
    )
    assert (
        NodeSystemHistory.from_mapping(restored.build_history().to_mapping())
        == restored.build_history()
    )


class Monitor:
    level = Power_Level.root
    state = STATE

    def __init__(self) -> None:
        self.listeners: list[Callable[[RemoteNodeMonitorSnapshot], None]] = []

    def viewer(self, *, request: Request, required_level: Power_Level) -> ModWebUser:
        if not request.headers.get("x-test-auth"):
            raise HTTPException(401)
        if self.level < required_level:
            raise HTTPException(403)
        return ModWebUser(42, "Finch", None, None)

    def subscribe(
        self, *, on_update: Callable[[RemoteNodeMonitorSnapshot], None], **_: object
    ) -> Callable[[], None]:
        self.listeners.append(on_update)
        return lambda: self.listeners.remove(on_update)

    def set_online(self, online: bool) -> None:
        self.state = replace(
            STATE,
            availability=HomeAvailability.ONLINE
            if online
            else HomeAvailability.OFFLINE,
        )
        for listener in tuple(self.listeners):
            listener(self.state)


@pytest.fixture
def monitor(home: tuple[TestClient, ModWebService]) -> Iterator[Monitor]:
    _, service = home
    state = Monitor()

    def echo_payload(*, json_payload: object, **_: object) -> object:
        return json_payload

    history = replace(
        NodeSystemHistory.empty(),
        samples=tuple(
            NodeSystemSample(NOW - 10 * i, 10 + i % 23, 20 + i % 10, 60)
            for i in range(360, 0, -1)
        ),
    )
    patches = (
        patch.object(service, "_require_http_user", side_effect=state.viewer),
        patch.object(
            service._backend, "user_settings_for", return_value=ModWebUserSettings()
        ),
        patch.object(service, "_user_level", side_effect=lambda _: state.level),
        patch.object(service, "_node_is_portal", return_value=False),
        patch.object(
            service,
            "_remote_node_monitor_snapshot",
            side_effect=lambda **_: state.state,
        ),
        patch.object(
            service, "_subscribe_remote_node_monitor", side_effect=state.subscribe
        ),
        patch.object(
            service, "_remote_node_system_capabilities_async", return_value=CAPABILITIES
        ),
        patch.object(
            service, "_remote_node_system_history_async", return_value=history
        ),
        patch.object(
            service,
            "_remote_node_system_summary_async",
            return_value=STATE.system_summary,
        ),
        patch.object(
            service,
            "_remote_restart_state_async",
            return_value=NodeRestartState(
                "erin", NodeRestartRecord(NOW, RestartKind.EXTERNAL)
            ),
        ),
        patch.object(
            service,
            "_remote_restart_schedules_async",
            return_value=SCHEDULES,
        ),
        patch.object(
            service,
            "_node_capacity",
            return_value=config.NodeCapacityProfile(
                cpu_points_total=12, ram_points_total=24
            ),
        ),
        patch.object(
            service, "_node_font_sources", return_value=config.NodeFontSourceSettings()
        ),
        patch.object(
            service,
            "_node_disk_settings",
            return_value=NodeDiskManagementState(
                "erin",
                (NodeDiskEntry("/", "Data", True, True, False, True),),
                config.PersistedDiskPreferences(),
            ),
        ),
        patch.object(
            service,
            "_app_installer_settings",
            return_value=NodeAppInstallerSettingsState(
                "erin",
                config.AppInstallerSettings(),
                (NodeAppInstallScopeOption("minecraft", "Minecraft"),),
            ),
        ),
        patch.object(
            service, "_discord_settings", return_value=config.DiscordSettings()
        ),
        patch.object(
            service,
            "_remote_node_system_log_catalog_async",
            return_value=NodeSystemLogCatalog(
                "erin", (LOG, NodeSystemLogEntry("_user/System.log", 100, NOW))
            ),
        ),
        patch.object(
            service,
            "_remote_node_system_log_tail_async",
            return_value=NodeSystemLogTail(
                "erin", LOG, ('{"level":"warn","message":"Check storage"}',), False
            ),
        ),
        patch.object(
            service,
            "_remote_update_restart_schedule_async",
            return_value=SCHEDULES,
        ),
        patch.object(
            service,
            "_remote_json_async",
            side_effect=echo_payload,
        ),
    )
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        yield state


def test_monitor_roles_validation_and_stale_writes(
    home: tuple[TestClient, ModWebService], monitor: Monitor
) -> None:
    client, service = home
    assert client.get(API + "/config").status_code == 401
    client.headers["x-test-auth"] = "yes"
    monitor.level = Power_Level.visitor
    assert client.get(NODE.url).status_code == 200
    visitor = client.get(API + "/config").json()
    assert visitor["snapshot"]["hardware"] is None
    assert visitor["snapshot"]["sample"]["cpu_percent"] == 10
    assert client.get(API + "/history").status_code == 200
    for url in (
        "/restarts",
        "/capabilities",
        "/logs",
        "/settings/fonts",
    ):
        assert client.get(API + url).status_code == 403
    monitor.level = Power_Level.sudo
    assert client.get(API + "/config").json()["snapshot"]["hardware"]["cores"] == [
        5,
        15,
    ]
    assert client.get(API + "/restarts").status_code == 200
    assert client.get(API + "/operations/install-42").status_code == 404
    payload = {"section": "thresholds", "values": DEFAULTS.model_dump()}
    assert client.put(API + "/settings", json=payload).status_code == 403
    monitor.level = Power_Level.root
    assert (
        client.put(
            API + "/settings", json=payload, headers={"origin": "https://other.example"}
        ).status_code
        == 403
    )
    assert client.put(API + "/settings", json=payload).json()["draft"] == payload
    invalid = DEFAULTS.model_dump()
    invalid["cpu"]["warning"] = 90
    assert (
        client.put(
            API + "/settings", json={"section": "thresholds", "values": invalid}
        ).status_code
        == 422
    )
    monitor.set_online(False)
    assert (
        client.get(API + "/config").json()["snapshot"]["sample"][
            "captured_at_epoch_seconds"
        ]
        == NOW
    )
    with patch.object(service, "_remote_json_async") as remote:
        assert client.put(API + "/settings", json=payload).status_code == 503
        remote.assert_not_called()


@pytest.mark.parametrize("portal", [True, False])
def test_local_monitor_uses_the_matching_ping_endpoint(
    home: tuple[TestClient, ModWebService], monitor: Monitor, portal: bool
) -> None:
    client, service = home
    node = replace(NODE, is_current=True, latency_probe_url="/api/node/ping")
    with (
        patch.object(service, "_node_links", return_value=(node,)),
        patch.object(service, "_node_is_portal", return_value=portal),
        patch.object(service._node_api.system_monitoring, "build_summary", return_value=STATE.system_summary),
    ):
        response = client.get(API + "/config", headers={"x-test-auth": "yes"})
    assert response.status_code == 200
    assert response.json()["probe_url"] == ("/mod-web/health" if portal else node.latency_probe_url)


def test_portal_streams_local_readings(
    home: tuple[TestClient, ModWebService], monitor: Monitor
) -> None:
    _, service = home
    request = Request(
        {"type": "http", "method": "GET", "headers": [(b"x-test-auth", b"yes")]}
    )
    unsubscribed = Mock()

    async def read_streams() -> None:
        access = service.monitor_access(request, "portal")
        async with aclosing(
            service.monitor_events(request, access)
        ) as events:
            event = await anext(events)
            snapshot = MonitorSnapshot.model_validate_json(event.split("data: ", 1)[1])
            assert snapshot.hardware and snapshot.hardware.cores == (5, 15)
            assert snapshot.hardware.cpu_points is None
            assert not monitor.listeners

    with (
        patch.object(service, "_node_links", return_value=(PORTAL, NODE)),
        patch.object(service, "_node_is_portal", return_value=True),
        patch.object(
            service._node_api.system_monitoring,
            "build_summary",
            return_value=STATE.system_summary,
        ),
        patch.object(
            service._node_api,
            "subscribe_local_node_state",
            return_value=lambda: unsubscribed("local"),
        ),
    ):
        asyncio.run(read_streams())
    unsubscribed.assert_called_once_with("local")


def test_monitor_stream_publishes_discord_state_without_latency_change(
    home: tuple[TestClient, ModWebService], monitor: Monitor
) -> None:
    _, service = home
    request = Request(
        {"type": "http", "method": "GET", "headers": [(b"x-test-auth", b"yes")]}
    )
    monitor.set_online(True)
    ready = PortalNodeLatencyProbe(10, 20, DiscordServiceState.READY)

    async def exercise() -> None:
        access = service.monitor_access(request, NODE.node_name)
        with (
            patch.object(
                service._node_api, "portal_node_latency_probes_async",
                return_value={NODE.node_name: ready},
            ) as probes,
            patch.object(service._node_api, "portal_latency_refresh_delay", return_value=0.01),
            patch("web_dash.monitoring.HOME_UPDATE_INTERVAL_SECONDS", 0),
        ):
            async with aclosing(service.monitor_events(request, access)) as stream:
                await anext(stream)
                for state in (DiscordServiceState.READY, DiscordServiceState.FAILED):
                    probes.return_value = {NODE.node_name: replace(ready, discord_service_state=state)}
                    event = await anext(stream)
                    snapshot = MonitorSnapshot.model_validate_json(event.split("data: ", 1)[1])
                    assert snapshot.hardware and snapshot.hardware.discord_state == state

    asyncio.run(asyncio.wait_for(exercise(), 2))
    assert not monitor.listeners


def test_node_history_and_threshold_permissions(tmp_path: Path) -> None:
    api = NodeApiService()
    api.system_monitoring.open_storage(tmp_path)
    assert STATE.system_summary
    api.system_monitoring._record_sample(STATE.system_summary)
    with patch.object(Access_Control, "reload"):
        api.set_acl(Access_Control())
    actor = NodeRequestContext(
        grant=None, actor_user_id=Access_Control.dev_bypass_user_id(Power_Level.sudo)
    )
    application = FastAPI()
    api.register_routes(application)
    with (
        patch.object(api.request_auth, "require_access", return_value=actor) as access,
        TestClient(application) as client,
    ):
        history = client.get("/api/node/system/history")
        assert history.status_code == 200
        assert history.json() == api.system_monitoring.build_history().to_mapping()
        assert access.call_args.kwargs["scopes"] == (NodeApiScope.APPS_READ,)
        response = client.post(
            "/api/node/system/thresholds", json=DEFAULTS.model_dump()
        )
        assert response.status_code == 403
        assert access.call_args.kwargs["scopes"] == (NodeApiScope.NODE_MANAGE,)
    assert not list(tmp_path.rglob("thresholds.json"))


def test_concurrent_editor_reads_share_one_capability_request(
    home: tuple[TestClient, ModWebService], monitor: Monitor
) -> None:
    _, service = home
    request = Request(
        {"type": "http", "method": "GET", "headers": [(b"x-test-auth", b"yes")]}
    )
    access = service.monitor_access(request, NODE.node_name)

    async def read() -> None:
        await asyncio.gather(
            service.monitor_editor(access, "fonts"),
            service.monitor_editor(access, "capacity"),
            service.monitor_editor(access, "installs"),
            service.monitor_editor(access, "disks"),
        )
        capabilities.assert_awaited_once_with(access.node, access.user)
        await service.monitor_editor(access, "fonts")
        assert capabilities.await_count == 2

    with patch.object(
        service, "_remote_node_system_capabilities_async", return_value=CAPABILITIES
    ) as capabilities:
        asyncio.run(read())


def test_editors_and_schedules(
    home: tuple[TestClient, ModWebService], monitor: Monitor
) -> None:
    client, service = home
    client.headers["x-test-auth"] = "yes"
    for section in ("fonts", "capacity", "disks", "installs", "thresholds", "discord"):
        assert (
            client.get(API + "/settings/" + section).json()["draft"]["section"]
            == section
        )
    monitor.level = Power_Level.sudo
    discord = client.get(API + "/settings/discord").json()["draft"]
    assert discord["fields"] == list(config.DiscordActivityField)
    with patch.object(service, "_update_discord_settings") as update:
        for invalid_fields in (["cpu", "cpu"], ["unknown"], "cpu, ram"):
            invalid = {**discord, "fields": invalid_fields}
            assert client.put(API + "/settings", json=invalid).status_code == 422
        update.assert_not_called()
        discord["fields"] = ["players", "cpu"]
        settings = config.DiscordSettings.model_validate(
            {"activity": {"fields": discord["fields"]}}
        )
        update.return_value = NodeDiscordSettingsMutationResult(
            "erin", "Saved", settings
        )
        assert client.put(API + "/settings", json=discord).json()["draft"] == discord
        assert update.await_args is not None
        assert update.await_args.kwargs["settings"] == settings
    discord["refresh_interval_seconds"] += 1
    assert client.put(API + "/settings", json=discord).status_code == 403
    assert client.get(API + "/settings/disks").status_code == 403
    assert len(client.get(API + "/logs").json()) == 1
    assert (
        client.get(API + "/log", params={"path": "_user/System.log"}).status_code == 404
    )
    assert (
        client.post(
            API + "/actions",
            json={
                "action": "reboot_host",
                "auto_restart_running_apps": False,
                "silent": False,
            },
        ).status_code
        == 422
    )
    plan = {"interval_minutes": 3077, "weekday": 0, "time": "15:12", "timezone": "UTC"}
    with patch.object(
        service, "_remote_update_restart_schedule_async", return_value=SCHEDULES
    ) as update:
        assert (
            client.post(
                API + "/schedules",
                json={"action": "save", "target": "bot", "plan": plan},
            ).status_code
            == 200
        )
        assert update.await_args is not None and update.await_args.args[2] == 3077
        assert (
            client.post(
                API + "/schedules", json={"action": "disable", "target": "bot"}
            ).status_code
            == 200
        )
        assert update.await_args.args[2:4] == (None, None)
        assert (
            client.post(
                API + "/schedules",
                json={"action": "skip", "target": "bot", "plan": plan},
            ).status_code
            == 422
        )
        assert (
            client.post(
                API + "/schedules",
                json={
                    "action": "save",
                    "target": "bot",
                    "plan": {**plan, "time": "25:99"},
                },
            ).status_code
            == 422
        )
        invalid = client.post(
            API + "/schedules",
            json={
                "action": "save",
                "target": "bot",
                "plan": {**plan, "timezone": "."},
            },
        )
        assert invalid.status_code == 422
        assert invalid.json()["detail"][0]["loc"] == ["timezone"]
        assert update.await_count == 2


browser_check = pytest.mark.skipif(
    not os.environ.get("YUKIBOT_HOME_BROWSER"), reason="Opt-in browser checks."
)


@browser_check
@pytest.mark.parametrize(("use_24_hour", "locale"), [(True, "en-US"), (False, "en-GB")])
def test_monitor_clock(
    home_server: tuple[str, ModWebService],
    monitor: Monitor,
    browser: Browser,
    use_24_hour: bool,
    locale: str,
) -> None:
    base, service = home_server
    anchor = int(datetime(2026, 1, 1, 14, 30, tzinfo=UTC).timestamp())
    schedule = replace(SCHEDULE, anchor_timestamp=anchor, next_restart_timestamp=anchor)
    settings = ModWebUserSettings(
        web_chat=ModWebChatSettings(use_24_hour_time=use_24_hour, date_format=DateFormat.YEAR_MONTH_DAY)
    )
    page = browser.new_page(
        extra_http_headers={"x-test-auth": "yes"}, locale=locale, timezone_id="UTC"
    )
    page.set_default_timeout(6000)
    try:
        with (
            patch.object(service._backend, "user_settings_for", return_value=settings),
            patch.object(
                service,
                "_remote_restart_schedules_async",
                return_value=replace(SCHEDULES, schedules=(schedule,)),
            ),
        ):
            page.goto(base + NODE.url)
            page.get_by_role("button", name="6h", exact=True).click()
            slider = page.get_by_role("slider")
            caption = page.locator(".legend time")
            expect(caption).to_contain_text("10s")
            ranges = page.locator(".chart .panel-actions").bounding_box()
            reading = caption.bounding_box()
            assert ranges and reading
            assert ranges["x"] == reading["x"] and ranges["width"] == reading["width"]
            slider.hover(position={"x": 10, "y": 40})
            expect(caption).to_contain_text("No data")
            assert caption.bounding_box() == reading
            page.set_viewport_size({"width": 320, "height": 800})
            page.get_by_role("tab", name="Restarts").click()
            expect(page.locator(".schedule-status").first).to_contain_text("2026-01-01")
            hour = page.get_by_label("Anchor hour")
            minute = page.get_by_label("Anchor minute")
            period = page.get_by_label("Anchor AM or PM")
            expect(hour.locator("option:checked")).to_have_text(
                "14" if use_24_hour else "2"
            )
            expect(minute).to_have_value("30")
            expect(period).to_have_count(0 if use_24_hour else 1)
            expect(page.locator(".zones time").first).to_contain_text(
                "14:30" if use_24_hour else "2:30 pm", ignore_case=True
            )
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            minute.select_option(label="07")
            hour.select_option(label="00" if use_24_hour else "12")
            if not use_24_hour:
                expect(period.locator("option:checked")).to_have_text("PM")
                period.select_option(label="AM")
                expect(hour.locator("option:checked")).to_have_text("12")
                expect(hour).to_have_value("0")
            with page.expect_request("**/schedules") as submission:
                page.get_by_role("button", name="Save", exact=True).click()
            body = submission.value.post_data
            assert body
            plan = ScheduleChange.model_validate_json(body).plan
            assert plan and plan.time == "00:07"
            expect(page.get_by_text("Saved", exact=True)).to_be_visible()
    finally:
        page.close()


@browser_check
def test_monitor_partial_load_and_refresh(
    home_server: tuple[str, ModWebService], monitor: Monitor, browser: Browser
) -> None:
    base, _ = home_server
    page = browser.new_page(
        extra_http_headers={"x-test-auth": "yes"},
        viewport={"width": 360, "height": 800},
    )
    try:
        for resource in ("history", "capabilities"):
            page.route(
                f"**{API}/{resource}",
                lambda route: route.fulfill(
                    status=503, json={"detail": "Node request failed."}
                ),
                times=1,
            )
        with (
            page.expect_response(f"**{API}/history"),
            page.expect_response(f"**{API}/capabilities"),
        ):
            page.goto(base + NODE.url)
        expect(page.get_by_text("Core 1", exact=True)).to_be_visible()
        expect(page.get_by_text("Loading history…")).to_have_count(0)
        notice = page.locator(".notification-stack article")
        expect(notice).to_have_count(1)
        expect(notice).to_contain_text("utilisation history")
        expect(notice).to_contain_text("node capabilities")
        expect(page.get_by_role("alert")).to_have_count(0)
        expect(page.locator("main")).not_to_contain_text("Node request failed.")
        page.get_by_role("tab", name="Logs").click()
        expect(notice).not_to_contain_text("utilisation history")
        expect(notice).to_contain_text("node capabilities")
        notice.get_by_role("button", name="Retry").click()
        expect(notice).to_have_count(0)
        with page.expect_response(f"**{API}/history"):
            page.get_by_role("tab", name="Overview").click()
        expect(page.get_by_role("heading", name="Utilisation history")).to_be_visible()
        expect(page.get_by_role("tab", name="Discord")).to_be_visible()
    finally:
        page.close()


@browser_check
def test_monitor_reconnect_uses_one_toast(
    home_server: tuple[str, ModWebService], monitor: Monitor, browser: Browser
) -> None:
    base, _ = home_server
    page = browser.new_page(extra_http_headers={"x-test-auth": "yes"})
    try:
        events = f"**{API}/events"
        page.route(events, lambda route: route.abort())
        page.goto(base + NODE.url)
        toast = page.locator(".notification-stack article")
        expect(toast).to_have_count(1)
        expect(toast).to_contain_text("Monitoring will reconnect automatically.")
        state = page.locator(".node-heading").get_by_role("status")
        expect(state).to_have_text("Connecting")
        expect(page.locator(".monitor > .notice")).to_have_count(0)
        page.unroute(events)
        toast.get_by_role("button", name="Retry").click()
        expect(state).to_have_text("Online")
        expect(toast).to_have_count(0)
    finally:
        page.close()


@browser_check
def test_monitor_browser(
    home_server: tuple[str, ModWebService],
    monitor: Monitor,
    browser: Browser,
    tmp_path: Path,
) -> None:
    base, service = home_server
    page = browser.new_page(extra_http_headers={"x-test-auth": "yes"})
    page.set_default_timeout(6000)
    avatar = (
        Path(__file__).resolve().parents[1]
        / "resources/artwork/avatars/user_avatar_fallback.png"
    )
    page.route("**/avatar.png", lambda route: route.fulfill(path=avatar))
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))

    def assert_node_header() -> None:
        assert_connected(
            page.locator(".site-header"),
            page.locator(".node-heading"),
            page.get_by_role("tablist"),
            page.locator(".usage-grid"),
            stacked=True,
        )
        assert page.locator(".node-id img").evaluate("""img => {
            const bounds = img.getBoundingClientRect();
            const row = img.parentElement.getBoundingClientRect();
            return bounds.left === row.left && bounds.top === row.top
                && bounds.bottom === row.bottom && getComputedStyle(img).borderRadius === '0px';
        }""")

    def form_offset(control: Locator) -> float:
        box = control.bounding_box()
        form = page.locator("form").filter(has=control).bounding_box()
        assert box and form
        return box["y"] - form["y"]

    try:
        page.goto(base + NODE.url)
        expect(page.get_by_text("Core 1", exact=True)).to_be_visible()
        expect(page.get_by_text("Utilisation history")).to_be_visible()
        expect(page.get_by_role("button", name="No starts blocked")).to_be_visible()
        warning = "RAM overcommitted by 1 point"
        trigger = page.get_by_role("button", name=warning)
        tooltip = page.get_by_role("tooltip").filter(has_text=warning)
        trigger.hover()
        expect(tooltip).to_be_visible()
        page.keyboard.press("Escape")
        expect(tooltip).to_be_hidden()
        assert_node_header()
        page.screenshot(path=tmp_path / "monitor.png", full_page=True)
        page.set_viewport_size({"width": 360, "height": 800})
        assert_node_header()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.get_by_role("button", name="6h", exact=True).click()
        slider = page.get_by_role("slider")
        slider.hover(position={"x": 10, "y": 40})
        expect(page.locator(".legend time")).to_contain_text("No data")
        assert "No data" in (slider.get_attribute("aria-valuetext") or "")
        expect(page.locator(".plot circle")).to_have_count(0)
        page.get_by_role("tab", name="Properties").click()
        field = page.get_by_label("CPU warning (%)")
        expect(field).to_have_value("75")
        expect(page.get_by_label("CPU points total")).to_have_value("12")
        expect(page.get_by_label("Label · /")).to_have_value("")
        expect(page.get_by_label("Minecraft")).to_be_checked()
        expect(page.get_by_label("Google Fonts", exact=False)).to_be_visible()
        page.screenshot(path=tmp_path / "properties.png", full_page=True)
        form = page.locator("form").filter(has=field)
        expect(form.get_by_role("button", name="Reset to defaults")).to_have_count(0)
        expect(form.get_by_text("Warning must be lower than critical")).to_have_count(
            0
        )
        save = form.get_by_role("button", name="Save", exact=True)
        critical = page.get_by_label("CPU critical (%)")
        assert field.evaluate("input => input.offsetTop") == critical.evaluate(
            "input => input.offsetTop"
        )
        cell = form.locator(".field-cell").filter(has=field)
        initial = cell.bounding_box()
        field.fill("95")
        ram = page.get_by_label("RAM critical (%)")
        ram.fill("60")
        save.click()
        expect(field).to_be_focused()
        expect(field).to_have_attribute("aria-invalid", "true")
        expect(ram).to_have_attribute("aria-invalid", "true")
        expect(form.get_by_role("alert")).to_have_count(2)
        hint = cell.get_by_role("alert")
        expect(hint).to_have_css("opacity", "1")
        expect(field).to_have_accessible_description(
            "Warning must be lower than critical"
        )
        invalid = cell.bounding_box()
        assert initial and invalid and invalid["height"] == initial["height"]
        assert hint.evaluate("""hint => {
            const box = hint.getBoundingClientRect();
            return box.top >= hint.parentElement.getBoundingClientRect().bottom &&
                box.left >= 0 && box.right <= innerWidth;
        }""")
        ram.focus()
        expect(hint).to_have_css("opacity", "0")
        field.hover()
        expect(hint).to_have_css("opacity", "1")
        ram.fill("90")
        field.fill("101")
        save.click()
        expect(field).to_be_focused()
        expect(form.get_by_role("alert")).to_have_count(1)
        field.fill("68")
        expect(form.get_by_role("alert")).to_have_count(0)
        state = page.locator(".node-heading").get_by_role("status")
        ping = page.locator(".node-heading .home-ping")
        expect(ping).to_be_visible()
        monitor.set_online(False)
        expect(state).to_have_text("Offline")
        expect(ping).to_have_count(0)
        expect(page.locator(".monitor > .notice")).to_have_count(0)
        expect(save).to_be_disabled()
        page.get_by_role("tab", name="Overview").click()
        expect(slider).to_be_visible()
        expect(page.get_by_role("button", name="6h", exact=True)).to_have_attribute(
            "aria-pressed", "true"
        )
        page.get_by_role("tab", name="Properties").click()
        expect(field).to_have_value("68")
        probe = PortalNodeLatencyProbe(NODE_LATENCY_WARNING_MS, None, None)
        with patch.object(
            service._node_api,
            "portal_node_latency_probes_async",
            return_value={NODE.node_name: probe},
        ):
            monitor.set_online(True)
            expect(state).to_have_text("Degraded")
            expect(ping).to_have_count(0)
            expect(page.locator(".monitor > .notice")).to_have_count(0)
            expect(save).to_be_enabled()
            monitor.set_online(False)
            expect(state).to_have_text("Offline")
        monitor.set_online(True)
        expect(state).to_have_text("Online")
        expect(ping).to_be_visible()
        expect(save).to_be_enabled()
        save.click()
        expect(page.get_by_text("Saved", exact=True)).to_be_visible()
        field.fill("60")
        form.get_by_role("button", name="Discard").click()
        expect(field).to_have_value("68")
        minecraft = page.get_by_label("Minecraft")
        choice = page.locator(".selection-row").filter(has=minecraft)
        installs = page.locator("form").filter(has=minecraft)
        status = installs.get_by_role("status")
        expect(choice.locator(".selection-check")).to_be_visible()
        choice_offset = form_offset(choice)
        choice.click()
        expect(status).to_have_text("Unsaved changes")
        assert form_offset(choice) == choice_offset
        expect(choice.locator(".selection-check")).to_be_hidden()
        installs.get_by_role("button", name="Save").click()
        expect(minecraft).to_be_focused()
        expect(installs.get_by_role("alert")).to_have_text(
            "Choose at least one allowed app"
        )
        minecraft.press("Space")
        expect(installs.get_by_role("alert")).to_have_count(0)
        expect(status).to_be_empty()
        assert form_offset(choice) == choice_offset
        page.get_by_role("tab", name="Overview").click()
        expect(page.get_by_role("button", name="6h", exact=True)).to_have_attribute(
            "aria-pressed", "true"
        )
        page.get_by_role("tab", name="Discord").click()
        expect(page.get_by_label("Refresh interval", exact=False)).to_be_enabled()
        preview = page.get_by_label("Activity preview", exact=True)
        expect(preview).to_contain_text("54(2) | 36!")
        expect(page.get_by_role("checkbox", name="RAM")).to_have_accessible_description(
            "System (Swap)"
        )
        expect(
            page.get_by_role("checkbox", name="App", exact=True)
        ).to_have_accessible_description("Instance Name alternates with Session Name")
        page.get_by_role("button", name="Move CPU up").click()
        page.get_by_label("Separator", exact=True).fill(" + ")
        page.get_by_label("Prefix", exact=True).fill("[")
        page.get_by_label("Suffix", exact=True).fill("]")
        expect(preview).to_contain_text("[36! + 54(2)")
        for option in config.DiscordActivityField:
            page.get_by_role("checkbox", name=option.label, exact=True).press("Space")
        page.get_by_label("Fallback text").fill("On standby")
        expect(preview).to_have_text("On standby")
        page.get_by_text("Count / Total", exact=True).click()
        expect(preview).to_have_text("[7/20]")
        page.get_by_role("button", name="Discard").click()
        expect(preview).to_contain_text("54(2) | 36!")
        page.get_by_role("tab", name="Logs").click()
        page.get_by_role("button", name="Load preview").click()
        expect(page.get_by_text("Check storage", exact=True)).to_be_visible()
        page.get_by_role("searchbox").fill("absent")
        expect(page.get_by_text("No matching events.")).to_be_visible()
        page.get_by_role("button", name="Clear filter").click()
        expect(page.get_by_text("Check storage", exact=True)).to_be_visible()
        page.route(f"**{API}/log?*", lambda route: route.abort(), times=1)
        page.get_by_role("button", name="Load preview").click()
        notice = page.locator(".notification-stack article")
        expect(notice).to_contain_text("log preview")
        expect(page.get_by_text("Check storage", exact=True)).to_have_count(0)
        with patch.object(
            service,
            "_remote_node_system_log_tail_async",
            return_value=NodeSystemLogTail("erin", LOG, (), False),
        ):
            notice.get_by_role("button", name="Retry").click()
            expect(page.get_by_text("This log is empty.")).to_be_visible()
            expect(notice).to_have_count(0)
        rotated = NodeSystemLogEntry("_machine/System.1.jsonl", 90, NOW)
        with patch.object(
            service,
            "_remote_node_system_log_catalog_async",
            return_value=NodeSystemLogCatalog("erin", (rotated,)),
        ):
            page.get_by_role("button", name="Refresh", exact=True).click()
            expect(page.get_by_text(rotated.relative_path)).to_be_visible()
        expect(page.get_by_text("This log is empty.")).to_have_count(0)
        expect(page.get_by_role("searchbox")).to_have_count(0)
        page.goto(base + NODE.url + "?tab=system")
        page.set_viewport_size({"width": 320, "height": 800})
        minutes = page.get_by_label("Minutes", exact=True)
        expect(minutes).to_have_value("17")
        minutes_offset = form_offset(minutes)
        minutes.fill("19")
        expect(page.get_by_text("Unsaved changes")).to_be_visible()
        assert form_offset(minutes) == minutes_offset
        monitor.set_online(False)
        expect(minutes).to_be_disabled()
        monitor.set_online(True)
        expect(minutes).to_be_enabled()
        expect(minutes).to_have_value("19")
        page.get_by_role("button", name="Discard").click()
        expect(minutes).to_have_value("17")
        assert form_offset(minutes) == minutes_offset
        expect(page.get_by_role("button", name="Skip next")).to_be_enabled()
        expect(page.locator(".panel-heading + .schedule-status")).to_contain_text(
            "Next restart"
        )
        expect(page.locator(".zones time")).to_have_count(4)
        expect(page.get_by_role("button", name="Save", exact=True)).to_be_disabled()
        minutes.fill("18")
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page.get_by_text("Saved", exact=True)).to_be_visible()
        assert form_offset(minutes) == minutes_offset
        disabled = replace(SCHEDULE, enabled=False, next_restart_timestamp=None)
        with patch.object(
            service,
            "_remote_update_restart_schedule_async",
            return_value=replace(SCHEDULES, schedules=(disabled,)),
        ):
            page.get_by_role("button", name="Disable", exact=True).click()
            expect(page.get_by_role("button", name="Enable schedule")).to_be_visible()
        expect(page.get_by_role("button", name="Save", exact=True)).to_have_count(0)
        disabled_offset = form_offset(minutes)
        minutes.fill("70")
        expect(page.get_by_text("Unsaved changes")).to_be_visible()
        assert form_offset(minutes) == disabled_offset
        page.get_by_role("button", name="Enable schedule").click()
        expect(minutes).to_be_focused()
        expect(minutes).to_have_attribute("aria-invalid", "true")
        minutes.fill("21")
        minutes.press("Enter")
        expect(page.locator(".schedule-status b")).to_have_text("Disabled")
        page.get_by_role("button", name="Enable schedule").click()
        expect(page.locator(".schedule-status b")).to_contain_text("Next restart")
        page.get_by_role("button", name="Restart process").click()
        page.get_by_role("button", name="Cancel").click()
        expect(page.get_by_role("tab", name="Operations")).to_have_count(0)
        monitor.level = Power_Level.visitor
        monitor.set_online(False)
        expect(page.get_by_text("Access changed.", exact=False)).to_be_visible()
        monitor.set_online(True)
        page.goto(base + NODE.url + "?tab=logs")
        expect(page.get_by_text("Utilisation history")).to_be_visible()
        expect(page.get_by_role("button", name="1h", exact=True)).to_have_attribute(
            "aria-pressed", "true"
        )
        expect(page.get_by_role("tab")).to_have_count(0)
        assert_connected(page.locator(".node-heading"), page.locator(".usage-grid"), stacked=True)
        expect(page.get_by_text("Core 1")).to_have_count(0)
        assert not errors
    finally:
        page.close()
