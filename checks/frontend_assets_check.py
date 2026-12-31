"""HTTP representation selection and page-specific preload hints."""

import gzip
import json
from pathlib import Path
from unittest.mock import Mock

import brotli
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from web_api.frontend_assets import ASSET_MANIFEST, ASSET_PREFIX
from web_api.home_routes import create_home_router
from web_api.network_routes import create_network_router
from web_api.signin_routes import create_signin_router
from web_api.workspace_routes import create_workspace_router


def _publish(root: Path, *variants: str, pages: dict[str, list[str]] | None = None, config: bool = False) -> None:
    (root / ASSET_MANIFEST).write_text(json.dumps({
        "configuration": config, "pages": pages or {}, "encoded": variants,
    }))


def _styles(root: Path) -> bytes:
    assets = root / "assets"
    encoded = root / "encoded" / "assets"
    assets.mkdir()
    encoded.mkdir(parents=True)
    original = b"body { color: black; }" * 50
    (assets / "style.css").write_bytes(original)
    (encoded / "style.css.gz").write_bytes(gzip.compress(original))
    (encoded / "style.css.br").write_bytes(brotli.compress(original))
    _publish(root, "style.css.gz", "style.css.br")
    return original


@pytest.mark.parametrize(
    "accepted, expected",
    [
        ("gzip, br", "br"),
        ("BR;q=0.5, gzip", "gzip"),
        ("br;q=0, *", "gzip"),
        ("br;q=0, gzip;q=0", "identity"),
        ("br;q=0.1, identity;q=1", "identity"),
        ("br;q=0.001, identity;q=0", "br"),
        ("gzip;q=invalid, br;q=0", "identity"),
        ("identity;q=0, *;q=0", None),
        ("identity", "identity"),
        ("", "identity"),
        ("*", "br"),
        ("*;q=0", None),
    ],
)
def test_asset_negotiation(tmp_path: Path, accepted: str, expected: str | None) -> None:
    original = _styles(tmp_path)
    app = FastAPI()
    app.include_router(create_network_router(frontend_root=tmp_path))
    with TestClient(app) as client:
        url = ASSET_PREFIX + "style.css"
        response = client.get(url, headers={"Accept-Encoding": accepted})
        assert response.headers["vary"] == "Accept-Encoding"
        if expected is None:
            assert response.status_code == 406
            return
        assert response.status_code == 200
        assert response.content == original
        assert response.headers.get("content-encoding", "identity") == expected
        assert response.headers["content-type"].startswith("text/css")
        assert "immutable" in response.headers["cache-control"]
        if expected != "identity":
            plain = client.head(url, headers={"Accept-Encoding": "identity"})
            assert plain.headers["etag"] != response.headers["etag"]


def test_partial_deployment_ignores_old_variants_and_recovers_from_incomplete_manifest(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    original = _styles(tmp_path)
    app = FastAPI()
    app.include_router(create_network_router(frontend_root=tmp_path))
    with TestClient(app, headers={"Accept-Encoding": "gzip, br"}) as client:
        url = ASSET_PREFIX + "style.css"
        assert client.get(url).headers["content-encoding"] == "br"
        _publish(tmp_path, "style.css.gz")
        assert client.get(url).headers["content-encoding"] == "gzip"
        _publish(tmp_path)
        assert "content-encoding" not in client.get(url).headers
        (tmp_path / ASSET_MANIFEST).write_text("{")
        assert client.get(url).content == original
        assert "Invalid frontend asset manifest" in caplog.text
        _publish(tmp_path, "style.css.br")
        assert client.get(url).headers["content-encoding"] == "br"


def test_asset_variants_cannot_escape_the_build_or_replace_missing_files(tmp_path: Path) -> None:
    (tmp_path / "assets").mkdir()
    encoded = tmp_path / "encoded" / "assets"
    encoded.mkdir(parents=True)
    source = tmp_path / "assets" / "app.js"
    source.write_text("original")
    private = tmp_path / "private"
    private.write_text("private")
    (encoded / "app.js.br").symlink_to(private)
    (encoded / "missing.js.br").write_text("orphan")
    _publish(tmp_path, "app.js.br", "missing.js.br")
    app = FastAPI()
    app.include_router(create_network_router(frontend_root=tmp_path))
    with TestClient(app, headers={"Accept-Encoding": "br"}) as client:
        assert client.get(ASSET_PREFIX + "app.js").text == "original"
        for path in ("missing.js", "app.js.br", "%2E%2E%2Fprivate"):
            assert client.get(ASSET_PREFIX + path).status_code == 404


@pytest.mark.parametrize("path", ["/api/home/config", "/api/home/events"])
def test_home_routes_validate_the_public_developer_query(path: str, tmp_path: Path) -> None:
    service = Mock()
    app = FastAPI()
    app.include_router(create_home_router(service, frontend_root=tmp_path))
    with TestClient(app) as client:
        response = client.get(path, params={"dev_api": "x" * 100})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["query", "dev_api"]
    assert not service.mock_calls


def test_preloads_follow_the_deployed_build_and_only_authorised_pages(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("dashboard")
    service = Mock()
    app = FastAPI()
    app.include_router(create_home_router(service, frontend_root=tmp_path))
    with TestClient(app) as client:
        assert "link" not in client.get("/").headers
        for config in (True, False):
            _publish(tmp_path, config=config, pages={
                "Home": ["assets/home.js", "assets/home.css"], "Chat": ["assets/chat.js"],
            })
            response = client.get("/mod-web?dev_api=0&dev_api=1")
            links = response.headers["link"]
            assert "home.js>; rel=modulepreload; crossorigin" in links
            assert "home.css>; rel=preload; as=style; crossorigin" in links
            assert ("</api/home/config?dev_api=1>" in links) is config
            assert "chat.js" not in links
            assert response.headers["cache-control"] == "no-store"
            oversized = client.get("/mod-web", params={"dev_api": "x" * 100})
            assert "/api/home/config" not in oversized.headers["link"]
        _publish(tmp_path)
        assert "link" not in client.get("/").headers
        _publish(tmp_path, config=True)
        service.authorize_home.side_effect = HTTPException(401)
        denied = client.get("/", follow_redirects=False)
        assert denied.status_code == 303 and "link" not in denied.headers


def test_config_hints_encode_path_segments_and_exclude_signin_destinations(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("dashboard")
    _publish(tmp_path, config=True, pages={"Signin": ["assets/signin.js"], "Workspace": ["assets/workspace.js"]})
    app = FastAPI()
    app.include_router(create_signin_router(lambda _: False, frontend_root=tmp_path))
    app.include_router(create_workspace_router(Mock(), frontend_root=tmp_path))
    with TestClient(app) as client:
        assert "</api/signin/config?next_path=%2F>" in client.get("/auth/signin").headers["link"]
        signin = client.get("/auth/signin", params={"next_path": "/private"})
        assert "signin.js" in signin.headers["link"]
        assert "/private" not in signin.headers["link"]
        assert "/api/signin/config" not in signin.headers["link"]
        workspace = client.get("/mod-web/nodes/erin/mods/one%20%26%20two")
        assert "</api/workspace/erin/one%20%26%20two/config>" in workspace.headers["link"]
