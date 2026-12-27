"""Opt-in compiled Mirrors page checks against the real service and temporary storage."""

from __future__ import annotations

import os
import shutil
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Literal
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import Route, expect, sync_playwright

from checks.browser_layout import assert_connected, error_toast
from checks.mirrors_check import MirrorsFixture, PAYLOAD, REVISION, SOURCE, USER, archive_bytes
from checks.mirrors_check import mirrors as mirrors
from mirror_models import MirrorError
from web_api.mirrors_models import MirrorMutationResult

pytestmark = pytest.mark.skipif(
    not os.environ.get("YUKIBOT_MIRRORS_BROWSER"),
    reason="Opt-in Chromium mirrors check",
)


@pytest.fixture
def browser_server(mirrors: MirrorsFixture) -> Iterator[tuple[str, MirrorsFixture]]:
    client, _, store = mirrors
    dist = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    assets = store._storage_root.parent / "frontend"
    shutil.copy2(dist / "index.html", assets / "index.html")
    assert isinstance(client.app, FastAPI)
    client.app.mount("/mod-web/frontend/assets", StaticFiles(directory=dist / "assets"))
    server = uvicorn.Server(
        uvicorn.Config(client.app, host="127.0.0.1", port=0, log_level="error")
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base_url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                if time.monotonic() > deadline:
                    raise RuntimeError("Mirrors browser test server did not start.")
                time.sleep(0.01)
            yield base_url, mirrors
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            if thread.is_alive():
                raise RuntimeError("Mirrors browser test server did not stop.")


@pytest.mark.parametrize("width", [320, 768, 1024, 1440])
def test_git_upload_recovery_branch_setup_disable_and_enable(
    browser_server: tuple[str, MirrorsFixture], width: int, tmp_path: Path
) -> None:
    base_url, (_, _, store) = browser_server
    directory = Path(os.environ.get("YUKIBOT_SCREENSHOT_DIR", str(tmp_path)))
    directory.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page(
                viewport={"width": width, "height": 1000},
                extra_http_headers={"x-test-level": "user"},
                timezone_id="Australia/Melbourne",
            )
            errors: list[str] = []
            requests: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda request: requests.append(request.url))
            page.goto(base_url + "/mod-web/mirrors")
            expect(page.get_by_role("heading", name="No mirrors yet")).to_be_visible()
            expect(page).to_have_title("Mirrors · Yukibot")
            expect(page.locator(".site-header").get_by_role("heading", name="Mirrors", level=1, exact=True)).to_be_visible()
            expect(page.locator("main").get_by_role("button", name="Link Git repository")).to_be_visible()
            page.get_by_role("button", name="Link Git repository").click()
            page.get_by_label("Repository URL").fill(
                "https://github.com/example/project"
            )
            page.get_by_role("button", name="Fetch repository").click()
            expect(page.get_by_label("Mirror ID", exact=True)).to_have_value("project")
            expect(page.get_by_label("Branch or commit")).to_have_value("main")
            page.get_by_label("Source mode").select_option("pinned_commit")
            expect(page.get_by_label("Branch or commit")).to_have_value("a" * 40)
            page.get_by_label("Source mode").select_option("branch")
            expect(page.get_by_label("Branch or commit")).to_have_value("main")
            page.get_by_label("Mirror ID", exact=True).fill("example")
            page.get_by_label("Display name").fill("<script>Example</script>")
            page.screenshot(path=str(directory / f"mirrors-configure-{width}.png"))
            with patch.object(
                store._git_client,
                "download_archive",
                side_effect=MirrorError("Provider unavailable."),
            ):
                page.get_by_role("button", name="Create mirror").click()
                expect(page.get_by_role("dialog")).to_have_count(0)
                expect(page.get_by_role("button", name="Link Git repository")).to_be_focused()
                failure = page.get_by_role("region", name="Notifications", exact=True).get_by_role("article")
                expect(failure).to_contain_text(
                    "Mirror saved. Sync failed"
                )
                expect(failure).to_have_attribute("data-tone", "negative")
                expect(page.locator(".notice")).to_have_count(0)
                failure.get_by_role("button", name="Dismiss notification").click()
            card = page.get_by_role("article", name="<script>Example</script>", exact=True)
            expect(card).to_be_visible()
            metadata = card.locator("dl")
            expect(metadata.locator(":scope > div > dt")).to_have_text(
                ["Source", "Published", "ID", "Revision", "Next check", "Last check"]
            )
            next_check = metadata.locator(":scope > div").filter(
                has=page.get_by_text("Next check", exact=True)
            )
            revision = metadata.locator(":scope > div").filter(
                has=page.get_by_text("Revision", exact=True)
            )
            expect(card.get_by_text("Not published", exact=True)).to_have_count(2)
            next_check.get_by_role("button", name="Sync now").click()
            expect(card.get_by_role("status")).to_have_text("published")
            revision.get_by_role("button", name="Pin current").click()
            expect(revision.get_by_role("button", name="Track branch…")).to_be_visible()
            revision.get_by_role("button", name="Track branch…").click()
            expect(
                page.get_by_role("combobox", name="Branch", exact=True)
            ).to_have_value("main")
            page.get_by_role("combobox", name="Branch", exact=True).select_option(
                "develop"
            )
            page.get_by_role("button", name="Track selected branch").click()
            expect(page.get_by_role("dialog")).to_have_count(0)
            expect(card.get_by_text("Tracking develop", exact=True)).to_be_visible()
            expect(revision.get_by_role("button", name="Pin current")).to_be_focused()
            expect(card.get_by_text("Next check", exact=True)).to_be_visible()
            card.get_by_role("button", name="ComputerCraft setup").click()
            expect(
                page.get_by_role("button", name="Copy recommended command")
            ).to_be_visible()
            expect(page.get_by_role("dialog")).to_contain_text("--enable-startup")
            expect(
                page.get_by_role("button", name="Copy manual command")
            ).not_to_be_visible()
            setup_dialog = page.get_by_role("dialog")
            expect(setup_dialog).to_have_js_property("offsetTop", 12)
            page.screenshot(path=str(directory / f"mirrors-automatic-{width}.png"))
            page.get_by_text("Use an existing startup.lua", exact=True).click()
            expect(
                page.get_by_role("button", name="Copy startup snippet")
            ).to_be_visible()
            expect(setup_dialog).to_have_js_property("offsetTop", 12)
            page.get_by_text("Install without automatic updates", exact=True).click()
            expect(setup_dialog).to_have_js_property("offsetTop", 12)
            page.get_by_role(
                "button", name="Copy manual command"
            ).scroll_into_view_if_needed()
            expect(page.get_by_role("button", name="Close dialog")).to_be_in_viewport()
            page.keyboard.press("Escape")
            expect(page.get_by_role("dialog")).to_have_count(0)
            expect(
                card.get_by_role("button", name="ComputerCraft setup")
            ).to_be_focused()
            for timestamp in card.locator("time").all():
                title = timestamp.get_attribute("data-tooltip")
                assert title is not None and "UTC:" in title
            assert page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )

            page.get_by_role("button", name="Upload ZIP", exact=True).click()
            page.get_by_label("Mirror ID", exact=True).fill("zip")
            page.get_by_label("Display name").fill("ZIP mirror")
            page.get_by_label("ZIP archive").set_input_files(
                {
                    "name": "release.zip",
                    "mimeType": "application/zip",
                    "buffer": archive_bytes({"readme.txt": "hello"}),
                }
            )
            with patch("web_api.transfers.DISPLAY_DELAY", 0):
                page.get_by_role("button", name="Publish ZIP").click()
                transfer = page.get_by_role("region", name="Notifications", exact=True).get_by_role(
                    "article", name="release.zip", exact=True,
                )
                expect(transfer).to_contain_text("Uploaded")
            expect(page.get_by_role("dialog")).to_have_count(0)
            uploaded = page.get_by_role("article", name="ZIP mirror")
            expect(
                uploaded.get_by_text("Uploaded ZIP · release.zip", exact=True)
            ).to_be_visible()
            uploaded.get_by_role("button", name="ComputerCraft setup").click()
            expect(page.get_by_role("dialog")).to_contain_text(
                "no top-level startup.lua"
            )
            expect(
                page.get_by_role("button", name="Copy recommended command")
            ).to_have_count(0)
            expect(
                page.get_by_role("button", name="Copy manual command")
            ).to_be_visible()
            expect(
                page.get_by_text("Startup layout and storage", exact=True)
            ).to_be_visible()
            assert page.get_by_role("dialog").evaluate(
                "dialog => dialog.scrollWidth <= dialog.clientWidth"
            )
            expect(page.get_by_role("dialog")).to_have_js_property("offsetTop", 12)
            assert page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            page.screenshot(
                path=str(directory / f"mirrors-setup-{width}.png"), full_page=False
            )
            page.get_by_role("button", name="Close dialog").click()
            uploaded.get_by_role("button", name="Disable", exact=True).click()
            page.get_by_role("button", name="Disable mirror", exact=True).click()
            expect(uploaded.get_by_role("status")).to_have_text("disabled")
            expect(uploaded.get_by_role("button", name="Sync now")).to_have_count(0)
            expect(
                uploaded.get_by_role("button", name="ComputerCraft setup")
            ).to_have_count(0)
            page.reload()
            expect(
                page.get_by_role("article", name="ZIP mirror").get_by_role("status")
            ).to_have_text("disabled")
            page.screenshot(
                path=str(directory / f"mirrors-{width}.png"), full_page=True
            )
            uploaded.get_by_role("button", name="Enable mirror", exact=True).click()
            expect(uploaded.get_by_role("status")).to_have_text("published")
            expect(uploaded.get_by_role("button", name="Enable mirror")).to_have_count(
                0
            )
            expect(uploaded.get_by_role("button", name="Sync now")).to_be_enabled()
            expect(
                uploaded.get_by_role("button", name="ComputerCraft setup")
            ).to_be_visible()
            card.get_by_role("button", name="Disable", exact=True).click()
            page.get_by_role("button", name="Disable mirror", exact=True).click()
            expect(card.get_by_role("status")).to_have_text("disabled")
            card.get_by_role("button", name="Enable mirror", exact=True).click()
            expect(card.get_by_role("status")).to_have_text("published")
            expect(card.get_by_text("Tracking develop", exact=True)).to_be_visible()
            expect(
                page.get_by_role("region", name="Notifications", exact=True).get_by_role("article").filter(has_text="Mirror enabled.").last
            ).to_be_visible()
            page.reload()
            expect(uploaded.get_by_role("status")).to_have_text("published")
            expect(card.get_by_role("status")).to_have_text("published")
            assert page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            page.screenshot(
                path=str(directory / f"mirrors-enabled-{width}.png"), full_page=True
            )
            assert not errors
            assert not any(
                "_nicegui" in request or "socket.io" in request for request in requests
            )
        finally:
            browser.close()


@pytest.mark.parametrize(
    ("host", "repository", "label"),
    [("github", "example/project", "GitHub"), ("gitlab", "group/subgroup/project", "GitLab")],
)
def test_repository_cell_opens_its_upstream_with_pointer_and_keyboard(
    browser_server: tuple[str, MirrorsFixture],
    host: Literal["github", "gitlab"],
    repository: str,
    label: str,
) -> None:
    base_url, (client, _, store) = browser_server
    with patch.object(store._git_client, "resolve_revision", return_value=REVISION):
        response = client.post(
            "/api/mirrors/git",
            json={**PAYLOAD, "source": {**SOURCE, "host": host, "repository": repository}},
            headers=USER,
        )
    assert response.status_code == 200, response.text
    assert MirrorMutationResult.model_validate(response.json()).error is None
    upstream = f"https://{host}.com/{repository}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            context = browser.new_context(extra_http_headers=USER)
            context.route(
                upstream,
                lambda route: route.fulfill(content_type="text/html", body="Repository"),
            )
            page = context.new_page()
            page.goto(base_url + "/mod-web/mirrors")
            link = (
                page.get_by_role("article", name="Example", exact=True)
                .get_by_role("link")
                .filter(has_text=f"{label} · {repository}")
            )
            expect(link).to_have_attribute("href", upstream)
            expect(link).to_have_attribute("target", "_blank")
            expect(link).to_have_attribute("rel", "noopener")
            with page.expect_popup() as pointer_popup:
                link.click(position={"x": 4, "y": 4})
            expect(pointer_popup.value).to_have_url(upstream)
            pointer_popup.value.close()
            link.focus()
            with page.expect_popup() as keyboard_popup:
                link.press("Enter")
            expect(keyboard_popup.value).to_have_url(upstream)
            keyboard_popup.value.close()
        finally:
            browser.close()


@pytest.mark.parametrize("width", [320, 1440])
def test_expandable_setup_keeps_its_top_edge_during_loading_and_resizing(
    browser_server: tuple[str, MirrorsFixture], width: int
) -> None:
    base_url, (client, _, _) = browser_server
    response = client.post("/api/mirrors/git", json=PAYLOAD, headers=USER)
    assert response.status_code == 200, response.text
    setup = client.get("/api/mirrors/projects/example/setup", headers=USER)
    assert setup.status_code == 200, setup.text
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page(
                viewport={"width": width, "height": 1000}, extra_http_headers=USER
            )
            deferred: list[Route] = []
            page.route("**/api/mirrors/projects/example/setup", lambda route: deferred.append(route))
            page.goto(base_url + "/mod-web/mirrors")
            trigger = page.get_by_role("button", name="ComputerCraft setup")
            trigger.click()
            dialog = page.get_by_role("dialog", name="ComputerCraft setup", exact=True)
            expect(dialog.get_by_role("status")).to_have_text("Loading setup…")
            expect(dialog).to_have_js_property("offsetTop", 12)
            assert len(deferred) == 1
            deferred[0].fulfill(json=setup.json())
            summaries = dialog.locator("summary")
            expect(summaries).to_have_count(3)
            expect(dialog).to_have_js_property("offsetTop", 12)
            for summary in summaries.all():
                summary.click()
                expect(dialog).to_have_js_property("offsetTop", 12)
                summary.click()
                expect(dialog).to_have_js_property("offsetTop", 12)
            page.set_viewport_size({"width": width, "height": 480})
            for summary in summaries.all():
                summary.click()
                expect(dialog).to_have_js_property("offsetTop", 12)
            expect(dialog.get_by_role("button", name="Close dialog")).to_be_in_viewport(ratio=1)
            expect(dialog).to_be_in_viewport(ratio=1)
            page.keyboard.press("Escape")
            expect(trigger).to_be_focused()
            page.get_by_role("button", name="Upload ZIP", exact=True).click()
            plain_dialog = page.get_by_role("dialog", name="Upload ZIP", exact=True)
            assert plain_dialog.evaluate("""element => {
                const bounds = element.getBoundingClientRect();
                return Math.abs(bounds.top + bounds.height / 2 - innerHeight / 2) <= 1;
            }""")
        finally:
            browser.close()


@pytest.mark.parametrize("width", [320, 768, 1440])
def test_long_mirror_content_and_keyboard_configuration_remain_usable(
    browser_server: tuple[str, MirrorsFixture], width: int, tmp_path: Path
) -> None:
    base_url, (client, _, _) = browser_server
    name = "Program" + "a" * 73
    response = client.post(
        "/api/mirrors/git",
        json={**PAYLOAD, "project_id": "program-" + "a" * 40, "display_name": name},
        headers=USER,
    )
    assert response.status_code == 200, response.text
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page(
                viewport={"width": width, "height": 600}, extra_http_headers=USER
            )
            page.goto(base_url + "/mod-web/mirrors")
            card = page.get_by_role("article", name=name, exact=True)
            expect(card.get_by_role("status")).to_be_in_viewport(ratio=1)
            assert card.evaluate("element => element.scrollWidth <= element.clientWidth")
            assert card.get_by_role("button").evaluate_all("""buttons => buttons.every(button => {
                const bounds = button.getBoundingClientRect();
                const card = button.closest('article').getBoundingClientRect();
                const minimum = parseFloat(getComputedStyle(button).getPropertyValue('--control-height'));
                return bounds.height >= minimum && bounds.left >= card.left && bounds.right <= card.right;
            })""")
            page.get_by_role("button", name="Link Git repository").click()
            repository = page.get_by_role("textbox", name="Repository URL", exact=True)
            repository.fill("https://github.com/example/project")
            repository.press("Enter")
            mirror_id = page.get_by_role("textbox", name="Mirror ID", exact=True)
            display_name = page.get_by_role("textbox", name="Display name", exact=True)
            publish_root = page.get_by_role("textbox", name="Publish root (optional)", exact=True)
            mirror_id.focus()
            mirror_id.press("Tab")
            expect(display_name).to_be_focused()
            display_name.fill(name)
            display_name.press("Tab")
            expect(publish_root).to_be_focused()
            expect(publish_root).to_have_accessible_description(
                "Folder inside the repository or ZIP. Leave blank for all files."
            )
            publish_root.press("Tab")
            expect(page.get_by_role("combobox", name="Source mode", exact=True)).to_be_focused()
            expect(page.get_by_role("button", name="Close dialog")).to_be_in_viewport(ratio=1)
            create = page.get_by_role("button", name="Create mirror")
            expect(create).to_be_in_viewport(ratio=1)
            assert_connected(page.get_by_role("button", name="Change URL"), create)
            assert page.get_by_role("dialog").evaluate(
                "element => element.scrollWidth <= element.clientWidth"
            )
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            directory = Path(os.environ.get("YUKIBOT_SCREENSHOT_DIR", str(tmp_path)))
            directory.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(directory / f"mirrors-keyboard-{width}.png"))
            page.keyboard.press("Escape")
            expect(page.get_by_role("button", name="Link Git repository")).to_be_focused()
        finally:
            browser.close()


def test_closed_dialog_ignores_delayed_response_and_polling_pauses(
    browser_server: tuple[str, MirrorsFixture],
) -> None:
    base_url, (_, _, _) = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page(extra_http_headers={"x-test-level": "user"})
            deferred: list[Route] = []
            configs: list[str] = []
            page.route(
                "**/api/mirrors/config",
                lambda route: (configs.append(route.request.url), route.continue_()),
            )
            page.route("**/api/mirrors/inspect", lambda route: deferred.append(route))
            page.clock.install()
            page.goto(base_url + "/mod-web/mirrors")
            expect(page.get_by_role("heading", name="No mirrors yet")).to_be_visible()
            page.get_by_role("button", name="Link Git repository").click()
            page.get_by_label("Repository URL").fill(
                "https://github.com/example/project"
            )
            page.get_by_role("button", name="Fetch repository").click()
            expect(
                page.get_by_role("button", name="Fetching repository…")
            ).to_be_visible()
            page.get_by_role("button", name="Close dialog").click()
            expect(page.get_by_role("dialog")).to_have_count(0)
            page.get_by_role("button", name="Upload ZIP", exact=True).click()
            assert len(deferred) == 1
            deferred[0].fulfill(
                status=401, json={"detail": "Stale authentication error"}
            )
            expect(page.get_by_role("dialog")).to_contain_text("Upload ZIP")
            expect(page.get_by_role("alert")).to_have_count(0)
            page.keyboard.press("Escape")
            page.evaluate(
                "Object.defineProperty(document, 'hidden', {configurable: true, value: true}); document.dispatchEvent(new Event('visibilitychange'))"
            )
            count = len(configs)
            page.clock.fast_forward(60000)
            assert len(configs) == count
            page.evaluate(
                "Object.defineProperty(document, 'hidden', {configurable: true, value: false}); document.dispatchEvent(new Event('visibilitychange'))"
            )
            expect(
                page.get_by_role("button", name="Upload ZIP", exact=True)
            ).to_be_enabled()
            page.wait_for_timeout(100)
            assert len(configs) > count
            page.route(
                "**/api/mirrors/config",
                lambda route: route.fulfill(
                    status=403, json={"detail": "Access revoked."}
                ),
            )
            page.clock.fast_forward(31000)
            expect(page.get_by_role('region', name='Notifications', exact=True).get_by_role('article')).to_contain_text("Access revoked.")
            expect(
                page.get_by_role("button", name="Upload ZIP", exact=True)
            ).to_be_disabled()
        finally:
            browser.close()


@pytest.mark.parametrize("width", [320, 1440])
def test_action_and_clipboard_toasts_preserve_dialog_recovery(
    browser_server: tuple[str, MirrorsFixture], width: int,
) -> None:
    base_url, (client, _, _) = browser_server
    response = client.post("/api/mirrors/git", json=PAYLOAD, headers=USER)
    assert response.status_code == 200
    base_mirror_url = MirrorMutationResult.model_validate(response.json()).project.base_url
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page(viewport={"width": width, "height": 1000}, extra_http_headers=USER)
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.add_init_script("""Object.defineProperty(navigator, 'clipboard', {value: {
                writeText: async text => {
                    if (window.copyFails) throw new Error('Clipboard denied.');
                    window.copiedText = text;
                }
            }});""")
            page.clock.install()
            page.goto(base_url + "/mod-web/mirrors")
            card = page.get_by_role("article", name="Example", exact=True)
            expect(card).to_be_visible()
            stack = page.get_by_role("region", name="Notifications", exact=True)
            toast = stack.locator("article:not([inert])")
            page.route(
                "**/api/mirrors/projects/example/actions",
                lambda route: route.fulfill(status=503, json={"detail": "Sync unavailable."}),
            )
            card.get_by_role("button", name="Sync now").click()
            expect(toast).to_contain_text("Sync unavailable.")
            expect(toast).to_have_attribute("data-tone", "negative")
            expect(page.locator(".notice")).to_have_count(0)
            expect(card.get_by_role("button", name="Sync now")).to_be_enabled()
            toast.get_by_role("button", name="Dismiss notification").click()
            page.unroute("**/api/mirrors/projects/example/actions")
            card.get_by_role("button", name="Sync now").click()
            expect(toast).to_contain_text("Mirror published.")
            expect(toast).to_have_attribute("data-tone", "positive")
            page.clock.fast_forward(4500)
            expect(toast).to_have_count(0)

            copy_url = card.get_by_role("button", name="Copy base URL")
            copy_url.click()
            expect(toast).to_contain_text("Copied.")
            assert page.evaluate("window.copiedText") == base_mirror_url
            copy_url.click()
            expect(toast).to_have_count(1)
            expect(toast).to_contain_text("×2")
            page.evaluate("window.copyFails = true")
            copy_url.click()
            expect(toast).to_contain_text("Could not copy. Select the text and copy it manually.")
            expect(toast).to_have_attribute("data-tone", "negative")
            toast.get_by_role("button", name="Dismiss notification").click()

            page.evaluate("window.copyFails = false")
            card.get_by_role("button", name="ComputerCraft setup").click()
            dialog = page.get_by_role("dialog")
            copy_command = dialog.get_by_role("button", name="Copy recommended command")
            copy_command.click()
            expect(toast).to_contain_text("Copied.")
            expect(copy_command).to_be_focused()
            assert toast.evaluate("element => element.closest('dialog')?.open")
            expect(dialog.locator(".notice").filter(has_text="Copied.")).to_have_count(0)
            page.keyboard.press("Escape")
            expect(dialog).to_have_count(0)
            expect(toast).to_be_visible()
            page.clock.fast_forward(4500)
            expect(toast).to_have_count(0)
            page.reload()
            expect(card).to_be_visible()
            expect(toast).to_have_count(0)
            page.get_by_role("button", name="Notification history", exact=True).click()
            history = page.get_by_role("dialog", name="Notification history", exact=True)
            expect(history.get_by_text("Mirror published.", exact=True)).to_be_visible()
            expect(history.get_by_text("Sync unavailable.", exact=True)).to_be_visible()
            history.get_by_role("button", name="Close dialog").click()

            page.route(
                "**/api/mirrors/inspect",
                lambda route: route.fulfill(status=422, json={"detail": "Check the repository URL."}),
            )
            page.get_by_role("button", name="Link Git repository").click()
            page.get_by_label("Repository URL").fill("https://github.com/example/project")
            page.get_by_role("button", name="Fetch repository").click()
            expect(error_toast(page)).to_contain_text("Check the repository URL.")
            expect(dialog.locator(".dialog-body")).not_to_contain_text("Check the repository URL.")
            page.keyboard.press("Escape")
            expect(toast).to_have_count(0)
            page.route(
                "**/api/mirrors/projects/example/actions",
                lambda route: route.fulfill(status=401, json={"detail": "Session expired."}),
            )
            page.route('**/auth/signin?*', lambda route: route.fulfill(content_type='text/html', body='<h1>Sign in</h1>'))
            card.get_by_role("button", name="Sync now").click()
            page.wait_for_url('**/auth/signin?*')
            assert parse_qs(urlsplit(page.url).query)['next_path'] == ['/mod-web/mirrors']
            assert errors == []
        finally:
            browser.close()


def test_long_provider_errors_still_deliver_action_feedback(
    browser_server: tuple[str, MirrorsFixture],
) -> None:
    base_url, (client, _, _) = browser_server
    assert client.post("/api/mirrors/git", json=PAYLOAD, headers=USER).status_code == 200
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page(extra_http_headers=USER)
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route(
                "**/api/mirrors/projects/example/actions",
                lambda route: route.fulfill(status=503, json={"detail": "🦊" * 5000}),
            )
            page.goto(base_url + "/mod-web/mirrors")
            card = page.get_by_role("article", name="Example", exact=True)
            card.get_by_role("button", name="Sync now").click()
            toast = page.get_by_role("region", name="Notifications", exact=True).get_by_role("article")
            expect(toast).to_have_attribute("data-tone", "negative")
            message = toast.locator(".message").inner_text()
            assert message.endswith("…") and "🦊" in message
            expect(card.get_by_role("button", name="Sync now")).to_be_enabled()
            assert errors == []
        finally:
            browser.close()


@pytest.mark.parametrize("action", ["sync", "enable"])
def test_finishing_action_keeps_another_mirrors_confirmation_open(
    browser_server: tuple[str, MirrorsFixture],
    action: Literal["sync", "enable"],
) -> None:
    base_url, (client, service, store) = browser_server
    for project_id, name in (("example", "Example"), ("other", "Other")):
        response = client.post(
            "/api/mirrors/git",
            json={**PAYLOAD, "project_id": project_id, "display_name": name},
            headers=USER,
        )
        assert response.status_code == 200
    project = store.get_project("example")
    assert project is not None
    result = {
        "project": service._mirror_view(project).model_dump(mode="json"),
        "error": None,
    }
    if action == "enable":
        store.disable_project(
            project_id="example", actor_user_id=42, can_manage_all=False
        )
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page(extra_http_headers=USER)
            deferred: list[Route] = []
            page.route(
                "**/api/mirrors/projects/example/actions",
                lambda route: deferred.append(route),
            )
            page.goto(base_url + "/mod-web/mirrors")
            page.get_by_role("article", name="Example", exact=True).get_by_role(
                "button", name="Enable mirror" if action == "enable" else "Sync now"
            ).click()
            page.get_by_role("article", name="Other", exact=True).get_by_role(
                "button", name="Disable", exact=True
            ).click()
            expect(page.get_by_role("dialog")).to_contain_text("checks for Other?")
            assert len(deferred) == 1
            deferred[0].fulfill(json=result)
            expect(
                page.get_by_role("region", name="Notifications", exact=True).get_by_role("article").filter(
                    has_text="Mirror enabled."
                    if action == "enable"
                    else "Mirror published."
                )
            ).to_be_visible()
            expect(page.get_by_role("dialog")).to_contain_text("checks for Other?")
        finally:
            browser.close()


def test_initial_load_recovers_without_stale_error_and_manual_retry_resumes_polling(
    browser_server: tuple[str, MirrorsFixture],
) -> None:
    base_url, _ = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page(extra_http_headers=USER)
            calls = 0

            def configuration(route: Route) -> None:
                nonlocal calls
                calls += 1
                if calls == 1:
                    route.fulfill(status=503, json={"detail": "Temporary outage."})
                else:
                    route.continue_()

            page.route("**/api/mirrors/config", configuration)
            page.clock.install()
            page.goto(base_url + "/mod-web/mirrors")
            toast = page.get_by_role('region', name='Notifications', exact=True).get_by_role('article')
            expect(toast).to_contain_text("Temporary outage.")
            toast.get_by_role("button", name="Retry", exact=True).click()
            expect(page.get_by_role("heading", name="No mirrors yet")).to_be_visible()
            expect(toast).to_have_count(0)
            count = calls
            page.clock.fast_forward(31000)
            expect(
                page.get_by_role("button", name="Upload ZIP", exact=True)
            ).to_be_enabled()
            page.wait_for_timeout(100)
            assert calls > count
        finally:
            browser.close()


@pytest.mark.parametrize("action", ["sync", "enable"])
def test_stale_configuration_cannot_restore_revoked_access(
    browser_server: tuple[str, MirrorsFixture],
    action: Literal["sync", "enable"],
) -> None:
    base_url, (client, _, store) = browser_server
    response = client.post("/api/mirrors/git", json=PAYLOAD, headers=USER)
    assert response.status_code == 200
    if action == "enable":
        store.disable_project(
            project_id="example", actor_user_id=42, can_manage_all=False
        )
    saved = client.get("/api/mirrors/config", headers=USER).json()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page(extra_http_headers=USER)
            page.clock.install()
            page.goto(base_url + "/mod-web/mirrors")
            card = page.get_by_role("article", name="Example", exact=True)
            deferred_action: list[Route] = []
            deferred_config: list[Route] = []
            page.route(
                "**/api/mirrors/projects/example/actions",
                lambda route: deferred_action.append(route),
            )
            action_button = card.get_by_role(
                "button", name="Enable mirror" if action == "enable" else "Sync now"
            )
            action_button.click()
            expect(action_button).to_be_disabled()
            page.route(
                "**/api/mirrors/config", lambda route: deferred_config.append(route)
            )
            page.clock.fast_forward(31000)
            expect(card.get_by_role("status")).to_have_text("Working…")
            page.wait_for_timeout(100)
            assert len(deferred_action) == len(deferred_config) == 1
            deferred_action[0].fulfill(status=403, json={"detail": "Access revoked."})
            expect(error_toast(page)).to_contain_text("Access revoked.")
            expect(
                page.get_by_role("button", name="Upload ZIP", exact=True)
            ).to_be_disabled()
            expect(action_button).to_be_disabled()
            deferred_config[0].fulfill(json=saved)
            page.wait_for_timeout(100)
            expect(
                page.get_by_role("button", name="Upload ZIP", exact=True)
            ).to_be_disabled()
            expect(action_button).to_be_disabled()
        finally:
            browser.close()


def test_failed_configuration_retry_preserves_revoked_access_until_revalidated(
    browser_server: tuple[str, MirrorsFixture],
) -> None:
    base_url, (client, _, _) = browser_server
    response = client.post("/api/mirrors/git", json=PAYLOAD, headers=USER)
    assert response.status_code == 200, response.text
    saved = client.get("/api/mirrors/config", headers=USER).json()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page(extra_http_headers=USER)
            calls = 0
            deferred: list[Route] = []

            def configuration(route: Route) -> None:
                nonlocal calls
                calls += 1
                if calls == 1:
                    route.continue_()
                elif calls == 2:
                    route.fulfill(status=403, json={"detail": "Access revoked."})
                else:
                    deferred.append(route)

            page.route("**/api/mirrors/config", configuration)
            page.clock.install()
            page.goto(base_url + "/mod-web/mirrors")
            sync = page.get_by_role("article", name="Example", exact=True).get_by_role("button", name="Sync now")
            expect(sync).to_be_enabled()
            page.clock.fast_forward(31000)
            toast = page.get_by_role("region", name="Notifications", exact=True).get_by_role("article")
            expect(toast).to_contain_text("Access revoked.")
            expect(sync).to_be_disabled()
            retry = toast.get_by_role("button", name="Retry", exact=True)
            retry.click()
            expect(sync).to_be_disabled()
            assert len(deferred) == 1
            deferred.pop().fulfill(status=503, json={"detail": "Temporary outage."})
            expect(toast).to_contain_text("Temporary outage.")
            expect(sync).to_be_disabled()
            expect(page.get_by_role("button", name="Upload ZIP", exact=True)).to_be_disabled()
            page.clock.fast_forward(61000)
            assert calls == 3
            retry.click()
            expect(sync).to_be_disabled()
            assert len(deferred) == 1
            deferred.pop().fulfill(json=saved)
            expect(sync).to_be_enabled()
            expect(toast).to_have_count(0)
        finally:
            browser.close()


def test_failed_enable_keeps_the_mirror_disabled_and_allows_retry(
    browser_server: tuple[str, MirrorsFixture],
) -> None:
    base_url, (client, _, store) = browser_server
    response = client.post("/api/mirrors/git", json=PAYLOAD, headers=USER)
    assert response.status_code == 200
    disabled = store.disable_project(
        project_id="example", actor_user_id=42, can_manage_all=False
    )
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page(extra_http_headers=USER)
            deferred: list[Route] = []
            actions_url = "**/api/mirrors/projects/example/actions"
            page.route(actions_url, lambda route: deferred.append(route))
            page.goto(base_url + "/mod-web/mirrors")
            card = page.get_by_role("article", name="Example", exact=True)
            button = card.get_by_role("button", name="Enable mirror")
            button.click()
            expect(button).to_be_disabled()
            expect(card.get_by_role("status")).to_have_text("Working…")
            assert len(deferred) == 1
            deferred[0].fulfill(status=503, json={"detail": "Temporary outage."})
            toast = page.get_by_role("region", name="Notifications", exact=True).locator("article:not([inert])")
            expect(toast).to_contain_text("Temporary outage.")
            expect(toast).to_have_attribute("data-tone", "negative")
            expect(card.get_by_role("status")).to_have_text("disabled")
            expect(button).to_be_enabled()
            assert store.get_project("example") == disabled
            page.unroute(actions_url)
            button.click()
            expect(card.get_by_role("status")).to_have_text("published")
            expect(toast).to_contain_text("Mirror enabled.")
            expect(toast).to_have_attribute("data-tone", "positive")
            expect(toast).not_to_contain_text("Temporary outage.")
            expect(card.get_by_text("Next check", exact=True)).to_be_visible()
            assert store.manifest_path("example") is not None
        finally:
            browser.close()


def test_source_mode_switch_preserves_selected_branch_and_commit(
    browser_server: tuple[str, MirrorsFixture],
) -> None:
    base_url, (_, _, store) = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page(extra_http_headers=USER)
            page.goto(base_url + "/mod-web/mirrors")
            page.get_by_role("button", name="Link Git repository").click()
            page.get_by_label("Repository URL").fill(
                "https://github.com/example/project"
            )
            page.get_by_role("button", name="Fetch repository").click()
            reference = page.get_by_role(
                "combobox", name="Branch or commit", exact=True
            )
            expect(reference).to_have_value("main")
            reference.select_option("develop")
            page.get_by_label("Source mode").select_option("pinned_commit")
            expect(reference).to_have_value("a" * 40)
            page.get_by_label("Source mode").select_option("branch")
            expect(reference).to_have_value("develop")
            page.get_by_role("button", name="Change URL").click()
            page.get_by_label("Repository URL").fill("https://github.com/example/other")
            with (
                patch.object(
                    store._git_client,
                    "fetch_repository_metadata",
                    return_value={"name": "Other", "default_branch": "main"},
                ),
                patch.object(
                    store._git_client,
                    "fetch_json_list",
                    side_effect=lambda url: (
                        ({"name": "main"},)
                        if "/branches?" in url
                        else ({"sha": "b" * 40, "commit": {"message": "Other commit"}},)
                    ),
                ),
            ):
                page.get_by_role("button", name="Fetch repository").click()
                expect(reference).to_have_value("main")
                page.get_by_label("Source mode").select_option("pinned_commit")
                expect(reference).to_have_value("b" * 40)
        finally:
            browser.close()
