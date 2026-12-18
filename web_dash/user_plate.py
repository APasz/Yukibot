"""Presentation metadata for actions that users can pin to their dashboard plate."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from _security import Power_Level
from web_api.browser import USER_SETTINGS_PATH, BrowserUtilityIcon

from .user_settings import ModWebUserPlateAction


@dataclass(frozen=True, slots=True)
class UserPlateActionSpec:
    """Stable label and icon for one selectable user-plate action."""

    action: ModWebUserPlateAction
    label: str
    icon: BrowserUtilityIcon
    url: str | None = None
    minimum_level: Power_Level = Power_Level.guest

    @property
    def href(self) -> str:
        """Link to a page or open an existing utility on the dashboard."""
        return self.url or f"/mod-web?utility={self.action.value}"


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
        "Network Diagnostics",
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
    UserPlateActionSpec(ModWebUserPlateAction.ALIASES, "Aliases", "badge", "/aliases", Power_Level.visitor),
    UserPlateActionSpec(ModWebUserPlateAction.ABOUT, "About", "info", "/auth/about"),
    UserPlateActionSpec(
        ModWebUserPlateAction.LOG_OUT, "Log out", "logout", "/auth/logout"
    ),
)
_USER_PLATE_ACTION_SPEC_BY_ACTION: dict[ModWebUserPlateAction, UserPlateActionSpec] = {
    spec.action: spec for spec in _USER_PLATE_ACTION_SPECS
}


def user_plate_action_options() -> dict[str, str]:
    """Return the ordered choices for the user-plate multiselect."""
    return {spec.action.value: spec.label for spec in _USER_PLATE_ACTION_SPECS}


def user_plate_action_icons_by_label() -> dict[str, BrowserUtilityIcon]:
    """Return the icon for each user-plate option label."""
    return {spec.label: spec.icon for spec in _USER_PLATE_ACTION_SPECS}


def user_plate_action_spec(action: ModWebUserPlateAction) -> UserPlateActionSpec:
    """Return display metadata for a supported pinned action."""
    return _USER_PLATE_ACTION_SPEC_BY_ACTION[action]


def available_user_plate_actions(
    *, has_level: Callable[[Power_Level], bool], include_mirrors: bool
) -> tuple[UserPlateActionSpec, ...]:
    """Share utility visibility between the NiceGUI and standalone headers."""
    return tuple(
        spec
        for spec in _USER_PLATE_ACTION_SPECS
        if (spec.minimum_level is Power_Level.guest or has_level(spec.minimum_level))
        and (spec.action is not ModWebUserPlateAction.MIRRORS or include_mirrors)
    )
