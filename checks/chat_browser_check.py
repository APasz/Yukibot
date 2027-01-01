"""Opt-in compiled browser coverage for chat."""

import os
import re
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from playwright.sync_api import Browser, Page, Request, Route, expect

import identity
from apps._install_types import MinecraftLoader
from chat_contracts import CHAT_HISTORY_LIMIT
from chat_hub import ChatAuthor, ChatAuthorKind, ChatEndpointId, ChatLink, ChatMessageReference, ChatReferenceKind
from checks.browser_layout import browser as browser
from checks.browser_layout import error_toast
from checks.browser_server import serve_frontend
from checks.chat_helpers import AUTH, CHAT_API, USER, ChatFixture, event
from checks.chat_helpers import chat as chat
from checks.identity_helpers import isolated_name_cache
from checks.workspace_helpers import runtime_summary
from relay_notices import GameEventNotice, RelayNoticeSeverity, RelayNoticeSource
from web_dash.types import _ModWebChatPanelSignal

pytestmark = pytest.mark.skipif(not os.environ.get("YUKIBOT_CHAT_BROWSER"), reason="Opt-in browser checks.")


def serve_test_image(route: Route) -> None:
    route.fulfill(
        content_type="image/svg+xml",
        body='<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"/>',
    )


@pytest.fixture
def chat_page(browser: Browser, chat: ChatFixture, tmp_path: Path) -> Iterator[Page]:
    client = chat.client
    with serve_frontend(client, tmp_path / "frontend") as base_url:
        with browser.new_page(
            extra_http_headers=AUTH,
            viewport={"width": 600, "height": 900},
            timezone_id="UTC",
            locale="en-US",
        ) as page:
            page.set_default_timeout(5000)
            errors: list[str] = []

            def check_request(request: Request) -> None:
                if "/api/transfers" in request.url or request.resource_type == "media":
                    errors.append(f"Unexpected background request to {request.url}")

            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", check_request)
            page.route("https://example.com/**", serve_test_image)
            page.route("https://cdn.discordapp.com/**", serve_test_image)
            page.goto(f"{base_url}/mod-web/nodes/erin/chat/game")
            expect(page.get_by_text("Live", exact=True)).to_be_visible()
            assert len(chat.callbacks) == 1
            yield page
            assert not errors


def test_chat_live_page_and_reply(chat: ChatFixture, chat_page: Page) -> None:
    page = chat_page
    expect(page.get_by_role("heading", name="Game Chat")).to_be_visible()
    expect(page.locator(".site-header")).to_have_count(0)
    expect(page.get_by_text("Hello world")).to_be_visible()
    expect(page.get_by_role("link", name="Map")).to_have_attribute("href", "https://example.com/map")
    with patch.object(
        chat.service,
        "_remote_publish_web_chat_async",
        new=AsyncMock(return_value=event("sent", id="event-3")),
    ) as publish:
        incoming = event("A live message <t:1700000000:T>", id="event-2")
        chat.callbacks[0](_ModWebChatPanelSignal.chat(events=(incoming,)))
        expect(page.get_by_text("A live message 22:13:20")).to_be_visible()
        page.evaluate("() => { navigator.clipboard.writeText = async () => { throw new Error('Denied') } }")
        for _ in range(2):
            page.get_by_label("Message actions").first.click()
            page.get_by_role("button", name="Copy", exact=True).click()
            failure = error_toast(page, "Chat")
            expect(failure).to_contain_text("Could not copy the message")
            failure.get_by_role("button", name="Dismiss notification").click()
        page.get_by_text("Hello world").click(button="right")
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
        chat.callbacks[0](_ModWebChatPanelSignal.chat(events=(incoming,)))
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
        page.goto(page.url + "?embedded=1")
        expect(page.get_by_role("heading", name="Game Chat")).to_be_visible()
        assert page.locator(".site-header").count() == 0
        expect(page.get_by_label("Message", exact=True)).to_be_visible()


@pytest.mark.parametrize("body", ['{"id":"sent"}', '{"id":', ''])
def test_chat_refreshes_invalid_send_confirmation_without_resending(
    chat: ChatFixture, chat_page: Page, body: str,
) -> None:
    posts: list[Request] = []

    def confirm(route: Route) -> None:
        posts.append(route.request)
        chat.read_history.return_value = replace(
            chat.read_history.return_value, events=(event("Accepted", id="sent"),)
        )
        route.fulfill(content_type="application/json", body=body)

    chat_page.route(f"**{CHAT_API}/messages", confirm)
    composer = chat_page.get_by_label("Message", exact=True)
    composer.fill("Accepted")
    chat_page.get_by_role("button", name="Send").click()
    expect(chat_page.get_by_role("log").get_by_text("Accepted")).to_be_visible()
    expect(chat_page.get_by_text("Live", exact=True)).to_be_visible()
    expect(composer).to_have_value("")
    assert len(posts) == 1


def test_chat_offline_retries_preserve_unsent_draft(chat_page: Page) -> None:
    page = chat_page
    page.emulate_media(reduced_motion="reduce")
    composer = page.get_by_label("Message", exact=True)
    composer.fill("Unsent draft")
    page.context.set_offline(True)
    toast = page.get_by_role("article", name="Connection interrupted")
    retry = toast.get_by_role("button", name="Retry", exact=True)
    for _ in range(3):
        with page.expect_request(f"**{CHAT_API}/config"):
            retry.click()
        expect(retry).to_be_enabled()
        expect(toast).not_to_contain_text("will reload")
    page.context.set_offline(False)
    expect(page.get_by_text("Live", exact=True)).to_be_visible()
    expect(toast).to_have_count(0)
    expect(composer).to_have_value("Unsent draft")


def test_chat_retry_reloads_only_after_two_matching_manual_failures(chat_page: Page) -> None:
    page = chat_page
    page.emulate_media(reduced_motion="reduce")
    config = f"**{CHAT_API}/config"
    page.route(config, lambda route: route.fulfill(json={"snapshot": {"messages": [{"id": "incomplete"}]}}))
    reconnect = "document.dispatchEvent(new Event('visibilitychange'))"
    page.evaluate(reconnect)
    toast = page.get_by_role("article", name="Connection interrupted")
    retry = toast.get_by_role("button", name="Retry", exact=True)
    expect(toast).to_contain_text("The chat received invalid data.")
    with page.expect_response(lambda response: response.url.endswith("/config")):
        page.evaluate(reconnect)
    expect(toast).not_to_contain_text("will reload")
    retry.click()
    expect(toast).to_contain_text("will reload")

    composer = page.get_by_label("Message", exact=True)
    composer.fill("Unsent draft")
    page.once("dialog", lambda dialog: dialog.dismiss())
    with page.expect_event("dialog") as prompt:
        retry.click()
    assert prompt.value.type == "beforeunload"
    expect(composer).to_have_value("Unsent draft")
    composer.fill("")
    with page.expect_event("load"):
        retry.click()
    expect(toast).to_be_visible()
    expect(toast).not_to_contain_text("will reload")
    page.unroute(config)
    retry.click()
    expect(page.get_by_text("Live", exact=True)).to_be_visible()
    expect(toast).to_have_count(0)


def test_chat_follows_new_messages_until_scrolled_back(chat: ChatFixture, chat_page: Page) -> None:
    page = chat_page
    page.set_viewport_size({"width": 390, "height": 740})
    feed = page.get_by_role("log", name="Chat messages")
    assert feed.evaluate("element => element.clientWidth === innerWidth")
    trigger = feed.get_by_role("button", name="Message actions")
    trigger.press("Enter")
    expect(trigger).to_have_css("opacity", "1")
    expect(page.get_by_role("button", name="Reply")).to_be_visible()
    page.keyboard.press("Escape")
    push = chat.callbacks[0]
    lines = tuple(replace(event(f"Line {i}", id=f"line-{i}"), links=()) for i in range(40))
    push(_ModWebChatPanelSignal.chat(events=lines))
    expect(page.get_by_text("Line 39", exact=True)).to_be_in_viewport(ratio=1)
    page.set_viewport_size({"width": 320, "height": 620})
    expect(page.get_by_text("Line 39", exact=True)).to_be_in_viewport(ratio=1)
    feed.press("Home")
    jump = page.get_by_role("button", name="Jump to latest")
    expect(jump).to_be_visible()
    incoming = event("Latest", id="latest")
    push(_ModWebChatPanelSignal.chat(events=(incoming,)))
    expect(jump).to_contain_text("1 new")
    expect(page.get_by_text("Hello world")).to_be_in_viewport(ratio=1)
    push(_ModWebChatPanelSignal.chat(events=(incoming, event("Last line", id="last"))))
    expect(jump).to_contain_text("2 new")
    jump.click()
    expect(jump).to_have_count(0)
    expect(page.get_by_text("Last line", exact=True)).to_be_in_viewport(ratio=1)
    push(_ModWebChatPanelSignal.chat(events=(event("Following", id="follow"),)))
    expect(page.get_by_text("Following", exact=True)).to_be_in_viewport(ratio=1)


def test_chat_follows_when_history_rotates_at_constant_height(chat: ChatFixture, chat_page: Page) -> None:
    def append(start: int, count: int) -> None:
        lines = tuple(replace(event(f"Line {i}", id=str(i)), links=()) for i in range(start, start + count))
        chat.callbacks[0](_ModWebChatPanelSignal.chat(events=lines))
        expect(chat_page.get_by_text(lines[-1].content, exact=True)).to_be_in_viewport(ratio=1)

    append(0, CHAT_HISTORY_LIMIT)
    append(CHAT_HISTORY_LIMIT, 3)
    expect(chat_page.locator(".chat-message")).to_have_count(CHAT_HISTORY_LIMIT)
    expect(chat_page.get_by_role("button", name="Jump to latest")).to_have_count(0)


def test_chat_source_and_lazy_media(chat: ChatFixture, chat_page: Page) -> None:
    page = chat_page
    post = event("Clips", id="clips")
    author = replace(post.author, display_name="Taylor", avatar_uri="https://example.com/avatar.png")
    clips = tuple(ChatLink(url=f"https://example.com/clip.{suffix}") for suffix in ("mp4", "mp3"))
    chat.callbacks[0](_ModWebChatPanelSignal.chat(events=(replace(post, author=author, links=clips),)))
    row = page.locator(".chat-message").last
    avatar = row.locator(".author img")
    expect(avatar).to_have_css("border-radius", "0px")
    assert avatar.evaluate("element => element.width === element.height")
    for kind in ("video", "audio"):
        expect(row.locator(kind)).to_have_attribute("preload", "none")
    for width in (980, 320):
        page.set_viewport_size({"width": width, "height": 740})
        assert row.locator(".message-head").evaluate("""header =>
            header.querySelector('.source').getBoundingClientRect().right === header.getBoundingClientRect().right
        """)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_chat_avatar_tracks_loader_without_new_messages(chat: ChatFixture, chat_page: Page) -> None:
    icon = chat_page.locator(".chat-message.game .avatar img").first
    initial_reads = chat.read_history.await_count
    stats = runtime_summary()
    for loader, name in ((MinecraftLoader.QUILT, "quilt"), (None, "minecraft")):
        chat.callbacks[0](_ModWebChatPanelSignal.runtime(app_stats=replace(stats, minecraft_loader=loader)))
        expect(icon).to_have_attribute("src", re.compile(rf"/{name}-.*\.png$"))
    assert chat.read_history.await_count == initial_reads


def test_chat_avatar_fallbacks_by_source(chat: ChatFixture, chat_page: Page, tmp_path: Path) -> None:
    page = chat_page
    game = page.locator(".chat-message.game").first
    expect(game).to_have_css("border-left-width", "2px")
    icon = game.locator(".avatar img")
    expect(icon).to_be_visible()
    game_src = icon.get_attribute("src")
    assert game_src and "minecraft" in game_src
    broken = "https://example.com/broken.png"
    page.route(broken, lambda route: route.abort())
    discord = ChatEndpointId.discord_channel(123)
    linked = ChatAuthor(ChatAuthorKind.DISCORD_USER, "Taylor", discord_user_id=99, avatar_uri=broken)
    posts = (
        replace(event(id="linked"), source=discord, author=linked),
        replace(event(id="missing"), source=discord, author=ChatAuthor(ChatAuthorKind.DISCORD_USER, "Sam")),
        replace(
            event(id="web"),
            source=ChatEndpointId.web_session("tab"),
            author=ChatAuthor(ChatAuthorKind.WEB_USER, "Jean", avatar_uri=broken),
        ),
        replace(event(id="system"), author=ChatAuthor(ChatAuthorKind.SYSTEM, "System")),
        replace(event(id="player"), author=ChatAuthor(ChatAuthorKind.GAME_PLAYER, "Pip", avatar_uri=broken)),
    )
    with isolated_name_cache(tmp_path) as names:
        names.by_id[99] = identity.UserNames(avatar_hash="taylor")
        chat.callbacks[0](_ModWebChatPanelSignal.chat(events=posts))
        authors = page.locator(".chat-message.discord .avatar")
        expect(authors.first.locator("img")).to_have_attribute(
            "src", "https://cdn.discordapp.com/avatars/99/taylor.png?size=128"
        )
        expect(authors.last.locator("svg")).to_be_visible()
        expect(page.locator(".chat-message.web .avatar svg")).to_be_visible()
        expect(page.locator(".chat-message.system .avatar img")).to_have_attribute("src", game_src)
        expect(page.locator(".chat-message.game .avatar img").last).to_have_attribute("src", game_src)
        for kind, color in (
            ("game", "rgb(167, 139, 250)"),
            ("discord", "rgb(88, 101, 242)"),
            ("web", "rgb(45, 212, 191)"),
            ("system", "rgb(113, 113, 122)"),
        ):
            row = page.locator(f".chat-message.{kind}").first
            expect(row).to_have_css("border-left-color", color)
            expect(row.locator(".avatar")).to_have_css("color", color)


def test_chat_colours_and_personal_highlights(chat: ChatFixture, chat_page: Page, tmp_path: Path) -> None:
    page = chat_page
    system = ChatAuthor(ChatAuthorKind.SYSTEM, "System")
    dark = ChatAuthor(ChatAuthorKind.DISCORD_USER, "Taylor", color_hex="#080818")
    bright = ChatAuthor(ChatAuthorKind.DISCORD_USER, "Sam", color_hex="#66ccaa")
    post = replace(event(), source=ChatEndpointId.discord_channel(123), links=(), author=dark)
    notices = tuple(
        replace(
            event(id=severity.value), author=system, links=(),
            notice=GameEventNotice(severity.value, None, RelayNoticeSource.APP_LOG, severity),
        )
        for severity in RelayNoticeSeverity
    )
    posts = (
        replace(post, id="plain", content="Hello"),
        replace(post, id="mention", content="Hey <@42>!"),
        replace(
            post, id="reply", author=bright, content="I can help.", reference_kind=ChatReferenceKind.REPLY,
            reference=ChatMessageReference("Finch", "Anyone free?", discord_user_id=USER.discord_id),
        ),
        *notices,
    )
    with isolated_name_cache(tmp_path):
        chat.callbacks[0](_ModWebChatPanelSignal.chat(events=posts))
        rows = page.locator(".chat-message")
        expect(rows).to_have_count(1 + len(posts))
        expect(page.locator(".continued.addressed")).to_contain_text("Hey")
        expect(page.locator(".addressed .reference")).to_contain_text("Anyone free?")
        expect(page.locator(".addressed")).to_have_count(2)
        expect(page.locator(".system [data-tone]")).to_have_text(["info", "warning", "error"])

        # Compare rendered pixels so the test is independent of CSS colour serialisation.
        colours = rows.evaluate_all("""rows => {
            const ctx = new OffscreenCanvas(1, 1).getContext('2d');
            function rgba(value) {
                ctx.clearRect(0, 0, 1, 1);
                ctx.fillStyle = value;
                ctx.fillRect(0, 0, 1, 1);
                return [...ctx.getImageData(0, 0, 1, 1).data];
            }
            return rows.map(row => {
                const name = row.querySelector('.author strong');
                return {name: name && rgba(getComputedStyle(name).color), bg: rgba(getComputedStyle(row).backgroundColor)};
            });
        }""")
        _, plain, mention, reply, info, warning, error = colours
        assert min(plain["name"][:3]) > 120
        assert reply["name"] == [102, 204, 170, 255]
        assert plain["bg"] == info["bg"] == [0, 0, 0, 0]
        assert mention["bg"] == reply["bg"]
        assert mention["bg"][0] > mention["bg"][1] > mention["bg"][2]
        assert mention["bg"][3] > warning["bg"][3] == error["bg"][3] > 0
        assert warning["bg"][1] > error["bg"][1]
        if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
            page.screenshot(path=Path(directory) / "chat-colours.png")
