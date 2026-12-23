"""File-backed save imports. Prepared content is never written into a live destination."""

from __future__ import annotations

from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import shutil
import stat
from typing import BinaryIO
import zipfile
import zlib

from archive_safety import ArchiveMemberLayoutValidator, validated_zip_entries
import config
from ._save_models import FileImport, SaveDestination
from ._save_transactions import commit_saves


@dataclass(frozen=True, slots=True)
class PreparedSave:
    """An inspected upload with a game-specific installer owned by its staging directory."""

    suggested: SaveDestination
    install: Callable[[SaveDestination, Mapping[str, str]], None]
    includes_save: bool = True
    includes_terrain: bool = False
    matching_terrain: bool = False


def file_import(root: Path, files: Mapping[Path, tuple[Path, str]], *, includes_save: bool = True) -> PreparedSave:
    def install(destination: SaveDestination, replacements: Mapping[str, str]) -> None:
        if not isinstance(destination, FileImport):
            raise ValueError("This upload uses fixed filenames.")
        commit_saves(files, root=root, replacements=replacements)

    return PreparedSave(FileImport(), install, includes_save=includes_save)


type SaveZipEntries = list[tuple[zipfile.ZipInfo, PurePosixPath]]


def _validated_members(archive: zipfile.ZipFile) -> SaveZipEntries:
    entries = validated_zip_entries(archive, archive_label="Save upload", limits=config.NODE_API_SAVE_ARCHIVE_LIMITS)
    layout = ArchiveMemberLayoutValidator(archive_label="Save upload")
    for member, path in entries:
        if member.flag_bits & 1:
            raise ValueError("Encrypted save archives are unsupported.")
        if member.is_dir() and member.file_size:
            raise ValueError("Save archive directories cannot contain file data.")
        if member.create_system == 3 and stat.S_IFMT(member.external_attr >> 16) not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise ValueError("Save archives cannot contain links or special files.")
        layout.add(path, is_directory=member.is_dir())
    return entries


@contextmanager
def open_save_archive(source: Path | BinaryIO) -> Generator[tuple[zipfile.ZipFile, SaveZipEntries]]:
    """Validate and consume the same ZIP directory, including for large multipart streams."""
    try:
        with zipfile.ZipFile(source) as archive:
            yield archive, _validated_members(archive)
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError) as error:
        raise ValueError("Invalid, damaged or unsupported save ZIP archive.") from error


def extract_save_member(archive: zipfile.ZipFile, member: zipfile.ZipInfo, target: Path) -> None:
    if member.is_dir():
        target.mkdir(parents=True, exist_ok=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with archive.open(member) as source, target.open("xb") as output:
        shutil.copyfileobj(source, output, length=1024**2)


def save_archive_root(entries: SaveZipEntries, markers: frozenset[str]) -> PurePosixPath:
    """A single save may be loose or wrapped in a top-level folder."""
    roots = {
        path.parent for member, path in entries
        if member.file_size and not member.is_dir() and path.name in markers and len(path.parts) <= 2
    }
    if len(roots) != 1:
        raise ValueError(f"Expected one save root containing a non-empty {' or '.join(sorted(markers))}.")
    root, = roots
    if any(not path.is_relative_to(root) for _, path in entries):
        raise ValueError("Save archive contains files outside the save root.")
    return root


def same_terrain(existing: Path, prepared: Path) -> bool:
    """A matching name alone is insufficient to reuse a generated world."""
    def files(root: Path) -> set[Path]:
        result: set[Path] = set()
        for directory, dirs, names in root.walk(on_error=raise_walk_error):
            for name in (*dirs, *names):
                path = directory / name
                if path.is_symlink() or path.is_junction():
                    raise ValueError("Terrain cannot contain links.")
            result.update((directory / name).relative_to(root) for name in names)
        return result

    def identical(relative: Path) -> bool:
        left, right = existing / relative, prepared / relative
        if not left.is_file() or left.stat().st_size != right.stat().st_size:
            return False
        with left.open("rb") as first, right.open("rb") as second:
            while chunk := first.read(1024**2):
                if chunk != second.read(len(chunk)):
                    return False
            return not second.read(1)

    if not existing.is_dir() or existing.is_symlink() or existing.is_junction():
        return False
    paths = files(existing)
    return paths == files(prepared) and all(identical(path) for path in paths)


def raise_walk_error(error: OSError) -> None:
    raise error
