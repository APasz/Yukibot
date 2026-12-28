import asyncio
import json
import logging
import lzma
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import zipfile
import zlib
from codecs import utf_8_decode
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping, Sequence
from compression.zstd import ZstdError
from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import chain
from pathlib import Path
from re import Pattern
from types import MappingProxyType
from typing import ClassVar, Generic, TypeAlias, TypeVar, assert_never, cast, overload
from urllib.parse import unquote

import hikari
from modmux import Muxer, parse_url
from modmux.models import ModID, Provider
from modmux.modmux_errors import RateLimited

import config
from _async_utils import run_blocking, run_blocking_owned, wait_with_deferred_cancellation
from _discord import (
    App_Bound,
    DC_Bound,
    DC_Relay,
    OutboundRelayFormatter,
    RelayEmbedPayload,
    RelayOutboundFormatOptions,
    render_plain_reference_prefix,
)
from _file import File_Utils, FileStamp, atomic_write_bytes, optional_file_stamp
from _security import Power_Level, _owner_group
from apps._logs import LogPattern
from apps._app import (
    AM_Receiver,
    AppActivityProvider,
    AppActivityProviderMetadata,
    AppPortClaim,
    AppVersionSource,
    NetworkProtocol,
    RelayAdvancementTerms,
)
from apps._config import (
    App_Config,
    AppVersion,
    FactorioUpdateBranch,
    FactorioUpdateConfig,
    KnownModPageProvider,
    Mod_Config,
    ModPageLink,
    known_mod_page_provider_for_url,
)
from apps._config_files import AppConfigFileRoot, prepare_instance_config_update
from apps._config_models import AppConfigFileKind, ConfigRootMode
from apps._config_syntax import settings_json_object
from apps import _console_hints as console_hints
from apps._console import ConsoleAction, ConsoleActionParameter, ConsoleActionResult, ConsoleExecutor, ConsoleResponseSource
from apps._generation_models import normalise_factorio_map_exchange_string
from apps._installation_models import AppInstanceTemplate
from apps._install_types import AppInstallInput, FACTORIO_DEFAULT_SAVE_FILE
from apps._mod import Mod, humanise_mod_identifier
from apps._mod_models import ModPlacement, factorio_mod_url
from apps._platform import AppPlatform
from apps._rcon import RconClient, rcon_password
from apps._rcon_app import RconApp
from apps._registry import AppRegistration
from apps._release_cache import ReleaseCache
from apps._save_files import AppSaveEntry, AppSaveRoot, AppSaveRootMode, describe_app_save_path
from apps._save_models import SaveFormat, SaveKind, SavePolicy
from apps._save_storage import PreparedSave, file_import, open_save_archive, save_archive_root
from apps._save_transactions import require_save_path
from apps._setting_metadata import NEW_WORLD_HINTS, SettingHints
from apps._setting_models import SettingCondition
from apps._settings import (
    SERVER_ACCESS_GROUP_LABEL,
    App_Settings,
    BoolSettingSpec,
    ChoiceOption,
    ChoiceSpec,
    ForcedSettingState,
    IntSettingSpec,
    Setting,
    Setting_Group,
    Setting_Label,
    SettingSpec,
    SettingStateForceRule,
    SettingsConflictError,
    StringSettingSpec,
    watch_settings_files,
)
from apps._tailer import Tailer
from apps._update_models import (
    AppUpdateBranchState,
    AppUpdateInfo,
    AppUpdateOperationKind,
    AppUpdateProviderKind,
    AppUpdateState,
    AppUpdateTarget,
)
from apps._updater import AppUpdateOperationResult, ReleaseListing, UpdateManagerApp, Update_Manager
from config import Activity_Manager
from relay_notices import (
    GameDeathKind,
    GameDeathNotice,
    GameProgressKind,
    GameProgressNotice,
    PlayerSessionAction,
    RelayNoticeSource,
    notice_embed_spec,
    render_notice_text,
)

from apps.factorio.map_exchange import (
    ExchangeCommand, FactorioMapExchangeData, MapExchangeConsentRequired, MapSnapshot, bridge_commands, bridge_result,
    exchange_object, parse_offline,
)
from apps.factorio.portal_http import LOOKUP_ERRORS, MAX_CONCURRENT_LOOKUPS, portal_requests
from apps.factorio.releases import (
    _FACTORIO_PLATFORM_BUILDS,
    _json_object,
    _load_json_object,
    _ensure_factorio_binary_executable,
    _factorio_download_archive_path,
    _factorio_download_url,
    _factorio_latest_headless_versions as _factorio_latest_headless_versions,
    _factorio_platform_build,
    _parse_factorio_version_text,
    detect_factorio_version as detect_factorio_version,
    download_factorio_release,
    extract_factorio_release,
    factorio_base_version,
    factorio_version_text,
    fetch_factorio_releases,
    normalise_factorio_download_version,
    require_factorio_release,
    run_factorio_command,
)

log = logging.getLogger(__name__)

_FACTORIO_DEFAULT_GAME_PORT = 34197
_FACTORIO_RCON_PORT = 27015
_FACTORIO_TEMPORARY_SAVE_WARNING = (
    "Temporary save. It may be incomplete and Factorio may reuse this filename. "
    "Download it before starting the server. Latest Save skips temporary files."
)
_FACTORIO_INFO_JSON_NAME = "info.json"
_FACTORIO_MOD_METADATA_MAX_BYTES = 1_048_576
FACTORIO_MOD_LIST = "mod-list.json"
_FACTORIO_MOD_SETTINGS_FILENAME = "mod-settings.dat"
_FACTORIO_IGNORED_MOD_FILES = frozenset({FACTORIO_MOD_LIST, _FACTORIO_MOD_SETTINGS_FILENAME})
_FACTORIO_MOD_VERSION_RE: Pattern[str] = re.compile(
    r"_(?P<version>v?\d+(?:\.\d+)+(?:[-+._][A-Za-z0-9]+)*)$",
    re.IGNORECASE,
)


def _factorio_game_port(join_port: int | None) -> int:
    return _FACTORIO_DEFAULT_GAME_PORT if join_port is None else join_port


FACTORIO_GENERATION_ACCESS_LEVEL = Power_Level.sudo
_FACTORIO_CONFIG_FILENAMES: tuple[str, ...] = (
    "server-settings.json",
    "map-settings.json",
    "map-gen-settings.json",
)
_FACTORIO_STOP_SAVE_GRACE_SECONDS = 1.0
_FACTORIO_GRACEFUL_STOP_TIMEOUT_SECONDS = 30.0
# Only the first log tag identifies a record. Chat and bridge JSON can contain any of these tags.
_LOG_PREFIX = r"^[^\[{\r\n]*"
_FACTORIO_CHAT_RE = re.compile(_LOG_PREFIX + r"\[CHAT\] (.*?): (.+)", re.IGNORECASE)
_FACTORIO_DEATH_RE = re.compile(_LOG_PREFIX + r"\[DIED\]\s+(\w+):(\S+)\s+(.+)", re.IGNORECASE)
_FACTORIO_RESEARCH_FINISHED_RE = re.compile(_LOG_PREFIX + r"\[RESEARCH FINISHED\]\s+(?P<research>.+)$", re.IGNORECASE)
_FACTORIO_YUKI_BRIDGE_EVENT_RE = re.compile(_LOG_PREFIX + r"\[Yuki\]\s+(?P<payload>\{.+\})\s*$")
_FACTORIO_ERROR_RE: Pattern[str] = re.compile(r"^\s*\d+\.\d+\s+Error\s+(?P<source>\S+:\d+):\s+(?P<message>.+)$")
_FACTORIO_MAP_AGE_PART_RE: Pattern[str] = re.compile(
    r"(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b",
    re.IGNORECASE,
)
_FACTORIO_EVOLUTION_FACTOR_RE: Pattern[str] = re.compile(
    r"evolution factor:\s*(?P<value>\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_FACTORIO_SURFACE_HEADER_RE: Pattern[str] = re.compile(r"^(?P<surface>[^:]+):\s*$")
_FACTORIO_INLINE_SURFACE_EVOLUTION_RE: Pattern[str] = re.compile(
    r"^(?P<surface>.+?)\s*:\s*evolution factor:\s*(?P<value>\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_FACTORIO_COMMAND_FAILURE_RE: Pattern[str] = re.compile(
    r"\b(?:unknown command|cannot execute command|unknown option|failed|error|usage)\b",
    re.IGNORECASE,
)
_FACTORIO_PLAYER_JOIN_EVENT_NAME = "playerjoingame"
_FACTORIO_PLAYER_EVENT_NAME_RE: Pattern[str] = re.compile(
    _LOG_PREFIX + rf"\[?\b{_FACTORIO_PLAYER_JOIN_EVENT_NAME}\b",
    re.IGNORECASE,
)
_FACTORIO_YUKI_BRIDGE_MOD_ID = "yuki-bridge"
_FACTORIO_YUKI_BRIDGE_EVENTS_PATH = Path("script-output") / "yuki" / "events.ndjson"
_BRIDGE_EXCHANGE_VERSION = (1, 3, 0)
_BRIDGE_STARTUP_TIMEOUT_SECONDS = 5.0
_BRIDGE_ACTIVITY_FORCE = "player"
_BRIDGE_SPEAKER_BYTES = 64
_BRIDGE_MESSAGE_BYTES = 500
_FACTORIO_LINE_MATCHER = Callable[[str], Awaitable[None]]
_FactorioSettingValue = TypeVar("_FactorioSettingValue", str, bool, int)
FactorioRconCommand: TypeAlias = str | dict[str, str]
FactorioRconResponse: TypeAlias = str | dict[str, str | None] | None


def _optional_factorio_metadata_text(
    payload: Mapping[str, object],
    field_name: str,
    *,
    label: str,
) -> str | None:
    raw_value = payload.get(field_name)
    if raw_value is None:
        return None
    if not isinstance(raw_value, str):
        raise ValueError(f"{label} {field_name} must be a string.")
    value = raw_value.strip()
    return value or None


@dataclass(frozen=True, slots=True)
class FactorioModMetadata:
    name: str | None = None
    version: str | None = None
    title: str | None = None
    homepage: str | None = None
    description: str | None = None
    dependencies: tuple[str, ...] = ()
    factorio_version: str | None = None

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object], *, label: str) -> "FactorioModMetadata":
        dependencies = payload.get("dependencies", [])
        if not isinstance(dependencies, list) or not all(isinstance(item, str) for item in cast(list[object], dependencies)):
            raise ValueError(f"{label} dependencies must be an array of strings.")
        return cls(
            dependencies=tuple(cast(list[str], dependencies)),
            factorio_version=_optional_factorio_metadata_text(payload, "factorio_version", label=label),
            name=_optional_factorio_metadata_text(payload, "name", label=label),
            version=_optional_factorio_metadata_text(payload, "version", label=label),
            title=_optional_factorio_metadata_text(payload, "title", label=label),
            homepage=_optional_factorio_metadata_text(payload, "homepage", label=label),
            description=_optional_factorio_metadata_text(payload, "description", label=label),
        )


@dataclass(frozen=True, slots=True)
class FactorioMapAge:
    total_seconds: int

    def __post_init__(self) -> None:
        if self.total_seconds < 0:
            raise ValueError("Factorio map age total_seconds must be non-negative.")

    @property
    def days(self) -> int:
        return self.total_seconds // 86_400

    @property
    def hours(self) -> int:
        return (self.total_seconds % 86_400) // 3_600

    def activity_text(self) -> str:
        return f"D{self.days}/H{self.hours:02d}"


@dataclass(frozen=True, slots=True)
class FactorioEvolution:
    factor: float

    def __post_init__(self) -> None:
        if not 0.0 <= self.factor <= 1.0:
            raise ValueError("Factorio evolution factor must be between 0.0 and 1.0.")

    def activity_text(self) -> str:
        percentage = round(self.factor * 100.0, 1)
        if percentage.is_integer():
            return f"{int(percentage)}%"
        return f"{percentage:.1f}%"


@dataclass(frozen=True, slots=True)
class FactorioSurfaceEvolution:
    surface_name: str
    evolution: FactorioEvolution

    def __post_init__(self) -> None:
        if not self.surface_name.strip():
            raise ValueError("Factorio surface evolution surface_name must not be blank.")

    def detail_text(self) -> str:
        return f"{self.surface_name}: {self.evolution.activity_text()}"


@dataclass(frozen=True, slots=True)
class FactorioActivitySnapshot:
    map_age: FactorioMapAge | None = None
    primary_evolution: FactorioEvolution | None = None
    surface_evolutions: tuple[FactorioSurfaceEvolution, ...] = ()


def _is_non_empty_text(text: str) -> bool:
    return bool(text.strip())


def _is_positive_int_text(text: str) -> bool:
    return text.isdigit() and int(text) > 0


def factorio_server_settings_path(directory: Path) -> Path:
    return directory.absolute() / "data" / "server-settings.json"


_FACTORIO_LOAD_LATEST_SELECTION = "latest"
_FACTORIO_CREATE_FRESH_WORLD_SELECTION = "fresh"
_FACTORIO_SAVE_SELECTION_PREFIX = "save:"
_FACTORIO_SAVE_MODES = (
    ChoiceOption(_FACTORIO_LOAD_LATEST_SELECTION, "Latest Save"),
    ChoiceOption(_FACTORIO_CREATE_FRESH_WORLD_SELECTION, "Create Fresh World"),
)


def _normalise_factorio_save_filename(value: object) -> str:
    filename = str(value).strip()
    if not filename:
        raise ValueError("Factorio save filename must not be blank.")
    path = Path(filename)
    if path.name != filename or path.suffix.casefold() != ".zip":
        raise ValueError("Factorio save filename must be a .zip file without directories.")
    return filename


def _temporary_save(name: str) -> bool:
    filename = name.casefold()
    return filename == "tmp.zip" or filename.endswith(".tmp.zip")


def _save_kind(name: str) -> SaveKind:
    if _temporary_save(name):
        return SaveKind.TEMPORARY
    if re.fullmatch(r"_autosave[0-9]+\.zip", name, re.IGNORECASE):
        return SaveKind.AUTOSAVE
    return SaveKind.SAVE


def _save_name_key(name: str) -> tuple[str, str]:
    return name.casefold(), name


def _factorio_save_paths(directory: Path, *, include_temporary: bool = False) -> Iterator[Path]:
    if not directory.is_dir(follow_symlinks=False) or directory.is_junction():
        return
    try:
        for path in directory.iterdir():
            name = path.name
            if name.startswith(".") or path.suffix.casefold() != ".zip" or name != name.strip():
                continue
            if include_temporary or not _temporary_save(name):
                yield path
    except FileNotFoundError:
        return


def _factorio_saves(directory: Path, *, include_temporary: bool = False) -> Iterator[tuple[Path, os.stat_result]]:
    """Use one fresh stat for both type and metadata as the game rotates archives."""
    for path in _factorio_save_paths(directory, include_temporary=include_temporary):
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(info.st_mode):
            yield path, info


def _normalise_factorio_fresh_save_filename(value: object) -> str:
    filename = str(value).strip()
    if filename and Path(filename).suffix.casefold() != ".zip":
        filename = f"{filename}.zip"
    return _permanent_save_filename(filename)


def _permanent_save_filename(name: str) -> str:
    filename = _normalise_factorio_save_filename(name)
    if filename.startswith(".") or _temporary_save(filename):
        raise ValueError("Choose a permanent Factorio save filename.")
    return filename


def _factorio_save_selection(filename: str) -> str:
    """Encode a discovered or validated archive name for Settings."""
    return f"{_FACTORIO_SAVE_SELECTION_PREFIX}{filename}"


def _factorio_save_filename_from_selection(selection: object) -> str | None:
    if selection == _FACTORIO_LOAD_LATEST_SELECTION:
        return None
    if not isinstance(selection, str):
        raise TypeError("Factorio save selection must be a string.")
    filename = selection.removeprefix(_FACTORIO_SAVE_SELECTION_PREFIX)
    if filename == selection:
        raise ValueError("Factorio save selection is invalid.")
    return _normalise_factorio_save_filename(filename)


def factorio_mod_settings_path(directory: Path) -> Path:
    return directory.absolute() / "mods" / _FACTORIO_MOD_SETTINGS_FILENAME


def factorio_config_path(directory: Path, filename: str) -> Path:
    if filename not in _FACTORIO_CONFIG_FILENAMES:
        raise ValueError(f"Unsupported Factorio config filename: {filename}")
    return directory.absolute() / "data" / filename


def factorio_example_config_path(config_path: Path) -> Path:
    if config_path.suffix != ".json":
        raise ValueError(f"Factorio config file must be JSON: {config_path}")
    return config_path.with_name(f"{config_path.stem}.example{config_path.suffix}")


def ensure_factorio_config_files(directory: Path) -> tuple[Path, ...]:
    copied: list[Path] = []
    for filename in _FACTORIO_CONFIG_FILENAMES:
        config_path = factorio_config_path(directory, filename)
        if config_path.exists():
            continue
        example_path = factorio_example_config_path(config_path)
        if not example_path.exists():
            continue
        config_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(example_path, config_path)
        copied.append(config_path)
        log.info("Created Factorio config from example: %s -> %s", example_path, config_path)
    return tuple(copied)


@dataclass(frozen=True, slots=True)
class FactorioModListEntry:
    enabled: bool
    extra: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class FactorioModList:
    """Keep unrecognised settings intact when changing a mod's enabled state."""

    mods: Mapping[str, FactorioModListEntry]
    extra: Mapping[str, object]

    @classmethod
    def load(cls, pointer: Path) -> "FactorioModList":
        return cls._load(pointer, optional_file_stamp(pointer))

    @classmethod
    @lru_cache(maxsize=16)
    def _load(cls, pointer: Path, stamp: FileStamp | None) -> "FactorioModList":
        # Discovery asks once per archive. Reuse only the exact file revision.
        if stamp is None:
            return cls(MappingProxyType({}), MappingProxyType({}))
        payload = _load_json_object(pointer.read_text(config.STR_ENCODE), label="Factorio mod-list")
        raw_mods = payload.pop("mods", None)
        if not isinstance(raw_mods, list):
            raise ValueError("Factorio mod-list mods are invalid.")
        mods: dict[str, FactorioModListEntry] = {}
        for raw in cast(list[object], raw_mods):
            entry = _json_object(raw, label="Factorio mod-list entry")
            name = entry.pop("name", None)
            enabled = entry.pop("enabled", None)
            if not isinstance(name, str) or not name.strip():
                raise ValueError("Factorio mod-list entry name is invalid.")
            if not isinstance(enabled, bool):
                raise ValueError("Factorio mod-list entry enabled state is invalid.")
            name = name.strip()
            if name in mods:
                raise ValueError(f"Duplicate mod-list entry for {name}.")
            mods[name] = FactorioModListEntry(enabled, MappingProxyType(entry))
        return cls(MappingProxyType(mods), MappingProxyType(payload))

    def state_for(self, mod_id: str) -> bool | None:
        entry = self.mods.get(mod_id)
        return entry.enabled if entry else None

    def set_enabled(self, mod_ids: str | Iterable[str], enabled: bool) -> "FactorioModList":
        if isinstance(mod_ids, str):
            mod_ids = (mod_ids,)
        updated = None
        for mod_id in mod_ids:
            entry = self.mods.get(mod_id)
            if entry and entry.enabled == enabled:
                continue
            if updated is None:
                updated = dict(self.mods)
            updated[mod_id] = FactorioModListEntry(enabled, entry.extra if entry else MappingProxyType({}))
        return self if updated is None else replace(self, mods=MappingProxyType(updated))

    def remove(self, mod_id: str) -> "FactorioModList":
        if mod_id not in self.mods:
            return self
        updated = dict(self.mods)
        del updated[mod_id]
        return replace(self, mods=MappingProxyType(updated))

    def save(self, pointer: Path) -> None:
        mods = [{"name": name, "enabled": entry.enabled, **entry.extra} for name, entry in self.mods.items()]
        payload = {**self.extra, "mods": mods}
        atomic_write_bytes(pointer, (json.dumps(payload, indent=4) + "\n").encode(config.STR_ENCODE))


def _factorio_mod_metadata_from_archive(pointer: Path) -> FactorioModMetadata | None:
    if not pointer.exists():
        return None
    if pointer.is_dir():
        info_pointer = pointer / _FACTORIO_INFO_JSON_NAME
        if not info_pointer.exists():
            return None
        label = f"Factorio info.json {info_pointer}"
        if info_pointer.stat().st_size > _FACTORIO_MOD_METADATA_MAX_BYTES:
            raise ValueError(f"{label} exceeds the metadata size limit.")
        payload = _load_json_object(
            info_pointer.read_text(config.STR_ENCODE),
            label=label,
        )
        return FactorioModMetadata.from_mapping(payload, label=label)

    if pointer.suffix.lower() != ".zip":
        return None

    try:
        with zipfile.ZipFile(pointer) as archive:
            members = [
                member for member in archive.infolist()
                if member.filename.count("/") <= 1 and member.filename.rsplit("/", 1)[-1] == _FACTORIO_INFO_JSON_NAME
            ]
            if not members:
                return None
            label = f"Factorio archive info.json {pointer.name}"
            if len(members) != 1:
                raise ValueError(f"{label} has multiple mod definitions.")
            if members[0].file_size > _FACTORIO_MOD_METADATA_MAX_BYTES:
                raise ValueError(f"{label} exceeds the metadata size limit.")
            payload = _load_json_object(archive.read(members[0]), label=label)
            return FactorioModMetadata.from_mapping(payload, label=label)
    except (zipfile.BadZipFile, RuntimeError, EOFError, lzma.LZMAError, zlib.error, ZstdError, OSError) as error:
        # BZ2 reports a corrupt stream as OSError without an errno. Preserve actual filesystem errors.
        if isinstance(error, OSError) and error.errno is not None:
            raise
        raise ValueError(f"Invalid Factorio ZIP archive: {pointer.name}") from error


def _factorio_mod_filename(name: str) -> tuple[str, str | None]:
    """Strip only a ZIP extension and a recognised version suffix. IDs can contain underscores."""
    stem = name[:-4] if name.lower().endswith(".zip") else name
    match = _FACTORIO_MOD_VERSION_RE.search(stem)
    if match is None:
        return stem, None
    return stem[:match.start()], match["version"].lstrip("vV")


def factorio_mod_page(mod_id: str) -> ModPageLink:
    return ModPageLink(name=KnownModPageProvider.FACTORIO_MODS.value, url=factorio_mod_url(mod_id))


async def _find_factorio_mod_page_via_modmux(*, mod_id: str, muxer: Muxer) -> ModPageLink:
    resolved_mod = await muxer.get_mod(
        Provider.WUBE,
        ModID(provider=Provider.WUBE, id=mod_id),
        author_resolution=False,
    )
    return factorio_mod_page(resolved_mod.slug or resolved_mod.id.id)


class Mod_Factorio(Mod):
    installation_files = (FACTORIO_MOD_LIST,)

    @staticmethod
    def name_from_upload(src: Path) -> str:
        if src.name.casefold() in _FACTORIO_IGNORED_MOD_FILES:
            raise ValueError(f"Reserved Factorio file: {src.name}")
        if src.suffix.lower() != ".zip" and not src.is_dir():
            raise ValueError(f"Expected a Factorio mod ZIP archive: {src.name}")
        return src.name

    def __init__(self, cfg: Mod_Config):
        self._detected_metadata: FactorioModMetadata | None = None
        super().__init__(cfg)

    @classmethod
    def iter_candidates(cls, folder: Path) -> tuple[Path, ...]:
        candidates: list[Path] = []
        for pointer in sorted(folder.iterdir(), key=lambda item: item.name.casefold()):
            if pointer.name in _FACTORIO_IGNORED_MOD_FILES:
                continue
            if pointer.is_dir():
                if (pointer / _FACTORIO_INFO_JSON_NAME).exists():
                    candidates.append(pointer)
                continue
            if pointer.is_file() and pointer.suffix.lower() == ".zip":
                candidates.append(pointer)
        return tuple(candidates)

    @property
    def disabled_path(self) -> Path:
        return self.enabled_path

    @property
    def mod_list_path(self) -> Path:
        return self.directory / FACTORIO_MOD_LIST

    @property
    def metadata(self) -> FactorioModMetadata:
        if self._detected_metadata is None:
            self._detected_metadata = _factorio_mod_metadata_from_archive(self.path) or FactorioModMetadata()
        return self._detected_metadata

    @property
    def factorio_mod_id(self) -> str:
        return self.metadata.name or _factorio_mod_filename(self.name)[0]

    def exists(self) -> bool:
        if self.name in _FACTORIO_IGNORED_MOD_FILES:
            return False
        return self.enabled_path.is_dir() or (
            self.enabled_path.is_file() and self.enabled_path.suffix.lower() == ".zip"
        )

    def _load_mod_list(self) -> FactorioModList:
        return FactorioModList.load(self.mod_list_path)

    def sync_enabled_state(self) -> None:
        mod_state = self._load_mod_list().state_for(self.factorio_mod_id)
        if mod_state is not None:
            self.cfg.enabled = mod_state

    def detect_version(self) -> str | None:
        return self.metadata.version or _factorio_mod_filename(self.name)[1]

    def detect_friendly(self) -> str | None:
        if title := self.metadata.title:
            return title
        return humanise_mod_identifier(self.factorio_mod_id, split_single_camel=True)

    def detect_description(self) -> str | None:
        return self.metadata.description

    def native_metadata_id(self) -> str | None:
        return self.metadata.name

    def metadata_fallback_id(self) -> str:
        return self.factorio_mod_id.casefold()

    def detect_mod_page(self) -> ModPageLink | None:
        info = self.metadata
        if not info.homepage:
            return None
        try:
            page = parse_url(info.homepage)
        except ValueError:
            log.warning("Ignoring invalid homepage in %s", self.name)
            return None
        if page is None or page.provider is not Provider.WUBE:
            return None
        name = unquote(page.id)
        # Forks can retain the upstream homepage. Do not merge their shared metadata.
        if info.name and info.name != name:
            return None
        return factorio_mod_page(name)

    def _has_factorio_mod_page(self) -> bool:
        return any(
            known_mod_page_provider_for_url(page.url) is KnownModPageProvider.FACTORIO_MODS
            for page in self.cfg.mod_pages
        )

    def _add_factorio_mod_page(self, page: ModPageLink) -> None:
        if not self._has_factorio_mod_page():
            self.cfg.mod_pages = (*self.cfg.mod_pages, page)

    def sync_metadata(self) -> None:
        self._detected_metadata = None
        super().sync_metadata()
        detected_page = self.detect_mod_page()
        if detected_page is not None:
            self._add_factorio_mod_page(detected_page)

    @classmethod
    async def sync_external_metadata_batch(cls, mods: Iterable[Mod]) -> None:
        factorio_mods = tuple(
            mod for mod in mods if isinstance(mod, cls) and not mod._has_factorio_mod_page()
        )
        if not factorio_mods:
            return

        async with portal_requests.client() as http, Muxer(http=http) as muxer:
            pending = iter(factorio_mods)

            async def resolve_pages() -> None:
                for mod in pending:
                    try:
                        page = await _find_factorio_mod_page_via_modmux(mod_id=mod.factorio_mod_id, muxer=muxer)
                    except RateLimited:
                        return
                    except LOOKUP_ERRORS as error:
                        log.warning("Factorio mod page lookup failed for %s (%s)", mod.name, type(error).__name__)
                    else:
                        mod._add_factorio_mod_page(page)

            async with asyncio.TaskGroup() as group:
                for _ in range(min(MAX_CONCURRENT_LOOKUPS, len(factorio_mods))):
                    group.create_task(resolve_pages())

    async def install_in_batch(self, src: Path, atomic: bool) -> None:
        await self._handle_drop(src, atomic)
        self._detected_metadata = None

    @classmethod
    def finish_installation(cls, mods: tuple[Mod, ...]) -> None:
        cls._set_mod_list_enabled(mods, True)

    async def install(self, src: Path, atomic: bool = True) -> None:
        await self.install_in_batch(src, atomic)
        await run_blocking_owned(self.finish_installation, (self,))

    async def uninstall(self, override_coremod: bool = False) -> bool:
        removed = await super().uninstall(override_coremod)
        await run_blocking_owned(self._remove_mod_list_entry)
        return removed

    async def _enable_file(self, override_coremod: bool = False) -> Path:
        if not override_coremod:
            self.is_coremod()
        await run_blocking_owned(self._set_mod_list_enabled, (self,), True)
        return self.path

    async def _disable_file(self, override_coremod: bool = False) -> Path:
        if not override_coremod:
            self.is_coremod()
        await run_blocking_owned(self._set_mod_list_enabled, (self,), False)
        return self.path

    @classmethod
    def _set_mod_list_enabled(cls, mods: tuple[Mod, ...], enabled: bool) -> None:
        if not mods:
            return
        directory = mods[0].directory
        ids: list[str] = []
        for mod in mods:
            if not isinstance(mod, cls) or mod.directory != directory:
                raise ValueError("All mods must belong to the same Factorio installation.")
            ids.append(mod.factorio_mod_id)
        path = directory / FACTORIO_MOD_LIST
        mod_list = FactorioModList.load(path)
        updated = mod_list.set_enabled(ids, enabled)
        if updated is not mod_list:
            updated.save(path)
        placement = ModPlacement.SERVER_ENABLED if enabled else ModPlacement.SERVER_DISABLED
        for mod in mods:
            mod.cfg.set_placement(placement)

    def _remove_mod_list_entry(self) -> None:
        mod_list = self._load_mod_list()
        updated = mod_list.remove(self.factorio_mod_id)
        if updated is not mod_list:
            updated.save(self.mod_list_path)


class FactorioSettingGroup(Setting_Group):
    SERVER_ACCESS = SERVER_ACCESS_GROUP_LABEL
    SAVES = "Saves"
    PAUSING = "Pausing"
    NETWORK = "Network"
    FACTORIO_ACCOUNT = "Factorio Account"


@dataclass(frozen=True, slots=True)
class FactorioSettingDefinition(Generic[_FactorioSettingValue]):
    label: str | Setting_Label
    key: str
    path: tuple[str, ...]
    spec: SettingSpec[_FactorioSettingValue]
    default: _FactorioSettingValue
    group: FactorioSettingGroup
    power_level: Power_Level = Power_Level.admin
    desc: str | None = None
    paragraph: bool = False
    comment_key: str | None = None
    prefer_comment_desc: bool = False
    forced_state_rules: tuple[SettingStateForceRule, ...] = ()

    def create_setting(self) -> Setting[_FactorioSettingValue]:
        return Setting(
            self.spec,
            self.label,
            self.key,
            self.path,
            default=self.default,
            group=self.group,
            power_level=self.power_level,
            desc=self.desc,
            paragraph=self.paragraph,
            forced_state_rules=self.forced_state_rules,
        )

    @property
    def comment_lookup_key(self) -> str:
        if self.comment_key is not None:
            return self.comment_key
        return self.path[0] if self.path else self.key


def _normalise_factorio_comment(raw_comment: object) -> str | None:
    if isinstance(raw_comment, str):
        text: str = raw_comment.strip()
        return text or None
    if isinstance(raw_comment, list):
        lines: list[str] = []
        for item in cast(list[object], raw_comment):
            text = str(item).strip()
            if text:
                lines.append(text)
        if lines:
            return " ".join(lines)
    return None


_FACTORIO_PUBLIC_VISIBILITY_CHOICES: ChoiceSpec = ChoiceSpec(
    ChoiceOption("true", "Public"),
    ChoiceOption("false", "Private"),
)
_ZERO_UNLIMITED = SettingHints(special_values={"0": "Unlimited"})
_FactorioSettingDefinitionItem: TypeAlias = (
    FactorioSettingDefinition[str] | FactorioSettingDefinition[bool] | FactorioSettingDefinition[int]
)

_FACTORIO_SETTING_DEFINITIONS: tuple[_FactorioSettingDefinitionItem, ...] = (
    FactorioSettingDefinition[str](
        Setting_Label.serv_name,
        "name",
        (),
        StringSettingSpec(allow_blank=True),
        "",
        group=FactorioSettingGroup.SERVER_ACCESS,
    ),
    FactorioSettingDefinition[str](
        Setting_Label.serv_desc,
        "description",
        (),
        StringSettingSpec(allow_blank=True),
        "",
        group=FactorioSettingGroup.SERVER_ACCESS,
        paragraph=True,
    ),
    FactorioSettingDefinition[int](
        Setting_Label.max_player,
        "max_players",
        (),
        IntSettingSpec.with_slider(
            (2, 4, 8, 12, 16, 24, 32, 48, 64, 128, 256), min_value=0, hints=_ZERO_UNLIMITED, input_unit="players",
        ),
        0,
        group=FactorioSettingGroup.SERVER_ACCESS,
        power_level=Power_Level.sudo,
    ),
    FactorioSettingDefinition[bool](
        Setting_Label.visibility,
        "public",
        ("visibility",),
        BoolSettingSpec(_FACTORIO_PUBLIC_VISIBILITY_CHOICES),
        False,
        group=FactorioSettingGroup.SERVER_ACCESS,
        comment_key="visibility",
        forced_state_rules=(
            SettingStateForceRule(
                True,
                ForcedSettingState("require_user_verification", True),
            ),
        ),
    ),
    FactorioSettingDefinition[str](
        Setting_Label.password,
        "game_password",
        (),
        StringSettingSpec(
            allow_blank=True,
            is_sensitive=True,
            do_hide=Power_Level.user,
        ),
        "",
        group=FactorioSettingGroup.SERVER_ACCESS,
        power_level=Power_Level.sudo,
    ),
    FactorioSettingDefinition[bool](
        "Require User Verification",
        "require_user_verification",
        (),
        BoolSettingSpec(),
        False,
        group=FactorioSettingGroup.SERVER_ACCESS,
    ),
    FactorioSettingDefinition[int](
        "Max Upload (KiB/s)",
        "max_upload_in_kilobytes_per_second",
        (),
        IntSettingSpec.with_slider(
            (256, 512, 1024, 2048, 4096, 8192, 16384, 32768), hints=_ZERO_UNLIMITED, input_unit="KiB/s",
        ),
        0,
        group=FactorioSettingGroup.NETWORK,
    ),
    FactorioSettingDefinition[int](
        "Max Upload Slots",
        "max_upload_slots",
        (),
        IntSettingSpec.with_slider((*range(1, 9), 10, 12, 16, 24, 32), hints=_ZERO_UNLIMITED, input_unit="slots"),
        5,
        group=FactorioSettingGroup.NETWORK,
    ),
    FactorioSettingDefinition[int](
        "Minimum Latency Ticks",
        "minimum_latency_in_ticks",
        (),
        IntSettingSpec.with_slider(
            (*range(1, 11), 12, 15, 20, 30, 60), hints=SettingHints(special_values={"0": "None"}), input_unit="ticks",
        ),
        0,
        group=FactorioSettingGroup.NETWORK,
    ),
    FactorioSettingDefinition[int](
        "Max Heartbeats / Second",
        "max_heartbeats_per_second",
        (),
        IntSettingSpec(
            min_value=6,
            max_value=240,
        ),
        60,
        group=FactorioSettingGroup.NETWORK,
    ),
    FactorioSettingDefinition[int](
        "Autosave Interval",
        "autosave_interval",
        (),
        IntSettingSpec.with_slider(
            (1, 2, 5, 10, 15, 20, 30, 45, 60, 120), hints=SettingHints(editor="duration"), input_unit="minutes",
        ),
        10,
        group=FactorioSettingGroup.SAVES,
    ),
    FactorioSettingDefinition[bool](
        "Ignore Returning Player Limit",
        "ignore_player_limit_for_returning_players",
        (),
        BoolSettingSpec(),
        False,
        group=FactorioSettingGroup.SERVER_ACCESS,
    ),
    FactorioSettingDefinition[int](
        "AFK Autokick Interval",
        "afk_autokick_interval",
        (),
        IntSettingSpec.with_slider(
            (5, 10, 15, 30, 45, 60, 90, 120, 180, 240, 360),
            hints=SettingHints(editor="duration", special_values={"0": "Never"}), input_unit="minutes",
        ),
        0,
        group=FactorioSettingGroup.SERVER_ACCESS,
    ),
    FactorioSettingDefinition[bool](
        "Auto Pause",
        "auto_pause",
        (),
        BoolSettingSpec(),
        True,
        group=FactorioSettingGroup.PAUSING,
    ),
    FactorioSettingDefinition[bool](
        "Pause On Connect",
        "auto_pause_when_players_connect",
        (),
        BoolSettingSpec(),
        False,
        group=FactorioSettingGroup.PAUSING,
    ),
    FactorioSettingDefinition[bool](
        "Admins Pause Only",
        "only_admins_can_pause_the_game",
        (),
        BoolSettingSpec(),
        True,
        group=FactorioSettingGroup.PAUSING,
    ),
    FactorioSettingDefinition[bool](
        "Autosave Server Only",
        "autosave_only_on_server",
        (),
        BoolSettingSpec(),
        True,
        group=FactorioSettingGroup.SAVES,
    ),
    FactorioSettingDefinition[str](
        "Factorio Username",
        "username",
        (),
        StringSettingSpec(
            allow_blank=True,
            do_hide=Power_Level.admin,
        ),
        "",
        group=FactorioSettingGroup.FACTORIO_ACCOUNT,
        power_level=Power_Level.root,
        desc="Factorio account username used for mod portal authentication.",
        comment_key="credentials",
    ),
    FactorioSettingDefinition[str](
        "Factorio Password",
        "password",
        (),
        StringSettingSpec(
            allow_blank=True,
            is_sensitive=True,
            do_hide=Power_Level.root,
        ),
        "",
        group=FactorioSettingGroup.FACTORIO_ACCOUNT,
        power_level=Power_Level.root,
        desc="Factorio account password used for mod portal authentication.",
        comment_key="credentials",
        prefer_comment_desc=True,
    ),
    FactorioSettingDefinition[str](
        "Factorio Token",
        "token",
        (),
        StringSettingSpec(
            allow_blank=True,
            is_sensitive=True,
            do_hide=Power_Level.root,
        ),
        "",
        group=FactorioSettingGroup.FACTORIO_ACCOUNT,
        power_level=Power_Level.root,
    ),
    FactorioSettingDefinition[bool](
        "Non Blocking Saving",
        "non_blocking_saving",
        (),
        BoolSettingSpec(),
        False,
        group=FactorioSettingGroup.SAVES,
        power_level=Power_Level.root,
        desc="On UNIX systems, server will fork itself to create an autosave.",
    ),
)


class Factorio_Settings(App_Settings):
    def __init__(
        self,
        pointer: Path,
        *,
        saves_directory: Path | None = None,
        cfg: App_Config | None = None,
        version_getter: Callable[[], AppVersion | None] | None = None,
        allow_incompatible: bool = False,
    ) -> None:
        self._definitions: tuple[_FactorioSettingDefinitionItem, ...] = _FACTORIO_SETTING_DEFINITIONS
        self._saves_directory = saves_directory or pointer.parent.parent / "saves"
        self._cfg = cfg
        self._save_catalogue: tuple[set[str], str | None, ChoiceSpec] | None = None
        self._save_selection_setting = Setting[str](
            StringSettingSpec(hints=SettingHints.for_reference("saves"), discover_choices=self._save_choices),
            "Save To Load",
            "factorio_save_selection",
            [],
            default=_FACTORIO_LOAD_LATEST_SELECTION,
            group=FactorioSettingGroup.SAVES,
            power_level=Power_Level.sudo,
            desc="Choose an existing save, load the latest save, or create a fresh world when the server next starts.",
        )
        self._fresh_save_file_setting = Setting[str](
            StringSettingSpec(
                hints=NEW_WORLD_HINTS, raw_validator=lambda value: bool(value.strip()) and Path(value).name == value.strip(),
            ),
            "Fresh Save Name",
            "factorio_fresh_save_file",
            [],
            default=FACTORIO_DEFAULT_SAVE_FILE,
            group=FactorioSettingGroup.SAVES,
            power_level=Power_Level.sudo,
            desc="Used only when Create Fresh World is selected. The .zip suffix is optional.",
        )
        self.conditions = (
            SettingCondition(
                source=self._save_selection_setting.key, values=(_FACTORIO_CREATE_FRESH_WORLD_SELECTION,),
                targets=(self._fresh_save_file_setting.key,),
                reason="Choose Create Fresh World to edit the fresh save name.",
            ),
        )
        super().__init__(
            pointer,
            [
                *(definition.create_setting() for definition in self._definitions),
                self._save_selection_setting,
                self._fresh_save_file_setting,
            ],
            version_getter=version_getter, allow_incompatible=allow_incompatible,
        )

    def _save_choices(self) -> ChoiceSpec:
        configured_filename = self._cfg.factorio_save_file if self._cfg is not None else None
        filenames = {
            path.name for path in _factorio_save_paths(self._saves_directory)
            if path.info.is_file(follow_symlinks=False)
        }
        missing: str | None = None
        if configured_filename is not None and self._cfg is not None and not self._cfg.factorio_create_fresh_world:
            filename = _normalise_factorio_save_filename(configured_filename)
            if filename not in filenames:
                missing = filename
                filenames.add(filename)
        cached = self._save_catalogue
        if cached is not None and cached[0] == filenames and cached[1] == missing:
            return cached[2]
        choices = list(_FACTORIO_SAVE_MODES)
        for filename in sorted(filenames, key=_save_name_key):
            label = f"{filename} (missing)" if filename == missing else filename
            choices.append(ChoiceOption(_factorio_save_selection(filename), label))
        catalogue = ChoiceSpec.discovered(*choices)
        self._save_catalogue = filenames, missing, catalogue
        return catalogue

    def _apply_descriptions(self, data: dict[str, object]) -> None:
        for definition in self._definitions:
            setting: Setting[object] | None = self.get_setting(definition.key)
            if setting is None:
                raise ValueError(f"Missing Factorio setting definition for {definition.key}")
            comment_desc = _normalise_factorio_comment(data.get(f"_comment_{definition.comment_lookup_key}"))
            if definition.prefer_comment_desc and comment_desc is not None:
                setting.desc = comment_desc
                continue
            if definition.desc is not None:
                setting.desc = definition.desc
                continue
            setting.desc = comment_desc

    def _server_settings(self) -> dict[str, object]:
        return dict(settings_json_object(self.pointer.read_text(config.STR_ENCODE)))

    def _load(self) -> None:
        data = self._server_settings()
        self._apply_descriptions(data)
        for definition in self._definitions:
            setting = self.get_setting(definition.key)
            if setting is None:
                raise ValueError(f"Missing Factorio setting definition for {definition.key}")
            setting.get(data)
        self.load_save_selection()

    def load_save_selection(self) -> None:
        """Synchronise the launch target without reloading unrelated game settings or drafts."""
        self.refresh_choices()
        if self._cfg is not None and self._cfg.factorio_create_fresh_world:
            selection = _FACTORIO_CREATE_FRESH_WORLD_SELECTION
        elif self._cfg is not None and self._cfg.factorio_save_file is not None:
            selection = _factorio_save_selection(_normalise_factorio_save_filename(self._cfg.factorio_save_file))
        else:
            selection = _FACTORIO_LOAD_LATEST_SELECTION
        self._save_selection_setting.load_value(selection)
        self._fresh_save_file_setting.load_value(
            self._cfg.factorio_fresh_save_file if self._cfg is not None else self._fresh_save_file_setting.default
        )

    def save(self) -> dict[str, object]:
        data = self._server_settings()
        for definition in self._definitions:
            setting = self.get_setting(definition.key)
            if setting is None:
                raise ValueError(f"Missing Factorio setting definition for {definition.key}")
            setting.set(data)

        fresh_save_file = self._fresh_save_file_setting.value
        if not isinstance(fresh_save_file, str):
            raise TypeError("Factorio fresh save name must be a string.")
        create_fresh_world = self._save_selection_setting.value == _FACTORIO_CREATE_FRESH_WORLD_SELECTION
        save_filename = (
            _normalise_factorio_fresh_save_filename(fresh_save_file)
            if create_fresh_world else _factorio_save_filename_from_selection(self._save_selection_setting.value)
        )
        contents = {self.pointer: json.dumps(data, indent=4, allow_nan=False).encode(config.STR_ENCODE)}
        check = None
        if self._cfg is not None and (
            self._cfg.factorio_save_file != save_filename
            or self._cfg.factorio_create_fresh_world != create_fresh_world
            or self._cfg.factorio_fresh_save_file != fresh_save_file
        ):
            instances_path = self._cfg.apps_dir / "instances.json"
            check = watch_settings_files(instances_path)
            contents[instances_path] = prepare_instance_config_update(
                instances_path, self._cfg.instance_key, {
                    "factorio_save_file": save_filename,
                    "factorio_create_fresh_world": create_fresh_world,
                    "factorio_fresh_save_file": fresh_save_file,
                },
                expected={
                    "factorio_save_file": self._cfg.factorio_save_file,
                    "factorio_create_fresh_world": self._cfg.factorio_create_fresh_world,
                    "factorio_fresh_save_file": self._cfg.factorio_fresh_save_file,
                },
            )
        self._write_settings_files(contents, check_merged=check)
        if self._cfg is not None:
            self._cfg.factorio_save_file = save_filename
            self._cfg.factorio_create_fresh_world = create_fresh_world
            self._cfg.factorio_fresh_save_file = fresh_save_file
        return data


@dataclass(frozen=True, slots=True)
class FactorioKickRequest:
    player: str
    reason: str


def _parse_factorio_kick_request(value: object) -> FactorioKickRequest:
    raw_value = str(value).strip()
    player, separator, reason = raw_value.partition(" ")
    if not player.strip() or not separator or not reason.strip():
        raise ValueError("Kick requires a player and reason, for example `Alice griefing`.")
    return FactorioKickRequest(player=player.strip(), reason=reason.strip())


async def _run_factorio_console_command(
    app: "Factorio",
    command: str,
    *,
    success_text: str,
) -> ConsoleActionResult:
    response = await app.send_player_gated_rcon(command, check_player_gate=False)
    if response:
        return ConsoleActionResult(
            summary=success_text,
            text=response,
            source=ConsoleResponseSource.RCON,
        )
    return ConsoleActionResult(summary=success_text, source=ConsoleResponseSource.RCON)


def _static_factorio_console_executor(command: str, *, success_text: str) -> ConsoleExecutor:
    async def _execute(app_obj: object, value: object | None) -> ConsoleActionResult:
        del value
        app = cast(Factorio, app_obj)
        return await _run_factorio_console_command(
            app,
            command,
            success_text=f"{app.friendly}: {success_text}",
        )

    return _execute


def _value_factorio_console_executor(
    command_builder: Callable[[object], str],
    success_text_builder: Callable[["Factorio", object], str],
) -> ConsoleExecutor:
    async def _execute(app_obj: object, value: object | None) -> ConsoleActionResult:
        if value is None:
            raise ValueError("Console action value is required.")
        app = cast(Factorio, app_obj)
        return await _run_factorio_console_command(
            app,
            command_builder(value),
            success_text=success_text_builder(app, value),
        )

    return _execute


async def _console_raw_command(app_obj: object, value: object | None) -> ConsoleActionResult:
    app = cast(Factorio, app_obj)
    command = cast(str, value)
    return await _run_factorio_console_command(
        app,
        command,
        success_text=f"{app.friendly}: console command sent.",
    )


async def _console_promote(app_obj: object, value: object | None) -> ConsoleActionResult:
    app = cast(Factorio, app_obj)
    player = cast(str, value)
    return await _run_factorio_console_command(
        app,
        f"/promote {player}",
        success_text=f"{app.friendly}: promotion requested for `{player}`.",
    )


async def _console_demote(app_obj: object, value: object | None) -> ConsoleActionResult:
    app = cast(Factorio, app_obj)
    player = cast(str, value)
    return await _run_factorio_console_command(
        app,
        f"/demote {player}",
        success_text=f"{app.friendly}: demotion requested for `{player}`.",
    )


async def _console_admins(app_obj: object, value: object | None) -> ConsoleActionResult:
    del value
    app = cast(Factorio, app_obj)
    return await _run_factorio_console_command(
        app,
        "/admins",
        success_text=f"{app.friendly}: admin list requested.",
    )


_FACTORIO_PLAYER_PARAMETER = ConsoleActionParameter[str](
    key="player",
    label="Player",
    value_type=str,
    validator=_is_non_empty_text,
    desc="Factorio player name to target.",
    max_length=100,
)
_FACTORIO_RAW_COMMAND_PARAMETER = ConsoleActionParameter[str](
    key="command",
    label="Command",
    value_type=str,
    validator=_is_non_empty_text,
    desc="Raw Factorio console command sent through RCON.",
    max_length=500,
    multiline=True,
)
_FACTORIO_PERF_AVG_FRAMES_PARAMETER = ConsoleActionParameter[int](
    key="frames",
    label="Frames",
    value_type=int,
    validator=_is_positive_int_text,
    desc="Number of ticks/updates used to average performance counters.",
    max_length=6,
)
_FACTORIO_KICK_PARAMETER = ConsoleActionParameter[FactorioKickRequest](
    key="kick",
    label="Player And Reason",
    value_type=_parse_factorio_kick_request,
    validator=_is_non_empty_text,
    desc="Player name followed by kick reason, for example `Alice griefing`.",
    max_length=300,
)
_FACTORIO_MESSAGE_PARAMETER = ConsoleActionParameter[str](
    key="message",
    label="Message",
    value_type=str,
    validator=_is_non_empty_text,
    desc="Message to send to all players.",
    max_length=300,
    multiline=True,
)
_FACTORIO_CHEAT_PARAMETER = ConsoleActionParameter[str](
    key="mode",
    label="Mode",
    value_type=str,
    choices=ChoiceSpec(ChoiceOption("all", "All"), ChoiceOption("off", "Off"), strict=False),
    validator=_is_non_empty_text,
    desc="Cheat mode target: all, off, or a planet/platform name.",
    max_length=100,
)
_FACTORIO_LUA_COMMAND_PARAMETER = ConsoleActionParameter[str](
    key="lua",
    label="Lua Command",
    value_type=str,
    validator=_is_non_empty_text,
    desc="Lua command body to execute.",
    max_length=1000,
    multiline=True,
)
_FACTORIO_CONSOLE_ACTIONS: tuple[ConsoleAction, ...] = (
    ConsoleAction(
        key="admins",
        hints=console_hints.ConsoleHints(category="Players", icon="players", pinned=True),
        label="List Admins",
        description="List the current game admins.",
        power_level=Power_Level.user,
        execute=_console_admins,
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="seed",
        hints=console_hints.WORLD,
        label="Seed",
        description="Print the starting map seed.",
        power_level=Power_Level.user,
        execute=_static_factorio_console_executor("/seed", success_text="map seed requested."),
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="time",
        hints=console_hints.TIME,
        label="Map Time",
        description="Print how old the map is.",
        power_level=Power_Level.user,
        execute=_static_factorio_console_executor("/time", success_text="map time requested."),
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="perf_avg_frames",
        hints=console_hints.ConsoleHints(category="Server", icon="settings"),
        label="Perf Avg Frames",
        description="Set the averaging window for performance counters.",
        power_level=Power_Level.user,
        execute=_value_factorio_console_executor(
            lambda value: f"/perf-avg-frames {cast(int, value)}",
            lambda app, value: f"{app.friendly}: performance counter averaging set to {cast(int, value)} frames.",
        ),
        parameter=_FACTORIO_PERF_AVG_FRAMES_PARAMETER,
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="shout",
        hints=console_hints.BROADCAST,
        label="Shout",
        description="Send a message to all players, including other forces.",
        power_level=Power_Level.user,
        execute=_value_factorio_console_executor(
            lambda value: f"/shout {cast(str, value)}",
            lambda app, _value: f"{app.friendly}: shout sent.",
        ),
        parameter=_FACTORIO_MESSAGE_PARAMETER,
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="raw_command",
        hints=console_hints.COMMAND,
        label="Run Command",
        description="Send a raw command to the Factorio console.",
        power_level=Power_Level.sudo,
        execute=_console_raw_command,
        parameter=_FACTORIO_RAW_COMMAND_PARAMETER,
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="server_save",
        hints=console_hints.SAVE,
        label="Server Save",
        description="Save the game on the server.",
        power_level=Power_Level.sudo,
        execute=_static_factorio_console_executor("/server-save", success_text="server save requested."),
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="promote",
        hints=console_hints.ACCESS,
        label="Promote Player",
        description="Grant admin access to a player.",
        power_level=Power_Level.sudo,
        execute=_console_promote,
        parameter=_FACTORIO_PLAYER_PARAMETER,
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="demote",
        hints=console_hints.ACCESS,
        label="Demote Player",
        description="Remove admin access from a player.",
        power_level=Power_Level.sudo,
        execute=_console_demote,
        parameter=_FACTORIO_PLAYER_PARAMETER,
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="kick",
        hints=console_hints.ConsoleHints(category="Players", icon="players", confirm=True, player_suffix=" "),
        label="Kick Player",
        description="Kick a player with a reason.",
        power_level=Power_Level.sudo,
        execute=_value_factorio_console_executor(
            lambda value: (
                f"/kick {cast(FactorioKickRequest, value).player} {cast(FactorioKickRequest, value).reason}"
            ),
            lambda app, value: (
                f"{app.friendly}: kick requested for `{cast(FactorioKickRequest, value).player}`."
            ),
        ),
        parameter=_FACTORIO_KICK_PARAMETER,
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="cheat",
        hints=console_hints.ConsoleHints(category="Advanced", icon="settings", confirm=True),
        label="Cheat",
        description="Enable cheat mode/research or disable cheat mode.",
        power_level=Power_Level.sudo,
        execute=_value_factorio_console_executor(
            lambda value: f"/cheat {cast(str, value)}",
            lambda app, value: f"{app.friendly}: cheat command requested for `{cast(str, value)}`.",
        ),
        parameter=_FACTORIO_CHEAT_PARAMETER,
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="command",
        hints=console_hints.COMMAND,
        label="Lua Command",
        description="Execute a Lua command.",
        power_level=Power_Level.sudo,
        execute=_value_factorio_console_executor(
            lambda value: f"/command {cast(str, value)}",
            lambda app, _value: f"{app.friendly}: Lua command requested.",
        ),
        parameter=_FACTORIO_LUA_COMMAND_PARAMETER,
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="silent_command",
        hints=console_hints.COMMAND,
        label="Silent Lua Command",
        description="Execute a Lua command without printing it to the console.",
        power_level=Power_Level.sudo,
        execute=_value_factorio_console_executor(
            lambda value: f"/silent-command {cast(str, value)}",
            lambda app, _value: f"{app.friendly}: silent Lua command requested.",
        ),
        parameter=_FACTORIO_LUA_COMMAND_PARAMETER,
        transport=ConsoleResponseSource.RCON,
    ),
)


_FACTORIO_LOG = "factorio-current.log"


class Factorio(RconApp[App_Config, "Players", "FactorioActivities"]):
    _bridge_snapshot_revision: int = 0
    game_log_patterns = (
        LogPattern(_FACTORIO_LOG),
        LogPattern("factorio-previous.log", historical=True),
    )
    supported_platforms: ClassVar[frozenset[AppPlatform]] = frozenset(_FACTORIO_PLATFORM_BUILDS)
    _instance = None
    chat_relay_outbound = True
    relay_advancement_terms = RelayAdvancementTerms("Research", "Research")
    relay_notice_player_session_supported = True
    relay_notice_player_death_supported = True
    relay_notice_progress_supported = True
    rcon_requires_online_players_default = True

    def __init__(self, bot: hikari.GatewayBot, am: Activity_Manager, cfg: App_Config):
        self.require_supported_platform()
        self.manage_embed_color = 0xDC6B0F
        self.proc_name = "factorio"
        self.proc_cmd = [self.proc_name, "--start-server"]
        ensure_factorio_config_files(cfg.directory)
        file_settings: Path = factorio_server_settings_path(cfg.directory)
        self.cmd_start = self._factorio_start_command(
            file_settings,
            save_file=cfg.factorio_save_file,
            game_port=_factorio_game_port(cfg.join_port),
        )

        self.process = None
        super().__init__(
            bot,
            am,
            cfg,
            Factorio_Settings(
                file_settings,
                saves_directory=cfg.directory / "saves",
                cfg=cfg,
                allow_incompatible=True, version_getter=lambda: cfg.version,
            ),
            Mod_Factorio,
        )
        self.act_err_threshold = 100
        self._lock: Path = self.directory / ".lock"

        self.updater = Factorio_Updater(self)
        self.apply_version(detect_factorio_version(directory=cfg.directory), persist=False)

        self._relay: RconClient = RconClient(self.check_running, _FACTORIO_RCON_PORT, log_payloads=False)
        self._tail_machers: set[_FACTORIO_LINE_MATCHER] = set()
        self._bridge_events_tail: Tailer | None = None
        self._bridge_tail_matchers: set[_FACTORIO_LINE_MATCHER] = set()
        self._bridge_map_snapshot: MapSnapshot | None = None
        self._bridge_commands: frozenset[str] | None = None
        self._map_exchange_lock = asyncio.Lock()
        self._startup_error: str | None = None
        self._players: Players = Players(self)
        self._activities: FactorioActivities = FactorioActivities(self)
        self.am_receiver = Receiver(self)
        self._matchers: Matchers = Matchers(self)

        try:
            settings = _load_json_object(
                file_settings.read_text(config.STR_ENCODE),
                label="Factorio server settings",
            )
            serv_name = settings.get("name")
            if serv_name is not None:
                if not isinstance(serv_name, str):
                    raise ValueError("Factorio server setting `name` must be a string.")
                if serv_name.strip():
                    self.cfg.provider_alt_text = serv_name.strip()
        except Exception:
            log.exception(f"{__name__} Read Settings")

        log.debug(f"{__name__}.Created")

    @property
    def listening_port_claims(self) -> tuple[AppPortClaim, ...]:
        game_port = _factorio_game_port(self.cfg.join_port)
        return (
            AppPortClaim(protocol=NetworkProtocol.UDP, port=game_port, purpose="game server"),
            AppPortClaim(protocol=NetworkProtocol.TCP, port=_FACTORIO_RCON_PORT, purpose="RCON"),
        )

    def _factorio_start_command(
        self,
        file_settings: Path,
        *,
        save_file: str | None,
        game_port: int,
    ) -> list[str]:
        load_argument = (
            ["--start-server-load-latest"]
            if save_file is None
            else ["--start-server", f"saves/{_normalise_factorio_save_filename(save_file)}"]
        )
        return [
            _factorio_platform_build().binary_path.as_posix(),
            *load_argument,
            "--server-settings",
            f"{file_settings}",
            "--port",
            str(game_port),
            "--rcon-port",
            str(_FACTORIO_RCON_PORT),
            "--rcon-password",
            rcon_password(),
        ]

    async def _create_fresh_world(self, save_file: str) -> None:
        binary_path = _factorio_platform_build().binary_path.as_posix()
        filename = _permanent_save_filename(save_file)
        directory = self.directory.absolute()
        save_path = directory / "saves" / filename
        require_save_path(directory, save_path)
        if save_path.exists() or save_path.is_symlink():
            raise FileExistsError(f"Cannot create a fresh Factorio world because the save already exists: {filename}")
        save_path.parent.mkdir(parents=True, exist_ok=True)
        log.info("Creating fresh Factorio world for %s: %s", self.friendly, filename)
        with tempfile.TemporaryDirectory(prefix=".yukibot-world-", dir=save_path.parent) as temporary:
            staged_save = Path(temporary) / filename
            command = [
                binary_path,
                "--create",
                staged_save.relative_to(directory).as_posix(),
                "--map-gen-settings",
                str(factorio_config_path(directory, "map-gen-settings.json")),
                "--map-settings",
                str(factorio_config_path(directory, "map-settings.json")),
            ]
            await run_factorio_command(
                command, directory=directory,
                failure_label=f"Failed to create fresh Factorio world {filename}",
            )
            if not staged_save.is_file():
                raise RuntimeError(f"Factorio did not create the requested fresh world save: {filename}")
            try:
                # Publish the complete save without replacing a concurrent upload.
                save_path.hardlink_to(staged_save)
            except FileExistsError:
                raise FileExistsError(f"Cannot replace a Factorio save created during world generation: {filename}")

    @property
    def space_age_enabled(self) -> bool:
        if not (self.directory / "data" / "space-age").is_dir():
            return False
        mods = FactorioModList.load(self.directory / "mods" / FACTORIO_MOD_LIST)
        return mods.state_for("space-age") is not False

    async def _supports_exchange_command(self, command: ExchangeCommand) -> bool:
        if not self.yuki_bridge_enabled:
            return False
        if self._bridge_commands is None:
            response = await self.send_player_gated_rcon("/yuki capabilities", fail_when_gated=True)
            self._bridge_commands = bridge_commands(response)
        return command in self._bridge_commands

    async def _exchange_lua(self, expression: str, *, allow_disabling_achievements: bool) -> str:
        if not allow_disabling_achievements:
            raise MapExchangeConsentRequired("Console Lua can disable achievements. Explicit confirmation is required.")
        command = f"/silent-command rcon.print({expression})"
        # A fresh world asks for the same command twice before enabling console Lua.
        for _ in range(2):
            response = await self.send_player_gated_rcon(command, fail_when_gated=True)
            if response:
                return response
        raise RuntimeError("No map exchange response from Factorio.")

    async def import_map_exchange_string(
        self, raw_value: str, *, allow_disabling_achievements: bool = False,
    ) -> FactorioMapExchangeData:
        text = normalise_factorio_map_exchange_string(raw_value)
        async with self._map_exchange_lock:
            running = self.check_running()
            snapshot = self._bridge_map_snapshot if running else None
            if snapshot and snapshot.map_exchange_string == text and snapshot.exchange_settings is not None:
                return snapshot.exchange_settings
            if not running or await self._rcon_player_gate_block_reason() is not None:
                return await parse_offline(self.directory, text)
            if await self._supports_exchange_command("parse-map-exchange"):
                response = await self.send_player_gated_rcon(f"/yuki parse-map-exchange {text}", fail_when_gated=True)
                result = await run_blocking(bridge_result, response, "parse-map-exchange")
            else:
                response = await self._exchange_lua(
                    f"helpers.table_to_json(helpers.parse_map_exchange_string({json.dumps(text)}))",
                    allow_disabling_achievements=allow_disabling_achievements,
                )
                result = await run_blocking(exchange_object, response)
            return FactorioMapExchangeData.from_payload(result)

    def _invalidate_bridge_snapshot(self) -> None:
        """An outstanding request must not restore data from before this reset."""
        self._bridge_snapshot_revision += 1
        self._bridge_map_snapshot = None

    async def _request_bridge_snapshot(self, *, startup: bool = False) -> MapSnapshot:
        """Only the fixed, read-only startup request may run with zero players."""
        revision = self._bridge_snapshot_revision
        response = await self.send_player_gated_rcon(
            "/yuki map-exchange", check_player_gate=not startup, fail_when_gated=True, reconnect_on_failure=not startup,
        )
        if self._bridge_map_snapshot is not None:
            return self._bridge_map_snapshot
        result = await run_blocking(bridge_result, response, "map-exchange")
        # An event received while RCON was in flight takes precedence.
        if self._bridge_map_snapshot is None:
            if revision != self._bridge_snapshot_revision:
                raise RuntimeError("The map snapshot changed during export. Try again.")
            self._bridge_map_snapshot = MapSnapshot.model_validate(result)
        return self._bridge_map_snapshot

    async def _load_startup_bridge_snapshot(self) -> None:
        """An unchanged, auto-paused save can start without producing any events."""
        if self._bridge_map_snapshot is not None:
            return
        bridge = self._enabled_yuki_bridge()
        version = bridge.detect_version() if bridge else None
        if not version:
            return
        try:
            if _parse_factorio_version_text(version, label="Yuki Bridge version") < _BRIDGE_EXCHANGE_VERSION:
                return
            async with asyncio.timeout(_BRIDGE_STARTUP_TIMEOUT_SECONDS), self._map_exchange_lock:
                if self._bridge_map_snapshot is None:
                    await self._request_bridge_snapshot(startup=True)
        except TimeoutError:
            log.warning("Timed out reading the startup map snapshot for %s", self.name)
        except (RuntimeError, ValueError) as error:
            log.warning("Could not read the startup map snapshot for %s (%s)", self.name, type(error).__name__)

    async def export_map_exchange_string(self, *, allow_disabling_achievements: bool = False) -> str:
        async with self._map_exchange_lock:
            if not self.check_running():
                raise RuntimeError(f"{self.friendly} must be running for map exchange export.")
            if self._bridge_map_snapshot is not None:
                return self._bridge_map_snapshot.map_exchange_string
            if reason := await self._rcon_player_gate_block_reason():
                raise RuntimeError(reason)
            if await self._supports_exchange_command("map-exchange"):
                return (await self._request_bridge_snapshot()).map_exchange_string
            response = await self._exchange_lua(
                "game.get_map_exchange_string()", allow_disabling_achievements=allow_disabling_achievements,
            )
            return normalise_factorio_map_exchange_string(response)

    async def running_map_exchange_string(self) -> str:
        if not self.check_running():
            raise RuntimeError(f"{self.friendly} must be running to read its map generation settings.")
        if not self.yuki_bridge_enabled:
            raise RuntimeError(
                f"{self.friendly} requires {_FACTORIO_YUKI_BRIDGE_MOD_ID} 1.2.0 or newer to read running map settings."
            )
        if self._bridge_map_snapshot is None:
            raise RuntimeError(
                f"{self.friendly} has not received a map generation snapshot from {_FACTORIO_YUKI_BRIDGE_MOD_ID}."
            )
        return self._bridge_map_snapshot.map_exchange_string

    async def post_init(self) -> None:
        await super().post_init()
        self._activities.configure_providers()

    @property
    def console_actions(self) -> tuple[ConsoleAction, ...]:
        return self.available_console_actions(_FACTORIO_CONSOLE_ACTIONS)

    async def ensure_console_action_allowed(self, action: ConsoleAction) -> None:
        del action

    @property
    def yuki_bridge_enabled(self) -> bool:
        override = getattr(self, "_factorio_yuki_bridge_enabled", None)
        if isinstance(override, bool):
            return override
        return self._enabled_yuki_bridge() is not None

    def _enabled_yuki_bridge(self) -> Mod_Factorio | None:
        mod_manager = self.mods
        if mod_manager is None:
            return None
        for mod in mod_manager.list_mods(sort_by_added=False):
            if not isinstance(mod, Mod_Factorio) or not mod.server_loadable or not mod.cfg.enabled:
                continue
            if mod.factorio_mod_id.casefold() == _FACTORIO_YUKI_BRIDGE_MOD_ID:
                return mod
        return None

    @property
    def bridge_events_path(self) -> Path:
        return self.directory / _FACTORIO_YUKI_BRIDGE_EVENTS_PATH

    @property
    def bridge_events_tail_active(self) -> bool:
        tail: Tailer | None = getattr(self, "_bridge_events_tail", None)
        return tail is not None and tail.is_running

    @property
    def running_map_exchange_available(self) -> bool:
        return self.yuki_bridge_enabled and self._bridge_map_snapshot is not None

    @property
    def activity_providers(self) -> tuple[AppActivityProvider, ...]:
        self._activities.configure_providers()
        return super().activity_providers

    @property
    def relay_notice_player_death_enabled(self) -> bool | None:
        if not self.yuki_bridge_enabled:
            return None
        return super().relay_notice_player_death_enabled

    def apply_relay_notice_player_death_enabled(self, enabled: bool) -> None:
        if not self.yuki_bridge_enabled:
            raise ValueError(f"{self.friendly} requires {_FACTORIO_YUKI_BRIDGE_MOD_ID} for death notices.")
        super().apply_relay_notice_player_death_enabled(enabled)

    @property
    def relay_notice_progress_enabled(self) -> bool | None:
        if not self.yuki_bridge_enabled:
            return None
        return super().relay_notice_progress_enabled

    def apply_relay_notice_progress_enabled(self, enabled: bool) -> None:
        if not self.yuki_bridge_enabled:
            raise ValueError(
                f"{self.friendly} requires {_FACTORIO_YUKI_BRIDGE_MOD_ID} for {self.relay_progress_notice_term.lower()} notices."
            )
        super().apply_relay_notice_progress_enabled(enabled)

    @property
    def config_file_roots(self) -> tuple[AppConfigFileRoot, ...]:
        return (
            AppConfigFileRoot(
                id="server",
                label="Server Settings",
                path=factorio_config_path(self.directory, "server-settings.json"),
                kind=AppConfigFileKind.GAME,
                mode=ConfigRootMode.FILE,
                suffixes=frozenset[str]({".json"}),
            ),
            AppConfigFileRoot(
                id="map-settings",
                label="Map Settings",
                path=factorio_config_path(self.directory, "map-settings.json"),
                kind=AppConfigFileKind.GAME,
                mode=ConfigRootMode.FILE,
                suffixes=frozenset[str]({".json"}),
                read_power_level_override=FACTORIO_GENERATION_ACCESS_LEVEL,
                write_power_level_override=FACTORIO_GENERATION_ACCESS_LEVEL,
            ),
            AppConfigFileRoot(
                id="map-gen-settings",
                label="Map Gen Settings",
                path=factorio_config_path(self.directory, "map-gen-settings.json"),
                kind=AppConfigFileKind.GAME,
                mode=ConfigRootMode.FILE,
                suffixes=frozenset[str]({".json"}),
                read_power_level_override=FACTORIO_GENERATION_ACCESS_LEVEL,
                write_power_level_override=FACTORIO_GENERATION_ACCESS_LEVEL,
            ),
        )

    @property
    def save_file_roots(self) -> tuple[AppSaveRoot, ...]:
        return (
            AppSaveRoot(
                id="saves",
                label="Saves",
                path=self.directory / "saves",
                mode=AppSaveRootMode.CHILDREN,
                recursive=False,
                suffixes=frozenset[str]({".zip"}),
                include_files=True,
                include_directories=False,
            ),
        )

    save_policy = SavePolicy(format=SaveFormat.ARCHIVE, extensions=(".zip",), setting_key="factorio_save_selection")

    def list_save_files(self) -> tuple[AppSaveEntry, ...]:
        root, = self.save_file_roots
        entries: list[AppSaveEntry] = []
        for path, info in _factorio_saves(root.path, include_temporary=True):
            role = _save_kind(path.name)
            temporary = role is SaveKind.TEMPORARY
            entries.append(describe_app_save_path(
                root=root, path=path, relative_path=path.name, role=role, info=info,
                selection=None if temporary else _factorio_save_selection(path.name),
                warning=_FACTORIO_TEMPORARY_SAVE_WARNING if temporary else None,
            ))
        entries.sort(key=lambda entry: _save_name_key(entry.label))
        return tuple(entries)

    def configured_save_ids(self, entries: Sequence[AppSaveEntry]) -> frozenset[str]:
        # Older installations can explicitly target a temporary filename.
        cfg: App_Config | None = getattr(self, "cfg", None)
        if cfg is None or cfg.factorio_create_fresh_world or cfg.factorio_save_file is None:
            return super().configured_save_ids(entries)
        selected = _normalise_factorio_save_filename(cfg.factorio_save_file)
        return frozenset(entry.id for entry in entries if entry.label == selected)

    def prepare_save_import(self, files: tuple[Path, ...]) -> PreparedSave:
        source, = files
        name = _permanent_save_filename(source.name)
        with open_save_archive(source) as (archive, entries):
            save_archive_root(entries, frozenset({"level.dat", "level-init.dat"}))
            if archive.testzip() is not None:
                raise ValueError("Factorio save archive is corrupt.")
        root, = self.save_file_roots
        target = root.path / name
        require_save_path(self.directory, target)
        return file_import(self.directory, {target: (source, root.entry_id(name))})

    async def _prepare_start_save(self) -> str:
        """Resolve the configured save or generate it using the current mods and settings."""
        selected_save_file = self.cfg.factorio_save_file
        if selected_save_file is not None:
            selected_save_file = _normalise_factorio_save_filename(selected_save_file)
        if self.cfg.factorio_create_fresh_world:
            if selected_save_file is None:
                raise ValueError("A fresh Factorio world requires a save filename.")
            await self._create_fresh_world(selected_save_file)
            if self.cfg.factorio_save_file != selected_save_file or not self.cfg.factorio_create_fresh_world:
                raise SettingsConflictError("The save selection changed during world generation. Start again to use it.")
            self.cfg.factorio_create_fresh_world = False
            if self.settings is not None and isinstance(self.settings.app, Factorio_Settings):
                self.settings.app.load_save_selection()
            self.persist_instance_config_overrides()

        if selected_save_file is not None:
            selected_save_path = self.directory / "saves" / selected_save_file
            require_save_path(self.directory, selected_save_path)
            if not selected_save_path.is_file(follow_symlinks=False):
                raise FileNotFoundError(f"Selected Factorio save does not exist: {selected_save_file}")
            return selected_save_file
        # Resolve Latest explicitly so an interrupted write can never win by timestamp.
        return await run_blocking_owned(self._latest_save)

    def _latest_save(self) -> str:
        latest = min(
            _factorio_saves(self.directory / "saves"),
            key=lambda item: (-item[1].st_mtime_ns, _save_name_key(item[0].name)),
            default=None,
        )
        if latest is None:
            raise FileNotFoundError("No Factorio saves are available. Upload a save or select Create Fresh World in Settings.")
        return latest[0].name

    async def start(self) -> bool:
        log.info(f"{__name__}.start")
        _ensure_factorio_binary_executable(self.directory / _factorio_platform_build().binary_path)
        self._startup_error = None

        selected_save_file = await self._prepare_start_save()
        self.cmd_start = self._factorio_start_command(
            factorio_server_settings_path(self.directory),
            save_file=selected_save_file,
            game_port=_factorio_game_port(self.cfg.join_port),
        )

        self._invalidate_bridge_snapshot()
        self._bridge_commands = None
        if self.yuki_bridge_enabled:
            self._reset_bridge_events_file()

        wait_count = 10
        while self._lock.exists() and wait_count >= 0:
            wait_count -= 1
            await asyncio.sleep(1)

        await self._std_launch()
        await self._start_runtime()
        return True

    async def _start_readers(self) -> None:
        if self.server_log and self.server_log.exists():
            File_Utils.link(self.server_log, self.file_stdout.with_name(self.server_log.name))

        if self.process and self.process.stdout:
            log.debug(f"{self.name} Tailing: Process")
            self._tail = Tailer(self._startup_tail_ready, self.process.stdout, self.file_stdout)
        elif self.server_log:
            log.debug(f"{self.name} Tailing: server log")
            self._tail = Tailer(self._startup_tail_ready, self.server_log, self.file_stdout)
        else:
            raise SystemError("No Log to be passed to Tailer")
        self._players.prepare_start()
        await self._tail.start(self._tail_machers, wait_for_app=False)
        await self._start_bridge_events_tail()

    async def _check_startup_process(self) -> None:
        if not self.check_running():
            await self._drain_stderr_task()
            detail = self._startup_error or "process exited during startup"
            raise RuntimeError(f"Factorio startup failed: {detail}")
        if self._startup_error is not None:
            raise RuntimeError(f"Factorio startup failed: {self._startup_error}")

    async def _wait_for_startup_ready(self) -> None:
        setup_task = asyncio.create_task(self._relay.setup())
        try:
            await self._check_startup_process()
            while not setup_task.done():
                await asyncio.wait({setup_task}, timeout=0.2)
                await self._check_startup_process()
            await setup_task
            if self.bridge_events_tail_active:
                await self._load_startup_bridge_snapshot()
                await self._check_startup_process()
        except BaseException:
            setup_task.cancel()
            await asyncio.gather(setup_task, return_exceptions=True)
            raise

    def _startup_tail_ready(self) -> bool:
        return self.process is not None

    def _reset_bridge_events_file(self) -> None:
        # Never replay another save's events if the old stream cannot be removed.
        self.bridge_events_path.unlink(missing_ok=True)

    async def _start_bridge_events_tail(self) -> None:
        if not self.yuki_bridge_enabled:
            return
        if self._bridge_events_tail is not None:
            return
        log.debug("%s Tailing: yuki bridge events", self.name)
        self._bridge_events_tail = Tailer(self._startup_tail_ready, self.bridge_events_path, event_stream=True)
        await self._bridge_events_tail.start(self._bridge_tail_matchers, wait_for_app=False)

    async def _stop_bridge_events_tail(self) -> None:
        tail, self._bridge_events_tail = self._bridge_events_tail, None
        if tail is not None:
            await tail.stop()

    async def _close_runtime_io(self) -> None:
        try:
            await self._stop_bridge_events_tail()
        finally:
            self._invalidate_bridge_snapshot()
            self._bridge_commands = None
            await super()._close_runtime_io()

    async def stop(self) -> bool:
        log.info(f"{__name__}.stop")
        try:
            await self._stop_runtime_services()
            if not await self._request_graceful_process_stop():
                if await self._request_stop_save():
                    await asyncio.sleep(_FACTORIO_STOP_SAVE_GRACE_SECONDS)
                await self._terminate()
        finally:
            await self._close_runtime_io()
        await self._remove_lock()
        return True

    async def _remove_lock(self) -> None:
        await asyncio.sleep(0.5)
        File_Utils.remove(self._lock, silent=True, resolve=True)

    async def _request_graceful_process_stop(self) -> bool:
        process = self.process
        if process is None:
            return False
        if process.poll() is not None:
            await self._drain_stderr_task()
            if self.process is process:
                self.process = None
            return True

        log.info(
            "Requesting graceful Factorio shutdown for %s with SIGINT; timeout=%ss",
            self.name,
            _FACTORIO_GRACEFUL_STOP_TIMEOUT_SECONDS,
        )
        try:
            process.send_signal(signal.SIGINT)
            await run_blocking(process.wait, _FACTORIO_GRACEFUL_STOP_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            log.warning(
                "%s did not stop after SIGINT within %ss.",
                self.name,
                _FACTORIO_GRACEFUL_STOP_TIMEOUT_SECONDS,
            )
            return False
        except ProcessLookupError:
            log.info("%s process exited before SIGINT could be delivered.", self.name)
        except Exception:
            log.exception("Failed to request graceful Factorio shutdown for %s.", self.name)
            return False

        await self._drain_stderr_task()
        if self.process is process:
            self.process = None
        log.info("%s stopped gracefully after SIGINT.", self.name)
        return True

    async def _request_stop_save(self) -> bool:
        save_requested = False
        ok: str | None = None
        if self._relay.is_connected:
            ok = await self.send_player_gated_rcon(
                "/server-save",
                reconnect_on_failure=False,
                check_player_gate=False,
            )
            save_requested = ok is not None
        if not ok:
            if self.process and self.process.stdin:
                log.debug("Falling back to stdin")
                try:
                    self.process.stdin.write("/server-save\n")
                    self.process.stdin.flush()
                    save_requested = True
                except (BrokenPipeError, OSError, ValueError) as xcp:
                    log.warning("Factorio stdin save fallback failed for %s: %s", self.name, xcp)
        return save_requested

    async def kill(self) -> bool:
        await super().kill()
        await self._remove_lock()
        return True

    async def player_count(self) -> tuple[int, int] | None:
        return await self._players.count()

    def connected_player_names(self) -> tuple[str, ...]:
        return self._players.connected_player_names()

    async def _rcon_player_gate_block_reason(self) -> str | None:
        try:
            gate_enabled = self.rcon_requires_online_players_enabled
        except AttributeError:
            gate_enabled = False
        if gate_enabled is not True:
            return None
        player_snapshot = await self.player_count()
        if player_snapshot is None:
            return f"{self.friendly} player count is unavailable, so RCON commands are currently gated."
        online_players, _player_capacity = player_snapshot
        if online_players > 0:
            return None
        return f"{self.friendly} has no players online, so RCON commands are currently gated."

    @overload
    async def send_player_gated_rcon(
        self,
        command: str,
        *,
        reconnect_on_failure: bool = True,
        fail_when_gated: bool = False,
        check_player_gate: bool = True,
    ) -> str | None: ...

    @overload
    async def send_player_gated_rcon(
        self,
        command: dict[str, str],
        *,
        reconnect_on_failure: bool = True,
        fail_when_gated: bool = False,
        check_player_gate: bool = True,
    ) -> dict[str, str | None] | None: ...

    async def send_player_gated_rcon(
        self,
        command: FactorioRconCommand,
        *,
        reconnect_on_failure: bool = True,
        fail_when_gated: bool = False,
        check_player_gate: bool = True,
    ) -> FactorioRconResponse:
        if check_player_gate:
            block_reason = await self._rcon_player_gate_block_reason()
            if block_reason is not None:
                if fail_when_gated:
                    raise RuntimeError(block_reason)
                log.debug("Skipping Factorio RCON command for %s: %s", getattr(self, "name", "unknown"), block_reason)
                return None
        if reconnect_on_failure:
            return await self._relay.send(command)
        return await self._relay.send(command, reconnect_on_failure=False)

    def detect_installed_version(self) -> AppVersion | None:
        return detect_factorio_version(directory=self.directory)

    @property
    def version_source(self) -> AppVersionSource:
        return AppVersionSource.INSTALLED_FILES


class Factorio_Updater(Update_Manager):
    _release_cache = ReleaseCache[tuple[AppUpdateBranchState, ...]]()
    _scope_update_locks: dict[str, threading.Lock] = {}
    _scope_update_locks_guard = threading.Lock()

    def __init__(self, app: UpdateManagerApp) -> None:
        super().__init__(app)
        self._held_scope_update_lock: threading.Lock | None = None

    def _cached_releases(self, max_age_seconds: int) -> ReleaseListing | None:
        return self._release_cache.cached(max_age_seconds)

    async def _discover(self) -> ReleaseListing:
        Factorio.require_supported_platform()
        return await self._release_cache.fetch(self._headless_releases, name="factorio-headless-releases")

    async def _headless_releases(self) -> tuple[AppUpdateBranchState, ...]:
        versions = await self.fetch_latest_versions()
        return tuple(
            AppUpdateBranchState(branch_id=branch.value, label=branch.display_label, version=factorio_version_text(version))
            for branch, version in versions.items()
        )

    def info(self) -> AppUpdateInfo:
        config = self._factorio_update_config()
        installed = config.installed_branch
        version = factorio_base_version(self.app.directory)
        branches: list[AppUpdateBranchState] = []
        for branch, verify_blocked in self._review_branches(installed):
            if branch.version is None:
                raise ValueError("Missing Factorio release version.")
            available = _parse_factorio_version_text(branch.version, label="Factorio release")
            branches.append(branch.model_copy(update={
                "confirm_downgrade": version is not None and available < version,
                "verify_blocked": verify_blocked,
            }))
        return AppUpdateInfo(
            provider_kind=AppUpdateProviderKind.FACTORIO, provider_label="Factorio.com",
            selected_branch_id=config.selected_branch.value, branches=tuple(branches),
            installed_version=factorio_version_text(version) if version is not None else None,
            installed_branch_id=installed.value if installed is not None else None,
            recovery_required=self.app.update_guard.required,
        )

    def _reserve_provider(self, kind: AppUpdateOperationKind) -> None:
        Factorio.require_supported_platform()
        self._held_scope_update_lock = self._acquire_scope_update_lock(kind)

    def _acquire_scope_update_lock(self, kind: AppUpdateOperationKind) -> threading.Lock:
        scope = self.app.scope
        with self._scope_update_locks_guard:
            scope_update_lock = self._scope_update_locks.setdefault(scope, threading.Lock())
        if scope_update_lock.acquire(blocking=False):
            return scope_update_lock
        raise RuntimeError(
            f"Another Factorio {kind.value} operation is already in progress for scope `{scope}`."
        )

    def _release_provider(self) -> None:
        if self._held_scope_update_lock is not None:
            self._held_scope_update_lock.release()
            self._held_scope_update_lock = None

    async def _execute(
        self, kind: AppUpdateOperationKind, branch: AppUpdateBranchState, target: AppUpdateTarget,
    ) -> AppUpdateOperationResult:
        del target
        channel = FactorioUpdateBranch(branch.branch_id)
        version = branch.version
        if version is None:
            raise ValueError("Missing Factorio release version.")
        config = self._factorio_update_config()
        previous = self._installation_before_operation
        if (
            kind is AppUpdateOperationKind.UPDATE
            and not previous.recovery_required
            and previous.installed_version == version
            and config.installed_branch is channel
            and config.selected_branch is channel
            and (self.app.directory / _factorio_platform_build().binary_path).is_file()
        ):
            return AppUpdateOperationResult(
                kind=kind, message=f"{self.app.friendly} is already on {channel.display_label} {version}.",
                version_text=version,
            )

        self._append_log(f"Selected {channel.display_label} release: {version}")
        archive_path = await self.download_release(branch=channel, version_text=version)
        try:
            self._update_running_status(
                summary="Installing release...", detail=f"Extracting {archive_path.name}.", progress_percent=80.0,
            )
            # File replacement must finish before releasing its archive or scope lock.
            install_task = asyncio.create_task(run_blocking(self._install_release_archive, archive_path, version))
            installation_cancelled = await wait_with_deferred_cancellation(install_task)
        finally:
            File_Utils.remove(archive_path, silent=True, resolve=False)

        settings = config
        if kind is AppUpdateOperationKind.UPDATE:
            settings = config.model_copy(update={"installed_branch": channel, "selected_branch": channel})
        self._commit_installation(kind, AppVersion(main=version), settings)
        if kind is AppUpdateOperationKind.VERIFY:
            message = f"Verified {self.app.friendly} on {channel.display_label} by reinstalling {version}."
        else:
            message = f"Updated {self.app.friendly} on {channel.display_label} to {version}."
        if installation_cancelled:
            self._finish_operation(
                state=AppUpdateState.SUCCEEDED, summary=message, resulting_version=version,
            )
            raise asyncio.CancelledError
        return AppUpdateOperationResult(
            kind=kind, message=message, version_text=version,
        )

    async def download_release(self, *, branch: FactorioUpdateBranch, version_text: str) -> Path:
        version_text = normalise_factorio_download_version(version_text)
        archive_path = _factorio_download_archive_path(tmp_dir=config.DIR_TMP, branch=branch, version_text=version_text)
        self._append_log(f"Downloading {_factorio_download_url(version_text)}")

        def report(downloaded_bytes: int, total_bytes: int | None) -> None:
            progress_percent = 40.0
            detail = f"Downloaded {downloaded_bytes} bytes."
            if total_bytes is not None and total_bytes > 0:
                ratio = min(1.0, downloaded_bytes / total_bytes)
                progress_percent = 15.0 + ratio * 55.0
                detail = f"Downloaded {downloaded_bytes} of {total_bytes} bytes ({ratio * 100.0:.2f}%)."
            self._update_running_status(
                summary=f"Downloading {branch.display_label.lower()} release...",
                detail=detail,
                progress_percent=progress_percent,
            )

        await download_factorio_release(archive_path, version_text=version_text, progress=report)
        self._append_log(f"Downloaded archive: {archive_path.name}")
        return archive_path

    fetch_latest_versions = staticmethod(fetch_factorio_releases)

    _extract_archive_root = staticmethod(extract_factorio_release)

    @classmethod
    def _overlay_directory(cls, source_root: Path, target_root: Path) -> None:
        """Move staged files into place while preserving files outside the release."""
        for source in source_root.iterdir():
            target = target_root / source.name
            if target.is_symlink():
                raise ValueError(f"Cannot install a Factorio release over a symbolic link: {target}")
            if source.info.is_dir() and target.is_dir():
                cls._overlay_directory(source, target)
            else:
                source.move(target)

    def _install_release_archive(self, archive_path: Path, version: str) -> None:
        binary_path = _factorio_platform_build().binary_path
        # Stage on the installation volume so replacements normally need only a rename.
        with tempfile.TemporaryDirectory(dir=self.app.directory, prefix=".yukibot-factorio-update-") as temp_dir:
            staging_dir = Path(temp_dir)
            extracted_root = self._extract_archive_root(archive_path, staging_dir)
            _ensure_factorio_binary_executable(extracted_root / binary_path)
            require_factorio_release(extracted_root, version)
            self.app.update_guard.begin()
            self._overlay_directory(extracted_root, self.app.directory)
        self._apply_directory_ownership(self.app.directory)
        self._append_log(f"Installed archive into {self.app.directory}")

    def _factorio_update_config(self) -> FactorioUpdateConfig:
        update_config = self.app.cfg.factorio_update
        if update_config is None:
            return FactorioUpdateConfig()
        return update_config

    def _append_log(self, line: str) -> None:
        clean_line = line.strip()
        if not clean_line:
            return
        with self._state_lock:
            self._log_tail.append(clean_line)

    def _update_running_status(self, *, summary: str, detail: str | None, progress_percent: float | None) -> None:
        with self._state_lock:
            if self._status.state is not AppUpdateState.RUNNING:
                return
            self._status = replace(
                self._status,
                summary=summary,
                detail=detail,
                progress_percent=progress_percent,
            )

    @staticmethod
    def _apply_directory_ownership(root: Path) -> None:
        uid, gid = _owner_group()
        for pointer in chain((root,), root.rglob("*")):
            current = pointer.lstat()
            if stat.S_ISLNK(current.st_mode) or (current.st_uid == uid and current.st_gid == gid):
                continue
            os.chown(pointer, uid, gid, follow_symlinks=False)


class Receiver(AM_Receiver):
    def __init__(self, app: Factorio) -> None:
        super().__init__()
        self.app = app
        self._chat_lock = asyncio.Lock()

    async def send(self, payload: App_Bound) -> None:
        base_content = payload.content_for_app(self.app) if hasattr(payload, "content_for_app") else payload.content
        content = OutboundRelayFormatter.format_payload(
            payload,
            RelayOutboundFormatOptions(
                base_content=base_content,
                reference_renderer=render_plain_reference_prefix,
            ),
        )
        alias = " ".join(payload.alias.strip().splitlines())
        content = " ".join(content.strip().splitlines())
        if not alias or not content:
            raise ValueError("Factorio outbound relay requires a speaker and message.")
        app_config = getattr(self.app, "cfg", None)
        use_shout = getattr(app_config, "factorio_chat_relay_use_shout", True)
        speaker = None
        if use_shout and self.app.yuki_bridge_enabled:
            speaker, _ = utf_8_decode(alias.replace("|", "/").encode()[:_BRIDGE_SPEAKER_BYTES])
        async with self._chat_lock:
            for chunk in _factorio_chat_chunks(content):
                if speaker:
                    response = await self.app.send_player_gated_rcon(f"/yuki say {speaker}|{chunk}")
                    if not _factorio_command_failed(response):
                        continue
                message = f"{alias}: {chunk}".replace('"', "'")
                if use_shout:
                    response = await self.app.send_player_gated_rcon(f"/shout {message}")
                    if not _factorio_command_failed(response):
                        continue
                literal = json.dumps(message, ensure_ascii=False)
                await self.app.send_player_gated_rcon(
                    f"/silent-command game.print({literal}, {{skip=defines.print_skip.never}})"
                )


def _render_factorio_research_name(raw_name: str) -> str:
    return humanise_mod_identifier(raw_name.strip(), split_single_camel=True)


def _factorio_bridge_research_name(payload: Mapping[str, object]) -> str | None:
    if payload.get("kind") != "research_finished":
        return None
    raw_technology = payload.get("technology")
    if not isinstance(raw_technology, str) or not raw_technology.strip():
        return None
    research_name = _render_factorio_research_name(raw_technology)
    raw_level = payload.get("level")
    if isinstance(raw_level, int) and raw_level > 1 and not research_name.endswith(f" {raw_level}"):
        return f"{research_name} {raw_level}"
    return research_name


def _parse_factorio_bridge_event_payload(line: str, *, include_wrapped_event: bool) -> Mapping[str, object] | None:
    clean_line = line.strip()
    if clean_line.startswith("{"):
        payload_text = clean_line
    elif include_wrapped_event and (match := _FACTORIO_YUKI_BRIDGE_EVENT_RE.search(clean_line)) is not None:
        payload_text = match.group("payload")
    else:
        return None
    try:
        payload = _optional_mapping(cast(object, json.loads(payload_text)))
    except (ValueError, RecursionError):
        return None
    return payload


def _is_factorio_player_join_event(payload: Mapping[str, object]) -> bool:
    name = payload.get("event") or payload.get("event_name") or payload.get("name") or payload.get("kind")
    return isinstance(name, str) and name.strip().casefold() == _FACTORIO_PLAYER_JOIN_EVENT_NAME


def _parse_factorio_research_name(line: str, *, include_wrapped_bridge_event: bool = True) -> str | None:
    if match := _FACTORIO_RESEARCH_FINISHED_RE.search(line):
        return _render_factorio_research_name(match.group("research"))
    payload = _parse_factorio_bridge_event_payload(line, include_wrapped_event=include_wrapped_bridge_event)
    return None if payload is None else _factorio_bridge_research_name(payload)


def _parse_factorio_map_age(text: str) -> FactorioMapAge | None:
    total_seconds = 0.0
    found_any = False
    for match in _FACTORIO_MAP_AGE_PART_RE.finditer(text):
        value = float(match.group("value"))
        unit = match.group("unit").casefold()
        if unit.startswith("d"):
            total_seconds += value * 86_400
        elif unit.startswith("h"):
            total_seconds += value * 3_600
        elif unit.startswith("m"):
            total_seconds += value * 60
        else:
            total_seconds += value
        found_any = True
    if not found_any:
        return None
    return FactorioMapAge(total_seconds=int(total_seconds))


def _parse_factorio_evolution(text: str) -> FactorioEvolution | None:
    match = _FACTORIO_EVOLUTION_FACTOR_RE.search(text)
    if match is None:
        return None
    raw_factor = float(match.group("value"))
    factor = raw_factor / 100.0 if raw_factor > 1.0 else raw_factor
    return FactorioEvolution(factor=max(0.0, min(1.0, factor)))


def _optional_mapping(value: object) -> Mapping[str, object] | None:
    if isinstance(value, Mapping):
        return cast(Mapping[str, object], value)
    return None


def _normalise_factorio_bridge_evolution(value: object) -> FactorioEvolution | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= 1:
        return None
    return FactorioEvolution(factor=float(value))


def _factorio_bridge_surface_name(surface_payload: Mapping[str, object]) -> str | None:
    raw_name = surface_payload.get("name")
    if isinstance(raw_name, str) and raw_name.strip():
        return humanise_mod_identifier(raw_name.strip(), split_single_camel=True)
    raw_planet = surface_payload.get("planet")
    if isinstance(raw_planet, str) and raw_planet.strip():
        return humanise_mod_identifier(raw_planet.strip(), split_single_camel=True)
    return None


def _factorio_bridge_surface_evolution(entry: object) -> FactorioSurfaceEvolution | None:
    surface_entry = _optional_mapping(entry)
    if surface_entry is None:
        return None
    surface_payload = _optional_mapping(surface_entry.get("surface"))
    evolution_payload = _optional_mapping(surface_entry.get("evolution"))
    if surface_payload is None or evolution_payload is None:
        return None
    surface_name = _factorio_bridge_surface_name(surface_payload)
    if surface_name is None:
        return None
    evolution = _normalise_factorio_bridge_evolution(evolution_payload.get("total"))
    if evolution is None:
        return None
    return FactorioSurfaceEvolution(surface_name, evolution)


def _factorio_bridge_evolution_snapshot(payload: Mapping[str, object]) -> FactorioActivitySnapshot | None:
    if payload.get("kind") != "evolution":
        return None
    raw_surfaces = payload.get("surfaces")
    if not isinstance(raw_surfaces, list):
        return None
    surface_evolutions = tuple(
        surface_evolution
        for item in cast(list[object], raw_surfaces)
        if (surface_evolution := _factorio_bridge_surface_evolution(item)) is not None
    )
    if not surface_evolutions:
        return None
    ordered_evolutions = tuple(sorted(surface_evolutions, key=_surface_evolution_sort_key))
    return FactorioActivitySnapshot(
        primary_evolution=ordered_evolutions[0].evolution,
        surface_evolutions=ordered_evolutions,
    )


def _parse_factorio_bridge_evolution_snapshot(text: str) -> FactorioActivitySnapshot | None:
    payload = _parse_factorio_bridge_event_payload(text, include_wrapped_event=False)
    if payload is None:
        return None
    if payload.get("kind") == "command_result":
        if payload.get("ok") is not True or payload.get("command") != "evolution":
            return None
        payload = _optional_mapping(payload.get("result"))
        if payload is None:
            return None
    return _factorio_bridge_evolution_snapshot(payload)


def _factorio_bridge_map_snapshot(payload: Mapping[str, object]) -> MapSnapshot | None:
    if "map_exchange_string" in payload or "exchange_settings" in payload:
        return MapSnapshot.model_validate(payload)
    # Bridges before 1.3 only published surface strings. Nauvis is the closest available match.
    raw_surfaces = payload.get("surfaces")
    if not isinstance(raw_surfaces, list):
        return None
    for raw_surface in cast(list[object], raw_surfaces):
        surface_entry = _optional_mapping(raw_surface)
        if surface_entry is None:
            continue
        surface = _optional_mapping(surface_entry.get("surface"))
        raw_surface_name = None if surface is None else surface.get("name")
        if not isinstance(raw_surface_name, str) or raw_surface_name.strip().casefold() != "nauvis":
            continue
        return MapSnapshot.model_validate(surface_entry)
    return None


def _normalise_factorio_surface_name(raw_name: str) -> str:
    return raw_name.strip().strip("\"'[]()")


def _surface_evolution_sort_key(surface_evolution: FactorioSurfaceEvolution) -> tuple[int, str]:
    surface_name = surface_evolution.surface_name.casefold()
    return (0 if surface_name == "nauvis" else 1, surface_name)


def _parse_factorio_surface_evolutions(text: str) -> tuple[FactorioSurfaceEvolution, ...]:
    evolutions_by_surface: dict[str, FactorioSurfaceEvolution] = {}
    pending_surface_name: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        inline_match = _FACTORIO_INLINE_SURFACE_EVOLUTION_RE.match(line)
        if inline_match is not None:
            surface_name = _normalise_factorio_surface_name(inline_match.group("surface"))
            evolution = _parse_factorio_evolution(line)
            if surface_name and evolution is not None:
                evolutions_by_surface[surface_name.casefold()] = FactorioSurfaceEvolution(surface_name, evolution)
            pending_surface_name = None
            continue
        header_match = _FACTORIO_SURFACE_HEADER_RE.match(line)
        if header_match is not None:
            surface_name = _normalise_factorio_surface_name(header_match.group("surface"))
            pending_surface_name = surface_name or None
            continue
        if pending_surface_name is None:
            continue
        evolution = _parse_factorio_evolution(line)
        if evolution is None:
            continue
        evolutions_by_surface[pending_surface_name.casefold()] = FactorioSurfaceEvolution(pending_surface_name, evolution)
        pending_surface_name = None
    return tuple(sorted(evolutions_by_surface.values(), key=_surface_evolution_sort_key))


def _factorio_chat_chunks(content: str) -> Iterator[str]:
    """Carry incomplete UTF-8 characters into the next bridge message."""
    data = content.encode()
    if len(data) <= _BRIDGE_MESSAGE_BYTES:
        yield content
        return
    offset = 0
    while offset < len(data):
        chunk, consumed = utf_8_decode(data[offset:offset + _BRIDGE_MESSAGE_BYTES])
        # Factorio trims command tails. Carry separators forward with the next word.
        trimmed = chunk.rstrip(" \t") or chunk
        yield trimmed
        offset += consumed - (len(chunk) - len(trimmed))


def _factorio_command_failed(response: str | None) -> bool:
    if response is None:
        return False
    payload = _parse_factorio_bridge_event_payload(response, include_wrapped_event=False)
    if payload is not None and payload.get("kind") == "command_result":
        return payload.get("ok") is not True
    return _FACTORIO_COMMAND_FAILURE_RE.search(response) is not None


class FactorioActivities:
    _POLL_INTERVAL_SECONDS = 15.0

    def __init__(self, app: "Factorio") -> None:
        self.app: Factorio = app
        self.snapshot: FactorioActivitySnapshot = FactorioActivitySnapshot()
        self._map_age_provider = Provider_FactorioMapAge(app)
        self._evolution_provider = Provider_FactorioEvolution(app)
        self.configure_providers()
        self._task: asyncio.Task[None] | None = None

    def configure_providers(self) -> None:
        providers: list[AppActivityProvider["Factorio"]] = [self._map_age_provider]
        if self.app.yuki_bridge_enabled:
            providers.append(self._evolution_provider)
        self.app.set_activity_providers(tuple(providers))

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self.snapshot = FactorioActivitySnapshot()
        self.configure_providers()
        self.app.register_enabled_activity_providers()
        self._task = asyncio.create_task(self._poll())

    async def stop(self) -> None:
        self.app.deregister_activity_providers()
        self.snapshot = FactorioActivitySnapshot()
        await self.app._cancel_background_task(self._task, label="activity task")
        self._task = None

    def update_evolution_snapshot(self, snapshot: FactorioActivitySnapshot) -> None:
        self.snapshot = FactorioActivitySnapshot(
            map_age=self.snapshot.map_age,
            primary_evolution=snapshot.primary_evolution,
            surface_evolutions=snapshot.surface_evolutions,
        )

    async def _poll(self) -> None:
        while self.app.check_running() and not config.IS_SHUTTINGDOWN:
            self.configure_providers()
            commands: dict[str, str] = {"time": "/time"}
            bridge_enabled = self.app.yuki_bridge_enabled
            if bridge_enabled:
                commands["evolution"] = f"/yuki evolution {_BRIDGE_ACTIVITY_FORCE}"
            responses = await self.app.send_player_gated_rcon(commands)
            if isinstance(responses, dict):
                map_age = _parse_factorio_map_age(responses.get("time") or "")
                primary_evolution: FactorioEvolution | None = None
                surface_evolutions: tuple[FactorioSurfaceEvolution, ...] = ()
                if bridge_enabled and self.app.bridge_events_tail_active:
                    primary_evolution = self.snapshot.primary_evolution
                    surface_evolutions = self.snapshot.surface_evolutions
                elif bridge_enabled:
                    evolution_response = responses.get("evolution") or ""
                    evolution_snapshot = _parse_factorio_bridge_evolution_snapshot(evolution_response)
                    if evolution_snapshot is None:
                        fallback_surface_evolutions = _parse_factorio_surface_evolutions(evolution_response)
                        if fallback_surface_evolutions:
                            evolution_snapshot = FactorioActivitySnapshot(
                                primary_evolution=fallback_surface_evolutions[0].evolution,
                                surface_evolutions=fallback_surface_evolutions,
                            )
                    if evolution_snapshot is not None:
                        primary_evolution = evolution_snapshot.primary_evolution
                        surface_evolutions = evolution_snapshot.surface_evolutions
                self.snapshot = FactorioActivitySnapshot(
                    map_age=map_age or self.snapshot.map_age,
                    primary_evolution=primary_evolution if bridge_enabled else None,
                    surface_evolutions=surface_evolutions if bridge_enabled else (),
                )
            await asyncio.sleep(self._POLL_INTERVAL_SECONDS)


class Provider_FactorioMapAge(AppActivityProvider["Factorio"]):
    metadata = AppActivityProviderMetadata(provider_id="map_age", label="Map Age")

    async def get(self) -> str | None:
        map_age = self.app._activities.snapshot.map_age
        if map_age is None:
            return None
        return map_age.activity_text()


class Provider_FactorioEvolution(AppActivityProvider["Factorio"]):
    metadata = AppActivityProviderMetadata(provider_id="evolution", label="Evolution")

    async def get(self) -> str | None:
        if not self.app.yuki_bridge_enabled:
            return None
        evolution = self.app._activities.snapshot.primary_evolution
        if evolution is None:
            return None
        return evolution.activity_text()

    async def detail(self) -> str | None:
        if not self.app.yuki_bridge_enabled:
            return None
        surface_evolutions = self.app._activities.snapshot.surface_evolutions
        if not surface_evolutions:
            return None
        return "\n".join(surface_evolution.detail_text() for surface_evolution in surface_evolutions)


class Matchers:
    def __init__(self, app: Factorio):
        self.app = app
        if not hasattr(app, "_bridge_tail_matchers"):
            app._bridge_tail_matchers = set()
        app._tail_machers.add(self.match_chat)
        app._tail_machers.add(self.match_death)
        app._tail_machers.add(self.match_error)
        app._tail_machers.add(self.match_player_session)
        app._tail_machers.add(self.match_research)
        app._bridge_tail_matchers.add(self.match_bridge_event)

    async def match_chat(self, line: str) -> None:
        if match := _FACTORIO_CHAT_RE.match(line):
            player, msg = match.groups()
            if not msg.startswith(self.app.cfg.chat_ignore_symbol):
                DC_Relay.add(DC_Bound(self.app, msg, player))

    async def match_death(self, line: str) -> None:
        if (match := _FACTORIO_DEATH_RE.match(line)) and self.app.relay_notice_player_death_enabled is True:
            mode, player, cause = match.groups()
            detail_text = cause.replace("-", " ").title()
            if mode == "PVE":
                detail_text = f"died to {detail_text}" if cause else "died"
                death_kind = GameDeathKind.PVE
            elif mode == "PVP":
                detail_text = f"killed by {detail_text}" if cause else "killed by another player"
                death_kind = GameDeathKind.PVP
            else:
                death_kind = GameDeathKind.UNKNOWN
            notice = GameDeathNotice(
                death_kind=death_kind,
                detail_text=detail_text,
                source=RelayNoticeSource.APP_LOG,
            )
            self._relay_death_notice(player=player, notice=notice)

    async def match_error(self, line: str) -> None:
        if match := _FACTORIO_ERROR_RE.search(line):
            source = match.group("source").strip()
            message = match.group("message").strip()
            self.app._startup_error = f"{source}: {message}"
            log.warning("Factorio error detected for %s: %s", self.app.name, self.app._startup_error)

    async def match_player_session(self, line: str) -> None:
        if _FACTORIO_PLAYER_EVENT_NAME_RE.match(line):
            self.app._players.note_player_join_signal()
        elif _FACTORIO_PLAYER_JOIN_EVENT_NAME in line.casefold():
            payload = _parse_factorio_bridge_event_payload(line, include_wrapped_event=True)
            if payload is not None and _is_factorio_player_join_event(payload):
                self.app._players.note_player_join_signal()

    async def match_research(self, line: str) -> None:
        research_name = _parse_factorio_research_name(
            line,
            include_wrapped_bridge_event=not self.app.bridge_events_tail_active,
        )
        if research_name is not None and self.app.relay_notice_progress_enabled is True:
            self._relay_research_notice(research_name)

    async def match_bridge_event(self, line: str) -> None:
        payload = _parse_factorio_bridge_event_payload(line, include_wrapped_event=False)
        if payload is None:
            return
        kind = payload.get("kind")
        if kind == "evolution":
            if payload.get("force") != _BRIDGE_ACTIVITY_FORCE or payload.get("by") != "rcon" or "player_index" in payload:
                return
            snapshot = _factorio_bridge_evolution_snapshot(payload)
            if snapshot is not None:
                self.app._activities.update_evolution_snapshot(snapshot)
            return
        snapshot_error = kind == "error" and payload.get("command") == "map-exchange"
        if (kind == "mapgen_snapshot" or snapshot_error) and payload.get("trigger") == "first_player_joined":
            self.app._players.note_player_join_signal()
        if snapshot_error:
            self.app._invalidate_bridge_snapshot()
            log.warning("Yuki Bridge could not refresh the map snapshot for %s", self.app.name)
            return
        if kind == "mapgen_snapshot":
            try:
                snapshot = _factorio_bridge_map_snapshot(payload)
            except ValueError:
                snapshot = None
            if snapshot is None:
                self.app._invalidate_bridge_snapshot()
                log.warning("Invalid Yuki Bridge map generation snapshot: app=%s", self.app.name)
            else:
                self.app._bridge_map_snapshot = snapshot
            return
        if kind == "research_finished":
            if self.app.relay_notice_progress_enabled is True and (name := _factorio_bridge_research_name(payload)):
                self._relay_research_notice(name)
            return
        if kind == "player_died":
            self._match_bridge_death(payload)
            return
        if _is_factorio_player_join_event(payload):
            self.app._players.note_player_join_signal()

    def _match_bridge_death(self, payload: Mapping[str, object]) -> None:
        if self.app.relay_notice_player_death_enabled is not True:
            return
        raw_player = payload.get("player")
        if not isinstance(raw_player, str) or not raw_player.strip():
            return

        cause_payload = _optional_mapping(payload.get("cause"))
        cause_name: str | None = None
        cause_force: str | None = None
        if cause_payload is not None:
            raw_cause_name = cause_payload.get("name")
            if isinstance(raw_cause_name, str) and raw_cause_name.strip():
                cause_name = humanise_mod_identifier(raw_cause_name.strip(), split_single_camel=True)
            raw_cause_force = cause_payload.get("force")
            if isinstance(raw_cause_force, str) and raw_cause_force.strip():
                cause_force = raw_cause_force.strip().casefold()

        if cause_force == "player":
            death_kind = GameDeathKind.PVP
            detail_text = f"killed by {cause_name}" if cause_name else "killed by another player"
        elif cause_name is not None:
            death_kind = GameDeathKind.PVE
            detail_text = f"died to {cause_name}"
        else:
            death_kind = GameDeathKind.UNKNOWN
            detail_text = "died"

        notice = GameDeathNotice(
            death_kind=death_kind,
            detail_text=detail_text,
            source=RelayNoticeSource.APP_LOG,
        )
        self._relay_death_notice(player=raw_player.strip(), notice=notice)

    def _relay_death_notice(self, *, player: str, notice: GameDeathNotice) -> None:
        app_friendly = getattr(self.app, "friendly", self.app.name)
        DC_Relay.add(
            DC_Bound(
                self.app,
                render_notice_text(notice, author_name=player, app_name=app_friendly),
                player,
                notice=notice,
            )
        )

    def _relay_research_notice(self, research_name: str) -> None:
        research_label = self.app.relay_advancement_term
        app_friendly = getattr(self.app, "friendly", self.app.name)
        notice = GameProgressNotice(
            progress_kind=GameProgressKind.RESEARCH,
            label=research_label,
            title=research_name,
            source=RelayNoticeSource.APP_LOG,
        )
        embed_spec = notice_embed_spec(notice, app_name=app_friendly, author_name="System")
        relay_embed = (
            None
            if embed_spec is None
            else RelayEmbedPayload(
                title=embed_spec.title,
                description=embed_spec.description,
                color=self.app.manage_embed_color,
            )
        )
        DC_Relay.add(
            DC_Bound(
                self.app,
                f"{research_label}: {research_name}",
                "System",
                relay_embed=relay_embed,
                notice=notice,
            )
        )


class Players:
    _POLL_INTERVAL_SECONDS = 1.0
    _EMPTY_POLLS_BEFORE_IDLE = 3

    def __init__(self, app: "Factorio") -> None:
        self.app: Factorio = app
        self._players_task: asyncio.Task[None] | None = None
        self._poll_requested: asyncio.Event | None = None
        self._running = False
        self._online: int | None = None
        self._max: int | None = None
        self._players: set[str] = set[str]()
        self._empty_poll_count = 0

    def prepare_start(self) -> None:
        """Remember joins while log readers are active and RCON is still starting."""
        self._poll_requested = asyncio.Event()

    async def start(self) -> None:
        if self._players_task and not self._players_task.done():
            return
        if self._poll_requested is None:
            self._poll_requested = asyncio.Event()
        self._online = 1 if self._poll_requested.is_set() else 0
        self._max = None
        self._players.clear()
        self._empty_poll_count = 0
        self._running = True
        self._players_task = asyncio.create_task(self._poll_after_join_signal())

    async def stop(self) -> None:
        self._online = None
        self._max = None
        self._players.clear()
        self._empty_poll_count = 0
        self._running = False
        self._poll_requested = None
        task, self._players_task = self._players_task, None
        await self.app._cancel_background_task(task, label="player poll")

    def note_player_join_signal(self) -> None:
        if self._poll_requested is not None:
            self._poll_requested.set()
        if self._running:
            self._online = max(self._online or 0, 1)
            self._empty_poll_count = 0

    async def _poll_after_join_signal(self) -> None:
        while self._running:
            poll_requested = self._poll_requested
            if poll_requested is None:
                return
            await poll_requested.wait()
            await self._poll_until_idle()
            poll_requested.clear()

    async def _poll_until_idle(self) -> None:
        while self._running and not config.IS_SHUTTINGDOWN and self.app.check_running():
            online_players = await self._poll_player_snapshot()
            if online_players == 0:
                self._empty_poll_count += 1
            elif online_players is not None:
                self._empty_poll_count = 0

            if self._empty_poll_count >= self._EMPTY_POLLS_BEFORE_IDLE:
                self._players.clear()
                self._online = 0
                self._empty_poll_count = 0
                return

            await asyncio.sleep(self._POLL_INTERVAL_SECONDS)

    async def _poll_player_snapshot(self) -> int | None:
        log.debug(f"Players.PRE {self._online}/{self._max} | {self._players}")
        if self._max is None:
            max_response = await self.app._relay.send("/config get max-players")
            max_players = self.extract_num(max_response) if max_response else None
            if max_players is not None:
                self._max = max_players or -1
                log.debug(f"Players.{self._max=}")

        response = await self.app._relay.send("/players online")
        if not response:
            return None
        players = self._parse_online_players(response)
        self._apply_player_snapshot(players)
        return len(players)

    @staticmethod
    def _parse_online_players(text: str) -> set[str]:
        lines = [line.strip() for line in text.split("\n") if line.strip()]
        return set[str](name.rsplit(" ", 1)[0] for name in lines[1:])

    def _apply_player_snapshot(self, players: set[str]) -> None:
        joins = players.difference(self._players)
        leaves = self._players.difference(players)

        for player in leaves:
            self.apply_session_event(
                player=player,
                action=PlayerSessionAction.LEFT,
                source=RelayNoticeSource.APP_POLL,
            )
        for player in joins:
            self.apply_session_event(
                player=player,
                action=PlayerSessionAction.JOINED,
                source=RelayNoticeSource.APP_POLL,
            )

        self._players = set(players)
        self._online = len(players)

    def apply_session_event(self, *, player: str, action: PlayerSessionAction, source: RelayNoticeSource) -> None:
        player_name = player.strip()
        if not player_name:
            raise ValueError("Factorio player session event requires a player name.")
        if action is PlayerSessionAction.JOINED:
            if player_name in self._players:
                return
            self._players.add(player_name)
            self._online = len(self._players)
            self._relay_session_notice(player=player_name, action=action, source=source)
            log.debug(f"Players.add.{self._players=}")
            return
        elif action is PlayerSessionAction.LEFT:
            if player_name not in self._players:
                return
            self._players.discard(player_name)
            self._online = len(self._players)
            self._relay_session_notice(player=player_name, action=action, source=source)
            log.debug(f"Players.discard.{self._players=}")
            return
        else:
            assert_never(action)

    def _relay_session_notice(self, *, player: str, action: PlayerSessionAction, source: RelayNoticeSource) -> None:
        if action is PlayerSessionAction.JOINED:
            if self.app.relay_notice_player_joined_enabled is False:
                return
        elif action is PlayerSessionAction.LEFT:
            if self.app.relay_notice_player_left_enabled is False:
                return
        else:
            assert_never(action)
        notice = self.app.player_session_notice(action=action, source=source)
        app_friendly = getattr(self.app, "friendly", self.app.name)
        DC_Relay.add(
            DC_Bound(
                self.app,
                render_notice_text(notice, author_name=player, app_name=app_friendly),
                player,
                notice=notice,
            )
        )

    @staticmethod
    def extract_num(text: str) -> int | None:
        for part in text.split(" "):
            if part.strip().isnumeric():
                return int(part)
        return None

    async def count(self) -> tuple[int, int] | None:
        if not config.SILENT_DEBUG:
            log.debug(f"Player.count={self._online}/{self._max}")
        if self._online is not None:
            return (self._online, self._max or -1)
        return None

    def connected_player_names(self) -> tuple[str, ...]:
        return tuple[str, ...](sorted(self._players, key=str.casefold))


APP_REGISTRATION = AppRegistration(
    app_type=Factorio,
    template=AppInstanceTemplate(
        mods_dir="{WD}/mods",
        client_mods_dir="{WD}/mods",
        client_overrides_dir="{WD}/client-overrides",
        server_log_file="{WD}/" + _FACTORIO_LOG,
        join_port=_FACTORIO_DEFAULT_GAME_PORT,
        factorio_update=FactorioUpdateConfig(),
        install_inputs=(AppInstallInput.FACTORIO_USERNAME, AppInstallInput.FACTORIO_TOKEN, AppInstallInput.FACTORIO_PASSWORD),
    ),
)


# AiviA APasz
