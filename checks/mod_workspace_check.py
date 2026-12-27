"""The same reviewed selection must reach the filesystem through the Mods API."""

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import Literal
from unittest.mock import AsyncMock, Mock, patch
from zipfile import ZipFile

import pytest
from aiohttp import BodyPartReader, web
from aiohttp.test_utils import TestServer as UploadServer
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from httpx2 import ASGITransport, AsyncClient

import config
from _security import Power_Level
from apps._app import App
from apps._config import App_Config
from apps._mod import Mod, Mod_Manager
from apps._mod_catalog import ModCatalog
from apps._mod_models import ModReference, ModType
from apps._mod_workspace import ModFeed
from apps._scs_truck_simulator import (
    ETS2_PROFILE,
    ScsServerPackageModSource,
    scs_server_config_path,
    scs_server_package_paths,
)
from checks.node_api_check import _build_app, _TestMod
from checks.workspace_shell_check import BASE, NODE, USER
from node_api.app_routes import register_app_routes
from node_api.app_state import ClientPackFilePreview
from node_api.client_pack import NodeClientPackService
from node_api.mod_routes import register_mod_routes
from node_api.mod_service import NodeModService
from node_api.mod_workspace import NodeModWorkspace
from node_auth import NodeApiScope
from web_api.browser import BrowserBodyLimitMiddleware
from web_api.mod_routes import create_mod_router
from web_api.save_routes import create_save_router
from web_dash.service import ModWebService

MODS = "/api/node/apps/minecraft_alpha/mods"


@pytest.fixture
def workspace(tmp_path: Path) -> tuple[FastAPI, Mod_Manager, Mock]:
    return local_workspace(tmp_path)


def local_workspace(tmp_path: Path, *, actor: Callable[[], int] = lambda: 42) -> tuple[FastAPI, Mod_Manager, Mock]:
    folder = tmp_path / "mods"
    folder.mkdir()
    for name in ("alpha.jar", "beta.jar", "gamma.jar"):
        (folder / name).write_bytes(b"original")
    cfg = App_Config(
        name="minecraft_alpha",
        instance_key="alpha",
        friendly_name="Alpha",
        directory=tmp_path,
        apps_dir=tmp_path,
        scope="minecraft",
        mods_dir=folder,
        join_host="127.0.0.1",
    )
    manager = Mod_Manager(cfg, mod_cls=_TestMod, db_path=tmp_path / "mods.jsonl")
    app = _build_app(manager, cfg=cfg)
    manager.bind_app(app)
    api, acl = _node_workspace(app, actor=actor)
    return api, manager, acl


def _node_workspace(app: App, *, actor: Callable[[], int] = lambda: 42) -> tuple[FastAPI, Mock]:
    acl = Mock(perm_check=AsyncMock())
    acl.level_of.return_value = Power_Level.sudo
    runtime = AsyncMock(return_value=None)
    service = NodeModService(
        node_name=lambda: "test",
        require_acl=lambda: acl,
        build_runtime_summary=runtime,
        invalidate_client_pack_content=Mock(),
        invalidate_mod_inventory=lambda name: service.invalidate_inventory(name),
    )
    packs = NodeClientPackService(
        node_name=lambda: "test",
        require_acl=lambda: acl,
        http_exception=HTTPException,
        invalidate_app_state=Mock(),
        invalidate_mod_inventory=service.invalidate_inventory,
    )
    app.set_instance_config_change_handler(lambda _: None)

    async def check_level(_context: object, level: Power_Level) -> None:
        if acl.level_of(actor()) < level:
            raise HTTPException(403, "Insufficient permissions.")

    auth = Mock(require_actor_level=check_level)
    auth.require_access.return_value.grant = None
    auth.require_access.return_value.web_user = USER
    auth.require_actor.return_value.require_actor_user_id.side_effect = actor
    api = FastAPI()
    register_app_routes(
        api, auth=auth, resolve_app=lambda _: app, mod_service=service,
        build_cached_runtime_summary=runtime, build_process_summary=Mock(), mutations=Mock(), realtime=Mock(),
        api_prefix="/api/node", http_exception=HTTPException, traffic_log=Mock(),
    )
    register_mod_routes(
        api,
        auth=auth,
        resolve_app=lambda _: app,
        workspace=NodeModWorkspace(service, packs),
        api_prefix="/api/node",
        traffic_log=Mock(),
    )
    return api, acl


def test_builtin_description_preserves_protection(workspace: tuple[FastAPI, Mod_Manager, Mock]) -> None:
    api, manager, acl = workspace
    with TestClient(api) as client, patch.object(_TestMod, "default_mod_type", return_value=ModType.BUILTIN):
        acl.level_of.return_value = Power_Level.admin
        catalogue = client.get(f"{MODS}/catalogue").json()["catalogue"]
        row = catalogue["mods"][0]
        assert row["mod_type"] == "builtin"
        assert "update_description" not in row["actions"]
        edit = dict(id=row["id"], revision=catalogue["revision"],
                    change=dict(action="update_description", description="  Built-in description  "))
        assert client.put(f"{MODS}/edit", json=edit).status_code == 403
        acl.level_of.return_value = Power_Level.sudo
        catalogue = client.get(f"{MODS}/catalogue").json()["catalogue"]
        edit["revision"] = catalogue["revision"]
        actions = catalogue["mods"][0]["actions"]
        assert "update_description" in actions and "update_properties" not in actions
        with (
            patch.object(manager, "reload_mods", side_effect=AssertionError("Unchanged catalogue was rebuilt")),
            patch.object(manager, "_write_mods", side_effect=AssertionError("Mod database was rewritten")),
        ):
            assert client.put(f"{MODS}/edit", json=edit).status_code == 200
        updated = client.get(f"{MODS}/catalogue").json()["catalogue"]["mods"][0]
        assert updated["description"] == "Built-in description"
        assert updated["mod_type"] == "builtin"
        assert (manager.folder / row["name"]).read_bytes() == b"original"


def test_pack_inclusion_follows_managed_mod_permissions(workspace: tuple[FastAPI, Mod_Manager, Mock]) -> None:
    api, _, acl = workspace
    with TestClient(api) as client, patch.object(_TestMod, "default_mod_type", return_value=ModType.YUKIBOT):
        acl.level_of.return_value = Power_Level.admin
        row = client.get(f"{MODS}/catalogue").json()["catalogue"]["mods"][0]
        assert row["mod_type"] == "yukibot" and not row["can_change_pack_inclusion"]
        acl.level_of.return_value = Power_Level.sudo
        assert client.get(f"{MODS}/catalogue").json()["catalogue"]["mods"][0]["can_change_pack_inclusion"]


def test_older_node_catalogue_defaults_to_restricted_inclusion(workspace: tuple[FastAPI, Mod_Manager, Mock]) -> None:
    api, _, _ = workspace
    with TestClient(api) as client:
        data = client.get(f"{MODS}/catalogue").json()
    for row in data["catalogue"]["mods"]:
        assert row.pop("can_change_pack_inclusion")
        row.pop("title_truncated")
    catalogue = ModFeed.model_validate(data).catalogue
    assert catalogue is not None
    assert all(not row.can_change_pack_inclusion and not row.title_truncated for row in catalogue.mods)


def test_failed_description_write_is_rolled_back(workspace: tuple[FastAPI, Mod_Manager, Mock]) -> None:
    api, manager, _ = workspace
    with TestClient(api) as client, patch.object(_TestMod, "default_mod_type", return_value=ModType.BUILTIN):
        catalogue = client.get(f"{MODS}/catalogue").json()["catalogue"]
        row = catalogue["mods"][0]
        edit = dict(id=row["id"], revision=catalogue["revision"],
                    change=dict(action="update_description", description="Unsaved"))
        with patch("apps._mod_metadata.atomic_write_bytes", side_effect=OSError("private path")):
            failure = client.put(f"{MODS}/edit", json=edit)
        assert failure.status_code == 500 and "private path" not in failure.text
        mod = manager.get(row["name"])
        assert mod.cfg.metadata_overrides.description is None
        assert client.get(f"{MODS}/catalogue").json()["catalogue"] == catalogue
        assert client.put(f"{MODS}/edit", json=edit).status_code == 200


def export_workspace(directory: Path) -> FastAPI:
    app = _build_app(None)
    app.cfg.apps_dir = directory
    app.scope = ETS2_PROFILE.scope
    app.mod_catalog = ModCatalog((ScsServerPackageModSource(directory, profile=ETS2_PROFILE),))
    return _node_workspace(app)[0]


def install_export(tmp_path: Path) -> Path:
    config_path = scs_server_config_path(tmp_path, profile=ETS2_PROFILE)
    config_path.parent.mkdir(parents=True)
    config_path.write_text("server_config : Server {\n mods_optioning: true\n}\n", encoding="utf-8")
    packages, _ = scs_server_package_paths(tmp_path, profile=ETS2_PROFILE)
    original = (Path(__file__).parent / "fixtures/scs/server_packages.sii").read_bytes()
    packages.write_bytes(original)
    return packages


def test_export_description_is_shared_and_reversible(tmp_path: Path) -> None:
    packages = install_export(tmp_path)
    original = packages.read_bytes()
    with TestClient(export_workspace(tmp_path)) as client:
        catalogue = client.get(f"{MODS}/catalogue").json()["catalogue"]
        row = catalogue["mods"][0]
        assert row["title_truncated"] and row["description"] is None
        assert row["actions"] == ["update_description"]
        edit = dict(id=row["id"], revision=catalogue["revision"],
                    change=dict(action="update_description", description="Workshop description"))
        invalid = {**edit, "change": {**edit["change"], "mod_type": "regular"}}
        assert client.put(f"{MODS}/edit", json=invalid).status_code == 422
        assert client.put(f"{MODS}/edit", json=edit).status_code == 200
        assert client.put(f"{MODS}/edit", json=edit).status_code == 412

    with TestClient(export_workspace(tmp_path)) as other:
        catalogue = other.get(f"{MODS}/catalogue").json()["catalogue"]
        updated = catalogue["mods"][0]
        assert updated["description"] == "Workshop description"
        assert updated["mod_pages"] == row["mod_pages"]
        edit["change"]["description"] = None
        edit["revision"] = catalogue["revision"]
        assert other.put(f"{MODS}/edit", json=edit).status_code == 200
        assert other.get(f"{MODS}/catalogue").json()["catalogue"]["mods"][0] == row
    assert packages.read_bytes() == original


def test_review_and_preflight(workspace: tuple[FastAPI, Mod_Manager, Mock]) -> None:
    api, manager, acl = workspace
    with TestClient(api) as client:
        response = client.get(f"{MODS}/catalogue")
        assert str(manager.folder) not in response.text
        catalogue = response.json()["catalogue"]
        revision = catalogue["revision"]
        assert client.get(f"{MODS}/catalogue", params={"known": revision}).json()["catalogue"] is None
        ids = [row["id"] for row in catalogue["mods"]]
        assert len(set(ids)) == 3
        assert all("disable" in row["actions"] for row in catalogue["mods"])
        payload = dict(action="disable", revision=revision, ids=ids)
        for invalid in ([], ids * 2, ["alpha.jar"]):
            assert client.post(f"{MODS}/batch", json={**payload, "ids": invalid}).status_code == 422
        unknown = ModReference.local("f" * 32).id
        assert client.post(f"{MODS}/batch", json={**payload, "ids": [*ids, unknown]}).status_code == 412
        (manager.folder / "gamma.jar").write_bytes(b"replaced")
        assert client.post(f"{MODS}/batch", json=payload).status_code == 412
        assert all(mod.cfg.enabled for mod in manager.index.values())
        acl.level_of.return_value = Power_Level.visitor
        visitor = client.get(f"{MODS}/catalogue").json()["catalogue"]
        assert visitor["upload_limits"] is None
        assert all("disable" not in row["actions"] for row in visitor["mods"])
        assert client.post(f"{MODS}/batch", json={**payload, "revision": visitor["revision"]}).status_code == 403


def test_batch_reports_independent_failures(workspace: tuple[FastAPI, Mod_Manager, Mock]) -> None:
    api, manager, _ = workspace
    original = manager.set_enabled
    with TestClient(api) as client:
        catalogue = client.get(f"{MODS}/catalogue").json()["catalogue"]
        ids = [row["id"] for row in catalogue["mods"]]
        change = AsyncMock(side_effect=[None, OSError("private path"), None])

        async def disable(mod: Mod, enabled: bool, *, override_coremod: bool, persist: bool) -> Mod:
            await change()
            return await original(mod, enabled, override_coremod=override_coremod, persist=persist)

        with (
            patch.object(manager, "set_enabled", disable),
            patch.object(manager, "save_mods", wraps=manager.save_mods) as save,
            patch.object(NodeModService, "invalidate_mod_content", autospec=True) as invalidate,
        ):
            response = client.post(
                f"{MODS}/batch", json=dict(action="disable", revision=catalogue["revision"], ids=ids)
            )
        save.assert_awaited_once()
        invalidate.assert_called_once()
        assert "private path" not in response.text
        outcomes = response.json()["results"]
        assert [item["id"] for item in outcomes] == ids
        assert [item["success"] for item in outcomes] == [True, False, True]
        assert sum(mod.cfg.enabled for mod in manager.index.values()) == 1
        assert client.get(f"{MODS}/catalogue").json()["progress"] is None


def test_stale_edit_cannot_overwrite_notes(workspace: tuple[FastAPI, Mod_Manager, Mock]) -> None:
    api, manager, _ = workspace
    with TestClient(api) as client:
        catalogue = client.get(f"{MODS}/catalogue").json()["catalogue"]
        row = catalogue["mods"][0]
        change = dict(action="update_notes", notes="reviewed")
        payload = dict(revision=catalogue["revision"], id=row["id"], change=change)
        missing = {**payload, "change": {"action": "update_notes"}}
        assert client.put(f"{MODS}/edit", json=missing).status_code == 422
        assert client.put(f"{MODS}/edit", json=payload).status_code == 200
        change["notes"] = "stale"
        assert client.put(f"{MODS}/edit", json=payload).status_code == 412
        assert manager.get(row["name"]).cfg.notes == "reviewed"


@pytest.mark.parametrize(("section", "scope"), [("mods", NodeApiScope.MODS_WRITE), ("saves", NodeApiScope.SAVES_WRITE)])
def test_portal_streams_only_authenticated_multipart_uploads(section: str, scope: NodeApiScope) -> None:
    service = ModWebService()
    api = FastAPI()
    api.add_middleware(BrowserBodyLimitMiddleware)
    api.include_router(create_mod_router(service))
    api.include_router(create_save_router(service))
    path = f"{BASE}/{section}/upload"
    response = {"message": "installed"} if section == "mods" else {
        "upload_id": "d" * 32, "revision": "a" * 64, "expires_at": "2026-10-01T10:00:00Z",
        "filenames": ["large.zip"], "suggested": {"kind": "files"}, "includes_save": True,
        "includes_terrain": False, "matching_terrain": False,
    }
    payload = b"x" * (3 * 1024 * 1024)
    node_started_reading = asyncio.Event()

    async def receive(request: web.Request) -> web.Response:
        assert "Cookie" not in request.headers
        assert request.headers["Authorization"] == "Bearer signed"
        reader = await request.multipart()
        part = await reader.next()
        assert isinstance(part, BodyPartReader) and part.name == "upload" and part.filename == "large.zip"
        received = 0
        while chunk := await part.read_chunk():
            node_started_reading.set()
            assert chunk == payload[received : received + len(chunk)]
            received += len(chunk)
        assert received == len(payload)
        return web.json_response(response)

    async def exercise() -> None:
        node = web.Application()
        node.router.add_post(f"/apps/example/{section}/upload", receive)
        async with (
            UploadServer(node) as upstream,
            AsyncClient(
                transport=ASGITransport(app=api),
                base_url="http://testserver",
            ) as client,
        ):
            upstream_node = replace(NODE, api_base_url=str(upstream.make_url("/")))
            access = AsyncMock(return_value=(USER, upstream_node))
            with (
                patch.object(service, "workspace_access", access),
                patch.object(service, "_remote_token", return_value="signed") as token,
            ):
                assert (await client.post(f"{BASE}/mods/batch", content=payload)).status_code == 413
                assert (await client.post(path, headers={"Origin": "https://evil.invalid"})).status_code == 403
                assert (await client.post(path, content=payload)).status_code == 415
                form = client.build_request(
                    "POST", path, files={"upload": ("large.zip", payload)}, headers={"cookie": "secret=value"}
                )

                async def upload() -> AsyncIterator[bytes]:
                    """Withhold the second half until the node receives the first bytes."""
                    body = await form.aread()
                    split = len(body) // 2
                    yield body[:split]
                    await asyncio.wait_for(node_started_reading.wait(), timeout=5)
                    yield body[split:]

                try:
                    result = await client.post(path, content=upload(), headers=form.headers)
                    assert result.json() == response
                    token.assert_called_once_with(node=upstream_node, app_name="example", scopes=(scope,), user=USER)
                    assert access.await_args is not None
                    assert access.await_args.kwargs["level"] == Power_Level.user
                finally:
                    await service._close_remote_http_client()

    asyncio.run(exercise())


def test_reuses_unchanged_local_catalogue_until_disk_changes(workspace: tuple[FastAPI, Mod_Manager, Mock]) -> None:
    api, manager, _ = workspace
    with (
        TestClient(api) as client,
        patch("node_api.mod_service._MOD_INVENTORY_CACHE_TTL_SECONDS", 0),
        patch.object(manager, "reload_mods", wraps=manager.reload_mods) as reload,
    ):
        revision = client.get(f"{MODS}/catalogue").json()["catalogue"]["revision"]
        for _ in range(3):
            assert client.get(f"{MODS}/catalogue", params={"known": revision}).json()["catalogue"] is None
        reload.assert_awaited_once()
        (manager.folder / "alpha.jar").write_bytes(b"modified")
        assert client.get(f"{MODS}/catalogue").json()["catalogue"]["revision"] != revision
        assert reload.await_count == 2


def test_catalogue_picks_up_files_added_during_provider_lookup(workspace: tuple[FastAPI, Mod_Manager, Mock]) -> None:
    api, manager, _ = workspace
    arrived = manager.folder / "late.jar"
    with TestClient(api) as client, patch("node_api.mod_service._MOD_INVENTORY_CACHE_TTL_SECONDS", 0):
        with patch.object(_TestMod, "sync_external_metadata_batch", side_effect=lambda _: arrived.write_bytes(b"late")):
            first = client.get(f"{MODS}/catalogue").json()["catalogue"]
        second = client.get(f"{MODS}/catalogue", params={"known": first["revision"]}).json()["catalogue"]
        assert arrived.name in {mod["name"] for mod in second["mods"]}


def test_archive_resume_is_scoped_to_reviewed_ids(workspace: tuple[FastAPI, Mod_Manager, Mock], tmp_path: Path) -> None:
    api, _, acl = workspace
    with TestClient(api) as client, patch.object(config, "DIR_ZIPS", tmp_path / "archives"):
        catalogue = client.get(f"{MODS}/catalogue").json()["catalogue"]
        first, second, _ = catalogue["mods"]
        payload = dict(revision=catalogue["revision"], ids=[first["id"]])
        url = f"{MODS}/archive"
        initial = client.post(url, json=payload)
        with ZipFile(BytesIO(initial.content)) as archive:
            assert archive.namelist() == [first["name"]]
        headers = {"Range": "bytes=10-", "If-Range": initial.headers["etag"]}
        resumed = client.post(url, json=payload, headers=headers)
        assert resumed.status_code == 206
        assert resumed.content == initial.content[10:]
        other = client.post(url, json={**payload, "ids": [second["id"]]}, headers=headers)
        assert other.status_code == 200
        with ZipFile(BytesIO(other.content)) as archive:
            assert archive.namelist() == [second["name"]]
        edit = {
            "revision": catalogue["revision"],
            "id": first["id"],
            "change": {
                "action": "update_properties", "mod_type": first["mod_type"],
                "download_block_reason": "other", "metadata_overrides": {},
            },
        }
        legacy = {**edit, "change": {**edit["change"], "download_block_reason": "server_only"}}
        assert client.put(f"{MODS}/edit", json=legacy).status_code == 409
        assert client.put(f"{MODS}/edit", json=edit).status_code == 200
        assert client.post(url, json=payload).status_code == 412
        with patch("node_api.downloads.NodeDownloadStore._owner", return_value="another user"):
            assert client.post(url, json=payload, headers=headers).status_code == 412
        assert client.post(url, json=payload, headers=headers).content == initial.content[10:]
        acl.level_of.return_value = Power_Level.guest
        assert client.post(url, json=payload, headers=headers).status_code == 403


def test_publication_is_an_explicit_reviewed_action(workspace: tuple[FastAPI, Mod_Manager, Mock]) -> None:
    api, manager, acl = workspace
    with TestClient(api) as client:
        catalogue = client.get(f"{MODS}/catalogue").json()["catalogue"]
        first = catalogue["mods"][0]
        revision = catalogue["revision"]
        assert client.get(f"{MODS}/download?publish_client_pack=true").status_code == 400
        config_update = {"revision": revision, "mods": {first["id"]: {"policy": "optional"}}}
        assert client.put(f"{MODS}/pack", json=config_update).json()["updated_count"] == 1
        assert manager.get(first["name"]).cfg.client_pack.default_selected
        publish = dict(revision=revision, changelog="Release.")
        assert client.post(f"{MODS}/publish", json=publish).status_code == 412
        updated = client.get(f"{MODS}/catalogue").json()["catalogue"]
        assert updated["published_version"] is None and updated["pack_dirty"]
        publish["revision"] = updated["revision"]
        version = client.post(f"{MODS}/publish", json=publish).json()["published_version"]
        published = client.get(f"{MODS}/catalogue").json()["catalogue"]
        assert version == published["published_version"] and not published["pack_dirty"]
        with patch.object(manager, "update_client_pack_configs") as write:
            for mods in ({}, config_update["mods"]):
                unchanged = client.put(f"{MODS}/pack", json={"revision": published["revision"], "mods": mods})
                assert unchanged.json()["updated_count"] == 0
            write.assert_not_called()
        assert client.get(f"{MODS}/catalogue").json()["catalogue"] == published
        acl.level_of.return_value = Power_Level.user
        assert client.post(f"{MODS}/publish", json=publish).status_code == 403


def test_pack_preview_and_publication_share_a_reviewed_revision(workspace: tuple[FastAPI, Mod_Manager, Mock]) -> None:
    api, manager, acl = workspace
    with TestClient(api) as client:
        revision = client.get(f"{MODS}/catalogue").json()["catalogue"]["revision"]
        preview = f"{MODS}/pack/preview"
        payload = {"revision": revision, "changelog": ""}
        with patch.object(_TestMod, "download_archive_path_rewrites") as rewrites:
            initial = client.post(preview, json=payload)
            rewrites.assert_not_called()
        assert initial.status_code == 200
        assert initial.json()["automation"] == "available"
        notes = initial.json()["changelog"]
        assert notes.startswith("Initial mods:") and "alpha.jar" in notes
        assert client.post(preview, json={**payload, "changelog": notes}).json() == initial.json()
        assert client.post(f"{MODS}/publish", json=payload).status_code == 200
        assert client.post(preview, json=payload).status_code == 412
        payload["revision"] = client.get(f"{MODS}/catalogue").json()["catalogue"]["revision"]
        assert client.post(preview, json=payload).json() == {"automation": "unchanged", "changelog": ""}
        rejected = client.post(f"{MODS}/publish", json=payload)
        assert rejected.status_code == 400
        assert rejected.json()["detail"] == "Client pack publication requires a changelog."
        lock = AsyncMock()
        lock.__aenter__.side_effect = lambda: (manager.folder / "late.jar").write_bytes(b"late arrival")
        with patch.object(NodeClientPackService, "_client_pack_lock", return_value=lock):
            assert client.post(preview, json=payload).status_code == 412
        acl.level_of.return_value = Power_Level.user
        assert client.post(preview, json=payload).status_code == 403


def test_failed_pack_save_restores_mod_file_and_review(
    workspace: tuple[FastAPI, Mod_Manager, Mock],
) -> None:
    api, manager, _ = workspace
    with TestClient(api) as client:
        catalogue = client.get(f"{MODS}/catalogue").json()["catalogue"]
        row = catalogue["mods"][0]
        original = manager.db_path.read_bytes()
        payload = {"revision": catalogue["revision"], "mods": {row["id"]: {"policy": "optional"}}}
        with (
            patch.object(App, "persist_instance_config_overrides", side_effect=OSError("write failed")),
            pytest.raises(OSError, match="write failed"),
        ):
            client.put(f"{MODS}/pack", json=payload)
        assert manager.db_path.read_bytes() == original
        assert manager.get(row["name"]).cfg.client_pack.policy.value == row["client_pack"]["policy"]
        assert client.get(f"{MODS}/catalogue").json()["catalogue"] == catalogue
        assert client.put(f"{MODS}/pack", json=payload).status_code == 200


@pytest.mark.parametrize("changed", ["optional", "alternative", "default", "group"])
def test_publication_covers_non_default_files_and_choice_settings(
    workspace: tuple[FastAPI, Mod_Manager, Mock], tmp_path: Path, changed: str,
) -> None:
    api, manager, _ = workspace
    with TestClient(api) as client, patch.object(config, "DIR_ZIPS", tmp_path / "archives"):
        def revision() -> str:
            return client.get(f"{MODS}/catalogue").json()["catalogue"]["revision"]

        def publish() -> str:
            response = client.post(f"{MODS}/publish", json={"revision": revision(), "changelog": "Release."})
            assert response.status_code == 200, response.text
            return response.json()["published_version"]

        catalogue = client.get(f"{MODS}/catalogue").json()["catalogue"]
        optional, first, second = catalogue["mods"]
        choice: dict[str, str | bool] = {"policy": "alternative", "choice_group": "renderer"}
        configs: dict[str, dict[str, str | bool]] = {
            optional["id"]: {"policy": "optional", "default_selected": False},
            first["id"]: {**choice, "default_choice": True},
            second["id"]: choice,
        }
        assert client.put(f"{MODS}/pack", json={"mods": configs, "revision": revision()}).status_code == 200
        version = publish()
        download = f"{MODS}/download?pack_purpose=client"
        with ZipFile(BytesIO(client.get(download).content)) as archive:
            assert archive.namelist() == [first["name"]]
        custom = f"{download}&mod_name={optional['name']}&mod_name={second['name']}"
        with ZipFile(BytesIO(client.get(custom).content)) as archive:
            assert set(archive.namelist()) == {optional["name"], second["name"]}

        if changed in ("optional", "alternative"):
            row = optional if changed == "optional" else second
            (manager.folder / row["name"]).write_bytes(b"new release")
        else:
            if changed == "default":
                configs[optional["id"]]["default_selected"] = True
            else:
                for row in (first, second):
                    configs[row["id"]] = {**configs[row["id"]], "choice_group": "graphics"}
            assert client.put(f"{MODS}/pack", json={"mods": configs, "revision": revision()}).status_code == 200
        assert client.get(download).status_code == 409
        assert client.get(custom).status_code == 409
        assert publish() != version
        assert client.get(custom).status_code == 200


def test_updated_overrides_require_review_before_publication(
    workspace: tuple[FastAPI, Mod_Manager, Mock], tmp_path: Path,
) -> None:
    api, _, _ = workspace
    overrides = tmp_path / ".yukibot" / "client-overrides"
    overrides.mkdir(parents=True)
    options = overrides / "options.txt"
    options.write_text("original")
    with TestClient(api) as client:
        catalogue = client.get(f"{MODS}/catalogue").json()["catalogue"]
        revision = catalogue["revision"]
        options.write_text("edited after review")
        result = client.post(f"{MODS}/publish", json={"revision": revision, "changelog": "Release."})
        assert result.status_code == 412
        current = client.get(f"{MODS}/catalogue", params={"known": revision}).json()["catalogue"]
        assert current["revision"] != revision
        assert current["published_version"] is None


@pytest.mark.parametrize("change", ["permissions", "metadata", "files"])
def test_publication_rechecks_changes_during_preflight(
    workspace: tuple[FastAPI, Mod_Manager, Mock], change: Literal["permissions", "metadata", "files"],
) -> None:
    api, manager, acl = workspace

    async def change_during_preflight(*, app: App, **_: object) -> None:
        if change == "permissions":
            acl.level_of.return_value = Power_Level.visitor
        elif change == "metadata":
            app.cfg.notes = "Changed release summary"
        else:
            (manager.folder / "unreviewed.jar").write_bytes(b"late arrival")

    with TestClient(api) as client:
        revision = client.get(f"{MODS}/catalogue").json()["catalogue"]["revision"]
        with patch.object(NodeClientPackService, "_preflight_curseforge_client_pack", side_effect=change_during_preflight):
            result = client.post(f"{MODS}/publish", json={"revision": revision, "changelog": "Interrupted."})
        assert result.status_code == 412
        updated = client.get(f"{MODS}/catalogue").json()["catalogue"]
        assert updated["published_version"] is None and updated["revision"] != revision


def test_visitor_mod_list_and_published_details() -> None:
    from checks.home_frontend_check import ENTRY
    from checks.mod_page_helpers import mod_entry, mod_list

    service = ModWebService()
    api = FastAPI()
    api.include_router(create_mod_router(service))
    inventory = mod_list(mods=(mod_entry(name="alpha.jar"), mod_entry(name="beta.jar", enabled=False)))

    entry = replace(
        ENTRY, name="example", client_pack_published_version="2026-07-03",
        client_pack_content_dirty=False,
        client_pack_file_previews=(
            ClientPackFilePreview(path="overrides/options.txt", display_name="options.txt", content_text="settings"),
        ),
    )
    with (
        TestClient(api) as client,
        patch.object(service, "workspace_access", return_value=(USER, NODE)),
        patch.object(service, "_remote_app_entry_async", return_value=entry) as load_entry,
        patch.object(service, "_remote_mod_list_async", return_value=inventory),
        patch.object(service, "_user_level", return_value=Power_Level.visitor),
    ):
        response = client.get(
            f"{BASE}/mods/list",
            params=dict(
                output_format="plaintext", include_version=False, include_filename=True,
                include_disabled=False, include_builtin=False, include_client=True,
            ),
        )
        assert response.status_code == 200
        assert "alpha.jar" in response.json() and "beta.jar" not in response.json()
        assert "[2026-07-03]" in response.json()
        details = client.get(f"{BASE}/mods/pack")
        assert details.status_code == 200 and details.json()["draft"] is None
        assert details.json()["file_previews"] == {"options.txt": "settings"}
        for unavailable in (
            replace(entry, client_pack_content_dirty=True),
            replace(entry, client_pack_published_version=None),
        ):
            load_entry.return_value = unavailable
            assert client.get(f"{BASE}/mods/pack").json()["file_previews"] == {}


def test_events_end_on_revoked_access() -> None:
    async def exercise() -> None:
        service = ModWebService()
        request = Mock(is_disconnected=AsyncMock(return_value=False))
        with (
            patch.object(service, "_user_level", return_value=Power_Level.user),
            patch.object(service, "workspace_access", side_effect=[(USER, NODE), HTTPException(403)]),
            patch.object(service, "_remote_json_async", return_value={"catalogue": None, "progress": None}) as fetch,
            patch("web_dash.app_mods.asyncio.sleep", new=AsyncMock()),
        ):
            events = [event async for event in service.mod_events(request, NODE, "example", USER, "a" * 64)]
            assert [event.splitlines()[0] for event in events] == ["event: snapshot", "event: forbidden"]
            fetch.assert_awaited_once()

    asyncio.run(exercise())


def test_display_name_collision_cannot_redirect_a_batch(workspace: tuple[FastAPI, Mod_Manager, Mock]) -> None:
    api, manager, _ = workspace
    with TestClient(api) as client:
        catalogue = client.get(f"{MODS}/catalogue").json()["catalogue"]
        alpha, beta, _ = catalogue["mods"]
        change = dict(
            action="update_properties",
            mod_type=beta["mod_type"],
            download_block_reason=None,
            metadata_overrides={"friendly_name": alpha["name"], "description": "custom"},
        )
        edit = dict(id=beta["id"], revision=catalogue["revision"], change=change)
        with patch("node_api.launcher_metadata.preview_launcher_metadata") as resolve:
            assert client.put(f"{MODS}/edit", json=edit).status_code == 200
            resolve.assert_not_called()
        updated = client.get(f"{MODS}/catalogue").json()["catalogue"]
        assert updated["mods"][1]["friendly"] == alpha["name"]
        assert updated["mods"][1]["description"] == "custom"
        batch = dict(action="disable", ids=[alpha["id"]], revision=updated["revision"])
        assert client.post(f"{MODS}/batch", json=batch).json()["results"][0]["success"]
        assert not manager.get(alpha["name"]).cfg.enabled
        assert manager.get(beta["name"]).cfg.enabled


def test_invalid_choice_group_prevents_every_file_change(workspace: tuple[FastAPI, Mod_Manager, Mock]) -> None:
    api, manager, _ = workspace
    with TestClient(api) as client:
        catalogue = client.get(f"{MODS}/catalogue").json()["catalogue"]
        free, first, second = (mod["id"] for mod in catalogue["mods"])
        choice = {"policy": "alternative", "choice_group": "renderer"}
        mods = {first: {**choice, "default_choice": True}, second: choice}
        saved = client.put(f"{MODS}/pack", json={"mods": mods, "revision": catalogue["revision"]})
        assert saved.status_code == 200
        revision = client.get(f"{MODS}/catalogue").json()["catalogue"]["revision"]
        for action in ("delete", "disable"):
            response = client.post(f"{MODS}/batch", json=dict(action=action, ids=[free, second], revision=revision))
            assert response.status_code == 409
            assert len(manager.index) == 3 and all(mod.cfg.enabled for mod in manager.index.values())


@pytest.mark.parametrize("cancel", [False, True])
def test_batch_keeps_lock_through_pending_mutations(
    workspace: tuple[FastAPI, Mod_Manager, Mock], cancel: bool,
) -> None:
    api, manager, _ = workspace
    original = manager.set_enabled

    async def exercise() -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        async def pause(mod: Mod, enabled: bool, *, override_coremod: bool, persist: bool) -> Mod:
            started.set()
            await release.wait()
            return await original(mod, enabled, override_coremod=override_coremod, persist=persist)

        async with (
            asyncio.timeout(5),
            AsyncClient(transport=ASGITransport(app=api), base_url="http://testserver") as client,
        ):
            catalogue = (await client.get(f"{MODS}/catalogue")).json()["catalogue"]
            payload = dict(
                action="disable", revision=catalogue["revision"], ids=[row["id"] for row in catalogue["mods"]]
            )
            with patch.object(manager, "set_enabled", pause):
                running = asyncio.create_task(client.post(f"{MODS}/batch", json=payload))
                try:
                    await started.wait()
                    feed = (await client.get(f"{MODS}/catalogue")).json()
                    assert feed == {"catalogue": None, "progress": {
                        "action": "disable", "completed": 0, "total": 3, "current_name": catalogue["mods"][0]["friendly"],
                    }}
                    if cancel:
                        running.cancel()
                        await asyncio.sleep(0)
                        assert not running.done()
                finally:
                    release.set()
                if cancel:
                    with pytest.raises(asyncio.CancelledError):
                        await running
                    assert sum(not mod.cfg.enabled for mod in manager.index.values()) == 1
                    assert manager.db_path.read_bytes().count(b'"enabled":false') == 1
                else:
                    result = await running
                    assert all(row["success"] for row in result.json()["results"])
            assert (await client.post(f"{MODS}/batch", json=payload)).status_code == 412

    asyncio.run(exercise())


def test_download_roles_are_checked_before_build_and_resume(
    workspace: tuple[FastAPI, Mod_Manager, Mock], tmp_path: Path,
) -> None:
    api, manager, acl = workspace
    with TestClient(api) as client, patch.object(config, "DIR_ZIPS", tmp_path / "downloads"):
        acl.level_of.return_value = Power_Level.visitor
        assert client.get(f"{MODS}/alpha.jar/download").content == b"original"
        assert client.get(f"{MODS}/missing.jar/download").status_code == 404
        catalogue = client.get(f"{MODS}/catalogue").json()["catalogue"]
        assert all("download" in entry["actions"] for entry in catalogue["mods"])
        assert client.get(f"{MODS}/download?pack_purpose=client").status_code == 409
        acl.level_of.return_value = Power_Level.sudo
        published = client.post(f"{MODS}/publish", json={
            "revision": client.get(f"{MODS}/catalogue").json()["catalogue"]["revision"], "changelog": "Test release",
        })
        assert published.status_code == 200
        acl.level_of.return_value = Power_Level.visitor
        assert client.get(f"{MODS}/download?pack_purpose=client").status_code == 200
        for purpose in ("server", "admin"):
            archive = f"{MODS}/download?pack_purpose={purpose}"
            acl.level_of.return_value = Power_Level.sudo
            response = client.get(archive)
            assert response.status_code == 200
            for level in (Power_Level.visitor, Power_Level.user, Power_Level.admin):
                acl.level_of.return_value = level
                with patch.object(manager, "reload_mods") as reload:
                    assert client.get(archive).status_code == 403
                    headers = {"Range": "bytes=5-", "If-Range": response.headers["etag"]}
                    assert client.get(archive, headers=headers).status_code == 403
                    reload.assert_not_awaited()
