"""Installation identities shared with browser contracts without runtime setup."""

import enum
import re
from dataclasses import dataclass
from functools import lru_cache
from operator import is_none
from typing import Annotated, Final, Literal, cast, get_args

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictInt, TypeAdapter, ValidationError, model_validator

INSTALL_PREFLIGHT_SECRET: Final = "preflight-secret"
DEFAULT_INSTANCE_KEY: Final[str] = "alpha"
FACTORIO_DEFAULT_SAVE_FILE: Final[str] = "New World.zip"
MAX_INSTALL_PORT: Final = 65535
DEFAULT_MINECRAFT_SERVER_PORT: Final = 25565
DEFAULT_MINECRAFT_RCON_PORT: Final = 25575
DEFAULT_MINECRAFT_HEAP_GIB: Final = 4
STEAM_GAME_SERVER_LOGIN_TOKEN_MANAGEMENT_URL: Final[str] = (
    "https://steamcommunity.com/dev/managegameservers"
)

type InstallPort = Annotated[int, Field(strict=True, ge=1, le=MAX_INSTALL_PORT)]
type MinecraftHeapGiB = Annotated[int, Field(strict=True, ge=1)]
_JavaMajor = Literal[8, 17, 21, 25]
MinecraftJava = Annotated[_JavaMajor, BeforeValidator(TypeAdapter(StrictInt).validate_python)]
MANAGED_JAVA: Final[tuple[MinecraftJava, ...]] = tuple(sorted(get_args(_JavaMajor)))
MINECRAFT_RELEASE_PATTERN: Final = r"^[0-9]+\.[0-9]+(?:\.[0-9]+)?$"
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

    @staticmethod
    def validate_scope(scope: str | None) -> None:
        if scope != "minecraft":
            raise ValueError("Minecraft loaders require the Minecraft scope.")

    @property
    def display_name(self) -> str:
        if self is MinecraftLoader.NEOFORGE:
            return "NeoForge"
        if self is MinecraftLoader.LEGACY_FABRIC:
            return "Legacy Fabric"
        return self.title()


InstallableLoader = Literal[MinecraftLoader.FABRIC, MinecraftLoader.FORGE, MinecraftLoader.NEOFORGE]
type LoaderVersionKey = tuple[int, int, int] | tuple[int, int, int, int]
_VERSION_NUMBER = r"(?:0|[1-9][0-9]*)"
_LOADER_VERSION = re.compile(
    rf"^{_VERSION_NUMBER}(?:\.{_VERSION_NUMBER}){{2,3}}(?:-[a-zA-Z0-9]+(?:[.-][a-zA-Z0-9]+)*)?$"
)
_MAX_LOADER_VERSION_LENGTH = 64
type LoaderVersion = Annotated[str, Field(pattern=_LOADER_VERSION.pattern, max_length=_MAX_LOADER_VERSION_LENGTH)]


@dataclass(frozen=True, slots=True, kw_only=True)
class LoaderRange:
    """Builds available for one Minecraft release, shared by discovery and request validation."""

    minimum: LoaderVersionKey | None = None
    maximum: LoaderVersionKey | None = None
    prefix: str = ""

    def __post_init__(self) -> None:
        if self.minimum is not None and self.maximum is not None:
            if len(self.minimum) != len(self.maximum) or self.minimum > self.maximum:
                raise ValueError("Loader version bounds must have the same length and be in ascending order.")

    def version_key(self, version: str) -> LoaderVersionKey | None:
        if self.prefix and not version.startswith(self.prefix):
            return None
        if len(version) > _MAX_LOADER_VERSION_LENGTH or not _LOADER_VERSION.fullmatch(version):
            return None
        core, _, prerelease = version.partition("-")
        bound = self.minimum or self.maximum
        key = cast(LoaderVersionKey, tuple(map(int, core.split("."))))
        if len(key) != (len(bound) if bound else 3):
            return None
        if self.minimum is not None and (key < self.minimum or (key == self.minimum and prerelease)):
            return None
        if self.maximum is not None and key > self.maximum:
            return None
        return key


type _LoaderSupport = dict[InstallableLoader, LoaderRange]
PINNED_MINECRAFT_RELEASES: Final[dict[str, _LoaderSupport]] = {
    "1.21.11": {MinecraftLoader.FABRIC: LoaderRange(minimum=(0, 18, 1))},
    "1.21.1": {
        MinecraftLoader.FABRIC: LoaderRange(minimum=(0, 15, 11)),
        MinecraftLoader.NEOFORGE: LoaderRange(prefix="21.1."),
    },
    "1.20.1": {
        MinecraftLoader.FABRIC: LoaderRange(minimum=(0, 14, 19)),
        MinecraftLoader.FORGE: LoaderRange(prefix="47."),
    },
    "1.19.2": {
        MinecraftLoader.FABRIC: LoaderRange(minimum=(0, 14, 6)),
        MinecraftLoader.FORGE: LoaderRange(prefix="43."),
    },
    "1.18.2": {
        MinecraftLoader.FABRIC: LoaderRange(minimum=(0, 13, 3)),
        MinecraftLoader.FORGE: LoaderRange(prefix="40."),
    },
    "1.16.5": {
        MinecraftLoader.FABRIC: LoaderRange(minimum=(0, 12, 12)),
        # ModLauncher 8.1.3 is required on current Java 8 runtimes.
        MinecraftLoader.FORGE: LoaderRange(prefix="36.", minimum=(36, 2, 26)),
    },
    "1.12.2": {
        # Earlier builds lack the executable launcher. Later installers lack a published SHA-256.
        MinecraftLoader.FORGE: LoaderRange(minimum=(14, 23, 5, 2854), maximum=(14, 23, 5, 2860)),
    },
}
MINECRAFT_LOADERS: Final[dict[str, _LoaderSupport]] = {
    # Offer this build only while Mojang lists it as the latest stable release.
    "26.4.1": {MinecraftLoader.FABRIC: LoaderRange(minimum=(0, 20, 1))},
    **{game: loaders for game, loaders in PINNED_MINECRAFT_RELEASES.items() if loaders},
}
_MODDED_RELEASE_PATTERN = rf"^(?:{'|'.join(map(re.escape, MINECRAFT_LOADERS))})$"
type ModdedGameVersion = Annotated[str, Field(pattern=_MODDED_RELEASE_PATTERN)]


@lru_cache(maxsize=len(MINECRAFT_LOADERS) + 1)
def minecraft_java_versions(game_version: str) -> tuple[MinecraftJava, ...]:
    """Recommend the first eligible runtime without fetching every Mojang release manifest."""
    if not re.fullmatch(MINECRAFT_RELEASE_PATTERN, game_version):
        raise ValueError("Invalid Minecraft release.")
    version = tuple(map(int, game_version.split(".")))
    if version >= (26, 1):
        minimum = 25
    elif version >= (1, 20, 5):
        minimum = 21
    elif version >= (1, 17):
        minimum = 17
    else:
        minimum = 8
    return tuple(major for major in MANAGED_JAVA if major >= minimum)


def validate_java_versions(game_version: str, versions: tuple[MinecraftJava, ...]) -> None:
    """Older nodes omit the choices. A current node must put the release recommendation first."""
    if versions and versions != minecraft_java_versions(game_version):
        raise ValueError("Invalid Java versions for this release.")


def minecraft_java(game_version: str, selected: MinecraftJava | None, *, required: int | None = None) -> MinecraftJava:
    """Enforce both the catalogue minimum and Mojang's verified requirement when available."""
    versions = minecraft_java_versions(game_version)
    major = selected if selected is not None else versions[0]
    minimum = versions[0] if required is None else max(versions[0], required)
    if major < minimum:
        raise ValueError(f"Minecraft {game_version} requires Java {minimum} or later.")
    return major


def require_loader_support(game_version: str, loader: InstallableLoader) -> LoaderRange:
    try:
        return MINECRAFT_LOADERS[game_version][loader]
    except KeyError:
        raise ValueError(f"{loader.display_name} is unavailable for Minecraft {game_version}.") from None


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
        support = require_loader_support(self.game_version, self.loader)
        if self.loader is MinecraftLoader.FORGE and not self.stable:
            raise ValueError("Forge requires a recommended build.")
        newest: LoaderVersionKey | None = None
        previous: LoaderVersionKey | None = None
        for version in self.stable:
            key = support.version_key(version)
            if key is None or "-" in version:
                raise ValueError("Invalid stable loader build.")
            if previous is not None and key > previous:
                raise ValueError("Stable builds must list the newest version first.")
            if newest is None:
                newest = key
            previous = key
        for version in self.prereleases:
            key = support.version_key(version)
            if key is None or ("-" not in version and newest is not None and key <= newest):
                raise ValueError("Expected a newer build or prerelease.")
        return self


class MinecraftInstallOptions(BaseModel):
    """Public node inputs. The RCON password stays on the owning node."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    mod_loader: MinecraftLoaderBuild | None = Field(default=None, exclude_if=is_none)
    java_major: MinecraftJava | None = Field(default=None, exclude_if=is_none)
    accept_eula: bool = False
    rcon_port: InstallPort = DEFAULT_MINECRAFT_RCON_PORT
    max_heap_gib: MinecraftHeapGiB = DEFAULT_MINECRAFT_HEAP_GIB


def require_minecraft_options(
    options: MinecraftInstallOptions | None, game_port: int | None, game_version: str,
) -> MinecraftInstallOptions:
    if options is None or not options.accept_eula:
        raise ValueError("Accept the Minecraft EULA before installing.")
    if options.rcon_port == (game_port or DEFAULT_MINECRAFT_SERVER_PORT):
        raise ValueError("Game and RCON ports must be different.")
    if options.java_major is not None:
        minecraft_java(game_version, options.java_major)
    build = options.mod_loader
    if build and require_loader_support(game_version, build.loader).version_key(build.version) is None:
        raise ValueError(f"{build.loader.display_name} {build.version} is unavailable for Minecraft {game_version}.")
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
