"""Alias editing with a temporary name cache and per-request access levels."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import identity
from _security import Power_Level
from checks.browser_server import (
    portal_service,
    request_level,
    request_viewer,
    stub_frontend,
)
from checks.identity_helpers import make_name_cache
from user_preferences import ModWebUserSettings
from web_api.aliases_routes import create_aliases_router
from web_api.browser import BrowserBodyLimitMiddleware
from web_dash.service import ModWebService

type AliasesFixture = tuple[TestClient, identity.Name_Cache, ModWebService]


@pytest.fixture
def aliases(tmp_path: Path) -> Iterator[AliasesFixture]:
    cache = make_name_cache(tmp_path / "names.json")
    cache.by_id = {
        42: identity.UserNames(account="Finch", nicknames={"Old name"}, games={"minecraft": ("Miner", None)}),
        7: identity.UserNames(account="Other", nicknames={"Taken"}, platform_ids={"steam": "76561198000000007"}),
    }
    cache._rebuild_aliases()
    cache._dump()

    app = FastAPI()
    app.add_middleware(BrowserBodyLimitMiddleware)
    level = request_level(app, Power_Level.visitor)
    assets = tmp_path / "frontend"
    stub_frontend(assets, '<html><div id="app"></div><script type="module" src="/frontend.js"></script></html>')
    with portal_service(tmp_path / "aliases") as service:
        app.include_router(create_aliases_router(service, frontend_root=assets))
        with (
            patch.object(identity, "Name_Cache", return_value=cache),
            patch.object(service, "_require_http_user", side_effect=request_viewer),
            patch.object(service, "_user_has_level", side_effect=lambda _user, required: level.get() >= required),
            patch.object(service, "_alias_known_scopes", return_value=("factorio", "minecraft")),
            patch.object(service, "_user_level", side_effect=lambda _user: level.get()),
            patch.object(service._backend, "user_settings_for", return_value=ModWebUserSettings()),
            TestClient(app) as client,
        ):
            yield client, cache, service
