"""Opt-in compiled browser coverage for chat."""

import os
import shutil
import socket
import threading
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import expect, sync_playwright

from checks.browser_layout import error_toast
from checks.chat_frontend_check import CHAT_API, ChatFixture, chat as chat, event
from web_dash.types import _ModWebChatPanelSignal

pytestmark = pytest.mark.skipif(not os.environ.get("YUKIBOT_CHAT_BROWSER"), reason="Opt-in browser checks.")


def test_chat_live_page_and_reply(chat: ChatFixture, tmp_path: Path) -> None:
    client, service, callbacks = chat.client, chat.service, chat.callbacks
    dist = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    shutil.copy2(dist / "index.html", tmp_path / "frontend" / "index.html")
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
                    raise RuntimeError("Chat browser test server did not start.")
                time.sleep(0.01)
            with sync_playwright() as playwright:
                with playwright.chromium.launch(
                    executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
                ) as browser:
                    page = browser.new_page(
                        extra_http_headers={"x-test-auth": "yes"},
                        viewport={"width": 600, "height": 900},
                        timezone_id="UTC",
                        locale="en-US",
                    )
                    page.set_default_timeout(5000)
                    errors: list[str] = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.route("https://example.com/**", lambda route: route.fulfill(
                        content_type="image/svg+xml",
                        body='<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"/>',
                    ))
                    with (
                        patch.object(
                            service,
                            "_remote_publish_web_chat_async",
                            new=AsyncMock(return_value=event("sent", id="event-3")),
                        ) as publish,
                    ):
                        page.goto(f"{base_url}/mod-web/nodes/erin/chat/game")
                        expect(page.get_by_role("heading", name="Game Chat")).to_be_visible()
                        expect(page.get_by_text("Hello world")).to_be_visible()
                        expect(page.get_by_role("link", name="Map")).to_have_attribute(
                            "href", "https://example.com/map"
                        )
                        expect(page.get_by_text("Live", exact=True)).to_be_visible()
                        assert len(callbacks) == 1
                        incoming = event("A live message <t:1700000000:T>", id="event-2")
                        callbacks[0](_ModWebChatPanelSignal.chat(events=(incoming,)))
                        expect(page.get_by_text("A live message 22:13:20")).to_be_visible()
                        page.evaluate("() => { navigator.clipboard.writeText = async () => { throw new Error('Denied') } }")
                        for _ in range(2):
                            page.get_by_label("Message actions").first.click()
                            page.get_by_role("button", name="Copy", exact=True).click()
                            failure = error_toast(page, "Chat")
                            expect(failure).to_contain_text("Could not copy the message")
                            failure.get_by_role("button", name="Dismiss notification").click()
                        page.get_by_label("Message actions").first.click()
                        page.get_by_role("button", name="Reply").click()
                        expect(page.get_by_text("Replying to", exact=False)).to_be_visible()
                        expect(page.get_by_role("button", name="Reply", exact=True)).to_have_count(0)
                        composer = page.get_by_label("Message", exact=True)
                        send = page.get_by_role("button", name="Send", exact=False)
                        composer.fill("A reply")
                        page.route(
                            f"**{CHAT_API}/messages",
                            lambda route: route.fulfill(status=503, json={"detail": "Relay unavailable"}),
                            times=1,
                        )
                        send.click()
                        alert = error_toast(page)
                        expect(alert).to_contain_text("Chat send failed: Relay unavailable")
                        expect(composer).to_have_value("A reply")
                        alert.get_by_role("button", name="Dismiss").click()
                        publish.assert_not_awaited()
                        send.click()
                        expect(composer).to_have_value("")
                        publish.assert_awaited_once()
                        assert publish.call_args.kwargs["request"].reply_to_event_id == "event-1"
                        page.set_viewport_size({"width": 360, "height": 740})
                        incoming = event("x" * 1000, id="long")
                        callbacks[0](_ModWebChatPanelSignal.chat(events=(incoming,)))
                        expect(page.locator(".chat-message").last).to_contain_text(incoming.content)
                        page.get_by_label("Message actions").last.click()
                        page.get_by_role("button", name="Reply", exact=True).click()
                        cancel = page.get_by_role("button", name="Cancel", exact=True)
                        expect(cancel).to_be_visible()
                        if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
                            page.screenshot(path=Path(directory) / "chat-mobile.png", full_page=True)
                        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                        expect(cancel).to_be_in_viewport(ratio=1)
                        expect(composer).to_be_in_viewport(ratio=1)
                        cancel.click()
                        page.goto(f"{base_url}/mod-web/nodes/erin/chat/game?embedded=1")
                        expect(page.get_by_role("heading", name="Game Chat")).to_be_visible()
                        assert page.locator(".site-header").count() == 0
                        expect(page.get_by_label("Message", exact=True)).to_be_visible()
                        assert not errors
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()
