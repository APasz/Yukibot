"""Browser contracts for the account preferences editor."""

from pydantic import BaseModel, ConfigDict

from country import Country
from user_appearance import AppearanceColorKey
from user_preferences import (
    ModWebUserPlateAction,
    ModWebUserSettings,
    UserSettingsRevision,
)

from .browser import BrowserIdentity, BrowserUtilityIcon


class UserSettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class UserSettingsProfile(UserSettingsModel):
    values: ModWebUserSettings
    revision: UserSettingsRevision


class UserSettingsColorOption(UserSettingsModel):
    key: AppearanceColorKey
    label: str
    default: str
    fallback: AppearanceColorKey | None


class UserSettingsCountryOption(UserSettingsModel):
    value: Country
    label: str


class UserSettingsActionOption(UserSettingsModel):
    value: ModWebUserPlateAction
    label: str
    icon: BrowserUtilityIcon


class UserSettingsConfiguration(UserSettingsModel):
    identity: BrowserIdentity
    profile: UserSettingsProfile
    defaults: ModWebUserSettings
    colors: tuple[UserSettingsColorOption, ...]
    countries: tuple[UserSettingsCountryOption, ...]
    actions: tuple[UserSettingsActionOption, ...]
    return_href: str


class UserSettingsSaveResult(UserSettingsModel):
    profile: UserSettingsProfile
    identity: BrowserIdentity
    changed: bool


class UserSettingsTimezoneOption(UserSettingsModel):
    value: str
    timezone_code: str
    offset_text: str
    location_text: str | None
