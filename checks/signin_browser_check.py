"""Opt-in Chromium checks against the compiled sign-in page and real auth routes."""

from __future__ import annotations

import os
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from unittest.mock import patch
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import pytest
import uvicorn

import config
from checks.signin_check import SignInFixture
from checks.signin_check import dashboard as dashboard
from checks.signin_check import signin as signin
from mod_web_auth import _SESSION_COOKIE_NAME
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
    from playwright.sync_api import Page


def _save_screenshot(page: Page, tmp_path: Path, filename: str) -> None:
    directory = Path(os.environ.get("YUKIBOT_SCREENSHOT_DIR", str(tmp_path)))
    directory.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(directory / filename), full_page=True)


@pytest.fixture
def browser_server(dashboard: SignInFixture) -> Iterator[BrowserFixture]:
    client, service = dashboard
    server = uvicorn.Server(
        uvicorn.Config(client.app, host="127.0.0.1", port=0, log_level="error")
    )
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

        def avatar(*, node_name: str) -> str:
            svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" width="34" height="34">'
                '<rect width="34" height="34" fill="#3b164d"/>'
                f'<text x="17" y="23" text-anchor="middle" fill="white">{node_name[0].upper()}</text>'
                "</svg>"
            )
            return f"data:image/svg+xml,{quote(svg, safe='')}"

        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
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
            patch.object(service, "_node_bot_avatar_uri", side_effect=avatar),
            patch.object(
                service._node_api, "portal_node_latencies_async", return_value={}
            ),
        ):
            thread.start()
            deadline = time.monotonic() + 10
            try:
                while not server.started:
                    if time.monotonic() > deadline:
                        raise RuntimeError("Sign-in browser test server did not start.")
                    time.sleep(0.01)
                yield base_url, service
            finally:
                server.should_exit = True
                thread.join(timeout=10)
                if thread.is_alive():
                    raise RuntimeError("Sign-in browser test server did not stop.")


@pytest.mark.parametrize("width", [320, 390, 768, 1440])
@pytest.mark.parametrize("mode", ["discord", "development", "unavailable"])
def test_layout_and_native_signin(
    browser_server: BrowserFixture,
    width: int,
    mode: Literal["discord", "development", "unavailable"],
    tmp_path: Path,
) -> None:
    from playwright.sync_api import expect, sync_playwright

    base_url, service = browser_server
    service._auth._config = replace(
        service._auth._config,
        discord_client_id=None
        if mode == "unavailable"
        else service._auth._config.discord_client_id,
        bypass_enabled=mode == "development",
    )
    destination = "/?tab=apps&dev_api=1"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            context = browser.new_context(
                viewport={"width": width, "height": 1000}, has_touch=width < 768
            )
            page = context.new_page()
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
            expect(page.get_by_role("button", name="Portal", exact=True)).to_have_count(
                0
            )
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
                assert avatar.evaluate(
                    "image => image.complete && image.naturalWidth > 0"
                )
            badges = page.get_by_role("group", name="Node status", exact=True).locator(
                ".node-status"
            )
            first, last = badges.first.bounding_box(), badges.last.bounding_box()
            panel = page.locator(".signin-panel").bounding_box()
            assert first is not None and last is not None and panel is not None
            assert (
                abs(
                    (first["x"] + last["x"] + last["width"]) / 2
                    - (panel["x"] + panel["width"] / 2)
                )
                < 1
            )
            expect(
                page.get_by_text("Discord handles authentication.", exact=False)
            ).to_have_count(1 if mode == "discord" else 0)
            assert page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            assert not any("socket.io" in url or "_nicegui" in url for url in requests)
            _save_screenshot(page, tmp_path, f"signin-{mode}-{width}.png")
            if mode == "unavailable":
                expect(page.get_by_label("Remember me", exact=True)).to_have_count(0)
                expect(page.get_by_text("Callback URL", exact=True)).to_be_visible()
            else:
                remember = page.get_by_label("Remember me", exact=True)
                expect(remember).not_to_be_checked()
                remember.focus()
                page.keyboard.press("Space")
                expect(remember).to_be_checked()
                if mode == "development":
                    api_toggle = page.get_by_label(
                        "Show API pill on app lists", exact=True
                    )
                    expect(api_toggle).to_be_checked()
                    api_toggle.uncheck()
                    page.get_by_role("button", name="Sign in Sudo", exact=True).click()
                    page.wait_for_url(f"{base_url}/?tab=apps")
                    cookie = next(
                        cookie
                        for cookie in context.cookies()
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
                    page.get_by_role(
                        "button", name="Sign in with Discord", exact=True
                    ).focus()
                    page.keyboard.press("Enter")
                    page.wait_for_url("**/auth/login?*")
                    query = parse_qs(urlsplit(page.url).query)
                    assert query == {"next_path": [destination], "remember": ["true"]}
            assert not errors
        finally:
            browser.close()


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
    availability: RemoteNodeAvailability,
    latency_ms: int | None,
    label: str,
    border_token: Literal[
        "--mod-border", "--mod-negative", "--mod-warning", "--mod-info"
    ],
    tmp_path: Path,
) -> None:
    from playwright.sync_api import expect, sync_playwright

    base_url, service = browser_server

    def snapshot(*, node: ModWebNodeLink) -> RemoteNodeMonitorSnapshot:
        return RemoteNodeMonitorSnapshot(node=node, availability=availability)

    with (
        patch.object(service, "_remote_node_monitor_snapshot", side_effect=snapshot),
        patch.object(
            service._node_api,
            "portal_node_latencies_async",
            return_value={"yuki": latency_ms, "erin": latency_ms},
        ),
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page(viewport={"width": 390, "height": 1000})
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
        finally:
            browser.close()


def test_node_status_changes_keep_badge_dimensions(
    browser_server: BrowserFixture,
) -> None:
    from playwright.sync_api import expect, sync_playwright

    base_url, service = browser_server
    node = SignInNode(
        name="yuki",
        label="Yuki",
        state="alive",
        avatar_uri=service._node_bot_avatar_uri(node_name="yuki"),
    )
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page(viewport={"width": 320, "height": 1000})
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
        finally:
            browser.close()


def test_long_administrator_name_keeps_avatar_square(
    browser_server: BrowserFixture,
    tmp_path: Path,
) -> None:
    from playwright.sync_api import expect, sync_playwright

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
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page(viewport={"width": 320, "height": 1000})
            page.route(
                "**/api/signin/config?*",
                lambda route: route.fulfill(json=configuration.model_dump(mode="json")),
            )
            page.goto(f"{base_url}/auth/signin")
            avatar = page.get_by_role(
                "region", name="Need access?", exact=True
            ).locator("img")
            expect(avatar).to_be_visible()
            bounds = avatar.bounding_box()
            assert bounds is not None and bounds["width"] == bounds["height"]
            assert page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            _save_screenshot(page, tmp_path, "signin-long-administrator-320.png")
        finally:
            browser.close()


def test_header_remains_on_about_page(browser_server: BrowserFixture) -> None:
    from playwright.sync_api import expect, sync_playwright

    base_url, _ = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page()
            page.goto(f"{base_url}/auth/about")
            expect(page.locator(".site-header")).to_be_visible()
            expect(page.get_by_role("link", name="Yukibot", exact=True)).to_be_visible()
        finally:
            browser.close()


def test_slow_node_status_does_not_block_signin(browser_server: BrowserFixture) -> None:
    from playwright.sync_api import Route, expect, sync_playwright

    base_url, _ = browser_server
    deferred: list[Route] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page()
            page.route("**/api/signin/nodes", lambda route: deferred.append(route))
            page.goto(f"{base_url}/auth/signin")
            expect(
                page.get_by_role("button", name="Sign in with Discord", exact=True)
            ).to_be_enabled()
            expect(
                page.get_by_text("Checking node status…", exact=True)
            ).to_be_visible()
            assert deferred
            deferred.pop().fulfill(status=503, json={"detail": "Unavailable"})
            expect(
                page.get_by_text("Node status unavailable", exact=True)
            ).to_be_visible()
            expect(
                page.get_by_role("button", name="Sign in with Discord", exact=True)
            ).to_be_enabled()
        finally:
            browser.close()


def test_empty_node_list_does_not_remain_loading(
    browser_server: BrowserFixture,
) -> None:
    from playwright.sync_api import expect, sync_playwright

    base_url, service = browser_server
    portal = next(node for node in service._node_links() if node.is_current)
    with (
        patch.object(service, "_node_links", return_value=(portal,)),
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page()
            with page.expect_response("**/api/signin/nodes"):
                page.goto(f"{base_url}/auth/signin")
            expect(
                page.get_by_role("group", name="Node status", exact=True)
            ).to_have_count(0)
            expect(
                page.get_by_role("button", name="Sign in with Discord", exact=True)
            ).to_be_enabled()
        finally:
            browser.close()


def test_configuration_retry_and_error_text_are_safe(
    browser_server: BrowserFixture,
) -> None:
    from playwright.sync_api import Route, expect, sync_playwright

    base_url, _ = browser_server
    attempts = 0

    def configuration(route: Route) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            route.fulfill(status=503, json={"detail": "Unavailable"})
        else:
            route.continue_()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page()
            page.route("**/api/signin/config?*", configuration)
            detail = '<img src=x onerror="window.compromised=true">'
            page.goto(f"{base_url}/auth/error?{urlencode({'detail': detail})}")
            expect(
                page.get_by_role('region', name='Notifications', exact=True).get_by_role('article').filter(
                    has_text="Unable to load sign-in options"
                )
            ).to_be_visible()
            page.get_by_role("button", name="Retry", exact=True).click()
            expect(
                page.get_by_role("button", name="Sign in with Discord", exact=True)
            ).to_be_visible()
            assert attempts == 2
            expect(
                page.get_by_role('article', name='Discord sign-in failed', exact=True)
            ).to_contain_text(detail)
            alert = page.get_by_role('article', name='Discord sign-in failed', exact=True)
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
        finally:
            browser.close()


def test_node_polling_pauses_in_hidden_tabs(browser_server: BrowserFixture) -> None:
    from playwright.sync_api import Route, expect, sync_playwright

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

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page()
            page.clock.install()
            page.route("**/api/signin/nodes", nodes)
            page.goto(f"{base_url}/auth/signin")
            expect(
                page.get_by_role("button", name="Yuki 1", exact=True)
            ).to_be_visible()
            page.evaluate(
                "Object.defineProperty(document, 'hidden', {configurable: true, value: true}); document.dispatchEvent(new Event('visibilitychange'))"
            )
            page.clock.fast_forward(45_000)
            assert requests == 1
            page.evaluate(
                "Object.defineProperty(document, 'hidden', {configurable: true, value: false}); document.dispatchEvent(new Event('visibilitychange'))"
            )
            expect(
                page.get_by_role("button", name="Yuki 2", exact=True)
            ).to_be_visible()
        finally:
            browser.close()


def test_error_retry_keeps_destination_before_configuration_loads(
    browser_server: BrowserFixture,
) -> None:
    from playwright.sync_api import Route, expect, sync_playwright

    base_url, _ = browser_server
    deferred: list[Route] = []
    destination = "/mod-web/nodes/erin/mods/ul?tab=mods"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page()
            page.route("**/api/signin/config?*", lambda route: deferred.append(route))
            page.goto(
                f"{base_url}/auth/error?{urlencode({'next_path': destination, 'remember': 'true'})}"
            )
            expected = f"/auth/signin?{urlencode({'next_path': destination, 'remember': 'true'})}"
            expect(
                page.get_by_role("link", name="Retry", exact=True)
            ).to_have_attribute("href", expected)
            assert deferred
            deferred.pop().continue_()
            expect(page.get_by_label("Remember me", exact=True)).to_be_checked()
            page.get_by_label("Remember me", exact=True).uncheck()
            expect(page.get_by_role("link", name="Retry", exact=True)).to_have_attribute(
                "href", f"/auth/signin?{urlencode({'next_path': destination})}"
            )
            page.get_by_role("button", name="Dismiss notification", exact=True).click()
            page.get_by_label("Remember me", exact=True).check()
            expect(page.get_by_role("region", name="Notifications").get_by_role("article")).to_have_count(0)
        finally:
            browser.close()


def test_hiding_the_page_cancels_an_inflight_status_request(
    browser_server: BrowserFixture,
) -> None:
    from playwright.sync_api import Route, expect, sync_playwright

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

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page()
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
            expect(
                page.get_by_text("Node status unavailable", exact=True)
            ).to_have_count(0)
            page.evaluate(
                "Object.defineProperty(document, 'hidden', {configurable: true, value: false}); document.dispatchEvent(new Event('visibilitychange'))"
            )
            expect(
                page.get_by_role("button", name="Resumed Yuki", exact=True)
            ).to_be_visible()
            assert requests == 2 and not errors
        finally:
            browser.close()


def test_root_signin_returns_to_private_chat_preview(browser_server: BrowserFixture) -> None:
    from playwright.sync_api import expect, sync_playwright

    base_url, service = browser_server
    service._auth._config = replace(service._auth._config, bypass_enabled=True)
    destination = "/mod-web/dev/chat"
    with (
        patch.object(config, "INDEV", True),
        sync_playwright() as playwright,
        playwright.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")) as browser,
    ):
        page = browser.new_page()
        page.set_default_timeout(5000)
        page.goto(base_url + destination)
        sign_in = page.get_by_role("button", name="Sign in Root", exact=True)
        expect(sign_in).to_be_visible()
        assert parse_qs(urlsplit(page.url).query)["next_path"] == [destination]
        expect(page.get_by_role("link", name="Dev Previews")).to_have_count(0)
        sign_in.click()
        expect(page).to_have_url(base_url + destination)
        expect(page.locator(".chat-message")).to_have_count(1)
        page.get_by_role("link", name="Dev Previews").click()
        expect(page.get_by_role("link", name="Chat preview")).to_have_attribute("href", destination)
