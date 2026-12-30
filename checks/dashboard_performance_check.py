"""Opt-in cold and warm Home performance budgets against the production build."""

from __future__ import annotations

import gzip
import os
from dataclasses import replace
from pathlib import Path
from typing import TypedDict, get_args
from unittest.mock import patch

import brotli
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from playwright.sync_api import Browser, expect

from _security import Power_Level
from checks.browser_layout import browser as browser
from checks.browser_server import FRONTEND_DIST, serve_frontend
from checks.home_helpers import SNAPSHOT, home as home
from web_api.browser import BrowserIdentity
from web_api.frontend_assets import ASSET_MANIFEST, AssetManifest, Entry
from web_api.home_models import HomeAvailability
from web_dash.avatars import _local_avatar_uri
from web_dash.routes import _ModWebGZipMiddleware
from web_dash.service import ModWebService

pytestmark = pytest.mark.skipif(
    not os.environ.get("YUKIBOT_PERFORMANCE_BROWSER"), reason="Opt-in throttled Chromium checks."
)
_DOWNLOAD = 64 * 1024
_UPLOAD = 32 * 1024
_MAX_STATIC_BYTES = 115 * 1024
_MAX_STATIC_REQUESTS = 16


class _Timings(TypedDict):
    live: float
    bytes: int
    requests: int
    configStart: float
    entryEnd: float


def test_asset_manifest_covers_all_pages_and_only_current_variants() -> None:
    manifest = AssetManifest.model_validate_json((FRONTEND_DIST / ASSET_MANIFEST).read_bytes())
    assert manifest.configuration, "Build with default asset settings first."
    for page in get_args(Entry.__value__):
        dependencies = manifest.pages[page]
        assert dependencies and len(dependencies) == len(set(dependencies))
        assert all((FRONTEND_DIST / name).is_file() for name in dependencies)
    assert manifest.encoded == {file.name for file in (FRONTEND_DIST / "encoded" / "assets").iterdir()}


@pytest.mark.parametrize("extension", ["br", "gz"])
def test_compressed_assets_match_the_final_build(extension: str) -> None:
    """Catch build hooks compressing chunks before Vite rewrites dynamic imports."""
    variants = list((FRONTEND_DIST / "encoded" / "assets").glob(f"*.{extension}"))
    assert variants, "Build with default asset settings first."
    decompress = brotli.decompress if extension == "br" else gzip.decompress
    for variant in variants:
        original = (FRONTEND_DIST / "assets" / variant.stem).read_bytes()
        encoded = variant.read_bytes()
        assert len(encoded) < len(original)
        assert decompress(encoded) == original, variant.name


@pytest.mark.parametrize("latency", [200, 600])
def test_dashboard_startup(
    home: tuple[TestClient, ModWebService], browser: Browser, tmp_path: Path, latency: int,
) -> None:
    client, service = home
    assert isinstance(client.app, FastAPI)
    assert client.app.middleware_stack is not None
    assert (FRONTEND_DIST / ASSET_MANIFEST).is_file(), "Build with default asset settings first."
    identity = BrowserIdentity(
        user_id="42", display_name="Finch", is_admin=True, avatar_uri=_local_avatar_uri(Power_Level.admin),
    )
    stack = _ModWebGZipMiddleware(client.app.middleware_stack, minimum_size=500, compresslevel=6)
    with (
        patch.object(client.app, "middleware_stack", stack),
        patch.object(service, "browser_identity_for", return_value=identity),
        patch.object(service, "_node_bot_avatar_uri", return_value=_local_avatar_uri(Power_Level.user)),
        patch.object(service, "_remote_node_monitor_snapshot", return_value=replace(SNAPSHOT, availability=HomeAvailability.ONLINE)),
        patch.object(service, "_subscribe_remote_node_monitor", return_value=lambda: None),
        serve_frontend(client, tmp_path / "frontend") as origin,
        browser.new_page(extra_http_headers={"x-test-auth": "yes"}) as page,
    ):
        session = page.context.new_cdp_session(page)
        session.send("Network.enable")
        session.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": latency, "downloadThroughput": _DOWNLOAD, "uploadThroughput": _UPLOAD,
        })
        page.add_init_script("""const observer = new MutationObserver(() => {
            if (!document.querySelector('.home-app[data-stale="false"]')) return;
            performance.mark('dashboard-live');
            observer.disconnect();
        });
        observer.observe(document, {childList:true, attributes:true, subtree:true});""")
        requests: list[str] = []
        page.on("request", lambda req: requests.append(req.url))
        for cold in (True, False):
            requests.clear()
            page.goto(origin + "/mod-web", wait_until="commit")
            expect(page.locator(".home-app")).to_have_attribute("data-stale", "false", timeout=15_000)
            timings: _Timings = page.evaluate("""() => {
                const resources = performance.getEntriesByType('resource');
                const assets = resources.filter(r => /\\/assets\\/.*\\.(js|css)$/.test(r.name));
                const entry = assets.find(r => r.name === document.querySelector('script[type="module"]').src);
                const config = resources.find(r => r.name.endsWith('/api/home/config'));
                return {
                    live: performance.getEntriesByName('dashboard-live')[0].startTime,
                    bytes: assets.reduce((total,r) => total + (r.transferSize ? r.encodedBodySize : 0), 0),
                    requests: assets.length, configStart: config.startTime, entryEnd: entry.responseEnd,
                };
            }""")
            print(f"{latency} ms {'cold' if cold else 'warm'} {timings}")
            assert requests.count(origin + "/api/home/config") == 1
            assert timings["requests"] <= _MAX_STATIC_REQUESTS
            if cold:
                assert 0 < timings["bytes"] <= _MAX_STATIC_BYTES
                assert timings["configStart"] < timings["entryEnd"]
                assert timings["live"] < 2500 + latency * 4
            else:
                assert timings["bytes"] == 0
                assert timings["live"] < 1000 + latency * 3
