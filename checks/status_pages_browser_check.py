"""Opt-in Chromium checks for live error documents, recovery, and asset failures."""

from __future__ import annotations

import os
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from playwright.sync_api import Route, expect, sync_playwright

from checks.status_pages_check import status_app as status_app
from web_api.browser import BrowserIdentity
from web_api.status_content import http_error_configuration
from web_api.status_models import StatusPageDocument
from web_api.status_pages import status_page_response
from web_dash.service import ModWebService

pytestmark = pytest.mark.skipif(not os.environ.get("YUKIBOT_STATUS_BROWSER"), reason="Opt-in error-page Chromium checks")


@pytest.fixture
def browser_server(status_app: tuple[TestClient, ModWebService], tmp_path: Path) -> Iterator[tuple[str, threading.Event]]:
    client, _ = status_app
    dist = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    (tmp_path / "index.html").write_bytes((dist / "index.html").read_bytes())
    assert isinstance(client.app, FastAPI)
    client.app.mount("/mod-web/frontend/assets", StaticFiles(directory=dist / "assets"))
    ready = threading.Event()

    @client.app.get("/recoverable")
    def recoverable(request: Request) -> HTMLResponse:
        if ready.is_set():
            return HTMLResponse("<h1>Recovered view</h1>")
        page = replace(
            http_error_configuration(status_code=503, exception=ConnectionError("Node offline")),
            retry_url=request.url.path + ("?" + request.url.query if request.url.query else ""),
            recovery_url="/api/status/nodes/erin",
            context_label="Erin / Minecraft",
        )
        return status_page_response(StatusPageDocument(page=page), status_code=503, frontend_root=tmp_path)

    @client.app.get("/signed-in-error")
    def signed_in_error() -> HTMLResponse:
        page = http_error_configuration(status_code=403, exception=PermissionError("Admin access required"))
        identity = BrowserIdentity(
            user_id="42", display_name="APasz", is_admin=False, level_label="User",
            css_variables={"--mod-accent": "#e879f9"},
        )
        return status_page_response(StatusPageDocument(page=page, identity=identity), status_code=403, frontend_root=tmp_path)

    @client.app.get("/text-only")
    def text_only() -> HTMLResponse:
        page = replace(
            http_error_configuration(status_code=503),
            title="A connection to the requested game server could not be established",
            support_text="Waiting for a response from " + "x" * 200,
            icon_markup=None,
        )
        return status_page_response(StatusPageDocument(page=page), status_code=503, frontend_root=tmp_path)

    @client.app.get("/alternate-retry")
    def alternate_retry(fragment: bool = False) -> HTMLResponse:
        page = replace(
            http_error_configuration(status_code=503, exception=ConnectionError("Node offline")),
            retry_url="/alternate-retry?fragment=true#console" if fragment else "/recoverable?tab=chat#console",
        )
        return status_page_response(StatusPageDocument(page=page), status_code=503, frontend_root=tmp_path)

    server = uvicorn.Server(uvicorn.Config(client.app, host="127.0.0.1", port=0, log_level="error"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base_url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                if time.monotonic() > deadline:
                    raise RuntimeError("Error-page browser server did not start.")
                time.sleep(0.01)
            yield base_url, ready
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            if thread.is_alive():
                raise RuntimeError("Error-page browser server did not stop.")


@pytest.mark.parametrize("width", [320, 768, 1440])
def test_connected_errors_and_collapsed_details(browser_server: tuple[str, threading.Event], width: int, tmp_path: Path) -> None:
    base_url, _ = browser_server
    directory = Path(os.environ.get("YUKIBOT_SCREENSHOT_DIR", str(tmp_path)))
    directory.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"))
        try:
            page = browser.new_page(viewport={"width": width, "height": 900})
            errors: list[str] = []
            requests: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda request: requests.append(request.url))
            for path, title in [
                ("/http/404", "Page not found"),
                ("/http/500", "Server error"),
                ("/http/503", "Service unavailable"),
                ("/signed-in-error", "Access denied"),
            ]:
                requests.clear()
                response = page.goto(base_url + path)
                assert response is not None and response.status >= 400
                expect(page.locator(".status-page").get_by_role("heading", name=title)).to_be_visible()
                expect(page.locator(".status-figure img")).to_be_visible()
                expect(page.locator(".status-details pre")).not_to_be_visible()
                if width == 1440:
                    assert page.locator(".status-support").evaluate("""body => {
                        const title = body.previousElementSibling;
                        return body.clientWidth === title.clientWidth &&
                            body.clientHeight <= Math.ceil(parseFloat(getComputedStyle(body).lineHeight));
                    }"""), f"{title} wrapped with room to spare"
                page.screenshot(path=str(directory / f"error-{path.rsplit('/', 1)[-1]}-{width}.png"), full_page=True)
                details = page.locator(".status-details summary")
                details.focus()
                details.press("Enter")
                expect(page.locator(".status-details pre")).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                if width == 320 and path == "/http/503":
                    page.add_style_tag(content="html { font-size: 150% }")
                    assert page.locator(".status-main h1").evaluate("""heading => {
                        const range = document.createRange();
                        range.selectNodeContents(heading);
                        return range.getClientRects().length <= 2;
                    }"""), "The illustration should yield space before the title splits a word"
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                api_paths = {urlsplit(url).path for url in requests if "/api/" in url}
                assert api_paths == ({"/api/transfers"} if path == "/signed-in-error" else set())
                assert not any("_nicegui" in url or "socket.io" in url for url in requests)
            account = page.get_by_role("button", name="Account · User", exact=True)
            expect(account).to_have_accessible_description("APasz")
            expect(account.locator("svg")).to_be_visible()
            assert page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--mod-accent').trim()") == "#e879f9"
            requests.clear()
            page.goto(base_url + "/text-only")
            expect(page.locator(".status-main")).to_be_visible()
            assert page.locator(".status-main").evaluate("""panel => {
                const title = panel.querySelector('h1').getBoundingClientRect();
                const body = panel.querySelector('.status-support').getBoundingClientRect();
                const bounds = panel.getBoundingClientRect();
                return title.bottom <= body.top && [title, body].every(rect =>
                    Math.abs((rect.left - bounds.left) - (bounds.right - rect.right)) < 1
                );
            }"""), "Text-only status pages should use the whole panel with equal side insets"
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            unexpected = [url for url in requests if "/api/" in url or "_nicegui" in url or "socket.io" in url]
            assert not unexpected
            assert errors == []
        finally:
            browser.close()


@pytest.mark.parametrize("automatic", [True, False])
def test_recovery_preserves_destination(browser_server: tuple[str, threading.Event], automatic: bool) -> None:
    base_url, ready = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"))
        try:
            page = browser.new_page()
            probes: list[str] = []
            def check(route: Route) -> None:
                probes.append(route.request.url)
                route.fulfill(json={"ready": ready.is_set()})
            page.route("**/api/status/nodes/erin", check)
            destination = base_url + "/recoverable?tab=chat&operation_id=operation%201#console"
            page.goto(destination)
            expect(page.locator(".status-page")).to_be_visible()
            expect(page.get_by_role("link", name="Try again", exact=True)).to_be_visible()
            expect(page.get_by_role("status").filter(has_text="Waiting for the connection")).to_be_visible()
            ready.set()
            if not automatic:
                page.get_by_role("link", name="Try again", exact=True).click()
            expect(page.get_by_role("heading", name="Recovered view")).to_be_visible(timeout=10000)
            assert page.url == destination
            assert probes
        finally:
            browser.close()


def test_recovery_expiry_returns_to_signin(browser_server: tuple[str, threading.Event]) -> None:
    base_url, _ = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"))
        try:
            page = browser.new_page()
            page.route("**/api/status/nodes/erin", lambda route: route.fulfill(status=401, json={"detail": "Sign in required"}))
            page.goto(base_url + "/recoverable?tab=chat#console")
            page.wait_for_url("**/auth/signin?**")
            assert parse_qs(urlsplit(page.url).query)["next_path"] == ["/recoverable?tab=chat#console"]
        finally:
            browser.close()


def test_fallback_honours_an_explicit_retry_destination(browser_server: tuple[str, threading.Event]) -> None:
    base_url, _ = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"))
        try:
            page = browser.new_page()
            page.route("**/mod-web/frontend/assets/**", lambda route: route.abort())
            page.goto(base_url + "/alternate-retry?keep=original#original")
            expect(page.get_by_role("link", name="Try again", exact=True)).to_have_attribute("href", "/recoverable?tab=chat#console")
        finally:
            browser.close()


@pytest.mark.parametrize("fallback", [False, True])
def test_fragment_only_retry_requests_the_document_again(
    browser_server: tuple[str, threading.Event], fallback: bool
) -> None:
    base_url, _ = browser_server
    destination = base_url + "/alternate-retry?fragment=true"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"))
        try:
            page = browser.new_page()
            if fallback:
                page.route("**/mod-web/frontend/assets/**", lambda route: route.abort())
            page.goto(destination + "#original")
            panel = page.locator(".status-fallback" if fallback else ".status-page")
            with page.expect_request(destination, timeout=5000):
                panel.get_by_role("link", name="Try again", exact=True).click()
            expect(page).to_have_url(destination + "#console")
        finally:
            browser.close()


def test_recovery_does_not_reload_forever_when_readiness_is_misleading(browser_server: tuple[str, threading.Event]) -> None:
    base_url, _ = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"))
        try:
            page = browser.new_page()
            navigations: list[str] = []
            page.on("request", lambda request: navigations.append(request.url) if request.is_navigation_request() else None)
            page.route("**/api/status/nodes/erin", lambda route: route.fulfill(json={"ready": True}))
            destination = base_url + "/recoverable?tab=chat"
            page.goto(destination)
            expect(page.get_by_role("status").filter(has_text="Automatic recovery has paused")).to_be_visible()
            assert navigations.count(destination) == 2
            page.get_by_role("link", name="Try again", exact=True).click()
            expect(page.get_by_role("status").filter(has_text="Automatic recovery has paused")).to_be_visible()
            assert navigations.count(destination) == 4
            page.reload()
            expect(page.get_by_role("status").filter(has_text="Automatic recovery has paused")).to_be_visible()
            assert navigations.count(destination) == 6
        finally:
            browser.close()


@pytest.mark.parametrize("javascript", [False, True])
def test_readable_fallback_when_javascript_or_assets_unavailable(browser_server: tuple[str, threading.Event], javascript: bool) -> None:
    base_url, _ = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"))
        try:
            page = browser.new_page(java_script_enabled=javascript, viewport={"width": 320, "height": 900})
            if javascript:
                page.route("**/mod-web/frontend/assets/**", lambda route: route.abort())
            page.goto(base_url + "/http/503?tab=chat")
            expect(page.locator(".status-fallback").get_by_role("heading", name="Service unavailable")).to_be_visible()
            expect(page.locator("pre")).not_to_be_visible()
            page.get_by_text("Technical details", exact=True).click()
            expect(page.locator("pre")).to_be_visible()
            assert page.get_by_role("link", name="Try again", exact=True).get_attribute("href") == "/http/503?tab=chat"
        finally:
            browser.close()
