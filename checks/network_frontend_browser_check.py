"""Opt-in UI checks against Vite: set YUKIBOT_FRONTEND_URL to its preview URL."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest

from checks.browser_layout import assert_connected, assert_flush_toggle, background_colour, error_toast
from checks.browser_layout import browser as browser
from node_api.route_contracts import BANDWIDTH_COOLDOWN_HEADER
from user_preferences import ModWebUserPlateAction
from web_api.browser import BrowserDeployment, BrowserIdentity, BrowserUtilityLink
from web_api.network_models import (
    NETWORK_LIMITS,
    NetworkAppList,
    NetworkBandwidthEndpoint,
    NetworkBandwidthGrant,
    NetworkBandwidthTest,
    NetworkConfiguration,
    NetworkContext,
    NetworkMarker,
    NetworkMonitoredApp,
    NetworkNodeContext,
    NetworkPortalBatch,
    NetworkPortalProbe,
    NetworkReport,
    NetworkReportInput,
    NetworkReportList,
    NetworkReportSummary,
    NetworkTarget,
    ProbeResourceTiming,
    RecordedContext,
    SuccessfulProbe,
)

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Page, Route


def _mock_network(page: Page, handler: Callable[[Route], None]) -> None:
    """The standalone fixture serves diagnostics without an account transfer stream."""
    page.route("**/api/**", handler)
    page.route("**/api/transfers", lambda route: route.fulfill(status=404))


@pytest.mark.skipif(
    not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check"
)
@pytest.mark.parametrize("width", [320, 360, 390, 601, 768, 1920])
def test_responsive_workspace_preserves_recording_and_inspection(browser: Browser, width: int) -> None:
    from playwright.sync_api import expect

    targets = [
        NetworkTarget(
            id=name.lower(), label=name, url=f"/api/probe/{name.lower()}", kind="portal" if name == "Portal" else "node"
        )
        for name in ("Portal", "Yuki", "Erin")
    ]
    identity = BrowserIdentity(
        user_id="preview-user",
        display_name="User_" + "x" * 64 if width == 320 else "APasz",
        is_admin=True,
        avatar_uri="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='36' height='36'%3E%3Cpath fill='%23362658' d='M0 0h36v36H0z'/%3E%3C/svg%3E",
        level_label="Root",
        level_tone="red",
        utilities=(
            BrowserUtilityLink(
                label="Unit converter", href="/mod-web/settings?utility=unit_converter",
                dialog=ModWebUserPlateAction.UNIT_CONVERTER,
            ),
        ),
    )
    configuration = NetworkConfiguration(
        identity=identity,
        deployment=BrowserDeployment(revision="abcdef1"),
        targets=targets,
        bandwidth_target_ids=["yuki", "erin"],
        limits=NETWORK_LIMITS,
    )
    started_at = 1800000000000
    clock_offset = 300000
    portal_start = started_at + clock_offset
    snapshot = NetworkContext(
        observed_at_ms=portal_start,
        nodes=[
            NetworkNodeContext(
                target_id=target.id,
                availability="online",
                captured_at_ms=portal_start,
                cpu_percent=3,
                ram_percent=23,
                portal_latency_ms=3,
                portal_probe_captured_at_ms=portal_start,
            )
            for target in targets
        ],
    )
    monitored_app = (
        NetworkMonitoredApp(
            target_id="erin",
            node_label="Erin",
            app_name="long-name-app",
            label="Long game name " + "x" * 200,
        )
        if width <= 360
        else None
    )
    sample_count = 5000 if width == 1920 else 101
    measured = ProbeResourceTiming(first_byte_ms=36, connect_ms=2, after_response_ms=3)
    recording = NetworkReportInput(
        id=uuid4(),
        title="Game connection check",
        started_at_ms=started_at,
        duration_ms=200000,
        targets=targets,
        probes=[
            SuccessfulProbe(
                target_id=target.id,
                offset_ms=index * (200000 // (sample_count - 1)),
                hidden=False,
                browser_delay_ms=0,
                status="ok",
                rtt_ms=85.0 + target_index * 10 + (index % 7) * 0.5,
                resource=measured if target.id == "yuki" else None,
            )
            for index in range(sample_count)
            for target_index, target in enumerate(targets)
        ],
        contexts=[RecordedContext(offset_ms=0, snapshot=snapshot)],
        portal_clock_offset_ms=clock_offset,
        portal_probes=[
            NetworkPortalProbe(target_id=target.id, captured_at_ms=portal_start + 100000, latency_ms=7)
            for target in targets if target.kind == "node"
        ],
        markers=[NetworkMarker(offset_ms=60000, label="Interaction delayed")],
        monitored_app=monitored_app,
    )

    def report_for(value: NetworkReportInput) -> NetworkReport:
        return NetworkReport(
            summary=NetworkReportSummary(
                id=value.id,
                owner_id=identity.user_id,
                owner_name=identity.display_name,
                saved_at_ms=started_at,
                started_at_ms=value.started_at_ms,
                duration_ms=value.duration_ms,
                title=value.title,
                probe_count=len(value.probes),
            ),
            recording=value,
        )

    reports = {str(recording.id): report_for(recording)}
    other = recording.model_copy(
        update={"id": uuid4(), "title": "Earlier session", "started_at_ms": started_at - 60_000}
    )
    reports[str(other.id)] = report_for(other)
    app_list = NetworkAppList(
        apps=[monitored_app] if monitored_app else [], unavailable_nodes=[]
    )
    hold_app_refresh = False
    pending_app_refreshes: list[Route] = []

    def api_route(route: Route) -> None:
        path = urlsplit(route.request.url).path
        if path == "/api/network/config":
            body = configuration.model_dump_json()
        elif path == "/api/network/apps":
            if hold_app_refresh:
                pending_app_refreshes.append(route)
                return
            body = app_list.model_dump_json()
        elif path == "/api/network/context":
            body = snapshot.model_dump_json()
        elif path == "/api/network/latency":
            body = NetworkPortalBatch(
                received_at_ms=portal_start, sent_at_ms=portal_start,
                probes=[NetworkPortalProbe(target_id="erin", captured_at_ms=portal_start, latency_ms=9)],
            ).model_dump_json()
        elif path == "/api/network/reports":
            if route.request.method == "POST":
                saved = report_for(
                    NetworkReportInput.model_validate_json(
                        route.request.post_data or ""
                    )
                )
                reports[str(saved.summary.id)] = saved
                body = saved.model_dump_json()
            else:
                body = NetworkReportList(
                    reports=[report.summary for report in reports.values()]
                ).model_dump_json()
        elif path.startswith("/api/network/reports/"):
            body = reports[path.rsplit("/", 1)[1]].model_dump_json()
        elif path.startswith("/api/probe/"):
            route.fulfill(status=204)
            return
        else:
            raise AssertionError(
                f"Unexpected API request: {route.request.method} {path}"
            )
        route.fulfill(content_type="application/json", body=body)

    with browser.new_page(
        viewport={"width": width, "height": 1080}, has_touch=width < 768
    ) as page:
        def screenshot(state: str) -> None:
            if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
                Path(directory).mkdir(parents=True, exist_ok=True)
                page.screenshot(
                    path=str(Path(directory) / f"network-{state}-{width}.png"),
                    full_page=True,
                )
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        _mock_network(page, api_route)
        if width == 320:
            page.route("**/api/network/apps", lambda route: route.fulfill(status=503), times=1)
        page.goto(os.environ["YUKIBOT_FRONTEND_URL"])
        expect(
            page.get_by_role("heading", name="Ready when you are")
        ).to_be_visible()
        page.clock.install()
        expect(page.get_by_role("link", name="Yukibot", exact=True)).to_have_attribute("href", "/mod-web")
        expect(page.get_by_role("link", name="Home", exact=True)).to_have_count(0)
        account = page.get_by_role("button", name="Account · Root", exact=True)
        expect(account).to_have_accessible_description(identity.display_name)
        expect(
            page.get_by_role("heading", name="Network", exact=True, level=1)
        ).to_be_visible()
        expect(page.get_by_role("contentinfo", name="Deployment")).to_have_count(0)
        assert_connected(
            page.locator(".site-header"),
            page.locator(".network-toolbar"),
            page.get_by_role("tablist"),
            page.get_by_role("region", name="Recording controls"),
            stacked=True,
        )
        expect(page.get_by_text("Root", exact=True)).to_be_visible()
        expect(account.locator("img")).to_be_visible()
        page.get_by_label("Utilities", exact=True).click()
        expect(page.get_by_role("link", name="Unit converter")).to_have_attribute(
            "href", "/mod-web/settings?utility=unit_converter"
        )
        expect(page.get_by_role("link", name="Unit converter")).to_have_attribute(
            "aria-haspopup", "dialog"
        )
        page.keyboard.press("Escape")
        expect(page.get_by_role("link", name="Unit converter")).not_to_be_visible()
        screenshot("empty")
        if monitored_app is None:
            empty_apps = page.get_by_text("No running apps.", exact=True)
            expect(empty_apps).to_be_visible()
            controls = page.locator(".session-controls")
            def controls_top() -> float:
                bounds = controls.bounding_box()
                assert bounds is not None
                return bounds["y"]
            initial_top = controls_top()
            hold_app_refresh = True
            with page.expect_request("**/api/network/apps"):
                page.clock.fast_forward(10000)
            expect(empty_apps).to_be_visible()
            assert controls_top() == initial_top
            assert len(pending_app_refreshes) == 1
            hold_app_refresh = False
            pending_app_refreshes.pop().fulfill(
                content_type="application/json", body=app_list.model_dump_json()
            )
            expect(empty_apps).to_be_visible()
            assert controls_top() == initial_top
        recording_tab = page.get_by_role("tab", name="Recording", exact=True)
        speed_tab = page.get_by_role("tab", name="Speed test", exact=True)
        sessions_tab = page.get_by_role("tab", name="Saved sessions", exact=False)
        destinations = page.get_by_role("group", name="Destinations", exact=True)
        portal = destinations.get_by_role("checkbox", name="Portal", exact=True)
        speed_cell = page.locator(".session-controls .latch")
        include_speed = speed_cell.get_by_role("checkbox", name="Speed test at start", exact=True)
        assert_flush_toggle(speed_cell, checked=False)
        surface = background_colour(speed_cell)
        original_bounds = speed_cell.bounding_box()
        assert original_bounds is not None
        include_speed.focus()
        include_speed.press("Space")
        assert_flush_toggle(speed_cell, checked=True)
        expect(speed_cell).to_have_css("background-color", surface)
        checked_bounds = speed_cell.bounding_box()
        assert checked_bounds is not None
        assert (checked_bounds["width"], checked_bounds["height"]) == pytest.approx(
            (original_bounds["width"], original_bounds["height"]), abs=0.1
        )
        include_speed.press("Space")
        expect(include_speed).not_to_be_checked()
        expect(portal).to_be_checked()
        portal.focus()
        portal.press("Space")
        expect(portal).not_to_be_checked()
        recording_tab.focus()
        page.keyboard.press("ArrowRight")
        expect(speed_tab).to_be_focused()
        expect(page.get_by_role("button", name="Run speed test")).to_be_visible()
        screenshot("speed")
        recording_tab.click()
        expect(portal).not_to_be_checked()
        portal.focus()
        portal.press("Space")
        expect(portal).to_be_checked()
        if width == 320:
            expect(page.get_by_role("region", name="Notifications").get_by_role("article")).to_contain_text("App list unavailable")
        page.get_by_role("button", name="Start recording", exact=True).click()
        expect(
            page.get_by_role("button", name="Stop recording", exact=True)
        ).to_be_visible()
        expect(portal).to_be_disabled()
        expect(page.locator(".context-card").filter(has_text="Erin")).to_contain_text("9 ms")
        speed_tab.click()
        expect(page.locator(".session-status")).to_contain_text("Recording")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.get_by_role("button", name="View recording", exact=True).click()
        expect(recording_tab).to_have_attribute("aria-selected", "true")
        if width == 320:
            toast = page.get_by_role("region", name="Notifications").get_by_role("article")
            toast.get_by_role("button", name="Retry", exact=True).click()
            expect(toast).to_have_count(0)
        expand_button = page.get_by_role(
            "button", name="Expand connection timeline", exact=True
        )
        expand_button.scroll_into_view_if_needed()
        before_expansion = page.evaluate("window.scrollY")
        expand_button.click()
        live_dialog = page.get_by_role("dialog", name="Connection timeline")
        assert live_dialog.evaluate("element => element.getBoundingClientRect().top") == pytest.approx(
            min(24, max(12, width * 0.03)), abs=1
        )
        page.wait_for_function(
            "document.querySelectorAll('dialog .timeline circle').length >= 3"
        )
        page.clock.fast_forward(2500)
        page.wait_for_function(
            "document.querySelectorAll('dialog .timeline circle').length >= 6"
        )
        live_dialog.get_by_role(
            "button", name="Close expanded connection timeline", exact=True
        ).click()
        expect(live_dialog).not_to_be_visible()
        assert abs(page.evaluate("window.scrollY") - before_expansion) <= 1
        speed_tab.click()
        sessions_tab.click()
        expect(
            page.get_by_role("button", name="Open", exact=True).first
        ).to_be_disabled()
        screenshot("sessions")
        recording_tab.click()
        page.get_by_label("Event description").fill("Player action delayed")
        page.get_by_role("button", name="Mark event", exact=True).click()
        page.get_by_role("button", name="Stop recording", exact=True).click()
        expect(
            page.get_by_role("button", name="Player action delayed", exact=False)
        ).to_be_visible()
        sessions_tab.click()
        page.get_by_role("button", name="Open", exact=True).first.click()
        expect(recording_tab).to_have_attribute("aria-selected", "true")
        expect(page.get_by_role("tabpanel")).to_be_focused()
        expect(page.get_by_role("textbox", name="Session name")).to_have_value(
            "Game connection check"
        )
        expect(page.locator(".chart-marker")).to_have_count(1)
        overlay = page.get_by_role("checkbox", name="Portal → node", exact=True)
        expect(overlay).to_be_checked()
        expect(page.locator(".portal-sample")).to_have_count(4)
        overlay.uncheck()
        expect(page.locator(".portal-sample")).to_have_count(0)
        overlay.check()
        erin = page.locator(".context-card").filter(has_text="Erin")
        expect(erin).to_contain_text("7 ms · stale")
        disclosures = page.locator(".individual-probes")
        expect(disclosures.locator("tbody tr")).to_have_count(0)
        disclosures.locator("summary").click()
        expect(disclosures.locator("tbody tr")).to_have_count(100)
        expect(disclosures.locator("tbody tr").nth(1)).to_contain_text("36 ms to first byte")
        slider = page.get_by_role("slider", name="Inspect timeline")
        slider.focus()
        slider.press("Home")
        expect(erin).not_to_contain_text("7 ms")
        expect(erin).to_contain_text("3 ms")
        expect(
            page.get_by_role("button", name="Latest", exact=True)
        ).to_be_enabled()
        expand_button.scroll_into_view_if_needed()
        before_expansion = page.evaluate("window.scrollY")
        expand_button.click()
        dialog = page.get_by_role("dialog", name="Connection timeline")
        expect(dialog).to_be_visible()
        expect(dialog.get_by_role("slider", name="Inspect timeline")).to_have_value(
            "0"
        )
        scroll_position = page.evaluate("window.scrollY")
        page.mouse.move(0, 0)
        page.mouse.wheel(0, 500)
        assert page.evaluate("window.scrollY") == scroll_position
        expect(dialog.locator(".individual-probes")).to_have_attribute("open", "")
        top = dialog.evaluate("element => element.getBoundingClientRect().top")
        for _ in range(2):
            dialog.locator(".individual-probes > summary").click()
            assert dialog.evaluate("element => element.getBoundingClientRect().top") == pytest.approx(top, abs=1)
        screenshot("expanded")
        dialog.get_by_role("combobox").select_option("erin")
        expect(dialog.locator(".portal-sample")).to_have_count(2)
        expect(dialog.get_by_role("table", name="Browser to endpoint HTTP measurements").locator("tbody tr")).to_have_count(1)
        expect(dialog.locator(".chart-legend")).to_contain_text("Erin")
        expect(dialog.locator(".chart-legend")).not_to_contain_text("Yuki")
        dialog.get_by_role("button", name="Latest", exact=True).click()
        dialog.get_by_role("slider", name="Inspect timeline").press("Home")
        if width == 320:
            page.mouse.click(2, 2)
        else:
            page.keyboard.press("Escape")
        expect(dialog).not_to_be_visible()
        expect(
            page.get_by_role(
                "button", name="Expand connection timeline", exact=True
            )
        ).to_be_focused()
        assert abs(page.evaluate("window.scrollY") - before_expansion) <= 1
        expect(slider).to_have_value("0")
        expect(disclosures).to_have_attribute("open", "")
        disclosures.locator("summary").click()
        expect(disclosures.locator("tbody tr")).to_have_count(0)
        page.get_by_role(
            "combobox", name="Destination", exact=True
        ).first.select_option("")
        page.get_by_role("button", name="Latest", exact=True).click()
        expect(
            page.get_by_role("button", name="Latest", exact=True)
        ).to_be_disabled()
        sessions_tab.click()
        page.get_by_role("button", name="Compare", exact=True).last.click()
        expect(recording_tab).to_have_attribute("aria-selected", "true")
        expect(
            page.get_by_text("aligned by clock time", exact=False)
        ).to_be_visible()
        expect(page.locator(".chart-marker")).to_have_count(2)
        expect(page.locator(".portal-sample")).to_have_count(8)
        slider.press("Home")
        expect(slider).to_have_value("0")
        page.get_by_role("button", name="Remove", exact=True).click()
        expect(page.get_by_role("button", name="Latest", exact=True)).to_be_disabled()
        expect(slider).to_have_attribute("aria-valuetext", "Latest sample")
        expect(erin).to_contain_text("7 ms · stale")
        page.get_by_role("textbox", name="Session notes").fill(
            "Session notes survive switching workspaces."
        )
        speed_tab.click()
        recording_tab.click()
        expect(page.get_by_role("textbox", name="Session notes")).to_have_value(
            "Session notes survive switching workspaces."
        )
        page.get_by_role("button", name="Save report", exact=True).click()
        expect(
            page.get_by_role("button", name="Saved", exact=True)
        ).to_be_disabled()
        slider.focus()
        slider.press("Home")
        page.get_by_role("textbox", name="Session notes").fill(
            "Keep this unsaved draft."
        )
        sessions_tab.click()
        page.get_by_role("button", name="Open", exact=True).last.click()
        page.clock.fast_forward(600)
        draft_json = page.evaluate(
            """async (userId) => {
                const database = await new Promise((resolve, reject) => {
                    const request = indexedDB.open('yukibot-network-diagnostics', 1);
                    request.onsuccess = () => resolve(request.result);
                    request.onerror = () => reject(request.error);
                });
                try {
                    return await new Promise((resolve, reject) => {
                        const request = database.transaction('drafts').objectStore('drafts').get(userId);
                        request.onsuccess = () => resolve(JSON.stringify(request.result));
                        request.onerror = () => reject(request.error);
                    });
                } finally { database.close(); }
            }""",
            identity.user_id,
        )
        draft = NetworkReportInput.model_validate_json(draft_json)
        assert draft.id == recording.id
        assert draft.notes == "Keep this unsaved draft."
        page.get_by_role("textbox", name="Session notes").fill(
            "Notes for the earlier session."
        )
        page.get_by_role("button", name="New recording", exact=True).click()
        expect(page.get_by_role("textbox", name="Session notes")).to_have_value("")
        page.get_by_role("button", name="Stop recording", exact=True).click()
        page.mouse.move(0, 0)
        sessions_tab.click()
        page.get_by_role("button", name="Open", exact=True).first.click()
        plot = page.locator(".timeline")
        plot.scroll_into_view_if_needed()
        plot.locator("circle").last.hover()
        last_probe = recording.probes[-1]
        assert isinstance(last_probe, SuccessfulProbe)
        expect(page.get_by_role("tooltip")).to_have_text(f"Erin · {int(last_probe.rtt_ms + 0.5)} ms total")
        page.keyboard.press("Escape")
        plot_box = plot.bounding_box()
        assert plot_box is not None
        page.mouse.move(plot_box["x"] + plot_box["width"] * 0.5, plot_box["y"] + 80)
        expect(
            page.get_by_role("button", name="Latest", exact=True)
        ).to_be_enabled()
        screenshot("recording")
        assert page.evaluate(
            "document.documentElement.scrollWidth <= innerWidth"
        ), page.evaluate(
            """() => Array.from(document.querySelectorAll('body *')).map(e => ({tag:e.tagName, cls:e.className, right:e.getBoundingClientRect().right, width:e.getBoundingClientRect().width})).filter(e=>e.right>innerWidth)"""
        )
        if width == 1920:
            assert (
                page.locator(".app-shell").evaluate(
                    "element => element.getBoundingClientRect().width"
                )
                == 1280
            )
        assert page.locator(".timeline").evaluate(
            "element => element.getBoundingClientRect().width <= element.parentElement.clientWidth"
        )
        assert errors == []
        if width == 320:
            destination = urlsplit(page.url).path
            page.evaluate("""() => {
                    const transaction = IDBDatabase.prototype.transaction;
                    window.blockDraftWrites = true;
                    IDBDatabase.prototype.transaction = function (...args) {
                        if (window.blockDraftWrites && args[1] === 'readwrite')
                            throw new DOMException('Storage temporarily unavailable', 'InvalidStateError');
                        return transaction.apply(this, args);
                    };
                }""")
            page.get_by_role('textbox', name='Session notes').fill('Preserved before the sign-in redirect.')
            sessions_tab.click()
            page.route('**/api/network/reports', lambda route: route.fulfill(status=401, json={'detail': 'Session expired.'}))
            page.route('**/auth/signin?*', lambda route: route.fulfill(content_type='text/html', body='<h1>Sign in</h1>'))
            page.get_by_role('button', name='Refresh', exact=True).click()
            toast = page.get_by_role("region", name="Notifications").get_by_role("article")
            expect(toast).to_contain_text("before signing in")
            recording_tab.click()
            page.get_by_role("textbox", name="Session notes").fill("Preserved after storage recovery.")
            page.clock.fast_forward(600)
            expect(toast).to_have_count(1)
            expect(toast).to_contain_text("before signing in")
            page.evaluate("window.blockDraftWrites = false")
            toast.get_by_role("button", name="Retry", exact=True).click()
            page.wait_for_url('**/auth/signin?*')
            assert parse_qs(urlsplit(page.url).query)['next_path'] == [destination]
            page.unroute('**/api/network/reports')
            page.goto(os.environ['YUKIBOT_FRONTEND_URL'])
            expect(page.get_by_role('textbox', name='Session notes')).to_have_value('Preserved after storage recovery.')
            assert errors == []


@pytest.mark.skipif(
    not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check"
)
@pytest.mark.parametrize("width", [320, 768, 1280])
def test_speed_test_activity_tracks_real_progress_and_cleans_up(browser: Browser, width: int) -> None:
    from playwright.sync_api import expect

    target = NetworkTarget(
        id="erin",
        label="Erin" + ("_long_node_name" * 6 if width == 320 else ""),
        url="/api/probe/erin",
        kind="node",
    )
    other = NetworkTarget(id="yuki", label="Yuki", url="/api/probe/yuki", kind="node")
    configuration = NetworkConfiguration(
        identity=BrowserIdentity(
            user_id="speed-preview", display_name="APasz", is_admin=True
        ),
        targets=[target, other],
        bandwidth_target_ids=[target.id, other.id],
        limits=NETWORK_LIMITS,
    )
    endpoint = NetworkBandwidthEndpoint(
        target_id=target.id,
        url="/api/test-bandwidth",
        grant=NetworkBandwidthGrant(
            token="preview-transfer-only-token-12345678",
            limits=configuration.bandwidth_limits.model_copy(
                update={
                    "max_bytes_per_direction": 2 * 64 * 1024,
                    "max_request_bytes": 64 * 1024,
                    "parallel_requests": 1,
                }
            ),
        ),
    )
    grant_requests: list[Route] = []
    downloads: list[Route] = []
    uploads: list[Route] = []

    def api_route(route: Route) -> None:
        path = urlsplit(route.request.url).path
        match path:
            case "/api/network/config":
                body = configuration.model_dump_json()
            case "/api/network/apps":
                body = NetworkAppList(apps=[], unavailable_nodes=[]).model_dump_json()
            case "/api/network/reports":
                body = NetworkReportList(reports=[]).model_dump_json()
            case "/api/network/latency":
                body = NetworkPortalBatch(
                    received_at_ms=1800000000000, sent_at_ms=1800000000000, probes=[],
                ).model_dump_json()
            case "/api/network/context":
                body = NetworkContext(
                    observed_at_ms=1800000000000, nodes=[]
                ).model_dump_json()
            case "/api/network/bandwidth/erin":
                grant_requests.append(route)
                return
            case "/api/test-bandwidth/download":
                downloads.append(route)
                return
            case "/api/test-bandwidth/upload":
                uploads.append(route)
                return
            case "/api/probe/erin" | "/api/probe/yuki" | "/api/test-bandwidth/finish":
                route.fulfill(status=204)
                return
            case _:
                raise AssertionError(
                    f"Unexpected API request: {route.request.method} {path}"
                )
        route.fulfill(content_type="application/json", body=body)

    with browser.new_page(viewport={"width": width, "height": 1000}) as page:
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        _mock_network(page, api_route)
        page.goto(os.environ["YUKIBOT_FRONTEND_URL"])
        expect(
            page.get_by_role("heading", name="Ready when you are")
        ).to_be_visible()
        page.clock.install()
        speed_tab = page.get_by_role("tab", name="Speed test", exact=True)
        recording_tab = page.get_by_role("tab", name="Recording", exact=True)
        speed_tab.click()
        run = page.get_by_role("button", name="Run speed test", exact=True)
        activity = page.get_by_role(
            "region", name="Speed test progress", exact=True
        )

        def request_session() -> Route:
            with page.expect_request("**/api/network/bandwidth/erin"):
                run.click()
            # The request event can arrive before Playwright dispatches the route.
            expect(activity).to_have_attribute("data-phase", "connecting")
            return grant_requests.pop()

        def grant_session(route: Route) -> None:
            route.fulfill(
                content_type="application/json", body=endpoint.model_dump_json()
            )

        cancelled = request_session()
        expect(activity.get_by_role("status")).to_contain_text(target.label)
        page.get_by_role("button", name="Cancel test", exact=True).click()
        expect(activity).to_have_count(0)
        expect(run).to_be_enabled()
        hidden = request_session()
        with page.expect_request("**/api/test-bandwidth/finish"):
            grant_session(cancelled)
        expect(activity).to_have_attribute("data-phase", "connecting")
        page.evaluate("""() => {
                Object.defineProperty(document, 'hidden', { configurable: true, value: true });
                document.dispatchEvent(new Event('visibilitychange'));
            }""")
        expect(activity).to_have_count(0, timeout=1500)
        expect(run).to_be_enabled()
        with page.expect_request("**/api/test-bandwidth/finish"):
            grant_session(hidden)
        expect(page.get_by_role("button", name="Export test")).to_have_count(0)
        page.evaluate("""() => {
                delete document.hidden;
                document.dispatchEvent(new Event('visibilitychange'));
            }""")

        def phase_is(
            phase: Literal["connecting", "idle", "download", "upload"],
        ) -> None:
            expect(activity).to_have_attribute("data-phase", phase)
            assert page.evaluate(
                "document.documentElement.scrollWidth <= innerWidth"
            )
            if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
                Path(directory).mkdir(parents=True, exist_ok=True)
                page.screenshot(
                    path=str(Path(directory) / f"speed-{phase}-{width}.png"),
                    full_page=True,
                )

        grant_session(request_session())
        phase_is("idle")
        with page.expect_request("**/api/test-bandwidth/download?*"):
            page.clock.fast_forward(endpoint.grant.limits.idle_duration_ms)
        phase_is("download")
        download_direction = activity.locator(".packet").first.evaluate(
            "element => getComputedStyle(element).animationDirection"
        )
        page.emulate_media(reduced_motion="reduce")
        expect(activity.locator(".probe")).to_have_css("animation-name", "none")
        expect(activity.locator(".caret")).not_to_be_visible()
        page.emulate_media(reduced_motion="no-preference")
        for index in range(2):
            request = downloads.pop(0)
            size = int(parse_qs(urlsplit(request.request.url).query)["size"][0])
            with page.expect_request(
                "**/api/test-bandwidth/download?*"
                if index == 0
                else "**/api/test-bandwidth/upload"
            ):
                request.fulfill(
                    content_type="application/octet-stream", body=b"x" * size
                )
            if index == 0:
                expect(activity.locator(".transfer-count")).to_have_text(
                    "0.1 MiB received"
                )
        phase_is("upload")
        upload_direction = activity.locator(".packet").first.evaluate(
            "element => getComputedStyle(element).animationDirection"
        )
        assert upload_direction != download_direction
        for index in range(2):
            request = uploads.pop(0)
            payload = request.request.post_data_buffer
            assert payload is not None
            if index == 0:
                with page.expect_request("**/api/test-bandwidth/upload"):
                    request.fulfill(json={"received_bytes": len(payload)})
                expect(activity.locator(".transfer-count")).to_have_text(
                    "0.1 MiB sent"
                )
            else:
                request.fulfill(json={"received_bytes": len(payload)})
        expect(activity).to_have_count(0)
        expect(page.get_by_text("Complete", exact=True)).to_be_visible()
        export_test = page.get_by_role("button", name="Export test", exact=True)
        expect(export_test).to_be_visible()
        page.clock.pause_at(cast(float, page.evaluate("Date.now() / 1000")) + 1)
        request_session().fulfill(
            status=429, headers={"Retry-After": "47", BANDWIDTH_COOLDOWN_HEADER: "60"}
        )
        cooldown = error_toast(page, "Speed test")
        expect(cooldown).to_contain_text("Wait 47 seconds before you test")
        expect(run).to_be_enabled()
        rail = cooldown.locator(".notification-rail .timeout")

        def rail_fraction() -> float:
            return cast(
                float,
                rail.evaluate(
                    "bar => bar.getBoundingClientRect().width / bar.parentElement.getBoundingClientRect().width"
                ),
            )

        expect(rail).to_have_css("animation-play-state", "running")
        assert rail_fraction() == pytest.approx(47 / 60, abs=0.02)
        rail.evaluate("bar => window.initialDrain = bar.getAnimations()[0]")
        cooldown.hover()
        page.clock.fast_forward(23_000)
        expect(cooldown).to_contain_text("Wait 24 seconds before you test")
        assert rail.evaluate(
            "bar => !!window.initialDrain && bar.getAnimations()[0] === window.initialDrain"
        )
        page.emulate_media(reduced_motion="reduce")
        expect(rail).to_have_css("animation-name", "none")
        assert rail_fraction() == pytest.approx(24 / 60, abs=0.02)
        page.clock.fast_forward(23_000)
        expect(cooldown).to_contain_text("Wait 1 second before you test")
        assert rail_fraction() == pytest.approx(1 / 60, abs=0.01)
        page.clock.fast_forward(1000)
        expect(cooldown).to_have_count(0)
        page.clock.resume()
        page.emulate_media(reduced_motion="no-preference")
        expect(export_test).to_be_visible()
        request_session().fulfill(status=429, headers={"Retry-After": "30"})
        expect(cooldown).to_contain_text("Wait 30 seconds before you test")
        destination = page.get_by_role("combobox", name="Destination")
        destination.select_option(other.id)
        expect(cooldown).to_have_count(0)
        destination.select_option(target.id)
        expect(cooldown).to_have_count(0)
        for status, headers, message in [
            (429, {"Retry-After": "1"}, "Wait 1 second before you test"),
            (429, {}, "Wait before you test this server again."),
            (409, {}, "The server is busy with other speed tests."),
            (503, {}, "Speed test unavailable. Try again later."),
        ]:
            request_session().fulfill(status=status, headers=headers)
            expect(activity).to_have_count(0)
            expect(error_toast(page)).to_contain_text(message)
            expect(run).to_be_enabled()
            expect(export_test).to_be_visible()
        with page.expect_download() as download:
            export_test.click()
        saved = NetworkBandwidthTest.model_validate_json(
            download.value.path().read_bytes()
        )
        assert saved.target == target and saved.state == "completed"
        pending = request_session()
        expect(export_test).to_be_visible()
        grant_session(pending)
        phase_is("idle")
        expect(export_test).to_have_count(0)
        page.get_by_role("button", name="Cancel test", exact=True).click()
        expect(activity).to_have_count(0)
        recording_tab.click()
        include_speed = page.get_by_role(
            "checkbox", name="Speed test at start", exact=True
        )
        include_speed.focus()
        include_speed.press("Space")
        with page.expect_request("**/api/network/bandwidth/erin"):
            page.get_by_role("button", name="Start recording", exact=True).click()
        phase_is("connecting")
        speed_tab.click()
        expect(activity).to_have_count(1)
        recording_tab.click()
        page.get_by_role("button", name="Stop recording", exact=True).click()
        expect(activity).to_have_count(0)
        assert errors == []
