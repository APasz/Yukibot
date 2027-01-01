from __future__ import annotations

import asyncio
import enum
import hashlib
import json
import logging
import re
import struct
from collections.abc import Awaitable, Callable, Collection, Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from functools import lru_cache
from itertools import batched, chain
from pathlib import Path
from typing import cast
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import httpx2
from modmux import Muxer
from modmux.models import ModID, Provider
from modmux.modmux_errors import ModMuxError
from modmux.providers.curseforge import CurseforgeCreds
from modmux.utils.urls import parse_url
from pydantic import SecretStr

import config
from _async_utils import run_blocking, run_blocking_owned
from _file import FileStamp, file_stamp
from _json_data import is_integer, is_list
from apps._launcher_models import (
    BulkLauncherMetadataDiscovery,
    BulkLauncherMetadataEntry,
    BulkLauncherMetadataStatus,
    CurseForgeModMetadata,
    LauncherLookup,
    LauncherLookupMode,
    LauncherMetadataCandidate,
    LauncherMetadataDiscovery,
    LauncherMetadataMatchReason,
    LauncherMetadataProviderCandidates,
    LauncherMetadataProviderError,
    LauncherMetadataReleaseChannel,
    LauncherMetadataResolution,
    LauncherPreview,
    ModPageCandidate,
    ModPageDiscovery,
    ModPageMatchConfidence,
    ModPageMatchReason,
    ModPageProviderCandidates,
    ModPlatformMetadata,
    ModrinthModMetadata,
)
from apps._mod_models import (
    MOD_PAGE_PROVIDER_BY_LAUNCHER,
    CurseForgeFileReference,
    KnownModPageProvider,
    LauncherProviderUrls,
    ModPageLink,
    ModType,
    known_mod_page_provider_for_url,
    known_mod_page_providers,
    launcher_provider_label,
    mod_capabilities_for_scope,
    normalise_mod_page_url,
)
from apps._provider_http import PROVIDER_ERRORS, provider_message, provider_requests, provider_session

log = logging.getLogger(__name__)
_LAUNCHER_BY_MOD_PAGE = {page: provider for provider, page in MOD_PAGE_PROVIDER_BY_LAUNCHER.items()}


async def _lookup_provider[T, **P](
    provider: Provider,
    errors: list[LauncherMetadataProviderError],
    lookup: Callable[P, Awaitable[T]],
    /,
    *args: P.args,
    **kwargs: P.kwargs,
) -> T | None:
    """Retain other providers' results when an independent lookup fails."""
    try:
        return await lookup(*args, **kwargs)
    except PROVIDER_ERRORS as error:
        errors.append(LauncherMetadataProviderError(provider=provider, message=provider_message(error)))
        return None


def _selected_launcher_metadata_providers(
    *,
    scope: str,
    supported: tuple[Provider, ...],
    requested: tuple[Provider, ...] | None,
) -> tuple[Provider, ...]:
    if requested is None:
        return supported
    if not requested:
        raise ValueError("Select at least one launcher metadata provider.")
    if len(requested) != len(set(requested)):
        raise ValueError("Launcher metadata providers must be unique.")
    unsupported = tuple(provider for provider in requested if provider not in supported)
    if unsupported:
        names = ", ".join(launcher_provider_label(provider) for provider in unsupported)
        raise ValueError(f"{scope} does not support launcher metadata from: {names}.")
    return requested


class ModrinthSideSupport(enum.StrEnum):
    REQUIRED = "required"
    OPTIONAL = "optional"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"

    @property
    def supported(self) -> bool:
        return self in {ModrinthSideSupport.REQUIRED, ModrinthSideSupport.OPTIONAL}


@dataclass(frozen=True, slots=True)
class _LocalFileIdentity:
    filename: str
    size: int
    sha1: str
    fingerprint: int | None
    sha512: str | None

    @property
    def curseforge_fingerprint(self) -> int:
        if self.fingerprint is None:
            raise ValueError("A CurseForge project lookup requires a file fingerprint.")
        return self.fingerprint


@dataclass(frozen=True, slots=True)
class LauncherMetadataTarget:
    mod_name: str
    friendly_name: str
    local_path: Path
    existing_mod_pages: tuple[ModPageLink, ...]
    existing_platforms: ModPlatformMetadata


type _ModrinthMatch = tuple[ModrinthModMetadata, ModType | None]


_CURSEFORGE_FINGERPRINT_WHITESPACE = b"\t\n\r "
_CURSEFORGE_FILE_BATCH_SIZE = 50
_UINT32_MASK = 0xFFFFFFFF
_SCAN_WORKERS = 4


def _murmur2_32(data: bytes | bytearray, *, seed: int = 1) -> int:
    multiplier = 0x5BD1E995
    value = (seed ^ len(data)) & _UINT32_MASK
    block_end = len(data) - (len(data) % 4)
    for (block,) in struct.iter_unpack("<I", memoryview(data)[:block_end]):
        block = (block * multiplier) & _UINT32_MASK
        block ^= block >> 24
        block = (block * multiplier) & _UINT32_MASK
        value = (value * multiplier) & _UINT32_MASK
        value ^= block

    tail = data[block_end:]
    if len(tail) == 3:
        value ^= tail[2] << 16
    if len(tail) >= 2:
        value ^= tail[1] << 8
    if tail:
        value ^= tail[0]
        value = (value * multiplier) & _UINT32_MASK

    value ^= value >> 13
    value = (value * multiplier) & _UINT32_MASK
    value ^= value >> 15
    return value & _UINT32_MASK


def _local_file_identity(
    path: Path,
    *,
    logical_filename: str | None = None,
    fingerprint: bool = False,
    sha512: bool = False,
) -> _LocalFileIdentity:
    filename = path.name if logical_filename is None else logical_filename.strip()
    if not filename or Path(filename).name != filename:
        raise ValueError("Local mod filename must be a single file name.")
    digest = hashlib.sha1(usedforsecurity=False)
    strong_digest = hashlib.sha512() if sha512 else None
    fingerprint_data = bytearray()
    size = 0
    with path.open("rb") as file:
        while chunk := file.read(1024 * 1024):
            size += len(chunk)
            digest.update(chunk)
            if strong_digest is not None:
                strong_digest.update(chunk)
            if fingerprint:
                fingerprint_data.extend(chunk.translate(None, _CURSEFORGE_FINGERPRINT_WHITESPACE))
    return _LocalFileIdentity(
        filename=filename,
        size=size,
        sha1=digest.hexdigest(),
        sha512=strong_digest.hexdigest() if strong_digest is not None else None,
        fingerprint=_murmur2_32(fingerprint_data) if fingerprint else None,
    )


@lru_cache(maxsize=2048)
def launcher_file_identity(path: Path, stamp: FileStamp) -> _LocalFileIdentity:
    """Reuse both provider digests across previews and exports until the installation changes."""
    identity = _local_file_identity(path, sha512=True)
    if file_stamp(path) != stamp:
        raise ValueError(f"{path.name} changed during verification. Refresh the mod list.")
    return identity


def _optional_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _text_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(text for item in cast(list[object], value) if (text := _optional_text(item)) is not None)


def _release_channel(value: object) -> LauncherMetadataReleaseChannel:
    try:
        return LauncherMetadataReleaseChannel(value)
    except (TypeError, ValueError):
        return LauncherMetadataReleaseChannel.UNKNOWN


def _match_reasons(
    *,
    local: _LocalFileIdentity,
    remote_filename: str,
    remote_size: int | None,
    remote_sha1: str | None,
) -> tuple[LauncherMetadataMatchReason, ...]:
    reasons: list[LauncherMetadataMatchReason] = []
    if remote_sha1 is not None and remote_sha1.casefold() == local.sha1:
        reasons.append(LauncherMetadataMatchReason.SHA1)
    if remote_filename.casefold() == local.filename.casefold():
        reasons.append(
            LauncherMetadataMatchReason.FILENAME_AND_SIZE
            if remote_size == local.size
            else LauncherMetadataMatchReason.FILENAME
        )
    return tuple(reasons)


def _candidate_sort_key(
    candidate: LauncherMetadataCandidate,
    *,
    game_version: str | None,
    loader: str | None,
) -> tuple[int, int, int]:
    reason_rank = min(
        {
            LauncherMetadataMatchReason.EXPLICIT_FILE_PAGE: 0,
            LauncherMetadataMatchReason.SHA1: 1,
            LauncherMetadataMatchReason.FILENAME_AND_SIZE: 2,
            LauncherMetadataMatchReason.FILENAME: 3,
        }[reason]
        for reason in candidate.match_reasons
    )
    game_rank = 0 if game_version is not None and game_version in candidate.game_versions else 1
    loader_rank = 0 if loader is not None and loader.casefold() in {
        candidate_loader.casefold() for candidate_loader in candidate.loaders
    } else 1
    return reason_rank, game_rank, loader_rank


def _provider_mod_id(page_url: str, expected_provider: Provider) -> ModID:
    mod_id = parse_url(page_url)
    if mod_id is None or mod_id.provider is not expected_provider:
        raise ValueError(f"URL is not a valid {launcher_provider_label(expected_provider)} mod page.")
    return mod_id


def _split_launcher_page(page_url: str, provider: Provider) -> tuple[str, str | None]:
    """Split a project link from its file reference, allowing marker words as project slugs."""
    parsed = urlsplit(normalise_mod_page_url(page_url))
    _provider_mod_id(page_url, provider)
    match provider:
        case Provider.MODRINTH:
            depth, marker = 2, "version"
        case Provider.CURSEFORGE:
            depth, marker = 3, "files"
        case _:
            raise ValueError(f"Launcher project pages do not support {provider.value}.")
    parts = tuple(part for part in parsed.path.split("/") if part)
    project = urlunsplit(("https", parsed.netloc, "/" + "/".join(parts[:depth]), "", ""))
    if len(parts) <= depth or parts[depth] != marker:
        return project, None
    if len(parts) != depth + 2 or not (reference := unquote(parts[-1]).strip()):
        raise ValueError(f"{launcher_provider_label(provider)} URL must identify a specific file or version.")
    return project, reference


def _file_reference(page_url: str, provider: Provider) -> tuple[str, str]:
    project, reference = _split_launcher_page(page_url, provider)
    if reference is None:
        raise ValueError(f"{launcher_provider_label(provider)} URL must identify a specific file or version.")
    return project, reference


def launcher_project_page_url(page_url: str, provider: Provider) -> str:
    return _file_reference(page_url, provider)[0]


@dataclass(frozen=True, slots=True)
class _LauncherProjectPageCollection:
    project_pages: dict[Provider, str]
    file_references: dict[Provider, str]
    errors: dict[Provider, LauncherMetadataProviderCandidates]


def _collect_launcher_project_pages(
    mod_pages: tuple[ModPageLink, ...],
    *,
    supported: frozenset[Provider],
    excluded: frozenset[Provider],
) -> _LauncherProjectPageCollection:
    project_pages: dict[Provider, str] = {}
    references: dict[Provider, str] = {}
    errors: dict[Provider, LauncherMetadataProviderCandidates] = {}
    for mod_page in mod_pages:
        known = known_mod_page_provider_for_url(mod_page.url)
        provider = _LAUNCHER_BY_MOD_PAGE.get(known) if known else None
        if provider is None or provider not in supported or provider in excluded or provider in errors:
            continue
        try:
            project, reference = _split_launcher_page(mod_page.url, provider)
            if project_pages.setdefault(provider, project) != project:
                raise ValueError(f"Multiple {launcher_provider_label(provider)} project pages were supplied.")
            if reference is not None and references.setdefault(provider, reference) != reference:
                raise ValueError(f"Multiple {launcher_provider_label(provider)} file pages were supplied.")
        except ValueError as error:
            project_pages.pop(provider, None)
            references.pop(provider, None)
            errors[provider] = LauncherMetadataProviderCandidates(
                provider=provider, project_page_url=mod_page.url, error=provider_message(error),
            )
    return _LauncherProjectPageCollection(project_pages, references, errors)


def _candidates_for_explicit_file_page(
    candidates: tuple[LauncherMetadataCandidate, ...],
    *,
    provider: Provider,
    explicit_reference: str | None,
) -> tuple[LauncherMetadataCandidate, ...]:
    if explicit_reference is None:
        return candidates
    matching = tuple(c for c in candidates if _file_reference(c.file_page_url, provider)[1] == explicit_reference)
    if not matching and provider is Provider.MODRINTH:
        matching = tuple(c for c in candidates if c.version == explicit_reference)
    if not matching:
        raise ValueError(f"The specified {launcher_provider_label(provider)} release does not match the local file.")
    return tuple(
        candidate.model_copy(
            update={"match_reasons": (LauncherMetadataMatchReason.EXPLICIT_FILE_PAGE, *candidate.match_reasons)}
        )
        for candidate in matching
    )


def _modrinth_candidate(
    *,
    project_page_url: str,
    version: Mapping[str, object],
    file_payload: Mapping[str, object],
    local: _LocalFileIdentity,
) -> LauncherMetadataCandidate | None:
    filename = _required_text(file_payload, "filename", label="Modrinth file")
    size = _required_positive_int(file_payload, "size", label="Modrinth file")
    hashes = _required_mapping(file_payload.get("hashes"), label="Modrinth file hashes")
    sha1 = _optional_text(hashes.get("sha1"))
    reasons = _match_reasons(
        local=local,
        remote_filename=filename,
        remote_size=size,
        remote_sha1=sha1,
    )
    if not reasons:
        return None
    version_id = _required_text(version, "id", label="Modrinth version")
    return LauncherMetadataCandidate(
        provider=Provider.MODRINTH,
        project_page_url=project_page_url,
        file_page_url=f"{project_page_url}/version/{quote(version_id, safe='')}",
        version=_required_text(version, "version_number", label="Modrinth version"),
        filename=filename,
        size=size,
        game_versions=_text_tuple(version.get("game_versions")),
        loaders=_text_tuple(version.get("loaders")),
        release_channel=_release_channel(version.get("version_type")),
        match_reasons=reasons,
    )


type _Versions = tuple[Mapping[str, object], ...]
type _VersionCache = dict[str, _Versions]


async def _modrinth_project(project_id: str, http: httpx2.AsyncClient) -> Mapping[str, object]:
    response = await http.get(f"https://api.modrinth.com/v2/project/{project_id}")
    response.raise_for_status()
    return _required_mapping(cast(object, response.json()), label="Modrinth project")


async def _modrinth_versions(project_id: str, http: httpx2.AsyncClient, cache: _VersionCache | None) -> _Versions:
    """Resolve a file from the same release list used to find its candidates."""
    if cache is not None and project_id in cache:
        return cache[project_id]
    response = await http.get(
        f"https://api.modrinth.com/v2/project/{project_id}/version",
        params={"include_changelog": "false"},
    )
    response.raise_for_status()
    raw_versions = cast(object, response.json())
    if not isinstance(raw_versions, list):
        raise ValueError("Modrinth returned invalid version metadata.")

    versions = tuple(_required_mapping(raw, label="Modrinth version") for raw in cast(list[object], raw_versions))
    if cache is not None:
        cache[project_id] = versions
    return versions


async def _discover_modrinth_candidates(
    project_page_url: str,
    *,
    local: _LocalFileIdentity,
    game_version: str | None,
    loader: str | None,
    http: httpx2.AsyncClient,
    versions: _VersionCache | None,
) -> tuple[LauncherMetadataCandidate, ...]:
    mod_id = _provider_mod_id(project_page_url, Provider.MODRINTH)
    candidates_by_page: dict[str, LauncherMetadataCandidate] = {}
    for version in await _modrinth_versions(mod_id.id, http, versions):
        raw_files = version.get("files")
        if not isinstance(raw_files, list):
            raise ValueError("Modrinth version returned invalid file metadata.")
        for raw_file in cast(list[object], raw_files):
            candidate = _modrinth_candidate(
                project_page_url=project_page_url,
                version=version,
                file_payload=_required_mapping(raw_file, label="Modrinth file"),
                local=local,
            )
            if candidate is None:
                continue
            previous = candidates_by_page.get(candidate.file_page_url)
            if previous is None or _candidate_sort_key(
                candidate,
                game_version=game_version,
                loader=loader,
            ) < _candidate_sort_key(previous, game_version=game_version, loader=loader):
                candidates_by_page[candidate.file_page_url] = candidate
    return tuple(
        sorted(
            candidates_by_page.values(),
            key=lambda candidate: _candidate_sort_key(
                candidate,
                game_version=game_version,
                loader=loader,
            ),
        )
    )


def _required_mapping(raw: object, *, label: str) -> Mapping[str, object]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"{label} returned invalid metadata.")
    return cast(Mapping[str, object], raw)


def _required_text(payload: Mapping[str, object], key: str, *, label: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} metadata is missing {key}.")
    return value.strip()


def _required_positive_int(payload: Mapping[str, object], key: str, *, label: str) -> int:
    value = payload.get(key)
    if not is_integer(value) or value <= 0:
        raise ValueError(f"{label} metadata is missing a positive integer {key}.")
    return value


def _required_modrinth_side_support(
    payload: Mapping[str, object],
    key: str,
) -> ModrinthSideSupport:
    value = payload.get(key)
    try:
        return ModrinthSideSupport(value)
    except (TypeError, ValueError) as xcp:
        raise ValueError(f"Modrinth project metadata has invalid {key}.") from xcp


def _suggest_mod_type_from_modrinth(
    *,
    client: ModrinthSideSupport,
    server: ModrinthSideSupport,
) -> ModType | None:
    if ModrinthSideSupport.UNKNOWN in {client, server}:
        return None
    if client is ModrinthSideSupport.UNSUPPORTED and server.supported:
        return ModType.SERVER
    if server is ModrinthSideSupport.UNSUPPORTED and client.supported:
        return ModType.CLIENT
    if client.supported and server.supported:
        return ModType.REGULAR
    return None


async def _resolve_modrinth(
    page_url: str,
    *,
    local_filename: str,
    local_sha1: str | None,
    http: httpx2.AsyncClient,
    versions: _VersionCache | None,
) -> _ModrinthMatch:
    project_url, version_reference = _file_reference(page_url, Provider.MODRINTH)
    mod_id = _provider_mod_id(project_url, Provider.MODRINTH)
    page_url = f"{project_url}/version/{quote(version_reference, safe='')}"
    async with provider_requests() as requests:
        versions_task = requests.create_task(_modrinth_versions(mod_id.id, http, versions))
        project_task = requests.create_task(_modrinth_project(mod_id.id, http))
    releases = versions_task.result()
    version = next((release for release in releases if release.get("id") == version_reference), None)
    if version is None:
        matches = [release for release in releases if release.get("version_number") == version_reference]
        if not matches:
            raise ValueError(f"Modrinth version {version_reference!r} was not found for {mod_id.id!r}.")
        if len(matches) > 1:
            raise ValueError("Multiple Modrinth releases have that version number. Use a specific version ID.")
        version = matches[0]

    raw_files = version.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        raise ValueError("Modrinth version has no downloadable files.")
    files = tuple(
        _required_mapping(raw_file, label="Modrinth file")
        for raw_file in cast(list[object], raw_files)
    )
    selected_file = next(
        (
            file_payload
            for file_payload in files
            if local_sha1 is not None
            and _optional_text(
                _required_mapping(file_payload.get("hashes"), label="Modrinth file hashes").get("sha1")
            )
            == local_sha1
        ),
        None,
    )
    if selected_file is None:
        selected_file = next(
            (
                file_payload
                for file_payload in files
                if str(file_payload.get("filename", "")).casefold() == local_filename.casefold()
            ),
            None,
        )
    if selected_file is None:
        selected_file = next((file_payload for file_payload in files if file_payload.get("primary") is True), files[0])

    return _modrinth_metadata(page_url, project_task.result(), version, selected_file)


def _modrinth_metadata(
    page_url: str,
    project: Mapping[str, object],
    version: Mapping[str, object],
    selected_file: Mapping[str, object],
) -> _ModrinthMatch:
    hashes = _required_mapping(selected_file.get("hashes"), label="Modrinth file hashes")
    suggested_mod_type = _suggest_mod_type_from_modrinth(
        client=_required_modrinth_side_support(project, "client_side"),
        server=_required_modrinth_side_support(project, "server_side"),
    )

    return ModrinthModMetadata(
        page_url=page_url,
        project_id=_required_text(version, "project_id", label="Modrinth version"),
        version_id=_required_text(version, "id", label="Modrinth version"),
        download_url=_required_text(selected_file, "url", label="Modrinth file"),
        description=_optional_text(project.get("description")),
        filename=_required_text(selected_file, "filename", label="Modrinth file"),
        sha1=_required_text(hashes, "sha1", label="Modrinth file hashes"),
        sha512=_required_text(hashes, "sha512", label="Modrinth file hashes"),
        size=_required_positive_int(selected_file, "size", label="Modrinth file"),
    ), suggested_mod_type


def _curseforge_api_key() -> str | None:
    value = (config.env_opt("CURSEFORGE_API_KEY") or "").strip()
    return value or None


def has_curseforge_api_key() -> bool:
    return _curseforge_api_key() is not None


def _modmux_credentials() -> list[CurseforgeCreds]:
    api_key = _curseforge_api_key()
    return [] if api_key is None else [CurseforgeCreds(api_key=SecretStr(api_key))]


async def _curseforge_metadata_from_reference(
    reference: CurseForgeFileReference,
    *,
    http: httpx2.AsyncClient,
) -> CurseForgeModMetadata:
    api_key = _curseforge_api_key()
    if api_key is None:
        log.warning(
            "CurseForge project/file pair is unverified because CURSEFORGE_API_KEY is unavailable: "
            "project_id=%s file_id=%s",
            reference.project_id,
            reference.file_id,
        )
        return CurseForgeModMetadata(
            project_id=reference.project_id,
            file_id=reference.file_id,
            verified=False,
        )

    response = await http.get(
        f"https://api.curseforge.com/v1/mods/{reference.project_id}/files/{reference.file_id}",
        headers={"x-api-key": api_key},
    )
    response.raise_for_status()
    payload = _required_mapping(cast(object, response.json()), label="CurseForge file response")
    file_payload = _required_mapping(payload.get("data"), label="CurseForge file")
    metadata = _curseforge_file(file_payload)
    if (metadata.project_id, metadata.file_id) != (reference.project_id, reference.file_id):
        raise ValueError(
            "CurseForge returned a different project/file pair: "
            f"expected {reference.project_id}/{reference.file_id}, got {metadata.project_id}/{metadata.file_id}."
        )
    metadata.description = await _curseforge_project_description(metadata.project_id, http=http)
    return metadata


async def _resolve_curseforge(
    page_url: str,
    *,
    http: httpx2.AsyncClient,
) -> CurseForgeModMetadata:
    project_url, file_reference = _file_reference(page_url, Provider.CURSEFORGE)
    mod_id = _provider_mod_id(project_url, Provider.CURSEFORGE)
    if not file_reference.isdecimal():
        raise ValueError("CurseForge file URL must end with a numeric file ID.")
    project_id = await _resolve_curseforge_project_id(mod_id, http=http)
    metadata = await _curseforge_metadata_from_reference(
        CurseForgeFileReference(project_id=project_id, file_id=int(file_reference)),
        http=http,
    )
    return metadata.model_copy(update={"page_url": f"{project_url}/files/{metadata.file_id}"})


async def _resolve_curseforge_project_id(
    mod_id: ModID,
    *,
    http: httpx2.AsyncClient,
) -> int:
    credentials = _modmux_credentials()
    if not credentials:
        raise ValueError("CURSEFORGE_API_KEY is required to resolve CurseForge pages.")

    try:
        async with Muxer(creds=credentials, http=http) as muxer:
            resolved_mod = await muxer.get_mod(Provider.CURSEFORGE, mod_id, author_resolution=False)
    except ModMuxError as xcp:
        raise ValueError("CurseForge could not resolve this project.") from xcp
    if not resolved_mod.id.id.isdecimal():
        raise ValueError("CurseForge returned a non-numeric project ID.")
    return int(resolved_mod.id.id)


def _curseforge_sha1(file_payload: Mapping[str, object]) -> str | None:
    raw_hashes = file_payload.get("hashes")
    if not is_list(raw_hashes):
        return None
    digest = None
    for raw_hash in raw_hashes:
        file_hash = _required_mapping(raw_hash, label="CurseForge file hash")
        algorithm = file_hash.get("algo")
        if is_integer(algorithm) and algorithm == 1:
            value = _required_text(file_hash, "value", label="CurseForge SHA-1").casefold()
            if digest is not None and digest != value:
                raise ValueError("CurseForge returned conflicting SHA-1 hashes.")
            digest = value
    return digest


def _curseforge_file(file: Mapping[str, object]) -> CurseForgeModMetadata:
    """Keep provider evidence separate from the local fingerprint used to find a candidate."""
    return CurseForgeModMetadata(
        project_id=_required_positive_int(file, "modId", label="CurseForge file"),
        file_id=_required_positive_int(file, "id", label="CurseForge file"),
        sha1=_curseforge_sha1(file),
        size=_required_positive_int(file, "fileLength", label="CurseForge file") if "fileLength" in file else None,
        verified=True,
    )


async def fetch_curseforge_files(
    file_ids: set[int], *, http: httpx2.AsyncClient | None = None,
) -> dict[int, CurseForgeModMetadata]:
    """Resolve saved IDs in batches. Never send private JAR contents or hashes."""
    if not file_ids or not (key := _curseforge_api_key()):
        return {}
    files: dict[int, CurseForgeModMetadata | None] = {}
    async with provider_session(http) as client:
        for batch in batched(sorted(file_ids), _CURSEFORGE_FILE_BATCH_SIZE):
            try:
                response = await client.post(
                    "https://api.curseforge.com/v1/mods/files", headers={"x-api-key": key}, json={"fileIds": batch},
                )
                response.raise_for_status()
                payload = _required_mapping(cast(object, response.json()), label="CurseForge files")
                data = payload.get("data")
                if not is_list(data):
                    raise ValueError("Invalid CurseForge file list.")
            except PROVIDER_ERRORS as error:
                log.warning("Could not verify CurseForge files: %s", provider_message(error))
                break
            for raw in data:
                try:
                    file = _curseforge_file(_required_mapping(raw, label="CurseForge file"))
                except ValueError as error:
                    log.warning("Skipping invalid CurseForge file: %s", provider_message(error))
                    continue
                if file.file_id in batch and files.setdefault(file.file_id, file) != file:
                    files[file.file_id] = None
    return {key: file for key, file in files.items() if file and file.sha1}


async def _curseforge_project_description(
    project_id: int,
    *,
    http: httpx2.AsyncClient,
) -> str | None:
    api_key = _curseforge_api_key()
    if api_key is None:
        return None
    response = await http.get(
        f"https://api.curseforge.com/v1/mods/{project_id}",
        headers={"x-api-key": api_key},
    )
    response.raise_for_status()
    payload = _required_mapping(cast(object, response.json()), label="CurseForge project response")
    project = _required_mapping(payload.get("data"), label="CurseForge project")
    return _optional_text(project.get("summary"))


def _curseforge_release_channel(value: object) -> LauncherMetadataReleaseChannel:
    if isinstance(value, bool) or not isinstance(value, int):
        return LauncherMetadataReleaseChannel.UNKNOWN
    channels: dict[int, LauncherMetadataReleaseChannel] = {
        1: LauncherMetadataReleaseChannel.RELEASE,
        2: LauncherMetadataReleaseChannel.BETA,
        3: LauncherMetadataReleaseChannel.ALPHA,
    }
    return channels.get(value, LauncherMetadataReleaseChannel.UNKNOWN)


def _curseforge_candidate(
    *,
    project_page_url: str,
    file_payload: Mapping[str, object],
    local: _LocalFileIdentity,
) -> LauncherMetadataCandidate | None:
    filename = _required_text(file_payload, "fileName", label="CurseForge file")
    size = _required_positive_int(file_payload, "fileLength", label="CurseForge file")
    reasons = _match_reasons(
        local=local,
        remote_filename=filename,
        remote_size=size,
        remote_sha1=_curseforge_sha1(file_payload),
    )
    if not reasons:
        return None
    file_id = _required_positive_int(file_payload, "id", label="CurseForge file")
    compatibility = _text_tuple(file_payload.get("gameVersions"))
    known_loaders = frozenset({"forge", "fabric", "quilt", "neoforge", "liteloader", "cauldron"})
    loaders = tuple(value for value in compatibility if value.casefold() in known_loaders)
    game_versions = tuple(value for value in compatibility if value.casefold() not in known_loaders)
    return LauncherMetadataCandidate(
        provider=Provider.CURSEFORGE,
        project_page_url=project_page_url,
        file_page_url=f"{project_page_url}/files/{file_id}",
        version=_optional_text(file_payload.get("displayName")) or filename,
        filename=filename,
        size=size,
        game_versions=game_versions,
        loaders=loaders,
        release_channel=_curseforge_release_channel(file_payload.get("releaseType")),
        match_reasons=reasons,
    )


async def _discover_curseforge_candidates(
    project_page_url: str,
    *,
    local: _LocalFileIdentity,
    game_version: str | None,
    loader: str | None,
    http: httpx2.AsyncClient,
) -> tuple[LauncherMetadataCandidate, ...]:
    mod_id = _provider_mod_id(project_page_url, Provider.CURSEFORGE)
    project_id = await _resolve_curseforge_project_id(mod_id, http=http)
    headers = {"x-api-key": _curseforge_api_key() or ""}
    candidates: list[LauncherMetadataCandidate] = []
    index = 0
    page_size = 50
    total_count: int | None = None
    while total_count is None or index < total_count:
        response = await http.get(
            f"https://api.curseforge.com/v1/mods/{project_id}/files",
            headers=headers,
            params={"index": index, "pageSize": page_size},
        )
        response.raise_for_status()
        payload = _required_mapping(cast(object, response.json()), label="CurseForge files response")
        raw_files = payload.get("data")
        pagination = _required_mapping(payload.get("pagination"), label="CurseForge files pagination")
        if not isinstance(raw_files, list):
            raise ValueError("CurseForge returned invalid file metadata.")
        result_count = pagination.get("resultCount")
        total_count_value = pagination.get("totalCount")
        if (
            isinstance(result_count, bool)
            or not isinstance(result_count, int)
            or result_count < 0
            or isinstance(total_count_value, bool)
            or not isinstance(total_count_value, int)
            or total_count_value < 0
        ):
            raise ValueError("CurseForge returned invalid file pagination.")
        total_count = total_count_value
        for raw_file in cast(list[object], raw_files):
            candidate = _curseforge_candidate(
                project_page_url=project_page_url,
                file_payload=_required_mapping(raw_file, label="CurseForge file"),
                local=local,
            )
            if candidate is not None:
                candidates.append(candidate)
        if result_count == 0:
            break
        index += result_count
    return tuple(
        sorted(
            candidates,
            key=lambda candidate: _candidate_sort_key(
                candidate,
                game_version=game_version,
                loader=loader,
            ),
        )
    )


async def _resolve_curseforge_source(
    urls: LauncherProviderUrls,
    *,
    http: httpx2.AsyncClient,
) -> CurseForgeModMetadata | None:
    if urls.curseforge_reference is not None:
        return await _curseforge_metadata_from_reference(urls.curseforge_reference, http=http)
    if urls.curseforge is None:
        return None
    return await _resolve_curseforge(urls.curseforge, http=http)


def _normalised_project_name(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def _project_search_terms(
    *,
    friendly_name: str,
    local_filename: str,
    detected_version: str | None,
    game_version: str | None,
    loader: str | None,
) -> tuple[str, ...]:
    filename_stem = Path(local_filename).stem
    cleaned_stem = filename_stem
    for token in (detected_version, game_version, loader):
        if token is None or not token.strip():
            continue
        cleaned_stem = re.sub(re.escape(token), " ", cleaned_stem, flags=re.IGNORECASE)
    cleaned_stem = re.sub(
        r"(?<![A-Za-z0-9])v?\d+(?:[._-]\d+)+(?![A-Za-z0-9])",
        " ",
        cleaned_stem,
        flags=re.IGNORECASE,
    )
    cleaned_stem = re.sub(
        r"(?<![A-Za-z0-9])(?:fabric|forge|neoforge|quilt)(?![A-Za-z0-9])",
        " ",
        cleaned_stem,
        flags=re.IGNORECASE,
    )
    cleaned_stem = re.sub(
        r"(?<![A-Za-z0-9])(?:all|release)(?![A-Za-z0-9])",
        " ",
        cleaned_stem,
        flags=re.IGNORECASE,
    )
    cleaned_stem = re.sub(r"[-_.+]+", " ", cleaned_stem).strip()
    terms: list[str] = []
    seen: set[str] = set()
    for raw_term in (friendly_name, cleaned_stem, filename_stem):
        term = raw_term.strip()
        normalised = _normalised_project_name(term)
        if not normalised or normalised in seen:
            continue
        terms.append(term)
        seen.add(normalised)
    return tuple(terms)


def _search_match_reasons(
    *,
    title: str,
    slug: str,
    search_terms: tuple[str, ...],
    game_versions: tuple[str, ...],
    loaders: tuple[str, ...],
    game_version: str | None,
    loader: str | None,
) -> tuple[ModPageMatchConfidence, tuple[ModPageMatchReason, ...]]:
    candidate_names = {_normalised_project_name(title), _normalised_project_name(slug)}
    search_names = {_normalised_project_name(term) for term in search_terms}
    exact_name = bool(candidate_names & search_names)
    reasons: list[ModPageMatchReason] = [ModPageMatchReason.NAME]
    if game_version is not None and game_version.casefold() in {
        value.casefold() for value in game_versions
    }:
        reasons.append(ModPageMatchReason.GAME_VERSION)
    if loader is not None and loader.casefold() in {value.casefold() for value in loaders}:
        reasons.append(ModPageMatchReason.LOADER)
    confidence = ModPageMatchConfidence.STRONG if exact_name else ModPageMatchConfidence.POSSIBLE
    return confidence, tuple(reasons)


def _mod_page_candidate_sort_key(candidate: ModPageCandidate) -> tuple[int, int]:
    confidence_rank = {
        ModPageMatchConfidence.EXACT: 0,
        ModPageMatchConfidence.STRONG: 1,
        ModPageMatchConfidence.POSSIBLE: 2,
    }[candidate.confidence]
    return confidence_rank, -len(candidate.match_reasons)


def _modrinth_project_candidate(
    project: Mapping[str, object],
    *,
    confidence: ModPageMatchConfidence,
    match_reasons: tuple[ModPageMatchReason, ...],
) -> ModPageCandidate:
    project_id = _required_text(project, "project_id", label="Modrinth project")
    slug = _required_text(project, "slug", label="Modrinth project")
    project_type = _optional_text(project.get("project_type")) or "mod"
    title = _required_text(project, "title", label="Modrinth project")
    return ModPageCandidate(
        provider=Provider.MODRINTH,
        page=ModPageLink(
            name=KnownModPageProvider.MODRINTH.value,
            url=f"https://modrinth.com/{quote(project_type, safe='')}/{quote(slug, safe='')}",
        ),
        project_id=project_id,
        title=title,
        author=_optional_text(project.get("author")),
        summary=_optional_text(project.get("description")),
        game_versions=(
            _text_tuple(project.get("game_versions"))
            or _text_tuple(project.get("versions"))
        ),
        loaders=(
            _text_tuple(project.get("loaders"))
            or _text_tuple(project.get("categories"))
        ),
        confidence=confidence,
        match_reasons=match_reasons,
    )


async def _modrinth_exact_project_candidate(
    local: _LocalFileIdentity,
    *,
    http: httpx2.AsyncClient,
) -> ModPageCandidate | None:
    version_response = await http.get(
        f"https://api.modrinth.com/v2/version_file/{local.sha1}",
        params={"algorithm": "sha1"},
    )
    if version_response.status_code == 404:
        return None
    version_response.raise_for_status()
    version = _required_mapping(cast(object, version_response.json()), label="Modrinth version")
    project_id = _required_text(version, "project_id", label="Modrinth version")
    project = dict(await _modrinth_project(quote(project_id, safe=""), http))
    project.setdefault("project_id", project_id)
    return _modrinth_project_candidate(
        project,
        confidence=ModPageMatchConfidence.EXACT,
        match_reasons=(ModPageMatchReason.FILE_HASH,),
    )


async def _search_modrinth_projects(
    *,
    search_terms: tuple[str, ...],
    game_version: str | None,
    loader: str | None,
    http: httpx2.AsyncClient,
) -> tuple[ModPageCandidate, ...]:
    facets: list[list[str]] = [["project_type:mod"]]
    raw_hits: dict[str, object] = {}
    for search_term in search_terms:
        response = await http.get(
            "https://api.modrinth.com/v2/search",
            params={
                "query": search_term,
                "facets": json.dumps(facets, separators=(",", ":")),
                "index": "relevance",
                "limit": 10,
            },
        )
        response.raise_for_status()
        payload = _required_mapping(cast(object, response.json()), label="Modrinth search")
        raw_results = payload.get("hits")
        if not isinstance(raw_results, list):
            raise ValueError("Modrinth returned invalid project search results.")
        exact_name_found = False
        for raw_hit in cast(list[object], raw_results):
            hit = _required_mapping(raw_hit, label="Modrinth search result")
            project_id = _required_text(hit, "project_id", label="Modrinth search result")
            raw_hits.setdefault(project_id, raw_hit)
            candidate_names = {
                _normalised_project_name(_required_text(hit, "title", label="Modrinth search result")),
                _normalised_project_name(_required_text(hit, "slug", label="Modrinth search result")),
            }
            if _normalised_project_name(search_term) in candidate_names:
                exact_name_found = True
        if exact_name_found:
            break
    candidates: list[ModPageCandidate] = []
    for raw_hit in raw_hits.values():
        hit = _required_mapping(raw_hit, label="Modrinth search result")
        title = _required_text(hit, "title", label="Modrinth search result")
        slug = _required_text(hit, "slug", label="Modrinth search result")
        game_versions = _text_tuple(hit.get("versions"))
        loaders = _text_tuple(hit.get("categories"))
        confidence, reasons = _search_match_reasons(
            title=title,
            slug=slug,
            search_terms=search_terms,
            game_versions=game_versions,
            loaders=loaders,
            game_version=game_version,
            loader=loader,
        )
        candidates.append(
            _modrinth_project_candidate(
                hit,
                confidence=confidence,
                match_reasons=reasons,
            )
        )
    return tuple(sorted(candidates, key=_mod_page_candidate_sort_key))


def _curseforge_project_page_url(project: Mapping[str, object]) -> str:
    raw_links = project.get("links")
    website_url = None
    if raw_links is not None:
        links = _required_mapping(raw_links, label="CurseForge project links")
        website_url = _optional_text(links.get("websiteUrl"))
    if website_url is not None:
        if known_mod_page_provider_for_url(website_url) is not KnownModPageProvider.CURSEFORGE:
            raise ValueError("CurseForge returned an invalid project page URL.")
        return website_url
    slug = _required_text(project, "slug", label="CurseForge project")
    return f"https://www.curseforge.com/minecraft/mc-mods/{quote(slug, safe='')}"


def _curseforge_project_compatibility(
    project: Mapping[str, object],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    game_versions: list[str] = []
    raw_indexes = project.get("latestFilesIndexes")
    if isinstance(raw_indexes, list):
        for raw_index in cast(list[object], raw_indexes):
            index = _required_mapping(raw_index, label="CurseForge latest file index")
            game_version = _optional_text(index.get("gameVersion"))
            if game_version is not None and game_version not in game_versions:
                game_versions.append(game_version)
    category_names: list[str] = []
    raw_categories = project.get("categories")
    if isinstance(raw_categories, list):
        for raw_category in cast(list[object], raw_categories):
            category = _required_mapping(raw_category, label="CurseForge category")
            name = _optional_text(category.get("name"))
            if name is not None:
                category_names.append(name)
    known_loaders = frozenset({"forge", "fabric", "quilt", "neoforge", "liteloader", "cauldron"})
    loaders = tuple(name for name in category_names if name.casefold() in known_loaders)
    return tuple(game_versions), loaders


def _curseforge_project_candidate(
    project: Mapping[str, object],
    *,
    confidence: ModPageMatchConfidence,
    match_reasons: tuple[ModPageMatchReason, ...],
) -> ModPageCandidate:
    project_id = _required_positive_int(project, "id", label="CurseForge project")
    title = _required_text(project, "name", label="CurseForge project")
    game_versions, loaders = _curseforge_project_compatibility(project)
    author: str | None = None
    raw_authors = project.get("authors")
    if is_list(raw_authors) and raw_authors:
        author = _optional_text(
            _required_mapping(raw_authors[0], label="CurseForge author").get("name")
        )
    return ModPageCandidate(
        provider=Provider.CURSEFORGE,
        page=ModPageLink(
            name=KnownModPageProvider.CURSEFORGE.value,
            url=_curseforge_project_page_url(project),
        ),
        project_id=str(project_id),
        title=title,
        author=author,
        summary=_optional_text(project.get("summary")),
        game_versions=game_versions,
        loaders=loaders,
        confidence=confidence,
        match_reasons=match_reasons,
    )


async def _curseforge_projects_by_id(
    project_ids: tuple[int, ...],
    *,
    confidence: ModPageMatchConfidence,
    match_reasons: tuple[ModPageMatchReason, ...],
    http: httpx2.AsyncClient,
    api_key: str,
) -> tuple[ModPageCandidate, ...]:
    async def fetch(project_id: int) -> ModPageCandidate:
        response = await http.get(
            f"https://api.curseforge.com/v1/mods/{project_id}",
            headers={"x-api-key": api_key},
        )
        response.raise_for_status()
        payload = _required_mapping(cast(object, response.json()), label="CurseForge project response")
        project = _required_mapping(payload.get("data"), label="CurseForge project")
        return _curseforge_project_candidate(
            project,
            confidence=confidence,
            match_reasons=match_reasons,
        )

    async with provider_requests() as requests:
        projects = [requests.create_task(fetch(project_id)) for project_id in project_ids]
    return tuple(project.result() for project in projects)


async def _curseforge_exact_project_candidates(
    local: _LocalFileIdentity,
    *,
    http: httpx2.AsyncClient,
    api_key: str,
) -> tuple[ModPageCandidate, ...]:
    response = await http.post(
        "https://api.curseforge.com/v1/fingerprints",
        headers={"x-api-key": api_key},
        json={"fingerprints": [local.curseforge_fingerprint]},
    )
    response.raise_for_status()
    payload = _required_mapping(cast(object, response.json()), label="CurseForge fingerprint response")
    data = _required_mapping(payload.get("data"), label="CurseForge fingerprint data")
    raw_matches = data.get("exactMatches")
    if not isinstance(raw_matches, list):
        raise ValueError("CurseForge returned invalid fingerprint matches.")
    project_ids: list[int] = []
    for raw_match in cast(list[object], raw_matches):
        match = _required_mapping(raw_match, label="CurseForge fingerprint match")
        file_payload = _required_mapping(match.get("file"), label="CurseForge fingerprint file")
        project_id = _required_positive_int(file_payload, "modId", label="CurseForge fingerprint file")
        if project_id not in project_ids:
            project_ids.append(project_id)
    return await _curseforge_projects_by_id(
        tuple(project_ids),
        confidence=ModPageMatchConfidence.EXACT,
        match_reasons=(ModPageMatchReason.FILE_FINGERPRINT,),
        http=http,
        api_key=api_key,
    )


async def _search_curseforge_projects(
    *,
    search_terms: tuple[str, ...],
    game_version: str | None,
    loader: str | None,
    http: httpx2.AsyncClient,
    api_key: str,
) -> tuple[ModPageCandidate, ...]:
    raw_projects: list[object] = []
    for search_term in search_terms:
        response = await http.get(
            "https://api.curseforge.com/v1/mods/search",
            headers={"x-api-key": api_key},
            params={
                "gameId": 432,
                "searchFilter": search_term,
                "pageSize": 10,
            },
        )
        response.raise_for_status()
        payload = _required_mapping(cast(object, response.json()), label="CurseForge search response")
        raw_results = payload.get("data")
        if not isinstance(raw_results, list):
            raise ValueError("CurseForge returned invalid project search results.")
        raw_projects = cast(list[object], raw_results)
        if raw_projects:
            break
    candidates: list[ModPageCandidate] = []
    for raw_project in raw_projects:
        project = _required_mapping(raw_project, label="CurseForge search result")
        title = _required_text(project, "name", label="CurseForge search result")
        slug = _required_text(project, "slug", label="CurseForge search result")
        game_versions, loaders = _curseforge_project_compatibility(project)
        confidence, reasons = _search_match_reasons(
            title=title,
            slug=slug,
            search_terms=search_terms,
            game_versions=game_versions,
            loaders=loaders,
            game_version=game_version,
            loader=loader,
        )
        candidates.append(
            _curseforge_project_candidate(
                project,
                confidence=confidence,
                match_reasons=reasons,
            )
        )
    return tuple(sorted(candidates, key=_mod_page_candidate_sort_key))


async def _bulk_local_file_identities(
    targets: Collection[LauncherMetadataTarget], *, fingerprint: bool,
) -> dict[str, _LocalFileIdentity]:
    log.info("Bulk launcher metadata identity scan started: files=%s", len(targets))
    pending = iter(targets)
    identities: dict[str, _LocalFileIdentity] = {}

    async def calculate() -> None:
        for target in pending:
            identities[target.mod_name] = await run_blocking_owned(
                _local_file_identity,
                target.local_path,
                logical_filename=target.mod_name,
                fingerprint=fingerprint and target.existing_platforms.curseforge is None,
            )

    # Bound both the queued work and the number of normalized files held in memory.
    async with asyncio.TaskGroup() as workers:
        for _ in range(min(_SCAN_WORKERS, len(targets))):
            workers.create_task(calculate())
    log.info("Bulk launcher metadata identity scan completed: files=%s", len(identities))
    return identities


async def _bulk_modrinth_exact_matches(
    targets: tuple[LauncherMetadataTarget, ...],
    identities: Mapping[str, _LocalFileIdentity],
    *,
    http: httpx2.AsyncClient,
) -> dict[str, _ModrinthMatch]:
    hashes = tuple(dict.fromkeys(identities[target.mod_name].sha1 for target in targets))
    log.info("Bulk Modrinth file lookup started: hashes=%s", len(hashes))
    response = await http.post(
        "https://api.modrinth.com/v2/version_files",
        json={"hashes": hashes, "algorithm": "sha1"},
    )
    response.raise_for_status()
    versions_by_hash = _required_mapping(
        cast(object, response.json()),
        label="Modrinth bulk version response",
    )
    project_ids = tuple(
        dict.fromkeys(
            _required_text(
                _required_mapping(raw_version, label="Modrinth version"),
                "project_id",
                label="Modrinth version",
            )
            for raw_version in versions_by_hash.values()
        )
    )
    projects_by_id: dict[str, Mapping[str, object]] = {}
    for offset in range(0, len(project_ids), 100):
        project_id_chunk = project_ids[offset : offset + 100]
        projects_response = await http.get(
            "https://api.modrinth.com/v2/projects",
            params={"ids": json.dumps(project_id_chunk, separators=(",", ":"))},
        )
        projects_response.raise_for_status()
        raw_projects = cast(object, projects_response.json())
        if not isinstance(raw_projects, list):
            raise ValueError("Modrinth returned invalid bulk project metadata.")
        for raw_project in cast(list[object], raw_projects):
            project = _required_mapping(raw_project, label="Modrinth project")
            project_id = _required_text(project, "id", label="Modrinth project")
            projects_by_id[project_id] = project

    matches: dict[str, _ModrinthMatch] = {}
    for target in targets:
        local = identities[target.mod_name]
        raw_version = versions_by_hash.get(local.sha1)
        if raw_version is None:
            continue
        version = _required_mapping(raw_version, label="Modrinth version")
        project_id = _required_text(version, "project_id", label="Modrinth version")
        project = projects_by_id.get(project_id)
        if project is None:
            raise ValueError(f"Modrinth omitted bulk project metadata for {project_id!r}.")
        raw_files = version.get("files")
        if not isinstance(raw_files, list):
            raise ValueError("Modrinth version returned invalid file metadata.")
        selected_file: Mapping[str, object] | None = None
        for raw_file in cast(list[object], raw_files):
            file_payload = _required_mapping(raw_file, label="Modrinth file")
            hashes_payload = _required_mapping(
                file_payload.get("hashes"),
                label="Modrinth file hashes",
            )
            if _optional_text(hashes_payload.get("sha1")) == local.sha1:
                selected_file = file_payload
                break
        if selected_file is None:
            raise ValueError(f"Modrinth bulk match omitted the matching file for {target.mod_name!r}.")
        slug = _required_text(project, "slug", label="Modrinth project")
        project_type = _optional_text(project.get("project_type")) or "mod"
        project_page_url = (
            f"https://modrinth.com/{quote(project_type, safe='')}/{quote(slug, safe='')}"
        )
        version_id = _required_text(version, "id", label="Modrinth version")
        file_page_url = f"{project_page_url}/version/{quote(version_id, safe='')}"
        matches[target.mod_name] = _modrinth_metadata(file_page_url, project, version, selected_file)
    log.info(
        "Bulk Modrinth file lookup completed: hashes=%s matches=%s projects=%s",
        len(hashes),
        len(matches),
        len(projects_by_id),
    )
    return matches


async def _bulk_curseforge_exact_matches(
    targets: tuple[LauncherMetadataTarget, ...],
    identities: Mapping[str, _LocalFileIdentity],
    *,
    http: httpx2.AsyncClient,
    api_key: str,
) -> dict[str, CurseForgeModMetadata]:
    fingerprints = tuple(
        dict.fromkeys(identities[target.mod_name].curseforge_fingerprint for target in targets)
    )
    log.info("Bulk CurseForge fingerprint lookup started: fingerprints=%s", len(fingerprints))
    response = await http.post(
        "https://api.curseforge.com/v1/fingerprints/432",
        headers={"x-api-key": api_key},
        json={"fingerprints": fingerprints},
    )
    response.raise_for_status()
    payload = _required_mapping(cast(object, response.json()), label="CurseForge fingerprint response")
    data = _required_mapping(payload.get("data"), label="CurseForge fingerprint data")
    raw_matches = data.get("exactMatches")
    if not isinstance(raw_matches, list):
        raise ValueError("CurseForge returned invalid exact fingerprint matches.")
    requested = set(fingerprints)
    files: dict[int, CurseForgeModMetadata | None] = {}
    for raw_match in cast(list[object], raw_matches):
        match = _required_mapping(raw_match, label="CurseForge fingerprint match")
        file = _required_mapping(match.get("file"), label="CurseForge fingerprint file")
        fingerprint = file.get("fileFingerprint")
        if isinstance(fingerprint, bool) or not isinstance(fingerprint, int) or fingerprint not in requested:
            raise ValueError("CurseForge returned an invalid file fingerprint.")
        candidate = _curseforge_file(file)
        # Multiple files can share a fingerprint. Never choose one by response order.
        if files.setdefault(fingerprint, candidate) != candidate:
            files[fingerprint] = None

    project_ids = tuple(dict.fromkeys(item.project_id for item in files.values() if item is not None))
    projects_by_id: dict[int, Mapping[str, object]] = {}
    for offset in range(0, len(project_ids), 50):
        project_id_chunk = project_ids[offset : offset + 50]
        projects_response = await http.post(
            "https://api.curseforge.com/v1/mods",
            headers={"x-api-key": api_key},
            json={"modIds": project_id_chunk},
        )
        projects_response.raise_for_status()
        projects_payload = _required_mapping(
            cast(object, projects_response.json()),
            label="CurseForge bulk projects response",
        )
        raw_projects = projects_payload.get("data")
        if not isinstance(raw_projects, list):
            raise ValueError("CurseForge returned invalid bulk project metadata.")
        for raw_project in cast(list[object], raw_projects):
            project = _required_mapping(raw_project, label="CurseForge project")
            project_id = _required_positive_int(project, "id", label="CurseForge project")
            projects_by_id[project_id] = project

    matches: dict[str, CurseForgeModMetadata] = {}
    for target in targets:
        local = identities[target.mod_name]
        matched = files.get(local.curseforge_fingerprint)
        if matched is None or (matched.sha1 and matched.sha1 != local.sha1) or (
            matched.size is not None and matched.size != local.size
        ):
            continue
        project_id, file_id = matched.project_id, matched.file_id
        project = projects_by_id.get(project_id)
        if project is None:
            raise ValueError(f"CurseForge omitted bulk project metadata for {project_id}.")
        project_page_url = _curseforge_project_page_url(project)
        file_page_url = f"{project_page_url}/files/{file_id}"
        matches[target.mod_name] = matched.model_copy(update={
            "page_url": file_page_url, "description": _optional_text(project.get("summary")),
        })
    log.info(
        "Bulk CurseForge fingerprint lookup completed: fingerprints=%s matches=%s projects=%s",
        len(fingerprints),
        len(matches),
        len(projects_by_id),
    )
    return matches


def _missing_project_pages(
    known: set[KnownModPageProvider], platforms: ModPlatformMetadata, providers: tuple[Provider, ...],
) -> tuple[ModPageLink, ...]:
    return tuple(
        ModPageLink(name=launcher_provider_label(provider), url=launcher_project_page_url(url, provider))
        for provider in providers
        if MOD_PAGE_PROVIDER_BY_LAUNCHER[provider] not in known and (url := platforms.page_url_for(provider))
    )


async def discover_bulk_launcher_metadata(
    *,
    scope: str,
    targets: tuple[LauncherMetadataTarget, ...],
    http: httpx2.AsyncClient | None = None,
) -> BulkLauncherMetadataDiscovery:
    capabilities = mod_capabilities_for_scope(scope)
    supported = frozenset(capabilities.launcher_metadata_providers)
    if not supported:
        raise ValueError(f"{scope} does not support bulk launcher metadata discovery.")
    if len(targets) != len({target.mod_name for target in targets}):
        raise ValueError("Bulk launcher metadata targets must have unique mod names.")
    if not targets:
        return BulkLauncherMetadataDiscovery()

    modrinth_targets = tuple(
        target for target in targets
        if Provider.MODRINTH in supported and target.existing_platforms.modrinth is None
    )
    curseforge_targets = tuple(
        target for target in targets
        if Provider.CURSEFORGE in supported and target.existing_platforms.curseforge is None
    )
    provider_errors: list[LauncherMetadataProviderError] = []
    api_key = _curseforge_api_key() if curseforge_targets else None
    if curseforge_targets and api_key is None:
        provider_errors.append(LauncherMetadataProviderError(
            provider=Provider.CURSEFORGE,
            message="CURSEFORGE_API_KEY is required for bulk CurseForge discovery.",
        ))
        curseforge_targets = ()

    modrinth_task = curseforge_task = None
    if modrinth_targets or curseforge_targets:
        scans = {target.mod_name: target for target in chain(modrinth_targets, curseforge_targets)}
        identities = await _bulk_local_file_identities(scans.values(), fingerprint=api_key is not None)
        async with provider_session(http) as client, asyncio.TaskGroup() as requests:
            if modrinth_targets:
                modrinth_task = requests.create_task(_lookup_provider(
                    Provider.MODRINTH, provider_errors, _bulk_modrinth_exact_matches,
                    modrinth_targets, identities, http=client,
                ))
            if api_key is not None:
                curseforge_task = requests.create_task(_lookup_provider(
                    Provider.CURSEFORGE, provider_errors, _bulk_curseforge_exact_matches,
                    curseforge_targets, identities, http=client, api_key=api_key,
                ))
    modrinth_matches = (modrinth_task.result() if modrinth_task else None) or {}
    curseforge_matches = (curseforge_task.result() if curseforge_task else None) or {}

    entries: list[BulkLauncherMetadataEntry] = []
    for target in targets:
        known = known_mod_page_providers(target.existing_mod_pages)
        existing = target.existing_platforms
        modrinth, suggestion = modrinth_matches.get(target.mod_name, (None, None))
        curseforge = curseforge_matches.get(target.mod_name)
        # Saved file links can supply missing project pages without another provider request.
        if KnownModPageProvider.MODRINTH not in known:
            modrinth = modrinth or existing.modrinth
        if KnownModPageProvider.CURSEFORGE not in known and existing.page_url_for(Provider.CURSEFORGE):
            curseforge = curseforge or existing.curseforge
        platforms = ModPlatformMetadata(modrinth=modrinth, curseforge=curseforge)
        matched = tuple(p for p in capabilities.launcher_metadata_providers if platforms.page_url_for(p))
        entries.append(BulkLauncherMetadataEntry(
            mod_name=target.mod_name,
            friendly_name=target.friendly_name,
            status=BulkLauncherMetadataStatus.EXACT if matched else BulkLauncherMetadataStatus.UNMATCHED,
            mod_pages=_missing_project_pages(known, platforms, matched),
            platforms=platforms,
            suggested_mod_type=suggestion,
            matched_providers=matched,
        ))
    return BulkLauncherMetadataDiscovery(
        entries=tuple(entries),
        provider_errors=tuple(sorted(provider_errors, key=lambda error: error.provider.value)),
    )


async def discover_mod_pages(
    *,
    scope: str,
    existing_mod_pages: tuple[ModPageLink, ...],
    local_path: Path,
    local_filename: str | None = None,
    friendly_name: str,
    detected_version: str | None = None,
    game_version: str | None = None,
    loader: str | None = None,
    providers: tuple[Provider, ...] | None = None,
    identity: _LocalFileIdentity | None = None,
    http: httpx2.AsyncClient | None = None,
) -> ModPageDiscovery:
    capabilities = mod_capabilities_for_scope(scope)
    selected_providers = _selected_launcher_metadata_providers(
        scope=scope,
        supported=capabilities.launcher_metadata_providers,
        requested=providers,
    )
    existing_providers = known_mod_page_providers(existing_mod_pages)
    unresolved_providers = tuple(
        provider
        for provider in selected_providers
        if MOD_PAGE_PROVIDER_BY_LAUNCHER.get(provider) not in existing_providers
    )
    if not unresolved_providers:
        raise ValueError("Mod Pages already contains all supported project providers.")

    local = identity or await run_blocking(
        _local_file_identity,
        local_path,
        logical_filename=local_filename,
        fingerprint=Provider.CURSEFORGE in unresolved_providers and has_curseforge_api_key(),
    )
    search_terms = _project_search_terms(
        friendly_name=friendly_name,
        local_filename=local.filename,
        detected_version=detected_version,
        game_version=game_version,
        loader=loader,
    )
    if not search_terms:
        raise ValueError("No usable local mod name was found for project search.")

    async def discover_provider(provider: Provider) -> ModPageProviderCandidates:
        try:
            match provider:
                case Provider.MODRINTH:
                    exact = await _modrinth_exact_project_candidate(local, http=client)
                    candidates = (
                        (exact,)
                        if exact is not None
                        else await _search_modrinth_projects(
                            search_terms=search_terms,
                            game_version=game_version,
                            loader=loader,
                            http=client,
                        )
                    )
                case Provider.CURSEFORGE:
                    api_key = _curseforge_api_key()
                    if api_key is None:
                        raise ValueError("CURSEFORGE_API_KEY is required to find CurseForge projects.")
                    exact_candidates = await _curseforge_exact_project_candidates(
                        local,
                        http=client,
                        api_key=api_key,
                    )
                    candidates = (
                        exact_candidates
                        if exact_candidates
                        else await _search_curseforge_projects(
                            search_terms=search_terms,
                            game_version=game_version,
                            loader=loader,
                            http=client,
                            api_key=api_key,
                        )
                    )
                case _:
                    raise ValueError(f"Unsupported mod page provider: {provider.value}")
        except PROVIDER_ERRORS as xcp:
            return ModPageProviderCandidates(provider=provider, error=provider_message(xcp))
        return ModPageProviderCandidates(provider=provider, candidates=candidates)

    async with provider_session(http) as client, asyncio.TaskGroup() as requests:
        results = [requests.create_task(discover_provider(provider)) for provider in unresolved_providers]
    return ModPageDiscovery(providers=tuple(task.result() for task in results))


async def discover_launcher_metadata(
    *,
    scope: str,
    mod_pages: tuple[ModPageLink, ...],
    existing_urls: LauncherProviderUrls,
    local_path: Path,
    local_filename: str | None = None,
    game_version: str | None = None,
    loader: str | None = None,
    providers: tuple[Provider, ...] | None = None,
    identity: _LocalFileIdentity | None = None,
    http: httpx2.AsyncClient | None = None,
    versions: _VersionCache | None = None,
) -> LauncherMetadataDiscovery:
    capabilities = mod_capabilities_for_scope(scope)
    selected_providers = _selected_launcher_metadata_providers(
        scope=scope,
        supported=capabilities.launcher_metadata_providers,
        requested=providers,
    )
    supported = frozenset(selected_providers)
    excluded = frozenset(provider for provider in supported if existing_urls.has_provider(provider))
    page_collection = _collect_launcher_project_pages(
        mod_pages,
        supported=supported,
        excluded=excluded,
    )
    if not page_collection.project_pages:
        if page_collection.errors:
            return LauncherMetadataDiscovery(
                providers=tuple(
                    page_collection.errors[provider]
                    for provider in selected_providers
                    if provider in page_collection.errors
                )
            )
        raise ValueError(
            "No unresolved Modrinth or CurseForge project pages were found in Mod Pages."
        )

    local = identity or await run_blocking(
        _local_file_identity,
        local_path,
        logical_filename=local_filename,
    )

    async def discover_provider(
        provider: Provider,
        project_page_url: str,
    ) -> LauncherMetadataProviderCandidates:
        try:
            match provider:
                case Provider.MODRINTH:
                    candidates = await _discover_modrinth_candidates(
                        project_page_url,
                        local=local,
                        game_version=game_version,
                        loader=loader,
                        versions=versions,
                        http=client,
                    )
                case Provider.CURSEFORGE:
                    candidates = await _discover_curseforge_candidates(
                        project_page_url,
                        local=local,
                        game_version=game_version,
                        loader=loader,
                        http=client,
                    )
                case _:
                    raise ValueError(f"Unsupported launcher metadata provider: {provider.value}")
            candidates = _candidates_for_explicit_file_page(
                candidates,
                provider=provider,
                explicit_reference=page_collection.file_references.get(provider),
            )
        except PROVIDER_ERRORS as xcp:
            return LauncherMetadataProviderCandidates(
                provider=provider,
                project_page_url=project_page_url,
                error=provider_message(xcp),
            )
        return LauncherMetadataProviderCandidates(
            provider=provider,
            project_page_url=project_page_url,
            candidates=candidates,
        )

    async with provider_session(http) as client, asyncio.TaskGroup() as requests:
        provider_results = {
            provider: requests.create_task(discover_provider(provider, project_page_url))
            for provider, project_page_url in page_collection.project_pages.items()
        }
    results = page_collection.errors | {provider: task.result() for provider, task in provider_results.items()}
    return LauncherMetadataDiscovery(providers=tuple(results[p] for p in selected_providers if p in results))


async def resolve_launcher_metadata(
    *,
    scope: str,
    urls: LauncherProviderUrls,
    local_filename: str,
    local_path: Path | None = None,
    providers: tuple[Provider, ...] | None = None,
    identity: _LocalFileIdentity | None = None,
    http: httpx2.AsyncClient | None = None,
    versions: _VersionCache | None = None,
) -> LauncherMetadataResolution:
    capabilities = mod_capabilities_for_scope(scope)
    selected_providers = _selected_launcher_metadata_providers(
        scope=scope,
        supported=capabilities.launcher_metadata_providers,
        requested=providers,
    )
    supplied = urls.providers
    unsupported = supplied.difference(capabilities.launcher_metadata_providers)
    if unsupported:
        names = ", ".join(launcher_provider_label(provider) for provider in unsupported)
        raise ValueError(f"{scope} does not support launcher metadata from: {names}.")
    supplied_providers = supplied.intersection(selected_providers)
    if providers is not None and not supplied_providers:
        names = ", ".join(launcher_provider_label(provider) for provider in selected_providers)
        raise ValueError(f"No launcher metadata source was supplied for: {names}.")
    if not supplied_providers:
        return LauncherMetadataResolution()

    if identity is None and local_path is not None and Provider.MODRINTH in supplied_providers:
        identity = await run_blocking(_local_file_identity, local_path, logical_filename=local_filename)

    provider_errors: list[LauncherMetadataProviderError] = []
    modrinth_task = curseforge_task = None
    async with provider_session(http) as client, asyncio.TaskGroup() as requests:
        if Provider.MODRINTH in supplied_providers:
            assert urls.modrinth is not None
            modrinth_task = requests.create_task(_lookup_provider(
                Provider.MODRINTH, provider_errors, _resolve_modrinth,
                urls.modrinth,
                local_filename=local_filename,
                local_sha1=identity.sha1 if identity else None,
                versions=versions,
                http=client,
            ))
        if Provider.CURSEFORGE in supplied_providers:
            curseforge_task = requests.create_task(_lookup_provider(
                Provider.CURSEFORGE, provider_errors, _resolve_curseforge_source, urls, http=client,
            ))

    match = modrinth_task.result() if modrinth_task else None
    modrinth, suggested_mod_type = match or (None, None)
    curseforge = curseforge_task.result() if curseforge_task else None
    provider_errors.sort(key=lambda error: error.provider.value)
    for error in provider_errors:
        log.warning("%s launcher metadata lookup failed: %s", launcher_provider_label(error.provider), error.message)
    return LauncherMetadataResolution(
        platforms=ModPlatformMetadata(modrinth=modrinth, curseforge=curseforge),
        suggested_mod_type=suggested_mod_type,
        suggestion_provider=Provider.MODRINTH if suggested_mod_type is not None else None,
        provider_errors=tuple(provider_errors),
    )


async def preview_launcher_metadata(
    *,
    scope: str,
    target: LauncherMetadataTarget,
    lookup: LauncherLookup,
    detected_version: str | None,
    game_version: str | None,
    loader: str | None,
) -> tuple[LauncherPreview, ModPlatformMetadata]:
    """Run one non-mutating search, reusing a single local scan and provider session."""
    mode = lookup.mode
    selected = _selected_launcher_metadata_providers(
        scope=scope, supported=mod_capabilities_for_scope(scope).launcher_metadata_providers,
        requested=lookup.providers,
    )
    existing = target.existing_platforms
    current = existing.sources()
    providers = tuple(provider for provider in selected if provider not in lookup.clear)
    pages = target.existing_mod_pages if lookup.mod_pages is None else lookup.mod_pages
    available = has_curseforge_api_key()
    if mode is LauncherLookupMode.INSPECT:
        return LauncherPreview(
            current=current, proposed=current, mod_pages=pages, clear=(), curseforge_api_available=available,
        ), existing

    supplied = lookup.launcher_urls
    if mode is LauncherLookupMode.FETCH and not lookup.clear and not any(supplied.has_provider(p) for p in providers):
        supplied = current
        if not any(supplied.has_provider(p) for p in providers):
            raise ValueError("Provide a launcher file link or select saved metadata to refresh.")
    if mode is LauncherLookupMode.DETECT:
        pages += _missing_project_pages(
            known_mod_page_providers(pages), existing, tuple(p for p in providers if not supplied.has_provider(p)),
        )
    known = known_mod_page_providers(pages)
    find_pages = mode in (LauncherLookupMode.PAGES, LauncherLookupMode.DETECT)
    find_files = mode in (LauncherLookupMode.FILES, LauncherLookupMode.DETECT)
    errors: list[LauncherMetadataProviderError] = []
    missing: list[Provider] = []
    for provider in providers:
        if supplied.has_provider(provider) or (mode is LauncherLookupMode.DETECT and current.has_provider(provider)):
            continue
        has_page = MOD_PAGE_PROVIDER_BY_LAUNCHER[provider] in known
        if not (find_files if has_page else find_pages):
            continue
        if provider is Provider.CURSEFORGE and not available:
            errors.append(LauncherMetadataProviderError(
                provider=provider, message="A CurseForge API key is needed to search for projects and files.",
            ))
        else:
            missing.append(provider)
    search = tuple(p for p in missing if MOD_PAGE_PROVIDER_BY_LAUNCHER[p] not in known)
    scan = bool(missing) or (Provider.MODRINTH in providers and supplied.modrinth is not None)
    identity = None
    if scan:
        identity = await run_blocking(
            _local_file_identity, target.local_path, logical_filename=target.mod_name,
            fingerprint=Provider.CURSEFORGE in search,
        )

    projects: ModPageDiscovery | None = None
    files: LauncherMetadataDiscovery | None = None
    resolution = LauncherMetadataResolution()
    versions: _VersionCache = {}
    session = provider_session() if scan or any(supplied.has_provider(p) for p in providers) else nullcontext()
    async with session as client:
        if search:
            projects = await discover_mod_pages(
                scope=scope, existing_mod_pages=pages, local_path=target.local_path, identity=identity,
                friendly_name=target.friendly_name, detected_version=detected_version, game_version=game_version,
                loader=loader, providers=search, http=client,
            )
            for result in projects.providers:
                if result.error:
                    errors.append(LauncherMetadataProviderError(provider=result.provider, message=result.error))
                elif page := result.automatic_page:
                    pages += (page,)

            known = known_mod_page_providers(pages)
        targets = tuple(p for p in missing if MOD_PAGE_PROVIDER_BY_LAUNCHER[p] in known)
        if find_files and targets:
            files = await discover_launcher_metadata(
                scope=scope, mod_pages=pages, local_path=target.local_path, identity=identity,
                existing_urls=supplied, game_version=game_version, loader=loader, providers=targets, http=client, versions=versions,
            )
            automatic: dict[Provider, str] = {}
            for match in files.providers:
                if match.error:
                    errors.append(LauncherMetadataProviderError(provider=match.provider, message=match.error))
                elif url := match.automatic_url:
                    automatic[match.provider] = url
            supplied = LauncherProviderUrls(
                modrinth=supplied.modrinth or automatic.get(Provider.MODRINTH),
                curseforge=supplied.curseforge or automatic.get(Provider.CURSEFORGE),
                curseforge_reference=supplied.curseforge_reference,
            )
        resolve = tuple(p for p in providers if supplied.has_provider(p))
        if resolve:
            resolution = await resolve_launcher_metadata(
                scope=scope, urls=supplied, local_filename=target.mod_name, identity=identity,
                providers=resolve, http=client, versions=versions,
            )
            errors.extend(resolution.provider_errors)
            pages += _missing_project_pages(known, resolution.platforms, resolve)

    resolved = resolution.platforms
    saved = existing.curseforge
    proposed = resolved.curseforge
    if (
        saved and saved.verified and proposed and not proposed.verified
        and (saved.project_id, saved.file_id) == (proposed.project_id, proposed.file_id)
    ):
        errors.append(LauncherMetadataProviderError(
            provider=Provider.CURSEFORGE, message="A CurseForge API key is needed to refresh the verified file.",
        ))
        resolved = ModPlatformMetadata(modrinth=resolved.modrinth)
    merged = resolved.fill_missing(existing, clear=lookup.clear)
    return LauncherPreview(
        current=current, proposed=merged.sources(), clear=lookup.clear, mod_pages=pages,
        curseforge_api_available=available, pages=projects, files=files, provider_errors=tuple(errors),
        suggested_mod_type=resolution.suggested_mod_type, suggestion_provider=resolution.suggestion_provider,
    ), merged
