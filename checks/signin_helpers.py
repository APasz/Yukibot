"""Sign-in routes and dashboard clients with isolated sessions."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import config
from _security import Access_Control
from checks.browser_server import portal_service, stub_frontend
from web_api.signin_routes import create_signin_router
from web_dash.service import ModWebService

type SignInFixture = tuple[TestClient, ModWebService]


@pytest.fixture
def signin(tmp_path: Path) -> Iterator[SignInFixture]:
    auth = config.ModWebAuthConfig(
        discord_client_id="123456789012345678",
        discord_client_secret="server-only-secret",
        redirect_url="https://portal.example/auth/discord/callback",
    )
    with portal_service(tmp_path, auth=auth) as service:
        users = tmp_path / "users.json"
        users.write_text(json.dumps({"root": [42], "admin": [43]}), encoding="utf-8")
        service.set_acl(Access_Control(users))
        names = Mock()
        names.web_display_name.side_effect = lambda user_id, default: {
            42: "Root Riley",
            43: "Admin Alice",
        }.get(user_id, default)
        names.discord_avatar_hash.return_value = None
        assets = tmp_path / "frontend"
        stub_frontend(assets)
        application = FastAPI()
        application.include_router(
            create_signin_router(
                service.signed_in,
                service.sign_in_configuration,
                service.sign_in_nodes,
                frontend_root=assets,
            )
        )
        with (
            patch.object(config, "INDEV", False),
            patch.object(config, "MOD_WEB_DEPLOYMENT_METADATA", None),
            patch.object(config, "MOD_WEB_BUILD_SHA", None),
            patch.object(service, "_known_bot_snapshots", return_value=()),
            patch("web_dash.status_pages.identity.Name_Cache", return_value=names),
            TestClient(application) as client,
        ):
            yield client, service


@pytest.fixture
def dashboard(signin: SignInFixture) -> Iterator[SignInFixture]:
    _, service = signin
    application = FastAPI()
    with (
        patch.object(service, "_remote_portal_redirect", return_value=None),
        patch.object(config, "mirror_hosting_enabled", return_value=False),
    ):
        service.register_routes(application)

        with TestClient(application) as client:
            yield client, service
