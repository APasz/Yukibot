"""Opt-in browser integration checks for the standalone app workspace."""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

import httpx2
import pytest
from fastapi import Request

from _json_data import decode_json
from apps._install_types import MinecraftLoader
from checks.browser_layout import (
    assert_connected,
    assert_flush_toggle,
    assert_strip_pulses,
    assert_strip_stale,
    chromium_session,
    error_toast,
    strip_directions,
    swipe,
)
from checks.browser_layout import (
    browser as browser,
)
from checks.browser_layout import (
    page as page,
)
from node_api.app_state import NodeAppTransitionState

if TYPE_CHECKING:
    from playwright.sync_api import Browser, FilePayload, FloatRect, Locator, Page, Route

    from apps._blueprint_models import NodeBlueprintEntry, NodeBlueprintFileEntry
    from apps._config_models import ConfigDocument
    from apps._generation_models import GenerationPreview, GenerationState, PreviewSource
    from apps._mod_workspace import ModCatalogue, NodeModUploadComponentStatus
    from apps._names import NameGroupEntry
    from apps._player_access import PlayerAccessField
    from apps._recipe_models import RecipeEdit
    from apps._save_models import SaveCatalogue, SaveDestination, SavePolicy, SaveRow
    from apps._setting_models import SettingsEdit
    from apps._structured_settings import StructuredField
    from web_api.mod_models import ModPanelFeed
    from web_api.workspace_shell import AppSetting


pytestmark = pytest.mark.skipif(
    os.environ.get("YUKIBOT_BROWSER_CHECKS") != "1",
    reason="Opt-in local Chromium check",
)


@pytest.fixture(scope="module")
def workspace_preview(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        _, port = cast(tuple[str, int], listener.getsockname())
    url = f"http://127.0.0.1:{port}"
    log_path = tmp_path_factory.mktemp("workspace-preview") / "server.log"
    env = {**os.environ, "BOT_PROFILE": "yuki", "MOD_WEB_SESSION_CACHE_DIR": str(log_path.parent / "sessions")}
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
            with httpx2.Client(timeout=0.5, trust_env=False) as client:
                while process.poll() is None and time.monotonic() < deadline:
                    try:
                        if client.get(f"{url}/clicked").is_success:
                            break
                    except httpx2.TransportError:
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


def test_workspace_alias_shows_a_terminal_error_with_home_link(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from node_api.request_auth import UNKNOWN_APP_ID

    requests: list[str] = []
    page.on("request", lambda request: requests.append(request.url))
    page.route(
        "**/api/workspace/*/Friendly/config", lambda route: route.fulfill(status=404, json={"detail": UNKNOWN_APP_ID})
    )
    page.goto(f"{workspace_preview}/?app_name=Friendly")
    expect(page.get_by_role("heading", name="Page not found")).to_be_visible()
    expect(page.get_by_role("link", name="Home", exact=True)).to_have_attribute("href", "/mod-web")
    assert not any("/Friendly/events" in url for url in requests)


def test_account_transfer_survives_reload_and_cancels_from_another_session(
    workspace_preview: str, page: Page, browser: Browser,
) -> None:
    from playwright.sync_api import expect

    page.goto(workspace_preview)
    expect(page.get_by_role("tablist", name="App sections")).to_be_visible()
    page.evaluate("() => { void fetch('/held-transfer'); }")
    title = "shared.zip"
    source = page.get_by_role("article", name=title)
    expect(source).to_contain_text("25%")
    with browser.new_page(viewport={"width": 320, "height": 740}) as other:
        other.goto(workspace_preview)
        card = other.get_by_role("article", name=title)
        expect(card).to_contain_text("250.0 MiB / 1000.0 MiB")
        assert card.locator(".readout").evaluate(
            "row => [...row.children].every(cell => cell.offsetTop === row.firstElementChild.offsetTop)"
        )
        other.reload()
        expect(card).to_have_count(1)
        expect(card.get_by_role("progressbar", name=title)).to_have_attribute("value", "0.25")
        card.get_by_role("button", name="Cancel", exact=True).click()
        expect(source).to_contain_text("Download cancelled")
        expect(card).to_contain_text("Download cancelled")
        expect(card.get_by_role("progressbar")).to_have_count(0)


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

    def wait_streams(*, chat: int, console: int) -> None:
        deadline = time.monotonic() + 5
        expected = {"chat": chat, "console": console}
        while page.request.get(f"{workspace_preview}/streams").json() != expected:
            if time.monotonic() >= deadline:
                pytest.fail(f"Expected active streams {expected}.")
            time.sleep(0.05)

    page.goto(workspace_preview)
    expect(page.get_by_role("heading", name="Example server")).to_be_visible()
    tabs = page.get_by_role("tablist", name="App sections")
    expect(tabs).to_be_visible()
    expect(page.get_by_role("button", name="Update", exact=True)).to_have_count(0)
    page.get_by_label("Utilities", exact=True).click()
    expect(page.get_by_role("link", name="Settings")).to_be_visible()
    page.get_by_label("Utilities", exact=True).click()
    page.get_by_label("Notification history").click()
    expect(page.get_by_role("dialog", name="Notification history")).to_be_visible()
    page.keyboard.press("Escape")
    expect(tabs.get_by_role("tab")).to_have_text(["Mods", "Configs", "Console", "Chat"])
    expect(tabs.get_by_role("tab", name="Mods")).to_have_attribute("aria-selected", "true")
    expect(page).to_have_url(re.compile(r"[?&]tab=mods(?:&|$)"))
    wait_streams(chat=0, console=0)
    tabs.get_by_role("tab", name="Console").click()
    expect(page.get_by_label("Command", exact=True)).to_be_visible()
    start = page.get_by_role("button", name="Start", exact=True)
    progress = page.get_by_role("progressbar", name="Verify / repair")
    assert page.request.post(f"{workspace_preview}/progress?running=true").ok
    expect(progress).to_have_attribute("value", "42.5")
    expect(start).to_be_disabled()
    expect(page.get_by_text("Private log detail")).to_have_count(0)
    assert page.request.post(f"{workspace_preview}/progress?running=true&percent=73").ok
    expect(progress).to_have_attribute("value", "73")
    assert page.request.post(f"{workspace_preview}/availability?offline=true").ok
    expect(page.locator(".node.down")).to_have_text("erin")
    expect(progress).to_have_count(0)
    assert page.request.post(f"{workspace_preview}/availability?offline=false").ok
    expect(page.locator(".node.down")).to_have_count(0)
    expect(progress).to_be_visible()
    assert page.request.post(f"{workspace_preview}/progress?running=false").ok
    expect(progress).to_have_count(0)
    expect(start).to_be_enabled()
    controls: list[FloatRect] = []
    icon_positions: set[float] = set()
    for label in ("All actions", "Run", "Input history"):
        button = page.get_by_role("button", name=label, exact=True)
        expect(button).to_be_in_viewport(ratio=1)
        bounds = button.bounding_box()
        icon = button.locator(".icon").bounding_box()
        assert bounds is not None and icon is not None
        controls.append(bounds)
        icon_positions.add(icon["x"])
    assert len(icon_positions) == 1
    for above, below in pairwise(controls):
        assert below["x"] == above["x"]
        assert below["width"] == above["width"]
        assert below["y"] == pytest.approx(above["y"] + above["height"] + 1)
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-workspace-{width}.png")
    draft = page.get_by_label("Command", exact=True)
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
    assert not any("/api/chat/" in url for url in requests)
    tabs.get_by_role("tab", name="Chat").click()
    message = page.get_by_label("Message", exact=True)
    expect(message).to_be_in_viewport(ratio=1)
    expect(page.locator(".chat-heading h1")).to_have_count(0)
    message.fill("chat draft")
    expect(page.get_by_role("link", name="Pop Out")).to_have_attribute(
        "href", "/mod-web/nodes/erin/chat/example"
    )
    wait_streams(chat=1, console=0)
    assert not any("nicegui" in url or "socket.io" in url for url in requests)
    assert not page.locator("iframe").count()
    tabs.get_by_role("tab", name="Console").click()
    expect(draft).to_have_value("unsaved change")
    wait_streams(chat=0, console=1)
    page.go_back()
    expect(message).to_have_value("chat draft")
    wait_streams(chat=1, console=0)
    page.go_forward()
    expect(draft).to_have_value("unsaved change")
    wait_streams(chat=0, console=1)

    def click_count() -> int:
        return int(page.request.get(f"{workspace_preview}/clicked").text())

    initial_count = click_count()
    page.get_by_role("button", name="Start", exact=True).click()
    deadline = time.monotonic() + 5
    while click_count() != initial_count + 1:
        if time.monotonic() >= deadline:
            pytest.fail("Start action was not delivered.")
        time.sleep(0.05)
    expect(page.locator(".notification-stack article")).to_have_attribute("data-tone", "positive")
    assert not errors


def test_chat_rechecks_the_viewer_before_sending_a_resumed_draft(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?tab=chat")
    chat = page.get_by_role("tab", name="Chat")
    console = page.get_by_role("tab", name="Console")
    draft = page.get_by_label("Message", exact=True)
    send = page.get_by_role("button", name="Send")
    draft.fill("keep this draft")
    expect(send).to_be_enabled()
    console.click()
    endpoint = "**/api/chat/*/*/config"
    page.route(
        endpoint,
        lambda route: route.fulfill(status=503, json={"detail": "Unavailable"}),
        times=1,
    )
    chat.click()
    retry = page.get_by_role("button", name="Retry")
    expect(retry).to_be_visible()
    expect(send).to_be_disabled()
    expect(draft).to_have_value("keep this draft")
    retry.click()
    expect(send).to_be_enabled()
    console.click()

    def other_account(route: Route) -> None:
        response = route.fetch()
        data = decode_json(response.body())
        assert isinstance(data, dict) and isinstance(data["identity"], dict)
        data["identity"]["user_id"] = "another-user"
        route.fulfill(response=response, json=data)

    page.route(endpoint, other_account)
    chat.click()
    expect(page.get_by_text("Account changed. Reload this page.")).to_be_visible()
    expect(draft).to_have_count(0)


def _hold_request(page: Page, pattern: str, trigger: Callable[[], None]) -> Route:
    """Let the test switch panels or edit again before completing a request."""
    pending: list[Route] = []
    page.route(pattern, lambda route: pending.append(route), times=1)
    trigger()
    # Playwright can emit the request event before it delivers the route.
    deadline = time.monotonic() + 5
    while not pending:
        if time.monotonic() >= deadline:
            pytest.fail(f"Did not intercept {pattern}")
        page.wait_for_timeout(10)
    return pending[0]


def test_workspace_loads_only_selected_code_while_waiting_for_status(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    requests: list[str] = []
    page.on("request", lambda request: requests.append(request.url))

    def open_console() -> None:
        page.goto(f"{workspace_preview}/?tab=console")

    with page.expect_response("**/assets/Console-*.js"):
        status = _hold_request(page, "**/api/workspace/*/*/events?progress_events=true", open_console)
    assert not any(url.endswith("/console") or "/assets/Mods-" in url for url in requests)
    status.continue_()
    expect(page.get_by_label("Command", exact=True)).to_be_visible()
    assert sum("/assets/Console-" in url and url.endswith(".js") for url in requests) == 1
    assert not any("/assets/PropertiesDrawer-" in url for url in requests)
    properties = page.get_by_role("button", name="Properties", exact=True)
    with page.expect_response("**/assets/PropertiesDrawer-*.js"):
        properties.focus()
    assert not any(url.endswith("/properties") for url in requests)
    properties.click()
    expect(page.get_by_label("Friendly name", exact=True)).to_be_visible()


def test_workspace_reconnect_requires_a_snapshot_before_progress(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?tab=console")
    command = page.get_by_label("Command", exact=True)
    command.fill("unfinished")
    events = "**/api/workspace/*/*/events?progress_events=true"
    page.route(events, lambda route: route.fulfill(
        content_type="text/event-stream",
        body='event: progress\ndata: {"label":"Verifying","percent":50}\n\n',
    ))
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    warning = page.locator(".notification-stack article")
    expect(warning).to_contain_text("Invalid app update progress.")
    expect(page.get_by_role("button", name="Start", exact=True)).to_be_disabled()
    page.unroute(events)
    warning.get_by_role("button", name="Retry").click()
    expect(warning).to_have_count(0)
    expect(command).to_have_value("unfinished")
    expect(page.get_by_role("button", name="Start", exact=True)).to_be_enabled()


def test_workspace_can_dismiss_a_loading_drawer(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(workspace_preview)
    properties = page.get_by_role("button", name="Properties", exact=True)
    script = "**/assets/PropertiesDrawer-*.js"
    pending = _hold_request(page, script, properties.click)
    drawer = page.get_by_role("dialog", name="Properties", exact=True)
    expect(drawer.get_by_role("status")).to_be_in_viewport()
    page.keyboard.press("Escape")
    expect(drawer).to_have_count(0)
    with page.expect_response(script):
        pending.continue_()
    expect(properties).to_be_focused()
    properties.click()
    expect(drawer.get_by_label("Friendly name", exact=True)).to_be_visible()


def test_workspace_shows_failed_import_in_the_drawer(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.route("**/api/workspace/*/*/config", _enable_updates)
    page.route("**/assets/UpdateDrawer-*.js", lambda route: route.abort())
    page.goto(workspace_preview)
    update = page.get_by_role("button", name="Update", exact=True)
    update.click()
    drawer = page.get_by_role("dialog", name="Game Update", exact=True)
    expect(drawer.get_by_role("alert")).to_be_in_viewport()
    expect(drawer.get_by_role("button", name="Reload page")).to_be_visible()
    drawer.get_by_label("Close game update").click()
    expect(update).to_be_focused()


CONFIG_SERVER_ID = "opaque&server"


def _edit_config(panel: Locator) -> Locator:
    content = panel.get_by_role("textbox", name="Draft server.properties")
    content.press("Control+End")
    content.press_sequentially("rate=30")
    return content


def _serve_configs(page: Page, *, single: bool = False, binary: bool = False) -> dict[str, ConfigDocument]:
    from datetime import UTC, datetime
    from urllib.parse import parse_qs, urlsplit

    from apps._config_models import (
        AppConfigFileKind,
        ConfigAction,
        ConfigCatalogue,
        ConfigDocument,
        ConfigEntry,
        ConfigRoot,
        ConfigRootMode,
    )

    server = ConfigRoot(
        id="server",
        label="Server",
        kind=AppConfigFileKind.GAME,
        mode=ConfigRootMode.FILE,
        can_create=False,
        can_download=True,
        suffixes=(".properties",),
    )
    mods = ConfigRoot(
        id="scripts",
        label="KubeJS",
        kind=AppConfigFileKind.MOD,
        mode=ConfigRootMode.TREE,
        can_create=True,
        can_download=True,
        suffixes=(".js",),
    )
    roots = (server,) if single else (server, mods)
    files: dict[str, ConfigDocument] = {}

    def add(root: ConfigRoot, key: str, path: str, text: str, *, locked: bool = False) -> None:
        entry = ConfigEntry(
            id=key,
            root_id=root.id,
            root_label=root.label,
            relative_path=path,
            kind=root.kind,
            size_bytes=len(text.encode()),
            modified_at=datetime.now(UTC),
            actions=(ConfigAction.READ,) if locked else tuple(ConfigAction),
            disabled={ConfigAction.WRITE: "Managed by Yukibot."} if locked else {},
        )
        files[key] = ConfigDocument(file=entry, revision="a" * 64, content=text)

    add(server, CONFIG_SERVER_ID, "server.properties", "# Server\nplayers=12\nwhitelist=false\n")
    if not single:
        add(mods, "protected", "events/managed.js", "// Managed", locked=True)
        add(mods, "rails", "events/rail.js", "const speed = 42;")

    def catalogue(route: Route) -> None:
        data = ConfigCatalogue(
            app_name="example",
            app_friendly="Example",
            node="erin",
            roots=roots,
            configs=tuple(doc.file for doc in files.values()),
            can_manage_mod_settings=binary,
        )
        route.fulfill(json=data.model_dump(mode="json"))

    def read(route: Route) -> None:
        key = parse_qs(urlsplit(route.request.url).query)["file_id"][0]
        route.fulfill(json=files[key].model_dump(mode="json"))

    page.route("**/configs/catalogue", catalogue)
    page.route("**/configs/file?*", read)
    return files


@pytest.mark.parametrize("width", [360, 1280])
def test_configs_catalogue_and_revision_review(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    from apps._config_models import ConfigWrite

    page.set_viewport_size({"width": width, "height": 920})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    files = _serve_configs(page)
    page.goto(f"{workspace_preview}/?tab=configs")
    panel = page.locator("#app-configs-panel")
    panel.get_by_role("button", name="KubeJS", exact=True).click()
    panel.get_by_role("button", name="KubeJS/events").click()
    expect(panel.get_by_text("rail.js", exact=True)).to_be_visible()
    assert panel.locator("tbody .record button.node").first.evaluate("(node) => node.clientWidth >= 160")
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        panel.screenshot(path=f"/tmp/yukibot-catalogue-{width}.png")
    search = panel.get_by_label("Search files")
    search.fill("managed")
    search.press("Enter")
    expect(panel.get_by_text("Managed by Yukibot.")).to_be_visible()
    expect(panel.locator(".cm-content")).to_have_attribute("contenteditable", "false")
    panel.get_by_role("button", name="Files", exact=True).click()
    search.fill("server.properties")
    search.press("Enter")
    content = panel.get_by_role("textbox", name="Draft server.properties")
    expect(content).to_have_attribute("contenteditable", "true")
    expect(panel.locator(".cm-editor")).to_have_css("background-color", "rgb(0, 0, 0)")
    content.click()
    page.keyboard.press("Control+Home")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("End")
    page.keyboard.type("0")
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        panel.screenshot(path=f"/tmp/yukibot-editor-{width}.png")
    page.get_by_role("tab", name="Console").click()
    page.get_by_role("tab", name="Configs").click()
    expect(content).to_contain_text("players=120")
    if width > 700:
        compare = panel.get_by_role("button", name="Compare with saved file")
        compare.click()
        expect(panel.locator(".cm-merge-a")).to_contain_text("players=12")
        expect(panel.locator(".cm-merge-b")).to_contain_text("players=120")
        compare.click()
        content.press("Control+z")
        expect(content).not_to_contain_text("players=120")
        content.press("Control+y")
        expect(content).to_contain_text("players=120")
    else:
        panel.get_by_role("button", name="File actions").click()
        page.get_by_role("dialog").get_by_role("button", name="Compare with saved file").click()
        panel.get_by_role("button", name="Saved", exact=True).click()
        expect(panel.locator(".cm-merge-a")).to_be_visible()
        expect(panel.locator(".cm-merge-b")).not_to_be_visible()
        panel.get_by_role("button", name="Draft", exact=True).click()
        expect(panel.locator(".cm-merge-b")).to_be_visible()
    panel.get_by_role("button", name="Review", exact=True).click()
    expect(panel.locator(".review")).to_contain_text("players=120")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    files[CONFIG_SERVER_ID] = files[CONFIG_SERVER_ID].model_copy(
        update={"revision": "b" * 64, "content": "# Server\nplayers=16\nwhitelist=false\n"}
    )
    page.route("**/configs/write", lambda route: route.fulfill(status=412, json={"detail": "Config changed."}), times=1)
    save = panel.get_by_role("button", name="Save", exact=True)
    with page.expect_request("**/configs/write") as request:
        save.click()
    assert request.value.post_data_json == {
        "id": CONFIG_SERVER_ID,
        "revision": "a" * 64,
        "content": "# Server\nplayers=120\nwhitelist=false\n",
    }
    expect(save).to_be_disabled()
    expect(panel.locator(".review")).to_contain_text("players=16")
    expect(panel.locator(".review")).to_contain_text("players=120")
    panel.get_by_role("button", name="Use latest as base").click()

    def write(route: Route) -> None:
        payload = ConfigWrite.model_validate(route.request.post_data_json)
        files[CONFIG_SERVER_ID] = files[CONFIG_SERVER_ID].model_copy(
            update={"revision": "c" * 64, "content": payload.content}
        )
        route.fulfill(json=files[CONFIG_SERVER_ID].model_dump(mode="json"))

    page.route("**/configs/write", write)
    with page.expect_request("**/configs/write") as request:
        save.click()
    assert ConfigWrite.model_validate(request.value.post_data_json).revision == "b" * 64
    expect(content).to_contain_text("players=120")
    expect(panel.get_by_text("No changes")).to_be_visible()
    assert not errors


def test_configs_create_and_delete(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._config_models import ConfigCreate, ConfigDeleted

    files = _serve_configs(page)
    created = "new & opaque"
    name = "events/local.js"

    def create(route: Route) -> None:
        payload = ConfigCreate.model_validate(route.request.post_data_json)
        source = files["rails"]
        entry = source.file.model_copy(update={"id": created, "relative_path": payload.relative_path})
        files[created] = source.model_copy(update={"file": entry, "content": payload.content})
        route.fulfill(json=files[created].model_dump(mode="json"))

    def delete(route: Route) -> None:
        del files[created]
        result = ConfigDeleted(id=created, message="Removed.")
        route.fulfill(json=result.model_dump(mode="json"))

    page.route("**/configs/create", create)
    page.route("**/configs/delete", delete)
    page.goto(f"{workspace_preview}/?tab=configs")
    panel = page.locator("#app-configs-panel")
    panel.get_by_role("button", name="New file", exact=True).click()
    field = page.get_by_label("Relative path")
    field.fill("events/rail.js")
    expect(page.get_by_role("dialog").get_by_role("alert")).to_have_text("This file already exists")
    field.fill(name)
    page.get_by_role("button", name="Start draft").click()
    content = panel.locator(".cm-content")
    content.click()
    page.keyboard.type("const first = 12;")
    panel.get_by_role("button", name="Files", exact=True).click()
    expect(panel.get_by_text("1 unsaved").first).to_be_visible()
    panel.get_by_role("button", name="Resume draft").click()
    expect(content).to_contain_text("const first = 12;")
    panel.get_by_role("button", name="Review", exact=True).click()
    with page.expect_request("**/configs/create") as request:
        panel.get_by_role("button", name="Create", exact=True).click()
    assert request.value.post_data_json == {"root_id": "scripts", "relative_path": name, "content": "const first = 12;"}
    expect(panel.get_by_text("No changes")).to_be_visible()
    panel.get_by_role("button", name="File actions").click()
    page.get_by_role("button", name="Delete file").click()
    with page.expect_request("**/configs/delete") as request:
        page.get_by_role("button", name="Delete", exact=True).click()
    assert request.value.post_data_json == {"id": created, "revision": "a" * 64}
    expect(panel.get_by_label("Search files")).to_be_visible()
    expect(panel.get_by_text("3 files", exact=True)).to_be_visible()


def test_configs_keep_settings_drafts(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    _serve_configs(page, single=True)
    page.goto(f"{workspace_preview}/?app_name=editable&tab=settings&search=xp")
    field = page.get_by_label("XP multiplier numeric value")
    field.fill("125")
    page.get_by_role("tab", name="Configs").click()
    panel = page.locator("#app-configs-panel")
    content = _edit_config(panel)
    save = panel.get_by_role("button", name="Save", exact=True)
    expect(save).to_be_disabled()
    expect(panel.get_by_text("Save or discard your Settings edits", exact=False)).to_be_visible()
    page.get_by_role("tab", name="Settings").click()
    expect(field).to_have_value("125")
    page.get_by_role("tabpanel", name="Settings").get_by_role("button", name="Discard").click()
    page.get_by_role("tab", name="Configs").click()
    expect(content).to_contain_text("rate=30")
    expect(save).to_be_enabled()


def test_configs_recheck_after_background_settings_save(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    files = _serve_configs(page, single=True)
    page.goto(f"{workspace_preview}/?app_name=editable&tab=configs&search=xp")
    panel = page.locator("#app-configs-panel")
    content = _edit_config(panel)
    page.get_by_role("tab", name="Settings").click()
    page.get_by_label("XP multiplier numeric value").fill("125")
    settings = page.get_by_role("tabpanel", name="Settings")
    route = _hold_request(page, "**/settings", settings.get_by_role("button", name="Save", exact=True).click)
    with page.expect_response("**/configs/file?*"):
        page.get_by_role("tab", name="Configs").click()
    expect(content).to_contain_text("rate=30")
    expect(panel.get_by_text("Waiting for Settings to finish updating…")).to_be_visible()
    save = panel.get_by_role("button", name="Save", exact=True)
    expect(save).to_be_disabled()
    files[CONFIG_SERVER_ID] = files[CONFIG_SERVER_ID].model_copy(update={"content": "players=42", "revision": "b" * 64})
    route.fulfill(response=route.fetch())
    panel.get_by_role("button", name="Review latest").click()
    expect(panel.locator(".review")).to_contain_text("players=42")
    expect(panel.locator(".review")).to_contain_text("rate=30")
    expect(save).to_be_disabled()


@pytest.mark.parametrize("settings_loaded", [False, True])
def test_configs_write_holds_settings_and_next_start(
    workspace_preview: str, page: Page, settings_loaded: bool,
) -> None:
    from playwright.sync_api import expect

    from apps.factorio import Factorio

    _serve_configs(page, single=True)
    _serve_saves(page, Factorio.save_policy, _save_row("a.zip", configured=True), _save_row("b.zip"))
    start = "settings" if settings_loaded else "configs"
    page.goto(f"{workspace_preview}/?app_name=editable&tab={start}&search=xp")
    field = page.get_by_label("XP multiplier numeric value")
    if settings_loaded:
        expect(field).to_be_enabled()
        page.get_by_role("tab", name="Configs").click()
    panel = page.get_by_role("tabpanel", name="Configs")
    content = _edit_config(panel)
    route = _hold_request(page, "**/configs/write", panel.get_by_role("button", name="Save", exact=True).click)
    waiting = page.get_by_role("tabpanel").get_by_text("Waiting for Configs to finish saving…")
    page.get_by_role("tab", name="Saves").click()
    expect(waiting).to_be_visible()
    expect(page.get_by_role("button", name=re.compile("Preview next start"))).to_have_count(0)
    page.get_by_role("tab", name="Settings").click()
    expect(waiting).to_be_visible()
    if settings_loaded:
        expect(field).to_be_disabled()
    with page.expect_response("**/settings"):
        route.fulfill(status=400, json={"detail": "Invalid value."})
    expect(field).to_be_enabled()
    page.get_by_role("tab", name="Configs").click()
    expect(page.get_by_role("region", name="Notifications").get_by_text("Invalid value.")).to_be_visible()
    expect(content).to_contain_text("rate=30")
    expect(panel.get_by_role("button", name="Save", exact=True)).to_be_enabled()


def test_configs_reload_keeps_draft_until_read_succeeds(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    files = _serve_configs(page, single=True)
    page.goto(f"{workspace_preview}/?tab=configs")
    panel = page.locator("#app-configs-panel")
    content = _edit_config(panel)

    def reload() -> None:
        panel.get_by_role("button", name="File actions").click()
        page.get_by_role("button", name="Reload from disk").click()
        page.get_by_role("button", name="Discard & reload").click()

    page.route("**/configs/file?*", lambda route: route.fulfill(status=503, json={"detail": "Offline"}), times=1)
    with page.expect_response("**/configs/file?*") as failed:
        reload()
    assert failed.value.status == 503
    toast = page.locator(".notification-stack article")
    expect(toast).to_contain_text("config file")
    retry = panel.get_by_role("button", name="Retry file")
    expect(retry).to_have_count(0)
    toast.get_by_label("Dismiss notification").click()
    expect(retry).to_be_visible()
    expect(content).to_contain_text("rate=30")
    expect(panel.get_by_role("button", name="Save", exact=True)).to_be_disabled()
    files[CONFIG_SERVER_ID] = files[CONFIG_SERVER_ID].model_copy(update={"content": "players=42", "revision": "b" * 64})
    route = _hold_request(page, "**/configs/file?*", reload)
    content.press("Control+End")
    page.keyboard.type("0")
    route.fulfill(json=files[CONFIG_SERVER_ID].model_dump(mode="json"))
    expect(panel.get_by_role("button", name="Review latest")).to_be_visible()
    expect(content).to_contain_text("rate=300")
    reload()
    expect(content).to_have_text("players=42")
    expect(panel.get_by_text("No changes")).to_be_visible()


def test_configs_review_pages_and_restores_deleted_lines(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    files = _serve_configs(page, single=True)
    lines = [f"setting{i}=0" for i in range(1, 170)]
    files[CONFIG_SERVER_ID] = files[CONFIG_SERVER_ID].model_copy(update={"content": "\n".join(lines)})
    page.goto(f"{workspace_preview}/?tab=configs")
    panel = page.get_by_role("tabpanel", name="Configs")
    content = panel.get_by_role("textbox", name="Draft server.properties")
    content.press("Control+a")
    content.press("Backspace")
    content.press("Control+s")
    review = panel.locator(".review")
    expect(review.get_by_role("button", name="Restore deleted line 2", exact=True)).to_be_visible()
    review.evaluate("node => node.scrollTop = node.scrollHeight")
    panel.get_by_role("button", name="Next", exact=True).click()
    expect(review.get_by_text("setting81=0", exact=True)).to_be_in_viewport()
    review.get_by_role("button", name="Restore deleted line 82").click()
    panel.get_by_role("button", name="Edit", exact=True).click()
    expect(content).to_contain_text("setting82=0")


def test_configs_binary_settings(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._config_models import NodeFactorioModSettings

    _serve_configs(page, binary=True)
    state = NodeFactorioModSettings(app_name="example", app_friendly="Example", node="erin", file_exists=False)

    def respond(route: Route) -> None:
        nonlocal state
        if route.request.method == "POST":
            state = state.model_copy(update={"file_exists": route.request.url.endswith("/upload")})
        route.fulfill(json=state.model_dump(mode="json"))

    page.route("**/configs/mod-settings", respond)
    page.route("**/configs/mod-settings/*", respond)
    page.goto(f"{workspace_preview}/?tab=configs")
    panel = page.locator("#app-configs-panel")
    panel.get_by_role("button", name="mod-settings.dat").click()
    expect(panel.locator(".cm-editor")).to_have_count(0)
    panel.get_by_role("button", name="Upload").click()
    dialog = page.get_by_role("dialog")
    field = dialog.locator("input[type=file]")
    field.set_input_files({"name": "example.dat", "mimeType": "application/octet-stream", "buffer": b"settings"})
    submit = dialog.get_by_role("button", name="Upload")
    expect(submit).to_be_disabled()
    field.set_input_files({"name": "mod-settings.dat", "mimeType": "application/octet-stream", "buffer": b"settings"})
    with page.expect_request("**/mod-settings/upload") as upload:
        submit.click()
    assert b'name="upload"; filename="mod-settings.dat"' in (upload.value.post_data_buffer or b"")
    expect(panel.get_by_role("link", name="Download")).to_have_attribute("href", re.compile("/mod-settings/download$"))
    panel.get_by_role("button", name="Reset").click()
    dialog.get_by_role("button", name="Reset", exact=True).click()
    expect(panel.get_by_text("Using default mod settings", exact=False)).to_be_visible()


def test_configs_editor_preferences_and_restore(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    files = _serve_configs(page, single=True)
    doc = files[CONFIG_SERVER_ID]
    files[CONFIG_SERVER_ID] = doc.model_copy(
        update={
            "file": doc.file.model_copy(update={"relative_path": "settings.json"}),
            "content": '{\n  "players": 20,\n  "options": { "enabled": true }\n}',
        }
    )
    page.goto(f"{workspace_preview}/?tab=configs")
    panel = page.locator("#app-configs-panel")
    content = panel.locator(".cm-content")
    expect(content.get_by_text('"enabled"', exact=True).last).to_have_css("color", "rgb(255, 203, 107)")
    panel.get_by_role("button", name="Wrap lines").click()
    expect(content).not_to_have_class(re.compile("cm-lineWrapping"))
    panel.get_by_role("button", name="Find in file").click()
    find = panel.locator(".cm-search input[name=search]")
    find.press_sequentially("enabled")
    expect(panel.locator(".cm-searchMatch").first).to_be_visible()
    find.press("Escape")
    content.click()
    page.keyboard.press("Control+Home")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("End")
    page.keyboard.press("ArrowLeft")
    page.keyboard.type("0")
    content.press("Control+s")
    restore = panel.get_by_role("button", name="Restore line 2")
    restore.click()
    expect(content).not_to_contain_text("200")
    expect(panel.get_by_role("button", name="Save", exact=True)).to_be_disabled()
    content.press("Control+z")
    expect(content).to_contain_text("200")
    content.press("Control+y")
    expect(content).not_to_contain_text("200")
    page.reload()
    expect(panel.get_by_role("button", name="Wrap lines")).to_have_attribute("aria-pressed", "false")


def _save_row(name: str, *, world: str | None = None, terrain: bool = False, configured: bool = False) -> SaveRow:
    from datetime import datetime, timezone

    from apps._save_models import SaveAction, SaveKind, SaveRow

    return SaveRow(
        id=f"opaque/{world} & {name}#",
        name=name, world=world, kind=SaveKind.TERRAIN if terrain else SaveKind.SAVE,
        size_bytes=(600 if terrain else 24) * 1024**2, modified_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
        configured=configured,
        actions=(SaveAction.DOWNLOAD,) if terrain or configured else tuple(SaveAction),
        disabled={SaveAction.DELETE: "Protected by the current selection."} if terrain or configured else {},
    )


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_names_edit_and_review(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    from apps._names import NameGroupError, NodeNameGroupUpdate
    from checks.storage_helpers import name_group
    from web_api.workspace_shell import WorkspaceNames

    page.set_viewport_size({"width": width, "height": 920})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    group = name_group(
        "rebirth:RandomNamesGroup1", "Rebirth Light · Zombies", ("Ada", "Bob", "Ada"),
        supports_commas=False, allow_empty=False, restart_required=True,
    )
    eko = name_group("eko:custom", "Eko’s Familiar Foes · Zombies and animals", ("Smith, Alex",))
    broken = NameGroupError(group_id="missing", label="Missing", source_path="test.xml", load_error="Broken file")
    writes: list[NodeNameGroupUpdate] = []

    def catalogue(route: Route) -> None:
        data = WorkspaceNames(
            groups=(group, eko, broken), can_read=True, can_write=True, download_filename="outdoor-names.zip",
        )
        route.fulfill(json=data.model_dump(mode="json"))

    def save(route: Route) -> None:
        nonlocal group
        writes.append(NodeNameGroupUpdate.model_validate(route.request.post_data_json))
        if len(writes) == 1:
            group = group.model_copy(update={"names": ("New on disk",), "revision": "b" * 64})
            route.fulfill(status=409, json={"detail": "Names changed"})
        else:
            group = group.model_copy(update={
                "names": ("Ada", "Bob", "Ada", "Doe Alex"), "revision": "c" * 64, "warning": "Check the pack.",
            })
            route.fulfill(json=group.model_dump(mode="json"))

    page.route("**/outdoor/names", catalogue)
    page.route("**/outdoor/names/*", save)
    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=names")
    panel = page.locator("#app-names-panel")
    raw = panel.get_by_role("textbox", name="Raw names")
    save_button = panel.get_by_role("button", name="Save group")
    picker = panel.get_by_role("combobox", name="Name group")

    def choose(entry: NameGroupEntry) -> None:
        if picker.is_visible():
            picker.select_option(entry.group_id)
        else:
            panel.get_by_role("button", name=entry.label, exact=True).click()

    ada = panel.get_by_role("button", name="Ada", exact=True)
    expect(ada).to_have_count(2)
    expect(panel.get_by_role("link", name="Download ZIP")).to_have_attribute("download", "outdoor-names.zip")
    ada.last.click()
    panel.get_by_role("searchbox").fill("Bob")
    expect(panel.get_by_text("1 selected", exact=True).locator("..")).to_contain_text("1 hidden")
    panel.get_by_role("searchbox").clear()
    panel.get_by_role("button", name="Remove selected").click()
    expect(ada).to_have_count(1)
    panel.get_by_role("button", name="Discard").click()
    expect(ada).to_have_count(2)
    entry = panel.get_by_placeholder("Add a name")
    entry.fill("Doe\t, Alex")
    expect(panel.get_by_role("alert")).to_contain_text("control characters")
    expect(panel.get_by_role("button", name="Add", exact=True)).to_be_disabled()
    expect(save_button).to_be_disabled()
    entry.fill("Doe, Alex")
    entry.press("Enter")
    panel.get_by_role("button", name="Raw text").click()
    text = 'Ada\nBob\nAda\n"Doe, Alex"'
    expect(raw).to_have_value(text)
    if width >= 1000:
        match = panel.get_by_role("button", name="Locate Ada in raw text")
        match.click()
        match.click()
        expect(panel.get_by_text("Line 3", exact=False)).to_contain_text("Match 2 of 2")
        page.set_viewport_size({"width": 390, "height": 900})
        expect(match).to_have_count(0)
        assert raw.evaluate("field => field.selectionStart") == 8
        page.set_viewport_size({"width": width, "height": 920})
        expect(match).to_be_visible()
        raw.fill("A" * 256 + ", Bob\nAda")
        panel.get_by_role("button", name="Locate Bob in raw text").click()
        assert raw.evaluate("field => field.scrollLeft + field.clientWidth >= field.scrollWidth")
        match.click()
        assert raw.evaluate("field => field.scrollLeft") == 0
    else:
        expect(panel.get_by_text("Live mosaic")).to_have_count(0)
    raw.fill("")
    expect(save_button).to_be_disabled()
    expect(panel.get_by_text("Keep at least one name", exact=False)).to_be_visible()
    raw.fill(text)
    choose(broken)
    expect(panel.get_by_role("alert")).to_have_text(broken.load_error)
    choose(eko)
    expect(raw).to_have_value('"Smith, Alex"')
    raw.fill("Temporary draft")
    choose(group)
    expect(raw).to_have_value(text)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    save_button.click()
    panel.get_by_role("button", name="Review changes").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_label("Latest saved names")).to_have_value("New on disk")
    expect(dialog.get_by_label("Your draft")).to_have_value(text)
    dialog.get_by_role("button", name="Keep draft").click()
    expect(raw).to_have_value(text)
    assert len(writes) == 1
    save_button.click()
    expect(raw).to_have_value("Ada\nBob\nAda\nDoe Alex")
    expect(panel.get_by_text("Check the pack.")).to_be_visible()
    assert [edit.expected_revision for edit in writes] == ["a" * 64, "b" * 64]
    assert all(edit.names == ("Ada", "Bob", "Ada", "Doe, Alex") for edit in writes)
    choose(eko)
    expect(raw).to_have_value("Temporary draft")
    assert not errors


def _open_mosaic(workspace_preview: str, page: Page, names: tuple[str, ...]) -> Locator:
    from checks.storage_helpers import name_group
    from web_api.workspace_shell import WorkspaceNames

    group = name_group("eko:custom", "Zombies and animals", names)
    data = WorkspaceNames(groups=(group,), can_read=True, can_write=True, download_filename="outdoor-names.zip")
    page.route("**/outdoor/names", lambda route: route.fulfill(json=data.model_dump(mode="json")))
    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=names")
    return page.locator("#app-names-panel")


def test_names_mosaic_fills_available_space(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import ViewportSize, expect

    desktop = ViewportSize(width=1500, height=1320)
    mobile = ViewportSize(width=390, height=820)
    page.set_viewport_size(desktop)
    names = tuple(f"Alex Example {i}" if i % 3 else f"Jo {i}" for i in range(289))
    panel = _open_mosaic(workspace_preview, page, names)
    chips = panel.locator(".chip")
    cloud = panel.locator(".cloud")
    forward = panel.get_by_role("button", name="Next page")
    search = panel.get_by_role("searchbox")

    def assert_full_page() -> None:
        assert cloud.evaluate("""box => {
            const last = box.lastElementChild.getBoundingClientRect();
            const free = box.getBoundingClientRect().bottom - last.bottom;
            const style = getComputedStyle(box);
            return box.scrollHeight <= box.clientHeight &&
                free < last.height + parseFloat(style.rowGap) + parseFloat(style.paddingBottom);
        }""")

    expect(chips.nth(32)).to_be_visible()
    wide = chips.count()
    expect(panel.locator(".pager > span")).to_have_text(f"1–{wide} / {len(names)}")
    expect(forward).to_be_enabled()
    seen: list[str] = []
    while forward.is_enabled():
        assert_full_page()
        seen.extend(chips.all_inner_texts())
        assert len(seen) < len(names)
        forward.click()
    assert seen + chips.all_inner_texts() == list(names)

    search.fill("Jo")
    expect(forward).to_have_count(0)
    page.set_viewport_size(mobile)
    forward.click()
    page.set_viewport_size(desktop)
    expect(forward).to_have_count(0)
    expect(chips).to_have_text([name for name in names if "Jo" in name])
    search.clear()
    expect(chips).to_have_count(wide)

    page.set_viewport_size(mobile)
    expect(chips.nth(wide - 1)).to_have_count(0)
    assert_full_page()
    forward.click()
    anchor = chips.first.inner_text()
    page.set_viewport_size(desktop)
    expect(chips).to_have_text(list(names[:wide]))
    expect(panel.get_by_role("button", name=anchor, exact=True)).to_be_visible()

    entry = panel.get_by_placeholder("Add a name")
    entry.fill("Last name")
    entry.press("Enter")
    expect(chips.last).to_have_text("Last name")
    expect(forward).to_be_disabled()
    anchor = chips.first.inner_text()
    page.set_viewport_size(mobile)
    expect(forward).to_be_enabled()
    expect(chips.first).to_have_text(anchor)
    assert_full_page()
    page.set_viewport_size(desktop)
    expect(chips.last).to_have_text("Last name")

    panel.get_by_role("button", name="Raw text").click()
    expect(panel.get_by_text("Live mosaic")).to_be_visible()
    expect(chips.nth(32)).to_be_visible()
    assert_full_page()


def test_names_mosaic_keeps_page_boundaries_when_selection_moves_offscreen(
    workspace_preview: str, page: Page,
) -> None:
    from playwright.sync_api import expect

    # At this width the hidden count used to push the pager onto a new line.
    page.set_viewport_size({"width": 450, "height": 754})
    panel = _open_mosaic(workspace_preview, page, tuple(f"Entry {i}" for i in range(304)))
    chips = panel.locator(".chip")
    chips.first.click()
    forward = panel.get_by_role("button", name="Next page")
    expect(forward).to_be_enabled()
    first_page = chips.all_inner_texts()
    forward.click()
    expect(panel.get_by_text("1 hidden")).to_be_visible()
    expect(chips.first).to_have_text(f"Entry {len(first_page)}")
    panel.get_by_role("button", name="Previous page").click()
    expect(chips).to_have_text(first_page)
    expect(chips.first).to_have_attribute("aria-pressed", "true")


def test_names_oversized_entry_and_literal_unicode_filter(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    long_name = "W" * 2048
    panel = _open_mosaic(workspace_preview, page, (long_name, "Short", "\ufeffShort"))
    panel.get_by_role("button", name="Raw text").click()
    chips = panel.locator(".chip")
    cloud = panel.locator(".cloud")
    expect(chips).to_have_text([long_name])
    assert cloud.evaluate("box => box.scrollHeight > box.clientHeight && box.scrollWidth <= box.clientWidth")
    panel.get_by_role("button", name="Next page").click()
    expect(chips).to_have_count(2)
    panel.get_by_role("button", name="Previous page").click()
    expect(chips).to_have_text([long_name])
    panel.get_by_role("searchbox").fill("\ufeffShort")
    expect(chips).to_have_count(1)
    expect(chips).to_have_attribute("aria-label", "Locate \ufeffShort in raw text")


def test_names_preserve_drafts_across_pages_tabs_and_failed_reads(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from checks.storage_helpers import name_group
    from web_api.workspace_shell import WorkspaceNames

    group = name_group("custom", "Villager Names", tuple(f"Name {i}" for i in range(2000)))
    data = WorkspaceNames(groups=(group,), can_read=True, can_write=True, download_filename=None)
    page.route("**/minecraft/names", lambda route: route.fulfill(json=data.model_dump(mode="json")))
    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=names")
    panel = page.locator("#app-names-panel")
    panel.get_by_role("button", name="Name 0", exact=True).click()
    chips = panel.locator(".chip")
    boundary = chips.count()
    assert 0 < boundary < len(group.names)
    panel.get_by_role("button", name="Next page").click()
    expect(panel.get_by_text("1 selected", exact=True).locator("..")).to_contain_text("1 hidden")
    expect(chips.first).to_have_text(group.names[boundary])
    chips.first.click()
    panel.get_by_role("button", name="Previous page").click()
    expect(chips.first).to_have_attribute("aria-pressed", "true")
    expect(chips.last).to_have_text(group.names[boundary - 1])
    panel.get_by_role("button", name="Remove selected").click()
    panel.get_by_role("button", name="Raw text").click()
    raw = panel.get_by_label("Raw names")
    expect(raw).to_have_value("\n".join(name for i, name in enumerate(group.names) if i not in {0, boundary}))
    raw.evaluate("field => { field.setSelectionRange(400, 405); field.scrollTop = 828 }")
    panel.get_by_role("button", name="Mosaic").click()
    panel.get_by_role("button", name="Raw text").click()
    assert raw.evaluate("field => [field.selectionStart, field.selectionEnd, field.scrollTop]") == [400, 405, 828]
    raw.fill('"Unfinished')
    expect(panel.get_by_role("button", name="Mosaic")).to_be_disabled()
    page.get_by_role("tab", name="Console").click()
    page.route("**/minecraft/names", lambda route: route.fulfill(status=503), times=1)
    with page.expect_response("**/minecraft/names"):
        page.get_by_role("tab", name="Names").click()
    expect(raw).to_have_value('"Unfinished')
    raw.press("End")
    raw.press_sequentially('"')
    save = panel.get_by_role("button", name="Save group")
    expect(save).to_be_disabled()
    panel.get_by_role("button", name="Refresh names").click()
    expect(save).to_be_enabled()
    expect(raw).to_have_value('"Unfinished"')
    data = data.model_copy(update={"can_write": False})
    page.route("**/minecraft/names/custom", lambda route: route.fulfill(status=403))
    save.click()
    expect(raw).not_to_be_editable()
    expect(raw).to_have_value('"Unfinished"')
    expect(save).to_have_count(0)
    data = data.model_copy(update={"can_read": False, "can_write": False, "groups": ()})
    panel.get_by_role("button", name="Refresh names").click()
    expect(raw).to_have_count(0)
    expect(panel).not_to_contain_text("Unfinished")


def test_names_recover_unavailable_draft_and_close_review_on_back(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._names import NameGroupError
    from checks.storage_helpers import name_group
    from web_api.workspace_shell import WorkspaceNames

    group = name_group("first", "Zombies", ("Ada",))
    sibling = name_group("other", "Feral", ("Bob",))
    broken = NameGroupError(
        group_id=group.group_id, label=group.label, source_path=group.source_path, load_error="Broken file",
    )
    data = WorkspaceNames(groups=(group, sibling), can_read=True, can_write=True, download_filename=None)
    page.route("**/outdoor/names", lambda route: route.fulfill(json=data.model_dump(mode="json")))
    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=console")
    page.get_by_role("tab", name="Names").click()
    panel = page.locator("#app-names-panel")
    panel.get_by_role("button", name="Raw text").click()
    raw = panel.get_by_label("Raw names")
    raw.fill("Local edit")
    data = data.model_copy(update={"groups": (broken, sibling)})
    panel.get_by_role("button", name="Refresh names").click()
    recovery = panel.get_by_label("Unsaved draft")
    expect(recovery).to_have_value("Local edit")
    expect(recovery).not_to_be_editable()
    expect(panel.get_by_role("button", name="Save group")).to_have_count(0)
    data = data.model_copy(update={"groups": (sibling,)})
    panel.get_by_role("button", name="Retry group").click()
    expect(panel.get_by_role("alert")).to_contain_text("no longer available")
    expect(recovery).to_have_value("Local edit")
    latest = name_group(group.group_id, group.label, ("New on disk",), revision="b" * 64)
    data = data.model_copy(update={"groups": (latest, sibling)})
    panel.get_by_role("button", name="Retry group").click()
    review = panel.get_by_role("button", name="Review changes")
    review.click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_label("Your draft")).to_have_value("Local edit")
    page.go_back()
    expect(page.locator("dialog:modal")).to_have_count(0)
    page.get_by_role("tab", name="Names").click()
    review.click()
    dialog.get_by_role("button", name="Discard draft").click()
    expect(raw).to_have_value("New on disk")


def test_names_download_only_and_read_only(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from checks.storage_helpers import name_group
    from web_api.workspace_shell import WorkspaceNames

    data = WorkspaceNames(groups=(), can_read=False, can_write=False, download_filename="outdoor-names.zip")
    page.route("**/names", lambda route: route.fulfill(json=data.model_dump(mode="json")))
    page.set_viewport_size({"width": 490, "height": 820})
    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=names")
    tabs = page.get_by_role("tablist", name="App sections")
    assert tabs.evaluate("list => [...list.children].every(tab => tab.scrollWidth <= tab.clientWidth)")
    panel = page.locator("#app-names-panel")
    link = panel.get_by_role("link", name="Download ZIP")
    with page.expect_download() as download:
        link.click()
    assert download.value.suggested_filename == "outdoor-names.zip"
    assert download.value.path().read_bytes() == b"saved"
    expect(panel.get_by_role("button", name="Raw text")).to_have_count(0)
    group = name_group("villagernames:custom", "Villager Names · Custom names", ("Ada",))
    data = WorkspaceNames(groups=(group,), can_read=True, can_write=False, download_filename=None)
    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=names")
    panel.get_by_role("button", name="Raw text").click()
    expect(panel.get_by_label("Raw names")).not_to_be_editable()
    expect(panel.get_by_label("Name groups")).to_have_count(0)
    expect(panel.get_by_role("button", name="Save group")).to_have_count(0)
    expect(link).to_have_count(0)


_RECIPES_PATH = "**/minecraft/recipes"


def _recipe_edit(body: object) -> RecipeEdit:
    from pydantic import TypeAdapter

    from apps._recipe_models import RecipeEdit

    return TypeAdapter(RecipeEdit).validate_python(body)


def _confirm_recipe_save(page: Page) -> RecipeEdit:
    with page.expect_request(lambda request: request.method == "POST" and request.url.endswith("/recipes")) as posted:
        page.get_by_role("dialog").get_by_role("button", name="Save recipe").click()
    return _recipe_edit(posted.value.post_data_json)


def _open_recipes(workspace_preview: str, page: Page, *, editable: bool = True, registry: bool = True) -> Locator:
    from hashlib import sha256

    from apps._recipe_models import ItemRegistry, RecipeState
    from apps.minecraft.recipes import _apply
    from user_preferences import ModWebUserSettings, user_settings_revision
    from web_api.user_settings_models import UserSettingsProfile
    from web_api.workspace_shell import WorkspaceShell

    settings = ModWebUserSettings()
    profile = UserSettingsProfile(values=settings, revision=user_settings_revision(42, settings))

    def workspace_config(route: Route) -> None:
        response = route.fetch()
        config = WorkspaceShell.model_validate_json(response.body())
        updated = config.model_copy(update={"recipe_grid": profile.values.recipe_grid})
        route.fulfill(response=response, json=updated.model_dump(mode="json"))

    def save_grid(route: Route) -> None:
        nonlocal profile
        submitted = UserSettingsProfile.model_validate(route.request.post_data_json)
        if submitted.revision != profile.revision:
            route.fulfill(status=409)
            return
        values = submitted.values
        profile = UserSettingsProfile(values=values, revision=user_settings_revision(42, values))
        route.fulfill(json={"profile": profile.model_dump(mode="json"), "changed": True})

    page.route("**/api/workspace/*/*/config", workspace_config)
    page.route("**/api/user-settings/config", lambda route: route.fulfill(json={
        "identity": {"user_id": "42"}, "profile": profile.model_dump(mode="json"),
    }))
    page.route("**/api/user-settings", save_grid)
    state = RecipeState.model_validate({
        "app_name": "minecraft", "revision": "a" * 64, "can_edit": editable, "can_delete": editable,
        "addons": [], "unification_mode": "disabled",
        "book": {"schema_version": 1, "mutations": [{
            "kind": "shapeless", "id": "yukibot:alex/crystal",
            "output": {"item": "ae2:certus_quartz_crystal", "count": 1},
            "ingredients": [
                {"kind": "item", "id": "minecraft:redstone", "count": 2},
                {"kind": "item", "id": "minecraft:quartz", "count": 1},
            ],
        }]},
    })
    snapshot = ItemRegistry(
        schema_version=1, block_item_ids=("minecraft:stone",),
        item_ids=("ae2:certus_quartz_crystal", "minecraft:quartz", "minecraft:redstone", "minecraft:stone",
                  *(f"yuki:fixture_{i}" for i in range(300))),
    )

    def recipes(route: Route) -> None:
        nonlocal state
        if route.request.method == "POST":
            edit = _recipe_edit(route.request.post_data_json)
            assert edit.expected_revision == state.revision
            assert editable
            book = _apply(state.book, edit, "alex")
            state = state.model_copy(update={"book": book, "revision": sha256(book.model_dump_json().encode()).hexdigest()})
        route.fulfill(json=state.model_dump(mode="json"))

    page.route(_RECIPES_PATH, recipes)
    page.route(_RECIPES_PATH + "/items", lambda route: route.fulfill(json={
        "app_name": "minecraft", "snapshot": snapshot.model_dump(mode="json") if registry else None,
    }))
    sprite = (Path(__file__).resolve().parents[1] / "resources/artwork/minecraft/chest.png").read_bytes()
    page.route(_RECIPES_PATH + "/item-icon?*", lambda route: route.fulfill(body=sprite, content_type="image/png"))
    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=recipes")
    return page.get_by_role("tabpanel", name="Recipes")


def test_recipe_inventory_and_grid_preferences(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": 1024, "height": 880})
    requests: list[str] = []
    page.on("request", lambda request: requests.append(request.url))
    panel = _open_recipes(workspace_preview, page)
    tiles = panel.locator("button.tile")
    expect(tiles.first).to_be_visible()
    assert not any(url.endswith("/user-settings/config") for url in requests)
    panel.get_by_role("button", name="Grid settings").click()
    panel.get_by_label("Columns").select_option("8")
    panel.get_by_label("Rows").select_option("5")
    panel.get_by_label("Slot size").select_option("40")
    expect(panel.get_by_role("status").filter(has_text="8 × 5 · 40 px")).to_be_visible()
    expect(tiles).to_have_count(40)
    page.reload()
    expect(tiles).to_have_count(40)
    assert sum(url.endswith("/user-settings/config") for url in requests) == 1
    panel.get_by_role("button", name="Next items").click()
    expect(tiles.first).to_have_attribute("aria-label", re.compile("^yuki:fixture_"))
    panel.get_by_role("button", name="Blocks", exact=True).click()
    expect(tiles).to_have_count(1)
    tiles.first.click()
    expect(panel.get_by_role("button", name="Slot 4 · minecraft:stone")).to_be_visible()
    panel.get_by_role("button", name="Set output").click()
    tiles.first.click()
    expect(panel.get_by_role("button", name="Output · minecraft:stone")).to_be_visible()
    panel.get_by_role("button", name="Review").click()
    expect(page.get_by_role("dialog")).to_contain_text("yukibot:alex/crystal")
    page.get_by_role("button", name="Cancel").click()
    for width in (768, 390, 320):
        page.set_viewport_size({"width": width, "height": 1100})
        expect(panel.get_by_role("button", name="Grid settings")).to_have_count(int(width == 768))
        page.wait_for_function("document.documentElement.scrollWidth <= window.innerWidth", timeout=2000)
    page.set_viewport_size({"width": 1024, "height": 880})
    panel.get_by_role("button", name="All", exact=True).click()
    expect(tiles).to_have_count(40)


def test_recipe_grid_conflict_does_not_clobber_account_or_draft(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    panel = _open_recipes(workspace_preview, page)
    panel.get_by_role("button", name="Increase output quantity").click()
    panel.get_by_role("button", name="Grid settings").click()
    columns = panel.get_by_label("Columns")
    page.route("**/api/user-settings", lambda route: route.fulfill(status=409), times=1)
    columns.select_option("7")
    expect(columns).to_be_disabled()
    error_toast(page).get_by_role("button", name="Reload settings").click()
    expect(columns).to_have_value("")
    expect(columns).to_be_enabled()
    expect(panel.locator(".status")).to_have_text("Unsaved")
    expect(panel.get_by_role("button", name="Review")).to_be_enabled()


def test_recipe_registry_refresh_retries_failed_icons(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    panel = _open_recipes(workspace_preview, page)
    page.route(_RECIPES_PATH + "/item-icon?*fixture_299", lambda route: route.fulfill(status=503), times=1)
    panel.get_by_label("Search items").fill("fixture 299")
    tile = panel.get_by_role("button", name="yuki:fixture_299", exact=True)
    expect(tile.locator("svg")).to_be_visible()
    panel.get_by_label("Refresh items").click()
    expect(tile.locator("img")).to_be_visible()


def test_recipe_auto_grid_keeps_visible_items_when_adding_ingredients(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": 1024, "height": 980})
    panel = _open_recipes(workspace_preview, page)
    tiles = panel.locator("button.tile")
    panel.get_by_label("Next items").click()
    expect(tiles.first).to_have_attribute("aria-label", re.compile("^yuki:fixture_"))
    first = tiles.first.get_attribute("aria-label")
    assert first
    before = tiles.count()
    tiles.first.click()
    page.wait_for_function(
        "count => document.querySelectorAll('#app-recipes-panel button.tile').length > count", arg=before,
    )
    expect(tiles.first).to_have_attribute("aria-label", first)
    expect(tiles.first).to_contain_text("1")
    panel.get_by_label("Previous items").click()
    expect(tiles.first).to_have_attribute("aria-label", "ae2:certus_quartz_crystal")


def test_recipe_read_only_book_and_inventory(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": 390, "height": 850})
    panel = _open_recipes(workspace_preview, page, editable=False)
    expect(panel.get_by_label("Recipe type")).to_be_disabled()
    expect(panel.get_by_role("button", name="New recipe")).to_have_count(0)
    expect(panel.get_by_role("button", name="Delete recipe")).to_have_count(0)
    panel.get_by_role("button", name="Recipe book").first.click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("searchbox").fill("crystal")
    dialog.get_by_role("button", name="Certus Quartz Crystal").click()
    panel.get_by_role("searchbox").fill("stone")
    expect(panel.locator("button.tile")).to_have_count(2)
    panel.get_by_role("button", name="minecraft:stone", exact=True).click()
    expect(panel.locator(".inspector code")).to_be_visible()
    expect(panel.locator(".inspector code")).to_have_text("minecraft:stone")
    expect(panel.get_by_role("button", name="Review")).to_have_count(0)
    panel.get_by_role("button", name="Details").click()
    expect(dialog).to_contain_text("yukibot:alex/crystal")
    expect(dialog.get_by_role("button", name="Save recipe")).to_have_count(0)


def test_recipe_edit_across_tabs_and_delete(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._recipe_models import CookingRecipe

    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    panel = _open_recipes(workspace_preview, page)
    kind = panel.get_by_label("Recipe type")
    kind.select_option("shaped")
    panel.get_by_role("button", name="Slot 3").drag_to(panel.get_by_role("button", name="Slot 7"))
    expect(panel.get_by_role("button", name="Slot 7 · minecraft:quartz")).to_be_visible()
    kind.select_option("smelting")
    experience = panel.get_by_label("Experience")
    experience.press_sequentially("-.35")
    expect(experience).to_have_value("-.35")
    review = panel.get_by_role("button", name="Review")
    expect(review).to_be_disabled()
    experience.fill("")
    experience.press_sequentially("0.25")
    ticks = panel.get_by_label("Time in ticks")
    ticks.press_sequentially("1e")
    expect(review).to_be_disabled()
    ticks.fill("0")
    page.get_by_role("tab", name="Settings", exact=True).click()
    page.get_by_role("tab", name="Recipes", exact=True).click()
    expect(panel.get_by_label("Experience")).to_have_value("0.25")
    panel.get_by_role("button", name="Review").click()
    dialog = page.get_by_role("dialog")
    edit = _confirm_recipe_save(page)
    assert edit.action == "replace" and edit.index == 0
    assert isinstance(edit.mutation, CookingRecipe) and edit.mutation.cooking_time_ticks == 0
    assert edit.mutation.experience == 0.25 and "id" not in edit.mutation.model_fields_set
    expect(panel.locator(".status")).to_have_text("Saved")
    panel.get_by_role("button", name="Delete recipe").click()
    expect(dialog).to_contain_text("yukibot:alex/crystal")
    dialog.get_by_role("button", name="Delete recipe").click()
    expect(panel.locator(".status")).to_have_text("New recipe")
    kind.select_option("remove")
    panel.get_by_label("Recipe ID", exact=True).fill("minecraft:stick")
    panel.get_by_role("button", name="Review").click()
    expect(dialog).to_contain_text("minecraft:stick")
    dialog.get_by_role("button", name="Save recipe").click()
    expect(panel.locator(".status")).to_have_text("Saved")
    expect(panel.get_by_label("Recipe ID", exact=True)).to_have_value("minecraft:stick")
    assert not errors


@pytest.mark.parametrize("status", [400, 403])
def test_recipe_refresh_follows_managed_id_and_rechecks_permissions(
    workspace_preview: str, page: Page, status: int,
) -> None:
    from playwright.sync_api import expect

    from apps._recipe_models import RecipeState

    panel = _open_recipes(workspace_preview, page)
    panel.get_by_role("button", name="Increase output quantity").click()
    latest = RecipeState.model_validate({
        "app_name": "minecraft", "revision": "b" * 64, "can_edit": True, "can_delete": True,
        "addons": [], "unification_mode": "disabled", "book": {"schema_version": 1, "mutations": [
            {"kind": "remove", "filter": {"mod": "fixture"}},
            {"kind": "remove", "id": "yukibot:alex/crystal", "filter": {"mod": "ae2"}},
        ]},
    })

    def changed(route: Route) -> None:
        if route.request.method == "POST":
            route.fulfill(status=status, json={"detail": "Username unlinked" if status == 400 else "No longer sudo"})
        else:
            route.fulfill(json=latest.model_dump(mode="json"))

    page.route(_RECIPES_PATH, changed)
    panel.get_by_role("button", name="Refresh recipe book").click()
    panel.get_by_role("button", name="Resolve changes").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("yukibot:alex/crystal")
    dialog.get_by_role("button", name="Keep draft").click()
    panel.get_by_role("button", name="Review").click()
    latest = latest.model_copy(update={"can_edit": False, "can_delete": status == 400})
    edit = _confirm_recipe_save(page)
    assert edit.action == "replace" and edit.index == 1 and edit.expected_revision == "b" * 64
    assert edit.mutation.kind == "shapeless" and edit.mutation.output.count == 2
    expect(panel.get_by_role("button", name="New recipe")).to_have_count(0)
    expect(panel.get_by_role("button", name="Delete recipe")).to_have_count(int(status == 400))
    expect(panel.get_by_label("Recipe type", exact=True)).to_be_disabled()


def test_recipe_manual_entry_and_revision_conflict(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    panel = _open_recipes(workspace_preview, page, registry=False)
    expect(panel).to_contain_text("No registry snapshot")
    panel.get_by_role("button", name="New recipe").click()
    page.get_by_role("tab", name="Settings", exact=True).click()
    page.get_by_role("tab", name="Recipes", exact=True).click()
    expect(panel.get_by_label("Recipe type")).to_be_enabled()
    expect(panel.locator(".status")).to_have_text("New recipe")
    panel.get_by_role("button", name="Item ID").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("textbox").fill("extra:ingot")
    dialog.get_by_role("button", name="Set output").click()
    panel.get_by_role("button", name="Use tag").click()
    dialog.get_by_role("textbox").fill("forge:ingots/iron")
    dialog.get_by_role("button", name="Use tag").click()
    panel.get_by_role("button", name="Review").click()

    def changed(route: Route) -> None:
        if route.request.method == "POST":
            route.fulfill(status=412, json={"detail": "Book changed"})
        else:
            route.fulfill(json={
                "app_name": "minecraft", "revision": "b" * 64, "can_edit": True, "can_delete": True,
                "addons": [], "unification_mode": "disabled", "book": {"schema_version": 1, "mutations": []},
            })

    page.route(_RECIPES_PATH, changed)
    assert _confirm_recipe_save(page).model_dump(mode="json", exclude_unset=True) == {
        "action": "add", "expected_revision": "a" * 64,
        "mutation": {"kind": "shapeless", "output": {"item": "extra:ingot", "count": 1},
                     "ingredients": [{"kind": "tag", "id": "forge:ingots/iron", "count": 1}]},
    }
    expect(panel.get_by_role("alert")).to_contain_text("book changed")
    expect(panel.get_by_role("button", name="Review")).to_be_disabled()
    expect(panel).to_contain_text("extra:ingot")
    panel.get_by_role("button", name="Resolve changes").click()
    dialog.get_by_role("button", name="Keep as new").click()
    expect(panel.get_by_role("button", name="Review")).to_be_enabled()
    panel.get_by_role("button", name="Discard").click()
    dialog.get_by_role("button", name="Discard changes").click()
    expect(panel).not_to_contain_text("extra:ingot")


_GENERATION_PATH = "**/factorio/generation"


def _generation_state(*, repaired: bool = False, saved: bool = False) -> GenerationState:
    from apps._generation_models import FactorioGenerationRevision, GenerationState
    from apps.factorio.generation import _form
    from apps.factorio.map_exchange import FactorioMapExchangeData

    data = FactorioMapExchangeData(
        {"seed": 2186340297, "autoplace_controls": {"iron-ore": {"frequency": 1.5 if saved else 1}}},
        {"pollution": {"ageing": 1.0}} if repaired else {},
    )
    return GenerationState(
        app_name="space_age", space_age_enabled=True, offline_parser_available=True,
        map_exchange_available=True, running_world_mapgen_available=True, load_error=None,
        revision=FactorioGenerationRevision(
            map_settings=("b" if repaired else "a") * 64, map_gen_settings=("d" if saved else "c") * 64,
            map_settings_example="e" * 64,
        ),
        form=_form(data, True, {"pollution": {"ageing": 1.0}}),
    )


def _serve_generation(page: Page, *, repaired: bool = True) -> GenerationState:
    state = _generation_state(repaired=repaired)
    page.route(_GENERATION_PATH, lambda route: route.fulfill(json=state.model_dump(mode="json")))
    return state


def _open_generation(workspace_preview: str, page: Page, query: str = "") -> Locator:
    page.goto(f"{workspace_preview}/?app_name=space_age&tab=generation{query}")
    return page.get_by_role("tabpanel", name="Generation")


def _generation_preview(state: GenerationState, source: PreviewSource, *, expired: bool = False) -> GenerationPreview:
    from datetime import UTC, datetime, timedelta

    from apps._generation_models import GenerationFiles, GenerationPreview

    assert state.revision
    return GenerationPreview(
        source=source, preview_id="1" * 32, revision=state.revision, app_name=state.app_name,
        expires_at=datetime.now(UTC) + timedelta(minutes=-1 if expired else 2),
        before=GenerationFiles(map_gen_settings="{}", map_settings="{}"),
        after=GenerationFiles(
            map_gen_settings="{}" if source == "repair" else '{"seed": 42}',
            map_settings='{"pollution": {"ageing": 1}}',
        ),
    )


def _expect_toast_clear_of_bar(page: Page, bar: Locator) -> None:
    page.wait_for_function(
        """element => {
            const stack = document.querySelector('.notification-stack').getBoundingClientRect();
            const bar = element.getBoundingClientRect();
            const overlaps = stack.left < bar.right && stack.right > bar.left && bar.bottom > innerHeight - stack.height - 4;
            const edge = overlaps ? bar.top : innerHeight;
            return stack.height > 0 && Math.abs(edge - stack.bottom - 4) < 1 && bar.bottom <= innerHeight;
        }""",
        arg=bar.element_handle(),
        timeout=5000,
    )


@pytest.mark.parametrize("width", [320, 768, 1280])
def test_generation_repair_preserves_draft_and_planet_filters(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    initial = _serve_generation(page, repaired=False)
    repaired = _generation_state(repaired=True)
    assert initial.revision and repaired.revision
    page.set_viewport_size({"width": width, "height": 1100})
    preview = _generation_preview(initial, "repair")
    page.route(_GENERATION_PATH + "/repair", lambda route: route.fulfill(json=preview.model_dump(mode="json")))
    page.route(_GENERATION_PATH + "/apply", lambda route: route.fulfill(json=repaired.model_dump(mode="json")))
    panel = _open_generation(workspace_preview, page, "&mode=compact")

    planets = panel.get_by_role("group", name="Filter by planet")
    expect(planets.get_by_role("button")).to_have_count(6)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert planets.evaluate("bar => new Set([...bar.children].map(b => b.offsetTop)).size === 1")
    bounds = "bar => [...bar.children].map(b => [b.offsetLeft, b.offsetWidth])"
    initial_bounds = cast(list[list[int]], planets.evaluate(bounds))
    field = panel.get_by_label("Nauvis · Iron ore · Frequency percent", exact=True)
    field.fill("150")
    expect(planets.get_by_role("button", name="Nauvis, unsaved changes")).to_be_visible()
    expect(planets.get_by_role("button", name="All planets, unsaved changes")).to_be_visible()
    assert planets.evaluate(bounds) == initial_bounds
    notices = page.get_by_role("region", name="Notifications")
    expect(notices.get_by_text("1 world setting missing")).to_be_visible()
    _expect_toast_clear_of_bar(page, panel.locator(".save-bar"))
    planets.evaluate("bar => Promise.all([...bar.querySelectorAll('img')].map(img => img.decode()))")
    planets.get_by_role("button", name="Vulcanus").click()
    expect(field).to_have_count(0)
    expect(panel.get_by_text("Tungsten ore", exact=True)).to_be_visible()
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    _expect_toast_clear_of_bar(page, panel.locator(".save-bar"))
    panel.get_by_role("button", name="Terrain").click()
    expect(planets.get_by_role("button", name="Nauvis, unsaved changes")).to_be_visible()
    panel.get_by_role("button", name="Resources").click()
    expect(panel.get_by_text("1 world setting missing")).to_have_count(0)
    page.get_by_role("button", name="Preview repair").click()
    expect(panel.locator("code").filter(has_text="ageing")).to_be_visible()
    panel.get_by_text("Full text of map-settings.json").click()
    expect(panel.get_by_label("Proposed map-settings.json")).to_have_value('{"pollution": {"ageing": 1}}')
    with page.expect_request(_GENERATION_PATH + "/apply") as apply:
        panel.get_by_role("button", name="Apply repair").click()
    assert apply.value.post_data_json == {"revision": initial.revision.model_dump(), "preview_id": "1" * 32}
    planets.get_by_role("button", name="Nauvis, unsaved changes").click()
    expect(field).to_have_value("150")
    page.route(_GENERATION_PATH, lambda route: route.fulfill(json=_generation_state(repaired=True, saved=True).model_dump(mode="json")))
    panel.get_by_role("button", name="Review changes").click()
    with page.expect_request(_GENERATION_PATH) as save:
        panel.get_by_role("button", name="Save", exact=True).click()
    assert save.value.post_data_json == {
        "revision": repaired.revision.model_dump(), "controls": {"iron-ore": {"values": {"frequency": 1.5}}},
    }
    expect(panel.get_by_text("No unsaved changes")).to_be_visible()


@pytest.mark.parametrize("failure", [409, 410])
def test_generation_exchange_consent_and_expiry(workspace_preview: str, page: Page, failure: int) -> None:
    from playwright.sync_api import expect

    initial = _serve_generation(page)
    assert initial.revision
    exchange = _GENERATION_PATH + "/map-exchange-string"
    text = ">>>eA==<<<"

    def exchange_request(route: Route) -> None:
        if route.request.method == "GET":
            route.fulfill(status=428, json={"detail": "Lua consent required."})
        else:
            route.fulfill(json=_generation_preview(initial, "exchange").model_dump(mode="json"))

    page.route(exchange, exchange_request)
    page.route(exchange + "/export", lambda route: route.fulfill(json={"map_exchange_string": text}))
    expired = _generation_preview(initial, "running-world", expired=True)
    page.route(_GENERATION_PATH + "/running-world", lambda route: route.fulfill(json=expired.model_dump(mode="json")))
    message = "Instance busy." if failure == 409 else "Preview unavailable."
    page.route(_GENERATION_PATH + "/apply", lambda route: route.fulfill(status=failure, json={"detail": message}))
    panel = _open_generation(workspace_preview, page)
    panel.get_by_role("button", name="Map exchange").click()
    export = panel.get_by_role("button", name="Show running world string")
    export.click()
    dialog = page.get_by_role("dialog", name="Allow console Lua?")
    expect(dialog).to_contain_text("disable achievements")
    dialog.get_by_role("button", name="Cancel").click()
    export.click()
    with page.expect_request(exchange + "/export") as grant:
        dialog.get_by_role("button", name="Allow once").click()
    assert grant.value.post_data_json == {"allow_disabling_achievements": True}
    expect(panel.get_by_role("textbox", name="Running world")).to_have_value(text)
    panel.get_by_role("textbox", name="Import into the next world").fill(text)
    with page.expect_request(exchange) as request:
        panel.get_by_role("button", name="Preview import").click()
    assert request.value.post_data_json == {
        "map_exchange_string": text, "revision": initial.revision.model_dump(), "allow_disabling_achievements": False,
    }
    apply = panel.get_by_role("button", name="Apply replacement")
    panel.get_by_text("Full text of map-gen-settings.json").click()
    expect(panel.get_by_label("Proposed map-gen-settings.json")).to_have_value('{"seed": 42}')
    apply.click()
    expect(error_toast(page)).to_contain_text(message)
    expect(apply).to_be_disabled()
    back = panel.get_by_role("button", name="Back", exact=True)
    back.click()
    expect(panel.get_by_role("textbox", name="Import into the next world")).to_have_value(text)
    back.click()
    panel.get_by_role("button", name="Sync running world").click()
    expect(apply).to_be_disabled()
    expect(panel.get_by_text("Preview expired.", exact=False)).to_be_visible()


def test_generation_repair_retry_and_explicit_reset(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    initial = _serve_generation(page, repaired=False)
    page.route(_GENERATION_PATH + "/repair", lambda route: route.fulfill(status=409, json={"detail": "Instance busy."}))
    panel = _open_generation(workspace_preview, page)
    panel.get_by_role("button", name="Advanced").click()
    panel.get_by_role("button", name="Reset Absorption modifier").click()
    expect(panel.get_by_text("1 unsaved")).to_be_visible()
    retry = page.get_by_role("region", name="Notifications").get_by_role("button", name="Preview repair")
    retry.click()
    expect(error_toast(page)).to_contain_text("Instance busy.")
    expect(retry).to_be_enabled()
    preview = _generation_preview(initial, "repair")
    page.route(_GENERATION_PATH + "/repair", lambda route: route.fulfill(json=preview.model_dump(mode="json")))
    page.route(_GENERATION_PATH + "/apply", lambda route: route.fulfill(json=_generation_state(repaired=True).model_dump(mode="json")))
    retry.click()
    panel.get_by_role("button", name="Apply repair").click()
    expect(panel.get_by_label("Absorption modifier", exact=True)).to_have_value("1")
    expect(panel.get_by_text("No unsaved changes")).to_be_visible()


def test_generation_refreshes_bridge_snapshot_without_losing_edits(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    initial = _serve_generation(page)
    waiting = initial.model_copy(update={"running_world_mapgen_available": False})
    page.route(_GENERATION_PATH, lambda route: route.fulfill(json=waiting.model_dump(mode="json")), times=1)
    panel = _open_generation(workspace_preview, page)
    seed = panel.get_by_label("Map seed")
    seed.fill("123")
    sync = panel.get_by_role("button", name="Sync running world")
    expect(sync).to_be_disabled()
    panel.get_by_role("button", name="Map exchange").click()
    panel.get_by_role("button", name="Check for snapshot").click()
    panel.get_by_role("button", name="Back").click()
    expect(sync).to_be_enabled()
    expect(seed).to_have_value("123")


@pytest.mark.parametrize("change", ["none", "files", "space-age"])
def test_generation_retry_compares_with_the_last_readable_files(
    workspace_preview: str, page: Page, change: Literal["none", "files", "space-age"],
) -> None:
    from playwright.sync_api import expect

    initial = _serve_generation(page)
    panel = _open_generation(workspace_preview, page)
    seed = panel.get_by_label("Map seed")
    seed.fill("123")
    page.get_by_role("tab", name="Console").click()
    unavailable = initial.model_copy(update={
        "form": None, "revision": None, "space_age_enabled": False, "load_error": "Failed to read mod-list.json.",
    })
    page.route(_GENERATION_PATH, lambda route: route.fulfill(json=unavailable.model_dump(mode="json")), times=1)
    page.get_by_role("tab", name="Generation").click()
    failure = error_toast(page, "Unable to load")
    expect(failure).to_contain_text("Failed to read mod-list.json.")
    expect(panel).not_to_contain_text("Failed to read mod-list.json.")
    save = panel.get_by_role("button", name="Save", exact=True)
    expect(save).to_be_disabled()
    if change != "none":
        updated = (
            _generation_state(repaired=True, saved=True)
            if change == "files" else initial.model_copy(update={"space_age_enabled": False})
        )
        page.route(_GENERATION_PATH, lambda route: route.fulfill(json=updated.model_dump(mode="json")), times=1)
    failure.get_by_role("button", name="Retry").click()
    expect(failure).to_have_count(0)
    expect(seed).to_have_value("123")
    if change != "none":
        expect(panel.get_by_role("button", name="Discard & reload")).to_be_visible()
        expect(save).to_be_disabled()
    else:
        expect(save).to_be_enabled()


def test_generation_stale_revision_retains_draft_for_review(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    _serve_generation(page)
    panel = _open_generation(workspace_preview, page)
    seed = panel.get_by_label("Map seed")
    seed.fill("42")
    page.route(_GENERATION_PATH, lambda route: route.fulfill(status=412, json={"detail": "Reload Generation."}), times=1)
    save = panel.get_by_role("button", name="Save", exact=True)
    save.click()
    expect(error_toast(page)).to_contain_text("Reload Generation.")
    expect(save).to_be_disabled()
    panel.get_by_role("button", name="Review changes").click()
    expect(panel.get_by_role("cell", name="42", exact=True)).to_be_visible()
    panel.get_by_role("button", name="Back", exact=True).click()
    reload = panel.get_by_role("button", name="Discard & reload")
    page.route(_GENERATION_PATH, lambda route: route.fulfill(status=503), times=1)
    with page.expect_response(_GENERATION_PATH):
        reload.click()
    expect(page.get_by_role("region", name="Notifications").get_by_text("Unable to load")).to_be_visible()
    expect(seed).to_have_value("42")
    reload.click()
    expect(seed).to_have_value("2186340297")
    expect(save).to_be_disabled()


def test_generation_editor_tracks_edits_across_tabs(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    initial = _serve_generation(page)
    assert initial.revision
    panel = _open_generation(workspace_preview, page)
    planets = panel.get_by_role("group", name="Filter by planet")
    planets.get_by_role("button", name="Gleba").click()
    panel.get_by_role("slider", name="Gleba · Stone · Size", exact=True).press("ArrowRight")
    expect(panel.get_by_label("Gleba · Stone · Size percent")).to_have_value("105")
    panel.get_by_role("button", name="Terrain").click()
    planets.get_by_role("button", name="Nauvis").click()
    panel.get_by_label("Elevation").select_option("elevation_island")
    panel.get_by_role("button", name="Enemy").click()
    panel.get_by_label("Minimum cooldown", exact=True).fill("0.0001")
    save = panel.get_by_role("button", name="Save", exact=True)
    expect(save).to_be_disabled()
    panel.get_by_label("Minimum cooldown", exact=True).fill("3")
    panel.get_by_role("button", name="Advanced").click()
    panel.get_by_label("Pollution", exact=True).uncheck()
    panel.get_by_role("button", name="Resources").click()
    page.get_by_role("tab", name="Console").click()
    page.get_by_role("tab", name="Generation").click()
    expect(planets.get_by_role("button", name="Nauvis, unsaved changes")).to_be_visible()
    expect(planets.get_by_role("button", name="Gleba, unsaved changes")).to_be_visible()
    expect(save).to_be_enabled()
    with page.expect_request(_GENERATION_PATH) as request:
        save.click()
    assert request.value.post_data_json == {
        "revision": initial.revision.model_dump(),
        "controls": {"gleba_stone": {"values": {"size": 1.05}}},
        "numbers": {"enemy_expansion.min_expansion_cooldown": 3},
        "toggles": {"pollution.enabled": False}, "elevation": "elevation_island",
    }


def test_generation_numeric_input_preserves_intermediate_values(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    initial = _serve_generation(page)
    assert initial.revision
    panel = _open_generation(workspace_preview, page)
    field = panel.get_by_label("Nauvis · Iron ore · Size percent", exact=True)
    field.press("Control+a")
    field.press_sequentially("100.5")
    expect(field).to_have_value("100.5")
    field.fill("")
    save = panel.get_by_role("button", name="Save", exact=True)
    expect(save).to_be_disabled()
    field.press_sequentially("1000")
    expect(field).to_have_value("1000")
    panel.get_by_role("button", name="Terrain").click()
    bias = panel.get_by_label("Moisture bias", exact=True)
    bias.press_sequentially("-")
    expect(save).to_be_disabled()
    bias.press_sequentially("0.25")
    expect(bias).to_have_value("-0.25")
    with page.expect_request(_GENERATION_PATH) as request:
        save.click()
    assert request.value.post_data_json == {
        "revision": initial.revision.model_dump(),
        "controls": {"iron-ore": {"values": {"size": 10}}},
        "numbers": {"property_expression_names.control:moisture:bias": -0.25},
    }


def test_generation_slider_and_exact_input_stay_in_sync(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    _serve_generation(page)
    panel = _open_generation(workspace_preview, page)
    name = "Nauvis · Iron ore · Frequency"
    slider = panel.get_by_role("slider", name=name, exact=True)
    amount = panel.get_by_label(name + " percent", exact=True)
    slider.press("Tab")
    expect(amount).to_be_focused()
    expect(amount).to_have_accessible_description("100% · Clear to restore the game default")
    amount.press("Shift+Tab")
    expect(amount).to_have_accessible_description("")
    for typed, outward, key, expected in (("1000", "ArrowRight", "End", "600"), ("1", "ArrowLeft", "Home", "5")):
        amount.fill(typed)
        slider.press(outward)
        expect(amount).to_have_value(typed)
        slider.press(key)
        expect(amount).to_have_value(expected)
    slider.press("ArrowRight")
    expect(amount).to_have_value("10")
    for typed, position, snapped, percent in (
        ("1", 0.5, "0", "5"), ("100", 50.1, "50", "100"), ("1000", 99.9, "100", "600"),
    ):
        amount.fill(typed)
        slider.evaluate("""(el, position) => {
            el.valueAsNumber = position;
            el.dispatchEvent(new Event('input', {bubbles: true}));
        }""", position)
        expect(slider).to_have_value(snapped)
        expect(amount).to_have_value(percent)
    panel.get_by_role("button", name="Enemy").click()
    factor = panel.get_by_label("Time factor", exact=True)
    factor.fill("0.00001")
    factor.press("ArrowUp")
    expect(factor).to_have_value("0.000011")


@pytest.mark.parametrize("width", [320, 1280])
def test_generation_checkbox_hint_and_restore(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    def assert_amber_checkbox(control: Locator) -> None:
        expect(control).to_have_css("accent-color", "rgb(255, 164, 20)")
        expect(control).to_have_css("width", "16px")

    _serve_generation(page)
    page.set_viewport_size({"width": width, "height": 900})
    panel = _open_generation(workspace_preview, page)
    iron = panel.get_by_role("checkbox", name="Nauvis · Iron ore", exact=True)
    assert_amber_checkbox(iron)
    label = iron.locator("..")
    restore = panel.get_by_role("button", name="Restore Nauvis · Iron ore defaults", exact=True)
    if width == 320:
        assert_connected(label, label.locator("..").locator(".planet"), restore, divider=1)
    iron.press("Space")
    expect(iron).not_to_be_checked()
    expect(iron).to_have_css("outline-offset", "2px")
    expect(page.get_by_role("tooltip")).to_have_text("iron-ore")
    expect(iron).to_have_accessible_description("iron-ore")
    restore.click()
    expect(iron).to_be_checked()
    expect(iron).not_to_have_accessible_description("iron-ore")
    label.click()
    expect(iron).not_to_be_checked()
    expect(page.get_by_role("tooltip")).to_have_text("iron-ore")
    panel.get_by_role("button", name="Advanced").click()
    assert_amber_checkbox(panel.get_by_role("checkbox", name="Pollution", exact=True))


@pytest.mark.parametrize(("width", "stacked"), [(320, True), (768, False), (1280, False)])
def test_generation_options_fill_the_available_space(
    workspace_preview: str, page: Page, width: int, stacked: bool,
) -> None:
    from playwright.sync_api import expect

    _serve_generation(page)
    page.set_viewport_size({"width": width, "height": 900})
    panel = _open_generation(workspace_preview, page)
    options = panel.locator(".options")
    panel.get_by_role("button", name="Terrain").click()
    expect(panel.get_by_label("Elevation")).to_be_visible()
    fields = options.locator(".setting")
    assert_connected(fields.first, fields.nth(1), stacked=stacked, divider=1)
    panel.get_by_role("button", name="Gleba", exact=True).click()
    expect(options).to_have_count(0)

    groups = options.locator("section")
    for category, tall_group in (("Enemy", "Expansion"), ("Advanced", "Pollution")):
        panel.get_by_role("button", name=category, exact=True).click()
        heading = page.get_by_role("heading", name=tall_group, exact=True)
        tall = groups.filter(has=heading)
        expect(tall).to_be_visible()
        if stacked:
            assert_connected(*groups.all(), stacked=True, divider=1)
            continue
        headings = options.get_by_role("heading")
        assert_connected(headings.first, headings.nth(1), divider=1)
        column = groups.filter(has_not=heading).all()
        assert_connected(*column, stacked=True, divider=1)
        last, full = column[-1].bounding_box(), tall.bounding_box()
        assert last and full
        assert full["y"] + full["height"] == pytest.approx(last["y"] + last["height"], abs=0.5)


def test_generation_keyboard_focus_stays_clear_of_sticky_controls(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    _serve_generation(page)
    page.set_viewport_size({"width": 320, "height": 600})
    panel = _open_generation(workspace_preview, page, "&mode=compact")
    panel.get_by_role("button", name="Advanced").click()
    panel.get_by_label("Pollution", exact=True).uncheck()
    fields = panel.locator(".options input, .options button:enabled").all()
    fields[0].focus()
    for key, stops in (("Tab", fields[1:]), ("Shift+Tab", reversed(fields[:-1]))):
        for field in stops:
            page.keyboard.press(key)
            expect(field).to_be_focused()
            assert field.evaluate("""field => {
                const {left, top, width, height} = field.getBoundingClientRect();
                return field.contains(document.elementFromPoint(left + width / 2, top + height / 2));
            }""")


@pytest.mark.parametrize(("width", "rows"), [(320, 8), (1280, 32)])
def test_generation_uses_settings_page_size(workspace_preview: str, page: Page, width: int, rows: int) -> None:
    from playwright.sync_api import expect

    initial = _serve_generation(page)
    assert initial.form
    controls = initial.form.controls
    for index in range(20):
        controls[f"custom-{index}"] = controls["iron-ore"].model_copy(update={"label": f"Mod {index}", "planet": None})
    page.set_viewport_size({"width": width, "height": 800})
    panel = _open_generation(workspace_preview, page, f"&rows={rows}")
    size = panel.get_by_label("Rows per page")
    checkboxes = panel.get_by_role("checkbox")
    expect(size).to_have_value(str(rows))
    expect(checkboxes).to_have_count(rows)
    checkboxes.first.uncheck()
    panel.get_by_role("button", name="Next page").click()
    expect(checkboxes.first).to_be_focused()
    expect(panel.get_by_role("button", name="Nauvis, unsaved changes")).to_be_visible()
    size.select_option("all")
    expect(checkboxes).to_have_count(sum(row.category == "resources" for row in controls.values()))
    expect(checkboxes.first).not_to_be_checked()
    expect(panel.get_by_role("button", name="Next page")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_generation_and_configs_refresh_after_background_writes(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    _serve_generation(page)
    files = _serve_configs(page, single=True)
    page.goto(f"{workspace_preview}/?app_name=space_age&tab=configs")
    configs = page.locator("#app-configs-panel")
    content = _edit_config(configs)
    generation = page.locator("#app-generation-panel")
    page.get_by_role("tab", name="Generation").click()
    generation.get_by_label("Map seed").fill("123")
    route = _hold_request(page, _GENERATION_PATH, generation.get_by_role("button", name="Save", exact=True).click)
    page.get_by_role("tab", name="Configs").click()
    expect(configs.get_by_text("Waiting for Generation to finish saving…")).to_be_visible()
    expect(configs.get_by_role("button", name="Save", exact=True)).to_be_disabled()
    expect(content).to_contain_text("rate=30")
    files[CONFIG_SERVER_ID] = files[CONFIG_SERVER_ID].model_copy(update={"content": "players=42", "revision": "b" * 64})
    route.fulfill(json=_generation_state(repaired=True, saved=True).model_dump(mode="json"))
    configs.get_by_role("button", name="Review latest").click()
    expect(configs.locator(".review")).to_contain_text("players=42")
    expect(configs.locator(".review")).to_contain_text("rate=30")


def _blueprint_file(name: str) -> NodeBlueprintFileEntry:
    from apps._blueprint_models import NodeBlueprintFileEntry

    return NodeBlueprintFileEntry(
        id=f"Shared/{name}", relative_path=f"Shared/{name}", label=name, size_bytes=12,
        size_text="12 B", modified_at="2026-12-15T14:10:00.000+00:00", uploaded_by_display_name="Tester",
        uploaded_by_you=True, can_delete=True,
    )


def _serve_blueprints(page: Page, *rows: NodeBlueprintEntry) -> None:
    from apps._blueprint_models import NodeBlueprintList

    catalogue = NodeBlueprintList(app_name="factory", app_friendly="Prime", node="erin", blueprints=rows)
    page.route("**/blueprints", lambda route: route.fulfill(json=catalogue.model_dump(mode="json")))


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_blueprint_library(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    from apps._blueprint_icons import BlueprintIcon
    from apps._blueprint_models import NodeBlueprintEntry

    page.set_viewport_size({"width": width, "height": 900})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    factory = NodeBlueprintEntry(
        **_blueprint_file("Factory.sbp").model_dump(), session_name="Shared", config_file=_blueprint_file("Factory.sbpcfg"),
        icon=BlueprintIcon(id=59, colour="#5cb0c5"), revision="1" * 64,
    )
    legacy = factory.model_copy(update=dict(
        id="Shared/Catwalk.sbp", label="Catwalk.sbp", relative_path="Shared/Catwalk.sbp",
        config_file=None, icon=None, can_delete=False, uploaded_by_you=False,
        uploaded_by_display_name=None, ownership_conflict=True, delete_requires_sudo=True,
    ))
    _serve_blueprints(page, factory, legacy)
    page.route("**/blueprints/*", lambda route: route.fulfill(json={
        "message": "Saved.", "blueprint": factory.model_dump(mode="json"),
        "node": "erin", "app_name": "factory", "app_friendly": "Prime",
    }))
    page.goto(f"{workspace_preview}/?app_name=factory&tab=blueprints&mode=compact")
    library = page.get_by_role("region", name="Blueprint library")
    expect(library).to_be_visible()
    toolbar = page.locator(".blueprints .toolbar")
    filters = page.locator(".blueprints .filters")
    assert_connected(page.get_by_role("tablist"), toolbar, filters, stacked=True)
    for button, select in zip(toolbar.get_by_role("button").all(), filters.get_by_role("combobox").all(), strict=True):
        action, field = button.bounding_box(), select.bounding_box()
        assert action and field
        assert action["x"] == pytest.approx(field["x"], abs=0.5)
        assert action["width"] == pytest.approx(field["width"], abs=0.5)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    catwalk = library.get_by_role("button", name=re.compile("Catwalk"))
    expect(catwalk.locator("img")).to_have_attribute("src", re.compile("blueprint_compact|data:image/svg"))
    catwalk.click()
    details = page.locator("aside, dialog")
    expect(details.get_by_text("Ownership conflict", exact=True)).to_be_visible()
    expect(details.get_by_text(re.compile("sudo", re.IGNORECASE))).to_have_count(0)
    expect(page.get_by_role("button", name=re.compile("Delete"))).to_have_count(0)
    if width <= 850:
        page.keyboard.press("Escape")
    page.get_by_label("Filter blueprints").select_option("mine")
    expect(catwalk).to_have_count(0)
    library.get_by_role("button", name=re.compile("Factory")).click()
    page.get_by_role("button", name="Delete config only").click()
    dialog = page.get_by_role("dialog", name="Delete config only?")
    expect(dialog.get_by_text("Factory.sbpcfg")).to_be_visible()
    expect(dialog.get_by_text("Factory.sbp", exact=True)).to_have_count(0)
    with page.expect_request("**/blueprints/delete") as removal:
        dialog.get_by_role("button", name="Delete config", exact=True).click()
    assert removal.value.post_data_json == {"id": "Shared/Factory.sbpcfg", "revision": factory.revision}
    page.get_by_role("button", name="Upload", exact=True).click()
    picker = page.locator('input[type=file][accept*=".sbp"]')
    module: FilePayload = {"name": "Station.sbp", "mimeType": "application/octet-stream", "buffer": b"module"}
    config: FilePayload = {"name": "Other.sbpcfg", "mimeType": "application/octet-stream", "buffer": b"config"}
    picker.set_input_files([module, config])
    expect(page.get_by_text("The config must be named Station.sbpcfg.")).to_be_visible()
    expect(page.get_by_role("button", name="Upload both files")).to_be_disabled()
    page.get_by_role("button", name="Change files").click()
    config["name"] = "Station.sbpcfg"
    picker.set_input_files([config, module])
    with page.expect_request("**/blueprints/upload") as upload, page.expect_response("**/blueprints"):
        page.get_by_role("button", name="Upload both files").click()
    body = upload.value.post_data_buffer or b""
    assert body.count(b'name="upload"') == 2 and b"Station.sbpcfg" in body and b"Station.sbp" in body
    assert not errors


def test_blueprint_paging_and_long_names(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._blueprint_models import NodeBlueprintEntry

    page.set_viewport_size({"width": 920, "height": 590})
    names = ["A" * 220, "B" * 220, *(f"Station {i}" for i in range(1, 24))]
    _serve_blueprints(page, *(
        NodeBlueprintEntry(**_blueprint_file(f"{name}.sbp").model_dump(), session_name="Shared")
        for name in names
    ))
    page.goto(f"{workspace_preview}/?app_name=factory&tab=blueprints")
    library = page.get_by_role("region", name="Blueprint library")
    details = page.get_by_role("complementary").filter(has_text="Shared blueprint")
    expect(details).to_be_visible()
    assert details.evaluate("el => el.clientHeight <= innerHeight && el.scrollWidth === el.clientWidth")
    details.get_by_role("button", name="Delete module").focus()
    assert details.evaluate("el => el.scrollTop > 0")
    library.get_by_role("button", name=re.compile(names[1])).click()
    expect(details.get_by_role("heading", name=names[1])).to_be_in_viewport()
    assert details.evaluate("el => el.scrollTop === 0")
    for direction in ("Next", "Previous"):
        library.get_by_role("button", name=f"{direction} page").press("Enter")
        first = library.get_by_role("button").first
        expect(first).to_be_focused()
        expect(first).to_be_in_viewport()


def test_blueprint_delete_requires_new_confirmation_after_change(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._blueprint_models import NodeBlueprintEntry

    station = _blueprint_file("Station.sbp").model_copy(update={
        "uploaded_by_you": False, "uploaded_by_display_name": "Builder",
    })
    module = NodeBlueprintEntry(**station.model_dump(), session_name="Shared", revision="1" * 64)
    _serve_blueprints(page, module)
    page.route("**/blueprints/delete", lambda route: route.fulfill(status=412, json={"detail": "Blueprint changed."}))
    page.goto(f"{workspace_preview}/?app_name=factory&tab=blueprints")
    expect(page.get_by_text("Uploaded by Builder")).to_be_visible()
    expect(page.get_by_text("Sudo access", exact=True)).to_have_count(0)
    page.get_by_role("button", name="Delete module").click()
    dialog = page.get_by_role("dialog", name="Delete blueprint?")
    expect(dialog.get_by_text("Station.sbpcfg")).to_have_count(0)
    pair = module.model_copy(update={
        "config_file": _blueprint_file("Station.sbpcfg"), "revision": "2" * 64, "delete_requires_sudo": True,
    })
    _serve_blueprints(page, pair)
    with page.expect_request("**/blueprints/delete") as stale, page.expect_response("**/blueprints"):
        dialog.get_by_role("button", name="Delete module").click()
    assert stale.value.post_data_json == {"id": module.id, "revision": module.revision}
    expect(page.get_by_text("Blueprint changed.", exact=True)).to_be_visible()
    expect(dialog).to_have_count(0)
    expect(page.get_by_text("Uploaded by Builder")).to_be_visible()
    expect(page.get_by_text("Uploaded by you")).to_be_visible()
    expect(page.get_by_text("Sudo access", exact=True)).to_have_count(0)
    page.get_by_role("button", name="Delete both files").click()
    expect(dialog.get_by_text("Station.sbpcfg")).to_be_visible()
    with page.expect_request("**/blueprints/delete") as current:
        dialog.get_by_role("button", name="Delete both files").click()
    assert current.value.post_data_json == {"id": pair.id, "revision": pair.revision}


def _serve_saves(
    page: Page, policy: SavePolicy | None, *rows: SaveRow, revision: str = "a" * 64,
) -> SaveCatalogue:
    from apps._save_models import SaveCatalogue

    assert policy is not None
    catalogue = SaveCatalogue(
        policy=policy, rows=rows, revision=revision, running=False, status="ready",
        upload_allowed=True, upload_disabled=None, max_upload_bytes=2**33, max_extracted_bytes=2**34,
    )
    page.route("**/saves/catalogue", lambda route: route.fulfill(json=catalogue.model_dump(mode="json")))
    return catalogue


def _track_save_scans(page: Page) -> list[str]:
    scans: list[str] = []
    page.on("request", lambda req: scans.append(req.url) if req.url.endswith("/saves/catalogue") else None)
    return scans


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_workspace_saves(workspace_preview: str, page: Page, width: int) -> None:
    from urllib.parse import parse_qs, urlsplit

    from playwright.sync_api import expect

    from apps.sevendays import SevenDays

    page.set_viewport_size({"width": width, "height": 900})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    world = "Jiwufiba County"
    other = "West Bemito County"
    target = _save_row("MyMeaton", world=other)
    catalogue = _serve_saves(
        page, SevenDays.save_policy,
        _save_row(world, world=world, terrain=True, configured=True),
        _save_row("MyMeaton", world=world, configured=True),
        _save_row("MyGame", world=world),
        _save_row(other, world=other, terrain=True), target,
    )
    page.goto(f"{workspace_preview}/?app_name=editable&tab=saves")
    panel = page.get_by_role("tabpanel", name="Saves")
    expect(panel.get_by_text("3 saves")).to_be_visible()
    expect(panel.get_by_text("2 worlds")).to_be_visible()
    expect(panel.get_by_role("region", name=world).get_by_text("Next start")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-saves-{width}.png")
    panel.get_by_role("button", name=f"Download {other} / MyMeaton").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_text("624.0 MiB")).to_be_visible()
    download = dialog.get_by_role("link", name="Download ZIP")

    def query() -> dict[str, list[str]]:
        return parse_qs(urlsplit(download.get_attribute("href") or "").query)

    assert query() == {"save_id": [target.id]}
    dialog.get_by_text("Include terrain").click()
    assert query() == {"save_id": [target.id], "portable": ["false"]}
    expect(dialog.get_by_text("624.0 MiB")).to_have_count(0)
    page.keyboard.press("Escape")
    panel.get_by_role("button", name=f"Manage {world} / Terrain").click()
    expect(dialog.get_by_role("button", name="Delete")).to_be_disabled()
    expect(dialog.get_by_text("Protected by the current selection.")).to_be_visible()
    page.keyboard.press("Escape")
    preview = panel.get_by_role("button", name=f"Preview next start with {other} / MyMeaton")
    preview.click()
    bar = panel.locator(".save-bar")
    expect(bar.get_by_text(f"{world} / MyMeaton")).to_be_visible()
    expect(bar.get_by_text(f"{other} / MyMeaton")).to_be_in_viewport()
    apply = bar.get_by_role("button", name="Apply change")
    expect(apply).to_be_in_viewport()
    page.route("**/saves/select", lambda route: route.fulfill(status=412, json={"detail": "Review again."}))
    with page.expect_response("**/saves/catalogue"), page.expect_request("**/saves/select") as request:
        apply.click()
    assert request.value.post_data_json == {"revision": catalogue.revision, "id": target.id}
    expect(bar).not_to_be_visible()
    expect(error_toast(page)).to_contain_text("Review again.")
    assert not errors


@pytest.mark.parametrize("width", [390, 1280])
def test_saves_offscreen_selection_survives_refresh(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    from apps.factorio import Factorio

    count = 300
    page.set_viewport_size({"width": width, "height": 800})
    catalogue = _serve_saves(
        page, Factorio.save_policy, *(_save_row(f"Factory {i}.zip") for i in range(count - 1)),
        _save_row("long-name-" * 8 + ".zip"),
    )
    page.goto(f"{workspace_preview}/?app_name=editable&tab=saves")
    rows = page.locator(".saves .entry")
    expect(rows).to_have_count(count)
    last = rows.last.locator(".choose")
    last.focus()
    expect(last).to_be_in_viewport()
    page.keyboard.press("Enter")
    expect(last).to_have_attribute("aria-pressed", "true")
    apply = page.get_by_role("button", name="Apply change")
    expect(apply).to_be_in_viewport()

    link = rows.last.locator("a.download")
    href = link.get_attribute("href")
    assert href
    link.evaluate("element => element.dataset.preserved = 'yes'")
    refresh = page.get_by_role("button", name="Refresh catalogue")
    pending = _hold_request(page, "**/saves/catalogue", refresh.click)
    expect(apply).to_be_disabled()
    expect(link).to_have_attribute("aria-disabled", "true")
    assert link.get_attribute("href") is None
    pending.fulfill(json=catalogue.model_dump(mode="json"))
    expect(link).to_have_attribute("href", href)
    expect(link).to_have_attribute("data-preserved", "yes")
    expect(last).to_have_attribute("aria-pressed", "true")
    expect(apply).to_be_enabled()
    if width == 390:
        page.set_viewport_size({"width": 1280, "height": 800})
        visible, offscreen = cast(list[int], rows.evaluate_all("rows => [rows[0].offsetHeight, rows.at(-1).offsetHeight]"))
        assert offscreen == visible


def test_saves_refresh_revokes_actions_at_the_same_revision(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._save_models import SaveAction
    from apps.factorio import Factorio

    target = _save_row("Main.zip")
    _serve_saves(page, Factorio.save_policy, target)
    page.goto(f"{workspace_preview}/?app_name=editable&tab=saves")
    page.get_by_role("button", name="Preview next start with Main.zip").click()
    expect(page.locator(".saves a.download")).to_have_count(1)
    restricted = target.model_copy(update={"actions": (), "disabled": {SaveAction.DOWNLOAD: "Unavailable."}})
    _serve_saves(page, Factorio.save_policy, restricted)
    page.get_by_role("button", name="Refresh catalogue").click()
    expect(page.get_by_role("button", name="Download Main.zip")).to_be_disabled()
    expect(page.locator(".saves a.download")).to_have_count(0)
    expect(page.get_by_role("button", name="Apply change")).to_have_count(0)
    expect(error_toast(page)).to_contain_text("Saves changed")


def test_saves_wait_for_selection_before_refreshing_on_return(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps.factorio import Factorio

    _serve_saves(page, Factorio.save_policy, _save_row("Main.zip"))
    page.goto(f"{workspace_preview}/?app_name=editable&tab=saves")
    page.get_by_role("button", name="Preview next start with Main.zip").click()
    apply = page.get_by_role("button", name="Apply change")
    pending = _hold_request(page, "**/saves/select", apply.click)
    _serve_saves(page, Factorio.save_policy, _save_row("Main.zip", configured=True), revision="b" * 64)
    scans = _track_save_scans(page)
    page.get_by_role("tab", name="Settings").click()
    page.get_by_role("tab", name="Saves").click()
    expect(apply).to_be_disabled()
    with page.expect_response("**/saves/catalogue"):
        pending.fulfill(json={"message": "Selected."})
    expect(page.get_by_role("button", name="Details for Main.zip")).to_contain_text("Next start")
    expect(error_toast(page)).to_have_count(0)
    assert len(scans) == 1


def test_save_comparison_keeps_actions_visible_with_long_names(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps.minecraft import Minecraft

    page.set_viewport_size({"width": 320, "height": 560})
    current = _save_row("Main", configured=True)
    target = _save_row("W" * 199 + "2")
    _serve_saves(page, Minecraft.save_policy, current, target)
    page.goto(f"{workspace_preview}/?app_name=editable&tab=saves")
    page.get_by_role("button", name=re.compile("Preview next start")).click()
    bar = page.locator(".save-bar").filter(has_text="Proposed")
    expect(bar.get_by_text(current.name)).to_be_in_viewport()
    expect(bar.get_by_role("button", name="Apply change")).to_be_in_viewport()
    expect(bar.get_by_text("Proposed", exact=False)).to_be_in_viewport()
    assert bar.evaluate("element => element.clientHeight < innerHeight / 2")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_saves_preserve_settings_edits(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._save_models import SaveKind
    from apps.factorio import Factorio

    autosave = _save_row("_autosave5.zip").model_copy(update={"kind": SaveKind.AUTOSAVE})
    _serve_saves(page, Factorio.save_policy, _save_row("factory.zip", configured=True), autosave)
    page.goto(f"{workspace_preview}/?app_name=editable&tab=settings&search=xp")
    field = page.get_by_label("XP multiplier numeric value")
    field.fill("125")
    page.get_by_role("tab", name="Saves").click()
    expect(page.get_by_text("Named saves")).to_be_visible()
    expect(page.get_by_text("Autosaves")).to_be_visible()
    expect(page.get_by_text("Save or discard your Settings edits", exact=False)).to_be_visible()
    expect(page.get_by_role("button", name=re.compile("Preview next start"))).to_have_count(0)
    page.get_by_role("tab", name="Settings").click()
    expect(field).to_have_value("125")


def test_saves_confirm_selection_and_delete(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps.factorio import Factorio

    original = _save_row("factory.zip", configured=True)
    next_start = _save_row("factory2.zip")
    catalogue = _serve_saves(page, Factorio.save_policy, original, next_start)
    page.goto(f"{workspace_preview}/?app_name=editable&tab=saves")
    panel = page.get_by_role("tabpanel", name="Saves")
    panel.get_by_role("button", name="Manage factory2.zip").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    page.mouse.click(4, 100)
    expect(dialog).not_to_be_visible()
    panel.get_by_role("button", name="Manage factory2.zip").click()
    dialog.get_by_role("button", name="Use on next start").click()
    expect(dialog.get_by_text(original.name)).to_be_visible()
    page.route("**/saves/select", lambda route: route.fulfill(json={"message": "Selected."}))
    selected = _serve_saves(
        page, Factorio.save_policy, _save_row(original.name), _save_row(next_start.name, configured=True), revision="c" * 64,
    )
    with page.expect_request("**/saves/select") as selection:
        dialog.get_by_role("button", name="Use on next start").click()
    assert selection.value.post_data_json == {"revision": catalogue.revision, "id": next_start.id}
    expect(panel.get_by_role("button", name="Details for factory2.zip")).to_contain_text("Next start")
    with page.expect_response("**/editable/settings"):
        page.get_by_role("tab", name="Settings").click()
    with page.expect_response("**/saves/catalogue"):
        page.get_by_role("tab", name="Saves").click()
    panel.get_by_role("button", name="Manage factory.zip").click()
    dialog.get_by_role("button", name="Delete").click()
    expect(dialog.get_by_text(original.name)).to_be_visible()
    page.route("**/saves/delete", lambda route: route.fulfill(json={"message": "Deleted."}))
    _serve_saves(page, Factorio.save_policy, _save_row(next_start.name, configured=True))
    with page.expect_request("**/saves/delete") as deletion:
        dialog.get_by_role("button", name="Delete permanently").click()
    assert deletion.value.post_data_json == {"revision": selected.revision, "id": original.id}
    expect(panel.get_by_text(original.name)).to_have_count(0)


def _stage_save(page: Page, catalogue: SaveCatalogue, suggested: SaveDestination) -> Locator:
    from datetime import datetime, timedelta, timezone

    from playwright.sync_api import expect

    from apps._save_models import SavePreview, TerrainImport

    terrain = isinstance(suggested, TerrainImport)
    preview = SavePreview(
        upload_id="b" * 32, revision=catalogue.revision, filenames=("world.zip",),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=30), includes_save=True,
        includes_terrain=terrain, matching_terrain=terrain, suggested=suggested,
    )
    page.route("**/saves/upload", lambda route: route.fulfill(json=preview.model_dump(mode="json")), times=1)
    page.get_by_role("button", name="Upload", exact=True).click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Save files").set_input_files(
        {"name": "world.zip", "mimeType": "application/zip", "buffer": b"placeholder"}
    )
    dialog.get_by_role("button", name="Upload for review").click()
    expect(dialog.get_by_role("heading", name="Review upload")).to_be_visible()
    page.mouse.click(4, 100)
    expect(dialog).to_be_visible()
    return dialog


def test_save_packages_require_two_non_empty_files(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._scs_truck_simulator import ScsTruckSimulator

    catalogue = _serve_saves(page, ScsTruckSimulator.save_policy)
    page.goto(f"{workspace_preview}/?app_name=editable&tab=saves")
    page.get_by_role("button", name="Upload", exact=True).click()
    dialog = page.get_by_role("dialog")
    files = dialog.get_by_label("Save files")
    inspect = dialog.get_by_role("button", name="Upload for review")
    config, data = catalogue.policy.filenames
    files.set_input_files([
        {"name": config, "mimeType": "text/plain", "buffer": b"config"},
        {"name": data, "mimeType": "application/octet-stream", "buffer": b""},
    ])
    expect(inspect).to_be_disabled()
    expect(error_toast(page)).to_contain_text("Save files cannot be empty.")
    files.set_input_files([
        {"name": data, "mimeType": "application/octet-stream", "buffer": b"package"},
        {"name": config, "mimeType": "text/plain", "buffer": b"config"},
    ])
    expect(inspect).to_be_enabled()


def test_save_upload_can_close_while_loading(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps.minecraft import Minecraft

    _serve_saves(page, Minecraft.save_policy)
    page.goto(f"{workspace_preview}/?app_name=editable&tab=saves")
    upload = page.get_by_role("button", name="Upload", exact=True)
    script = "**/assets/Upload-*.js"
    pending = _hold_request(page, script, upload.click)
    dialog = page.get_by_role("dialog", name="Upload saves")
    expect(dialog.get_by_role("status")).to_contain_text("Loading Upload saves")
    page.keyboard.press("Escape")
    expect(upload).to_be_focused()
    with page.expect_response(script):
        pending.continue_()
    expect(dialog).to_have_count(0)
    upload.click()
    expect(dialog.get_by_label("Save files")).to_be_visible()


def test_workspace_save_upload(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._save_models import WorldImport
    from apps.minecraft import Minecraft

    world = _save_row("Nested/world")
    catalogue = _serve_saves(page, Minecraft.save_policy, world)
    suggested = WorldImport(folder="world")
    apply_url = "**/saves/upload/*/apply"
    discard_url = "**/saves/upload/*/discard"
    page.route(apply_url, lambda route: route.fulfill(json={"message": "Installed."}))
    page.route(discard_url, lambda route: route.fulfill(json={"message": "Discarded."}))
    page.goto(f"{workspace_preview}/?app_name=editable&tab=saves")
    _stage_save(page, catalogue, suggested)
    with page.expect_request(discard_url):
        page.keyboard.press("Escape")
    dialog = _stage_save(page, catalogue, suggested)
    folder = dialog.get_by_label("World folder")
    expect(folder).to_have_value(suggested.folder)
    folder.fill(world.name)
    consent = dialog.get_by_role("checkbox", name="Replace Nested/world")
    apply = dialog.get_by_role("button", name="Apply upload")
    expect(apply).to_be_disabled()
    dialog.get_by_text("Replace Nested/world").click()
    expect(apply).to_be_enabled()
    folder.fill("New")
    folder.fill(world.name)
    expect(consent).not_to_be_checked()
    dialog.get_by_text("Replace Nested/world").click()
    with page.expect_request(apply_url) as request, page.expect_response("**/saves/catalogue"):
        apply.click()
    assert request.value.post_data_json == {
        "revision": catalogue.revision, "destination": {"kind": "world", "folder": world.name}, "replace_ids": [world.id]
    }
    expect(dialog).not_to_be_visible()


def test_leaving_saves_during_apply_discards_only_after_rejection(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._save_models import WorldImport
    from apps.minecraft import Minecraft

    catalogue = _serve_saves(page, Minecraft.save_policy)
    pending: list[Route] = []
    apply_url = "**/saves/upload/*/apply"
    discard_url = "**/saves/upload/*/discard"
    page.route(apply_url, lambda route: pending.append(route))
    page.route(discard_url, lambda route: route.fulfill(json={"message": "Discarded."}))
    page.goto(f"{workspace_preview}/?app_name=editable&tab=settings")
    page.get_by_role("tab", name="Saves").click()
    dialog = _stage_save(page, catalogue, WorldImport(folder="world"))
    with page.expect_request(apply_url):
        dialog.get_by_role("button", name="Apply upload").click()
    page.go_back()
    expect(dialog).not_to_be_visible()
    with page.expect_request(discard_url, timeout=5000):
        pending[0].fulfill(status=409, json={"detail": "Choose a new name."})


def test_workspace_save_reuse_terrain(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._save_models import TerrainImport
    from apps.sevendays import SevenDays

    world = "Moon"
    catalogue = _serve_saves(page, SevenDays.save_policy, _save_row(world, world=world, terrain=True))
    apply_url = "**/saves/upload/*/apply"
    page.route(apply_url, lambda route: route.fulfill(json={"message": "Installed."}))
    page.route(apply_url, lambda route: route.fulfill(status=409, json={"detail": "Choose a new name."}), times=1)
    page.goto(f"{workspace_preview}/?app_name=editable&tab=saves")
    dialog = _stage_save(page, catalogue, TerrainImport(world=world, save="Base"))
    expect(dialog.get_by_label("World", exact=True)).not_to_be_editable()
    scans = _track_save_scans(page)
    apply = dialog.get_by_role("button", name="Apply upload")
    expect(apply).to_be_disabled()
    dialog.get_by_text("Reuse matching terrain").click()
    apply.click()
    expect(error_toast(page)).to_contain_text("Choose a new name.")
    dialog.get_by_label("Save name").fill("New")
    assert not scans
    with page.expect_request(apply_url) as request, page.expect_response("**/saves/catalogue"):
        apply.click()
    assert len(scans) == 1
    assert request.value.post_data_json == {
        "revision": catalogue.revision,
        "destination": TerrainImport(world=world, save="New", reuse_terrain=True).model_dump(),
        "replace_ids": [],
    }
    expect(dialog).not_to_be_visible()


def test_save_upload_retries_catalogue_without_resending_files(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._save_models import WorldImport
    from apps.minecraft import Minecraft

    _serve_saves(page, Minecraft.save_policy)
    page.goto(f"{workspace_preview}/?app_name=editable&tab=saves")
    expect(page.get_by_text("No saves yet")).to_be_visible()
    world = _save_row("New")
    current = _serve_saves(page, Minecraft.save_policy, world, revision="d" * 64)
    page.route("**/saves/catalogue", lambda route: route.fulfill(status=503, json={"detail": "Offline"}), times=1)
    dialog = _stage_save(page, current, WorldImport(folder=world.name))
    expect(dialog.get_by_role("button", name="Apply upload")).to_be_disabled()
    retry = dialog.get_by_role("button", name="Retry catalogue")
    expect(dialog.locator(".notification-stack article")).to_contain_text("saves")
    expect(retry).to_have_count(0)
    dialog.get_by_label("Dismiss notification").click()
    expect(retry).to_be_visible()
    retry.click()
    expect(dialog.get_by_text("Replace New")).to_be_visible()
    expect(dialog.get_by_role("button", name="Apply upload")).to_be_disabled()
    page.route("**/saves/upload/*/discard", lambda route: route.fulfill(json={"message": "Discarded."}))
    with page.expect_request("**/saves/upload/*/discard"):
        dialog.get_by_role("button", name="Discard").click()


@pytest.mark.parametrize("width", [390, 1280])
def test_workspace_mods(workspace_preview: str, page: Page, width: int) -> None:
    from zipfile import ZipFile

    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 900})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(f"{workspace_preview}/?tab=mods&rows=8")
    expect(page.get_by_text("1–8 of 13")).to_be_visible()
    mods = page.get_by_role("tabpanel", name="Mods")
    expect(mods.get_by_label("Order", exact=True)).to_have_value("source")
    assert_connected(mods.locator(".bar"), mods.locator(".toolbar"), mods.locator(".listing"), stacked=True)
    page.get_by_label("Next page").click()
    expect(page.get_by_text("9–13 of 13")).to_be_visible()
    page.get_by_label("Search mods").fill("alpha")
    row = page.locator(".entry").filter(has_text="alpha")
    row.get_by_role("button", expanded=False).click()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-mods-{width}.png")
    with page.expect_download(timeout=5000) as download:
        row.get_by_role("button", name=re.compile("Download alpha")).click()
    with ZipFile(download.value.path()) as archive:
        assert archive.namelist() == ["alpha.jar"]
    properties = row.get_by_role("button", name="Properties")
    properties.click()
    dialog = page.get_by_role("dialog", name="alpha.jar Properties", exact=True)
    expect(dialog.get_by_role("heading")).to_have_text("alpha.jar / Properties")
    draft = dialog.get_by_label("Description", exact=True)
    original = draft.input_value()
    draft.fill("Discard this draft")
    page.mouse.click(4, 100)
    expect(draft).to_have_value("Discard this draft")
    assert dialog.evaluate("""el => el.getAnimations().some(animation =>
        animation.effect.getKeyframes().some(frame => frame.borderColor))""")
    draft.fill(original)
    page.mouse.click(4, 100)
    expect(dialog).not_to_be_visible()
    expect(properties).to_be_focused()
    properties.click()
    expect(draft).to_have_value(original)
    expect(dialog.get_by_role("combobox", name="Download").locator("option")).to_have_text(
        ["Allowed", "Artifact", "Not downloadable"]
    )
    description = f"Description at {width}"
    draft.fill(description)
    if width == 390:
        dialog.get_by_role("button", name="Add link").click()
        dialog.get_by_label("Page name").fill("Project")
        dialog.get_by_label("Page URL").fill("https://example.org/mod")
    dialog.get_by_role("button", name="Save", exact=True).click()
    expect(row.get_by_text(description)).to_be_visible()
    if width == 390:
        expect(row.get_by_role("link", name="Project")).to_have_attribute("href", "https://example.org/mod")
    page.get_by_role("button", name="Select", exact=True).click()
    page.get_by_role("button", name="Select page").click()
    expect(page.get_by_text("1 selected")).to_be_visible()
    page.get_by_label("Search mods").clear()
    page.get_by_role("button", name="Select page").click()
    expect(page.get_by_text("8 selected")).to_be_visible()
    page.get_by_label("Next page").click()
    page.get_by_role("button", name="Select page").click()
    expect(page.get_by_text("13 selected")).to_be_visible()
    mods.locator(".listing").evaluate("el => el.style.minHeight = '200vh'")
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    expect(page.locator(".app-workspace > .controls")).not_to_be_in_viewport()
    assert_connected(page.get_by_role("tablist"), mods.locator(".bar"), stacked=True)
    page.get_by_role("button", name="Cancel", exact=True).click()
    page.get_by_role("tab", name="Console").click()
    with page.expect_response("**/mods/catalogue?known=*") as refresh:
        page.get_by_role("tab", name="Mods").click()
    assert refresh.value.json()["catalogue"] is None
    expect(page.get_by_text("9–13 of 13")).to_be_visible()
    assert not errors


@pytest.mark.parametrize("width", [390, 1280])
def test_workspace_mods_export(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{workspace_preview}/?app_name=ets&tab=mods")
    link = page.get_by_role("link", name=re.compile("Doubles Anywhere"))
    expect(link).to_have_attribute("href", re.compile(r"id=1113405579$"))
    expect(page.get_by_text("1113405579")).to_have_count(0)
    page.get_by_label("Search mods").fill("1113405579")
    row = page.locator(".entry")
    expect(row).to_have_count(1)
    expect(row.locator(".disclosure > span").first).to_have_text("3")
    row.get_by_role("button", expanded=False).click()
    expect(row.get_by_text("1113405579")).to_be_visible()
    expect(row.locator(".details")).not_to_contain_text("Export order")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-ets-{width}.png")
    row.get_by_role("button", name="Properties").click()
    dialog = page.get_by_role("dialog", name="Doubles Anywhere Properties", exact=True)
    expect(dialog.get_by_role("heading")).to_have_text("Doubles Anywhere / Properties")
    expect(dialog.locator(".dialog-body")).not_to_contain_text("Doubles Anywhere")
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-mod-properties-{width}.png")
    expect(dialog.get_by_role("combobox")).to_have_count(0)
    description = f"Workshop note at {width}"
    dialog.get_by_label("Description", exact=True).fill(description)
    dialog.get_by_role("button", name="Save", exact=True).click()
    expect(row.get_by_text(description)).to_be_visible()


def _mod_feed(body: bytes) -> tuple[ModPanelFeed, ModCatalogue]:
    from web_api.mod_models import ModPanelFeed

    feed = ModPanelFeed.model_validate_json(body)
    assert feed.catalogue is not None
    return feed, feed.catalogue


def _mod_action(page: Page, label: str) -> None:
    bar = page.locator(".mods .bar")
    bar.wait_for()
    button = bar.get_by_role("button", name=label, exact=True)
    if not button.is_visible():
        bar.get_by_role("button", name="More mod actions").click()
    button.click()


def test_workspace_mods_loads_only_requested_tools(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    scripts: list[str] = []
    page.on("request", lambda request: scripts.append(request.url) if request.url.endswith(".js") else None)
    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=mods")
    row = page.locator(".mods .entry").filter(has_text="alpha.jar")
    row.get_by_role("button", expanded=False).click()
    tools = ("FactorioDrawer", "WorkshopEditor", "MetadataDialog", "LauncherMetadata", "Packs", "Upload", "ModList")
    assert not any(f"/assets/{tool}-" in url for url in scripts for tool in tools)
    properties = row.get_by_role("button", name="Properties")
    script = "**/assets/ModEditor-*.js"
    pending = _hold_request(page, script, properties.click)
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_role("status")).to_contain_text("Loading Properties")
    expect(dialog.get_by_role("button", name="Save", exact=True)).to_be_disabled()
    page.keyboard.press("Escape")
    expect(properties).to_be_focused()
    with page.expect_response(script):
        pending.continue_()
    expect(dialog).to_have_count(0)
    properties.click()
    name = dialog.get_by_label("Display name")
    name.fill("Unsaved")
    launcher = dialog.get_by_role("button", name="Launcher metadata")
    pending = _hold_request(page, "**/assets/LauncherMetadata-*.js", launcher.click)
    dialog.get_by_role("button", name="Details").click()
    pending.continue_()
    expect(dialog.locator("form [hidden] fieldset")).to_have_count(1)
    expect(name).to_have_value("Unsaved")
    with page.expect_request("**/metadata/preview"):
        launcher.click()
    assert sum("/assets/ModEditor-" in url for url in scripts) == 1


def test_workspace_mods_close_wins_over_import_completion(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=mods")
    pending = _hold_request(page, "**/assets/MetadataDialog-*.js", lambda: _mod_action(page, "Launcher metadata"))
    dialog = page.get_by_role("dialog", name="Launcher metadata")
    expect(dialog.get_by_role("status")).to_contain_text("Loading Launcher metadata")
    # Dismiss in the same browser task as module evaluation, before the native close event.
    response = pending.fetch()
    dismiss = """document.querySelector('dialog[open] [aria-label="Close dialog"]').click();"""
    pending.fulfill(response=response, body=dismiss + response.text())
    expect(page.locator("dialog").filter(has_text="Launcher metadata")).to_have_count(0)
    with page.expect_request("**/metadata/job"):
        _mod_action(page, "Launcher metadata")
    expect(dialog.get_by_role("button", name="Scan all mods")).to_be_enabled()


@pytest.mark.parametrize("width", [390, 1280])
def test_workspace_mods_offscreen_rows(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    from apps._mod_models import ModReference

    count = 300

    def large_catalogue(route: Route) -> None:
        response = route.fetch()
        feed, catalogue = _mod_feed(response.body())
        sample = catalogue.mods[0]
        catalogue.mods = tuple(
            sample.model_copy(update={"id": ModReference.local(str(i)).id, "friendly": f"Example {i}"})
            for i in range(count)
        )
        route.fulfill(response=response, body=feed.model_dump_json())

    page.set_viewport_size({"width": width, "height": 800})
    page.route("**/mods/catalogue", large_catalogue)
    page.goto(f"{workspace_preview}/?tab=mods&rows=all")
    rows = page.locator(".mods .entry")
    expect(rows).to_have_count(count)
    last = rows.last.locator(".disclosure")
    last.focus()
    expect(last).to_be_in_viewport()
    page.keyboard.press("Enter")
    expect(rows.last.get_by_role("button", name="Properties")).to_be_visible()
    _mod_action(page, "Select")
    _mod_action(page, "Select page")
    # A visited offscreen row must no longer reserve its old disclosure height.
    visible, offscreen = cast(list[int], rows.evaluate_all("rows => [rows[1].offsetHeight, rows.at(-1).offsetHeight]"))
    assert offscreen == pytest.approx(visible, abs=2)
    search = page.get_by_label("Search mods")
    search.fill(f"Example {count - 1}")
    expect(rows).to_have_count(1)
    expect(rows.get_by_role("checkbox")).to_be_checked()
    bar = page.locator(".mods .bar")
    expect(bar).to_contain_text(f"{count} selected")
    _mod_action(page, "Clear page")
    expect(bar).to_contain_text(f"{count - 1} selected")
    search.clear()
    _mod_action(page, "Select page")
    _mod_action(page, "Clear page")
    expect(bar).to_contain_text("0 selected")
    _mod_action(page, "Cancel")
    expect(last).to_have_attribute("aria-expanded", "true")


def test_mod_batch_keeps_only_failed_items_selected(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._mod_models import ModAction
    from apps._mod_workspace import ModBatch, ModOutcome, ModResults

    with page.expect_response("**/mods/catalogue") as initial:
        page.goto(f"{workspace_preview}/?tab=mods")
    _, catalogue = _mod_feed(initial.value.body())
    ids = {row.name: row.id for row in catalogue.mods}
    page.get_by_role("button", name="Select", exact=True).click()
    alpha = page.get_by_label("Select alpha.jar")
    beta = page.get_by_label("Select beta.jar")
    alpha.press("Space")
    beta.press("Space")
    _mod_action(page, "Delete")
    confirm = page.get_by_role("dialog").get_by_role("button", name="Delete", exact=True)
    route = _hold_request(page, "**/mods/batch", confirm.click)
    batch = ModBatch.model_validate(route.request.post_data_json)
    assert batch.action is ModAction.DELETE and batch.revision == catalogue.revision
    assert set(batch.ids) == {ids["alpha.jar"], ids["beta.jar"]}
    response = ModResults(results=(
        ModOutcome(id=ids["alpha.jar"], success=True, message="Deleted."),
        ModOutcome(id=ids["beta.jar"], success=False, message="Busy."),
    ))
    route.fulfill(json=response.model_dump(mode="json"))
    expect(page.get_by_text("1 of 2 succeeded")).to_be_visible()
    expect(page.get_by_text("beta.jar · Busy.")).to_be_visible()
    expect(page.get_by_text("1 selected", exact=True)).to_be_visible()
    expect(alpha).not_to_be_checked()
    expect(beta).to_be_checked()

    _mod_action(page, "Delete")
    retry = _hold_request(page, "**/mods/batch", confirm.click)
    assert ModBatch.model_validate(retry.request.post_data_json).ids == (ids["beta.jar"],)
    success = ModResults(results=(ModOutcome(id=ids["beta.jar"], success=True, message="Deleted."),))
    retry.fulfill(json=success.model_dump(mode="json"))
    summary = page.get_by_text("1 of 1 succeeded")
    expect(summary).to_be_visible()
    message = page.get_by_text("Deleted.", exact=True)
    expect(message).to_have_count(0)
    summary.click()
    expect(message).to_be_visible()
    summary.click()
    expect(message).to_have_count(0)


def test_workspace_mods_workshop_single_reference(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?app_name=gmod&tab=mods")
    collection = page.get_by_role("region", name="Workshop collection")
    dialog = page.get_by_role("dialog")
    expect(collection).to_be_visible()
    _mod_action(page, "Client IDs")
    draft = dialog.get_by_label("Client Workshop IDs")
    draft.fill("200\n300")
    draft.select_text()
    page.keyboard.press("Control+c")
    page.keyboard.press("Escape")
    for action, label in (("Add item", "Workshop"), ("Set collection", "Collection")):
        if action == "Add item":
            _mod_action(page, action)
        else:
            collection.get_by_role("button", name=action).click()
        field = dialog.get_by_label(f"{label} ID or URL")
        field.focus()
        page.keyboard.press("Control+v")
        assert field.input_value() == ""
        expect(dialog.get_by_role("alert")).to_have_text("Paste one Workshop ID or URL at a time")
        expect(dialog.locator("button[type=submit]")).to_be_disabled()
        field.fill("200")
        expect(dialog.get_by_role("alert")).to_have_count(0)
        expect(dialog.locator("button[type=submit]")).to_be_enabled()
        page.keyboard.press("Escape")


@pytest.mark.parametrize("width", [390, 768, 1280])
def test_workspace_mods_workshop(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 844})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(f"{workspace_preview}/?app_name=gmod&tab=mods")
    mods = page.get_by_role("tabpanel", name="Mods")
    collection = mods.get_by_role("region", name="Workshop collection")
    dialog = page.get_by_role("dialog")
    save = dialog.get_by_role("button", name="Save", exact=True)
    expect(collection).to_contain_text("No collection configured")
    assert_connected(
        page.get_by_role("tablist"), mods.locator(".bar"), collection, mods.locator(".toolbar"), mods.locator(".listing"),
        stacked=True,
    )
    collection.get_by_role("button", name="Set collection").click()
    field = dialog.get_by_label("Collection ID or URL")
    field.fill("https://example.com/bad")
    assert_connected(dialog.locator(".dialog-heading"), dialog.locator("form"), dialog.locator(".dialog-footer"), stacked=True)
    assert_connected(dialog.get_by_role("button", name="Cancel"), save)
    save.click()
    expect(error_toast(page)).to_contain_text("Enter a Steam Workshop ID or official Steam Workshop URL.")
    field.fill("https://steamcommunity.com/sharedfiles/filedetails/?id=100")
    expect(error_toast(page)).to_have_count(0)
    save.click()
    expect(collection.get_by_role("link", name=re.compile("Sandbox essentials"))).to_have_attribute(
        "href", "https://steamcommunity.com/sharedfiles/filedetails/?id=100"
    )
    switch = collection.get_by_role("switch", name="Auto-update on start")
    expect(switch).to_be_checked()
    assert_flush_toggle(switch, checked=True)
    switch.click()
    expect(switch).not_to_be_checked()
    assert_flush_toggle(switch, checked=False)
    page.reload()
    expect(switch).not_to_be_checked()
    switch.click()
    expect(switch).to_be_checked()
    expect(mods.locator(".bar")).to_contain_text("2 mounted")
    row = mods.locator(".entry").filter(has_text="Wire tools")
    row.get_by_role("button", expanded=False).click()
    row.get_by_role("button", name="Player requirement").click()
    dialog.get_by_text("Required for players").click()
    expect(dialog.get_by_role("checkbox")).to_be_checked()
    save.click()
    expect(mods.locator(".bar")).to_contain_text("1 required")

    _mod_action(page, "Add item")
    dialog.get_by_label("Workshop ID or URL").fill("18446744073709551615")
    dialog.get_by_role("button", name="Add item").click()
    expect(mods.locator(".bar")).to_contain_text("2 required")
    expect(mods.locator(".entry")).to_have_count(3)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if width >= 768:
        identifier = mods.get_by_text("18446744073709551615", exact=True)
        assert identifier.evaluate("""el => {
            const text = document.createRange();
            text.selectNodeContents(el);
            return text.getClientRects().length === 1;
        }""")
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-workshop-{width}.png", animations="disabled", full_page=True)
    search = mods.get_by_label("Search mods")
    search.fill("300")
    expect(mods.locator(".entry")).to_contain_text("Precision builder")
    search.clear()
    _mod_action(page, "Client IDs")
    ids = dialog.get_by_label("Client Workshop IDs")
    expect(ids).to_have_value("200\n18446744073709551615")
    expect(save).to_be_disabled()
    if width == 390:
        page.set_viewport_size({"width": width, "height": 400})
    ids.fill("100 200")
    save.click()
    expect(error_toast(page)).to_contain_text("configured Workshop collection ID")
    expect(error_toast(page)).to_be_in_viewport(ratio=1, timeout=1000)
    ids.fill("200 400, 400")
    expect(save).to_be_disabled()
    ids.fill("200 400, 0")
    save.click()
    expect(error_toast(page)).to_contain_text("Enter a non-zero decimal Steam Workshop ID.")
    expect(error_toast(page)).to_be_in_viewport(ratio=1)
    if width == 390:
        page.set_viewport_size({"width": width, "height": 844})
    ids.fill("400, 200\n500")
    expect(dialog.get_by_role("status")).to_contain_text("2 added")
    assert dialog.locator(".dialog-body").evaluate("body => body.scrollWidth <= body.clientWidth")
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-workshop-editor-{width}.png", animations="disabled")
    save.click()
    expect(mods.locator(".bar")).to_contain_text("3 required")
    filters = mods.get_by_label("Filter mods")
    filters.select_option("server_enabled")
    expect(mods.locator(".entry")).to_have_count(2)
    expect(row).to_be_visible()
    filters.select_option("client_only")
    expect(mods.locator(".entry")).to_have_count(2)
    expect(row).to_have_count(0)
    filters.select_option("all")
    _mod_action(page, "Select")
    mods.get_by_role("button", name="Select page").click()
    expect(mods.get_by_role("checkbox", name="Select Wire tools")).to_be_disabled()
    expect(mods.locator(".bar")).to_contain_text("2 selected")
    _mod_action(page, "Remove")
    expect(dialog).to_contain_text("client downloads")
    dialog.get_by_role("button", name="Remove").click()
    expect(mods.locator(".entry")).to_have_count(2)
    collection.get_by_role("button", name="Edit collection").click()
    dialog.get_by_role("button", name="Clear").click()
    dialog.get_by_role("button", name="Disable collection").click()
    expect(collection).to_contain_text("No collection configured")
    expect(mods.locator(".entry")).to_have_count(1)
    expect(row).to_contain_text("Client only")
    _mod_action(page, "Client IDs")
    ids.clear()
    dialog.get_by_role("button", name="Clear list").click()
    expect(mods.get_by_text("No Workshop items configured.")).to_be_visible()
    assert not errors


def _change_workshop(page: Page, workspace_preview: str, **change: object) -> None:
    """Act as a second operator, using the server's latest revision."""
    base = f"{workspace_preview}/api/workspace/erin/gmod/mods"
    _, catalogue = _mod_feed(page.request.get(f"{base}/catalogue").body())
    response = page.request.put(f"{base}/workshop", data=dict(revision=catalogue.revision, **change))
    assert response.ok, response.text()


def test_workspace_mods_workshop_live_selection(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    _change_workshop(page, workspace_preview, client_content_ids=["200", "400"])
    try:
        page.goto(f"{workspace_preview}/?app_name=gmod&tab=mods")
        mods = page.get_by_role("tabpanel", name="Mods")
        bar = mods.locator(".bar")
        expect(bar).to_contain_text("2 required")
        _mod_action(page, "Select")
        _mod_action(page, "Select page")
        expect(bar).to_contain_text("2 selected")
        _change_workshop(page, workspace_preview, collection_id="100")
        mods.get_by_role("button", name="Refresh mods").click()
        expect(bar).to_contain_text("1 selected")
        mounted = mods.get_by_role("checkbox", name="Select Wire tools")
        expect(mounted).to_be_disabled()
        expect(mounted).not_to_be_checked()
        _mod_action(page, "Remove")
        dialog = page.get_by_role("dialog")
        expect(dialog).not_to_contain_text("Wire tools")
        expect(dialog).to_contain_text("Addon 400")
        dialog.get_by_role("button", name="Remove").click()
        expect(bar).to_contain_text("1 required")
        expect(bar.get_by_role("button", name="Select", exact=True)).to_have_count(0)
    finally:
        _change_workshop(page, workspace_preview, collection_id=None)
        _change_workshop(page, workspace_preview, client_content_ids=[])


def test_workspace_mods_workshop_offline(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from checks.gmod_helpers import OFFLINE_COLLECTION

    def read_only(route: Route) -> None:
        response = route.fetch()
        feed, catalogue = _mod_feed(response.body())
        catalogue.can_manage_workshop = catalogue.can_refresh = False
        for item in catalogue.mods:
            item.actions = ()
        route.fulfill(response=response, body=feed.model_dump_json())

    page.set_viewport_size({"width": 320, "height": 720})
    page.goto(f"{workspace_preview}/?app_name=gmod&tab=mods")
    mods = page.get_by_role("tabpanel", name="Mods")
    collection = mods.get_by_role("region", name="Workshop collection")
    dialog = page.get_by_role("dialog")
    collection.get_by_role("button", name="Set collection").click()
    dialog.get_by_label("Collection ID or URL").fill("100")
    dialog.get_by_role("button", name="Save").click()
    expect(mods.locator(".entry")).to_have_count(2)
    _mod_action(page, "Client IDs")
    draft = dialog.get_by_label("Client Workshop IDs")
    draft.fill("200 300")
    _change_workshop(page, workspace_preview, collection_id=OFFLINE_COLLECTION)
    expect(dialog.get_by_role("alert")).to_contain_text("catalogue changed", timeout=12000)
    expect(draft).to_have_value("200 300")
    expect(dialog.get_by_role("button", name="Save")).to_be_disabled()
    page.keyboard.press("Escape")
    expect(mods.locator(".entry")).to_have_count(0)
    expect(mods.get_by_text("Steam Workshop collection is unavailable.")).to_be_visible()
    _mod_action(page, "Add item")
    field = dialog.get_by_label("Workshop ID or URL")
    add = dialog.get_by_role("button", name="Add item")
    field.fill("bad")
    add.click()
    expect(error_toast(page)).to_contain_text("Enter a Steam Workshop ID or official Steam Workshop URL.")
    field.fill("https://steamcommunity.com/sharedfiles/filedetails/?id=400")
    add.click()
    row = mods.locator(".entry")
    expect(row).to_contain_text("Workshop item 400")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path="/tmp/yukibot-workshop-offline.png", animations="disabled", full_page=True)
    with page.expect_response("**/mods/sources/steam_workshop/refresh") as refresh:
        mods.get_by_role("button", name="Refresh mods").click()
    assert refresh.value.ok
    page.route("**/mods/catalogue", read_only)
    page.reload()
    expect(row).to_contain_text("Workshop item 400")
    expect(collection).to_contain_text("Auto-update on start")
    expect(collection.locator("button")).to_have_count(0)
    expect(mods.locator(".bar")).not_to_contain_text("Add item")
    row.get_by_role("button", expanded=False).click()
    remove = row.get_by_role("button", name="Remove Workshop item 400 from client downloads")
    expect(remove).to_have_count(0)
    page.unroute("**/mods/catalogue")
    page.reload()
    row.get_by_role("button", expanded=False).click()
    remove.click()
    dialog.get_by_role("button", name="Remove").click()
    expect(row).to_have_count(0)
    collection.get_by_role("button", name="Edit collection").click()
    dialog.get_by_role("button", name="Clear").click()
    dialog.get_by_role("button", name="Disable collection").click()
    expect(mods.get_by_text("No Workshop items configured.")).to_be_visible()
    expect(mods.locator(".notice.warning")).to_have_count(0)


def test_workspace_mods_overflow(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": 1360, "height": 900})
    page.goto(f"{workspace_preview}/?app_name=space_age&tab=mods")
    bar = page.locator(".mods .bar")
    more = bar.get_by_role("button", name="More mod actions")
    panel = bar.get_by_role("group", name="More mod actions")
    expect(bar.get_by_role("button", name="Mod list")).to_be_visible()
    expect(bar.get_by_role("button", name="Packs")).to_be_hidden()
    more.press("Enter")
    expect(panel.get_by_role("button")).to_have_text(["Packs"])
    page.set_viewport_size({"width": 390, "height": 900})
    expect(panel.get_by_role("button")).to_have_text(["Mod list", "Packs"])
    expect(bar.get_by_role("button", name="Install")).to_be_visible()
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path="/tmp/yukibot-factorio-overflow-390.png")
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    expect(more).to_be_focused()
    more.click()
    panel.get_by_role("button", name="Packs").click()
    expect(panel).to_be_hidden()
    expect(page.get_by_role("dialog", name="Mod packs")).to_be_visible()
    page.keyboard.press("Escape")
    expect(more).to_be_focused()
    for width in (320, 360, 414, 580, 590, 640, 700, 768, 1024):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_function("""() => {
            const strip = document.querySelector('.mods .bar .strip');
            const bounds = strip.getBoundingClientRect();
            const buttons = Array.from(strip.children).filter(el => getComputedStyle(el).visibility === 'visible');
            return buttons.length && buttons.every(button => {
                const rect = button.getBoundingClientRect();
                return rect.top === bounds.bottom - rect.height && rect.left >= bounds.left - 1 &&
                    rect.right <= bounds.right + 1;
            });
        }""", timeout=2000)
    page.set_viewport_size({"width": 1360, "height": 900})
    expect(bar.get_by_role("button", name="Mod list")).to_be_visible()


@pytest.mark.parametrize("width", [390, 1360])
def test_workspace_mods_list_layout_and_focus(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{workspace_preview}/?app_name=space_age&tab=mods")
    if width == 390:
        page.get_by_role("button", name="More mod actions").click()
    page.get_by_role("button", name="Mod list", exact=True).click()
    dialog = page.get_by_role("dialog", name="Mod list")
    listing = dialog.get_by_role("textbox", name="Mod list")
    copy = dialog.get_by_role("button", name="Copy list")
    expect(listing).to_have_value(re.compile("Rail Logistics"))
    assert_connected(dialog.locator(".choices"), listing, copy, stacked=True)
    header = dialog.locator(".dialog-heading").bounding_box()
    box = listing.bounding_box()
    assert box and header and box["x"] == header["x"] and box["width"] == header["width"]
    listing.hover()
    hover = listing.evaluate("el => getComputedStyle(el).borderTopColor")
    copy.hover()
    listing.focus()
    expect(listing).to_be_focused()
    expect(listing).to_have_css("outline-style", "none")
    expect(listing).to_have_css("border-top-color", hover)
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-factorio-list-{width}.png")


@pytest.mark.parametrize("width", [390, 1360])
def test_workspace_mods_portal_review(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    from apps._mod_workspace import FactorioModApply, FactorioModSelection

    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{workspace_preview}/?app_name=space_age&tab=mods")
    row = page.locator(".entry").filter(has_text="Rail Logistics")
    expect(row.get_by_role("button", name=re.compile("Download"))).to_be_visible()
    expect(row.get_by_role("button", name="Versions")).to_have_count(0)
    summary = page.locator(".mods .summary")
    toolbar = page.locator(".mods .toolbar")
    bounds = toolbar.bounding_box()
    expect(summary).to_have_text("4 enabled mods")
    summary.evaluate("""el => {
        window.checkNames = [];
        new MutationObserver(() => {
            const name = el.querySelector('.activity')?.textContent.trim().replace(/\\s+/g, ' ');
            if (name && name !== window.checkNames.at(-1)) window.checkNames.push(name);
        }).observe(el, {childList: true, characterData: true, subtree: true});
    }""")
    request = _hold_request(page, "**/mods/batch", page.get_by_role("button", name="Check updates").click)
    expect(summary.locator(".activity")).to_have_text("Checking 01/04: Factory Core")
    expect(summary.get_by_text("4 enabled mods")).to_be_hidden()
    assert toolbar.bounding_box() == bounds
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-factorio-working-{width}.png", animations="disabled")
    request.continue_()
    notices = page.get_by_role("region", name="Notifications")
    expect(notices.get_by_text("4 mods checked · 1 update · 1 blocked · 2 current")).to_be_visible()
    expect(summary.get_by_text("4 enabled mods")).to_be_visible()
    assert page.evaluate("window.checkNames") == [
        "Checking 01/04: Factory Core", "Checking 02/04: Rail Logistics",
        "Checking 03/04: Signal Library", "Checking 04/04: Station Planner",
    ]
    assert toolbar.bounding_box() == bounds
    updated = page.locator(".entry").filter(has_text="Signal Library")
    version = updated.locator(".version:visible, .mobile:visible")
    expect(version).to_contain_text("1.5.2 → 1.7.0")
    expect(updated.locator(".disclosure .mark")).to_have_count(0)
    expect(page.locator(".mods .results")).to_have_count(0)
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-factorio-toast-{width}.png", animations="disabled")
    current = page.locator(".entry").filter(has_text="Factory Core")
    current.get_by_role("button", expanded=False).click()
    expect(current.get_by_text("Current", exact=True)).to_be_visible()
    expect(current.locator(".reason")).to_have_count(0)
    page.get_by_label("Filter mods").select_option(label="Needs review (2)")
    expect(page.locator(".entry")).to_have_count(2)
    row.get_by_role("button", expanded=False).click()
    row.get_by_role("button", name="Check for updates").click()
    expect(notices.get_by_text("1 mod checked · 1 blocked")).to_be_visible()
    expect(page.get_by_label("Filter mods")).to_have_value("review")
    expect(page.locator(".entry")).to_have_count(2)
    expect(version).to_contain_text("1.5.2 → 1.7.0")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-factorio-mods-{width}.png")
    row.get_by_role("button", name="Versions").click()
    dialog = page.get_by_role("dialog", name="Mod Portal")
    expect(dialog.get_by_role("button", name=re.compile("2.1.0"))).to_have_attribute("aria-pressed", "true")
    toast = notices.bounding_box()
    footer = dialog.locator("footer").bounding_box()
    assert toast is not None and footer is not None
    assert toast["y"] + toast["height"] <= footer["y"]
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-factorio-versions-{width}.png")
    dialog.get_by_role("button", name=re.compile("1.7.4.*Downgrade")).click()
    dialog.get_by_role("button", name="Review changes").click()
    expect(dialog.get_by_role("button", name="Downgrade mod")).to_be_enabled()
    dialog.get_by_role("button", name="Back").click()
    dialog.get_by_role("button", name="Cancel").click()
    row.get_by_role("button", name="Review", exact=True).click()
    apply = dialog.get_by_role("button", name="Apply changes")
    skip = dialog.get_by_role("button", name=re.compile("Skip StationLabels", re.I))
    expect(skip).to_be_enabled()
    expect(apply).to_be_disabled()
    preview_url = "**/mods/factorio/preview"
    page.route(preview_url, lambda route: route.fulfill(status=502, json={"detail": "Lookup failed."}), times=1)
    with page.expect_request(preview_url) as edit:
        skip.click()
    selection = FactorioModSelection.model_validate_json(edit.value.post_data or "")
    assert selection.skip == ("StationLabels",) and selection.version == "2.1.0" and selection.prune_skips
    expect(error_toast(page)).to_contain_text("Lookup failed.")
    with page.expect_request(preview_url) as retry:
        dialog.get_by_role("button", name="Refresh preview").click()
    assert FactorioModSelection.model_validate_json(retry.value.post_data or "") == selection
    skipped = dialog.get_by_label("I accept the skipped dependencies.")
    conflict = dialog.get_by_label("I accept the new conflicts with enabled mods.")
    expect(skipped).to_be_visible()
    expect(conflict).to_be_visible()
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-factorio-review-{width}.png")
    dialog.get_by_text("I accept the skipped dependencies.").click()
    expect(apply).to_be_disabled()
    dialog.get_by_text("I accept the new conflicts with enabled mods.").click()
    expect(apply).to_be_enabled()
    dialog.get_by_role("button", name=re.compile("Include StationLabels", re.I)).click()
    skip.click()
    expect(skipped).not_to_be_checked()
    expect(conflict).not_to_be_checked()
    expect(apply).to_be_disabled()
    dialog.get_by_text("I accept the new conflicts with enabled mods.").click()
    expect(apply).to_be_disabled()
    dialog.get_by_text("I accept the skipped dependencies.").click()
    apply_url = "**/mods/factorio/apply"
    page.route(apply_url, lambda route: route.fulfill(status=412, json={"detail": "Preview unavailable."}), times=1)
    with page.expect_request(apply_url) as request:
        apply.click()
    body = FactorioModApply.model_validate_json(request.value.post_data or "")
    assert body.acknowledge_skipped and body.acknowledge_conflicts
    dialog.get_by_role("button", name="Refresh preview").click()
    expect(skipped).not_to_be_checked()
    expect(conflict).not_to_be_checked()
    expect(apply).to_be_disabled()


def test_workspace_drawer_native_scrollbar(workspace_preview: str, browser: Browser) -> None:
    from playwright.sync_api import expect

    with chromium_session(browser_type=browser.browser_type, native_scrollbars=True) as native, native.new_page() as page:
        page.goto(f"{workspace_preview}/?app_name=space_age&tab=mods")
        row = page.locator(".entry").filter(has_text="Rail Logistics")
        row.get_by_role("button", expanded=False).click()
        row.get_by_role("button", name="Versions").click()
        dialog = page.get_by_role("dialog", name="Mod Portal")
        dialog.get_by_role("button", name="Review changes").click()
        expect(dialog.get_by_role("button", name="Skip StationLabels")).to_be_enabled()
        body = dialog.locator(".dialog-body")
        for width, outside in ((1360, True), (390, False), (590, False)):
            page.set_viewport_size({"width": width, "height": 420})
            expect(body).to_have_css("direction", "rtl" if outside else "ltr")
            expect(dialog.locator(".portal")).to_have_css("direction", "ltr")
            assert body.evaluate("""(el, outside) => {
                const header = el.parentElement.querySelector('.dialog-heading').getBoundingClientRect();
                const content = el.firstElementChild.getBoundingClientRect();
                const scrollbar = el.offsetWidth - el.clientWidth;
                return el.scrollHeight > el.clientHeight && el.scrollWidth === el.clientWidth &&
                    el.clientLeft === (outside ? scrollbar : 0) && content.left === header.left &&
                    content.right === header.right - (outside ? 0 : scrollbar);
            }""", outside)
            if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
                page.screenshot(path=f"/tmp/yukibot-factorio-scroll-{width}.png")


def test_workspace_mods_portal_install(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?app_name=space_age&tab=mods")
    page.get_by_role("button", name="Install", exact=True).click()
    dialog = page.get_by_role("dialog", name="Install mods")
    link = dialog.get_by_label("Factorio Mod Portal link")
    link.fill("https://example.org/mod/CircuitTools")
    expect(dialog.get_by_label("Choose ZIP files")).to_be_disabled()
    dialog.get_by_role("button", name="Find mod").click()
    expect(error_toast(page)).to_contain_text("Enter a Factorio Mod Portal link")
    link.fill("https://mods.factorio.com/mod/CircuitTools")
    dialog.get_by_role("button", name="Find mod").click()
    dialog.get_by_role("button", name="Review changes").click()
    dialog.get_by_role("button", name="Install mod").click()
    dialog.get_by_role("button", name="Done").click()
    row = page.locator(".entry").filter(has_text="Circuit Tools")
    row.get_by_role("button", expanded=False).click()
    row.get_by_role("button", name="Versions").click()
    dialog = page.get_by_role("dialog", name="Mod Portal")
    dialog.get_by_role("button", name=re.compile("1.2.0.*Downgrade")).click()
    dialog.get_by_role("button", name="Review changes").click()
    dialog.get_by_role("button", name="Downgrade mod").click()
    dialog.get_by_role("button", name="Done").click()
    expect(row.locator(".disclosure")).to_contain_text("1.2.0")
    row.get_by_role("button", name="Check for updates").click()
    notice = page.get_by_role("region", name="Notifications").get_by_text("1 mod checked · 1 update")
    expect(notice).to_be_visible()
    filters = page.get_by_label("Filter mods")
    filters.select_option(label="Needs review (1)")
    expect(page.locator(".entry")).to_have_count(1)
    expect(notice).to_be_hidden(timeout=8000)
    row.get_by_role("button", name="Review update").click()
    dialog.get_by_role("button", name="Apply changes").click()
    dialog.get_by_role("button", name="Done").click()
    expect(row.locator(".disclosure")).to_contain_text("1.2.1")
    expect(filters).to_have_value("all")
    expect(filters.locator("option[value=review]")).to_have_count(0)


@pytest.mark.parametrize("width", [390, 1360])
def test_workspace_mods_zip_install(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    from checks.factorio_portal_helpers import mod_zip

    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{workspace_preview}/?app_name=space_age&tab=mods")
    page.get_by_role("button", name="Install", exact=True).click()
    dialog = page.get_by_role("dialog", name="Install mods")
    link = dialog.get_by_label("Factorio Mod Portal link")
    expect(link).to_be_enabled()
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-factorio-install-{width}.png")
    files: list[FilePayload] = [
        {"name": f"{name}_1.0.0.zip", "mimeType": "application/zip", "buffer": mod_zip(name, "1.0.0", deps)}
        for name, deps in (("RailSignals", ("TrainLibrary", "Unavailable")), ("TrainLibrary", ()))
    ]
    picker = dialog.get_by_label("Choose ZIP files")
    picker.set_input_files(files)
    expect(link).to_be_disabled()
    uploads: list[str] = []
    page.on("request", lambda request: uploads.append(request.url) if "/mods/upload?" in request.url else None)
    review = dialog.get_by_role("button", name="Review changes")
    assert page.request.post(f"{workspace_preview}/running?app_name=space_age&running=false&transition=starting").ok
    expect(dialog.get_by_text("Starting", exact=True)).to_be_visible()
    expect(review).to_be_disabled()
    assert page.request.post(f"{workspace_preview}/running?app_name=space_age&running=false").ok
    review.click()
    skip = dialog.get_by_role("button", name="Skip Unavailable")
    expect(skip).to_be_enabled()
    expect(dialog.get_by_role("button", name=re.compile("^Skip "))).to_have_count(1)
    expect(dialog.locator(".dependency code")).to_have_text([f["name"] for f in files])
    apply = dialog.get_by_role("button", name="Apply changes")
    expect(apply).to_be_disabled()
    skip.click()
    accept = dialog.get_by_text("I accept the skipped dependencies.")
    accept.click()
    expect(apply).to_be_enabled()
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-factorio-zip-{width}.png")
    assert len(uploads) == 1
    if width == 390:
        dialog.get_by_role("button", name="Back").click()
        with page.expect_response("**/mods/upload/*/discard") as discard:
            dialog.get_by_role("button", name="Clear files").click()
        assert discard.value.ok
        expect(link).to_be_enabled()
        dialog.get_by_role("button", name="Cancel").click()
        expect(page.locator(".entry").filter(has_text="Rail Signals")).to_have_count(0)
    else:
        apply.click()
        dialog.get_by_role("button", name="Done").click()
        for title in ("Rail Signals", "Train Library"):
            expect(page.locator(".entry").filter(has_text=title)).to_be_visible()


def test_workspace_mods_cancel_zip_transfer(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from checks.factorio_portal_helpers import mod_zip

    def warns_before_leaving() -> bool:
        return page.evaluate("() => !window.dispatchEvent(new Event('beforeunload', { cancelable: true }))")

    page.goto(f"{workspace_preview}/?app_name=space_age&tab=mods")
    page.get_by_role("button", name="Install", exact=True).click()
    dialog = page.get_by_role("dialog", name="Install mods")
    dialog.get_by_label("Choose ZIP files").set_input_files({
        "name": "TrainLibrary_1.0.0.zip", "mimeType": "application/zip", "buffer": mod_zip("TrainLibrary", "1.0.0", ()),
    })
    transfer = _hold_request(page, "**/mods/upload?*", dialog.get_by_role("button", name="Review changes").click)
    assert warns_before_leaving()
    with page.expect_event("requestfailed", predicate=lambda request: request == transfer.request, timeout=5000):
        dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_have_count(0)
    expect(page.get_by_role("button", name="Install", exact=True)).to_be_enabled()
    assert not warns_before_leaving()


_APPLY_MOD_UPLOAD = "**/mods/upload/*/apply"


def _prepare_mod_upload(
    workspace_preview: str, page: Page, *components: NodeModUploadComponentStatus,
) -> Locator:
    from datetime import UTC, datetime, timedelta

    from apps._mod_workspace import NodeModUploadComponent, NodeModUploadPreview

    def enable_inspection(route: Route) -> None:
        response = route.fetch()
        feed, catalogue = _mod_feed(response.body())
        catalogue.inspect_uploads = True
        route.fulfill(response=response, body=feed.model_dump_json())

    def inspect(route: Route) -> None:
        request = route.request
        assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
        assert b'name="upload"; filename="mods.zip"' in (request.post_data_buffer or b"")
        preview = NodeModUploadPreview(
            upload_id="a" * 32,
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
            components=tuple(NodeModUploadComponent(name=status, size_bytes=16, status=status) for status in components),
        )
        route.fulfill(json=preview.model_dump(mode="json"))

    page.route("**/mods/catalogue", enable_inspection)
    page.route("**/mods/upload?*", inspect)
    page.route(_APPLY_MOD_UPLOAD, lambda route: route.fulfill(json={"message": "Installed."}))
    page.goto(f"{workspace_preview}/?tab=mods")
    page.get_by_role("button", name="Install", exact=True).click()
    dialog = page.get_by_role("dialog", name="Install mods")
    dialog.get_by_label("Mod files").set_input_files(
        {"name": "mods.zip", "mimeType": "application/zip", "buffer": b"placeholder"}
    )
    return dialog


def test_single_new_mod_installs_automatically_and_allows_retry(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    dialog = _prepare_mod_upload(workspace_preview, page, "new")
    upload = dialog.get_by_role("button", name="Upload", exact=True)
    pending = _hold_request(page, _APPLY_MOD_UPLOAD, upload.click)
    assert pending.request.post_data_json == {"names": ["new"], "replace_names": []}
    expect(dialog.get_by_role("button", name="Discard")).to_be_disabled()
    page.emulate_media(reduced_motion="reduce")
    page.mouse.click(4, 100)
    expect(dialog).to_be_visible()
    assert dialog.evaluate("""el => el.getAnimations().some(animation => {
        const frames = animation.effect.getKeyframes();
        return frames[0].borderColor && frames[0].borderColor === frames.at(-1).borderColor;
    })""")
    page.keyboard.press("Escape")
    expect(dialog).to_be_visible()
    pending.fulfill(status=409, json={"detail": "Mod is busy."})
    expect(error_toast(page)).to_contain_text("Mod is busy.")
    with page.expect_request(_APPLY_MOD_UPLOAD) as retry:
        dialog.get_by_role("button", name="Install selected (1)").click()
    assert retry.value.post_data_json == pending.request.post_data_json
    expect(dialog).not_to_be_visible()


@pytest.mark.parametrize("status", ["existing", "protected", "update"])
def test_single_mod_replacement_waits_for_review(
    workspace_preview: str, page: Page, status: NodeModUploadComponentStatus,
) -> None:
    from playwright.sync_api import expect

    dialog = _prepare_mod_upload(workspace_preview, page, status)
    dialog.get_by_role("button", name="Upload", exact=True).click()
    choice = dialog.get_by_role("checkbox")
    expect(choice).to_be_visible()
    expect(choice).to_be_checked(checked=status == "update")
    expect(choice).to_be_enabled(enabled=status != "protected")
    expect(dialog.get_by_role("button", name="Install selected")).to_be_enabled(enabled=status == "update")


def test_workspace_mods_staged_upload(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    dialog = _prepare_mod_upload(workspace_preview, page, "new", "update", "existing", "protected")
    page.route(_APPLY_MOD_UPLOAD, lambda route: route.fulfill(status=410, json={"detail": "Preview expired."}), times=1)
    upload = dialog.get_by_role("button", name="Upload", exact=True)
    upload.click()
    expect(dialog.get_by_role("checkbox", name=re.compile("protected"))).to_be_disabled()
    dialog.get_by_text("existing", exact=True).click()
    with page.expect_request(_APPLY_MOD_UPLOAD) as reinstall:
        dialog.get_by_role("button", name="Install selected (3)").click()
    assert reinstall.value.post_data_json == {
        "names": ["new", "update", "existing"], "replace_names": ["update", "existing"],
    }
    expect(error_toast(page)).to_contain_text("Preview expired.")
    expect(dialog.get_by_label("Mod files")).to_be_visible()
    upload.click()
    expect(dialog.get_by_role("checkbox", name=re.compile("existing"))).not_to_be_checked()
    with page.expect_request(_APPLY_MOD_UPLOAD) as apply:
        dialog.get_by_role("button", name="Install selected (2)").click()
    assert apply.value.post_data_json == {"names": ["new", "update"], "replace_names": ["update"]}
    expect(dialog).not_to_be_visible()


@pytest.mark.parametrize("width", [360, 1280])
def test_workspace_mod_compatibility(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    from apps._mod_models import ModCompatibilityIssue
    from apps._mod_workspace import ModCompatibilityEdit

    def inject(route: Route) -> None:
        response = route.fetch()
        feed, catalogue = _mod_feed(response.body())
        row = catalogue.mods[0]
        catalogue.compatibility = (
            ModCompatibilityIssue(id="a" * 64, target="server", kind="missing", status="blocked",
                                  message="Example requires library.", mods=(row.name,)),
            ModCompatibilityIssue(id="b" * 64, target="client", kind="version", status="warning",
                                  message="Check the version.", mods=(row.name,)),
        )
        route.fulfill(response=response, body=feed.model_dump_json())

    page.set_viewport_size({"width": width, "height": 850})
    page.route("**/mods/catalogue", inject)
    page.route("**/mods/compatibility", lambda route: route.fulfill(json={"updated_count": 1, "message": "Saved."}))
    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=mods")
    page.get_by_label("Filter mods").select_option("compatibility")
    expect(page.locator(".entry")).to_have_count(1)
    page.locator(".entry .disclosure").click()
    expect(page.locator(".entry")).to_contain_text("Example requires library.")
    page.get_by_role("button", name="Compatibility (2) · 1 blocking", exact=True).click()
    dialog = page.get_by_role("dialog", name="Mod compatibility")
    save = dialog.get_by_role("button", name="Save overrides")
    expect(save).to_be_disabled()
    expect(dialog.get_by_role("checkbox")).to_have_count(1)
    dialog.get_by_text("Override this problem").click()
    with page.expect_request("**/mods/compatibility") as request:
        save.click()
    assert ModCompatibilityEdit.model_validate(request.value.post_data_json).overrides == ("a" * 64,)


@pytest.mark.parametrize("width", [360, 1280])
@pytest.mark.parametrize("expired", [False, True])
def test_workspace_mod_substitutes(workspace_preview: str, page: Page, width: int, expired: bool) -> None:
    from playwright.sync_api import expect

    from apps._mod_models import ModRequirement
    from apps._mod_workspace import ModCompatibilityEdit, ModSubstituteEdit, ModSubstituteOption, ModSubstituteOptions

    def inject(route: Route) -> None:
        response = route.fetch()
        feed, catalogue = _mod_feed(response.body())
        catalogue.compatibility = ()
        catalogue.expired_substitutes = int(expired)
        route.fulfill(response=response, body=feed.model_dump_json())

    client = ModRequirement(target="client", owner="map.jar", source="map", dependency="api", ranges=(">=2",))
    server = client.model_copy(update={"target": "server"})
    choices = ModSubstituteOptions(
        requirements=(
            ModSubstituteOption(requirement=client, provider="fork.jar" if expired else None, status="expired" if expired else None),
            ModSubstituteOption(requirement=server, provider=None, status=None),
        ),
        providers={"client": ("map.jar", "fork.jar"), "server": ("map.jar", "other.jar")},
    )
    page.set_viewport_size({"width": width, "height": 830})
    page.route("**/mods/catalogue", inject)
    page.route("**/mods/compatibility/substitutes", lambda route: route.fulfill(json=choices.model_dump(mode="json")))
    page.route("**/mods/compatibility", lambda route: route.fulfill(json={"updated_count": 2, "message": "Saved."}))
    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=mods")
    page.get_by_role("button", name=re.compile("Compatibility.*1 expired") if expired else "Compatibility").click()
    dialog = page.get_by_role("dialog", name="Mod compatibility")
    save = dialog.get_by_role("button", name="Save overrides")
    expect(save).to_be_disabled()
    if expired:
        dialog.get_by_role("button", name="Remove", exact=True).click()
        expect(save).to_be_enabled()
        dialog.get_by_role("button", name="Undo").click()
        expect(save).to_be_disabled()
        dialog.get_by_role("button", name="Review", exact=True).click()
    else:
        dialog.get_by_text("Dependency substitutes", exact=True).click()
        dialog.get_by_label("Requesting JAR").select_option(label="map.jar")
        dialog.get_by_label("Required dependency").select_option(label="map requires api >=2")
    provider = dialog.get_by_label("Substitute JAR")
    expect(provider).to_have_value("")
    expect(provider.locator("option:checked")).to_have_text("Select a substitute" if expired else "No substitute")
    expect(provider.get_by_role("option")).to_have_count(2)
    provider.select_option(label="fork.jar")
    expect(save).to_be_enabled()
    dialog.get_by_role("button", name="Undo").click()
    expect(save).to_be_disabled()
    expect(provider).to_have_value("")
    provider.select_option(label="fork.jar")
    dialog.get_by_role("combobox", name="Side", exact=True).select_option(label="Server")
    expect(dialog.get_by_label("Requesting JAR")).to_have_value("")
    expect(provider).to_have_count(0)
    dialog.get_by_label("Requesting JAR").select_option(label="map.jar")
    dialog.get_by_label("Required dependency").select_option(label="map requires api >=2")
    provider.select_option(label="other.jar")
    expect(dialog.get_by_text("Pending", exact=True)).to_have_count(2)
    assert dialog.evaluate("(dialog) => dialog.scrollWidth <= dialog.clientWidth")
    with page.expect_request("**/mods/compatibility") as request:
        save.click()
    update = ModCompatibilityEdit.model_validate(request.value.post_data_json)
    assert not update.overrides
    assert update.substitutes == (
        ModSubstituteEdit(requirement=client, provider="fork.jar"),
        ModSubstituteEdit(requirement=server, provider="other.jar"),
    )


def _open_choice_pack(page: Page, url: str, inject: Callable[[Route], None]) -> Locator:
    from apps._mod_workspace import ModPackEdit

    def save(route: Route) -> None:
        if route.request.method == "PUT":
            edit = ModPackEdit.model_validate(route.request.post_data_json)
            route.fulfill(json={"updated_count": len(edit.mods), "message": "Saved."})
        else:
            route.continue_()

    page.route("**/mods/catalogue", inject)
    page.route("**/mods/pack", save)
    page.goto(f"{url}/?app_name=minecraft&tab=mods")
    _mod_action(page, "Client pack")
    return page.get_by_role("dialog", name="Mod packs")


@pytest.mark.parametrize("width", [360, 1280])
def test_workspace_mods_pack_dependencies(workspace_preview: str, page: Page, width: int) -> None:
    from urllib.parse import parse_qs, urlsplit

    from playwright.sync_api import expect

    from apps._mod_models import ClientPackConfig, ClientPackPolicy, ModPlacement, ModReference
    from apps._mod_workspace import ModPackChoices, ModPackSelection, ModRow

    renderers = ("Classic", "Modern", "Legacy")
    names = ("Map", "Compass", "Library", "Terrain", *renderers)
    ids = {name: ModReference.local(name).id for name in names}
    defaults = ModPackSelection(selected=("Classic",), required_by={}, unavailable={})

    def inject(route: Route) -> None:
        response = route.fetch()
        feed, catalogue = _mod_feed(response.body())
        catalogue.published_version = "2026-07-04"
        catalogue.pack_dirty = False
        catalogue.client_selection = defaults
        template = catalogue.mods[0]
        rows: list[ModRow] = []
        for name in names:
            row = template.model_copy(update={"id": ids[name], "name": name, "friendly": name})
            row.placement = ModPlacement.CLIENT_ONLY
            row.client_pack_eligible = True
            row.client_pack = ClientPackConfig(
                policy=ClientPackPolicy.ALTERNATIVE, choice_group="Renderer", allow_none=True, default_choice=name == "Classic",
            ) if name in renderers else ClientPackConfig(policy=ClientPackPolicy.OPTIONAL, default_selected=False)
            rows.append(row)
        catalogue.mods = tuple(rows)
        route.fulfill(response=response, body=feed.model_dump_json())

    def resolve(route: Route) -> None:
        choices = ModPackChoices.model_validate(route.request.post_data_json)
        selected = tuple(name for name in names if ids[name] in choices.ids)
        if "Compass" in selected or "Legacy" in selected:
            rejected = "Compass" if "Compass" in selected else "Legacy"
            route.fulfill(status=409, json={"detail": f"Cannot select {rejected}."})
            return
        if "Map" in selected:
            result = ModPackSelection(
                selected=("Map", "Modern", "Library"),
                required_by={"Modern": ("Map",), "Library": ("Map",)},
                unavailable={
                    "Compass": "Renderer cannot include both Classic and Modern.",
                    "Classic": "Renderer requires Modern.", "Legacy": "Renderer requires Modern.",
                },
            )
        elif "Terrain" in selected:
            provider = "Modern" if "Modern" in selected else "Classic"
            result = ModPackSelection(
                selected=tuple(dict.fromkeys((*selected, provider))),
                required_by={provider: ("Terrain",)}, unavailable={"Legacy": "Terrain requires a newer renderer."},
            )
        else:
            result = ModPackSelection(selected=selected, required_by={}, unavailable={})
        route.fulfill(json=result.model_dump(mode="json"))

    page.set_viewport_size({"width": width, "height": 800})
    page.route("**/pack/selection", resolve)
    dialog = _open_choice_pack(page, workspace_preview, inject)
    renderer = dialog.get_by_role("combobox", name=re.compile("Renderer"))
    library = dialog.get_by_role("checkbox", name=re.compile("Library"))
    owner = dialog.get_by_text("Map", exact=True)
    compass = dialog.get_by_role("checkbox", name=re.compile("Compass"))
    download = dialog.get_by_role("link", name="Download client pack")
    expect(renderer).to_have_value("Classic")
    owner.click()
    expect(renderer).to_be_disabled()
    expect(renderer).to_have_value("Modern")
    expect(library).to_be_checked()
    expect(library).to_be_disabled()
    expect(compass).to_be_disabled()
    expect(dialog.get_by_text("Required by Map")).to_have_count(2)
    expect(dialog.get_by_text("Renderer cannot include both Classic and Modern.")).to_be_visible()
    href = download.get_attribute("href")
    assert href and set(parse_qs(urlsplit(href).query)["mod_name"]) == {"Map", "Classic"}
    assert dialog.evaluate("(dialog) => dialog.scrollWidth <= dialog.clientWidth")
    owner.click()
    expect(renderer).to_be_enabled()
    expect(renderer).to_have_value("Classic")
    expect(library).not_to_be_checked()
    expect(compass).to_be_enabled()
    renderer.select_option(label="None")
    expect(renderer).to_have_value("")
    dialog.get_by_text("Library", exact=True).click()
    expect(library).to_be_checked()
    owner.click()
    expect(library).to_be_disabled()
    owner.click()
    expect(library).to_be_enabled()
    expect(library).to_be_checked()
    expect(renderer).to_have_value("")
    confirmed = download.get_attribute("href")
    renderer.select_option(label="Legacy")
    expect(dialog.get_by_text("Cannot select Legacy.", exact=True)).to_be_visible()
    expect(renderer).to_have_value("")
    dialog.get_by_text("Compass", exact=True).click()
    expect(dialog.get_by_text("Cannot select Compass.", exact=True)).to_be_visible()
    expect(compass).not_to_be_checked()
    assert download.get_attribute("href") == confirmed
    dialog.get_by_text("Terrain", exact=True).click()
    expect(renderer).to_have_value("Classic")
    expect(renderer).to_be_enabled()
    for label in ("None", "Legacy"):
        expect(renderer.get_by_role("option", name=label)).to_be_disabled()
    renderer.select_option(label="Modern")
    expect(renderer).to_have_value("Modern")
    dialog.get_by_text("Terrain", exact=True).click()
    expect(renderer.get_by_role("option", name="None")).to_be_enabled()
    expect(renderer).to_have_value("Modern")


def test_workspace_mod_group_none(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._mod_models import ClientPackConfig, ClientPackPolicy, ModCompatibilityIssue, ModPlacement
    from apps._mod_workspace import ModPackEdit

    def inject(route: Route) -> None:
        response = route.fetch()
        feed, catalogue = _mod_feed(response.body())
        catalogue.published_version = "2026-07-04"
        catalogue.pack_dirty = False
        first, second = catalogue.mods[:2]
        for row in (first, second):
            row.placement = ModPlacement.CLIENT_ONLY
            row.client_pack_eligible = True
            row.client_pack = ClientPackConfig(
                policy=ClientPackPolicy.ALTERNATIVE, choice_group="Renderer", allow_none=True, default_choice=row is first,
            )
        catalogue.compatibility = (
            ModCompatibilityIssue(id="c" * 64, target="client", kind="version", status="warning",
                                  message="Check this renderer.", mods=(first.name,)),
        )
        route.fulfill(response=response, body=feed.model_dump_json())

    dialog = _open_choice_pack(page, workspace_preview, inject)
    group = dialog.get_by_role("combobox", name="Renderer", exact=True)
    expect(dialog.get_by_text("Check this renderer.", exact=False)).to_be_visible()
    default = group.input_value()
    group.select_option(label="None")
    expect(dialog.get_by_text("Check this renderer.", exact=False)).to_have_count(0)
    link = dialog.get_by_role("link", name="Download client pack").get_attribute("href")
    assert link and "selected_only=true" in link and default not in link
    dialog.get_by_text("Configure client pack").click()
    choice = dialog.get_by_role("combobox", name="Renderer default")
    choice.select_option(label="None")
    dialog.get_by_text("Offer None in Renderer").click()
    expect(choice).to_have_value(default)
    dialog.get_by_text("Offer None in Renderer").click()
    choice.select_option(label="None")
    with page.expect_request(lambda req: req.method == "PUT" and req.url.endswith("/mods/pack")) as request:
        dialog.get_by_role("button", name="Save configuration").click()
    changes = ModPackEdit.model_validate(request.value.post_data_json).mods
    assert changes and all(item.allow_none and not item.default_choice for item in changes.values())


def test_workspace_create_optional_choice_group(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._mod_models import ClientPackConfig, ModPlacement
    from apps._mod_workspace import ModPackEdit

    def inject(route: Route) -> None:
        response = route.fetch()
        feed, catalogue = _mod_feed(response.body())
        for name, row in zip(("Map A", "Map B", "Map C"), catalogue.mods[:3], strict=True):
            row.placement = ModPlacement.CLIENT_ONLY
            row.client_pack_eligible = True
            row.client_pack = ClientPackConfig()
            row.friendly = name
        route.fulfill(response=response, body=feed.model_dump_json())

    dialog = _open_choice_pack(page, workspace_preview, inject)
    dialog.get_by_text("Configure client pack").click()
    save = dialog.get_by_role("button", name="Save configuration")
    for name in ("Map A", "Map B", "Map C"):
        dialog.get_by_label("Mod policies").fill(name)
        dialog.get_by_role("combobox", name=name, exact=True).select_option("alternative")
        if name == "Map C":
            dialog.get_by_label("Mod policies").fill("Map A")
            expect(save).to_be_disabled()
            dialog.get_by_label("Mod policies").fill(name)
        dialog.get_by_label("Choice group", exact=True).fill("Map")
        if name == "Map A":
            expect(save).to_be_disabled()
    dialog.get_by_label("Mod policies").fill("Map A")
    dialog.get_by_role("combobox", name="Map A", exact=True).select_option("required")
    choice = dialog.get_by_role("combobox", name="Map default")
    expect(choice).to_have_value("")
    expect(save).to_be_disabled()
    choice.select_option(label="Map B")
    expect(save).to_be_enabled()
    dialog.get_by_text("Offer None in Map").click()
    expect(choice.get_by_role("option")).to_have_count(3)
    choice.select_option(label="None")
    with page.expect_request(lambda req: req.method == "PUT" and req.url.endswith("/mods/pack")) as request:
        save.click()
    changes = ModPackEdit.model_validate(request.value.post_data_json).mods
    assert len(changes) == 2
    assert all(item.choice_group == "Map" and item.allow_none and not item.default_choice for item in changes.values())


def test_workspace_mods_pack(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._mod_workspace import ModPackEdit
    from web_api.mod_models import ModPackPublication

    page.goto(f"{workspace_preview}/?tab=mods")
    client = page.get_by_role("button", name="Client pack", exact=True)
    more = page.get_by_role("button", name="More mod actions")
    expect(client).to_be_visible()
    expect(more).to_be_hidden()
    page.set_viewport_size({"width": 320, "height": 720})
    expect(more).to_be_visible()
    more.click()
    expect(page.get_by_role("group", name="More mod actions").get_by_text("Client pack")).to_be_visible()
    page.set_viewport_size({"width": 1280, "height": 900})
    expect(more).to_be_hidden()
    client.click()
    dialog = page.get_by_role("dialog", name="Mod packs")
    expect(dialog.get_by_text("The current pack must be published before download.")).to_be_visible()
    dialog.get_by_text("Configure client pack").click()
    search = dialog.get_by_label("Mod policies")
    search.fill("gamma")
    policy_select = dialog.get_by_role("combobox", name="gamma.jar")
    save_changes = dialog.get_by_role("button", name="Save configuration")
    policy_select.select_option("optional")
    default = dialog.get_by_role("checkbox", name="Selected by default")
    expect(default).to_be_checked()
    dialog.get_by_text("Selected by default", exact=True).click()
    search.fill("beta")
    expect(policy_select).to_have_count(0)
    search.fill("gamma")
    expect(default).not_to_be_checked()
    policy_select.select_option("required")
    expect(save_changes).to_be_disabled()
    policy_select.select_option("optional")
    dialog.get_by_text("Changelog and publication").click()
    dialog.get_by_label("Changelog", exact=True).fill("Test changes")
    expect(dialog.get_by_role("button", name="Publish pack")).to_be_disabled()
    with page.expect_request(lambda r: r.method == "PUT" and r.url.endswith("/mods/pack")) as save:
        save_changes.click()
    edit = ModPackEdit.model_validate(save.value.post_data_json)
    assert edit.model_fields_set == {"mods", "revision"}
    (policy,) = edit.mods.values()
    assert policy.policy == "optional" and policy.default_selected
    expect(dialog).not_to_be_visible()
    page.get_by_label("Search mods").fill("gamma")
    expect(page.locator(".entry")).to_contain_text("Optional")

    client.click()
    dialog.get_by_text("Changelog and publication", exact=False).click()
    notes = dialog.get_by_label("Changelog", exact=True)
    expect(notes).to_have_value("Test changes")
    expect(dialog.get_by_text("Publication preview")).to_be_visible()
    expect(dialog.locator(".review pre")).to_contain_text("Test changes")
    notes.fill("")
    publish = dialog.get_by_role("button", name="Publish pack")
    expect(publish).to_be_enabled()
    with page.expect_request("**/mods/publish") as publication:
        publish.click()
    submitted = ModPackPublication.model_validate(publication.value.post_data_json)
    assert submitted.include_automatic and submitted.draft_revision
    expect(dialog).not_to_be_visible()
    details = page.request.get(f"{workspace_preview}/api/workspace/erin/example/mods/pack").json()
    assert details["draft"] == {"revision": None, "changelog": ""}


def test_workspace_kubejs_files_keep_filtered_changes(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._mod_models import ClientPackKubeJsScript
    from apps._mod_workspace import ModPackEdit, ModPackSettings

    asset = "assets/example/textures/items/gear.png"
    script = "client_scripts/tooltip.js"
    paths = (asset, *(f"assets/example/{index}.png" for index in range(32)), script)

    def files(route: Route) -> None:
        response = route.fetch()
        feed, catalogue = _mod_feed(response.body())
        catalogue.pack_settings = ModPackSettings(
            kubejs_scripts=tuple(ClientPackKubeJsScript(relative_path=name, included=name != script) for name in paths),
        )
        route.fulfill(response=response, body=feed.model_dump_json())

    page.route("**/mods/catalogue", files)
    page.route("**/mods/pack", lambda route: route.fulfill(json={"updated_count": 0, "message": "Saved."})
               if route.request.method == "PUT" else route.continue_())
    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=mods")
    _mod_action(page, "Client pack")
    dialog = page.get_by_role("dialog", name="Mod packs")
    dialog.get_by_text("Configure client pack").click()
    dialog.get_by_text("KubeJS files (33 of 34)").click()
    dialog.get_by_label("Rows per page").select_option(label="8 rows")
    save = dialog.get_by_role("button", name="Save configuration")
    dialog.get_by_text(asset).click()
    dialog.get_by_role("button", name="Next page").click()
    expect(dialog.get_by_text(asset)).to_have_count(0)
    dialog.get_by_role("button", name="Previous page").click()
    expect(dialog.get_by_role("checkbox", name=asset)).not_to_be_checked()
    dialog.get_by_text(asset).click()
    expect(save).to_be_disabled()
    dialog.get_by_text(asset).click()
    dialog.get_by_role("button", name="Next page").click()
    dialog.get_by_label("Filter by path").fill("CLIENT")
    expect(dialog.get_by_text(asset)).to_have_count(0)
    expect(dialog.get_by_text("KubeJS files (32 of 34)")).to_be_visible()
    dialog.get_by_text(script).click()
    expect(dialog.get_by_text("KubeJS files (33 of 34)")).to_be_visible()
    with page.expect_request(lambda request: request.method == "PUT" and request.url.endswith("/mods/pack")) as saved:
        save.click()
    edit = ModPackEdit.model_validate(saved.value.post_data_json)
    assert edit.kubejs_scripts and {item.relative_path: item.included for item in edit.kubejs_scripts} == {
        path: path != asset for path in paths
    }


@pytest.mark.parametrize("width", [360, 1280])
def test_workspace_mods_pack_launcher_files(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    from apps._mod_models import LauncherFileReview, ModPackPreview

    name = "custom-" + "long-" * 20 + "build.jar"
    preview = ModPackPreview(automation="available", changelog="Release.", launcher_files=(
        LauncherFileReview(name="private.jar", modrinth="local", curseforge="local"),
        LauncherFileReview(name=name, modrinth="mismatch", curseforge="unverified"),
        LauncherFileReview(name="public.jar", modrinth="exact", curseforge="exact"),
    ))
    page.set_viewport_size({"width": width, "height": 800})
    page.route("**/pack/preview", lambda route: route.fulfill(json=preview.model_dump(mode="json")))
    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=mods")
    _mod_action(page, "Client pack")
    dialog = page.get_by_role("dialog", name="Mod packs")
    dialog.get_by_text("Changelog and publication").click()
    files = dialog.get_by_text("Launcher files (3) · 1 to review")
    expect(files).to_be_visible()
    expect(dialog.locator(".files strong").first).to_have_text(name)
    expect(dialog.get_by_text("Modrinth · Different file")).to_be_visible()
    expect(dialog.get_by_text("CurseForge · Unverified")).to_be_visible()
    expect(dialog.get_by_role("button", name="Publish pack")).to_be_enabled()
    files.click()
    with page.expect_response("**/pack/preview"):
        dialog.get_by_label("Changelog", exact=True).fill("Updated notes.")
    expect(dialog.get_by_role("button", name="Publish pack")).to_be_enabled()
    expect(dialog.locator(".files")).to_have_count(0)
    files.click()
    dialog.get_by_text("Include automatic changes").click()
    dialog.get_by_label("Changelog", exact=True).fill("Manual notes.")
    expect(dialog.get_by_text("Modrinth · Different file")).to_be_visible()
    expect(dialog.get_by_role("button", name="Publish pack")).to_be_enabled()
    assert dialog.evaluate("(dialog) => dialog.scrollWidth <= dialog.clientWidth")


def test_workspace_mods_pack_shared_notes(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._mod_models import CLIENT_PACK_CHANGELOG_MAX_LENGTH
    from web_api.mod_models import ModPackPublication

    base = f"{workspace_preview}/api/workspace/erin/minecraft/mods/pack"
    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=mods")
    page.get_by_role("button", name="Client pack", exact=True).click()
    dialog = page.get_by_role("dialog", name="Mod packs")
    dialog.get_by_text("Changelog and publication").click()
    notes = dialog.get_by_label("Changelog", exact=True)
    save = dialog.get_by_role("button", name="Save draft")
    publish = dialog.get_by_role("button", name="Publish pack")
    notes.fill("First draft.")
    with page.expect_response("**/pack/draft") as saved:
        save.click()
    draft = saved.value.json()
    expect(save).to_be_disabled()
    details_reads: list[str] = []
    page.on("request", lambda request: details_reads.append(request.url) if request.url == base else None)
    assert page.request.put(f"{base}/draft", data=dict(draft, changelog="Other admin.")).ok
    notes.fill("Keep this change.")
    save.click()
    expect(dialog.get_by_text("Other admin.", exact=True)).to_be_visible()
    expect(notes).to_have_value("Keep this change.")
    expect(publish).to_be_disabled()
    dialog.get_by_role("button", name="Keep my edits").click()
    expect(notes).to_have_value("Keep this change.")

    page.route("**/pack/preview", lambda route: route.fulfill(json={
        "automation": "available", "changelog": "x" * (CLIENT_PACK_CHANGELOG_MAX_LENGTH + 1),
    }))
    page.set_viewport_size({"width": 320, "height": 720})
    notes.fill("😀" * CLIENT_PACK_CHANGELOG_MAX_LENGTH)
    expect(dialog.get_by_text("Shorten your notes", exact=False)).to_be_visible()
    expect(save).to_be_enabled()
    expect(publish).to_be_disabled()
    assert dialog.evaluate("(dialog) => dialog.scrollWidth <= dialog.clientWidth")
    dialog.get_by_text("Include automatic changes").click()
    expect(publish).to_be_enabled()
    notes.fill("Manual release.")
    page.route("**/mods/publish", lambda route: route.fulfill(status=409, json={"detail": "Preflight failed."}), times=1)
    publish.click()
    expect(error_toast(page)).to_contain_text("Preflight failed.")
    expect(notes).to_have_value("Manual release.")
    saved_notes = page.request.get(base).json()["draft"]
    assert saved_notes["changelog"] == "Manual release."
    assert page.request.put(f"{base}/draft", data=dict(saved_notes, changelog="Revised release.")).ok
    publish.click()
    dialog.get_by_role("button", name="Load shared draft").click()
    expect(notes).to_have_value("Revised release.")
    assert not details_reads
    with page.expect_request("**/mods/publish") as publication:
        publish.click()
    assert not ModPackPublication.model_validate(publication.value.post_data_json).include_automatic
    expect(dialog).not_to_be_visible()
    assert page.request.get(base).json()["draft"]["revision"] is None


def test_workspace_mods_pack_stale_preview_allows_draft_save(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?tab=mods")
    page.get_by_role("button", name="Client pack", exact=True).click()
    dialog = page.get_by_role("dialog", name="Mod packs")
    dialog.get_by_text("Changelog and publication").click()
    expect(dialog.get_by_text("Include automatic changes")).to_be_visible()
    page.route("**/pack/preview", lambda route: route.fulfill(status=412, json={"detail": "Review changes."}))
    notes = dialog.get_by_label("Changelog", exact=True)
    with page.expect_request("**/mods/catalogue?*"):
        notes.fill("Save this after a catalogue change.")
    expect(dialog.get_by_role("alert")).to_contain_text("You can still save your draft.")
    expect(dialog.get_by_role("button", name="Publish pack")).to_be_disabled()
    save = dialog.get_by_role("button", name="Save draft")
    with page.expect_response("**/pack/draft") as saved:
        save.click()
    assert saved.value.json()["changelog"] == notes.input_value()
    expect(save).to_be_disabled()


def test_workspace_mods_long_dialog_title(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    title = "W" * 230 + ".jar"

    def long_title(route: Route) -> None:
        response = route.fetch()
        feed, catalogue = _mod_feed(response.body())
        catalogue.mods[0].friendly = title
        route.fulfill(response=response, body=feed.model_dump_json())

    page.set_viewport_size({"width": 568, "height": 320})
    page.route("**/mods/catalogue", long_title)
    page.goto(f"{workspace_preview}/?tab=mods")
    row = page.locator(".entry").filter(has_text=title)
    row.get_by_role("button", expanded=False).click()
    row.get_by_role("button", name="Properties").click()
    dialog = page.get_by_role("dialog", name=f"{title} Properties", exact=True)
    prefix = dialog.locator(".title-prefix")
    expect(prefix).to_be_visible()
    assert prefix.evaluate("el => el.scrollHeight > el.clientHeight")
    prefix.hover()
    hint = dialog.get_by_role("tooltip")
    expect(hint).to_have_text(title)
    expect(hint).to_be_in_viewport(ratio=1)
    page.mouse.move(0, 0)
    expect(hint).not_to_be_visible()
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path="/tmp/yukibot-long-mod-properties.png")
    expect(dialog.get_by_role("button", name="Save", exact=True)).to_be_in_viewport(ratio=1)
    description = dialog.get_by_label("Description", exact=True)
    description.fill("Draft")
    expect(description).to_be_in_viewport()
    page.keyboard.press("Escape")
    expect(dialog).not_to_be_visible()


def test_workspace_mods_stale_properties(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    with page.expect_response("**/mods/catalogue") as initial:
        page.goto(f"{workspace_preview}/?tab=mods")
    _, catalogue = _mod_feed(initial.value.body())
    page.get_by_label("Search mods").fill("beta")
    row = page.locator(".entry")
    row.get_by_role("button", expanded=False).click()
    row.get_by_role("button", name="Properties").click()
    dialog = page.get_by_role("dialog", name="beta.jar Properties", exact=True)
    draft = dialog.get_by_label("Description", exact=True)
    draft.fill("Unsaved description")
    target = next(item for item in catalogue.mods if item.name == "beta.jar")
    response = page.request.put(
        f"{workspace_preview}/api/workspace/erin/example/mods/edit",
        data=dict(id=target.id, revision=catalogue.revision, change=dict(action="update_notes", notes="Changed")),
    )
    assert response.ok, response.text()
    expect(dialog.get_by_role("alert")).to_contain_text("catalogue changed", timeout=12000)
    expect(draft).to_have_value("Unsaved description")
    expect(dialog.get_by_role("button", name="Save", exact=True)).to_be_disabled()


def _check_metadata_layout(page: Page, width: int, view: str) -> None:
    dialog = page.get_by_role("dialog")
    assert dialog.locator(".dialog-body").evaluate("body => body.scrollWidth <= body.clientWidth")
    if dialog.locator(".notification-stack article").count():
        page.wait_for_function("""() => {
            const modal = document.querySelector('dialog[open]');
            const stack = modal?.querySelector('.notification-stack');
            if (!stack) return false;
            const dialog = modal.getBoundingClientRect();
            const notices = stack.getBoundingClientRect();
            return dialog.bottom <= notices.top || dialog.top >= notices.bottom;
        }""", timeout=3000)
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-metadata-{view}-{width}.png", animations="disabled")


def _open_launcher_editor(page: Page, name: str) -> Locator:
    row = page.locator(".mods .entry").filter(has_text="alpha.jar")
    row.get_by_role("button", expanded=False).click()
    row.get_by_role("button", name="Properties").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Display name").fill(name)
    dialog.get_by_role("button", name="Launcher metadata").click()
    return dialog


def _preview_curseforge_ids(dialog: Locator) -> None:
    from playwright.sync_api import expect

    dialog.get_by_role("region", name="CurseForge").get_by_role("button", name="Set file").click()
    expect(dialog.get_by_role("button", name="Save", exact=True)).to_be_disabled()
    reference = dialog.get_by_role("radiogroup", name="File reference")
    ids = reference.get_by_role("radio", name="Project and file IDs")
    expect(ids).to_be_checked()
    reference.get_by_role("radio", name="URL").check()
    expect(dialog.get_by_label("CurseForge file URL")).to_be_visible()
    ids.check()
    dialog.get_by_label("Project ID", exact=True).fill("123")
    dialog.get_by_label("File ID", exact=True).fill("456")
    dialog.get_by_role("button", name="Preview file").click()
    expect(dialog.get_by_text("Project 123 · File 456")).to_be_visible()


@pytest.mark.parametrize("width", [390, 1280])
def test_workspace_mods_launcher_preview(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    from apps._launcher_models import LauncherLookup
    from apps._mod_workspace import ModEdit, ModPropertiesEdit
    from checks.mod_workspace_helpers import PROJECT

    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=mods")
    dialog = _open_launcher_editor(page, "Alpha Tools")
    dialog.get_by_role("button", name="Find pages").click()
    expect(dialog.get_by_text("Page added")).to_be_visible()
    warning = dialog.locator('.notification-stack article[data-tone="warning"]')
    expect(warning).to_contain_text("CurseForge")
    expect(warning).to_contain_text("will be kept")
    expect(dialog.get_by_role("alert")).to_have_count(0)
    expect(dialog.get_by_text("Lookup unavailable", exact=False)).to_be_visible()
    _check_metadata_layout(page, width, "warning")
    expect(dialog.get_by_label("Page URL").last).to_have_value(PROJECT)
    dialog.get_by_role("button", name="Match files").click()
    expect(dialog.get_by_text("Filename only")).to_be_visible()
    expect(warning).to_have_count(0)
    _check_metadata_layout(page, width, "choice")
    dialog.get_by_role("button", name="Use file").click()
    dialog.get_by_role("button", name="Use type").click()
    _check_metadata_layout(page, width, "preview")
    dialog.get_by_role("button", name="Details").click()
    expect(dialog.get_by_label("Display name")).to_have_value("Alpha Tools")
    expect(dialog.get_by_role("combobox", name="Type", exact=True)).to_have_value("client")
    dialog.get_by_role("button", name="Launcher metadata").click()
    with page.expect_request("**/metadata/preview") as continuation:
        _preview_curseforge_ids(dialog)
    lookup = LauncherLookup.model_validate_json(continuation.value.post_data or "")
    assert lookup.base_preview_id and lookup.launcher_urls.modrinth is None
    assert lookup.launcher_urls.curseforge_reference
    expect(dialog.get_by_text("modrinth.com/mod/alpha/version/release")).to_be_visible()
    page.route("**/mods/edit", lambda route: route.fulfill(json={"message": "Saved."}))
    with page.expect_request("**/mods/edit") as request:
        dialog.get_by_role("button", name="Save", exact=True).click()
    change = ModEdit.model_validate_json(request.value.post_data or "").change
    assert isinstance(change, ModPropertiesEdit) and change.launcher_preview_id and change.launcher_urls is None
    assert change.mod_type == "client" and change.mod_pages and change.mod_pages[-1].url == PROJECT
    expect(dialog).not_to_be_visible()


def test_workspace_mods_launcher_rejected_preview(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=mods")
    dialog = _open_launcher_editor(page, "Unpublished edit")
    _preview_curseforge_ids(dialog)
    dialog.get_by_role("button", name="Details").click()
    page.route("**/mods/edit", lambda route: route.fulfill(status=412, json={"detail": "Preview unavailable."}))
    save = dialog.get_by_role("button", name="Save", exact=True)
    save.click()
    expect(dialog.get_by_text("Launcher preview expired.", exact=False)).to_be_visible()
    expect(save).to_be_disabled()
    dialog.get_by_role("button", name="Launcher metadata").click()
    dialog.get_by_role("button", name="Reset files").click()
    expect(save).to_be_enabled()
    dialog.get_by_role("button", name="Details").click()
    expect(dialog.get_by_label("Display name")).to_have_value("Unpublished edit")


def _open_metadata(page: Page) -> Locator:
    from playwright.sync_api import expect

    _mod_action(page, "Launcher metadata")
    dialog = page.get_by_role("dialog", name="Launcher metadata")
    expect(dialog).to_be_visible()
    return dialog


@pytest.mark.parametrize("width", [390, 1280])
def test_workspace_mods_launcher_scan(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    from apps._launcher_models import MetadataApply, MetadataScan

    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=mods&rows=8")
    expect(page.get_by_text("1–8 of 13")).to_be_visible()
    dialog = _open_metadata(page)
    with page.expect_request("**/metadata/discover") as scan:
        dialog.get_by_role("button", name="Scan all mods").click()
    assert MetadataScan.model_validate_json(scan.value.post_data or "").ids is None
    expect(dialog.get_by_text("Looking for exact matches…")).to_be_visible()
    dialog.get_by_role("button", name="Close dialog").click()
    dialog = _open_metadata(page)
    expect(dialog.get_by_text("12 exact", exact=True)).to_be_visible()
    success = dialog.locator('.notification-stack article[data-tone="positive"]')
    expect(success).to_contain_text("Metadata scan complete.")
    expect(dialog.get_by_label("All exact matches")).to_be_checked()
    dialog.get_by_label("Match status").select_option("unmatched")
    expect(dialog.get_by_role("checkbox", name="gamma.jar")).to_be_disabled()
    dialog.get_by_label("Match status").select_option("all")
    first = dialog.get_by_role("checkbox", name="alpha.jar", exact=True)
    suggested = dialog.get_by_label("Set alpha.jar to Client")
    expect(suggested).not_to_be_checked()
    suggested.check()
    page.mouse.click(4, 100)
    expect(suggested).to_be_checked()
    first.uncheck()
    expect(suggested).not_to_be_checked()
    expect(suggested).to_be_disabled()
    page.mouse.click(4, 100)
    expect(first).not_to_be_checked()
    dialog.get_by_label("Set beta.jar to Client").check()
    _check_metadata_layout(page, width, "review")
    dialog.get_by_label("Next results").click()
    expect(dialog.get_by_text("9–13 of 13")).to_be_visible()
    dialog.get_by_label("Search scan results").fill("gamma")
    with page.expect_request("**/metadata/apply") as apply:
        dialog.get_by_role("button", name="Apply to 11 mods").click()
    body = MetadataApply.model_validate_json(apply.value.post_data or "")
    assert len(body.ids) == 11 and len(body.type_ids) == 1
    completion = success.filter(has_text="Updated 11 mods · 1 type change")
    expect(completion).to_be_visible()
    identifier = completion.get_attribute("data-notification-id")
    dialog.get_by_role("button", name="Close dialog").click()
    dialog = _open_metadata(page)
    expect(dialog.get_by_text("Last update · succeeded")).to_be_visible()
    assert completion.count() <= 1
    if completion.count():
        assert completion.get_attribute("data-notification-id") == identifier


def test_workspace_mods_launcher_selection_and_cancel(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._launcher_models import MetadataJobStatus, MetadataScan

    with page.expect_response("**/mods/catalogue") as initial:
        page.goto(f"{workspace_preview}/?app_name=minecraft&tab=mods&rows=8")
    _, catalogue = _mod_feed(initial.value.body())
    page.get_by_role("button", name="Select", exact=True).click()
    page.get_by_label("Select alpha.jar").press("Space")
    dialog = _open_metadata(page)
    with page.expect_request("**/metadata/discover") as request:
        dialog.get_by_role("button", name="Scan 1 selected").click()
    scan = MetadataScan.model_validate_json(request.value.post_data or "")
    assert scan.ids == (next(row.id for row in catalogue.mods if row.name == "alpha.jar"),)
    expect(dialog.get_by_text("1 exact", exact=True)).to_be_visible()
    dialog.get_by_label("Set alpha.jar to Client").check()

    job = MetadataJobStatus(job_id="f" * 32, kind="apply", total=1, staged=1)
    page.route("**/metadata/apply", lambda route: route.fulfill(json=job.model_dump(mode="json")), times=1)
    page.route("**/metadata/job", lambda route: route.fulfill(json={"job": job.model_dump(mode="json")}))
    page.route("**/metadata/cancel", lambda route: route.fulfill(json={**job.model_dump(mode="json"), "state": "cancel_requested"}))
    apply = dialog.get_by_role("button", name="Apply to 1 mod")
    apply.click()
    expect(dialog.get_by_text("1 of 1 prepared", exact=False)).to_be_visible()
    _check_metadata_layout(page, 1280, "progress")
    with page.expect_request("**/metadata/cancel") as cancel:
        dialog.get_by_role("button", name="Cancel update").click()
    assert cancel.value.post_data_json == {"job_id": job.job_id}
    expect(dialog.get_by_text("Cancelling…")).to_be_visible()
    page.route("**/metadata/job", lambda route: route.fulfill(json={"job": {**job.model_dump(mode="json"), "state": "cancelled"}}))
    expect(dialog.locator('.notification-stack article[data-tone="info"]')).to_contain_text("No changes were saved.")
    dialog.get_by_role("button", name="Review previous scan").click()
    expect(dialog.get_by_label("Set alpha.jar to Client")).to_be_checked()
    page.route("**/metadata/apply", lambda route: route.fulfill(status=412, json={"detail": "Inventory changed."}))
    apply.click()
    expect(dialog.locator('.notification-stack article[data-tone="warning"]')).to_contain_text("Inventory changed.")
    expect(apply).to_be_disabled()
    expect(dialog.get_by_role("button", name="Scan 1 selected")).to_be_enabled()


def test_workspace_mods_launcher_status_refresh_preserves_review(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=mods&rows=8")
    expect(page.get_by_text("1–8 of 13")).to_be_visible()
    dialog = _open_metadata(page)
    dialog.get_by_role("button", name="Scan all mods").click()
    all_matches = dialog.get_by_label("All exact matches")
    all_matches.uncheck()
    expect(dialog.get_by_role("button", name="Apply to 0 mods")).to_be_disabled()
    alpha = dialog.get_by_role("checkbox", name="alpha.jar", exact=True)
    expect(alpha).not_to_be_checked()
    alpha.check()
    change = dialog.get_by_label("Set alpha.jar to Client")
    change.check()
    dialog.get_by_label("Search scan results").fill("alpha")
    apply = dialog.get_by_role("button", name="Apply to 1 mod", exact=True)
    page.route("**/metadata/apply", lambda route: route.fulfill(status=503, json={"detail": "Offline"}))
    apply.click()
    with page.expect_response("**/metadata/job"):
        dialog.get_by_role("button", name="Check latest job").click()
    expect(apply).to_be_enabled()
    expect(change).to_be_checked()
    expect(dialog.get_by_label("Search scan results")).to_have_value("alpha")
    all_matches.check()
    expect(dialog.get_by_role("button", name="Apply to 12 mods")).to_be_enabled()


def test_workspace_mods_launcher_resumed_scan_scope(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._launcher_models import MetadataJobStatus

    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=mods&rows=8")
    expect(page.get_by_text("1–8 of 13")).to_be_visible()
    dialog = _open_metadata(page)
    with page.expect_response("**/metadata/discover") as scan:
        dialog.get_by_role("button", name="Scan all mods").click()
    running = MetadataJobStatus.model_validate_json(scan.value.body())
    dialog.get_by_role("button", name="Close dialog").click()
    page.get_by_role("button", name="Select", exact=True).click()
    page.get_by_label("Select alpha.jar").press("Space")
    page.route("**/metadata/job", lambda route: route.fulfill(json={"job": running.model_dump(mode="json")}), times=1)
    dialog = _open_metadata(page)
    expect(dialog.get_by_text("Looking for exact matches…")).to_be_visible()
    expect(dialog.get_by_role("button", name="Scan 1 selected")).to_be_enabled()
    expect(dialog.get_by_role("button", name="Apply to 12 mods")).to_have_count(0)
    dialog.get_by_role("button", name="Review previous scan · 13 mods").click()
    expect(dialog.get_by_role("button", name="Apply to 12 mods")).to_be_enabled()


def test_workspace_mods_launcher_recovery(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    def offline(route: Route) -> None:
        route.fulfill(status=503, json={"detail": "Offline"})

    page.set_viewport_size({"width": 390, "height": 740})
    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=mods&rows=8")
    expect(page.get_by_text("1–8 of 13")).to_be_visible()
    page.route("**/metadata/job", offline, times=1)
    dialog = _open_metadata(page)
    toast = dialog.locator(".notification-stack article")
    expect(toast).to_contain_text("metadata job status")
    toast.get_by_role("button", name="Dismiss notification").click()
    dialog.get_by_role("button", name="Retry job status").click()
    expect(dialog.get_by_role("button", name="Scan all mods")).to_be_enabled()
    expect(toast).to_have_count(0)
    dialog.get_by_role("button", name="Close dialog").click()

    page.route("**/metadata/preview", offline, times=1)
    editor = _open_launcher_editor(page, "Keep this edit")
    failure = editor.locator(".notification-stack article")
    expect(failure).to_contain_text("launcher metadata")
    failure.get_by_role("button", name="Retry").click()
    expect(editor.get_by_role("button", name="Detect", exact=True)).to_be_enabled()
    expect(failure).to_have_count(0)
    page.route("**/metadata/preview", offline, times=1)
    editor.get_by_role("button", name="Detect", exact=True).click()
    expect(failure).to_contain_text("Offline")
    expect(failure.get_by_role("button", name="Retry")).to_have_count(0)
    editor.get_by_role("button", name="Details", exact=True).click()
    expect(editor.get_by_label("Display name")).to_have_value("Keep this edit")
    editor.get_by_role("button", name="Close dialog").click()
    expect(page.locator(".notification-stack article")).to_have_count(0)


def test_workspace_preserves_app_tab_deep_links(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/apps/example?tab=chat&dev_api=1")
    tabs = page.get_by_role("tablist", name="App sections")
    chat = tabs.get_by_role("tab", name="Chat")
    expect(chat).to_have_attribute("aria-selected", "true")
    _serve_configs(page)
    chat.press("ArrowLeft")
    console = tabs.get_by_role("tab", name="Console")
    expect(console).to_have_attribute("aria-selected", "true")
    expect(page.get_by_label("Command", exact=True)).to_be_visible()
    expect(page).to_have_url(re.compile(r"[?&]tab=console(?:&|$)"))
    console.press("ArrowLeft")
    configs = tabs.get_by_role("tab", name="Configs")
    expect(configs).to_have_attribute("aria-selected", "true")
    configs.press("ArrowLeft")
    mods = tabs.get_by_role("tab", name="Mods")
    expect(mods).to_have_attribute("aria-selected", "true")
    mods.press("ArrowLeft")
    expect(chat).to_be_focused()
    expect(chat).to_have_attribute("aria-selected", "true")
    page.go_back()
    expect(mods).to_be_focused()
    page.go_forward()
    expect(chat).to_be_focused()
    assert "dev_api=1" in page.url
    page.goto(f"{workspace_preview}/?tab=configs")
    expect(configs).to_have_attribute("aria-selected", "true")
    page.goto(f"{workspace_preview}/?tab=unknown")
    expect(mods).to_have_attribute("aria-selected", "true")


def test_workspace_keeps_focus_when_tabs_change(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    hidden = {"mods"}

    def refresh_tabs(route: Route) -> None:
        response = route.fetch()
        config = response.json()
        config["tabs"] = [tab for tab in config["tabs"] if tab["id"] not in hidden]
        route.fulfill(response=response, json=config)

    page.goto(f"{workspace_preview}/?tab=console")
    command = page.get_by_label("Command", exact=True)
    command.fill("unfinished")
    console = page.get_by_role("tab", name="Console")
    console.focus()
    page.route("**/api/workspace/*/*/config", refresh_tabs)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(page.get_by_role("tab", name="Mods")).to_have_count(0)
    expect(console).to_be_focused()
    expect(console).to_have_attribute("aria-selected", "true")
    expect(command).to_have_value("unfinished")

    hidden.add("console")
    _serve_configs(page)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    configs = page.get_by_role("tab", name="Configs")
    expect(configs).to_have_attribute("aria-selected", "true")
    expect(configs).to_be_focused()
    expect(page).to_have_url(re.compile(r"[?&]tab=configs(?:&|$)"))


@pytest.mark.parametrize("width,manual_retry", [(390, True), (1280, False)])
def test_workspace_error_page_recovers(
    workspace_preview: str, page: Page, width: int, manual_retry: bool
) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 844})
    config = "**/api/workspace/*/*/config"
    detail = "Invalid or missing node response."
    page.route(config, lambda route: route.fulfill(status=502, json={"detail": detail}))
    page.goto(f"{workspace_preview}/?tab=console#output")
    error = page.locator(".status-page")
    expect(error.get_by_role("heading", name="Connection interrupted")).to_be_visible()
    expect(page).to_have_title("Connection interrupted · Yukibot")
    expect(error.locator(".status-indicator")).to_have_text("502")
    expect(error.locator(".status-context")).to_have_text("erin / example")
    expect(error.locator(".status-figure img")).to_be_visible()
    expect(error.get_by_role("link", name="Home")).to_have_attribute("href", "/mod-web")
    retry = error.get_by_role("link", name="Try again")
    expect(retry).to_have_attribute(
        "href", "/mod-web/nodes/erin/mods/example?tab=console#output"
    )
    expect(error.get_by_role("status")).to_contain_text("automatically")
    expect(error.locator("pre")).to_be_hidden()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-workspace-error-{width}.png")
    error.get_by_text("Technical details").click()
    expect(error.locator("pre")).to_have_text(detail)
    page.unroute(config)
    if manual_retry:
        retry.click()
    expect(page.get_by_label("Console output", exact=True)).to_contain_text(
        "First line", timeout=10_000
    )
    expect(error).to_have_count(0)
    expect(page).to_have_title("Example server · Yukibot")
    expect(page).to_have_url(re.compile(r"\?tab=console#output$"))


@pytest.mark.parametrize("width", [390, 1280])
def test_workspace_reconnect_keeps_drafts(
    workspace_preview: str, page: Page, width: int
) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 844})
    page.goto(f"{workspace_preview}/?tab=console")
    command = page.get_by_label("Command", exact=True)
    command.fill("unfinished")
    config = "**/api/workspace/*/*/config"
    console = "**/api/workspace/*/*/console"
    for url in (config, console):
        page.route(url, lambda route: route.abort())
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    warning = page.locator(".notification-stack article")
    expect(warning).to_have_count(1)
    expect(warning).to_contain_text("App")
    expect(warning).to_contain_text("Console")
    identifier = warning.get_attribute("data-notification-id")
    expect(page.get_by_role("button", name="Retry")).to_have_count(1)
    expect(page.locator("main")).not_to_contain_text("Failed to fetch")
    expect(page.locator(".status-page")).to_have_count(0)
    expect(command).to_have_value("unfinished")
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(
            path=f"/tmp/yukibot-reconnect-{width}.png", animations="disabled"
        )
    page.unroute(config)
    retry = warning.get_by_role("button", name="Retry")
    retry.click()
    expect(warning).not_to_contain_text("App")
    expect(warning).to_contain_text("Console")
    assert warning.get_attribute("data-notification-id") == identifier
    page.unroute(console)
    retry.click()
    expect(warning).to_have_count(0)
    expect(command).to_have_value("unfinished")


def test_load_retry_resets_on_changed_error_and_reloads_on_repeat(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    page.emulate_media(reduced_motion="reduce")
    statuses = (502, 502, 503, 503, 503)
    responses = iter(statuses)

    def offline(route: Route) -> None:
        route.fulfill(status=next(responses), json={"detail": "Node unavailable"})

    page.route("**/api/workspace/*/*/properties", offline, times=len(statuses))
    page.goto(f"{workspace_preview}/?tab=properties")
    toast = error_toast(page, "Unable to load")
    retry = toast.get_by_role("button", name="Retry", exact=True)
    retry.click()
    expect(toast).to_contain_text("will reload")
    retry.click()
    expect(toast).not_to_contain_text("will reload")
    retry.click()
    expect(toast).to_contain_text("will reload")
    current_url = page.url
    with page.expect_event("load", timeout=5000):
        retry.click()
    expect(page).to_have_url(current_url)
    page.get_by_role("button", name="Properties", exact=True).click()
    expect(page.get_by_label("Friendly name", exact=True)).to_be_visible()
    expect(toast).to_have_count(0)


def test_map_retry_distinguishes_http_statuses(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.emulate_media(reduced_motion="reduce")
    manifest = "**/map/manifest"
    statuses = iter((502, 503, 503))

    def reply(route: Route) -> None:
        status = next(statuses, None)
        if status:
            route.fulfill(status=status, json={"detail": "Map unavailable"})
        else:
            route.fulfill(json={"readiness": "disabled", "worlds": [], "initial_world_name": None})

    page.route(manifest, reply)
    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=map")
    toast = page.get_by_role("article", name="Connection interrupted")
    expect(toast).to_contain_text("Map will reconnect")
    retry = toast.get_by_role("button", name="Retry", exact=True)
    for _ in range(2):
        with page.expect_response(manifest) as response:
            retry.click()
        assert response.value.status == 503
    expect(toast).to_contain_text("will reload")
    retry.click()
    expect(toast).to_have_count(0)


def test_busy_log_read_does_not_count_as_a_manual_retry(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.emulate_media(reduced_motion="reduce")
    page.goto(f"{workspace_preview}/?tab=console")
    logs = "**/api/workspace/*/*/logs"
    page.route(logs, lambda route: route.abort(), times=1)
    page.get_by_role("button", name="Logs", exact=True).click()
    toast = error_toast(page, "Unable to load")
    expect(toast).to_contain_text("server logs")
    held: list[Route] = []
    page.route(logs, lambda route: held.append(route), times=1)
    refresh = page.get_by_label("Refresh logs")
    with page.expect_request(logs):
        refresh.click()
    retry = toast.get_by_role("button", name="Retry", exact=True)
    retry.click()
    expect(retry).to_be_enabled()
    held[0].abort()
    expect(refresh).to_be_enabled()
    expect(toast).not_to_contain_text("will reload")
    retry.click()
    expect(toast).to_have_count(0)


def test_dismissed_outage_does_not_hide_a_new_dialog_failure(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?tab=console")
    expect(page.get_by_label("Console output", exact=True)).to_contain_text(
        "First line"
    )
    console = "**/api/workspace/*/*/console"
    page.route(console, lambda route: route.abort())
    reconnect = "document.dispatchEvent(new Event('visibilitychange'))"
    page.evaluate(reconnect)
    toast = page.locator(".notification-stack article")
    toast.get_by_label("Dismiss notification").click()
    expect(toast).to_have_count(0)
    with page.expect_event(
        "requestfailed", lambda request: request.url.endswith("/console")
    ):
        page.evaluate(reconnect)
    expect(toast).to_have_count(0)

    page.route("**/api/workspace/*/*/properties", lambda route: route.abort(), times=1)
    page.get_by_role("button", name="Properties", exact=True).click()
    expect(toast).to_contain_text("Properties")
    expect(toast).to_contain_text("Console")
    page.get_by_label("Close properties").click()
    expect(toast).not_to_contain_text("Properties")
    page.get_by_role("tab", name="Chat").click()
    expect(toast).to_have_count(0)


@pytest.mark.parametrize("motion", ["normal", "reduced", "disabled"])
def test_retry_spinner_finishes_a_turn_on_fast_failure_and_success(
    workspace_preview: str, page: Page, motion: Literal["normal", "reduced", "disabled"]
) -> None:
    from playwright.sync_api import expect

    page.emulate_media(
        reduced_motion="reduce" if motion == "reduced" else "no-preference"
    )
    page.route("**/api/workspace/*/*/properties", lambda route: route.abort(), times=2)
    page.goto(f"{workspace_preview}/?tab=properties")
    toast = page.locator(".notification-stack article")
    retry = toast.get_by_role("button", name="Retry")
    expect(retry).to_be_enabled()
    if motion == "disabled":
        page.add_style_tag(
            content=".notification-actions * { animation: none !important; }"
        )
    page.evaluate("""() => {
        window.spins = 0;
        document.addEventListener('animationiteration', event => {
            if (event.target.closest('.notification-actions button')) window.spins++;
        }, {capture: true});
    }""")
    with page.expect_event(
        "requestfailed", lambda request: request.url.endswith("/properties")
    ):
        retry.click()
    expect(retry).to_be_enabled()

    def spin_count() -> int:
        return cast(int, page.evaluate("window.spins"))

    spins = spin_count()
    assert spins >= 1 if motion == "normal" else spins == 0
    retry.click()
    expect(page.get_by_label("Friendly name", exact=True)).to_be_visible()
    expect(toast).to_have_count(0)
    additional = spin_count() - spins
    assert additional >= 1 if motion == "normal" else additional == 0


def test_workspace_dialog_retries(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?tab=console")
    toast = page.locator(".notification-stack article")
    retry = toast.get_by_role("button", name="Retry")
    properties = page.get_by_role("button", name="Properties", exact=True)
    page.route("**/api/workspace/*/*/properties", lambda route: route.abort(), times=2)
    properties.click()
    expect(toast).to_contain_text("Properties")
    page.get_by_label("Close properties").click()
    expect(toast).to_have_count(0)
    properties.click()
    expect(toast).to_contain_text("Properties")
    retry.click()
    expect(page.get_by_label("Friendly name", exact=True)).to_be_visible()
    expect(toast).to_have_count(0)
    page.route("**/api/workspace/*/*/profiles", lambda route: route.abort(), times=1)
    page.get_by_role("button", name="Instance actions").click()
    page.get_by_role("button", name="Migrate player profiles").click()
    expect(toast).to_contain_text("player profiles")
    retry.click()
    expect(page.get_by_label("Destination backend")).to_have_value("Steam")
    expect(toast).to_have_count(0)
    page.keyboard.press("Escape")
    page.get_by_label("Close properties").click()

    page.route("**/api/workspace/*/*/logs", lambda route: route.abort(), times=1)
    page.get_by_role("button", name="Logs", exact=True).click()
    expect(toast).to_contain_text("server logs")
    retry.click()
    expect(toast).to_have_count(0)
    selected = page.get_by_role("checkbox", name="Select stdout.log", exact=True)
    page.get_by_text("stdout.log", exact=True).click()
    expect(selected).to_be_checked()
    page.route("**/api/workspace/*/*/logs", lambda route: route.abort(), times=1)
    page.get_by_label("Refresh logs").click()
    expect(toast).to_contain_text("server logs")
    expect(page.get_by_role("button", name="Download selected")).to_be_disabled()
    retry.click()
    expect(selected).to_be_checked()
    expect(toast).to_have_count(0)
    page.route("**/logs/*/preview*", lambda route: route.abort(), times=1)
    page.get_by_label("Preview stdout.log").click()
    expect(toast).to_contain_text("log preview")
    retry.click()
    expect(page.get_by_role("dialog", name="stdout.log", exact=True)).to_contain_text(
        "Newest"
    )
    expect(toast).to_have_count(0)


def test_console_recovery_in_fullscreen(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?tab=console")
    page.get_by_role("button", name="Fullscreen", exact=True).click()
    expect(page.get_by_role("button", name="Exit fullscreen")).to_be_visible()
    console = "**/api/workspace/*/*/console"
    page.route(console, lambda route: route.abort())
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    toast = page.locator(".notification-stack article")
    expect(toast).to_contain_text("Console")
    page.unroute(console)
    toast.get_by_role("button", name="Retry").click(timeout=1500)
    expect(toast).to_have_count(0)


@pytest.mark.parametrize(
    "status,title", [(403, "Access denied"), (404, "Page not found")]
)
def test_workspace_terminal_error_page(
    workspace_preview: str, page: Page, status: int, title: str
) -> None:
    from playwright.sync_api import expect

    page.route(
        "**/api/workspace/*/*/config",
        lambda route: route.fulfill(status=status, json={"detail": "App unavailable."}),
    )
    page.goto(f"{workspace_preview}/?popout=console")
    error = page.locator(".status-page")
    expect(error.get_by_role("heading", name=title)).to_be_visible()
    expect(error.get_by_role("link", name="Home")).to_be_visible()
    expect(error.get_by_role("link", name="Try again")).to_have_count(0)
    expect(error.locator(".recovery-message")).to_have_count(0)
    expect(page.get_by_role("tablist", name="App sections")).to_have_count(0)


def test_workspace_without_available_tabs(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    def no_tabs(route: Route) -> None:
        response = route.fetch()
        route.fulfill(
            response=response,
            json={
                **response.json(),
                "tabs": [],
                "chat_url": None,
                "properties": False,
                "artwork": False,
                "logs": False,
            },
        )

    requests: list[str] = []
    page.on("request", lambda request: requests.append(request.url))
    page.route("**/api/workspace/*/*/config", no_tabs)
    page.goto(f"{workspace_preview}/?tab=mods&dev_api=1")
    expect(page.get_by_text("No sections are available for this app.")).to_be_visible()
    expect(page.get_by_role("tablist", name="App sections")).to_have_count(0)
    expect(page.get_by_role("button", name="Properties", exact=True)).to_have_count(0)
    expect(page.get_by_role("button", name="Logs", exact=True)).to_have_count(0)
    assert "tab=" not in page.url and "dev_api=1" in page.url
    assert not any("/api/chat/" in url or "/console" in url for url in requests)


@pytest.mark.parametrize("width", [390, 1280])
def test_workspace_log_drawer(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 844})
    page.goto(f"{workspace_preview}/?tab=console")
    page.get_by_role("button", name="Logs", exact=True).click()
    dialog = page.get_by_role("dialog", name="Server logs")
    expect(dialog.get_by_text("stdout.log", exact=True)).to_be_visible()
    expect(dialog.get_by_text("output_log__", exact=False)).not_to_be_visible()
    assert dialog.evaluate("e => e.scrollWidth === e.clientWidth")
    checkbox = page.get_by_role("checkbox", name="Select stdout.log", exact=True)
    row = dialog.locator(".selection-row").filter(has=checkbox)
    mark = row.locator(".selection-check")
    expect(mark).to_be_hidden()
    expect(checkbox).to_have_css("position", "absolute")
    initial = row.bounding_box()
    dialog.get_by_text("stdout.log", exact=True).click()
    expect(checkbox).to_be_checked()
    expect(mark).to_be_visible()
    assert row.bounding_box() == initial
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-logs-{width}.png")
    checkbox.press("Space")
    expect(checkbox).to_be_focused()
    expect(mark).to_be_hidden()
    checkbox.press("Space")
    expect(mark).to_be_visible()
    search = dialog.get_by_label("Search logs")
    search.fill("output_log")
    dialog.get_by_text("output_log__", exact=False).click()
    assert dialog.evaluate("e => e.scrollWidth === e.clientWidth")
    with page.expect_download() as selected:
        dialog.get_by_role("button", name="Download selected").click()
    assert selected.value.path().read_text() == "a" * 24 + "," + "c" * 24
    search.clear()
    dialog.get_by_label("Preview stdout.log").click()
    preview = page.get_by_role("dialog", name="stdout.log", exact=True)
    expect(preview).to_contain_text("Newest")
    preview.get_by_text("Show more").click()
    expect(preview).to_contain_text("Older")
    preview.get_by_label("Download stdout.log").hover()
    expect(preview.get_by_role("tooltip")).to_have_text("Download full file")
    page.keyboard.press("Escape")
    expect(preview).not_to_be_visible()
    with page.expect_download() as single:
        dialog.get_by_label("Download stdout.log").click()
    assert single.value.path().read_text() == "full file"
    with page.expect_download() as archive:
        dialog.get_by_role("link", name="Download all").click()
    assert archive.value.url.endswith("/logs/archive")
    page.keyboard.press("Escape")
    expect(dialog).not_to_be_visible()


@pytest.mark.parametrize("width", [390, 1280])
def test_output_only_console(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 844})
    page.goto(f"{workspace_preview}/?app_name=gmod&tab=console")
    expect(page.get_by_role("tab")).to_have_text(["Mods", "Console"])
    output = page.get_by_label("Console output", exact=True)
    expect(output).to_contain_text("First line")
    expect(page.get_by_role("region", name="Console actions")).to_have_count(0)
    expect(page.get_by_role("radiogroup", name="Feed source")).to_have_count(0)
    assert page.request.post(f"{workspace_preview}/append").ok
    expect(output).to_contain_text("Next line")
    search = page.get_by_label("Filter console")
    search.fill("Next")
    expect(output).not_to_contain_text("First line")
    expect(output).to_contain_text("Next line")
    search.clear()
    expect(output).to_contain_text("First line")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-output-only-{width}.png")
    page.get_by_role("button", name="Logs", exact=True).click()
    expect(page.get_by_role("dialog", name="Server logs")).to_contain_text("stdout.log")


@pytest.mark.parametrize("touch", [False, True])
def test_three_way_toggle(workspace_preview: str, browser: Browser, touch: bool) -> None:
    from playwright.sync_api import expect

    with browser.new_page(
        has_touch=touch, viewport={"width": 320 if touch else 1280, "height": 800}, reduced_motion="reduce",
    ) as page:
        page.goto(f"{workspace_preview}/?tab=console")
        source = page.get_by_role("radiogroup", name="Feed source")
        expect(source.locator(".divider")).to_have_count(2)
        expect(source.locator(".stone")).to_be_visible()
        expect(source.locator(".mark")).to_have_count(0)
        box = source.bounding_box()
        assert box
        slot = box["width"] / 3
        y = box["height"] / 2
        press = source.tap if touch else source.click

        def assert_choice(index: int) -> None:
            active = source.get_by_role("radio").nth(index)
            expect(active).to_be_checked()
            expect(active).to_be_focused()
            thumb = source.locator(".thumb").bounding_box()
            assert thumb
            assert thumb["width"] == pytest.approx(slot, abs=0.5)
            assert thumb["x"] == pytest.approx(box["x"] + index * slot, abs=0.5)

        # A press on the same corner cycles through all three options and wraps.
        for index in (1, 2, 0):
            press(position={"x": 2, "y": 2})
            assert_choice(index)
        page.keyboard.press("ArrowLeft")
        assert_choice(2)
        session = page.context.new_cdp_session(page) if touch else None
        for start, end in ((2, 1), (1, 0), (0, 2)):
            x = (start + 0.5) * slot
            dx = (end - start) * slot
            if session:
                swipe(session, x=box["x"] + x, y=box["y"] + y, dx=dx, dy=0)
            else:
                source.drag_to(source, source_position={"x": x, "y": y}, target_position={"x": x + dx, "y": y})
            assert_choice(end)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_console_actions_and_output(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?tab=console")
    command = page.get_by_label("Command", exact=True)
    command.fill("unfinished")
    command.press("ArrowUp")
    expect(command).to_have_value("unfinished")
    run = page.get_by_role("button", name="Run", exact=True)
    expect(run).to_be_disabled()
    assert page.request.post(f"{workspace_preview}/running").ok
    expect(run).to_be_enabled()
    command.fill("status")
    command.press("Enter")
    output = page.get_by_label("Console output", exact=True)
    expect(output).to_contain_text("Ran status")
    command.fill("draft")
    command.press("ArrowUp")
    expect(command).to_have_value("status")
    command.press("ArrowDown")
    expect(command).to_have_value("draft")
    page.get_by_role("button", name="Save world", exact=True).click()
    expect(output).to_contain_text("Ran save")
    expect(command).to_have_value("draft")
    page.get_by_role("button", name="Pause", exact=True).click()
    expect(page.get_by_role("status").filter(has_text="Paused")).to_be_visible()
    assert page.request.post(f"{workspace_preview}/append").ok
    expect(page.get_by_role("button", name="Resume · 1 new")).to_be_visible()
    expect(output).not_to_contain_text("Next line")
    page.get_by_role("button", name="Resume", exact=True).click()
    expect(output).to_contain_text(
        re.compile("First line.*Ran status.*Ran save.*Next line", re.S)
    )
    source = page.get_by_role("radiogroup", name="Feed source")
    source.click()
    expect(source.get_by_role("radio", name="Output")).to_be_checked()
    expect(output).to_contain_text("Next line")
    expect(output).not_to_contain_text("Ran status")
    source.click()
    expect(source.get_by_role("radio", name="Actions")).to_be_checked()
    expect(output).not_to_contain_text("Next line")
    expect(output).to_contain_text("RCON")
    search = page.get_by_label("Filter console")
    search.fill("STATUS")
    expect(output.locator("mark")).to_have_count(2)
    expect(output).not_to_contain_text("Ran save")
    page.get_by_role("button", name="Clear search").click()
    expect(search).to_be_focused()
    expect(output).to_contain_text("Ran save")
    search.fill("no such line")
    output.get_by_role("button", name="Clear filters").click()
    expect(search).to_have_value("")
    expect(source.get_by_role("radio", name="All")).to_be_checked()
    expect(output).to_contain_text("Next line")
    page.get_by_role("button", name="Set time", exact=True).click()
    expect(page.get_by_label("Time", exact=True)).to_be_focused()
    page.get_by_label("Time", exact=True).select_option("day")
    run.click()
    expect(output).to_contain_text("Ran day")
    page.get_by_role("button", name="Say", exact=True).click()
    expect(command).to_have_value("draft")
    page.get_by_role("button", name="Output options").click()
    page.get_by_label("Scrollback").select_option("500")
    with page.expect_download() as download:
        page.get_by_role("button", name="Download visible lines").click()
    assert "Ran day" in download.value.path().read_text()
    page.get_by_role("button", name="Output options").click()
    page.get_by_role("button", name="Clear local feed").click()
    expect(output).not_to_contain_text("Ran day")
    expect(command).to_have_value("draft")


def test_console_follows_across_resizes(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?tab=console")
    command = page.get_by_label("Command", exact=True)
    command.fill("Long message " * 14)
    assert page.request.post(f"{workspace_preview}/running").ok
    page.get_by_role("button", name="Run", exact=True).click()
    output = page.get_by_label("Console output", exact=True)
    expect(output).to_contain_text("Ran Long message")
    console = page.get_by_role("region", name="Console", exact=True)
    for width in (320, 768, 390):
        page.set_viewport_size({"width": width, "height": 844})
        expect(console.get_by_role("button", name="Input history")).to_be_in_viewport(
            ratio=1
        )
        page.wait_for_function(
            "(e) => e.scrollHeight - e.clientHeight - e.scrollTop <= 1",
            arg=output.element_handle(),
        )
        assert console.evaluate(
            "e => e.scrollWidth === e.clientWidth && e.scrollHeight === e.clientHeight"
        )

    output.press("Home")
    jump = page.get_by_role("button", name="Jump to latest")
    expect(jump).to_be_visible()
    assert page.request.post(f"{workspace_preview}/append").ok
    expect(jump).to_contain_text("1 new")
    jump.click()
    expect(jump).not_to_be_visible()
    expect(output.get_by_text("Next line")).to_be_in_viewport()


def test_console_confirmation_and_private_history(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?tab=console")
    browse = page.get_by_role("button", name="All actions")
    expect(browse).to_be_visible()
    assert page.request.post(f"{workspace_preview}/running?players=true").ok
    submitted: list[str] = []
    page.on(
        "request",
        lambda req: (
            submitted.append(req.post_data or "")
            if req.method == "POST" and req.url.endswith("/console")
            else None
        ),
    )
    browse.click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_label("Search actions")).to_be_focused()
    expect(dialog.get_by_role("button", name="Say", exact=True)).to_have_attribute(
        "aria-current", "true"
    )
    expect(dialog.get_by_role("button", name="Restricted", exact=True)).to_be_disabled()
    dialog.get_by_label("Search actions").fill("kick")
    dialog.get_by_role("button", name="Kick player", exact=True).click()
    expect(page.locator("datalist option")).to_have_attribute("value", "Alex")
    player = page.get_by_label("Player", exact=True)
    player.fill("Alex")
    player.press("Enter")
    expect(dialog).to_contain_text("Alex")
    dialog.get_by_text("Cancel").click()
    assert not submitted
    browse.click()
    dialog.get_by_role("button", name="Pin Shutdown").click()
    dialog.get_by_role("button", name="Run command", exact=True).click()
    command = page.get_by_label("Raw command", exact=True)
    expect(command).to_be_focused()
    page.get_by_role("button", name="Input history").click()
    expect(dialog.get_by_role("checkbox")).not_to_be_checked()
    expect(dialog).to_contain_text("plain text")
    page.keyboard.press("Escape")
    command.fill("private test")
    command.press("Enter")
    expect(dialog).to_have_count(0)
    command.press("Control+Enter")
    expect(dialog).to_contain_text("private test")
    assert not submitted
    dialog.get_by_role("button", name="Confirm Run command").click()
    expect(page.get_by_label("Console output")).to_contain_text("Ran private test")
    assert len(submitted) == 1
    command.press("Control+Enter")
    dialog.get_by_text("Cancel").click()
    assert len(submitted) == 1
    page.get_by_role("button", name="Shutdown", exact=True).click()
    expect(dialog).to_contain_text("Shutdown?")
    dialog.get_by_text("Cancel").click()
    assert len(submitted) == 1
    assert "private test" not in page.evaluate("JSON.stringify(localStorage)")
    page.reload()
    expect(page.get_by_role("button", name="Shutdown", exact=True)).to_be_visible()
    page.get_by_role("button", name="Input history").click()
    expect(dialog).to_contain_text("No saved inputs")


def test_console_popout_and_persistent_favourite(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?tab=console")
    command = page.get_by_label("Command", exact=True)
    command.fill("saved message")
    assert page.request.post(f"{workspace_preview}/running").ok
    expect(page.get_by_role("button", name="Run", exact=True)).to_be_enabled()
    command.press("Enter")
    expect(page.get_by_label("Console output")).to_contain_text("Ran saved message")
    page.get_by_role("button", name="Input history").click()
    favourite = page.get_by_role("button", name="Favourite input")
    favourite.click()
    expect(favourite).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("Escape")
    with page.expect_popup() as result:
        page.get_by_role("link", name="Pop out").click()
    popup = result.value
    expect(popup.get_by_role("link", name="Open app")).to_be_visible()
    expect(popup.get_by_role("tablist", name="App sections")).to_have_count(0)
    popup.get_by_role("button", name="Input history").click()
    expect(popup.get_by_role("button", name="Favourite input")).to_have_attribute(
        "aria-pressed", "true"
    )
    popup.get_by_text("saved message").click()
    expect(popup.get_by_label("Command", exact=True)).to_have_value("saved message")
    popup.get_by_role("button", name="Fullscreen", exact=True).click()
    expect(popup.get_by_role("button", name="Exit fullscreen")).to_be_visible()
    popup.close()


@pytest.mark.parametrize(("players", "warning"), [
    ("true", "1 player connected"),
    ("unknown", "Player count unavailable"),
])
def test_power_stop_requires_confirmation(
    workspace_preview: str, page: Page, players: str, warning: str, tmp_path: Path,
) -> None:
    from playwright.sync_api import expect

    if players == "unknown":
        page.set_viewport_size({"width": 320, "height": 720})
    page.clock.install()
    page.goto(workspace_preview)
    power = page.locator(".controls .power")
    expect(power).to_have_text("Start")
    assert page.request.post(f"{workspace_preview}/running?players={players}").ok
    expect(power).to_have_text("Stop")
    power.dblclick()
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(power).to_have_accessible_name("Confirm stop")
    expect(power).to_have_accessible_description(warning)
    if players == "true":
        expect(power).to_have_attribute("data-tooltip", "Alex")
    assert power.evaluate("button => button.scrollWidth <= button.clientWidth")
    page.locator(".controls").screenshot(path=str(tmp_path / "confirm.png"))
    page.keyboard.press("Escape")
    expect(power).to_have_text("Stop")
    expect(power).to_be_focused()
    power.press("Enter")
    expect(power).to_contain_text("Confirm stop")
    page.clock.fast_forward(600)
    pending = _hold_request(page, "**/api/workspace/*/*/actions", lambda: power.press("Enter"))
    assert pending.request.post_data_json == {"action": "stop"}
    expect(power).to_have_text("Stopping…")
    pending.fulfill(json={"message": "Stop requested."})
    expect(page.locator(".notification-stack")).to_contain_text("Stop requested.")


def test_app_power_styles_are_independent_of_home(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from user_preferences import PowerButtonSettings, PowerButtonStyle
    from web_api.workspace_shell import WorkspaceShell

    def style_controls(route: Route) -> None:
        response = route.fetch()
        config = WorkspaceShell.model_validate_json(response.body())
        buttons = PowerButtonSettings(
            app_start_stop=PowerButtonStyle.PLAYBACK, app_kill=PowerButtonStyle.NEON, home_stop_error=True,
        )
        identity = config.identity.model_copy(update={"power_buttons": buttons})
        route.fulfill(response=response, body=config.model_copy(update={"identity": identity}).model_dump_json())

    page.route("**/api/workspace/*/*/config", style_controls)
    page.goto(workspace_preview)
    power = page.locator(".controls .power")
    kill = page.locator(".controls .kill")
    expect(power).to_have_text("Start")
    expect(power).to_have_attribute("data-power-style", "playback")
    expect(kill).to_be_disabled()
    expect(kill).not_to_have_attribute("data-power-style", "neon")
    assert page.request.post(f"{workspace_preview}/running?players=true").ok
    expect(power).to_have_text("Stop")
    expect(power).to_have_css("background-color", "rgb(245, 158, 11)")
    power.click()
    expect(power).to_have_accessible_name("Confirm stop")
    expect(power.locator(".icon")).to_have_css("fill", "none")
    page.keyboard.press("Escape")
    expect(kill).to_have_attribute("data-power-style", "neon")
    expect(kill).to_have_attribute("data-power-tone", "negative")
    kill.click()
    expect(page.get_by_role("button", name="Kill server", exact=True)).to_be_visible()


def test_pending_power_action_handles_either_order_of_response_and_runtime(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(workspace_preview)
    start = page.get_by_role("button", name="Start", exact=True)
    start_icon = start.locator("path").get_attribute("d")
    assert start_icon
    actions = "**/api/workspace/*/*/actions"
    pending = _hold_request(page, actions, start.click)
    assert pending.request.post_data_json == {"action": "start"}
    starting = page.get_by_role("button", name="Starting…", exact=True)
    expect(starting).to_be_disabled()
    assert page.request.post(f"{workspace_preview}/running").ok
    expect(page.get_by_role("button", name="Kill", exact=True)).to_be_enabled()
    expect(starting).to_be_disabled()
    expect(starting).to_have_attribute("aria-busy", "true")
    expect(starting.locator("path")).to_have_attribute("d", start_icon)

    pending.fulfill(status=409, json={"detail": "Action rejected."})
    notice = page.locator(".notification-stack article").filter(has_text="Action rejected.")
    expect(notice).to_have_attribute("data-tone", "negative")
    stop = page.get_by_role("button", name="Stop", exact=True)
    expect(stop).to_be_enabled()
    expect(stop).to_have_attribute("aria-busy", "false")
    expect(stop.locator("path")).not_to_have_attribute("d", start_icon)
    retry = _hold_request(page, actions, stop.click)
    assert retry.request.post_data_json == {"action": "stop"}
    expect(page.get_by_role("button", name="Stopping…")).to_be_disabled()
    retry.fulfill(json={"message": "Stop requested."})
    expect(page.locator(".notification-stack article").filter(has_text="Stop requested.")).to_have_attribute(
        "data-tone", "positive",
    )
    expect(page.get_by_role("button", name="Stopping…")).to_be_disabled()
    assert page.request.post(f"{workspace_preview}/running?running=false").ok
    expect(start).to_be_enabled()


@pytest.mark.parametrize("late_stop", [False, True])
def test_confirmed_kill_takes_priority_over_a_pending_power_action(
    workspace_preview: str, page: Page, late_stop: bool,
) -> None:
    from playwright.sync_api import expect

    pending: list[Route] = []

    def respond(route: Route) -> None:
        if route.request.post_data_json == {"action": "kill"}:
            route.fulfill(json={"message": "Kill requested."})
        else:
            pending.append(route)

    def finish_stop() -> None:
        stop = pending.pop(0)
        assert stop.request.post_data_json == {"action": "stop"}
        stop.fulfill(json={"message": "Stop requested."})
        expect(notices).to_contain_text("Stop requested.")

    page.route("**/api/workspace/*/*/actions", respond)
    page.goto(workspace_preview)
    power = page.locator(".controls .power")
    expect(power).to_have_text("Start")
    assert page.request.post(f"{workspace_preview}/running").ok
    expect(power).to_have_text("Stop")
    power.click()
    expect(power).to_have_text("Stopping…")
    kill = page.locator(".controls .kill")
    kill.click()
    page.get_by_role("button", name="Kill server", exact=True).click()
    notices = page.locator(".notification-stack")
    expect(notices).to_contain_text("Kill requested.")
    if not late_stop:
        finish_stop()
    expect(kill).to_have_text("Killing…")
    expect(kill).to_be_disabled()
    expect(power).to_be_disabled()
    assert page.request.post(f"{workspace_preview}/running?running=false").ok
    expect(power).to_have_text("Start")
    expect(power).to_be_enabled()
    expect(kill).to_have_text("Kill")
    expect(kill).to_be_disabled()
    if late_stop:
        power.click()
        expect(power).to_have_text("Starting…")
        finish_stop()
        expect(power).to_have_text("Starting…")
        expect(power).to_be_disabled()
        (start,) = pending
        assert start.request.post_data_json == {"action": "start"}
        start.fulfill(json={"message": "Start requested."})
        assert page.request.post(f"{workspace_preview}/running").ok
        expect(power).to_have_text("Stop")


def test_accepted_power_action_recovers_without_a_runtime_change(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.clock.install()
    page.goto(workspace_preview)
    start = page.get_by_role("button", name="Start", exact=True)
    start.click()
    expect(page.locator(".notification-stack article")).to_have_attribute("data-tone", "positive")
    expect(page.get_by_role("button", name="Starting…")).to_be_disabled()
    page.clock.fast_forward(5_000)
    expect(start).to_be_enabled()


def test_power_control_sweeps_only_during_live_transitions(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    reads: list[str] = []
    page.route("**/api/workspace/*/*/config", _enable_updates)
    page.on("request", lambda req: reads.append(req.url) if "/update/catalogue?" in req.url else None)
    page.goto(workspace_preview)
    status = page.get_by_role("region", name="App status").get_by_role("status")
    activity = page.get_by_role("button", name="Live activity")
    power = page.locator(".controls .power")
    expect(power).to_have_text("Start")

    def sweeps() -> list[str]:
        return cast(list[str], power.evaluate("""button => button.getAnimations({subtree: true})
            .filter(animation => animation instanceof CSSAnimation)
            .map(animation => animation.effect.getTiming().direction)"""))

    assert sweeps() == []
    for transition, action, direction in (("starting", "start", "normal"), ("stopping", "stop", "reverse")):
        icon = power.locator("path").get_attribute("d")
        assert icon
        running = action == "start"
        url = f"{workspace_preview}/running?transition={transition}"
        assert page.request.post(url, params={"running": not running}).ok
        expect(status).to_have_text(transition.title())
        colour = cast(str, status.evaluate("el => getComputedStyle(el).color"))
        assert page.request.post(url, params={"running": running}).ok
        expect(activity).to_have_count(int(running))
        expect(status).to_have_css("color", colour)
        expect(power).to_have_text(f"{transition.title()}…")
        expect(power).to_be_disabled()
        expect(power).to_have_attribute("data-action", action)
        expect(power.locator("path")).to_have_attribute("d", icon)
        assert sweeps() == [direction, direction]
        assert power.evaluate("el => getComputedStyle(el, '::before').scale === '-1 1'")
        page.emulate_media(reduced_motion="reduce")
        assert sweeps() == []
        page.emulate_media(reduced_motion="no-preference")
        assert page.request.post(f"{workspace_preview}/availability?offline=true").ok
        expect(power).to_have_attribute("aria-busy", "false")
        expect(power).to_be_disabled()
        assert sweeps() == []
        assert page.request.post(f"{workspace_preview}/availability?offline=false").ok
        expect(power).to_have_attribute("aria-busy", "true")
        assert sweeps() == [direction, direction]
        assert page.request.post(f"{workspace_preview}/running", params={"running": running}).ok
        expect(power).to_have_text("Stop" if running else "Start")
        expect(power).to_be_enabled()
        assert sweeps() == []
    assert not reads


def test_clipped_status_hint_follows_runtime_updates(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(workspace_preview)
    status = page.get_by_role("region", name="App status").get_by_role("status")
    expect(status).to_have_text("Stopped")
    status.evaluate("element => element.style.maxWidth = '48px'")
    status.hover()
    hint = page.get_by_role("tooltip")
    expect(hint).to_have_text("Stopped")
    assert page.request.post(f"{workspace_preview}/running").ok
    expect(hint).to_have_text("Running")


def test_workspace_follows_runtime_updates(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(workspace_preview)
    expect(page.get_by_role("button", name="Start", exact=True)).to_be_visible()
    kill = page.get_by_role("button", name="Kill", exact=True)
    expect(kill).to_be_disabled()
    kill.hover()
    hint = page.get_by_role("tooltip")
    expect(hint).to_have_text("No running process")
    assert page.request.post(f"{workspace_preview}/running?outbound_only=true").ok
    expect(
        page.get_by_role("region", name="App status").get_by_role("status")
    ).to_have_text("Running")
    expect(page.get_by_role("button", name="Stop", exact=True)).to_be_enabled()
    expect(kill).to_be_enabled()
    expect(hint).to_contain_text("Players can lose unsaved progress")
    page.get_by_role("button", name="Chat relay").click()
    relay = page.get_by_role("group", name="Chat relay", exact=True)
    expect(relay.locator("dt")).to_have_text(["Game → Chat", "Chat → Game"])
    expect(relay.locator("dd")).to_have_text(["Supported", "Unsupported"])
    assert relay.locator("dd svg path").evaluate_all("paths => new Set(paths.map(p => p.getAttribute('d'))).size") == 2
    page.keyboard.press("Escape")
    activity = page.get_by_role("button", name="Live activity")
    expect(activity).to_contain_text("0 / 8")
    expect(activity).to_contain_text("Day 42 · 21:00")
    warning = page.get_by_text("BM Warning", exact=True)
    expect(warning).to_have_count(0)
    # Opening during a frame exposes an empty first paint if content waits for the queued toggle event.
    assert activity.evaluate("""button => new Promise(resolve => {
        const panel = button.popoverTargetElement;
        requestAnimationFrame(() => {
            button.click();
            let ready = false;
            const observer = new ResizeObserver(() => {
                ready = !!panel.childElementCount && panel.getBoundingClientRect().left > 0;
            });
            observer.observe(panel);
            requestAnimationFrame(() => {
                observer.disconnect();
                resolve(ready);
            });
        });
    })""")
    expect(warning).to_be_visible()
    page.keyboard.press("Escape")
    expect(warning).to_have_count(0)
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
    activity = page.get_by_role("button", name="Live activity")
    expect(activity.get_by_text("Day 42", exact=False)).to_be_visible()
    expect(activity.get_by_text("+1", exact=True)).to_be_visible()
    activity.click()
    panel = page.get_by_role("group", name="Live activity")
    expect(panel).to_contain_text("Eastern settlement")
    page.keyboard.press("Escape")
    page.set_viewport_size({"width": 1280, "height": 800})
    expect(activity.get_by_text("Eastern settlement", exact=False)).to_be_visible()
    expect(activity.get_by_text("+1", exact=True)).not_to_be_visible()


def _enable_updates(route: Route) -> None:
    response = route.fetch()
    route.fulfill(response=response, json={**response.json(), "updates": True})


@pytest.mark.parametrize("width", [320, 1280])
def test_game_update_minecraft_loader(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    from apps._update_models import (
        AppUpdateBranchState, AppUpdateInfo, AppUpdateOperationKind, AppUpdateProviderKind, MinecraftUpdateDetails,
        UpdateCatalogue, UpdateCommand,
    )

    info = AppUpdateInfo(
        provider_kind=AppUpdateProviderKind.MINECRAFT, provider_label="Forge · Minecraft 1.20.1",
        selected_branch_id="47.4.11", installed_branch_id="47.4.11", installed_version="47.4.11",
        minecraft=MinecraftUpdateDetails(
            game_version="1.20.1", loader=MinecraftLoader.FORGE, max_heap_gib=4, default_heap=True,
            java_major=21, java_versions=(17, 21, 25),
        ),
        branches=tuple(
            AppUpdateBranchState(
                branch_id=build, label=build, version=build, opt_in=index > 1, confirm_downgrade=index < 2,
            )
            for index, build in enumerate(("47.4.10", "47.4.9", "47.4.11", "47.4.12-beta"))
        ),
    )
    catalogue = UpdateCatalogue(
        info=info, revision=info.revision, checked_at_unix_ms=1755555512000,
        blocked=None, can_view_logs=True, attempt=None,
    )
    page.route("**/api/workspace/*/*/config", _enable_updates)
    page.route("**/update/catalogue?*", lambda route: route.fulfill(json=catalogue.model_dump(mode="json")))
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(f"{workspace_preview}/?tab=update")
    drawer = page.get_by_role("dialog", name="Game Update")
    build = drawer.get_by_label("Loader version")
    expect(build).to_have_value("47.4.10")
    expect(build.locator("option")).to_have_text(["47.4.10 (recommended)", "47.4.9"])
    drawer.get_by_role("button", name="Verify installed").click()
    expect(drawer.get_by_role("cell", name="47.4.11", exact=True)).to_have_count(2)
    java = drawer.get_by_label("Java version", exact=True)
    expect(java).to_have_value("21")
    java.select_option("17")
    expect(drawer.get_by_role("row", name="Java 21 17", exact=True)).to_be_visible()
    expect(drawer.get_by_text("Review server overrides", exact=False)).to_be_visible()
    republish = drawer.get_by_text("republish the client pack", exact=False)
    expect(republish).to_have_count(0)
    expect(drawer.get_by_text("The original heap limit is unknown. The new limit is 4 GiB.", exact=False)).to_be_visible()
    page.route("**/update/start", lambda route: route.fulfill(status=400, json={"detail": "Test rejection."}))
    with page.expect_request("**/update/start") as request:
        drawer.get_by_role("button", name="Start verification").click()
    command = UpdateCommand.model_validate(request.value.post_data_json)
    assert command.java_major == 17
    assert command.action is AppUpdateOperationKind.VERIFY
    assert command.update_branch_id == "47.4.11"
    expect(error_toast(page)).to_contain_text("Test rejection.")
    expect(drawer.get_by_role("button", name="Start verification")).to_be_enabled()
    expect(java).to_have_value("17")
    back = drawer.get_by_role("button", name="Back", exact=True)
    back.click()
    toggle = drawer.get_by_label("Show newer builds and prereleases")
    toggle.check()
    build.select_option("47.4.12-beta")
    review = drawer.get_by_role("button", name="Review update")
    review.click()
    expect(drawer.get_by_role("cell", name="47.4.12-beta", exact=True)).to_be_visible()
    expect(java).to_have_value("21")
    expect(republish).to_be_visible()
    back.click()
    expect(toggle).to_be_checked()
    toggle.uncheck()
    expect(build).to_have_value("47.4.10")
    review.click()
    start = drawer.get_by_role("button", name="Start update")
    expect(start).to_be_disabled()
    drawer.get_by_role("checkbox", name="I accept").check()
    expect(start).to_be_enabled()
    assert drawer.evaluate("element => element.scrollWidth <= element.clientWidth")
    back.click()
    empty = info.model_copy(update={"branches": ()})
    catalogue = catalogue.model_copy(update={"info": empty, "revision": empty.revision, "blocked": "Refresh to retry."})
    drawer.get_by_role("button", name="Refresh", exact=True).click()
    expect(drawer.get_by_text("No releases available")).to_be_visible()
    expect(build).to_have_count(0)
    expect(review).to_have_count(0)


@pytest.mark.parametrize("width", [320, 1280])
def test_game_update_beammp_verifies_installed_release(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    from apps._update_models import AppUpdateBranchState, AppUpdateInfo, AppUpdateProviderKind, UpdateCatalogue

    info = AppUpdateInfo(
        provider_kind=AppUpdateProviderKind.BEAMMP, provider_label="BeamMP Server",
        selected_branch_id="v3.9.2", installed_branch_id="v3.9.2", installed_version="3.9.2",
        branches=(
            AppUpdateBranchState(branch_id="v3.9.3", label="Latest stable (v3.9.3)", version="3.9.3"),
            AppUpdateBranchState(branch_id="v3.9.2", label="v3.9.2", version="3.9.2"),
            AppUpdateBranchState(branch_id="v3.9.0", label="v3.9.0", version="3.9.0", confirm_downgrade=True),
        ),
    )
    catalogue = UpdateCatalogue(
        info=info, revision=info.revision, checked_at_unix_ms=1755555512000,
        blocked=None, can_view_logs=True, attempt=None,
    )
    page.route("**/api/workspace/*/*/config", _enable_updates)
    page.route("**/update/catalogue?*", lambda route: route.fulfill(json=catalogue.model_dump(mode="json")))
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(f"{workspace_preview}/?tab=update")
    drawer = page.get_by_role("dialog", name="Game Update")
    versions = drawer.get_by_role("radiogroup", name="Release version")
    expect(versions.get_by_role("radio").first).to_be_checked()
    expect(versions.get_by_text("Latest stable (v3.9.3)")).to_be_visible()
    drawer.get_by_role("button", name="Verify installed").click()
    expect(drawer.get_by_role("cell", name="3.9.2", exact=True)).to_have_count(2)
    expect(drawer.get_by_role("rowheader")).to_have_count(1)
    expect(drawer.get_by_text("Configuration and resources", exact=False)).to_be_visible()
    drawer.get_by_role("button", name="Back").click()
    versions.get_by_text("v3.9.2", exact=True).click()
    expect(versions.get_by_role("radio", name="v3.9.2 Installed")).to_be_checked()
    expect(drawer.get_by_role("status", include_hidden=True)).to_have_text("Already installed")
    versions.get_by_text("v3.9.0", exact=True).click()
    drawer.get_by_role("button", name="Review update").click()
    expect(drawer.get_by_role("checkbox", name="I accept")).to_be_visible()


@pytest.mark.parametrize("players", ["false", "true", "unknown"])
def test_game_update_factorio_running(
    workspace_preview: str, page: Page, players: str, tmp_path: Path,
) -> None:
    from playwright.sync_api import expect

    from apps._update_models import (
        AppUpdateBranchState,
        AppUpdateInfo,
        AppUpdateProviderKind,
        AppUpdateState,
        AppUpdateStatus,
        UpdateCatalogue,
    )

    info = AppUpdateInfo(
        provider_kind=AppUpdateProviderKind.FACTORIO, provider_label="Factorio.com",
        selected_branch_id="stable", installed_branch_id="stable", installed_version="2.0.55",
        branches=(
            AppUpdateBranchState(branch_id="stable", label="Stable", version="2.0.55"),
            AppUpdateBranchState(branch_id="experimental", label="Experimental", version="2.0.56"),
        ),
    )
    catalogue = UpdateCatalogue(
        info=info, revision=info.revision, checked_at_unix_ms=1755555512000,
        blocked=None, can_view_logs=True,
        attempt=AppUpdateStatus(state=AppUpdateState.FAILED, summary="Download failed.", log_lines=("Offline",)),
    )
    page.route("**/api/workspace/*/*/config", _enable_updates)
    page.route("**/update/catalogue?*", lambda route: route.fulfill(json=catalogue.model_dump(mode="json")))
    if players == "unknown":
        page.set_viewport_size({"width": 320, "height": 720})
    page.clock.install()
    page.goto(f"{workspace_preview}/?tab=update")
    drawer = page.get_by_role("dialog", name="Game Update")
    expect(drawer.get_by_role("radiogroup", name="Release channel")).to_be_visible()
    expect(drawer.get_by_role("radio")).to_have_count(2)
    expect(drawer.get_by_text("Offline", exact=True)).to_be_visible()
    expect(page.get_by_role("article", name="Notification")).to_have_count(0)
    assert page.request.post(f"{workspace_preview}/running?players={players}").ok
    stop = drawer.get_by_role("button", name="Stop server")
    expect(stop).to_be_enabled()
    page.route("**/api/workspace/*/*/actions", lambda route: route.fulfill(
        status=503, json={"detail": "Stop request failed."},
    ), times=1)
    stop.click()
    if players != "false":
        confirm = drawer.get_by_role("button", name="Confirm stop")
        expect(confirm).to_be_visible()
        warning = "1 player connected" if players == "true" else "Player count unavailable"
        expect(confirm).to_have_accessible_description(warning)
        block = drawer.locator(".server-block")
        assert block.evaluate("row => row.scrollWidth <= row.clientWidth")
        block.screenshot(path=str(tmp_path / "confirm.png"))
        page.keyboard.press("Escape")
        expect(stop).to_be_visible()
        stop.click()
        page.clock.fast_forward(600)
        confirm.click()
    toast = drawer.locator(".notification-stack article")
    expect(toast).to_contain_text("Stop request failed.")
    expect(drawer.locator(".update-page")).not_to_contain_text("Stop request failed.")
    toast.get_by_label("Dismiss notification").click()
    expect(toast).to_have_count(0)
    review = drawer.get_by_role("button", name="Review update")
    expect(review).to_be_disabled()
    drawer.get_by_text("Experimental", exact=True).click()
    assert page.request.post(f"{workspace_preview}/running?running=false&transition=stopping").ok
    expect(drawer.get_by_text("Stopping", exact=True)).to_be_visible()
    expect(review).to_be_disabled()
    assert page.request.post(f"{workspace_preview}/running?running=false").ok
    review.click()
    expect(drawer.get_by_role("cell", name="2.0.56")).to_be_visible()
    expect(drawer.get_by_text("Beta password")).to_have_count(0)
    page.route("**/update/start", lambda route: route.fulfill(
        status=503, json={"detail": "Operation could not start."},
    ), times=1)
    drawer.get_by_role("button", name="Start update").click()
    expect(toast).to_contain_text("Operation could not start.")
    expect(drawer.locator(".update-page")).not_to_contain_text("Operation could not start.")
    toast.get_by_label("Dismiss notification").click()

    original = catalogue
    changed = info.model_copy(update={"installed_version": "2.0.56"})
    catalogue = catalogue.model_copy(update={"info": changed, "revision": changed.revision})
    assert page.request.post(f"{workspace_preview}/running").ok
    refresh = drawer.get_by_role("button", name="Refresh releases")
    expect(refresh).to_be_visible()
    catalogue = original
    with page.expect_response("**/update/catalogue?refresh=false"):
        assert page.request.post(f"{workspace_preview}/running?running=false").ok
    expect(refresh).to_be_visible()
    expect(drawer.get_by_role("button", name="Start update")).to_have_count(0)


def test_game_update_stream_polls_only_visible_output_and_drops_revoked_data(
    workspace_preview: str, page: Page,
) -> None:
    from playwright.sync_api import expect

    from apps._update_models import (
        AppUpdateInfo,
        AppUpdateOperationKind,
        AppUpdateProviderKind,
        AppUpdateState,
        AppUpdateStatus,
        UpdateCatalogue,
    )

    info = AppUpdateInfo(
        provider_kind=AppUpdateProviderKind.STEAMCMD, provider_label="SteamCMD",
        selected_branch_id="public", branches=(),
    )
    reads = 0
    denied = False

    def catalogue(route: Route) -> None:
        nonlocal reads
        reads += 1
        if denied:
            route.fulfill(status=403, json={"detail": "Sudo access required."})
            return
        data = UpdateCatalogue(
            info=info, revision=info.revision, checked_at_unix_ms=None, blocked=None, can_view_logs=True,
            attempt=AppUpdateStatus(
                state=AppUpdateState.RUNNING, summary="Verifying", log_lines=(f"Private line {reads}",),
                operation_kind=AppUpdateOperationKind.VERIFY, started_at_unix_ms=100,
            ),
        )
        route.fulfill(json=data.model_dump(mode="json"))

    page.clock.install()
    page.route("**/api/workspace/*/*/config", _enable_updates)
    page.route("**/update/catalogue?refresh=false", catalogue)
    page.goto(workspace_preview)
    expect(page.get_by_role("button", name="Update", exact=True)).to_be_visible()
    assert page.request.post(f"{workspace_preview}/progress?running=true").ok
    page.get_by_role("button", name="View progress").click()
    drawer = page.get_by_role("dialog", name="Game Update")
    output = drawer.get_by_text("SteamCMD output")
    expect(output).to_be_visible()
    page.clock.fast_forward(5000)
    assert reads == 1
    output.click()
    expect(drawer.get_by_text("Private line 2")).to_be_visible()
    assert reads == 2
    denied = True
    page.clock.fast_forward(3000)
    toast = drawer.get_by_role("article", name="Unable to load", exact=True)
    expect(toast).to_contain_text("Game update")
    expect(drawer.locator(".update-page").get_by_role("alert")).to_have_count(0)
    expect(drawer.get_by_text("Private line 2")).to_have_count(0)
    retry = drawer.get_by_role("button", name="Retry game update details")
    expect(retry).to_have_count(0)
    page.clock.fast_forward(5000)
    assert reads == 3
    toast.get_by_label("Dismiss notification").click()
    expect(toast).to_have_count(0)
    retry.click()
    expect(toast).to_contain_text("Game update")
    assert reads == 4
    denied = False
    toast.get_by_role("button", name="Retry", exact=True).click()
    expect(output).to_be_visible()
    expect(retry).to_have_count(0)
    expect(toast).to_have_count(0)
    assert reads == 5

    # A healthy progress stream does not establish permission to see the private log.
    assert page.request.post(f"{workspace_preview}/availability?offline=true").ok
    expect(drawer.get_by_text("Offline", exact=True)).to_be_visible()
    expect(output).to_have_count(0)
    denied = True
    assert page.request.post(f"{workspace_preview}/availability?offline=false").ok
    expect(toast).to_contain_text("Game update")
    expect(output).to_have_count(0)
    assert reads == 6


@pytest.mark.parametrize("width", [320, 1280])
def test_game_update_drawer(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    from apps._update_models import (
        AppUpdateBranchState,
        AppUpdateInfo,
        AppUpdateOperationKind,
        AppUpdateProviderKind,
        AppUpdateState,
        AppUpdateStatus,
        UpdateCatalogue,
        UpdateCommand,
    )

    info = AppUpdateInfo(
        provider_kind=AppUpdateProviderKind.STEAMCMD, provider_label="SteamCMD", app_id=294420,
        selected_branch_id="public", installed_branch_id="public", installed_build_id=21346082,
        allows_custom_branch=True,
        branches=(
            AppUpdateBranchState(branch_id="v2.6", label="Version 2.6", build_id=20788190, confirm_downgrade=True),
            AppUpdateBranchState(branch_id="latest_experimental", label="Experimental", build_id=21508432),
            AppUpdateBranchState(branch_id="public", label="Stable", build_id=21475216),
            AppUpdateBranchState(branch_id="playtest", label="Playtest", build_id=21521005, password_required=True),
        ),
    )
    attempt: AppUpdateStatus | None = None
    commands: list[UpdateCommand] = []
    reads: list[str] = []
    errors: list[str] = []

    def catalogue(route: Route) -> None:
        reads.append(route.request.url.split("?")[-1])
        data = UpdateCatalogue(
            info=info, revision=info.revision, checked_at_unix_ms=1755555512000,
            blocked=None, can_view_logs=False, attempt=attempt,
        )
        route.fulfill(json=data.model_dump(mode="json"))

    def start(route: Route) -> None:
        nonlocal attempt
        command = UpdateCommand.model_validate(route.request.post_data_json)
        commands.append(command)
        if len(commands) == 1:
            route.fulfill(status=412, json={"detail": "Review again."})
            return
        verifying = command.action is AppUpdateOperationKind.VERIFY
        attempt = AppUpdateStatus(
            state=AppUpdateState.RUNNING if verifying else AppUpdateState.SUCCEEDED,
            operation_kind=command.action, target_branch_id=command.update_branch_id,
            summary="Private output", log_lines=("Hidden line",),
            previous_version="Build 21346082", resulting_version=None if verifying else "Build 21475216",
            started_at_unix_ms=1000 * len(commands), finished_at_unix_ms=None if verifying else 2500,
        )
        route.fulfill(json={"message": "Started"})

    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/api/workspace/*/*/config", _enable_updates)
    page.route("**/update/catalogue?*", catalogue)
    page.route("**/update/start", start)
    page.set_viewport_size({"width": width, "height": 740})
    page.goto(workspace_preview)
    page.set_default_timeout(5000)
    update = page.get_by_role("button", name="Update", exact=True)
    expect(update).to_be_visible()
    assert not reads
    page.get_by_role("button", name="Properties", exact=True).click()
    properties = page.get_by_role("dialog", name="Properties", exact=True)
    name = properties.get_by_label("Friendly name", exact=True)
    name.fill("Local edit")
    page.emulate_media(reduced_motion="no-preference")
    open_update = properties.get_by_role("button", name=re.compile("Game update"))
    request = _hold_request(page, "**/update/catalogue?refresh=auto", open_update.click)
    drawer = page.get_by_role("dialog", name="Game Update", exact=True)
    expect(drawer.get_by_text("Stopped", exact=True)).to_be_visible()
    checking = drawer.get_by_text("Checking releases…", exact=True)
    spinner = checking.locator("svg")
    expect(spinner).to_be_visible()
    expect(spinner).not_to_have_css("animation-name", "none")
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-game-update-back-{width}.png")
    page.emulate_media(reduced_motion="reduce")
    expect(spinner).to_have_css("animation-name", "none")
    catalogue(request)
    expect(checking).to_have_count(0)
    page.emulate_media(reduced_motion="no-preference")
    drawer.get_by_role("button", name="Back to Properties").click()
    expect(name).to_have_value("Local edit")
    properties.get_by_role("button", name="Close properties").click()
    update.click()
    choices = drawer.get_by_role("radio")
    expect(choices.first).to_be_checked()
    assert reads == ["refresh=auto", "refresh=auto"]
    with page.expect_response("**/update/catalogue?refresh=true"):
        drawer.get_by_role("button", name="Refresh", exact=True).click()
    choices.first.press("ArrowDown")
    expect(choices.nth(1)).to_be_checked()
    expect(drawer.get_by_text("Build 21508432")).to_be_visible()
    expect(drawer.locator(".selection-check:visible")).to_have_count(1)
    expect(drawer.locator(".release-indicator.experimental")).to_have_count(1)
    content = drawer.locator(".update-content")
    assert content.evaluate("el => el.scrollWidth <= el.clientWidth")
    if width == 320:
        branches = drawer.get_by_role("radiogroup")
        before = branches.bounding_box()
        page.set_viewport_size({"width": width, "height": 360})
        assert content.evaluate("el => el.scrollHeight > el.clientHeight")
        after = branches.bounding_box()
        assert before is not None and after is not None
        assert (before["x"], before["width"]) == (after["x"], after["width"])
        page.set_viewport_size({"width": width, "height": 740})
    footer = drawer.locator(".save-bar")
    assert footer.evaluate("""bar => {
        const dialog = bar.closest('dialog');
        const bounds = bar.getBoundingClientRect();
        return bounds.left === dialog.getBoundingClientRect().left + dialog.clientLeft &&
            bounds.right === innerWidth;
    }""")
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-game-update-{width}.png")
    review = drawer.get_by_role("button", name="Review update")
    submit = drawer.get_by_role("button", name="Start update")
    warning = drawer.locator(".notification-stack article")
    assert page.request.post(f"{workspace_preview}/availability?offline=true").ok
    expect(warning).to_contain_text("Node erin will reconnect automatically.")
    _expect_toast_clear_of_bar(page, footer)
    expect(content).not_to_contain_text("Waiting to reconnect")
    expect(review).to_be_disabled()
    expect(drawer.get_by_text("Offline", exact=True)).to_be_visible()
    assert page.request.post(f"{workspace_preview}/availability?offline=false").ok
    expect(warning).to_have_count(0)
    expect(review).to_be_enabled()
    expect(choices.nth(1)).to_be_checked()
    drawer.get_by_text("Playtest", exact=True).click()
    review.click()
    expect(submit).to_be_disabled()
    password = drawer.get_by_label(re.compile("Beta password"))
    password.fill("example")
    expect(submit).to_be_enabled()
    drawer.get_by_role("button", name="Back", exact=True).click()
    expect(choices.nth(3)).to_be_checked()
    drawer.get_by_text("Custom branch", exact=True).click()
    custom = drawer.get_by_placeholder("Branch name")
    custom.fill("PUBLIC")
    expect(review).to_be_disabled()
    custom.fill("private-beta")
    review.click()
    expect(password).to_have_value("")
    expect(submit).to_be_disabled()
    drawer.get_by_role("button", name="Back", exact=True).click()
    drawer.get_by_text("Version 2.6", exact=True).click()
    review.click()
    expect(submit).to_be_disabled()
    drawer.get_by_role("checkbox").check()
    submit.click()
    with page.expect_response("**/update/catalogue?refresh=true"):
        drawer.get_by_role("button", name="Refresh releases").click()
    expect(choices.first).to_be_checked()
    assert commands[0].confirm_downgrade and commands[0].update_branch_id == "v2.6"
    assert commands[0].revision == info.revision
    drawer.get_by_role("button", name="Review update").click()
    submit.click()
    notifications = page.get_by_role("article", name="Notification")
    expect(notifications.get_by_text("Update succeeded.", exact=True)).to_be_visible()
    stack = page.get_by_role("region", name="Notifications", exact=True)
    expect(stack).to_have_css("width", f"{min(width, 420)}px")
    toast_bounds = stack.bounding_box()
    footer_bounds = footer.bounding_box()
    assert toast_bounds is not None and footer_bounds is not None
    assert toast_bounds["y"] + toast_bounds["height"] <= footer_bounds["y"]
    expect(drawer.get_by_role("button", name="View result")).to_have_count(0)
    expect(drawer.get_by_text("Hidden line")).to_have_count(0)
    if os.environ.get("YUKIBOT_WORKSPACE_SCREENSHOT"):
        page.screenshot(path=f"/tmp/yukibot-game-update-result-{width}.png", animations="disabled")
    with page.expect_response("**/update/catalogue?refresh=auto"):
        drawer.get_by_role("button", name="Releases", exact=True).click()
    drawer.get_by_text("Experimental", exact=True).click()
    drawer.get_by_role("button", name="Verify installed").click()
    drawer.get_by_role("button", name="Start verification").click()
    expect(drawer.get_by_text("Verify / repair in progress")).to_be_visible()
    assert commands[-1].update_branch_id == "public"
    assert reads[-1] == "refresh=false"
    assert page.request.post(f"{workspace_preview}/progress?running=true").ok
    expect(drawer.get_by_role("progressbar")).to_have_attribute("value", "42.5")
    drawer.get_by_role("button", name="Close view").click()
    expect(page.get_by_role("button", name="View progress")).to_be_visible()
    info = info.model_copy(update={"recovery_required": True})
    attempt = AppUpdateStatus(
        state=AppUpdateState.FAILED, operation_kind=AppUpdateOperationKind.VERIFY,
        summary="Private output", started_at_unix_ms=3000, finished_at_unix_ms=4000,
    )
    assert page.request.post(f"{workspace_preview}/progress?running=false").ok
    expect(notifications.get_by_text("Verify / repair failed.", exact=True)).to_have_count(1)
    expect(page.get_by_role("button", name="Open Update")).to_be_visible()
    expect(page.get_by_role("button", name="Start", exact=True)).to_be_disabled()
    # Delayed progress for the same attempt must not retire its result action.
    assert page.request.post(f"{workspace_preview}/progress?running=true").ok
    expect(page.get_by_role("button", name="View progress")).to_be_visible()
    assert page.request.post(f"{workspace_preview}/progress?running=false").ok
    expect(page.get_by_role("button", name="Open Update")).to_be_visible()
    expect(notifications.get_by_text("Verify / repair failed.", exact=True)).to_have_count(1)
    page.get_by_role("button", name="View result").click()
    expect(drawer.get_by_text("Verify / repair failed", exact=True)).to_be_visible()
    expect(drawer.get_by_text("Private output")).to_have_count(0)
    drawer.get_by_role("button", name="Done").click()
    update.click()
    expect(drawer.get_by_text("Last attempt")).to_be_visible()
    expect(notifications.get_by_text("Verify / repair failed.", exact=True)).to_have_count(0)
    drawer.get_by_role("button", name="Close game update").click()
    expect(page.get_by_role("button", name="Open Update")).to_be_visible()
    assert page.request.post(f"{workspace_preview}/availability?offline=true").ok
    expect(page.locator(".node.down")).to_be_visible()
    info = info.model_copy(update={"recovery_required": False})
    attempt = None
    assert page.request.post(f"{workspace_preview}/availability?offline=false").ok
    expect(page.locator(".node.down")).to_have_count(0)
    expect(page.get_by_role("button", name="Start", exact=True)).to_be_enabled()
    assert not errors


@pytest.mark.parametrize("width", [320, 1280])
def test_properties_edit_without_reloading_the_workspace(
    workspace_preview: str,
    page: Page,
    width: int,
) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 740})
    page.goto(f"{workspace_preview}/?tab=console")
    draft = page.get_by_label("Command", exact=True)
    draft.fill("Pending update")
    page.get_by_role("button", name="Properties", exact=True).click()
    drawer = page.get_by_role("dialog", name="Properties", exact=True)
    name = drawer.get_by_label("Friendly name", exact=True)
    expect(name).to_have_value("Example server")
    expect(drawer.get_by_text("Steam updates", exact=True)).to_have_count(0)
    expect(drawer.get_by_label("Target branch")).to_have_count(0)
    assert drawer.evaluate(
        "el => el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().left >= 0"
    )
    assert drawer.locator(".save-bar").evaluate("el => el.clientHeight < 60")
    page.screenshot(path=f"/tmp/yukibot-properties-{width}.png")
    cpu = drawer.get_by_label("Startup CPU", exact=True)
    ram = drawer.get_by_label("Startup RAM", exact=True)
    link = drawer.get_by_role("button", name="Link startup CPU to running CPU")
    expect(cpu).to_have_value("3")
    expect(ram).not_to_be_editable()
    link.click()
    expect(link).to_have_attribute("aria-pressed", "true")
    drawer.get_by_label("Running CPU", exact=True).fill("9")
    expect(cpu).to_have_value("9")
    link.click()
    expect(cpu).to_have_value("3")
    expect(ram).to_have_value("6")
    drawer.get_by_role("button", name="Select all").click()
    expect(drawer.get_by_text("5 of 5")).to_be_visible()
    drawer.get_by_role("button", name="Clear all").click()
    expect(drawer.get_by_text("0 of 5")).to_be_visible()
    drawer.get_by_role("button", name="Discard").click()
    expect(drawer.get_by_text("4 of 5")).to_be_visible()
    name.fill("Edited server")
    if width >= 800:
        page.mouse.click(4, 100)
        expect(name).to_have_value("Edited server")
    drawer.get_by_label("Shared notes").fill("Temporary")
    drawer.get_by_role("button", name="2 unsaved").click()
    drawer.get_by_role("button", name="Undo Shared notes").click()
    expect(drawer.get_by_label("Shared notes")).to_have_value("")
    drawer.get_by_role("button", name="Save", exact=True).click()
    expect(drawer.get_by_role("button", name="Saved", exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    expect(
        page.get_by_role("heading", name="Edited server", exact=True)
    ).to_be_visible()
    expect(draft).to_have_value("Pending update")


def test_startup_zero_is_independent_until_linked_or_cleared(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?tab=properties")
    drawer = page.get_by_role("dialog", name="Properties", exact=True)
    cpu = drawer.get_by_label("Startup CPU", exact=True)
    ram = drawer.get_by_label("Startup RAM", exact=True)
    cpu_link = drawer.get_by_role("button", name="Link startup CPU to running CPU")
    ram_link = drawer.get_by_role("button", name="Link startup RAM to running RAM")
    for invalid in ("1e-999", "9007199254740993"):
        cpu.fill(invalid)
        cpu.press("Tab")
        expect(cpu).to_be_editable()
        assert not cpu.evaluate("input => input.checkValidity()")
    cpu.fill("0")
    ram_link.click()
    ram.fill("0")
    drawer.get_by_role("button", name="Save", exact=True).click()
    expect(drawer.get_by_role("button", name="Saved", exact=True)).to_be_visible()

    drawer.get_by_label("Running CPU", exact=True).fill("7")
    drawer.get_by_label("Running RAM", exact=True).fill("9")
    for field in (cpu, ram):
        expect(field).to_be_editable()
        expect(field).to_have_value("0")
    cpu_link.click()
    expect(cpu).to_have_value("7")
    cpu_link.click()
    expect(cpu).to_have_value("0")
    cpu_link.click()
    ram.clear()
    ram.press("Tab")
    expect(ram).to_have_value("9")
    for field in (cpu, ram):
        expect(field).not_to_be_editable()
    expect(cpu).to_have_value("7")
    expect(ram).to_have_value("9")


def test_clear_then_click_link_keeps_startup_linked(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?tab=properties")
    drawer = page.get_by_role("dialog", name="Properties", exact=True)
    cpu = drawer.get_by_label("Startup CPU", exact=True)
    cpu.clear()
    drawer.get_by_role("button", name="Link startup CPU to running CPU").click()
    expect(cpu).not_to_be_editable()
    drawer.get_by_label("Running CPU", exact=True).fill("7")
    expect(cpu).to_have_value("7")


def test_runtime_change_during_properties_load_blocks_migration(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    def start_before_reply(route: Route) -> None:
        stopped = route.fetch()
        assert page.request.post(f"{workspace_preview}/running").ok
        expect(page.get_by_role("button", name="Live activity")).to_contain_text("Day 42")
        route.fulfill(response=stopped)

    properties = "**/api/workspace/*/*/properties"
    page.route(properties, start_before_reply, times=1)
    page.goto(workspace_preview)
    with page.expect_response(properties):
        page.get_by_role("button", name="Properties", exact=True).click()
    page.get_by_role("button", name="Instance actions").click()
    expect(page.get_by_role("button", name="Migrate player profiles")).to_be_disabled()


def test_saved_points_survive_runtime_updates_and_activity_can_return(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?tab=properties")
    drawer = page.get_by_role("dialog", name="Properties", exact=True)
    drawer.get_by_label("Running RAM", exact=True).fill("12")
    drawer.get_by_text("Game time", exact=True).click()
    drawer.get_by_role("button", name="Save", exact=True).click()
    expect(drawer.get_by_role("button", name="Saved", exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    # The next node event reports Game time enabled again.
    assert page.request.post(f"{workspace_preview}/running").ok
    expect(page.get_by_role("button", name="Live activity")).to_contain_text("Day 42")
    expect(page.get_by_role("button", name="Resource points")).to_contain_text("12")


def test_properties_stale_draft_and_independent_actions(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    def reject_save(route: Route) -> None:
        if route.request.method == "PUT":
            route.fulfill(status=412, json={"detail": "Properties changed elsewhere."})
        else:
            route.continue_()

    page.route("**/api/workspace/*/*/properties", reject_save)
    page.goto(f"{workspace_preview}/?tab=console")
    page.get_by_role("button", name="Properties", exact=True).click()
    drawer = page.get_by_role("dialog", name="Properties", exact=True)
    field = drawer.get_by_label("Friendly name", exact=True)
    field.fill("Unsubmitted")
    drawer.get_by_role("button", name="Instance actions").click()
    drawer.get_by_role("button", name="Disable instance").click()
    expect(drawer.get_by_role("button", name="Enable instance")).to_be_visible()
    drawer.get_by_role("button", name="Delete instance").click()
    confirm = page.get_by_role("dialog", name="Delete Example server?")
    expect(confirm).to_be_visible()
    confirm.get_by_role("button", name="Cancel").click()
    expect(field).to_have_value("Unsubmitted")
    save = drawer.get_by_role("button", name="Save", exact=True)
    save.click()
    expect(error_toast(page)).to_contain_text("changed elsewhere")
    expect(save).to_be_disabled()
    expect(field).to_have_value("Unsubmitted")
    page.route(
        "**/api/workspace/*/*/properties",
        lambda route: route.fulfill(status=503, json={"detail": "Offline"}),
        times=1,
    )
    drawer.get_by_role("button", name="Discard & reload").click()
    expect(error_toast(page)).to_contain_text("Offline")
    expect(field).to_have_value("Unsubmitted")
    field.fill("Newer edits")
    page.route("**/api/workspace/*/*/console", lambda route: route.abort(), times=1)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    toast = page.locator(".notification-stack article").filter(has_text="Console")
    expect(toast).to_be_visible()
    _expect_toast_clear_of_bar(page, drawer.locator(".save-bar"))
    toast.get_by_role("button", name="Retry").click()
    expect(toast).to_have_count(0)
    expect(field).to_have_value("Newer edits")
    drawer.get_by_role("button", name="Discard & reload").click()
    expect(field).to_have_value("Example server")


def test_running_instance_blocks_migration_without_resetting_draft(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?tab=properties")
    field = page.get_by_label("Shared notes")
    field.fill("Unsubmitted")
    page.get_by_role("button", name="Instance actions").click()
    migrate = page.get_by_role("button", name="Migrate player profiles")
    expect(migrate).to_be_enabled()
    assert page.request.post(f"{workspace_preview}/running").ok
    expect(migrate).to_be_disabled()
    expect(field).to_have_value("Unsubmitted")


@pytest.mark.parametrize("width", [320, 1280])
def test_profile_migration_requires_fresh_review_and_conflict_consent(
    workspace_preview: str,
    page: Page,
    width: int,
) -> None:
    from playwright.sync_api import expect

    from apps._profile_models import ProfileMigrationExecution

    page.set_viewport_size({"width": width, "height": 740})
    page.goto(f"{workspace_preview}/?tab=properties")
    page.get_by_role("button", name="Instance actions").click()
    page.get_by_role("button", name="Migrate player profiles").click()
    wizard = page.get_by_role("dialog", name="Migrate player profiles")
    review = wizard.get_by_role("button", name="Review")
    execute = wizard.get_by_role("button", name="Migrate", exact=True)
    expect(wizard.get_by_label("Destination backend")).to_have_value("Steam")
    page.mouse.click(4, 100)
    expect(wizard).not_to_be_visible()
    page.get_by_role("button", name="Migrate player profiles").click()
    expect(
        wizard.get_by_role("checkbox", name="Switch server backend to Steam")
    ).to_be_checked()
    expect(execute).to_be_disabled()
    target = wizard.get_by_label("Steam ID64").first
    target.fill("invalid")
    page.mouse.click(4, 100)
    expect(target).to_have_value("invalid")
    review.click()
    expect(error_toast(page)).to_contain_text("Tester · World/Main")
    expect(execute).to_be_disabled()
    target.fill("76561198000000003")
    wizard.get_by_text("World/Main (configured save)", exact=True).click()
    expect(wizard.get_by_label("Steam ID64")).not_to_be_editable()
    wizard.get_by_text("World/Secondary", exact=True).click()
    expect(review).to_be_disabled()
    wizard.get_by_text("World/Main (configured save)", exact=True).click()
    expect(target).to_have_value("76561198000000003")
    review.click()
    replace = wizard.get_by_text("Replace existing profile (backed up)")
    expect(replace).to_be_in_viewport()
    expect(execute).to_be_disabled()
    assert wizard.evaluate("el => el.scrollWidth <= el.clientWidth")
    page.screenshot(path=f"/tmp/yukibot-migrate-{width}.png")
    replace.click()
    review.click()
    expect(execute).to_be_enabled()
    wizard.get_by_text("World/Main (configured save)", exact=True).click()
    wizard.get_by_text("World/Main (configured save)", exact=True).click()
    expect(execute).to_be_disabled()
    review.click()
    expect(execute).to_be_disabled()
    replace.click()
    review.click()
    expect(execute).to_be_enabled()
    assert page.request.post(f"{workspace_preview}/running").ok
    expect(wizard.get_by_role("alert")).to_contain_text("Stop the server")
    assert page.request.post(f"{workspace_preview}/running?running=false").ok
    expect(review).to_be_enabled()
    expect(execute).to_be_disabled()
    expect(replace).not_to_be_visible()
    expect(target).to_have_value("76561198000000003")
    target.fill("76561198000000004")
    expect(execute).to_be_disabled()
    expect(replace).not_to_be_visible()
    review.click()
    expect(execute).to_be_disabled()
    replace.click()
    review.click()
    expect(execute).to_be_enabled()
    with page.expect_request("**/profiles/migrate") as submitted:
        execute.click()
    payload = ProfileMigrationExecution.model_validate(submitted.value.post_data_json)
    assert payload.revision == "a" * 64
    assert payload.migration.profiles[0].replace_existing
    expect(wizard.get_by_text("/backups/example")).to_be_visible()
    expect(execute).to_have_count(0)


def test_properties_deep_link_opens_drawer_over_default_tab(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?tab=properties&dev_api=1")
    expect(page.get_by_label("Friendly name", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name=re.compile("^Artwork"))).to_have_attribute(
        "href", "/mod-web/nodes/erin/artwork/example",
    )
    page.get_by_label("Close properties").click()
    expect(page.get_by_role("tabpanel", name="Mods")).to_be_visible()
    expect(page).to_have_url(re.compile(r"[?&]tab=mods(?:&|$)"))
    assert "dev_api=1" in page.url


def test_admin_artwork_page_and_channel_edits(workspace_preview: str, page: Page, tmp_path: Path) -> None:
    from io import BytesIO
    from urllib.parse import urlsplit

    from PIL import Image
    from playwright.sync_api import expect

    import ykart
    from apps.factorio import Factorio
    from checks.storage_helpers import game, workspace
    from checks.workspace_helpers import raster, svg

    def admin(route: Route) -> None:
        response = route.fetch()
        route.fulfill(response=response, json={**response.json(), "properties": False, "updates": False})

    context = page.context
    context.route("**/api/workspace/*/*/config", admin)
    properties: list[str] = []
    page.on("request", lambda request: properties.append(request.url) if request.url.endswith("/properties") else None)
    page.goto(f"{workspace_preview}/?tab=properties")
    dialog = page.get_by_role("dialog", name="Properties")
    link = dialog.get_by_role("link", name=re.compile("^Artwork"))
    expect(link).to_be_visible()
    expect(dialog.get_by_label("Friendly name")).to_have_count(0)
    assert not properties
    with workspace(game(Factorio, tmp_path), max_bytes=ykart.MAX_PACKAGE_BYTES) as (node, *_):
        layers: list[str] = []

        def artwork(route: Route) -> None:
            request = route.request
            url = urlsplit(request.url)
            target = url.path.replace("/api/workspace/erin/", "/api/node/apps/")
            if "/layers/" in target:
                layers.append(target)
            response = node.request(
                request.method, target + "?" + url.query, content=request.post_data_buffer,
                headers={"content-type": request.headers.get("content-type", "")},
            )
            route.fulfill(status=response.status_code, content_type=response.headers["content-type"], body=response.content)

        context.route("**/api/workspace/*/*/artwork/**", artwork)
        with page.expect_popup() as opened:
            link.click()
        editor = opened.value
        expect(editor.get_by_role("heading", name="Example server")).to_be_visible()
        banner = editor.get_by_role("region", name="Banner")
        icon = editor.get_by_role("region", name="Icon")
        expect(icon.get_by_text("Default", exact=True)).to_be_visible()
        assert icon.locator(".preview").evaluate("el => el.clientWidth === el.clientHeight && el.clientWidth > 0")
        oversized = tmp_path / "large.ykart"
        with oversized.open("wb") as file:
            file.truncate(ykart.MAX_PACKAGE_BYTES + 1)
        banner.get_by_label("Choose banner").set_input_files(oversized)
        expect(banner.get_by_role("alert")).to_contain_text("upload limit")
        expect(editor.get_by_role("dialog")).to_have_count(0)

        def overlay(x: int, colour: str) -> bytes:
            return svg(
                f'<defs><linearGradient id="paint"><stop stop-color="{colour}"/></linearGradient></defs>'
                f'<rect x="{x}" width="400" height="256" fill="url(#paint)" data-yk-channel="lights"/>'
            )

        source = "https://example.invalid/artwork"
        document = ykart.Manifest(
            version=1, width=1280, height=256, author="Canvas artist", source_url=source,
            layers=(
                ykart.Layer(source="layers/base.webp", attribution=ykart.Attribution(author="Layer artist")),
                ykart.Layer(source="layers/static.svg", channel="lights"),
                ykart.Layer(source="layers/left.svg"), ykart.Layer(source="layers/middle.svg"),
            ),
        )
        package = ykart.pack(document, (raster("WEBP"), svg(""), overlay(0, "#f00"), overlay(400, "#0f0")))
        for panel, name, filename, data in (
            (banner, "banner", "banner.ykart", package), (icon, "icon", "icon.svg", svg("", "256 256")),
        ):
            panel.get_by_label(f"Choose {name}").set_input_files({"name": filename, "mimeType": "", "buffer": data})
            editor.get_by_role("button", name="Install", exact=True).click()
            expect(panel.get_by_text("Custom", exact=True)).to_be_visible()
            expect(panel.get_by_role("img", name=f"Current {name}")).to_be_visible()
        assert icon.get_by_alt_text("Current icon").evaluate("el => el.clientWidth === el.clientHeight")
        preview = banner.get_by_role("img", name="Current banner")
        expect(preview.locator(".layer > img")).to_have_count(2)
        with Image.open(BytesIO(preview.screenshot())) as pixels:
            row = pixels.height // 2
            assert pixels.getpixel((pixels.width // 6, row)) == (255, 0, 0)
            assert pixels.getpixel((pixels.width // 2, row)) == (0, 255, 0)
            base = pixels.getpixel((pixels.width * 5 // 6, row))
            assert isinstance(base, tuple) and base[0] < base[1] < base[2]
        banner.get_by_text("Credits", exact=True).click()
        expect(banner.get_by_text("By Canvas artist")).to_be_visible()
        expect(banner.get_by_text("By Layer artist")).to_be_visible()
        expect(banner.get_by_text(source)).to_be_visible()
        expect(banner.locator("details a")).to_have_count(0)
        banner.get_by_label("Choose banner").set_input_files(
            {"name": "wrong-size.svg", "mimeType": "image/svg+xml", "buffer": svg(box="1920 1080")}
        )
        editor.get_by_role("button", name="Install", exact=True).click()
        expect(banner.get_by_role("alert")).to_contain_text("Received 1920 × 1080 px")
        expect(banner.get_by_role("img", name="Current banner")).to_be_visible()
        banner.get_by_role("button", name="Bind", exact=True).click()
        banner.get_by_label("Signal").select_option("occupied")
        banner.get_by_label("Off", exact=True).fill("0.25")
        banner.get_by_role("button", name="Save channels").click()
        expect(banner.get_by_text("Channels saved.")).to_be_visible()
        editor.set_viewport_size({"width": 320, "height": 720})
        assert editor.evaluate("document.documentElement.scrollWidth <= innerWidth")
        banner.get_by_role("button", name="Unbind lights").click()
        banner.get_by_role("button", name="Clear bindings").click()
        expect(banner.get_by_text("Bindings cleared.")).to_be_visible()
        assert len(layers) == len(document.layers) + 1
        target = "/api/node/apps/example/artwork/banner"
        revision = node.get(target).json()["revision"]
        assert node.put(f"{target}/channels", json={
            "revision": revision, "bindings": [{"channel": "lights", "signal": "occupied"}],
        }).is_success
        banner.get_by_role("button", name="Bind", exact=True).click()
        banner.get_by_role("button", name="Save channels").click()
        expect(banner.get_by_role("alert")).to_contain_text("Artwork changed")
        banner.get_by_role("button", name="Discard & reload").click()
        expect(banner.get_by_label("Signal")).to_have_value("occupied")
        banner.get_by_role("button", name="Reset").click()
        editor.get_by_role("button", name="Restore default").click()
        expect(banner.get_by_text("Default", exact=True)).to_be_visible()
        expect(icon.get_by_text("Custom", exact=True)).to_be_visible()
        editor.close()


def test_artwork_manager_follows_replacements_without_discarding_edits(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    import ykart
    from apps._artwork import ArtworkBinding, ArtworkSignal, ArtworkSlot, ArtworkState
    from checks.workspace_helpers import svg

    sources = {ArtworkSlot.BANNER: svg(), ArtworkSlot.ICON: svg("", "256 256")}
    current = "none"
    reads: list[ArtworkSlot] = []
    previews: list[str] = []

    def serve(route: Route) -> None:
        url = route.request.url
        path, _, digest = url.partition("/layers/")
        slot = ArtworkSlot(path.rsplit("/", 1)[1])
        if digest:
            previews.append(url)
            route.fulfill(body=sources[slot], content_type="image/svg+xml")
            return
        reads.append(slot)
        canvas = ykart.from_svg(sources[slot]) if current != "none" else None
        image = ArtworkState(
            slot=slot, revision=current, identity=current if canvas else None,
            digests=canvas.digests if canvas else (), inline_svg_sources=canvas.inline_svg_sources if canvas else (),
            manifest=canvas.manifest if canvas else None,
            channels=canvas.channels if canvas else (),
            bindings=(ArtworkBinding(channel="lights", signal=ArtworkSignal.OCCUPIED),) if canvas and canvas.channels else (),
        )
        route.fulfill(json=image.model_dump(mode="json"))

    page.route("**/api/workspace/*/*/artwork/**", serve)
    page.goto(f"{workspace_preview}/mod-web/nodes/erin/artwork/example")
    banner = page.get_by_role("region", name="Banner")
    icon = page.get_by_role("region", name="Icon")
    expect(banner.get_by_text("Default", exact=True)).to_be_visible()
    expect(icon.get_by_text("Default", exact=True)).to_be_visible()
    current = "a" * 64
    # The metadata request sees newly saved bindings before the workspace stream does.
    with page.expect_response("**/banner/layers/*") as layer:
        assert page.request.post(f"{workspace_preview}/running?art=a&rebound=true").ok
    layer.value.finished()
    expect(icon.get_by_alt_text("Current icon")).to_be_visible()
    expect(banner.get_by_label("Signal")).to_have_value("occupied")
    off = banner.get_by_label("Off", exact=True)
    off.fill("0.3")
    lights = banner.locator('[data-yk-channel="lights"]')
    expect(lights).to_have_count(0)
    assert page.request.post(f"{workspace_preview}/running?art=a").ok
    expect(lights).to_have_css("opacity", "0")
    assert page.request.post(f"{workspace_preview}/running?art=a&lit=true").ok
    expect(lights).to_have_css("opacity", "1")
    expect(off).to_have_value("0.3")
    assert reads.count(ArtworkSlot.BANNER) == 2
    current = "none"
    assert page.request.post(f"{workspace_preview}/running").ok
    expect(icon.get_by_text("Default", exact=True)).to_be_visible()
    expect(banner.get_by_role("alert")).to_contain_text("Artwork changed")
    expect(off).to_have_value("0.3")
    expect(banner.get_by_role("button", name="Save channels")).to_be_disabled()
    banner.get_by_role("button", name="Discard & reload").click()
    expect(banner.get_by_text("Default", exact=True)).to_be_visible()
    assert reads.count(ArtworkSlot.BANNER) == 3
    assert len(previews) == 2


def test_workspace_caches_layers_and_swaps_complete_banners(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    import ykart
    from apps._artwork import ArtworkSlot, ArtworkState
    from checks.workspace_helpers import raster, svg

    base = raster("WEBP")
    document = ykart.Manifest(
        version=1, width=1280, height=256, focus=ykart.Focus(x=0.25, y=0.75),
        layers=(
            ykart.Layer(source="layers/base.webp", channel="lights", opacity=0.65),
            ykart.Layer(source="layers/top.svg"),
            ykart.Layer(source="layers/repeated.svg", opacity=0.5),
        ),
    )
    current = "a"
    requests: list[str] = []
    pending: list[Route] = []

    def image(route: Route) -> None:
        url = route.request.url
        requests.append(url)
        if "/icon/" in url:
            if current == "b":
                route.fulfill(status=409)
            else:
                route.fulfill(content_type="image/svg+xml", body=svg("", "256 256"))
        elif url.endswith("/banner"):
            state = ArtworkState(
                slot=ArtworkSlot.BANNER, revision=current * 64, identity=current * 64,
                digests=("d" * 64, current * 64, current * 64), manifest=document, channels=("lights",), bindings=(),
                inline_svg_sources=tuple(layer.source for layer in document.layers if layer.is_svg),
            )
            route.fulfill(json=state.model_dump(mode="json"))
        elif url.endswith("d" * 64):
            route.fulfill(content_type="image/webp", body=base)
        elif url.endswith("a" * 64):
            route.fulfill(content_type="image/svg+xml", body=svg())
        else:
            pending.append(route)

    page.route("**/api/workspace/*/*/artwork/**", image)
    page.goto(workspace_preview)
    hero = page.get_by_role("region", name="App status")
    icon = hero.locator(".app-icon img")
    expect(icon).to_be_visible()
    default = icon.get_attribute("src")
    assert default and not requests
    canvas = hero.locator(".override .canvas")
    layers = canvas.locator(".layer")
    lights = layers.nth(1).locator('[data-yk-channel="lights"]')
    assert page.request.post(f"{workspace_preview}/running?art=a").ok
    expect(icon).to_have_attribute("src", re.compile("/artwork/icon/layers/a+"))
    expect(layers).to_have_count(3)
    expect(layers.last).to_have_css("opacity", "0.5")
    expect(layers.first.locator("img")).to_have_js_property("naturalWidth", 1280)
    expect(lights).to_have_css("opacity", "0")
    expect(lights).to_have_css("transition-duration", "0.25s")
    assert canvas.evaluate("""el => {
        const box = el.getBoundingClientRect(), frame = el.parentElement.getBoundingClientRect();
        return Math.abs(box.width / box.height - 5) < 0.01 &&
          Math.abs(box.left - frame.left - (frame.width - box.width) * 0.25) < 1 &&
          Math.abs(box.top - frame.top - (frame.height - box.height) * 0.75) < 1;
    }""")
    assert page.request.post(f"{workspace_preview}/running?art=a&players=true&lit=true").ok
    expect(lights).to_have_css("opacity", "1")
    expect(layers.first).to_have_css("opacity", "1")
    expect(layers.last.locator('[data-yk-channel="lights"]')).to_have_css("opacity", "1")
    hero.evaluate("el => el.style.setProperty('--artwork-fade', '180ms')")
    expect(lights).to_have_css("transition-duration", "0.18s")
    page.emulate_media(reduced_motion="reduce")
    expect(lights).to_have_css("transition-duration", "0s")
    expect(layers.first).to_have_css("transition-duration", "0s")
    assert page.request.post(f"{workspace_preview}/running?art=a&rebound=true").ok
    expect(lights).to_have_css("opacity", "0.4")
    expect(layers.first).to_have_css("opacity", "0.65")
    assert len(requests) == 4
    current = "b"
    with page.expect_request("**/banner/layers/b*", timeout=5000):
        assert page.request.post(f"{workspace_preview}/running?art=b").ok
    expect(icon).to_have_attribute("src", default)
    assert page.request.post(f"{workspace_preview}/running?art=b&lit=true&players=true").ok
    expect(page.get_by_role("button", name="Live activity")).to_contain_text("1 / 8")
    expect(lights).to_have_css("opacity", "0.4")
    assert len(requests) == 7
    pending.pop().fulfill(content_type="image/svg+xml", body=svg().replace(b"0.4", b"0.2"))
    expect(lights).to_have_attribute("opacity", "0.2")
    expect(lights).to_have_css("opacity", "1")
    assert len(requests) == 7


def test_workspace_falls_back_on_invalid_layer_and_cancels_other_downloads(
    workspace_preview: str, page: Page,
) -> None:
    from playwright.sync_api import expect

    import ykart
    from apps._artwork import ArtworkSlot, ArtworkState
    from checks.workspace_helpers import svg

    layers = (ykart.Layer(source="layers/first.svg"), ykart.Layer(source="layers/second.svg"))
    state = ArtworkState(
        slot=ArtworkSlot.BANNER, revision="a" * 64, identity="a" * 64, digests=("b" * 64, "c" * 64),
        inline_svg_sources=tuple(layer.source for layer in layers),
        manifest=ykart.Manifest(version=1, width=1280, height=256, layers=layers), channels=("lights",), bindings=(),
    )
    pending: list[Route] = []

    def serve(route: Route) -> None:
        if route.request.url.endswith("/banner"):
            route.fulfill(json=state.model_dump(mode="json"))
        elif "/banner/layers/" in route.request.url:
            pending.append(route)
            if len(pending) == 2:
                pending[0].fulfill(content_type="image/svg+xml", body=svg('<rect onclick="alert(1)"/>'))
        else:
            route.fulfill(status=404)

    page.route("**/api/workspace/*/*/artwork/**", serve)
    page.goto(workspace_preview)
    hero = page.get_by_role("region", name="App status")
    expect(hero).to_be_visible()
    with page.expect_event("requestfailed", predicate=lambda request: "/banner/layers/" in request.url, timeout=5000):
        assert page.request.post(f"{workspace_preview}/running?art=a").ok
    page.wait_for_function("""() => getComputedStyle(document.querySelector('.hero'), '::before')
        .backgroundImage.includes('sevendays')""", timeout=5000)
    expect(hero.locator(".override .layer")).to_have_count(0)


def test_information_strip_reserves_spare_width_for_version(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    page.goto(workspace_preview)
    facts = page.get_by_role("group", name="Instance information")
    version = "Steam x86-64 build 12345678 (experimental)"
    value = facts.get_by_role("button", name="Game version").locator("b")
    expect(value).to_be_visible()
    assert page.request.post(
        f"{workspace_preview}/running", params={"version": version}
    ).ok
    expect(value).to_have_text(version)
    expect(facts.locator(".cell em")).to_have_text(["cpu", "ram", "Relay"])
    for width in (320, 390, 800, 801, 1120, 1680):
        page.set_viewport_size({"width": width, "height": 800})
        assert facts.evaluate("el => el.scrollWidth <= el.clientWidth")
        node, game, points, relay = cast(list[int], facts.get_by_role("button").evaluate_all(
            "buttons => buttons.map(b => b.clientWidth)"
        ))
        assert game > max(node, points, relay)
        assert (
            facts.get_by_role("button", name="Chat relay")
            .locator("b")
            .evaluate("el => el.scrollWidth <= el.clientWidth")
        )
        if width >= 1120:
            assert node <= facts.evaluate("el => el.clientWidth") * 0.11
            assert value.evaluate("el => el.scrollWidth <= el.clientWidth")
        facts.screenshot(path=f"/tmp/yukibot-info-{width}.png")
    page.set_viewport_size({"width": 320, "height": 800})
    value.click()
    expect(facts.get_by_role("group", name="Game version")).to_contain_text(version)


def test_workspace_header_follows_minecraft_loader(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from checks.workspace_helpers import raster

    custom = raster("PNG", (128, 128))
    attempts = 0

    def serve_icon(route: Route) -> None:
        nonlocal attempts
        if "/layers/b" in route.request.url:
            attempts += 1
            if attempts == 1:
                route.fulfill(status=404)
                return
        route.fulfill(content_type="image/png", body=custom)

    page.route("**/artwork/icon/layers/*", serve_icon)
    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=mods")
    hero = page.get_by_role("region", name="App status")
    icon = hero.locator(".app-icon img")
    game = hero.locator(".game")
    expect(game).to_have_text("Minecraft")
    default_icon = icon.get_attribute("src")
    assert default_icon and "/minecraft-" in default_icon

    def update(loader: MinecraftLoader, art: Literal["a", "b"] | None = None) -> None:
        params: dict[str, str | float | bool] = {"app_name": "minecraft", "minecraft_loader": loader.value}
        if art:
            params["art"] = art
        assert page.request.post(f"{workspace_preview}/running", params=params).ok

    update(MinecraftLoader.NEOFORGE)
    expect(game).to_have_text("Minecraft · NeoForge")
    expect(icon).to_have_attribute("src", re.compile(r"/neoforge-.*\.png$"))
    expect(icon).to_have_js_property("naturalWidth", 128)
    expect(hero.get_by_role("heading")).to_have_text("Example server")
    fits = "el => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight"
    for width in (1280, 390, 320):
        page.set_viewport_size({"width": width, "height": 800})
        assert game.evaluate(fits), width

    update(MinecraftLoader.NEOFORGE, "a")
    expect(icon).to_have_attribute("src", re.compile("/artwork/icon/layers/a+"))
    update(MinecraftLoader.FABRIC, "b")
    expect(game).to_have_text("Minecraft · Fabric")
    expect(icon).to_have_attribute("src", re.compile(r"/fabric-.*\.png$"))
    update(MinecraftLoader.LEGACY_FABRIC, "b")
    expect(game).to_have_text("Minecraft · Legacy Fabric")
    expect(icon).to_have_attribute("src", re.compile(r"/legacy_fabric-.*\.png$"))
    assert game.evaluate(fits)
    assert attempts == 1
    icon.dispatch_event("error")
    expect(hero.locator(".app-icon svg")).to_be_visible()
    page.evaluate("window.dispatchEvent(new Event('online'))")
    expect(icon).to_have_attribute("src", re.compile("/artwork/icon/layers/b+"))
    expect(icon).to_have_js_property("naturalWidth", 128)
    assert attempts == 2
    update(MinecraftLoader.VANILLA)
    expect(game).to_have_text("Minecraft")
    expect(icon).to_have_attribute("src", default_icon)


def _use_undead_legacy(page: Page) -> None:
    def undead_legacy(route: Route) -> None:
        response = route.fetch()
        route.fulfill(
            response=response,
            json={
                **response.json(),
                "install_profile": "undead_legacy",
                "game": "Undead Legacy",
                "title": "7 Days to Undead Legacy · Melbourne",
            },
        )

    page.route("**/api/workspace/*/*/config", undead_legacy)


def test_undead_legacy_strip_keeps_base_version_in_details(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    _use_undead_legacy(page)
    page.goto(workspace_preview)
    version = page.get_by_role("button", name="Game version")
    expect(version).to_be_visible()
    full_version = "UL 2.7.40 · Game 2.6:14"
    assert page.request.post(
        f"{workspace_preview}/running", params={"version": full_version}
    ).ok
    expect(version.locator("b")).to_have_text("UL 2.7.40")
    details = page.get_by_role("group", name="Game version", exact=True)
    version.hover()
    expect(page.get_by_role("tooltip")).to_have_text("Game version")
    expect(details).not_to_be_visible()
    version.click()
    expect(details).to_contain_text(full_version)
    expect(details).to_contain_text("Server startup")
    expect(page.get_by_role("tooltip")).not_to_be_visible()
    expect(details).to_be_in_viewport(ratio=1)
    assert details.evaluate("""panel => {
        const size = getComputedStyle(panel).fontSize;
        return [...panel.querySelectorAll('h3, dt, dd')].every(el => getComputedStyle(el).fontSize === size)
            && panel.scrollWidth <= panel.clientWidth;
    }""")


_WORKSPACE_STRIP_HEIGHT = 10


def test_workspace_colour_strip_follows_runtime(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(workspace_preview)
    strip = page.locator(".app-state-strip")
    pattern = strip.locator(".pattern")
    expect(strip).to_have_attribute("data-state", "stopped")

    def animations() -> int:
        return cast(int, strip.evaluate("el => el.getAnimations({subtree: true}).length"))

    def check_offline() -> None:
        tracks = strip.locator(".flow")
        track_count = tracks.count()
        assert page.request.post(f"{workspace_preview}/availability?offline=true").ok
        assert_strip_stale(strip)
        expect(tracks).to_have_count(track_count)
        assert page.request.post(f"{workspace_preview}/availability?offline=false").ok
        expect(strip).not_to_have_class(re.compile(r"\bstale\b"))

    assert animations() == 0
    check_offline()
    expect(pattern).to_have_css("opacity", "0.6")
    for transition, directions in (("starting", [-1, 1]), ("stopping", [1, -1])):
        assert page.request.post(f"{workspace_preview}/running?transition={transition}").ok
        expect(strip).to_have_attribute("data-state", transition)
        assert animations() == 2
        assert pattern.evaluate("""el => [...el.children].every(half =>
            half.getBoundingClientRect().width === el.getBoundingClientRect().width / 2)""")
        assert strip_directions(strip) == directions
        check_offline()
        page.emulate_media(reduced_motion="reduce")
        assert animations() == 0
        expect(strip.locator(".flow")).to_have_count(2)
        page.emulate_media(reduced_motion="no-preference")

    assert page.request.post(f"{workspace_preview}/running").ok
    expect(strip).to_have_attribute("data-state", "running")
    assert_strip_pulses(strip)
    check_offline()
    assert_strip_pulses(strip)
    page.emulate_media(reduced_motion="reduce")
    assert animations() == 0
    assert pattern.evaluate("""el => {
        const centre = getComputedStyle(el, '::after');
        return centre.backgroundImage.includes('linear-gradient') && centre.opacity === '0.5';
    }""")


def test_workspace_strip_dims_without_disabling_controls_on_app_stream_loss(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    page.goto(workspace_preview)
    strip = page.locator(".app-state-strip")
    power = page.locator(".controls .power")
    for state, action in (("stopped", "Start"), ("running", "Stop")):
        expect(strip).to_have_attribute("data-state", state)
        assert page.request.post(f"{workspace_preview}/runtime-disconnect").ok
        assert_strip_stale(strip)
        expect(strip).to_have_attribute("data-state", state)
        expect(page.locator(".node.down")).to_have_count(0)
        expect(power).to_have_text(action)
        expect(power).to_be_enabled()
        assert page.request.post(f"{workspace_preview}/running").ok
        expect(strip).not_to_have_class(re.compile(r"\bstale\b"))
        assert_strip_pulses(strip)


def test_mobile_header_keeps_the_strip_pinned_and_status_clear_during_partial_scroll(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    _use_undead_legacy(page)
    page.set_viewport_size({"width": 420, "height": 800})
    page.goto(f"{workspace_preview}/?mode=auto")
    hero = page.get_by_role("region", name="App status")
    expect(hero).to_be_visible()
    heading = hero.get_by_role("heading")
    title = heading.inner_text()
    assert heading.evaluate("el => el.scrollWidth > el.clientWidth")
    heading.hover()
    expect(page.get_by_role("tooltip")).to_have_text(title)
    page.keyboard.press("Escape")
    page.get_by_role("tabpanel").evaluate("el => el.style.minHeight = '1600px'")
    assert page.request.post(f"{workspace_preview}/running").ok
    expect(page.get_by_role("button", name="Live activity")).to_be_visible()
    page.emulate_media(reduced_motion="reduce")
    for offset in (24, 48):
        hero.evaluate(
            "(el, offset) => window.scrollBy(0, el.getBoundingClientRect().top + offset)",
            offset,
        )
        expect(hero).to_have_css("--progress", "1")
        page.wait_for_function("""() => {
            const hero = document.querySelector('[data-pinned-header]');
            const edge = hero.querySelector('.app-state-strip').getBoundingClientRect();
            return Math.abs(edge.top) < 1
                && hero.querySelector('[role="status"]').getBoundingClientRect().top >= edge.bottom;
        }""")
    page.emulate_media(reduced_motion="no-preference")
    expect(hero).not_to_have_css("--progress", "1")
    assert hero.evaluate("""el => {
        const title = el.querySelector('h2').getBoundingClientRect();
        const status = el.querySelector('[role="status"]').getBoundingClientRect();
        return title.right <= status.left;
    }"""), "A long title must not slide underneath the status badge"


def test_workspace_header_mode_follows_settings_after_reconnect(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    page.goto(workspace_preview)
    hero = page.get_by_role("region", name="App status")
    expect(hero).to_be_visible()
    page.get_by_role("tabpanel").evaluate("el => el.style.minHeight = '1600px'")
    page.evaluate("window.scrollTo(0, 600)")
    expect(hero).to_have_css("--progress", "1")
    for mode, progress in (("library", "0"), ("compact", "1"), ("auto", "1")):
        assert page.request.get(f"{workspace_preview}/?mode={mode}").ok
        with page.expect_response("**/api/workspace/*/*/config"):
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(hero).to_have_css("--progress", progress)
    page.evaluate("window.scrollTo(0, 0)")
    expect(hero).to_have_css("--progress", "0")


def test_desktop_header_follows_workspace_width_and_clamps_on_resize(
    workspace_preview: str, page: Page
) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": 1920, "height": 900})
    page.goto(f"{workspace_preview}/?mode=auto")
    hero = page.get_by_role("region", name="App status")
    expect(hero).to_be_visible()
    page.get_by_role("tabpanel").evaluate("el => el.style.minHeight = '1600px'")
    # Exercise both clamps independently of the shell's default width limit.
    for width, height in ((1000, 176), (1280, 205), (1750, 260)):
        page.locator(".app-shell").evaluate(
            "(el, width) => el.style.setProperty('--layout-max', width + 'px')", width
        )
        expect(hero).to_have_css("width", f"{width}px")
        expect(hero).to_have_css("height", f"{height + _WORKSPACE_STRIP_HEIGHT}px")
        page.evaluate("window.scrollTo(0, 600)")
        expect(hero).to_have_css("--progress", "1")
        assert hero.locator(".app-state-strip").evaluate("el => el.getBoundingClientRect().top") == pytest.approx(0, abs=1)
        assert hero.evaluate("el => el.getBoundingClientRect().bottom") == pytest.approx(70 + _WORKSPACE_STRIP_HEIGHT, abs=1)
        page.evaluate("window.scrollTo(0, 0)")
        expect(hero).to_have_css("--progress", "0")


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
    tabs = page.get_by_role("tablist", name="App sections")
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
    expect(page.get_by_role("button", name="Live activity")).to_contain_text("0 / 8")
    original_url = page.url
    for title, detail in (
        ("Node details", "example.test:26900"),
        ("Game version", "1.0"),
        ("Chat relay", "Supported"),
        ("Resource points", "Startup"),
    ):
        trigger = page.get_by_role("button", name=title)
        divider = trigger.evaluate("el => getComputedStyle(el).borderRightColor")
        trigger.hover()
        expect(trigger).to_have_css("border-right-color", divider)
        trigger.click()
        panel = page.get_by_role("group", name=title, exact=True)
        expect(panel).to_be_visible()
        expect(panel).to_contain_text(detail)
        expect(panel.get_by_text("App status", exact=True)).to_have_count(0)
        if title == "Chat relay":
            expect(panel.locator("dd svg")).to_have_count(2)
            assert panel.locator("dt").evaluate_all("""labels => labels.every(label =>
                label.clientHeight <= Math.ceil(parseFloat(getComputedStyle(label).lineHeight)))""")
        expect(facts.locator(":popover-open")).to_have_count(1)
    assert page.url == original_url

    edge = _WORKSPACE_STRIP_HEIGHT
    strip = hero.locator(".app-state-strip")
    expect(strip).to_have_css("height", f"{edge}px")
    assert strip.evaluate("el => el.offsetWidth === el.parentElement.offsetWidth && el.offsetTop === 0")
    controls = page.locator(".app-workspace > .controls")
    assert_connected(page.locator(".site-header"), hero, facts, controls, tabs, page.get_by_role("tabpanel"), stacked=True)
    assert controls.evaluate("""row => {
        const bounds = row.getBoundingClientRect();
        return [...row.children].every(button => {
            const box = button.getBoundingClientRect();
            return box.top > bounds.top && box.bottom < bounds.bottom &&
                box.left > bounds.left && box.right < bounds.right;
        });
    }""")
    short_height = (74 if width <= 700 else 70) + edge
    bounds = hero.bounding_box()
    assert bounds
    full_height = (158 if width <= 700 else round(bounds["width"] / 6.25)) + edge
    assert bounds["height"] == (short_height if mode == "compact" else full_height)
    page.get_by_role("tabpanel").evaluate("el => el.style.minHeight = '1600px'")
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
        expect(strip).to_be_in_viewport(ratio=1)
        expect(page.get_by_role("heading", name="Example server")).to_be_in_viewport()
        expect(page.get_by_role("button", name="Live activity")).to_be_in_viewport()
    page.evaluate("window.scrollTo(0,0)")
    expect(facts).to_be_in_viewport()
    if mode == "auto":
        expect(page.get_by_role("button", name="Copy join address")).to_be_visible()


def _all_settings(page: Page) -> Locator:
    editor = page.get_by_role("tabpanel", name="Settings")
    editor.get_by_label("Rows per page").select_option("all")
    return editor


def test_settings_load_only_the_requested_editor(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    scripts: list[str] = []
    page.on("request", lambda request: scripts.append(request.url) if request.url.endswith(".js") else None)
    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=settings&search=abundance")
    editor = page.get_by_role("tabpanel", name="Settings")
    exact = editor.get_by_label("Loot Abundance numeric value")
    exact.fill("75")
    assert not any("/assets/SpawnPools-" in url or "/assets/StructuredInput-" in url for url in scripts)
    open_pools = editor.get_by_role("button", name="Edit spawn rules")
    script = "**/assets/SpawnPools-*.js"
    pending = _hold_request(page, script, open_pools.click)
    expect(editor.locator(".nested").get_by_role("status")).to_contain_text("Loading")
    editor.get_by_role("button", name="All settings").click()
    with page.expect_response(script):
        pending.continue_()
    expect(editor.locator(".nested")).to_have_count(0)
    open_pools.click()
    expect(editor.get_by_role("button", name="Rule matrix")).to_be_visible()
    expect(exact).to_have_count(0)
    editor.get_by_role("button", name="All settings").click()
    expect(exact).to_have_value("75")
    assert sum("/assets/SpawnPools-" in url for url in scripts) == 1
    assert not any("/assets/StructuredInput-" in url for url in scripts)


def _settings_from_sample(page: Page, key: str, fields: Callable[[AppSetting], tuple[AppSetting, ...]]) -> None:
    """Derive a settings response from the preview's real adapter metadata."""
    from web_api.workspace_shell import AppSettings

    def respond(route: Route) -> None:
        response = route.fetch()
        listing = AppSettings.model_validate_json(response.body())
        sample = next(field for field in listing.settings if field.key == key)
        data = listing.model_copy(update={"settings": fields(sample)})
        route.fulfill(response=response, body=data.model_dump_json())

    page.route("**/settings", respond, times=1)


def _masked_settings(password: AppSetting) -> tuple[AppSetting, ...]:
    return (
        password.model_copy(update={"key": "username", "label": "Factorio Username", "is_sensitive": False}),
        password,
        password.model_copy(update={"key": "token", "label": "Token", "can_reveal_hidden_text": False}),
    )


@pytest.mark.parametrize("style, layers", [("single_stroke", 1), ("spliced_type", 2)])
def test_settings_mask_uses_account_style_on_mobile(
    workspace_preview: str, page: Page, style: str, layers: int,
) -> None:
    from playwright.sync_api import expect

    _settings_from_sample(page, "password", _masked_settings)
    page.set_viewport_size({"width": 320, "height": 800})
    page.emulate_media(reduced_motion="reduce")
    page.goto(f"{workspace_preview}/?app_name=editable&tab=settings&hidden_value_style={style}")
    mask = page.locator('[data-setting="username"] .mask')
    expect(mask.locator(".digits > g")).to_have_count(8)
    expect(mask.locator(".digits text")).to_have_count(8 * layers)
    expect(mask.locator(".beam")).to_have_count(0)
    expect(page.locator('[data-setting="password"] .current')).to_have_text("REDACTED")


def test_settings_mask_reveals_only_on_request(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    _settings_from_sample(page, "password", _masked_settings)
    requests: list[str] = []
    page.on("request", lambda request: requests.append(request.url) if request.url.endswith("/settings/reveal") else None)
    page.goto(f"{workspace_preview}/?app_name=editable&tab=settings")
    editor = page.get_by_role("tabpanel", name="Settings")
    username = editor.locator('[data-setting="username"]')
    password = editor.locator('[data-setting="password"]')
    secret = editor.get_by_text("sample-secret", exact=True)
    expect(username.locator("input")).to_have_attribute("placeholder", "Hidden")
    expect(password.locator("input")).to_have_attribute("placeholder", "Secret")
    expect(editor.locator('[data-setting="token"] .mask')).to_be_disabled()
    expect(password.locator(".current")).to_have_text("REDACTED")
    expect(username.locator(".current path")).to_have_count(8)
    button = password.locator(".mask")
    button.hover()
    expect(button.locator(".beam")).to_be_attached()
    button.focus()
    expect(secret).to_have_count(0)
    assert not requests
    button.press("Enter")
    expect(secret).to_be_visible()
    expect(password.locator(".entry")).to_have_attribute("aria-expanded", "false")
    expect(password.locator("input")).to_have_value("")
    button.press("Escape")
    expect(secret).to_have_count(0)
    page.emulate_media(reduced_motion="reduce")
    expect(editor.locator(".beam")).to_have_count(0)
    button.click()
    expect(secret).to_be_visible()
    expect(secret).to_have_count(0, timeout=6500)
    assert len(requests) == 2


def test_settings_mask_ignores_late_reveals_and_wraps_tokens(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": 320, "height": 800})
    page.goto(f"{workspace_preview}/?app_name=editable&tab=settings&search=password")
    row = page.locator('[data-setting="password"]')
    button = row.locator(".mask")
    endpoint = "**/settings/reveal"
    pending = _hold_request(page, endpoint, button.click)
    expect(button).to_contain_text("Loading")
    button.press("Escape")
    pending.fulfill(json="late-reply")
    expect(button).to_have_attribute("aria-pressed", "false")
    token = "abcdefgh1234" * 8
    page.route(endpoint, lambda route: route.fulfill(json=token), times=1)
    button.click()
    expect(button.locator("code")).to_have_text(token)
    assert button.evaluate("button => button.scrollWidth <= button.clientWidth")
    row.locator("input").focus()
    expect(row.get_by_text(token)).to_have_count(0)
    expect(row.get_by_text("late-reply")).to_have_count(0)


@pytest.mark.parametrize("status", [401, 412])
def test_settings_mask_offers_recovery_without_losing_edits(
    workspace_preview: str, page: Page, status: int,
) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?app_name=editable&tab=settings&search=password")
    row = page.locator('[data-setting="password"]')
    draft = row.locator("input")
    mask = row.locator(".mask")
    draft.fill("local-draft")
    page.route("**/settings/reveal", lambda route: route.fulfill(status=status, json={"detail": "private-error"}), times=1)
    mask.click()
    expect(mask).to_have_attribute("aria-pressed", "false")
    expect(draft).to_have_value("local-draft")
    if status == 401:
        expect(page.get_by_role("link", name="Sign in", exact=True)).to_have_attribute("target", "_blank")
    else:
        expect(page.get_by_role("button", name="Save", exact=True)).to_be_disabled()
        expect(mask).to_be_disabled()
        page.get_by_role("button", name="Discard & load latest").click()
        expect(draft).to_have_value("")
    expect(page.get_by_text("private-error")).to_have_count(0)
    mask.click()
    expect(mask.locator("code")).to_have_text("sample-secret")


def test_settings_mask_rejects_malformed_replies(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?app_name=editable&tab=settings&search=password")
    mask = page.locator('[data-setting="password"] .mask')
    for body in ('["private-value"]', 'private-value'):
        page.route("**/settings/reveal", lambda route: route.fulfill(body=body, content_type="application/json"), times=1)
        mask.click()
        expect(mask.locator(".failed")).to_have_text("Unable to reveal the saved value.")
        expect(mask.locator("code")).to_have_count(0)
        mask.press("Escape")


def test_settings_read_only_picker_renders_only_the_selected_option(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    def read_only(level: AppSetting) -> tuple[AppSetting, ...]:
        assert len(level.choices) > 1
        return (level.model_copy(update={"can_edit": False, "default_input_value": None}),)

    _settings_from_sample(page, "level", read_only)
    page.goto(f"{workspace_preview}/?app_name=editable&tab=settings")
    picker = page.get_by_role("combobox", name="Map Selection")
    expect(picker).to_be_disabled()
    expect(picker).to_have_value("level-0")
    expect(picker.locator("option")).to_have_text(["Map 0"])


@pytest.mark.parametrize("width", [390, 1280])
def test_settings_offscreen_edit_and_review(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    count = 300

    def large_list(sample: AppSetting) -> tuple[AppSetting, ...]:
        return tuple(
            sample.model_copy(update={"key": f"xp{i}", "label": f"Maximum experience earned per player at level {i}"})
            for i in range(count)
        )

    page.set_viewport_size({"width": width, "height": 800})
    _settings_from_sample(page, "xp", large_list)
    page.goto(f"{workspace_preview}/?app_name=editable&tab=settings&rows=all")
    editor = page.get_by_role("tabpanel", name="Settings")
    rows = editor.locator("[data-setting]")
    expect(rows).to_have_count(count)
    last = editor.locator(f'[data-setting="xp{count - 1}"]').get_by_role("textbox")
    last.focus()
    expect(last).to_be_in_viewport()
    last.fill("invalid")
    search = editor.get_by_label("Search settings")
    search.fill("xp0")
    expect(rows).to_have_count(1)
    editor.get_by_role("button", name="Review invalid settings").click()
    expect(last).to_be_focused()
    expect(last).to_be_in_viewport(ratio=1)
    expect(last).to_have_value("invalid")
    last.fill("125")
    expect(editor.get_by_role("button", name="Save", exact=True)).to_be_enabled()
    editor.get_by_role("button", name="Review changes").click()
    expect(rows).to_have_count(1)
    expect(last).to_have_value("125")


def test_settings_page_size_override_is_local_to_the_workspace(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=settings&rows=16")
    editor = page.get_by_role("tabpanel", name="Settings")
    size = editor.get_by_label("Rows per page")
    rows = editor.locator("[data-setting]")
    expect(size).to_have_value("16")
    expect(rows).to_have_count(16)
    size.select_option("all")
    expect(editor.get_by_role("button", name="Next page")).to_have_count(0)
    with page.expect_response("**/api/workspace/*/*/config"):
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(size).to_have_value("all")
    page.reload()
    expect(size).to_have_value("16")
    expect(rows).to_have_count(16)


def test_settings_toolbar_keeps_filters_together_at_tablet_width(workspace_preview: str, page: Page) -> None:
    page.set_viewport_size({"width": 900, "height": 900})
    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=settings")
    toolbar = page.get_by_role("tabpanel", name="Settings").locator(".toolbar")
    source = toolbar.get_by_label("Source", exact=True)
    source.wait_for()
    assert_connected(toolbar.locator(".search"), toolbar.get_by_role("button", name="Reload"), divider=1)
    group = toolbar.get_by_label("Settings group")
    filters = toolbar.get_by_label("Filter settings"), toolbar.get_by_label("Order")
    assert_connected(source, group, *filters, divider=1)
    source.select_option(label="Bag Timers")
    assert_connected(source, *filters, divider=1)


def _slider_grips(track: Locator, count: Literal[1, 2]) -> Locator:
    from playwright.sync_api import expect

    grips = track.locator(".grip")
    expect(grips).to_have_count(count)
    for grip in grips.all():
        expect(grip).to_have_css("height", "17px")
        expect(grip).to_have_css("scale", "1 -1")
    return grips


@pytest.mark.parametrize(
    ("width", "touch", "control_height", "row_height"),
    [(320, True, 44, 88), (680, False, 44, 88), (690, False, 36, 36), (1024, True, 44, 44)],
)
def test_settings_align_single_line_controls(
    workspace_preview: str, browser: Browser, width: int, touch: bool, control_height: int, row_height: int,
) -> None:
    from playwright.sync_api import expect

    with browser.new_page(has_touch=touch, viewport={"width": width, "height": 900}) as page:
        page.goto(f"{workspace_preview}/?app_name=editable&tab=settings&rows=all")
        editor = page.get_by_role("tabpanel", name="Settings")
        xp = editor.locator('[data-setting="xp"]')
        track = xp.locator(".track")
        caption = track.locator(".value-caption")
        expect(caption).to_have_text("Normal")
        rows = editor.locator("[data-setting] > .line:not(:has(textarea))")
        assert rows.evaluate_all("""(rows, height) => rows.filter(row =>
            row.offsetHeight !== height || row.scrollWidth > row.clientWidth
        ).map(row => row.parentElement.dataset.setting)""", row_height) == []
        for control in (
            xp.locator(".entry"),
            editor.get_by_label("Server Name", exact=True),
            editor.locator(".latch").first,
        ):
            expect(control).to_have_css("height", f"{control_height}px")
        expect(editor.locator(".toggle-rail").first).to_have_css("height", "10px")
        assert editor.locator(".line:has(textarea)").evaluate("(row, height) => row.offsetHeight > height", row_height)

        exact = xp.get_by_role("textbox")
        assert_connected(track, exact)
        grip = _slider_grips(track, 1)
        expect(grip).to_have_css("width", "36px")
        assert track.evaluate("""track => {
            const fade = getComputedStyle(track, '::before');
            const label = track.querySelector('.value-caption').getBoundingClientRect();
            const grip = track.querySelector('.grip').getBoundingClientRect();
            return fade.opacity === '0.3' && fade.backgroundImage.includes('75%') &&
                fade.maskImage.includes('linear-gradient') && parseFloat(fade.marginRight) === -grip.width &&
                label.bottom <= grip.top && Math.abs(label.x + label.width / 2 - grip.x - grip.width / 2) < 1;
        }""")
        exact.fill("invalid")
        expect(xp.get_by_role("alert")).to_be_visible()
        expect(caption).to_be_empty()
        expect(grip).to_have_count(0)
        expect(xp.locator(".line")).to_have_css("height", f"{row_height}px")


def test_settings_duration_range_shares_the_track_with_both_captions(
    workspace_preview: str, page: Page,
) -> None:
    from playwright.sync_api import expect

    def duration_pair(sample: AppSetting) -> tuple[AppSetting, ...]:
        field = sample.model_copy(update={
            "uses_slider": False, "strict_choice": False, "choices": (),
            "input_unit": "minutes", "min_value": "0", "max_value": "180",
            "current_input_value": "75", "loaded_input_value": "75",
        })
        return (
            field.model_copy(update={
                "hints": field.hints.model_copy(update={"editor": "duration", "random_extra_key": "extra"}),
            }),
            field.model_copy(update={"key": "extra"}),
        )

    _settings_from_sample(page, "duration", duration_pair)
    page.set_viewport_size({"width": 320, "height": 800})
    page.goto(f"{workspace_preview}/?app_name=editable&tab=settings")
    row = page.locator('[data-setting="duration"]')
    track = row.locator(".track")
    caption = track.locator(".value-caption")
    expect(caption).to_have_text("1h 15m – 2h 30m")
    maximum = row.get_by_role("textbox", name="Maximum")
    assert_connected(row.get_by_role("textbox", name="Minimum"), track, maximum)
    maximum.fill("135")
    expect(caption).to_have_text("1h 15m – 2h 15m")
    assert caption.evaluate("el => el.scrollWidth <= el.clientWidth")
    grips = _slider_grips(track, 2)
    before = grips.first.bounding_box()
    maximum.fill("115")
    left, right = (grip.bounding_box() for grip in grips.all())
    assert before and left and right
    assert left["width"] == right["width"] < before["width"]
    assert left["x"] + left["width"] < right["x"]
    assert left["x"] + left["width"] / 2 == pytest.approx(before["x"] + before["width"] / 2, abs=0.5)


def test_settings_duration_select_keeps_conversion(workspace_preview: str, page: Page) -> None:
    from dataclasses import replace

    from playwright.sync_api import expect

    def select_duration(sample: AppSetting) -> tuple[AppSetting, ...]:
        return (sample.model_copy(update={
            "uses_slider": False,
            "hints": sample.hints.model_copy(update={"editor": "duration"}),
            "input_unit": "minutes",
            "current_input_value": "60",
            "choices": tuple(replace(choice, label=f"{choice.raw_value} minutes") for choice in sample.choices),
        }),)

    _settings_from_sample(page, "duration", select_duration)
    page.goto(f"{workspace_preview}/?app_name=editable&tab=settings")
    draft = page.locator('[data-setting="duration"] [data-draft]')
    select = draft.get_by_role("combobox")
    caption = draft.locator(".value-caption")
    expect(caption).to_have_text("1h")
    assert_connected(caption, select)
    select.select_option("30")
    expect(caption).to_be_empty()
    assert_connected(caption, select)


def test_settings_slider_remains_usable_with_large_text(workspace_preview: str, browser: Browser) -> None:
    from playwright.sync_api import expect

    with browser.new_page(has_touch=True, viewport={"width": 320, "height": 820}) as page:
        page.goto(f"{workspace_preview}/?app_name=editable&tab=settings&search=xp")
        page.add_style_tag(content=":root { font-size: 200% }")
        row = page.locator('[data-setting="xp"]')
        track = row.locator(".track")
        box = track.bounding_box()
        assert box and box["width"] >= 44
        exact = row.get_by_role("textbox")
        for edge, value in ((0.1, "50"), (0.9, "200")):
            track.tap(position={"x": box["width"] * edge, "y": box["height"] / 2})
            expect(exact).to_have_value(value)
        assert row.evaluate("el => el.scrollWidth <= el.clientWidth")


@pytest.mark.parametrize("width", [320, 1280])
def test_settings_long_presets_keep_scroll_and_track_stable(workspace_preview: str, page: Page, width: int) -> None:
    from dataclasses import replace

    from playwright.sync_api import expect

    label = "Half the usual experience points for each player on the server"
    count = 100

    def long_preset(sample: AppSetting) -> tuple[AppSetting, ...]:
        choices = tuple(replace(choice, label=label) if choice.label == "Half" else choice for choice in sample.choices)
        preset = sample.model_copy(update={"choices": choices, "current_input_value": "50", "loaded_input_value": "100"})
        return tuple(preset.model_copy(update={"key": f"xp{i}", "label": f"XP {i}"}) for i in range(count))

    page.set_viewport_size({"width": width, "height": 800})
    _settings_from_sample(page, "xp", long_preset)
    page.goto(f"{workspace_preview}/?app_name=editable&tab=settings&rows=all")
    rows = page.locator("[data-setting]")
    expect(rows).to_have_count(count)
    row = rows.nth(count // 2)
    assert rows.evaluate_all("rows => rows[0].offsetHeight === rows.at(-1).offsetHeight")
    row.evaluate("el => el.scrollIntoView({block: 'center'})")
    caption = row.locator(".value-caption")
    expect(caption).to_have_text(label)
    expect(row).to_be_in_viewport(ratio=1)
    assert caption.evaluate("el => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight")
    track = row.locator(".track")
    before = track.bounding_box()
    assert before
    row.get_by_role("slider").press("ArrowRight")
    expect(caption).to_have_text("Normal")
    after = track.bounding_box()
    assert after and after["width"] == before["width"]
    assert_connected(track, row.get_by_role("textbox"))
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("width", [360, 1280])
def test_settings_table_navigation_and_connected_details(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=settings")
    expect(page.get_by_role("tab", name="Settings")).to_have_attribute("aria-selected", "true")
    editor = page.get_by_role("tabpanel", name="Settings")
    rows = editor.locator("[data-setting]")
    size = editor.get_by_label("Rows per page")
    expect(size).to_have_value("32")
    expect(rows).to_have_count(32)
    headings = editor.get_by_role("heading", level=3)
    expect(headings).to_have_text(["Server & Access", "World & Saves", "Time & Weather", "Players & PvP"])
    assert_connected(
        page.get_by_role("tablist"), editor.locator(".toolbar"), editor.get_by_role("group", name="Game settings"), stacked=True
    )
    for label in ("Source", "Settings group", "Filter settings", "Order", "Rows per page"):
        select = editor.get_by_label(label, exact=True)
        select.focus()
        expect(select).to_have_css("outline-offset", "-2px")
    size.select_option("8")
    expect(rows).to_have_count(8)
    first = rows.first.get_attribute("data-setting")
    assert first
    editor.get_by_role("button", name="Next page").click()
    expect(rows.first).not_to_have_attribute("data-setting", first)
    expect(headings).to_have_text(["Server & Access", "World & Saves"])
    for count in ("32", "16", "all"):
        anchor = rows.first.get_attribute("data-setting")
        assert anchor
        anchored = editor.locator(f'[data-setting="{anchor}"]')
        expect(anchored.locator(".entry")).to_be_focused()
        size.select_option(count)
        expect(anchored.locator(".entry")).to_be_focused()
        expect(anchored).to_be_in_viewport(ratio=1)
        assert anchored.evaluate("""row => {
            const {left, top, width, height} = row.getBoundingClientRect();
            return row.contains(document.elementFromPoint(left + width / 2, top + Math.min(10, height / 2)));
        }""")
        if count != "all":
            editor.get_by_role("button", name="Next page").press("Enter")
    order = editor.get_by_label("Order", exact=True)
    order.select_option("label")
    expect(headings).to_have_count(0)
    order.select_option("group")
    search = editor.get_by_label("Search settings")
    search.fill("zombie")
    expect(headings).to_have_count(0)
    search.clear()
    source = editor.get_by_label("Source", exact=True)
    group = editor.get_by_label("Settings group")
    group.select_option(label="Spawning")
    expect(rows).to_have_count(5)
    expect(headings).to_have_count(0)
    source.select_option(label="Undead Legacy")
    expect(group).to_have_value("Spawning")
    expect(group.get_by_role("option", name="Server & Access")).to_have_count(0)
    expect(rows).to_have_count(1)
    expect(rows).to_have_attribute("data-setting", "AIHeatMapScoutsEnabled")
    group.select_option(label="Loot & Drops")
    source.select_option(label="Spawn Abundance")
    expect(group).to_have_count(0)
    expect(rows).to_have_count(1)
    expect(rows.get_by_role("button", name="Edit spawn rules")).to_be_visible()
    source.select_option(label="All sources")
    row = editor.locator('[data-setting="LootAbundance"]')
    exact = row.get_by_label("Loot Abundance numeric value")
    expect(row.locator(".saved")).to_have_text("100%")
    assert_connected(row.locator(".track"), exact)
    before = row.bounding_box()
    control = exact.bounding_box()
    assert before and control
    inset = before["y"] + before["height"] - control["y"] - control["height"]
    assert inset == pytest.approx(0, abs=0.5)
    if width == 1280:
        assert control["height"] == 36
        assert before["height"] == control["height"] + 1
        assert before["x"] + before["width"] - control["x"] - control["width"] == pytest.approx(46, abs=0.5)
    else:
        assert control["height"] >= 44
        track = row.locator(".track").bounding_box()
        assert track
        assert track["x"] - before["x"] == pytest.approx(9, abs=0.5)
        assert before["x"] + before["width"] - control["x"] - control["width"] == pytest.approx(9, abs=0.5)
    exact.fill("0a")
    expect(row.get_by_role("alert")).to_be_visible()
    undo = row.get_by_role("button", name="Undo Loot Abundance")
    expect(undo).to_have_css("width", f'{control["height"]:g}px')
    after = row.bounding_box()
    assert after and before["height"] == after["height"]
    exact.fill("37")
    reset = row.get_by_role("button", name="Reset to 100%")
    expect(reset).to_have_count(0)
    row.locator(".saved").click()
    expect(reset).to_be_enabled()
    cells = row.locator(".facts").get_by_role("button")
    expect(cells).to_have_text([
        "LootAbundance", "Loot & Drops", "Base game", "Admin to edit", "On restart",
    ])
    tooltip = row.get_by_role("tooltip")
    expect(tooltip).to_have_count(0)
    for index, label in enumerate(("Key", "Group", "Source", "Permission", "Applies")):
        cells.nth(index).hover()
        expect(tooltip).to_have_text(label)
    page.keyboard.press("Escape")
    expect(tooltip).to_have_count(0)
    reset.press("Tab")
    expect(cells.first).to_be_focused()
    expect(tooltip).to_have_text("Key")
    reset.click()
    expect(exact).to_have_value("100")
    expect(reset).to_be_disabled()
    expect(editor.get_by_role("button", name="Save", exact=True)).to_be_disabled()
    exact.fill("31")
    editor.get_by_role("button", name="Review changes").click()
    expect(rows).to_have_count(1)
    expect(exact).to_have_value("31")
    editor.get_by_role("button", name="Show all", exact=True).click()
    search.fill("WorldGenSeed")
    seed = editor.locator('[data-setting="WorldGenSeed"]')
    note = seed.locator(".note")
    if width == 1280:
        assert_connected(seed.locator("[data-draft]"), note, stacked=True)
    for side in ("left", "right"):
        expect(note).to_have_css(f"border-{side}-width", "1px" if width == 1280 else "0px")
    editor.get_by_role("button", name="Active World Save", exact=True).click()
    expect(editor.get_by_role("combobox", name="Active World Save", exact=True)).to_be_focused()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("width", [360, 1280])
def test_settings_filters_keep_an_active_edit_mounted(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 820})
    page.goto(f"{workspace_preview}/?app_name=editable&tab=settings&search=xp")
    editor = page.get_by_role("tabpanel", name="Settings")
    number = editor.get_by_label("XP multiplier numeric value")
    filtering = editor.get_by_label("Filter settings")
    number.fill("invalid")
    for mode, value in (("errors", "125"), ("changed", "1000")):
        filtering.focus()
        filtering.select_option(mode)
        number.select_text()
        number.press_sequentially(value)
        expect(number).to_be_focused()
        expect(number).to_have_value(value)
        expect(editor.get_by_role("button", name="Save", exact=True)).to_be_enabled()
    number.fill("100")
    number.blur()
    expect(number).to_have_count(0)
    filtering.select_option("all")
    number.fill("invalid")
    filtering.focus()
    filtering.select_option("errors")
    number.fill("125")
    save = editor.get_by_role("button", name="Save", exact=True)
    assert _submit_settings(page, save).values == {"xp": "125"}


@pytest.mark.parametrize("key", ["LootAbundance", "WanderingHordeEnemyCount"])
def test_settings_touch_sliders_distinguish_scrolling_from_edits(
    workspace_preview: str, browser: Browser, key: str,
) -> None:
    from playwright.sync_api import expect

    with browser.new_page(has_touch=True, viewport={"width": 360, "height": 740}) as page:
        page.goto(f"{workspace_preview}/?app_name=outdoor&tab=settings")
        editor = _all_settings(page)
        row = editor.locator(f'[data-setting="{key}"]')
        track = row.locator(".track")
        exact = row.get_by_role("textbox").last
        saved = exact.input_value()
        touch = page.context.new_cdp_session(page)

        def swipe_track(dx: int, dy: int) -> None:
            track.evaluate("el => el.scrollIntoView({block:'center'})")
            before = cast(float, page.evaluate("scrollY"))
            box = track.bounding_box()
            assert box
            x, y = box["x"] + box["width"] * 0.75, box["y"] + box["height"] / 2
            swipe(touch, x=x, y=y, dx=dx, dy=dy)
            if dy:
                page.wait_for_function("before => scrollY > before", arg=before)

        if key == "LootAbundance":
            track.tap(position={"x": 30, "y": 15})
        else:
            track.tap()
        expect(exact).not_to_have_value(saved)
        tapped = exact.input_value()
        swipe_track(32, 0)
        expect(exact).not_to_have_value(tapped)
        dragged = exact.input_value()
        swipe_track(4, -80)
        expect(exact).to_have_value(dragged)

        if key == "WanderingHordeEnemyCount":
            box = track.bounding_box()
            assert box
            for index, x, bound in ((0, 2, "min"), (1, box["width"] - 2, "max")):
                slider = track.get_by_role("slider").nth(index)
                endpoint = slider.get_attribute(bound)
                assert endpoint is not None
                track.tap(position={"x": x, "y": box["height"] / 2})
                expect(slider).to_be_focused()
                expect(slider).to_have_value(endpoint)

        row.locator(".saved").tap()
        row.locator(".facts").get_by_role("button").first.tap()
        expect(row.get_by_role("tooltip")).to_have_text("Keys" if key == "WanderingHordeEnemyCount" else "Key")


def test_settings_chunk_reset_validates_days_and_disabled(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=settings&search=MaxChunkAge")
    editor = page.get_by_role("tabpanel", name="Settings")
    days = editor.get_by_role("textbox", name="Chunk Reset Time numeric value", exact=True)
    save = editor.get_by_role("button", name="Save", exact=True)
    days.fill("-2")
    expect(days).to_have_attribute("aria-invalid", "true")
    expect(save).to_be_disabled()
    for value in ("0", "-1"):
        days.fill(value)
        expect(days).to_have_attribute("aria-invalid", "false")
    slider = editor.get_by_role("slider", name="Chunk Reset Time")
    expect(slider).to_have_attribute("aria-valuetext", "Disabled")
    slider.press("ArrowRight")
    expect(days).to_have_value("10")


def test_settings_existing_slot_mismatch_allows_unrelated_edits(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    def existing_mismatch(route: Route) -> None:
        response = route.fetch()
        listing = response.json()
        reserved = next(item for item in listing["settings"] if item["key"] == "ServerReservedSlots")
        reserved["current_input_value"] = reserved["value_text"] = "12 slots"
        route.fulfill(response=response, json=listing)

    page.route("**/settings", existing_mismatch, times=1)
    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=settings")
    editor = _all_settings(page)
    expect(editor.get_by_label("Reserved Slots numeric value")).to_have_value("12")
    editor.get_by_label("Admin Slots numeric value").fill("3")
    save = editor.get_by_role("button", name="Save", exact=True)
    expect(save).to_be_enabled()
    editor.get_by_label("Max Players numeric value").fill("10")
    expect(save).to_be_disabled()
    editor.get_by_role("button", name="Undo Max Players").click()
    expect(save).to_be_enabled()


def test_settings_reserved_slots_follow_player_edits_and_undo(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=settings")
    editor = _all_settings(page)
    players = editor.get_by_label("Max Players numeric value")
    reserved = editor.get_by_label("Reserved Slots numeric value")
    slider = editor.get_by_role("slider", name="Reserved Slots")
    admin = editor.get_by_role("slider", name="Admin Slots")
    save = editor.get_by_role("button", name="Save", exact=True)
    expect(editor.locator(".track.unavailable")).to_have_count(0)
    players.fill("9")
    slider.press("End")
    expect(reserved).to_have_value("9")
    admin.press("End")
    expect(editor.get_by_label("Admin Slots numeric value")).to_have_value("16")
    players.fill("3")
    expect(reserved).to_have_value("9")
    expect(save).to_be_disabled()
    expect(reserved).to_have_attribute("aria-invalid", "true")
    slider.press("End")
    expect(reserved).to_have_value("3")
    expect(save).to_be_enabled()
    editor.get_by_role("button", name="Undo Max Players").click()
    slider.press("End")
    expect(reserved).to_have_value("8")
    assert _submit_settings(page, save).values == {"ServerReservedSlots": "8", "ServerAdminSlots": "16"}
    expect(editor.locator("footer").get_by_text("Saved", exact=True)).to_be_visible()
    players.fill("4")
    expect(reserved).to_have_value("8")
    expect(save).to_be_disabled()
    players.fill("8")
    expect(reserved).to_have_attribute("aria-invalid", "false")


def test_settings_drag_and_separate_equal_handles(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=settings&search=WanderingHordeEnemyRange")
    editor = page.get_by_role("tabpanel", name="Settings")
    row = editor.get_by_role("group", name="Wandering Horde Enemies", exact=True)
    minimum = row.get_by_label("Minimum", exact=True)
    maximum = row.get_by_label("Maximum", exact=True)
    track = row.locator(".track")
    track.evaluate("el => el.style.setProperty('--slider-grip-width', 'calc(1rem + 4px)')")
    track.scroll_into_view_if_needed()
    bounds = track.bounding_box()
    assert bounds
    y = bounds["y"] + bounds["height"] / 2
    grips = _slider_grips(track, 2)
    first = grips.first.bounding_box()
    assert first
    thumb = first["width"]
    assert track.evaluate("""track => {
        const fade = getComputedStyle(track, '::before');
        return fade.opacity === '0.3' && fade.maskComposite.startsWith('intersect') &&
            fade.marginLeft === fade.marginRight;
    }""")
    lower = row.get_by_role("slider", name="Minimum")
    start, end = cast(list[int], lower.evaluate("el => [+el.min, +el.max]"))

    def center(value: int) -> float:
        return bounds["x"] + thumb / 2 + (bounds["width"] - thumb) * (value - start) / (end - start)

    for index, value in enumerate((5, 15)):
        grip = grips.nth(index).bounding_box()
        assert grip and grip["x"] + grip["width"] / 2 == pytest.approx(center(value), abs=0.5)

    # Pressing the edge of a thumb should focus it without editing the range.
    offset = thumb / 2 - 1
    page.mouse.click(center(5) + offset, y)
    expect(lower).to_be_focused()
    expect(minimum).to_have_value("5")
    expect(editor.get_by_role("button", name="Save", exact=True)).to_be_disabled()
    # A drag keeps the furthest crossed value, even when the pointer doubles back.
    page.mouse.down()
    page.mouse.move(center(20) + offset, y, steps=5)
    page.mouse.move(center(10) + offset, y, steps=5)
    page.mouse.up()
    expect(minimum).to_have_value("10")
    expect(maximum).to_have_value("20")
    minimum.fill("33")
    expect(maximum).to_have_value("33")
    assert track.evaluate("el => getComputedStyle(el, '::before').content === 'none'")
    page.mouse.click(center(33) - 1, y)
    expect(lower).to_be_focused()
    expect(minimum).to_have_value("33")
    # Even a grab on the left edge of a shared thumb can drag the upper handle right.
    page.mouse.move(center(33) - 5, y)
    page.mouse.down()
    page.mouse.move(center(48), y, steps=8)
    page.mouse.up()
    expect(minimum).to_have_value("33")
    assert int(maximum.input_value()) > 45
    lower.press("ArrowLeft")
    expect(minimum).to_have_value("32")
    editor.get_by_role("button", name="Wandering Horde Enemies details").click()
    editor.get_by_role("button", name="Reset to 5–15").click()
    expect(minimum).to_have_value("5")
    expect(maximum).to_have_value("15")
    editor.get_by_label("Search settings").fill("WanderingHordeFrequency")
    expect(editor.get_by_role("slider").first).to_be_enabled()
    editor.get_by_role("slider").last.press("End")
    expect(editor.get_by_label("Maximum", exact=True)).to_have_value("72")
    editor.get_by_label("Maximum", exact=True).fill("80")
    expect(editor.locator(".track.filled")).to_have_count(0)
    expect(editor.get_by_role("button", name="Save", exact=True)).to_be_enabled()


@pytest.mark.parametrize("width", [360, 1280])
def test_settings_validation_flyover_keeps_the_table_still(
    workspace_preview: str, page: Page, width: int,
) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 900})
    reduced_motion = width == 360
    page.emulate_media(reduced_motion="reduce" if reduced_motion else "no-preference")
    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=settings&search=Slots")
    editor = page.get_by_role("tabpanel", name="Settings")
    row = editor.locator('[data-setting="ServerAdminSlots"]')
    slots = row.get_by_role("textbox", name="Admin Slots")
    expect(slots).to_have_value("0")
    expect(slots).to_have_accessible_description("slots")
    expect(editor.locator(".saved")).to_have_text(["0 slots", "0 slots"])
    expect(row.locator(".numeric")).to_have_text("")
    slots.focus()
    before = row.bounding_box()
    footer = editor.locator("footer")
    bar = footer.bounding_box()
    slots.fill("0a")
    message = row.get_by_role("alert")
    expect(message).to_have_text("Enter a whole number")
    expect(message).to_be_in_viewport()
    expect(slots).to_have_accessible_description("Enter a whole number")
    expect(slots).to_have_attribute("aria-invalid", "true")
    expect(slots).to_be_focused()
    if reduced_motion:
        expect(slots).to_have_css("animation-name", "none")
    else:
        expect(slots).not_to_have_css("animation-name", "none")
    expect(editor.get_by_role("button", name="Save", exact=True)).to_be_disabled()
    assert row.bounding_box() == before
    assert footer.bounding_box() == bar
    assert message.evaluate("""hint => {
        const box = hint.getBoundingClientRect();
        const input = hint.closest('[data-setting]').querySelector('input.exact').getBoundingClientRect();
        return box.left >= 0 && box.right <= document.documentElement.getBoundingClientRect().right &&
            (box.bottom <= input.top || box.top >= input.bottom);
    }""")
    slots.press("Escape")
    expect(message).to_be_hidden()
    expect(slots).to_have_value("0a")
    editor.get_by_role("button", name="Review invalid settings").click()
    expect(slots).to_be_focused()
    expect(message).to_be_visible()
    slots.blur()
    expect(message).to_be_hidden()
    slots.hover()
    expect(message).to_be_visible()
    slots.fill("2")
    expect(message).to_have_count(0)
    expect(slots).to_have_attribute("aria-invalid", "false")
    expect(slots).to_have_accessible_description("slots")
    expect(row.locator(".saved")).to_have_text("0 slots")
    expect(editor.get_by_role("button", name="Save", exact=True)).to_be_enabled()


@pytest.mark.parametrize("width", [360, 1280])
def test_app_settings_edits_and_permissions(
    workspace_preview: str, page: Page, width: int,
) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 820})
    page.goto(f"{workspace_preview}/?app_name=editable&tab=settings")
    expect(page.get_by_role("tab", name="Settings")).to_have_attribute("aria-selected", "true")
    editor = _all_settings(page)
    name = editor.get_by_label("Server Name", exact=True)
    expect(name).to_have_value("Alpha")
    assert editor.locator("[data-draft]").evaluate_all("""cells => {
        const edges = cells.map(cell => {
            const control = cell.querySelector('.numeric')
                ? cell.querySelector('.exact:last-of-type')
                : cell.firstElementChild;
            return control.getBoundingClientRect().right;
        });
        return Math.max(...edges) - Math.min(...edges) < 1;
    }""")
    expect(editor.get_by_label("Admin Only", exact=True)).to_be_disabled()
    expect(editor.get_by_text("sample-secret")).to_have_count(0)
    editor.get_by_role("button", name="Password details").click()
    expect(editor.get_by_role("button", name="Reset to")).to_have_count(0)
    password = editor.locator('[data-setting="password"]')
    expect(password.locator(".facts").get_by_role("button")).to_have_text([
        "password", "General", "Base game", "Guest to edit", "On restart",
    ])
    editor.get_by_role("button", name="Reveal saved value").click()
    expect(editor.get_by_text("sample-secret")).to_be_visible()
    name.fill("Beta")
    page.get_by_role("tab", name="Console").click()
    page.get_by_role("tab", name="Settings").click()
    expect(name).to_have_value("Beta")
    expect(editor.get_by_text("sample-secret")).to_have_count(0)
    editor.get_by_role("checkbox", name="Map Rendering", exact=True).press("Space")
    expect(editor.get_by_text("Map Rendering requires Webdashboard.", exact=False)).to_be_visible()
    search = editor.get_by_label("Search settings")
    search.fill("xp")
    expect(name).to_have_count(0)
    slider = editor.get_by_role("slider")
    slider.press("ArrowRight")
    number = editor.get_by_label("XP multiplier numeric value")
    expect(number).to_have_value("200")
    number.fill("invalid")
    save = editor.get_by_role("button", name="Save", exact=True)
    expect(save).to_be_disabled()
    number.fill("125")
    expect(slider).to_have_attribute("aria-valuetext", "Custom 125")
    slider.focus()
    expect(number).to_have_value("125")
    slider.press("ArrowRight")
    expect(number).to_have_value("200")
    number.fill("123")
    slider.press("ArrowLeft")
    expect(number).to_have_value("100")
    number.fill("250")
    slider.press("ArrowUp")
    expect(number).to_have_value("250")
    slider.press("ArrowDown")
    expect(number).to_have_value("200")
    number.fill("125")
    slider.press("Home")
    expect(number).to_have_value("50")
    number.fill("125")
    search.fill("")
    editor.get_by_label("Filter settings").select_option("changed")
    expect(editor.locator(".setting")).to_have_count(3)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    save.click()
    expect(editor.locator("footer").get_by_text("Saved", exact=True)).to_be_visible()
    expect(name).to_have_value("Beta")
    expect(number).to_have_value("125")
    expect(editor.get_by_role("checkbox", name="Webdashboard")).to_be_checked()
    expect(editor.get_by_text("Adjusted by node · Webdashboard", exact=True)).to_be_visible()
    editor.get_by_role("button", name="XP Multiplier details").click()
    history = editor.get_by_label("XP Multiplier recent inputs")
    number.fill("180")
    history.select_option("125")
    expect(number).to_have_value("125")
    expect(save).to_be_disabled()
    name.fill("Gamma")
    editor.get_by_role("button", name="Reload").click()
    page.get_by_role("button", name="Cancel").click()
    expect(name).to_have_value("Gamma")
    editor.get_by_role("button", name="Discard").click()
    expect(name).to_have_value("Beta")


def test_settings_history_restores_search_without_losing_drafts(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?app_name=editable&tab=settings&search=server")
    editor = page.get_by_role("tabpanel", name="Settings")
    search = editor.get_by_label("Search settings")
    name = editor.get_by_label("Server Name", exact=True)
    name.fill("Pending")
    page.get_by_role("tab", name="Console").click()
    page.get_by_role("tab", name="Settings").click()
    search.fill("multiplier")
    expect(name).to_have_count(0)
    page.go_back()
    page.go_back()
    expect(search).to_have_value("server")
    expect(name).to_have_value("Pending")
    page.go_forward()
    page.go_forward()
    expect(search).to_have_value("multiplier")
    expect(name).to_have_count(0)


def _submit_settings(page: Page, button: Locator) -> SettingsEdit:
    from apps._setting_models import SettingsEdit

    with page.expect_request(lambda request: request.method == "POST" and request.url.endswith("/settings")) as post:
        button.click()
    return SettingsEdit.model_validate(post.value.post_data_json)


@pytest.mark.parametrize("width", [360, 1280])
def test_scalar_settings_round_trip_raw_values_and_preserve_hidden_inputs(
    workspace_preview: str, page: Page, width: int,
) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 820})
    page.goto(f"{workspace_preview}/?app_name=editable&tab=settings")
    editor = _all_settings(page)
    save = editor.get_by_role("button", name="Save", exact=True)
    visibility = editor.get_by_role("checkbox", name="Visibility")
    expect(visibility).to_be_checked()
    optional = editor.get_by_role("combobox", name="Auto Pause")
    expect(optional).to_have_value("")
    optional.select_option(label="Disabled")
    visibility.press("Space")
    expect(editor.get_by_text("Private", exact=True)).to_be_visible()
    listing = editor.get_by_role("combobox", name="Server Listing")
    expect(listing).to_have_value("2")
    listing.select_option(label="Hidden")
    picker = editor.get_by_role("button", name="Map Selection", exact=True)
    picker.click()
    dialog = page.get_by_role("dialog", name="Map Selection")
    dialog.get_by_role("searchbox").fill("level-17")
    dialog.get_by_role("button", name="Map 17", exact=False).click()
    expect(picker).to_contain_text("Map 17")
    quests = editor.get_by_label("Quest Limit", exact=True)
    expect(quests).to_have_value("-1")
    quests.fill("6")
    editor.get_by_label("Quest Limit presets").select_option(label="Unlimited")
    expect(quests).to_have_value("-1")
    quests.fill("7")
    gravity = editor.get_by_label("Gravity", exact=True)
    gravity.fill("2.51")
    expect(save).to_be_disabled()
    gravity.fill("0.31")
    expect(save).to_be_disabled()
    gravity.fill("0.301")
    expect(save).to_be_disabled()
    gravity.fill("-0.75")
    editor.get_by_role("button", name="Gravity details").click()
    expect(editor.get_by_text("On restart", exact=True)).to_be_visible()
    expect(editor.get_by_text("Step · 0.05", exact=True)).to_be_visible()
    editor.get_by_role("button", name="Gravity details").click()
    welcome = editor.get_by_label("Welcome", exact=True)
    welcome.fill("🌱" * 64)
    expect(save).to_be_disabled()
    message = "First line\n" + "🌱" * 52
    welcome.fill(message)
    duration = editor.get_by_role("slider", name="Duration")
    expect(duration).to_have_attribute("aria-valuetext", "1h")
    duration_input = editor.get_by_label("Duration numeric value")
    expect(duration_input).to_have_value("60")
    duration_input.fill("45")
    expect(save).to_be_disabled()
    duration_input.fill("60")
    duration.press("ArrowRight")
    expect(duration).to_have_attribute("aria-valuetext", "30m")
    editor.get_by_label("XP multiplier numeric value").fill("1000")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    edit = _submit_settings(page, save)
    assert "structured" not in edit.model_fields_set
    assert edit.values == {
        "auto_pause": "false", "visible": "false", "listing": "0", "level": "level-17", "quests": "7", "gravity": "-0.75",
        "welcome": message, "duration": "30", "xp": "1000",
    }
    expect(editor.locator("footer").get_by_text("Saved", exact=True)).to_be_visible()
    expect(visibility).not_to_be_checked()
    expect(editor.get_by_role("checkbox", name="Auto Pause")).not_to_be_checked()
    expect(listing).to_have_value("0")
    expect(picker).to_contain_text("Map 17")
    expect(welcome).to_have_value(message)
    editor.get_by_role("button", name="Welcome details").click()
    welcome.fill("Temporary")
    editor.get_by_label("Welcome recent inputs").select_option(index=1)
    expect(welcome).to_have_value(message)
    editor.get_by_role("button", name="Password details").click()
    editor.get_by_role("button", name="Reveal saved value").click()
    expect(editor.get_by_text("sample-secret")).to_be_visible()
    editor.get_by_role("button", name="Clear on save").click()
    assert _submit_settings(page, save).values == {"password": ""}
    expect(editor.locator("footer").get_by_text("Saved", exact=True)).to_be_visible()


@pytest.mark.parametrize("width", [320, 360, 820, 1280])
def test_app_settings_outdoor_pools(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    from apps.sevendays.spawn_abundance import SPAWN_POOLS_KEY
    from spawn_abundance.models import SpawnConfig

    page.set_viewport_size({"width": width, "height": 820})
    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=settings")
    editor = page.get_by_role("tabpanel", name="Settings")
    editor.get_by_label("Search settings").fill("abundance")
    open_rules = editor.get_by_role("button", name="Edit spawn rules")
    open_rules.click()
    expect(editor.get_by_label("Search settings")).to_have_count(0)
    editor.get_by_role("button", name="Families", exact=True).click()
    editor.get_by_label("Chuck weight percentage", exact=True).fill("25")
    editor.get_by_role("button", name="Entities", exact=True).click()

    def scope(biome: str, name: str) -> None:
        expect(editor.get_by_role("button", name="Rule matrix")).to_be_visible()
        picker = editor.get_by_role("combobox", name="Scope", exact=True)
        if picker.is_visible():
            picker.select_option(f"{biome}/groups/{name}")
        else:
            tree = editor.get_by_role("group", name="Scope", exact=True)
            tree.locator(f'button[data-tooltip="{biome.title()} / {name}"]').click()

    replacement = editor.get_by_role("combobox", name="Default replacement")
    save = editor.get_by_role("button", name="Save", exact=True)
    scope("snow", "ZombiesSnowNight")
    feral = editor.get_by_label("Chuck Feral weight percentage")
    expect(feral).to_have_value("25")
    slider = editor.get_by_role("slider", name="Chuck Feral weight slider", exact=True)
    slider.press("ArrowRight")
    expect(feral).to_have_value("26")
    feral.fill("250")
    expect(slider).to_have_attribute("aria-valuetext", "250% of original weight")
    slider.press("ArrowLeft")
    expect(feral).to_have_value("249")
    slider.press("ArrowRight")
    expect(feral).to_have_value("250")
    expect(save).to_be_enabled()
    actions = editor.get_by_role("radiogroup", name="Chuck Feral weight")
    actions.get_by_role("radio", name="Inherit").click()
    expect(feral).to_have_value("25")
    actions.get_by_role("radio", name="Override").click()
    feral.fill("100")
    replacement.select_option(label="No spawn")
    editor.get_by_role("button", name="Rule matrix").click()
    expect(editor.get_by_label("Spawner", exact=True)).to_have_value("snow/spawners/night")
    editor.get_by_role("button", name="Chuck Feral · night · 100%").click()
    feral.fill("150")
    editor.get_by_role("button", name="Undo Chuck Feral rule").click()
    expect(feral).to_have_value("100")
    feral.fill("150")
    editor.get_by_role("button", name="Chuck Feral · ZombiesSnowNight · 100%").click()
    expect(feral).to_have_value("100")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    editor.get_by_role("button", name="List", exact=True).click()
    scope("snow", "ZombiesAll")
    boe = editor.get_by_label("Boe weight percentage")
    boe.focus()
    before = boe.bounding_box()
    for invalid in ("1e-999", "1.5"):
        boe.fill(invalid)
        expect(save).to_be_disabled()
        expect(editor.get_by_role("alert")).to_contain_text("Boe needs a whole percentage")
    after = boe.bounding_box()
    assert before and after and before["y"] == after["y"]
    scope("desert", "ZombiesAll")
    expect(boe).to_have_value("100")
    expect(save).to_be_disabled()
    boe.fill("44")
    editor.get_by_role("button", name="Review invalid settings").click()
    expect(boe).to_be_focused()
    expect(boe).to_have_value("1.5")
    boe.fill("0")
    page.get_by_role("tab", name="Console").click()
    page.get_by_role("tab", name="Settings").click()
    scope("snow", "ZombiesSnowNight")
    expect(feral).to_have_value("100")
    expect(replacement).to_have_value("none")
    expect(editor.get_by_label("Chuck weight percentage", exact=True)).to_have_value("25")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    edit = _submit_settings(page, save)
    assert not edit.values and edit.structured
    change = edit.structured.changes[SPAWN_POOLS_KEY]
    assert change.op == "set"
    config = SpawnConfig.model_validate(change.value)
    assert config.model_dump(exclude_defaults=True) == {
        "version": 2, "families": {"chuck": 25},
        "biomes": {
            "snow": {
                "groups": {
                    "ZombiesSnowNight": {"replacement": "none", "entities": {"zombieChuckFeral": 100}},
                    "ZombiesAll": {"entities": {"zombieBoe": 0}},
                },
                "spawners": {"night": {"entities": {"zombieChuckFeral": 150}}},
            },
            "desert": {"groups": {"ZombiesAll": {"entities": {"zombieBoe": 44}}}},
        },
    }
    expect(editor.locator("footer").get_by_text("Saved", exact=True)).to_be_visible()
    actions.get_by_role("radio", name="Inherit").click()
    expect(feral).to_have_value("25")
    expect(replacement).to_have_value("none")
    editor.get_by_role("button", name="All settings").click()
    expect(open_rules).to_be_focused()
    expect(editor.get_by_label("Search settings")).to_have_value("abundance")
    editor.get_by_label("Filter settings").select_option("changed")
    expect(editor.locator("[data-setting]")).to_have_count(1)
    open_rules.click()
    scope("snow", "ZombiesSnowNight")
    expect(feral).to_have_value("25")
    editor.get_by_role("button", name="Undo Spawn Abundance").click()
    editor.get_by_role("button", name="All settings").click()
    expect(editor.get_by_label("Filter settings")).to_have_value("all")
    expect(open_rules).to_be_focused()


def _player_responses(page: Page, responses: list[PlayerAccessField]) -> None:
    from apps._setting_models import StructuredSettings
    from web_api.workspace_shell import AppSettings

    def respond(route: Route) -> None:
        data = AppSettings(
            revision="b" * 64, settings=(), pending_change_count=0, can_save=True, can_reload=True,
            structured=StructuredSettings(version=1, fields=(responses.pop(0),)),
        )
        route.fulfill(json=data.model_dump(mode="json"))

    page.route("**/settings", respond)


@pytest.mark.parametrize("width", [320, 360, 690, 820, 1280])
def test_sevendays_player_access_draft(workspace_preview: str, page: Page, width: int, tmp_path: Path) -> None:
    from playwright.sync_api import expect

    from apps._player_access import (
        PLAYER_ACCESS_KEY, PlayerAccessEdit, PlayerAccessField, PlayerBan, PlayerDisconnect, SevenDaysAccessOptions,
        SevenDaysAccessPlayer, SevenDaysChange,
    )
    from apps._structured_settings import SettingShape

    steam = SevenDaysAccessPlayer(name="Zoë the Builder", player_id="Steam_76561198000000003")
    field = PlayerAccessField(
        key=PLAYER_ACCESS_KEY, label="Player Access", shape=SettingShape(kind="object"),
        description="Manage the whitelist, timed bans and admins.", permission_level="sudo", group_label="Server Access",
        can_edit=True, players=(steam,), value=PlayerAccessEdit(revision="a" * 64),
        sevendays=SevenDaysAccessOptions(other_whitelist_entries=0),
    )
    eos = "EOS_" + "a" * 32
    warning = PlayerDisconnect(name="Zoë the Builder", player_id=eos, reason="Timed ban")
    admin = steam.model_copy(update={"whitelisted": True, "operator_level": 20})
    banned = SevenDaysAccessPlayer(name=eos, player_id=eos, ban=PlayerBan(reason="Griefing", expires="2030-01-01"))
    saved = field.model_copy(update={"players": (admin, banned)})
    _player_responses(page, [field, field.model_copy(update={"disconnects": (warning,)}), saved, saved])
    page.set_viewport_size({"width": width, "height": 890})
    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=settings&search=blacklist")
    editor = page.get_by_role("tabpanel", name="Settings")
    editor.get_by_role("button", name="Manage players").click()
    players = editor.get_by_role("group", name="Player Access", exact=True)
    save = editor.get_by_role("button", name="Save", exact=True)
    players.get_by_role("button", name="Manage Zoë").click()
    draft = editor.locator('[data-setting="player-access"] [data-draft]')
    whitelisted = players.get_by_label("Whitelisted")
    height = draft.evaluate("row => row.offsetHeight")
    whitelisted.check()
    expect(draft.get_by_role("status")).to_contain_text("only whitelisted")
    expect(draft).not_to_contain_text("banned")
    assert draft.evaluate("row => row.offsetHeight") == height
    whitelisted.uncheck()
    expect(draft).to_contain_text("0 whitelisted")
    whitelisted.check()
    players.get_by_label("Admin", exact=True).check()
    slider = players.get_by_role("slider", name="Admin level", exact=True)
    level = players.get_by_role("spinbutton", name="Admin level numeric value")
    assert_connected(players.locator(".track"), level)
    expect(level).to_have_value("0")
    for stop in (1, 2, 3, 10, 100, 500, 1000):
        slider.press("ArrowRight")
        expect(level).to_have_value(str(stop))
        expect(slider).to_have_attribute("aria-valuetext", str(stop))
    for key, adjacent in (("ArrowLeft", "10"), ("ArrowRight", "100")):
        level.fill("20")
        expect(slider).to_have_attribute("aria-valuetext", "Custom 20")
        slider.press(key)
        expect(level).to_have_value(adjacent)
    level.clear()
    expect(save).to_be_disabled()
    level.fill("1001")
    expect(save).to_be_disabled()
    level.fill("20")
    if width == 820:
        expect(players.get_by_text("Access lists", exact=True)).to_be_visible()
        identity = players.locator(".identity").first.bounding_box()
        flags = players.locator(".flags").first.bounding_box()
        assert identity and flags and flags["y"] >= identity["y"] + identity["height"]
    assert players.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    players.get_by_role("button", name="Add player").click()
    player_id = players.get_by_label("Steam or EOS ID")
    player_id.fill("Invalid")
    players.get_by_role("button", name="Select player").click()
    expect(players.get_by_role("alert")).to_contain_text("Steam ID")
    player_id.fill("A" * 32)
    players.get_by_role("button", name="Select player").click()
    expect(players.get_by_text(eos, exact=True)).to_be_visible()
    players.get_by_label("Banned", exact=True).check()
    duration = players.get_by_label("Ban duration", exact=True)
    expect(duration).to_have_value("1")
    players.get_by_label("Ban duration unit").select_option(label="Hours")
    players.get_by_label("Banned", exact=True).uncheck()
    players.get_by_label("Banned", exact=True).check()
    expect(players.get_by_label("Ban duration unit")).to_have_value("1440")
    players.get_by_label("Ban duration unit").select_option(label="Hours")
    duration.fill("2")
    players.get_by_label("Ban reason").fill("Griefing")
    expect(save).to_be_enabled()
    assert players.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    duration.evaluate("e => e.scrollIntoView({block: 'center'})")
    page.screenshot(path=str(tmp_path / f"seven-players-{width}.png"))
    _submit_settings(page, save)
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text(eos)
    assert dialog.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    submitted = _submit_settings(page, dialog.get_by_role("button", name="Save changes"))
    assert submitted.structured
    request = submitted.structured.changes[PLAYER_ACCESS_KEY]
    assert request.op == "set"
    edit = PlayerAccessEdit.model_validate(request.value)
    assert edit.confirmed == (eos,)
    changes = edit.for_game(SevenDaysChange)
    assert [(item.role, item.player_id, item.level, item.minutes) for item in changes] == [
        ("whitelist", steam.player_id, None, None), ("operator", steam.player_id, 20, None),
        ("ban", eos, None, 120),
    ]
    assert changes[-1].reason == "Griefing"
    expect(editor.locator("footer").get_by_text("Saved", exact=True)).to_be_visible()
    expect(draft).to_contain_text("1 whitelisted")
    players.get_by_label("Search players").fill("")
    players.get_by_role("button", name="Manage Zoë").click()
    expect(level).to_have_value("20")
    expect(slider).to_have_attribute("aria-valuetext", "Custom 20")
    whitelisted.uncheck()
    expect(draft.get_by_role("status")).to_contain_text("without a whitelist")
    expect(draft).not_to_contain_text("banned")
    assert draft.evaluate("row => row.offsetHeight") == height
    players.get_by_role("button", name="Undo player").click()
    expect(draft).to_contain_text("1 whitelisted")
    # Another writer can change a verified level before the final Settings read.
    slider.press("ArrowRight")
    _submit_settings(page, save)
    expect(page.get_by_role("article", name="App settings")).to_contain_text("Player access changed during the save")
    expect(level).to_have_value("100")
    expect(save).to_be_enabled()
    players.get_by_role("button", name="Undo player").click()
    expect(level).to_have_value("20")
    expect(save).to_be_disabled()


@pytest.mark.parametrize("width", [360, 1280])
def test_minecraft_player_access_draft(workspace_preview: str, page: Page, width: int, tmp_path: Path) -> None:
    from uuid import UUID

    from playwright.sync_api import expect

    from apps._player_access import (
        PLAYER_ACCESS_KEY, AccessPlayer, PlayerAccessEdit, PlayerAccessField, PlayerBan, PlayerDisconnect,
    )
    from apps._structured_settings import SettingShape

    alex = AccessPlayer(uuid=UUID(int=1), name="Alex", avatar="/alex.png", discord_name="Alexandra", whitelisted=True)
    steve = AccessPlayer(uuid=UUID(int=2), name="Steve", avatar="/steve.png", operator_level=2)
    pat = AccessPlayer(uuid=UUID(int=3), name="Pat", avatar="/pat.png", ban=PlayerBan(reason="Griefing", source="Rcon"))
    field = PlayerAccessField(
        key=PLAYER_ACCESS_KEY, label="Player Access", shape=SettingShape(kind="object"),
        description="Manage the whitelist, bans and operators.", permission_level="sudo", group_label="Server Access",
        can_edit=True, players=(alex, steve, pat), value=PlayerAccessEdit(revision="a" * 64),
    )
    conflict = alex.model_copy(update={"whitelisted": False, "ban": PlayerBan(reason="Spam", expires="forever")})
    responses = [
        field,
        field.model_copy(update={"disconnects": (PlayerDisconnect(name="Alex", reason="Permanent ban"),)}),
        field.model_copy(update={"failure": "Could not verify ban for Alex. Review the remaining edits.",
                                 "players": (alex.model_copy(update={"whitelisted": False}), steve, pat)}),
        field.model_copy(update={"failure": "Could not verify ban for Alex.", "players": (conflict, steve, pat)}),
        field.model_copy(update={"can_edit": False}),
    ]

    _player_responses(page, responses)
    renamed = steve.model_copy(update={"name": "Renamed", "operator_level": None})
    page.route("**/settings/player", lambda route: route.fulfill(json=renamed.model_dump(mode="json")))
    page.set_viewport_size({"width": width, "height": 860})
    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=settings&search=blacklist")
    editor = page.get_by_role("tabpanel", name="Settings")
    save = editor.get_by_role("button", name="Save", exact=True)
    editor.get_by_role("button", name="Manage players").click()
    players = editor.get_by_role("group", name="Player Access", exact=True)
    players.get_by_role("button", name="Bans").click()
    players.get_by_role("button", name="Manage Pat").click()
    expect(players.get_by_text("Griefing")).to_be_visible()
    players.get_by_role("button", name="Add player").click()
    players.get_by_label("Minecraft username").fill("Renamed")
    players.get_by_role("button", name="Verify name").click()
    expect(players.get_by_role("group", name="Access for Renamed")).to_be_visible()
    expect(players.get_by_label("Operator", exact=True)).to_be_checked()
    players.get_by_label("Whitelisted").check()
    expect(save).to_be_enabled()
    editor.get_by_role("button", name="Discard", exact=True).click()
    expect(save).to_be_disabled()
    players.get_by_label("Search players").fill("Alexandra")
    players.get_by_role("button", name="Manage Alex").click()
    players.get_by_label("Whitelisted").uncheck()
    players.get_by_label("Banned", exact=True).check()
    players.get_by_label("Ban reason").fill("@a")
    expect(save).to_be_disabled()
    players.get_by_label("Search players").fill("Pat")
    editor.get_by_role("button", name="Review invalid settings").click()
    expect(players.get_by_label("Ban reason")).to_be_focused()
    players.get_by_label("Ban reason").fill("Griefing")
    players.get_by_label("Search players").fill("")
    assert page.request.post(f"{workspace_preview}/running?app_name=minecraft&players=true").ok
    expect(players.get_by_text("Online", exact=True)).to_be_visible()
    page.get_by_role("tab", name="Console").click()
    page.get_by_role("button", name="Open Player Access").click()
    expect(players.get_by_label("Ban reason")).to_have_value("Griefing")
    expect(players.get_by_role("button", name="Undo player")).to_be_visible()
    assert players.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    page.screenshot(path=str(tmp_path / f"players-{width}.png"), full_page=True)
    first = _submit_settings(page, save)
    assert first.structured
    expect(page.get_by_role("dialog")).to_contain_text("Alex · Permanent ban")
    confirmed = _submit_settings(page, page.get_by_role("button", name="Save changes"))
    assert confirmed.structured
    request = confirmed.structured.changes[PLAYER_ACCESS_KEY]
    assert request.op == "set" and PlayerAccessEdit.model_validate(request.value).confirmed == ("Alex",)
    expect(page.get_by_role("article", name="App settings").get_by_text("Could not verify ban", exact=False)).to_be_visible()
    expect(players.get_by_label("Ban reason")).to_have_value("Griefing")
    expect(players.get_by_label("Whitelisted")).not_to_be_checked()
    expect(save).to_be_enabled()
    editor.get_by_role("button", name="Undo Player Access").click()
    expect(save).to_be_disabled()
    players.get_by_label("Banned", exact=True).check()
    players.get_by_label("Ban reason").fill("Griefing")
    _submit_settings(page, save)
    expect(players.get_by_text("Spam", exact=True)).to_be_visible()
    expect(players.get_by_label("Ban reason")).to_have_value("Griefing")
    expect(players.get_by_label("Banned", exact=True)).to_be_disabled()
    players.get_by_role("button", name="Undo ban edit").click()
    expect(players.get_by_label("Banned", exact=True)).to_be_checked()
    expect(save).to_be_disabled()
    editor.get_by_role("button", name="Reload", exact=True).click()
    expect(players.get_by_text("Only Sudo and Root", exact=False)).to_be_visible()
    expect(players.get_by_role("button", name="Add player")).to_have_count(0)
    players.get_by_role("button", name="View Pat").click()
    expect(players.get_by_text("Griefing", exact=True)).to_be_visible()
    expect(players.get_by_role("checkbox")).to_have_count(0)


@pytest.mark.parametrize("width", [360, 1280])
def test_app_settings_computercraft_rules(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    from apps.minecraft.computercraft import RULES_KEY

    page.set_viewport_size({"width": width, "height": 860})
    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=settings")
    editor = page.get_by_role("tabpanel", name="Settings")
    editor.get_by_label("Search settings").fill("HTTP rules")
    editor.get_by_role("button", name="Edit rules").click()
    save = editor.get_by_role("button", name="Save", exact=True)
    first = editor.get_by_role("group", name="Rule 1", exact=True)
    second = editor.get_by_role("group", name="Rule 2", exact=True)
    third = editor.get_by_role("group", name="Rule 3", exact=True)
    expect(first.get_by_label("host")).to_have_value("$private")
    expect(first.get_by_role("button", name="Move up")).to_be_disabled()
    add = editor.get_by_role("button", name="Add rule")
    add.click()
    expect(save).to_be_disabled()
    expect(third.get_by_label("host")).to_be_focused()
    third.get_by_label("host").fill("*.example.test")
    third.get_by_label("action").select_option("allow")
    port = third.get_by_label("port", exact=True)
    port_slider = third.get_by_role("slider", name="port slider", exact=True)
    port_slider.press("ArrowRight")
    expect(port).to_have_value("1")
    port.fill("0")
    expect(port).to_have_attribute("aria-invalid", "true")
    port_slider.press("Home")
    expect(port).to_have_value("")
    expect(port).to_have_attribute("aria-invalid", "false")
    port.fill("65536")
    expect(save).to_be_disabled()
    port.fill("443")
    third.get_by_role("button", name="Move up").click()
    expect(second.get_by_role("button", name="Move up")).to_be_focused()
    expect(second.get_by_label("host")).to_have_value("*.example.test")
    expect(third.get_by_label("host")).to_have_value("*")
    expect(third.get_by_role("button", name="Move down")).to_be_disabled()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    edit = _submit_settings(page, save)
    assert edit.structured and edit.structured.changes[RULES_KEY].op == "set"
    expect(editor.locator("footer").get_by_text("Saved", exact=True)).to_be_visible()
    port = second.get_by_label("port", exact=True)
    expect(port).to_have_value("443")
    expect(second.get_by_role("button", name="Unset")).to_have_count(0)
    port.fill("")
    edit = _submit_settings(page, save)
    assert edit.structured
    change = edit.structured.changes[RULES_KEY]
    assert change.op == "set" and isinstance(change.value, list)
    rule = change.value[1]
    assert isinstance(rule, dict) and rule["port"] is None
    expect(editor.locator("footer").get_by_text("Saved", exact=True)).to_be_visible()
    expect(port).to_have_value("")
    expect(port).to_have_attribute("placeholder", "Any")
    for row in (third, second, first):
        row.get_by_role("button", name="Remove rule").click()
    warning = editor.get_by_text("No rules · All destinations denied", exact=False)
    expect(warning).to_be_visible()
    empty = _submit_settings(page, save)
    assert empty.structured and empty.structured.changes[RULES_KEY].model_dump() == {"op": "set", "value": []}
    expect(editor.locator("footer").get_by_text("Saved", exact=True)).to_be_visible()
    editor.get_by_role("button", name="Reload").click()
    expect(editor.get_by_text("Reloaded from disk", exact=True)).to_be_visible()
    expect(warning).to_be_visible()
    expect(first).to_have_count(0)
    add.click()
    first.get_by_label("host").fill("*")
    expect(first.get_by_label("action")).to_have_value("deny")
    save.click()
    expect(editor.locator("footer").get_by_text("Saved", exact=True)).to_be_visible()
    expect(first.get_by_label("host")).to_have_value("*")
    expect(warning).to_have_count(0)


def test_rejected_spawn_family_reopens_its_replacement(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=settings&search=abundance")
    editor = page.get_by_role("tabpanel", name="Settings")
    editor.get_by_role("button", name="Edit spawn rules").click()
    editor.get_by_role("button", name="Families", exact=True).click()
    editor.get_by_label("Scorpions weight percentage").fill("0")
    editor.get_by_role("button", name="Scorpions", exact=True).click()
    replacement = editor.get_by_label("Scorpions replacement")
    replacement.select_option(label="ulmScorpions")
    editor.get_by_role("button", name="Entities", exact=True).click()
    editor.get_by_role("button", name="Rule matrix").click()
    save = editor.get_by_role("button", name="Save", exact=True)
    save.click()
    expect(replacement).to_have_attribute("aria-invalid", "true")
    expect(editor.get_by_label("Default replacement")).to_have_attribute("aria-invalid", "false")
    editor.get_by_role("button", name="All settings").click()
    editor.get_by_role("button", name="Review invalid settings").click()
    expect(replacement).to_be_focused()
    replacement.select_option(label="No spawn")
    save.click()
    expect(editor.locator("footer").get_by_text("Saved", exact=True)).to_be_visible()


def test_rejected_spawn_replacement_returns_to_the_affected_pool(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=settings")
    editor = _all_settings(page)
    editor.get_by_role("button", name="Edit spawn rules").click()
    group = editor.get_by_role("button", name="EnemyAnimalsSnow")
    group.click()
    editor.get_by_label("Scorpion Frostbite weight percentage", exact=False).fill("0")
    replacement = editor.get_by_role("combobox", name="Default replacement")
    replacement.select_option(label="ulmScorpions")
    editor.get_by_role("button", name="All biomes").click()
    save = editor.get_by_role("button", name="Save", exact=True)
    save.click()
    expect(group).to_have_attribute("aria-pressed", "true")
    expect(replacement).to_have_attribute("aria-invalid", "true")
    expect(editor.get_by_text("No eligible replacements for snow/EnemyAnimalsSnow", exact=False)).to_be_visible()
    expect(save).to_be_disabled()
    editor.get_by_role("button", name="All biomes").click()
    editor.get_by_role("button", name="Review invalid settings").click()
    expect(group).to_have_attribute("aria-pressed", "true")
    expect(replacement).to_be_focused()
    replacement.select_option(label="No spawn")
    save.click()
    expect(editor.locator("footer").get_by_text("Saved", exact=True)).to_be_visible()


@pytest.mark.parametrize("width", [360, 1280])
def test_horde_ranges_round_trip_exact_inputs(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 860})
    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=settings")
    editor = _all_settings(page)
    count = editor.get_by_role("group", name="Wandering Horde Enemies", exact=True)
    minimum = count.get_by_label("Minimum", exact=True)
    maximum = count.get_by_label("Maximum", exact=True)
    timer = editor.get_by_role("group", name="Wandering Horde Frequency", exact=True)
    expect(editor.locator('[data-setting="WanderingHordeFrequency"] .saved')).to_have_text("16–24 h")
    expect(timer).to_have_text("")
    expect(minimum).to_have_value("5")
    expect(maximum).to_have_value("15")
    assert_connected(minimum, count.locator(".track"), maximum)
    expect(timer.get_by_label("Minimum", exact=True)).to_have_value("16")
    expect(timer.get_by_label("Maximum", exact=True)).to_have_value("24")
    search = editor.get_by_label("Search settings")
    search.fill("WanderingHordeEnemyRange")
    expect(editor.get_by_role("slider")).to_have_count(2)
    editor.get_by_role("button", name="Wandering Horde Enemies details").click()
    maximum.fill("")
    maximum.press_sequentially("20")
    expect(minimum).to_have_value("5")
    expect(editor.get_by_text("Base 5 + extra 15", exact=True)).to_be_visible()
    filtering = editor.get_by_label("Filter settings")
    filtering.select_option("changed")
    expect(maximum).to_have_value("20")
    minimum.fill("21")
    expect(maximum).to_have_value("21")
    expect(editor.get_by_text("Base 21 + extra 0", exact=True)).to_be_visible()
    maximum.fill("3")
    expect(minimum).to_have_value("3")
    editor.get_by_role("button", name="Undo Wandering Horde Enemies").click()
    expect(count).to_have_count(0)
    filtering.select_option("all")
    expect(minimum).to_have_value("5")
    expect(maximum).to_have_value("15")
    save = editor.get_by_role("button", name="Save", exact=True)
    minimum.fill("65")
    expect(maximum).to_have_value("15")
    minimum.blur()
    minimum.fill("5")
    maximum.fill("65")
    expect(save).to_be_disabled()
    editor.get_by_role("button", name="Undo Wandering Horde Enemies").hover()
    expect(editor.get_by_text("Maximum · Enter at most 64")).to_be_visible()
    expect(maximum).to_have_accessible_description("Maximum · Enter at most 64")
    editor.get_by_role("button", name="Review invalid settings").click()
    expect(maximum).to_be_focused()
    filtering.select_option("all")
    count.get_by_role("slider", name="Maximum").press("End")
    expect(maximum).to_have_value("64")
    minimum.fill("60")
    search.fill("")
    timer.get_by_label("Minimum", exact=True).fill("17")
    timer.get_by_label("Maximum", exact=True).fill("26")
    expect(editor.get_by_text("2 unsaved")).to_be_visible()
    editor.get_by_role("button", name="Wandering Horde Enemies details").click()
    editor.get_by_role("button", name="Wandering Horde Frequency details").click()
    expect(editor.get_by_text("Base 60 + extra 4", exact=True)).to_be_visible()
    expect(editor.get_by_text("Base 17 + extra 9", exact=True)).to_be_visible()
    assert _submit_settings(page, save).values == {
        "WanderingHordeEnemyCount": "60", "WanderingHordeEnemyRange": "4",
        "WanderingHordeFrequency": "17", "WanderingHordeRange": "9",
    }
    expect(editor.locator("footer").get_by_text("Saved", exact=True)).to_be_visible()
    editor.get_by_role("button", name="Reload", exact=True).click()
    expect(editor.get_by_text("Reloaded from disk")).to_be_visible()
    expect(minimum).to_have_value("60")
    expect(maximum).to_have_value("64")
    expect(timer.get_by_label("Maximum", exact=True)).to_have_value("26")


def test_horde_range_errors_follow_each_endpoint(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=settings&search=WanderingHordeEnemyRange")
    editor = page.get_by_role("tabpanel", name="Settings")
    count = editor.get_by_role("group", name="Wandering Horde Enemies", exact=True)
    minimum = count.get_by_label("Minimum", exact=True)
    maximum = count.get_by_label("Maximum", exact=True)
    minimum.fill("bad")
    maximum.focus()
    expect(editor.get_by_role("alert")).to_have_count(0)
    maximum.fill("65")
    expect(minimum).to_have_attribute("aria-invalid", "true")
    expect(maximum).to_have_attribute("aria-invalid", "true")
    expect(editor.get_by_role("alert")).to_have_text("Maximum · Enter at most 64")
    minimum.focus()
    expect(editor.get_by_role("alert")).to_have_text("Minimum · Enter a whole number")
    minimum.fill("6")
    expect(editor.get_by_role("alert")).to_have_count(0)
    expect(minimum).to_have_attribute("aria-invalid", "false")
    editor.get_by_role("button", name="Review invalid settings").click()
    expect(maximum).to_be_focused()
    expect(editor.get_by_role("alert")).to_have_text("Maximum · Enter at most 64")
    maximum.fill("20")
    expect(editor.get_by_role("button", name="Save", exact=True)).to_be_enabled()


def test_app_settings_rejected_horde_extra_marks_range(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=settings")
    editor = _all_settings(page)
    count = editor.get_by_role("group", name="Wandering Horde Enemies", exact=True)
    minimum = count.get_by_label("Minimum", exact=True)
    maximum = count.get_by_label("Maximum", exact=True)
    maximum.fill("22")
    issue = {"loc": ["values", "WanderingHordeEnemyRange"], "msg": "Extra rejected."}
    page.route("**/settings", lambda route: route.fulfill(status=400, json={"detail": [issue]}))
    save = editor.get_by_role("button", name="Save", exact=True)
    save.click()
    expect(minimum).to_have_attribute("aria-invalid", "true")
    expect(maximum).to_have_attribute("aria-invalid", "true")
    expect(save).to_be_disabled()
    expect(maximum).to_have_value("22")
    editor.get_by_label("Search settings").fill("password")
    expect(count).to_have_count(0)
    editor.get_by_role("button", name="Review invalid settings").click()
    expect(minimum).to_be_focused()
    maximum.fill("20")
    expect(minimum).to_have_attribute("aria-invalid", "false")
    expect(save).to_be_enabled()


@pytest.mark.parametrize("state", ["open", "loading", "interrupted"])
def test_app_settings_rejected_rule_highlights_exact_input(
    workspace_preview: str, page: Page, state: Literal["open", "loading", "interrupted"],
) -> None:
    from playwright.sync_api import expect

    from apps.minecraft.computercraft import RULES_KEY

    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=settings&rows=8")
    editor = page.get_by_role("tabpanel", name="Settings")
    host = editor.get_by_role("group", name="Rule 2", exact=True).get_by_label("host")
    if state == "open":
        _all_settings(page).get_by_role("button", name="Edit rules").click()
        host.fill("api.test")
    else:
        editor.get_by_label("Search settings").fill("max-players")
        editor.get_by_label("Max Players numeric value", exact=True).fill("25")
    issue = {"loc": ["structured", "changes", RULES_KEY, "value", 1, "host"], "msg": "Host rejected."}
    page.route("**/settings", lambda route: route.fulfill(status=400, json={"detail": [issue]}))
    save = editor.get_by_role("button", name="Save", exact=True)
    save.click()
    review = editor.get_by_role("button", name="Review invalid settings")
    if state == "open":
        expect(host).to_have_value("api.test")
        expect(host).to_have_attribute("aria-invalid", "true")
        review.click()
    else:
        pending = _hold_request(page, "**/assets/StructuredInput-*.js", review.click)
        expect(editor.locator(".nested").get_by_role("status")).to_contain_text("Loading")
        tab = page.get_by_role("tab", name="Settings")
        if state == "interrupted":
            tab.focus()
        pending.continue_()
        if state == "interrupted":
            expect(host).to_have_attribute("aria-invalid", "true")
            expect(tab).to_be_focused()
            review.click()
    expect(host).to_be_focused()
    expect(host).to_be_in_viewport()
    expect(editor.get_by_text("Rule 2 · host · Host rejected.", exact=True)).to_be_visible()
    expect(save).to_be_disabled()
    host.fill("api.example.test")
    expect(save).to_be_enabled()


def test_app_settings_conditions_drop_inactive_world_edits(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=settings")
    editor = _all_settings(page)
    world = editor.get_by_label("Active World Save", exact=True)
    name = editor.get_by_label("Fresh Save Name", exact=True)
    size = editor.get_by_label("World Gen Size", exact=True)
    seed = editor.get_by_label("World Gen Seed", exact=True)
    save = editor.get_by_role("button", name="Save", exact=True)
    expect(name).to_be_disabled()
    expect(seed).to_be_disabled()
    expect(size).to_be_disabled()
    editor.get_by_role("button", name="World Gen Seed details").click()
    expect(editor.get_by_text("New worlds only", exact=True)).to_be_visible()
    expect(editor.get_by_text("Choose a fresh-world option", exact=False)).to_be_visible()
    original = world.input_value()
    stored_seed = seed.input_value()
    world.select_option("new-rwg")
    name.fill("Example")
    seed.fill("Local only")
    warning = editor.get_by_text("Changing Active World Save discards edits", exact=False)
    expect(warning).to_be_visible()
    size.click()
    page.get_by_role("dialog", name="World Gen Size").get_by_role("button", name="8192", exact=False).click()
    world.select_option(label="Test World / Fresh Characters")
    expect(size).to_be_disabled()
    expect(seed).to_have_value(stored_seed)
    expect(name).to_have_value("Example")
    world.select_option(original)
    expect(name).to_have_value("Review")
    expect(warning).to_have_count(0)
    expect(save).to_be_disabled()
    world.select_option("new-rwg")
    expect(seed).to_have_value(stored_seed)
    name.fill("NewSave")
    assert _submit_settings(page, save).values == {"GameWorld": "new-rwg", "GameName": "NewSave"}
    expect(editor.locator("footer").get_by_text("Saved", exact=True)).to_be_visible()


def test_fresh_world_restores_the_loaded_name_after_a_pending_save_selection(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=settings&pending_save=1")
    editor = _all_settings(page)
    world = editor.get_by_label("Active World Save", exact=True)
    name = editor.get_by_label("Fresh Save Name", exact=True)
    expect(name).to_have_value("Other")
    expect(name).to_be_disabled()
    world.select_option("new-rwg")
    expect(name).to_have_value("Review")
    name.fill("Other")
    editor.get_by_role("button", name="Undo Fresh Save Name").click()
    expect(name).to_have_value("Review")
    world.select_option(label="Navezgane / Other")
    expect(name).to_have_value("Other")
    world.select_option("new-rwg")
    edit = _submit_settings(page, editor.get_by_role("button", name="Save all", exact=True))
    assert edit.values == {"GameWorld": "new-rwg"}
    expect(editor.locator("footer").get_by_text("Saved", exact=True)).to_be_visible()
    editor.get_by_role("button", name="Reload").click()
    expect(editor.get_by_text("Reloaded from disk", exact=True)).to_be_visible()
    expect(name).to_have_value("Review")


def test_app_settings_block_and_preserve_world_specific_edits(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    page.goto(f"{workspace_preview}/?app_name=minecraft&tab=settings")
    editor = _all_settings(page)
    level = editor.get_by_label("Level Name", exact=True)
    enabled = editor.get_by_role("checkbox", name="Http Enabled", exact=True)
    save = editor.get_by_role("button", name="Save", exact=True)
    editor.get_by_label("Max Players numeric value", exact=True).fill("25")
    expect(editor.get_by_role("slider", name="Max Players", exact=True)).to_have_attribute("aria-valuetext", "Custom 25")
    enabled.press("Space")
    editor.get_by_role("button", name="Edit rules").click()
    host = editor.get_by_role("group", name="Rule 1", exact=True).get_by_label("host")
    back = editor.get_by_role("button", name="All settings")
    rules = editor.get_by_role("button", name="Edit rules")
    host.fill("bad host")
    back.click()
    level.fill("other")
    editor.get_by_role("button", name="Review invalid settings").click()
    expect(level).to_be_focused()
    level.fill("world")
    rules.click()
    expect(host).to_have_value("bad host")
    host.fill("example.test")
    back.click()
    level.fill("other")
    rules.click()
    expect(host).to_be_disabled()
    back.click()
    expect(enabled).to_be_disabled()
    expect(save).to_be_disabled()
    expect(editor.get_by_text("Resolve edits tied to Level Name", exact=False)).to_be_visible()
    editor.get_by_role("button", name="Undo Level Name change").click()
    expect(level).to_have_value("world")
    rules.click()
    expect(host).to_have_value("example.test")
    back.click()
    expect(enabled).not_to_be_checked()
    expect(save).to_be_enabled()
    level.fill("other")
    editor.get_by_role("button", name="Discard conflicting edits").click()
    rules.click()
    expect(host).to_have_value("$private")
    back.click()
    expect(enabled).to_be_checked()
    source = editor.get_by_label("Source", exact=True)
    group = editor.get_by_label("Settings group")
    source.select_option(label="ComputerCraft")
    group.select_option(label="HTTP & Proxy")
    expect(enabled).to_be_visible()
    expect(rules).to_be_visible()
    edit = _submit_settings(page, save)
    assert edit.values == {"level-name": "other", "max-players": "25"} and edit.structured is None
    expect(editor.locator("footer").get_by_text("Saved", exact=True)).to_be_visible()
    expect(enabled).to_have_count(0)
    expect(source).to_have_count(0)
    expect(group.locator("option:checked")).to_have_text("All groups")
    expect(level).to_have_value("other")


def _open_structured_editor(workspace_preview: str, page: Page, field: StructuredField) -> Locator:
    from apps._setting_models import StructuredSettings
    from web_api.workspace_shell import AppSettings

    listing = AppSettings(
        revision="0" * 64, settings=(), pending_change_count=0, can_save=True, can_reload=True,
        structured=StructuredSettings(version=1, fields=(field,)),
    )
    page.route("**/settings", lambda route: route.fulfill(json=listing.model_dump(mode="json")))
    page.goto(f"{workspace_preview}/?app_name=editable&tab=settings")
    editor = page.get_by_role("tabpanel", name="Settings")
    editor.get_by_role("button", name=re.compile(r"^Edit ")).click()
    return editor


@pytest.mark.parametrize("width", [360, 1280])
def test_fixed_tuple_inputs_and_mixed_colour_ranges(workspace_preview: str, page: Page, width: int) -> None:
    from playwright.sync_api import expect

    from checks.app_settings_helpers import tuple_fixture

    page.set_viewport_size({"width": width, "height": 860})
    field = tuple_fixture()
    editor = _open_structured_editor(workspace_preview, page, field)
    coordinates = editor.get_by_role("group", name="position", exact=True)
    tint = editor.get_by_role("group", name="tint", exact=True)
    preview = editor.get_by_role("img", name="tint preview")
    save = editor.get_by_role("button", name="Save", exact=True)
    expect(coordinates.get_by_role("button")).to_have_count(0)
    expect(tint.get_by_role("button")).to_have_count(0)
    expect(coordinates.get_by_label("X", exact=True)).to_have_value("12.5")
    assert coordinates.get_by_role("spinbutton").evaluate_all(
        "inputs => new Set(inputs.map(input => input.getBoundingClientRect().top)).size === 1"
    )
    expect(preview).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    coordinates.get_by_label("Y", exact=True).fill("-3.125")
    alpha = tint.get_by_label("Alpha", exact=True)
    assert_connected(tint.locator(".track").last, alpha, stacked=width == 360)
    alpha.fill("2")
    expect(save).to_be_disabled()
    expect(preview).to_have_count(0)
    expect(editor.get_by_role("alert")).to_contain_text("tint · Alpha")
    alpha.fill("0.25")
    tint.get_by_label("Blue", exact=True).fill("0")
    expect(preview).to_have_css("--preview-color", "color(srgb 1 0 0 / 0.25)")
    editor.get_by_role("button", name="Set value for offset").click()
    offset = editor.get_by_role("group", name="offset", exact=True)
    expect(offset.get_by_role("spinbutton")).to_have_count(3)
    expect(offset.get_by_label("Z", exact=True)).to_have_value("0")
    editor.get_by_role("button", name="Set null").click()
    expect(offset).to_have_count(0)
    edit = _submit_settings(page, save)
    assert edit.structured and edit.structured.changes[field.key].model_dump() == {
        "op": "set", "value": {"position": [12.5, -3.125, 7], "tint": [255, 0, 0, 0.25], "offset": None},
    }


@pytest.mark.parametrize("limit", [None, 60])
def test_range_tuple_tracks_crossed_endpoints(workspace_preview: str, page: Page, limit: int | None) -> None:
    from playwright.sync_api import expect

    from checks.app_settings_helpers import range_fixture

    field = range_fixture(maximum=limit)
    editor = _open_structured_editor(workspace_preview, page, field)
    timer = editor.get_by_role("group", name=field.label, exact=True)
    minimum = timer.get_by_label("Minimum", exact=True)
    maximum = timer.get_by_label("Maximum", exact=True)
    expect(minimum).to_have_value("1.5")
    expect(maximum).to_have_value("3")
    expect(timer.get_by_role("slider")).to_have_count(2)
    lower = timer.get_by_role("slider", name="Minimum")
    if limit is None:
        expect(lower).to_be_disabled()
    else:
        lower.press("ArrowRight")
        expect(minimum).to_have_value("2")
        minimum.fill("1.5")
    expect(editor.get_by_text("seconds", exact=True)).to_be_visible()
    save = editor.get_by_role("button", name="Save", exact=True)
    minimum.fill("3.75")
    expect(maximum).to_have_value("3")
    expect(timer.get_by_role("alert")).to_contain_text("Minimum")
    expect(save).to_be_disabled()
    if limit is not None:
        # The native step rounds 3.75 to 4. The visible minimum is still at 3.75, past the maximum.
        grip = timer.locator(".grip.lower").bounding_box()
        assert grip
        page.mouse.click(grip["x"] + grip["width"] / 2, grip["y"] + grip["height"] / 2)
        expect(lower).to_be_focused()
        expect(minimum).to_have_value("3.75")
        expect(maximum).to_have_value("3")
    minimum.blur()
    expect(timer.get_by_role("alert")).to_have_count(0)
    minimum.fill("4.5")
    expect(maximum).to_have_value("4.5")
    minimum.press("ArrowDown")
    expect(minimum).to_have_value("4")
    expect(maximum).to_have_value("4.5")
    maximum.fill("")
    expect(save).to_be_disabled()
    maximum.fill("0.5")
    expect(minimum).to_have_value("0.5")
    edit = _submit_settings(page, save)
    assert edit.structured and edit.structured.changes[field.key].model_dump() == {
        "op": "set", "value": [0.5, 0.5],
    }


def test_decimal_sliders_need_reachable_endpoints(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._structured_settings import StructuredField, project_setting_schema

    interval = {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1}
    field = StructuredField(
        key="weights", label="Weights", group_label="Example", description="Decimal weights",
        permission_level="admin", can_edit=True, value={"free": 0.5, "stepped": 0.5, "optional": 0.4},
        shape=project_setting_schema({
            "type": "object", "required": ["free", "stepped"],
            "properties": {
                "free": interval, "stepped": {**interval, "multipleOf": 0.25},
                "optional": {
                    "anyOf": [{"type": "number", "minimum": 0.3, "maximum": 1, "multipleOf": 0.1}, {"type": "null"}],
                    "x-null-label": "Default",
                },
            },
        }),
    )
    editor = _open_structured_editor(workspace_preview, page, field)
    expect(editor.get_by_role("slider", name="free slider")).to_be_disabled()
    exact = editor.get_by_role("spinbutton", name="free")
    exact.fill("0")
    expect(exact).to_have_attribute("aria-invalid", "true")
    exact.fill("0.123")
    stepped = editor.get_by_role("slider", name="stepped slider")
    stepped.press("Home")
    expect(editor.get_by_role("spinbutton", name="stepped")).to_have_value("0.25")
    stepped.press("End")
    expect(editor.get_by_role("spinbutton", name="stepped")).to_have_value("0.75")
    optional = editor.get_by_role("slider", name="optional slider")
    optional.press("Home")
    expect(editor.get_by_role("spinbutton", name="optional")).to_have_value("")
    optional.press("ArrowRight")
    expect(editor.get_by_role("spinbutton", name="optional")).to_have_value("0.3")
    optional.press("ArrowLeft")
    edit = _submit_settings(page, editor.get_by_role("button", name="Save", exact=True))
    assert edit.structured and edit.structured.changes[field.key].model_dump() == {
        "op": "set", "value": {"free": 0.123, "stepped": 0.75, "optional": None},
    }


def test_range_sliders_respect_individual_limits_and_steps(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from checks.app_settings_helpers import range_fixture

    field = range_fixture(maximum=10)
    assert field.shape.positions
    low, high = field.shape.positions
    upper = high.model_copy(update={"shape": high.shape.model_copy(update={"minimum": "2", "step": "1"})})
    shape = field.shape.model_copy(update={"positions": (low, upper)})
    editor = _open_structured_editor(workspace_preview, page, field.model_copy(update={"shape": shape}))
    editor.get_by_role("slider", name="Minimum").press("ArrowLeft")
    expect(editor.get_by_label("Minimum", exact=True)).to_have_value("1")
    editor.get_by_role("slider", name="Maximum").press("Home")
    expect(editor.get_by_label("Maximum", exact=True)).to_have_value("2")
    expect(editor.get_by_role("button", name="Save", exact=True)).to_be_enabled()


@pytest.mark.parametrize("fixed", [0, 1])
def test_range_with_one_fixed_endpoint(workspace_preview: str, page: Page, fixed: int) -> None:
    from playwright.sync_api import expect

    from checks.app_settings_helpers import range_fixture

    field = range_fixture(maximum=10)
    assert field.shape.positions
    positions = list(field.shape.positions)
    position = positions[fixed]
    bound = ("1.5", "3")[fixed]
    limits = position.shape.model_copy(update={"minimum": bound, "maximum": bound})
    positions[fixed] = position.model_copy(update={"shape": limits})
    shape = field.shape.model_copy(update={"positions": tuple(positions)})
    editor = _open_structured_editor(workspace_preview, page, field.model_copy(update={"shape": shape}))
    track = editor.locator(".track")
    sliders = track.get_by_role("slider")
    expect(sliders.nth(fixed)).to_be_disabled()
    movable = sliders.nth(1 - fixed)
    expect(movable).to_be_enabled()
    track.click(position={"x": 1, "y": 10} if fixed else None)
    expect(movable).to_be_focused()
    expect(movable).to_have_value("0" if fixed else "5")
    expect(sliders.nth(fixed)).to_have_value(bound)


def test_conditional_properties_change_only_their_own_row(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from checks.app_settings_helpers import conditional_fixture

    editor = _open_structured_editor(workspace_preview, page, conditional_fixture())
    first = editor.get_by_role("group", name="Rule 1", exact=True)
    second = editor.get_by_role("group", name="Rule 2", exact=True)
    first.get_by_label("enabled").uncheck()
    expect(first.get_by_label("item", exact=True)).to_have_count(0)
    first.get_by_label("message").fill("Disabled")
    expect(second.get_by_label("message")).to_have_value("None")
    second.get_by_label("enabled").check()
    expect(second.get_by_label("count", exact=True)).to_have_value("1")
    second.get_by_label("item", exact=True).fill("stone")
    edit = _submit_settings(page, editor.get_by_role("button", name="Save", exact=True))
    assert edit.structured and edit.structured.changes["rewards"].model_dump() == {
        "op": "set", "value": [{"enabled": False, "message": "Disabled"}, {"enabled": True, "item": "stone", "count": 1}],
    }


def test_app_settings_tagged_variant_switch(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from checks.app_settings_helpers import variant_fixture

    editor = _open_structured_editor(workspace_preview, page, variant_fixture())
    row = editor.get_by_role("group", name="Item 1", exact=True)
    row.get_by_label("name", exact=True).fill("Shared")
    row.get_by_label("Item 1 mode").select_option("generate")
    expect(row.get_by_label("file", exact=True)).to_have_count(0)
    expect(row.get_by_label("name", exact=True)).to_have_value("Shared")
    row.get_by_label("seed", exact=True).fill("18446744073709551615")
    edit = _submit_settings(page, editor.get_by_role("button", name="Save", exact=True))
    assert edit.structured and edit.structured.changes["worlds"].model_dump() == {
        "op": "set", "value": [{"mode": "generate", "name": "Shared", "seed": "18446744073709551615"}],
    }


def test_app_settings_named_null_keeps_empty_and_missing_values_distinct(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._structured_settings import StructuredField, project_setting_schema

    field = StructuredField(
        key="labels", label="Labels", group_label="Example", description="Fallback labels",
        permission_level="admin", can_edit=True, value={"prefix": "Player", "suffix": None},
        shape=project_setting_schema({
            "type": "object", "required": ["prefix", "suffix"],
            "properties": {
                "prefix": {"anyOf": [{"type": "string"}, {"type": "null"}], "x-null-label": "Inherit"},
                "suffix": {
                    "anyOf": [{"type": "string", "enum": ["", "Guest"]}, {"type": "null"}],
                    "x-null-label": "Automatic",
                },
                "note": {"anyOf": [{"type": "string"}, {"type": "null"}], "x-null-label": "Default"},
            },
        }),
    )
    editor = _open_structured_editor(workspace_preview, page, field)
    expect(editor.get_by_text("Unset", exact=True)).to_be_visible()
    editor.get_by_role("button", name="Set Inherit").click()
    editor.get_by_role("button", name="Set value for suffix").click()
    expect(editor.get_by_label("suffix")).to_have_value("")
    edit = _submit_settings(page, editor.get_by_role("button", name="Save", exact=True))
    assert edit.structured and edit.structured.changes[field.key].model_dump() == {
        "op": "set", "value": {"prefix": None, "suffix": ""},
    }


def test_compact_rows_keep_unset_and_explicit_null_separate(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._structured_settings import StructuredField, project_setting_schema

    field = StructuredField(
        key="limits", label="Limits", group_label="Example", description="Per-player limits",
        permission_level="admin", can_edit=True, value=[{"limit": 5}, {}],
        shape=project_setting_schema({
            "type": "array", "x-item-label": "Player",
            "items": {"type": "object", "properties": {
                "limit": {"anyOf": [{"type": "integer"}, {"type": "null"}], "x-null-label": "Unlimited"},
            }},
        }),
    )
    editor = _open_structured_editor(workspace_preview, page, field)
    first = editor.get_by_role("group", name="Player 1")
    second = editor.get_by_role("group", name="Player 2")
    first.get_by_role("button", name="Unset").click()
    expect(first.get_by_label("limit", exact=True)).to_have_attribute("placeholder", "Unset")
    second.get_by_role("button", name="Set Unlimited").click()
    expect(second.get_by_label("limit", exact=True)).to_have_attribute("placeholder", "Unlimited")
    edit = _submit_settings(page, editor.get_by_role("button", name="Save", exact=True))
    assert edit.structured and edit.structured.changes[field.key].model_dump() == {
        "op": "set", "value": [{}, {"limit": None}],
    }


def test_app_settings_generic_nested_form(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect
    from pydantic import BaseModel, TypeAdapter

    from apps._structured_settings import StructuredField, project_setting_schema

    class Rule(BaseModel):
        host: str
        limits: dict[str, int]
        note: str | None = None

    field = StructuredField(
        key="example.rules", label="Example rules", group_label="Example", description="Ordered rules",
        permission_level="admin", can_edit=True, shape=project_setting_schema(TypeAdapter(list[Rule]).json_schema()),
        value=[{"host": "first", "limits": {"count": 1}, "note": "hello"}],
    )
    editor = _open_structured_editor(workspace_preview, page, field)
    editor.get_by_role("button", name="Set null").click()
    editor.get_by_label("limits key").fill("count")
    add = editor.get_by_role("button", name="Add entry")
    expect(add).to_be_disabled()
    editor.get_by_label("limits key").fill("rate")
    add.click()
    editor.get_by_label("rate", exact=True).fill("7")
    editor.get_by_role("button", name="Add item").click()
    editor.get_by_label("host", exact=True).last.fill("second")
    editor.get_by_role("button", name="Move up").last.click()
    expect(editor.get_by_label("host", exact=True).first).to_have_value("second")
    edit = _submit_settings(page, editor.get_by_role("button", name="Save", exact=True))
    assert edit.structured and edit.structured.changes[field.key].model_dump() == {
        "op": "set", "value": [{"host": "second", "limits": {}},
                               {"host": "first", "limits": {"count": 1, "rate": 7}, "note": None}],
    }


@pytest.mark.parametrize("width", [320, 1280])
def test_workspace_sandbox(workspace_preview: str, page: Page, width: int) -> None:
    from datetime import UTC, datetime, timedelta

    from playwright.sync_api import expect

    from apps._sandbox_models import (
        SandboxCodeEdit,
        SandboxCodeSettings,
        SevenDaysSandboxOption,
        SevenDaysSandboxOptionsSnapshot,
    )
    from web_api.workspace_shell import ConsoleCommand, WorkspaceSandbox

    page.set_viewport_size({"width": width, "height": 900})
    page.set_default_timeout(5000)
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    saved = SandboxCodeSettings(code="DEFAULT", revision="a" * 64, can_edit=True, settings_pending=False)
    received = SevenDaysSandboxOptionsSnapshot(
        schema_version=1, app_version="3.5", generated_at=datetime(2026, 12, 1, tzinfo=UTC), sandbox_code="CAPTURED",
        options=tuple(
            SevenDaysSandboxOption(
                section="General" if index < 5 else "Blood Moon",
                key="BlockDamage" if not index else f"Option{index}",
                value_index=10 if not index else 7, value_label="200%" if not index else "100%",
                default_index=7, default_label="100%",
            ) for index in range(10)
        ),
    )
    state = WorkspaceSandbox(snapshot=received, load_error=None, refresh=ConsoleCommand(action_key="request-options"))
    commands: list[ConsoleCommand] = []
    writes: list[SandboxCodeEdit] = []

    def reply(route: Route) -> None:
        commands.append(ConsoleCommand.model_validate_json(route.request.post_data_buffer or b""))
        route.fulfill(json={"success": True, "summary": "Requested", "text": None, "source_label": None})

    def code(route: Route) -> None:
        nonlocal saved
        if route.request.method == "POST":
            edit = SandboxCodeEdit.model_validate_json(route.request.post_data_buffer or b"")
            writes.append(edit)
            if edit.revision != saved.revision:
                route.fulfill(status=412, json={"detail": "Settings changed."})
                return
            saved = saved.model_copy(update={"code": edit.code, "revision": "b" * 64})
        route.fulfill(json=saved.model_dump())

    page.route("**/outdoor/sandbox", lambda route: route.fulfill(json=state.model_dump(mode="json")))
    page.route("**/outdoor/sandbox/code", code)
    page.route("**/outdoor/console", reply)
    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=sandbox&rows=8")
    panel = page.get_by_role("tabpanel", name="Sandbox")
    captured = panel.get_by_label("Captured Sandbox Code")
    draft = panel.get_by_label("Sandbox Code for next start")
    save = panel.get_by_role("button", name="Save code")
    refresh = panel.get_by_role("button", name="Refresh")
    expect(captured).to_have_value("CAPTURED")
    expect(captured).not_to_be_editable()
    expect(draft).to_have_value("DEFAULT")
    expect(refresh).to_be_disabled()
    assert not commands
    expect(panel.get_by_text("1–8 of 10")).to_be_visible()
    panel.get_by_role("button", name="Next page").click()
    expect(panel.get_by_text("9–10 of 10")).to_be_visible()
    panel.get_by_label("Rows per page").select_option("all")
    expect(panel.get_by_role("button", name=re.compile("Option8"))).to_be_focused()
    panel.get_by_label("Filter settings").select_option("different")
    panel.get_by_role("button", name=re.compile("Block Damage")).click()
    expect(panel.get_by_text("BlockDamage", exact=True)).to_be_visible()
    expect(panel.get_by_text("Captured index 10")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    panel.get_by_label("Search settings").fill("unknown")
    panel.get_by_role("button", name="Clear filters").click()
    panel.get_by_role("button", name="Use captured code").click()
    expect(draft).to_have_value("CAPTURED")
    assert not writes
    panel.get_by_role("button", name="Discard").click()
    draft.fill("  NEW  ")
    save.click()
    expect(panel.get_by_text("Saved for the next server start")).to_be_visible()
    assert writes == [SandboxCodeEdit(revision="a" * 64, code="NEW")]
    expect(captured).to_have_value("CAPTURED")
    draft.fill("DRAFT")
    panel.get_by_role("button", name=re.compile("Block Damage")).click()
    assert page.request.post(f"{workspace_preview}/running?app_name=outdoor").ok
    with page.expect_response("**/outdoor/sandbox"):
        refresh.click()
    expect(panel.get_by_text("Waiting for a complete reply", exact=False)).to_be_visible()
    expect(panel.get_by_text("Captured index 10")).to_be_visible()
    assert commands == [state.refresh]
    state = state.model_copy(update={"snapshot": received.model_copy(update={
        "generated_at": received.generated_at + timedelta(minutes=1), "sandbox_code": "LATEST", "options": (),
    })})
    expect(captured).to_have_value("LATEST")
    expect(panel.get_by_text("The server reported no sandbox options.")).to_be_visible()
    expect(draft).to_have_value("DRAFT")
    saved = saved.model_copy(update={"code": "EXTERNAL", "revision": "c" * 64})
    save.click()
    discard = panel.get_by_role("button", name="Discard & reload")
    expect(discard).to_be_visible()
    expect(save).to_be_disabled()
    expect(draft).to_have_value("DRAFT")
    page.route("**/outdoor/sandbox/code", lambda route: route.fulfill(status=503), times=1)
    discard.click()
    failure = error_toast(page, "Unable to load")
    expect(failure).to_contain_text("Sandbox Code")
    expect(panel.get_by_role("alert")).to_have_count(0)
    expect(draft).to_have_value("DRAFT")
    failure.get_by_role("button", name="Retry").click()
    expect(failure).to_have_count(0)
    expect(draft).to_have_value("DRAFT")
    discard.click()
    expect(draft).to_have_value("EXTERNAL")
    assert len(writes) == 2 and len(commands) == 1
    assert not errors


def test_sandbox_rechecks_permissions_and_settings_drafts(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    from apps._sandbox_models import SandboxCodeSettings
    from web_api.workspace_shell import ConsoleCommand, WorkspaceSandbox

    state = WorkspaceSandbox(snapshot=None, load_error=None, refresh=ConsoleCommand(action_key="request-options"))
    saved = SandboxCodeSettings(code="SAVED", revision="a" * 64, can_edit=True, settings_pending=False)
    page.route("**/outdoor/sandbox", lambda route: route.fulfill(json=state.model_dump(mode="json")))
    page.route("**/outdoor/sandbox/code", lambda route: route.fulfill(json=saved.model_dump()))
    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=sandbox")
    sandbox = page.get_by_role("tab", name="Sandbox")
    settings = page.get_by_role("tab", name="Settings")
    panel = page.get_by_role("tabpanel", name="Sandbox")
    draft = panel.get_by_label("Sandbox Code for next start")
    save = panel.get_by_role("button", name="Save code")
    expect(panel.get_by_text("No sandbox settings have been captured yet.")).to_be_visible()
    sandbox.hover()
    expect(page.get_by_role("tooltip")).to_have_text("Compare sandbox settings with the game defaults")
    expect(draft).to_be_editable()
    draft.fill("DRAFT")
    settings.click()
    page.route("**/outdoor/sandbox/code", lambda route: route.fulfill(status=503), times=1)
    sandbox.click()
    failure = error_toast(page, "Unable to load")
    expect(failure).to_contain_text("Sandbox Code")
    expect(panel.get_by_role("alert")).to_have_count(0)
    expect(draft).to_have_value("DRAFT")
    failure.get_by_role("button", name="Dismiss notification").click()
    panel.get_by_role("button", name="Retry next start code").click()
    expect(draft).to_be_editable()
    expect(draft).to_have_value("DRAFT")
    settings.click()
    editor = _all_settings(page)
    editor.get_by_label("Active World Save", exact=True).select_option("new-rwg")
    sandbox.click()
    expect(draft).to_have_value("DRAFT")
    expect(panel.get_by_text("Save or discard your Settings edits", exact=False)).to_be_visible()
    expect(save).to_be_disabled()
    settings.click()
    expect(editor.get_by_label("Active World Save", exact=True)).to_have_value("new-rwg")
    editor.get_by_role("button", name="Discard", exact=True).click()
    saved = saved.model_copy(update={"settings_pending": True})
    sandbox.click()
    expect(panel.get_by_text("Resolve pending Settings edits first.")).to_be_visible()
    expect(save).to_be_disabled()
    settings.click()
    saved = saved.model_copy(update={"settings_pending": False, "can_edit": False})
    sandbox.click()
    expect(draft).to_have_value("SAVED")
    expect(draft).not_to_be_editable()
    expect(save).to_have_count(0)


def test_sandbox_visitor_reads_only_the_capture(workspace_preview: str, page: Page) -> None:
    from playwright.sync_api import expect

    def visitor(route: Route) -> None:
        response = route.fetch()
        config = response.json()
        config["tabs"] = [tab for tab in config["tabs"] if tab["id"] in {"mods", "map", "sandbox", "names", "chat"}]
        route.fulfill(response=response, json=config)

    requests: list[str] = []
    page.on("request", lambda request: requests.append(request.url))
    page.route("**/outdoor/config", visitor)
    page.route("**/outdoor/sandbox", lambda route: route.fulfill(json={
        "snapshot": None, "refresh": None, "load_error": "Unreadable capture",
    }))
    page.goto(f"{workspace_preview}/?app_name=outdoor&tab=sandbox")
    panel = page.get_by_role("tabpanel", name="Sandbox")
    expect(panel.get_by_text("Unreadable capture")).to_be_visible()
    expect(panel.get_by_role("button", name="Refresh")).to_have_count(0)
    expect(panel.get_by_label("Sandbox Code for next start")).to_have_count(0)
    assert not any(url.endswith("/sandbox/code") for url in requests)


@pytest.mark.parametrize("width", [320, 1280])
def test_workspace_map(workspace_preview: str, page: Page, width: int, tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from playwright.sync_api import expect

    from apps._map_models import MapAnnotationDraft, MapAnnotationEdit
    from checks.sevendays_helpers import browser_map

    api, base = browser_map(tmp_path)
    actor = "2"
    page.set_viewport_size({"width": width, "height": 860})
    page.set_default_timeout(4000)
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    panel = page.get_by_role("region", name="World map")
    canvas = panel.get_by_role("region", name="Terrain")
    index = panel.get_by_role("complementary", name="Map index")

    def button(name: str) -> Locator:
        return panel.get_by_role("button", name=name, exact=True)

    with TestClient(api) as node:
        def serve(route: Route) -> None:
            request = route.request
            suffix = request.url.partition("/map/")[2]
            response = node.request(
                request.method, f"{base}/{suffix}", content=request.post_data_buffer,
                headers={"test-user": actor, "content-type": "application/json"},
            )
            route.fulfill(status=response.status_code, body=response.content, content_type=response.headers["content-type"])

        page.route("**/map/**", serve)
        page.route(
            "**/map/manifest",
            lambda route: route.fulfill(json={"readiness": "disabled", "worlds": [], "initial_world_name": None}),
            times=1,
        )
        page.goto(f"{workspace_preview}/?app_name=outdoor&tab=map")
        expect(page.get_by_role("tablist", name="App sections").get_by_role("tab")).to_have_text(
            ["Mods", "Map", "Sandbox", "Names", "Settings", "Saves", "Configs", "Console", "Chat"]
        )
        button("Fullscreen").click()
        expect(button("Exit fullscreen")).to_be_visible()
        button("Open Settings").click()
        expect(page.get_by_role("tab", name="Settings", exact=True)).to_have_attribute("aria-selected", "true")
        page.get_by_role("tab", name="Map", exact=True).click()
        expect(button("Fullscreen")).to_be_visible()
        expect(panel).to_be_visible()
        expect(canvas.locator(".leaflet-tile img").first).to_be_visible()
        expect(panel.get_by_text("Kotavu County / The Leg")).to_be_visible()
        button("Map index").click()
        if width > 720:
            button("Pin index").click()
            page.reload()
            expect(index).to_be_visible()
        else:
            button("Close index").click()
        expect(canvas.locator(".leaflet-tile img").first).to_be_visible()
        button("Point").click()
        canvas.click()
        label = panel.get_by_role("textbox", name="Point label")
        label.fill("Hilltop base")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.get_by_role("tab", name="Console").click()
        page.get_by_role("tab", name="Map", exact=True).click()
        expect(label).to_have_value("Hilltop base")
        button("Save").click()
        pin = canvas.get_by_role("button", name="Hilltop base")
        expect(pin).to_be_visible()
        if width > 720:
            tooltip = canvas.get_by_text("Hilltop base", exact=True)
            scale = panel.locator(".scale")
            before_zoom = scale.inner_text()
            button("Zoom in").click()
            expect(scale).not_to_have_text(before_zoom)
            pin_box, label_box = pin.bounding_box(), tooltip.bounding_box()
            assert pin_box and label_box
            assert label_box["x"] + label_box["width"] / 2 == pytest.approx(
                pin_box["x"] + pin_box["width"] / 2, abs=1,
            )
            assert label_box["y"] + label_box["height"] <= pin_box["y"]
            tooltip.evaluate("element => element.dataset.preserved = 'yes'")
            button("Pin index").click()
            expect(button("Pin index")).to_have_attribute("aria-pressed", "false")
            button("Pin index").click()
            expect(tooltip).to_have_attribute("data-preserved", "yes")
            tooltip.click()
        else:
            pin.click()
        button("Edit").click()
        label.fill("Coal mine")
        button("Move").click()
        canvas.click(position={"x": 95, "y": 115})
        page.route("**/edit", lambda route: route.fulfill(status=412, json={"detail": "Stale revision"}), times=1)
        button("Save").click()
        expect(button("Save as new")).to_be_visible()
        label.press("Enter")
        expect(label).to_have_value("Coal mine")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        button("Save as new").click()
        expect(pin).to_be_visible()
        canvas.get_by_role("button", name="Coal mine").click()
        button("Delete").click()
        button("Confirm delete").click()
        expect(canvas.get_by_role("button", name="Coal mine")).to_have_count(0)
        button("Line").click()
        canvas.click(position={"x": 95, "y": 120})
        canvas.click(position={"x": 165, "y": 152})
        expect(canvas.locator(".leaflet-tile img").first).to_be_visible()
        button("Finish").click()
        panel.get_by_role("textbox", name="Line label").fill("Supply run")
        with page.expect_request(lambda req: req.url.endswith("/annotations") and req.method == "POST") as create:
            button("Save").click()
        assert create.value.post_data
        line = MapAnnotationDraft.model_validate_json(create.value.post_data)
        expect(canvas.get_by_text("Supply run")).to_be_visible()
        if width <= 720:
            button("Map index").click()
        index.get_by_role("button", name=re.compile("Supply run")).click()
        button("Edit").click()
        button("Reshape").click()
        handle = canvas.get_by_role("button", name="Drag point 1")
        handle.hover()
        box = handle.bounding_box()
        assert box
        page.mouse.down()
        page.mouse.move(box["x"] + 40, box["y"] + 12, steps=8)
        page.mouse.up()
        button("Finish").click()
        panel.get_by_role("textbox", name="Line label").fill("Updated line")
        with page.expect_request("**/edit") as edit:
            button("Save").click()
        expect(canvas.get_by_text("Updated line")).to_be_visible()
        assert edit.value.post_data
        change = MapAnnotationEdit.model_validate_json(edit.value.post_data)
        assert change.revision == 1
        assert change.draft.points[0] != line.points[0]
        assert change.draft.points[1:] == line.points[1:]
        button("Go to coordinates").click()
        north = panel.get_by_role("textbox", name="North", exact=False)
        north.fill("invalid")
        panel.get_by_role("textbox", name="East", exact=False).fill("-192")
        button("Go").click()
        coordinates_error = error_toast(page, "Map")
        expect(coordinates_error).to_contain_text("Enter valid north/east coordinates")
        page.keyboard.press("Escape")
        expect(north).to_have_count(0)
        expect(coordinates_error).to_have_count(0)
        button("Go to coordinates").click()
        north.fill("448")
        button("Go").click()
        button("Map options").click()
        labels = panel.get_by_role("radiogroup", name="Map labels")
        labels.click()
        labels.click()
        expect(labels.get_by_role("radio", name="Selected")).to_be_checked()
        expect(canvas.get_by_text("Updated line")).to_have_count(0)
        button("Map options").click()
        button("Fullscreen").click()
        button("Exit fullscreen").click()
        link = panel.get_by_role("link", name="Pop out")
        expect(link).to_have_attribute("href", re.compile("popout=map"))
        actor = "1"
        href = link.get_attribute("href")
        assert href
        page.goto(href)
        expect(page.get_by_role("tablist", name="App sections")).to_have_count(0)
        expect(panel.get_by_role("link", name="Open app")).to_be_visible()
        if width <= 720:
            button("Map index").click()
        expect(index.get_by_text("Updated line")).to_be_visible()
        expect(button("Point")).to_have_count(0)
        expect(canvas.get_by_text("Updated line")).to_have_count(0)
        index.get_by_role("button", name=re.compile("Updated line")).click()
        expect(button("Done")).to_be_visible()
        expect(button("Edit")).to_have_count(0)
        expect(button("Delete")).to_have_count(0)
        assert not errors
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def _serve_preview(port: int) -> None:
    import asyncio
    from dataclasses import replace
    from functools import partial
    from tempfile import TemporaryDirectory, mkdtemp
    from unittest.mock import AsyncMock, Mock, patch

    import uvicorn
    from fastapi import FastAPI
    from fastapi.responses import RedirectResponse, StreamingResponse
    from fastapi.staticfiles import StaticFiles
    from pydantic import BaseModel

    import config
    from _security import Power_Level
    from apps import _console_hints as hints
    from apps import _launcher_metadata as launcher
    from apps._app import ChatRelaySupport
    from apps._artwork import BannerImage, IconImage
    from apps._console import ConsoleResponseSource
    from apps._launcher_models import LauncherMetadataMatchReason, ModPageMatchConfidence
    from apps._mod_models import ModType
    from apps._profile_models import ProfileMigrationRequest
    from apps._setting_models import SettingReveal, SettingsEdit
    from apps._update_models import AppUpdateOperationKind, AppUpdateState, AppUpdateStatus, UpdateProgress
    from checks.app_settings_helpers import minecraft_fixture, settings_fixture
    from checks.factorio_portal_helpers import Lab
    from checks.gmod_helpers import workshop_api
    from checks.mod_workspace_helpers import (
        export_workspace,
        file_candidate,
        install_export,
        local_workspace,
        matches,
        modrinth,
        project,
    )
    from checks.sevendays_helpers import install_ul_fixture, outdoor_fixture
    from checks.workspace_helpers import workspace_map_app
    from mod_web_auth import ModWebUser
    from node_api.app_state import (
        NodeAppActivityProviderEntry,
        NodeAppEntry,
        NodeAppMutationAction,
        NodeAppMutationRequest,
        NodeAppMutationResult,
        NodeAppResourcePointSummary,
        NodeAppRuntimeSummary,
        NodeAppStateStreamEvent,
    )
    from node_api.console import (
        NodeConsoleActionEntry,
        NodeConsoleActionExecutionResult,
        NodeConsoleActionList,
        NodeConsoleActionParameter,
        NodeConsoleStdoutSnapshot,
    )
    from node_api.settings import NodeSettingChoice
    from user_preferences import (
        ModWebAppearanceSettings,
        ModWebUserSettings,
    )
    from web_api.browser import BrowserIdentity, BrowserUtilityLink
    from web_api.chat_models import ChatConfiguration, ChatSnapshot
    from web_api.home_models import HomeAvailability
    from web_api.mod_routes import create_mod_router
    from web_api.name_routes import create_name_router
    from web_api.properties_routes import create_properties_router
    from web_api.transfer_routes import create_transfer_router
    from web_api.workspace_routes import create_workspace_router
    from web_api.workspace_shell import ConsoleConnection
    from web_dash.constants import _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS
    from web_dash.node_transport import NodeHttpError
    from web_dash.remote_node_monitor import RemoteNodeMonitorSnapshot
    from web_dash.service import ModWebService
    from web_dash.types import ModWebConsoleStdoutUpdate, ModWebNodeLink

    app = FastAPI()
    service = ModWebService()
    service._node_role_color_hex = Mock(return_value="#e67e22")
    service._user_has_level = Mock(return_value=True)
    service._user_level = Mock(return_value=Power_Level.root)
    service._default_mod_web_node_name = Mock(return_value="erin")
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
    count = 0
    chat_streams = 0
    runtime_callbacks: list[Callable[[NodeAppStateStreamEvent], None]] = []
    monitor_callbacks: list[Callable[[RemoteNodeMonitorSnapshot], None]] = []
    output_callbacks: list[Callable[[ModWebConsoleStdoutUpdate], None]] = []
    user = ModWebUser(42, "Tester", None, None)
    node = ModWebNodeLink("erin", "Erin", "/", "/", "/", False)
    entry = NodeAppEntry(
        name="example",
        friendly="Example server",
        node=node.node_name,
        color_hex="#8b5cf6",
        scope="sevendays",
        join_address="example.test:26900",
        enabled=True,
        running=False,
        supports_mods=True,
        supports_configs=True,
        supports_chat=True,
        supports_console_actions=True,
        relay_notice_player_session=True,
        relay_notice_player_death=False,
        activity_providers=(
            NodeAppActivityProviderEntry("world", "World", True),
            NodeAppActivityProviderEntry("time", "Game time", True),
        ),
        resource_points=NodeAppResourcePointSummary(2, 3, 6, 6, True),
    )
    app.include_router(create_transfer_router(service._backend.transfers, service.authorize_utility))
    app.include_router(create_workspace_router(service))
    app.include_router(create_properties_router(service))
    app.include_router(create_mod_router(service))
    app.include_router(create_name_router(service))
    service._require_http_user = Mock(return_value=user)
    service._remote_node_link = Mock(return_value=node)
    output_only = replace(
        entry,
        name="gmod",
        scope="gmod",
        supports_configs=False,
        supports_chat=False,
        supports_console_actions=False,
    )
    settings_node, settings_app = settings_fixture()
    editable = replace(
        entry, name="editable", supports_saves=True,
        supports_settings=settings_node.build_property_entry(settings_app).supports_settings,
    )
    with TemporaryDirectory() as map_root:
        properties = settings_node.build_property_entry(workspace_map_app(Path(map_root)))
        outdoor = replace(properties, name="outdoor", node=node.node_name, supports_names=True)
    minecraft = replace(
        editable, name="minecraft", scope="minecraft", supports_names=True, supports_minecraft_recipes=True,
    )
    ets = replace(entry, name="ets", scope="ets")
    factory = replace(
        editable, name="factory", scope="satisfactory", friendly="Prime",
        supports_blueprints=True, supports_mods=False, supports_configs=False,
    )
    space_age = replace(editable, name="space_age", scope="factorio", friendly="Space Age")
    entries = {item.name: item for item in (entry, output_only, editable, outdoor, minecraft, ets, factory, space_age)}

    async def read_entry(
        node: ModWebNodeLink,
        app_name: str,
        user: ModWebUser,
        *,
        properties_only: bool = False,
    ) -> NodeAppEntry:
        del node, user, properties_only
        return entries[app_name]

    service._remote_app_entry_async = read_entry
    service._remote_node_system_summary_or_none_async = AsyncMock(return_value=None)
    service._remote_app_runtime_summary_async = AsyncMock(
        return_value=NodeAppRuntimeSummary(
            False, True, "1.0", 0, 8, ChatRelaySupport.BIDIRECTIONAL, None, None, None
        )
    )

    async def mutate(
        node: ModWebNodeLink,
        app_name: str,
        mutation: NodeAppMutationRequest,
        user: ModWebUser,
        timeout_seconds: float = _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
    ) -> NodeAppMutationResult:
        nonlocal count
        del user, timeout_seconds
        if mutation.action == NodeAppMutationAction.START:
            count += 1
        return NodeAppMutationResult(
            app_name, entry.friendly, node.node_name, mutation.action, "Updated", None
        )

    service._remote_app_mutation_async = mutate

    command = NodeConsoleActionParameter(
        "command",
        "Command",
        "str",
        None,
        200,
        False,
        False,
        True,
        (),
        ("players", "help"),
    )
    action = NodeConsoleActionEntry(
        "text",
        "Say",
        "Broadcast a message to all players.",
        "user",
        "User",
        True,
        True,
        command,
        hints=hints.BROADCAST,
    )
    choice = replace(
        command,
        label="Time",
        allows_text_input=False,
        strict_choice=True,
        recent_inputs=(),
        choices=(NodeSettingChoice("Daytime", "day"),),
    )
    service._remote_console_action_list_async = AsyncMock(
        return_value=NodeConsoleActionList(
            entry.name,
            entry.friendly,
            entry.node,
            (
                action,
                replace(
                    action,
                    key="restricted",
                    label="Restricted",
                    can_run=False,
                    power_level_label="Root",
                    parameter=None,
                ),
                replace(
                    action,
                    key="choice",
                    label="Set time",
                    parameter=choice,
                    hints=hints.TIME,
                ),
                replace(
                    action,
                    key="save",
                    label="Save world",
                    parameter=None,
                    hints=hints.SAVE,
                ),
                replace(
                    action,
                    key="shutdown",
                    label="Shutdown",
                    parameter=None,
                    hints=hints.SHUTDOWN,
                ),
                replace(
                    action,
                    key="kick",
                    label="Kick player",
                    parameter=replace(command, label="Player"),
                    hints=hints.PLAYER,
                ),
                replace(
                    action,
                    key="raw",
                    label="Run command",
                    parameter=replace(command, label="Raw command", multiline=True),
                    hints=hints.COMMAND,
                ),
            ),
        )
    )

    async def execute(
        node: ModWebNodeLink,
        app_name: str,
        action_key: str,
        raw_value: str | None,
        user: ModWebUser,
    ) -> NodeConsoleActionExecutionResult:
        del user
        return NodeConsoleActionExecutionResult(
            app_name,
            entry.friendly,
            node.node_name,
            action_key,
            "Success",
            True,
            f"Ran {raw_value or action_key}",
            ConsoleResponseSource.RCON,
        )

    service._remote_execute_console_action_async = execute
    output = NodeConsoleStdoutSnapshot(
        entry.name, entry.friendly, entry.node, ("First line",), False, True
    )

    def subscription[T](
        callbacks: list[Callable[[T], None]],
        *,
        on_update: Callable[[T], None],
        **_kwargs: object,
    ) -> Callable[[], None]:
        callbacks.append(on_update)
        return lambda: callbacks.remove(on_update)

    def subscribe_output(
        *, on_update: Callable[[ModWebConsoleStdoutUpdate], None], **_kwargs: object
    ) -> Callable[[], None]:
        on_update(ModWebConsoleStdoutUpdate(ConsoleConnection.LIVE, output))
        return subscription(output_callbacks, on_update=on_update)

    service._create_remote_console_stdout_subscription = subscribe_output
    service._create_remote_app_state_subscription = partial(
        subscription, runtime_callbacks
    )
    service._subscribe_remote_node_monitor = partial(subscription, monitor_callbacks)

    @app.post("/append")
    def append() -> None:
        for callback in tuple(output_callbacks):
            callback(
                ModWebConsoleStdoutUpdate(
                    ConsoleConnection.LIVE,
                    replace(output, lines=(*output.lines, "Next line")),
                )
            )

    def publish_app_event(event: NodeAppStateStreamEvent) -> None:
        for callback in tuple(runtime_callbacks):
            callback(event)

    @app.post("/runtime-disconnect")
    def runtime_disconnect() -> None:
        publish_app_event(NodeAppStateStreamEvent.runtime(app_name=entry.name, app_stats=None))

    @app.post("/progress")
    def progress(running: bool, percent: float = 42.5) -> None:
        status = AppUpdateStatus(
            state=AppUpdateState.RUNNING if running else AppUpdateState.SUCCEEDED,
            operation_kind=AppUpdateOperationKind.VERIFY,
            summary="Private log detail",
            progress_percent=percent if running else 100.0,
        )
        publish_app_event(
            NodeAppStateStreamEvent.update(app_name=entry.name, update_progress=UpdateProgress.current(status))
        )

    @app.post("/availability")
    def availability(offline: bool) -> None:
        for callback in tuple(monitor_callbacks):
            callback(
                RemoteNodeMonitorSnapshot(
                    node,
                    HomeAvailability.OFFLINE
                    if offline
                    else HomeAvailability.ONLINE,
                )
            )

    files = [
        dict(
            id=key * 24,
            name=name,
            size=12400,
            modified=1755555512,
            source=source,
            historical=history,
            active=not history,
        )
        for key, name, source, history in (
            ("a", "stdout.log", "Yukibot", False),
            ("b", "server_stdout.log", "Game", False),
            ("c", "output_log__2026-11-05_13-41-20.txt", "Game", True),
        )
    ]

    async def stream_file(
        *, path: str, json_payload: object = None, **_kwargs: object
    ) -> StreamingResponse:
        from node_api.logs import LogArchive

        if path.endswith("/names/download"):
            return StreamingResponse(
                iter([b"saved"]), media_type="application/zip",
                headers={"Content-Disposition": "attachment; filename=outdoor-names.zip"},
            )
        if path.endswith("/mods/archive"):
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=local_api), base_url="http://node") as client:
                response = await client.post("/api/node" + path, json=json_payload)
                response.raise_for_status()
                return StreamingResponse(iter([response.content]), headers=response.headers)
        data = "full file"
        if path.endswith("/archive"):
            ids = LogArchive.model_validate(json_payload).ids
            data = ",".join(ids) if ids else "all"
        return StreamingResponse(
            iter([data]),
            headers={"Content-Disposition": "attachment; filename=logs.zip"},
        )

    service._remote_stream_response_async = AsyncMock(side_effect=stream_file)

    async def stream_upload[T: BaseModel](
        request: Request, _node: object, app_name: str, _user: object, *,
        path: str, params: dict[str, str], result: type[T], **_kwargs: object,
    ) -> T:
        api = mod_apis.get(app_name, local_api)
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=api), base_url="http://node") as client:
            response = await client.post(
                "/api/node" + path, params=params, content=request.stream(),
                headers={"content-type": request.headers["content-type"]},
            )
            response.raise_for_status()
            return result.model_validate_json(response.content)

    service.stream_workspace_upload = AsyncMock(side_effect=stream_upload)

    async def profiles(
        *, path: str, app_name: str | None, method: str = "GET", json_payload: object = None, **_kwargs: object
    ) -> dict[str, object]:
        if path.endswith("/mods") or "/mods/" in path:
            api = mod_apis.get(path.split("/")[2], local_api)
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=api), base_url="http://node") as client:
                response = await client.request(method, "/api/node" + path, json=json_payload)
                data = decode_json(response.content)
                assert isinstance(data, dict)
                if response.is_error:
                    raise NodeHttpError(url=path, status_code=response.status_code, detail=str(data["detail"]))
                return dict(data)
        if path.endswith("/settings/reveal"):
            result = settings_node._app_operations.reveal_setting(
                app=settings_app, actor_user_id=user.discord_id, reveal=SettingReveal.model_validate(json_payload),
            )
            return {**result.model_dump(), "app_name": app_name}
        if path.endswith("/settings"):
            if json_payload is None:
                listing = settings_node.build_setting_list(app=settings_app, actor_user_id=user.discord_id)
            else:
                listing = await settings_node._app_operations.edit_settings(
                    app=settings_app, actor_user_id=user.discord_id, edit=SettingsEdit.model_validate(json_payload)
                )
            return listing.to_mapping() | {"app_name": app_name}
        if path.endswith("/logs"):
            return {"files": files}
        if "/logs/" in path:
            more = "expanded=true" in path
            return {
                "lines": ["Older", "Newest"] if more else ["Newest"],
                "truncated": not more,
            }
        if path.endswith("/preview"):
            first = ProfileMigrationRequest.model_validate(json_payload).profiles[0]
            return dict(
                revision="a" * 64,
                profile_count=1,
                save_count=1,
                changed_file_count=4,
                backend_changed=True,
                conflicts=[
                    dict(
                        save_id=first.save_id,
                        target=first.target.model_dump(mode="json"),
                        file_count=2,
                        sample_files=["Player/old.ttp"],
                        replacement_allowed=first.replace_existing,
                    )
                ],
            )
        if path.endswith("/migrate"):
            return dict(
                message="Migrated.",
                backup_path="/backups/example",
                profile_count=1,
                save_count=1,
                backend_changed=True,
            )
        saves = [
            dict(id="World/Main", active=True),
            dict(id="World/Secondary", active=False),
        ]
        return dict(
            current_backend="EOS",
            eos_available=True,
            saves=saves,
            profiles=[
                dict(
                    save_id=save["id"],
                    identity=dict(backend="EOS", user_id="a" * 32),
                    player_name="Tester",
                    suggested_target=dict(backend="Steam", user_id="76561198000000001"),
                    file_count=2,
                    ul_repair_only=not save["active"],
                )
                for save in saves
            ],
        )

    service._remote_json_async = AsyncMock(side_effect=profiles)

    app.mount("/mod-web/frontend/assets", StaticFiles(directory="frontend/dist/assets"))

    @app.get("/held-transfer")
    async def held_transfer() -> None:
        transfer = service._backend.transfers.download(
            user.discord_id, node=node.node_name, app=entry.name, label="shared.zip", retry_path=None,
        )
        try:
            with transfer.interruptible():
                size = 1000 * 1024**2
                transfer.begin(size)
                transfer.advance(size // 4)
                await asyncio.sleep(20)
        finally:
            transfer.finish("succeeded")

    @app.get("/clicked")
    def clicked() -> int:
        return count

    @app.get("/streams")
    def current_streams() -> dict[str, int]:
        return {"chat": chat_streams, "console": len(output_callbacks)}

    @app.post("/running")
    def running(
        app_name: str = entry.name,
        minecraft_loader: MinecraftLoader | None = None,
        art: Literal["a", "b"] | None = None,
        lit: bool = False,
        rebound: bool = False,
        extended: bool = False,
        version: str = "1.0",
        running: bool = True,
        players: bool | Literal["unknown"] = False,
        outbound_only: bool = False,
        transition: NodeAppTransitionState = NodeAppTransitionState.NONE,
    ) -> None:
        stats = NodeAppRuntimeSummary(
            icon=IconImage(revision=art * 64, digest=art * 64, opacity=1) if art else None,
            banner=BannerImage(
                identity=art * 64, revision=("c" if rebound else art) * 64,
                values={} if rebound else {"lights": float(lit)},
            ) if art else None,
            running=running,
            transition_state=transition,
            enabled=True,
            version=version,
            minecraft_loader=minecraft_loader,
            player_count=None if players == "unknown" else int(players),
            connected_player_names=("Alex",) if players is True else (),
            player_capacity=8,
            relay_support=ChatRelaySupport.OUTBOUND if outbound_only else ChatRelaySupport.BIDIRECTIONAL,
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
        publish_app_event(NodeAppStateStreamEvent.runtime(app_name=app_name, app_stats=stats))

    @app.get("/api/chat/erin/example/config", response_model=None)
    def chat_config() -> ChatConfiguration:
        assert entry.scope is not None
        return ChatConfiguration(
            identity=browser_identity,
            use_24_hour_time=True,
            title=entry.friendly,
            scope=entry.scope,
            install_profile=entry.install_profile,
            node=node.node_name,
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
        async def stream() -> AsyncIterator[str]:
            nonlocal chat_streams
            chat_streams += 1
            try:
                while True:
                    yield "event: heartbeat\ndata: {}\n\n"
                    await asyncio.sleep(10)
            finally:
                chat_streams -= 1

        return StreamingResponse(stream(), media_type="text/event-stream")

    defaults = ModWebAppearanceSettings()

    @app.get("/")
    def preview(
        request: Request,
        app_name: str = entry.name,
        rows: int | Literal["all"] = defaults.app_settings_page_size,
    ) -> RedirectResponse:
        nonlocal settings_node, settings_app
        if app_name == editable.name:
            settings_node, settings_app = settings_fixture()
        elif app_name == outdoor.name:
            root = install_ul_fixture(Path(mkdtemp(dir=directory)))
            (root / "userdata" / "UndeadLegacy" / "GeneratedWorlds" / "Test World").mkdir(parents=True)
            if request.query_params.get("pending_save"):
                (root / "userdata/UndeadLegacy/Saves/Navezgane/Other").mkdir(parents=True)
            settings_node, settings_app = outdoor_fixture(root, user.discord_id, level=Power_Level.sudo)
            if request.query_params.get("pending_save"):
                manager = settings_app.settings
                assert manager
                world = manager.app.get_setting("GameWorld")
                assert world
                manager.update_setting(user.discord_id, world, "Navezgane / Other")
        elif app_name == minecraft.name:
            settings_node, settings_app, _ = minecraft_fixture(Path(mkdtemp(dir=directory)), user.discord_id)
        service._backend.user_settings_for = Mock(
            return_value=ModWebUserSettings(
                appearance=ModWebAppearanceSettings.model_validate({
                    "workspace_mode": request.query_params.get("mode", defaults.workspace_mode),
                    "app_settings_page_size": rows,
                    "hidden_value_style": request.query_params.get("hidden_value_style", defaults.hidden_value_style),
                })
            )
        )
        return RedirectResponse(
            service.workspace_path(app_name) + "?" + request.url.query
        )

    with TemporaryDirectory() as directory:
        root = Path(directory)
        config.DIR_ZIPS = root / "archives"
        local_api, manager, _ = local_workspace(root)
        for index in range(10):
            (manager.folder / f"example-{index}.jar").write_bytes(b"test")
        install_export(root)
        export_api = export_workspace(root)
        portal_root = root / "factorio"
        portal_root.mkdir()
        portal = Lab(portal_root)
        portal.add("RailLogistics", "1.7.4")
        portal.add("RailLogistics", "1.8.0", installed=True)
        portal.add(
            "RailLogistics", "2.1.0", "FactoryCore >= 3.2.0", "SignalLibrary >= 1.7.0", "StationLabels", "FreightIcons",
        )
        portal.add("SignalLibrary", "1.5.2", installed=True)
        portal.add("SignalLibrary", "1.7.0")
        portal.add("FreightIcons", "1.3.0")
        portal.add("FactoryCore", "3.4.1", installed=True)
        portal.add("StationPlanner", "1.6.0", "RailLogistics < 2.0.0", installed=True)
        portal.add("CircuitTools", "1.2.0")
        portal.add("CircuitTools", "1.2.1")
        mod_apis = {"ets": export_api, "space_age": portal.api}
        with (
            workshop_api(root / "gmod") as (gmod_api, *_),
            portal.simulate_portal(),
            patch.object(launcher, "_curseforge_api_key", return_value=None),
            patch.object(launcher, "_modrinth_exact_project_candidate", return_value=project(ModPageMatchConfidence.EXACT)),
            patch.object(launcher, "_discover_modrinth_candidates", return_value=(file_candidate(LauncherMetadataMatchReason.FILENAME),)),
            patch.object(launcher, "_resolve_modrinth", return_value=(modrinth("alpha"), ModType.CLIENT)),
            patch("node_api.launcher_metadata.discover_bulk_launcher_metadata", new=matches),
        ):
            mod_apis["gmod"] = gmod_api
            uvicorn.run(app, host="127.0.0.1", port=port, log_level="error")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", type=int, required=True)
    _serve_preview(cast(int, parser.parse_args().serve))
