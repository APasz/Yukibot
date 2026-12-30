"""Local Portal servers for the compiled frontend checks."""

from __future__ import annotations

import shutil
import socket
import threading
import time
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path
from typing import Final
from unittest.mock import patch

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.testclient import TestClient
from starlette.routing import Route

import config
from _security import Power_Level
from mod_web_auth import ModWebAuthService, ModWebUser
from user_settings_store import ModWebUserSettingsStore
from web_api.frontend_assets import ASSET_MANIFEST, ASSET_PREFIX, frontend_asset
from web_dash.backend import ModWebDashboardBackend
from web_dash.client_pack_drafts import ClientPackDraftStore
from web_dash.service import ModWebService

FRONTEND_DIST: Final = Path(__file__).resolve().parents[1] / "frontend" / "dist"
PORTAL_AUTH: Final = config.ModWebAuthConfig(
    discord_client_id=None,
    discord_client_secret=None,
    redirect_url="http://testserver/auth/discord/callback",
)
_SERVER_TIMEOUT_SECONDS: Final = 10


@contextmanager
def portal_service(
    root: Path,
    *,
    auth: config.ModWebAuthConfig = PORTAL_AUTH,
    settings: ModWebUserSettingsStore | None = None,
) -> Generator[ModWebService]:
    """Keep sessions, client pack drafts and account settings in temporary storage."""
    with patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.LOCAL):
        backend = ModWebDashboardBackend(
            auth=ModWebAuthService(replace(auth, session_cache_directory=root / "sessions")),
            client_pack_drafts=ClientPackDraftStore(root / "drafts"),
            user_settings=settings or ModWebUserSettingsStore(root / "user_settings.json"),
        )
        service = ModWebService(backend=backend)
        try:
            yield service
        finally:
            service.begin_shutdown()


def stub_frontend(directory: Path, document: str = '<html><div id="app"></div></html>') -> None:
    """Give API checks a page to serve without requiring a frontend build."""
    directory.mkdir(exist_ok=True)
    (directory / "index.html").write_text(document, encoding="utf-8")


def request_level(app: FastAPI, default: Power_Level) -> ContextVar[Power_Level]:
    """Expose the simulated viewer's level to permission checks for this request only."""
    level = ContextVar("test_level", default=default)

    @app.middleware("http")
    async def set_level(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        with level.set(Power_Level[request.headers.get("x-test-level", default.name)]):
            return await call_next(request)

    return level


def request_viewer(
    request: Request,
    *,
    required_level: Power_Level,
    use_user_header: bool = False,
) -> ModWebUser:
    """Resolve the simulated account for a Portal fixture from its test headers."""
    raw = request.headers.get("x-test-level")
    if raw is None:
        raise HTTPException(401, "Sign in required.")
    level = Power_Level[raw]
    if level < required_level:
        raise HTTPException(403, "Insufficient permissions.")
    raw_id = request.headers.get("x-test-user") if use_user_header else None
    return ModWebUser(42 if raw_id is None else int(raw_id), "Finch", None, None)


@contextmanager
def live_server(client: TestClient, listener: socket.socket) -> Generator[None]:
    """Use a pre-bound socket so sign-in can configure its callback before startup."""
    # The enclosing TestClient already owns the application's lifespan.
    server = uvicorn.Server(uvicorn.Config(client.app, lifespan="off", log_level="error"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + _SERVER_TIMEOUT_SECONDS
        while not server.started:
            if not thread.is_alive() or time.monotonic() >= deadline:
                raise RuntimeError("Browser test server did not start.")
            time.sleep(0.01)
        yield
    finally:
        server.should_exit = True
        thread.join(timeout=_SERVER_TIMEOUT_SECONDS)
        if thread.is_alive():
            raise RuntimeError("Browser test server did not stop.")


@contextmanager
def serve_frontend(client: TestClient, frontend_root: Path) -> Generator[str]:
    """Replace the fixture's placeholder page with the compiled Svelte application."""
    assert isinstance(client.app, FastAPI)
    index = frontend_root / "index.html"
    placeholder = index.read_bytes()

    def asset(request: Request) -> FileResponse:
        return frontend_asset(request, FRONTEND_DIST, request.path_params["asset_path"])

    assets = Route(ASSET_PREFIX + "{asset_path:path}", asset)
    manifest = frontend_root / ASSET_MANIFEST
    source = FRONTEND_DIST / ASSET_MANIFEST
    install_manifest = source.exists() and not manifest.exists()
    client.app.routes.append(assets)
    try:
        shutil.copyfile(FRONTEND_DIST / "index.html", index)
        if install_manifest:
            shutil.copyfile(source, manifest)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            base_url = f"http://127.0.0.1:{listener.getsockname()[1]}"
            with live_server(client, listener):
                yield base_url
    finally:
        client.app.routes.remove(assets)
        index.write_bytes(placeholder)
        if install_manifest:
            manifest.unlink(missing_ok=True)
