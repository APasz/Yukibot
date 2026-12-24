"""Shared contracts for rendered game maps and world-scoped annotations."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated, Protocol, Self, TypedDict

from pydantic import (
    BaseModel, BeforeValidator, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StringConstraints, model_validator,
)

_MAX_SAFE_INTEGER = (1 << 53) - 1
MAX_MAP_ZOOM = 16
MAX_EXTRA_ZOOM = 8
MIN_TILE_SIZE = 16
MAX_TILE_SIZE = 2048
MAX_VIEWPORT_TILES = 4096
MAX_ANNOTATION_POINTS = 4096
MAX_ANNOTATION_LABEL = 80
MIN_TILE_INDEX = -(1 << 31)
MAX_TILE_INDEX = (1 << 31) - 1
TILE_INDEX_PATTERN = r"(?:0|-?[1-9][0-9]{0,9})"
TILE_INDEX = re.compile(TILE_INDEX_PATTERN)
TILE_NAME_PATTERN = rf"^({TILE_INDEX_PATTERN})_({TILE_INDEX_PATTERN})\.png$"


def _http_integer(value: object) -> object:
    """Accept decimal URL parameters while keeping Python and JSON integers strict."""
    if isinstance(value, str) and TILE_INDEX.fullmatch(value):
        return int(value)
    return value


_Position = Annotated[StrictFloat, Field(ge=-_MAX_SAFE_INTEGER, le=_MAX_SAFE_INTEGER)]
_NativeZoom = Annotated[StrictInt, Field(ge=0, le=MAX_MAP_ZOOM)]
MapText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
MapWorldId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")]
MapTileName = Annotated[str, Field(pattern=TILE_NAME_PATTERN)]
MapZoom = Annotated[_NativeZoom, BeforeValidator(_http_integer)]
MapTileNumber = Annotated[StrictInt, Field(ge=MIN_TILE_INDEX, le=MAX_TILE_INDEX), BeforeValidator(_http_integer)]
AnnotationId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
AnnotationRevision = Annotated[StrictInt, Field(gt=0, le=_MAX_SAFE_INTEGER)]
type MapAsset = tuple[bytes | None, str]


class _MapModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class MapReadiness(StrEnum):
    READY = "ready"
    DISABLED = "disabled"
    RESTART_REQUIRED = "restart_required"
    WAITING_FOR_TILES = "waiting_for_tiles"


class MapWorldSummary(_MapModel):
    name: MapWorldId
    display_name: str


class MapManifest(_MapModel):
    readiness: MapReadiness
    initial_world_name: MapWorldId | None
    worlds: tuple[MapWorldSummary, ...]

    @model_validator(mode="after")
    def validate_worlds(self) -> Self:
        names = {world.name for world in self.worlds}
        if self.readiness is MapReadiness.READY:
            if len(names) != len(self.worlds) or self.initial_world_name not in names:
                raise ValueError("A ready map requires unique worlds and a valid initial world.")
        elif names or self.initial_world_name is not None:
            raise ValueError("An unavailable map cannot expose worlds.")
        return self


class MapCoordinate(_MapModel):
    x: _Position
    z: _Position


class MapZoomSettings(_MapModel):
    max: _NativeZoom
    initial: Annotated[StrictInt, Field(ge=0, le=MAX_MAP_ZOOM + MAX_EXTRA_ZOOM)]
    extra: Annotated[StrictInt, Field(ge=0, le=MAX_EXTRA_ZOOM)]

    @model_validator(mode="after")
    def validate_zoom(self) -> Self:
        if self.initial > self.max + self.extra:
            raise ValueError("Initial zoom exceeds the available zoom levels.")
        return self


class MapPlayerTrackerSettings(_MapModel):
    update_interval: Annotated[StrictFloat, Field(gt=0)]
    max_age_seconds: Annotated[StrictFloat, Field(gt=0)]


class MapWorldSettings(_MapModel):
    zoom: MapZoomSettings
    center: MapCoordinate
    bounds: tuple[MapCoordinate, MapCoordinate] | None
    tile_size: Annotated[StrictInt, Field(ge=MIN_TILE_SIZE, le=MAX_TILE_SIZE)]
    north_positive: StrictBool
    player_tracker: MapPlayerTrackerSettings | None
    tiles_update_interval: Annotated[StrictFloat, Field(gt=0)]


class MapPlayer(MapCoordinate):
    id: str
    name: str


class MapPlayerList(_MapModel):
    players: tuple[MapPlayer, ...]
    max_age_seconds: Annotated[StrictFloat, Field(ge=0)]


class MapTileRange(_MapModel):
    zoom: MapZoom
    min_x: MapTileNumber
    max_x: MapTileNumber
    min_y: MapTileNumber
    max_y: MapTileNumber

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        if self.min_x > self.max_x or self.min_y > self.max_y:
            raise ValueError("Invalid map tile range.")
        if (self.max_x - self.min_x + 1) * (self.max_y - self.min_y + 1) > MAX_VIEWPORT_TILES:
            raise ValueError(f"Map tile range exceeds {MAX_VIEWPORT_TILES} tiles.")
        return self


class MapIndexedTile(TypedDict):
    x: int
    y: int
    revision: str


class MapTileIndexResponse(TypedDict):
    zoom: int
    tiles: list[MapIndexedTile]
    bounds: tuple[MapCoordinate, MapCoordinate] | None


class MapAnnotationShape(StrEnum):
    MARKER = "marker"
    POLYLINE = "polyline"


class MapAnnotationGeometry(_MapModel):
    shape: MapAnnotationShape
    label: MapText
    color_hex: Annotated[str, StringConstraints(pattern=r"^#[0-9A-Fa-f]{6}$", to_upper=True)]
    points: tuple[MapCoordinate, ...]

    @model_validator(mode="after")
    def validate_shape(self) -> Self:
        if self.shape is MapAnnotationShape.MARKER and len(self.points) != 1:
            raise ValueError("Map markers require exactly one point.")
        if self.shape is MapAnnotationShape.POLYLINE and len(self.points) < 2:
            raise ValueError("Map polylines require at least two points.")
        return self


class MapAnnotationDraft(MapAnnotationGeometry):
    # Bound new submissions without making older, larger annotations unreadable.
    label: Annotated[MapText, Field(max_length=MAX_ANNOTATION_LABEL)]
    points: Annotated[tuple[MapCoordinate, ...], Field(max_length=MAX_ANNOTATION_POINTS)]


class MapAnnotationSelection(_MapModel):
    revision: AnnotationRevision


class MapAnnotationEdit(MapAnnotationSelection):
    draft: MapAnnotationDraft


class MapAnnotationRecord(MapAnnotationGeometry):
    annotation_id: AnnotationId
    revision: AnnotationRevision
    created_at_unix_ms: Annotated[StrictInt, Field(ge=0, le=_MAX_SAFE_INTEGER)]
    created_by_name: MapText | None


class MapAnnotation(MapAnnotationRecord):
    can_modify: StrictBool


class MapAnnotationList(_MapModel):
    can_create: StrictBool
    annotations: tuple[MapAnnotation, ...]


class MapProvider(Protocol):
    """Implement on the app or a dedicated adapter. All world lookups must check current selection."""

    def manifest(self) -> MapManifest: ...
    def validate_world(self, world_name: str) -> None: ...
    def settings(self, world_name: str) -> MapWorldSettings: ...
    def players(self, world_name: str) -> MapPlayerList: ...
    def tile(self, world_name: str, zoom: int, tile_name: str, if_none_match: str | None) -> MapAsset: ...
    def viewport(self, world_name: str, area: MapTileRange, if_none_match: str | None) -> MapAsset: ...


class MapPath:
    """Relative routes shared by the workspace and its upstream node."""

    MANIFEST = "/manifest"
    WORLD = "/worlds/{world_name}"
    SETTINGS = WORLD + "/settings"
    PLAYERS = WORLD + "/players"
    INDEX = WORLD + "/tiles/index"
    TILE = WORLD + "/tiles/{zoom}/{tile_name}"
    ANNOTATIONS = WORLD + "/annotations"
    EDIT = ANNOTATIONS + "/{annotation_id}/edit"
    DELETE = ANNOTATIONS + "/{annotation_id}/delete"
