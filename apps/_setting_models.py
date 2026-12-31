"""Settings contracts shared by the node and browser APIs without loading an app."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from itertools import islice
from typing import Annotated, Literal, Self, cast

from pydantic import (
    BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError,
    ValidatorFunctionWrapHandler, WrapValidator, model_validator,
)

from _errors import is_nonempty_text, require_type
from _json_data import is_mapping
from apps._node_api import required_string, required_text
from apps._player_access import PlayerAccessField
from apps._setting_metadata import ReferenceResolver, ReferenceSourceName, SettingValidationError
from apps._spawn_models import SpawnPoolsField
from apps._structured_settings import SettingChange, StructuredEdits, StructuredField, StructuredVersion


type _RenderedField = StructuredField | SpawnPoolsField | PlayerAccessField


def _read_renderer(value: object, validate: ValidatorFunctionWrapHandler) -> _RenderedField:
    """A newer node can suggest a renderer the Portal does not yet implement."""
    try:
        return cast(_RenderedField, validate(value))
    except ValidationError as error:
        if not is_mapping(value) or error.errors(include_input=False)[0]["type"] != "union_tag_invalid":
            raise
        renderer = value.get("renderer")
        if not isinstance(renderer, str) or not renderer.strip():
            raise
        return StructuredField.model_validate({**value, "renderer": "generic"})


type StructuredSetting = Annotated[_RenderedField, Field(discriminator="renderer"), WrapValidator(_read_renderer)]


def supports_edit(field: StructuredSetting) -> bool:
    if field.unavailable or not field.shape.supported:
        return False
    if field.renderer == "generic" and field.present:
        try:
            field.shape.validate_value(field.value, field.key, field.label, editing=False)
        except ValueError:
            return False
    return True


def validate_change(field: StructuredSetting, change: SettingChange, resolve: ReferenceResolver) -> None:
    if not supports_edit(field):
        raise ValueError("Unknown or unavailable structured setting.")
    if change.op == "remove":
        if not field.shape.optional:
            raise SettingValidationError.structured(field.key, f"{field.key} is required.")
        return
    if isinstance(field, SpawnPoolsField):
        field.parse_change(change)
        return
    field.shape.validate_value(
        change.value, field.key, field.label, editing=True, resolve=resolve,
        previous=field.value if field.renderer == "generic" and field.present else None,
    )


class StructuredSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: StructuredVersion
    fields: tuple[StructuredSetting, ...]

    @model_validator(mode="after")
    def unique_fields(self) -> Self:
        if len({field.key for field in self.fields}) != len(self.fields):
            raise ValueError("Duplicate structured setting key.")
        return self


class SettingCondition(BaseModel):
    """Activate a set of fields for specific canonical inputs of one visible selector."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_min_length=1)

    source: str
    # Empty when the actor cannot select any activating value.
    values: tuple[str, ...]
    targets: tuple[str, ...] = Field(min_length=1)
    reason: str
    on_inactive: Literal["discard", "block"] = "discard"

    @model_validator(mode="after")
    def check_members(self) -> Self:
        if self.source in self.targets or len(set(self.targets)) != len(self.targets):
            raise ValueError("Conditional setting targets must be unique and exclude their source.")
        if len(set(self.values)) != len(self.values):
            raise ValueError("Conditional setting inputs must be unique.")
        return self


SettingsRevision = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class SettingReveal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    revision: SettingsRevision
    key: str = Field(min_length=1)


class RevealedSetting(SettingReveal):
    """Bind the response to one saved setting on the requested instance."""

    model_config = ConfigDict(hide_input_in_errors=True)

    app_name: str
    value: str = Field(repr=False)


class SettingsEdit(BaseModel):
    """Save changed inputs together, or explicitly reload the caller's settings from disk."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    revision: SettingsRevision
    action: Literal["save", "reload"]
    values: dict[str, str] = Field(repr=False)
    structured: StructuredEdits | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def validate_action(self) -> SettingsEdit:
        if self.action == "reload" and (self.values or self.structured is not None):
            raise ValueError("Reload cannot include edits.")
        return self


@dataclass(frozen=True, slots=True)
class NodeSettingChoice:
    label: str
    raw_value: str

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> NodeSettingChoice:
        return cls(
            label=required_string(payload, "label"),
            raw_value=required_string(payload, "raw_value"),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "label": self.label,
            "raw_value": self.raw_value,
        }


_MAX_REFERENCE_PAGE = 100


class SettingReferenceQuery(BaseModel):
    """Select one of the sources declared by a visible field, including nested members."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str = Field(min_length=1)
    source: ReferenceSourceName
    search: str = Field(default="", max_length=256)
    offset: StrictInt = Field(default=0, ge=0, le=2**31 - 1)
    limit: StrictInt = Field(default=25, ge=1, le=_MAX_REFERENCE_PAGE)


class SettingReferencePage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    choices: tuple[NodeSettingChoice, ...] = Field(max_length=_MAX_REFERENCE_PAGE)
    has_more: StrictBool

    @classmethod
    def search(cls, query: SettingReferenceQuery, options: Iterable[tuple[str, str]]) -> Self:
        """Keep provider order and stop after one lookahead, even for large registries."""
        needle = query.search.strip().casefold()
        if needle:
            options = (
                (raw, label) for raw, label in options
                if needle in raw.casefold() or (label != raw and needle in label.casefold())
            )
        matches = islice(options, query.offset, query.offset + query.limit + 1)
        choices = tuple(NodeSettingChoice(label, raw) for raw, label in islice(matches, query.limit))
        return cls(choices=choices, has_more=next(matches, None) is not None)


@dataclass(frozen=True, slots=True)
class NodeSettingForcedState:
    """A dependency expressed using canonical setting input values."""

    when_value: str
    setting_key: str
    value: str

    def __post_init__(self) -> None:
        if not is_nonempty_text(self.setting_key) or not self.setting_key.strip():
            raise ValueError("Node setting forced state setting_key is invalid.")
        for value in (self.when_value, self.value):
            require_type(value, str, "Node setting forced state values must be input text.", error=ValueError)

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> NodeSettingForcedState:
        return cls(
            when_value=required_text(payload, "when_value"),
            setting_key=required_string(payload, "setting_key"),
            value=required_text(payload, "value"),
        )

    def to_mapping(self) -> dict[str, object]:
        return {"when_value": self.when_value, "setting_key": self.setting_key, "value": self.value}
