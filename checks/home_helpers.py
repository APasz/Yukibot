"""Home and Monitor snapshots, API client and browser fixtures."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from _security import Power_Level
from checks.browser_layout import chromium_session
from checks.browser_server import portal_service, serve_frontend, stub_frontend
from mod_web_auth import ModWebUser
from node_api.app_state import NodeAppEntry
from node_api.system import NodeSystemSummary
from user_preferences import DEFAULT_USER_SETTINGS, ModWebUserSettings
from web_api.browser import BrowserIdentity
from web_api.home_routes import create_home_router
from web_api.monitor_routes import create_monitor_router
from web_api.transfer_routes import create_transfer_router
from web_dash.remote_node_monitor import (
    RemoteNodeAvailability,
    RemoteNodeMonitorSnapshot,
)
from web_dash.service import ModWebService
from web_dash.types import ModWebNodeLink

if TYPE_CHECKING:
    from playwright.sync_api import Browser

NODE = ModWebNodeLink(
    node_name="erin",
    label="Erin",
    url="/mod-web/nodes/erin/system",
    api_base_url="https://erin.example/api/node",
    api_url="/api/node-proxy/erin/apps",
    is_current=False,
)
PORTAL = ModWebNodeLink(
    node_name="portal",
    label="Portal",
    url="/mod-web/nodes/portal/system",
    api_base_url="https://portal.example/api/node",
    api_url="/api/node-proxy/portal/apps",
    is_current=True,
    latency_probe_url="https://portal.example/api/node/ping",
)
ENTRY = NodeAppEntry(
    name="survival",
    friendly="Survival",
    node="erin",
    running=True,
    enabled=True,
    supports_mods=True,
    supports_saves=True,
    supports_configs=True,
    config_read_level=Power_Level.user,
    supports_chat=True,
    supports_settings=True,
    supports_console_actions=True,
    supports_map=True,
    scope="minecraft",
    player_count=2,
    player_capacity=20,
    connected_player_names=("Finch", "Moss"),
    join_address="example.test:25565",
)
SUMMARY = NodeSystemSummary(
    cpu_percent=10,
    ram_percent=20,
    ram_used_bytes=2,
    ram_total_bytes=10,
    storage_percent=None,
    storage_free_bytes=None,
    storage_total_bytes=None,
    cpu_points_available=8,
    cpu_points_capacity=12,
    ram_points_available=-1,
    ram_points_capacity=24,
    uptime_seconds=3720,
    bot_uptime_seconds=480,
)
UPDATED = datetime(2026, 12, 19, tzinfo=UTC)
SNAPSHOT = RemoteNodeMonitorSnapshot(
    node=NODE,
    availability=RemoteNodeAvailability.OFFLINE,
    app_entries=(ENTRY,),
    system_summary=SUMMARY,
    updated_at=UPDATED,
)


@pytest.fixture
def home(tmp_path: Path) -> Iterator[tuple[TestClient, ModWebService]]:
    with portal_service(tmp_path) as service:
        assets = tmp_path / "frontend"
        stub_frontend(assets, '<div id="app"></div>')

        def viewer(request: Request, **_: object) -> ModWebUser:
            if request.headers.get("x-test-auth") != "yes":
                raise HTTPException(401, "Sign in required.")
            return ModWebUser(42, "Finch", None, None)

        def identity(user: ModWebUser, *, settings: ModWebUserSettings = DEFAULT_USER_SETTINGS) -> BrowserIdentity:
            return BrowserIdentity(
                user_id=str(user.discord_id), display_name="Finch", is_admin=True, date_time=settings.web_chat,
            )

        application = FastAPI()
        application.include_router(create_home_router(service, frontend_root=assets))
        application.include_router(create_monitor_router(service, frontend_root=assets))
        application.include_router(create_transfer_router(service._backend.transfers, service.authorize_utility))
        with (
            patch.object(service, "_require_http_user", side_effect=viewer),
            patch.object(service, "_node_links", return_value=(NODE,)),
            patch.object(service, "_remote_node_monitor_snapshot", return_value=SNAPSHOT),
            patch.object(service, "_node_bot_avatar_uri", return_value="/avatar.png"),
            patch.object(service, "_node_role_color_hex", return_value="#1abc9c"),
            patch.object(service._node_api, "portal_node_latency_probes_async", return_value={}),
            patch.object(service, "_user_has_level", return_value=True),
            patch.object(service, "_user_level", return_value=Power_Level.admin),
            patch.object(service, "browser_identity_for", side_effect=identity),
            TestClient(application) as client,
        ):
            yield client, service


@pytest.fixture
def browser() -> Iterator[Browser]:
    with chromium_session() as chromium:
        yield chromium


@pytest.fixture
def home_server(home: tuple[TestClient, ModWebService], tmp_path: Path) -> Iterator[tuple[str, ModWebService]]:
    client, service = home
    with serve_frontend(client, tmp_path / "frontend") as base_url:
        yield base_url, service
