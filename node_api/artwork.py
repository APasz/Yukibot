"""Revision-checked instance artwork, stored only inside the installation."""

import hashlib
import os
import stat
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import NamedTuple

from fastapi import HTTPException

import ykart
from _file import FileStamp, atomic_write_bytes, has_linked_component
from apps._artwork import (
    ArtworkMapping, ArtworkSlot, ArtworkState, ArtworkUpload, BannerImage, Bindings, IconImage, ImageVersion,
    Revision, channel_values, validate_artwork,
)

_MAX_MAPPING_BYTES = 64 * 1024
_CHANGED = "Artwork changed. Reload before editing."
_METADATA_CACHE_SIZE = 64
_CANVAS_LOCKS = tuple(Lock() for _ in range(_METADATA_CACHE_SIZE))


def _stamp(directory: Path, path: Path) -> FileStamp | None:
    if has_linked_component(directory, path.parent):
        raise RuntimeError("Artwork cannot use linked paths.")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    # lstat checks the last component without following it.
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


def _canvas(path: Path, slot: ArtworkSlot, stamp: FileStamp) -> ykart.Canvas | None:
    """Concurrent layer requests must share a cold decode, including after eviction."""
    # Lock before the cache lookup. An lru_cache alone allows parallel misses.
    with _CANVAS_LOCKS[hash(path) % len(_CANVAS_LOCKS)]:
        return _decode_canvas(path, slot, stamp)


@lru_cache(maxsize=4)
def _decode_canvas(path: Path, slot: ArtworkSlot, stamp: FileStamp) -> ykart.Canvas | None:
    try:
        return validate_artwork(slot, _read(path, stamp, ykart.MAX_PACKAGE_BYTES))
    except ValueError:
        return None


def _invalid_revision(identity: str, stamp: FileStamp) -> str:
    """A damaged file can still be replaced conditionally without exposing its contents."""
    return hashlib.sha256(f"invalid:{identity}:{stamp}".encode()).hexdigest()


def _known_channels(bindings: Bindings, channels: tuple[str, ...]) -> bool:
    return {binding.channel for binding in bindings}.issubset(channels)


def _unbound(slot: ArtworkSlot, canvas: ykart.Canvas) -> ArtworkState:
    return ArtworkState(
        slot=slot, revision=canvas.identity, identity=canvas.identity, digests=canvas.digests,
        inline_svg_sources=canvas.inline_svg_sources, manifest=canvas.manifest, channels=canvas.channels, bindings=(),
    )


@lru_cache(maxsize=_METADATA_CACHE_SIZE)
def _metadata(path: Path, slot: ArtworkSlot, stamp: FileStamp) -> ArtworkState | None:
    """Live status should not cycle through the much smaller decoded image cache."""
    canvas = _canvas(path, slot, stamp)
    return _unbound(slot, canvas) if canvas else None


@lru_cache(maxsize=_METADATA_CACHE_SIZE)
def _mapping(path: Path, stamp: FileStamp, identity: ImageVersion, channels: tuple[str, ...]) -> ArtworkMapping | None:
    """Validate and fingerprint a binding file once per canvas and file change."""
    try:
        mapping = ArtworkMapping.model_validate_json(_read(path, stamp, _MAX_MAPPING_BYTES))
    except ValueError:
        return None
    if mapping.revision != identity or not _known_channels(mapping.bindings, channels):
        return None
    revision = hashlib.sha256(mapping.model_dump_json().encode()).hexdigest()
    return mapping.model_copy(update={"revision": revision})


class ArtworkSnapshot(NamedTuple):
    state: ArtworkState
    source: ArtworkState | None
    stamp: FileStamp | None


class InstanceArtwork:
    def __init__(self, directory: Path, slot: ArtworkSlot) -> None:
        self.directory = directory
        self.slot = slot
        self.path = directory / ".yukibot" / f"{slot.value}.ykart"

    def _mapping_path(self, identity: str) -> Path:
        return self.path.parent / "banner.channels" / f"{identity}.json"

    def _bound(self, state: ArtworkState) -> ArtworkState:
        if self.slot is not ArtworkSlot.BANNER or not state.channels:
            return state
        path = self._mapping_path(state.revision)
        stamp = _stamp(self.directory, path)
        if stamp is None:
            return state
        mapping = _mapping(path, stamp, state.revision, state.channels)
        if mapping is None:
            return state.model_copy(update={
                "revision": _invalid_revision(state.revision, stamp), "problem": "invalid_mapping",
            })
        return state.model_copy(update={"revision": mapping.revision, "bindings": mapping.bindings})

    def _empty(self, *, damaged: FileStamp | None = None) -> ArtworkState:
        return ArtworkState(
            slot=self.slot, revision="none" if damaged is None else _invalid_revision(self.slot.value, damaged),
            identity=None, digests=(), inline_svg_sources=(), manifest=None, channels=(), bindings=(),
            problem="invalid_package" if damaged else None,
        )

    def _installed(self) -> ArtworkSnapshot | None:
        stamp = _stamp(self.directory, self.path)
        if stamp is None:
            return None
        source = _metadata(self.path, self.slot, stamp)
        state = self._bound(source) if source else self._empty(damaged=stamp)
        return ArtworkSnapshot(state, source, stamp)

    def read(self) -> ArtworkSnapshot:
        return self._installed() or ArtworkSnapshot(self._empty(), None, None)

    def display_state(self) -> ArtworkState | None:
        """A missing or damaged override must never prevent an app status update."""
        try:
            snapshot = self._installed()
        except (OSError, RuntimeError, HTTPException):
            # The management endpoints report storage and revision errors directly.
            return None
        return snapshot.state if snapshot and not snapshot.state.problem else None

    def layer(self, stamp: FileStamp, index: int) -> bytes:
        """Read from the exact installation that authorised the layer digest."""
        canvas = _canvas(self.path, self.slot, stamp)
        if canvas is None:
            raise HTTPException(412, _CHANGED)
        return canvas.images[index]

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
            next_state = self._bound(_unbound(self.slot, change.canvas))
            self.path.parent.mkdir(exist_ok=True)
            atomic_write_bytes(self.path, change.package, before_replace=recheck)
            return next_state

        source = current.source
        if source is None or self.slot is not ArtworkSlot.BANNER:
            raise ValueError("Channel mappings require a custom banner.")
        if not _known_channels(change.bindings, source.channels):
            raise ValueError("Select channels declared by this banner.")
        path = self._mapping_path(source.revision)
        _stamp(self.directory, path)
        if change.bindings:
            mapping = ArtworkMapping(revision=source.revision, bindings=change.bindings)
            path.parent.mkdir(exist_ok=True)
            atomic_write_bytes(path, mapping.model_dump_json().encode(), before_replace=recheck)
        else:
            path.unlink(missing_ok=True)
        return self._bound(source)


def icon_image(directory: Path) -> IconImage | None:
    state = InstanceArtwork(directory, ArtworkSlot.ICON).display_state()
    if not state or not state.manifest:
        return None
    return IconImage(revision=state.revision, digest=state.digests[0], opacity=state.manifest.layers[0].opacity)


def workspace_images(
    directory: Path, running: bool, player_count: int | None,
) -> tuple[IconImage | None, BannerImage | None]:
    icon = icon_image(directory)
    state = InstanceArtwork(directory, ArtworkSlot.BANNER).display_state()
    if not state or not state.identity:
        return icon, None
    values = channel_values(state.bindings, running=running, player_count=player_count) if state.bindings else {}
    return icon, BannerImage(identity=state.identity, revision=state.revision, values=values)
