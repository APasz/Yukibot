"""Browser contracts for the account preferences editor."""

from pydantic import BaseModel, ConfigDict

from country import Country
from user_appearance import AppearanceColorKey
from user_preferences import (
    AvatarAction,
    ModWebUserPlateAction,
    ModWebUserSettings,
    UserSettingsRevision,
)

from .browser_contracts import BrowserIdentity, BrowserUtilityIcon


class UserSettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class UserSettingsProfile(UserSettingsModel):
    values: ModWebUserSettings
    revision: UserSettingsRevision


class UserSettingsColorOption(UserSettingsModel):
    key: AppearanceColorKey
    label: str
    default: str


class UserSettingsCountryOption(UserSettingsModel):
    value: Country
    label: str


class UserSettingsActionOption(UserSettingsModel):
    value: ModWebUserPlateAction
    label: str
    icon: BrowserUtilityIcon


class AvatarActionOption(UserSettingsModel):
    value: AvatarAction
    label: str


class UserSettingsState(UserSettingsModel):
    """Account data refreshed on both load and save."""

    identity: BrowserIdentity
    profile: UserSettingsProfile
    avatar_actions: tuple[AvatarActionOption, ...]


class UserSettingsConfiguration(UserSettingsState):
    defaults: ModWebUserSettings
    colors: tuple[UserSettingsColorOption, ...]
    countries: tuple[UserSettingsCountryOption, ...]
    actions: tuple[UserSettingsActionOption, ...]


class UserSettingsSaveResult(UserSettingsState):
    changed: bool
