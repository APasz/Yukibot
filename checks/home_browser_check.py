"""Opt-in compiled Home checks, including real SSE delivery and responsive cards."""

from __future__ import annotations

import os
import shutil
import socket
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import expect, sync_playwright

from checks.home_frontend_check import ENTRY, NODE, SNAPSHOT
from checks.home_frontend_check import home as home
from web_api.home_models import HOME_HEARTBEAT_SECONDS
from web_dash.remote_node_monitor import (
    RemoteNodeAvailability,
    RemoteNodeMonitorSnapshot,
)
from web_dash.service import ModWebService
from web_dash.types import ModWebNodeLink

pytestmark = pytest.mark.skipif(
    not os.environ.get("YUKIBOT_HOME_BROWSER"), reason="Opt-in browser checks."
)


@pytest.fixture
def home_server(
    home: tuple[TestClient, ModWebService], tmp_path: Path
) -> Iterator[tuple[str, ModWebService]]:
    client, service = home
    dist = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    shutil.copy2(dist / "index.html", tmp_path / "frontend" / "index.html")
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
                    raise RuntimeError("Home browser test server did not start.")
                time.sleep(0.01)
            yield base_url, service
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            if thread.is_alive():
                raise RuntimeError("Home browser test server did not stop.")


def test_layout_live_updates_cached_offline_state_and_expiry(
    home_server: tuple[str, ModWebService], tmp_path: Path
) -> None:
    base_url, service = home_server
    other = replace(
        NODE, node_name="yuki", label="Yuki", url="/mod-web/nodes/yuki/system"
    )
    snapshots = {
        NODE.node_name: replace(SNAPSHOT, availability=RemoteNodeAvailability.ONLINE),
        other.node_name: replace(
            SNAPSHOT,
            node=other,
            app_entries=(
                replace(ENTRY, node=other.node_name, friendly="Other instance"),
            ),
        ),
    }
    callbacks: list[Callable[[RemoteNodeMonitorSnapshot], None]] = []
    disconnected = threading.Event()

    def subscribe(
        *,
        node: ModWebNodeLink,
        on_update: Callable[[RemoteNodeMonitorSnapshot], None],
        replay: bool,
    ) -> Callable[[], None]:
        assert not replay
        disconnected.clear()
        callbacks.append(on_update)

        def unsubscribe() -> None:
            callbacks.remove(on_update)
            if not callbacks:
                disconnected.set()

        return unsubscribe

    with (
        patch.object(service, "_node_links", return_value=(NODE, other)),
        patch.object(
            service,
            "_remote_node_monitor_snapshot",
            side_effect=lambda *, node: snapshots[node.node_name],
        ),
        patch.object(service, "_subscribe_remote_node_monitor", side_effect=subscribe),
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        page = browser.new_page(
            extra_http_headers={"x-test-auth": "yes"},
            viewport={"width": 1440, "height": 1000},
        )
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.clock.install()
        page.goto(f"{base_url}/mod-web")
        expect(page).to_have_title("Dashboard · Yukibot")
        expect(
            page.get_by_role("heading", name="Dashboard", exact=True)
        ).to_be_visible()
        expect(
            page.locator(".home-summary").get_by_text("Live", exact=True)
        ).to_be_visible()
        assert page.locator(".home-app").count() == 2
        assert page.locator(".home-app [aria-expanded]").count() == 0
        for width in (1440, 1024, 768, 320):
            page.set_viewport_size({"width": width, "height": 1000})
            expect(page.locator(".home-app").first).to_be_visible()
            groups = page.locator(".home-node").evaluate_all(
                "nodes => nodes.map(node => {const r=node.getBoundingClientRect(); return {left:r.left, right:r.right, top:r.top, bottom:r.bottom};})"
            )
            if width >= 1024:
                assert abs(groups[0]["top"] - groups[1]["top"]) < 1
                assert groups[1]["left"] > groups[0]["right"]
            else:
                assert groups[1]["top"] > groups[0]["bottom"]
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            geometry = page.locator(".home-app").first.evaluate(
                "card => {const strip=card.querySelector('.home-state-strip').getBoundingClientRect(), rail=card.querySelector('.home-capabilities').getBoundingClientRect(); return {strip:strip.bottom, rail:rail.bottom, left:rail.left, edge:strip.right};}"
            )
            assert abs(geometry["strip"] - geometry["rail"]) < 1
            assert abs(geometry["left"] - geometry["edge"]) < 1
            page.screenshot(path=str(tmp_path / f"home-{width}.png"), full_page=True)

        snapshots[NODE.node_name] = SNAPSHOT
        for callback in tuple(callbacks):
            callback(SNAPSHOT)
        first = page.locator(".home-node").first
        expect(first).to_have_attribute("data-availability", "offline")
        expect(first.get_by_text("Last updated", exact=False)).to_be_visible()
        expect(first.locator(".home-app")).to_have_attribute("data-stale", "true")
        expect(
            first.get_by_role("heading", name="Survival", exact=True)
        ).to_be_visible()
        expect(first.get_by_label("CPU points: 8 available out of 12")).to_be_visible()
        assert errors == []

        page.evaluate(
            "Object.defineProperty(document, 'hidden', {value:true, configurable:true}); document.dispatchEvent(new Event('visibilitychange'));"
        )
        expect(
            page.locator(".home-summary").get_by_text("Last-known state", exact=True)
        ).to_be_visible()
        assert disconnected.wait(2)
        assert callbacks == []
        page.evaluate(
            "Object.defineProperty(document, 'hidden', {value:false, configurable:true}); document.dispatchEvent(new Event('visibilitychange'));"
        )
        expect(
            page.locator(".home-summary").get_by_text("Live", exact=True)
        ).to_be_visible()
        assert len(callbacks) == 2

        page.clock.fast_forward(int(HOME_HEARTBEAT_SECONDS * 3_000) + 1)
        assert disconnected.wait(2)
        expect(page.locator(".home-summary")).to_contain_text("Last-known state")
        retry = page.get_by_role("button", name="Retry", exact=True)
        expect(retry).to_be_visible()
        divider = retry.evaluate(
            "button => getComputedStyle(button).borderInlineStartColor"
        )
        retry.hover()
        expect(retry).to_have_css("border-inline-start-color", divider)
        page.clock.fast_forward(2_000)
        expect(page.locator(".home-summary")).to_contain_text("Live")
        assert len(callbacks) == 2

        with patch.object(
            service, "_require_http_user", side_effect=HTTPException(403, "Revoked")
        ):
            for callback in tuple(callbacks):
                callback(SNAPSHOT)
            expect(page.get_by_role("alert")).to_contain_text("no longer have access")
            expect(page.locator(".home-app")).to_have_count(0)
            expect(page.locator(".account-identity")).to_have_count(0)
            assert disconnected.wait(2)
            page.clock.fast_forward(60_000)
            assert callbacks == []

        page.goto(f"{base_url}/mod-web?dev_api=invalid-parameter")
        expect(page.get_by_role("alert")).to_contain_text("dev_api")
        expect(page.get_by_role("button", name="Retry")).to_have_count(0)

        page.goto(f"{base_url}/mod-web?dev_api=0&dev_api=1")
        expect(page.locator(".home-summary")).to_contain_text("Live")
        expect(first.locator(".home-api-links")).to_contain_text("Mods")
        chat = first.locator(".home-features").get_by_role("link", name="Chat")
        expect(chat).to_have_attribute(
            "href", "/mod-web/nodes/erin/mods/survival?dev_api=1&tab=chat"
        )
        with page.context.expect_page() as popout:
            chat.click(modifiers=["Shift"])
        popout.value.wait_for_url("**/chat/survival?dev_api=1")
        popout.value.close()
        assert errors == []
        with patch.object(
            service, "_require_http_user", side_effect=HTTPException(401, "Expired")
        ):
            for callback in tuple(callbacks):
                callback(SNAPSHOT)
            page.wait_for_url("**/auth/signin?**")
            assert "next_path=%2Fmod-web" in page.url
        browser.close()
