"""Portal's production application, session boundary and same-origin proxies."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import replace
from unittest.mock import AsyncMock, Mock, patch

import httpx2
import pytest
from fastapi import Response
from fastapi.testclient import TestClient

import config
from _security import Access_Control, Power_Level
from mod_web_auth import ModWebAuthService, ModWebUser
from node_auth import NodeApiScope
from web_api.browser import MAX_BROWSER_JSON_BYTES
from web_dash.backend import ModWebDashboardBackend
from web_dash.node_transport import NodeHttpError
from web_dash.service import ModWebService
from web_dash.types import ModWebNodeLink

_USER = ModWebUser(42, "Player", None, None)
_NODE = ModWebNodeLink("erin", "Erin", "/", "https://node.example/api/node", "/api/node-proxy/erin/apps", False)
_APP_PATH = f"{_NODE.api_url}/test%20app"
type Portal = tuple[TestClient, ModWebService, Access_Control]


@pytest.fixture
def portal() -> Iterator[Portal]:
    auth = Mock(spec=ModWebAuthService, enabled=True)
    auth.current_user.return_value = _USER
    backend = ModWebDashboardBackend(auth=auth)
    service = ModWebService(backend=backend)
    with patch.object(Access_Control, "reload", return_value=True):
        acl = Access_Control()
    acl._roles[_USER.discord_id] = Power_Level.visitor
    service.set_acl(acl)
    with (
        patch.object(backend, "start_background_tasks") as start,
        patch.object(service, "_node_links", return_value=(_NODE,)),
        TestClient(service.create_app()) as client,
    ):
        start.assert_called_once_with()
        yield client, service, acl
    auth.close.assert_called_once_with()


def test_dashboard_helpers_load_independently_and_servers_do_not_import_widgets() -> None:
    subprocess.run(
        [sys.executable, "-c", """
import sys
import web_dash.json_helpers
for name in ("web_dash.service", "node_api.service", "node_api.chat_service", "apps.minecraft.pack_export"):
    assert name not in sys.modules, name
import config
config.public_ip = lambda: "127.0.0.1"
from web_dash import ModWebService, WebChatRelayPublisher
from node_api.chat_service import WebChatRelayPublisher as Publisher
from node_api.http import NodeApiHttpService
assert WebChatRelayPublisher is Publisher
ModWebService().create_app()
NodeApiHttpService().create_app()
for name in ("nicegui", "mod_web_theme", "mod_web_toasts", "web_dash.app_page", "web_dash.nicegui_protocols"):
    assert name not in sys.modules, name
"""],
        check=True,
    )


def test_restart_restores_node_routes_stores_and_streams() -> None:
    service = ModWebService()
    api = service._node_api
    with patch.object(api, "_sample_system_history", new_callable=AsyncMock):
        for _ in range(2):
            with TestClient(service.create_app()) as client:
                assert client.get("/api/node/ping").status_code == 204
                assert not api.saves._closed and not api._downloads._closed
                assert not service._remote_app_state_broker._closed
                assert not service._remote_chat_broker._closed
                assert not service._console_stdout_broker._closed


def test_portal_starts_once_and_waits_for_shutdown() -> None:
    async def exercise() -> None:
        service = ModWebService()
        endpoint = replace(config.MOD_WEB_SERVER, host="127.0.0.1", port=0)
        with (
            patch.object(config, "MOD_WEB_SERVER", endpoint),
            patch.object(service._backend, "start_background_tasks") as start,
            patch.object(service, "close_network_reports") as close_reports,
        ):
            try:
                await asyncio.gather(service.start(), service.start())
                start.assert_called_once_with()
                server = service._server._server
                assert server is not None and server.config.log_config is None
                port = server.servers[0].sockets[0].getsockname()[1]
                async with httpx2.AsyncClient(trust_env=False) as client:
                    response = await client.get(f"http://127.0.0.1:{port}/mod-web/health")
                    assert response.json() == {"ok": True}
            finally:
                await service.stop()
            assert not server.thread.is_alive()
            close_reports.assert_called_once_with()

    asyncio.run(exercise())


def test_portal_and_node_routes_share_the_application(portal: Portal) -> None:
    client, _, _ = portal
    health = client.get("/mod-web/health")
    assert health.json() == {"ok": True}
    assert health.headers["cache-control"] == "no-store"
    assert client.get("/api/node/ping").status_code == 204
    for path in ("/mod-web/assets/theme.css", "/mod-web/assets/toasts.js", "/openapi.json"):
        assert client.get(path).status_code == 404


def test_proxy_checks_session_and_level_before_resolving_nodes(portal: Portal) -> None:
    client, service, acl = portal
    with patch.object(service._auth, "current_user", return_value=None):
        assert client.get(f"{_APP_PATH}/mods").status_code == 401
    with patch.object(service, "_remote_node_link") as resolve:
        for path in (_NODE.api_url, f"{_APP_PATH}/saves", f"{_APP_PATH}/settings"):
            assert client.get(path).status_code == 403
        assert client.put(f"{_APP_PATH}/settings/players", json={"value": "4"}).status_code == 403
        for operation in ("save", "reload"):
            assert client.post(f"{_APP_PATH}/settings/{operation}").status_code == 403
        resolve.assert_not_called()
    acl._roles[_USER.discord_id] = Power_Level.user
    with patch.object(service, "_remote_apps_async", AsyncMock(return_value=())) as apps:
        assert client.get(_NODE.api_url).json() == {"node": "erin", "apps": []}
        apps.assert_awaited_once_with(_NODE, _USER)
    assert client.get("/api/node-proxy/missing/apps").status_code == 404


def test_proxy_rejects_invalid_settings_without_echoing_values(portal: Portal) -> None:
    client, service, acl = portal
    acl._roles[_USER.discord_id] = Power_Level.user
    with patch.object(service, "_remote_setting_write_async") as write:
        response = client.put(f"{_APP_PATH}/settings/name", json={"value": ["private"]})
        assert response.status_code == 400
        assert "private" not in response.text
        assert response.headers["cache-control"] == "no-store"
        write.assert_not_awaited()


def test_proxy_respects_per_app_config_read_level(portal: Portal) -> None:
    client, service, acl = portal
    entry = Mock(config_read_level=Power_Level.admin)
    with (
        patch.object(service, "_remote_app_entry_async", AsyncMock(return_value=entry)),
        patch.object(service, "_remote_config_list_async", AsyncMock()) as configs,
    ):
        assert client.get(f"{_APP_PATH}/configs").status_code == 403
        configs.assert_not_awaited()
        acl._roles[_USER.discord_id] = Power_Level.admin
        configs.return_value = Mock()
        configs.return_value.model_dump.return_value = {"roots": []}
        assert client.get(f"{_APP_PATH}/configs").json() == {"roots": []}
        configs.assert_awaited_once_with(_NODE, "test app", _USER)


@pytest.mark.parametrize("purpose", ["client", "server", "admin"])
def test_pack_proxy_preserves_selection_and_elevated_scopes(portal: Portal, purpose: str) -> None:
    client, service, acl = portal
    path = f"{_APP_PATH}/mods/download?pack_purpose={purpose}&mod_name=a+b&mod_name=c&include_servers_dat=false"
    scopes = (NodeApiScope.MODS_DOWNLOAD,)
    with patch.object(service, "_remote_stream_response_async", AsyncMock(return_value=Response(b"archive"))) as send:
        assert client.get(path + "&publish_client_pack=true").status_code == 400
        if purpose != "client":
            acl._roles[_USER.discord_id] = Power_Level.admin
            assert client.get(path).status_code == 403
            acl._roles[_USER.discord_id] = Power_Level.sudo
            scopes += (NodeApiScope.MODS_WRITE,)
        send.assert_not_awaited()
        assert client.get(path).content == b"archive"
        call, = send.await_args_list
        upstream = call.kwargs
        assert upstream["node"] == _NODE and upstream["user"] == _USER
        assert upstream["path"] == "/apps/test%20app/mods/download"
        assert upstream["scopes"] == scopes
        query = upstream["query"]
        assert query["mod_name"] == ["a b", "c"]
        assert query["pack_purpose"] == purpose
        assert query.get("include_servers_dat") == ("false" if purpose == "client" else None)


def test_proxy_preserves_node_errors_and_hides_transport_details(portal: Portal) -> None:
    client, service, _ = portal
    rejected = NodeHttpError(url="https://internal.example", status_code=403, detail="Access denied")
    with patch.object(service, "_remote_stream_response_async", side_effect=rejected):
        response = client.get(f"{_APP_PATH}/configs/roots/main/download")
    assert response.status_code == 403
    assert response.json() == {"detail": "Access denied"}
    with patch.object(service, "_remote_mod_list_async", side_effect=RuntimeError("private URL")):
        response = client.get(f"{_APP_PATH}/mods")
    assert response.status_code == 502
    assert "private URL" not in response.text


def test_portal_bounds_json_writes_before_parsing(portal: Portal) -> None:
    client, _, _ = portal
    payload = b" " * (MAX_BROWSER_JSON_BYTES + 1)
    assert client.put(f"{_APP_PATH}/settings/name", content=payload).status_code == 413
    for path in ("/mod-web/connection-report", "/mod-web/client-errors/map"):
        assert client.post(path, content=payload).status_code == 413


def test_node_requests_skip_portal_registry_lookup(portal: Portal) -> None:
    client, service, _ = portal
    with (
        patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
        patch.object(config, "ACTIVE_BOT_PROFILE", config.BOT_PROFILES[config.BotProfileName.PORTAL]),
        patch.object(service, "_portal_default_node_name", return_value="erin") as resolve,
    ):
        assert client.get("/api/node/ping").status_code == 204
        assert client.get("/mod-web/health").is_success
        resolve.assert_not_called()
