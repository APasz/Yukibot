"""Browser chat access, presentation and relay contracts."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

import identity
from apps._app import AppRuntimeFault, AppRuntimeFaultKind
from chat_contracts import CHAT_HISTORY_LIMIT, WEB_CHAT_MESSAGE_MAX_LENGTH
from chat_hub import (
    DEFAULT_CHAT_AUTHOR_COLOR_HEX, ChatAuthor, ChatAuthorKind, ChatEndpointId, ChatEvent, ChatLink,
    ChatMessageReference, ChatReferenceKind,
)
from checks.name_cache_check import isolated_name_cache
from checks.workspace_shell_check import runtime_summary
from mod_web_auth import ModWebUser
from node_api.app_state import NodeAppEntry
from node_api.chat import NodeChatRoomSnapshot
from user_preferences import ModWebUserSettings
from web_api.browser import BrowserIdentity, sign_in_url
from web_api.chat_models import ChatMessage, ChatSnapshot
from web_api.chat_routes import create_chat_router
from web_api.theme import CHAT_AUTHOR_COLORS
from web_dash.service import ModWebService
from web_dash.types import ModWebNodeLink, RemoteNodeCircuitOpenError, _ModWebChatPanelSignal

AUTH = {"x-test-auth": "yes"}
CHAT_API = "/api/chat/erin/game"
USER = ModWebUser(42, "Finch", None, None)
NODE = ModWebNodeLink("erin", "Erin", "/", "/", "/", False)
ENTRY = NodeAppEntry(
    name="game",
    friendly="Game",
    node="erin",
    running=True,
    enabled=True,
    supports_mods=False,
    supports_configs=False,
    supports_chat=True,
    scope="minecraft",
    map_url="https://example.com/map",
)
type Callback = Callable[[_ModWebChatPanelSignal], None]


def event(content: str = "Hello **world**", *, id: str = "event-1") -> ChatEvent:
    return ChatEvent(
        room_id=ENTRY.name,
        source=ChatEndpointId.app(ENTRY.name),
        author=ChatAuthor(kind=ChatAuthorKind.GAME_PLAYER, display_name=USER.display_name),
        content=content,
        id=id,
        created_at=123.0,
        links=(ChatLink(url="https://example.com/image.png", label="Picture"),),
    )


@dataclass
class ChatFixture:
    client: TestClient
    service: ModWebService
    callbacks: list[Callback]
    read_history: AsyncMock
    read_stats: AsyncMock

    def stream(self) -> AsyncGenerator[str]:
        request = Request({"type": "http", "method": "GET", "path": "/", "headers": [(b"x-test-auth", b"yes")]})
        return self.service.browser_chat_events(request, USER, NODE, ENTRY.name)


@pytest.fixture
def chat(tmp_path: Path) -> Iterator[ChatFixture]:
    service = ModWebService()
    snapshot = NodeChatRoomSnapshot(room_id=ENTRY.name, endpoint_count=1, events=(event(),), revision=1)
    assets = tmp_path / "frontend"
    assets.mkdir()
    (assets / "index.html").write_text('<div id="app"></div>', encoding="utf-8")
    application = FastAPI()
    application.include_router(create_chat_router(service, frontend_root=assets))
    callbacks: list[Callback] = []

    def subscribe(node: ModWebNodeLink, name: str, user: ModWebUser, callback: Callback) -> Callable[[], None]:
        assert (node, name, user) == (NODE, ENTRY.name, USER)
        callbacks.append(callback)
        return lambda: callbacks.remove(callback)

    def authorize(request: Request, **_: object) -> ModWebUser:
        if request.headers.get("x-test-auth") != "yes":
            raise HTTPException(401, "Sign in required.")
        return USER

    with (
        patch.object(service, "_require_http_user", side_effect=authorize),
        patch.object(service._backend, "user_settings_for", return_value=ModWebUserSettings()),
        patch.object(service, "_default_mod_web_node_name", return_value=NODE.node_name),
        patch.object(service, "_remote_node_link", return_value=NODE),
        patch.object(service, "_remote_app_entry_async", new=AsyncMock(return_value=ENTRY)),
        patch.object(service, "_remote_chat_snapshot_async", new=AsyncMock(return_value=snapshot)) as read_history,
        patch.object(service, "_remote_app_runtime_summary_async", new=AsyncMock(return_value=None)) as read_stats,
        patch.object(service, "_subscribe_chat_updates", side_effect=subscribe),
        patch.object(
            service,
            "browser_identity_for",
            return_value=BrowserIdentity(user_id="42", display_name="Finch", is_admin=False),
        ),
        TestClient(application) as client,
    ):
        yield ChatFixture(client, service, callbacks, read_history, read_stats)


def test_chat_page_requires_a_session(chat: ChatFixture) -> None:
    response = chat.client.get("/mod-web/nodes/erin/chat/game", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/auth/signin?")
    assert chat.client.get("/mod-web/nodes/erin/chat/game", headers=AUTH).status_code == 200
    assert chat.client.get(f"{CHAT_API}/config").status_code == 401


@pytest.mark.parametrize("alias", ["/chat/game", "/mod-web/chat/game"])
def test_chat_links_keep_query_parameters(chat: ChatFixture, alias: str) -> None:
    destination = alias + "?embedded=1"
    login = chat.client.get(destination, follow_redirects=False)
    assert login.status_code == 303
    assert login.headers["location"] == sign_in_url(destination)
    response = chat.client.get(destination, headers=AUTH, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/mod-web/nodes/erin/chat/game?embedded=1"


@pytest.mark.parametrize("endpoint", ["config", "events"])
def test_chat_returns_retryable_errors_while_node_restarts(chat: ChatFixture, endpoint: str) -> None:
    offline = RemoteNodeCircuitOpenError(node_name=NODE.node_name, retry_after_seconds=15)
    with patch.object(chat.service, "_remote_app_entry_async", side_effect=[RuntimeError("private URL"), offline]):
        url = f"{CHAT_API}/{endpoint}"
        response = chat.client.get(url, headers=AUTH)
        assert response.status_code == 502
        assert "private URL" not in response.text
        assert chat.client.get(url, headers=AUTH).status_code == 503
    assert not chat.callbacks


def test_chat_configuration_reuses_escaped_markup_and_media(chat: ChatFixture) -> None:
    result = chat.client.get(f"{CHAT_API}/config", headers=AUTH)
    assert result.status_code == 200
    config = result.json()
    assert config["map_url"] == ENTRY.map_url
    assert config["scope"] == ENTRY.scope
    assert config["install_profile"] == ENTRY.install_profile.value
    assert config["use_24_hour_time"] is True
    assert config["history_limit"] == CHAT_HISTORY_LIMIT
    assert config["max_message_length"] == WEB_CHAT_MESSAGE_MAX_LENGTH
    message = config["snapshot"]["messages"][0]
    assert "<strong>world</strong>" in message["html"]
    assert message["assets"] == [{"label": "Picture", "url": "https://example.com/image.png", "kind": "image"}]
    dangerous = chat.service._browser_chat_message(event("<script>alert(1)</script>"))
    assert "<script>" not in dangerous.html
    assert "&lt;script&gt;" in dangerous.html


def test_chat_author_palette_tracks_identity_and_leaves_system_names_neutral() -> None:
    post = event()

    def color(author: ChatAuthor) -> str:
        return ModWebService._chat_author_color_hex(replace(post, author=author))

    player = replace(post.author, id="player-1")
    assert color(player) in CHAT_AUTHOR_COLORS
    assert color(player) == color(replace(player, display_name="New name"))
    assert color(post.author) == color(replace(post.author, display_name=post.author.display_name.swapcase()))
    assert len({color(replace(player, id=str(i))) for i in range(10)}) > 1
    assert color(ChatAuthor(ChatAuthorKind.SYSTEM, "System")) == DEFAULT_CHAT_AUTHOR_COLOR_HEX


@pytest.mark.parametrize(("content", "addressed"), [
    ("Hello <@42>", True),
    ("<@!42> and @123", True),
    ("[**@42**](https://example.org)", True),
    ("@420 <@&42> <#42> @Finch", False),
    ("`<@42>` and ```@42```", False),
    ("https://example.org/?user=@42 and [profile](https://example.org/?user=@42)", False),
])
def test_chat_only_highlights_mentions_in_rendered_text(content: str, addressed: bool, tmp_path: Path) -> None:
    service = ModWebService()
    with isolated_name_cache(tmp_path):
        post = event(content)
        assert service._browser_chat_message(post, viewer=USER).addressed_to_viewer is addressed
        assert not service._browser_chat_message(post, viewer=replace(USER, discord_id=99)).addressed_to_viewer
        assert not service._browser_chat_message(post).addressed_to_viewer


@pytest.mark.parametrize(("kind", "author_id", "addressed"), [
    (ChatReferenceKind.REPLY, USER.discord_id, True),
    (ChatReferenceKind.FORWARD, USER.discord_id, False),
    (ChatReferenceKind.REPLY, 99, False),
    (ChatReferenceKind.REPLY, None, False),
])
def test_chat_reply_highlights_use_identity_and_ignore_quoted_mentions(
    kind: ChatReferenceKind, author_id: int | None, addressed: bool, tmp_path: Path,
) -> None:
    reference = ChatMessageReference(USER.display_name, "Hi <@42>", discord_user_id=author_id)
    post = replace(event(), reference_kind=kind, reference=reference)
    with isolated_name_cache(tmp_path):
        assert ModWebService()._browser_chat_message(post, viewer=USER).addressed_to_viewer is addressed


def test_chat_avatar_prefers_the_relay_head_and_keeps_discord_as_a_fallback(tmp_path: Path) -> None:
    service = ModWebService()
    head = "https://mc-heads.net/avatar/Finch/32"
    post = event()
    linked = replace(post.author, discord_user_id=USER.discord_id, avatar_uri=head)
    viewer = replace(USER, avatar_hash="session")
    with isolated_name_cache(tmp_path) as names:
        def render(author: ChatAuthor) -> ChatMessage:
            return service._browser_chat_message(replace(post, author=author), viewer=viewer)

        assert render(post.author).avatar is None
        assert render(replace(linked, discord_user_id=43, avatar_uri=None)).avatar is None
        assert render(linked).avatar_fallback == "https://cdn.discordapp.com/avatars/42/session.png?size=128"
        names.by_id[USER.discord_id] = identity.UserNames(avatar_hash="current")
        discord = "https://cdn.discordapp.com/avatars/42/current.png?size=128"
        message = render(linked)
        assert (message.avatar, message.avatar_fallback) == (head, discord)
        for url in (None, "javascript:invalid", discord):
            message = render(replace(linked, avatar_uri=url))
            assert (message.avatar, message.avatar_fallback) == (discord, None)


def test_chat_snapshot_projects_runtime_and_player_capacity(chat: ChatFixture) -> None:
    stats = runtime_summary()
    fault = AppRuntimeFault(kind=AppRuntimeFaultKind.CRASH, summary="Failed to start")
    for runtime, status, players in (
        (None, "Status unknown", None),
        (replace(stats, player_count=None), "Stopped", None),
        (replace(stats, running=True), "Running", "0 / 8"),
        (replace(stats, running=True, player_count=3, player_capacity=None), "Running", None),
        (replace(stats, running=True, player_count=3, player_capacity=-1), "Running", "3 / ∞"),
        (replace(stats, runtime_fault=fault, player_capacity=None), "Crashed", None),
    ):
        chat.read_stats.return_value = runtime
        response = chat.client.get(f"{CHAT_API}/config", headers=AUTH)
        snapshot = ChatSnapshot.model_validate(response.raise_for_status().json()["snapshot"])
        assert (snapshot.status, snapshot.players) == (status, players)


def test_chat_preserves_out_of_range_timestamps_as_text(chat: ChatFixture) -> None:
    token = "<t:9999999999999999999999:R>"
    message = chat.service._browser_chat_message(event(token))
    assert "&lt;t:9999999999999999999999:R&gt;" in message.html
    assert message.copy_text == token


def test_chat_send_requires_same_origin_and_valid_content(chat: ChatFixture) -> None:
    payload = {"content": "  hello  ", "session_id": "tab-123", "reply_to_event_id": "event-1"}
    url = f"{CHAT_API}/messages"
    assert chat.client.post(url, json=payload).status_code == 401
    assert (
        chat.client.post(url, headers={**AUTH, "origin": "https://other.example"}, json=payload).status_code == 403
    )
    for invalid in ({"content": "   "}, {"content": "x" * (WEB_CHAT_MESSAGE_MAX_LENGTH + 1)}, {"reply_to_event_id": " "}):
        assert chat.client.post(url, headers=AUTH, json={**payload, **invalid}).status_code == 422
    with (
        patch.object(
            chat.service,
            "_remote_app_entry_async",
            new=AsyncMock(return_value=replace(ENTRY, supports_chat=False)),
        ),
        patch.object(chat.service, "_remote_json_async", new=AsyncMock()) as publish,
    ):
        assert chat.client.post(url, headers=AUTH, json=payload).status_code == 404
        publish.assert_not_awaited()
    with (
        patch.object(chat.service, "_remote_app_entry_async", new=AsyncMock(return_value=ENTRY)) as entry,
        patch.object(
            chat.service, "_remote_json_async", new=AsyncMock(return_value=event("sent").to_mapping())
        ) as publish,
        patch.object(chat.service, "_web_chat_author_display_name", return_value="AliceGame") as display,
    ):
        result = chat.client.post(url, headers=AUTH, json=payload)
    assert result.status_code == 200
    entry.assert_awaited_once_with(NODE, ENTRY.name, USER, properties_only=True)
    assert publish.call_args.kwargs["passthrough_errors"] is True
    assert display.call_args.kwargs["scope"] == ENTRY.scope
    assert publish.call_args.kwargs["json_payload"] == {
        "session_id": "42-tab-123",
        "content": "hello",
        "reply_to_event_id": "event-1",
        "author_display_name": "AliceGame",
    }
    chat.read_history.assert_not_awaited()
    chat.read_stats.assert_not_awaited()


@pytest.mark.parametrize(
    ("failure", "status", "detail"),
    [
        (RuntimeError("private URL"), 502, "Invalid or missing node response."),
        (HTTPException(409, "Reply expired."), 409, "Reply expired."),
    ],
)
def test_chat_send_reports_node_errors_without_resending(
    chat: ChatFixture, failure: Exception, status: int, detail: str
) -> None:
    with (
        patch.object(chat.service, "_web_chat_author_display_name", return_value=USER.display_name),
        patch.object(chat.service, "_remote_json_async", side_effect=failure) as publish,
    ):
        response = chat.client.post(
            f"{CHAT_API}/messages", headers=AUTH, json={"content": "hello", "session_id": "tab-123"}
        )
    publish.assert_awaited_once()
    assert response.status_code == status
    assert response.json()["detail"] == detail


async def next_snapshot(stream: AsyncIterator[str]) -> ChatSnapshot:
    event_name, payload = (await asyncio.wait_for(anext(stream), timeout=3)).split("\ndata: ")
    assert event_name == "event: snapshot"
    return ChatSnapshot.model_validate_json(payload)


@pytest.mark.parametrize("status", [401, 403, 200])
def test_stream_rechecks_access_and_cleans_up(chat: ChatFixture, status: int) -> None:
    async def exercise() -> None:
        stream = chat.stream()
        assert (await next_snapshot(stream)).messages[0].id == "event-1"
        assert len(chat.callbacks) == 1
        with patch.object(
            chat.service,
            "_require_http_user",
            return_value=ModWebUser(99, "Other", None, None),
            side_effect=HTTPException(status, "Expired") if status != 200 else None,
        ):
            chat.callbacks[0](_ModWebChatPanelSignal.chat())
            expected = "signed-out" if status == 401 else "forbidden"
            assert await anext(stream) == f"event: {expected}\ndata: {{}}\n\n"
        await stream.aclose()
        assert not chat.callbacks

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (RuntimeError("Node unavailable"), 502),
        (HTTPException(404, "Room removed."), 404),
        (HTTPException(500, "Node error."), 500),
    ],
)
def test_stream_disconnects_cleanly_on_node_error(chat: ChatFixture, failure: Exception, status: int) -> None:
    async def exercise() -> None:
        stream = chat.stream()
        await next_snapshot(stream)
        chat.read_stats.side_effect = failure
        chat.callbacks[0](_ModWebChatPanelSignal.runtime())
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(anext(stream), timeout=3)
        assert not chat.callbacks

    asyncio.run(exercise())
    assert chat.client.get(f"{CHAT_API}/config", headers=AUTH).status_code == status


def test_stream_coalesces_deltas_and_skips_unchanged_runtime(chat: ChatFixture) -> None:
    async def exercise() -> None:
        stream = chat.stream()
        await next_snapshot(stream)
        incoming = event("New message", id="event-2")
        with patch.object(
            chat.service, "_browser_chat_message", wraps=chat.service._browser_chat_message
        ) as render:
            chat.callbacks[0](_ModWebChatPanelSignal.chat(events=(incoming, incoming)))
            chat.callbacks[0](_ModWebChatPanelSignal(chat_changed=True, events=(incoming,), revision=3))
            payload = await next_snapshot(stream)
            assert [message.id for message in payload.messages] == ["event-1", "event-2"]
            assert payload.revision == 3
            chat.callbacks[0](_ModWebChatPanelSignal.runtime())
            assert await anext(stream) == "event: heartbeat\ndata: {}\n\n"
            assert render.call_count == 1
        chat.read_history.assert_awaited_once()
        await stream.aclose()
        assert not chat.callbacks

    asyncio.run(exercise())


def test_runtime_updates_reuse_history_until_a_replacement_arrives(chat: ChatFixture) -> None:
    async def exercise() -> None:
        stats = replace(runtime_summary(), running=True, player_count=1, player_capacity=8)
        chat.read_stats.return_value = stats
        stream = chat.stream()
        initial = await next_snapshot(stream)
        chat.callbacks[0](_ModWebChatPanelSignal.runtime(app_stats=replace(stats, player_count=2)))
        updated = await next_snapshot(stream)
        assert updated.players == "2 / 8"
        assert updated.messages == initial.messages
        replacement = replace(chat.read_history.return_value, events=(event("Edited"),))
        chat.callbacks[0](_ModWebChatPanelSignal.chat(snapshot=replacement))
        edited = await next_snapshot(stream)
        assert edited.revision == initial.revision
        assert edited.messages[0].copy_text == "Edited"
        assert edited.players == updated.players
        chat.read_history.assert_awaited_once()
        await stream.aclose()

    asyncio.run(exercise())


@pytest.mark.parametrize("inline_stats", [True, False])
def test_resume_refreshes_endpoints_if_the_game_changed_without_new_chat(chat: ChatFixture, inline_stats: bool) -> None:
    async def exercise() -> None:
        chat.read_stats.return_value = stats = runtime_summary()
        stream = chat.stream()
        initial = await next_snapshot(stream)
        chat.read_history.return_value = replace(chat.read_history.return_value, endpoint_count=2)
        chat.read_stats.return_value = running = replace(stats, running=True)
        chat.callbacks[0](_ModWebChatPanelSignal.runtime(app_stats=running if inline_stats else None))
        resumed = await next_snapshot(stream)
        assert resumed.revision == initial.revision
        assert resumed.endpoint_count == 2
        assert resumed.status == "Running"
        assert chat.read_stats.await_count == (1 if inline_stats else 2)
        await stream.aclose()

    asyncio.run(exercise())


def test_stream_bounds_history_and_resets_grouping(chat: ChatFixture) -> None:
    async def exercise() -> None:
        stream = chat.stream()
        await next_snapshot(stream)
        events = tuple(event(id=str(index)) for index in range(CHAT_HISTORY_LIMIT + 5))
        chat.callbacks[0](_ModWebChatPanelSignal.chat(events=events))
        snapshot = await next_snapshot(stream)
        assert len(snapshot.messages) == CHAT_HISTORY_LIMIT
        assert snapshot.messages[0].id == "5"
        assert not snapshot.messages[0].group_with_previous
        chat.callbacks[0](_ModWebChatPanelSignal.chat(events=(event(id="last"),)))
        snapshot = await next_snapshot(stream)
        assert snapshot.messages[0].id == "6"
        assert not snapshot.messages[0].group_with_previous
        await stream.aclose()

    asyncio.run(exercise())


def test_chat_renders_code_and_escapes_inside_link_labels_once() -> None:
    text = r"[`a<b` and \*](https://example.org/?a=1&b=2) [a & b](invalid)"
    html = ModWebService._chat_markup_html(text)
    assert 'href="https://example.org/?a=1&amp;b=2"' in html
    assert '<code class="mod-chat-inline-code">a&lt;b</code> and *</a>' in html
    assert "[a &amp; b](invalid)" in html
    assert "\x00" not in html


def test_chat_resolves_mentions_in_labels_without_rewriting_urls() -> None:
    url = "https://example.org/?user=@42"
    html = ModWebService._chat_markup_html(
        f"[**@42**]({url}) and {url} for @42",
        text_transform=lambda text: text.replace("@42", "@Alice"),
    )
    assert html.count(f'href="{url}"') == 2
    assert "<strong>@Alice</strong></a>" in html
    assert f">{url}</a> for @Alice" in html


def test_chat_renders_literal_tokens_and_single_line_code_blocks() -> None:
    literal = "MODWEBCHATPLACEHOLDER0TOKEN"
    html = ModWebService._chat_markup_html(f"{literal} ```**literal**```\n\x000\x00")
    assert literal in html
    assert html.count("<code>**literal**</code>") == 1
    assert "\x00" not in html


def test_chat_keeps_formatting_and_punctuation_outside_urls() -> None:
    html = ModWebService._chat_markup_html("||https://example.org|| and **https://example.org/b(a)**.")
    assert 'class="mod-chat-spoiler" tabindex="0"><a href="https://example.org"' in html
    assert '<strong><a href="https://example.org/b(a)"' in html
    assert "</a></strong>." in html


def test_chat_preserves_links_inside_nested_formatting() -> None:
    html = ModWebService._chat_markup_html(
        "**||https://example.org.||** and ||*https://example.org/a(b)*||\n"
        "[Wiki](https://example.org/Page_(game)) <https://example.org>."
    )
    assert '<strong><span class="mod-chat-spoiler" tabindex="0"><a href="https://example.org"' in html
    assert "</a>.</span></strong>" in html
    assert '<em><a href="https://example.org/a(b)"' in html
    assert "</a></em></span>" in html
    assert 'href="https://example.org/Page_(game)"' in html
    assert ">Wiki</a> &lt;<a " in html
    assert "https://example.org</a>&gt;." in html


def test_chat_keeps_unpaired_markers_in_url_paths() -> None:
    html = ModWebService._chat_markup_html("**bold** https://example.org/path**\n*other\nhttps://example.org/path*")
    assert 'href="https://example.org/path**"' in html
    assert 'href="https://example.org/path*"' in html


def test_chat_respects_escaped_backticks_and_literal_code_contents() -> None:
    html = ModWebService._chat_markup_html(r"\`plain\` and `\*code\*`")
    assert r'`plain` and <code class="mod-chat-inline-code">\*code\*</code>' in html


def test_plain_chat_messages_skip_room_lookups() -> None:
    service = ModWebService()
    with patch.object(service, "_chat_room_app") as lookup:
        message = service._browser_chat_message(event("Hello"))
    lookup.assert_not_called()
    assert message.copy_text == "Hello"
