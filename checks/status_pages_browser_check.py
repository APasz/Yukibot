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
from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from nicegui.app.app import App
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
    assert isinstance(client.app, App)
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

    @client.app.get("/alternate-retry")
    def alternate_retry() -> HTMLResponse:
        page = replace(
            http_error_configuration(status_code=503, exception=ConnectionError("Node offline")),
            retry_url="/recoverable?tab=chat#console",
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
            for path, title in [("/http/404", "Page not found"), ("/http/500", "Server error"), ("/signed-in-error", "Access denied")]:
                response = page.goto(base_url + path)
                assert response is not None and response.status >= 400
                expect(page.locator(".status-page").get_by_role("heading", name=title)).to_be_visible()
                expect(page.locator(".status-figure img")).to_be_visible()
                expect(page.locator(".status-details pre")).not_to_be_visible()
                page.screenshot(path=str(directory / f"error-{path.rsplit('/', 1)[-1]}-{width}.png"), full_page=True)
                details = page.locator(".status-details summary")
                details.focus()
                details.press("Enter")
                expect(page.locator(".status-details pre")).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            account = page.get_by_role("button", name="Account · User", exact=True)
            expect(account).to_have_accessible_description("APasz")
            expect(account.locator("svg")).to_be_visible()
            assert page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--mod-accent').trim()") == "#e879f9"
            assert not any("/api/" in url or "_nicegui" in url or "socket.io" in url for url in requests)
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
