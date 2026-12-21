"""Settings contracts shared by the node and browser APIs without loading an app."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, ValidatorFunctionWrapHandler, WrapValidator, model_validator

from apps._node_api import required_string, required_text
from apps._spawn_models import SpawnPoolsField
from apps._structured_settings import StructuredEdits, StructuredField, StructuredVersion


def _read_renderer(value: object, validate: ValidatorFunctionWrapHandler) -> StructuredField | SpawnPoolsField:
    """A newer node can suggest a renderer the Portal does not yet implement."""
    try:
        return validate(value)
    except ValidationError as error:
        if not isinstance(value, Mapping) or error.errors(include_input=False)[0]["type"] != "union_tag_invalid":
            raise
        renderer = value.get("renderer")
        if not isinstance(renderer, str) or not renderer.strip():
            raise
        return StructuredField.model_validate({**value, "renderer": "generic"})


type StructuredSetting = Annotated[
    StructuredField | SpawnPoolsField, Field(discriminator="renderer"), WrapValidator(_read_renderer),
]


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
    values: tuple[str, ...] = Field(min_length=1)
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


class SettingsEdit(BaseModel):
    """Save changed inputs together, or explicitly reload the caller's settings from disk."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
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


@dataclass(frozen=True, slots=True)
class NodeSettingForcedState:
    """A dependency expressed using canonical setting input values."""

    when_value: str
    setting_key: str
    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.setting_key, str) or not self.setting_key.strip():
            raise ValueError("Node setting forced state setting_key is invalid.")
        if not isinstance(self.when_value, str) or not isinstance(self.value, str):
            raise ValueError("Node setting forced state values must be input text.")

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> NodeSettingForcedState:
        return cls(
            when_value=required_text(payload, "when_value"),
            setting_key=required_string(payload, "setting_key"),
            value=required_text(payload, "value"),
        )

    def to_mapping(self) -> dict[str, object]:
        return {"when_value": self.when_value, "setting_key": self.setting_key, "value": self.value}
