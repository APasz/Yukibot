"""Exercise reviewed Saves requests with real game storage and Settings."""

import asyncio
import errno
import json
import os
import shutil
from collections.abc import Generator
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from threading import Lock
from unittest.mock import AsyncMock, Mock, patch
from zipfile import ZipFile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx2 import Response

import config
from _manager import App_Manager
from _security import Power_Level
from apps._app import App
from apps._save_files import AppSaveRoot, AppSaveRootMode, list_app_save_files
from apps._save_models import SaveAction, SaveCatalogue, SaveKind, SavePreview, TerrainImport, WorldImport
from apps._save_transactions import SaveChangedError, SaveRecoveryError, commit_saves, save_state
from apps._settings import SettingsConflictError, Settings_Manager
from apps.ets import ETS
from apps.factorio import Factorio
from apps.minecraft import Minecraft, Minecraft_Settings
from apps.satisfactory import Satisfactory, SatisfactorySessionEnumerationSnapshot
from apps.sevendays import SevenDays, SevenDays_Settings
from apps.sevendays.profiles import PROFILE_SAVE_MAPPING_NAME
from checks.satisfactory_check import _FakeBridge
from checks.settings_check import (
    _factorio_settings_with_instance_config, _sevendays_settings_manager, _write_sevendays_xml_files,
)
from checks.storage_helpers import game, minecraft_config, workspace
from checks.workspace_shell_check import BASE, NODE, USER
from node_api.request_auth import NodeRequestContext
from node_auth import NodeApiScope
from web_api.save_routes import create_save_router
from web_dash.service import ModWebService

SAVES = "/api/node/apps/example/saves"


def _save_settings(app: Factorio | Minecraft, *, factorio_save: str | None = None) -> Settings_Manager:
    """Initialise the config and settings omitted by the lightweight game fixture."""
    if isinstance(app, Factorio):
        settings, cfg, _ = _factorio_settings_with_instance_config(app.directory)
        if factorio_save is not None:
            cfg.factorio_save_file = factorio_save
            cfg.factorio_create_fresh_world = False
    else:
        assert factorio_save is None
        cfg = minecraft_config(app.directory)
        settings = Minecraft_Settings(app.directory / "server.properties")
    object.__setattr__(app, "cfg", cfg)
    app.settings = Settings_Manager(cfg, settings)
    return app.settings


def archive(files: dict[str, str]) -> bytes:
    output = BytesIO()
    with ZipFile(output, "w") as zipped:
        for name, data in files.items():
            zipped.writestr(name, data)
    return output.getvalue()


def catalogue(client: TestClient) -> SaveCatalogue:
    return SaveCatalogue.model_validate(client.get(f"{SAVES}/catalogue").raise_for_status().json())


def inspect(client: TestClient, name: str, data: bytes) -> SavePreview:
    response = client.post(f"{SAVES}/upload", files={"upload": (name, data)})
    assert response.is_success, response.text
    return SavePreview.model_validate(response.json())


def apply(client: TestClient, preview: SavePreview, *, replace: tuple[str, ...] = (),
          destination: WorldImport | TerrainImport | None = None) -> Response:
    return client.post(f"{SAVES}/upload/{preview.upload_id}/apply", json={
        "revision": preview.revision, "destination": (destination or preview.suggested).model_dump(),
        "replace_ids": replace,
    })


def test_save_listing_filters_and_orders_recursive_and_single_file_roots(tmp_path: Path) -> None:
    path = tmp_path / "saves"
    nested = path / "slot"
    nested.mkdir(parents=True)
    (nested / "b.sav").write_bytes(b"save")
    (nested / "a.SAV").write_bytes(b"first")
    (path / "Z.sav").write_bytes(b"last")
    (path / "Z.bak").touch()
    (path / ".hidden.sav").touch()
    stage = path / ".yukibot-stage"
    stage.mkdir()
    (stage / "unpublished.sav").touch()
    (path / "alias.sav").symlink_to(path / "Z.sav")
    (path / "linked").symlink_to(nested, target_is_directory=True)
    single = tmp_path / "single.sav"
    single.touch()
    roots = (
        AppSaveRoot("main", "Saves", path, AppSaveRootMode.CHILDREN, recursive=True,
                    suffixes=frozenset({".sav"}), include_directories=False),
        AppSaveRoot("single", "Backup", single, AppSaveRootMode.CHILDREN),
        AppSaveRoot("missing", "Missing", tmp_path / "missing", AppSaveRootMode.SELF),
    )
    entries = list_app_save_files(roots)
    assert [(entry.id, entry.size_bytes) for entry in entries] == [
        ("single/single.sav", 0), ("main/slot/a.SAV", 5), ("main/slot/b.sav", 4), ("main/Z.sav", 4),
    ]
    for entry in entries:
        assert entry.path is not None
        assert (entry.size_bytes, entry.storage_revision) == save_state(entry.path)


def test_world_discovery_prunes_world_contents_and_ignores_hidden_and_linked_paths(tmp_path: Path) -> None:
    app = game(Minecraft, tmp_path)
    for folder in ("Z/world/backup", "Z/world", ".stage", "alpha"):
        path = tmp_path / folder
        path.mkdir(parents=True, exist_ok=True)
        (path / "level.dat").touch()
    (tmp_path / "level.dat").touch()
    (tmp_path / "alias").symlink_to(tmp_path / "Z", target_is_directory=True)
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / "level.dat").symlink_to(tmp_path / "alpha/level.dat")
    assert [entry.relative_path for entry in app.list_save_files()] == ["alpha", "Z/world"]


def test_nested_world_import_and_reviewed_delete(tmp_path: Path) -> None:
    app = game(Minecraft, tmp_path)
    original = tmp_path / "A/world"
    original.mkdir(parents=True)
    (original / "level.dat").write_bytes(b"original")
    with workspace(app) as (client, manager, _, _):
        preview = inspect(client, "New.zip", archive({"New/level.dat": "imported", "New/region/r": "x" * 3000}))
        assert preview.suggested == WorldImport(folder="New")
        assert not (tmp_path / "New").exists()
        with manager.instance_maintenance(manager.apps[app.name]):
            assert apply(client, preview).status_code == 409
        manager._pending_start_names.add(app.name)
        assert apply(client, preview).status_code == 409
        manager._pending_start_names.clear()
        assert apply(client, preview, destination=WorldImport(folder="B/world")).is_success
        assert apply(client, preview).status_code == 404
        current = catalogue(client)
        assert [row.name for row in current.rows] == ["A/world", "B/world"]
        row = current.rows[1]
        assert row.size_bytes == 3008
        delete = {"id": row.id, "revision": current.revision}
        (tmp_path / "B/world/region/r").write_text("changed")
        assert client.post(f"{SAVES}/delete", json=delete).status_code == 412
        delete["revision"] = catalogue(client).revision
        assert client.post(f"{SAVES}/delete", json=delete).is_success
        assert (original / "level.dat").read_bytes() == b"original"
        assert not (tmp_path / "B/world").exists()


def test_world_replace_requires_review_and_respects_running_policy(tmp_path: Path) -> None:
    app = game(Minecraft, tmp_path)
    world = tmp_path / "world"
    world.mkdir()
    marker = world / "level.dat"
    marker.write_bytes(b"original")
    with workspace(app) as (client, _, acl, _):
        current = catalogue(client)
        row, = current.rows
        data = archive({"level.dat": "new"})
        preview = inspect(client, "world.zip", data)
        acl.level_of.return_value = Power_Level.user
        assert apply(client, preview, replace=(row.id,)).status_code == 403
        acl.level_of.return_value = Power_Level.sudo
        assert apply(client, preview).status_code == 409
        assert marker.read_bytes() == b"original"
        assert apply(client, preview, replace=(row.id,)).is_success
        assert marker.read_bytes() == b"new"
        app.check_running = Mock(return_value=True)
        running = catalogue(client)
        assert not running.upload_allowed
        assert running.rows[0].actions == (SaveAction.DOWNLOAD,)
        assert client.post(f"{SAVES}/upload", files={"upload": ("world.zip", data)}).status_code == 409
        params = {"save_id": row.id}
        download = client.get(f"{SAVES}/download", params=params).raise_for_status()
        with ZipFile(BytesIO(download.content)) as zipped:
            assert zipped.read("world/level.dat") == b"new"
        assert app.save_policy
        with patch.object(Minecraft, "save_policy", app.save_policy.model_copy(update={"download_while_running": False})):
            assert SaveAction.DOWNLOAD in catalogue(client).rows[0].disabled
            assert client.get(f"{SAVES}/download", params=params).status_code == 409


def test_invalid_uploads_discard_and_ownership(tmp_path: Path) -> None:
    app = game(Minecraft, tmp_path)
    with workspace(app) as (client, _, _, access):
        for data in (b"bad", archive({"readme.txt": "x"}), archive({"../level.dat": "x"})):
            assert client.post(f"{SAVES}/upload", files={"upload": ("world.zip", data)}).status_code == 400
        data = archive({"level.dat": "x"})
        with patch.object(config, "NODE_API_SAVE_UPLOAD_MAX_BYTES", 5):
            assert client.post(f"{SAVES}/upload", files={"upload": ("world.zip", data)}).status_code == 413
        preview = inspect(client, "world.zip", data)
        owner = access.return_value
        access.return_value = NodeRequestContext(grant=Mock(), actor_user_id=123)
        assert apply(client, preview).status_code == 404
        access.return_value = owner
        for folder in ("../outside", ".private", "a//b"):
            assert apply(client, preview, destination=WorldImport(folder=folder)).status_code == 400
        discard = f"{SAVES}/upload/{preview.upload_id}/discard"
        assert client.post(discard).is_success
        assert client.post(discard).status_code == 404
        preview = inspect(client, "world.zip", data)
        with patch("node_api.saves.time", monotonic=Mock(return_value=float("inf"))):
            assert apply(client, preview).status_code == 410
        assert not catalogue(client).rows


@pytest.mark.parametrize(("error", "status", "detail"), [
    (OSError(errno.ENAMETOOLONG, "Long path"), 400, "A save filename or folder path is too long."),
    (NotADirectoryError(), 409, "A file blocks the save destination."),
    (FileExistsError("Choose another world."), 409, "Choose another world."),
    (FileExistsError(errno.EEXIST, "Exists", "/private/world"), 409, "The destination already exists."),
])
def test_correctable_destination_errors_keep_the_upload(
    tmp_path: Path, error: OSError, status: int, detail: str,
) -> None:
    with workspace(game(Minecraft, tmp_path)) as (client, _, _, _):
        preview = inspect(client, "world.zip", archive({"level.dat": "x"}))
        with patch("apps.minecraft.commit_saves", side_effect=error):
            response = apply(client, preview)
            assert response.status_code == status
            assert response.json()["detail"] == detail
        assert apply(client, preview, destination=WorldImport(folder="New")).is_success
        assert (tmp_path / "New/level.dat").read_text() == "x"


def test_save_recovery_invalidates_the_upload(tmp_path: Path) -> None:
    with workspace(game(Minecraft, tmp_path)) as (client, _, _, _):
        preview = inspect(client, "world.zip", archive({"level.dat": "x"}))
        with patch("apps.minecraft.commit_saves", side_effect=SaveRecoveryError("Recovery required")):
            assert apply(client, preview).status_code == 412
        assert apply(client, preview).status_code == 404


def test_archive_catalogue_uses_fresh_discovery_metadata_once(tmp_path: Path) -> None:
    app = game(Factorio, tmp_path)
    path = tmp_path / "saves" / "Example.ZIP"
    path.parent.mkdir()
    path.write_bytes(b"original")
    entry, = app.list_save_files()
    assert (entry.size_bytes, entry.storage_revision) == save_state(path)

    with workspace(app) as (client, _, _, _), patch("node_api.saves.save_state", wraps=save_state) as scan:
        first = catalogue(client)
        info = path.stat()
        replacement = path.with_suffix(".new")
        replacement.write_bytes(b"replaced")
        os.utime(replacement, ns=(info.st_atime_ns, info.st_mtime_ns))
        replacement.replace(path)
        second = catalogue(client)
        scan.assert_not_called()
        assert first.rows == second.rows
        assert first.revision != second.revision
        delete = {"id": entry.id, "revision": first.revision}
        assert client.post(f"{SAVES}/delete", json=delete).status_code == 412
        assert path.read_bytes() == b"replaced"


def test_factorio_discovery_skips_rotated_archives(tmp_path: Path) -> None:
    app = game(Factorio, tmp_path)
    saves = tmp_path / "saves"
    saves.mkdir()
    first = saves / "alpha.zip"
    second = saves / "Factory.zip"
    removed = saves / "_autosave1.zip"
    replaced = saves / "_autosave2.zip"
    for path in (second, first, removed, replaced):
        path.touch()
        os.utime(path, (1, 1))
    discovered = sorted(saves.iterdir())
    removed.unlink()
    replaced.unlink()
    replaced.mkdir()
    with patch.object(Path, "iterdir", side_effect=lambda: iter(discovered)):
        assert [entry.label for entry in app.list_save_files()] == [first.name, second.name]
        assert app._latest_save() == first.name


def test_factorio_selection_uses_settings_permission_and_round_trips(tmp_path: Path) -> None:
    app = game(Factorio, tmp_path)
    saves = tmp_path / "saves"
    saves.mkdir()
    for name in ("one.zip", "two.zip"):
        (saves / name).write_bytes(b"save")
    manager = _save_settings(app)
    app.save_file_write_level_override = Power_Level.root
    with workspace(app) as (client, _, _, access):
        current = catalogue(client)
        assert not current.upload_allowed
        first, second = current.rows
        assert SaveAction.SELECT in first.actions and SaveAction.DELETE not in first.actions
        select = {"id": first.id, "revision": current.revision}
        with patch.object(manager, "snapshot", wraps=manager.snapshot) as snapshot:
            result = client.post(f"{SAVES}/select", json=select)
            snapshot.assert_called_once_with(USER.discord_id)
        assert result.is_success, result.text
        assert NodeApiScope.SAVES_WRITE not in access.call_args.kwargs["scopes"]
        assert app.cfg.factorio_save_file == "one.zip"
        assert catalogue(client).rows[0].configured
        setting = manager.app.get_setting("factorio_save_selection")
        assert setting
        value = app.save_entry(second.id).selection
        assert value is not None
        manager.update_setting(USER.discord_id, setting, value)
        pending = catalogue(client)
        assert SaveAction.SELECT in pending.rows[0].disabled
        blocked = client.post(f"{SAVES}/select", json={"id": first.id, "revision": pending.revision})
        assert blocked.status_code == 409
        assert manager.pending_change_count(USER.discord_id) == 1
        manager.save(USER.discord_id)
        assert catalogue(client).rows[1].configured
        assert client.post(f"{SAVES}/select", json=select).status_code == 412


def test_failed_package_install_restores_both_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = game(ETS, tmp_path)
    config_file, data_file = (root.path for root in app.save_file_roots)
    config_file.parent.mkdir(parents=True)
    for path in (config_file, data_file):
        path.write_bytes(b"original")
    files = [("upload", (path.name, b"new")) for path in (config_file, data_file)]
    rename = Path.rename

    def fail_second(source: Path, target: Path) -> Path:
        if target == data_file and source.name == data_file.name:
            raise OSError("Simulated package installation failure")
        return rename(source, target)

    with workspace(app) as (client, _, _, _):
        assert client.post(f"{SAVES}/upload", files=files[:1]).status_code == 400
        preview = SavePreview.model_validate(client.post(f"{SAVES}/upload", files=files).raise_for_status().json())
        replace = tuple(row.id for row in catalogue(client).rows)
        monkeypatch.setattr(Path, "rename", fail_second)
        assert apply(client, preview, replace=replace).status_code == 500
        assert config_file.read_bytes() == data_file.read_bytes() == b"original"
        assert not list(config_file.parent.glob(".yukibot-*"))


def test_sevendays_preserves_history_and_requires_explicit_matching_terrain(tmp_path: Path) -> None:
    app = game(SevenDays, tmp_path)
    app._profile_storage_lock = Lock()
    app._maintenance_lock = asyncio.Lock()
    pointer = tmp_path / "serverconfig.xml"
    initial = "<ServerSettings></ServerSettings>"
    pointer.write_text(initial)
    history = json.dumps({"version": 1, "identities": [{
        "steam": {"backend": "Steam", "user_id": "76561198000000001"},
        "eos": {"backend": "EOS", "user_id": "00020000000000000000000000000001"},
        "active_backend": "Steam",
    }]})
    mapping = f"Saves/Alpha/Main/{PROFILE_SAVE_MAPPING_NAME}"
    files = {"Saves/Alpha/Main/main.ttw": "save", "GeneratedWorlds/Alpha/GenerationInfo.txt": "terrain", mapping: history}
    with workspace(app) as (client, _, _, _):
        bad = archive({**files, mapping: "invalid"})
        assert client.post(f"{SAVES}/upload", files={"upload": ("bad.zip", bad)}).status_code == 400
        preview = inspect(client, "first.zip", archive(files))
        assert preview.includes_terrain and preview.includes_save and not preview.matching_terrain
        assert pointer.read_text() == initial
        result = apply(client, preview)
        assert result.is_success, result.text
        assert (tmp_path / "userdata" / mapping).read_text() == history
        current = catalogue(client)
        first = next(row for row in current.rows if row.name == "Main")
        standalone = client.get(f"{SAVES}/download", params={"save_id": first.id, "portable": False}).raise_for_status()
        with ZipFile(BytesIO(standalone.content)) as zipped:
            assert zipped.read(mapping).decode() == history
            assert not any(name.startswith("GeneratedWorlds/") for name in zipped.namelist())
        preview = inspect(client, "standalone.zip", standalone.content)
        assert preview.suggested == TerrainImport(world="Alpha", save="Main")
        assert preview.includes_save and not preview.includes_terrain
        assert apply(client, preview, destination=TerrainImport(world="Alpha", save="Standalone")).is_success
        restored = tmp_path / "userdata/Saves/Alpha/Standalone"
        assert (restored / PROFILE_SAVE_MAPPING_NAME).read_text() == history
        assert (restored / "main.ttw").read_text() == "save"
        response = client.get(f"{SAVES}/download", params={"save_id": first.id}).raise_for_status()
        with ZipFile(BytesIO(response.content)) as zipped:
            assert zipped.read(mapping).decode() == history
        preview = inspect(client, "second.zip", response.content)
        assert preview.matching_terrain
        second = TerrainImport(world="Alpha", save="Second")
        assert apply(client, preview, destination=second).status_code == 409
        assert apply(client, preview, destination=second.model_copy(update={"reuse_terrain": True})).is_success
        updated = catalogue(client)
        assert len(updated.rows) == 4
        terrain = next(row for row in updated.rows if row.name == "Alpha")
        assert SaveAction.DELETE in terrain.disabled
        changed = archive({**files, "GeneratedWorlds/Alpha/GenerationInfo.txt": "changed"})
        preview = inspect(client, "changed.zip", changed)
        assert not preview.matching_terrain
        third = TerrainImport(world="Alpha", save="Third", reuse_terrain=True)
        assert apply(client, preview, destination=third).status_code == 400
        assert not (tmp_path / "userdata/Saves/Alpha/Third").exists()


def test_live_storage_distinguishes_unavailable_from_empty(tmp_path: Path) -> None:
    app = game(Satisfactory, tmp_path)
    with workspace(app) as (client, _, _, _):
        assert catalogue(client).status == "stopped"
        app.check_running = Mock(return_value=True)
        app._enumerate_live_save_sessions = AsyncMock(side_effect=RuntimeError("offline"))
        assert catalogue(client).status == "unavailable"
        assert client.post(f"{SAVES}/upload", files={"upload": ("live.sav", b"save")}).status_code == 503
        app.list_save_files_async = AsyncMock(return_value=())
        ready = catalogue(client)
        assert ready.status == "ready" and ready.upload_allowed and not ready.rows


@pytest.mark.parametrize(("action", "scopes"), [
    ("select", (NodeApiScope.SAVES_READ, NodeApiScope.SETTINGS_READ, NodeApiScope.SETTINGS_WRITE)),
    ("delete", (NodeApiScope.SAVES_WRITE,)),
])
def test_portal_scopes_and_same_origin(action: str, scopes: tuple[NodeApiScope, ...]) -> None:
    service = ModWebService()
    api = FastAPI()
    api.include_router(create_save_router(service))
    path = f"{BASE}/saves/{action}"
    selection = {"revision": "a" * 64, "id": "world/a/b"}
    with (
        TestClient(api) as client,
        patch.object(service, "workspace_access", AsyncMock(return_value=(USER, NODE))),
        patch.object(service, "_remote_json_async", AsyncMock(return_value={"message": "ok"})) as send,
    ):
        assert client.post(path, json=selection, headers={"origin": "https://evil.invalid"}).status_code == 403
        send.assert_not_awaited()
        assert client.post(path, json=selection).is_success
        assert send.await_args is not None
        assert send.await_args.kwargs["scopes"] == scopes
        assert send.await_args.kwargs["json_payload"] == selection


@contextmanager
def live_workspace(path: Path) -> Generator[tuple[Satisfactory, _FakeBridge, TestClient, App_Manager]]:
    app = game(Satisfactory, path)
    app.check_running = Mock(return_value=True)
    bridge = _FakeBridge()
    with patch.object(app, "_bridge", bridge, create=True), workspace(app) as (client, manager, _, _):
        yield app, bridge, client, manager


@pytest.mark.parametrize("lost_response", [False, True])
def test_live_stop_during_enumeration_clears_session(tmp_path: Path, lost_response: bool) -> None:
    with live_workspace(tmp_path) as (app, bridge, client, _):
        async def stop_during_listing() -> SatisfactorySessionEnumerationSnapshot:
            app.check_running = Mock(return_value=False)
            if lost_response:
                raise RuntimeError("Stopped")
            return await bridge.enumerate_sessions()

        with patch.object(app, "_enumerate_live_save_sessions", side_effect=stop_during_listing):
            stopped = catalogue(client)
        assert stopped.status == "stopped"
        assert not stopped.rows and not stopped.upload_allowed and not stopped.running


def test_live_writes_run_on_runtime_loop_and_review_once(tmp_path: Path) -> None:
    async def enumerate_sessions() -> SatisfactorySessionEnumerationSnapshot:
        assert asyncio.get_running_loop() is manager.runtime_loop
        return await bridge.enumerate_sessions()

    async def exercise() -> None:
        manager._runtime_loop = asyncio.get_running_loop()
        with patch.object(app, "_enumerate_live_save_sessions", side_effect=enumerate_sessions) as listing:
            preview = await asyncio.to_thread(inspect, client, "fresh.sav", b"save")
            listing.reset_mock()
            assert (await asyncio.to_thread(apply, client, preview)).is_success
            listing.assert_awaited_once()
            assert bridge.uploaded_save_names == ["fresh.sav"]
            current = await asyncio.to_thread(catalogue, client)
            row = next(row for row in current.rows if row.name.endswith("fresh.sav"))
            listing.reset_mock()
            response = await asyncio.to_thread(
                client.post, f"{SAVES}/delete", json={"id": row.id, "revision": current.revision},
            )
            assert response.is_success, response.text
            listing.assert_awaited_once()
            assert bridge.deleted_save_names == ["fresh.sav"]

    with live_workspace(tmp_path) as (app, bridge, client, manager):
        asyncio.run(exercise())


@pytest.mark.parametrize("failure", [OSError, ValueError, TypeError])
def test_lost_live_upload_response_cannot_be_replayed(tmp_path: Path, failure: type[Exception]) -> None:
    with (
        live_workspace(tmp_path) as (_, bridge, client, _),
        patch.object(bridge, "upload_save_game", side_effect=failure) as send,
    ):
        preview = inspect(client, "fresh.sav", b"save")
        assert apply(client, preview).status_code == 503
        assert apply(client, preview).status_code == 404
        send.assert_awaited_once()
        assert not any(config.DIR_TMP.iterdir())


def test_live_save_actions_reject_ambiguous_filenames(tmp_path: Path) -> None:
    with live_workspace(tmp_path) as (_, bridge, client, _):
        first, = catalogue(client).rows
        name = Path(first.name).name
        preview = inspect(client, name, b"another session")
        assert apply(client, preview).status_code == 409
        assert not bridge.uploaded_save_names
        source = tmp_path / name
        source.write_bytes(b"another session")
        asyncio.run(bridge.upload_save_game(save_name=name, source_path=source))
        current = catalogue(client)
        assert all(not row.actions for row in current.rows)
        assert client.get(f"{SAVES}/download", params={"save_id": first.id}).status_code == 409
        assert client.post(f"{SAVES}/delete", json={"id": first.id, "revision": current.revision}).status_code == 409
        assert not bridge.deleted_save_names


def test_userdata_redirect_preserves_comments_and_refreshes_settings(tmp_path: Path) -> None:
    app = game(SevenDays, tmp_path)
    app._profile_storage_lock = Lock()
    app._maintenance_lock = asyncio.Lock()
    pointer, _ = _write_sevendays_xml_files(tmp_path, server_properties={"GameName": "Current"})
    app.settings = _sevendays_settings_manager(SevenDays_Settings(pointer, maintenance_lock=app._maintenance_lock))
    app.write_config_file(
        "server/serverconfig.xml",
        '<ServerSettings><!-- keep --><property name="GameName" value="Current"/></ServerSettings>',
    )
    with workspace(app) as (client, _, _, _):
        preview = inspect(client, "pair.zip", archive({"Saves/Alpha/Main/main.ttw": "save"}))
        result = apply(client, preview)
        assert result.is_success, result.text
    assert "<!-- keep -->" in pointer.read_text()
    assert "UserDataFolder" in pointer.read_text()
    app.settings.app.check_files_current()


def test_failed_userdata_redirect_rolls_back_save_and_terrain(tmp_path: Path) -> None:
    app = game(SevenDays, tmp_path)
    app._profile_storage_lock = Lock()
    app._maintenance_lock = asyncio.Lock()
    pointer = tmp_path / "serverconfig.xml"
    initial = "<ServerSettings/>"
    pointer.write_text(initial)
    data = archive({"Saves/Alpha/Main/main.ttw": "data", "GeneratedWorlds/Alpha/GenerationInfo.txt": "terrain"})
    with workspace(app) as (client, _, _, _):
        preview = inspect(client, "pair.zip", data)
        with patch("apps.sevendays.atomic_write_files", side_effect=OSError("write failed")):
            assert apply(client, preview).status_code == 500
        assert pointer.read_text() == initial
        assert not (tmp_path / "userdata").exists()


def test_archive_links_and_nested_destinations_are_rejected(tmp_path: Path) -> None:
    app = game(Minecraft, tmp_path)
    world = tmp_path / "existing"
    world.mkdir()
    (world / "level.dat").write_text("world")
    (world / "linked").symlink_to(tmp_path)
    with workspace(app) as (client, _, _, _):
        row, = catalogue(client).rows
        assert client.get(f"{SAVES}/download", params={"save_id": row.id}).status_code == 400
        preview = inspect(client, "other.zip", archive({"level.dat": "world"}))
        assert apply(client, preview, destination=WorldImport(folder="existing/nested")).status_code == 400
        (tmp_path / "alias").symlink_to(tmp_path)
        assert apply(client, preview, destination=WorldImport(folder="alias/other")).status_code == 400
        assert not (tmp_path / "other").exists()


def test_factorio_archive_validation_and_stale_replacement(tmp_path: Path) -> None:
    app = game(Factorio, tmp_path)
    with workspace(app) as (client, _, _, _):
        data = archive({"map/level.dat": "save"})
        for name, payload in (("map.zip", archive({"readme": "text"})), ("pending.tmp.zip", data)):
            assert client.post(f"{SAVES}/upload", files={"upload": (name, payload)}).status_code == 400
        preview = inspect(client, "map.zip", data)
        assert apply(client, preview).is_success
        path = tmp_path / "saves/map.zip"
        assert path.read_bytes() == data
        row, = catalogue(client).rows
        preview = inspect(client, "map.zip", data)
        assert apply(client, preview.model_copy(update={"revision": "0" * 64}), replace=(row.id,)).status_code == 400
        path.write_bytes(b"newer")
        assert apply(client, preview, replace=(row.id,)).status_code == 412
        assert apply(client, preview, replace=(row.id,)).status_code == 404
        assert not any(config.DIR_TMP.iterdir())
        assert path.read_bytes() == b"newer"


@pytest.mark.parametrize(("terrain", "portable"), [(True, True), (False, True), (False, False)])
def test_sevendays_archive_retains_names(tmp_path: Path, terrain: bool, portable: bool) -> None:
    app = game(SevenDays, tmp_path)
    (tmp_path / "serverconfig.xml").write_text("<ServerSettings/>")
    root = "GeneratedWorlds/Player" if terrain else "Saves/Player/Region"
    folder = tmp_path / "userdata" / root
    (folder / "Region").mkdir(parents=True)
    (folder / "Region/r.0.0.7rg").write_bytes(b"region")
    (folder / ("GenerationInfo.txt" if terrain else "main.ttw")).write_bytes(b"world")
    with workspace(app) as (client, _, _, _), patch.object(app, "_userdata_root_path", wraps=app._userdata_root_path) as roots:
        row, = catalogue(client).rows
        roots.assert_called_once()
        roots.reset_mock()
        response = client.get(f"{SAVES}/download", params={"save_id": row.id, "portable": portable}).raise_for_status()
        roots.assert_called_once()
        preview = inspect(client, "download.zip", response.content)
        assert preview.includes_terrain is terrain
        assert preview.includes_save is not terrain
        assert preview.suggested == TerrainImport(world="Player", save=None if terrain else "Region")


@pytest.mark.parametrize("game_type", [Minecraft, Factorio])
def test_invalid_save_roots_and_corrupt_data_are_rejected(tmp_path: Path, game_type: type[App]) -> None:
    app = game(game_type, tmp_path)
    with workspace(app) as (client, _, _, _):
        for data in (
            archive({"a/level.dat": "one", "b/level.dat": "two"}),
            archive({"nested/map/level.dat": "save"}),
            archive({"folder/level.dat": "save", "outside": "x"}),
            archive({"level.dat": "save", "dir/": "invalid directory payload"}),
            archive({"level.dat": "original"}).replace(b"original", b"modified"),
        ):
            response = client.post(f"{SAVES}/upload", files={"upload": ("map.zip", data)})
            assert response.status_code == 400, response.text
            assert not any(config.DIR_TMP.iterdir())


@pytest.mark.parametrize("changed", [True, False])
def test_cross_volume_install_checks_nested_files_before_publish(tmp_path: Path, changed: bool) -> None:
    staged = tmp_path / "staged"
    world = tmp_path / "world"
    staged.mkdir()
    world.mkdir()
    (staged / "level.dat").write_bytes(b"new")
    current = world / "level.dat"
    current.write_bytes(b"original")
    stat = Path.stat
    copytree = shutil.copytree

    def on_another_volume(path: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        result = stat(path, follow_symlinks=follow_symlinks)
        if path == staged:
            return os.stat_result((*result[:2], result.st_dev + 1, *result[3:]))
        return result

    def copy(source: Path, target: Path) -> None:
        copytree(source, target)
        if changed:
            current.write_bytes(b"edited during copy")

    def install() -> None:
        commit_saves({world: (staged, "target")}, root=tmp_path, replacements={"target": save_state(world)[1]})

    with patch.object(Path, "stat", on_another_volume), patch.object(shutil, "copytree", copy):
        if changed:
            with pytest.raises(SaveChangedError, match="changed during staging"):
                install()
        else:
            install()
    assert current.read_bytes() == (b"edited during copy" if changed else b"new")
    assert not list(tmp_path.glob(".yukibot-*"))


def test_linked_package_home_is_never_resolved_outside_the_instance(tmp_path: Path) -> None:
    app = game(ETS, tmp_path)
    root = app.save_file_roots[0]
    root.path.parent.parent.mkdir(parents=True)
    outside = tmp_path / "other"
    outside.mkdir()
    (outside / root.path.name).write_bytes(b"unrelated")
    root.path.parent.symlink_to(outside, target_is_directory=True)
    with workspace(app) as (client, _, _, _):
        response = client.get(f"{SAVES}/download", params={"save_id": root.entry_id(root.path.name)})
        assert response.status_code == 400
        assert b"unrelated" not in response.content


def test_preview_supersession_and_single_use(tmp_path: Path) -> None:
    app = game(Minecraft, tmp_path)
    with workspace(app) as (client, _, _, _):
        old = inspect(client, "old.zip", archive({"level.dat": "old"}))
        new = inspect(client, "new.zip", archive({"level.dat": "new"}))
        assert apply(client, old).status_code == 404
        assert len(list(config.DIR_TMP.iterdir())) == 1
        assert apply(client, new).is_success
        assert (tmp_path / "new/level.dat").read_bytes() == b"new"
        assert not any(config.DIR_TMP.iterdir())


@pytest.mark.parametrize("game_type", [Minecraft, Factorio, SevenDays])
def test_delete_requires_a_different_launch_target(tmp_path: Path, game_type: type[App]) -> None:
    app = game(game_type, tmp_path)
    if isinstance(app, Minecraft):
        properties = tmp_path / "server.properties"
        properties.write_text("level-name=folder/alpha\n")
        for name in ("alpha", "beta"):
            path = tmp_path / "folder" / name
            path.mkdir(parents=True)
            (path / "level.dat").write_bytes(b"save")
        _save_settings(app)
    elif isinstance(app, Factorio):
        (tmp_path / "saves").mkdir()
        for name in ("alpha.zip", "beta.zip"):
            (tmp_path / "saves" / name).write_bytes(b"save")
        _save_settings(app, factorio_save="alpha.zip")
    else:
        assert isinstance(app, SevenDays)
        app._profile_storage_lock = Lock()
        app._maintenance_lock = asyncio.Lock()
        for name in ("alpha", "beta"):
            (tmp_path / "userdata/Saves/World" / name).mkdir(parents=True)
        config_file, _ = _write_sevendays_xml_files(tmp_path, server_properties={"GameWorld": "World", "GameName": "alpha"})
        app.settings = _sevendays_settings_manager(SevenDays_Settings(config_file))
    with workspace(app) as (client, _, _, _):
        listing = catalogue(client)
        first, second = listing.rows
        assert first.configured and not second.configured
        assert SaveAction.DELETE in first.disabled and SaveAction.DELETE in second.actions
        delete = {"id": first.id, "revision": listing.revision}
        assert client.post(f"{SAVES}/delete", json=delete).status_code == 409
        select = client.post(f"{SAVES}/select", json={"id": second.id, "revision": listing.revision})
        assert select.is_success, select.text
        assert client.post(f"{SAVES}/delete", json=delete).status_code == 412
        updated = catalogue(client)
        assert updated.rows[1].configured and SaveAction.DELETE in updated.rows[1].disabled
        assert client.post(f"{SAVES}/delete", json={**delete, "revision": updated.revision}).is_success
        assert [row.id for row in catalogue(client).rows] == [second.id]


def test_sevendays_fresh_character_selection_protects_terrain(tmp_path: Path) -> None:
    app = game(SevenDays, tmp_path)
    app._profile_storage_lock = Lock()
    app._maintenance_lock = asyncio.Lock()
    terrain = tmp_path / "userdata/GeneratedWorlds/Alpha"
    terrain.mkdir(parents=True)
    pointer, _ = _write_sevendays_xml_files(tmp_path, server_properties={"GameWorld": "Alpha", "GameName": "Future"})
    app.settings = _sevendays_settings_manager(SevenDays_Settings(pointer))
    with workspace(app) as (client, _, _, _):
        listing = catalogue(client)
        row, = listing.rows
        assert row.configured and SaveAction.DELETE in row.disabled
        assert client.post(f"{SAVES}/delete", json={"id": row.id, "revision": listing.revision}).status_code == 409
        assert terrain.is_dir()


def test_changed_staged_world_never_replaces_original(tmp_path: Path) -> None:
    app = game(Minecraft, tmp_path)
    world = tmp_path / "world"
    world.mkdir()
    original = world / "level.dat"
    original.write_bytes(b"original")
    with workspace(app) as (client, _, _, _):
        preview = inspect(client, "world.zip", archive({"level.dat": "verified"}))
        row, = catalogue(client).rows
        staged, = config.DIR_TMP.glob("*/world/level.dat")
        staged.write_bytes(b"modified")
        assert apply(client, preview, replace=(row.id,)).status_code == 412
        assert not any(config.DIR_TMP.iterdir())
        assert original.read_bytes() == b"original"


def test_settings_cannot_change_during_save_deletion(tmp_path: Path) -> None:
    app = game(Factorio, tmp_path)
    path = tmp_path / "saves/map.zip"
    path.parent.mkdir()
    path.write_bytes(b"save")
    manager = _save_settings(app)
    with workspace(app) as (client, _, _, _):
        listing = catalogue(client)
        row, = listing.rows
        with manager.reserve_storage():
            with pytest.raises(SettingsConflictError):
                manager.save(USER.discord_id)
            assert client.post(f"{SAVES}/delete", json={"id": row.id, "revision": listing.revision}).status_code == 409
        assert path.is_file()


def test_factorio_latest_skips_temporary_files_and_warns_before_start(tmp_path: Path) -> None:
    app = game(Factorio, tmp_path)
    saves = tmp_path / "saves"
    saves.mkdir()
    names = ("_autosave-final.zip", "_AUTOSAVE2.ZIP", "attemptmp.zip", "autosave.tmp.zip", "tmp.zip")
    for index, name in enumerate(names, 1):
        path = saves / name
        path.write_bytes(name.encode())
        os.utime(path, (index, index))
    _save_settings(app)
    with workspace(app) as (client, _, _, _):
        rows = {row.name: row for row in catalogue(client).rows}
        assert set(rows) == set(names)
        assert rows["_autosave-final.zip"].kind is SaveKind.SAVE
        assert rows["_AUTOSAVE2.ZIP"].kind is SaveKind.AUTOSAVE
        for name in names[-2:]:
            assert rows[name].kind is SaveKind.TEMPORARY
            assert rows[name].warning and SaveAction.SELECT not in rows[name].actions
            response = client.get(f"{SAVES}/download", params={"save_id": rows[name].id}).raise_for_status()
            assert response.content == name.encode()
        assert not rows["attemptmp.zip"].warning and SaveAction.SELECT in rows["attemptmp.zip"].actions
        assert asyncio.run(app._prepare_start_save()) == "attemptmp.zip"
        assert app.cfg.factorio_save_file is None
        assert set(path.name for path in saves.iterdir()) == set(names)


def test_raw_config_changes_cannot_race_a_save_write(tmp_path: Path) -> None:
    app = game(Minecraft, tmp_path)
    pointer = tmp_path / "server.properties"
    pointer.write_text("level-name=world\n")
    _save_settings(app)
    with app.reserve_save_settings(), pytest.raises(SettingsConflictError):
        app.write_config_file("server/server.properties", "level-name=other\n")
    assert pointer.read_text() == "level-name=world\n"
