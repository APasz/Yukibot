"""Shared node and Portal contracts for Satisfactory blueprints."""

from typing import Annotated, Final

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool, StrictInt

from apps._blueprint_files import normalise_blueprint_file_id

BLUEPRINTS_ROUTE: Final = "/blueprints"
BlueprintId = Annotated[str, AfterValidator(normalise_blueprint_file_id)]


class BlueprintModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class BlueprintSelection(BlueprintModel):
    id: BlueprintId


class NodeBlueprintFileEntry(BlueprintModel):
    id: str
    label: str
    relative_path: str
    size_bytes: StrictInt = Field(ge=0)
    size_text: str
    modified_at: str
    uploaded_by_display_name: str | None
    can_delete: StrictBool
    ownership_conflict: StrictBool = False


class NodeBlueprintEntry(NodeBlueprintFileEntry):
    session_name: str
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
