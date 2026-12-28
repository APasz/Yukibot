"""Mirror sources, archives and an isolated Portal store."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from _security import Power_Level
from checks.browser_server import (
    portal_service,
    request_level,
    request_viewer,
    stub_frontend,
)
from mirror_models import MirrorArchiveLimits
from mirror_service import MirrorService
from web_api.browser import BrowserBodyLimitMiddleware, BrowserIdentity
from web_api.mirrors_routes import create_mirrors_router
from web_api.transfer_routes import create_transfer_router
from web_dash.service import ModWebService

REVISION = "a" * 40
SOURCE = {
    "host": "github",
    "repository": "example/project",
    "tracking_mode": "branch",
    "ref": "main",
}
PAYLOAD = {
    "project_id": "example",
    "display_name": "Example",
    "publish_root": "",
    "source": SOURCE,
}
USER = {"x-test-level": "user"}


def archive_bytes(files: dict[str, str] | None = None) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, content in (files if files is not None else {"startup.lua": "print('hello')"}).items():
            archive.writestr(name, content)
    return output.getvalue()


type MirrorsFixture = tuple[TestClient, ModWebService, MirrorService]


@pytest.fixture
def mirrors(tmp_path: Path) -> Iterator[MirrorsFixture]:
    with portal_service(tmp_path) as service:
        store = MirrorService(tmp_path / "mirrors", archive_limits=MirrorArchiveLimits(archive_bytes=2048))

        assets = tmp_path / "frontend"
        stub_frontend(assets)
        application = FastAPI()
        application.add_middleware(BrowserBodyLimitMiddleware)
        level = request_level(application, Power_Level.user)
        application.include_router(create_transfer_router(service._backend.transfers, service.authorize_utility))
        application.include_router(create_mirrors_router(service, frontend_root=assets))
        with (
            patch.object(service, "_mirrors", store),
            patch.object(
                service,
                "_require_http_user",
                side_effect=partial(request_viewer, use_user_header=True),
            ),
            patch.object(
                service,
                "_user_has_level",
                side_effect=lambda user, required: level.get() >= required,
            ),
            patch.object(
                service,
                "browser_identity_for",
                side_effect=lambda user: BrowserIdentity(
                    user_id=str(user.discord_id),
                    display_name=user.display_name,
                    is_admin=level.get() >= Power_Level.admin,
                ),
            ),
            patch.object(
                store._git_client,
                "fetch_json",
                side_effect=lambda url: (
                    {"name": "Example", "default_branch": "main"}
                    if url.endswith("/repos/example/project")
                    else {"sha": REVISION}
                ),
            ),
            patch.object(
                store._git_client,
                "fetch_json_list",
                side_effect=lambda url: (
                    ({"name": "develop"}, {"name": "main"})
                    if "/branches?" in url
                    else ({"sha": REVISION, "commit": {"message": "Initial"}},)
                ),
            ),
            patch.object(
                store._git_client,
                "download_bytes",
                return_value=archive_bytes({"project/startup.lua": "print('hello')"}),
            ),
            TestClient(application) as client,
        ):
            yield client, service, store
