import asyncio
import hashlib
import json
import logging
import re
from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from copy import copy
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from threading import Event
from typing import Protocol
from uuid import uuid4
from weakref import ref

from modmux import parse_url
from modmux.models import Provider

import config
from _async_utils import run_blocking, run_blocking_cancellable, run_blocking_owned
from _errors import is_subclass, require_type
from _file import File_Utils, MOD_UPLOAD_STAGING_PREFIX, artifact_state, atomic_write_bytes
from apps._config import (
    App_Config,
    ClientPackConfig,
    ClientPackPolicy,
    Mod_Config,
    ModClassificationOverride,
    ModDownloadBlockReason,
    ModMetadataOverrides,
    ModPageLink,
    ModPlacement,
    ModType,
    is_client_pack_candidate,
)
from apps._launcher_models import (
    BulkLauncherMetadataEntry,
    BulkLauncherMetadataStatus,
    ModPlatformMetadata,
)
from apps._mod_metadata import ModIdentity, ModIdentityKind, ScopeModMetadataStore, SharedModMetadata

log = logging.getLogger(__name__)
_MOD_SEPARATOR_RE = re.compile(r"[_\-\s]+")
_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def _split_camel_words(raw: str) -> tuple[str, ...]:
    return tuple(part for part in _CAMEL_BOUNDARY_RE.split(raw) if part)


def humanise_mod_identifier(raw: str, *, split_single_camel: bool) -> str:
    pieces: list[str] = []
    for chunk in _MOD_SEPARATOR_RE.split(raw.strip()):
        if not chunk:
            continue
        camel_parts = _split_camel_words(chunk)
        if len(camel_parts) > 1 and (split_single_camel or len(camel_parts) > 2):
            pieces.extend(camel_parts)
            continue
        pieces.append(chunk)

    rendered: list[str] = []
    for piece in pieces:
        if piece.isupper():
            rendered.append(piece)
        elif piece.islower():
            rendered.append(piece.title())
        else:
            rendered.append(piece)
    return " ".join(rendered)


@dataclass(frozen=True, slots=True)
class LauncherUpdate:
    match: BulkLauncherMetadataEntry
    installation: tuple[str, str]
    apply_type: bool = False


class ModUploadRollbackError(RuntimeError):
    """A failed upload still has files or metadata requiring manual recovery."""


class _ModApp(Protocol):
    def check_running(self) -> bool: ...


class RunningModClassificationError(ValueError):
    def __init__(self, app_name: str):
        super().__init__(f"Stop {app_name} before changing shared mod classification or placement.")


def _restore_file(path: Path, original: bytes | None) -> None:
    if original is None:
        path.unlink(missing_ok=True)
    elif not path.exists() or path.read_bytes() != original:
        atomic_write_bytes(path, original)


class Mod(ABC):
    # Adapter-owned files changed by installation hooks, relative to the mods directory.
    installation_files: tuple[str, ...] = ()

    def __init__(self, cfg: Mod_Config, nice_name: str | None = None):
        self.cfg = cfg
        self._default_friendly = nice_name
        self._inspect_only = False
        self.name = cfg.name
        "Name of mod"
        self.friendly = cfg.metadata_overrides.friendly_name or nice_name or cfg.name
        self.directory = cfg.directory
        "Directory of app's mods folder"
        if cfg.classification_override is None:
            if cfg.mod_type is ModType.REGULAR:
                cfg.mod_type = self.default_mod_type()
            if cfg.download_block_reason is None:
                cfg.download_block_reason = self.default_download_block_reason()
        if cfg.classification_override is not None:
            if cfg.classification_override.download_block_reason is ModDownloadBlockReason.SERVER_ONLY:
                cfg.classification_override = cfg.classification_override.model_copy(
                    update={"download_block_reason": None}
                )
        elif cfg.download_block_reason is ModDownloadBlockReason.SERVER_ONLY:
            cfg.download_block_reason = None
        cfg.client_pack.apply_default_inclusion(self.mod_type)

    @property
    def enabled_path(self) -> Path:
        return self.directory / self.name

    @staticmethod
    def _append_marker(pointer: Path, marker: str) -> Path:
        return pointer.with_name(f"{pointer.name}.{marker}")

    @property
    def disabled_path(self) -> Path:
        return self._append_marker(self.enabled_path, "disabled")

    @property
    def legacy_disabled_path(self) -> Path:
        return self.enabled_path.with_suffix(".disabled")

    @property
    def client_path(self) -> Path:
        if self.cfg.client_path is not None:
            return self.cfg.client_path
        return self._append_marker(self.enabled_path, "client")

    @property
    def storage_path(self) -> Path:
        return self.placement_path

    def installation_state(self) -> tuple[str, str]:
        """The installation ID and current artifact revision, including in-place changes."""
        return self.cfg.installation_id.hex, artifact_state(self.storage_path)[1]

    @property
    def placement_path(self) -> Path:
        return self.path_for_placement(self.cfg.placement)

    def path_for_placement(self, placement: ModPlacement) -> Path:
        match placement:
            case ModPlacement.SERVER_ENABLED:
                return self.enabled_path
            case ModPlacement.SERVER_DISABLED:
                return self.disabled_path
            case ModPlacement.CLIENT_ONLY:
                return self.client_path

    @property
    def path(self) -> Path:
        return self.storage_path

    @classmethod
    def iter_candidates(cls, folder: Path) -> tuple[Path, ...]:
        return tuple(sorted(folder.iterdir(), key=lambda pointer: pointer.name.casefold()))

    @staticmethod
    def name_from_upload(src: Path) -> str:
        """Return the installed mod name for an uploaded source."""
        return src.name

    @classmethod
    def config_from_candidate(
        cls,
        candidate: Path,
        modcf_cls: type[Mod_Config],
        *,
        folder: Path,
    ) -> Mod_Config | None:
        if candidate.name.endswith(".disabled"):
            return modcf_cls(
                name=candidate.name.removesuffix(".disabled"),
                directory=folder,
                placement=ModPlacement.SERVER_DISABLED,
            )
        if candidate.name.endswith(".client"):
            return modcf_cls(
                name=candidate.name.removesuffix(".client"),
                directory=folder,
                placement=ModPlacement.CLIENT_ONLY,
            )
        return modcf_cls(name=candidate.name, directory=folder)

    @property
    def downloadable(self) -> bool:
        return self.download_block_reason in {None, ModDownloadBlockReason.SERVER_ONLY}

    @property
    def server_loadable(self) -> bool:
        return self.cfg.placement.server_loadable

    @property
    def client_pack_eligible(self) -> bool:
        return self.client_pack_candidate and self.downloadable

    @property
    def client_pack_candidate(self) -> bool:
        placement_allows_client_pack = is_client_pack_candidate(self.cfg.placement, self.mod_type.side)
        return placement_allows_client_pack and self.cfg.client_pack.included_in_client

    @property
    def logical_archive_name(self) -> str:
        return self.name

    def download_archive_path_rewrites(self) -> tuple[tuple[PurePosixPath, PurePosixPath], ...]:
        return ()

    @property
    def mod_type(self) -> ModType:
        if self.cfg.classification_override is not None:
            return self.cfg.classification_override.mod_type
        return self.cfg.mod_type

    @property
    def download_block_reason(self) -> ModDownloadBlockReason | None:
        if self.cfg.classification_override is not None:
            return self.cfg.classification_override.download_block_reason
        return self.cfg.download_block_reason

    @property
    def version(self) -> str | None:
        return self.cfg.metadata_overrides.version or self.cfg.version

    @property
    def origin(self) -> str:
        return self.cfg.metadata_overrides.origin or self.cfg.origin

    @property
    def description(self) -> str | None:
        return self.cfg.metadata_overrides.description or self.cfg.platforms.description or self.detect_description()

    @property
    def added(self) -> datetime:
        return self.cfg.metadata_overrides.added or self.cfg.added

    @property
    def is_coremod_type(self) -> bool:
        return self.mod_type is ModType.COREMOD

    @property
    def is_builtin(self) -> bool:
        return self.mod_type is ModType.BUILTIN

    @property
    def is_server_only(self) -> bool:
        return self.mod_type is ModType.SERVER

    @property
    def is_client(self) -> bool:
        return self.mod_type is ModType.CLIENT

    @property
    def is_protected(self) -> bool:
        return self.mod_type.is_protected

    @property
    def counts_as_coremod(self) -> bool:
        return self.is_protected

    @property
    def file_mutation_error(self) -> str | None:
        """Explain why mod files are app-managed, or allow ordinary file management."""
        return None

    def require_file_mutation(self) -> None:
        if (error := self.file_mutation_error) is not None:
            raise ValueError(error)

    @property
    def download_block_label(self) -> str | None:
        if self.downloadable:
            return None
        assert self.download_block_reason is not None
        return self.download_block_reason.label

    def default_mod_type(self) -> ModType:
        return ModType.REGULAR

    def default_download_block_reason(self) -> ModDownloadBlockReason | None:
        if self.is_builtin:
            return ModDownloadBlockReason.BUILTIN
        return None

    def exists(self) -> bool:
        return self.storage_path.exists()

    def has_legacy_disabled_file(self) -> bool:
        return (
            self.cfg.placement is ModPlacement.SERVER_DISABLED
            and self.legacy_disabled_path != self.disabled_path
            and self.legacy_disabled_path.exists()
        )

    def _migrate_legacy_disabled_file(self) -> None:
        if not self.has_legacy_disabled_file():
            return
        legacy_path = self.legacy_disabled_path
        conflicting_paths = tuple(
            pointer
            for pointer in (self.enabled_path, self.disabled_path, self.client_path)
            if pointer.exists()
        )
        if conflicting_paths:
            raise RuntimeError(
                f"Legacy disabled mod conflicts with canonical placement: {legacy_path}; "
                f"existing: {', '.join(str(pointer) for pointer in conflicting_paths)}"
            )
        File_Utils.move(legacy_path, self.disabled_path, overwrite=False)
        log.info("Migrated legacy disabled mod path: %s -> %s", legacy_path, self.disabled_path)

    def sync_enabled_state(self) -> None:
        if not self._inspect_only:
            self._migrate_legacy_disabled_file()
        existing_placements = tuple(
            placement
            for placement, pointer in (
                (ModPlacement.SERVER_ENABLED, self.enabled_path),
                (ModPlacement.SERVER_DISABLED, self.disabled_path),
                (ModPlacement.CLIENT_ONLY, self.client_path),
            )
            if pointer.exists()
        )
        if len(existing_placements) > 1:
            raise RuntimeError(f"Mod has files in multiple placements: {self.name}")
        if existing_placements:
            self.cfg.set_placement(existing_placements[0])
        else:
            self.cfg.set_placement(self.cfg.placement)

    def sync_classification_placement(self) -> None:
        desired_placement = (
            ModPlacement.CLIENT_ONLY
            if self.mod_type is ModType.CLIENT
            else (
                ModPlacement.SERVER_ENABLED
                if self.cfg.placement is ModPlacement.CLIENT_ONLY
                else self.cfg.placement
            )
        )
        if desired_placement is self.cfg.placement:
            return

        source_path = self.placement_path
        if not source_path.exists():
            return
        self.move_to_placement(desired_placement)

    def move_to_placement(self, placement: ModPlacement) -> None:
        self.require_file_mutation()
        if placement is self.cfg.placement:
            return
        source_path = self.placement_path
        if not source_path.exists():
            raise FileNotFoundError(f"Cannot move missing mod representation: {source_path}")
        target_path = self.path_for_placement(placement)
        if target_path.exists():
            raise FileExistsError(
                f"Cannot move mod to {placement.label}: target already exists: {target_path}"
            )
        target_path.parent.mkdir(parents=True, exist_ok=True)
        File_Utils.move(source_path, target_path, overwrite=False)
        self.cfg.set_placement(placement)
        log.info(
            "Moved mod for %s classification: %s -> %s",
            self.mod_type.label,
            source_path,
            target_path,
        )

    def detect_version(self) -> str | None:
        return None

    def detect_friendly(self) -> str | None:
        return None

    def detect_description(self) -> str | None:
        return None

    def native_metadata_id(self) -> str | None:
        return None

    def metadata_fallback_id(self) -> str:
        stem = Path(self.name).stem
        version = self.version
        if version is not None and stem.casefold().endswith(version.casefold()):
            stem = stem[: -len(version)].rstrip("-_. ")
        return stem.casefold()

    def metadata_identities(self, *, scope: str) -> tuple[ModIdentity, ...]:
        identities: list[ModIdentity] = []
        if self.cfg.platforms.modrinth is not None:
            identities.append(
                ModIdentity(
                    kind=ModIdentityKind.PROVIDER,
                    namespace=Provider.MODRINTH.value,
                    value=self.cfg.platforms.modrinth.project_id,
                )
            )
        if self.cfg.platforms.curseforge is not None:
            identities.append(
                ModIdentity(
                    kind=ModIdentityKind.PROVIDER,
                    namespace=Provider.CURSEFORGE.value,
                    value=str(self.cfg.platforms.curseforge.project_id),
                )
            )
        for page in self.cfg.mod_pages:
            provider_id = parse_url(page.url)
            if provider_id is None:
                continue
            identities.append(
                ModIdentity(
                    kind=ModIdentityKind.PROVIDER,
                    namespace=provider_id.provider.value,
                    value=provider_id.id,
                )
            )
        if native_id := self.native_metadata_id():
            identities.append(
                ModIdentity(
                    kind=ModIdentityKind.NATIVE,
                    namespace=scope,
                    value=native_id,
                )
            )
        identities.append(
            ModIdentity(
                kind=ModIdentityKind.FILENAME,
                namespace=scope,
                value=self.metadata_fallback_id(),
            )
        )
        unique: list[ModIdentity] = []
        known_keys: set[tuple[ModIdentityKind, str, str]] = set()
        for identity in identities:
            if identity.key in known_keys:
                continue
            unique.append(identity)
            known_keys.add(identity.key)
        return tuple(unique)

    def sync_placement(self) -> None:
        """Refresh placement from the adapter without reopening the mod archive."""
        self.sync_enabled_state()
        if not self._inspect_only:
            self.sync_classification_placement()
        if self.cfg.placement is not ModPlacement.CLIENT_ONLY:
            self.cfg.set_placement(
                ModPlacement.SERVER_ENABLED if self.cfg.enabled else ModPlacement.SERVER_DISABLED
            )

    def sync_metadata(self) -> None:
        self.sync_placement()
        self._read_metadata()
        detected_version = self.detect_version()
        if detected_version is not None or self.cfg.version is None:
            self.cfg.version = detected_version
        friendly = self.cfg.metadata_overrides.friendly_name or self._default_friendly or self.detect_friendly()
        self.friendly = friendly.strip() if friendly and friendly.strip() else self.name

    def _read_metadata(self) -> None:
        """Read adapter metadata once the installed file's placement is known."""

    @classmethod
    async def sync_external_metadata_batch(cls, mods: Iterable["Mod"]) -> None:
        """Enrich locally detected metadata from app-specific external providers."""
        del mods

    def is_coremod(self, silent: bool = False) -> bool:
        if not self.is_protected:
            return False
        if silent:
            return True
        raise RuntimeError("Coremod")

    async def _handle_drop(self, src: Path, atomic: bool = True):
        await run_blocking_owned(File_Utils.move, src, self.path, atomic)
        log.info(f"Copied mod; {self.name}: {self.path}")

    async def _handle_extr(
        self,
        src: Path,
        atomic: bool = True,
        *,
        validate_root: Callable[[Path], None] | None = None,
    ) -> None:
        await run_blocking_owned(File_Utils.extract, src, self.path.parent, atomic, validate_root=validate_root)
        log.info(f"Extracted mod; {self.name}: {self.path}")

    async def install_client(self, src: Path, atomic: bool = True) -> None:
        """Store a client upload without invoking server installation hooks."""
        self.require_file_mutation()
        await run_blocking_owned(File_Utils.move, src, self.storage_path, atomic)

    @abstractmethod
    async def install(self, src: Path, atomic: bool = True) -> None:
        raise NotImplementedError

    async def install_in_batch(self, src: Path, atomic: bool) -> None:
        """Install one server file, deferring shared settings to finish_installation."""
        await self.install(src, atomic)

    @classmethod
    def finish_installation(cls, mods: tuple["Mod", ...]) -> None:
        """Commit shared adapter settings after the batch passes identity checks."""
        del mods

    async def uninstall(self, override_coremod: bool = False) -> bool:
        self.require_file_mutation()
        if not override_coremod:
            self.is_coremod()
        return await run_blocking_owned(File_Utils.remove, self.path)

    async def _enable_file(self, override_coremod: bool = False) -> Path:
        self.require_file_mutation()
        if self.cfg.placement is ModPlacement.CLIENT_ONLY:
            raise ValueError(f"Client-only mod cannot be enabled on the server: {self.name}")
        if not override_coremod:
            self.is_coremod()
        target = self.enabled_path
        await run_blocking_owned(File_Utils.move, self.disabled_path, target)
        self.cfg.set_placement(ModPlacement.SERVER_ENABLED)
        return target

    async def enable(self, override_coremod: bool = False) -> bool:
        self.sync_enabled_state()
        if self.cfg.placement is ModPlacement.CLIENT_ONLY:
            raise ValueError(f"Client-only mod cannot be enabled on the server: {self.name}")
        if self.cfg.enabled:
            return True
        return bool(await self._enable_file(override_coremod))

    async def _disable_file(self, override_coremod: bool = False) -> Path:
        self.require_file_mutation()
        if self.cfg.placement is ModPlacement.CLIENT_ONLY:
            raise ValueError(f"Client-only mod cannot be disabled on the server: {self.name}")
        if not override_coremod:
            self.is_coremod()
        target = self.disabled_path
        await run_blocking_owned(File_Utils.move, self.enabled_path, target)
        self.cfg.set_placement(ModPlacement.SERVER_DISABLED)
        return target

    async def disable(self, override_coremod: bool = False) -> bool:
        self.sync_enabled_state()
        if self.cfg.placement is ModPlacement.CLIENT_ONLY:
            raise ValueError(f"Client-only mod cannot be disabled on the server: {self.name}")
        if not self.cfg.enabled:
            return True
        return bool(await self._disable_file(override_coremod))

    async def toggle(self, state: bool, override_coremod: bool = False) -> bool:
        if state:
            return await self.enable(override_coremod)
        else:
            return await self.disable(override_coremod)

    def __repr__(self):
        return f"<Mod: {self.name} @ {self.path} | {self.cfg.enabled}>"

    def __hash__(self) -> int:
        return hash(self.path)


def default_group_choice(group: str, choices: list[Mod]) -> Mod | None:
    """Validate the group. No default mod means None is selected by default."""
    if len(choices) < 2:
        raise ValueError(f"Client-pack choice group {group!r} requires at least two mods")
    allow_none = choices[0].cfg.client_pack.allow_none
    if any(mod.cfg.client_pack.allow_none != allow_none for mod in choices):
        raise ValueError(f"All mods in choice group {group!r} must use the same setting for None.")
    defaults = [mod for mod in choices if mod.cfg.client_pack.default_choice]
    if allow_none and not defaults:
        return None
    if len(defaults) != 1:
        raise ValueError(f"Client-pack choice group {group!r} requires exactly one default; found {len(defaults)}")
    return defaults[0]


class Mod_Manager:
    _pending_folders: tuple[Path, Path | None] | None = None
    _instances: dict[tuple[Path, Path | None], "Mod_Manager"] = {}

    def __new__(
        cls,
        app_cfg: App_Config,
        mod_cls: type[Mod] = Mod,
        modcf_cls: type[Mod_Config] = Mod_Config,
        db_path: Path | None = None,
    ) -> "Mod_Manager":
        del db_path
        if not is_subclass(mod_cls, Mod):
            raise ValueError("mod_cls must be Mod or a subclass of Mod.")
        if not is_subclass(modcf_cls, Mod_Config):
            raise ValueError("modcf_cls must be Mod_Config or a subclass of Mod_Config.")
        if app_cfg.mods_dir is None:
            raise KeyError("App mod_dir not set")
        folder = app_cfg.mods_dir.resolve()
        client_folder = app_cfg.client_mods_dir.resolve() if app_cfg.client_mods_dir is not None else None
        key = (folder, client_folder)
        if (existing := cls._instances.get(key)) is not None:
            return existing

        if not folder.is_dir():
            if not folder.exists():
                raise FileNotFoundError(f"{app_cfg.name} mods folder missing")
            raise NotADirectoryError(f"{folder} is not a mods directory.")

        instance = super().__new__(cls)
        instance._pending_folders = key
        return instance

    def __init__(
        self,
        app_cfg: App_Config,
        mod_cls: type[Mod] = Mod,
        modcf_cls: type[Mod_Config] = Mod_Config,
        db_path: Path | None = None,
    ) -> None:
        if self._pending_folders is None:
            return
        self.folder, self.client_folder = self._pending_folders
        self.mod_cls = mod_cls
        self.modcf_cls = modcf_cls
        self._app: ref[_ModApp] | None = None
        self.app_name = app_cfg.name or "~UNKNOWN~"
        self.scope = (app_cfg.scope or self.app_name).strip().casefold()
        self.index: dict[str, Mod] = {}

        self.shared_metadata = ScopeModMetadataStore.for_scope(app_cfg.apps_dir, self.scope)

        if db_path:
            self.db_path = db_path
        else:
            slug = self._make_slug(app_cfg.apps_dir)
            self.db_path = app_cfg.apps_dir / f"moddb;{slug}.jsonl"

        if not self.db_path.exists():
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self.db_path.touch()
        key = self._pending_folders
        self._pending_folders = None
        self._instances[key] = self

    def bind_app(self, app: _ModApp) -> None:
        """Track live process state without keeping retired instances alive."""
        self._app = ref(app)

    def _running(self) -> bool:
        app = self._app() if self._app else None
        return app is not None and app.check_running()

    def _has_matching_installation(self, identities: tuple[ModIdentity, ...]) -> bool:
        """Inspect even a cold sibling without migrating, moving or publishing its files."""
        keys = {identity.key for identity in identities}
        saved = self._parse_database(self.db_path.read_bytes())
        for _, cfg in self._discovery_candidates():
            mod = self.mod_cls(cfg)
            mod._inspect_only = True
            mod.sync_metadata()
            if previous := saved.get(mod.name):
                native = mod.native_metadata_id()
                if not native or not previous.native_id or previous.native_id == native.strip().casefold():
                    mod.cfg.platforms = previous.platforms
                    mod.cfg.mod_pages += previous.mod_pages
                    mod.cfg.metadata_overrides = previous.metadata_overrides
            if any(identity.key in keys for identity in mod.metadata_identities(scope=self.scope)):
                return True
        return False

    def _require_stopped_instances(self, identities: tuple[ModIdentity, ...]) -> None:
        if self._running():
            raise RunningModClassificationError(self.app_name)
        for manager in tuple(self._instances.values()):
            if manager is self or manager.shared_metadata is not self.shared_metadata:
                continue
            if manager._running() and manager._has_matching_installation(identities):
                raise RunningModClassificationError(manager.app_name)

    def _make_slug(self, apps_dir: Path) -> str:
        resolved = self.folder
        if resolved.is_relative_to(apps_dir):
            resolved = resolved.relative_to(apps_dir)
        elif resolved.is_relative_to(Path.home()):
            resolved = resolved.relative_to(Path.home())
        log.debug(f"Mod_Manager: final.{resolved=}")
        if resolved.name.lower() in ("mod", "mods"):
            slug = resolved.parent.name.lower()
        else:
            slug = "_".join(p.lower() for p in resolved.parts[-2:])
        if not slug or len(slug) > 64:
            slug += "_" + hashlib.sha1(str(resolved).encode()).hexdigest()[:6]
        return slug

    def __contains__(self, mod_name: str) -> bool:
        return mod_name in self.index

    @property
    def has_separate_client_folder(self) -> bool:
        return self.client_folder is not None and self.client_folder != self.folder

    def _client_target(self, name: str) -> Path | None:
        """None selects the adapter's inline client marker."""
        if self.client_folder is None or self.client_folder == self.folder:
            return None
        return self.client_folder / name

    def _server_candidate_config(self, candidate: Path) -> Mod_Config | None:
        if candidate.name.endswith(".client"):
            return self.modcf_cls(
                name=candidate.name.removesuffix(".client"),
                directory=self.folder,
                placement=ModPlacement.CLIENT_ONLY,
                mod_type=ModType.CLIENT,
            )
        cfg = self.mod_cls.config_from_candidate(candidate, self.modcf_cls, folder=self.folder)
        if cfg is not None:
            cfg.client_path = self._client_target(cfg.name)
        return cfg

    def _client_candidate_config(self, candidate: Path) -> Mod_Config:
        if candidate.name.endswith(".disabled"):
            raise ValueError(f"Client mod cannot use the disabled marker: {candidate}")
        name = candidate.name.removesuffix(".client")
        if not name:
            raise ValueError(f"Client mod name is empty: {candidate}")
        return self.modcf_cls(
            name=name,
            directory=self.folder,
            client_path=candidate,
            placement=ModPlacement.CLIENT_ONLY,
            mod_type=ModType.CLIENT,
        )

    def _discovery_candidates(self) -> tuple[tuple[Path, Mod_Config], ...]:
        server_candidates = set(self.mod_cls.iter_candidates(self.folder))
        server_candidates.update(pointer for pointer in self.folder.iterdir() if pointer.name.endswith(".client"))

        discovered: list[tuple[Path, Mod_Config]] = []
        for candidate in sorted(server_candidates, key=lambda pointer: pointer.name.casefold()):
            cfg = self._server_candidate_config(candidate)
            if cfg is not None:
                discovered.append((candidate, cfg))

        if self.has_separate_client_folder and self.client_folder is not None and self.client_folder.exists():
            for candidate in sorted(self.client_folder.iterdir(), key=lambda pointer: pointer.name.casefold()):
                discovered.append((candidate, self._client_candidate_config(candidate)))
        return tuple(discovered)

    @staticmethod
    def _validate_discovery_conflicts(candidates: Iterable[tuple[Path, Mod_Config]]) -> None:
        representations: dict[str, list[tuple[str, Path]]] = {}
        for candidate, cfg in candidates:
            representations.setdefault(cfg.name.casefold(), []).append((cfg.name, candidate))
        for entries in representations.values():
            if len(entries) < 2:
                continue
            name = entries[0][0]
            paths = ", ".join(str(pointer) for _entry_name, pointer in entries)
            raise RuntimeError(f"Mod has conflicting physical representations: {name}: {paths}")

    @staticmethod
    def _legacy_classification_override(mod: Mod) -> ModClassificationOverride | None:
        if mod.cfg.classification_override is not None:
            return mod.cfg.classification_override
        default_mod_type = mod.default_mod_type()
        if mod.cfg.mod_type is ModType.COREMOD and default_mod_type is not ModType.COREMOD:
            return ModClassificationOverride(
                mod_type=ModType.COREMOD,
                download_block_reason=mod.cfg.download_block_reason,
            )
        if mod.cfg.download_block_reason in {
            ModDownloadBlockReason.ARTIFACT,
            ModDownloadBlockReason.OTHER,
        }:
            return ModClassificationOverride(
                mod_type=mod.cfg.mod_type,
                download_block_reason=mod.cfg.download_block_reason,
            )
        return None

    def _apply_shared_metadata(self, mod: Mod, shared: SharedModMetadata | None) -> None:
        overrides = mod.cfg.metadata_overrides
        friendly = None if shared is None else shared.friendly_name
        description = None if shared is None else shared.description
        classification = None if shared is None else shared.classification_override
        if (overrides.friendly_name, overrides.description) != (friendly, description):
            mod.cfg.metadata_overrides = overrides.model_copy(
                update={"friendly_name": friendly, "description": description}
            )
        mod.cfg.mod_pages = () if shared is None else shared.mod_pages
        target_type = mod.cfg.mod_type if classification is None else classification.mod_type
        if (target_type is ModType.CLIENT) != (mod.cfg.placement is ModPlacement.CLIENT_ONLY) and self._running():
            raise RunningModClassificationError(self.app_name)
        if mod.cfg.classification_override != classification:
            mod.cfg.classification_override = classification
            # Discovery already inspected this file. Only its target placement can change.
            mod.sync_classification_placement()
        if friendly is not None:
            mod.friendly = friendly
        if shared is not None and mod.cfg.classification_override != shared.classification_override:
            self.shared_metadata.set(
                identities=shared.identities,
                friendly_name=shared.friendly_name,
                description=shared.description,
                classification_override=mod.cfg.classification_override,
                mod_pages=shared.mod_pages,
            )
        mod.cfg.client_pack.apply_default_inclusion(mod.mod_type)

    def _migrate_shared_metadata(self, mods: Iterable[Mod]) -> None:
        for mod in mods:
            identities = mod.metadata_identities(scope=self.scope)
            shared = self.shared_metadata.migrate(
                identities=identities,
                friendly_name=mod.cfg.metadata_overrides.friendly_name,
                description=mod.cfg.metadata_overrides.description,
                classification_override=self._legacy_classification_override(mod),
                mod_pages=mod.cfg.mod_pages,
            )
            self._apply_shared_metadata(mod, shared)
        self.shared_metadata.save_if_dirty()

    def _set_shared_metadata(self, mod: Mod, *, persist: bool = True) -> None:
        shared = self.shared_metadata.set(
            identities=mod.metadata_identities(scope=self.scope),
            friendly_name=mod.cfg.metadata_overrides.friendly_name,
            description=mod.cfg.metadata_overrides.description,
            classification_override=mod.cfg.classification_override,
            mod_pages=mod.cfg.mod_pages,
        )
        if persist:
            self.shared_metadata.save_if_dirty()
        self._apply_shared_metadata(mod, shared)

    @staticmethod
    def _instance_config(mod: Mod) -> Mod_Config:
        instance_config = mod.cfg.model_copy()
        instance_config.metadata_overrides = instance_config.metadata_overrides.model_copy(
            update={"friendly_name": None, "description": None}
        )
        instance_config.classification_override = None
        instance_config.mod_pages = ()
        base_mod_type = ModType.CLIENT if mod.cfg.placement is ModPlacement.CLIENT_ONLY else mod.default_mod_type()
        instance_config.mod_type = base_mod_type
        instance_config.download_block_reason = (
            ModDownloadBlockReason.BUILTIN if base_mod_type is ModType.BUILTIN else None
        )
        return instance_config

    async def load_mods(self) -> None:
        await self._load_mods(self.index.copy())

    def _identify(self, mod: Mod) -> None:
        """Only the adapter can assert identity across filenames and releases."""
        mod._inspect_only = self._running()
        try:
            mod.sync_metadata()
        finally:
            mod._inspect_only = False
        native = mod.native_metadata_id()
        mod.cfg.native_id = native.strip().casefold() if native else None

    @staticmethod
    def _inherit_installation(mod: Mod, previous: Mod_Config) -> None:
        """Keep installation settings, leaving file-specific provider data with the old release."""
        mod.cfg.installation_id = previous.installation_id
        mod.cfg.added = previous.added
        mod.cfg.notes = previous.notes
        mod.cfg.client_pack = previous.client_pack.model_copy()
        mod.cfg.metadata_overrides = previous.metadata_overrides.model_copy(update={"version": None})

    def _parse_database(self, original: bytes) -> dict[str, Mod_Config]:
        saved: dict[str, Mod_Config] = {}
        for number, line in enumerate(original.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                cfg = self.modcf_cls.model_validate(json.loads(line))
            except ValueError as error:
                raise ValueError(f"Invalid mod database record at {self.db_path}:{number}") from error
            if cfg.name in saved:
                raise ValueError(f"Duplicate mod database record: {cfg.name}")
            # A moved or cloned instance must never operate on its previous directory.
            inline_client = cfg.placement is ModPlacement.CLIENT_ONLY and (
                cfg.client_path is None or cfg.client_path.parent == cfg.directory
            )
            client_name = cfg.name
            if cfg.client_path is not None and cfg.client_path.name == f"{cfg.name}.client":
                client_name = cfg.client_path.name
            cfg.directory = self.folder
            cfg.client_path = None if inline_client else self._client_target(client_name)
            saved[cfg.name] = cfg
        if len({cfg.installation_id for cfg in saved.values()}) != len(saved):
            raise ValueError("Duplicate mod installation ID in database.")
        return saved

    def _discover_mods(self, mods: dict[str, Mod]) -> bytes:
        self.shared_metadata.refresh()
        candidates = self._discovery_candidates()
        self._validate_discovery_conflicts(candidates)
        original = self.db_path.read_bytes() if self.db_path.exists() else b""
        saved = self._parse_database(original)
        for name, cfg in saved.items():
            # Keep the mutable settings inherited on rename isolated from adapter discovery.
            draft = cfg.model_copy()
            draft.client_pack = cfg.client_pack.model_copy()
            draft.metadata_overrides = cfg.metadata_overrides.model_copy()
            mod = self.mod_cls(draft)
            self._identify(mod)
            exists = mod.exists()
            if not exists and mod.has_legacy_disabled_file() and self._running():
                # A read-only scan must not reassign the legacy file to a new installation.
                raise RunningModClassificationError(self.app_name)
            if exists and not (cfg.native_id and mod.cfg.native_id and cfg.native_id != mod.cfg.native_id):
                mods[name] = mod
            else:
                mods.pop(name, None)

        known_paths = {mod.storage_path for mod in mods.values()}
        added: list[Mod] = []
        for candidate, cfg in candidates:
            if candidate in known_paths or cfg.name in mods:
                continue
            mod = self.mod_cls(cfg)
            self._identify(mod)
            if mod.exists():
                mods[mod.name] = mod
                added.append(mod)

        if added:
            old_counts = Counter(cfg.native_id for cfg in saved.values())
            new_counts = Counter(mod.cfg.native_id for mod in mods.values())
            retained = {mod.cfg.installation_id for mod in mods.values()}
            missing = {cfg.native_id: cfg for cfg in saved.values() if cfg.installation_id not in retained}
            for mod in added:
                native = mod.cfg.native_id
                if native and native in missing and old_counts[native] == new_counts[native] == 1:
                    self._inherit_installation(mod, missing[native])
        return original

    async def _enrich_metadata(self, mods: tuple[Mod, ...], *, resolve_pages: bool = True) -> None:
        await run_blocking_owned(self._migrate_shared_metadata, mods)
        if not resolve_pages:
            return
        pages = tuple(mod.cfg.mod_pages for mod in mods)
        await self.mod_cls.sync_external_metadata_batch(mods)
        enriched = tuple(mod for mod, original in zip(mods, pages, strict=True) if mod.cfg.mod_pages != original)
        if enriched:
            await run_blocking_owned(self._migrate_shared_metadata, enriched)

    async def _load_mods(self, mods: dict[str, Mod]) -> None:
        """Publish a complete inventory only after successful discovery and reconciliation."""
        original = await run_blocking_owned(self._discover_mods, mods)
        await self._enrich_metadata(tuple(mods.values()))
        await run_blocking_owned(self._write_mods, tuple(mods.values()), original=original, discovery=True)
        self.index = mods

    def _write_mods(
        self, mods: tuple[Mod, ...], *, original: bytes | None = None, discovery: bool = False,
    ) -> bytes | None:
        """Return the bytes written so a cancelled edit can undo only its own write."""
        # Manual file changes can break a choice group. Keep the inventory available for repair.
        # Edits and client pack assembly still require valid groups.
        if not discovery:
            self.validate_client_pack_configuration(mods)
        self.shared_metadata.save_if_dirty()
        lines = (self._instance_config(mod).model_dump_json() for mod in mods)
        content = "\n".join(lines).encode(config.STR_ENCODE)
        if original is not None and self.db_path.read_bytes() != original:
            raise RuntimeError("Mod database changed. Refresh before retrying.")
        if content == original:
            return None
        atomic_write_bytes(self.db_path, content)
        return content

    async def save_mods(self) -> None:
        await run_blocking_owned(self._write_mods, tuple(self.index.values()))

    def validate_client_pack_configuration(
        self, mods: Iterable[Mod] | None = None, *, projected: Mapping[str, bool] | None = None,
    ) -> None:
        """Validate choice groups, optionally projecting file changes before touching disk."""
        choice_groups: dict[str, list[Mod]] = {}
        for mod in self.index.values() if mods is None else mods:
            client_pack = mod.cfg.client_pack
            if projected is not None and mod.name in projected:
                if not (projected[mod.name] and client_pack.included_in_client):
                    continue
            elif not mod.client_pack_candidate:
                continue
            if client_pack.policy is ClientPackPolicy.ALTERNATIVE:
                assert client_pack.choice_group is not None
                choice_groups.setdefault(client_pack.choice_group, []).append(mod)

        for group_name, choices in choice_groups.items():
            default_group_choice(group_name, choices)

    async def reload_mods(self) -> None:
        await self._load_mods({})

    async def add(
        self, src: Path, *, atomic: bool = True, placement: ModPlacement = ModPlacement.SERVER_ENABLED,
    ) -> Mod:
        (mod,) = await self.add_batch((src,), placement=placement, atomic=atomic)
        return mod

    async def add_batch(
        self,
        sources: tuple[Path, ...],
        *,
        placement: ModPlacement,
        replacing: Mapping[Path, Mod] | None = None,
        source_pages: Mapping[Path, ModPageLink] | None = None,
        resolve_pages: bool = True,
        atomic: bool = False,
    ) -> tuple[Mod, ...]:
        """Install staged files together. Explicit updates can change the archive filename."""
        replacements: Mapping[Path, Mod] = {} if replacing is None else replacing
        for source in sources:
            require_type(source, Path, "The mod source must be a Path.", error=ValueError)
        if replacements or source_pages:
            selected = set(sources)
            if not replacements.keys() <= selected:
                raise ValueError("Replacement files must be selected for installation.")
            if source_pages and not source_pages.keys() <= selected:
                raise ValueError("Mod pages must refer to selected installation files.")

        mods: list[Mod] = []
        for source in sources:
            if source.name.endswith((".disabled", ".client")):
                raise ValueError(f"Uploaded mod name uses a reserved placement marker: {source.name}")
            mod = self.new_upload_mod(self.mod_cls.name_from_upload(source), placement=placement)
            if previous := replacements.get(source):
                self._inherit_installation(mod, previous.cfg)
            if source_pages and source in source_pages:
                mod.cfg.mod_pages = (source_pages[source],)
            mods.append(mod)
        return await self._install_batch(
            tuple(mods), sources, replacements, prepared=False, atomic=atomic, resolve_pages=resolve_pages,
        )

    def new_upload_mod(self, mod_name: str, *, placement: ModPlacement) -> Mod:
        """Build the same placement and metadata configuration for every upload path."""
        if placement is ModPlacement.SERVER_DISABLED:
            raise ValueError("New mod uploads cannot start server-disabled")
        if mod_name.endswith((".disabled", ".client")):
            raise ValueError(f"Uploaded mod name uses a reserved placement marker: {mod_name}")
        client_only = placement is ModPlacement.CLIENT_ONLY
        cfg = self.modcf_cls(
            name=mod_name,
            directory=self.folder,
            placement=placement,
            mod_type=ModType.CLIENT if client_only else ModType.REGULAR,
        )
        cfg.client_path = self._client_target(cfg.name)
        return self.mod_cls(cfg)

    def upload_conflicts(self, mods: Iterable[Mod]) -> dict[str, str]:
        """Check all placement aliases in one scan per parent, including unrecognised files."""
        installed = {name.casefold() for name in self.index}
        folders: dict[Path, set[str]] = {}
        conflicts: dict[str, str] = {}
        for mod in mods:
            if mod.name.casefold() in installed:
                conflicts[mod.name] = f"Mod is already installed: {mod.name}"
                continue
            for path in (mod.enabled_path, mod.disabled_path, mod.cfg.client_path, mod.legacy_disabled_path):
                if path is None:
                    continue
                folder = path.parent
                if folder not in folders:
                    # Discovery recognises the inline client marker in either folder.
                    folders[folder] = {
                        item.name.casefold().removesuffix(".client") for item in folder.iterdir()
                    } if folder.is_dir() else set()
                if path.name.casefold() in folders[folder]:
                    conflicts[mod.name] = f"Mod already has a physical representation: {mod.name}"
                    break
        return conflicts

    def _require_available_upload_paths(self, mods: Iterable[Mod]) -> None:
        if conflicts := self.upload_conflicts(mods):
            raise FileExistsError(next(iter(conflicts.values())))

    async def _register_uploaded_mods(self, mods: tuple[Mod, ...]) -> None:
        self.index.update((mod.name, mod) for mod in mods)
        await self.save_mods()

    async def add_prepared_batch(
        self, sources: tuple[tuple[str, Path], ...], *, placement: ModPlacement,
        replace_names: tuple[str, ...] = (),
        override_coremod: bool = False,
    ) -> tuple[Mod, ...]:
        """Install atomically; leave replaced files in staging for the caller's cleanup."""
        replacements = frozenset(replace_names)
        if len(replacements) != len(replace_names) or not replacements.issubset(name for name, _path in sources):
            raise ValueError("Replacement mods must also be selected for installation.")
        if not replacements.issubset(self.index):
            raise ValueError("Replacement mods must identify installed folders.")
        mods = tuple(
            self.mod_cls(self.index[name].cfg.model_copy(deep=True))
            if name in replacements else self.new_upload_mod(name, placement=placement)
            for name, _path in sources
        )
        for mod in mods:
            mod.require_file_mutation()
            if mod.mod_type.classification_locked or mod.default_mod_type().classification_locked:
                raise ValueError(f"{mod.mod_type.label} mod components cannot be uploaded: {mod.name}")
            if mod.is_coremod_type and not override_coremod:
                raise ValueError(f"Replacing a coremod requires an explicit override: {mod.name}")
        return await self._install_batch(
            mods,
            tuple(source for _, source in sources),
            {source: self.index[name] for name, source in sources if name in replacements},
            prepared=True,
        )

    async def _install_batch(
        self,
        mods: tuple[Mod, ...],
        sources: tuple[Path, ...],
        replacements: Mapping[Path, Mod],
        *,
        prepared: bool,
        resolve_pages: bool = True,
        atomic: bool = False,
    ) -> tuple[Mod, ...]:
        """Move staged content, run adapter hooks and publish a single database update."""
        if not mods or len({mod.name.casefold() for mod in mods}) != len(mods) or len(set(sources)) != len(mods):
            raise ValueError("Uploaded mod names must be non-empty and unique.")
        if len({mod.name for mod in replacements.values()}) != len(replacements):
            raise ValueError("Multiple files cannot replace the same installation.")
        for previous in replacements.values():
            if self.index.get(previous.name) is not previous:
                raise ValueError("The installation to replace has changed.")
            previous.require_file_mutation()
        uploads = tuple(zip(mods, sources, strict=True))
        server_install = not prepared and mods[0].cfg.placement.server_loadable
        self._require_available_upload_paths(
            mod for mod, source in uploads if source not in replacements or replacements[source].name != mod.name
        )
        old_index = self.index.copy()
        metadata_snapshot = self.shared_metadata.snapshot()
        metadata_identities: tuple[ModIdentity, ...] = ()
        state_files = (self.db_path, *(self.folder / name for name in self.mod_cls.installation_files))
        originals = {path: path.read_bytes() if path.exists() else None for path in state_files}
        moved: list[tuple[Path, Mod]] = []
        backups: list[tuple[Path, Path]] = []

        def identify() -> tuple[ModIdentity, ...]:
            for mod, source in uploads:
                self._identify(mod)
                previous = replacements.get(source)
                if previous and previous.cfg.native_id and previous.cfg.native_id != mod.cfg.native_id:
                    raise ValueError(f"Replacement does not match the installed mod: {mod.name}")
            if server_install:
                self.mod_cls.finish_installation(mods)
            return tuple(identity for mod in mods for identity in mod.metadata_identities(scope=self.scope))

        try:
            for mod, source in uploads:
                mod.storage_path.parent.mkdir(parents=True, exist_ok=True)
                if previous := replacements.get(source):
                    backup = source.parent / f"{MOD_UPLOAD_STAGING_PREFIX}{uuid4().hex}"
                    previous.storage_path.rename(backup)
                    backups.append((backup, previous.storage_path))
                if prepared:
                    source.rename(mod.storage_path)
                else:
                    install = mod.install_in_batch if server_install else mod.install_client
                    try:
                        await install(source, atomic)
                    except BaseException:
                        # An adapter can fail after moving the archive.
                        if not source.exists() and mod.storage_path.exists():
                            moved.append((source, mod))
                        raise
                moved.append((source, mod))
            metadata_identities = await run_blocking_owned(identify)
            await self._enrich_metadata(mods, resolve_pages=resolve_pages)
            for previous in replacements.values():
                del self.index[previous.name]
            await self._register_uploaded_mods(mods)
        except BaseException:
            rollback_errors: list[Exception] = []
            for source, mod in reversed(moved):
                try:
                    if prepared:
                        mod.storage_path.rename(source)
                    elif source.exists():
                        # Archive extraction retains the original upload.
                        File_Utils.remove(mod.storage_path)
                    else:
                        File_Utils.move(mod.storage_path, source, overwrite=False)
                except OSError as error:
                    rollback_errors.append(error)
            for backup, target in reversed(backups):
                try:
                    backup.rename(target)
                except OSError as error:
                    rollback_errors.append(error)
            self.index = old_index
            try:
                if metadata_identities:
                    self.shared_metadata.restore(metadata_snapshot, identities=metadata_identities)
            except Exception as error:
                rollback_errors.append(error)
            for path, original in originals.items():
                try:
                    _restore_file(path, original)
                except OSError as error:
                    rollback_errors.append(error)
            if rollback_errors:
                raise ModUploadRollbackError(
                    "Mod upload rollback failed; preserve staged files for manual recovery."
                ) from ExceptionGroup("Mod upload rollback errors", rollback_errors)
            raise
        return mods

    async def remove(self, mod_name: str | Mod, *, override_coremod: bool = False, persist: bool = True) -> Mod:
        mod = self.get(mod_name)
        if mod.cfg.client_pack.choice_group:
            self.validate_client_pack_configuration(projected={mod.name: False})
        if mod.cfg.placement is ModPlacement.CLIENT_ONLY:
            await run_blocking_owned(File_Utils.remove, mod.storage_path)
        else:
            await mod.uninstall(override_coremod)
        del self.index[mod.name]
        if persist:
            await self.save_mods()
        return mod

    async def set_enabled(
        self, mod_name: str | Mod, state: bool, *, override_coremod: bool = False, persist: bool = True,
    ) -> Mod:
        mod = self.get(mod_name)
        mod.sync_placement()
        if mod.cfg.placement is ModPlacement.CLIENT_ONLY:
            raise ValueError(f"Client-only mod has no server enabled state: {mod.name}")
        if mod.cfg.enabled != state:
            await self._change_enabled(mod, state, override_coremod=override_coremod, persist=persist)
        return mod

    async def toggle(self, mod_name: str | Mod, *, override_coremod: bool = False) -> Mod:
        mod = self.get(mod_name)
        mod.sync_placement()
        await self._change_enabled(mod, not mod.cfg.enabled, override_coremod=override_coremod, persist=True)
        return mod

    async def _change_enabled(self, mod: Mod, state: bool, *, override_coremod: bool, persist: bool) -> None:
        if mod.cfg.client_pack.choice_group:
            self.validate_client_pack_configuration(projected={mod.name: state})
        await mod.toggle(state, override_coremod)
        mod.sync_placement()
        if persist:
            await self.save_mods()

    async def set_coremod(self, mod_name: str | Mod, state: bool) -> Mod:
        mod = self.get(mod_name)
        if mod.mod_type.classification_locked:
            raise ValueError(f"{mod.mod_type.label} mods cannot be converted to or from coremods.")
        if state == mod.is_coremod_type:
            return mod
        return await self._edit_properties(
            mod, mod_type=ModType.COREMOD if state else ModType.REGULAR, reason=mod.download_block_reason,
        )

    async def set_download_block_reason(
        self,
        mod_name: str | Mod,
        reason: ModDownloadBlockReason | None,
    ) -> Mod:
        mod = self.get(mod_name)
        if reason == mod.download_block_reason:
            return mod
        return await self._edit_properties(mod, mod_type=mod.mod_type, reason=reason)

    async def update_properties(
        self,
        mod_name: str | Mod,
        *,
        mod_type: ModType,
        download_block_reason: ModDownloadBlockReason | None,
        metadata_overrides: ModMetadataOverrides,
        mod_pages: tuple[ModPageLink, ...] | None = None,
        client_pack: ClientPackConfig | None = None,
        platforms: ModPlatformMetadata | None = None,
    ) -> Mod:
        mod = self.get(mod_name)
        if mod_type is ModType.BUILTIN:
            raise ValueError("Mods cannot be converted to built-in mods")
        if mod_type is not mod.mod_type and (mod_type.classification_locked or mod.mod_type.classification_locked):
            raise ValueError("Detected mod types cannot be changed")
        if download_block_reason is ModDownloadBlockReason.BUILTIN:
            raise ValueError("The built-in download block reason is reserved for detected built-in mods")
        if download_block_reason is ModDownloadBlockReason.SERVER_ONLY:
            raise ValueError("Choose Server only under Type. Use an explicit download block to restrict downloads.")
        return await self._edit_properties(
            mod, mod_type=mod_type, reason=download_block_reason, metadata_overrides=metadata_overrides,
            mod_pages=mod_pages, client_pack=client_pack, platforms=platforms, enrich=True,
        )

    async def _edit_properties(
        self,
        mod: Mod,
        *,
        mod_type: ModType,
        reason: ModDownloadBlockReason | None,
        metadata_overrides: ModMetadataOverrides | None = None,
        mod_pages: tuple[ModPageLink, ...] | None = None,
        client_pack: ClientPackConfig | None = None,
        platforms: ModPlatformMetadata | None = None,
        enrich: bool = False,
    ) -> Mod:
        draft = self._property_draft(
            mod, mod_type=mod_type, reason=reason, metadata_overrides=metadata_overrides,
            mod_pages=mod_pages, client_pack=client_pack, platforms=platforms,
        )
        if enrich:
            await self.mod_cls.sync_external_metadata_batch((draft,))
        await self._commit_properties(((mod, draft),))
        return mod

    @staticmethod
    def _property_draft(
        mod: Mod,
        *,
        mod_type: ModType,
        reason: ModDownloadBlockReason | None,
        metadata_overrides: ModMetadataOverrides | None = None,
        mod_pages: tuple[ModPageLink, ...] | None = None,
        client_pack: ClientPackConfig | None = None,
        platforms: ModPlatformMetadata | None = None,
    ) -> Mod:
        candidate = mod.cfg.model_copy(deep=True)
        if mod_pages is not None:
            candidate.mod_pages = mod_pages
        if metadata_overrides is not None:
            candidate.metadata_overrides = metadata_overrides
        if client_pack is not None:
            candidate.client_pack = client_pack.model_copy()
        if platforms is not None:
            candidate.platforms = platforms
        if reason is not None and candidate.client_pack.policy is not ClientPackPolicy.REQUIRED:
            raise ValueError(f"Client-pack mod {mod.name!r} cannot be blocked from downloads")
        changed = mod_type is not mod.mod_type or reason is not mod.download_block_reason
        if changed:
            candidate.classification_override = ModClassificationOverride(mod_type=mod_type, download_block_reason=reason)

        draft = copy(mod)
        draft.cfg = candidate
        return draft

    async def _commit_properties(
        self,
        edits: tuple[tuple[Mod, Mod], ...],
        *,
        reviewed: dict[str, tuple[str, str]] | None = None,
        on_stage: Callable[[int], None] | None = None,
        before_publish: Callable[[], None] | None = None,
    ) -> None:
        """Stage shared edits and placement changes, then persist each database once."""
        if not edits or len({mod.name for mod, _ in edits}) != len(edits):
            raise ValueError("Select one or more distinct mods to edit.")
        cancelled = Event()
        affected: list[ModIdentity] = []
        database = await run_blocking(self.db_path.read_bytes)
        snapshot = self.shared_metadata.snapshot()
        written: bytes | None = None
        staged: dict[str, Mod] = {}

        def commit() -> None:
            nonlocal written
            protected: list[ModIdentity] = []
            claimed: dict[tuple[ModIdentityKind, str, str], Mod] = {}
            for mod, draft in edits:
                if cancelled.is_set():
                    raise asyncio.CancelledError
                self.get(mod)
                identities = mod.metadata_identities(scope=self.scope) + draft.metadata_identities(scope=self.scope)
                affected.extend(identities)
                shared = self.shared_metadata.resolve(identities)
                if reviewed is not None:
                    self._check_launcher_aliases(draft, identities, shared, claimed)
                classification = draft.cfg.classification_override
                changed = mod.cfg.classification_override != classification
                if not changed and shared is not None and shared.classification_override != classification:
                    raise ValueError("Shared classification changed. Refresh before editing this mod.")
                shared_identities = shared.identities if shared is not None else ()
                known = {identity.key for identity in shared_identities}
                if changed or (classification is not None and any(identity.key not in known for identity in identities)):
                    protected.extend(identities)
                    protected.extend(shared_identities)
            if protected:
                self._require_stopped_instances(tuple(protected))

            for mod, draft in edits:
                if cancelled.is_set():
                    raise asyncio.CancelledError
                if protected and self._running():
                    raise RunningModClassificationError(self.app_name)
                if reviewed is not None and mod.installation_state() != reviewed[mod.name]:
                    raise ValueError(f"Installation changed for {mod.name}. Scan again.")
                staged[mod.name] = draft
                if reviewed is None:
                    draft.sync_metadata()
                else:
                    # The reviewed archive is unchanged. Only its placement can need resyncing.
                    draft.sync_placement()
                    if draft.cfg.placement is not mod.cfg.placement:
                        reviewed[mod.name] = draft.installation_state()
                self._set_shared_metadata(draft, persist=False)
                if on_stage:
                    on_stage(len(staged))
            pending = tuple(staged.get(name, mod) for name, mod in self.index.items())
            written = self._write_mods(pending, original=database)
            if reviewed is not None:
                # A file staged early in a large batch can change while later rows are processed.
                for name, draft in staged.items():
                    if draft.installation_state() != reviewed[name]:
                        raise ValueError(f"Installation changed for {name}. Scan again.")

        def rollback() -> None:
            if not staged:
                return
            failures: list[Exception] = []
            for mod, draft in reversed(edits):
                if mod.name in staged and draft.cfg.placement is not mod.cfg.placement:
                    try:
                        draft.move_to_placement(mod.cfg.placement)
                    except Exception as error:
                        failures.append(error)
            try:
                self.shared_metadata.restore(snapshot, identities=tuple(affected))
            except Exception as error:
                failures.append(error)
            if written is not None:
                if self.db_path.read_bytes() != written:
                    raise RuntimeError("Cannot roll back a concurrently modified mod database.")
                atomic_write_bytes(self.db_path, database)
            if failures:
                raise ExceptionGroup("Could not fully restore mod properties", failures)

        try:
            await run_blocking_cancellable(cancelled, commit)
            if before_publish:
                before_publish()
        except BaseException:
            await run_blocking_owned(rollback)
            raise
        for mod, draft in edits:
            mod.cfg = draft.cfg
            mod.friendly = draft.friendly

    async def update_notes(self, mod_name: str | Mod, *, notes: str | None) -> Mod:
        mod = self.get(mod_name)
        previous_notes = mod.cfg.notes
        try:
            mod.cfg.notes = notes
            await self.save_mods()
        except Exception:
            mod.cfg.notes = previous_notes
            raise
        return mod

    @staticmethod
    def _check_launcher_aliases(
        draft: Mod,
        identities: tuple[ModIdentity, ...],
        shared: SharedModMetadata | None,
        claimed: dict[tuple[ModIdentityKind, str, str], Mod],
    ) -> None:
        """A provider match may connect two installations to the same shared settings."""
        cfg = draft.cfg
        overrides = cfg.metadata_overrides
        if shared:
            if (
                shared.friendly_name != overrides.friendly_name
                or shared.description != overrides.description
                or not set(shared.mod_pages).issubset(cfg.mod_pages)
            ):
                raise ValueError(f"Shared metadata conflicts with the match for {draft.name}. Review it individually.")
            identities += shared.identities
        for identity in identities:
            previous = claimed.setdefault(identity.key, draft)
            if previous is draft:
                continue
            other = previous.cfg
            if (
                cfg.classification_override != other.classification_override
                or cfg.mod_pages != other.mod_pages
                or overrides.friendly_name != other.metadata_overrides.friendly_name
                or overrides.description != other.metadata_overrides.description
            ):
                raise ValueError(f"Conflicting shared metadata for {previous.name} and {draft.name}.")

    async def apply_launcher_batch(
        self,
        updates: tuple[LauncherUpdate, ...],
        *,
        on_stage: Callable[[int], None] | None = None,
        before_publish: Callable[[], None] | None = None,
    ) -> None:
        """Apply only exact matches, retaining manually configured links and providers."""

        def prepare() -> tuple[tuple[Mod, Mod], ...]:
            return tuple(self._launcher_edit(update) for update in updates)

        edits = await run_blocking(prepare)
        await self._commit_properties(
            edits,
            reviewed={update.match.mod_name: update.installation for update in updates},
            on_stage=on_stage,
            before_publish=before_publish,
        )

    def _launcher_edit(self, update: LauncherUpdate) -> tuple[Mod, Mod]:
        discovery = update.match
        mod = self.get(discovery.mod_name)
        if discovery.status is not BulkLauncherMetadataStatus.EXACT:
            raise ValueError("Only exact launcher metadata matches can be applied")
        if mod.mod_type.classification_locked:
            raise ValueError(f"{mod.mod_type.label} mod metadata cannot be discovered")
        suggested_mod_type = discovery.assignable_type if update.apply_type else None
        if update.apply_type and suggested_mod_type is None:
            raise ValueError("Only non-Regular, operator-assignable launcher metadata type suggestions can be applied")

        known_page_urls = {page.url for page in mod.cfg.mod_pages}
        return mod, self._property_draft(
            mod,
            mod_type=suggested_mod_type or mod.mod_type,
            reason=mod.download_block_reason,
            mod_pages=(*mod.cfg.mod_pages, *(page for page in discovery.mod_pages if page.url not in known_page_urls)),
            platforms=mod.cfg.platforms.fill_missing(discovery.platforms),
        )

    async def update_client_pack_configs(
        self,
        updates: Mapping[str, ClientPackConfig],
    ) -> tuple[Mod, ...]:
        resolved_updates: tuple[tuple[Mod, ClientPackConfig], ...] = tuple(
            (self.get(mod_name), client_pack) for mod_name, client_pack in updates.items()
        )
        if any(mod.is_builtin for mod, _client_pack in resolved_updates):
            raise ValueError("Built-in client-pack configuration cannot be changed")

        previous_configs: tuple[tuple[Mod, ClientPackConfig], ...] = tuple(
            (mod, mod.cfg.client_pack) for mod, _client_pack in resolved_updates
        )
        try:
            for mod, client_pack in resolved_updates:
                mod.cfg.client_pack = client_pack
            await self.save_mods()
        except Exception:
            for mod, client_pack in previous_configs:
                mod.cfg.client_pack = client_pack
            raise
        return tuple(mod for mod, _client_pack in resolved_updates)

    def get(self, name: str | Mod) -> Mod:
        """Resolve only the exact installed filename. Display names are ambiguous."""
        if isinstance(name, Mod):
            if self.index.get(name.name) is not name:
                raise ValueError(f"Mod installation has changed: {name.name}")
            return name
        try:
            return self.index[name]
        except KeyError:
            raise ModuleNotFoundError(f"No such Mod: {name}") from None

    __getitem__ = get

    def list_mods(self, state: bool | None = None, *, sort_by_added: bool = True) -> list[Mod]:
        mods = list(self.index.values())
        if state is not None:
            placement = ModPlacement.SERVER_ENABLED if state else ModPlacement.SERVER_DISABLED
            mods = [mod for mod in mods if mod.cfg.placement is placement]
        if sort_by_added:
            mods.sort(key=lambda mod: mod.cfg.added)
        return mods

    def list_mods_json(self) -> dict[str, str]:
        return {mod.name: mod.cfg.model_dump_json(indent=4) for mod in self.list_mods()}

    def list_names(self, state: bool | None = None) -> list[str]:
        return [mod.name for mod in self.list_mods(state)]


# AiviA APasz
