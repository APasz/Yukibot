"""Standalone error delivery, legacy page failures, and authenticated recovery."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient
from nicegui import core, ui
from nicegui.app.app import App
from nicegui.client import Client
from nicegui.page import page as nicegui_page
from pydantic import TypeAdapter

import config
from _security import Power_Level
from mod_web_auth import ModWebUser
from web_api.browser import browser_request_path, frontend_page
from web_api.status_content import http_error_configuration
from web_api.status_models import StatusPageDocument, StatusPageError
from web_api.status_pages import status_page_response
from web_dash.nicegui_protocols import ModWebFastApiApp, ModWebRouteUi
from web_dash.service import ModWebService
from web_dash.types import ModWebNodeLink, ModWebNodeStatus


_DOCUMENT_ADAPTER = TypeAdapter(StatusPageDocument)


def bootstrap(html: str) -> StatusPageDocument:
    match = re.search(r'<script id="yukibot-status" type="application/json">(.*?)</script>', html, re.DOTALL)
    assert match is not None
    return _DOCUMENT_ADAPTER.validate_json(match[1])


@pytest.fixture
def status_app(tmp_path: Path) -> Iterator[tuple[TestClient, ModWebService]]:
    (tmp_path / "index.html").write_text('<html><title>Yukibot</title><div id="app"></div></html>', encoding="utf-8")
    service = ModWebService()
    application = App()
    instances = set(Client.instances)
    with (
        patch.object(ui, "page", return_value=lambda route: route),
        patch.object(service, "_remote_portal_redirect", return_value=None),
        patch.object(service, "_on_startup"),
        patch.object(service, "_on_shutdown"),
        patch.object(config, "mirror_hosting_enabled", return_value=False),
        patch("web_dash.status_pages.status_page_response", partial(status_page_response, frontend_root=tmp_path)),
    ):
        service._register_routes(nicegui_app=cast(ModWebFastApiApp, application), ui=cast(ModWebRouteUi, ui))

        @application.get("/http/{status_code}")
        @application.get("/api/http/{status_code}")
        def http_failure(status_code: int) -> None:
            raise HTTPException(status_code, "A diagnostic message", headers={"Retry-After": "7"})

        @nicegui_page("/legacy-sync", api_router=application.router)
        def legacy_sync() -> None:
            service._render_error_page(ui=ui, title="Chat unavailable", detail="The chat could not load.")

        @nicegui_page("/legacy-async", api_router=application.router)
        async def legacy_async() -> None:
            await asyncio.sleep(0)
            service._render_error_page(
                ui=ui, title="Page unavailable", detail="ConnectionError: offline", app_name="test_app",
                node_name="erin", exception=ConnectionError("offline"),
            )

        @nicegui_page("/legacy-unexpected", api_router=application.router)
        async def legacy_unexpected() -> None:
            raise RuntimeError("Unexpected builder error")

        @application.get("/terminal-error")
        def terminal_error() -> HTMLResponse:
            response = HTMLResponse("Old framework error", status_code=500, headers={
                "Retry-After": "7", "ETag": '"old-body"',
            })
            response.set_cookie("first", "one")
            response.set_cookie("second", "two")
            return response

        try:
            with (
                patch.object(core.app, "_page_exception_handler", application._page_exception_handler),
                TestClient(application, raise_server_exceptions=False) as client,
            ):
                assert client.portal is not None
                with patch.object(core, "loop", client.portal.call(asyncio.get_running_loop)):
                    yield client, service
        finally:
            for client_id in set(Client.instances) - instances:
                Client.instances[client_id].delete()


@pytest.mark.parametrize("status_code", [400, 401, 403, 404, 409, 422, 429, 500, 502, 503, 504])
def test_http_errors_embed_content_and_preserve_status_and_headers(
    status_app: tuple[TestClient, ModWebService], status_code: int
) -> None:
    client, _ = status_app
    response = client.get(f"/http/{status_code}", headers={"Accept": "text/html"})
    assert response.status_code == status_code
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["retry-after"] == "7"
    assert response.headers["x-yukibot-status-page"] == "true"
    assert "_nicegui" not in response.text and "socket.io" not in response.text
    page = bootstrap(response.text).page
    assert page.badge_text == str(status_code)
    assert page.detail_text == "A diagnostic message"
    assert page.retry_url == (f"/http/{status_code}" if status_code >= 500 or status_code == 429 else None)


@pytest.mark.parametrize("accept", ["application/json", "text/html"])
def test_api_errors_keep_json(status_app: tuple[TestClient, ModWebService], accept: str) -> None:
    client, _ = status_app
    response = client.get("/api/http/503", headers={"Accept": accept})
    assert response.status_code == 503
    assert response.json() == {"detail": "A diagnostic message"}


@pytest.mark.parametrize("path,status_code", [("/legacy-sync", 500), ("/legacy-async", 503), ("/legacy-unexpected", 500), ("/terminal-error", 500)])
def test_real_legacy_builders_and_terminal_errors_serve_standalone_pages(
    status_app: tuple[TestClient, ModWebService], path: str, status_code: int
) -> None:
    client, _ = status_app
    response = client.get(path + "?tab=chat", headers={"Accept": "text/html"})
    assert response.status_code == status_code, response.text
    assert "_nicegui" not in response.text and "socket.io" not in response.text
    page = bootstrap(response.text).page
    assert page.retry_url == path + "?tab=chat"
    if path == "/legacy-async":
        assert page.recovery_url == "/api/status/nodes/erin?app_name=test_app"


def test_bootstrap_escapes_html_and_fallback_keeps_details_collapsed(tmp_path: Path) -> None:
    detail = '</script><script>alert("escaped")</script>\u2028&'
    page = http_error_configuration(status_code=500, exception=RuntimeError(detail))
    response = status_page_response(StatusPageDocument(page=page), status_code=500, frontend_root=tmp_path)
    html = bytes(response.body).decode()
    assert bootstrap(html).page.detail_text == "RuntimeError: " + detail
    assert detail not in html
    assert '<details><summary>Technical details</summary>' in html
    assert "&lt;/script&gt;" in html
    assert "type=\"module\"" not in html


def test_terminal_error_conversion_preserves_headers_and_cookies(status_app: tuple[TestClient, ModWebService]) -> None:
    client, _ = status_app
    response = client.get("/terminal-error", headers={"Accept": "text/html"})
    assert response.status_code == 500
    assert response.headers["retry-after"] == "7"
    assert response.cookies["first"] == "one" and response.cookies["second"] == "two"
    assert response.headers["content-length"] == str(len(response.content))
    assert "etag" not in response.headers


def test_error_pages_override_cache_headers_regardless_of_case(tmp_path: Path) -> None:
    page = http_error_configuration(status_code=500, exception=RuntimeError("Failure"))
    response = status_page_response(
        StatusPageDocument(page=page), status_code=500, frontend_root=tmp_path,
        headers={"cache-control": "public, max-age=600", "x-yukibot-status-page": "false"},
    )
    assert response.headers.getlist("cache-control") == ["no-store"]
    assert response.headers.getlist("x-yukibot-status-page") == ["true"]


def test_retry_path_preserves_escaped_path_characters() -> None:
    request = Request({
        "type": "http", "method": "GET", "path": "/mod-web/apps/name?part#one", "headers": [],
        "raw_path": b"/mod-web/apps/name%3Fpart%23one", "query_string": b"tab=chat%26logs",
    })
    assert browser_request_path(request) == "/mod-web/apps/name%3Fpart%23one?tab=chat%26logs"


def test_frontend_access_denied_uses_shared_content(tmp_path: Path) -> None:
    request = Request({"type": "http", "method": "GET", "path": "/aliases", "headers": []})
    def forbidden(_: Request) -> None:
        raise HTTPException(403, "Insufficient access")
    response = frontend_page(request, authorize=forbidden, title="Aliases", frontend_root=tmp_path)
    assert isinstance(response, HTMLResponse)
    assert response.status_code == 403
    page = bootstrap(bytes(response.body).decode()).page
    assert page.title == "Access denied"
    assert page.icon_markup is not None and "<svg" in page.icon_markup


def test_offline_nodes_share_the_framework_disconnection_illustration() -> None:
    page = ModWebService()._remote_node_error_config(
        node_name="Erin", exception=ConnectionError("offline"),
    )
    framework_page = http_error_configuration(status_code=503, exception=ConnectionError("offline"))

    assert page.title == "Node unavailable"
    assert page.icon_markup == framework_page.icon_markup
    assert page.icon_markup != ModWebService._generic_error_icon_markup()


def test_missing_build_retry_preserves_query_parameters(tmp_path: Path) -> None:
    request = Request({
        "type": "http", "method": "GET", "path": "/auth/signin", "headers": [],
        "query_string": b"next_path=%2Faliases&remember=true",
    })
    response = frontend_page(request, authorize=None, title="Sign-in", frontend_root=tmp_path)
    assert isinstance(response, HTMLResponse)
    assert bootstrap(bytes(response.body).decode()).page.retry_url == "/auth/signin?next_path=%2Faliases&remember=true"


@pytest.mark.parametrize("status_code", [401, 403])
def test_recovery_enforces_existing_access_checks(status_app: tuple[TestClient, ModWebService], status_code: int) -> None:
    client, service = status_app
    with patch.object(service, "_require_http_user", side_effect=HTTPException(status_code, "Access required")):
        response = client.get("/api/status/nodes/erin")
    assert response.status_code == status_code
    assert response.json() == {"detail": "Access required"}


@pytest.mark.parametrize("alive", [False, True])
def test_recovery_checks_node_and_app_without_building_pages(status_app: tuple[TestClient, ModWebService], alive: bool) -> None:
    client, service = status_app
    node = ModWebNodeLink("erin", "Erin", "/mod-web/nodes/erin", "http://private/api/node", "/api/node-proxy/erin", False)
    user = ModWebUser(discord_id=42, username="tester", global_name=None, avatar_hash=None)
    with (
        patch.object(service, "_require_http_user", return_value=user) as authorize,
        patch.object(service, "_remote_node_link", return_value=node),
        patch.object(service, "_probe_node_status_async", new=AsyncMock(return_value=ModWebNodeStatus(node=node, alive=alive))),
        patch.object(service, "_remote_app_entry_async", new=AsyncMock()) as app_entry,
    ):
        response = client.get("/api/status/nodes/erin?app_name=minecraft")
    assert response.status_code == 200
    assert response.json() == {"ready": alive}
    assert response.headers["cache-control"] == "no-store"
    assert authorize.call_args.kwargs["required_level"] is Power_Level.visitor
    assert app_entry.await_count == int(alive)


def test_recovery_tolerates_transient_app_failure(status_app: tuple[TestClient, ModWebService]) -> None:
    client, service = status_app
    node = ModWebNodeLink("erin", "Erin", "/", "http://private/api/node", "/api/node-proxy/erin", False)
    with (
        patch.object(service, "_require_http_user", return_value=Mock()),
        patch.object(service, "_remote_node_link", return_value=node),
        patch.object(service, "_probe_node_status_async", new=AsyncMock(return_value=ModWebNodeStatus(node=node, alive=True))),
        patch.object(service, "_remote_app_entry_async", new=AsyncMock(side_effect=ConnectionError("offline"))),
    ):
        assert client.get("/api/status/nodes/erin?app_name=minecraft").json() == {"ready": False}


def test_forbidden_page_is_a_typed_http_failure() -> None:
    service = ModWebService()
    user = ModWebUser(discord_id=42, username="tester", global_name=None, avatar_hash=None)
    with pytest.raises(StatusPageError) as raised:
        service._render_forbidden_page(ui=ui, user=user, required_level=Power_Level.admin)
    assert raised.value.status_code == 403
    assert raised.value.page.title == "Access denied"
    assert raised.value.recovery_node is None
