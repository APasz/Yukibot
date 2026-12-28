"""Interrupt publication and recovery at the actual filesystem boundaries."""

import asyncio
import multiprocessing
import os
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest

from apps._save_models import SaveAction
from apps._save_transactions import (
    SaveRecoveryError,
    commit_saves,
    delete_save,
    pending_import,
    recover_save_import,
    save_state,
)
from apps.ets import ETS
from apps.minecraft import Minecraft
from checks.storage_helpers import SAVES, archive, catalogue, ets_config, game, workspace


def test_failed_detached_save_inspection_restores_the_original(tmp_path: Path) -> None:
    target = tmp_path / "world"
    target.mkdir()
    (target / "level.dat").write_bytes(b"world")
    reviewed = save_state(target)
    with (
        patch("apps._save_transactions.save_state", side_effect=[reviewed, OSError("read failed")]),
        pytest.raises(OSError, match="read failed"),
    ):
        delete_save(tmp_path, target, reviewed[1])
    assert save_state(target) == reviewed
    assert not list(tmp_path.glob(".yukibot-*"))


def test_publication_rejects_destinations_that_cannot_be_recovered(tmp_path: Path) -> None:
    source = tmp_path / "upload"
    source.write_bytes(b"incoming")
    with pytest.raises(ValueError, match="Invalid recovery destination"):
        commit_saves({tmp_path / ".hidden": (source, "save")}, root=tmp_path, replacements={})
    assert source.read_bytes() == b"incoming"
    assert not pending_import(tmp_path)


def test_overlapping_destinations_are_rejected_before_staging(tmp_path: Path) -> None:
    source = tmp_path / "upload"
    source.mkdir()
    target = tmp_path / "world"
    files = {target: (source, "world"), target / "nested/save": (source, "save")}
    with patch.object(Path, "mkdir", side_effect=AssertionError("started staging")), pytest.raises(
        ValueError, match="Overlapping",
    ):
        commit_saves(files, root=tmp_path, replacements={})
    assert not target.exists() and not pending_import(tmp_path)


def _package_files(root: Path) -> dict[Path, tuple[Path, str]]:
    targets = game(ETS, root).save_file_roots
    staging = root / ".upload"
    staging.mkdir()
    files: dict[Path, tuple[Path, str]] = {}
    for target in targets:
        target.path.parent.mkdir(parents=True, exist_ok=True)
        target.path.write_bytes(b"original")
        source = staging / target.path.name
        source.write_bytes(b"incoming")
        files[target.path] = source, target.id
    return files


def _interrupt_install(root: Path, files: dict[Path, tuple[Path, str]], step: int) -> None:
    replacements = {key: save_state(target)[1] for target, (_, key) in files.items()}
    rename = Path.rename
    count = 0

    def interrupt(path: Path, destination: Path) -> Path:
        nonlocal count
        result = rename(path, destination)
        count += 1
        if count == step:
            raise InterruptedError("interrupted publication")
        return result

    with (
        patch.object(Path, "rename", interrupt),
        patch("apps._save_transactions.recover_save_import"),
        pytest.raises(InterruptedError, match="publication"),
    ):
        commit_saves(files, root=root, replacements=replacements)
    assert pending_import(root)


@pytest.mark.parametrize("step", [1, 2, 3, 4])
def test_recover_interrupted_package_pair(tmp_path: Path, step: int) -> None:
    files = _package_files(tmp_path)
    _interrupt_install(tmp_path, files, step)
    recover_save_import(tmp_path, tmp_path)
    recover_save_import(tmp_path, tmp_path)
    assert all(path.read_bytes() == b"original" for path in files)
    assert not list(tmp_path.rglob(".yukibot-*"))


@pytest.mark.parametrize("step", [1, 2, 3, 4])
def test_recovery_can_itself_be_interrupted(tmp_path: Path, step: int) -> None:
    files = _package_files(tmp_path)
    _interrupt_install(tmp_path, files, 4)
    rename = Path.rename
    count = 0

    def interrupt(path: Path, destination: Path) -> Path:
        nonlocal count
        result = rename(path, destination)
        count += 1
        if count == step:
            raise InterruptedError("interrupted recovery")
        return result

    with patch.object(Path, "rename", interrupt), pytest.raises(SaveRecoveryError):
        recover_save_import(tmp_path, tmp_path)
    assert pending_import(tmp_path)
    recover_save_import(tmp_path, tmp_path)
    assert all(path.read_bytes() == b"original" for path in files)
    assert not list(tmp_path.rglob(".yukibot-*"))


def test_ambiguous_pair_blocks_launch_and_writes_without_restoring_either_file(tmp_path: Path) -> None:
    files = _package_files(tmp_path)
    _interrupt_install(tmp_path, files, 4)
    first, second = files
    second.write_bytes(b"unrelated change")
    app = game(ETS, tmp_path, cfg=ets_config(tmp_path))
    app.start = AsyncMock()
    with workspace(app) as (client, manager, _, _), patch.object(manager, "start_blocker", return_value=None):
        with pytest.raises(SaveRecoveryError):
            asyncio.run(manager._launch(app))
        app.start.assert_not_awaited()
        listing = catalogue(client)
        assert not listing.upload_allowed
        assert client.post(f"{SAVES}/upload").status_code == 409
    assert first.read_bytes() == b"incoming" and second.read_bytes() == b"unrelated change"
    assert pending_import(tmp_path)
    backups = list(first.parent.glob(".yukibot-rollback-*"))
    assert len(backups) == 2 and all(path.read_bytes() == b"original" for path in backups)


def _exit_before_commit(root: Path) -> None:
    def stop_process() -> None:
        os._exit(27)

    target = root / "world"
    commit_saves(
        {target: (root / ".upload", "world")}, root=root, replacements={"world": save_state(target)[1]},
        finish=stop_process,
    )


def test_restart_recovers_world_after_process_exit(tmp_path: Path) -> None:
    for name, content in (("world", b"original"), (".upload", b"new")):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "level.dat").write_bytes(content)
    child = multiprocessing.get_context("spawn").Process(target=_exit_before_commit, args=(tmp_path,))
    child.start()
    child.join(timeout=30)
    assert child.exitcode == 27
    marker = tmp_path / "world/level.dat"
    assert marker.read_bytes() == b"new" and pending_import(tmp_path)
    app = game(Minecraft, tmp_path)
    app.mod_catalog = None
    asyncio.run(app.post_init())
    assert marker.read_bytes() == b"original"
    assert not list(tmp_path.glob(".yukibot-*"))


def test_unrecognised_journal_leaves_saves_readable_and_blocks_changes(tmp_path: Path) -> None:
    app = game(Minecraft, tmp_path)
    save = tmp_path / "other"
    save.mkdir()
    (save / "level.dat").write_bytes(b"world")
    pointer = tmp_path / ".yukibot-save-import.json"
    pointer.write_text("incomplete")
    with workspace(app) as (client, _, _, _):
        row, = catalogue(client).rows
        assert row.actions == (SaveAction.DOWNLOAD,)
        response = client.post(f"{SAVES}/upload", files={"upload": ("new.zip", archive({"level.dat": "new"}))})
        assert response.status_code == 409
        assert client.get(f"{SAVES}/download", params={"save_id": row.id}).is_success
    assert pointer.read_text() == "incomplete"


def test_world_move_can_change_directory_size_but_not_file_identity(tmp_path: Path) -> None:
    world = tmp_path / "world"
    world.mkdir()
    (world / "level.dat").write_bytes(b"original")
    reviewed = save_state(world)
    moved = world.rename(tmp_path / "new-name")
    actual = moved.stat()
    moved_info = Mock(
        st_dev=actual.st_dev, st_ino=actual.st_ino, st_mode=actual.st_mode, st_mtime_ns=actual.st_mtime_ns,
        st_size=actual.st_size + 8,
    )
    with patch.object(Path, "stat", return_value=moved_info):
        assert save_state(moved) == reviewed
    (moved / "level.dat").write_bytes(b"changed!")
    assert save_state(moved) != reviewed
