"""Development-only routes and shared status-page content."""

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import config
from web_api.preview_routes import ErrorPagePreview, FrontendFailurePreview, SignInPagePreview, create_preview_router
from web_dash.service import ModWebService


@pytest.fixture
def previews(tmp_path: Path) -> Iterator[tuple[TestClient, ModWebService]]:
    service = ModWebService()
    (tmp_path / "index.html").write_text('<html><div id="app"></div></html>', encoding="utf-8")
    app = FastAPI()
    app.include_router(create_preview_router(service.dev_preview_configuration, frontend_root=tmp_path))
    with patch.object(config, "INDEV", True), TestClient(app) as client:
        yield client, service


@pytest.mark.parametrize("path", [
    "/mod-web/dev/previews",
    "/mod-web/dev/inline-previews?frame=1&scenario=aliases-conflict",
    "/mod-web/dev/notifications",
    "/mod-web/dev/error/access-denied",
    "/mod-web/dev/error/config-failure",
    "/mod-web/dev/error/frontend-startup",
    "/mod-web/dev/error/frontend-chunk",
    "/mod-web/dev/error/frontend-render",
    "/mod-web/dev/error/frontend-effect",
    "/api/dev/previews",
])
def test_previews_are_disabled_outside_development(path: str, tmp_path: Path) -> None:
    configuration = Mock(side_effect=AssertionError("Disabled previews must not load configuration."))
    app = FastAPI()
    app.include_router(create_preview_router(configuration, frontend_root=tmp_path))
    with patch.object(config, "INDEV", False), TestClient(app) as client:
        assert client.get(path, follow_redirects=False).status_code == 404
    configuration.assert_not_called()


def test_hub_inline_frames_and_all_error_urls_serve_standalone_svelte(
    previews: tuple[TestClient, ModWebService],
) -> None:
    client, service = previews
    paths = ["/mod-web/dev/previews", "/mod-web/dev/inline-previews", "/mod-web/dev/notifications"]
    paths.extend(preview.url for preview in service.dev_preview_configuration().errors)
    for path in paths:
        response = client.get(path)
        assert response.status_code == 200, path
        assert 'id="app"' in response.text
        assert "_nicegui" not in response.text and "socket.io" not in response.text
        assert response.headers["cache-control"] == "no-store"
        assert "set-cookie" not in response.headers


def test_configuration_reuses_status_content_and_excludes_toast_pages(
    previews: tuple[TestClient, ModWebService],
) -> None:
    client, service = previews
    response = client.get("/api/dev/previews")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    payload = response.json()
    assert payload["toast_previews_href"] == "/mod-web/dev/notifications"
    expected = service.dev_preview_configuration()
    assert [preview["url"] for preview in payload["errors"]] == [preview.url for preview in expected.errors]
    assert not any(preview["url"].endswith("/config-failure") for preview in payload["errors"])
    forbidden = payload["errors"][0]["page"]
    assert forbidden["title"] == "Access denied"
    assert forbidden["detail_text"] == "Guest access is below Admin."
    assert "<svg" in forbidden["icon_markup"]
    assert client.post("/api/dev/previews").status_code == 405


def test_unknown_errors_and_legacy_toast_link(previews: tuple[TestClient, ModWebService]) -> None:
    client, _ = previews
    assert client.get("/mod-web/dev/error/unknown").status_code == 404
    response = client.get("/mod-web/dev/error/config-failure", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/mod-web/dev/toasts/config-failure"


def test_http_preview_catalog_covers_common_navigation_failures(previews: tuple[TestClient, ModWebService]) -> None:
    client, service = previews
    expected = {400, 401, 403, 404, 405, 408, 409, 410, 413, 422, 429, 500, 502, 503, 504}
    available = {
        int(preview.page.badge_text)
        for preview in service.dev_preview_configuration().errors
        if isinstance(preview, ErrorPagePreview) and "/framework-" in preview.url
    }
    assert available == expected
    for status_code in expected:
        response = client.get(f"/mod-web/dev/error/framework-{status_code}")
        assert response.status_code == 200
        assert f'"badge_text":"{status_code}"' in response.text
        assert 'id="yukibot-status"' in response.text


def test_signin_previews_use_isolated_real_signin_scenarios(previews: tuple[TestClient, ModWebService]) -> None:
    client, service = previews
    scenarios: set[str] = set()
    for preview in service.dev_preview_configuration().errors:
        if not isinstance(preview, SignInPagePreview):
            continue
        response = client.get(preview.url, follow_redirects=False)
        assert response.status_code == 303
        destination = urlsplit(response.headers["location"])
        assert destination.path == "/mod-web/dev/inline-previews"
        assert parse_qs(destination.query) == {"frame": ["1"], "scenario": [preview.scenario]}
        scenarios.add(preview.scenario)
    assert scenarios == {"signin-oauth", "signin-setup"}


def test_frontend_failure_previews_embed_only_explicit_development_scenarios(previews: tuple[TestClient, ModWebService]) -> None:
    client, service = previews
    phases: set[str] = set()
    for preview in service.dev_preview_configuration().errors:
        if not isinstance(preview, FrontendFailurePreview):
            continue
        response = client.get(preview.url)
        assert response.status_code == 200
        assert 'id="yukibot-frontend-preview"' in response.text
        assert f'"phase":"{preview.phase}"' in response.text
        assert 'id="yukibot-status"' not in response.text
        phases.add(preview.phase)
    assert phases == {"startup", "chunk", "render", "effect"}
