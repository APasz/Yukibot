"""Shared Configs API. Filesystem paths and access rules stay on the game node."""

from enum import StrEnum
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool

MAX_CONFIG_FILE_BYTES = 1024 * 1024

ConfigId = Annotated[str, Field(min_length=1, max_length=4096)]
ConfigRootId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]+$")]
ConfigRevision = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class ConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AppConfigFileKind(StrEnum):
    GAME = "game"
    MOD = "mod"


class ConfigRootMode(StrEnum):
    FILE = "file"
    DIRECTORY = "directory"
    TREE = "tree"


class ConfigAction(StrEnum):
    READ = "read"
    WRITE = "write"
    DELETE = "delete"


class ConfigRoot(ConfigModel):
    id: ConfigRootId
    label: str
    kind: AppConfigFileKind
    mode: ConfigRootMode
    can_create: StrictBool
    can_download: StrictBool
    suffixes: tuple[str, ...]


class ConfigEntry(ConfigModel):
    id: ConfigId
    root_id: ConfigRootId
    root_label: str
    relative_path: str
    kind: AppConfigFileKind
    size_bytes: int = Field(ge=0)
    modified_at: AwareDatetime
    actions: tuple[ConfigAction, ...]
    disabled: dict[ConfigAction, str]
    write_notice: str | None = None

    @property
    def label(self) -> str:
        return self.relative_path.rsplit("/", 1)[-1]

    @property
    def can_write(self) -> bool:
        return ConfigAction.WRITE in self.actions

    @property
    def can_delete(self) -> bool:
        return ConfigAction.DELETE in self.actions


class ConfigCatalogue(ConfigModel):
    app_name: str
    app_friendly: str
    node: str
    configs: tuple[ConfigEntry, ...]
    roots: tuple[ConfigRoot, ...] = ()
    max_bytes: int = MAX_CONFIG_FILE_BYTES
    can_manage_mod_settings: StrictBool = False
    settings_warning: str | None = None


class ConfigDocument(ConfigModel):
    file: ConfigEntry
    content: str
    revision: ConfigRevision
    warning: str | None = None
    settings_warning: str | None = None


class ConfigRead(ConfigModel):
    id: ConfigId


class ConfigSelection(ConfigRead):
    revision: ConfigRevision


class ConfigWrite(ConfigSelection):
    content: str


class ConfigCreate(ConfigModel):
    root_id: ConfigRootId
    relative_path: ConfigId
    content: str = ""


class ConfigDeleted(ConfigModel):
    id: ConfigId
    message: str
    settings_warning: str | None = None


class FactorioGenerationRevision(ConfigModel):
    """Both map files belong to the same Generation form."""

    map_settings: ConfigRevision
    map_gen_settings: ConfigRevision


class NodeFactorioModSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    app_name: str
    app_friendly: str
    node: str
    file_exists: bool
    size_bytes: int | None = None
    size_text: str | None = None
    modified_at: str | None = None
