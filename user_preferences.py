"""Validated account preferences, independent of runtime storage and UI frameworks."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from country import Country
from currency_definitions import Currency

_HEX_COLOR_PATTERN = re.compile(r"#[0-9a-fA-F]{6}$")
USER_SETTINGS_SCHEMA_VERSION = 1
type UserSettingsRevision = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
type AppSettingsPageSize = Literal[8, 16, 32, "all"]


class UserSettingsConflictError(ValueError):
    def __init__(self) -> None:
        super().__init__("Settings changed since you loaded this page. Reload saved settings before saving.")


class UserSettingsAuthorityUpgradeRequiredError(RuntimeError):
    def __init__(self) -> None:
        super().__init__("Update the authority before saving settings with revision checks.")


class _UserSettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, json_schema_serialization_defaults_required=True)


class ModWebColorScheme(StrEnum):
    CURRENT = "current"
    DARK = "dark"
    LIGHT = "light"


class WorkspaceMode(StrEnum):
    AUTO = "auto"
    LIBRARY = "library"
    COMPACT = "compact"


class ModWebAppearanceSettings(_UserSettingsModel):
    """Stored appearance choices for the mod-web UI."""

    workspace_mode: WorkspaceMode = WorkspaceMode.AUTO
    app_settings_page_size: AppSettingsPageSize = 32
    color_scheme: ModWebColorScheme = ModWebColorScheme.CURRENT
    tooltip_above_on_touch_device: bool = True
    primary_color_hex: str | None = None
    positive_color_hex: str | None = None
    warning_color_hex: str | None = None
    negative_color_hex: str | None = None
    info_color_hex: str | None = None

    @field_validator(
        "primary_color_hex",
        "positive_color_hex",
        "warning_color_hex",
        "negative_color_hex",
        "info_color_hex",
    )
    @classmethod
    def _validate_color_hex(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not _HEX_COLOR_PATTERN.fullmatch(normalized):
            raise ValueError("Appearance colours must be six-digit #RRGGBB values.")
        return normalized.upper()


class ModWebChatSettings(_UserSettingsModel):
    """Stored web-chat and timestamp display choices."""

    use_24_hour_time: bool = True


class ModWebUserPlateAction(StrEnum):
    """Actions a user may pin beside their account identity."""

    MIRRORS = "mirrors"
    INSTALL_APP = "install_app"
    SETTINGS = "settings"
    NETWORK_DIAGNOSTICS = "network_diagnostics"
    STANDARD_DRINKS = "standard_drinks"
    CURRENCY = "currency"
    DISCORD_TIME = "discord_time"
    UNIT_CONVERTER = "unit_converter"
    ALIASES = "aliases"
    ABOUT = "about"
    LOG_OUT = "log_out"


class ModWebUserPlateSettings(_UserSettingsModel):
    """Saved selection and presentation of utility actions on the user plate."""

    visible_actions: tuple[ModWebUserPlateAction, ...] = (ModWebUserPlateAction.SETTINGS,)
    icon_only: bool = False

    @field_validator("visible_actions")
    @classmethod
    def _validate_visible_actions(cls, value: tuple[ModWebUserPlateAction, ...]) -> tuple[ModWebUserPlateAction, ...]:
        if len(value) != len(set(value)):
            raise ValueError("User plate actions must not contain duplicates.")
        return value


class ModWebTimestampSettings(_UserSettingsModel):
    """Saved time preferences and Discord-timestamp defaults for the dashboard."""

    timezone_name: str = "UTC"
    format_template: str = "<t:{}:s>"
    rounding_unit: str = "S"

    @field_validator("timezone_name", mode="before")
    @classmethod
    def _validate_timezone_name(cls, value: object) -> str:
        if value is None:
            return "UTC"
        if not isinstance(value, str):
            raise ValueError("Timestamp timezone must be a supported IANA name or UTC offset.")
        normalized = value.strip()
        if not normalized:
            return "UTC"
        from _utils import Utilities

        normalised_timezone = Utilities.normalise_timezone_name(normalized)
        if normalised_timezone is None:
            raise ValueError("Timestamp timezone must be a supported IANA name or UTC offset.")
        return normalised_timezone

    @field_validator("format_template")
    @classmethod
    def _validate_format_template(cls, value: str) -> str:
        from _utils import Utilities

        if value not in dict(Utilities.DISCORD_TIMESTAMP_FORMATS).values():
            raise ValueError("Timestamp format must be a supported Discord timestamp format.")
        return value

    @field_validator("rounding_unit")
    @classmethod
    def _validate_rounding_unit(cls, value: str) -> str:
        from _utils import Utilities

        if value not in Utilities.TIMESTAMP_ROUNDING_UNITS:
            raise ValueError("Timestamp rounding must be a supported unit.")
        return value


class ModWebUserSettings(_UserSettingsModel):
    """Versioned preferences owned by one Discord user across mod-web nodes."""

    appearance: ModWebAppearanceSettings = ModWebAppearanceSettings()
    web_chat: ModWebChatSettings = ModWebChatSettings()
    user_plate: ModWebUserPlateSettings = ModWebUserPlateSettings()
    timestamp: ModWebTimestampSettings = ModWebTimestampSettings()
    country: Country | None = None
    pinned_currencies: tuple[Currency, ...] = ()

    @field_validator("pinned_currencies")
    @classmethod
    def _validate_pinned_currencies(cls, value: tuple[Currency, ...]) -> tuple[Currency, ...]:
        if len(value) != len(set(value)):
            raise ValueError("Pinned currencies must not contain duplicates.")
        return value

    @field_validator("country")
    @classmethod
    def _validate_country(cls, value: Country | None) -> Country | None:
        import config

        if value is not None and value not in config.supported_conversion_countries():
            raise ValueError("Country must support a configured conversion.")
        return value


DEFAULT_USER_SETTINGS = ModWebUserSettings()


def validate_user_settings_user_id(user_id: object) -> int:
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        raise ValueError("user_id must be a positive integer.")
    return user_id


def parse_user_settings_payload(payload: Mapping[str, object]) -> dict[int, ModWebUserSettings]:
    """Validate the complete storage document before publishing or changing its contents."""
    if not payload:
        return {}
    if unknown := payload.keys() - {"version", "users"}:
        raise ValueError(f"Unknown user settings payload fields: {', '.join(sorted(unknown))}.")
    version = payload.get("version")
    users = payload.get("users")
    if isinstance(version, bool) or not isinstance(version, int):
        raise ValueError("User settings payload version must be an integer.")
    if version != USER_SETTINGS_SCHEMA_VERSION:
        raise ValueError(f"Unsupported user settings payload version: {version}.")
    if not isinstance(users, Mapping):
        raise ValueError("User settings payload users must be an object.")

    parsed: dict[int, ModWebUserSettings] = {}
    for raw_user_id, raw_settings in users.items():
        if not isinstance(raw_user_id, str) or not raw_user_id.isascii() or not raw_user_id.isdecimal():
            raise ValueError("User settings payload user ids must be positive decimal strings.")
        user_id = validate_user_settings_user_id(int(raw_user_id))
        if str(user_id) != raw_user_id:
            raise ValueError("User settings payload user ids must use canonical decimal strings.")
        if not isinstance(raw_settings, Mapping):
            raise ValueError(f"User settings for {user_id} must be an object.")
        parsed[user_id] = ModWebUserSettings.model_validate(raw_settings)
    return parsed


def serialize_user_settings_payload(settings: Mapping[int, ModWebUserSettings]) -> dict[str, object]:
    return {
        "version": USER_SETTINGS_SCHEMA_VERSION,
        "users": {str(user_id): values.model_dump(mode="json") for user_id, values in sorted(settings.items())},
    }


def user_settings_revision(user_id: int, settings: ModWebUserSettings) -> str:
    """Bind an optimistic concurrency token to both the account and its complete preferences."""
    return hashlib.sha256(f"{user_id}:{settings.model_dump_json()}".encode()).hexdigest()
