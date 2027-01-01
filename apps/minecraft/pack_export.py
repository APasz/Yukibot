from __future__ import annotations

import enum
import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from threading import Event

import httpx2

import config
from _async_utils import run_blocking_cancellable
from _file import has_linked_component
from _mod_ops import (
    ArchiveDataEntry,
    ArchiveEntry,
    ClientPackValidationError,
    ModArchiveEntry,
    WritableArchiveEntry,
    compress_archive_entries,
    validate_archive_entries,
)
from apps._config import ClientPackKubeJsScript, ModSide
from apps._mod_models import KubeJsFolder
from apps._provider_http import HTTP_ERRORS, provider_message, provider_requests, provider_session

_NO_EXCLUDED_KUBEJS_SCRIPTS: frozenset[str] = frozenset()
_MODRINTH_PREFLIGHT_CONCURRENCY = 12


class PackPurpose(enum.StrEnum):
    CLIENT = "client"
    SERVER = "server"
    ADMIN = "admin"

    @classmethod
    def resolve(cls, purpose: PackPurpose | None, *, client_pack: bool, pack_format: PackFormat) -> PackPurpose | None:
        if purpose is not None:
            return purpose
        return cls.CLIENT if client_pack or pack_format is not PackFormat.GENERIC_ZIP else None


class PackFormat(enum.StrEnum):
    GENERIC_ZIP = "generic_zip"
    MODRINTH = "mrpack"
    CURSEFORGE = "curseforge"

    @property
    def suffix(self) -> str:
        return ".mrpack" if self is PackFormat.MODRINTH else ".zip"

    def allows_empty_selection(self, purpose: PackPurpose | None) -> bool:
        """A launcher manifest still installs the selected game and loader without any mods."""
        return purpose is PackPurpose.CLIENT and self is not PackFormat.GENERIC_ZIP


class MinecraftPackExportError(ValueError):
    """The selected entries or Minecraft metadata cannot produce the requested format."""


@dataclass(frozen=True, slots=True)
class MinecraftPackSpec:
    purpose: PackPurpose
    format: PackFormat
    name: str
    version_id: str
    minecraft_version: str
    loader: str | None = None
    loader_version: str | None = None
    author: str = "Yukibot"
    summary: str | None = None

    def __post_init__(self) -> None:
        for field_name, value in (
            ("name", self.name),
            ("version_id", self.version_id),
            ("minecraft_version", self.minecraft_version),
            ("author", self.author),
        ):
            if not value.strip():
                raise MinecraftPackExportError(f"Minecraft pack {field_name} must not be empty")
        if self.format is not PackFormat.GENERIC_ZIP and self.loader not in {None, "vanilla"} and not self.loader_version:
            raise MinecraftPackExportError("Minecraft loader version is required for launcher pack exports")


def client_pack_kubejs_roots(instance_directory: Path) -> Iterator[Path]:
    """Use the same local directories for catalogue revisions and publication."""
    base = instance_directory / "kubejs"
    if has_linked_component(instance_directory, base) or not base.is_dir():
        return
    for folder in KubeJsFolder:
        root = base / folder
        if not has_linked_component(base, root) and root.is_dir():
            yield root


def _kubejs_files(directory: Path) -> Iterator[Path]:
    """Use directory entry metadata and keep links outside the client pack."""
    for path in directory.iterdir():
        if path.info.is_dir(follow_symlinks=False):
            if not path.is_junction():
                yield from _kubejs_files(path)
        elif path.info.is_file(follow_symlinks=False):
            yield path


def _kubejs_paths(instance_directory: Path) -> Iterator[str]:
    base = instance_directory / "kubejs"
    try:
        for root in client_pack_kubejs_roots(instance_directory):
            folder = KubeJsFolder(root.name)
            for path in _kubejs_files(root):
                if folder.is_example(path.name):
                    continue
                relative = path.relative_to(base).as_posix()
                if "\\" in relative or relative != relative.strip():
                    raise ClientPackValidationError(f"Ambiguous KubeJS file path: {relative!r}")
                yield relative
    except OSError as error:
        raise ClientPackValidationError(f"Cannot read KubeJS files: {error}") from error


def updated_kubejs_exclusions(
    instance_directory: Path, files: tuple[ClientPackKubeJsScript, ...], previous: tuple[str, ...],
) -> tuple[str, ...]:
    """Only change exclusions for files the administrator reviewed."""
    discovered = set(_kubejs_paths(instance_directory))
    if discovered != {file.relative_path for file in files}:
        raise ClientPackValidationError("KubeJS files changed. Reload the client pack and try again.")
    excluded = [path for path in previous if path not in discovered]
    excluded.extend(file.relative_path for file in files if not file.included)
    return tuple(sorted(excluded, key=str.casefold))


def discover_client_pack_kubejs_scripts(
    instance_directory: Path,
    *,
    excluded_paths: frozenset[str] = _NO_EXCLUDED_KUBEJS_SCRIPTS,
) -> tuple[ClientPackKubeJsScript, ...]:
    return tuple(
        ClientPackKubeJsScript(relative_path=path, included=path not in excluded_paths)
        for path in sorted(_kubejs_paths(instance_directory), key=str.casefold)
    )


def client_pack_kubejs_entries(
    instance_directory: Path,
    *,
    excluded_paths: frozenset[str],
) -> tuple[ArchiveEntry, ...]:
    source = instance_directory / "kubejs"
    destination = PurePosixPath("overrides/kubejs")
    return tuple(
        ArchiveEntry(source_path=source / path, archive_path=destination / path)
        for path in sorted(_kubejs_paths(instance_directory), key=str.casefold) if path not in excluded_paths
    )


def _json_entry(archive_path: str, payload: dict[str, object]) -> ArchiveDataEntry:
    content = json.dumps(payload, ensure_ascii=False, indent=4).encode(config.STR_ENCODE) + b"\n"
    return ArchiveDataEntry(archive_path=PurePosixPath(archive_path), content=content)


def _mod_destination(entry: ModArchiveEntry) -> PurePosixPath:
    return PurePosixPath("mods") / entry.archive_path


def _bundled_mod_entry(entry: ModArchiveEntry, *, override_root: str = "overrides") -> ArchiveEntry:
    return ArchiveEntry(
        source_path=entry.source_path,
        archive_path=PurePosixPath(override_root) / _mod_destination(entry),
        path_rewrites=entry.path_rewrites,
    )


def _validate_purpose(entries: tuple[WritableArchiveEntry, ...], purpose: PackPurpose) -> None:
    if purpose is not PackPurpose.SERVER:
        return
    excluded_mods = tuple(
        entry.mod_name
        for entry in entries
        if isinstance(entry, ModArchiveEntry)
        and entry.mod_type.side is ModSide.CLIENT
    )
    if excluded_mods:
        names = ", ".join(excluded_mods)
        raise MinecraftPackExportError(f"Server packs cannot contain client-only mods: {names}")


def _modrinth_dependencies(spec: MinecraftPackSpec) -> dict[str, str]:
    dependencies = {"minecraft": spec.minecraft_version}
    loader = spec.loader
    if loader is None or loader == "vanilla":
        return dependencies
    loader_keys = {
        "forge": "forge",
        "neoforge": "neoforge",
        "fabric": "fabric-loader",
        "legacy_fabric": "fabric-loader",
        "quilt": "quilt-loader",
    }
    try:
        dependency_key = loader_keys[loader]
    except KeyError as xcp:
        raise MinecraftPackExportError(f"Unsupported Modrinth loader: {spec.loader}") from xcp
    assert spec.loader_version is not None
    dependencies[dependency_key] = spec.loader_version
    return dependencies


def _modrinth_env(entry: ModArchiveEntry, purpose: PackPurpose) -> dict[str, str]:
    match entry.mod_type.side:
        case ModSide.CLIENT:
            return {"client": "required", "server": "unsupported"}
        case ModSide.SERVER:
            if purpose is PackPurpose.CLIENT:
                return {"client": "required", "server": "required"}
            return {"client": "unsupported", "server": "required"}
        case ModSide.BOTH:
            return {"client": "required", "server": "required"}


async def _modrinth_entries(
    entries: tuple[WritableArchiveEntry, ...], spec: MinecraftPackSpec, *, http: httpx2.AsyncClient | None,
) -> tuple[WritableArchiveEntry, ...]:
    manifest_files: list[dict[str, object]] = []
    archive_entries: list[WritableArchiveEntry] = []
    downloads: dict[str, str] = {}
    bundled_override_root = "server-overrides" if spec.purpose is PackPurpose.SERVER else "overrides"
    for entry in entries:
        if not isinstance(entry, ModArchiveEntry):
            archive_entries.append(entry)
            continue
        if entry.platforms.modrinth is None:
            archive_entries.append(_bundled_mod_entry(entry, override_root=bundled_override_root))
            continue
        metadata = entry.platforms.modrinth
        missing_fields = tuple(
            field_name
            for field_name, value in (
                ("filename", metadata.filename),
                ("sha1", metadata.sha1),
                ("sha512", metadata.sha512),
                ("size", metadata.size),
            )
            if value is None
        )
        if missing_fields:
            fields = ", ".join(missing_fields)
            raise MinecraftPackExportError(
                f"Modrinth metadata for {entry.mod_name} is missing {fields}; resolve its provider metadata again"
            )
        assert metadata.filename is not None
        assert metadata.sha1 is not None
        assert metadata.sha512 is not None
        assert metadata.size is not None
        downloads.setdefault(metadata.download_url, entry.mod_name)
        manifest_files.append(
            {
                "path": (PurePosixPath("mods") / metadata.filename).as_posix(),
                "hashes": {"sha1": metadata.sha1, "sha512": metadata.sha512},
                "env": _modrinth_env(entry, spec.purpose),
                "downloads": [metadata.download_url],
                "fileSize": metadata.size,
            }
        )
    if downloads:
        async with provider_session(http) as client:
            await _preflight_modrinth_downloads(downloads, http=client)
    manifest: dict[str, object] = {
        "formatVersion": 1,
        "game": "minecraft",
        "versionId": spec.version_id,
        "name": spec.name,
        "files": manifest_files,
        "dependencies": _modrinth_dependencies(spec),
    }
    if spec.summary:
        manifest["summary"] = spec.summary
    return (_json_entry("modrinth.index.json", manifest), *archive_entries)


async def _preflight_remote_download(
    *,
    mod_name: str,
    download_url: str,
    http: httpx2.AsyncClient,
) -> None:
    try:
        async with http.stream(
            "GET",
            download_url,
            headers={"range": "bytes=0-0"},
            follow_redirects=True,
        ) as response:
            response.raise_for_status()
    except HTTP_ERRORS as xcp:
        raise MinecraftPackExportError(
            f"Remote download for {mod_name} is not reachable. {provider_message(xcp)}"
        ) from None


async def _preflight_modrinth_downloads(
    downloads: Mapping[str, str],
    *,
    http: httpx2.AsyncClient,
) -> None:
    """Bound both task count and active connections for large packs."""
    pending = iter(downloads.items())

    async def worker() -> None:
        for url, name in pending:
            await _preflight_remote_download(mod_name=name, download_url=url, http=http)

    async with provider_requests() as requests:
        count = min(_MODRINTH_PREFLIGHT_CONCURRENCY, len(downloads))
        workers = [requests.create_task(worker()) for _ in range(count)]
    # A TaskGroup can exit normally when an individual request was cancelled.
    for task in workers:
        task.result()


def _curseforge_loader_id(spec: MinecraftPackSpec) -> str | None:
    loader = spec.loader
    if loader is None or loader == "vanilla":
        return None
    loader_names = {
        "forge": "forge",
        "neoforge": "neoforge",
        "fabric": "fabric",
        "legacy_fabric": "fabric",
        "quilt": "quilt",
    }
    try:
        loader_name = loader_names[loader]
    except KeyError as xcp:
        raise MinecraftPackExportError(f"Unsupported CurseForge loader: {spec.loader}") from xcp
    assert spec.loader_version is not None
    return f"{loader_name}-{spec.loader_version}"


def _curseforge_entries(
    entries: tuple[WritableArchiveEntry, ...], spec: MinecraftPackSpec, *, preflight: bool,
) -> tuple[WritableArchiveEntry, ...]:
    manifest_files: list[dict[str, object]] = []
    archive_entries: list[WritableArchiveEntry] = []
    seen_projects: dict[int, str | None] = {}
    unsupported_mods: list[str] = []
    for entry in entries:
        if not isinstance(entry, ModArchiveEntry):
            archive_entries.append(entry)
            continue
        metadata = entry.platforms.curseforge
        if metadata is None:
            if entry.bundle_eligible:
                archive_entries.append(_bundled_mod_entry(entry))
            else:
                unsupported_mods.append(entry.mod_name)
            continue
        if metadata.project_id in seen_projects:
            # Publication checks every alternative, but a download can contain only one per group.
            if preflight and entry.choice_group is not None and entry.choice_group == seen_projects[metadata.project_id]:
                continue
            raise MinecraftPackExportError(
                f"CurseForge project {metadata.project_id} is referenced more than once"
            )
        seen_projects[metadata.project_id] = entry.choice_group
        manifest_files.append(
            {
                "projectID": metadata.project_id,
                "fileID": metadata.file_id,
                "required": True,
            }
        )
    if unsupported_mods:
        names = ", ".join(sorted(unsupported_mods, key=str.casefold))
        raise MinecraftPackExportError(
            "CurseForge Launcher export cannot include non-downloadable local mods without metadata: "
            f"{names}"
        )
    loader_id = _curseforge_loader_id(spec)
    mod_loaders: list[dict[str, object]] = []
    if loader_id is not None:
        mod_loaders.append({"id": loader_id, "primary": True})
    manifest: dict[str, object] = {
        "minecraft": {
            "version": spec.minecraft_version,
            "modLoaders": mod_loaders,
        },
        "manifestType": "minecraftModpack",
        "manifestVersion": 1,
        "name": spec.name,
        "version": spec.version_id,
        "author": spec.author,
        "files": manifest_files,
        "overrides": "overrides",
    }
    if spec.summary:
        manifest["description"] = spec.summary
    return (_json_entry("manifest.json", manifest), *archive_entries)


async def _prepare_minecraft_pack_entries(
    entries: tuple[WritableArchiveEntry, ...],
    spec: MinecraftPackSpec,
    *,
    http: httpx2.AsyncClient | None = None,
    preflight: bool = False,
) -> tuple[WritableArchiveEntry, ...]:
    if not entries and not spec.format.allows_empty_selection(spec.purpose):
        raise MinecraftPackExportError("Minecraft pack requires at least one entry")
    _validate_purpose(entries, spec.purpose)
    export_entries: tuple[WritableArchiveEntry, ...]
    match spec.format:
        case PackFormat.GENERIC_ZIP:
            export_entries = entries
        case PackFormat.MODRINTH:
            export_entries = await _modrinth_entries(entries, spec, http=http)
        case PackFormat.CURSEFORGE:
            export_entries = _curseforge_entries(entries, spec, preflight=preflight)
    return export_entries


async def preflight_minecraft_pack(
    entries: tuple[WritableArchiveEntry, ...],
    spec: MinecraftPackSpec,
    *,
    http: httpx2.AsyncClient | None = None,
) -> None:
    """Validate a launcher export without building a throwaway archive."""
    export_entries = await _prepare_minecraft_pack_entries(entries, spec, http=http, preflight=True)
    cancelled = Event()
    try:
        await run_blocking_cancellable(cancelled, validate_archive_entries, export_entries, cancelled=cancelled)
    except OSError as xcp:
        raise MinecraftPackExportError(f"Minecraft pack source could not be read: {xcp}") from xcp


async def export_minecraft_pack(
    entries: tuple[WritableArchiveEntry, ...],
    spec: MinecraftPackSpec,
    archive_name: str,
    *,
    http: httpx2.AsyncClient | None = None,
    unique_output: bool = False,
) -> Path:
    export_entries = await _prepare_minecraft_pack_entries(entries, spec, http=http)
    return await compress_archive_entries(
        export_entries,
        archive_name,
        default_suffix=spec.format.suffix,
        unique_output=unique_output,
    )
