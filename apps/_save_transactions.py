"""Publish complete saves and recover an interrupted group before the game can use it."""

from collections.abc import Callable, Iterable, Mapping
import logging
import os
from pathlib import Path
import shutil
import stat
import tempfile
from typing import Literal
from uuid import uuid4

from pydantic import Field

from _file import artifact_state, has_linked_component, rename_stable_file_revision, require_free_disk_space, sync_directory
from ._save_models import MAX_SAVE_FILES, Revision, SaveModel, UploadId

log = logging.getLogger(__name__)
_JOURNAL = ".yukibot-save-import.json"
_MAX_JOURNAL_BYTES = 64 * 1024
RECOVERY_REQUIRED = "Save import recovery required. Check the node log before starting or changing saves."


class SaveRecoveryError(RuntimeError):
    """Preserve the journal and all originals until recovery is safe."""


class SaveChangedError(RuntimeError):
    """A reviewed file changed before it could be published or removed."""


class _Item(SaveModel):
    relative: str
    original: Revision | None
    incoming: Revision


class _Import(SaveModel):
    version: Literal[1]
    transaction: UploadId
    root: Path
    items: tuple[_Item, ...] = Field(min_length=1, max_length=MAX_SAVE_FILES)


def _check_destinations(paths: Iterable[Path]) -> None:
    """Validate the whole group before staging or replaying a journal."""
    destinations: list[Path] = []
    for path in paths:
        if not path.parts or path.anchor or any(part.startswith(".") for part in path.parts):
            raise ValueError("Invalid recovery destination.")
        if any(path.is_relative_to(other) or other.is_relative_to(path) for other in destinations):
            raise ValueError("Overlapping save recovery destinations.")
        destinations.append(path)


def require_save_path(root: Path, target: Path) -> None:
    """Check each component before resolving it, including dangling symlinks."""
    relative = target.relative_to(root)
    if not relative.parts or ".." in relative.parts:
        raise ValueError("Invalid save destination.")
    if has_linked_component(root, target):
        raise ValueError("Save destinations cannot contain links.")


def save_state(path: Path) -> tuple[int, str]:
    """The top-level name and ctime change on rename. Child identities must remain intact."""
    return artifact_state(path, follow_file_links=False, rename_stable=True)


def _state(path: Path) -> str | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISREG(info.st_mode):
        return rename_stable_file_revision(info)
    if not stat.S_ISDIR(info.st_mode) or path.is_junction():
        raise ValueError("Expected a regular save file or directory.")
    return save_state(path)[1]


def pending_import(directory: Path) -> bool:
    try:
        (directory / _JOURNAL).lstat()
    except FileNotFoundError:
        return False
    return True


def _sibling(target: Path, transaction: str, index: int, purpose: Literal["stage", "rollback"]) -> Path:
    return target.with_name(f".yukibot-{purpose}-{transaction}-{index}")


def _remove_temporary(path: Path) -> None:
    try:
        if path.is_dir(follow_symlinks=False):
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
    except OSError:
        log.exception("Could not clean up temporary save %s", path)


def delete_save(root: Path, target: Path, reviewed: str | None) -> None:
    """Detach an intact save before recursive removal so a partial tree can never launch."""
    require_save_path(root, target)
    current = _state(target)
    if current is None or (reviewed is not None and current != reviewed):
        raise SaveChangedError("The save changed before deletion.")
    detached = target.with_name(f".yukibot-delete-{uuid4().hex}")
    target.rename(detached)
    try:
        if _state(detached) != current:
            raise SaveChangedError("The save changed during deletion.")
        sync_directory(target.parent)
    except BaseException:
        if not target.exists(follow_symlinks=False):
            detached.rename(target)
        raise
    _remove_temporary(detached)


def _write_journal(pointer: Path, record: _Import) -> None:
    """Make the complete record visible without overwriting another transaction."""
    data = record.model_dump_json().encode()
    if len(data) > _MAX_JOURNAL_BYTES:
        raise ValueError("Save import recovery record too large.")
    with tempfile.NamedTemporaryFile(dir=pointer.parent, prefix=".yukibot-import-", delete_on_close=False) as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
        stream.close()
        pointer.hardlink_to(stream.name)
    sync_directory(pointer.parent)


def _finish(pointer: Path, targets: Mapping[Path, Path]) -> None:
    for parent in {path.parent for path in targets}:
        sync_directory(parent)
    # Removing the journal commits the entire group. Never roll back after this point.
    pointer.unlink()
    try:
        sync_directory(pointer.parent)
    except OSError:
        log.exception("Could not sync save journal removal. Retaining temporary files for %s", pointer)
        return
    for temporary in targets.values():
        _remove_temporary(temporary)


def _rollback(pointer: Path, root: Path, record: _Import) -> None:
    if record.root != root.resolve():
        raise ValueError("Save storage moved since the import started.")
    _check_destinations(Path(item.relative) for item in record.items)
    stages: dict[Path, Path] = {}
    undo: list[tuple[Path, Path]] = []
    for index, item in enumerate(record.items):
        target = root / item.relative
        require_save_path(root, target)
        stage = stages[target] = _sibling(target, record.transaction, index, "stage")
        backup = _sibling(target, record.transaction, index, "rollback")
        current, staged, original = _state(target), _state(stage), _state(backup)
        if staged not in (None, item.incoming) or original not in (None, item.original):
            raise ValueError(f"Unrecognised recovery files for {target}")
        if current == item.original and original is None:
            continue
        if original != item.original or current not in (None, item.incoming) or current == staged == item.incoming:
            raise ValueError(f"Save or original changed during recovery: {target}")
        if current is not None:
            undo.append((target, stage))
        if original is not None:
            undo.append((backup, target))

    # Validate the entire group before moving any file. Replaying after another interruption is safe.
    for source, target in undo:
        require_save_path(root, source)
        if _state(target) is not None:
            raise FileExistsError("Save recovery destination is occupied.")
        source.rename(target)
    _finish(pointer, stages)


def recover_save_import(directory: Path, root: Path) -> None:
    """Only the stopped instance's storage owner may recover an unfinished import."""
    pointer = directory / _JOURNAL
    try:
        if not pending_import(directory):
            return
        if not pointer.is_file(follow_symlinks=False) or pointer.stat().st_size > _MAX_JOURNAL_BYTES:
            raise ValueError("Invalid save recovery journal.")
        record = _Import.model_validate_json(pointer.read_bytes())
        _rollback(pointer, root, record)
        log.warning("Rolled back interrupted save import %s in %s", record.transaction, directory)
    except (OSError, ValueError, RuntimeError) as error:
        log.exception("Cannot safely recover save import %s", pointer)
        raise SaveRecoveryError(RECOVERY_REQUIRED) from error


def _stage_copy(source: Path, sibling: Path) -> None:
    """Stage on the destination volume so publication is always a rename."""
    size, _ = save_state(source)
    require_free_disk_space(sibling.parent, size)
    if source.is_dir():
        shutil.copytree(source, sibling)
    else:
        shutil.copyfile(source, sibling)
    if save_state(sibling)[0] != size:
        raise SaveChangedError("Incomplete save copy. Review the upload again.")


def commit_saves(
    files: Mapping[Path, tuple[Path, str]], *, root: Path, replacements: Mapping[str, str],
    directory: Path | None = None, finish: Callable[[], None] | None = None,
) -> None:
    """Bind publication and rollback to the files reviewed by the caller."""
    directory = directory or root
    pointer = directory / _JOURNAL
    if pending_import(directory):
        raise SaveRecoveryError(RECOVERY_REQUIRED)
    if not files:
        raise ValueError("No files to install.")
    if len(files) > MAX_SAVE_FILES:
        raise ValueError("Too many save destinations.")
    _check_destinations(target.relative_to(root) for target in files)
    existing: dict[Path, str] = {}
    for target, (source, save_id) in files.items():
        require_save_path(root, target)
        if target.exists():
            if not (target.is_dir() if source.is_dir() else target.is_file()):
                raise FileExistsError("The save destination has the wrong type.")
            existing[target] = save_id
    if set(existing.values()) != set(replacements):
        raise FileExistsError("Confirm exactly the existing saves being replaced.")

    transaction = uuid4().hex
    staged: dict[Path, Path] = {}
    backups: dict[Path, Path] = {}
    copies: list[Path] = []
    created: list[Path] = []
    items: list[_Item] = []
    try:
        for index, (target, (source, save_id)) in enumerate(files.items()):
            missing: list[Path] = []
            for parent in target.parents:
                if parent.exists():
                    if not parent.is_dir():
                        raise FileExistsError("A file blocks the save destination.")
                    break
                missing.append(parent)
            for parent in reversed(missing):
                parent.mkdir()
                created.append(parent)
            if source.stat().st_dev != target.parent.stat().st_dev:
                sibling = _sibling(target, transaction, index, "stage")
                copies.append(sibling)
                _stage_copy(source, sibling)
                source = sibling
            staged[target] = source
            backups[target] = _sibling(target, transaction, index, "rollback")
            incoming = _state(source)
            if incoming is None:
                raise SaveChangedError("Staged save is missing.")
            items.append(_Item(relative=target.relative_to(root).as_posix(), original=replacements.get(save_id), incoming=incoming))

        for target, item in zip(staged, items, strict=True):
            require_save_path(root, target)
            if _state(target) != item.original:
                raise SaveChangedError("The save changed during staging. Review the upload again.")
        record = _Import(version=1, transaction=transaction, root=root.resolve(), items=tuple(items))
        _write_journal(pointer, record)
        try:
            for target, source in staged.items():
                require_save_path(root, target)
                if target in existing:
                    target.rename(backups[target])
                if target.exists() or target.is_symlink():
                    raise FileExistsError("Destination appeared during installation.")
                source.rename(target)
            # Recheck moved originals before discarding them, even on the same volume.
            for target, item in zip(staged, items, strict=True):
                if _state(target) != item.incoming or _state(backups[target]) != item.original:
                    raise SaveChangedError("The save changed during installation.")
            if finish:
                finish()
            _finish(pointer, backups)
        except BaseException:
            recover_save_import(directory, root)
            raise
    finally:
        if not pending_import(directory):
            for path in copies:
                _remove_temporary(path)
            for parent in reversed(created):
                try:
                    parent.rmdir()
                except OSError:
                    pass
