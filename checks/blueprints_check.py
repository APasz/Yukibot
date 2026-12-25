"""Shared Satisfactory storage and the authenticated blueprint API."""

import asyncio
import json
import os
import socket
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from threading import Barrier
from unittest.mock import DEFAULT, AsyncMock, Mock, patch

import pytest
import uvicorn
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from _file import InsufficientDiskSpaceError
from _security import Power_Level
from apps._app import App
from apps._blueprint_files import BlueprintUploadPair
from apps._blueprint_models import NodeBlueprintList, NodeBlueprintMutationResult
from apps.satisfactory import SatisfactoryPlayers, SatisfactoryServerState
from apps.satisfactory.blueprints import BlueprintStorage
from checks.storage_helpers import blueprint_game, legacy_blueprint_owners, workspace
from checks.workspace_shell_check import BASE, NODE, USER
from node_api.request_auth import NodeRequestContext
from node_auth import NodeApiScope
from web_api.blueprint_routes import create_blueprint_router
from web_api.browser import MAX_BROWSER_JSON_BYTES, BrowserBodyLimitMiddleware
from web_dash.service import ModWebService

_NODE = "/api/node/apps/example/blueprints"
_PORTAL = f"{BASE}/blueprints"
_PAIR = BlueprintUploadPair("Factory.sbp", "Factory.sbpcfg")


def store(root: Path) -> BlueprintStorage:
    return blueprint_game(root).blueprints


def upload(storage: BlueprintStorage, actor: int = USER.discord_id) -> None:
    storage.upload(_PAIR, BytesIO(b"module"), BytesIO(b"config"), actor_user_id=actor)


def test_app_prepares_links_at_setup_and_on_session_changes(tmp_path: Path) -> None:
    game = blueprint_game(tmp_path)
    setting = Mock(value="Configured")
    game._settings = Mock(get_setting=Mock(return_value=setting))
    game._players = SatisfactoryPlayers(game)
    active = SatisfactoryServerState(active_session_name="Running", auto_load_session_name="Next")

    async def exercise() -> None:
        with patch.object(App, "post_init", AsyncMock()), patch.object(
            game.blueprints, "prepare", wraps=game.blueprints.prepare,
        ) as prepare:
            await game.post_init()
            prepare.side_effect = [OSError("temporary failure"), DEFAULT, DEFAULT]
            await game._players.set_state(active)
            await game._players.set_state(active)
            await game._players.set_state(active)
            assert prepare.call_count == 3
            setting.value = "Shared"
            await game._players.set_state(active)
            assert prepare.call_count == 4

    with patch.object(game, "cfg", create=True) as cfg:
        asyncio.run(exercise())
        assert cfg.provider_alt_text == "Running"
    for name in ("Configured", "Running", "Next", "Shared"):
        assert (game.blueprints.mount / name).resolve() == game.blueprints.shared


def test_single_pass_read_keeps_new_session_directories_intact(tmp_path: Path) -> None:
    storage = BlueprintStorage(tmp_path / "blueprints", logs=tmp_path)
    with pytest.raises(RuntimeError):
        storage.catalogue()
    assert not storage.root.exists() and not storage.mount.exists()
    storage.prepare()
    for i in range(40):
        for ext in ("SBP", "sbpCFG"):
            (storage.shared / f"{i}.{ext}").touch()
    (storage.shared / "Orphan.sbpcfg").touch()
    session = storage.mount / "New Session"
    session.mkdir()
    (session / "New.sbp").touch()
    before = storage.index.stat().st_mtime_ns
    original = Path.iterdir
    scans = 0

    def count(path: Path) -> Iterator[Path]:
        nonlocal scans
        if path == storage.shared:
            scans += 1
        return original(path)

    with patch.object(Path, "iterdir", count):
        entries = storage.catalogue()
    assert scans == 1 and len(entries) == 40
    assert all(row.config_file and row.config_file.label == f"{Path(row.label).stem}.sbpCFG" for row in entries)
    assert not session.is_symlink() and (session / "New.sbp").exists()
    assert storage.index.stat().st_mtime_ns == before
    storage.prepare()
    assert session.is_symlink() and len(storage.catalogue()) == 41


def test_migration_retries_after_index_failure_and_imports_both_layouts(tmp_path: Path) -> None:
    shared = tmp_path / "blueprints-shared/Shared"
    legacy = tmp_path / "blueprints/Session"
    for folder in (shared, legacy):
        folder.mkdir(parents=True)
        (folder / "Factory.sbp").write_bytes(b"same")
    (legacy / "Factory.sbpcfg").write_bytes(b"config")
    legacy_blueprint_owners(tmp_path, "alpha", {"Session/Factory.sbp": 1, "Session/Factory.sbpcfg": 2})
    legacy_blueprint_owners(tmp_path, "beta", {"Shared/Factory.sbp": 1, "Shared/Gone.sbp": 3})
    storage = BlueprintStorage(legacy.parent, logs=tmp_path / "logs")
    with patch.object(storage, "_save", side_effect=OSError("disk full")), pytest.raises(OSError):
        storage.prepare()
    assert not legacy.is_symlink() and not storage.index.exists()
    assert sorted(file.name for file in legacy.iterdir()) == ["Factory.sbp", "Factory.sbpcfg"]
    storage.prepare()
    row, = storage.catalogue()
    assert row.uploaded_by_user_id == 1 and row.config_file and row.config_file.uploaded_by_user_id == 2
    assert legacy.resolve() == shared
    with pytest.raises(PermissionError):
        storage.delete("Shared/Factory.sbp", actor_user_id=1, actor_is_sudo=False)
    storage.delete("Session/Factory.sbpcfg", actor_user_id=2, actor_is_sudo=False)
    storage.delete("Shared/Factory.sbp", actor_user_id=1, actor_is_sudo=False)
    (shared / "Factory.sbp").touch()
    assert store(tmp_path).catalogue()[0].uploaded_by_user_id is None


def test_migration_rejects_content_conflicts_before_moving_anything(tmp_path: Path) -> None:
    for session in ("First", "Second"):
        folder = tmp_path / "blueprints" / session
        folder.mkdir(parents=True)
        (folder / "Duplicate.sbp").write_text(session)
    with pytest.raises(FileExistsError):
        store(tmp_path)
    assert len(list(tmp_path.glob("blueprints/*/Duplicate.sbp"))) == 2
    assert not list((tmp_path / "blueprints-shared/Shared").iterdir())


def test_migration_recovers_session_if_link_publication_is_interrupted(tmp_path: Path) -> None:
    storage = store(tmp_path)
    session = storage.mount / "Legacy"
    session.mkdir()
    (session / "Factory.sbp").write_bytes(b"original")
    with patch.object(Path, "rename", side_effect=OSError("interrupted")), pytest.raises(OSError):
        storage.prepare()
    restarted = store(tmp_path)
    assert session.resolve() == restarted.shared
    assert (session / "Factory.sbp").read_bytes() == b"original"


def test_missing_index_cannot_reimport_stale_owners(tmp_path: Path) -> None:
    shared = tmp_path / "blueprints-shared/Shared"
    shared.mkdir(parents=True)
    (shared / "Factory.sbp").touch()
    legacy_blueprint_owners(tmp_path, "old", {"Shared/Factory.sbp": 1})
    storage = store(tmp_path)
    storage.delete("Shared/Factory.sbp", actor_user_id=1, actor_is_sudo=False)
    upload(storage, actor=2)
    storage.index.unlink()
    with pytest.raises(RuntimeError, match="Missing blueprint ownership index"):
        store(tmp_path)
    assert not storage.index.exists()
    assert (shared / "Factory.sbp").read_bytes() == b"module"


@pytest.mark.parametrize("replace_file", [False, True])
@pytest.mark.parametrize("name", ["Factory.sbp", "Factory.sbpcfg"])
def test_external_changes_do_not_inherit_delete_access(tmp_path: Path, name: str, replace_file: bool) -> None:
    storage = store(tmp_path)
    upload(storage)
    target = storage.shared / name
    before = target.stat()
    if replace_file:
        replacement = tmp_path / name
        replacement.write_bytes(target.read_bytes())
        os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
        replacement.replace(target)
    else:
        target.write_bytes(b"x" * before.st_size)
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
    restarted = store(tmp_path)
    row, = restarted.catalogue()
    selected = row if row.label == name else row.config_file
    assert selected and selected.uploaded_by_user_id is None and not selected.ownership_conflict
    assert not row.can_delete(USER.discord_id, sudo=False)
    with pytest.raises(PermissionError):
        restarted.delete(row.id, actor_user_id=USER.discord_id, actor_is_sudo=False)
    assert target.is_file()
    restarted.delete(row.id, actor_user_id=USER.discord_id, actor_is_sudo=True)
    assert not restarted.catalogue()


def test_replacement_during_delete_restores_both_files(tmp_path: Path) -> None:
    storage = store(tmp_path)
    upload(storage)
    rename = Path.rename
    replacement = tmp_path / "Factory.sbpcfg"
    replacement.write_bytes(b"new config")

    def change_config(source: Path, destination: Path) -> Path:
        if source.name == replacement.name:
            replacement.replace(source)
        return rename(source, destination)

    with patch.object(Path, "rename", change_config), pytest.raises(PermissionError):
        storage.delete("Shared/Factory.sbp", actor_user_id=USER.discord_id, actor_is_sudo=False)
    assert (storage.shared / "Factory.sbp").read_bytes() == b"module"
    assert (storage.shared / "Factory.sbpcfg").read_bytes() == b"new config"


@pytest.mark.parametrize("deleting", [True, False])
def test_interruption_after_replacement_respects_commit(tmp_path: Path, deleting: bool) -> None:
    storage = store(tmp_path)
    if deleting:
        upload(storage)
    replace_file = Path.replace

    def interrupt(source: Path, target: Path) -> Path:
        replaced = replace_file(source, target)
        if target == storage.index:
            raise KeyboardInterrupt
        return replaced

    with patch.object(Path, "replace", interrupt), pytest.raises(KeyboardInterrupt):
        if deleting:
            storage.delete("Shared/Factory.sbp", actor_user_id=USER.discord_id, actor_is_sudo=False)
        else:
            upload(storage)
    restarted = store(tmp_path)
    expected = set() if deleting else {"Factory.sbp", "Factory.sbpcfg"}
    assert {file.name for file in restarted.shared.iterdir()} == set(restarted._load().owners) == expected


@pytest.mark.parametrize("target", ["Factory.sbp", "Factory.sbpcfg"])
def test_delete_rolls_back_pair_and_index_on_write_failure(tmp_path: Path, target: str) -> None:
    storage = store(tmp_path)
    upload(storage)
    before = storage.index.read_bytes()
    with patch.object(storage, "_save", side_effect=OSError("disk full")), pytest.raises(OSError):
        storage.delete(f"Shared/{target}", actor_user_id=USER.discord_id, actor_is_sudo=False)
    assert storage.index.read_bytes() == before
    assert (storage.shared / "Factory.sbp").read_bytes() == b"module"
    assert (storage.shared / "Factory.sbpcfg").read_bytes() == b"config"
    assert storage.catalogue()[0].can_delete(USER.discord_id, sudo=False)
    assert not list(storage.root.glob(".yukibot-*"))


def test_corrupt_commit_marker_cannot_roll_back_committed_upload(tmp_path: Path) -> None:
    storage = store(tmp_path)
    with patch.object(storage, "_finish", side_effect=SystemExit), pytest.raises(SystemExit):
        upload(storage)
    original = storage.index.read_bytes()
    record = json.loads(original)
    record["committed"] = "invalid"
    storage.index.write_text(json.dumps(record))
    with pytest.raises(ValidationError):
        store(tmp_path)
    assert (storage.shared / "Factory.sbp").read_bytes() == b"module"
    assert (storage.shared / "Factory.sbpcfg").read_bytes() == b"config"
    storage.index.write_bytes(original)
    assert store(tmp_path).catalogue()[0].can_delete(USER.discord_id, sudo=False)


@pytest.mark.parametrize("deleting", [True, False])
@pytest.mark.parametrize("committed", [True, False])
def test_restart_reconciles_staging_with_committed_index(tmp_path: Path, deleting: bool, committed: bool) -> None:
    storage = store(tmp_path)
    if deleting:
        upload(storage)
    save = storage._save if committed else Mock(side_effect=OSError("write failed"))
    with (
        patch.object(storage, "_save", save),
        patch.object(storage, "_finish", side_effect=SystemExit("interrupted")),
        pytest.raises(SystemExit),
    ):
        if deleting:
            storage.delete("Shared/Factory.sbp", actor_user_id=USER.discord_id, actor_is_sudo=False)
        else:
            upload(storage)
    recovered = store(tmp_path)
    recovered.prepare()
    expected = {"Factory.sbp", "Factory.sbpcfg"} if deleting != committed else set()
    assert {path.name for path in recovered.shared.iterdir()} == set(recovered._load().owners) == expected
    assert not list(storage.root.glob(".yukibot-*"))


def test_instances_share_ownership_and_serialize_competing_uploads(tmp_path: Path) -> None:
    instances = (store(tmp_path), store(tmp_path))
    barrier = Barrier(len(instances))

    def compete(actor: int) -> int | None:
        barrier.wait(timeout=5)
        try:
            upload(instances[actor - 1], actor)
        except FileExistsError:
            return None
        return actor

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(compete, (1, 2)))
    assert results.count(None) == 1
    winner = next(actor for actor in results if actor is not None)
    for instance in instances:
        row, = instance.catalogue()
        assert row.uploaded_by_user_id == winner and row.config_file and row.config_file.uploaded_by_user_id == winner
    instances[2 - winner].delete("Shared/Factory.sbp", actor_user_id=winner, actor_is_sudo=False)
    assert not instances[0].catalogue()


def test_ownership_conflict_is_visible_and_sudo_only(tmp_path: Path) -> None:
    shared = tmp_path / "blueprints-shared/Shared"
    shared.mkdir(parents=True)
    (shared / "Factory.sbp").touch()
    (shared / "Factory.sbpcfg").touch()
    legacy_blueprint_owners(tmp_path, "alpha", {"Shared/Factory.sbp": USER.discord_id, "Shared/Factory.sbpcfg": 1})
    legacy_blueprint_owners(tmp_path, "beta", {"Session/Factory.sbpcfg": USER.discord_id})
    app = blueprint_game(tmp_path)
    with workspace(app) as (client, _, acl, _):
        acl.level_of.return_value = Power_Level.user
        row, = NodeBlueprintList.model_validate(client.get(_NODE).raise_for_status().json()).blueprints
        assert not row.ownership_conflict and not row.can_delete
        config = row.config_file
        assert config and config.ownership_conflict and not config.can_delete and config.uploaded_by_display_name is None
        for file in (row, config):
            assert client.delete(f"{_NODE}/{file.id}").status_code == 403
        acl.level_of.return_value = Power_Level.sudo
        assert client.get(_NODE).json()["blueprints"][0]["can_delete"]
        assert client.delete(f"{_NODE}/{config.id}").is_success
        acl.level_of.return_value = Power_Level.user
        assert client.delete(f"{_NODE}/{row.id}").is_success


def test_corrupt_ownership_never_overwrites_or_exposes_the_index(tmp_path: Path) -> None:
    app = blueprint_game(tmp_path)
    upload(app.blueprints)
    app.blueprints.index.write_text("private garbage")
    with workspace(app) as (client, *_):
        for response in (
            client.get(_NODE), client.delete(f"{_NODE}/Shared/Factory.sbp"),
            client.post(f"{_NODE}/upload", files={"upload": ("Other.sbp", b"data")}),
        ):
            assert response.status_code == 503
            assert "private garbage" not in response.text and str(tmp_path) not in response.text
    assert app.blueprints.index.read_text() == "private garbage"
    with pytest.raises(ValidationError):
        app.blueprints.prepare()


def test_file_links_cannot_redirect_mutations(tmp_path: Path) -> None:
    storage = store(tmp_path)
    target = tmp_path / "external.sbp"
    target.write_bytes(b"external")
    (storage.shared / "Factory.sbp").symlink_to(target)
    with pytest.raises(RuntimeError):
        storage.delete("Shared/Factory.sbp", actor_user_id=1, actor_is_sudo=True)
    with pytest.raises(RuntimeError):
        upload(storage)
    assert target.read_bytes() == b"external"


def test_node_authorises_first_and_applies_the_selected_files(tmp_path: Path) -> None:
    app = blueprint_game(tmp_path)
    with workspace(app) as (client, _, acl, access), patch("apps.satisfactory.node_api.audit_log") as audit:
        acl.level_of.return_value = Power_Level.visitor
        assert client.get(_NODE).status_code == 403
        assert client.post(f"{_NODE}/upload", content=b"invalid").status_code == 403
        assert client.delete(f"{_NODE}/Shared/F.sbp").status_code == 403
        acl.level_of.return_value = Power_Level.user
        assert client.get(_NODE).headers["cache-control"] == "no-store"
        assert access.call_args.kwargs["scopes"] == (NodeApiScope.BLUEPRINTS_READ,)
        pair = [("upload", ("Factory.sbpcfg", b"config")), ("upload", ("Factory.sbp", b"module"))]
        response = client.post(f"{_NODE}/upload", files=pair)
        assert access.call_args.kwargs["scopes"] == (NodeApiScope.BLUEPRINTS_WRITE,)
        row = NodeBlueprintMutationResult.model_validate(response.raise_for_status().json()).blueprint
        assert row.can_delete and row.config_file and row.config_file.can_delete
        for _, (name, content) in pair:
            assert (app.blueprints.shared / name).read_bytes() == content
        assert client.post(f"{_NODE}/upload", files=pair).status_code == 409
        access.return_value = NodeRequestContext(grant=Mock(subject="user"), actor_user_id=99)
        assert client.delete(f"{_NODE}/{row.id}").status_code == 403
        assert access.call_args.kwargs["scopes"] == (NodeApiScope.BLUEPRINTS_WRITE,)
        acl.level_of.return_value = Power_Level.sudo
        result = client.delete(f"{_NODE}/{row.config_file.id}").raise_for_status()
        assert result.json()["blueprint"]["config_file"] is None
        assert client.delete(f"{_NODE}/{row.id}").is_success
        assert client.delete(f"{_NODE}/{row.id}").status_code == 404
        assert client.post(f"{_NODE}/upload", files=[pair[1]], data={"session_name": "Legacy"}).is_success
        assert (app.blueprints.mount / "Legacy").is_symlink()
        assert [(call.args[0], call.kwargs["blueprint_id"]) for call in audit.call_args_list] == [
            ("blueprint.file_uploaded", row.id),
            ("blueprint.file_deleted", row.config_file.id),
            ("blueprint.file_deleted", row.id),
            ("blueprint.file_uploaded", row.id),
        ]


def test_no_disk_space_rejects_the_entire_pair(tmp_path: Path) -> None:
    app = blueprint_game(tmp_path)
    with workspace(app) as (client, *_), patch(
        "apps.satisfactory.blueprints.require_free_disk_space", side_effect=InsufficientDiskSpaceError("disk full"),
    ) as space:
        files = [("upload", ("F.sbp", b"module")), ("upload", ("F.sbpcfg", b"config"))]
        assert client.post(f"{_NODE}/upload", files=files).status_code == 507
        space.assert_called_once_with(app.blueprints.shared, 12)
        assert not app.list_blueprint_files() and not app.blueprints._load().owners


def test_node_limits_multipart_and_rejects_invalid_pairs(tmp_path: Path) -> None:
    app = blueprint_game(tmp_path)
    with workspace(app) as (client, *_):
        assert client.post(f"{_NODE}/upload", content=b"invalid").status_code == 415
        for names in [
            ("F.sbpcfg",), ("F.sbp", "X.sbpcfg"), ("F.sbp", "F.sbp"), ("F.sbp", "F.sbpcfg", "X.sbp"),
            ("../F.sbp",), (" F.sbp",), ("F .sbp",), ("F.zip",),
        ]:
            files = [("upload", (name, b"content")) for name in names]
            assert client.post(f"{_NODE}/upload", files=files).status_code == 400
        assert client.post(f"{_NODE}/upload", files={"wrong": ("F.sbp", b"content")}).status_code == 422
        assert client.post(f"{_NODE}/upload", files={"upload": ("F.sbp", b"x" * 3000)}).status_code == 413
        assert not app.list_blueprint_files()


def test_node_checks_temporary_space_before_receiving_blueprints_and_releases_slot(tmp_path: Path) -> None:
    app = blueprint_game(tmp_path)
    files = {"upload": ("F.sbp", b"module")}
    with workspace(app) as (client, *_):
        with patch("node_api.upload.require_free_disk_space", side_effect=InsufficientDiskSpaceError("disk full")):
            assert client.post(f"{_NODE}/upload", files=files).status_code == 507
        assert not app.list_blueprint_files()
        assert client.post(f"{_NODE}/upload", files=files).is_success


def test_portal_streams_pairs_and_preserves_scopes_and_errors(tmp_path: Path) -> None:
    game = blueprint_game(tmp_path)
    backend = ModWebService()
    api = FastAPI()
    api.add_middleware(BrowserBodyLimitMiddleware)
    api.include_router(create_blueprint_router(backend))
    module = b"x" * (MAX_BROWSER_JSON_BYTES + 1)
    files = [("upload", ("A #1.sbpcfg", b"config")), ("upload", ("A #1.sbp", module))]

    async def exercise(node: FastAPI, sock: socket.socket) -> None:
        link = replace(NODE, api_base_url=f"http://127.0.0.1:{sock.getsockname()[1]}/api/node")
        server = uvicorn.Server(uvicorn.Config(node, log_level="error", lifespan="off"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if task.done():
                        task.result()
                        raise RuntimeError("Node test server did not start.")
                    await asyncio.sleep(0.01)
            async with AsyncClient(transport=ASGITransport(app=api), base_url="http://testserver") as client:
                with (
                    patch.object(backend, "workspace_access", AsyncMock(return_value=(USER, link))) as access,
                    patch.object(backend, "_remote_token", return_value="signed") as token,
                ):
                    payload = {"id": "Shared/A #1.sbp"}
                    for action in ("upload", "delete"):
                        denied = await client.post(f"{_PORTAL}/{action}", json=payload, headers={"Origin": "https://other.invalid"})
                        assert denied.status_code == 403
                    assert (await client.post(f"{_PORTAL}/delete", json={"id": "../A.sbp"})).status_code == 422
                    assert (await client.post(f"{_PORTAL}/upload", content=b"invalid")).status_code == 415
                    token.assert_not_called()
                    result = await client.post(f"{_PORTAL}/upload", files=files)
                    token.assert_called_once_with(node=link, app_name="example", scopes=(NodeApiScope.BLUEPRINTS_WRITE,), user=USER)
                    row = NodeBlueprintMutationResult.model_validate(result.raise_for_status().json()).blueprint
                    assert row.id == payload["id"] and row.config_file and row.config_file.size_bytes == 6
                    assert (game.blueprints.shared / row.label).read_bytes() == module
                    assert (await client.post(f"{_PORTAL}/upload", files=files)).status_code == 409
                    listing = await client.get(_PORTAL)
                    assert listing.headers["cache-control"] == "no-store"
                    assert NodeBlueprintList.model_validate(listing.raise_for_status().json()).blueprints == (row,)
                    assert token.call_args.kwargs["scopes"] == (NodeApiScope.BLUEPRINTS_READ,)
                    assert (await client.post(f"{_PORTAL}/delete", json=payload)).is_success
                    assert token.call_args.kwargs["scopes"] == (NodeApiScope.BLUEPRINTS_WRITE,)
                    assert (await client.post(f"{_PORTAL}/delete", json=payload)).status_code == 404
                    assert not game.list_blueprint_files()
                    index = game.blueprints.index
                    saved = index.read_bytes()
                    index.write_text("invalid")
                    assert (await client.get(_PORTAL)).status_code == 503
                    index.write_bytes(saved)
                    assert (await client.get(_PORTAL)).is_success
                    source = tmp_path / "工場 #2 (100%).sbp"
                    source.write_bytes(module)
                    legacy = await backend._remote_blueprint_upload_async(
                        link, "example", "Shared", ((source.name, source),), USER,
                    )
                    assert legacy.blueprint.label == source.name
                    assert (game.blueprints.shared / source.name).read_bytes() == module
                    assert (await client.post(f"{_PORTAL}/delete", json={"id": legacy.blueprint.id})).is_success
                    assert all(call.kwargs["level"] == Power_Level.user for call in access.await_args_list)
                    access.side_effect = HTTPException(403)
                    assert (await client.get(_PORTAL)).status_code == 403
        finally:
            await backend._close_remote_http_client()
            server.should_exit = True
            await task

    with workspace(game, max_bytes=2 * len(module)) as (node, *_), socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        assert isinstance(node.app, FastAPI)
        asyncio.run(exercise(node.app, sock))
