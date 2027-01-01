"""Minecraft launcher candidates and public, revisioned Mods workspace contracts."""

from __future__ import annotations

import enum
from datetime import datetime
from functools import partial
from pathlib import PurePosixPath
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from modmux.models import Provider
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from archive_safety import validated_archive_member_path

from ._mod_models import (
    MOD_PAGE_PROVIDER_BY_LAUNCHER,
    CurseForgeFileReference,
    LauncherProviderUrls,
    ModPageLink,
    ModType,
    _normalise_required_text,
    known_mod_page_provider_for_url,
    normalise_mod_page_url,
)
from ._mod_workspace import ModId, ModIds, ModRequest, ModSelection, ReviewId
from ._property_models import normalise_optional_text


def _unique_providers(values: tuple[Provider, ...]) -> tuple[Provider, ...]:
    providers = set(values)
    if len(providers) != len(values) or not providers <= MOD_PAGE_PROVIDER_BY_LAUNCHER.keys():
        raise ValueError("Select each supported launcher provider at most once.")
    return values


class ModPageMatchConfidence(enum.StrEnum):
    EXACT = "exact"
    STRONG = "strong"
    POSSIBLE = "possible"


class ModPageMatchReason(enum.StrEnum):
    FILE_HASH = "file_hash"
    FILE_FINGERPRINT = "file_fingerprint"
    NAME = "name"
    GAME_VERSION = "game_version"
    LOADER = "loader"


def _unique_reasons[T: enum.StrEnum](values: tuple[T, ...]) -> tuple[T, ...]:
    if len(values) != len(set(values)):
        raise ValueError("Match reasons must be unique.")
    return values


class ModPageCandidate(BaseModel):
    provider: Provider
    page: ModPageLink
    project_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    author: str | None = None
    summary: str | None = None
    game_versions: tuple[str, ...] = ()
    loaders: tuple[str, ...] = ()
    confidence: ModPageMatchConfidence
    match_reasons: Annotated[tuple[ModPageMatchReason, ...], Field(min_length=1), AfterValidator(_unique_reasons)]

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    @field_validator("author", "summary", mode="before")
    @classmethod
    def validate_optional_text(cls, raw: object) -> str | None:
        return normalise_optional_text(raw)

    @model_validator(mode="after")
    def validate_candidate(self) -> ModPageCandidate:
        expected_page_provider = MOD_PAGE_PROVIDER_BY_LAUNCHER.get(self.provider)
        if expected_page_provider is None:
            raise ValueError(f"unsupported mod page candidate provider: {self.provider.value}")
        if known_mod_page_provider_for_url(self.page.url) is not expected_page_provider:
            raise ValueError("mod page candidate URL does not match its provider")
        return self


class ModPageProviderCandidates(BaseModel):
    provider: Provider
    candidates: tuple[ModPageCandidate, ...] = ()
    error: str | None = None

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    @model_validator(mode="after")
    def validate_candidates(self) -> ModPageProviderCandidates:
        if any(candidate.provider is not self.provider for candidate in self.candidates):
            raise ValueError("mod page candidates must match their provider result")
        if self.error is not None and self.candidates:
            raise ValueError("mod page provider results cannot contain candidates and an error")
        return self

    @property
    def automatic_page(self) -> ModPageLink | None:
        confident = [c.page for c in self.candidates if c.confidence is not ModPageMatchConfidence.POSSIBLE]
        return confident[0] if len(confident) == 1 else None


class ModPageDiscovery(BaseModel):
    providers: tuple[ModPageProviderCandidates, ...] = ()

    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="after")
    def validate_unique_providers(self) -> ModPageDiscovery:
        _unique_providers(tuple(item.provider for item in self.providers))
        return self

    @property
    def candidates(self) -> tuple[ModPageCandidate, ...]:
        return tuple(candidate for result in self.providers for candidate in result.candidates)


class LauncherMetadataMatchReason(enum.StrEnum):
    EXPLICIT_FILE_PAGE = "explicit_file_page"
    SHA1 = "sha1"
    FILENAME_AND_SIZE = "filename_and_size"
    FILENAME = "filename"


class LauncherMetadataReleaseChannel(enum.StrEnum):
    RELEASE = "release"
    BETA = "beta"
    ALPHA = "alpha"
    UNKNOWN = "unknown"


class LauncherMetadataCandidate(BaseModel):
    provider: Provider
    project_page_url: str
    file_page_url: str
    version: str = Field(min_length=1)
    filename: str = Field(min_length=1)
    size: Annotated[int, Field(strict=True, gt=0)] | None = None
    game_versions: tuple[str, ...] = ()
    loaders: tuple[str, ...] = ()
    release_channel: LauncherMetadataReleaseChannel = LauncherMetadataReleaseChannel.UNKNOWN
    match_reasons: Annotated[
        tuple[LauncherMetadataMatchReason, ...], Field(min_length=1), AfterValidator(_unique_reasons)
    ]

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    @field_validator("project_page_url", "file_page_url", mode="before")
    @classmethod
    def validate_page_url(cls, raw: object) -> str:
        return normalise_mod_page_url(raw)


class LauncherMetadataProviderCandidates(BaseModel):
    provider: Provider
    project_page_url: str
    candidates: tuple[LauncherMetadataCandidate, ...] = ()
    error: str | None = None

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    @field_validator("project_page_url", mode="before")
    @classmethod
    def validate_project_page_url(cls, raw: object) -> str:
        return normalise_mod_page_url(raw)

    @model_validator(mode="after")
    def validate_candidates(self) -> LauncherMetadataProviderCandidates:
        if any(candidate.provider is not self.provider for candidate in self.candidates):
            raise ValueError("launcher metadata candidates must match their provider result")
        if self.error is not None and self.candidates:
            raise ValueError("launcher metadata provider results cannot contain candidates and an error")
        return self

    @property
    def automatic_url(self) -> str | None:
        if len(self.candidates) != 1:
            return None
        candidate = self.candidates[0]
        if candidate.match_reasons == (LauncherMetadataMatchReason.FILENAME,):
            return None
        return candidate.file_page_url


class LauncherMetadataDiscovery(BaseModel):
    providers: tuple[LauncherMetadataProviderCandidates, ...] = ()

    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="after")
    def validate_unique_providers(self) -> LauncherMetadataDiscovery:
        _unique_providers(tuple(item.provider for item in self.providers))
        return self

    @property
    def candidates(self) -> tuple[LauncherMetadataCandidate, ...]:
        return tuple(candidate for result in self.providers for candidate in result.candidates)


class LauncherMetadataProviderError(BaseModel):
    provider: Provider
    message: str = Field(min_length=1)

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class BulkLauncherMetadataStatus(enum.StrEnum):
    EXACT = "exact"
    UNMATCHED = "unmatched"


def _https_url(value: str) -> str:
    url = value.strip()
    parsed = urlsplit(url)
    if parsed.scheme.casefold() != "https" or parsed.hostname is None:
        raise ValueError("Launcher metadata URLs must be absolute HTTPS URLs.")
    return url


_HttpsUrl = Annotated[str, AfterValidator(_https_url)]
_Description = Annotated[str | None, BeforeValidator(normalise_optional_text)]
_FileSize = Annotated[int, Field(strict=True, gt=0)]


def _file_hash(raw: object, *, algorithm: str, length: int) -> str:
    digest = _normalise_required_text(raw, field_name=algorithm).casefold()
    if len(digest) != length or any(character not in "0123456789abcdef" for character in digest):
        raise ValueError(f"{algorithm} must be a {length}-character hexadecimal digest")
    return digest


_Sha1 = Annotated[str, BeforeValidator(partial(_file_hash, algorithm="SHA-1", length=40))]
_Sha512 = Annotated[str, BeforeValidator(partial(_file_hash, algorithm="SHA-512", length=128))]


class ModrinthModMetadata(BaseModel):
    page_url: _HttpsUrl
    project_id: str
    version_id: str
    download_url: _HttpsUrl
    description: _Description = None
    filename: str | None = None
    sha1: _Sha1 | None = None
    sha512: _Sha512 | None = None
    size: _FileSize | None = None

    model_config = ConfigDict(str_strip_whitespace=True)

    @field_validator("project_id", "version_id", mode="before")
    @classmethod
    def validate_identifier(cls, raw: object) -> str:
        return _normalise_required_text(raw, field_name="Modrinth identifier")

    @field_validator("filename", mode="plain")
    @classmethod
    def validate_filename(cls, raw: object) -> str | None:
        """Preserve provider filenames without stripping invalid trailing characters."""
        if raw is None:
            return None
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("Modrinth filename must be a non-empty string")
        if PurePosixPath(raw).name != raw or raw in {".", ".."}:
            raise ValueError("Modrinth filename must be a single file name")
        validated_archive_member_path(raw, archive_label="Modrinth filename")
        return raw


class CurseForgeModMetadata(CurseForgeFileReference):
    model_config = ConfigDict(extra="ignore")

    page_url: _HttpsUrl | None = None
    description: _Description = None
    verified: bool = False
    sha1: _Sha1 | None = None
    size: _FileSize | None = None


class ModPlatformMetadata(BaseModel):
    modrinth: ModrinthModMetadata | None = None
    curseforge: CurseForgeModMetadata | None = None

    def fill_missing(self, fallback: ModPlatformMetadata, *, clear: tuple[Provider, ...] = ()) -> ModPlatformMetadata:
        return ModPlatformMetadata(
            modrinth=None if Provider.MODRINTH in clear else self.modrinth or fallback.modrinth,
            curseforge=None if Provider.CURSEFORGE in clear else self.curseforge or fallback.curseforge,
        )

    def replace_providers(self, providers: tuple[Provider, ...], update: ModPlatformMetadata) -> ModPlatformMetadata:
        """Replace only the reviewed providers, including explicit removals."""
        return ModPlatformMetadata(
            modrinth=update.modrinth if Provider.MODRINTH in providers else self.modrinth,
            curseforge=update.curseforge if Provider.CURSEFORGE in providers else self.curseforge,
        )

    def sources(self) -> LauncherProviderUrls:
        """Expose editable file references without publishing download links or hashes."""
        curseforge = self.curseforge
        return LauncherProviderUrls(
            modrinth=self.page_url_for(Provider.MODRINTH),
            curseforge=self.page_url_for(Provider.CURSEFORGE),
            curseforge_reference=CurseForgeFileReference(project_id=curseforge.project_id, file_id=curseforge.file_id)
            if curseforge and not curseforge.page_url
            else None,
        )

    @property
    def description(self) -> str | None:
        if self.modrinth is not None and self.modrinth.description is not None:
            return self.modrinth.description
        if self.curseforge is not None:
            return self.curseforge.description
        return None

    def page_url_for(self, provider: Provider) -> str | None:
        match provider:
            case Provider.MODRINTH:
                return None if self.modrinth is None else self.modrinth.page_url
            case Provider.CURSEFORGE:
                return None if self.curseforge is None else self.curseforge.page_url
            case _:
                raise ValueError(f"Launcher metadata does not support {provider.value}.")


class LauncherMetadataResolution(BaseModel):
    platforms: ModPlatformMetadata = Field(default_factory=ModPlatformMetadata)
    suggested_mod_type: ModType | None = None
    suggestion_provider: Provider | None = None
    provider_errors: tuple[LauncherMetadataProviderError, ...] = ()

    @model_validator(mode="after")
    def validate_suggestion_provider(self) -> LauncherMetadataResolution:
        if (self.suggested_mod_type is None) != (self.suggestion_provider is None):
            raise ValueError("Launcher metadata suggestions require both a mod type and provider")
        _unique_providers(tuple(item.provider for item in self.provider_errors))
        return self


class BulkLauncherMetadataEntry(BaseModel):
    mod_name: str = Field(min_length=1)
    friendly_name: str = Field(min_length=1)
    status: BulkLauncherMetadataStatus
    mod_pages: tuple[ModPageLink, ...] = ()
    platforms: ModPlatformMetadata = Field(default_factory=ModPlatformMetadata)
    suggested_mod_type: ModType | None = None
    matched_providers: tuple[Provider, ...] = ()

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    @property
    def assignable_type(self) -> ModType | None:
        suggested = self.suggested_mod_type
        if suggested is None or suggested is ModType.REGULAR or suggested.classification_locked:
            return None
        return suggested

    @model_validator(mode="after")
    def validate_matches(self) -> BulkLauncherMetadataEntry:
        _unique_providers(self.matched_providers)
        expected_providers = tuple(
            provider for provider in MOD_PAGE_PROVIDER_BY_LAUNCHER if self.platforms.page_url_for(provider) is not None
        )
        if set(self.matched_providers) != set(expected_providers):
            raise ValueError("bulk launcher metadata providers must match platform metadata")
        if self.status is BulkLauncherMetadataStatus.EXACT and not self.matched_providers:
            raise ValueError("exact bulk launcher metadata entries require a provider match")
        if self.status is BulkLauncherMetadataStatus.UNMATCHED and self.matched_providers:
            raise ValueError("unmatched bulk launcher metadata entries cannot contain provider matches")
        return self


class BulkLauncherMetadataDiscovery(BaseModel):
    entries: tuple[BulkLauncherMetadataEntry, ...] = ()
    provider_errors: tuple[LauncherMetadataProviderError, ...] = ()

    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="after")
    def validate_unique_values(self) -> BulkLauncherMetadataDiscovery:
        mod_names = tuple(entry.mod_name for entry in self.entries)
        if len(mod_names) != len(set(mod_names)):
            raise ValueError("bulk launcher metadata entries must have unique mod names")
        _unique_providers(tuple(item.provider for item in self.provider_errors))
        return self


class MetadataPath(enum.StrEnum):
    PREVIEW = "minecraft/metadata/preview"
    DISCOVER = "minecraft/metadata/discover"
    APPLY = "minecraft/metadata/apply"
    JOB = "minecraft/metadata/job"
    CANCEL = "minecraft/metadata/cancel"

    @property
    def read_only(self) -> bool:
        return self in (self.PREVIEW, self.DISCOVER, self.JOB)


class LauncherLookupMode(enum.StrEnum):
    INSPECT = "inspect"
    PAGES = "pages"
    FILES = "files"
    FETCH = "fetch"
    DETECT = "detect"


class LauncherLookup(ModRequest):
    """Omitted providers keep their reviewed data, or saved data without a base preview."""

    id: ModId
    mode: LauncherLookupMode = LauncherLookupMode.DETECT
    providers: tuple[Provider, ...] | None = Field(default=None, min_length=1)
    base_preview_id: ReviewId | None = None
    mod_pages: tuple[ModPageLink, ...] | None = None
    launcher_urls: LauncherProviderUrls = Field(default_factory=LauncherProviderUrls)
    clear: tuple[Provider, ...] = ()

    @model_validator(mode="after")
    def validate_sources(self) -> Self:
        _unique_providers(self.providers or ())
        _unique_providers(self.clear)
        supplied = self.launcher_urls.providers
        if self.base_preview_id and not self.providers:
            raise ValueError("Select the providers to update when continuing a preview.")
        if self.mode is LauncherLookupMode.INSPECT and self.mod_pages is not None:
            raise ValueError("Inspect reads the saved project pages.")
        if supplied.intersection(self.clear):
            raise ValueError("Cannot set and clear the same launcher provider.")
        if self.providers and not supplied.union(self.clear).issubset(self.providers):
            raise ValueError("Changes must be limited to the selected providers.")
        if self.mode not in (LauncherLookupMode.DETECT, LauncherLookupMode.FETCH) and (
            supplied or self.clear or self.base_preview_id
        ):
            raise ValueError("File changes require fetch or detect mode.")
        return self


class LauncherPreview(BaseModel):
    current: LauncherProviderUrls
    curseforge_api_available: bool
    mod_pages: tuple[ModPageLink, ...]
    pages: ModPageDiscovery | None = None
    files: LauncherMetadataDiscovery | None = None
    proposed: LauncherProviderUrls
    clear: tuple[Provider, ...]
    suggested_mod_type: ModType | None = None
    suggestion_provider: Provider | None = None
    provider_errors: tuple[LauncherMetadataProviderError, ...] = ()
    preview_id: ReviewId | None = None
    expires_at: datetime | None = None


class MetadataScan(ModRequest):
    ids: ModIds | None = Field(default=None, min_length=1)


class MetadataApply(ModSelection):
    discovery_id: ReviewId
    type_ids: ModIds = ()

    @model_validator(mode="after")
    def validate_type_selection(self) -> Self:
        if not set(self.type_ids).issubset(self.ids):
            raise ValueError("Only selected mods can receive a type suggestion.")
        return self


class MetadataMatch(BaseModel):
    id: ModId
    name: str
    friendly: str
    status: BulkLauncherMetadataStatus
    matched_providers: tuple[Provider, ...]
    mod_pages: tuple[ModPageLink, ...]
    launcher_urls: LauncherProviderUrls
    suggested_mod_type: ModType | None
    can_apply_type: bool


class MetadataReview(BaseModel):
    entries: tuple[MetadataMatch, ...]
    provider_errors: tuple[LauncherMetadataProviderError, ...]


class MetadataApplied(BaseModel):
    ids: tuple[ModId, ...]
    type_ids: tuple[ModId, ...]


class MetadataState(enum.StrEnum):
    RUNNING = "running"
    CANCEL_REQUESTED = "cancel_requested"
    SUCCEEDED = "succeeded"
    CANCELLED = "cancelled"
    FAILED = "failed"


type MetadataKind = Literal["discovery", "apply"]


class MetadataJobStatus(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: ReviewId
    kind: MetadataKind
    total: int = Field(ge=0)
    staged: int = Field(default=0, ge=0)
    state: MetadataState = MetadataState.RUNNING
    detail: str | None = None
    expires_at: datetime | None = None
    result: MetadataReview | MetadataApplied | None = None

    @model_validator(mode="after")
    def validate_result(self) -> Self:
        if self.staged > self.total or (self.kind == "discovery" and self.staged):
            raise ValueError("Only selected entries in an apply job can be staged.")
        if self.state is MetadataState.SUCCEEDED:
            expected = MetadataReview if self.kind == "discovery" else MetadataApplied
            if not isinstance(self.result, expected):
                raise ValueError("A successful job requires a matching result.")
        elif self.result is not None:
            raise ValueError("Only successful jobs can return metadata results.")
        return self


class MetadataJobQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: ReviewId | None = None


class MetadataCancel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: ReviewId


class MetadataJobResponse(BaseModel):
    job: MetadataJobStatus | None
