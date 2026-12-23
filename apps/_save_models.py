"""Node and Portal contracts. Only the node resolves a save ID to storage."""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool


class SaveModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SaveFormat(StrEnum):
    WORLD = "world"
    ARCHIVE = "archive"
    TERRAIN = "terrain"
    PACKAGES = "packages"
    LIVE = "live"


class SaveKind(StrEnum):
    SAVE = "save"
    AUTOSAVE = "autosave"
    TEMPORARY = "temporary"
    TERRAIN = "terrain"
    PACKAGE = "package"


class SaveAction(StrEnum):
    DOWNLOAD = "download"
    DELETE = "delete"
    SELECT = "select"


MAX_SAVE_FILES = 2
Revision = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
UploadId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
SaveId = Annotated[str, Field(min_length=1, max_length=4096)]
SaveName = Annotated[str, Field(min_length=1, max_length=1024)]


class SavePolicy(SaveModel):
    format: SaveFormat
    extensions: tuple[str, ...]
    filenames: tuple[str, ...] = ()
    setting_key: str | None = None
    download_while_running: bool = True
    can_delete: bool = True


class SaveRow(SaveModel):
    id: SaveId
    name: str
    kind: SaveKind
    world: str | None
    size_bytes: int | None
    modified_at: AwareDatetime
    configured: bool
    warning: str | None = None
    actions: tuple[SaveAction, ...]
    disabled: dict[SaveAction, str]


class SaveCatalogue(SaveModel):
    revision: Revision
    policy: SavePolicy
    running: bool
    status: Literal["ready", "stopped", "unavailable"]
    rows: tuple[SaveRow, ...]
    upload_allowed: bool
    upload_disabled: str | None
    max_upload_bytes: int
    max_extracted_bytes: int


class WorldImport(SaveModel):
    kind: Literal["world"] = "world"
    folder: SaveName


class TerrainImport(SaveModel):
    kind: Literal["terrain"] = "terrain"
    world: SaveName | None
    save: SaveName | None
    reuse_terrain: StrictBool = False


class FileImport(SaveModel):
    kind: Literal["files"] = "files"


SaveDestination = Annotated[WorldImport | TerrainImport | FileImport, Field(discriminator="kind")]


class SavePreview(SaveModel):
    upload_id: UploadId
    revision: Revision
    expires_at: AwareDatetime
    filenames: tuple[str, ...]
    suggested: SaveDestination
    includes_save: bool
    includes_terrain: bool
    matching_terrain: bool


class SaveApply(SaveModel):
    revision: Revision
    destination: SaveDestination
    replace_ids: tuple[SaveId, ...] = Field(default=(), max_length=MAX_SAVE_FILES)


class SaveSelection(SaveModel):
    revision: Revision
    id: SaveId


class SaveResult(SaveModel):
    message: str
