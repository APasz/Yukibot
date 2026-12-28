"""Development previews and error pages for API and browser checks."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient

import config
from _security import Access_Control, Power_Level
from checks.browser_layout import PREVIEW_LAUNCH_TIMEOUT_MS, chromium_session
from checks.browser_server import (
    PORTAL_AUTH,
    portal_service,
    serve_frontend,
    stub_frontend,
)
from web_api.about_routes import create_about_router
from web_api.preview_routes import create_preview_router
from web_api.status_models import StatusPageError
from web_api.status_pages import status_page_response
from web_dash.service import ModWebService

if TYPE_CHECKING:
    from playwright.sync_api import Browser


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with chromium_session(timeout_ms=PREVIEW_LAUNCH_TIMEOUT_MS) as chromium:
        yield chromium


@pytest.fixture
def previews(tmp_path: Path) -> Iterator[tuple[TestClient, ModWebService]]:
    with portal_service(tmp_path, auth=replace(PORTAL_AUTH, bypass_enabled=True)) as service:
        stub_frontend(tmp_path)
        users = tmp_path / "users.json"
        users.write_text("{}", encoding="utf-8")
        service.set_acl(Access_Control(users))
        app = FastAPI()
        app.include_router(create_about_router(service.about_configuration, frontend_root=tmp_path))
        app.include_router(
            create_preview_router(
                service.authorize_dev_previews,
                service.dev_error_page,
                service.preview_chat_messages,
                frontend_root=tmp_path,
            )
        )
        with (
            patch.object(config, "INDEV", True),
            patch.object(service._auth, "current_user", return_value=service._auth.dev_bypass_user(Power_Level.root)),
            TestClient(app) as client,
        ):
            yield client, service


@pytest.fixture
def browser_server(previews: tuple[TestClient, ModWebService], tmp_path: Path) -> Iterator[tuple[str, ModWebService]]:
    client, service = previews
    with serve_frontend(client, tmp_path) as base_url:
        yield base_url, service


@pytest.fixture
def status_app(tmp_path: Path) -> Iterator[tuple[TestClient, ModWebService]]:
    stub_frontend(tmp_path, '<html><title>Yukibot</title><div id="app"></div></html>')
    with portal_service(tmp_path) as service:
        application = FastAPI()
        with (
            patch.object(service, "_remote_portal_redirect", return_value=None),
            patch.object(config, "mirror_hosting_enabled", return_value=False),
            patch("web_dash.status_pages.status_page_response", partial(status_page_response, frontend_root=tmp_path)),
        ):
            service.register_routes(application)

            @application.get("/http/{status_code}")
            @application.get("/api/http/{status_code}")
            def http_failure(status_code: int) -> None:
                raise HTTPException(status_code, "A diagnostic message", headers={"Retry-After": "7"})

            @application.get("/page-sync")
            def page_sync() -> None:
                page = service._error_page_config(title="Chat unavailable", detail="The chat could not load.")
                raise StatusPageError(page, status_code=500)

            @application.get("/page-async")
            async def page_async() -> None:
                await asyncio.sleep(0)
                page = service._error_page_config(title="Page unavailable", detail="ConnectionError: offline")
                raise StatusPageError(page, status_code=503, recovery_node="erin", recovery_app="test_app")

            @application.get("/page-unexpected")
            async def page_unexpected() -> None:
                raise RuntimeError("Unexpected builder error")

            @application.get("/forbidden")
            def forbidden() -> None:
                page = service._forbidden_page_config(current_level=Power_Level.user, required_level=Power_Level.admin)
                raise StatusPageError(page, status_code=403)

            @application.get("/terminal-error")
            def terminal_error() -> HTMLResponse:
                response = HTMLResponse(
                    "Old framework error",
                    status_code=500,
                    headers={
                        "Retry-After": "7",
                        "ETag": '"old-body"',
                    },
                )
                response.set_cookie("first", "one")
                response.set_cookie("second", "two")
                return response

            with TestClient(application, raise_server_exceptions=False) as client:
                yield client, service
