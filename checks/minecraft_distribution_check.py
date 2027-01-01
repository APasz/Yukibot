"""Review and download the same Minecraft launcher files through the node API."""

import asyncio
import hashlib
import json
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import httpx2
import pytest
from fastapi.testclient import TestClient

import config
from _json_data import decode_json
from apps._config import AppVersion, ClientPackConfig, ClientPackPolicy
from apps._launcher_models import CurseForgeModMetadata, ModPlatformMetadata, ModrinthModMetadata
from apps._mod_models import ModPackPreview
from apps._mod_workspace import ModFeed
from apps.minecraft import Minecraft
from checks.mod_workspace_helpers import MODS, _node_workspace
from checks.storage_helpers import minecraft_with_mods

PUBLIC = b"public"
CUSTOM = b"custom"
SHA1 = hashlib.sha1(PUBLIC, usedforsecurity=False).hexdigest()
DOWNLOAD = f"{MODS}/download?pack_purpose=client&pack_format="


def mock_provider(
    respond: Callable[[httpx2.Request], httpx2.Response],
) -> Callable[[None], httpx2.AsyncClient]:
    return lambda _: httpx2.AsyncClient(transport=httpx2.MockTransport(respond))


@pytest.fixture
def game(tmp_path: Path) -> Minecraft:
    app = minecraft_with_mods(tmp_path)
    app.cfg.version = AppVersion(main="1.20.1", loader="fabric", framework="0.16.1")
    manager = app.has_mod_manager
    for name, contents in (("normal", PUBLIC), ("changed", CUSTOM), ("private", b"private")):
        (manager.folder / f"{name}.jar").write_bytes(contents)
    asyncio.run(manager.reload_mods())
    for file_id, name in enumerate(("normal", "changed"), 1):
        mod = manager.get(name + ".jar")
        mod.cfg.platforms = ModPlatformMetadata(
            curseforge=CurseForgeModMetadata(project_id=file_id, file_id=file_id),
            modrinth=ModrinthModMetadata(
                project_id=name, version_id="release", page_url=f"https://modrinth.com/mod/{name}/version/release",
                download_url=f"https://cdn.modrinth.com/data/{name}.jar", filename=mod.name,
                sha1=SHA1, sha512=hashlib.sha512(PUBLIC).hexdigest(), size=len(PUBLIC),
            ),
        )
    manager.get("changed.jar").cfg.client_pack = ClientPackConfig(policy=ClientPackPolicy.OPTIONAL, default_selected=False)
    asyncio.run(manager.save_mods())
    return app


def release(client: TestClient) -> dict[str, str | bool]:
    response = client.get(f"{MODS}/catalogue").raise_for_status()
    catalogue = ModFeed.model_validate_json(response.content).catalogue
    assert catalogue
    return dict(revision=catalogue.revision, changelog="Release.", include_automatic=False)


def test_preview_rejects_a_jar_replaced_during_provider_lookup(game: Minecraft) -> None:
    api, _ = _node_workspace(game)

    def respond(_: httpx2.Request) -> httpx2.Response:
        (game.has_mod_manager.folder / "normal.jar").write_bytes(CUSTOM)
        return httpx2.Response(200, json={"data": []})

    with (
        TestClient(api) as client,
        patch("apps._launcher_metadata._curseforge_api_key", return_value="test"),
        patch("apps._launcher_metadata.provider_session", side_effect=mock_provider(respond)),
    ):
        response = client.post(f"{MODS}/pack/preview", json=release(client))
        assert response.status_code == 412
        assert not game.cfg.client_pack_curseforge_files


def test_incomplete_preview_retries_after_provider_recovers(game: Minecraft) -> None:
    api, _ = _node_workspace(game)
    replies = iter([
        httpx2.Response(503),
        httpx2.Response(200, json={"data": [{"modId": 1, "id": 1, "hashes": [{"algo": 1, "value": SHA1}]}]}),
    ])
    with (
        TestClient(api) as client,
        patch("apps._launcher_metadata._curseforge_api_key", return_value="test"),
        patch("apps._launcher_metadata.provider_session", side_effect=mock_provider(lambda _: next(replies))),
        patch("node_api.client_pack.perf_counter", return_value=0) as clock,
    ):
        payload = release(client)
        for elapsed, expected in ((0, "unverified"), (1, "unverified"), (61, "exact")):
            clock.return_value = elapsed
            response = client.post(f"{MODS}/pack/preview", json=payload).raise_for_status()
            review = ModPackPreview.model_validate(response.json())
            assert review.launcher_files
            assert next(file.curseforge for file in review.launcher_files if file.name == "normal.jar") == expected


def test_preview_covers_all_choices_and_publish_keeps_verified_files_offline(game: Minecraft) -> None:
    api, _ = _node_workspace(game)
    requests: list[httpx2.Request] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        assert request.url.path == "/v1/mods/files"
        assert request.headers["x-api-key"] == "test"
        assert json.loads(request.content) == {"fileIds": [1, 2]}
        return httpx2.Response(200, json={"data": [
            {"modId": i, "id": i, "fileLength": len(PUBLIC), "hashes": [{"algo": 1, "value": SHA1.upper()}]}
            for i in (2, 1)
        ]})

    with (
        TestClient(api) as client,
        patch("apps._launcher_metadata._curseforge_api_key", return_value="test"),
        patch("apps._launcher_metadata.provider_session", side_effect=mock_provider(respond)),
    ):
        payload = release(client)
        response = client.post(f"{MODS}/pack/preview", json=payload).raise_for_status()
        review = ModPackPreview.model_validate(response.json())
        assert review.automation == "disabled" and review.launcher_files
        assert {file.name: (file.modrinth, file.curseforge) for file in review.launcher_files} == {
            "normal.jar": ("exact", "exact"), "changed.jar": ("mismatch", "mismatch"), "private.jar": ("local", "local"),
        }
        assert SHA1 not in response.text and "https:" not in response.text
        assert not game.cfg.client_pack_curseforge_files
        with patch("node_api.client_pack.review_launcher_file", side_effect=AssertionError("Rechecked an unchanged pack")):
            notes = client.post(f"{MODS}/pack/preview", json=dict(payload, changelog="Updated."))
            assert notes.json()["changelog"] == "Updated."
        with patch.object(game, "persist_instance_config_overrides", side_effect=OSError("Disk full")):
            with pytest.raises(OSError, match="Disk full"):
                client.post(f"{MODS}/publish", json=payload)
        assert not game.cfg.client_pack_curseforge_files
        assert game.cfg.client_pack_published_hash is None
        assert client.post(f"{MODS}/publish", json=payload).status_code == 200
        assert len(requests) == 1
        saved = game.instance_config_overrides
        assert saved["client_pack_curseforge_files"]
        assert game.has_mod_manager.get("normal.jar").cfg.platforms.curseforge == CurseForgeModMetadata(project_id=1, file_id=1)

    fresh, _ = _node_workspace(game)
    with (
        TestClient(fresh) as client, patch.object(config, "DIR_ZIPS", game.directory / "archives"),
        patch("apps._launcher_metadata.provider_session", side_effect=AssertionError("Unexpected request")),
    ):
        response = client.get(DOWNLOAD + "curseforge&mod_name=changed.jar").raise_for_status()
        with ZipFile(BytesIO(response.content)) as archive:
            manifest = decode_json(archive.read("manifest.json"))
            assert isinstance(manifest, dict)
            assert manifest["files"] == [{"projectID": 1, "fileID": 1, "required": True}]
            assert archive.read("overrides/mods/changed.jar") == CUSTOM
            assert archive.read("overrides/mods/private.jar") == b"private"
        (game.has_mod_manager.folder / "normal.jar").write_bytes(CUSTOM)
        assert client.get(DOWNLOAD + "curseforge").status_code == 409


@pytest.mark.parametrize("failure", ["no_key", "offline", "wrong_project", "missing_hash"])
def test_unverified_files_never_use_launcher_ids(game: Minecraft, failure: str) -> None:
    api, _ = _node_workspace(game)

    def respond(request: httpx2.Request) -> httpx2.Response:
        assert failure != "no_key"
        if failure == "offline":
            raise httpx2.ConnectError("Unavailable", request=request)
        return httpx2.Response(200, json={"data": [{
            "modId": 100 if failure == "wrong_project" else 1, "id": 1,
            "hashes": [] if failure == "missing_hash" else [{"algo": 1, "value": SHA1}],
        }]})

    with (
        TestClient(api) as client, patch.object(config, "DIR_ZIPS", game.directory / "archives"),
        patch("apps._launcher_metadata._curseforge_api_key", return_value=None if failure == "no_key" else "test"),
        patch("apps._launcher_metadata.provider_session", side_effect=mock_provider(respond)),
    ):
        assert client.post(f"{MODS}/publish", json=release(client)).status_code == 200
        with ZipFile(BytesIO(client.get(DOWNLOAD + "curseforge").raise_for_status().content)) as archive:
            assert json.loads(archive.read("manifest.json"))["files"] == []
            assert archive.read("overrides/mods/normal.jar") == PUBLIC
            assert "overrides/mods/changed.jar" not in archive.namelist()


@pytest.mark.parametrize("filename", ["normal.jar", "private.jar"])
def test_download_discards_archive_if_source_changes_during_fallback(game: Minecraft, filename: str) -> None:
    api, _ = _node_workspace(game)
    archives = game.directory / "archives"

    def replace_jar(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/data/normal.jar"
        (game.has_mod_manager.folder / filename).write_bytes(CUSTOM)
        return httpx2.Response(503)

    with (
        TestClient(api) as client, patch.object(config, "DIR_ZIPS", archives),
        patch("apps._launcher_metadata._curseforge_api_key", return_value=None),
        patch("apps.minecraft.pack_export.provider_session", side_effect=mock_provider(replace_jar)),
    ):
        client.post(f"{MODS}/publish", json=release(client)).raise_for_status()
        response = client.get(DOWNLOAD + "mrpack")
        assert response.status_code == 409
        assert not list(archives.glob("*.mrpack"))
