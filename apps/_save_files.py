from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path

from _file import rename_stable_file_revision
from ._save_models import SaveKind


class SaveApiUnavailable(RuntimeError):
    """The running game could not provide a usable save API response."""


class AppSaveRootMode(StrEnum):
    SELF = "self"
    CHILDREN = "children"


class AppSaveEntryKind(StrEnum):
    FILE = "file"
    DIRECTORY = "directory"


@dataclass(frozen=True, slots=True)
class AppSaveRoot:
    id: str
    label: str
    path: Path
    mode: AppSaveRootMode
    recursive: bool = False
    suffixes: frozenset[str] = frozenset()
    include_files: bool = True
    include_directories: bool = True
    role: SaveKind = SaveKind.SAVE

    def __post_init__(self) -> None:
        if not self.id or "/" in self.id or self.id in {".", ".."}:
            raise ValueError(f"Invalid save root id: {self.id!r}")
        if not self.label.strip():
            raise ValueError("Save root label must not be empty.")

    def entry_id(self, relative_path: str) -> str:
        return f"{self.id}/{relative_path}"

    @property
    def resolved_path(self) -> Path:
        return self.path.resolve()


@dataclass(frozen=True, slots=True)
class AppSaveEntry:
    id: str
    label: str
    relative_path: str
    root_id: str
    root_label: str
    kind: AppSaveEntryKind
    size_bytes: int
    modified_at: datetime
    path: Path | None = None
    role: SaveKind = SaveKind.SAVE
    world: str | None = None
    selection: str | None = None
    warning: str | None = None
    unavailable_reason: str | None = None
    storage_revision: str | None = None
    changed_ns: int | None = None


def _save_children(directory: Path, recursive: bool) -> Iterator[tuple[Path, os.stat_result]]:
    """Prune hidden staging trees and links before descending into them."""
    pending = [directory]
    while pending:
        parent = pending.pop()
        try:
            children = os.scandir(parent)
        except FileNotFoundError:
            continue
        with children:
            for entry in children:
                if entry.name.startswith(".") or entry.is_junction():
                    continue
                path = parent / entry.name
                try:
                    # Windows DirEntry.stat omits the file identity used by save revisions.
                    info = path.lstat()
                except FileNotFoundError:
                    continue
                if recursive and stat.S_ISDIR(info.st_mode):
                    pending.append(path)
                yield path, info


def list_app_save_files(roots: tuple[AppSaveRoot, ...]) -> tuple[AppSaveEntry, ...]:
    files: list[AppSaveEntry] = []
    for root in roots:
        if root.path.is_symlink() or root.path.is_junction():
            continue
        root_path = root.resolved_path
        try:
            info = root_path.lstat()
        except FileNotFoundError:
            continue
        if root.mode is AppSaveRootMode.SELF or not stat.S_ISDIR(info.st_mode):
            if _root_allows_path(root, root_path, info):
                files.append(describe_app_save_path(root=root, path=root_path, relative_path=root_path.name, info=info))
            continue
        for path, info in _save_children(root_path, root.recursive):
            if not _root_allows_path(root, path, info) or not path.resolve().is_relative_to(root_path):
                continue
            files.append(describe_app_save_path(
                root=root, path=path, relative_path=path.relative_to(root_path).as_posix(), info=info,
            ))
    files.sort(key=lambda item: (item.root_label.casefold(), item.relative_path.casefold()))
    return tuple(files)


def _root_allows_path(root: AppSaveRoot, path: Path, info: os.stat_result) -> bool:
    if stat.S_ISREG(info.st_mode):
        return root.include_files and (not root.suffixes or path.suffix.casefold() in root.suffixes)
    return root.include_directories and stat.S_ISDIR(info.st_mode)


def describe_app_save_path(
    *, root: AppSaveRoot, path: Path, relative_path: str, selection: str | None = None, world: str | None = None,
    warning: str | None = None, role: SaveKind | None = None, info: os.stat_result | None = None,
) -> AppSaveEntry:
    if info is None:
        info = path.lstat()
    is_directory = stat.S_ISDIR(info.st_mode)
    return AppSaveEntry(
        id=root.entry_id(relative_path),
        label=path.name,
        relative_path=relative_path,
        root_id=root.id,
        root_label=root.label,
        kind=AppSaveEntryKind.DIRECTORY if is_directory else AppSaveEntryKind.FILE,
        size_bytes=0 if is_directory else info.st_size,
        storage_revision=None if is_directory else rename_stable_file_revision(info),
        modified_at=datetime.fromtimestamp(info.st_mtime, timezone.utc),
        changed_ns=info.st_ctime_ns,
        path=path,
        selection=selection,
        world=world,
        role=root.role if role is None else role,
        warning=warning,
    )
