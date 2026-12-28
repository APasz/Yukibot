"""Opt-in Chromium checks for the Svelte preview hub, frames, and request isolation."""

from __future__ import annotations

import os
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import get_args
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from playwright.sync_api import Page, Route, expect, sync_playwright

from chat_contracts import CHAT_HISTORY_LIMIT
from checks.aliases_check import AliasesFixture
from checks.aliases_check import aliases as aliases
from _security import Power_Level
from checks.name_cache_check import isolated_name_cache
from checks.preview_check import previews as previews
from relay_notices import RelayNoticeBadgeTone
from web_dash.service import ModWebService
from web_api.chat_preview import ChatPreviewConversation
from web_api.preview_routes import DEV_PREVIEWS, FrontendFailurePreview, SignInPagePreview

pytestmark = pytest.mark.skipif(
    not os.environ.get("YUKIBOT_PREVIEW_BROWSER"), reason="Opt-in Chromium preview check"
)


@pytest.fixture
def browser_server(
    previews: tuple[TestClient, ModWebService], tmp_path: Path
) -> Iterator[tuple[str, ModWebService]]:
    client, service = previews
    dist = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    (tmp_path / "index.html").write_bytes((dist / "index.html").read_bytes())
    assert isinstance(client.app, FastAPI)
    client.app.mount("/mod-web/frontend/assets", StaticFiles(directory=dist / "assets"))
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
                    raise RuntimeError("Preview browser server did not start.")
                time.sleep(0.01)
            yield base_url, service
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            if thread.is_alive():
                raise RuntimeError("Preview browser server did not stop.")


@pytest.mark.parametrize("width", [320, 1440])
def test_hub_and_every_error_preview(browser_server: tuple[str, ModWebService], width: int, tmp_path: Path) -> None:
    base_url, service = browser_server
    directory = Path(os.environ.get("YUKIBOT_SCREENSHOT_DIR", str(tmp_path)))
    directory.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"), timeout=15000
        )
        try:
            page = browser.new_page(viewport={"width": width, "height": 1000})
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            with isolated_name_cache(tmp_path):
                page.goto(base_url + "/auth/about")
                page.get_by_label("Utilities", exact=True).click()
                page.get_by_role("link", name="Dev Previews", exact=True).click()
            expect(page.get_by_role("heading", name="Dev Previews", exact=True)).to_be_visible()
            tools = page.get_by_role("navigation", name="Preview tools")
            for title in ("Chat preview", "Page notices", "Toast previews", "Error pages"):
                expect(tools.get_by_role("link", name=title, exact=True)).to_contain_text(title)
            expect(page.locator("iframe")).to_have_count(0)
            expect(tools.get_by_role("link", name="Chat preview")).to_be_in_viewport()
            page.screenshot(path=directory / f"dev-previews-{width}.png", full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            chat = tools.get_by_role("link", name="Chat preview")
            chat.focus()
            page.keyboard.press("Enter")
            expect(page.locator(".chat-message")).to_have_count(1)
            page.get_by_role("link", name="Dev Previews").click()
            tools.get_by_role("link", name="Error pages").click()
            picker = page.get_by_role("combobox", name="Scenario", exact=True)
            try:
                expect(picker).to_be_visible(timeout=5000)
            except AssertionError as error:
                page.screenshot(path=str(directory / f"dev-previews-failure-{width}.png"), full_page=True)
                raise AssertionError(f"{page.locator('body').inner_text()}\nBrowser errors: {errors}") from error
            expect(picker.locator("optgroup")).to_have_count(4)
            viewport = page.get_by_role("region", name="Page preview")
            expect(viewport).to_be_visible()
            assert viewport.evaluate("element => element.scrollWidth === element.clientWidth")
            for preview in DEV_PREVIEWS.errors:
                picker.select_option(preview.url)
                frame = page.frame_locator("iframe")
                if isinstance(preview, SignInPagePreview):
                    title = "Login Unavailable" if preview.scenario == "signin-setup" else "Yukibot Login"
                    expect(frame.get_by_role("heading", name=title, exact=True)).to_be_visible()
                    if preview.scenario == "signin-oauth":
                        expect(frame.get_by_text("Discord sign-in failed", exact=True)).to_be_visible()
                    else:
                        expect(frame.get_by_text("Setup Required", exact=True)).to_be_visible()
                elif isinstance(preview, FrontendFailurePreview):
                    if preview.phase == "effect":
                        expect(frame.get_by_role("heading", name="Frontend effect preview")).to_be_visible()
                        frame.get_by_role("button", name="Trigger failure").click()
                    expect(frame.get_by_role("heading", name="Page could not load", exact=True)).to_be_visible()
                    expect(frame.get_by_role("link", name="Try again", exact=True)).to_be_visible()
                    expect(frame.locator(".status-page pre")).not_to_be_visible()
                    frame.get_by_text("Technical details", exact=True).click()
                    expect(frame.locator(".status-page pre")).to_be_visible()
                else:
                    status = service.dev_error_page(preview.url.rsplit("/", 1)[-1])
                    expect(frame.get_by_role("heading", name=status.title, exact=True)).to_be_visible()
                    if status.detail_text:
                        expect(frame.locator("pre")).not_to_be_visible()
                        frame.get_by_text("Technical details", exact=True).click()
                        expect(frame.locator("pre")).to_be_visible()
                        expect(frame.locator("pre")).to_have_text(status.detail_text)
                assert frame.locator("body").evaluate("() => document.documentElement.scrollWidth <= innerWidth")
            page.screenshot(path=directory / f"error-previews-{width}.png", full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.goto(base_url + "/mod-web/dev/previews?error=framework-404")
            expect(picker).to_have_value("/mod-web/dev/error/framework-404")
            page.goto(base_url + "/mod-web/dev/previews?error=unknown")
            expect(page.get_by_role("alert")).to_contain_text("Unknown error preview")
            picker.select_option("/mod-web/dev/error/access-denied")
            expect(page).to_have_url(base_url + "/mod-web/dev/previews?error=access-denied")
            assert errors == []
        finally:
            browser.close()


def test_non_root_cannot_discover_or_open_previews(
    browser_server: tuple[str, ModWebService], tmp_path: Path,
) -> None:
    base_url, service = browser_server
    with (
        isolated_name_cache(tmp_path),
        patch.object(service._auth, "current_user", return_value=service._auth.dev_bypass_user(Power_Level.sudo)),
        sync_playwright() as playwright,
        playwright.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")) as browser,
    ):
        page = browser.new_page()
        page.goto(base_url + "/auth/about")
        page.get_by_label("Utilities", exact=True).click()
        expect(page.get_by_role("link", name="Dev Previews")).to_have_count(0)
        for path in ("/mod-web/dev/previews", "/mod-web/dev/chat"):
            response = page.goto(base_url + path)
            assert response is not None and response.status == 403
            expect(page.get_by_role("heading", name="Access denied")).to_be_visible()


@pytest.mark.parametrize("width", [320, 1440])
def test_all_notice_scenarios_reset_and_never_call_live_apis(
    browser_server: tuple[str, ModWebService], width: int, tmp_path: Path
) -> None:
    base_url, _ = browser_server
    directory = Path(os.environ.get("YUKIBOT_SCREENSHOT_DIR", str(tmp_path)))
    directory.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"), timeout=15000
        )
        try:
            page = browser.new_page(viewport={"width": width, "height": 1000})
            errors: list[str] = []
            requests: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda request: requests.append(request.url))
            page.goto(base_url + "/mod-web/dev/inline-previews")
            page_picker = page.get_by_role("combobox", name="Page", exact=True)
            scenario_picker = page.get_by_role("combobox", name="Scenario", exact=True)
            pages: list[str] = page_picker.locator("option").evaluate_all("options => options.map(option => option.value)")
            toast_messages = {
                "aliases-fallback": "The requested user is unavailable. Showing your profile.",
                "mirrors-saved": "Mirror published.",
                "mirrors-copy": "Copied.",
            }
            count = 0
            for page_name in pages:
                page_picker.select_option(page_name)
                scenarios: list[str] = scenario_picker.locator("option").evaluate_all("options => options.map(option => option.value)")
                for scenario_id in scenarios:
                    scenario_picker.select_option(scenario_id)
                    frame = page.frame_locator("iframe")
                    presentation = scenario_picker.locator(f'option[value="{scenario_id}"]').get_attribute('data-feedback')
                    message = toast_messages.get(scenario_id)
                    if presentation == 'signin':
                        expect(frame.get_by_role('heading', name='Yukibot Login', exact=True)).to_be_visible()
                    elif presentation == 'toast':
                        toast = frame.get_by_role("region", name="Notifications", exact=True).get_by_role("article")
                        expect(toast).to_be_visible()
                        if message is not None:
                            expect(toast).to_contain_text(message)
                            expect(frame.locator(".notice").filter(has_text=message)).to_have_count(0)
                    elif scenario_id in ('installer-blocked', 'installer-recovering'):
                        title = 'Another install is active' if scenario_id == 'installer-blocked' else 'Reconciling install state'
                        expect(frame.get_by_role('status', name=title, exact=True)).to_be_visible()
                        expect(frame.get_by_role('list', name='Installation steps', exact=True)).to_have_count(0)
                        expect(frame.locator('.wizard')).to_have_count(0)
                    else:
                        expect(frame.locator(".notice").first).to_be_visible()
                    layout = frame.locator("body").evaluate("""() => ({
                        width: innerWidth, scrollWidth: document.documentElement.scrollWidth,
                        overflow: Array.from(document.querySelectorAll('body *')).map(element => ({
                            tag: element.tagName, class: element.className,
                            right: element.getBoundingClientRect().right,
                            width: element.getBoundingClientRect().width
                        })).filter(element => element.right > innerWidth)
                    })""")
                    if layout["scrollWidth"] > layout["width"]:
                        page.screenshot(path=str(directory / f"inline-failure-{scenario_id}-{width}.png"), full_page=True)
                        raise AssertionError(f"{scenario_id}: {layout}")
                    if width == 1440:
                        page.screenshot(path=str(directory / f"inline-{scenario_id}.png"))
                    count += 1
            assert count >= 18
            page_picker.select_option("about")
            frame = page.frame_locator("iframe")
            toast = frame.get_by_role('region', name='Notifications', exact=True).get_by_role('article')
            expect(toast).to_be_visible()
            page.locator('iframe').scroll_into_view_if_needed()
            frame.get_by_role("button", name="Retry", exact=True).click()
            expect(toast).to_have_count(0)
            page.get_by_role("button", name="Reset preview").click()
            expect(page.frame_locator("iframe").get_by_role('region', name='Notifications', exact=True).get_by_role('article')).to_be_visible()
            if width == 1440:
                page.get_by_role("combobox", name="Viewport", exact=True).select_option("phone")
                assert page.frame_locator("iframe").locator("body").evaluate("innerWidth") == 390
                page.screenshot(path=str(directory / "inline-phone.png"))
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert [url for url in requests if "/api/" in url] == []
            assert errors == []
        finally:
            browser.close()


def test_unavailable_alias_user_falls_back_with_a_toast(
    browser_server: tuple[str, ModWebService], aliases: AliasesFixture,
) -> None:
    base_url, _ = browser_server
    client, _, _ = aliases
    dist = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def alias_api(route: Route) -> None:
                response = client.get(urlsplit(route.request.url).path, headers={"x-test-level": "sudo"})
                route.fulfill(status=response.status_code, body=response.content, content_type="application/json")

            page.route("**/aliases?user=999", lambda route: route.fulfill(path=dist / "index.html", content_type="text/html"))
            page.route("**/api/aliases/**", alias_api)
            page.goto(base_url + "/aliases?user=999")
            expect(page.get_by_role("combobox", name="Editing user")).to_have_value("42")
            expect(page.get_by_role("form", name="Alias profile")).to_be_visible()
            toast = page.get_by_role("region", name="Notifications", exact=True).get_by_role("article")
            expect(toast).to_contain_text("The requested user is unavailable. Showing your profile.")
            expect(toast).to_have_attribute("data-tone", "warning")
            expect(page.locator(".notice")).to_have_count(0)
            expect(page).to_have_url(base_url + "/aliases")
            assert errors == []
        finally:
            browser.close()


@pytest.mark.parametrize("failure", ["entry", "page-chunk", "stylesheet", "all-assets", "javascript-disabled"])
@pytest.mark.parametrize("width", [320, 1440])
def test_regular_pages_keep_recovery_when_frontend_assets_fail(
    browser_server: tuple[str, ModWebService], failure: str, width: int, tmp_path: Path
) -> None:
    base_url, _ = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"))
        try:
            page = browser.new_page(java_script_enabled=failure != "javascript-disabled", viewport={"width": width, "height": 900})
            patterns = {
                "entry": "**/assets/index-*.js",
                "page-chunk": "**/assets/DevPreviews-*.js",
                "stylesheet": "**/assets/*.css",
                "all-assets": "**/mod-web/frontend/assets/**",
            }
            if failure in patterns:
                page.route(patterns[failure], lambda route: route.abort())
            destination = base_url + "/mod-web/dev/previews?error=framework-404"
            if failure != "javascript-disabled":
                destination += "#keep-this"
            page.goto(destination)
            expect(page.get_by_role("heading", name="Page could not load", exact=True)).to_be_visible()
            if failure == "stylesheet":
                expect(page.locator("#yukibot-fallback")).to_be_visible()
            expect(page.get_by_role("link", name="Home", exact=True)).to_be_visible()
            retry = page.get_by_role("link", name="Try again", exact=True)
            expect(retry).to_be_visible()
            if failure != "javascript-disabled":
                page.get_by_text("Technical details", exact=True).click()
                expect(page.locator("pre")).to_be_visible()
            directory = Path(os.environ.get("YUKIBOT_SCREENSHOT_DIR", str(tmp_path)))
            directory.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(directory / f"frontend-{failure}-{width}.png"), full_page=True)
            overflow = page.locator("body").evaluate("""() => Array.from(document.querySelectorAll('body *'))
                .filter(element => element.getBoundingClientRect().right > innerWidth)
                .map(element => ({tag: element.tagName, class: element.className, width: element.getBoundingClientRect().width}))""")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), overflow
            with page.expect_navigation():
                retry.click()
            assert page.url == destination
        finally:
            browser.close()


def test_late_render_failure_recovers_through_reload(browser_server: tuple[str, ModWebService]) -> None:
    base_url, _ = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"))
        try:
            page = browser.new_page()
            destination = base_url + "/mod-web/dev/error/frontend-effect?return=keep-this#details"
            page.goto(destination)
            expect(page.get_by_role("heading", name="Frontend effect preview")).to_be_visible()
            page.get_by_role("button", name="Trigger failure").click()
            expect(page.get_by_role("heading", name="Page could not load", exact=True)).to_be_visible()
            expect(page.locator("pre")).not_to_be_visible()
            page.get_by_text("Technical details", exact=True).click()
            expect(page.locator("pre")).to_contain_text("component effect failure")
            page.get_by_role("link", name="Try again", exact=True).click()
            expect(page.get_by_role("heading", name="Frontend effect preview")).to_be_visible()
            assert page.url == destination
        finally:
            browser.close()


def test_stalled_startup_shows_recovery_and_can_finish_later(browser_server: tuple[str, ModWebService]) -> None:
    base_url, _ = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"))
        try:
            page = browser.new_page()
            page.clock.install()
            pending: list[Route] = []
            page.route("**/assets/index-*.js", lambda route: pending.append(route))
            page.goto(base_url + "/mod-web/dev/previews", wait_until="commit")
            expect(page.get_by_role("heading", name="Opening Yukibot…")).to_be_visible()
            page.clock.fast_forward(20_001)
            expect(page.get_by_role("heading", name="Page could not load", exact=True)).to_be_visible()
            assert pending
            for route in pending:
                route.continue_()
            expect(page.get_by_role("heading", name="Dev Previews", exact=True)).to_be_visible()
            expect(page.locator("#yukibot-fallback")).to_have_count(0)
        finally:
            browser.close()


@pytest.mark.parametrize("late", [False, True])
def test_shared_recovery_render_failure_keeps_the_html_fallback(browser_server: tuple[str, ModWebService], late: bool) -> None:
    base_url, _ = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"))
        try:
            page = browser.new_page()
            page.add_init_script("window.failObserver = " + str(not late).lower() + ";" + """
                const Observer = window.ResizeObserver;
                const check = () => {
                    if (window.failObserver) throw new Error('The shared shell observer could not start.');
                };
                window.ResizeObserver = class extends Observer {
                    constructor(...args) {
                        check();
                        super(...args);
                    }
                    observe(...args) { check(); return super.observe(...args); }
            };""")
            path = "/mod-web/dev/error/frontend-effect" if late else "/mod-web/dev/previews"
            page.goto(base_url + path)
            if late:
                expect(page.get_by_role("heading", name="Frontend effect preview")).to_be_visible()
                page.evaluate("window.failObserver = true")
                page.get_by_role("button", name="Trigger failure", exact=True).click()
            fallback = page.locator(".status-fallback")
            expect(fallback.get_by_role("heading", name="Page could not load", exact=True)).to_be_visible()
            expect(page.locator("#app")).not_to_be_visible()
            fallback.get_by_text("Technical details", exact=True).click()
            expect(fallback.locator("pre")).to_contain_text("shared shell observer")
            expect(fallback.get_by_role("link", name="Try again", exact=True)).to_be_visible()
        finally:
            browser.close()


@pytest.fixture
def chat_page(browser_server: tuple[str, ModWebService], width: int) -> Iterator[Page]:
    base_url, _ = browser_server
    with (
        sync_playwright() as playwright,
        playwright.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")) as browser,
    ):
        page = browser.new_page(viewport={"width": width, "height": 900}, timezone_id="UTC")
        page.set_default_timeout(5000)
        errors: list[str] = []
        requests: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda request: requests.append(request.url))
        page.goto(base_url + "/mod-web/dev/previews")
        page.get_by_role("link", name="Chat preview").click()
        expect(page).to_have_url(base_url + "/mod-web/dev/chat")
        yield page
        assert all(url.startswith(base_url + "/") for url in requests)
        paths = {urlsplit(url).path for url in requests}
        assert {path for path in paths if path.startswith("/api/")} == {"/api/dev/previews", "/api/dev/chat"}
        assert not errors


@pytest.mark.parametrize("width", [320, 1440])
def test_chat_preview_edits_samples_without_using_live_chat(chat_page: Page, width: int, tmp_path: Path) -> None:
    page = chat_page
    directory = Path(os.environ.get("YUKIBOT_SCREENSHOT_DIR", str(tmp_path)))
    messages = page.locator(".chat-message")
    event = page.get_by_role("combobox", name="Event", exact=True)
    add = page.get_by_role("button", name="Add event")
    game_icon = page.get_by_role("combobox", name="Game icon", exact=True)
    avatar = messages.locator(".author .avatar")
    expect(avatar.locator("img")).to_be_visible()
    game_icon.select_option(label="None")
    expect(avatar.locator("svg")).to_be_visible()
    game_icon.select_option(label="minecraft")
    expect(avatar.locator("img")).to_be_visible()
    expect(messages.locator(".markup strong")).to_have_text("world")
    expect(messages.locator(".mod-chat-spoiler")).to_have_text("secret")
    page.get_by_label("Message actions").click()
    expect(page.get_by_role("button", name="Copy")).to_be_visible()
    expect(page.get_by_role("button", name="Reply")).to_have_count(0)
    page.get_by_label("Message actions").click()
    expect(page.get_by_role("button", name="Send")).to_have_count(0)
    add.click()
    event.select_option(label="Join")
    expect(messages.last.locator(".chat-badges")).to_contain_text("Joined")
    add.click()
    event.select_option(label="App crashed")
    page.get_by_label("App name", exact=True).fill("Test World")
    page.get_by_label("App colour").fill("#66ccaa")
    page.get_by_label("Author colour").fill("#99eedd")
    page.get_by_label("Summary", exact=True).fill("Test failure")
    expect(messages.last.locator(".message-content")).to_have_text("Test failure")
    expect(messages.last.locator(".author strong")).to_have_css("--author-color", "#99eedd")
    expect(messages.last.locator("[data-tone=error]")).to_have_text("Crashed")
    expect(messages).to_have_count(3)
    include_embed = page.get_by_label("Include relay embed")
    expect(include_embed).to_be_checked()
    include_embed.uncheck()
    expect(messages.last.locator(".message-content")).to_have_text("Test World crashed: Test failure")
    page.screenshot(path=directory / f"chat-preview-{width}.png", full_page=True)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    timeline = page.locator(".chat-scroll")
    height = timeline.evaluate("element => element.scrollHeight")
    messages.last.get_by_role("button", name="Message actions").click()
    copy = page.get_by_role("button", name="Copy", exact=True)
    expect(copy).to_be_in_viewport(ratio=1)
    assert timeline.evaluate("element => element.scrollHeight") == height
    page.keyboard.press("Escape")
    expect(copy).to_be_hidden()
    page.get_by_role("button", name="Clear timeline").click()
    expect(messages).to_have_count(0)
    add.click()
    expect(messages).to_have_count(1)
    if width == 1440:
        for option in event.locator("option").all_text_contents()[1:]:
            with page.expect_response("**/api/dev/chat") as rendered:
                event.select_option(label=option)
            assert rendered.value.ok, (option, rendered.value.text())
        for label, size in (("Phone", 390), ("Tablet", 768), ("Desktop", 1024)):
            page.get_by_role("button", name=label, exact=True).click()
            assert timeline.evaluate("element => element.clientWidth") == size
        page.get_by_label("Resize preview").press("ArrowRight")
        assert timeline.evaluate("element => element.clientWidth") == 1025
        page.get_by_role("button", name="Fit", exact=True).click()
    event.select_option(label="Advancement")
    expect(include_embed).to_be_checked()
    content = messages.locator(".message-content")
    expect(content).to_have_text("Stone Age")
    include_embed.uncheck()
    expect(content).to_have_text("Yoko: Advancement: Stone Age")
    page.get_by_role("button", name="Reset sample").click()
    expect(include_embed).to_be_checked()
    expect(content).to_have_text("Stone Age")
    event.select_option(label="Maintenance warning")
    minutes = page.get_by_label("Minutes until restart")
    minutes.fill("")
    expect(messages).to_contain_text("Scheduled maintenance warning.")
    minutes.fill("0")
    expect(messages).to_contain_text("restart in 0m.")
    event.select_option(label="Text")
    editor = page.get_by_label("Message", exact=True)
    editor.fill("# Test heading\n||https://example.org||")
    secret_link = messages.locator(".mod-chat-spoiler a")
    expect(secret_link).to_have_css("color", "rgba(0, 0, 0, 0)")
    secret_link.focus()
    expect(secret_link).not_to_have_css("color", "rgba(0, 0, 0, 0)")
    page.get_by_role("combobox", name="Source", exact=True).select_option(label="Discord")
    page.get_by_label("Channel name").fill("Lobby")
    page.get_by_label("Author", exact=True).fill("Test author")
    editor.fill("**Hello** <t:1700000000:T>")
    page.get_by_text("Reference and media", exact=True).click()
    page.get_by_role("combobox", name="Reference", exact=True).select_option(label="Reply")
    page.get_by_label("Original message").fill("Original text")
    page.get_by_label("Link URL").fill("https://example.org/help")
    page.get_by_label("Link label").fill("More details")
    expect(messages.get_by_role("link", name="More details")).to_have_attribute("href", "https://example.org/help")
    expect(messages.locator(".chat-badges")).to_contain_text("Lobby")
    expect(messages.locator(".reference")).to_contain_text("Original text")
    expect(messages.locator(".message-content")).to_contain_text("Hello 22:13:20")
    page.get_by_label("Author colour").fill("invalid")
    expect(page.get_by_role("alert")).to_contain_text("author colour")
    expect(page.get_by_role("button", name="Retry")).to_have_count(0)
    page.get_by_label("Author colour").fill("")
    expect(messages.locator(".author")).to_contain_text("Test author")
    expect(page.get_by_role("alert")).to_have_count(0)
    page.get_by_role("button", name="Reset sample").click()
    expect(avatar.locator("img")).to_be_visible()
    expect(messages.locator(".markup strong")).to_have_text("world")
    expect(messages.locator(".reference")).to_have_count(0)
    expect(messages.get_by_role("link")).to_have_count(0)
    page.route(
        "**/api/dev/chat", lambda route: route.fulfill(status=403, json={"detail": "Access denied"}), times=1,
    )
    event.select_option(label="Death")
    expect(page.get_by_role("alert")).to_contain_text("Access denied")
    expect(messages).to_have_count(0)
    expect(page.get_by_label("Sample editor")).to_have_count(0)
    expect(page.get_by_label("Scenario", exact=True)).to_have_count(0)
    page.get_by_role("button", name="Retry").click()
    expect(messages).to_have_count(1)
    expect(messages).to_contain_text("died to a skeleton")
    expect(event).to_have_value("Death")
    expect(page.get_by_role("button", name="Undo", exact=True)).to_be_disabled()


@pytest.mark.parametrize("width", [320, 1440])
def test_chat_preview_conversation_editor(chat_page: Page, width: int, tmp_path: Path) -> None:
    page = chat_page
    directory = Path(os.environ.get("YUKIBOT_SCREENSHOT_DIR", str(tmp_path)))
    messages = page.locator(".chat-message")
    selected = page.get_by_label("Selected event")
    undo = page.get_by_role("button", name="Undo", exact=True)
    append = page.get_by_role("button", name="Append scenario")
    scenario = page.get_by_label("Scenario", exact=True)
    editor = page.get_by_label("Message", exact=True)
    expect(messages).to_have_count(1)
    expect(undo).to_be_disabled()
    page.get_by_label("Start time").fill("15:00:00")
    timestamp = messages.first.locator("time")
    expect(timestamp).to_have_text("15:00")
    assert "15:00:00" in (timestamp.get_attribute("data-tooltip") or "")
    append.click()
    expect(messages).to_have_count(8)
    scenario_size = messages.count() - 1
    expect(messages.first).to_contain_text("Hello world!")
    expect(messages.nth(1)).to_contain_text("Joined")
    expect(messages.nth(3).locator(".message-head")).to_have_count(0)
    messages.nth(3).locator(".markup").click()
    expect(selected).to_have_value("3")
    expect(editor).to_have_value("Meet me at **-102, 64, 217**.")
    page.get_by_text("Event inspector", exact=True).click()
    inspector = page.locator(".inspection")
    expect(inspector).to_contain_text("Same author and source")
    expect(inspector).to_contain_text("<strong>-102, 64, 217</strong>")
    expect(inspector).to_contain_text('"display_name": "Yoko"')
    group = page.get_by_label("Group messages")
    group.uncheck()
    expect(messages.nth(3).locator(".message-head")).to_be_visible()
    group.check()
    page.get_by_label("24-hour time").uncheck()
    expect(messages.nth(3).locator("time")).to_contain_text("PM", ignore_case=True)
    page.screenshot(path=directory / f"chat-conversation-{width}.png", full_page=True)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_text("Event inspector", exact=True).click()
    selected.select_option(value="2")
    author = page.get_by_label("Author", exact=True)
    author.fill("")
    expect(page.get_by_role("alert")).to_contain_text("Event 3")
    expect(messages.nth(2).locator(".author")).to_have_text("Yoko")
    undo.click()
    expect(author).to_have_value("Yoko")
    expect(page.get_by_role("alert")).to_have_count(0)
    with page.expect_request("**/api/dev/chat") as render:
        author.fill("Sam")
    assert len(ChatPreviewConversation.model_validate(render.value.post_data_json).events) == 3
    expect(messages.nth(2).locator(".author")).to_have_text("Sam")
    expect(messages.nth(3).locator(".author")).to_have_text("Yoko")
    undo.click()
    expect(messages.nth(3).locator(".message-head")).to_have_count(0)
    page.get_by_role("button", name="Duplicate").click()
    expect(messages).to_have_count(9)
    expect(selected).to_have_value("3")
    editor.fill("")
    editor.press_sequentially("Duplicate")
    expect(messages.nth(3)).to_contain_text("Duplicate")
    expect(messages.nth(2)).to_contain_text("I found a village.")
    undo.click()
    expect(messages.nth(3)).to_contain_text("I found a village.")
    editor.fill("Move this")
    page.get_by_role("button", name="Move up").click()
    expect(messages.nth(2)).to_contain_text("Move this")
    page.get_by_role("button", name="Move down").click()
    expect(messages.nth(3)).to_contain_text("Move this")
    gap = page.get_by_label("Gap in seconds")
    gap.fill("-1")
    expect(page.get_by_role("alert")).to_contain_text("Event 4")
    expect(page.get_by_role("button", name="Retry")).to_have_count(0)
    gap.fill("121")
    expect(messages.nth(3).locator(".message-head")).to_be_visible()
    page.get_by_role("button", name="Delete", exact=True).click()
    expect(messages).to_have_count(8)
    undo.click()
    expect(messages.nth(3)).to_contain_text("Move this")
    page.get_by_role("button", name="Clear timeline").click()
    expect(messages).to_have_count(0)
    undo.click()
    expect(messages).to_have_count(9)
    expect(editor).to_have_value("Move this")
    page.get_by_role("button", name="Clear timeline").click()
    expect(messages).to_have_count(0)
    for label in scenario.locator("option").all_text_contents():
        scenario.select_option(label=label)
        with page.expect_response("**/api/dev/chat") as response:
            append.click()
        assert response.value.ok, (label, response.value.text())
        expect(page.get_by_label("Preview", exact=True)).to_have_attribute("aria-busy", "false")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), label
        if label == "Chat colours":
            colors = messages.locator(".chat-badges [data-tone]").evaluate_all("""badges =>
                Object.fromEntries(badges.map(badge =>
                    [badge.dataset.tone, getComputedStyle(badge).getPropertyValue('--badge')]))
            """)
            assert set(colors) == set(get_args(RelayNoticeBadgeTone))
            assert all(colors.values()) and len(set(colors.values())) == len(colors)
        if label == "Oversized attachment":
            image = messages.get_by_role("img", name="world-map-4096x1024.svg")
            image.scroll_into_view_if_needed()
            expect(image).to_be_visible()
            assert image.evaluate("async e => { await e.decode(); return e.naturalWidth === 4096 && e.width <= 400 }")

    if width == 1440:
        scenario.select_option(label="Minecraft")
        start = messages.count()
        batches, remaining = divmod(CHAT_HISTORY_LIMIT - start, scenario_size)
        for _ in range(batches):
            append.click()
        expect(append).to_be_disabled()
        expect(messages).to_have_count(CHAT_HISTORY_LIMIT - remaining)
        add = page.get_by_role("button", name="Add event")
        for _ in range(remaining):
            add.click()
        expect(add).to_be_disabled()
        expect(page.get_by_role("button", name="Duplicate")).to_be_disabled()
        expect(messages).to_have_count(CHAT_HISTORY_LIMIT)
        expect(messages.last).to_be_in_viewport()
        undo.click()
        expect(add).to_be_enabled()
        expect(messages).to_have_count(CHAT_HISTORY_LIMIT - (1 if remaining else scenario_size))
