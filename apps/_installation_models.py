"""Typed installation contracts shared by adapters, installers and user interfaces."""

import enum
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from apps._config import AppVersion, SteamUpdateConfig
from apps._steam import (
    STEAM_GAME_SERVER_LOGIN_TOKEN_MANAGEMENT_URL,
    normalise_steam_game_server_login_token,
)


@dataclass(frozen=True, slots=True)
class AppInstanceCreateRequest:
    scope: str
    instance_key: str
    friendly_name: str
    subfolder: str
    port: int | None = None
    server_log_file: str | None = None
    admin_password: str | None = field(default=None, repr=False)
    steam_branch: str | None = None
    initial_version: AppVersion | None = None
    clear_template_version: bool = False
    steam_game_server_login_token: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if type(self.clear_template_version) is not bool:
            raise TypeError("clear_template_version must be a boolean.")
        if self.clear_template_version and self.initial_version is not None:
            raise ValueError(
                "An app instance cannot clear and set its initial version."
            )


type AppSteamInstallPostProcessor = Callable[
    [Path, AppInstanceCreateRequest], Awaitable[None]
]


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


def _validate_install_inputs(
    *,
    install_inputs: tuple[AppInstallInput, ...],
    game_app_id: int | None,
    owner: str,
) -> None:
    """Validate input declarations and the Steam game required to issue a GSLT."""

    if not isinstance(install_inputs, tuple) or any(
        not isinstance(value, AppInstallInput) for value in install_inputs
    ):
        raise TypeError(
            "Installation inputs must be a tuple of AppInstallInput values."
        )
    if len(set(install_inputs)) != len(install_inputs):
        raise ValueError("Installation inputs must not contain duplicates.")
    requires_game_server_login_token = (
        AppInstallInput.GAME_SERVER_LOGIN_TOKEN in install_inputs
    )
    if requires_game_server_login_token != (game_app_id is not None):
        raise ValueError(
            f"{owner} must define a Steam Game Server Login Token app ID exactly when it requires a token."
        )
    if game_app_id is not None and (type(game_app_id) is not int or game_app_id <= 0):
        raise ValueError(
            "Steam Game Server Login Token app ID must be a positive integer."
        )


@dataclass(frozen=True, slots=True)
class AppSteamInstallRecipe:
    """A supported SteamCMD-backed app installation target."""

    scope: str
    label: str
    default_port: int | None
    steam_update: SteamUpdateConfig
    inputs: tuple[AppInstallInput, ...] = ()
    game_server_login_token_app_id: int | None = None
    post_steam_install: AppSteamInstallPostProcessor | None = None

    def __post_init__(self) -> None:
        _validate_install_inputs(
            install_inputs=self.inputs,
            game_app_id=self.game_server_login_token_app_id,
            owner="Steam install recipes",
        )


@dataclass(frozen=True, slots=True)
class AppInstanceCreationPlan:
    """Validated immutable inputs for a new managed app instance."""

    scope: str
    instance_key: str
    friendly_name: str
    subfolder: Path
    directory: Path
    server_log_file: str | None
    admin_password: str | None = field(repr=False)
    steam_branch: str | None
    scope_path: Path
    instances_path: Path


@dataclass(frozen=True, slots=True)
class AppInstanceInstallDefaults:
    """Suggested identity values for a newly installed app instance."""

    instance_key: str
    subfolder: str


@dataclass(frozen=True, slots=True)
class AppInstanceTemplate:
    label: str | None = None
    install_inputs: tuple[AppInstallInput, ...] = ()
    game_server_login_token_app_id: int | None = None
    mods_dir: str | None = None
    client_mods_dir: str | None = None
    client_overrides_dir: str | None = None
    server_log_file: str | None = None
    join_port: int | None = None
    api_host: str | None = None
    api_port: int | None = None
    steam_update: SteamUpdateConfig | None = None
    steam_update_factory: Callable[[], SteamUpdateConfig] | None = None
    post_steam_install: AppSteamInstallPostProcessor | None = None

    first_install_subfolder: str | None = None
    validate_install_request: Callable[[AppInstanceCreateRequest], None] | None = None

    def validate_request(self, request: AppInstanceCreateRequest) -> None:
        """Enforce declared inputs and the adapter's additional installation rules."""

        for install_input in self.install_inputs:
            if install_input is AppInstallInput.ADMIN_PASSWORD:
                if request.admin_password is None or not request.admin_password.strip():
                    raise ValueError("Admin password must not be empty.")
            elif install_input is AppInstallInput.GAME_SERVER_LOGIN_TOKEN:
                if request.steam_game_server_login_token is None:
                    raise ValueError("Steam Game Server Login Token is required.")
                normalise_steam_game_server_login_token(
                    request.steam_game_server_login_token
                )
        if self.validate_install_request is not None:
            self.validate_install_request(request)

    def __post_init__(self) -> None:
        if self.steam_update is not None and self.steam_update_factory is not None:
            raise ValueError(
                "App instance templates may define either a Steam config or a Steam config factory."
            )
        _validate_install_inputs(
            install_inputs=self.install_inputs,
            game_app_id=self.game_server_login_token_app_id,
            owner="App instance templates",
        )

    def resolved_steam_update(self) -> SteamUpdateConfig | None:
        """Resolve this template's Steam configuration on demand."""

        if self.steam_update is not None:
            return self.steam_update
        if self.steam_update_factory is None:
            return None
        resolved = self.steam_update_factory()
        if not isinstance(resolved, SteamUpdateConfig):
            raise TypeError("Steam update factories must return a SteamUpdateConfig.")
        return resolved

    def to_payload(self) -> dict[str, object]:
        payload: dict[str, object] = {}
        if self.mods_dir is not None:
            payload["mods_dir"] = self.mods_dir
        if self.client_mods_dir is not None:
            payload["client_mods_dir"] = self.client_mods_dir
        if self.client_overrides_dir is not None:
            payload["client_overrides_dir"] = self.client_overrides_dir
        if self.server_log_file is not None:
            payload["server_log_file"] = self.server_log_file
        if self.join_port is not None:
            payload["join_port"] = self.join_port
        if self.api_host is not None:
            payload["api_host"] = self.api_host
        if self.api_port is not None:
            payload["api_port"] = self.api_port
        steam_update = self.resolved_steam_update()
        if steam_update is not None:
            payload["steam_update"] = steam_update.model_dump(
                mode="json", exclude_none=True
            )
        return payload
