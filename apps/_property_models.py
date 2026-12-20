"""App property values shared by the browser and node APIs."""

from hashlib import sha256
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator


def normalise_optional_text(raw: object) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


APP_FRIENDLY_NAME_MAX_LENGTH = 80
PROPERTY_CONFLICT = "Properties changed elsewhere. Reload before saving."


def normalise_optional_friendly_name(raw: object) -> str | None:
    text = normalise_optional_text(raw)
    if text is None:
        return None
    if len(text) > APP_FRIENDLY_NAME_MAX_LENGTH:
        raise ValueError(f"Friendly name must be {APP_FRIENDLY_NAME_MAX_LENGTH} characters or fewer.")
    return text


def validate_required_friendly_name(raw: object) -> str:
    friendly_name = normalise_optional_friendly_name(raw)
    if friendly_name is None:
        raise ValueError("Friendly name must not be empty.")
    return friendly_name


type ResourcePointValue = Annotated[int, Field(strict=True, ge=0)]
type AppFriendlyName = Annotated[str, AfterValidator(validate_required_friendly_name)]
type StartupResource = Literal["cpu", "ram"]
type StartupPins = frozenset[StartupResource]


def startup_override(running: int, startup: int | None, *, explicit_zero: bool = True) -> int | None:
    """Matching positive values link. Stored zeroes need a marker when running is also zero."""
    if startup == running and not (startup == 0 and explicit_zero):
        return None
    return startup


class AppPropertyValues(BaseModel):
    """A complete property edit; optional capability fields retain current values."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    friendly_name: AppFriendlyName
    notes: str | None = None
    lifecycle_notice_started: bool
    lifecycle_notice_stopped: bool
    lifecycle_notice_crashed: bool
    running_cpu_points: ResourcePointValue
    running_ram_points: ResourcePointValue
    startup_cpu_points: ResourcePointValue | None = None
    startup_ram_points: ResourcePointValue | None = None
    relay_notice_player_session: bool | None = None
    relay_notice_player_death: bool | None = None
    relay_notice_progress: bool | None = None
    relay_advancements_enabled: bool | None = None
    factorio_chat_relay_use_shout: bool | None = None
    rcon_requires_online_players: bool | None = None
    disabled_activity_provider_ids: tuple[str, ...] | None = None
    title_font_preset: str | None = None

    @field_validator("notes")
    @classmethod
    def _normalise_notes(cls, value: str | None) -> str | None:
        return normalise_optional_text(value)

    @property
    def revision(self) -> str:
        """Fingerprint only the editable fields, independent of live instance state."""
        return sha256(self.model_dump_json(include=PROPERTY_FIELDS).encode()).hexdigest()


PROPERTY_FIELDS = set(AppPropertyValues.model_fields)
