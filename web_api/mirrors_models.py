"""Browser contracts for update-mirror management."""

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from mirror_models import (
    GitMirrorSource,
    GitReferenceOption,
    GitRepositoryInspection,
    MirrorGitHost,
    MirrorSource,
    MirrorSyncState,
    MirrorTrackingMode,
    normalise_archive_filename,
    normalise_display_name,
    normalise_project_id,
    normalise_publish_root,
    normalise_repository_identifier,
)
from .browser import BrowserIdentity


class MirrorModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class MirrorFields(MirrorModel):
    project_id: Annotated[str, AfterValidator(normalise_project_id)]
    display_name: Annotated[str, AfterValidator(normalise_display_name)]
    publish_root: Annotated[str, AfterValidator(normalise_publish_root)] = ""


class GitMirrorRequest(MirrorFields):
    source: GitMirrorSource


class MirrorUploadFields(MirrorFields):
    filename: Annotated[
        str, Field(max_length=255), AfterValidator(normalise_archive_filename)
    ]


class MirrorInspectionRequest(MirrorModel):
    repository_url: str = Field(min_length=1, max_length=2048)


class MirrorReferencesRequest(MirrorModel):
    host: MirrorGitHost
    repository: Annotated[str, AfterValidator(normalise_repository_identifier)]
    tracking_mode: MirrorTrackingMode


class MirrorReferences(MirrorModel):
    inspection: GitRepositoryInspection
    options: tuple[GitReferenceOption, ...]


class MirrorView(MirrorModel):
    project_id: str
    display_name: str
    owner_user_id: str
    source: MirrorSource
    publish_root: str
    sync_state: MirrorSyncState
    status_detail: str | None
    published_revision: str | None
    published_at: str | None
    last_checked_at: str | None
    next_check_at: str | None
    base_url: str
    snapshot_available: bool


class MirrorsConfiguration(MirrorModel):
    identity: BrowserIdentity
    archive_max_bytes: int
    projects: tuple[MirrorView, ...]


class MirrorMutationResult(MirrorModel):
    project: MirrorView
    error: str | None = None


class MirrorAction(MirrorModel):
    action: Literal["sync", "pin", "disable", "enable"]


class MirrorBranchRequest(MirrorModel):
    branch: str = Field(min_length=1, max_length=255)


class MirrorSetup(MirrorModel):
    has_startup: bool
    automatic_command: str
    manual_command: str
    startup_snippet: str
    state_root: str
