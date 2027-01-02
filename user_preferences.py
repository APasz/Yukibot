"""Validated account preferences, independent of runtime storage and UI frameworks."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from _json_data import is_list, is_mapping
from country import Country
from currency_definitions import Currency
from discord_time import RoundingUnit, TimestampStyle
from standard_drinks import DrinkUnit
from timezones import require_timezone, timezone_name
from unit_amounts import DEFAULT_SIGNIFICANT_FIGURES, MAX_SIGNIFICANT_FIGURES
from unit_definitions import MAX_UNIT_CODE_LENGTH, MAX_UNITS_PER_CATEGORY, UnitCategory, unit_definition

_HEX_COLOR_PATTERN = re.compile(r"#[0-9a-fA-F]{6}$")
USER_SETTINGS_SCHEMA_VERSION = 3
_LEGACY_TIMESTAMP_STYLES = {f"<t:{{}}:{style}>": style for style in TimestampStyle}
type UserSettingsRevision = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
type AppSettingsPageSize = Literal[8, 16, 32, "all"]
UnitCode = Annotated[str, Field(min_length=1, max_length=MAX_UNIT_CODE_LENGTH)]
SignificantFigures = Annotated[int, Field(strict=True, ge=1, le=MAX_SIGNIFICANT_FIGURES)]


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


class HiddenValueStyle(StrEnum):
    SINGLE_STROKE = "single_stroke"
    SPLICED_TYPE = "spliced_type"
    SEGMENTS = "segments"


class PowerButtonStyle(StrEnum):
    CLASSIC = "classic"
    MUTED_FILL = "muted_fill"
    SOLID = "solid"
    PLAYBACK = "playback"
    BARE_ICON = "bare_icon"
    UNDERLINE = "underline"
    NEON = "neon"
    LIGHT_BAR = "light_bar"


class PowerButtonSettings(_UserSettingsModel):
    home_start_stop: PowerButtonStyle = PowerButtonStyle.CLASSIC
    app_start_stop: PowerButtonStyle = PowerButtonStyle.CLASSIC
    app_kill: PowerButtonStyle = PowerButtonStyle.CLASSIC
    home_stop_error: bool = Field(default=False, strict=True)


class ModWebAppearanceSettings(_UserSettingsModel):
    """Stored appearance choices for the mod-web UI."""

    workspace_mode: WorkspaceMode = WorkspaceMode.AUTO
    app_settings_page_size: AppSettingsPageSize = 32
    hidden_value_style: HiddenValueStyle = HiddenValueStyle.SEGMENTS
    power_buttons: PowerButtonSettings = PowerButtonSettings()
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


class DateFormat(StrEnum):
    BROWSER = "browser"
    DAY_MONTH_NAME_YEAR = "day_month_name_year"
    DAY_MONTH_YEAR = "day_month_year"
    MONTH_DAY_YEAR = "month_day_year"
    YEAR_MONTH_DAY = "year_month_day"


class ModWebChatSettings(_UserSettingsModel):
    """Portal date and time preferences, stored under the original web_chat key."""

    use_24_hour_time: bool = True
    date_format: DateFormat = DateFormat.BROWSER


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
    USERS = "users"
    ABOUT = "about"
    LOG_OUT = "log_out"


type AvatarAction = ModWebUserPlateAction | Literal["home", "dev_previews"]


class PinnedAction(_UserSettingsModel):
    action: ModWebUserPlateAction
    icon_only: bool = Field(default=False, strict=True)


class ModWebUserPlateSettings(_UserSettingsModel):
    """Saved selection and presentation of utility actions on the user plate."""

    pins: tuple[PinnedAction, ...] = Field(
        default=(PinnedAction(action=ModWebUserPlateAction.SETTINGS),), max_length=len(ModWebUserPlateAction),
    )
    avatar_action: AvatarAction | None = ModWebUserPlateAction.ALIASES

    @field_validator("pins")
    @classmethod
    def _canonical_pins(cls, value: tuple[PinnedAction, ...]) -> tuple[PinnedAction, ...]:
        """Pin order is a presentation detail and must not change the account revision."""
        if len(value) < 2:
            return value
        if len(value) != len({pin.action for pin in value}):
            raise ValueError("User plate actions must not contain duplicates.")
        return tuple(sorted(value, key=lambda pin: pin.action))


class ModWebTimestampSettings(_UserSettingsModel):
    """Saved time preferences and Discord-timestamp defaults for the dashboard."""

    timezone_name: str = "UTC"
    style: TimestampStyle = TimestampStyle.SHORT_DATE_TIME
    starred: tuple[TimestampStyle, ...] = Field(default=(), max_length=len(TimestampStyle))
    rounding_unit: RoundingUnit = RoundingUnit.SECOND

    @property
    def default_style(self) -> TimestampStyle:
        """The first star overrides the saved command preference until all stars are cleared."""
        return self.starred[0] if self.starred else self.style

    @field_validator("starred")
    @classmethod
    def _validate_starred(cls, value: tuple[TimestampStyle, ...]) -> tuple[TimestampStyle, ...]:
        if len(value) != len(set(value)):
            raise ValueError("Starred timestamp formats must not contain duplicates.")
        return value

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
        return timezone_name(require_timezone(normalized))


class UnitCategorySettings(_UserSettingsModel):
    """Remember the last source and the user's pin order independently for each category."""

    category: UnitCategory
    source: UnitCode | None = None
    pinned: tuple[UnitCode, ...] = Field(default=(), max_length=MAX_UNITS_PER_CATEGORY)

    @model_validator(mode="after")
    def _validate_units(self) -> Self:
        if self.source is not None:
            unit_definition(category=self.category, code=self.source)
        if len(self.pinned) != len(set(self.pinned)):
            raise ValueError("Pinned units must not contain duplicates.")
        for code in self.pinned:
            unit_definition(category=self.category, code=code)
        return self


class UnitConverterSettings(_UserSettingsModel):
    significant_figures: SignificantFigures = DEFAULT_SIGNIFICANT_FIGURES
    categories: tuple[UnitCategorySettings, ...] = Field(default=(), max_length=len(UnitCategory))

    @field_validator("categories")
    @classmethod
    def _canonical_categories(cls, categories: tuple[UnitCategorySettings, ...]) -> tuple[UnitCategorySettings, ...]:
        """Keep revisions stable regardless of the order in which categories were opened."""
        if len(categories) < 2:
            return categories
        if len(categories) != len({item.category for item in categories}):
            raise ValueError("Unit preferences must not repeat a category.")
        return tuple(sorted(categories, key=lambda item: item.category))


class RecipeGridSettings(_UserSettingsModel):
    """Preferred desktop inventory geometry. Unset dimensions follow the available space."""

    columns: Annotated[int, Field(strict=True, ge=4, le=24)] | None = None
    rows: Annotated[int, Field(strict=True, ge=2, le=14)] | None = None
    slot_size: Annotated[int, Field(strict=True, ge=28, le=72)] | None = None


class ModWebUserSettings(_UserSettingsModel):
    """Versioned preferences owned by one Discord user across mod-web nodes."""

    appearance: ModWebAppearanceSettings = ModWebAppearanceSettings()
    web_chat: ModWebChatSettings = ModWebChatSettings()
    user_plate: ModWebUserPlateSettings = ModWebUserPlateSettings()
    timestamp: ModWebTimestampSettings = ModWebTimestampSettings()
    country: Country | None = None
    pinned_currencies: tuple[Currency, ...] = ()
    pinned_drink_units: tuple[DrinkUnit, ...] = Field(default=("AU", "UK", "FI", "CH"), validate_default=True)
    unit_converter: UnitConverterSettings = UnitConverterSettings()
    recipe_grid: RecipeGridSettings = RecipeGridSettings()

    @field_validator("pinned_currencies", "pinned_drink_units")
    @classmethod
    def _unique_pins[Code: str](cls, value: tuple[Code, ...]) -> tuple[Code, ...]:
        if len(value) != len(set(value)):
            raise ValueError("Pin each item only once.")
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


def _upgrade_preferences(
    settings: Mapping[object, object], version: int, user_id: int,
) -> Mapping[object, object]:
    """Convert legacy fields without changing the original backup or remote snapshot."""
    timestamp = settings.get("timestamp")
    if version == 1 and is_mapping(timestamp) and "format_template" in timestamp:
        legacy = dict(timestamp)
        template = legacy.pop("format_template")
        style = _LEGACY_TIMESTAMP_STYLES.get(template) if isinstance(template, str) else None
        if style is None or "style" in legacy:
            raise ValueError(f"Invalid legacy timestamp format for user {user_id}.")
        settings = {**settings, "timestamp": {**legacy, "style": style}}

    plate = settings.get("user_plate")
    if version < 3 and is_mapping(plate):
        legacy_plate = dict(plate)
        actions = legacy_plate.pop("visible_actions", [ModWebUserPlateAction.SETTINGS])
        icon_only = legacy_plate.pop("icon_only", False)
        if "pins" in plate or not is_list(actions) or not isinstance(icon_only, bool):
            raise ValueError(f"Invalid legacy pinned actions for user {user_id}.")
        pins = [{"action": action, "icon_only": icon_only} for action in actions]
        settings = {**settings, "user_plate": {**legacy_plate, "pins": pins}}
    return settings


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
    if version not in (1, 2, USER_SETTINGS_SCHEMA_VERSION):
        raise ValueError(f"Unsupported user settings payload version: {version}.")
    if not is_mapping(users):
        raise ValueError("User settings payload users must be an object.")

    parsed: dict[int, ModWebUserSettings] = {}
    for raw_user_id, raw_settings in users.items():
        if not isinstance(raw_user_id, str) or not raw_user_id.isascii() or not raw_user_id.isdecimal():
            raise ValueError("User settings payload user ids must be positive decimal strings.")
        user_id = validate_user_settings_user_id(int(raw_user_id))
        if str(user_id) != raw_user_id:
            raise ValueError("User settings payload user ids must use canonical decimal strings.")
        if not is_mapping(raw_settings):
            raise ValueError(f"User settings for {user_id} must be an object.")
        if version < USER_SETTINGS_SCHEMA_VERSION:
            raw_settings = _upgrade_preferences(raw_settings, version, user_id)
        parsed[user_id] = ModWebUserSettings.model_validate(raw_settings)
    return parsed


def serialize_user_settings_payload(settings: Mapping[int, ModWebUserSettings]) -> dict[str, object]:
    return {
        "version": USER_SETTINGS_SCHEMA_VERSION,
        "users": {str(user_id): values.model_dump(mode="json") for user_id, values in sorted(settings.items())},
    }


def user_settings_revision(user_id: int, settings: ModWebUserSettings, *, generation: int = 0) -> str:
    """Keep the original token until this account has had its sessions revoked."""
    identity = f"{user_id}:{generation}" if generation else str(user_id)
    return hashlib.sha256(f"{identity}:{settings.model_dump_json()}".encode()).hexdigest()
