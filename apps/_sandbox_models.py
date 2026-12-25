"""Shared 7 Days to Die Sandbox contracts for persisted snapshots, nodes and the Portal."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt, StringConstraints, field_validator

from apps._setting_models import SettingsRevision

_Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class _SandboxModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class SandboxCodeEdit(_SandboxModel):
    revision: SettingsRevision
    code: str


class SandboxCodeSettings(SandboxCodeEdit):
    """The saved code, independent of the last complete console reply."""

    can_edit: StrictBool
    settings_pending: StrictBool


class SevenDaysSandboxOption(_SandboxModel):
    section: _Text
    key: _Text
    value_index: StrictInt
    value_label: _Text
    default_index: StrictInt
    default_label: _Text


class SevenDaysSandboxOptionsSnapshot(_SandboxModel):
    schema_version: Literal[1]
    generated_at: datetime
    sandbox_code: str | None = None
    app_version: str | None = None
    options: tuple[SevenDaysSandboxOption, ...]

    @field_validator("schema_version", mode="before")
    @classmethod
    def _integer_version(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("Sandbox snapshots require an integer version.")
        return value

    @field_validator("generated_at", mode="before")
    @classmethod
    def _capture_time(cls, value: object) -> datetime:
        # Both legacy local times and UTC captures use ISO datetimes, never Unix timestamps.
        if isinstance(value, datetime):
            return value
        if not isinstance(value, str) or "T" not in value:
            raise ValueError("Sandbox snapshots require an ISO date and time.")
        return datetime.fromisoformat(value)

    @field_validator("sandbox_code", "app_version")
    @classmethod
    def _optional_text(cls, value: str | None) -> str | None:
        return (value or "").strip() or None
