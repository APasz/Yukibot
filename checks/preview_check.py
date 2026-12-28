"""Development-only routes and shared status-page content."""

import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch
from xml.etree.ElementTree import fromstring
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import config
from _security import Access_Control, Power_Level
from chat_contracts import CHAT_HISTORY_LIMIT
from web_api.about_routes import create_about_router
from web_api.preview_routes import (
    DEV_PREVIEWS, ErrorPagePreview, FrontendFailurePreview, SignInPagePreview, create_preview_router,
)
from web_api.theme import CHAT_AUTHOR_COLORS
from web_dash.service import ModWebService


@pytest.fixture
def previews(tmp_path: Path) -> Iterator[tuple[TestClient, ModWebService]]:
    service = ModWebService()
    (tmp_path / "index.html").write_text('<html><div id="app"></div></html>', encoding="utf-8")
    users = tmp_path / "users.json"
    users.write_text("{}", encoding="utf-8")
    service.set_acl(Access_Control(users))
    app = FastAPI()
    app.include_router(create_about_router(service.about_configuration, frontend_root=tmp_path))
    app.include_router(create_preview_router(
        service.authorize_dev_previews, service.dev_error_page, service.preview_chat_messages, frontend_root=tmp_path,
    ))
    with (
        patch.object(config, "INDEV", True),
        patch.object(service._auth, "_config", replace(service._auth._config, bypass_enabled=True)),
        patch.object(service._auth, "current_user", return_value=service._auth.dev_bypass_user(Power_Level.root)),
        TestClient(app) as client,
    ):
        yield client, service


LEGACY_TOASTS = ("/mod-web/dev/toasts", "/mod-web/dev/toasts/config-failure", "/mod-web/dev/error/config-failure")
PREVIEW_PAGES = (
    "/mod-web/dev/previews?error=framework-404",
    "/mod-web/dev/inline-previews?frame=1&scenario=aliases-conflict",
    "/mod-web/dev/notifications",
    "/mod-web/dev/chat",
    "/mod-web/dev/error/access-denied",
    "/mod-web/dev/error/sign-in-unavailable",
    "/mod-web/dev/error/frontend-startup",
    *LEGACY_TOASTS,
)


@pytest.mark.parametrize("path", [*PREVIEW_PAGES, "/api/dev/previews"])
def test_previews_are_disabled_outside_development(path: str, tmp_path: Path) -> None:
    backend = Mock()
    app = FastAPI()
    app.include_router(create_preview_router(backend.authorize_dev_previews, frontend_root=tmp_path))
    with patch.object(config, "INDEV", False), TestClient(app) as client:
        assert client.get(path, follow_redirects=False).status_code == 404
    assert not backend.mock_calls


def test_hub_inline_frames_and_all_error_urls_serve_standalone_svelte(
    previews: tuple[TestClient, ModWebService],
) -> None:
    client, _ = previews
    paths = ["/mod-web/dev/previews", "/mod-web/dev/inline-previews", "/mod-web/dev/notifications", "/mod-web/dev/chat"]
    paths.extend(preview.url for preview in DEV_PREVIEWS.errors)
    for path in paths:
        response = client.get(path)
        assert response.status_code == 200, path
        assert 'id="app"' in response.text
        assert "_nicegui" not in response.text and "socket.io" not in response.text
        assert response.headers["cache-control"] == "no-store"
        assert "set-cookie" not in response.headers


def test_catalogue_lists_unique_destinations_without_rendering_pages(
    previews: tuple[TestClient, ModWebService],
) -> None:
    client, service = previews
    response = client.get("/api/dev/previews")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    payload = response.json()
    assert payload["toast_previews_href"] == "/mod-web/dev/notifications"
    assert payload["inline_previews_href"] == "/mod-web/dev/inline-previews"
    assert payload["chat_previews_href"] == "/mod-web/dev/chat"
    urls = {preview["url"] for preview in payload["errors"]}
    assert len(urls) == len(payload["errors"])
    assert {preview["kind"] for preview in payload["errors"]} == {"status", "http", "frontend", "signin"}
    assert all("page" not in preview for preview in payload["errors"])
    assert {"/mod-web/dev/error/" + name for name in (
        "access-denied", "sign-in-unavailable", "oauth-failure", "page-unavailable", "chat-unavailable",
        "node-unavailable", "remote-json-invalid", "remote-timeout", "remote-rejected", "redirect-loop",
        "chat-stream-websocket", "frontend-startup", "frontend-chunk", "frontend-render", "frontend-effect",
    )} <= urls
    forbidden = service.dev_error_page("access-denied")
    assert forbidden.title == "Access denied"
    assert forbidden.detail_text == "Guest access is below Admin."
    assert forbidden.icon_markup and "<svg" in forbidden.icon_markup
    assert client.post("/api/dev/previews").status_code == 405


@pytest.mark.parametrize("preview_id", ["unknown", "nicegui-exception", "refresh-shutdown"])
def test_unknown_and_removed_errors(previews: tuple[TestClient, ModWebService], preview_id: str) -> None:
    client, _ = previews
    assert client.get(f"/mod-web/dev/error/{preview_id}").status_code == 404


@pytest.mark.parametrize("path", LEGACY_TOASTS)
def test_legacy_toasts_redirect_to_svelte(previews: tuple[TestClient, ModWebService], path: str) -> None:
    client, _ = previews
    response = client.get(path, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/mod-web/dev/notifications"
    assert response.headers["cache-control"] == "no-store"


def test_http_preview_catalog_covers_common_navigation_failures(previews: tuple[TestClient, ModWebService]) -> None:
    client, _ = previews
    expected = {400, 401, 403, 404, 405, 408, 409, 410, 413, 422, 429, 500, 502, 503, 504}
    available = {
        int(preview.url.rsplit("-", 1)[-1])
        for preview in DEV_PREVIEWS.errors
        if isinstance(preview, ErrorPagePreview) and preview.kind == "http"
    }
    assert available == expected
    for status_code in expected:
        response = client.get(f"/mod-web/dev/error/framework-{status_code}")
        assert response.status_code == 200
        assert f'"badge_text":"{status_code}"' in response.text
        assert 'id="yukibot-status"' in response.text


def test_signin_previews_use_isolated_real_signin_scenarios(previews: tuple[TestClient, ModWebService]) -> None:
    client, _ = previews
    scenarios: set[str] = set()
    for preview in DEV_PREVIEWS.errors:
        if not isinstance(preview, SignInPagePreview):
            continue
        response = client.get(preview.url, follow_redirects=False)
        assert response.status_code == 303
        destination = urlsplit(response.headers["location"])
        assert destination.path == "/mod-web/dev/inline-previews"
        assert parse_qs(destination.query) == {"frame": ["1"], "scenario": [preview.scenario]}
        scenarios.add(preview.scenario)
    assert scenarios == {"signin-oauth", "signin-setup"}


def test_frontend_failure_previews_embed_only_explicit_development_scenarios(previews: tuple[TestClient, ModWebService]) -> None:
    client, _ = previews
    phases: set[str] = set()
    for preview in DEV_PREVIEWS.errors:
        if not isinstance(preview, FrontendFailurePreview):
            continue
        response = client.get(preview.url)
        assert response.status_code == 200
        assert 'id="yukibot-frontend-preview"' in response.text
        assert f'"phase":"{preview.phase}"' in response.text
        assert 'id="yukibot-status"' not in response.text
        phases.add(preview.phase)
    assert phases == {"startup", "chunk", "render", "effect"}


def chat_sample(**changes: object) -> dict[str, object]:
    return {
        "id": "first", "timestamp": 100,
        "app_name": "Preview World", "app_color": "#33aaff", "source": "app",
        "author_kind": "game_player", "author": "Yoko", "body": {"kind": "text", "content": "Hello"},
        **changes,
    }


def test_chat_preview_requires_development_and_same_origin(previews: tuple[TestClient, ModWebService]) -> None:
    client, service = previews
    with patch.object(service, "_require_http_user") as authorize:
        with patch.object(config, "INDEV", False):
            assert client.post("/api/dev/chat", json={"events": [chat_sample()]}).status_code == 404
        response = client.post("/api/dev/chat", headers={"origin": "https://other.example"}, json={"events": [chat_sample()]})
        assert response.status_code == 403
        authorize.assert_not_called()


@pytest.mark.parametrize(("status", "page_status"), [(401, 303), (403, 403), (503, 503)])
def test_all_previews_require_root(
    previews: tuple[TestClient, ModWebService], status: int, page_status: int,
) -> None:
    client, service = previews
    with (
        patch.object(service, "_require_http_user", side_effect=HTTPException(status, "Access denied")) as authorize,
        patch.object(service, "_browser_chat_message") as render,
    ):
        for path in PREVIEW_PAGES:
            response = client.get(path, follow_redirects=False)
            assert response.status_code == page_status, path
            if status == 401:
                location = urlsplit(response.headers["location"])
                assert location.path == "/auth/signin"
                assert parse_qs(location.query) == {"next_path": [path]}
        assert client.get("/api/dev/previews").status_code == status
        assert client.post("/api/dev/chat", json={"events": [chat_sample()]}).status_code == status
        assert [call.kwargs["required_level"] for call in authorize.call_args_list] == [Power_Level.root] * (len(PREVIEW_PAGES) + 2)
        render.assert_not_called()


def test_chat_preview_uses_chat_markup_without_remote_requests(previews: tuple[TestClient, ModWebService]) -> None:
    client, service = previews
    sample = chat_sample(
        body={"kind": "text", "content": "**Bold** <script>alert(1)</script>"},
        source="discord_channel", source_label="Lobby", author_kind="discord_user",
        author_color="#ff3300", avatar="https://example.org/avatar.png",
        reference={"kind": "forward", "author": "Taylor", "content": "**Hello**"},
        link_url="https://example.org/info", link_label="Details",
        attachment_url="https://example.org/image.png?sample=1", attachment_name="Map.png",
    )
    with (
        patch.object(service, "_remote_json_async") as remote,
        patch.object(service, "_remote_chat_snapshot_async") as history,
    ):
        url = client.get("/api/dev/previews").json()["chat_previews_href"]
        assert url == "/mod-web/dev/chat"
        page = client.get(url)
        assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
        response = client.post("/api/dev/chat", json={"events": [sample]})
        remote.assert_not_called()
        history.assert_not_called()
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    message = response.json()[0]["message"]
    assert message["source"] == "Lobby" and message["source_kind"] == "discord"
    assert message["author"] == "Yoko" and message["color"] == "#ff3300"
    assert message["avatar"] == sample["avatar"]
    assert "<strong>Bold</strong>" in message["html"] and "&lt;script&gt;" in message["html"]
    assert message["reference"]["label"] == "Forwarded from Taylor"
    assert "<strong>Hello</strong>" in message["reference"]["html"]
    assert message["assets"] == [
        {"label": "Details", "url": sample["link_url"], "kind": None},
        {"label": "Map.png", "url": sample["attachment_url"], "kind": "image"},
    ]


@pytest.mark.parametrize(("body", "badge", "tone", "text"), [
    ({"kind": "embed", "title": "Recommended", "description": "Ready"}, "Recommended", "info", "Ready"),
    ({"kind": "embed", "title": "Maintenance started", "description": "Restarting"},
     "Maintenance started", "maintenance", "Restarting"),
    ({"kind": "session", "action": "joined"}, "Joined", "success", "Yoko joined Preview World"),
    ({"kind": "session", "action": "left"}, "Left", "neutral", "Yoko left Preview World"),
    ({"kind": "death", "cause": "pvp", "detail": "fell"}, "PVP Kill", "pvp", "Yoko fell"),
    ({"kind": "death", "cause": "pve", "detail": "fell"}, "Death", "death", "Yoko fell"),
    ({"kind": "progress", "progress": "goal", "label": "Goal", "title": "Tools", "with_embed": False},
     "Goal", "achievement", "Yoko: Goal: Tools"),
    ({"kind": "progress", "progress": "goal", "label": "Goal", "title": "Tools"}, "Goal", "achievement", "Tools"),
    ({"kind": "progress", "progress": "research", "label": "Science", "title": "Tools"}, "Science", "progress", "Tools"),
    ({"kind": "app", "state": "started"}, "Started", "success", "Started."),
    ({"kind": "event", "severity": "warning", "label": "Storm", "detail": ""}, "Storm", "warning", "Storm"),
    ({"kind": "app", "state": "crashed", "with_embed": False, "summary": "Oops"},
     "Crashed", "error", "Preview World crashed: Oops"),
    ({"kind": "maintenance", "stage": "warning", "target": "system", "minutes": 5, "scheduled_time": None},
     "Maintenance", "warning", "Scheduled maintenance: restart in 5m."),
    ({"kind": "maintenance", "stage": "executing", "target": "system"},
     "Maintenance", "maintenance", "Scheduled maintenance restarting `system` at `unknown time`."),
    ({"kind": "maintenance", "stage": "completed", "target": "system"},
     "Maintenance", "success", "Scheduled maintenance completed: `system` at `unknown time`."),
    ({"kind": "bot", "stage": "started", "debug": True}, "Started", "success", "Started: DEBUG"),
])
def test_chat_preview_renders_real_notices(
    previews: tuple[TestClient, ModWebService], body: dict[str, object], badge: str, tone: str, text: str,
) -> None:
    client, _ = previews
    response = client.post("/api/dev/chat", json={"events": [chat_sample(body=body, avatar="", author_color=" ")]})
    assert response.status_code == 200
    message = response.json()[0]["message"]
    assert message["copy_text"] == text
    if body["kind"] == "session":
        assert message["html"] == ""
    else:
        assert "".join(fromstring(message["html"]).itertext()) == text.replace("`", "")
    assert message["badges"] == [{"text": badge, "tone": tone}]
    assert message["color"] in CHAT_AUTHOR_COLORS and message["avatar"] is None


@pytest.mark.parametrize("invalid", [
    {"timestamp": -1}, {"timestamp": 1.5}, {"id": ""},
    {"room_id": "forbidden"}, {"app_color": "forbidden"}, {"avatar": "javascript:forbidden"},
    {"avatar": "https:///missing-host"}, {"link_url": "https://example.org:invalid/image.png"},
    {"attachment_url": "file:///forbidden"}, {"body": {"kind": "forbidden"}},
    {"body": {"kind": "text", "content": " "}}, {"body": {"kind": "app", "state": "stopped", "uptime": -1, "summary": None}},
])
def test_chat_preview_rejects_invalid_samples(
    previews: tuple[TestClient, ModWebService], invalid: dict[str, object],
) -> None:
    client, _ = previews
    response = client.post("/api/dev/chat", json={"events": [chat_sample(**invalid)]})
    assert response.status_code == 422
    assert all("input" not in issue for issue in response.json()["detail"])


@pytest.mark.parametrize(("source", "label", "kind"), [
    ("system", "SYSTEM", "system"),
    ("discord_tts", "Discord TTS", "discord"),
])
def test_chat_preview_source_and_link_only_messages(
    previews: tuple[TestClient, ModWebService], source: str, label: str, kind: str,
) -> None:
    client, _ = previews
    url = "https://example.org"
    sample = chat_sample(source=source, link_url=url, body={"kind": "text", "content": url})
    response = client.post("/api/dev/chat", json={"events": [sample]})
    assert response.status_code == 200
    message = response.json()[0]["message"]
    assert (message["source"], message["source_kind"]) == (label, kind)
    assert message["html"] == ""
    assert message["copy_text"] == url
    assert message["assets"] == [{"label": url, "url": url, "kind": None}]


def test_chat_preview_explains_live_grouping(previews: tuple[TestClient, ModWebService]) -> None:
    client, _ = previews
    discord = chat_sample(source="discord_channel", source_label="Lobby", author_kind="discord_user")
    samples = [
        chat_sample(timestamp=0),
        chat_sample(timestamp=120, author="yoko"),
        chat_sample(timestamp=241),
        chat_sample(author="Taylor"),
        discord,
        {**discord, "source_label": "General"},
        chat_sample(body={"kind": "session", "action": "joined"}),
        chat_sample(),
        chat_sample(body={"kind": "embed", "title": "Update", "description": "Ready"}),
        chat_sample(),
        chat_sample(author_kind="system"),
        chat_sample(),
        discord,
        {**discord, "app_name": "Other world"},
        {**discord, "source_label": None},
        {**discord, "source_label": discord["app_name"]},
    ]
    events = [{**sample, "id": str(index)} for index, sample in enumerate(samples)]
    response = client.post("/api/dev/chat", json={"events": events})
    assert response.status_code == 200
    results = response.json()
    assert [result["grouping"] for result in results] == [
        "first", "grouped", "time", "author", "author", "source", "notice", "notice",
        "embed", "embed", "system", "system", "source", "source", "source", "source",
    ]
    for sample, result in zip(events, results, strict=True):
        message = result["message"]
        event = json.loads(result["event_json"])
        assert event["id"] == message["id"] == sample["id"]
        assert event["created_at"] == message["timestamp"] == sample["timestamp"]
        assert message["group_with_previous"] == (result["grouping"] == "grouped")


def test_chat_preview_bounds_conversations(previews: tuple[TestClient, ModWebService]) -> None:
    client, _ = previews
    events = [chat_sample(id=str(index)) for index in range(CHAT_HISTORY_LIMIT + 1)]
    for invalid in ([], [chat_sample(), chat_sample()], events):
        assert client.post("/api/dev/chat", json={"events": invalid}).status_code == 422
