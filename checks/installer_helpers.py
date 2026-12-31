"""Shared installation recipes, authorisation and Portal fixtures."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

import config
from _manager import App_Manager
from apps._install_types import AppInstallInput
from checks.browser_server import portal_service, request_viewer, stub_frontend
from node_api.app_install_models import (
    NodeAppInstallBranch,
    NodeAppInstallCatalog,
    NodeAppInstallField,
    NodeAppInstallInputKind,
    NodeAppInstallRecipe,
    NodeAppInstallRequest,
    NodeAppInstallState,
    NodeAppInstallStatus,
)
from node_api.app_installer import NodeAppInstallerService
from node_api.request_auth import NodeRequestContext
from node_auth import NodeApiScope
from web_api.app_installer_routes import create_app_installer_router
from web_api.browser import BrowserBodyLimitMiddleware, BrowserIdentity
from web_dash.service import ModWebService
from web_dash.types import ModWebNodeLink


def _response(data: bytes) -> nullcontext[SimpleNamespace]:
    async def chunks(size: int) -> AsyncIterator[bytes]:
        for offset in range(0, len(data), size):
            yield data[offset:offset + size]

    return nullcontext(SimpleNamespace(
        status=200, content_length=len(data), content=SimpleNamespace(iter_chunked=chunks),
    ))


def mock_download(monkeypatch: pytest.MonkeyPatch, data: bytes, *more: bytes) -> Mock:
    """Serve one repeatable response or an ordered series of metadata and downloads."""
    get = Mock(return_value=_response(data))
    if more:
        get.side_effect = [_response(body) for body in (data, *more)]
    monkeypatch.setattr("apps._release_download.aiohttp.ClientSession", Mock(return_value=nullcontext(SimpleNamespace(get=get))))
    return get


def installer_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app: str) -> NodeAppInstallerService:
    monkeypatch.chdir(tmp_path)
    scope = tmp_path / "apps" / app
    scope.mkdir(parents=True)
    (scope / "__init__.py").touch()
    monkeypatch.setattr(config, "APP_PATH", tmp_path / "servers")
    monkeypatch.setattr(config, "DIR_OPT", tmp_path / "opt")
    monkeypatch.setattr(config, "DIR_LOG", tmp_path / "logs")
    monkeypatch.setattr(config, "ENABLED_DUMP_FILE", tmp_path / "enabled-apps.txt")
    manager = object.__new__(App_Manager)
    App_Manager.__init__(manager)
    manager.bot = Mock()
    manager.activity_manager = Mock()
    manager._bot_configuration_path = tmp_path / "configuration.json"
    return NodeAppInstallerService(
        node_name=lambda: "erin", invalidate_state_caches=Mock(),
        require_manager=lambda: manager, require_acl=lambda: Mock(perm_check=AsyncMock()),
    )


async def run_install(service: NodeAppInstallerService, request: NodeAppInstallRequest) -> NodeAppInstallStatus:
    job = await service.start_install(actor_user_id=42, request=request)
    return await wait_for_install(service, job.job_id)


async def wait_for_install(service: NodeAppInstallerService, job_id: str) -> NodeAppInstallStatus:
    async with asyncio.timeout(5):
        while (status := service.install_status(job_id=job_id)).running:
            await asyncio.sleep(0.005)
    return status


def awaited_kwargs(mock: AsyncMock) -> Mapping[str, object]:
    call = mock.await_args
    assert call is not None, "Expected an awaited call."
    return call.kwargs


def submitted_request(mock: AsyncMock) -> NodeAppInstallRequest:
    request = awaited_kwargs(mock)["request"]
    assert isinstance(request, NodeAppInstallRequest)
    return request


class InstallerRouteAuth:
    node_name = "node-a"

    def __init__(self) -> None:
        self.access_requests: list[tuple[str | None, tuple[NodeApiScope, ...]]] = []

    def require_access(
        self,
        request: Request,
        access_token: str | None,
        *,
        app_name: str | None,
        scopes: tuple[NodeApiScope, ...],
    ) -> NodeRequestContext:
        del request, access_token
        self.access_requests.append((app_name, scopes))
        return NodeRequestContext(grant=None)

    def require_actor(self, context: NodeRequestContext) -> NodeRequestContext:
        return replace(context, actor_user_id=42)


RECIPE = NodeAppInstallRecipe(
    scope="gmod",
    label="Garry's Mod",
    default_port=27015,
    default_branch_id="public",
    branches=(NodeAppInstallBranch(branch_id="public", label="Stable"),),
    fields=(
        NodeAppInstallField(
            key=AppInstallInput.GAME_SERVER_LOGIN_TOKEN,
            label="GSLT",
            kind=NodeAppInstallInputKind.PASSWORD,
            required=True,
        ),
    ),
)
STATUS = NodeAppInstallStatus(
    job_id="job-1",
    node="erin",
    scope="gmod",
    state=NodeAppInstallState.INSTALLING,
    summary="Downloading",
)
type InstallerFixture = tuple[TestClient, ModWebService]


@pytest.fixture
def installer(tmp_path: Path) -> Iterator[InstallerFixture]:
    with portal_service(tmp_path) as service:
        node = ModWebNodeLink(
            node_name="erin",
            label="Erin",
            url="/erin",
            api_base_url="https://erin.example/api/node",
            api_url="/erin/apps",
            is_current=False,
        )
        portal = replace(node, node_name="portal", label="Portal")

        def is_portal(candidate: ModWebNodeLink) -> bool:
            return candidate.node_name == portal.node_name

        assets = tmp_path / "assets"
        stub_frontend(assets)
        app = FastAPI()
        app.add_middleware(BrowserBodyLimitMiddleware)
        app.include_router(create_app_installer_router(service, frontend_root=assets))
        with (
            patch.object(service, "_require_http_user", side_effect=request_viewer),
            patch.object(
                service,
                "browser_identity_for",
                return_value=BrowserIdentity(user_id="42", display_name="Finch", is_admin=True),
            ),
            patch.object(service, "_node_bot_avatar_uri", return_value="/avatar.svg"),
            patch.object(service, "_node_role_color_hex", return_value=None),
            patch.object(service, "_node_links", return_value=(portal, node)),
            patch.object(
                service,
                "_node_is_portal",
                side_effect=is_portal,
            ),
            patch.object(
                service,
                "_app_install_catalog",
                new=AsyncMock(return_value=NodeAppInstallCatalog(node="erin", recipes=(RECIPE,))),
            ),
            patch.object(service, "_app_install_recipe", new=AsyncMock(return_value=RECIPE)),
            TestClient(app) as client,
        ):
            yield client, service
