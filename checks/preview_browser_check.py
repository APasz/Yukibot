"""Opt-in Chromium checks for the Svelte preview hub, frames, and request isolation."""

from __future__ import annotations

import os
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

from checks.preview_check import previews as previews
from web_dash.service import ModWebService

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
            page.goto(base_url + "/mod-web/dev/previews")
            expect(page.get_by_role("heading", name="Dev Previews", exact=True)).to_be_visible()
            expect(page.get_by_role("link", name="Inline notices", exact=False)).to_be_visible()
            picker = page.get_by_role("combobox", name="Scenario", exact=True)
            try:
                expect(picker).to_be_visible(timeout=5000)
            except AssertionError as error:
                page.screenshot(path=str(directory / f"dev-previews-failure-{width}.png"), full_page=True)
                raise AssertionError(f"{page.locator('body').inner_text()}\nBrowser errors: {errors}") from error
            for preview in service.dev_preview_configuration().errors:
                picker.select_option(preview.url)
                frame = page.frame_locator("iframe")
                expect(frame.get_by_role("heading", name=preview.page.title, exact=True)).to_be_visible()
                if preview.page.detail_text:
                    expect(frame.locator("pre")).to_have_text(preview.page.detail_text)
                assert frame.locator("body").evaluate("() => document.documentElement.scrollWidth <= innerWidth")
            page.screenshot(path=str(directory / f"dev-previews-{width}.png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert errors == []
        finally:
            browser.close()


@pytest.mark.parametrize("width", [320, 1440])
def test_all_inline_scenarios_reset_and_never_call_live_apis(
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
            count = 0
            for page_name in pages:
                page_picker.select_option(page_name)
                scenarios: list[str] = scenario_picker.locator("option").evaluate_all("options => options.map(option => option.value)")
                for scenario_id in scenarios:
                    scenario_picker.select_option(scenario_id)
                    frame = page.frame_locator("iframe")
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
            expect(frame.get_by_role("alert")).to_be_visible()
            frame.get_by_role("button", name="Retry", exact=True).click()
            expect(frame.get_by_role("alert")).to_have_count(0)
            page.get_by_role("button", name="Reset preview").click()
            expect(page.frame_locator("iframe").get_by_role("alert")).to_be_visible()
            if width == 1440:
                page.get_by_role("combobox", name="Viewport", exact=True).select_option("phone")
                assert page.frame_locator("iframe").locator("body").evaluate("innerWidth") == 390
                page.screenshot(path=str(directory / "inline-phone.png"))
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert [url for url in requests if "/api/" in url] == []
            assert errors == []
        finally:
            browser.close()
