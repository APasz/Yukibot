"""Shared destinations for the account avatar, pinned actions and utilities menu."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from types import MappingProxyType

from _security import Power_Level
from user_preferences import AvatarAction, ModWebUserPlateAction, PinnedAction
from web_api.browser import (
    BROWSER_UTILITY_DIALOGS, USER_SETTINGS_PATH, BrowserPinnedUtility, BrowserUtilityDialog, BrowserUtilityIcon,
    BrowserUtilityLink,
)
from web_api.preview_routes import DEV_PREVIEWS_PATH
from web_api.user_settings_models import AvatarActionOption, UserSettingsActionOption

DEV_PREVIEWS_LEVEL = Power_Level.root
_HOME_LINK = BrowserUtilityLink(label="Home", href="/mod-web")
_DEV_PREVIEWS_LINK = BrowserUtilityLink(label="Dev Previews", href=DEV_PREVIEWS_PATH, icon="terminal")


@dataclass(frozen=True, slots=True)
class UserPlateLinks:
    """Immutable choices shared by accounts with the same access and enabled features."""

    by_action: Mapping[AvatarAction, BrowserUtilityLink]
    utilities: tuple[BrowserUtilityLink, ...]
    avatar_actions: tuple[AvatarActionOption, ...]

    def pinned_utilities(self, pins: tuple[PinnedAction, ...]) -> tuple[BrowserPinnedUtility, ...]:
        """Follow menu order and skip unavailable actions without dropping their preferences."""
        modes = {pin.action: pin.icon_only for pin in pins}
        return tuple(
            _pinned_link(action, modes[action])
            for action in self.by_action
            if isinstance(action, ModWebUserPlateAction) and action in modes
        )


@cache
def _pinned_link(action: ModWebUserPlateAction, icon_only: bool) -> BrowserPinnedUtility:
    return BrowserPinnedUtility.model_validate({**_UTILITY_LINKS[action].model_dump(), "icon_only": icon_only})


@dataclass(frozen=True, slots=True)
class UserPlateActionSpec:
    """Stable label and icon for one selectable user-plate action."""

    action: ModWebUserPlateAction
    label: str
    icon: BrowserUtilityIcon
    url: str | None = None
    minimum_level: Power_Level = Power_Level.guest

    @property
    def dialog(self) -> BrowserUtilityDialog | None:
        return self.action if self.action in BROWSER_UTILITY_DIALOGS else None

    @property
    def href(self) -> str:
        """Link to a page or open a calculator on the guest-accessible Settings page."""
        if self.url:
            return self.url
        if self.dialog is None:
            raise ValueError(f"Missing destination for {self.action}.")
        return f"{USER_SETTINGS_PATH}?utility={self.action.value}"


_USER_PLATE_ACTION_SPECS: tuple[UserPlateActionSpec, ...] = (
    UserPlateActionSpec(
        ModWebUserPlateAction.MIRRORS,
        "Mirrors",
        "cloud_sync",
        "/mod-web/mirrors",
        Power_Level.user,
    ),
    UserPlateActionSpec(
        ModWebUserPlateAction.INSTALL_APP,
        "Install App",
        "download",
        "/mod-web/app-installer",
        Power_Level.sudo,
    ),
    UserPlateActionSpec(ModWebUserPlateAction.SETTINGS, "Settings", "settings", USER_SETTINGS_PATH),
    UserPlateActionSpec(
        ModWebUserPlateAction.NETWORK_DIAGNOSTICS,
        "Network",
        "network_check",
        "/mod-web/network",
        Power_Level.visitor,
    ),
    UserPlateActionSpec(
        ModWebUserPlateAction.STANDARD_DRINKS, "Standard drinks", "local_bar"
    ),
    UserPlateActionSpec(
        ModWebUserPlateAction.CURRENCY, "Currency", "currency_exchange"
    ),
    UserPlateActionSpec(ModWebUserPlateAction.DISCORD_TIME, "Discord Time", "schedule"),
    UserPlateActionSpec(
        ModWebUserPlateAction.UNIT_CONVERTER, "Unit converter", "straighten"
    ),
    UserPlateActionSpec(ModWebUserPlateAction.ALIASES, "Profile", "badge", "/profile", Power_Level.visitor),
    UserPlateActionSpec(ModWebUserPlateAction.USERS, "Users", "badge", "/users", Power_Level.admin),
    UserPlateActionSpec(ModWebUserPlateAction.ABOUT, "About", "info", "/auth/about"),
    UserPlateActionSpec(
        ModWebUserPlateAction.LOG_OUT, "Log out", "logout", "/auth/logout"
    ),
)
PINNED_ACTION_OPTIONS = tuple(
    UserSettingsActionOption(value=spec.action, label=spec.label, icon=spec.icon)
    for spec in _USER_PLATE_ACTION_SPECS
)
_UTILITY_LINKS = {
    spec.action: BrowserUtilityLink(label=spec.label, href=spec.href, icon=spec.icon, dialog=spec.dialog)
    for spec in _USER_PLATE_ACTION_SPECS
}


def user_plate_action_icons_by_label() -> dict[str, BrowserUtilityIcon]:
    """Return the icon for each user-plate option label."""
    return {spec.label: spec.icon for spec in _USER_PLATE_ACTION_SPECS}


@cache
def available_user_plate_links(
    *, level: Power_Level, include_mirrors: bool, indev: bool
) -> UserPlateLinks:
    """Only cache presentation data. Session checks and per-user pins stay with the caller."""
    links: dict[AvatarAction, BrowserUtilityLink] = {}
    if level >= Power_Level.visitor:
        links["home"] = _HOME_LINK
    if indev and level >= DEV_PREVIEWS_LEVEL:
        links["dev_previews"] = _DEV_PREVIEWS_LINK
    for spec in _USER_PLATE_ACTION_SPECS:
        if spec.action is ModWebUserPlateAction.MIRRORS and not include_mirrors:
            continue
        if level >= spec.minimum_level:
            links[spec.action] = _UTILITY_LINKS[spec.action]
    return UserPlateLinks(
        by_action=MappingProxyType(links),
        utilities=tuple(link for action, link in links.items() if action != "home"),
        avatar_actions=tuple(AvatarActionOption(value=action, label=link.label) for action, link in links.items()),
    )
