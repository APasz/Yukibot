"""Installation identities shared with browser contracts without runtime setup."""

import enum
import re
from operator import is_none
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator

INSTALL_PREFLIGHT_SECRET: Final = "preflight-secret"
DEFAULT_INSTANCE_KEY: Final[str] = "alpha"
FACTORIO_DEFAULT_SAVE_FILE: Final[str] = "New World.zip"
MAX_INSTALL_PORT: Final = 65535
DEFAULT_MINECRAFT_SERVER_PORT: Final = 25565
DEFAULT_MINECRAFT_RCON_PORT: Final = 25575
STEAM_GAME_SERVER_LOGIN_TOKEN_MANAGEMENT_URL: Final[str] = (
    "https://steamcommunity.com/dev/managegameservers"
)

type InstallPort = Annotated[int, Field(strict=True, ge=1, le=MAX_INSTALL_PORT)]
_INSTALL_PORT = TypeAdapter(InstallPort)


def optional_install_port(value: object, *, label: str = "Port") -> int | None:
    """Apply the request schema to adapter defaults and remote recipes."""
    if value is None:
        return None
    try:
        return _INSTALL_PORT.validate_python(value)
    except ValidationError:
        raise ValueError(f"{label} must be an integer between 1 and {MAX_INSTALL_PORT}.") from None


class MinecraftLoader(enum.StrEnum):
    VANILLA = "vanilla"
    FORGE = "forge"
    NEOFORGE = "neoforge"
    FABRIC = "fabric"
    QUILT = "quilt"
    LEGACY_FABRIC = "legacy_fabric"

    @property
    def display_name(self) -> str:
        if self is MinecraftLoader.NEOFORGE:
            return "NeoForge"
        if self is MinecraftLoader.LEGACY_FABRIC:
            return "Legacy Fabric"
        return self.title()


MINECRAFT_MOD_RELEASE: Final = "1.21.1"
InstallableLoader = Literal[MinecraftLoader.FABRIC, MinecraftLoader.NEOFORGE]
LOADER_VERSION_PATTERN: Final = r"^[0-9]+\.[0-9]+\.[0-9]+(?:-[a-zA-Z0-9]+(?:[.-][a-zA-Z0-9]+)*)?$"
type LoaderVersion = Annotated[str, Field(pattern=LOADER_VERSION_PATTERN, max_length=64)]
type ModdedGameVersion = Annotated[str, Field(pattern=rf"^{re.escape(MINECRAFT_MOD_RELEASE)}$")]


class MinecraftLoaderBuild(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    loader: InstallableLoader
    version: LoaderVersion


class MinecraftLoaderCatalog(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    loader: InstallableLoader
    game_version: str
    stable: tuple[LoaderVersion, ...]
    prereleases: tuple[LoaderVersion, ...]

    @model_validator(mode="after")
    def validate_builds(self) -> "MinecraftLoaderCatalog":
        versions = self.stable + self.prereleases
        if not versions:
            raise ValueError(f"No {self.loader.display_name} builds available for Minecraft {self.game_version}.")
        if len(set(versions)) != len(versions):
            raise ValueError("Loader builds must be unique.")
        if any("-" in version for version in self.stable):
            raise ValueError("Stable builds cannot include prereleases.")
        return self


class MinecraftInstallOptions(BaseModel):
    """Public node inputs. The RCON password stays on the owning node."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    mod_loader: MinecraftLoaderBuild | None = Field(default=None, exclude_if=is_none)
    accept_eula: bool = False
    rcon_port: InstallPort = DEFAULT_MINECRAFT_RCON_PORT
    max_heap_gib: int = Field(default=4, ge=1)


def require_minecraft_options(
    options: MinecraftInstallOptions | None, game_port: int | None,
) -> MinecraftInstallOptions:
    if options is None or not options.accept_eula:
        raise ValueError("Accept the Minecraft EULA before installing.")
    if options.rcon_port == (game_port or DEFAULT_MINECRAFT_SERVER_PORT):
        raise ValueError("Game and RCON ports must be different.")
    return options


class AppInstallProfile(enum.StrEnum):
    STANDARD = "standard"
    UNDEAD_LEGACY = "undead_legacy"

    @property
    def base_scope(self) -> str | None:
        """The required app scope, or None for a universal profile."""
        match self:
            case AppInstallProfile.STANDARD:
                return None
            case AppInstallProfile.UNDEAD_LEGACY:
                return "sevendays"

    @property
    def display_name(self) -> str:
        match self:
            case AppInstallProfile.STANDARD:
                return "Standard"
            case AppInstallProfile.UNDEAD_LEGACY:
                return "Undead Legacy"

    def validate_scope(self, scope: str | None) -> None:
        required = self.base_scope
        if required is not None and scope != required:
            raise ValueError(f"{self.display_name} requires the {required} app scope.")


class AppInstallInput(enum.StrEnum):
    """A typed app-specific value requested by an installation recipe."""

    ADMIN_PASSWORD = "admin_password"
    GAME_SERVER_LOGIN_TOKEN = "steam_game_server_login_token"
    BEAMMP_AUTH_KEY = "beammp_auth_key"
    FACTORIO_USERNAME = "factorio_username"
    FACTORIO_TOKEN = "factorio_token"
    FACTORIO_PASSWORD = "factorio_password"

    @property
    def label(self) -> str:
        if self is AppInstallInput.BEAMMP_AUTH_KEY:
            return "BeamMP AuthKey"
        if self is AppInstallInput.ADMIN_PASSWORD:
            return "Admin password"
        if self is AppInstallInput.GAME_SERVER_LOGIN_TOKEN:
            return "Steam Game Server Login Token (GSLT)"
        if self is AppInstallInput.FACTORIO_USERNAME:
            return "Factorio username"
        if self is AppInstallInput.FACTORIO_TOKEN:
            return "Factorio token"
        if self is AppInstallInput.FACTORIO_PASSWORD:
            return "Factorio account password"
        raise ValueError(f"Unsupported app installation input: {self}")

    @property
    def help_text(self) -> str:
        if self is AppInstallInput.BEAMMP_AUTH_KEY:
            return "Create an AuthKey in Keymaster. Use the key on only one running server at a time."
        if self is AppInstallInput.ADMIN_PASSWORD:
            return "For a new Satisfactory server, use this password when claiming it in the game client."
        if self is AppInstallInput.GAME_SERVER_LOGIN_TOKEN:
            return "Create a unique GSLT for this server in Steam Game Server Accounts. It is stored write-only."
        if self is AppInstallInput.FACTORIO_USERNAME:
            return "Your factorio.com username, required for public listing."
        if self is AppInstallInput.FACTORIO_TOKEN:
            return "Use the authentication token from your Factorio account profile."
        if self is AppInstallInput.FACTORIO_PASSWORD:
            return "Your Factorio account password, used instead of a token."
        raise ValueError(f"Unsupported app installation input: {self}")

    @property
    def action_label(self) -> str | None:
        """Optional external action that helps satisfy this requirement."""

        if self is AppInstallInput.BEAMMP_AUTH_KEY:
            return "Open BeamMP Keymaster"
        if self is AppInstallInput.GAME_SERVER_LOGIN_TOKEN:
            return "Manage tokens on Steam"
        if self is AppInstallInput.FACTORIO_TOKEN:
            return "Open Factorio profile"
        return None

    @property
    def action_url(self) -> str | None:
        """Optional external action URL that helps satisfy this requirement."""

        if self is AppInstallInput.BEAMMP_AUTH_KEY:
            return "https://keymaster.beammp.com/"
        if self is AppInstallInput.GAME_SERVER_LOGIN_TOKEN:
            return STEAM_GAME_SERVER_LOGIN_TOKEN_MANAGEMENT_URL
        if self is AppInstallInput.FACTORIO_TOKEN:
            return "https://factorio.com/profile"
        return None

    @property
    def required(self) -> bool:
        """Whether every installation requires this input, independent of setup choices."""
        return self in (AppInstallInput.ADMIN_PASSWORD, AppInstallInput.GAME_SERVER_LOGIN_TOKEN, AppInstallInput.BEAMMP_AUTH_KEY)

    @property
    def is_secret(self) -> bool:
        return self is not AppInstallInput.FACTORIO_USERNAME

    def normalise(self, value: str) -> str:
        """Preserve account passwords exactly while trimming other installer values."""
        return value if self is AppInstallInput.FACTORIO_PASSWORD else value.strip()


type FactorioCredentialKind = Literal[AppInstallInput.FACTORIO_TOKEN, AppInstallInput.FACTORIO_PASSWORD]
type InstallCredentialKind = FactorioCredentialKind | Literal[AppInstallInput.BEAMMP_AUTH_KEY]
FACTORIO_CREDENTIAL_KINDS: Final[tuple[FactorioCredentialKind, ...]] = (
    AppInstallInput.FACTORIO_TOKEN, AppInstallInput.FACTORIO_PASSWORD,
)


class CredentialScope(enum.StrEnum):
    FACTORIO = "factorio"
    BEAMMP = "beammp"

    @property
    def label(self) -> str:
        match self:
            case CredentialScope.BEAMMP:
                return "BeamMP"
            case CredentialScope.FACTORIO:
                return "Factorio"

    @classmethod
    def for_kind(cls, kind: InstallCredentialKind) -> "CredentialScope":
        if kind == AppInstallInput.BEAMMP_AUTH_KEY:
            return cls.BEAMMP
        if kind in FACTORIO_CREDENTIAL_KINDS:
            return cls.FACTORIO
        raise ValueError("Unsupported authentication type.")
