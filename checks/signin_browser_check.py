"""Opt-in Chromium checks against the compiled sign-in page and real auth routes."""

from __future__ import annotations

import os
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Literal
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
import uvicorn

from checks.signin_check import SignInFixture, dashboard as dashboard, signin as signin
from mod_web_auth import _SESSION_COOKIE_NAME
from web_dash.service import ModWebService
from web_dash.types import ModWebNodeLink

pytestmark = pytest.mark.skipif(
    not os.environ.get("YUKIBOT_SIGNIN_BROWSER"), reason="Opt-in Chromium sign-in check"
)
type BrowserFixture = tuple[str, ModWebService]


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
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        with patch.object(service, "_node_links", return_value=(current,)):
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
                "Sign-in unavailable" if mode == "unavailable" else "Yukibot Web"
            )
            expect(page.get_by_role("link", name="About", exact=True)).to_be_visible()
            expect(page.get_by_text("Root Riley", exact=True)).to_be_visible()
            expect(page.get_by_text("Portal: Alive", exact=True)).to_be_visible()
            assert page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            assert not any("socket.io" in url or "_nicegui" in url for url in requests)
            directory = Path(os.environ.get("YUKIBOT_SCREENSHOT_DIR", str(tmp_path)))
            directory.mkdir(parents=True, exist_ok=True)
            page.screenshot(
                path=str(directory / f"signin-{mode}-{width}.png"), full_page=True
            )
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
                        if cookie["name"] == _SESSION_COOKIE_NAME
                    )
                    assert cookie["httpOnly"] and cookie["sameSite"] == "Lax"
                    assert cookie["expires"] > time.time() + 29 * 24 * 60 * 60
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
                page.get_by_role("alert").filter(
                    has_text="Unable to load sign-in options"
                )
            ).to_be_visible()
            page.get_by_role("button", name="Retry", exact=True).click()
            expect(
                page.get_by_role("button", name="Sign in with Discord", exact=True)
            ).to_be_visible()
            assert attempts == 2
            expect(
                page.get_by_role("alert").filter(has_text="Discord sign-in failed")
            ).to_contain_text(detail)
            assert page.locator("img[src=x]").count() == 0
            assert page.evaluate("window.compromised === undefined")
            page.get_by_role("link", name="Try Again", exact=True).click()
            page.wait_for_url(f"{base_url}/auth/signin?next_path=%2F")
            expect(
                page.get_by_role("heading", name="Discord sign-in failed", exact=True)
            ).to_have_count(0)
        finally:
            browser.close()


def test_node_polling_pauses_in_hidden_tabs(browser_server: BrowserFixture) -> None:
    from playwright.sync_api import Route, expect, sync_playwright

    base_url, _ = browser_server
    requests = 0

    def nodes(route: Route) -> None:
        nonlocal requests
        requests += 1
        route.fulfill(
            json=[{"name": "portal", "label": f"Portal {requests}", "state": "alive"}]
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
            expect(page.get_by_text("Portal 1: Alive", exact=True)).to_be_visible()
            page.evaluate(
                "Object.defineProperty(document, 'hidden', {configurable: true, value: true}); document.dispatchEvent(new Event('visibilitychange'))"
            )
            page.clock.fast_forward(45_000)
            assert requests == 1
            page.evaluate(
                "Object.defineProperty(document, 'hidden', {configurable: true, value: false}); document.dispatchEvent(new Event('visibilitychange'))"
            )
            expect(page.get_by_text("Portal 2: Alive", exact=True)).to_be_visible()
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
                page.get_by_role("link", name="Try Again", exact=True)
            ).to_have_attribute("href", expected)
            assert deferred
            deferred.pop().continue_()
            expect(page.get_by_label("Remember me", exact=True)).to_be_checked()
        finally:
            browser.close()


def test_hiding_the_page_cancels_an_inflight_status_request(
    browser_server: BrowserFixture,
) -> None:
    from playwright.sync_api import Route, expect, sync_playwright

    base_url, _ = browser_server
    deferred: list[Route] = []
    requests = 0

    def nodes(route: Route) -> None:
        nonlocal requests
        requests += 1
        if requests == 1:
            deferred.append(route)
        else:
            route.fulfill(
                json=[{"name": "portal", "label": "Resumed Portal", "state": "alive"}]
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
                page.get_by_text("Resumed Portal: Alive", exact=True)
            ).to_be_visible()
            assert requests == 2 and not errors
        finally:
            browser.close()
