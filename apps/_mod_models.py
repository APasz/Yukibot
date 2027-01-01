"""Mod configuration, source identity and capabilities shared without loading a bot profile."""

from __future__ import annotations

import base64
import enum
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from operator import is_none
from pathlib import PurePosixPath
from string import Formatter
from typing import Annotated, Literal
from urllib.parse import SplitResult, parse_qsl, quote, urlencode, urlsplit, urlunsplit

from modmux.models import Provider
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

from _errors import is_nonempty_text, require_type
from _json_data import is_dict
from apps._property_models import (
    normalise_optional_friendly_name,
    normalise_optional_text,
)
from apps._workshop_models import STEAM_WORKSHOP_HOST, STEAM_WORKSHOP_PATH, WorkshopState

CLIENT_PACK_CHANGELOG_MAX_LENGTH = 4000
CLIENT_PACK_METADATA_NAME_MAX_LENGTH = 100
CLIENT_PACK_METADATA_DESCRIPTION_MAX_LENGTH = 1000
CLIENT_PACK_FILENAME_TEMPLATE_MAX_LENGTH = 200
CLIENT_PACK_FILENAME_STEM_MAX_LENGTH = 180
CLIENT_PACK_FILENAME_TEMPLATE_DEFAULT = "{pack_name}-{version}"
CLIENT_PACK_FILENAME_PLACEHOLDERS: tuple[str, ...] = (
    "app_name",
    "pack_name",
    "version",
    "minecraft_version",
    "format",
)


CompatibilityId = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
CompatibilityTarget = Literal["server", "client"]
CompatibilityKind = Literal["missing", "duplicate", "conflict", "version", "loader", "metadata"]


class ModRequirement(BaseModel, frozen=True):
    """Identify a single required dependency, including JARs with multiple declarations."""

    model_config = ConfigDict(extra="forbid")
    target: CompatibilityTarget
    owner: str
    source: str
    dependency: str
    ranges: tuple[str, ...]


def require_unique_dependencies(requirements: Iterable[ModRequirement]) -> None:
    seen: set[ModRequirement] = set()
    for requirement in requirements:
        if requirement in seen:
            raise ValueError("Select only one substitute for each dependency.")
        seen.add(requirement)


class ModSubstitute(BaseModel):
    """An instance approval bound to the reviewed files and runtime."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    requirement: ModRequirement
    provider: str = Field(min_length=1)
    revision: CompatibilityId


class ModCompatibilityIssue(BaseModel):
    """A problem applies when all named mods are present and all alternatives in without are absent."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    id: CompatibilityId
    target: CompatibilityTarget
    kind: CompatibilityKind
    status: Literal["blocked", "warning", "overridden"]
    message: str
    mods: tuple[str, ...]
    without: tuple[str, ...] = ()


type LauncherFileStatus = Literal["exact", "local", "unverified", "mismatch"]


class LauncherFileReview(BaseModel):
    """Distribution decisions for one installed file. Never expose provider URLs or hashes."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str
    modrinth: LauncherFileStatus
    curseforge: LauncherFileStatus


class ModPackPreview(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    automation: Literal["available", "unchanged", "unavailable", "disabled"]
    changelog: str
    launcher_files: tuple[LauncherFileReview, ...] | None = Field(default=None, exclude_if=is_none)


def normalise_client_pack_changelog(raw: object, *, required: bool = False) -> str | None:
    text = normalise_optional_text(raw)
    if required and text is None:
        raise ValueError("Client pack publication requires a changelog.")
    if text is not None and len(text) > CLIENT_PACK_CHANGELOG_MAX_LENGTH:
        raise ValueError(f"client pack changelog must be at most {CLIENT_PACK_CHANGELOG_MAX_LENGTH} characters")
    return text


def _normalise_required_text(raw: object, *, field_name: str) -> str:
    text = normalise_optional_text(raw)
    if text is None:
        raise ValueError(f"{field_name} must not be empty")
    return text


class ModDownloadBlockReason(enum.StrEnum):
    SERVER_ONLY = "server_only"
    BUILTIN = "builtin"
    ARTIFACT = "artifact"
    OTHER = "other"

    @property
    def label(self) -> str:
        match self:
            case ModDownloadBlockReason.SERVER_ONLY:
                return "Server only"
            case ModDownloadBlockReason.BUILTIN:
                return "Built-in"
            case ModDownloadBlockReason.ARTIFACT:
                return "Artifact"
            case ModDownloadBlockReason.OTHER:
                return "Not downloadable"


class ModSide(enum.StrEnum):
    SERVER = "server"
    CLIENT = "client"
    BOTH = "both"


class ModPlacement(enum.StrEnum):
    SERVER_ENABLED = "server_enabled"
    SERVER_DISABLED = "server_disabled"
    CLIENT_ONLY = "client_only"

    @property
    def enabled(self) -> bool:
        return self is ModPlacement.SERVER_ENABLED

    @property
    def server_loadable(self) -> bool:
        return self is not ModPlacement.CLIENT_ONLY

    @property
    def label(self) -> str:
        match self:
            case ModPlacement.SERVER_ENABLED:
                return "Server enabled"
            case ModPlacement.SERVER_DISABLED:
                return "Server disabled"
            case ModPlacement.CLIENT_ONLY:
                return "Client only"


def is_client_pack_candidate(placement: ModPlacement, side: ModSide) -> bool:
    """Return whether a mod placement may participate in client packs."""
    if placement is ModPlacement.CLIENT_ONLY:
        if side is not ModSide.CLIENT:
            raise ValueError(f"Client-only mod placement requires client-side classification, not {side.value!r}")
        return True
    return placement is not ModPlacement.SERVER_DISABLED


class ModType(enum.StrEnum):
    REGULAR = "regular"
    COREMOD = "coremod"
    BUILTIN = "builtin"
    SERVER = "server"
    CLIENT = "client"
    YUKIBOT = "yukibot"

    @property
    def label(self) -> str:
        match self:
            case ModType.REGULAR:
                return "Regular"
            case ModType.COREMOD:
                return "Coremod"
            case ModType.BUILTIN:
                return "Built-in"
            case ModType.SERVER:
                return "Server"
            case ModType.CLIENT:
                return "Client"
            case ModType.YUKIBOT:
                return "Yukibot"

    @property
    def side(self) -> ModSide:
        match self:
            case ModType.REGULAR | ModType.COREMOD | ModType.YUKIBOT:
                return ModSide.BOTH
            case ModType.SERVER | ModType.BUILTIN:
                return ModSide.SERVER
            case ModType.CLIENT:
                return ModSide.CLIENT

    @property
    def included_in_client_by_default(self) -> bool:
        return not self.classification_locked

    @property
    def classification_locked(self) -> bool:
        """Detected types cannot be assigned or removed by operators."""
        return self in (ModType.BUILTIN, ModType.YUKIBOT)

    @property
    def is_protected(self) -> bool:
        return self is ModType.COREMOD or self.classification_locked


class ModMetadataOverrides(BaseModel):
    """Optional operator-supplied mod metadata shown in place of detected values."""

    friendly_name: str | None = None
    description: str | None = None
    version: str | None = None
    origin: str | None = None
    added: datetime | None = None

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("friendly_name")
    @classmethod
    def validate_friendly_name(cls, raw: str | None) -> str | None:
        return normalise_optional_friendly_name(raw)

    @field_validator("version", "origin", "description")
    @classmethod
    def normalise_text(cls, raw: str | None) -> str | None:
        return normalise_optional_text(raw)


class KnownModPageProvider(enum.StrEnum):
    MODRINTH = "Modrinth"
    CURSEFORGE = "CurseForge"
    NEXUSMODS = "NexusMods"
    SEVEN_DAYS_TO_DIE_MODS = "7D2Dmods"
    FACTORIO_MODS = "FactorioMods"
    MOD_IO = "mod.io"
    STEAM_WORKSHOP = "Steam Workshop"
    TRANSPORT_FEVER_NET = "TransportFever.net"
    THUNDERSTORE = "Thunderstore"
    PLANET_MINECRAFT = "Planet Minecraft"
    SPIGOT_MC = "SpigotMC"
    HANGAR = "Hangar"
    BUKKIT = "Bukkit"
    DISCORD = "Discord"
    REDDIT = "Reddit"
    YOUTUBE = "YouTube"
    PATREON = "Patreon"
    KO_FI = "Ko-fi"
    GITHUB = "GitHub"
    GITLAB = "GitLab"

    @property
    def domains(self) -> tuple[str, ...]:
        match self:
            case KnownModPageProvider.MODRINTH:
                return ("modrinth.com",)
            case KnownModPageProvider.CURSEFORGE:
                return ("curseforge.com",)
            case KnownModPageProvider.NEXUSMODS:
                return ("nexusmods.com",)
            case KnownModPageProvider.SEVEN_DAYS_TO_DIE_MODS:
                return ("7daystodiemods.com",)
            case KnownModPageProvider.FACTORIO_MODS:
                return ("mods.factorio.com",)
            case KnownModPageProvider.MOD_IO:
                return ("mod.io",)
            case KnownModPageProvider.STEAM_WORKSHOP:
                return (STEAM_WORKSHOP_HOST,)
            case KnownModPageProvider.TRANSPORT_FEVER_NET:
                return ("transportfever.net",)
            case KnownModPageProvider.THUNDERSTORE:
                return ("thunderstore.io",)
            case KnownModPageProvider.PLANET_MINECRAFT:
                return ("planetminecraft.com",)
            case KnownModPageProvider.SPIGOT_MC:
                return ("spigotmc.org",)
            case KnownModPageProvider.HANGAR:
                return ("hangar.papermc.io",)
            case KnownModPageProvider.BUKKIT:
                return ("dev.bukkit.org",)
            case KnownModPageProvider.DISCORD:
                return ("discord.com", "discord.gg")
            case KnownModPageProvider.REDDIT:
                return ("reddit.com",)
            case KnownModPageProvider.YOUTUBE:
                return ("youtube.com", "youtu.be")
            case KnownModPageProvider.PATREON:
                return ("patreon.com",)
            case KnownModPageProvider.KO_FI:
                return ("ko-fi.com",)
            case KnownModPageProvider.GITHUB:
                return ("github.com",)
            case KnownModPageProvider.GITLAB:
                return ("gitlab.com",)


_MOD_PAGE_TRACKING_QUERY_NAMES: frozenset[str] = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "gbraid",
        "wbraid",
        "mc_cid",
        "mc_eid",
        "msclkid",
        "igshid",
    }
)
_MOD_PAGE_TRACKING_QUERY_PREFIXES: tuple[str, ...] = ("utm_",)


def _is_tracking_query_name(name: str) -> bool:
    normalised_name = name.casefold()
    return normalised_name in _MOD_PAGE_TRACKING_QUERY_NAMES or normalised_name.startswith(
        _MOD_PAGE_TRACKING_QUERY_PREFIXES
    )


def _normalise_mod_page_query(parsed_url: SplitResult) -> str:
    query = parsed_url.query
    hostname = parsed_url.hostname
    path = parsed_url.path
    if hostname is None:
        raise ValueError("Mod page URLs must include a host")

    query_values = tuple(parse_qsl(query, keep_blank_values=True))
    if not query_values:
        return ""

    normalised_hostname = hostname.casefold()
    if normalised_hostname == STEAM_WORKSHOP_HOST or normalised_hostname.endswith(f".{STEAM_WORKSHOP_HOST}"):
        if path.rstrip("/") == STEAM_WORKSHOP_PATH:
            return urlencode(tuple(("id", value) for name, value in query_values if name.casefold() == "id"))

    ignored_query_names: frozenset[str] = frozenset()
    if normalised_hostname == "nexusmods.com" or normalised_hostname.endswith(".nexusmods.com"):
        ignored_query_names = frozenset({"tab"})

    return urlencode(
        tuple(
            (name, value)
            for name, value in query_values
            if name.casefold() not in ignored_query_names and not _is_tracking_query_name(name)
        )
    )


def normalise_mod_page_url(raw: object) -> str:
    url = _normalise_required_text(raw, field_name="Mod page URL")
    parsed = urlsplit(url)
    if parsed.scheme.casefold() != "https" or parsed.hostname is None:
        raise ValueError("Mod page URLs must be absolute HTTPS URLs")
    try:
        port = parsed.port
    except ValueError as xcp:
        raise ValueError("Mod page URL has an invalid port") from xcp
    netloc = parsed.hostname.casefold()
    if port is not None:
        netloc = f"{netloc}:{port}"
    return urlunsplit(("https", netloc, parsed.path, _normalise_mod_page_query(parsed), ""))


MOD_PAGE_PROVIDER_BY_LAUNCHER: Mapping[Provider, KnownModPageProvider] = {
    Provider.MODRINTH: KnownModPageProvider.MODRINTH,
    Provider.CURSEFORGE: KnownModPageProvider.CURSEFORGE,
}


def known_mod_page_provider_for_url(raw: object) -> KnownModPageProvider | None:
    try:
        url = normalise_mod_page_url(raw)
    except TypeError, ValueError:
        return None
    hostname = urlsplit(url).hostname
    assert hostname is not None
    normalised_hostname = hostname.casefold()
    for provider in KnownModPageProvider:
        if any(
            normalised_hostname == domain or normalised_hostname.endswith(f".{domain}") for domain in provider.domains
        ):
            return provider
    return None


class ModPageLink(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    url: str

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    @field_validator("url", mode="before")
    @classmethod
    def validate_url(cls, raw: object) -> str:
        return normalise_mod_page_url(raw)


FACTORIO_PORTAL_HOST = KnownModPageProvider.FACTORIO_MODS.domains[0]


def factorio_mod_url(mod_id: str) -> str:
    return f"https://{FACTORIO_PORTAL_HOST}/mod/{quote(mod_id, safe='')}"


def known_mod_page_providers(pages: Iterable[ModPageLink]) -> set[KnownModPageProvider]:
    return {provider for page in pages if (provider := known_mod_page_provider_for_url(page.url)) is not None}


_MOD_PAGE_DISPLAY_ORDER: tuple[KnownModPageProvider, ...] = (
    KnownModPageProvider.MODRINTH,
    KnownModPageProvider.CURSEFORGE,
    KnownModPageProvider.MOD_IO,
    KnownModPageProvider.STEAM_WORKSHOP,
    KnownModPageProvider.NEXUSMODS,
    KnownModPageProvider.TRANSPORT_FEVER_NET,
    KnownModPageProvider.SEVEN_DAYS_TO_DIE_MODS,
)
_MOD_PAGE_DISPLAY_PRIORITY: dict[KnownModPageProvider, int] = {
    provider: priority for priority, provider in enumerate(_MOD_PAGE_DISPLAY_ORDER)
}


def _mod_page_display_priority(page: ModPageLink) -> int:
    provider = known_mod_page_provider_for_url(page.url)
    if provider is None:
        return len(_MOD_PAGE_DISPLAY_ORDER)
    return _MOD_PAGE_DISPLAY_PRIORITY.get(provider, len(_MOD_PAGE_DISPLAY_ORDER))


def mod_pages_in_display_order(mod_pages: Iterable[ModPageLink]) -> tuple[ModPageLink, ...]:
    return tuple(sorted(mod_pages, key=_mod_page_display_priority))


class ClientPackPolicy(enum.StrEnum):
    REQUIRED = "required"
    OPTIONAL = "optional"
    ALTERNATIVE = "alternative"

    @property
    def label(self) -> str:
        match self:
            case ClientPackPolicy.REQUIRED:
                return "Required"
            case ClientPackPolicy.OPTIONAL:
                return "Optional"
            case ClientPackPolicy.ALTERNATIVE:
                return "Alternative"


class KubeJsFolder(enum.StrEnum):
    """Folders eligible for distribution under overrides/kubejs."""

    SERVER_SCRIPTS = "server_scripts"
    STARTUP_SCRIPTS = "startup_scripts"
    CLIENT_SCRIPTS = "client_scripts"
    ASSETS = "assets"
    DATA = "data"

    def is_example(self, filename: str) -> bool:
        return self not in (self.ASSETS, self.DATA) and filename.casefold() == "example.js"


def normalise_client_pack_kubejs_script_path(raw: object) -> str:
    if not isinstance(raw, str):
        raise ValueError("client-pack KubeJS paths must be strings")
    path = PurePosixPath(raw.strip().replace("\\", "/"))
    if (
        path.is_absolute()
        or len(path.parts) < 2
        or path.parts[0] not in KubeJsFolder
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise ValueError(f"Expected a relative KubeJS file path under one of: {', '.join(KubeJsFolder)}")
    if KubeJsFolder(path.parts[0]).is_example(path.name):
        raise ValueError("the built-in KubeJS example.js cannot be included in client packs")
    return path.as_posix()


class ClientPackKubeJsScript(BaseModel):
    relative_path: str
    included: StrictBool = True

    model_config = ConfigDict(extra="forbid", frozen=True)

    @field_validator("relative_path", mode="before")
    @classmethod
    def validate_relative_path(cls, raw: object) -> str:
        return normalise_client_pack_kubejs_script_path(raw)


class ClientPackMetadataConfig(BaseModel):
    name: str = Field(min_length=1, max_length=CLIENT_PACK_METADATA_NAME_MAX_LENGTH)
    description: str = Field(default="", max_length=CLIENT_PACK_METADATA_DESCRIPTION_MAX_LENGTH)
    filename_template: str = Field(
        default=CLIENT_PACK_FILENAME_TEMPLATE_DEFAULT,
        min_length=1,
        max_length=CLIENT_PACK_FILENAME_TEMPLATE_MAX_LENGTH,
    )
    include_servers_dat: StrictBool = True
    include_options_txt: StrictBool = True

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    @field_validator("filename_template")
    @classmethod
    def validate_filename_template(cls, template: str) -> str:
        if "/" in template or "\\" in template:
            raise ValueError("client-pack filename templates cannot contain path separators")
        if any(character in '<>:"|?*' or ord(character) < 32 for character in template):
            raise ValueError("client-pack filename templates contain invalid filename characters")
        allowed_placeholders = frozenset(CLIENT_PACK_FILENAME_PLACEHOLDERS)
        try:
            fields = tuple(Formatter().parse(template))
        except ValueError as xcp:
            raise ValueError("client-pack filename template contains invalid braces") from xcp
        for _literal, field_name, format_spec, conversion in fields:
            if field_name is None:
                continue
            if field_name not in allowed_placeholders:
                raise ValueError(f"unknown client-pack filename placeholder: {field_name}")
            if format_spec or conversion:
                raise ValueError("client-pack filename placeholders do not support formatting options")
        return template

    def filename_stem(
        self,
        *,
        app_name: str,
        version: str,
        minecraft_version: str,
        format_name: str,
    ) -> str:
        def filename_token(value: str) -> str:
            token = "".join(
                character if character.isalnum() or character in {"-", "_", "."} else "_" for character in value.strip()
            ).strip("._")
            return token or "client-pack"

        stem = self.filename_template.format(
            app_name=filename_token(app_name),
            pack_name=filename_token(self.name),
            version=filename_token(version),
            minecraft_version=filename_token(minecraft_version),
            format=filename_token(format_name),
        ).strip()
        if not stem or stem in {".", ".."}:
            raise ValueError("client-pack filename template produced an empty filename")
        if len(stem) > CLIENT_PACK_FILENAME_STEM_MAX_LENGTH:
            raise ValueError(
                f"client-pack filename stem must be at most {CLIENT_PACK_FILENAME_STEM_MAX_LENGTH} characters"
            )
        return stem


class ClientPackConfig(BaseModel):
    included_in_client: StrictBool = True
    policy: ClientPackPolicy = ClientPackPolicy.REQUIRED
    choice_group: str | None = None
    default_choice: StrictBool = False
    allow_none: StrictBool = False
    default_selected: StrictBool = False

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    def apply_default_inclusion(self, mod_type: ModType) -> None:
        """Apply the type-derived default without marking it as an operator override."""
        if "included_in_client" not in self.model_fields_set:
            object.__setattr__(
                self,
                "included_in_client",
                mod_type.included_in_client_by_default,
            )

    @field_validator("choice_group", mode="before")
    @classmethod
    def validate_choice_group(cls, value: object) -> object:
        if isinstance(value, str) and any(character.isspace() for character in value):
            raise ValueError("client-pack choice group IDs cannot contain whitespace")
        return value

    @model_validator(mode="before")
    @classmethod
    def preserve_legacy_optional_default(cls, raw: object) -> object:
        if not is_dict(raw):
            return raw
        payload = dict(raw)
        policy = payload.get("policy", ClientPackPolicy.REQUIRED)
        if policy in (ClientPackPolicy.OPTIONAL, ClientPackPolicy.OPTIONAL.value):
            payload.setdefault("default_selected", True)
        return payload

    @model_validator(mode="after")
    def validate_choice_configuration(self) -> ClientPackConfig:
        if self.policy is ClientPackPolicy.ALTERNATIVE:
            if not self.choice_group:
                raise ValueError("alternative client-pack mods require a choice group")
            if self.default_selected:
                raise ValueError("alternative client-pack mods use default_choice, not default_selected")
            return self
        if self.choice_group is not None:
            raise ValueError("only alternative client-pack mods may have a choice group")
        if self.allow_none:
            raise ValueError("Only alternative groups can offer None.")
        if self.default_choice:
            raise ValueError("only alternative client-pack mods may be the default choice")
        if self.policy is not ClientPackPolicy.OPTIONAL and self.default_selected:
            raise ValueError("only optional client-pack mods may be selected by default")
        return self


class CurseForgeFileReference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: int
    file_id: int

    @field_validator("project_id", "file_id", mode="before")
    @classmethod
    def validate_identifier(cls, raw: object) -> int:
        if isinstance(raw, bool):
            raise ValueError("CurseForge identifiers must be integers")
        if isinstance(raw, int):
            identifier = raw
        elif isinstance(raw, str) and raw.strip().isdecimal():
            identifier = int(raw.strip())
        else:
            raise ValueError("CurseForge identifiers must be integers")
        if identifier <= 0:
            raise ValueError("CurseForge identifiers must be positive")
        return identifier


class LauncherProviderUrls(BaseModel):
    modrinth: str | None = None
    curseforge: str | None = None
    curseforge_reference: CurseForgeFileReference | None = None

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("modrinth", "curseforge")
    @classmethod
    def validate_optional_url(cls, value: str | None) -> str | None:
        return value or None

    @property
    def providers(self) -> frozenset[Provider]:
        return frozenset(p for p in MOD_PAGE_PROVIDER_BY_LAUNCHER if self.has_provider(p))

    def for_provider(self, provider: Provider) -> str | None:
        match provider:
            case Provider.MODRINTH:
                return self.modrinth
            case Provider.CURSEFORGE:
                return self.curseforge
            case _:
                raise ValueError(f"Launcher metadata URLs do not support {provider.value}.")

    def has_provider(self, provider: Provider) -> bool:
        if provider is Provider.CURSEFORGE and self.curseforge_reference is not None:
            return True
        return self.for_provider(provider) is not None

    @model_validator(mode="after")
    def validate_curseforge_source(self) -> LauncherProviderUrls:
        if self.curseforge is not None and self.curseforge_reference is not None:
            raise ValueError("Provide either a CurseForge file page or CurseForge project and file IDs, not both.")
        return self


class ModDistributionMode(enum.StrEnum):
    NONE = "none"
    RAW_ENABLED = "raw_enabled"
    SIDE_AWARE_GENERIC_CLIENT_PACK = "side_aware_generic_client_pack"
    MINECRAFT_LAUNCHER_PACK = "minecraft_launcher_pack"
    SERVER_PUSH = "server_push"
    EXTERNAL_MANIFEST = "external_manifest"


@dataclass(frozen=True, slots=True)
class AppModCapabilities:
    mode: ModDistributionMode
    supports_raw_download: bool = False
    supports_mod_updates: bool = False
    supports_client_only: bool = False
    supports_client_pack: bool = False
    supports_launcher_formats: bool = False
    include_client_overrides: bool = False
    launcher_metadata_providers: tuple[Provider, ...] = ()
    requires_client_name_files: bool = False


_DEFAULT_MOD_CAPABILITIES = AppModCapabilities(mode=ModDistributionMode.NONE)
_MOD_CAPABILITIES_BY_SCOPE: dict[str, AppModCapabilities] = {
    "minecraft": AppModCapabilities(
        mode=ModDistributionMode.MINECRAFT_LAUNCHER_PACK,
        supports_raw_download=True,
        supports_client_only=True,
        supports_client_pack=True,
        supports_launcher_formats=True,
        include_client_overrides=True,
        launcher_metadata_providers=(Provider.MODRINTH, Provider.CURSEFORGE),
    ),
    "sevendays": AppModCapabilities(
        mode=ModDistributionMode.SIDE_AWARE_GENERIC_CLIENT_PACK,
        supports_raw_download=True,
        supports_client_only=True,
        supports_client_pack=True,
        include_client_overrides=True,
        requires_client_name_files=True,
    ),
    "factorio": AppModCapabilities(
        mode=ModDistributionMode.RAW_ENABLED,
        supports_mod_updates=True,
        supports_raw_download=True,
    ),
    "beammp": AppModCapabilities(
        mode=ModDistributionMode.SERVER_PUSH,
        supports_raw_download=True,
    ),
    "ets": _DEFAULT_MOD_CAPABILITIES,
    "ats": _DEFAULT_MOD_CAPABILITIES,
    "satisfactory": _DEFAULT_MOD_CAPABILITIES,
}


def mod_capabilities_for_scope(scope: str | None) -> AppModCapabilities:
    if scope is None:
        return _DEFAULT_MOD_CAPABILITIES
    return _MOD_CAPABILITIES_BY_SCOPE.get(scope.strip().casefold(), _DEFAULT_MOD_CAPABILITIES)


def launcher_provider_label(provider: Provider) -> str:
    page_provider = MOD_PAGE_PROVIDER_BY_LAUNCHER.get(provider)
    return page_provider.value if page_provider is not None else provider.value.title()


class ModSourceKind(enum.StrEnum):
    """A backend that supplies managed mods for an app."""

    LOCAL = "local"
    STEAM_WORKSHOP = "steam_workshop"
    SCS_SERVER_PACKAGES = "scs_server_packages"

    @property
    def label(self) -> str:
        """Return the concise source name shown to operators."""

        match self:
            case ModSourceKind.LOCAL:
                return "Local"
            case ModSourceKind.STEAM_WORKSHOP:
                return "Steam Workshop"
            case ModSourceKind.SCS_SERVER_PACKAGES:
                return "Server packages"


class ModSourceStatus(BaseModel):
    """Health and optional source-specific state for one catalogue snapshot."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    source: ModSourceKind
    label: str = Field(min_length=1)
    healthy: StrictBool = True
    warning: str | None = Field(default=None, min_length=1)
    using_cached_entries: StrictBool = False
    workshop: WorkshopState | None = None

    @model_validator(mode="after")
    def consistent_status(self) -> ModSourceStatus:
        if self.healthy != (self.warning is None):
            raise ValueError("Only unavailable mod sources require a warning.")
        if self.healthy and self.using_cached_entries:
            raise ValueError("Healthy mod sources cannot report cached fallback entries.")
        if self.workshop is not None and self.source is not ModSourceKind.STEAM_WORKSHOP:
            raise ValueError("Workshop state belongs to the Steam Workshop source.")
        return self

    @classmethod
    def ready(cls, source: ModSourceKind, *, label: str | None = None) -> ModSourceStatus:
        return cls(source=source, label=source.label if label is None else label)

    @classmethod
    def unavailable(
        cls, source: ModSourceKind, *, warning: str, label: str | None = None, using_cached_entries: bool = False,
    ) -> ModSourceStatus:
        return cls(
            source=source, label=source.label if label is None else label, healthy=False,
            warning=warning, using_cached_entries=using_cached_entries,
        )


class ModAction(enum.StrEnum):
    """An action that a source can support for one inventory entry."""

    DOWNLOAD = "download"
    CHECK_UPDATE = "check_update"
    ENABLE = "enable"
    DISABLE = "disable"
    TOGGLE_COREMOD = "toggle_coremod"
    TOGGLE_DOWNLOAD_BLOCK = "toggle_download_block"
    UPDATE_PROPERTIES = "update_properties"
    UPDATE_DESCRIPTION = "update_description"
    UPDATE_NOTES = "update_notes"
    UPDATE_CLIENT_REQUIRED = "update_client_required"
    DELETE = "delete"


@dataclass(frozen=True, slots=True)
class ModReference:
    """A stable, source-qualified identifier for one managed mod."""

    source: ModSourceKind
    source_key: str

    def __post_init__(self) -> None:
        require_type(self.source, ModSourceKind, "Mod reference source must be a ModSourceKind.")
        if not is_nonempty_text(self.source_key) or "\x00" in self.source_key:
            raise ValueError("Mod reference source key must be non-empty text without NUL characters.")

    @classmethod
    def local(cls, source_key: str) -> ModReference:
        """Qualify an installation key with the local filesystem source."""
        return cls(source=ModSourceKind.LOCAL, source_key=source_key)

    @property
    def id(self) -> str:
        """Return a URL-safe opaque representation suitable for API clients."""

        encoded_key = base64.urlsafe_b64encode(self.source_key.encode("utf-8")).decode("ascii").rstrip("=")
        return f"{self.source.value}:{encoded_key}"

    @classmethod
    def from_id(cls, raw: object) -> ModReference:
        """Parse an API identifier emitted by :attr:`id`."""

        if not isinstance(raw, str):
            raise TypeError("Mod reference ID must be text.")
        source_text, separator, encoded_key = raw.partition(":")
        if not separator or not source_text or not encoded_key:
            raise ValueError("Mod reference ID is invalid.")
        try:
            source = ModSourceKind(source_text)
        except ValueError as xcp:
            raise ValueError("Mod reference source is unsupported.") from xcp
        padding = "=" * (-len(encoded_key) % 4)
        try:
            decoded_key = base64.b64decode(
                encoded_key + padding,
                altchars=b"-_",
                validate=True,
            ).decode("utf-8")
        except (UnicodeDecodeError, ValueError) as xcp:
            raise ValueError("Mod reference ID is invalid.") from xcp
        return cls(source=source, source_key=decoded_key)
