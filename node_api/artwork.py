"""Revision-checked instance artwork, stored only inside the installation."""

import hashlib
import os
import stat
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from fastapi import HTTPException

import ykart
from _file import FileStamp, atomic_write_bytes, has_linked_component
from apps._artwork import ArtworkMapping, ArtworkSlot, ArtworkState, ArtworkUpload, Bindings, Revision, validate_artwork

_MAX_MAPPING_BYTES = 64 * 1024
_CHANGED = "Artwork changed. Reload before editing."


def _stamp(directory: Path, path: Path) -> FileStamp | None:
    if has_linked_component(directory, path):
        raise RuntimeError("Artwork cannot use linked paths.")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise RuntimeError("Artwork must be a regular, unlinked file.")
    return FileStamp.from_stat(info)


def _read(path: Path, stamp: FileStamp, limit: int) -> bytes:
    if stamp.size > limit:
        raise ValueError("Stored artwork exceeds the size limit.")
    with path.open("rb") as handle:
        if FileStamp.from_stat(os.fstat(handle.fileno())) != stamp:
            raise HTTPException(412, _CHANGED)
        data = handle.read(stamp.size + 1)
        if len(data) != stamp.size or FileStamp.from_stat(os.fstat(handle.fileno())) != stamp:
            raise HTTPException(412, _CHANGED)
        return data


@lru_cache(maxsize=4)
def _canvas(path: Path, slot: ArtworkSlot, stamp: FileStamp) -> ykart.Canvas | None:
    """Only decode assets when the underlying file changes."""
    try:
        return validate_artwork(slot, _read(path, stamp, ykart.MAX_PACKAGE_BYTES))
    except ValueError:
        return None


@lru_cache(maxsize=64)
def _mapping(path: Path, stamp: FileStamp) -> ArtworkMapping | None:
    try:
        return ArtworkMapping.model_validate_json(_read(path, stamp, _MAX_MAPPING_BYTES))
    except ValueError:
        return None


def _invalid_revision(identity: str, stamp: FileStamp) -> str:
    """A damaged file can still be replaced conditionally without exposing its contents."""
    return hashlib.sha256(f"invalid:{identity}:{stamp}".encode()).hexdigest()


def _known_channels(bindings: Bindings, canvas: ykart.Canvas) -> bool:
    return {binding.channel for binding in bindings}.issubset(canvas.channels)


class ArtworkSnapshot(NamedTuple):
    state: ArtworkState
    canvas: ykart.Canvas | None


class InstanceArtwork:
    def __init__(self, directory: Path, slot: ArtworkSlot) -> None:
        self.directory = directory
        self.slot = slot
        self.path = directory / ".yukibot" / f"{slot.value}.ykart"

    def _mapping_path(self, canvas: ykart.Canvas) -> Path:
        return self.path.parent / "banner.channels" / f"{canvas.identity}.json"

    def _state(self, canvas: ykart.Canvas) -> ArtworkState:
        bindings: Bindings = ()
        revision = canvas.identity
        problem = None
        if self.slot is ArtworkSlot.BANNER and canvas.channels:
            path = self._mapping_path(canvas)
            if stamp := _stamp(self.directory, path):
                mapping = _mapping(path, stamp)
                if mapping is None or mapping.revision != canvas.identity or not _known_channels(mapping.bindings, canvas):
                    revision = _invalid_revision(canvas.identity, stamp)
                    problem = "invalid_mapping"
                else:
                    revision = hashlib.sha256(mapping.model_dump_json().encode()).hexdigest()
                    bindings = mapping.bindings
        return ArtworkState(
            slot=self.slot, revision=revision, manifest=canvas.manifest, channels=canvas.channels,
            bindings=bindings, problem=problem,
        )

    def _empty(self, *, damaged: FileStamp | None = None) -> ArtworkState:
        return ArtworkState(
            slot=self.slot, revision="none" if damaged is None else _invalid_revision(self.slot.value, damaged),
            manifest=None, channels=(), bindings=(), problem="invalid_package" if damaged else None,
        )

    def read(self) -> ArtworkSnapshot:
        stamp = _stamp(self.directory, self.path)
        if stamp is None:
            return ArtworkSnapshot(self._empty(), None)
        canvas = _canvas(self.path, self.slot, stamp)
        if canvas is None:
            return ArtworkSnapshot(self._empty(damaged=stamp), None)
        return ArtworkSnapshot(self._state(canvas), canvas)

    def change(self, revision: Revision, change: ArtworkUpload | ArtworkMapping | None) -> ArtworkState:
        """Publish inside the manager's instance reservation. Reset keeps saved bindings."""
        def checked() -> ArtworkSnapshot:
            current = self.read()
            if revision != current.state.revision:
                raise HTTPException(412, _CHANGED)
            return current

        def recheck() -> None:
            checked()

        current = checked()
        if change is None:
            self.path.unlink(missing_ok=True)
            return self._empty()
        if isinstance(change, ArtworkUpload):
            next_state = self._state(change.canvas)
            self.path.parent.mkdir(exist_ok=True)
            atomic_write_bytes(self.path, change.package, before_replace=recheck)
            return next_state

        canvas = current.canvas
        if canvas is None or self.slot is not ArtworkSlot.BANNER:
            raise ValueError("Channel mappings require a custom banner.")
        if not _known_channels(change.bindings, canvas):
            raise ValueError("Select channels declared by this banner.")
        path = self._mapping_path(canvas)
        _stamp(self.directory, path)
        if change.bindings:
            mapping = ArtworkMapping(revision=canvas.identity, bindings=change.bindings)
            path.parent.mkdir(exist_ok=True)
            atomic_write_bytes(path, mapping.model_dump_json().encode(), before_replace=recheck)
        else:
            path.unlink(missing_ok=True)
        return self._state(canvas)
