"""Portal-specific data for the Mods panel."""

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from apps._mod_workspace import DraftText, ModFeed, ModRequest, ReviewId


class ModPanelFeed(ModFeed):
    user_id: str
    heartbeat_seconds: float = Field(gt=0)


DraftRevision = ReviewId | Literal["legacy"]


class ModPackDraft(BaseModel):
    """A null revision denotes a missing draft, distinct from saved blank notes."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    revision: DraftRevision | None
    changelog: DraftText


class ModPackConflict(BaseModel):
    """A newer shared draft, or a node error explaining why the pack cannot be published."""

    detail: ModPackDraft | str


class ModPackPublication(ModRequest):
    draft_revision: DraftRevision | None
    include_automatic: StrictBool


class ModPackDetails(BaseModel):
    releases: dict[str, str]
    file_previews: dict[str, str]
    draft: ModPackDraft | None
    changelog_limit: int
    has_scripts: bool


class ModWebModlistFormat(Enum):
    PLAINTEXT = "plaintext"
    DISCORD = "discord"
    JSON = "json"
    JSONL = "jsonl"
    MARKDOWN_GFM = "markdown_gfm"
    MARKDOWN_COMMONMARK = "markdown_commonmark"
    CSV = "csv"

    @property
    def label(self) -> str:
        match self:
            case ModWebModlistFormat.PLAINTEXT:
                return "Plaintext"
            case ModWebModlistFormat.DISCORD:
                return "Discord"
            case ModWebModlistFormat.JSON:
                return "JSON"
            case ModWebModlistFormat.JSONL:
                return "JSONL"
            case ModWebModlistFormat.MARKDOWN_GFM:
                return "Markdown [GitHub/GFM]"
            case ModWebModlistFormat.MARKDOWN_COMMONMARK:
                return "Markdown [CommonMark]"
            case ModWebModlistFormat.CSV:
                return "CSV"


class ModListOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    output_format: ModWebModlistFormat
    include_version: bool
    include_filename: bool
    include_disabled: bool
    include_builtin: bool
    include_client: bool
