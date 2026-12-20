"""Opt-in browser integration checks for the mixed app workspace."""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest
from fastapi import Request

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Page


pytestmark = pytest.mark.skipif(
    os.environ.get("YUKIBOT_BROWSER_CHECKS") != "1",
    reason="Opt-in local Chromium check",
)


@pytest.fixture(scope="module")
def workspace_preview(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    log_path = tmp_path_factory.mktemp("workspace-preview") / "server.log"
    env = {**os.environ, "BOT_PROFILE": "yuki"}
    env.pop("PYTEST_CURRENT_TEST", None)
    with log_path.open("w") as log:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "checks.workspace_browser_check",
                "--serve",
                str(port),
            ],
            cwd=Path(__file__).resolve().parent.parent,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 30
            with httpx.Client(timeout=0.5, trust_env=False) as client:
                while process.poll() is None and time.monotonic() < deadline:
                    try:
                        if client.get(f"{url}/clicked").is_success:
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(0.05)
                else:
                    pytest.fail(
                        f"Workspace preview failed to start:\n{log_path.read_text()}"
                    )
            yield url
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        with playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        ) as chromium:
            yield chromium


@pytest.fixture
def page(browser: Browser) -> Iterator[Page]:
    with browser.new_page() as page:
        yield page


@pytest.mark.parametrize("width", [390, 1280])
def test_workspace_preserves_tabs_and_runtime_controls(
    workspace_preview: str, page: Page, width: int
) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 900})
    errors: list[str] = []
    requests: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda request: requests.append(request.url))

    def wait_streams(expected: int) -> None:
        deadline = time.monotonic() + 5
        while page.request.get(f"{workspace_preview}/chat-streams").json() != expected:
            if time.monotonic() >= deadline:
                pytest.fail(f"Expected {expected} active chat streams.")
            time.sleep(0.05)

    page.goto(workspace_preview)
    expect(page.get_by_role("heading", name="Example server")).to_be_visible()
    tabs = page.get_by_role("navigation", name="App sections")
    expect(tabs).to_be_visible()
    page.get_by_label("Utilities", exact=True).click()
    expect(page.get_by_role("link", name="Settings")).to_be_visible()
    page.get_by_label("Utilities", exact=True).click()
    page.get_by_label("Notification history").click()
    expect(page.get_by_role("dialog", name="Notification history")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator(".node.down")).to_have_count(0)
    page.locator(".mod-app-node-badge").evaluate(
        "element => element.classList.add('red')"
    )
    expect(page.locator(".node.down")).to_have_text("erin")
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-workspace-{width}.png")
    draft = page.get_by_label("Draft", exact=True)
    expect(draft).to_be_visible()
    draft.fill("unsaved change")
    expect(tabs.get_by_role("button", name="Properties")).to_have_count(0)
    page.get_by_role("button", name="Properties", exact=True).click()
    name = page.get_by_label("Friendly name", exact=True)
    expect(name).to_be_visible()
    name.fill("Edited draft")
    page.get_by_label("Close properties").click()
    expect(draft).to_have_value("unsaved change")
    page.get_by_role("button", name="Properties", exact=True).click()
    expect(name).to_have_value("Edited draft")
    page.keyboard.press("Escape")
    expect(name).not_to_be_visible()
    tabs.get_by_role("button", name="Configs").click()
    expect(page.get_by_text("Configs panel")).to_be_visible()
    tabs.get_by_role("button", name="Update").click()
    expect(draft).to_have_value("unsaved change")
    assert not any("/embedded-chat-" in url for url in requests)
    tabs.get_by_role("button", name="Chat").click()
    expect(page.get_by_role("heading", name="Example server Chat")).to_be_visible()
    expect(page.get_by_label("Message", exact=True)).to_be_visible()
    wait_streams(1)
    assert page.locator("iframe:visible").count() == 0
    tabs.get_by_role("button", name="Update").click()
    expect(draft).to_have_value("unsaved change")
    wait_streams(0)
    tabs.get_by_role("button", name="Chat").click()
    expect(page.get_by_label("Message", exact=True)).to_be_visible()
    wait_streams(1)
    tabs.get_by_role("button", name="Update").click()
    expect(draft).to_have_value("unsaved change")
    wait_streams(0)
    assert any("/embedded-chat-" in url for url in requests)
    initial_count = page.request.get(f"{workspace_preview}/clicked").json()
    page.get_by_role("button", name="Start", exact=True).click()
    deadline = time.monotonic() + 5
    while page.request.get(f"{workspace_preview}/clicked").json() != initial_count + 1:
        if time.monotonic() >= deadline:
            pytest.fail("Start action was not delivered.")
        time.sleep(0.05)
    assert not errors


def test_missing_workspace_bundle_keeps_existing_page_usable(
    workspace_preview: str,
    page: Page,
) -> None:
    from playwright.sync_api import expect

    page.route("**/assets/workspace-*.js", lambda route: route.abort())
    page.goto(workspace_preview)
    expect(page.get_by_text("Legacy header")).to_be_visible()
    expect(page.get_by_role("heading", name="Example server")).not_to_be_visible()
    page.get_by_role("tab", name="Configs").click()
    expect(page.get_by_text("Configs panel")).to_be_visible()
    page.get_by_role("button", name="Properties", exact=True).click()
    expect(page.get_by_label("Friendly name", exact=True)).to_be_visible()


def test_workspace_preserves_app_tab_deep_links(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?tab=configs&dev_api=1")
    tabs = page.get_by_role("navigation", name="App sections")
    expect(tabs.get_by_role("button", name="Configs")).to_have_attribute(
        "aria-current", "page"
    )
    expect(page.get_by_text("Configs panel")).to_be_visible()
    tabs.get_by_role("button", name="Update").click()
    expect(page.get_by_label("Draft", exact=True)).to_be_visible()
    expect(page).to_have_url(re.compile(r"[?&]tab=update(?:&|$)"))
    assert "dev_api=1" in page.url


def test_workspace_follows_runtime_updates(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(workspace_preview)
    expect(page.get_by_role("button", name="Start", exact=True)).to_be_visible()
    assert page.request.post(f"{workspace_preview}/running").ok
    expect(
        page.get_by_role("region", name="App status").get_by_role("status")
    ).to_have_text("Running")
    expect(page.get_by_role("button", name="Stop", exact=True)).to_be_enabled()
    expect(page.get_by_role("button", name="Kill", exact=True)).to_be_enabled()
    activity = page.get_by_title("Live activity")
    expect(activity).to_contain_text("0 / 8")
    expect(activity).to_contain_text("Day 42 · 21:00")
    activity.click()
    expect(page.get_by_text("BM Warning", exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    page.get_by_role("button", name="Kill", exact=True).click()
    expect(page.get_by_role("dialog", name="Kill Example server?")).to_be_visible()
    page.get_by_role("button", name="Cancel").click()


def test_activity_overflow_keeps_warning_and_restores_readings(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": 320, "height": 800})
    page.goto(workspace_preview)
    expect(page.get_by_role("region", name="App status")).to_be_visible()
    assert page.request.post(f"{workspace_preview}/running?extended=true").ok
    activity = page.get_by_title("Live activity")
    expect(activity.get_by_text("Day 42", exact=False)).to_be_visible()
    expect(activity.get_by_text("+1", exact=True)).to_be_visible()
    activity.click()
    panel = page.get_by_role("group", name="Live activity")
    expect(panel).to_contain_text("Eastern settlement")
    page.keyboard.press("Escape")
    page.set_viewport_size({"width": 1280, "height": 800})
    expect(activity.get_by_text("Eastern settlement", exact=False)).to_be_visible()
    expect(activity.get_by_text("+1", exact=True)).not_to_be_visible()


def test_properties_deep_link_opens_drawer_over_default_tab(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?tab=properties&dev_api=1")
    expect(page.get_by_label("Friendly name", exact=True)).to_be_visible()
    page.get_by_label("Close properties").click()
    expect(page.get_by_label("Draft", exact=True)).to_be_visible()
    expect(page).to_have_url(re.compile(r"[?&]tab=update(?:&|$)"))
    assert "dev_api=1" in page.url


@pytest.mark.parametrize("width", [320, 390, 1280])
@pytest.mark.parametrize("mode", ["auto", "compact", "library"])
def test_workspace_scroll_and_details(
    workspace_preview: str, page: Page, width: int, mode: str
) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 800})
    page.goto(f"{workspace_preview}/?mode={mode}")
    hero = page.get_by_role("region", name="App status")
    facts = page.get_by_role("group", name="Instance information")
    tabs = page.get_by_role("navigation", name="App sections")
    expect(hero).to_be_visible()
    expect(hero.get_by_role("heading")).to_have_css(
        "font-family", re.compile("Bebas Neue")
    )
    assert hero.evaluate(
        "el => getComputedStyle(el, '::before').backgroundImage.includes('sevendays')"
    )
    assert hero.evaluate("el => el.offsetWidth") > width * 0.8
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert facts.evaluate("el => el.offsetHeight") == (44 if width < 800 else 32)
    assert (
        facts.evaluate("el => el.style.getPropertyValue('--node-color')") == "#e67e22"
    )
    assert page.request.post(f"{workspace_preview}/running").ok
    expect(page.get_by_title("Live activity")).to_contain_text("0 / 8")
    original_url = page.url
    for title, detail in (
        ("Node details", "example.test:26900"),
        ("Game version", "1.0"),
        ("Chat relay", "Supported"),
        ("Resource points", "Startup"),
    ):
        page.get_by_title(title, exact=True).click()
        panel = page.get_by_role("group", name=title, exact=True)
        expect(panel).to_be_visible()
        expect(panel).to_contain_text(detail)
        expect(facts.locator(":popover-open")).to_have_count(1)
    assert page.url == original_url

    short_height = 77 if width < 700 else 73
    full_height = 161 if width < 700 else 179
    expect(hero).to_have_css(
        "height", f"{short_height if mode == 'compact' else full_height}px"
    )
    page.evaluate("window.scrollTo(0,580)")
    expect(facts.locator(":popover-open")).to_have_count(0)
    expect(facts).not_to_be_in_viewport()
    expect(
        page.get_by_role("button", name="Properties", exact=True)
    ).not_to_be_in_viewport()
    expect(tabs).to_be_in_viewport()
    assert tabs.evaluate("el => el.getBoundingClientRect().top") == pytest.approx(
        0 if mode == "library" else short_height, abs=1
    )
    if mode == "library":
        expect(hero).not_to_be_in_viewport()
    else:
        expect(page.get_by_role("heading", name="Example server")).to_be_in_viewport()
        expect(page.get_by_title("Live activity")).to_be_in_viewport()
    page.evaluate("window.scrollTo(0,0)")
    expect(facts).to_be_in_viewport()
    if mode == "auto":
        expect(page.get_by_title("example.test:26900")).to_be_visible()


def _serve_preview(port: int) -> None:
    import asyncio
    from unittest.mock import Mock
    from user_preferences import (
        ModWebAppearanceSettings,
        ModWebUserSettings,
        WorkspaceMode,
    )

    from fastapi.responses import StreamingResponse
    from fastapi.staticfiles import StaticFiles
    from nicegui import app, ui
    from _security import Power_Level
    from apps._app import ChatRelaySupport
    from mod_web_auth import ModWebUser
    from mod_web_theme import DEFAULT_MOD_WEB_THEME
    from node_api.app_state import (
        NodeAppActivityProviderEntry,
        NodeAppResourcePointSummary,
        NodeAppMutationAction,
        NodeAppMutationResult,
        NodeAppRuntimeSummary,
        NodeAppStateStreamEvent,
    )
    from node_api.files import NodeConfigList
    from web_api.browser import BrowserIdentity, BrowserUtilityLink
    from web_api.chat_models import ChatConfiguration, ChatSnapshot
    from web_dash.nicegui_protocols import _cast_mod_web_route_ui
    from web_dash.service import ModWebService
    from web_dash.types import ModWebOverviewPageModel

    service = ModWebService()
    service._apply_theme_for_user = Mock()
    service._node_role_color_hex = Mock(return_value="#e67e22")
    service._app_page_node_badge_tone = Mock(return_value="black")
    service._render_profile_migration_button = Mock()
    service._render_fake_chat_preview_control = Mock()
    service._render_user_header = Mock(
        side_effect=lambda *, ui, user: ui.label("Legacy header")
    )
    service._render_app_active_operation_summary = Mock()
    service._page_section_badges = Mock(return_value=())
    service._page_tab_actions = Mock(return_value=())
    service._user_has_level = Mock(return_value=True)
    browser_identity = BrowserIdentity(
        user_id="42",
        display_name="Tester",
        is_admin=True,
        utilities=(
            BrowserUtilityLink(
                label="Settings", href="/mod-web/settings", icon="settings"
            ),
        ),
    )
    service.browser_identity_for = Mock(return_value=browser_identity)
    service._guarded_reload = Mock()
    count = 0
    chat_streams = 0
    runtime_callbacks = []

    async def mutate(**kwargs):
        nonlocal count
        count += 1
        return NodeAppMutationResult(
            app_name="example",
            app_friendly="Example server",
            node="erin",
            action=NodeAppMutationAction.START,
            message="Started",
            app_stats=None,
        )

    service._mutate_app = mutate

    def render_section(*, ui, tab, model, **kwargs):
        if tab.tab_id == "update":
            ui.input("Draft")
            ui.element("div").style("height: 2000px")
        elif tab.tab_id == "chat":
            service._render_chat_section(ui=ui, model=model)
        else:
            ui.label(f"{tab.label} panel")
        return None

    service._render_page_section = render_section
    user = ModWebUser(42, "Tester", None, None)
    model = ModWebOverviewPageModel(
        node_name="erin",
        app_name="example",
        app_friendly="Example server",
        app_color_hex="#8b5cf6",
        app_scope="sevendays",
        join_address="example.test:26900",
        resource_points=NodeAppResourcePointSummary(2, 3, 6, 6),
        activity_providers=(
            NodeAppActivityProviderEntry("world", "World", True),
            NodeAppActivityProviderEntry("time", "Game time", True),
        ),
        supports_configs=True,
        config_read_level=Power_Level.user,
        config_write_level=Power_Level.sudo,
        supports_save_uploads=False,
        supports_save_rename=False,
        save_write_level=Power_Level.user,
        configs=NodeConfigList(
            app_name="example", app_friendly="Example server", node="erin", configs=()
        ),
        saves=None,
        app_stats=None,
        app_start_blocked=False,
        settings=None,
        supports_updates=True,
        supports_chat=True,
        chat_url="/mod-web/nodes/erin/chat/example",
    )

    async def load_tab(tab_id: str) -> ModWebOverviewPageModel:
        return model

    app.mount("/mod-web/frontend/assets", StaticFiles(directory="frontend/dist/assets"))

    @app.get("/clicked")
    def clicked() -> int:
        return count

    @app.get("/chat-streams")
    def current_chat_streams() -> int:
        return chat_streams

    @app.post("/running")
    def running(extended: bool = False) -> None:
        stats = NodeAppRuntimeSummary(
            running=True,
            enabled=True,
            version="1.0",
            player_count=0,
            player_capacity=8,
            relay_support=ChatRelaySupport.BIDIRECTIONAL,
            activity_providers=(
                NodeAppActivityProviderEntry(
                    "world", "World", True, "Eastern settlement" if extended else None
                ),
                NodeAppActivityProviderEntry(
                    "time", "Game time", True, "!D42/H21", "BM Warning"
                ),
            ),
            storage_percent=None,
            storage_free_bytes=None,
            storage_total_bytes=None,
        )
        for callback in tuple(runtime_callbacks):
            callback(
                NodeAppStateStreamEvent.runtime(app_name="example", app_stats=stats)
            )

    def subscribe_runtime(callback):
        runtime_callbacks.append(callback)
        return lambda: runtime_callbacks.remove(callback)

    @app.get("/api/chat/erin/example/config", response_model=None)
    def chat_config() -> ChatConfiguration:
        return ChatConfiguration(
            identity=browser_identity,
            use_24_hour_time=True,
            title="Example server",
            node="erin",
            color=None,
            map_url=None,
            app_url="/",
            can_send=True,
            max_message_length=1000,
            snapshot=ChatSnapshot(
                messages=(),
                endpoint_count=0,
                endpoints=(),
                status="Stopped",
                players=None,
                revision=0,
            ),
        )

    @app.get("/api/chat/erin/example/events", response_model=None)
    def chat_events() -> StreamingResponse:
        async def stream():
            nonlocal chat_streams
            chat_streams += 1
            try:
                while True:
                    yield "event: heartbeat\ndata: {}\n\n"
                    await asyncio.sleep(10)
            finally:
                chat_streams -= 1

        return StreamingResponse(stream(), media_type="text/event-stream")

    @ui.page("/")
    def preview(request: Request) -> None:
        service._backend.user_settings_for = Mock(
            return_value=ModWebUserSettings(
                appearance=ModWebAppearanceSettings(
                    workspace_mode=WorkspaceMode(
                        request.query_params.get("mode", "auto")
                    )
                )
            )
        )
        ui.add_head_html(DEFAULT_MOD_WEB_THEME.css())
        service._render_app_workspace(
            ui=_cast_mod_web_route_ui(ui),
            model=model,
            user=user,
            current_url=f"{request.url.path}?{request.url.query}"
            if request.url.query
            else request.url.path,
            load_tab=load_tab,
            subscribe_app_state_updates=subscribe_runtime,
        )

    ui.run(host="127.0.0.1", port=port, reload=False, show=False)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", type=int, required=True)
    _serve_preview(parser.parse_args().serve)
