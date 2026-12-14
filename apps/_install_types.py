"""Installation identities shared with browser contracts without runtime setup."""

import enum
from typing import Final

DEFAULT_INSTANCE_KEY: Final[str] = "alpha"
STEAM_GAME_SERVER_LOGIN_TOKEN_MANAGEMENT_URL: Final[str] = (
    "https://steamcommunity.com/dev/managegameservers"
)


class AppInstallProfile(enum.StrEnum):
    STANDARD = "standard"
    UNDEAD_LEGACY = "undead_legacy"


class AppInstallInput(enum.StrEnum):
    """A typed app-specific value requested by an installation recipe."""

    ADMIN_PASSWORD = "admin_password"
    GAME_SERVER_LOGIN_TOKEN = "steam_game_server_login_token"

    @property
    def label(self) -> str:
        if self is AppInstallInput.ADMIN_PASSWORD:
            return "Admin password"
        if self is AppInstallInput.GAME_SERVER_LOGIN_TOKEN:
            return "Steam Game Server Login Token (GSLT)"
        raise ValueError(f"Unsupported app installation input: {self}")

    @property
    def help_text(self) -> str:
        if self is AppInstallInput.ADMIN_PASSWORD:
            return "For a new Satisfactory server, use this password when claiming it in the game client."
        if self is AppInstallInput.GAME_SERVER_LOGIN_TOKEN:
            return "Create a unique GSLT for this server in Steam Game Server Accounts. It is stored write-only."
        raise ValueError(f"Unsupported app installation input: {self}")

    @property
    def action_label(self) -> str | None:
        """Optional external action that helps satisfy this requirement."""

        if self is AppInstallInput.ADMIN_PASSWORD:
            return None
        if self is AppInstallInput.GAME_SERVER_LOGIN_TOKEN:
            return "Manage tokens on Steam"
        raise ValueError(f"Unsupported app installation input: {self}")

    @property
    def action_url(self) -> str | None:
        """Optional external action URL that helps satisfy this requirement."""

        if self is AppInstallInput.ADMIN_PASSWORD:
            return None
        if self is AppInstallInput.GAME_SERVER_LOGIN_TOKEN:
            return STEAM_GAME_SERVER_LOGIN_TOKEN_MANAGEMENT_URL
        raise ValueError(f"Unsupported app installation input: {self}")

    @property
    def is_secret(self) -> bool:
        return (
            self is AppInstallInput.ADMIN_PASSWORD
            or self is AppInstallInput.GAME_SERVER_LOGIN_TOKEN
        )
