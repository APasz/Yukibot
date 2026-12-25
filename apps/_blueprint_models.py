"""Shared node and Portal contracts for Satisfactory blueprints."""

from typing import Annotated, Final

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool, StrictInt

from apps._blueprint_files import normalise_blueprint_file_id
from apps._blueprint_icons import BlueprintIcon

BLUEPRINTS_ROUTE: Final = "/blueprints"
BlueprintId = Annotated[str, AfterValidator(normalise_blueprint_file_id)]
BlueprintRevision = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class BlueprintModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class BlueprintSelection(BlueprintModel):
    id: BlueprintId
    revision: BlueprintRevision | None = None


class NodeBlueprintFileEntry(BlueprintModel):
    id: str
    label: str
    relative_path: str
    size_bytes: StrictInt = Field(ge=0)
    size_text: str
    modified_at: str
    uploaded_by_display_name: str | None
    uploaded_by_you: StrictBool = False
    can_delete: StrictBool
    ownership_conflict: StrictBool = False


class NodeBlueprintEntry(NodeBlueprintFileEntry):
    session_name: str
    revision: BlueprintRevision | None = None
    delete_requires_sudo: StrictBool = False
    icon: BlueprintIcon | None = None
    config_file: NodeBlueprintFileEntry | None = None


class BlueprintResponse(BlueprintModel):
    app_name: str
    app_friendly: str
    node: str


class NodeBlueprintList(BlueprintResponse):
    blueprints: tuple[NodeBlueprintEntry, ...]
    default_session_name: str | None = None


class NodeBlueprintMutationResult(BlueprintResponse):
    message: str
    blueprint: NodeBlueprintEntry
