"""Opt-in Chromium checks against the compiled sign-in page and real auth routes."""

from __future__ import annotations

import os
import socket
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

import config
from checks.browser_layout import assert_connected, assert_flush_toggle, swipe, touch_at
from checks.browser_layout import browser as browser
from checks.browser_layout import page as page
from checks.browser_server import live_server
from checks.signin_helpers import SignInFixture
from checks.signin_helpers import dashboard as dashboard
from checks.signin_helpers import signin as signin
from deployment_metadata import DeploymentMetadata
from mod_web_auth import _SESSION_COOKIE_NAME
from node_api.service import PortalNodeLatencyProbe
from web_api.signin_routes import (
    SignInAdministrator,
    SignInAdministratorGroup,
    SignInNode,
)
from web_dash.remote_node_monitor import (
    RemoteNodeAvailability,
    RemoteNodeMonitorSnapshot,
)
from web_dash.service import ModWebService
from web_dash.types import ModWebNodeLink

pytestmark = pytest.mark.skipif(
    not os.environ.get("YUKIBOT_SIGNIN_BROWSER"), reason="Opt-in Chromium sign-in check"
)
type BrowserFixture = tuple[str, ModWebService]

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Page


def _save_screenshot(page: Page, tmp_path: Path, filename: str) -> None:
    directory = Path(os.environ.get("YUKIBOT_SCREENSHOT_DIR", str(tmp_path)))
    directory.mkdir(parents=True, exist_ok=True)
    page.screenshot(
        path=str(directory / filename), full_page=True, animations="disabled"
    )


@pytest.fixture
def browser_server(dashboard: SignInFixture) -> Iterator[BrowserFixture]:
    client, service = dashboard
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base_url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        service._auth._config = replace(
            service._auth._config, redirect_url=f"{base_url}/auth/discord/callback"
        )
        current = ModWebNodeLink(
            "portal", "Portal", "/", f"{base_url}/api/node", "/api/node", True
        )
        remote_nodes = tuple(
            replace(current, node_name=label.lower(), label=label, is_current=False)
            for label in ("Yuki", "Erin")
        )

        def snapshot(*, node: ModWebNodeLink) -> RemoteNodeMonitorSnapshot:
            return RemoteNodeMonitorSnapshot(
                node=node, availability=RemoteNodeAvailability.ONLINE
            )

        with (
            patch.object(
                config,
                "ACTIVE_BOT_PROFILE",
                config.BOT_PROFILES[config.BotProfileName.PORTAL],
            ),
            patch.object(service, "_node_links", return_value=(current, *remote_nodes)),
            patch.object(
                service, "_remote_node_monitor_snapshot", side_effect=snapshot
            ),
            patch.object(
                service._node_api, "portal_node_latency_probes_async", return_value={}
            ),
            live_server(client, sock),
        ):
            yield base_url, service


@pytest.mark.parametrize("width", [320, 390, 768, 1440])
@pytest.mark.parametrize("mode", ["discord", "development", "unavailable"])
def test_layout_and_native_signin(
    browser_server: BrowserFixture,
    browser: Browser,
    width: int,
    mode: Literal["discord", "development", "unavailable"],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from playwright.sync_api import expect

    base_url, service = browser_server
    revision = "89c2549abcdef0123456789abcdef0123456789a"
    if mode == "discord":
        monkeypatch.setattr(
            config,
            "MOD_WEB_DEPLOYMENT_METADATA",
            DeploymentMetadata(
                revision=revision,
                deployed_at=datetime(2026, 7, 31, 4, 30, tzinfo=timezone.utc),
                target_name="portal",
                version="v2026.07.31.1",
            ),
        )
    service._auth._config = replace(
        service._auth._config,
        discord_client_id=None
        if mode == "unavailable"
        else service._auth._config.discord_client_id,
        bypass_enabled=mode == "development",
    )
    destination = "/?tab=apps&dev_api=1"
    with browser.new_page(
        viewport={"width": width, "height": 1000}, has_touch=width < 768
    ) as page:
        errors: list[str] = []
        requests: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda request: requests.append(request.url))
        page.goto(f"{base_url}/auth/signin?{urlencode({'next_path': destination})}")
        expect(page.get_by_role("heading", level=1)).to_have_text(
            "Login Unavailable" if mode == "unavailable" else "Yukibot Login"
        )
        expect(page.locator(".site-header")).to_have_count(0)
        expect(page.get_by_role("link", name="About", exact=True)).to_be_visible()
        expect(page.get_by_text("Root Riley", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Portal", exact=True)).to_have_count(0)
        for label in ("Yuki", "Erin"):
            badge = page.get_by_role("button", name=label, exact=True)
            expect(badge).to_be_visible()
            expect(badge).to_have_accessible_description("Alive")
            avatar = badge.locator("img")
            expect(avatar).to_have_attribute(
                "src", service._node_bot_avatar_uri(node_name=label.lower())
            )
            expect(avatar).to_be_visible()
            expect(avatar).to_have_js_property("complete", True)
            assert avatar.evaluate("image => image.complete && image.naturalWidth > 0")
        # Both bots use the same bundled fallback when Discord artwork is unavailable.
        assert sum("/mod-web/assets/avatars/" in url for url in requests) == 1
        badges = page.get_by_role("group", name="Node status", exact=True).locator(
            ".node-status"
        )
        footer = page.get_by_role("navigation", name="Project information")
        links = footer.get_by_role("link")
        expect(links).to_have_text(
            ["About", "GitHub", revision[:7]]
            if mode == "discord"
            else ["About", "GitHub"]
        )
        assert_connected(*links.all())
        panel = page.locator(".signin-panel").bounding_box()
        assert panel is not None
        for row in (badges, links):
            first, last = row.first.bounding_box(), row.last.bounding_box()
            assert first is not None and last is not None
            assert (first["x"] + last["x"] + last["width"]) / 2 == pytest.approx(
                panel["x"] + panel["width"] / 2, abs=1
            )
        expect(page.get_by_role("button", name="Pat the cat")).to_be_visible()
        expect(page.get_by_role("button", name="Nudge the star")).to_be_visible()
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        assert not any("socket.io" in url or "_nicegui" in url for url in requests)
        _save_screenshot(page, tmp_path, f"signin-{mode}-{width}.png")
        if mode == "discord":
            build = footer.get_by_role("link", name=f"Build {revision[:7]}")
            expect(build).to_have_attribute("target", "_blank")
            expect(build).to_have_attribute(
                "href", f"https://github.com/APasz/Yukibot/commit/{revision}"
            )
            if width < 768:
                build.focus()
            else:
                build.hover()
            details = footer.get_by_role("tooltip")
            expect(details).to_be_visible()
            expect(details).to_contain_text(revision)
            expect(details).to_contain_text("v2026.07.31.1")
            expect(details.locator("time")).to_have_attribute(
                "datetime", "2026-07-31T04:30:00Z"
            )
            expect(details).to_be_in_viewport(ratio=1)
            assert details.evaluate("hint => hint.scrollWidth <= hint.clientWidth")
            _save_screenshot(page, tmp_path, f"signin-build-{width}.png")
            page.keyboard.press("Escape")
            expect(details).to_be_hidden()
        if mode == "unavailable":
            expect(page.get_by_label("Remember me", exact=True)).to_have_count(0)
            expect(page.get_by_text("Callback URL", exact=True)).to_be_visible()
        else:
            expect(
                page.get_by_text("Manage game servers and use dashboard tools")
            ).to_be_visible()
            remember = page.get_by_label("Remember me", exact=True)
            expect(remember).not_to_be_checked()
            expect(remember).to_have_accessible_description(
                "Stay signed in for 30 days. Use only on a private device"
            )
            assert_connected(
                remember, page.locator(".signin-panel button.primary"), divider=1
            )
            if width < 768:
                remember.tap()
            else:
                remember.click()
            expect(remember).to_be_checked()
            remember.press("Enter")
            expect(remember).to_be_checked()
            page.keyboard.press("Space")
            expect(remember).not_to_be_checked()
            page.keyboard.press("Space")
            expect(remember).to_be_checked()
            if mode == "development":
                trigger = page.get_by_role("button", name="Sign in as…", exact=True)
                picker = page.get_by_role("group", name="Permission level")
                expect(picker).to_be_hidden()
                trigger.click()
                expect(picker).to_be_visible()
                api_toggle = page.get_by_label("Show API pill on app lists", exact=True)
                expect(api_toggle).to_be_checked()
                api_toggle.uncheck()
                api_toggle.press("Enter")
                expect(picker).to_be_visible()
                page.keyboard.press("Escape")
                expect(picker).to_be_hidden()
                expect(trigger).to_be_focused()
                page.keyboard.press("Enter")
                expect(api_toggle).not_to_be_checked()
                _save_screenshot(page, tmp_path, f"signin-picker-{width}.png")
                page.get_by_role("button", name="Sign in Sudo", exact=True).click()
                page.wait_for_url(f"{base_url}/?tab=apps")
                cookie = next(
                    cookie
                    for cookie in page.context.cookies()
                    if cookie.get("name") == _SESSION_COOKIE_NAME
                )
                assert cookie.get("httpOnly") and cookie.get("sameSite") == "Lax"
                assert cookie.get("expires", 0) > time.time() + 29 * 24 * 60 * 60
                page.goto(f"{base_url}/auth/signin?next_path=%2F%3Freturned%3D1")
                page.wait_for_url(f"{base_url}/?returned=1")
            else:
                page.route(
                    "**/auth/login?*",
                    lambda route: route.fulfill(
                        content_type="text/html", body="Signed in"
                    ),
                )
                submit = page.get_by_role(
                    "button", name="Sign in with Discord", exact=True
                )
                logo = submit.locator("svg")
                expect(logo).to_be_visible()
                expect(logo).to_have_attribute("aria-hidden", "true")
                expect(logo).to_have_css(
                    "fill", submit.evaluate("button => getComputedStyle(button).color")
                )
                expect(
                    page.locator('[name="level"], [name="show_api_actions"]')
                ).to_have_count(0)
                submit.hover()
                expect(page.get_by_role("tooltip")).to_contain_text(
                    "never your password"
                )
                submit.focus()
                page.keyboard.press("Enter")
                page.wait_for_url("**/auth/login?*")
                query = parse_qs(urlsplit(page.url).query)
                assert query == {"next_path": [destination], "remember": ["true"]}
        assert not errors


@pytest.mark.parametrize("development", [False, True], ids=["discord", "development"])
@pytest.mark.parametrize("touch", [False, True], ids=["mouse", "touch"])
def test_remember_latch_drag(
    browser_server: BrowserFixture,
    browser: Browser,
    development: bool,
    touch: bool,
) -> None:
    from playwright.sync_api import expect

    base_url, service = browser_server
    service._auth._config = replace(service._auth._config, bypass_enabled=development)
    with browser.new_page(
        viewport={"width": 320 if touch else 768, "height": 380},
        has_touch=touch,
        reduced_motion="reduce",
    ) as page:
        page.goto(base_url + "/auth/signin")
        remember = page.get_by_role("checkbox", name="Remember me")
        label = page.locator(".latch").filter(has=remember)
        rail = label.locator(".toggle-rail")
        thumb = rail.locator(".thumb")
        mark = rail.locator(".mark")
        track, start, center = remember.bounding_box(), thumb.bounding_box(), mark.bounding_box()
        assert track and start and center
        assert start["x"] == track["x"]
        assert start["width"] == pytest.approx(track["width"] / 2, abs=0.5)
        assert start["height"] == 10
        assert start["y"] + start["height"] == track["y"] + track["height"]
        assert center["x"] + center["width"] / 2 == pytest.approx(track["x"] + start["width"] / 2, abs=0.5)
        assert_flush_toggle(label, checked=False)
        symbol = mark.locator("path")
        cross = symbol.get_attribute("d")
        assert cross
        assert label.evaluate("el => el.scrollWidth <= el.clientWidth")
        travel = track["width"] - start["width"]
        x = start["x"] + start["width"] / 2
        y = start["y"] + start["height"] / 2
        session = page.context.new_cdp_session(page) if touch else None

        def drag(origin: float, distance: float) -> None:
            if session:
                swipe(session, x=origin, y=y, dx=distance, dy=0)
            else:
                page.mouse.move(origin, y)
                page.mouse.down()
                page.mouse.move(origin + distance, y, steps=5)
                page.mouse.up()

        drag(x, travel / 3)
        expect(remember).not_to_be_checked()
        drag(x, track["width"])
        expect(remember).to_be_checked()
        end = thumb.bounding_box()
        assert end and end["x"] == pytest.approx(start["x"] + travel, abs=0.5)
        assert end["x"] + end["width"] == pytest.approx(track["x"] + track["width"], abs=0.5)
        active_mark = mark.bounding_box()
        assert active_mark and active_mark["x"] >= end["x"]
        assert_flush_toggle(label, checked=True)
        expect(symbol).not_to_have_attribute("d", cross)
        assert (
            remember.evaluate("input => new FormData(input.form).get(input.name)")
            == "true"
        )
        drag(x + travel, -travel)
        expect(remember).not_to_be_checked()
        assert thumb.bounding_box() == start
        assert_flush_toggle(label, checked=False)
        expect(symbol).to_have_attribute("d", cross)
        assert remember.evaluate("input => !new FormData(input.form).has(input.name)")
        if session:
            swipe(session, x=x, y=y, dx=4, dy=-80)
            page.wait_for_function("scrollY > 0")
            expect(remember).not_to_be_checked()
        else:
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(x + travel, y, steps=4)
            expect(remember).not_to_be_checked()
            assert_flush_toggle(label, checked=True)
            page.evaluate("window.dispatchEvent(new Event('blur'))")
            page.mouse.up()
            expect(remember).not_to_be_checked()
            assert_flush_toggle(label, checked=False)
            remember.press("Space")
            expect(remember).to_be_checked()
            remember.uncheck()
        expect(page.get_by_role("group", name="Permission level")).to_be_hidden()
        expect(page).to_have_url(base_url + "/auth/signin")


def test_latch_distinguishes_touch_help_from_drag(
    browser_server: BrowserFixture, browser: Browser
) -> None:
    from playwright.sync_api import expect

    base_url, _ = browser_server
    with browser.new_page(
        has_touch=True, viewport={"width": 320, "height": 568}
    ) as page:
        page.clock.install()
        page.goto(base_url + "/auth/signin")
        remember = page.get_by_role("checkbox", name="Remember me")
        hint = page.get_by_role("tooltip")
        label = page.locator(".latch").filter(has=remember)
        thumb = label.locator(".thumb").bounding_box()
        track = remember.bounding_box()
        assert thumb and track
        touch = page.context.new_cdp_session(page)
        x = thumb["x"] + thumb["width"] / 2
        y = thumb["y"] + thumb["height"] / 2
        travel = track["width"] - thumb["width"]

        with touch_at(touch, x, y):
            page.clock.fast_forward(500)
        expect(hint).to_contain_text("30 days")
        expect(remember).not_to_be_checked()
        page.keyboard.press("Escape")

        with touch_at(touch, x, y, cancel=True) as move:
            move(travel, 0)
        expect(remember).not_to_be_checked()
        assert_flush_toggle(label, checked=False)

        with touch_at(touch, x, y) as move:
            move(travel / 3, 0)
            page.clock.fast_forward(500)
            expect(hint).to_be_hidden()
            move(travel, 0)
        expect(remember).to_be_checked()
        expect(hint).to_be_hidden()

        with touch_at(touch, x + travel, y) as move:
            page.clock.fast_forward(500)
            expect(hint).to_be_visible()
            move(-travel, 0)
        expect(remember).not_to_be_checked()
        expect(hint).to_be_hidden()


def test_permission_picker_with_large_text_and_partial_scroll(
    browser_server: BrowserFixture,
    page: Page,
) -> None:
    from playwright.sync_api import expect

    base_url, service = browser_server
    service._auth._config = replace(service._auth._config, bypass_enabled=True)
    page.set_viewport_size({"width": 320, "height": 480})
    page.goto(base_url + "/auth/signin")
    page.evaluate("document.documentElement.style.fontSize = '200%'")
    trigger = page.get_by_role("button", name="Sign in as…")
    remember = page.get_by_role("checkbox", name="Remember me")
    assert_connected(remember, trigger, stacked=True, divider=1)
    trigger.evaluate("button => scrollBy(0, button.getBoundingClientRect().top + 8)")
    bounds = trigger.bounding_box()
    assert bounds and bounds["y"] < 0
    page.mouse.click(
        bounds["x"] + bounds["width"] / 2, bounds["y"] + bounds["height"] / 2
    )
    picker = page.get_by_role("group", name="Permission level")
    expect(picker).to_be_in_viewport(ratio=1)
    expect(trigger).to_have_attribute("aria-expanded", "true")
    levels = picker.get_by_role("button")
    assert levels.evaluate_all("""levels => levels.every(button =>
        button.scrollWidth <= button.clientWidth &&
        button.offsetHeight < 2 * parseFloat(getComputedStyle(button).lineHeight))""")
    expect(page.locator("html")).to_have_js_property("scrollWidth", 320)


def test_signin_cat_and_keyboard_navigation(
    browser_server: BrowserFixture, browser: Browser
) -> None:
    from playwright.sync_api import expect

    base_url, service = browser_server
    service._auth._config = replace(service._auth._config, bypass_enabled=True)
    with browser.new_page(
        viewport={"width": 320, "height": 568}, has_touch=True, reduced_motion="reduce"
    ) as page:
        page.goto(base_url + "/auth/signin")
        trigger = page.get_by_role("button", name="Sign in as…")
        expect(trigger).to_be_visible()
        bounds = trigger.bounding_box()
        page.get_by_role("button", name="Pat the cat").tap()
        expect(page.locator('[data-part="heart"]')).to_be_visible()
        star = page.get_by_role("button", name="Nudge the star")
        star.focus()
        page.keyboard.press("Enter")
        expect(page.locator('[data-part="star"]')).to_have_count(0)
        assert trigger.bounding_box() == bounds

        page.keyboard.press("Tab")
        remember = page.get_by_role("checkbox", name="Remember me")
        expect(remember).to_be_focused()
        expect(remember).not_to_be_checked()
        hint = page.get_by_role("tooltip")
        expect(hint).to_contain_text("30 days")
        page.keyboard.press("Tab")
        expect(trigger).to_be_focused()
        expect(hint).to_be_hidden(timeout=1000)
        page.keyboard.press("Enter")
        page.keyboard.press("Tab")
        expect(page.get_by_role("button", name="Sign in Guest")).to_be_focused()
        page.get_by_role("heading", level=1).tap()
        expect(page.get_by_role("group", name="Permission level")).to_be_hidden()


@pytest.mark.parametrize(
    "availability, latency_ms, label, border_token",
    [
        (RemoteNodeAvailability.ONLINE, 20, "Alive", "--mod-border"),
        (RemoteNodeAvailability.OFFLINE, 20, "Down", "--mod-negative"),
        (RemoteNodeAvailability.ONLINE, 500, "High latency", "--mod-warning"),
        (RemoteNodeAvailability.CONNECTING, None, "Checking…", "--mod-info"),
    ],
)
def test_node_badges_reflect_connection_health(
    browser_server: BrowserFixture,
    browser: Browser,
    availability: RemoteNodeAvailability,
    latency_ms: int | None,
    label: str,
    border_token: Literal[
        "--mod-border", "--mod-negative", "--mod-warning", "--mod-info"
    ],
    tmp_path: Path,
) -> None:
    from playwright.sync_api import expect

    base_url, service = browser_server

    def snapshot(*, node: ModWebNodeLink) -> RemoteNodeMonitorSnapshot:
        return RemoteNodeMonitorSnapshot(node=node, availability=availability)

    with (
        patch.object(service, "_remote_node_monitor_snapshot", side_effect=snapshot),
        patch.object(
            service._node_api,
            "portal_node_latency_probes_async",
            return_value=dict.fromkeys(("yuki", "erin"), PortalNodeLatencyProbe(latency_ms, None, None)),
        ),
        browser.new_page(viewport={"width": 390, "height": 1000}) as page,
    ):
        page.goto(f"{base_url}/auth/signin")
        badge = page.get_by_role("button", name="Yuki", exact=True)
        expect(badge).to_be_visible()
        expect(badge).to_have_accessible_description(label)
        expect(badge.locator(".badge-label")).to_have_text("Yuki")
        expect(badge.locator("svg")).to_have_count(1)
        expect(badge.locator("img")).to_have_js_property("complete", True)
        assert badge.evaluate(
            """(element, token) => {
            const probe = document.createElement('span');
            probe.style.color = `var(${token})`;
            element.append(probe);
            const expected = getComputedStyle(probe).color;
            probe.style.color = 'var(--mod-border)';
            const neutral = getComputedStyle(probe).color;
            probe.remove();
            const style = getComputedStyle(element);
            return style.borderTopColor === expected &&
                [style.borderLeftColor, style.borderRightColor, style.borderBottomColor]
                    .every(colour => colour === neutral);
            }""",
            border_token,
        )
        _save_screenshot(
            page, tmp_path, f"signin-node-{availability.value}-{latency_ms}.png"
        )
        tooltip = badge.locator("..").get_by_role("tooltip")
        badge.hover()
        expect(tooltip).to_be_visible()
        expect(tooltip).to_have_text(label)
        page.keyboard.press("Escape")
        expect(tooltip).to_be_hidden()
        badge.focus()
        expect(tooltip).to_be_visible()
        page.keyboard.press("Escape")
        expect(tooltip).to_be_hidden()
        badge.click()
        expect(tooltip).to_be_visible()
        page.get_by_role("heading", level=1).click()
        expect(tooltip).to_be_hidden()


def test_node_status_changes_keep_badge_dimensions(
    browser_server: BrowserFixture,
    browser: Browser,
) -> None:
    from playwright.sync_api import expect

    base_url, service = browser_server
    node = SignInNode(
        name="yuki",
        label="Yuki",
        state="alive",
        avatar_uri=service._node_bot_avatar_uri(node_name="yuki"),
    )
    with browser.new_page(viewport={"width": 320, "height": 1000}) as page:
        page.clock.install()
        page.route(
            "**/api/signin/nodes",
            lambda route: route.fulfill(json=[node.model_dump(mode="json")]),
        )
        page.goto(f"{base_url}/auth/signin")
        badge = page.get_by_role("button", name="Yuki", exact=True)
        expect(badge).to_have_accessible_description("Alive")
        initial_bounds = badge.bounding_box()
        assert initial_bounds is not None
        for state, label in (
            ("down", "Down"),
            ("checking", "Checking…"),
            ("degraded", "High latency"),
            ("alive", "Alive"),
        ):
            node = node.model_copy(update={"state": state})
            page.clock.fast_forward(15_000)
            expect(badge).to_have_accessible_description(label)
            assert badge.bounding_box() == initial_bounds


def test_long_administrator_name_keeps_avatar_square(
    browser_server: BrowserFixture,
    browser: Browser,
    tmp_path: Path,
) -> None:
    from playwright.sync_api import expect

    base_url, service = browser_server
    configuration = service.sign_in_configuration("/").model_copy(
        update={
            "administrator_groups": (
                SignInAdministratorGroup(
                    label="Admin",
                    administrators=(
                        SignInAdministrator(
                            display_name="Administrator" * 20,
                            avatar_uri=service._node_bot_avatar_uri(node_name="yuki"),
                        ),
                    ),
                ),
            ),
        }
    )
    with browser.new_page(viewport={"width": 320, "height": 1000}) as page:
        page.route(
            "**/api/signin/config?*",
            lambda route: route.fulfill(json=configuration.model_dump(mode="json")),
        )
        page.goto(f"{base_url}/auth/signin")
        avatar = page.get_by_role("region", name="Need access?", exact=True).locator(
            "img"
        )
        expect(avatar).to_be_visible()
        bounds = avatar.bounding_box()
        assert bounds is not None and bounds["width"] == bounds["height"]
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        _save_screenshot(page, tmp_path, "signin-long-administrator-320.png")


def test_header_remains_on_about_page(
    browser_server: BrowserFixture, page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect

    base_url, _ = browser_server
    revision = "abcdef1234567890"
    monkeypatch.setattr(config, "MOD_WEB_BUILD_SHA", revision)
    page.goto(f"{base_url}/auth/about")
    expect(page.locator(".site-header")).to_be_visible()
    expect(page.get_by_role("link", name="Yukibot", exact=True)).to_be_visible()
    build = page.get_by_role("button", name=f"Build {revision[:7]}")
    build.click()
    expect(page.get_by_role("tooltip")).to_have_text(revision)


def test_slow_node_status_does_not_block_signin(
    browser_server: BrowserFixture, page: Page
) -> None:
    from playwright.sync_api import Route, expect

    base_url, _ = browser_server
    deferred: list[Route] = []
    page.clock.install()
    page.route("**/api/signin/nodes", lambda route: deferred.append(route), times=1)
    page.goto(f"{base_url}/auth/signin")
    expect(
        page.get_by_role("button", name="Sign in with Discord", exact=True)
    ).to_be_enabled()
    expect(page.get_by_text("Checking node status…", exact=True)).to_be_visible()
    assert deferred
    deferred.pop().fulfill(status=503, json={"detail": "Unavailable"})
    unavailable = page.get_by_text("Node status unavailable", exact=True)
    expect(unavailable).to_be_visible()
    expect(
        page.get_by_role("button", name="Sign in with Discord", exact=True)
    ).to_be_enabled()
    page.clock.fast_forward(15_000)
    expect(unavailable).to_be_visible()
    with page.expect_response("**/api/signin/nodes", timeout=5_000):
        page.clock.fast_forward(15_000)
    expect(page.get_by_role("button", name="Yuki", exact=True)).to_be_visible()


def test_empty_node_list_does_not_remain_loading(
    browser_server: BrowserFixture,
    page: Page,
) -> None:
    from playwright.sync_api import expect

    base_url, service = browser_server
    portal = next(node for node in service._node_links() if node.is_current)
    with patch.object(service, "_node_links", return_value=(portal,)):
        with page.expect_response("**/api/signin/nodes"):
            page.goto(f"{base_url}/auth/signin")
        expect(page.get_by_role("group", name="Node status", exact=True)).to_have_count(
            0
        )
        expect(
            page.get_by_role("button", name="Sign in with Discord", exact=True)
        ).to_be_enabled()


def test_configuration_retry_and_error_text_are_safe(
    browser_server: BrowserFixture,
    page: Page,
) -> None:
    from playwright.sync_api import Route, expect

    base_url, _ = browser_server
    attempts = 0

    def configuration(route: Route) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            route.fulfill(status=503, json={"detail": "Unavailable"})
        else:
            route.continue_()

    page.route("**/api/signin/config?*", configuration)
    detail = '<img src=x onerror="window.compromised=true">'
    page.goto(f"{base_url}/auth/error?{urlencode({'detail': detail})}")
    expect(
        page.get_by_role("region", name="Notifications", exact=True)
        .get_by_role("article")
        .filter(has_text="Unable to load sign-in options")
    ).to_be_visible()
    page.get_by_role("button", name="Retry", exact=True).click()
    expect(
        page.get_by_role("button", name="Sign in with Discord", exact=True)
    ).to_be_visible()
    assert attempts == 2
    expect(
        page.get_by_role("article", name="Discord sign-in failed", exact=True)
    ).to_contain_text(detail)
    alert = page.get_by_role("article", name="Discord sign-in failed", exact=True)
    assert alert.locator(".message").evaluate(
        "element => getComputedStyle(element).color === "
        "getComputedStyle(document.querySelector('.signin-heading p')).color"
    )
    assert page.locator("img[src=x]").count() == 0
    assert page.evaluate("window.compromised === undefined")
    page.get_by_role("link", name="Retry", exact=True).click()
    page.wait_for_url(f"{base_url}/auth/signin?next_path=%2F")
    expect(
        page.get_by_role("heading", name="Discord sign-in failed", exact=True)
    ).to_have_count(0)


def test_node_polling_and_cat_redraws_pause_in_hidden_tabs(
    browser_server: BrowserFixture, page: Page
) -> None:
    from playwright.sync_api import Route, expect

    base_url, service = browser_server
    requests = 0

    def nodes(route: Route) -> None:
        nonlocal requests
        requests += 1
        route.fulfill(
            json=[
                SignInNode(
                    name="yuki",
                    label=f"Yuki {requests}",
                    state="alive",
                    avatar_uri=service._node_bot_avatar_uri(node_name="yuki"),
                ).model_dump(mode="json")
            ]
        )

    page.clock.install()
    page.route("**/api/signin/nodes", nodes)
    page.goto(f"{base_url}/auth/signin")
    expect(page.get_by_role("button", name="Yuki 1", exact=True)).to_be_visible()
    drawing = page.locator(".yb-drawing > svg").element_handle()
    page.evaluate(
        "Object.defineProperty(document, 'hidden', {configurable: true, value: true}); document.dispatchEvent(new Event('visibilitychange'))"
    )
    page.clock.fast_forward(45_000)
    assert requests == 1
    assert drawing.evaluate("svg => svg.isConnected")
    page.evaluate(
        "Object.defineProperty(document, 'hidden', {configurable: true, value: false}); document.dispatchEvent(new Event('visibilitychange'))"
    )
    expect(page.get_by_role("button", name="Yuki 2", exact=True)).to_be_visible()


def test_error_retry_keeps_destination_before_configuration_loads(
    browser_server: BrowserFixture,
    page: Page,
) -> None:
    from playwright.sync_api import Route, expect

    base_url, _ = browser_server
    deferred: list[Route] = []
    destination = "/mod-web/nodes/erin/mods/ul?tab=mods"
    page.route("**/api/signin/config?*", lambda route: deferred.append(route))
    page.goto(
        f"{base_url}/auth/error?{urlencode({'next_path': destination, 'remember': 'true'})}"
    )
    expected = (
        f"/auth/signin?{urlencode({'next_path': destination, 'remember': 'true'})}"
    )
    expect(page.get_by_role("link", name="Retry", exact=True)).to_have_attribute(
        "href", expected
    )
    assert deferred
    deferred.pop().continue_()
    expect(page.get_by_label("Remember me", exact=True)).to_be_checked()
    page.get_by_label("Remember me", exact=True).uncheck()
    expect(page.get_by_role("link", name="Retry", exact=True)).to_have_attribute(
        "href", f"/auth/signin?{urlencode({'next_path': destination})}"
    )
    page.get_by_role("button", name="Dismiss notification", exact=True).click()
    page.get_by_label("Remember me", exact=True).check()
    expect(
        page.get_by_role("region", name="Notifications").get_by_role("article")
    ).to_have_count(0)


def test_hiding_the_page_cancels_an_inflight_status_request(
    browser_server: BrowserFixture,
    page: Page,
) -> None:
    from playwright.sync_api import Route, expect

    base_url, service = browser_server
    deferred: list[Route] = []
    requests = 0

    def nodes(route: Route) -> None:
        nonlocal requests
        requests += 1
        if requests == 1:
            deferred.append(route)
        else:
            route.fulfill(
                json=[
                    SignInNode(
                        name="yuki",
                        label="Resumed Yuki",
                        state="alive",
                        avatar_uri=service._node_bot_avatar_uri(node_name="yuki"),
                    ).model_dump(mode="json")
                ]
            )

    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/api/signin/nodes", nodes)
    page.goto(f"{base_url}/auth/signin")
    expect(
        page.get_by_role("button", name="Sign in with Discord", exact=True)
    ).to_be_enabled()
    assert deferred
    with page.expect_event(
        "requestfailed",
        predicate=lambda request: request.url.endswith("/api/signin/nodes"),
    ):
        page.evaluate(
            "Object.defineProperty(document, 'hidden', {configurable: true, value: true}); document.dispatchEvent(new Event('visibilitychange'))"
        )
    expect(page.get_by_text("Node status unavailable", exact=True)).to_have_count(0)
    page.evaluate(
        "Object.defineProperty(document, 'hidden', {configurable: true, value: false}); document.dispatchEvent(new Event('visibilitychange'))"
    )
    expect(page.get_by_role("button", name="Resumed Yuki", exact=True)).to_be_visible()
    assert requests == 2 and not errors


def test_root_signin_returns_to_private_chat_preview(
    browser_server: BrowserFixture, page: Page
) -> None:
    from playwright.sync_api import expect

    base_url, service = browser_server
    service._auth._config = replace(service._auth._config, bypass_enabled=True)
    destination = "/mod-web/dev/chat"
    with patch.object(config, "INDEV", True):
        page.set_default_timeout(5000)
        page.goto(base_url + destination)
        page.get_by_role("button", name="Sign in as…", exact=True).click()
        sign_in = page.get_by_role("button", name="Sign in Root", exact=True)
        expect(sign_in).to_be_visible()
        assert parse_qs(urlsplit(page.url).query)["next_path"] == [destination]
        expect(page.get_by_role("link", name="Dev Previews")).to_have_count(0)
        sign_in.click()
        expect(page).to_have_url(base_url + destination)
        expect(page.locator(".chat-message")).to_have_count(1)
        page.get_by_role("link", name="Dev Previews").click()
        expect(page.get_by_role("link", name="Chat preview")).to_have_attribute(
            "href", destination
        )
