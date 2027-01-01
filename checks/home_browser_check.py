"""Opt-in compiled Home checks, including real SSE delivery and responsive cards."""

from __future__ import annotations

import asyncio
import os
import re
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Literal, cast, get_args
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException, Response
from fastapi.testclient import TestClient
from playwright.sync_api import Browser, Locator, Page, Route, expect

from apps._app import AppRuntimeFault, AppRuntimeFaultKind
from apps._artwork import IconImage
from apps._install_types import AppInstallProfile, MinecraftLoader
from checks.browser_layout import browser as browser
from checks.browser_layout import assert_connected, assert_strip_pulses, assert_strip_stale, strip_directions
from checks.home_helpers import (
    ENTRY,
    NODE,
    PORTAL,
    SNAPSHOT,
    SUMMARY,
    UPDATED,
)
from checks.home_helpers import (
    home as home,
)
from checks.home_helpers import (
    home_server as home_server,
)
from node_api.app_state import NodeAppTransitionState
from node_api.route_contracts import (
    NODE_LATENCY_WARNING_MS,
    PORTAL_NODE_LATENCY_REFRESH_INTERVAL_SECONDS,
)
from node_api.service import PortalNodeLatencyProbe
from user_preferences import PowerButtonSettings, PowerButtonStyle
from web_api.browser import BrowserIdentity
from web_api.home_models import HOME_HEARTBEAT_SECONDS
from web_api.home_models import HomeAvailability as RemoteNodeAvailability
from web_api.home_routes import TRAINING_ROUTE, TRAINING_VIDEO
from web_api.workspace_shell import InstanceCommand, PowerAction
from web_dash.remote_node_monitor import RemoteNodeMonitorSnapshot
from web_dash.service import ModWebService
from web_dash.types import ModWebNodeLink

pytestmark = pytest.mark.skipif(
    not os.environ.get("YUKIBOT_HOME_BROWSER"), reason="Opt-in browser checks."
)
APP_URL = f"/mod-web/nodes/{NODE.node_name}/mods/{ENTRY.name}"
TRAINING_URL = f"**{TRAINING_ROUTE}"
KONAMI_NOTICE_MS = 1_500
KONAMI_INTRO_MS = 2_500


def _serve_avatar(route: Route) -> None:
    route.fulfill(
        content_type="image/svg+xml",
        body='<svg xmlns="http://www.w3.org/2000/svg"/>',
    )


def _assert_link_coverage(element: Locator, href: str) -> None:
    """Hit-test the whole row, including gaps between icons and labels."""
    assert element.evaluate(
        """(element, href) => {
            const { left, right, top, bottom, height } = element.getBoundingClientRect();
            for (const y of [top + 2, top + height / 2, bottom - 2]) {
                for (let x = left + 2; x < right - 1; x += 8) {
                    const target = document.elementFromPoint(x, y);
                    if (target?.closest('a')?.getAttribute('href') !== href) return false;
                }
            }
            return true;
        }""",
        href,
    )


def test_layout_live_updates_cached_offline_state_and_expiry(
    home_server: tuple[str, ModWebService], browser: Browser, tmp_path: Path
) -> None:
    base_url, service = home_server
    other = replace(
        NODE, node_name="yuki", label="Yuki", url="/mod-web/nodes/yuki/system"
    )
    snapshots = {
        NODE.node_name: replace(SNAPSHOT, availability=RemoteNodeAvailability.ONLINE),
        other.node_name: replace(
            SNAPSHOT,
            node=other,
            availability=RemoteNodeAvailability.ONLINE,
            app_entries=(
                replace(
                    ENTRY,
                    node=other.node_name,
                    friendly="Other instance",
                    supports_console_actions=False,
                    supports_chat=False,
                ),
            ),
        ),
    }
    callbacks: list[Callable[[RemoteNodeMonitorSnapshot], None]] = []
    disconnected = threading.Event()

    def subscribe(
        *,
        node: ModWebNodeLink,
        on_update: Callable[[RemoteNodeMonitorSnapshot], None],
        replay: bool,
    ) -> Callable[[], None]:
        assert not replay
        disconnected.clear()
        callbacks.append(on_update)

        def unsubscribe() -> None:
            callbacks.remove(on_update)
            if not callbacks:
                disconnected.set()

        return unsubscribe

    with (
        patch.object(service, "_node_links", return_value=(NODE, other)),
        patch.object(
            service._node_api,
            "portal_node_latency_probes_async",
            return_value={NODE.node_name: PortalNodeLatencyProbe(1, 226, None)},
        ),
        patch.object(
            service,
            "_remote_node_monitor_snapshot",
            side_effect=lambda *, node: snapshots[node.node_name],
        ),
        patch.object(service, "_subscribe_remote_node_monitor", side_effect=subscribe),
        browser.new_page(
            extra_http_headers={"x-test-auth": "yes"},
            locale="en-GB",
            timezone_id="UTC",
            viewport={"width": 1440, "height": 1000},
        ) as page,
    ):
        page.set_default_timeout(5_000)
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.clock.install()
        page.goto(f"{base_url}/mod-web")
        expect(page).to_have_title("Dashboard · Yukibot")
        expect(
            page.get_by_role("heading", name="Dashboard", exact=True)
        ).to_be_visible()
        summary = page.locator(".home-summary")
        expect(summary).to_contain_text("2 running")
        expect(summary).not_to_contain_text("Live")
        assert page.locator(".home-app").count() == 2
        assert page.locator(".home-app [aria-expanded]").count() == 0
        first = page.locator(".home-node").first
        card = first.locator(".home-app")
        expect(first.locator(".home-node-label")).to_have_css(
            "color", "rgb(26, 188, 156)"
        )
        expect(first.locator(".home-node-status")).to_contain_text("-- ms")
        expect(first.locator(".home-ping .inactive")).to_have_count(4)
        expect(first.locator(".home-running")).to_have_text("Survival")
        strip = card.locator(".app-state-strip")
        expect(strip).to_have_attribute("data-state", "running")
        assert_strip_pulses(strip)
        expect(first.locator(".home-measure")).to_have_text(["10%", "20%", "—"])
        expect(card.locator(".home-runtime")).to_have_text("")
        expect(card.locator(".home-app-meta")).to_contain_text("2 / 20")
        expect(card).not_to_contain_text("example.test")
        expect(card.locator(".home-features a")).to_have_text(["Mods", "Chat"])
        expect(card.locator(".home-capabilities a")).to_have_text(
            ["Map", "Settings", "Saves", "Configs", "Console"]
        )
        expect(card.get_by_role("link", name="Mods", exact=True)).to_have_attribute("href", f"{APP_URL}?tab=mods")
        output_only = page.locator(".home-app").nth(1)
        expect(output_only.locator(".home-features a")).to_have_text(["Mods"])
        expect(
            output_only.get_by_role("link", name="Console", exact=True)
        ).to_have_attribute("href", "/mod-web/nodes/yuki/mods/survival?tab=console")
        tooltip = page.get_by_role("tooltip")
        first.locator(".home-node-status").hover()
        expect(tooltip.locator(".tooltip-title")).to_have_text("Erin Online")
        rows = tooltip.locator(".tooltip-row")
        expect(rows).to_have_text([
            "Browser to node -- ms",
            "Portal to node 1 ms",
            "Discord 226 ms",
            "System uptime 1h 2m",
            "Bot uptime 8m",
        ])
        expect(rows.locator('strong + svg[aria-hidden="true"]')).to_have_count(5)
        for index, bars in enumerate((0, 4, 2)):
            expect(rows.nth(index).locator("path:not(.inactive)")).to_have_count(bars)
        assert rows.evaluate_all("""rows => rows.every((row, index) => {
            const value = row.querySelector('strong').getBoundingClientRect();
            const icon = row.querySelector('svg').getBoundingClientRect();
            return value.right === rows[0].querySelector('strong').getBoundingClientRect().right &&
                value.right < icon.left && icon.right === row.getBoundingClientRect().right &&
                (!index || row.getBoundingClientRect().top >= rows[index - 1].getBoundingClientRect().bottom);
        })""")
        tooltip.screenshot(path=str(tmp_path / "node-tooltip.png"))
        for selector, text in (
            (".home-measure", "CPU usage · 10%"),
            (".home-point", "8 of 12 CPU points free"),
        ):
            cell = first.locator(selector).first
            divider = cell.evaluate("el => getComputedStyle(el).borderInlineStartColor")
            cell.hover()
            expect(tooltip).to_have_text(text)
            expect(cell).to_have_css("border-inline-start-color", divider)
        page.mouse.move(0, 0)
        card.locator(".home-players").focus()
        expect(tooltip).to_have_text("Finch, Moss")
        page.keyboard.press("Escape")
        expect(tooltip).to_have_count(0)
        for width in (1440, 1024, 768, 390, 320):
            page.set_viewport_size({"width": width, "height": 1000})
            expect(page.locator(".home-app").first).to_be_visible()
            groups = page.locator(".home-node").evaluate_all(
                "nodes => nodes.map(node => {const r=node.getBoundingClientRect(); return {left:r.left, right:r.right, top:r.top, bottom:r.bottom};})"
            )
            if width >= 1024:
                assert abs(groups[0]["top"] - groups[1]["top"]) < 1
                assert groups[1]["left"] > groups[0]["right"]
            else:
                assert groups[1]["top"] > groups[0]["bottom"]
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            _assert_link_coverage(card.locator(".home-app-identity"), APP_URL)
            features = card.locator(".home-features a").evaluate_all(
                "links => links.map(link => link.getBoundingClientRect().toJSON())"
            )
            assert features[0]["right"] == pytest.approx(features[1]["left"])
            assert features[0]["top"] == features[1]["top"]
            if width <= 390:
                assert features[0]["width"] == pytest.approx(features[1]["width"], abs=1)
            power = card.get_by_role("button", name="Stop Survival")
            assert_connected(card.locator(".home-art"), power, stacked=True)
            row = ".home-features" if width <= 390 else ".home-capabilities"
            assert_connected(power, card.locator(row))
            assert card.evaluate(
                """card => {
                  const box = selector => card.querySelector(selector).getBoundingClientRect();
                  const icon = box('.app-icon'), identity = box('.home-app-identity');
                  return icon.top === identity.top && icon.bottom === identity.bottom
                    && icon.left === box('.app-state-strip').right
                    && box('.app-state-strip').bottom === box('.home-capabilities').bottom
                    && box('.home-app-meta').top >= box('h3').bottom;
                }"""
            )
            page.screenshot(path=str(tmp_path / f"home-{width}.png"), full_page=True)

        runtime = card.locator(".home-runtime")
        runtime.focus()
        expect(tooltip).to_have_text("Running")
        sample = replace(
            snapshots[NODE.node_name], system_summary=replace(SUMMARY, cpu_percent=37)
        )
        snapshots[NODE.node_name] = sample
        for callback in tuple(callbacks):
            callback(sample)
        expect(first.locator(".home-measure").first).to_have_text("37%")
        expect(runtime).to_be_focused()
        expect(tooltip).to_have_text("Running")
        page.clock.set_system_time(UPDATED + timedelta(minutes=1, seconds=45))
        snapshots[NODE.node_name] = SNAPSHOT
        for callback in tuple(callbacks):
            callback(SNAPSHOT)
        expect(first).to_have_attribute("data-availability", "offline")
        status = first.locator(".home-node-status")
        expect(status).to_have_text("Offline for 1m")
        expect(status.locator(".home-ping")).to_have_count(0)
        expect(runtime).to_be_focused()
        expect(tooltip).to_have_text("Last known · Running")
        status.hover()
        expect(tooltip).to_contain_text("Last seen 19 Dec 2026, 00:00:00 UTC")
        expect(tooltip).not_to_contain_text("Browser to node")
        page.clock.fast_forward(16_000)
        expect(status).to_have_text("Offline for 2m")
        expect(tooltip).to_contain_text("Last seen 19 Dec 2026, 00:00:00 UTC")
        page.mouse.move(0, 0)
        expect(page.locator(".home-summary")).to_contain_text("1 alert")
        expect(first.locator(".home-app")).to_have_attribute("data-stale", "true")
        expect(card.locator(".power")).to_be_disabled()
        assert_strip_stale(strip)
        expect(
            first.get_by_role("heading", name="Survival", exact=True)
        ).to_be_visible()
        expect(
            first.get_by_label("Last known · 8 of 12 CPU points free")
        ).to_be_visible()
        assert errors == []

        page.evaluate(
            "Object.defineProperty(document, 'hidden', {value:true, configurable:true}); document.dispatchEvent(new Event('visibilitychange'));"
        )
        expect(
            page.locator(".home-summary").get_by_text("Paused", exact=True)
        ).to_be_visible()
        expect(page.locator(".home-node .home-ping")).to_have_count(0)
        assert disconnected.wait(2)
        assert callbacks == []
        snapshots[NODE.node_name] = replace(
            SNAPSHOT, availability=RemoteNodeAvailability.ONLINE
        )
        page.evaluate(
            "Object.defineProperty(document, 'hidden', {value:false, configurable:true}); document.dispatchEvent(new Event('visibilitychange'));"
        )
        expect(summary).to_contain_text("2 running")
        assert len(callbacks) == 2

        page.clock.fast_forward(int(HOME_HEARTBEAT_SECONDS * 3_000) + 1)
        assert disconnected.wait(2)
        expect(page.locator(".home-summary")).to_contain_text("Paused")
        retry = page.get_by_role("button", name="Retry", exact=True)
        expect(retry).to_be_visible()
        divider = retry.evaluate(
            "button => getComputedStyle(button).borderInlineStartColor"
        )
        retry.hover()
        expect(retry).to_have_css("border-inline-start-color", divider)
        page.clock.fast_forward(2_000)
        expect(summary).to_contain_text("2 running")
        assert len(callbacks) == 2

        with patch.object(
            service, "_require_http_user", side_effect=HTTPException(403, "Revoked")
        ):
            for callback in tuple(callbacks):
                callback(SNAPSHOT)
            expect(page.get_by_role("alert")).to_contain_text("no longer have access")
            expect(page.locator(".home-app")).to_have_count(0)
            expect(page.locator(".account-identity")).to_have_count(0)
            assert disconnected.wait(2)
            page.clock.fast_forward(60_000)
            assert callbacks == []

        page.goto(f"{base_url}/mod-web?dev_api=invalid-parameter")
        expect(page.get_by_role("alert")).to_contain_text("dev_api")
        expect(page.get_by_role("button", name="Retry")).to_have_count(0)

        page.goto(f"{base_url}/mod-web?dev_api=0&dev_api=1")
        expect(summary).to_contain_text("2 running")
        expect(first.locator(".home-api-links")).to_contain_text("Mods")
        for label, popout_url in (
            ("Chat", "**/chat/survival?dev_api=1"),
            ("Map", "**/mods/survival?dev_api=1&popout=map"),
        ):
            shortcut = card.get_by_role("link", name=label, exact=True)
            expect(shortcut).to_have_attribute(
                "href", f"/mod-web/nodes/erin/mods/survival?dev_api=1&tab={label.lower()}"
            )
            with page.context.expect_page() as popout:
                shortcut.click(modifiers=["Shift"])
            popout.value.wait_for_url(popout_url)
            popout.value.close()
        assert errors == []
        with patch.object(
            service, "_require_http_user", side_effect=HTTPException(401, "Expired")
        ):
            for callback in tuple(callbacks):
                callback(SNAPSHOT)
            page.wait_for_url("**/auth/signin?**")
            assert "next_path=%2Fmod-web" in page.url


def test_home_keeps_cards_offline_and_reconnects_once_when_online(
    home_server: tuple[str, ModWebService], browser: Browser,
) -> None:
    base_url, service = home_server
    online = replace(SNAPSHOT, availability=RemoteNodeAvailability.ONLINE)
    with (
        patch.object(service, "_remote_node_monitor_snapshot", return_value=online) as state,
        patch.object(service, "_subscribe_remote_node_monitor", return_value=lambda: None),
        browser.new_page(extra_http_headers={"x-test-auth": "yes"}) as page,
    ):
        config_url = f"{base_url}/api/home/config"
        requests: list[str] = []
        page.on("request", lambda request: requests.append(request.url))
        page.set_default_timeout(5_000)
        page.clock.install(time=UPDATED)
        page.clock.pause_at(UPDATED + timedelta(seconds=1))
        page.route("**/assets/minecraft-*.png", lambda route: route.abort(), times=1)
        page.route("**/avatar.png", _serve_avatar)
        page.route("**/avatar.png", lambda route: route.abort(), times=1)
        page.goto(base_url)
        card = page.locator(".home-app")
        expect(card).to_have_attribute("data-stale", "false")
        expect(card.locator(".power")).to_be_enabled()
        expect(card.locator(".app-icon svg")).to_be_visible()
        avatar = page.locator(".home-node-title img")
        expect(avatar).to_have_count(0)

        page.context.set_offline(True)
        expect(card).to_have_attribute("data-stale", "true")
        expect(card.locator("h3")).to_have_text(ENTRY.friendly)
        expect(card.locator(".power")).to_be_disabled()
        retry = page.get_by_role("button", name="Retry", exact=True)
        expect(retry).to_be_visible()
        page.clock.fast_forward(29_999)
        assert requests.count(config_url) == 1
        with page.expect_event("requestfailed", predicate=lambda request: request.url == config_url):
            page.clock.fast_forward(1)

        state.return_value = replace(online, app_entries=(replace(ENTRY, friendly="After reconnect"),))
        page.context.set_offline(False)
        # Let both the transfer feed and Home take their staggered reconnect slots.
        page.clock.run_for(500)
        expect(card.locator("h3")).to_have_text("After reconnect")
        expect(card).to_have_attribute("data-stale", "false")
        expect(card.locator(".power")).to_be_enabled()
        expect(retry).to_have_count(0)
        expect(card.locator(".app-icon img")).not_to_have_js_property("naturalWidth", 0)
        expect(avatar).to_be_visible()
        assert requests.count(config_url) == 3
        assert requests.count(f"{base_url}/") == 1


def test_home_refreshes_read_only_cards_when_stream_is_blocked(
    home_server: tuple[str, ModWebService], browser: Browser,
) -> None:
    base_url, service = home_server
    online = replace(SNAPSHOT, availability=RemoteNodeAvailability.ONLINE)
    with (
        patch.object(service, "_remote_node_monitor_snapshot", return_value=online) as state,
        patch.object(service, "_subscribe_remote_node_monitor", return_value=lambda: None),
        browser.new_page(extra_http_headers={"x-test-auth": "yes"}) as page,
    ):
        page.set_default_timeout(5_000)
        page.clock.install(time=UPDATED)
        page.clock.pause_at(UPDATED + timedelta(seconds=1))
        page.route("**/api/home/events?*", lambda route: route.abort(), times=2)
        page.goto(base_url)
        card = page.locator(".home-app")
        retry = page.get_by_role("button", name="Retry", exact=True)
        expect(retry).to_be_visible()
        expect(card).to_have_attribute("data-stale", "true")
        state.return_value = replace(online, app_entries=(replace(ENTRY, friendly="Refreshed"),))
        with page.expect_event("requestfailed", predicate=lambda req: "/api/home/events" in req.url):
            page.clock.fast_forward(2_000)
        expect(card.locator("h3")).to_have_text("Refreshed")
        expect(card.locator(".power")).to_be_disabled()
        expect(retry).to_be_visible()
        page.clock.fast_forward(4_000)
        expect(card).to_have_attribute("data-stale", "false")
        expect(card.locator(".power")).to_be_enabled()
        expect(retry).to_have_count(0)


def test_home_resumes_without_another_config_read(
    home_server: tuple[str, ModWebService], browser: Browser,
) -> None:
    base_url, service = home_server
    online = replace(SNAPSHOT, availability=RemoteNodeAvailability.ONLINE)
    with (
        patch.object(service, "_remote_node_monitor_snapshot", return_value=online) as state,
        patch.object(service, "_subscribe_remote_node_monitor", return_value=lambda: None),
        browser.new_page(extra_http_headers={"x-test-auth": "yes"}) as page,
    ):
        requests: list[str] = []
        page.on("request", lambda req: requests.append(req.url))
        page.goto(base_url)
        card = page.locator(".home-app")
        expect(card).to_have_attribute("data-stale", "false")
        page.context.set_offline(True)
        expect(card).to_have_attribute("data-stale", "true")
        state.return_value = replace(online, app_entries=(replace(ENTRY, friendly="Resumed"),))
        page.context.set_offline(False)
        expect(card.locator("h3")).to_have_text("Resumed")
        expect(card).to_have_attribute("data-stale", "false")
        page.context.set_offline(True)
        expect(card).to_have_attribute("data-stale", "true")
        page.context.set_offline(False)
        expect(card).to_have_attribute("data-stale", "false")
        assert requests.count(f"{base_url}/api/home/config") == 1
        streams = [url for url in requests if "/api/home/events" in url]
        assert len(streams) == 3
        assert all("resume=" in url and "revision=" in url for url in streams)
        assert streams[0] == streams[1] != streams[2]
        assert f"{base_url}/api/transfers" not in requests


def test_home_rechecks_viewer_between_initial_read_and_first_stream(
    home_server: tuple[str, ModWebService], browser: Browser,
) -> None:
    base_url, service = home_server
    first = BrowserIdentity(user_id="42", display_name="Finch", is_admin=True, level_label="Admin")
    changed = BrowserIdentity(user_id="43", display_name="Moss", is_admin=False, level_label="Visitor")
    with (
        patch.object(service, "browser_identity_for", side_effect=[first, changed, changed, changed]),
        patch.object(service, "_remote_node_monitor_snapshot", return_value=replace(
            SNAPSHOT, availability=RemoteNodeAvailability.ONLINE,
        )),
        patch.object(service, "_subscribe_remote_node_monitor", return_value=lambda: None),
        browser.new_page(extra_http_headers={"x-test-auth": "yes"}) as page,
    ):
        requests: list[str] = []
        page.on("request", lambda req: requests.append(req.url))
        page.goto(base_url)
        expect(page.locator(".account-identity .level-badge")).to_have_text("Visitor")
        expect(page.locator(".home-app")).to_have_attribute("data-stale", "false")
        assert requests.count(f"{base_url}/api/home/config") == 2
        assert requests.count(f"{base_url}/") == 1


def _enter_code(page: Page, letters: str = "ba", *, hold_enter: bool = False) -> None:
    for direction in ("Up", "Up", "Down", "Down", "Left", "Right", "Left", "Right"):
        page.keyboard.press(f"Arrow{direction}")
    for letter in letters:
        page.keyboard.press(letter)
    page.keyboard.down("Enter")
    if not hold_enter:
        page.keyboard.up("Enter")


def test_home_konami_code(
    home_server: tuple[str, ModWebService], browser: Browser, tmp_path: Path
) -> None:
    base_url, _ = home_server
    video_requests = 0

    def unavailable(route: Route) -> None:
        nonlocal video_requests
        video_requests += 1
        route.fulfill(status=404)

    with browser.new_page(extra_http_headers={"x-test-auth": "yes"}) as page:
        page.clock.install()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route(TRAINING_URL, unavailable)
        page.goto(base_url)
        expect(page.locator(".home-summary")).to_be_visible()
        panel = page.get_by_role("dialog", name="Administrator Control Panel")
        notice = page.locator(".notification-card .message")

        page.evaluate("document.body.appendChild(document.createElement('input')).focus()")
        _enter_code(page)
        expect(page.locator("input:focus")).to_have_value("ba")
        expect(notice).to_have_count(0)
        page.locator("input:focus").evaluate("input => input.remove()")

        _enter_code(page, "ab")
        expect(notice).to_have_text("Access attempt denied")
        page.clock.fast_forward(KONAMI_NOTICE_MS)
        expect(notice).to_have_count(0)
        expect(panel).to_have_count(0)
        assert video_requests == 0

        _enter_code(page, "bx")
        with page.expect_response(TRAINING_URL):
            _enter_code(page, "BA", hold_enter=True)
        expect(notice).to_have_text("Administrator mode unlocked")
        expect(page.locator(".notification-card .occurrences")).to_have_count(0)
        expect(panel).to_have_count(0)
        # A pointer parked over the toast must not stall the reveal.
        box = notice.bounding_box()
        assert box is not None
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.clock.fast_forward(KONAMI_NOTICE_MS)
        expect(panel).to_be_visible()
        link = panel.get_by_role("link", name="Watch on YouTube")
        expect(link).to_be_visible()
        page.keyboard.press("Enter")
        expect(panel).to_be_visible()
        assert video_requests == 1
        panel.screenshot(path=str(tmp_path / "konami.png"))
        watch_url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        page.context.route("https://www.youtube.com/**", lambda route: route.fulfill(body="Video"))
        with page.context.expect_page() as popout:
            link.click()
        expect(popout.value).to_have_url(watch_url)
        popout.value.close()
        expect(panel).to_be_visible()
        panel.get_by_role("button", name="Revoke privileges").click()
        expect(panel).to_have_count(0)

        page.set_viewport_size({"width": 320, "height": 640})
        _enter_code(page)
        page.clock.fast_forward(KONAMI_NOTICE_MS)
        expect(link).to_be_visible()
        assert video_requests == 2
        assert panel.evaluate("dialog => dialog.scrollWidth <= dialog.clientWidth")
        panel.screenshot(path=str(tmp_path / "konami-narrow.png"))
        page.keyboard.press("Escape")
        page.get_by_role("button", name="Notification history").click()
        history = page.get_by_role("dialog", name="Notification history")
        expect(history).to_be_visible()
        expect(history).not_to_contain_text(re.compile("Administrator mode|Access attempt"))
        history.locator(".history-list").focus()
        _enter_code(page)
        expect(notice).to_have_count(0)
        page.keyboard.press("Escape")
        page.clock.fast_forward(KONAMI_NOTICE_MS)
        expect(panel).to_have_count(0)
        assert errors == []


def _unlock_training(page: Page, url: str) -> Locator:
    """Hold the unlock notice while the optional intro and video load independently."""
    page.clock.install(time=UPDATED)
    page.clock.pause_at(UPDATED + timedelta(seconds=1))
    page.goto(url)
    expect(page.locator(".home-summary")).to_be_visible()
    with page.expect_request(TRAINING_URL):
        _enter_code(page)
    expect(page.get_by_role("dialog")).to_have_count(0)
    return page.get_by_label("Mandatory training")


def _training_intro(page: Page) -> Locator:
    session = page.get_by_role(
        "img", name="Yukibot on Yuki. Admin access? Training first.", include_hidden=True
    )
    expect(session).to_be_attached()
    return session


@pytest.mark.parametrize("during_intro", [False, True])
def test_home_konami_cancels_pending_video(
    home_server: tuple[str, ModWebService], browser: Browser, during_intro: bool,
) -> None:
    with browser.new_page(
        extra_http_headers={"x-test-auth": "yes"}, reduced_motion="no-preference"
    ) as page:
        page.route(TRAINING_URL, lambda route: None)
        video = _unlock_training(page, home_server[0]).element_handle()
        if during_intro:
            session = _training_intro(page)
            page.clock.fast_forward(KONAMI_NOTICE_MS)
            expect(session).to_be_visible()
            expect(session).to_contain_text("root@yukibot")
            expect(session).to_contain_text("2:yukibot")
        assert video.evaluate("v => v.paused && v.inert && !v.controls")
        page.keyboard.press("Escape")
        page.clock.fast_forward(KONAMI_NOTICE_MS)
        expect(page.get_by_role("dialog")).to_have_count(0)
        assert video.evaluate("v => !v.isConnected && v.paused && !v.hasAttribute('src')")


IntroInterruption = Literal["late", "disabled", "cancelled", "paused"]


@pytest.mark.parametrize("interruption", get_args(IntroInterruption))
def test_home_konami_interrupted_intro_keeps_manual_playback(
    home_server: tuple[str, ModWebService], browser: Browser, interruption: IntroInterruption,
) -> None:
    with browser.new_page(
        extra_http_headers={"x-test-auth": "yes"}, reduced_motion="no-preference"
    ) as page:
        pending: list[Route] = []
        page.route(TRAINING_URL, lambda route: pending.append(route))
        page.add_init_script("""HTMLMediaElement.prototype.play = async function () {
            throw new DOMException("Autoplay blocked", "NotAllowedError");
        }""")
        if interruption == "late":
            page.route("**/assets/HomeTrainingIntro-*.js", lambda route: None)
        player = _unlock_training(page, home_server[0])
        if interruption != "late":
            _training_intro(page)
        if interruption == "disabled":
            page.add_style_tag(content="dialog video { animation: none !important }")
        page.clock.fast_forward(KONAMI_NOTICE_MS)
        if interruption == "cancelled":
            player.evaluate("v => v.getAnimations()[0].cancel()")
        elif interruption == "paused":
            player.evaluate("v => v.getAnimations()[0].pause()")
            page.clock.fast_forward(KONAMI_INTRO_MS)
        expect(player).to_have_js_property("controls", True)
        assert player.evaluate("v => v.paused && !v.inert")
        assert len(pending) == 1
        pending[0].fulfill(status=404)
        expect(page.get_by_role("link", name="Watch on YouTube")).to_be_visible()


@pytest.mark.skipif(not TRAINING_VIDEO.is_file(), reason="Local training video not installed.")
@pytest.mark.parametrize("reduced_motion", [False, True])
def test_home_konami_video_playback(
    home_server: tuple[str, ModWebService], browser: Browser, tmp_path: Path, reduced_motion: bool
) -> None:
    with browser.new_page(
        extra_http_headers={"x-test-auth": "yes"},
        reduced_motion="reduce" if reduced_motion else "no-preference",
    ) as page:
        if not page.evaluate("""document.createElement('video').canPlayType(
            'video/mp4; codecs="avc1.4D401F, mp4a.40.2"')"""):
            pytest.skip("Browser lacks H.264/AAC support.")
        player = _unlock_training(page, f"{home_server[0]}/mod-web")
        panel = page.get_by_role("dialog", name="Administrator Control Panel")
        video = player.element_handle()
        page.wait_for_function("v => v.readyState >= v.HAVE_CURRENT_DATA", arg=video, timeout=5_000)
        expect(panel).to_have_count(0)
        assert video.evaluate("v => v.paused && v.currentTime === 0")
        if not reduced_motion:
            _training_intro(page)
        page.clock.fast_forward(KONAMI_NOTICE_MS)
        page.clock.resume()
        expect(player).to_be_visible()
        if reduced_motion:
            assert video.evaluate("v => !v.inert && v.controls && !v.getAnimations().length")
        else:
            assert video.evaluate("v => v.getAnimations()[0].effect.getTiming().duration") == KONAMI_INTRO_MS
        page.wait_for_function(
            "v => !v.paused && !v.muted && v.volume > 0 && v.currentTime > 0 && v.videoWidth > 0",
            arg=video, timeout=5_000,
        )
        assert video.evaluate("v => !v.inert && v.controls && v.playsInline")
        panel.screenshot(path=str(tmp_path / "training.png"))
        video.evaluate("v => { v.currentTime = v.duration / 2; }")
        page.wait_for_function("v => !v.seeking && v.currentTime >= v.duration / 2", arg=video)
        page.set_viewport_size({"width": 320, "height": 640})
        assert panel.evaluate("dialog => dialog.scrollWidth <= dialog.clientWidth")
        panel.screenshot(path=str(tmp_path / "training-narrow.png"))
        page.set_viewport_size({"width": 568, "height": 320})
        assert panel.locator(".dialog-body").evaluate("body => body.scrollHeight <= body.clientHeight")
        page.keyboard.press("Escape")
        expect(panel).to_have_count(0)
        assert video.evaluate("v => v.paused && !v.hasAttribute('src')")


def test_home_power_uses_account_style_and_error_colour(
    home_server: tuple[str, ModWebService], browser: Browser,
) -> None:
    base_url, service = home_server
    identity = BrowserIdentity(
        user_id="42", display_name="Finch", is_admin=True,
        power_buttons=PowerButtonSettings(home_start_stop=PowerButtonStyle.SOLID, home_stop_error=True),
        css_variables={"--mod-negative": "#DD3377"},
    )
    online = replace(SNAPSHOT, availability=RemoteNodeAvailability.ONLINE)
    with (
        patch.object(service, "browser_identity_for", return_value=identity),
        patch.object(service, "_remote_node_monitor_snapshot", return_value=online),
        browser.new_page(extra_http_headers={"x-test-auth": "yes"}) as page,
    ):
        page.goto(base_url)
        power = page.get_by_role("button", name="Stop Survival")
        expect(power).to_have_css("background-color", "rgb(221, 51, 119)")
        power.click()
        expect(page.get_by_role("button", name="Confirm stop Survival")).to_be_enabled()
        expect(page.locator(".home-app .stop-warning")).to_have_attribute("data-power-tone", "negative")


def test_home_power_uses_workspace_actions_and_live_player_confirmation(
    home_server: tuple[str, ModWebService], browser: Browser, tmp_path: Path,
) -> None:
    base_url, service = home_server
    online = replace(
        SNAPSHOT, availability=RemoteNodeAvailability.ONLINE, app_entries=(replace(ENTRY, player_count=None),)
    )
    actions: list[PowerAction] = []

    def respond(route: Route) -> None:
        action = InstanceCommand.model_validate(route.request.post_data_json).action
        assert action in ("start", "stop")
        actions.append(action)
        route.fulfill(json={"message": f"Requested {action}."})

    with (
        patch.object(service, "_remote_node_monitor_snapshot", return_value=online) as monitor,
        patch.object(service, "_subscribe_remote_node_monitor", return_value=lambda: None) as subscribe,
        browser.new_page(extra_http_headers={"x-test-auth": "yes"}) as page,
    ):
        def publish(snapshot: RemoteNodeMonitorSnapshot) -> None:
            monitor.return_value = snapshot
            subscribe.call_args.kwargs["on_update"](snapshot)

        page.route(f"**/api/workspace/{NODE.node_name}/{ENTRY.name}/actions", respond)
        page.clock.install()
        page.goto(base_url)
        power = page.locator(".home-app .power")
        warning = page.locator(".home-app .stop-warning")
        expect(power).to_have_text("")
        expect(power).to_have_accessible_name("Stop Survival")
        expect(page.locator(".home-app .kill")).to_have_count(0)
        for width in (1024, 320):
            page.set_viewport_size({"width": width, "height": 720})
            expect(power).to_be_enabled()
            bounds = power.bounding_box()
            power.dblclick()
            expect(power).to_have_accessible_name("Confirm stop Survival")
            expect(power).to_have_accessible_description("2 players connected")
            expect(warning).to_have_text("Confirm stop · 2 players connected")
            expect(power).to_have_attribute("data-tooltip", "Finch, Moss")
            assert power.bounding_box() == bounds
            assert_connected(power, warning)
            page.locator(".home-app").screenshot(path=str(tmp_path / f"confirm-{width}.png"))
            page.clock.fast_forward(5_000)
            expect(warning).to_have_count(0)
        power.click()
        page.keyboard.press("Escape")
        expect(warning).to_have_count(0)
        expect(power).to_be_focused()
        power.click()
        expect(warning).to_be_visible()
        page.locator("h1").click()
        expect(warning).to_have_count(0)
        power.click()
        expect(warning).to_be_visible()
        publish(SNAPSHOT)
        expect(warning).to_have_count(0)
        expect(power).to_be_disabled()
        assert not actions

        unnamed = replace(ENTRY, connected_player_names=())
        publish(replace(online, app_entries=(replace(unnamed, player_count=None),)))
        expect(power).to_have_accessible_name("Stop Survival")
        power.click()
        expect(warning).to_contain_text("Player count unavailable")
        assert not actions
        publish(replace(online, app_entries=(unnamed,)))
        expect(warning).to_contain_text("2 players connected")
        page.clock.fast_forward(600)
        power.click()
        expect(page.locator(".notification-stack")).to_contain_text("Requested stop.")
        expect(power).to_be_disabled()
        expect(power).to_have_attribute("aria-busy", "true")
        stopped = replace(ENTRY, running=False, player_count=0, connected_player_names=())
        publish(replace(online, app_entries=(stopped,)))
        expect(power).to_have_accessible_name("Start Survival")
        # The second half of a double-click on Confirm must not restart a fast shutdown.
        power.hover()
        page.mouse.down(click_count=2)
        page.mouse.up(click_count=2)
        expect(power).to_have_accessible_name("Start Survival")
        assert actions == ["stop"]
        power.click()
        expect(page.locator(".notification-stack")).to_contain_text("Requested start.")
        assert actions == ["stop", "start"]
        assert page.url == base_url + "/"


def test_home_power_does_not_reverse_a_click_during_a_live_update(
    home_server: tuple[str, ModWebService], browser: Browser,
) -> None:
    base_url, service = home_server
    empty = replace(ENTRY, player_count=0, connected_player_names=())
    online = replace(SNAPSHOT, availability=RemoteNodeAvailability.ONLINE, app_entries=(empty,))
    stopped = replace(online, app_entries=(replace(empty, running=False),))
    with (
        patch.object(service, "_remote_node_monitor_snapshot", return_value=stopped) as monitor,
        patch.object(service, "_subscribe_remote_node_monitor", return_value=lambda: None) as subscribe,
        browser.new_page(extra_http_headers={"x-test-auth": "yes"}) as page,
    ):
        requests: list[Route] = []
        page.route("**/api/workspace/*/*/actions", lambda route: requests.append(route))
        page.goto(base_url)
        power = page.locator(".home-app .power")
        expect(power).to_be_enabled()
        expect(power).to_have_accessible_name("Start Survival")
        power.hover()
        page.mouse.down()
        monitor.return_value = online
        subscribe.call_args.kwargs["on_update"](online)
        expect(power).to_have_accessible_name("Stop Survival")
        page.mouse.up()
        expect(power).to_have_attribute("aria-busy", "false")
        expect(power).to_have_accessible_name("Stop Survival")
        power.click()
        expect(page.locator(".stop-warning")).to_have_text("Confirm stop · 0 players connected")
        expect(page.get_by_role("dialog")).to_have_count(0)
        assert not requests


def test_home_strips_distinguish_transitions_and_inactive_states(
    home_server: tuple[str, ModWebService], browser: Browser
) -> None:
    base_url, service = home_server
    stopped = replace(ENTRY, running=False)
    fault = AppRuntimeFault(kind=AppRuntimeFaultKind.UNEXPECTED_EXIT)
    snapshot = replace(
        SNAPSHOT,
        availability=RemoteNodeAvailability.ONLINE,
        app_entries=(
            replace(stopped, name="up", transition_state=NodeAppTransitionState.STARTING),
            replace(ENTRY, name="down", transition_state=NodeAppTransitionState.STOPPING),
            replace(stopped, name="disabled", enabled=False),
            replace(stopped, name="failed", runtime_fault=fault),
        ),
    )
    with (
        patch("web_dash.home_frontend.workspace_tabs", return_value=()),
        patch.object(service, "_remote_node_monitor_snapshot", return_value=snapshot),
        patch.object(service, "_subscribe_remote_node_monitor", return_value=lambda: None),
        browser.new_page(extra_http_headers={"x-test-auth": "yes"}) as page,
    ):
        page.goto(base_url)
        strips = page.locator(".app-state-strip")
        expect(strips).to_have_count(4)
        expect(page.locator(".home-node")).to_have_attribute("data-availability", "online")
        expect(page.locator(".home-capabilities")).to_have_count(0)
        assert_connected(page.locator(".home-art").first, page.locator(".power").first, stacked=True)
        for state, direction in (("starting", -1), ("stopping", 1)):
            assert strip_directions(page.locator(f".app-state-strip[data-state='{state}']")) == [direction]
            power = page.locator(f".home-app[data-state='{state}'] .power")
            expect(power).to_be_disabled()
            expect(power).to_have_attribute("aria-busy", "true")
        expect(page.locator(".home-app[data-state='disabled'] .power")).to_be_disabled()
        expect(page.locator(".home-app[data-state='crashed'] .power")).to_be_enabled()
        for state in ("disabled", "crashed"):
            strip = page.locator(f".app-state-strip[data-state='{state}']")
            pattern = cast(str, strip.locator(".pattern").evaluate("el => getComputedStyle(el).backgroundImage"))
            assert pattern.count("repeating-linear-gradient") == 1
            assert ("45deg" in pattern) == (state == "crashed")
            assert strip.evaluate("el => !el.getAnimations({subtree: true}).length")
        page.emulate_media(reduced_motion="reduce")
        assert strips.evaluate_all("els => els.every(el => !el.getAnimations({subtree: true}).length)")


def test_dashboard_loads_only_overridden_icons_and_recovers_from_an_error(
    home_server: tuple[str, ModWebService], browser: Browser,
) -> None:
    base_url, service = home_server
    default_app = replace(ENTRY, scope="sevendays")
    custom = replace(default_app, icon=IconImage(revision="a" * 64, digest="c" * 64, opacity=0.5))
    entries = (
        custom,
        replace(default_app, name="broken", icon=IconImage(revision="b" * 64, digest="d" * 64, opacity=0.3)),
        *(replace(default_app, name=f"default-{i}") for i in range(80)),
        replace(custom, name="last"),
    )
    snapshot = replace(
        SNAPSHOT, availability=RemoteNodeAvailability.ONLINE, app_entries=entries,
    )
    with (
        patch.object(service, "_remote_node_monitor_snapshot", return_value=snapshot),
        patch.object(service, "_subscribe_remote_node_monitor", return_value=lambda: None),
        browser.new_page(extra_http_headers={"x-test-auth": "yes"}) as page,
    ):
        requests: list[str] = []

        def icon(route: Route) -> None:
            requests.append(route.request.url)
            if "/broken/" in route.request.url:
                route.fulfill(status=404)
            else:
                route.fulfill(content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256"/>')

        page.route("**/api/workspace/*/*/artwork/**", icon)
        page.goto(base_url)
        images = page.locator(".home-art img")
        expect(images.first).to_have_js_property("naturalWidth", 256)
        expect(images).to_have_count(len(entries))
        default = images.nth(2).get_attribute("src")
        assert default
        expect(images.nth(1)).to_have_attribute("src", default)
        expect(images.first).to_have_css("opacity", "0.5")
        expect(images.nth(1)).to_have_css("opacity", "1")
        assert len(requests) == 2 and all("/artwork/icon/layers/" in url for url in requests)
        cards = page.locator(".home-app")
        desktop_height = cast(int, cards.nth(1).evaluate("card => card.offsetHeight"))
        last = cards.last
        last.locator("h3 a").focus()
        expect(images.last).to_have_js_property("naturalWidth", 256)
        expect(last.locator("h3 a")).to_be_in_viewport()
        assert len(requests) == 3 and "/last/" in requests[-1]

        # The first cards are offscreen while the layout switches to stacked shortcuts.
        page.set_viewport_size({"width": 390, "height": 690})
        assert cards.nth(1).evaluate("card => card.offsetHeight") > desktop_height
        last.locator("h3 a").scroll_into_view_if_needed()
        last_strip = last.locator(".app-state-strip")
        expect(last_strip).to_be_in_viewport()
        assert_strip_pulses(last_strip)
        page.evaluate("window.scrollTo(0, 0)")
        page.set_viewport_size({"width": 1280, "height": 720})
        assert last.evaluate("card => card.offsetHeight") == desktop_height


def test_dashboard_distinguishes_vanilla_and_overhaul_servers(
    home_server: tuple[str, ModWebService], browser: Browser
) -> None:
    base_url, service = home_server
    vanilla = replace(ENTRY, scope="sevendays", name="sevendays_alpha", friendly="Alpha")
    overhaul = replace(
        vanilla,
        name="sevendays_beta",
        friendly="Beta",
        install_profile=AppInstallProfile.UNDEAD_LEGACY,
        supports_sevendays_sandbox_options=True,
    )
    modded = replace(ENTRY, minecraft_loader=MinecraftLoader.FORGE)
    snapshot = replace(SNAPSHOT, app_entries=(vanilla, overhaul, modded))
    with (
        patch.object(service, "_remote_node_monitor_snapshot", return_value=snapshot),
        patch.object(service, "_subscribe_remote_node_monitor", return_value=lambda: None),
        browser.new_page(extra_http_headers={"x-test-auth": "yes"}) as page,
    ):
        page.goto(base_url)
        images = page.locator(".home-art img")
        expect(images).to_have_count(3)
        expect(page.locator(".home-art")).to_have_text(["7 Days to Die", "Undead Legacy", "Minecraft · Forge"])
        expect(images.last).to_have_attribute("src", re.compile(r"/assets/forge-.*\.png$"))
        expect(images.nth(1)).to_have_attribute("src", re.compile("undead_legacy"))
        expect(images.first).to_have_attribute("src", re.compile(r"/assets/sevendays-.*\.jpg$"))
        expect(images.nth(1)).to_have_js_property("naturalWidth", 64)
        title = page.get_by_role("link", name="Beta", exact=True)
        expect(title).to_have_attribute("href", f"/mod-web/nodes/{NODE.node_name}/mods/{overhaul.name}")
        hint = page.get_by_role("tooltip")
        title.hover()
        expect(hint).to_have_text("Undead Legacy")
        expect(title).not_to_have_attribute("title", re.compile(".+"))
        card = page.get_by_role("article", name="Beta", exact=True)
        shortcut = card.get_by_role("link", name="Sandbox", exact=True)
        shortcut.focus()
        expect(hint).to_have_text("Compare sandbox settings with the game defaults")
        expect(shortcut).to_have_accessible_description("Compare sandbox settings with the game defaults")
        page.keyboard.press("Escape")
        expect(hint).not_to_be_visible()
        expect(shortcut).to_be_focused()
        expect(shortcut).not_to_have_attribute("aria-describedby", re.compile(".+"))


def test_narrow_sticky_heading_keeps_keyboard_focus_visible(
    home_server: tuple[str, ModWebService], browser: Browser
) -> None:
    base_url, service = home_server
    node = replace(NODE, label="Melbourne Australia")
    online = replace(
        SNAPSHOT,
        node=node,
        availability=RemoteNodeAvailability.ONLINE,
        app_entries=tuple(replace(ENTRY, name=f"game-{i}") for i in range(6)),
    )
    with (
        patch.object(service, "_node_links", return_value=(node,)),
        patch.object(service, "_remote_node_monitor_snapshot", return_value=online),
        patch.object(
            service, "_subscribe_remote_node_monitor", return_value=lambda: None
        ),
        browser.new_page(
            extra_http_headers={"x-test-auth": "yes"},
            viewport={"width": 320, "height": 480},
        ) as page,
    ):
        page.route("**/avatar.png", _serve_avatar)
        page.goto(base_url)
        expect(page.locator(".home-running")).to_have_text("6 running")
        title = page.locator(".home-node-title")
        title.focus()
        expect(page.get_by_role("tooltip")).to_contain_text(node.label)
        assert title.evaluate("""el => {
            const avatar = el.querySelector('img');
            return avatar.offsetHeight === el.offsetHeight
              && el.querySelector('.home-node-label').offsetHeight < el.offsetHeight;
        }""")
        page.locator(".home-app").nth(4).locator("h3 a").focus()
        for _ in range(12):
            page.keyboard.press("Shift+Tab")
            assert page.evaluate("""() => {
                const focus = document.activeElement.getBoundingClientRect();
                const header = document.querySelector('.home-node-heading').getBoundingClientRect();
                return focus.top >= header.bottom && focus.bottom <= innerHeight;
            }""")


def test_browser_latency_excludes_a_busy_main_thread(
    home: tuple[TestClient, ModWebService],
    home_server: tuple[str, ModWebService],
    browser: Browser,
) -> None:
    client, service = home
    assert isinstance(client.app, FastAPI)

    @client.app.get("/test-ping")
    async def ping() -> Response:
        await asyncio.sleep(0.02)
        return Response(status_code=204)

    node = replace(NODE, latency_probe_url="/test-ping")
    online = replace(SNAPSHOT, node=node, availability=RemoteNodeAvailability.ONLINE)
    with (
        patch.object(service, "_node_links", return_value=(node,)),
        patch.object(service, "_remote_node_monitor_snapshot", return_value=online),
        patch.object(service, "_subscribe_remote_node_monitor", return_value=lambda: None),
        browser.new_page(extra_http_headers={"x-test-auth": "yes"}) as page,
    ):
        page.set_default_timeout(5000)
        page.add_init_script("""{
            const fetch = window.fetch;
            let requests = 0;
            window.fetch = (...args) => {
                const response = fetch(...args);
                if (String(args[0]).includes('/test-ping?') && ++requests === 2) {
                    // Block JavaScript while the network thread receives the timed response.
                    setTimeout(() => {
                        const end = performance.now() + 150;
                        while (performance.now() < end) {}
                    }, 5);
                }
                return response;
            };
        }""")
        page.goto(home_server[0])
        duration = page.wait_for_function("""() => {
            const entries = performance.getEntriesByType('resource')
                .filter(entry => entry.name.includes('/test-ping?'));
            const timed = entries[1];
            return timed && Math.max(1, Math.round(timed.responseStart - timed.requestStart));
        }""").json_value()
        expect(page.locator(".home-ping")).to_match_aria_snapshot(f"- text: Browser latency {duration} ms")


def test_browser_latency_and_monitoring_links_on_an_idle_dashboard(
    home_server: tuple[str, ModWebService], browser: Browser, tmp_path: Path
) -> None:
    base_url, service = home_server
    node = replace(NODE, latency_probe_url="/test-ping")
    idle = replace(
        SNAPSHOT,
        node=node,
        availability=RemoteNodeAvailability.ONLINE,
        app_entries=(replace(ENTRY, running=False),),
    )
    with (
        patch.object(service, "_node_links", return_value=(node, PORTAL)),
        patch.object(
            service, "_node_is_portal", side_effect=lambda link: link.is_current
        ),
        patch.object(service._node_api.system_monitoring, "system_uptime_seconds", return_value=90000),
        patch.object(service._node_api.system_monitoring, "process_uptime_seconds", return_value=720),
        patch.object(
            service, "_remote_node_monitor_snapshot", return_value=idle
        ) as monitor,
        patch.object(
            service, "_subscribe_remote_node_monitor", return_value=lambda: None
        ) as subscribe,
        browser.new_page(extra_http_headers={"x-test-auth": "yes"}) as page,
    ):
        page.set_default_timeout(5_000)
        page.clock.install(time=UPDATED)
        page.clock.pause_at(UPDATED + timedelta(seconds=1))
        probe_url = "**/test-ping?*"
        page.route("**/avatar.png", _serve_avatar)
        page.route("**/mod-web/health?*", lambda route: route.fulfill(json={"ok": True}))
        page.route(probe_url, lambda route: route.fulfill(status=204))
        page.goto(base_url)
        summary = page.locator(".home-summary")
        expect(summary).to_contain_text("1 app")
        expect(summary).not_to_contain_text("running")
        expect(summary).not_to_contain_text("Live")
        expect(page.locator(".home-running")).to_have_count(0)
        for bar, destination in (
            (summary, PORTAL.url),
            (page.locator(".home-node-bar"), node.url),
        ):
            ping = bar.locator(".home-ping")
            expect(ping).to_contain_text("1 ms")
            expect(ping.locator("path:not(.inactive)")).to_have_count(4)
            _assert_link_coverage(bar, destination)
        portal_ping = summary.locator(".home-ping")
        portal_ping.hover()
        tooltip = page.get_by_role("tooltip")
        expect(tooltip.locator(".tooltip-title")).to_have_text("Portal Online")
        expect(tooltip.locator(".tooltip-row")).to_have_text([
            "Browser to Portal 1 ms",
            "System uptime 1d 1h 0m",
            "Portal uptime 12m",
        ])
        expect(tooltip.locator(".tooltip-row").first.locator("path:not(.inactive)")).to_have_count(4)
        bounds = tooltip.bounding_box()
        anchor = portal_ping.bounding_box()
        assert bounds and anchor and bounds["x"] <= anchor["x"] < bounds["x"] + bounds["width"]
        tooltip.screenshot(path=str(tmp_path / "portal-tooltip.png"))
        page.route(probe_url, lambda route: route.fulfill(status=503), times=1)
        # A new app snapshot must not restart a probe or clear its last reading.
        live = replace(idle, app_entries=(ENTRY,))
        monitor.return_value = live
        subscribe.call_args.kwargs["on_update"](live)
        expect(summary).to_contain_text("1 running")
        page.set_viewport_size({"width": 320, "height": 640})
        status = page.locator(".home-node-status")
        expect(status).to_contain_text("1 ms", timeout=1_000)
        status.hover()
        browser_row = tooltip.locator(".tooltip-row").first
        expect(browser_row).to_have_text("Browser to node 1 ms")
        expect(browser_row.locator("path:not(.inactive)")).to_have_count(4)
        initial = status.bounding_box()
        assert initial
        interval_ms = round(PORTAL_NODE_LATENCY_REFRESH_INTERVAL_SECONDS * 1000) + 1
        page.clock.fast_forward(interval_ms)
        expect(status).to_contain_text("-- ms")
        expect(status).to_contain_text("Browser latency check failed")
        expect(browser_row).to_have_text("Browser to node -- ms")
        expect(browser_row.locator("path")).to_have_count(5)
        expect(status.locator(".home-ping .inactive")).to_have_count(4)
        signal = status.locator(".home-ping svg")
        expect(signal).to_have_attribute("stroke", "var(--mod-negative)")
        expect(signal.locator("path")).to_have_count(5)
        expect(page.locator(".home-node")).to_have_attribute(
            "data-availability", "online"
        )

        delays = iter((800, 1250))

        def slow_response(route: Route) -> None:
            page.clock.fast_forward(next(delays))
            route.fulfill(status=204)

        page.route(probe_url, slow_response, times=2)
        page.clock.fast_forward(interval_ms)
        expect(status).to_contain_text("1250 ms")
        expect(browser_row).to_have_text("Browser to node 1250 ms")
        expect(browser_row.locator("path:not(.inactive)")).to_have_count(1)
        expect(signal).to_have_attribute("stroke", "var(--mod-negative)")
        expect(signal.locator("path")).to_have_count(4)
        expect(signal.locator(".inactive")).to_have_count(3)
        expect(page.locator(".home-node")).to_have_attribute("data-availability", "online")
        assert status.bounding_box() == initial
        page.clock.resume()
        page.route(f"**{PORTAL.url}", lambda route: route.fulfill(body="Monitoring"))
        summary.click()
        page.wait_for_url(f"**{PORTAL.url}")


def test_touch_hints_and_degraded_node(
    home_server: tuple[str, ModWebService],
    browser: Browser,
) -> None:
    base_url, service = home_server
    online = replace(SNAPSHOT, availability=RemoteNodeAvailability.ONLINE)
    since = UPDATED - timedelta(hours=2, minutes=5, seconds=13)
    probe = PortalNodeLatencyProbe(
        NODE_LATENCY_WARNING_MS,
        None,
        None,
        high_latency_since_epoch_ms=int(since.timestamp() * 1000),
    )
    with (
        patch.object(service, "_node_links", return_value=(NODE, PORTAL)),
        patch.object(service, "_node_is_portal", side_effect=lambda link: link.is_current),
        patch.object(service, "_remote_node_monitor_snapshot", return_value=online),
        patch.object(
            service, "_subscribe_remote_node_monitor", return_value=lambda: None
        ),
        patch.object(
            service._node_api,
            "portal_node_latency_probes_async",
            return_value={NODE.node_name: probe},
        ),
        patch.object(service, "browser_identity_for") as identity,
        browser.new_page(
            extra_http_headers={"x-test-auth": "yes"},
            has_touch=True,
            is_mobile=True,
            locale="en-GB",
            timezone_id="UTC",
            viewport={"width": 320, "height": 640},
        ) as page,
    ):
        page.set_default_timeout(5_000)
        page.clock.install(time=UPDATED)
        page.route("**/mod-web/health?*", lambda route: route.fulfill(json={"ok": True}))
        touch = page.context.new_cdp_session(page)
        tooltip = page.get_by_role("tooltip")
        status = page.locator(".home-node-status")

        def hold(control: Locator) -> None:
            bounds = control.bounding_box()
            assert bounds
            point = {
                "x": bounds["x"] + bounds["width"] / 2,
                "y": bounds["y"] + bounds["height"] / 2,
            }
            touch.send(
                "Input.dispatchTouchEvent",
                {"type": "touchStart", "touchPoints": [point]},
            )
            page.clock.fast_forward(500)
            touch.send(
                "Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []}
            )

        for above in (True, False):
            identity.return_value = BrowserIdentity(
                user_id="42",
                display_name="Finch",
                is_admin=True,
                tooltip_above_on_touch_device=above,
            )
            page.goto(base_url)
            expect(status).to_have_text("Degraded for 2h 5m")
            expect(status.locator(".home-ping")).to_have_count(0)
            expect(page.locator(".home-app")).to_have_attribute("data-stale", "false")
            hold(page.locator(".home-portal"))
            expect(tooltip.locator(".tooltip-title")).to_have_text("Portal Online")
            expect(tooltip).to_contain_text("Browser to Portal")
            expect(tooltip).to_be_in_viewport(ratio=1)
            hold(status)
            expect(tooltip.locator(".tooltip-title")).to_have_text("Erin Degraded")
            expect(tooltip).to_contain_text("Since 18 Dec 2026, 21:54:47 UTC")
            expect(tooltip).to_contain_text(
                f"Portal to node {NODE_LATENCY_WARNING_MS} ms"
            )
            position = tooltip.bounding_box()
            anchor = page.locator(".home-node-title").bounding_box()
            assert position and anchor
            # The full node details cannot fit above the first node with a single-row header.
            assert position["height"] > anchor["y"]
            assert position["y"] >= anchor["y"] + anchor["height"]
            expect(tooltip).to_be_in_viewport(ratio=1)
            runtime = page.locator(".home-runtime")
            hold(runtime)
            expect(tooltip).to_have_text("Running")
            position = tooltip.bounding_box()
            anchor = runtime.bounding_box()
            assert position and anchor
            if above:
                assert position["y"] + position["height"] <= anchor["y"]
            else:
                assert position["y"] >= anchor["y"] + anchor["height"]
            hold(page.locator(".home-players"))
            expect(tooltip).to_have_text("Finch, Moss")
            hold(page.get_by_role("link", name="Mods", exact=True))
            expect(tooltip).to_contain_text("View installed mods")
            page.locator("h1").tap()
            expect(tooltip).to_have_count(0)
        page.route(f"**{APP_URL}", lambda route: route.fulfill(body="Survival"))
        page.locator(".home-app").tap(position={"x": 3, "y": 10})
        page.wait_for_url(f"**{APP_URL}")
        page.goto(base_url)
        page.route(f"**{NODE.url}", lambda route: route.fulfill(body="Monitoring"))
        status.tap()
        page.wait_for_url(f"**{NODE.url}")


def test_long_player_list_remains_readable_on_a_small_screen(
    home_server: tuple[str, ModWebService],
    browser: Browser,
) -> None:
    base_url, service = home_server
    players = tuple(f"LongPlayerName{number:03d}" for number in range(100))
    entry = replace(
        ENTRY,
        player_count=len(players),
        player_capacity=150,
        connected_player_names=players,
    )
    connecting = replace(
        SNAPSHOT, availability=RemoteNodeAvailability.CONNECTING, app_entries=(entry,)
    )
    with (
        patch.object(service, "_remote_node_monitor_snapshot", return_value=connecting),
        patch.object(
            service, "_subscribe_remote_node_monitor", return_value=lambda: None
        ),
        browser.new_page(
            extra_http_headers={"x-test-auth": "yes"},
            viewport={"width": 320, "height": 480},
        ) as page,
    ):
        page.set_default_timeout(5_000)
        page.goto(base_url)
        summary = page.locator(".home-summary")
        expect(summary).to_contain_text("Connecting")
        expect(page.locator(".home-node .home-ping")).to_have_count(0)
        expect(summary).not_to_contain_text("running")
        trigger = page.locator(".home-players")
        tooltip = page.get_by_role("tooltip")
        trigger.hover()
        expect(tooltip).to_contain_text(players[-1])
        assert tooltip.evaluate("""el => {
            const rect = el.getBoundingClientRect();
            return rect.top >= 0 && rect.bottom <= innerHeight && el.scrollHeight > el.clientHeight;
        }""")
        tooltip.hover()
        page.mouse.wheel(0, 120)
        page.wait_for_function("document.querySelector(':popover-open')?.scrollTop > 0")
        page.mouse.move(0, 0)
        expect(tooltip).to_have_count(0)
        trigger.focus()
        expect(tooltip).to_be_visible()
        assert tooltip.evaluate("el => el.scrollTop") == 0
        page.keyboard.press("End")
        assert tooltip.evaluate(
            "el => el.scrollHeight - el.scrollTop <= el.clientHeight + 1"
        )
        page.keyboard.press("Escape")
        expect(tooltip).to_have_count(0)
        expect(trigger).to_be_focused()
