"""Account settings backed by temporary storage for API and browser checks."""

from __future__ import annotations

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import config
import identity
from _security import Power_Level
from checks.browser_server import (
    portal_service,
    request_viewer,
    serve_frontend,
    stub_frontend,
)
from checks.identity_helpers import isolated_name_cache
from discord_time import RoundingUnit, TimestampStyle
from user_preferences import ModWebTimestampSettings, ModWebUserSettings
from user_settings_store import ModWebUserSettingsStore
from web_api.browser import BrowserBodyLimitMiddleware
from web_api.home_routes import create_home_router
from web_api.user_settings_routes import create_user_settings_router
from web_dash.service import ModWebService

type SettingsFixture = tuple[TestClient, ModWebUserSettingsStore, ModWebService, Path]


@pytest.fixture
def settings(tmp_path: Path) -> Iterator[SettingsFixture]:
    store = ModWebUserSettingsStore(tmp_path / "user_settings.json")
    with portal_service(tmp_path, settings=store) as service:
        assets = tmp_path / "frontend"
        stub_frontend(assets)
        app = FastAPI()
        app.add_middleware(BrowserBodyLimitMiddleware)
        app.include_router(create_user_settings_router(service, frontend_root=assets))
        app.include_router(create_home_router(service, frontend_root=assets))
        with (
            patch.object(config, "mirror_hosting_enabled", return_value=False),
            patch.object(service, "_require_http_user", side_effect=partial(request_viewer, use_user_header=True)),
            patch.object(
                service,
                "_user_has_level",
                side_effect=lambda _user, level: level <= Power_Level.user,
            ),
            isolated_name_cache(tmp_path) as names,
            patch.object(service, "_user_avatar_uri", return_value=None),
            patch.object(service, "_user_level_label", return_value="Visitor"),
            patch.object(service, "_user_level_tone", return_value="grey"),
            TestClient(app) as client,
        ):
            names.by_id[42] = identity.UserNames(
                account="Finch", nicknames={"Bird"}, games={"minecraft": ("Miner", None)}
            )
            store.set(
                user_id=42,
                settings=ModWebUserSettings(
                    timestamp=ModWebTimestampSettings(
                        style=TimestampStyle.FULL_DATE_TIME, rounding_unit=RoundingUnit.MINUTE
                    ),
                ),
            )
            yield client, store, service, assets


@contextmanager
def settings_server(settings: SettingsFixture) -> Generator[str]:
    """Serve a compiled Svelte shell with temporary account storage."""
    client, _, _, assets = settings
    with serve_frontend(client, assets) as base_url:
        yield base_url
