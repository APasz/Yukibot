"""Typed requests and safe response fields shared by the node and Portal."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Self
from urllib.parse import unquote, urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    TypeAdapter,
    field_validator,
    model_validator,
)

from ._mod_models import (
    CLIENT_PACK_CHANGELOG_MAX_LENGTH,
    FACTORIO_PORTAL_HOST,
    AppModCapabilities,
    ClientPackConfig,
    ClientPackKubeJsScript,
    ClientPackMetadataConfig,
    CompatibilityId,
    CompatibilityTarget,
    LauncherProviderUrls,
    ModAction,
    ModCompatibilityIssue,
    ModDownloadBlockReason,
    ModMetadataOverrides,
    ModPackPreview as ModPackPreview,
    ModPageLink,
    ModPlacement,
    ModReference,
    ModRequirement,
    ModSourceKind,
    ModSourceStatus,
    ModType,
    factorio_mod_url,
    require_unique_dependencies,
)
from ._workshop_models import WorkshopIds, WorkshopReference


class NodeModPropertiesUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mod_type: ModType
    download_block_reason: ModDownloadBlockReason | None
    metadata_overrides: ModMetadataOverrides
    mod_pages: tuple[ModPageLink, ...] | None = None
    client_pack: ClientPackConfig | None = None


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


ReviewId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
UploadId = ReviewId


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


DraftText = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, max_length=CLIENT_PACK_CHANGELOG_MAX_LENGTH),
]


class NodeClientPackPublishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    changelog: DraftText
    include_automatic: StrictBool = True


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


# Older releases can still refer to mods with spaces in their internal name.
FACTORIO_MOD_ID = r"[A-Za-z0-9_-]+(?: [A-Za-z0-9_-]+)*"
FACTORIO_MOD_VERSION = r"[0-9]+(?:\.[0-9]+){1,2}"
FactorioModId = Annotated[str, Field(pattern=f"^{FACTORIO_MOD_ID}$", max_length=256)]
_FACTORIO_ID = TypeAdapter(FactorioModId)
FactorioVersion = Annotated[str, Field(pattern=f"^{FACTORIO_MOD_VERSION}$", max_length=32)]


def factorio_link_id(url: str) -> str:
    parts = urlsplit(url.strip())
    path = parts.path.strip("/").split("/")
    name = unquote(path[1]) if len(path) > 1 else ""
    if (
        parts.scheme != "https" or parts.netloc.casefold() != FACTORIO_PORTAL_HOST
        or path[0] != "mod" or not name
    ):
        raise ValueError(f"Use https://{FACTORIO_PORTAL_HOST}/mod/{{name}}.")
    return _FACTORIO_ID.validate_python(name)


class FactorioPortalPath(StrEnum):
    VERSIONS = "factorio/versions"
    PREVIEW = "factorio/preview"
    APPLY = "factorio/apply"


class FactorioModLink(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    url: str = Field(max_length=2048)

    @field_validator("url")
    @classmethod
    def canonical_link(cls, url: str) -> str:
        return factorio_mod_url(factorio_link_id(url))


class InstalledMod(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: ModId


class FactorioModLookup(ModRequest):
    target: FactorioModLink | InstalledMod


class FactorioModUpload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    upload_id: UploadId


class FactorioModSelection(ModRequest):
    target: FactorioModLink | InstalledMod | FactorioModUpload
    version: FactorioVersion | None = None
    skip: tuple[FactorioModId, ...] = ()
    prune_skips: StrictBool = False

    @field_validator("skip")
    @classmethod
    def unique_skips(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(values) != len(set(values)):
            raise ValueError("Select each dependency only once.")
        return values

    @model_validator(mode="after")
    def pinned_upload(self) -> Self:
        if isinstance(self.target, FactorioModUpload) and self.version is not None:
            raise ValueError("The ZIP files specify the selected versions.")
        return self


class FactorioModAction(StrEnum):
    INSTALL = "install"
    REPLACE = "replace"
    UPDATE = "update"
    DOWNGRADE = "downgrade"
    KEEP = "keep"
    SKIP = "skip"
    BLOCKED = "blocked"


FactorioReleaseAction = Literal[
    FactorioModAction.INSTALL, FactorioModAction.UPDATE, FactorioModAction.KEEP, FactorioModAction.DOWNGRADE,
]


class FactorioModVersion(BaseModel, frozen=True):
    version: FactorioVersion
    file_name: str
    released_at: str | None
    factorio_version: str
    action: FactorioReleaseAction


class FactorioModVersions(BaseModel):
    mod_id: FactorioModId
    title: str
    installed_version: str | None
    game_version: str
    versions: tuple[FactorioModVersion, ...]


class VersionOperator(StrEnum):
    LT = "<"
    LE = "<="
    EQ = "="
    GE = ">="
    GT = ">"


class FactorioRequirement(BaseModel, frozen=True):
    parent: FactorioModId
    kind: Literal["required", "optional", "incompatible"] = "required"
    operator: VersionOperator | None = None
    version: FactorioVersion | None = None

    @model_validator(mode="after")
    def validate_constraint(self) -> Self:
        if (self.operator is None) != (self.version is None):
            raise ValueError("Specify the dependency operator and version together.")
        if self.kind == "incompatible" and self.version is not None:
            raise ValueError("An incompatibility applies to all versions.")
        return self


class FactorioDependency(BaseModel, frozen=True):
    mod_id: FactorioModId
    requirement: FactorioRequirement


class FactorioModChange(BaseModel, frozen=True):
    mod_id: FactorioModId
    title: str
    page_url: str | None
    action: FactorioModAction
    installed_version: str | None
    target_version: str | None
    file_name: str | None
    required_by: tuple[FactorioRequirement, ...]
    reason: str | None


class FactorioModPlan(BaseModel, frozen=True):
    game_version: str
    root: FactorioModChange
    additional_roots: tuple[FactorioModChange, ...] = ()
    dependencies: tuple[FactorioModChange, ...]
    conflicts: tuple[FactorioDependency, ...]
    warning: str | None
    blocked: str | None

    @property
    def skipped(self) -> tuple[str, ...]:
        return tuple(item.mod_id for item in self.dependencies if item.action is FactorioModAction.SKIP)


class FactorioModPreview(BaseModel):
    plan: FactorioModPlan
    preview_id: UploadId | None
    expires_at: datetime | None


class FactorioModApply(ModRequest):
    preview_id: UploadId
    acknowledge_skipped: StrictBool = False
    acknowledge_conflicts: StrictBool = False


class ModPackSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    metadata: ClientPackMetadataConfig | None = None
    kubejs_scripts: tuple[ClientPackKubeJsScript, ...] | None = None


class ModPackEdit(ModRequest, ModPackSettings):
    mods: dict[ModId, ClientPackConfig]


class ModPackSaved(BaseModel):
    updated_count: int
    message: str


class ModSubstituteEdit(BaseModel):
    """Set or renew a substitute. A null provider removes the saved rule."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    requirement: ModRequirement
    provider: str | None


class ModSubstituteOption(ModSubstituteEdit):
    status: Literal["active", "standby", "expired", "unavailable"] | None


class ModSubstituteOptions(BaseModel):
    requirements: tuple[ModSubstituteOption, ...]
    providers: dict[CompatibilityTarget, tuple[str, ...]]


class ModCompatibilityEdit(ModRequest):
    overrides: tuple[CompatibilityId, ...]
    substitutes: tuple[ModSubstituteEdit, ...] = ()

    @field_validator("substitutes")
    @classmethod
    def unique_requirements(cls, edits: tuple[ModSubstituteEdit, ...]) -> tuple[ModSubstituteEdit, ...]:
        require_unique_dependencies(edit.requirement for edit in edits)
        return edits


def _unique_ids(ids: tuple[str, ...]) -> tuple[str, ...]:
    if len(ids) != len(set(ids)):
        raise ValueError("Select each mod only once.")
    return ids


ModIds = Annotated[tuple[ModId, ...], AfterValidator(_unique_ids)]


class ModPackChoices(ModRequest):
    """The player's own choices, including an explicitly empty selection."""
    ids: ModIds


class ModPackSelection(BaseModel):
    """Effective optional and alternative filenames, with the mods that lock them."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    selected: tuple[str, ...]
    required_by: dict[str, tuple[str, ...]]
    unavailable: dict[str, str]


class ModSelection(ModRequest):
    ids: ModIds = Field(min_length=1)


class ModBatch(ModSelection):
    action: Literal[ModAction.ENABLE, ModAction.DISABLE, ModAction.DELETE, ModAction.CHECK_UPDATE]


class ModNotesEdit(NodeModNotesUpdateRequest):
    action: Literal[ModAction.UPDATE_NOTES]
    notes: str | None = Field(...)


class ModPropertiesEdit(NodeModPropertiesUpdateRequest):
    action: Literal[ModAction.UPDATE_PROPERTIES]
    launcher_urls: LauncherProviderUrls | None = None
    launcher_preview_id: ReviewId | None = None

    @model_validator(mode="after")
    def one_launcher_source(self) -> Self:
        if self.launcher_preview_id is not None and self.launcher_urls is not None:
            raise ValueError("Choose either a reviewed preview or explicit file links.")
        if self.launcher_urls is not None and not self.launcher_urls.providers:
            raise ValueError("Provide at least one launcher file link.")
        return self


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


class WorkshopCollection(ModRequest):
    collection_id: WorkshopReference | None


class WorkshopAutoUpdate(ModRequest):
    auto_update: StrictBool


class WorkshopAdd(ModRequest):
    item_reference: WorkshopReference


class WorkshopClientContent(ModRequest):
    client_content_ids: WorkshopIds


type WorkshopEdit = WorkshopCollection | WorkshopAutoUpdate | WorkshopAdd | WorkshopClientContent


class WorkshopSaved(BaseModel):
    message: str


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


class ModCatalogue(BaseModel):
    revision: str
    compatibility: tuple[ModCompatibilityIssue, ...] | None = None
    expired_substitutes: int = Field(default=0, ge=0)
    client_selection: ModPackSelection | None = None
    client_default_error: str | None = None
    sources: tuple[ModSourceStatus, ...]
    mods: tuple[ModRow, ...]
    capabilities: AppModCapabilities
    upload_limits: NodeModUploadLimits | None
    inspect_uploads: bool
    can_refresh: bool
    can_manage_workshop: bool = False
    can_use_mod_portal: bool
    pack_settings: ModPackSettings | None
    can_publish_pack: bool
    can_download_private_packs: bool = False
    published_version: str | None
    pack_dirty: bool


class ModProgress(BaseModel):
    action: ModAction
    completed: int
    total: int
    current_name: str | None


class ModFeed(BaseModel):
    """Omit the inventory when the subscriber already has this revision."""

    catalogue: ModCatalogue | None
    progress: ModProgress | None


class ModOutcome(BaseModel):
    id: ModId
    success: bool
    message: str
    available_version: str | None = None
    update: FactorioModPlan | None = None


class ModResults(BaseModel):
    results: tuple[ModOutcome, ...]


class ModUploadResult(BaseModel):
    message: str


class ModUploadDiscarded(BaseModel):
    discarded: Literal[True]
