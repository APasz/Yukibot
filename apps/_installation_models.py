"""Typed installation contracts shared by adapters, installers and user interfaces."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from apps._install_types import AppInstallInput as AppInstallInput
from apps._install_types import MinecraftInstallOptions
from apps._config import AppVersion, FactorioUpdateConfig, SteamUpdateConfig
from apps._steam import (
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
    factorio_update: FactorioUpdateConfig | None = None
    minecraft: MinecraftInstallOptions | None = None
    planned_directory: Path | None = None

    def __post_init__(self) -> None:
        if type(self.clear_template_version) is not bool:
            raise TypeError("clear_template_version must be a boolean.")
        if self.clear_template_version and self.initial_version is not None:
            raise ValueError(
                "An app instance cannot clear and set its initial version."
            )
        if self.factorio_update is not None and self.scope != "factorio":
            raise ValueError("Factorio installation settings require the Factorio scope.")
        if self.minecraft is not None and self.scope != "minecraft":
            raise ValueError("Minecraft installation settings require the Minecraft scope.")


type AppSteamInstallPostProcessor = Callable[
    [Path, AppInstanceCreateRequest], Awaitable[None]
]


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


@dataclass(frozen=True, slots=True, kw_only=True)
class AppInstallRecipe:
    """Common adapter-owned inputs for a supported installation target."""

    scope: str
    label: str
    default_port: int | None
    inputs: tuple[AppInstallInput, ...] = ()
    game_server_login_token_app_id: int | None = None

    def __post_init__(self) -> None:
        _validate_install_inputs(
            install_inputs=self.inputs,
            game_app_id=self.game_server_login_token_app_id,
            owner="App install recipes",
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class AppSteamInstallRecipe(AppInstallRecipe):
    steam_update: SteamUpdateConfig
    post_steam_install: AppSteamInstallPostProcessor | None = None


type NativeInstallProgress = Callable[[str, float], None]


class NativeInstallRelease(Protocol):
    """One publisher release, resolved on the node and installed into staging."""

    @property
    def branch_id(self) -> str: ...

    @property
    def label(self) -> str: ...

    async def prepare_install(
        self, directory: Path, request: AppInstanceCreateRequest,
        inputs: Mapping[AppInstallInput, str], report: NativeInstallProgress,
    ) -> AppVersion: ...


type NativeReleaseDiscovery = Callable[[], Awaitable[tuple[NativeInstallRelease, ...]]]


@dataclass(frozen=True, slots=True, kw_only=True)
class AppNativeInstallRecipe(AppInstallRecipe):
    discover: NativeReleaseDiscovery
    releases: tuple[NativeInstallRelease, ...] = ()

    def release(self, branch_id: str) -> NativeInstallRelease:
        """Require the exact release selected during setup."""
        for release in self.releases:
            if release.branch_id == branch_id:
                return release
        raise ValueError("The selected release is unavailable. Refresh the release list.")


@dataclass(frozen=True, slots=True, kw_only=True)
class AppFactorioInstallRecipe(AppInstallRecipe):
    factorio_update: FactorioUpdateConfig

    def __post_init__(self) -> None:
        AppInstallRecipe.__post_init__(self)
        if self.scope != "factorio":
            raise ValueError("Factorio installation recipes require the Factorio scope.")


@dataclass(frozen=True, slots=True)
class AppInstanceCreationPlan:
    """Validated immutable inputs for a new managed app instance."""

    scope: str
    instance_key: str
    friendly_name: str
    subfolder: Path
    directory: Path
    join_port: int | None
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
    factorio_update: FactorioUpdateConfig | None = None
    native_releases: NativeReleaseDiscovery | None = None
    post_steam_install: AppSteamInstallPostProcessor | None = None

    first_install_subfolder: str | None = None
    validate_install_request: Callable[[AppInstanceCreateRequest], None] | None = None
    inherit_instance_settings: bool = True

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
        if type(self.inherit_instance_settings) is not bool:
            raise TypeError("inherit_instance_settings must be a boolean.")
        if self.steam_update is not None and self.steam_update_factory is not None:
            raise ValueError(
                "App instance templates may define either a Steam config or a Steam config factory."
            )
        sources = (self.factorio_update, self.native_releases, self.steam_update, self.steam_update_factory)
        if sum(source is not None for source in sources) > 1:
            raise ValueError("App instance templates must define only one installation source.")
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
        if self.factorio_update is not None:
            payload["factorio_update"] = self.factorio_update.model_dump(mode="json", exclude_none=True)
        return payload
