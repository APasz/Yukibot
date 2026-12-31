"""Read the game's rendered map tiles directly from the selected save."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import struct
import threading
import time
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, cast

from pydantic import TypeAdapter

from _file import FileStamp, optional_file_stamp
from apps._node_api import matches_etag
from apps._map_models import (
    MAX_MAP_ZOOM, MAX_TILE_INDEX, MAX_TILE_SIZE, MIN_TILE_INDEX, MIN_TILE_SIZE, TILE_INDEX, TILE_NAME_PATTERN,
    MapAsset, MapCoordinate, MapIndexedTile, MapManifest, MapPlayer, MapPlayerList, MapPlayerTrackerSettings,
    MapReadiness, MapTileIndexResponse, MapTileRange, MapWorldSettings, MapWorldSummary, MapZoomSettings,
)
from apps._profile_models import ProfileIdentity

SEVENDAYS_PLAYER_POLL_INTERVAL_SECONDS: Final = 5.0
SEVENDAYS_PLAYER_SNAPSHOT_MAX_AGE_SECONDS: Final = 3 * SEVENDAYS_PLAYER_POLL_INTERVAL_SECONDS
_VIEWPORT = TypeAdapter(MapTileIndexResponse)
_TILE_NAME = re.compile(TILE_NAME_PATTERN)
_PNG_HEADER = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
_PNG_HEADER_SIZE = 33
_PNG_END = b"\x00\x00\x00\x00IEND\xaeB`\x82"
_MAP_DISCOVERY_INTERVAL_SECONDS = 2.0
MAP_TILE_UPDATE_INTERVAL_SECONDS = 15.0
_MAX_METADATA_BYTES = 16 * 1024
log = logging.getLogger(__name__)


def _revision(signature: FileStamp) -> str:
    return "-".join(f"{part:x}" for part in signature)


@dataclass(frozen=True, slots=True)
class MapTileIndex:
    """Validated tile revisions; PNG contents remain on disk."""

    tiles: dict[tuple[int, int, int], FileStamp] = field(default_factory=dict)
    bounds: tuple[MapCoordinate, MapCoordinate] | None = None

    def viewport_response(self, area: MapTileRange) -> tuple[bytes, str]:
        tiles: list[MapIndexedTile] = [
            {"x": x, "y": y, "revision": _revision(signature)}
            for x in range(area.min_x, area.max_x + 1)
            for y in range(area.min_y, area.max_y + 1)
            if (signature := self.tiles.get((area.zoom, x, y))) is not None
        ]
        content = _VIEWPORT.dump_json({"zoom": area.zoom, "tiles": tiles, "bounds": self.bounds})
        return content, f'"{hashlib.sha256(content).hexdigest()}"'


@dataclass(frozen=True, slots=True)
class SevenDaysMap:
    save: Path
    root: Path
    world_id: str
    display_name: str
    tile_size: int
    max_zoom: int
    initial_zoom: int
    center: MapCoordinate
    sample_tile: Path
    root_identity: tuple[int, int]

    @classmethod
    def load(cls, *, save: Path, world_id: str) -> SevenDaysMap | None:
        save = save.resolve()
        root = (save / "map").resolve()
        if not root.is_dir():
            return None
        if not root.is_relative_to(save):
            raise ValueError("7D2D map directory is outside the selected save.")
        info = root.stat()
        metadata = _contained_path(root, root / "mapinfo.json")
        if not metadata.is_file():
            return None
        with metadata.open("rb") as stream:
            content = stream.read(_MAX_METADATA_BYTES + 1)
        if len(content) > _MAX_METADATA_BYTES:
            raise ValueError("7D2D mapinfo.json exceeds the metadata size limit.")
        raw = cast(object, json.loads(content.decode("utf-8-sig")))
        if not isinstance(raw, dict):
            raise ValueError("7D2D mapinfo.json must be an object.")
        payload = cast(dict[str, object], raw)
        tile_size = payload.get("blockSize")
        max_zoom = payload.get("maxZoom")
        if type(tile_size) is not int or not MIN_TILE_SIZE <= tile_size <= MAX_TILE_SIZE or tile_size & (tile_size - 1):
            raise ValueError(f"7D2D map blockSize must be a power of two between {MIN_TILE_SIZE} and {MAX_TILE_SIZE}.")
        if type(max_zoom) is not int or not 0 <= max_zoom <= MAX_MAP_ZOOM:
            raise ValueError(f"7D2D map maxZoom must be between 0 and {MAX_MAP_ZOOM}.")
        preferred_zoom = max(0, max_zoom - 2)
        zoom_levels = (preferred_zoom, *(zoom for zoom in range(max_zoom, -1, -1) if zoom != preferred_zoom))
        for zoom in zoom_levels:
            scale = tile_size * (1 << (max_zoom - zoom))
            for column, row, tile in _tiles_at_zoom(root, zoom):
                if _validated_tile_stamp(tile, tile_size) is None:
                    continue
                return cls(
                    save=save,
                    root=root,
                    world_id=world_id,
                    display_name=f"{save.parent.name} / {save.name}",
                    tile_size=tile_size,
                    max_zoom=max_zoom,
                    initial_zoom=zoom,
                    center=MapCoordinate(x=(column + 0.5) * scale, z=(row + 0.5) * scale),
                    sample_tile=Path(tile),
                    root_identity=(info.st_dev, info.st_ino),
                )
        return None

    def root_is_current(self) -> bool:
        """A moved directory can keep both the metadata and sample file stamps intact."""
        selected = self.save / "map"
        if selected != self.root and selected.resolve() != self.root:
            return False
        try:
            info = self.root.lstat()
        except FileNotFoundError:
            return False
        return (info.st_dev, info.st_ino) == self.root_identity

    def read_tile(self, *, zoom: int, tile_name: str) -> bytes:
        content, _ = self.read_tile_result(zoom=zoom, tile_name=tile_name)
        assert content is not None
        return content

    def read_tile_result(
        self, *, zoom: int, tile_name: str, if_none_match: str | None = None,
    ) -> tuple[bytes | None, str]:
        match = _TILE_NAME.fullmatch(tile_name)
        if match is None or type(zoom) is not int or not 0 <= zoom <= self.max_zoom:
            raise ValueError("Invalid 7D2D map tile coordinates.")
        x, y = map(_parse_index, match.groups())
        if x is None or y is None:
            raise ValueError("Invalid 7D2D map tile coordinates.")
        # The game numbers rows northward; Leaflet numbers them southward.
        path = _contained_path(self.root, self.root / str(zoom) / str(x) / f"{-y - 1}.png")
        if not path.is_file():
            raise FileNotFoundError("This map tile has not been rendered.")
        with path.open("rb") as stream:
            signature = FileStamp.from_stat(os.fstat(stream.fileno()))
            if not _valid_tile_size(signature.size, self.tile_size):
                raise OSError("7D2D map tile has an invalid file size.")
            etag = f'"{_revision(signature)}"'
            if matches_etag(if_none_match, etag):
                return None, etag
            content = stream.read(signature.size)
            if len(content) != signature.size or signature != FileStamp.from_stat(os.fstat(stream.fileno())):
                raise OSError("7D2D map tile changed while being read; retry shortly.")
        if not _complete_tile(content[:_PNG_HEADER_SIZE], content[-len(_PNG_END):], self.tile_size):
            raise OSError("7D2D map tile is incomplete or invalid; waiting for it to be rendered again.")
        return content, etag

    def tile_index(self, previous: MapTileIndex | None = None) -> MapTileIndex:
        tiles: dict[tuple[int, int, int], FileStamp] = {}
        bounds = None
        # Only the most detailed populated level determines the explored bounds.
        for zoom in range(self.max_zoom, -1, -1):
            min_x = min_z = float("inf")
            max_x = max_z = float("-inf")
            for x, row, path in _tiles_at_zoom(self.root, zoom):
                key = (zoom, x, -row - 1)
                signature = previous.tiles.get(key) if previous is not None else None
                if signature is None or optional_file_stamp(path) != signature:
                    # Keep the last good revision while the game is rewriting a PNG.
                    signature = _validated_tile_stamp(path, self.tile_size) or signature
                    if signature is None:
                        continue
                tiles[key] = signature
                if bounds is None:
                    min_x, min_z = min(min_x, x), min(min_z, row)
                    max_x, max_z = max(max_x, x), max(max_z, row)
            if bounds is None and tiles:
                scale = self.tile_size * (1 << (self.max_zoom - zoom))
                bounds = (
                    MapCoordinate(x=min_x * scale, z=min_z * scale),
                    MapCoordinate(x=(max_x + 1) * scale, z=(max_z + 1) * scale),
                )
        return MapTileIndex(tiles=tiles, bounds=bounds)


def _tiles_at_zoom(root: Path, zoom: int) -> Iterator[tuple[int, int, str]]:
    """Reuse scandir paths for regular files, resolving directories and symlinks inside the map."""
    level = _contained_path(root, root / str(zoom))
    try:
        columns = os.scandir(level)
    except (FileNotFoundError, NotADirectoryError):
        return
    with columns:
        for column in columns:
            x = _parse_index(column.name)
            if x is None or not column.is_dir():
                continue
            column_path = _contained_path(root, Path(column.path))
            try:
                entries = os.scandir(column_path)
            except (FileNotFoundError, NotADirectoryError):
                continue
            with entries:
                for entry in entries:
                    if not entry.name.endswith(".png"):
                        continue
                    row = _parse_index(entry.name[:-4])
                    if row is None or not entry.is_file():
                        continue
                    path = entry.path
                    if entry.is_symlink():
                        path = str(_contained_path(root, Path(path)))
                    yield x, row, path


def _contained_path(root: Path, path: Path) -> Path:
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("7D2D map path is outside the rendered map directory.")
    return resolved


def _parse_index(value: str) -> int | None:
    if TILE_INDEX.fullmatch(value) is None:
        return None
    index = int(value)
    return index if MIN_TILE_INDEX <= index <= MAX_TILE_INDEX else None


def _valid_tile_size(size: int, tile_size: int) -> bool:
    # Allow uncompressed 16-bit RGBA data plus PNG/zlib framing overhead.
    return 57 <= size <= tile_size * tile_size * 8 + 65536


def _complete_tile(header: bytes, tail: bytes, tile_size: int) -> bool:
    return (
        len(header) == _PNG_HEADER_SIZE
        and header.startswith(_PNG_HEADER)
        and struct.unpack(">II", header[16:24]) == (tile_size, tile_size)
        and zlib.crc32(header[12:29]) == struct.unpack(">I", header[29:])[0]
        and tail == _PNG_END
    )


def _validated_tile_stamp(path: str, tile_size: int) -> FileStamp | None:
    try:
        # Only the PNG header and trailer are needed, even on a cold index scan.
        with open(path, "rb", buffering=0) as stream:
            stamp = FileStamp.from_stat(os.fstat(stream.fileno()))
            if not _valid_tile_size(stamp.size, tile_size):
                return None
            header = stream.read(_PNG_HEADER_SIZE)
            stream.seek(stamp.size - len(_PNG_END))
            if not _complete_tile(header, stream.read(len(_PNG_END)), tile_size):
                return None
            return stamp if stamp == FileStamp.from_stat(os.fstat(stream.fileno())) else None
    except FileNotFoundError:
        return None


@dataclass(frozen=True, slots=True)
class SevenDaysPlayer:
    entity_id: int
    name: str
    position: MapCoordinate | None
    identities: tuple[ProfileIdentity, ...] = ()


@dataclass(frozen=True, slots=True)
class SevenDaysPlayerSnapshot:
    players: tuple[SevenDaysPlayer, ...]
    save: Path | None
    updated_at: float

    @property
    def remaining_seconds(self) -> float:
        return max(0.0, SEVENDAYS_PLAYER_SNAPSHOT_MAX_AGE_SECONDS - (time.monotonic() - self.updated_at))


class SevenDaysMapProvider:
    """Resolve the configured save and share discovery and tile revisions across readers."""

    def __init__(
        self, selection: Callable[[], MapReadiness | tuple[Path, str]],
        players: Callable[[Path], SevenDaysPlayerSnapshot | None],
    ) -> None:
        self._selection = selection
        self._players = players
        self._lock = threading.Lock()
        self._index_lock = threading.Lock()
        self._identity: tuple[Path, str] | None = None
        self._metadata_signature: FileStamp | None = None
        self._sample_signature: FileStamp | None = None
        self._map: SevenDaysMap | None = None
        self._expires_at = 0.0
        self._index_identity: tuple[Path, tuple[int, int], str, int, int] | None = None
        self._index = MapTileIndex()
        self._index_expires_at = 0.0

    def state(self) -> tuple[MapReadiness, SevenDaysMap | None]:
        selection = self._selection()
        if isinstance(selection, MapReadiness):
            return selection, None
        save, world_id = selection
        rendered = self._load(save=save, world_id=world_id)
        if rendered is None:
            return MapReadiness.WAITING_FOR_TILES, None
        return MapReadiness.READY, rendered

    def manifest(self) -> MapManifest:
        readiness, rendered = self.state()
        if rendered is None:
            return MapManifest(readiness=readiness, initial_world_name=None, worlds=())
        world = MapWorldSummary(name=rendered.world_id, display_name=rendered.display_name)
        return MapManifest(readiness=readiness, initial_world_name=world.name, worlds=(world,))

    def validate_world(self, world_name: str) -> None:
        self._world(world_name)

    def _world(self, world_name: str) -> SevenDaysMap:
        _, rendered = self.state()
        if rendered is None or rendered.world_id != world_name:
            raise FileNotFoundError("The requested map is unavailable for the selected save.")
        return rendered

    def settings(self, world_name: str) -> MapWorldSettings:
        rendered = self._world(world_name)
        bounds = self.tile_index(rendered).bounds
        center = rendered.center if bounds is None else MapCoordinate(
            x=(bounds[0].x + bounds[1].x) / 2, z=(bounds[0].z + bounds[1].z) / 2,
        )
        return MapWorldSettings(
            zoom=MapZoomSettings(max=rendered.max_zoom, initial=rendered.initial_zoom, extra=2),
            center=center, bounds=bounds, tile_size=rendered.tile_size, north_positive=True,
            player_tracker=MapPlayerTrackerSettings(
                update_interval=SEVENDAYS_PLAYER_POLL_INTERVAL_SECONDS,
                max_age_seconds=SEVENDAYS_PLAYER_SNAPSHOT_MAX_AGE_SECONDS,
            ),
            tiles_update_interval=MAP_TILE_UPDATE_INTERVAL_SECONDS,
        )

    def players(self, world_name: str) -> MapPlayerList:
        rendered = self._world(world_name)
        snapshot = self._players(rendered.save)
        if snapshot is None:
            return MapPlayerList(players=(), max_age_seconds=0)
        return MapPlayerList(
            players=tuple(
                MapPlayer(id=str(player.entity_id), name=player.name, x=player.position.x, z=player.position.z)
                for player in snapshot.players if player.position is not None
            ),
            max_age_seconds=snapshot.remaining_seconds,
        )

    def tile(self, world_name: str, zoom: int, tile_name: str, if_none_match: str | None = None) -> MapAsset:
        rendered = self._world(world_name)
        return rendered.read_tile_result(zoom=zoom, tile_name=tile_name, if_none_match=if_none_match)

    def viewport(
        self, world_name: str, area: MapTileRange, if_none_match: str | None = None,
    ) -> MapAsset:
        rendered = self._world(world_name)
        if area.zoom > rendered.max_zoom:
            raise ValueError("Invalid map tile zoom.")
        content, etag = self.tile_index(rendered).viewport_response(area)
        return (None if matches_etag(if_none_match, etag) else content), etag

    def tile_index(self, rendered: SevenDaysMap) -> MapTileIndex:
        identity = (rendered.root, rendered.root_identity, rendered.world_id, rendered.tile_size, rendered.max_zoom)
        with self._index_lock:
            now = time.monotonic()
            if self._index_identity != identity or now >= self._index_expires_at:
                previous = self._index if self._index_identity == identity else None
                self._index = rendered.tile_index(previous)
                self._index_identity = identity
                self._index_expires_at = time.monotonic() + MAP_TILE_UPDATE_INTERVAL_SECONDS
            return self._index

    def _load(self, *, save: Path, world_id: str) -> SevenDaysMap | None:
        identity = (save, world_id)
        with self._lock:
            now = time.monotonic()
            metadata_signature: FileStamp | None = None
            try:
                metadata_signature = optional_file_stamp(save / "map" / "mapinfo.json")
                sample_signature = (
                    optional_file_stamp(self._map.sample_tile)
                    if identity == self._identity and self._map is not None else None
                )
                if (
                    identity == self._identity and now < self._expires_at
                    and metadata_signature == self._metadata_signature and sample_signature == self._sample_signature
                    and (self._map is None or self._map.root_is_current())
                ):
                    return self._map
                self._map = SevenDaysMap.load(save=save, world_id=world_id)
                self._metadata_signature = metadata_signature
                self._sample_signature = optional_file_stamp(self._map.sample_tile) if self._map is not None else None
            except (OSError, ValueError) as xcp:
                log.warning("7D2D rendered map is unavailable in %s: %s", save, xcp)
                self._map = None
                self._metadata_signature = metadata_signature
                self._sample_signature = None
            self._identity = identity
            self._expires_at = time.monotonic() + _MAP_DISCOVERY_INTERVAL_SECONDS
            return self._map
