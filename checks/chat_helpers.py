"""Chat events and an isolated Portal client with a simulated relay."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from chat_hub import ChatAuthor, ChatAuthorKind, ChatEndpointId, ChatEvent, ChatLink
from checks.browser_server import portal_service, stub_frontend
from mod_web_auth import ModWebUser
from node_api.app_state import NodeAppEntry
from node_api.chat import NodeChatRoomSnapshot
from user_preferences import ModWebUserSettings
from web_api.browser import BrowserIdentity
from web_api.chat_routes import create_chat_router
from web_dash.service import ModWebService
from web_dash.types import ModWebNodeLink, _ModWebChatPanelSignal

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
    with portal_service(tmp_path) as service:
        snapshot = NodeChatRoomSnapshot(room_id=ENTRY.name, endpoint_count=1, events=(event(),), revision=1)
        assets = tmp_path / "frontend"
        stub_frontend(assets, '<div id="app"></div>')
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
