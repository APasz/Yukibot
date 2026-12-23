"""Typed requests and safe response fields shared by the node and Portal."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    field_validator,
    model_validator,
)

from ._mod_models import (
    CLIENT_PACK_CHANGELOG_MAX_LENGTH,
    AppModCapabilities,
    ClientPackConfig,
    ClientPackKubeJsScript,
    ClientPackMetadataConfig,
    LauncherProviderUrls,
    ModAction,
    ModDownloadBlockReason,
    ModMetadataOverrides,
    ModPageLink,
    ModPlacement,
    ModReference,
    ModSourceKind,
    ModType,
    normalise_client_pack_changelog,
)


class NodeModPropertiesUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mod_type: ModType
    download_block_reason: ModDownloadBlockReason | None
    metadata_overrides: ModMetadataOverrides
    mod_pages: tuple[ModPageLink, ...] | None = None
    client_pack: ClientPackConfig | None = None
    launcher_urls: LauncherProviderUrls = Field(default_factory=LauncherProviderUrls)


class NodeModNotesUpdateRequest(BaseModel):
    notes: str | None = None

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NodeModUploadLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    max_bytes: int = Field(gt=0)
    max_extracted_bytes: int = Field(gt=0)
    max_file_bytes: int = Field(gt=0)


type NodeModUploadComponentStatus = Literal["new", "update", "existing", "protected"]


class NodeModUploadComponent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    size_bytes: int = Field(ge=0)
    status: NodeModUploadComponentStatus
    version: str | None = None
    installed_version: str | None = None


UploadId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]


class NodeModUploadPreview(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    upload_id: UploadId
    components: tuple[NodeModUploadComponent, ...] = Field(min_length=1)
    expires_at: datetime


class NodeModUploadSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    names: tuple[str, ...] = Field(min_length=1)
    replace_names: tuple[str, ...] = ()

    @field_validator("names", "replace_names")
    @classmethod
    def unique_names(cls, names: tuple[str, ...]) -> tuple[str, ...]:
        if any(not name for name in names) or len({name.casefold() for name in names}) != len(names):
            raise ValueError("Selected mod names must be non-empty and unique.")
        return names

    @model_validator(mode="after")
    def replacements_are_selected(self) -> NodeModUploadSelection:
        if not set(self.replace_names).issubset(self.names):
            raise ValueError("Replacement mods must also be selected for installation.")
        return self


class ModRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


class NodeClientPackPublishRequest(BaseModel):
    changelog: str = Field(min_length=1, max_length=CLIENT_PACK_CHANGELOG_MAX_LENGTH)

    @field_validator("changelog", mode="before")
    @classmethod
    def validate_changelog(cls, value: object) -> str:
        changelog = normalise_client_pack_changelog(value, required=True)
        assert changelog is not None
        return changelog


class ModPublishRequest(ModRequest, NodeClientPackPublishRequest):
    """Explicit publication of the reviewed catalogue."""


class ModPublished(BaseModel):
    published_version: str
    message: str


class ModRefreshed(BaseModel):
    app_name: str


def _canonical_id(value: str) -> str:
    if ModReference.from_id(value).id != value:
        raise ValueError("Expected a canonical mod ID.")
    return value


ModId = Annotated[str, Field(max_length=2048), AfterValidator(_canonical_id)]


class ModPackSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    metadata: ClientPackMetadataConfig | None = None
    kubejs_scripts: tuple[ClientPackKubeJsScript, ...] | None = None


class ModPackEdit(ModRequest, ModPackSettings):
    mods: dict[ModId, ClientPackConfig]


class ModPackSaved(BaseModel):
    updated_count: int
    message: str


class ModSelection(ModRequest):
    ids: tuple[ModId, ...] = Field(min_length=1)

    @field_validator("ids")
    @classmethod
    def unique_ids(cls, ids: tuple[str, ...]) -> tuple[str, ...]:
        if len(ids) != len(set(ids)):
            raise ValueError("Select each mod only once.")
        return ids


class ModBatch(ModSelection):
    action: Literal[ModAction.ENABLE, ModAction.DISABLE, ModAction.DELETE, ModAction.CHECK_UPDATE]


class ModNotesEdit(NodeModNotesUpdateRequest):
    action: Literal[ModAction.UPDATE_NOTES]
    notes: str | None = Field(...)


class ModPropertiesEdit(NodeModPropertiesUpdateRequest):
    action: Literal[ModAction.UPDATE_PROPERTIES]


class ModDescriptionEdit(BaseModel):
    """Only a catalogue annotation. It cannot change the source or its files."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal[ModAction.UPDATE_DESCRIPTION]
    description: str | None


class ModClientRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal[ModAction.UPDATE_CLIENT_REQUIRED]
    client_required: StrictBool


class ModEdit(ModRequest):
    id: ModId
    change: ModNotesEdit | ModPropertiesEdit | ModDescriptionEdit | ModClientRequirement = Field(discriminator="action")


class ModRow(BaseModel):
    """Public catalogue fields. Node paths and launcher file credentials stay on the node."""

    id: ModId
    source: ModSourceKind
    name: str
    friendly: str
    title_truncated: bool = False
    description: str | None
    version: str | None
    origin: str
    added: datetime
    size_bytes: int | None
    mod_type: ModType
    placement: ModPlacement
    client_required: bool
    client_pack_eligible: bool
    can_change_pack_inclusion: bool = False
    client_pack: ClientPackConfig
    download_block_reason: ModDownloadBlockReason | None
    download_block_label: str | None
    notes: str | None
    mod_pages: tuple[ModPageLink, ...]
    metadata_overrides: ModMetadataOverrides
    actions: tuple[ModAction, ...]
    disabled: dict[ModAction, str]


class CatalogueSource(BaseModel):
    source: ModSourceKind
    label: str
    healthy: bool
    warning: str | None
    using_cached_entries: bool


class ModCatalogue(BaseModel):
    revision: str
    sources: tuple[CatalogueSource, ...]
    mods: tuple[ModRow, ...]
    capabilities: AppModCapabilities
    upload_limits: NodeModUploadLimits | None
    inspect_uploads: bool
    can_refresh: bool
    pack_settings: ModPackSettings | None
    can_publish_pack: bool
    can_download_private_packs: bool = False
    published_version: str | None
    pack_dirty: bool


class ModProgress(BaseModel):
    action: ModAction
    completed: int
    total: int


class ModFeed(BaseModel):
    """Omit the inventory when the subscriber already has this revision."""

    catalogue: ModCatalogue | None
    progress: ModProgress | None


class ModOutcome(BaseModel):
    id: ModId
    success: bool
    message: str
    available_version: str | None = None


class ModResults(BaseModel):
    results: tuple[ModOutcome, ...]


class ModUploadResult(BaseModel):
    message: str


class ModUploadDiscarded(BaseModel):
    discarded: Literal[True]
