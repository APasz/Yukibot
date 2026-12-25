"""Shared Satisfactory blueprint storage, legacy import and recoverable file changes."""

import logging
import re
import shutil
from collections.abc import Generator, Iterable
from contextlib import contextmanager, nullcontext
from datetime import datetime
from enum import StrEnum
from io import DEFAULT_BUFFER_SIZE, SEEK_END
from os import stat_result
from os.path import samestat
from pathlib import Path
from stat import S_ISREG
from typing import BinaryIO, Final, Literal, NamedTuple, Self
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from _file import atomic_write_bytes, require_free_disk_space
from apps._blueprint_files import (
    AppBlueprintEntry,
    AppBlueprintFileType,
    BlueprintFileKey,
    BlueprintUploadPair,
    blueprint_file_key,
    normalise_blueprint_file_id,
    validate_blueprint_session_name,
)
from file_locking import exclusive_file_lock

log = logging.getLogger(__name__)
BLUEPRINT_ROOT: Final = Path("~/.config/Epic/FactoryGame/Saved/SaveGames/blueprints").expanduser()
SHARED_SESSION: Final = "Shared"
_LEGACY_INDEX: Final = "satisfactory-blueprints.json"
_CONFLICT: Final = "conflict"
type BlueprintSource = Path | BinaryIO


class _Change(StrEnum):
    UPLOAD = ".yukibot-blueprint-upload-"
    DELETE = ".yukibot-blueprint-delete-"


_TRANSACTION_PREFIXES: Final = tuple(_Change)
_TRANSACTION_NAME: Final = re.compile(rf"^({'|'.join(map(re.escape, _TRANSACTION_PREFIXES))})[0-9a-f]{{32}}\Z")


class _LegacyOwner(BaseModel):
    uploaded_by_user_id: StrictInt


class _LegacyIndex(BaseModel):
    version: Literal[1]
    files: dict[str, _LegacyOwner]


class _FileVersion(NamedTuple):
    """Hard links and rollback renames change ctime even when the file is intact."""

    device: StrictInt
    inode: StrictInt
    size: StrictInt
    modified_ns: StrictInt

    @classmethod
    def from_stat(cls, info: stat_result) -> Self:
        return cls(info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


class _Owner(_LegacyOwner):
    model_config = ConfigDict(extra="forbid", frozen=True)
    file: _FileVersion

    @classmethod
    def for_file(cls, path: Path, user_id: int) -> Self:
        return cls(uploaded_by_user_id=user_id, file=_FileVersion.from_stat(_regular_file_stat(path)))


class _Index(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[2]
    owners: dict[str, _Owner | Literal["conflict"]]
    committed: str | None = Field(pattern=_TRANSACTION_NAME)

    def owner_id(self, name: str, info: stat_result) -> int | None:
        owner = self.owners.get(name)
        if isinstance(owner, _Owner) and owner.file == _FileVersion.from_stat(info):
            return owner.uploaded_by_user_id
        return None


class BlueprintPermissionError(PermissionError):
    """An actor lacks permission, independently of filesystem access."""


def _reject_link(path: Path) -> None:
    if path.is_symlink() or path.is_junction():
        raise RuntimeError(f"Unexpected link in blueprint storage: {path.name}")


def _regular_file_stat(path: Path) -> stat_result:
    info = path.stat(follow_symlinks=False)
    if not S_ISREG(info.st_mode):
        raise RuntimeError(f"Invalid blueprint file: {path.name}")
    return info


def _remaining_size(stream: BinaryIO) -> int:
    start = stream.tell()
    end = stream.seek(0, SEEK_END)
    stream.seek(start)
    return end - start


def _same_contents(left: Path, right: Path) -> bool:
    first, second = _regular_file_stat(left), _regular_file_stat(right)
    if samestat(first, second):
        return True
    if first.st_size != second.st_size:
        return False
    with left.open("rb") as a, right.open("rb") as b:
        while chunk := a.read(DEFAULT_BUFFER_SIZE):
            if chunk != b.read(len(chunk)):
                return False
        return not b.read(1)


class BlueprintStorage:
    """Every instance sharing a game directory also shares its lock and ownership index."""

    def __init__(self, mount: Path, *, logs: Path) -> None:
        self.mount = mount.absolute()
        self.logs = logs
        self.root = self.mount.with_name(f"{mount.name}-shared")
        self.shared = self.root / SHARED_SESSION
        self.index = self.root / "ownership.json"
        self._lock = self.root / ".blueprints.lock"
        self._pending_links = self.root / ".pending-links"
        self._ready = False

    @contextmanager
    def _locked(self, *, preparing: bool = False) -> Generator[None]:
        for path in (self.mount, self.root, self._lock):
            _reject_link(path)
        if not preparing and not self._lock.is_file():
            raise RuntimeError("Blueprint storage is unavailable.")
        with exclusive_file_lock(self._lock):
            if not preparing and not self._ready:
                raise RuntimeError("Blueprint storage has not been prepared.")
            _reject_link(self.shared)
            _reject_link(self.index)
            if not preparing and not self.shared.is_dir():
                raise RuntimeError("Missing shared blueprint directory.")
            yield

    def _save(self, index: _Index) -> None:
        atomic_write_bytes(self.index, index.model_dump_json().encode(), private=True)

    def _load(self) -> _Index:
        try:
            return _Index.model_validate_json(self.index.read_bytes())
        except FileNotFoundError as error:
            raise RuntimeError("Missing blueprint ownership index.") from error

    def _import_owners(self, files: dict[str, Path]) -> _Index:
        """Import all instances once. Old logs must never reclaim a deleted or reused name."""
        index = _Index(version=2, owners={}, committed=None)
        for folder in self.logs.iterdir():
            if not folder.is_dir(follow_symlinks=False):
                continue
            legacy = folder / _LEGACY_INDEX
            _reject_link(legacy)
            try:
                records = _LegacyIndex.model_validate_json(legacy.read_bytes())
            except FileNotFoundError:
                continue
            for file_id, entry in records.files.items():
                _, _, name = normalise_blueprint_file_id(file_id).partition("/")
                if name not in files:
                    continue
                owner = entry.uploaded_by_user_id
                previous = index.owners.get(name)
                if previous is None:
                    index.owners[name] = _Owner.for_file(files[name], owner)
                elif isinstance(previous, _Owner) and previous.uploaded_by_user_id != owner:
                    log.warning("Conflicting blueprint ownership for %s. Deletion requires sudo.", name)
                    index.owners[name] = _CONFLICT
        return index

    def _link(self, session: Path) -> None:
        if not session.is_symlink():
            session.symlink_to(self.shared, target_is_directory=True)
        elif not session.samefile(self.shared):
            raise RuntimeError(f"Unexpected blueprint session link: {session.name}")

    def prepare(self, sessions: Iterable[str] = ()) -> None:
        """Preflight collisions and persist ownership before removing any legacy file."""
        names = dict.fromkeys(validate_blueprint_session_name(name) for name in sessions)
        with self._locked(preparing=True):
            self._ready = False
            _reject_link(self._pending_links)
            # The staging directory is created only after the one-time import succeeds.
            initial = not self._pending_links.exists() and not self.index.exists()
            index = None if initial else self._load()
            self.mount.mkdir(parents=True, exist_ok=True)
            if initial:
                self.shared.mkdir(exist_ok=True)
            elif not self.shared.is_dir():
                raise RuntimeError("Missing shared blueprint directory.")
            self._recover(index)
            self._migrate_sessions(import_owners=initial)
            for name in names:
                self._link(self.mount / name)
            self._ready = True

    def _migrate_sessions(self, *, import_owners: bool) -> None:
        targets: dict[BlueprintFileKey, Path] = {}
        directories: list[Path] = []
        sources: list[Path] = []
        for session in self.mount.iterdir():
            if session.name.startswith("."):
                continue
            validate_blueprint_session_name(session.name)
            if session.is_symlink():
                self._link(session)
                continue
            if session.is_junction() or not session.is_dir():
                raise ValueError(f"Invalid blueprint session: {session.name}")
            directories.append(session)
            for source in session.iterdir():
                name = source.name
                if name.startswith(".") or not source.is_file(follow_symlinks=False):
                    raise ValueError(f"Invalid legacy blueprint file: {name}")
                previous = targets.setdefault(blueprint_file_key(name), source)
                if previous is not source and (previous.name != name or not _same_contents(previous, source)):
                    raise FileExistsError(f"Conflicting legacy blueprint: {name}")
                sources.append(source)

        existing = self._scan() if sources or import_owners else {}
        for key, source in targets.items():
            target = existing.get(key)
            if target is not None and (target.name != source.name or not _same_contents(target, source)):
                raise FileExistsError(f"Conflicting shared blueprint: {source.name}")
        if import_owners:
            self._save(self._import_owners({p.name: p for p in (targets | existing).values()}))

        # Stage each link before removing files. A restart can finish even if the
        # game no longer reports the session whose directory we just removed.
        self._pending_links.mkdir(mode=0o700, exist_ok=True)
        for session in directories:
            self._link(self._pending_links / session.name)
        for key, source in targets.items():
            if key not in existing:
                (self.shared / source.name).hardlink_to(source)
        for source in sources:
            target = self.shared / source.name
            if not _same_contents(source, target):
                raise RuntimeError(f"Blueprint changed during migration: {source.name}")
            source.unlink()
        for session in directories:
            session.rmdir()
        self._publish_links()

    def _publish_links(self) -> None:
        for pending in self._pending_links.iterdir():
            session = self.mount / validate_blueprint_session_name(pending.name)
            if not pending.is_symlink() or not pending.samefile(self.shared):
                raise RuntimeError(f"Invalid staged session link: {pending.name}")
            if session.is_symlink():
                self._link(session)
                pending.unlink()
            elif session.exists():
                raise FileExistsError(f"Blueprint session path already exists: {session.name}")
            else:
                pending.rename(session)

    def _scan(self) -> dict[BlueprintFileKey, Path]:
        """One directory traversal. Extensions ignore case, stems keep their exact spelling."""
        files: dict[BlueprintFileKey, Path] = {}
        for path in self.shared.iterdir():
            if path.name.startswith(".") or path.suffix.casefold() not in AppBlueprintFileType:
                continue
            if not path.info.is_file(follow_symlinks=False):
                raise RuntimeError(f"Invalid shared blueprint file: {path.name}")
            key = blueprint_file_key(path.name)
            if key in files:
                raise RuntimeError(f"Ambiguous blueprint filename: {path.name}")
            files[key] = path
        return files

    @staticmethod
    def _describe(path: Path, index: _Index, config: Path | None = None) -> AppBlueprintEntry:
        stat = _regular_file_stat(path)
        return AppBlueprintEntry(
            id=f"{SHARED_SESSION}/{path.name}", size_bytes=stat.st_size,
            modified_at=datetime.fromtimestamp(stat.st_mtime),
            uploaded_by_user_id=index.owner_id(path.name, stat),
            ownership_conflict=index.owners.get(path.name) == _CONFLICT,
            config_file=BlueprintStorage._describe(config, index) if config else None,
        )

    def _snapshot(self, *, write: bool) -> tuple[_Index, dict[BlueprintFileKey, Path]]:
        index = self._load()
        if write:
            self._recover(index)
        elif any(path.name != index.committed for path, _ in self._pending()):
            raise RuntimeError("Blueprint recovery required.")
        return index, self._scan()

    def catalogue(self) -> tuple[AppBlueprintEntry, ...]:
        with self._locked():
            index, files = self._snapshot(write=False)
            entries = (
                self._describe(path, index, files.get((stem, AppBlueprintFileType.CONFIG)))
                for (stem, kind), path in files.items() if kind is AppBlueprintFileType.MODULE
            )
            return tuple(sorted(entries, key=lambda entry: (entry.id.casefold(), entry.id)))

    def _pending(self) -> Generator[tuple[Path, _Change]]:
        for directory in self.root.iterdir():
            if not directory.name.startswith(_TRANSACTION_PREFIXES):
                continue
            _reject_link(directory)
            match = _TRANSACTION_NAME.fullmatch(directory.name)
            if match is None or not directory.is_dir():
                raise RuntimeError("Unrecognised blueprint transaction.")
            yield directory, _Change(match[1])

    def _recover(self, index: _Index | None) -> None:
        for directory, change in self._pending():
            if index is None:
                raise RuntimeError("Cannot recover blueprint files without the ownership index.")
            self._finish(directory, change, committed=index.committed == directory.name)

    def _finish(self, directory: Path, change: _Change, *, committed: bool) -> None:
        """Only roll back our own links. Keep recovery data if another writer intervened."""
        files = tuple(directory.iterdir())
        for staged in files:
            try:
                blueprint_file_key(staged.name)
            except ValueError as error:
                raise RuntimeError("Invalid staged blueprint filename.") from error
            if not staged.is_file(follow_symlinks=False):
                raise RuntimeError(f"Invalid staged blueprint: {staged.name}")
            if not committed:
                target = self.shared / staged.name
                _reject_link(target)
                if change is _Change.DELETE and target.exists() and not staged.samefile(target):
                    raise RuntimeError(f"Blueprint changed during recovery: {staged.name}")
        for staged in files:
            if not committed:
                target = self.shared / staged.name
                if change is _Change.UPLOAD:
                    if target.exists() and staged.samefile(target):
                        target.unlink()
                else:
                    try:
                        target.hardlink_to(staged)
                    except FileExistsError:
                        if not staged.samefile(target):
                            raise
            staged.unlink()
        directory.rmdir()

    @contextmanager
    def _transaction(self, index: _Index, change: _Change) -> Generator[Path]:
        """The atomic ownership replacement commits the files, even across a process restart."""
        directory = self.root / f"{change}{uuid4().hex}"
        directory.mkdir(mode=0o700)
        try:
            yield directory
            index.committed = directory.name
            self._save(index)
        except BaseException:
            # A signal can arrive after the atomic replace but before _save returns.
            self._finish(directory, change, committed=self._load().committed == directory.name)
            raise
        try:
            self._finish(directory, change, committed=True)
        except OSError:
            log.exception("Committed blueprint cleanup will be retried for %s", directory)

    def upload(
        self, pair: BlueprintUploadPair, source: BlueprintSource, config: BlueprintSource | None,
        *, actor_user_id: int, session_name: str = SHARED_SESSION,
    ) -> AppBlueprintEntry:
        if (pair.config_filename is None) != (config is None):
            raise ValueError("Blueprint config upload requires both a filename and source.")
        session = validate_blueprint_session_name(session_name)
        uploads = [(pair.module_filename, source)]
        if pair.config_filename is not None and config is not None:
            uploads.append((pair.config_filename, config))
        with self._locked():
            index, files = self._snapshot(write=True)
            for name, _ in uploads:
                if blueprint_file_key(name) in files:
                    raise FileExistsError(f"Blueprint file already exists: {name}")
            require_free_disk_space(self.shared, sum(
                stream.stat().st_size if isinstance(stream, Path) else _remaining_size(stream) for _, stream in uploads
            ))
            if session != SHARED_SESSION:
                self._link(self.mount / session)
            with self._transaction(index, _Change.UPLOAD) as directory:
                for name, stream in uploads:
                    staged = directory / name
                    with (stream.open("rb") if isinstance(stream, Path) else nullcontext(stream)) as data:
                        with staged.open("xb") as out:
                            shutil.copyfileobj(data, out)
                    index.owners[name] = _Owner.for_file(staged, actor_user_id)
                for name, _ in reversed(uploads):
                    target = self.shared / name
                    target.hardlink_to(directory / name)
                    files[blueprint_file_key(name)] = target
                module = self.shared / pair.module_filename
                return self._describe(module, index, files.get((module.stem, AppBlueprintFileType.CONFIG)))

    def delete(self, file_id: str, *, actor_user_id: int, actor_is_sudo: bool) -> AppBlueprintEntry:
        _, _, name = normalise_blueprint_file_id(file_id).partition("/")
        stem, kind = blueprint_file_key(name)
        with self._locked():
            index, files = self._snapshot(write=True)
            target = files.get((stem, kind))
            module = files.get((stem, AppBlueprintFileType.MODULE))
            if target is None or target.name != name or module is None:
                raise FileNotFoundError(f"Blueprint file or module does not exist: {name}")
            config = files.get((stem, AppBlueprintFileType.CONFIG))
            entry = self._describe(module, index, config)
            selected = entry.config_file if kind is AppBlueprintFileType.CONFIG else entry
            if selected is None or not selected.can_delete(actor_user_id, sudo=actor_is_sudo):
                raise BlueprintPermissionError("Only the uploader or a sudo user can delete this blueprint file.")
            paths = (module, config) if target == module and config is not None else (target,)
            with self._transaction(index, _Change.DELETE) as directory:
                for path in paths:
                    staged = path.rename(directory / path.name)
                    info = _regular_file_stat(staged)
                    if not actor_is_sudo and index.owner_id(path.name, info) != actor_user_id:
                        raise BlueprintPermissionError("Blueprint changed during deletion. Refresh the list and retry.")
                    index.owners.pop(path.name, None)
                return self._describe(module, index) if target != module else entry
