import ast
import asyncio
import contextlib
import hashlib
import json
import logging
import math
import re
import shutil
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import AsyncGenerator, Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path, PurePosixPath
from re import Pattern
from threading import Event, Lock
from types import MappingProxyType
from typing import Final, cast
from urllib.parse import quote, unquote, urlsplit

import hikari

import config
from _async_utils import run_blocking, run_blocking_cancellable, wait_with_deferred_cancellation
from _discord import (
    App_Bound,
    DC_Bound,
    DC_Relay,
    OutboundRelayFormatter,
    RelayOutboundFormatOptions,
    render_plain_reference_prefix,
)
from _file import File_Utils, atomic_write_files
from _json_data import decode_json
from _security import Power_Level
from apps._logs import LogPattern, LogSource
from apps._app import (
    AM_Receiver,
    App,
    AppActivityProvider,
    AppActivityProviderMetadata,
    AppPortClaim,
    NetworkProtocol,
)
from apps._config import (
    App_Config,
    AppInstallProfile,
    AppVersion,
    KnownModPageProvider,
    Mod_Config,
    ModClassificationOverride,
    ModDownloadBlockReason,
    ModPageLink,
    ModPlacement,
    ModType,
    SteamUpdatePreset,
    known_mod_page_provider_for_url,
)
from apps._config_files import AppConfigFileContent, AppConfigFileKind, AppConfigFileRoot
from apps import _console_hints as console_hints
from apps._console import ConsoleAction, ConsoleActionParameter, ConsoleActionResult, ConsoleResponseSource
from apps._installation_models import AppInstanceTemplate
from apps._instances import as_json_object
from apps._mod import Mod
from apps._registry import AppRegistration
from apps._save_files import (
    AppSaveEntry,
    AppSaveRoot,
    AppSaveRootMode,
    describe_app_save_path,
    get_app_save_root,
)
from apps._setting_metadata import NEW_WORLD_HINTS, SettingHints, SettingValidationError
from apps._setting_models import SettingCondition
from apps._settings import (
    App_Settings,
    BoolSettingSpec,
    ChoiceOption,
    ChoiceSpec,
    DraftSettingValue,
    ForcedSettingState,
    IntSettingSpec,
    MULTIPLIER_SLIDER_STOPS,
    Setting,
    Setting_Label,
    SettingsConflictError,
    SettingsSnapshot,
    SettingStateForceRule,
    StringSettingSpec,
    file_reference_source,
    reference_ids,
)
from apps._tailer import Tailer
from apps._telnet import TelnetClient
from apps.sevendays.bag_timers import (
    BAG_TIMER_KEYS,
    BAG_TIMER_MOD,
    BagTimerKey,
    USE_GAME_DEFAULT,
    bag_timer_files,
    bag_timer_settings,
    load_bag_timers,
    sync_bag_timer_mod,
)
from apps.sevendays.horde import (
    DEFAULT_DAYLIGHT_LENGTH,
    VAGRANT_STORMS_MOD_ID,
    VAGRANT_STORMS_STATUS_COMMAND,
    HordeStatus,
    SandboxBloodMoonWarning,
    VagrantStormPhase,
    VagrantStormSnapshot,
    blood_moon_status,
    vagrant_storms_disable_vanilla,
)
from apps.sevendays.installation import (
    UNDEAD_LEGACY_LAUNCHER,
    UndeadLegacyInstallation,
    inspect_undead_legacy_installation,
    load_undead_legacy_installation,
    repair_undead_legacy_installation,
    sevendays_content_userdata_root,
    undead_legacy_download_cache_directory,
)
from apps.sevendays.map import MapTileIndex, SevenDaysMap, SevenDaysMapCache
from apps.sevendays.overhaul_settings import (
    HORDE_ENEMY_EXTRA, MAX_WANDERING_HORDE_ENEMIES, SevenDaysSettingGroup, undead_legacy_settings,
)
from apps.sevendays.platform_config import (
    PLATFORM_CONFIG_NAME,
    PLATFORM_PROFILE_NOTICE,
    STEAM_APP_ID,
    SEVENDAYS_BUSY_MESSAGE as _SEVENDAYS_BUSY_MESSAGE,
    CrossPlatform,
    NativePlatform,
    SevenDaysPlatformConfig,
    SevenDaysSteamUpdater,
    load_platform_config,
    prepare_sevendays_platform_config,
)
from apps.sevendays.profiles import (
    PROFILE_MIGRATION_MOD,
    ProfileInventory,
    ProfileMigrationExecution,
    ProfileMigrationPreview,
    ProfileMigrationRequest,
    ProfileMigrationResult,
    execute_profile_migration,
    preview_profile_migration,
    profile_inventory,
    recover_profile_migrations,
    sync_profile_migration_mod,
)
from apps._spawn_models import SpawnAbundanceKey, SpawnPoolRule, SpawnPoolsField
from apps._structured_settings import SettingChange
from apps.sevendays.spawn_abundance import (
    DEFAULT_ABUNDANCE,
    SPAWN_ABUNDANCE_KEYS,
    SPAWN_ABUNDANCE_MOD,
    SPAWN_POOLS_KEY,
    SpawnAbundanceConfig,
    edited_spawn_pools,
    load_spawn_abundance,
    spawn_abundance_files,
    spawn_abundance_settings,
    spawn_catalogue_revision,
    spawn_pools_field,
    sync_spawn_abundance_mod,
)
from archive_safety import validated_zip_entries
from config import Activity_Manager
from map_annotations import MapCoordinate, MapReadiness
from relay_notices import (
    GameDeathKind,
    GameDeathNotice,
    PlayerSessionAction,
    PlayerSessionNotice,
    RelayNoticeSource,
    render_notice_text,
)

log = logging.getLogger(__name__)

type GameStatValue = int | float | str | bool | None
type SevenDaysRuntimeLogSignature = tuple[int, int, int, int]
type SevenDaysServerConfigSignature = tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class SevenDaysSaveArchiveInspection:
    content_prefix: tuple[str, ...] | None
    game_world: str | None
    game_name: str | None
    generated_world_prefix: tuple[str, ...] | None
    generated_world: str | None
    file_count: int

    @property
    def missing_game_world(self) -> bool:
        return self.game_world is None

    @property
    def missing_game_name(self) -> bool:
        return self.game_name is None

    @property
    def includes_generated_world(self) -> bool:
        return self.generated_world_prefix is not None

    @property
    def includes_save(self) -> bool:
        return self.content_prefix is not None


@dataclass(frozen=True, slots=True)
class SevenDaysWorldSelection:
    game_world: str | None
    game_name: str | None


class SevenDaysUploadKind(StrEnum):
    WORLD = "world"
    SAVE = "save"


@dataclass(frozen=True, slots=True)
class SevenDaysUploadTarget:
    kind: SevenDaysUploadKind
    root: AppSaveRoot
    save_root: AppSaveRoot | None = None


@dataclass(frozen=True, slots=True)
class _SevenDaysServerConfigSnapshot:
    """The parsed values from one valid 7 Days to Die server configuration."""

    values: Mapping[str, str | None]

    @classmethod
    def load(cls, pointer: Path) -> "_SevenDaysServerConfigSnapshot":
        root = ET.parse(pointer).getroot()
        values: dict[str, str | None] = {}
        for node in root.iter("property"):
            property_name = node.attrib.get("name")
            if property_name is None or property_name in values:
                continue
            raw_value = node.attrib.get("value")
            if raw_value is None:
                continue
            values[property_name] = raw_value.strip() or None
        return cls(values=MappingProxyType(values))

    def value(self, property_name: str) -> str | None:
        return self.values.get(property_name)


@dataclass(frozen=True, slots=True)
class _SevenDaysServerConfigCache:
    signature: SevenDaysServerConfigSignature
    snapshot: _SevenDaysServerConfigSnapshot


def _sevendays_serverconfig_signature(pointer: Path) -> SevenDaysServerConfigSignature:
    stat = pointer.stat()
    return (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)


_SEVENDAYS_NEXUSMODS_GAME_DOMAIN = "7daystodie"
_SEVENDAYS_VERSION_RE = re.compile(
    r"Version:\s*V\s*(?P<version>\d+(?:\.\d+)*(?:\s*\([^)]+\)|\s*[bB]\d+)?)",
    re.IGNORECASE,
)
_SEVENDAYS_GAME_VERSION_RE = re.compile(
    r"GamePref\.GameVersion\s*=\s*V\s*(?P<version>\d+(?:\.\d+)*)",
    re.IGNORECASE,
)
_SEVENDAYS_NEW_SAVE_ROOT_PREFIX = "new-save:"
_SEVENDAYS_NEW_WORLD_ROOT_PREFIX = "new-world:"
_SEVENDAYS_GAME_WORLD_SETTING_KEY = "GameWorld"
_SEVENDAYS_GAME_NAME_SETTING_KEY = "GameName"
_SEVENDAYS_GAME_NAME_CHARACTERS: Final[str] = "A-Z, a-z, 0-9, spaces, dot (.), underscore (_), and dash (-)"
_SEVENDAYS_NEW_RWG_WORLD_SELECTION = "new-rwg"
_SEVENDAYS_EXISTING_SAVE_SELECTION_PREFIX = "save:"
_SEVENDAYS_GENERATED_WORLD_SELECTION_PREFIX = "world:"
_SEVENDAYS_SAVE_ROOT_FILE_MARKERS: frozenset[str] = frozenset(
    {
        "blocklimits.dat",
        "blockmappings.nim",
        "decoration.7dt",
        "drones.dat",
        "gameoptions.sdf",
        "itemmappings.nim",
        "main.ttw",
        "multiblocks.7dt",
        "players.xml",
        "power.dat",
        "turrets.dat",
        "vehicles.dat",
    }
)
_SEVENDAYS_SAVE_ROOT_DIRECTORY_MARKERS: frozenset[str] = frozenset(
    {
        "configsdump",
        "dynamicmeshes",
        "player",
        "region",
    }
)
_SEVENDAYS_GENERATED_WORLD_FILE_MARKERS: frozenset[str] = frozenset(
    {
        "generationinfo.txt",
        "map_info.xml",
    }
)
_SEVENDAYS_VERSION_BUILD_RE = re.compile(
    r"(?P<main>\d+(?:\.\d+)*)(?:\s*\((?P<parenthesized>[^)]+)\)|\s*(?P<suffix>[bB]\d+))",
    re.IGNORECASE,
)
_SEVENDAYS_READY_RE: Pattern[str] = re.compile(r"StartGame done")
_SEVENDAYS_STARTUP_LINE_PREFIX_RE = re.compile(
    r"^(?:\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?\s+\d+(?:\.\d+)?\s+)?"
    r"(?:INF|WRN|ERR|EXC)\s+"
)
_SEVENDAYS_PLATFORM_READY_PATTERNS: Mapping[NativePlatform, Pattern[str]] = MappingProxyType({
    NativePlatform.STEAM: re.compile(r"\[Steamworks\.NET\] GameServer\.LogOn successful(?:, .*)?"),
    NativePlatform.EOS: re.compile(r"\[EOS\] Server registered, session: .+"),
})
_SEVENDAYS_PLATFORM_STARTUP_ERROR_PATTERNS: Mapping[NativePlatform, Pattern[str]] = MappingProxyType({
    NativePlatform.EOS: re.compile(r"\[EOS\] Failed registering session on backend:.*"),
    NativePlatform.STEAM: re.compile(
        r"\[Steamworks\.NET\] (?:Could not initialize GameServer|GameServer\.(?:Init|LogOn) failed|GameServer\.LogOn timed out).*"
    ),
})
_SEVENDAYS_TELNET_STARTUP_ERROR_RE: Pattern[str] = re.compile(r"\bError in Telnet\.ctor\b", re.IGNORECASE)
_SEVENDAYS_CONSOLE_LINE_PREFIX = (
    r"^(?:\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?\s+\d+(?:\.\d+)?\s+INF\s+)?"
)
_SEVENDAYS_CONSOLE_LINE_PREFIX_RE = re.compile(_SEVENDAYS_CONSOLE_LINE_PREFIX)
_SEVENDAYS_PLAYER_COUNT_RE: Pattern[str] = re.compile(
    _SEVENDAYS_CONSOLE_LINE_PREFIX + r"Total of\s+(?P<count>\d+)\s+in the game\s*$",
)
_SEVENDAYS_PLAYER_DETAIL_RE: Pattern[str] = re.compile(
    _SEVENDAYS_CONSOLE_LINE_PREFIX
    + r"(?P<index>\d+)\. id=(?P<entity_id>\d+),\s*(?P<player>.+), pos=\((?P<position>[^)]*)\).*$",
)
SEVENDAYS_PLAYER_POLL_INTERVAL_SECONDS: Final[float] = 5.0
SEVENDAYS_PLAYER_SNAPSHOT_MAX_AGE_SECONDS: Final[float] = 3 * SEVENDAYS_PLAYER_POLL_INTERVAL_SECONDS
_SEVENDAYS_PLAYER_CAPACITY_RE: Pattern[str] = re.compile(
    _SEVENDAYS_CONSOLE_LINE_PREFIX
    + r"(?:Max players\s*:\s*|GamePref\.ServerMaxPlayerCount\s*=\s*)(?P<capacity>\d+)\s*$",
)
_MAX_BLOOD_MOON_DAY: Final[int] = 2**31 - 1
_SEVENDAYS_ACTIVITY_POLL_INTERVAL_SECONDS: Final[float] = 5.0
_SEVENDAYS_ACTIVITY_SNAPSHOT_MAX_AGE_SECONDS: Final[float] = 3 * _SEVENDAYS_ACTIVITY_POLL_INTERVAL_SECONDS
_SEVENDAYS_GAME_STATS_POLL_INTERVAL_SECONDS: Final[float] = 60.0
_SEVENDAYS_GAME_STATS_MAX_AGE_SECONDS: Final[float] = 3 * _SEVENDAYS_GAME_STATS_POLL_INTERVAL_SECONDS
_SEVENDAYS_GAME_TIME_RE: Pattern[str] = re.compile(
    _SEVENDAYS_CONSOLE_LINE_PREFIX + r"Day (?P<day>\d+),\s*(?P<hour>\d{1,2}):(?P<minute>\d{2})$",
)
_SEVENDAYS_GAME_STAT_RE: Pattern[str] = re.compile(
    _SEVENDAYS_CONSOLE_LINE_PREFIX + r"GameStat\.(?P<key>\w+)\s*=\s*(?P<value>.*)$",
)
_SEVENDAYS_TRANSIENT_RE: Pattern[str] = re.compile(r"GMSG: Player '(.+?)' (joined|left) the game", re.IGNORECASE)
_SEVENDAYS_DEATH_RE: Pattern[str] = re.compile(r"GMSG: Player '(?P<player>.+?)' died\b", re.IGNORECASE)
_SEVENDAYS_CHAT_RE: Pattern[str] = re.compile(r"Chat.*?:\s*'(.*?)':\s*(.+)", re.IGNORECASE)
_SEVENDAYS_SANDBOX_CODE_RE: Pattern[str] = re.compile(r"\bSandbox Code:\s*(?P<code>\S*)\s*$", re.IGNORECASE)
_SEVENDAYS_SANDBOX_OPTIONS_RE: Pattern[str] = re.compile(r"\bSandbox Options:\s*$", re.IGNORECASE)
_SEVENDAYS_SANDBOX_SECTION_RE: Pattern[str] = re.compile(r"\*\*\*\s*(?P<section>[^*]+?)\s*\*\*\*")
_SEVENDAYS_SANDBOX_OPTION_RE: Pattern[str] = re.compile(
    r"\bOption\s+(?P<key>[^:]+):\s*"
    r"(?P<value_index>-?\d+)/(?P<value_label>.*?)\s+"
    r"\(default:\s*(?P<default_index>-?\d+)/(?P<default_label>.*?)\)\s*$",
    re.IGNORECASE,
)
_SEVENDAYS_RUNTIME_LOG_DISCOVERY_TIMEOUT_SECONDS: float = 10.0
_SEVENDAYS_RUNTIME_LOG_DISCOVERY_POLL_SECONDS: float = 0.25
_SEVENDAYS_MANAGED_USERDATA_FOLDER: str = "userdata"
_SEVENDAYS_YUKIBOT_DATA_RELATIVE_PATH: Path = Path(".yukibot")
_SEVENDAYS_SANDBOX_OPTIONS_FILE_NAME: str = "sandbox_options.json"
_SEVENDAYS_SANDBOX_OPTIONS_SCHEMA_VERSION: int = 1
_SEVENDAYS_SANDBOX_OPTIONS_MIN_VERSION: AppVersion = AppVersion(main="3.0", build=259)
_SEVENDAYS_SANDBOX_OPTIONS_COMMANDS: Final[tuple[str, ...]] = ("getsandboxoptions", "gettime")
_SEVENDAYS_SANDBOX_INVALID_CODE: Final[str] = "- Invalid code -"
_SEVENDAYS_STARTUP_SANDBOX_OPTIONS_DELAY_SECONDS: float = 5.0
_SEVENDAYS_STARTUP_SANDBOX_OPTIONS_MAX_ATTEMPTS = 6
_SEVENDAYS_DEFAULT_SERVER_PORT: int = 26900
_SEVENDAYS_GAME_UDP_PORT_OFFSETS: Final[tuple[int, ...]] = (1, 2, 3)
_SEVENDAYS_DEFAULT_WEB_DASHBOARD_PORT: int = 8080
_SEVENDAYS_DEFAULT_TELNET_PORT: int = 8081
STEAM_UPDATE_PRESET: Final[SteamUpdatePreset] = SteamUpdatePreset(
    app_id=STEAM_APP_ID,
    default_selected_branch="public",
)


def _required_mapping_text(payload: dict[str, object], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string")
    return value.strip()


def _optional_mapping_text(payload: dict[str, object], key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string")
    return value.strip() or None


def _required_mapping_int(payload: dict[str, object], key: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be an integer")
    return value


def _sevendays_version_supports_sandbox_options(app_version: AppVersion | None) -> bool:
    return app_version is not None and app_version.is_at_least(_SEVENDAYS_SANDBOX_OPTIONS_MIN_VERSION)


def _json_object(raw_value: object, *, label: str) -> dict[str, object]:
    payload = as_json_object(raw_value)
    if payload is None:
        raise ValueError(f"{label} must be a JSON object")
    return payload


@dataclass(frozen=True, slots=True)
class SevenDaysSandboxOption:
    section: str
    key: str
    value_index: int
    value_label: str
    default_index: int
    default_label: str

    def __post_init__(self) -> None:
        for field_name in ("section", "key", "value_label", "default_label"):
            value = cast(object, getattr(self, field_name))
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Sandbox option {field_name} must be a non-empty string")
            object.__setattr__(self, field_name, value.strip())

    @classmethod
    def from_mapping(cls, payload: dict[str, object]) -> "SevenDaysSandboxOption":
        return cls(
            section=_required_mapping_text(payload, "section"),
            key=_required_mapping_text(payload, "key"),
            value_index=_required_mapping_int(payload, "value_index"),
            value_label=_required_mapping_text(payload, "value_label"),
            default_index=_required_mapping_int(payload, "default_index"),
            default_label=_required_mapping_text(payload, "default_label"),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "section": self.section,
            "key": self.key,
            "value_index": self.value_index,
            "value_label": self.value_label,
            "default_index": self.default_index,
            "default_label": self.default_label,
        }


@dataclass(frozen=True, slots=True)
class SevenDaysSandboxOptionsSnapshot:
    generated_at: str
    options: tuple[SevenDaysSandboxOption, ...]
    sandbox_code: str | None = None
    app_version: str | None = None
    schema_version: int = _SEVENDAYS_SANDBOX_OPTIONS_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != _SEVENDAYS_SANDBOX_OPTIONS_SCHEMA_VERSION:
            raise ValueError("Unsupported 7D2D sandbox options schema version")
        if not self.generated_at.strip():
            raise ValueError("Sandbox options snapshot requires a generated timestamp")
        object.__setattr__(self, "generated_at", self.generated_at.strip())
        object.__setattr__(self, "sandbox_code", self.sandbox_code.strip() if self.sandbox_code else None)
        object.__setattr__(self, "app_version", self.app_version.strip() if self.app_version else None)

    @classmethod
    def from_mapping(cls, payload: dict[str, object]) -> "SevenDaysSandboxOptionsSnapshot":
        schema_version = _required_mapping_int(payload, "schema_version")
        raw_options = payload.get("options")
        if not isinstance(raw_options, list | tuple):
            raise ValueError("Sandbox options snapshot options must be a sequence")
        options: list[SevenDaysSandboxOption] = []
        for raw_option in cast(Sequence[object], raw_options):
            options.append(SevenDaysSandboxOption.from_mapping(_json_object(raw_option, label="Sandbox option")))
        return cls(
            schema_version=schema_version,
            generated_at=_required_mapping_text(payload, "generated_at"),
            sandbox_code=_optional_mapping_text(payload, "sandbox_code"),
            app_version=_optional_mapping_text(payload, "app_version"),
            options=tuple(options),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "generated_at": self.generated_at,
            "sandbox_code": self.sandbox_code,
            "app_version": self.app_version,
            "options": [option.to_mapping() for option in self.options],
        }


_SEVENDAYS_LOG = "server_stdout.log"
_SEVENDAYS_LEGACY_LOG = "7DaysToDieServer_Data/output_log.txt"
_SEVENDAYS_SESSION_LOGS = (
    LogPattern("output_log__*.txt", historical=True),
    LogPattern("7DaysToDieServer_Data/output_log__*.txt", historical=True),
)


def _timestamped_sevendays_output_logs(*, directory: Path) -> tuple[Path, ...]:
    candidates = sorted(
        (pointer for rule in _SEVENDAYS_SESSION_LOGS for pointer in directory.glob(rule.pattern)),
        key=lambda pointer: (pointer.stat().st_mtime, pointer.name),
        reverse=True,
    )
    return tuple(candidates)


def _latest_sevendays_output_logs(*, directory: Path, limit: int = 3) -> tuple[Path, ...]:
    if limit < 1:
        return ()
    return tuple(_timestamped_sevendays_output_logs(directory=directory)[:limit])


def _preferred_sevendays_runtime_log(
    *,
    directory: Path,
    server_log: Path | None,
    previous_timestamped_logs: Collection[Path] | None = None,
) -> Path | None:
    timestamped_logs: tuple[Path, ...] = _timestamped_sevendays_output_logs(directory=directory)
    if previous_timestamped_logs is not None:
        previous_log_set = frozenset(previous_timestamped_logs)
        for pointer in timestamped_logs:
            if pointer not in previous_log_set:
                return pointer

    explicit_candidates: tuple[Path | None, ...] = (
        server_log,
        directory / _SEVENDAYS_LOG,
    )
    for pointer in explicit_candidates:
        if pointer is not None and pointer.exists():
            return pointer

    for pointer in timestamped_logs:
        return pointer

    legacy_output_log = directory / _SEVENDAYS_LEGACY_LOG
    if legacy_output_log.exists():
        return legacy_output_log
    return None


def _sevendays_runtime_log_signature(pointer: Path) -> SevenDaysRuntimeLogSignature:
    stat = pointer.stat()
    return (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)


def _snapshot_sevendays_runtime_logs(
    *,
    directory: Path,
    server_log: Path | None,
) -> dict[Path, SevenDaysRuntimeLogSignature]:
    snapshot: dict[Path, SevenDaysRuntimeLogSignature] = {}
    for pointer in _candidate_sevendays_logs(directory=directory, server_log=server_log):
        try:
            snapshot[pointer] = _sevendays_runtime_log_signature(pointer)
        except FileNotFoundError:
            continue
    return snapshot


async def _discover_sevendays_runtime_log(
    *,
    directory: Path,
    server_log: Path | None,
    previous_timestamped_logs: Collection[Path] | None = None,
    previous_log_signatures: Mapping[Path, SevenDaysRuntimeLogSignature] | None = None,
    check_running: Callable[[], bool],
    timeout_seconds: float = _SEVENDAYS_RUNTIME_LOG_DISCOVERY_TIMEOUT_SECONDS,
    poll_seconds: float = _SEVENDAYS_RUNTIME_LOG_DISCOVERY_POLL_SECONDS,
) -> Path | None:
    baseline = dict(previous_log_signatures or {})
    if previous_timestamped_logs is not None:
        for pointer in previous_timestamped_logs:
            try:
                baseline.setdefault(pointer, _sevendays_runtime_log_signature(pointer))
            except FileNotFoundError:
                continue

    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while True:
        if baseline:
            for runtime_log in _candidate_sevendays_logs(directory=directory, server_log=server_log):
                try:
                    current_signature = _sevendays_runtime_log_signature(runtime_log)
                except FileNotFoundError:
                    continue
                if baseline.get(runtime_log) != current_signature:
                    return runtime_log
        else:
            if runtime_log := _preferred_sevendays_runtime_log(
                directory=directory,
                server_log=server_log,
                previous_timestamped_logs=previous_timestamped_logs,
            ):
                return runtime_log
        if not check_running() or asyncio.get_running_loop().time() >= deadline:
            return None
        await asyncio.sleep(poll_seconds)


def _candidate_sevendays_logs(*, directory: Path, server_log: Path | None) -> tuple[Path, ...]:
    candidates: list[Path | None] = [
        *_latest_sevendays_output_logs(directory=directory),
        server_log,
        directory / _SEVENDAYS_LOG,
        directory / _SEVENDAYS_LEGACY_LOG,
    ]
    existing: list[Path] = []
    seen: set[Path] = set()
    for pointer in candidates:
        if pointer is None or pointer in seen or not pointer.exists():
            continue
        seen.add(pointer)
        existing.append(pointer)
    return tuple(existing)


def _sevendays_serverconfig_port_from_value(
    raw_port: str | None,
    *,
    property_name: str,
    default_port: int,
) -> int:
    if raw_port is None:
        return default_port
    if not raw_port.isdigit():
        raise ValueError(f"Invalid 7D2D {property_name} value: {raw_port!r}")
    port = int(raw_port)
    if not 1 <= port <= 65535:
        raise ValueError(f"7D2D {property_name} must be between 1 and 65535, got {port}")
    return port


def _sevendays_serverconfig_bool_from_value(
    raw_value: str | None, *, property_name: str
) -> bool | None:
    if raw_value is None:
        return None
    normalised = raw_value.casefold()
    if normalised == "true":
        return True
    if normalised == "false":
        return False
    raise ValueError(f"Invalid 7D2D {property_name} value: {raw_value!r}")


def _sevendays_game_port_claims(server_port: int) -> tuple[AppPortClaim, ...]:
    maximum_port = 65535 - max(_SEVENDAYS_GAME_UDP_PORT_OFFSETS)
    if server_port > maximum_port:
        raise ValueError(
            f"7D2D ServerPort must be at most {maximum_port} because game networking also uses UDP ports "
            f"through {max(_SEVENDAYS_GAME_UDP_PORT_OFFSETS)} above it."
        )
    return (
        AppPortClaim(protocol=NetworkProtocol.TCP, port=server_port, purpose="game server"),
        AppPortClaim(protocol=NetworkProtocol.UDP, port=server_port, purpose="game server"),
        *(
            AppPortClaim(
                protocol=NetworkProtocol.UDP,
                port=server_port + offset,
                purpose="game networking",
            )
            for offset in _SEVENDAYS_GAME_UDP_PORT_OFFSETS
        ),
    )


def _sevendays_admin_web_ports_from_snapshot(
    serverconfig: _SevenDaysServerConfigSnapshot,
) -> tuple[int, ...]:
    port_property_by_enabled_property = (
        ("WebDashboardEnabled", "WebDashboardPort"),
        ("ControlPanelEnabled", "ControlPanelPort"),
    )
    ports: list[int] = []
    for enabled_property, port_property in port_property_by_enabled_property:
        if (
            _sevendays_serverconfig_bool_from_value(
                serverconfig.value(enabled_property),
                property_name=enabled_property,
            )
            is not True
        ):
            continue
        port = _sevendays_serverconfig_port_from_value(
            serverconfig.value(port_property),
            property_name=port_property,
            default_port=_SEVENDAYS_DEFAULT_WEB_DASHBOARD_PORT,
        )
        if port not in ports:
            ports.append(port)
    return tuple(ports)


def _sevendays_server_port_from_snapshot(serverconfig: _SevenDaysServerConfigSnapshot) -> int:
    return _sevendays_serverconfig_port_from_value(
        serverconfig.value("ServerPort"),
        property_name="ServerPort",
        default_port=_SEVENDAYS_DEFAULT_SERVER_PORT,
    )


def _sevendays_telnet_port_from_snapshot(serverconfig: _SevenDaysServerConfigSnapshot) -> int:
    if (
        _sevendays_serverconfig_bool_from_value(
            serverconfig.value("TelnetEnabled"),
            property_name="TelnetEnabled",
        )
        is False
    ):
        raise ValueError("7D2D Telnet must be enabled for server management")
    return _sevendays_serverconfig_port_from_value(
        serverconfig.value("TelnetPort"),
        property_name="TelnetPort",
        default_port=_SEVENDAYS_DEFAULT_TELNET_PORT,
    )


def _sevendays_telnet_port(pointer: Path) -> int:
    return _sevendays_telnet_port_from_snapshot(_SevenDaysServerConfigSnapshot.load(pointer))


def _app_version_from_sevendays_text(raw_version: str) -> AppVersion:
    if match := _SEVENDAYS_VERSION_BUILD_RE.fullmatch(raw_version.strip()):
        raw_build = match.group("suffix") or match.group("parenthesized")
        if raw_build is not None and (build_match := re.fullmatch(r"[bB](?P<build>\d+)", raw_build.strip())):
            return AppVersion(main=match.group("main"), build=int(build_match.group("build")))
    return AppVersion(main=raw_version)


def detect_sevendays_version(*, directory: Path, server_log: Path | None) -> AppVersion | None:
    version: AppVersion | None = None
    for pointer in _candidate_sevendays_logs(directory=directory, server_log=server_log):
        try:
            with pointer.open(encoding=config.STR_ENCODE, errors="ignore") as lines:
                for line in lines:
                    if match := _SEVENDAYS_VERSION_RE.search(line):
                        return _app_version_from_sevendays_text(match.group("version").strip())
                    if version is None and (match := _SEVENDAYS_GAME_VERSION_RE.search(line)):
                        version = AppVersion(main=match.group("version").strip())
        except OSError as xcp:
            log.warning("Failed to inspect Seven Days log %s: %s", pointer, xcp)
    return version


MOD_INFO_MAX_BYTES = 1024**2


def _read_modinfo_root(pointer: Path) -> ET.Element[str]:
    if pointer.stat().st_size > MOD_INFO_MAX_BYTES:
        raise ValueError("7D2D mod metadata exceeds the 1 MiB size limit.")
    try:
        return ET.fromstring(pointer.read_text(config.STR_ENCODE))
    except (ET.ParseError, UnicodeError) as xcp:
        raise ValueError(f"Invalid 7D2D mod metadata in {pointer.name}: {xcp}") from xcp


def _read_modinfo_value(pointer: Path, field_name: str) -> str | None:
    return _modinfo_value(_read_modinfo_root(pointer), field_name)


def _modinfo_value(root: ET.Element[str], field_name: str) -> str | None:
    field_name = field_name.casefold()
    for node in root.iter():
        if node.tag.casefold() != field_name:
            continue
        raw_value = node.attrib.get("value")
        if raw_value is None:
            continue
        value = str(raw_value).strip()
        return value or None
    return None


def _mod_page_from_sevendays_website(raw_website: str | None) -> ModPageLink | None:
    if raw_website is None:
        return None
    provider = known_mod_page_provider_for_url(raw_website)
    if provider is None or provider not in {
        KnownModPageProvider.NEXUSMODS,
        KnownModPageProvider.SEVEN_DAYS_TO_DIE_MODS,
    }:
        return None

    parsed = urlsplit(raw_website)
    path_segments = tuple(segment for segment in parsed.path.split("/") if segment)
    if provider is KnownModPageProvider.NEXUSMODS:
        hostname = parsed.hostname.casefold() if parsed.hostname is not None else ""
        if hostname in {"nexusmods.com", "www.nexusmods.com"}:
            valid_project_path = (
                len(path_segments) >= 3
                and path_segments[0].casefold() == _SEVENDAYS_NEXUSMODS_GAME_DOMAIN
                and path_segments[1].casefold() == "mods"
                and path_segments[2].isdecimal()
            )
        else:
            valid_project_path = (
                hostname == f"{_SEVENDAYS_NEXUSMODS_GAME_DOMAIN}.nexusmods.com"
                and len(path_segments) >= 2
                and path_segments[0].casefold() == "mods"
                and path_segments[1].isdecimal()
        )
        if not valid_project_path:
            return None
    elif len(path_segments) < 2 or path_segments[0].casefold() != "mods":
        return None

    return ModPageLink(name=provider.value, url=raw_website)


def _read_serverconfig_value(pointer: Path, property_name: str) -> str | None:
    return _SevenDaysServerConfigSnapshot.load(pointer).value(property_name)


def _set_serverconfig_property(
    root: ET.Element,
    *,
    property_name: str,
    value: str,
    insert_after: str | None = None,
) -> bool:
    for node in root.findall("property"):
        if node.attrib.get("name") == property_name:
            if node.attrib.get("value") != value:
                node.attrib["value"] = value
                return True
            return False

    insert_index = len(root)
    if insert_after is not None:
        for index, node in enumerate(root.findall("property")):
            if node.attrib.get("name") == insert_after:
                insert_index = index + 1

    root.insert(insert_index, ET.Element("property", {"name": property_name, "value": value}))
    return True


def _ensure_serverconfig_property(
    pointer: Path,
    *,
    property_name: str,
    value: str,
    insert_after: str | None = None,
) -> None:
    tree = ET.parse(pointer)
    if _set_serverconfig_property(
        tree.getroot(), property_name=property_name, value=value, insert_after=insert_after
    ):
        tree.write(pointer, encoding=config.STR_ENCODE)


def _managed_userdata_path(pointer: Path) -> Path:
    return (pointer.parent / _SEVENDAYS_MANAGED_USERDATA_FOLDER).resolve()


def _ensure_serverconfig_userdata_redirect(pointer: Path) -> None:
    _ensure_serverconfig_property(
        pointer,
        property_name="UserDataFolder",
        value=str(_managed_userdata_path(pointer)),
        insert_after="AdminFileName",
    )


def _ensure_serverconfig_join_port(pointer: Path, port: int | None) -> None:
    if port is None:
        return
    _sevendays_game_port_claims(port)
    _ensure_serverconfig_property(pointer, property_name="ServerPort", value=str(port))


def parse_gamestat_value(raw_value: str) -> GameStatValue:
    """Parse a 7D2D GameStat value, preserving bare identifiers as strings."""
    if raw_value == "":
        return None

    try:
        parsed_value = cast(object, ast.literal_eval(raw_value))
    except SyntaxError, TypeError, ValueError:
        return raw_value

    if isinstance(parsed_value, bool | int | float | str):
        return parsed_value

    raise ValueError(f"Unsupported GameStat value: {raw_value!r}")


def _is_non_negative_int(raw_value: str) -> bool:
    return raw_value.isdigit()


def _is_non_empty_text(raw_value: str) -> bool:
    return bool(raw_value.strip())


def _is_blood_moon_day(raw_value: str) -> bool:
    return (
        raw_value.isascii()
        and _is_non_negative_int(raw_value)
        and 1 <= int(raw_value) <= _MAX_BLOOD_MOON_DAY
    )


def _normalise_sevendays_save_segment(raw_value: str, *, label: str) -> str:
    value = raw_value.strip()
    if not value:
        raise ValueError(f"{label} is required.")
    path = PurePosixPath(value)
    if path.is_absolute() or path.parts != (value,) or value in {".", ".."} or "\x00" in value:
        raise ValueError(f"{label} must be a single directory name.")
    if value.startswith("."):
        raise ValueError(f"{label} must not start with a dot.")
    return value


def _normalise_sevendays_game_name(raw_value: str) -> str:
    """Validate a GameName against the game's character and save-path rules."""
    value = _normalise_sevendays_save_segment(raw_value, label="Save name (GameName)")
    if re.fullmatch(r"[A-Za-z0-9._ -]+", raw_value) is None:
        raise ValueError(f"Save name (GameName) may only contain {_SEVENDAYS_GAME_NAME_CHARACTERS}.")
    return value


def _validate_sevendays_serverconfig_content(content: str) -> None:
    try:
        root = ET.fromstring(content)
    except ET.ParseError as xcp:
        raise ValueError(f"Invalid 7D2D server config XML: {xcp}") from xcp
    game_names = root.findall(f"./property[@name='{_SEVENDAYS_GAME_NAME_SETTING_KEY}']")
    if root.tag != "ServerSettings" or len(game_names) != 1:
        raise ValueError("7D2D server config must contain exactly one GameName property under ServerSettings.")
    _normalise_sevendays_game_name(game_names[0].attrib.get("value", ""))


def _sevendays_existing_save_selection(*, game_world: str, game_name: str) -> str:
    normalised_world = _normalise_sevendays_save_segment(game_world, label="Game world")
    normalised_name = _normalise_sevendays_game_name(game_name)
    return (
        f"{_SEVENDAYS_EXISTING_SAVE_SELECTION_PREFIX}"
        f"{quote(normalised_world, safe='')}/{quote(normalised_name, safe='')}"
    )


def _sevendays_fresh_generated_world_selection(*, game_world: str) -> str:
    normalised_world = _normalise_sevendays_save_segment(game_world, label="Game world")
    return f"{_SEVENDAYS_GENERATED_WORLD_SELECTION_PREFIX}{quote(normalised_world, safe='')}"


def _sevendays_save_target_from_selection(selection: str) -> SevenDaysWorldSelection:
    if selection == _SEVENDAYS_NEW_RWG_WORLD_SELECTION:
        return SevenDaysWorldSelection(game_world=None, game_name=None)
    encoded_world = selection.removeprefix(_SEVENDAYS_GENERATED_WORLD_SELECTION_PREFIX)
    if encoded_world != selection:
        return SevenDaysWorldSelection(
            game_world=_normalise_sevendays_save_segment(unquote(encoded_world), label="Game world"),
            game_name=None,
        )
    encoded_target = selection.removeprefix(_SEVENDAYS_EXISTING_SAVE_SELECTION_PREFIX)
    if encoded_target == selection:
        raise ValueError("7 Days to Die world save selection is invalid.")
    encoded_world, separator, encoded_name = encoded_target.partition("/")
    if not separator:
        raise ValueError("7 Days to Die world save selection is invalid.")
    return SevenDaysWorldSelection(
        game_world=_normalise_sevendays_save_segment(unquote(encoded_world), label="Game world"),
        game_name=_normalise_sevendays_game_name(unquote(encoded_name)),
    )


def inspect_sevendays_save_archive(archive_path: Path) -> SevenDaysSaveArchiveInspection:
    entries = _sevendays_save_archive_entries(archive_path)
    file_paths = [path for member, path in entries if not member.is_dir()]
    if not file_paths:
        raise ValueError("7 Days to Die save archive does not contain any files.")

    marker_prefixes: set[tuple[str, ...]] = set()
    generated_world_prefixes: set[tuple[str, ...]] = set()
    for path in file_paths:
        marker_prefix = _sevendays_save_marker_prefix(path)
        if marker_prefix is not None:
            marker_prefixes.add(marker_prefix)
        generated_world_prefix = _sevendays_generated_world_prefix(path)
        if generated_world_prefix is not None:
            generated_world_prefixes.add(generated_world_prefix)
    # Generated worlds also contain region files, which look like save markers.
    # A marker rooted at the generated-world directory is terrain, not a save.
    marker_prefixes.difference_update(generated_world_prefixes)
    if len(marker_prefixes) > 1:
        labels = ", ".join(sorted(PurePosixPath(*prefix).as_posix() or "." for prefix in marker_prefixes))
        raise ValueError(f"7 Days to Die save archive contains multiple save roots: {labels}")
    if len(generated_world_prefixes) > 1:
        labels = ", ".join(
            sorted(PurePosixPath(*prefix).as_posix() for prefix in generated_world_prefixes)
        )
        raise ValueError(f"7 Days to Die save archive contains multiple generated worlds: {labels}")
    if not marker_prefixes and not generated_world_prefixes:
        raise ValueError("7 Days to Die save archive does not contain recognizable save or generated-world files.")

    content_prefix = next(iter(marker_prefixes), None)
    generated_world_prefix = next(iter(generated_world_prefixes), None)
    allowed_prefixes = tuple(
        prefix for prefix in (content_prefix, generated_world_prefix) if prefix is not None
    )
    for path in file_paths:
        if _sevendays_archive_path_is_ignorable(path):
            continue
        if not any(path.parts[: len(prefix)] == prefix for prefix in allowed_prefixes):
            raise ValueError(f"7 Days to Die save archive contains files outside the save root: {path.as_posix()}")

    game_world, game_name = _sevendays_archive_save_target(content_prefix) if content_prefix is not None else (None, None)
    generated_world = generated_world_prefix[-1] if generated_world_prefix is not None else None
    if game_world is not None and generated_world is not None and game_world != generated_world:
        raise ValueError(
            "7 Days to Die save archive has different save and generated-world names: "
            f"{game_world!r} and {generated_world!r}."
        )
    return SevenDaysSaveArchiveInspection(
        content_prefix=content_prefix,
        game_world=game_world or generated_world,
        game_name=game_name,
        generated_world_prefix=generated_world_prefix,
        generated_world=generated_world,
        file_count=len(file_paths),
    )


def extract_sevendays_save_archive(
    *,
    archive_path: Path,
    destination: Path | None = None,
    generated_world_destination: Path | None = None,
    inspection: SevenDaysSaveArchiveInspection | None = None,
) -> SevenDaysSaveArchiveInspection:
    inspection = inspection or inspect_sevendays_save_archive(archive_path)
    if inspection.content_prefix is not None and destination is None:
        raise ValueError("7 Days to Die save archive requires a save destination.")
    if inspection.generated_world_prefix is not None and generated_world_destination is None:
        raise ValueError("7 Days to Die world archive requires a generated-world destination.")
    entries = _sevendays_save_archive_entries(archive_path)
    if destination is not None:
        destination.mkdir(parents=True, exist_ok=True)
    if generated_world_destination is not None:
        generated_world_destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive_path, "r") as archive:
        for member, path in entries:
            if _sevendays_archive_path_is_ignorable(path):
                continue
            extraction_destination = destination
            content_prefix = inspection.content_prefix
            if (
                inspection.generated_world_prefix is not None
                and path.parts[: len(inspection.generated_world_prefix)] == inspection.generated_world_prefix
            ):
                if generated_world_destination is None:
                    raise RuntimeError("Generated-world destination unexpectedly missing.")
                extraction_destination = generated_world_destination
                content_prefix = inspection.generated_world_prefix
            if extraction_destination is None or content_prefix is None:
                raise RuntimeError("Save destination unexpectedly missing.")
            relative_path = _strip_sevendays_archive_content_prefix(path, content_prefix)
            if relative_path is None:
                continue
            target = extraction_destination.joinpath(*relative_path.parts)
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member, "r") as source, target.open("wb") as output:
                shutil.copyfileobj(source, output)
    return inspection


def _sevendays_save_archive_entries(archive_path: Path) -> list[tuple[zipfile.ZipInfo, PurePosixPath]]:
    return validated_zip_entries(
        archive_path,
        archive_label="7 Days to Die save upload",
        limits=config.NODE_API_ARCHIVE_LIMITS,
    )


def _sevendays_save_marker_prefix(path: PurePosixPath) -> tuple[str, ...] | None:
    parts = path.parts
    if not parts:
        return None
    if parts[-1].casefold() in _SEVENDAYS_SAVE_ROOT_FILE_MARKERS:
        return parts[:-1]
    for index, part in enumerate(parts[:-1]):
        if part.casefold() in _SEVENDAYS_SAVE_ROOT_DIRECTORY_MARKERS:
            return parts[:index]
    return None


def _sevendays_generated_world_prefix(path: PurePosixPath) -> tuple[str, ...] | None:
    if path.parts[-1].casefold() not in _SEVENDAYS_GENERATED_WORLD_FILE_MARKERS:
        return None
    for index, part in enumerate(path.parts[:-1]):
        if part.casefold() == "generatedworlds":
            if index + 1 < len(path.parts) - 1:
                return path.parts[: index + 2]
            return None
        if part.casefold() == "saves":
            return None
    if len(path.parts) >= 2:
        return path.parts[:-1]
    return None


def _sevendays_archive_save_target(content_prefix: tuple[str, ...]) -> tuple[str | None, str | None]:
    for index, part in enumerate(content_prefix[:-2]):
        if part.casefold() == "saves":
            return (content_prefix[index + 1], content_prefix[index + 2])
    if len(content_prefix) >= 2:
        return (content_prefix[-2], content_prefix[-1])
    if len(content_prefix) == 1:
        return (None, content_prefix[0])
    return (None, None)


def _sevendays_archive_path_is_ignorable(path: PurePosixPath) -> bool:
    return any(part.startswith(".") or part == "__MACOSX" for part in path.parts)


def _strip_sevendays_archive_content_prefix(
    path: PurePosixPath,
    content_prefix: tuple[str, ...],
) -> PurePosixPath | None:
    parts = path.parts
    if parts[: len(content_prefix)] != content_prefix:
        return None
    parts = parts[len(content_prefix) :]
    if not parts:
        return None
    return PurePosixPath(*parts)


_GAME_DIFFICULTY_CHOICES = ChoiceSpec(
    ChoiceOption("0", "Scavenger"),
    ChoiceOption("1", "Adventurer"),
    ChoiceOption("2", "Nomad"),
    ChoiceOption("3", "Warrior"),
    ChoiceOption("4", "Survivalist"),
    ChoiceOption("5", "Insane"),
)

_DEATH_PENALTY_CHOICES = ChoiceSpec(
    ChoiceOption("0", "Nothing"),
    ChoiceOption("1", "Xp Penalty"),
    ChoiceOption("2", "Injured"),
    ChoiceOption("3", "Permanent Death"),
)

_DROP_ON_DEATH_CHOICES = ChoiceSpec(
    ChoiceOption("0", "Nothing"),
    ChoiceOption("1", "Everything"),
    ChoiceOption("2", "Toolbelt"),
    ChoiceOption("3", "Backpack"),
    ChoiceOption("4", "Delete All"),
)

_DROP_ON_QUIT_CHOICES = ChoiceSpec(
    ChoiceOption("0", "Nothing"),
    ChoiceOption("1", "Everything"),
    ChoiceOption("2", "Toolbelt"),
    ChoiceOption("3", "Backpack"),
)

_CAMERA_RESTRICTION_CHOICES = ChoiceSpec(
    ChoiceOption("0", "First Or Third Person"),
    ChoiceOption("1", "First Person Only"),
    ChoiceOption("2", "Third Person Only"),
)

_ENEMY_DIFFICULTY_CHOICES = ChoiceSpec(
    ChoiceOption("0", "Normal"),
    ChoiceOption("1", "Feral"),
)

_ZOMBIE_FERAL_SENSE_CHOICES = ChoiceSpec(
    ChoiceOption("0", "Off"),
    ChoiceOption("1", "Day"),
    ChoiceOption("2", "Night"),
    ChoiceOption("3", "All"),
)

_PLAYER_KILLING_MODE_CHOICES = ChoiceSpec(
    ChoiceOption("0", "No Killing"),
    ChoiceOption("1", "Kill Allies Only"),
    ChoiceOption("2", "Kill Strangers Only"),
    ChoiceOption("3", "Kill Everyone"),
)

_ALLOW_SPAWN_NEAR_FRIEND_CHOICES = ChoiceSpec(
    ChoiceOption("0", "Disabled"),
    ChoiceOption("1", "Always"),
    ChoiceOption("2", "Forest Only"),
)

_LAND_CLAIM_DECAY_MODE_CHOICES = ChoiceSpec(
    ChoiceOption("0", "Slow (Linear)"),
    ChoiceOption("1", "Fast (Exponential)"),
    ChoiceOption("2", "None Until Expired"),
)

_AI_SMELL_MODE_CHOICES = ChoiceSpec(
    ChoiceOption("0", "Off"),
    ChoiceOption("1", "Walk"),
    ChoiceOption("2", "Jog"),
    ChoiceOption("3", "Run"),
    ChoiceOption("4", "Sprint"),
    ChoiceOption("5", "Nightmare"),
)

_SETTIME_CHOICES = ChoiceSpec(
    ChoiceOption("day", "Day"),
    ChoiceOption("night", "Night"),
    strict=False,
)

_SERVER_REGION_CHOICES = ChoiceSpec(
    ChoiceOption("NorthAmericaEast", "N.America East"),
    ChoiceOption("NorthAmericaWest", "N.America West"),
    ChoiceOption("CentralAmerica", "Central America"),
    ChoiceOption("SouthAmerica", "South America"),
    ChoiceOption("Europe", "Europe"),
    ChoiceOption("Russia", "Russia"),
    ChoiceOption("Asia", "Asia"),
    ChoiceOption("MiddleEast", "Middle East"),
    ChoiceOption("Africa", "Africa"),
    ChoiceOption("Oceania", "Oceania"),
)

_SERVER_VISIBILITY_CHOICES = ChoiceSpec(
    ChoiceOption("2", "Public"),
    ChoiceOption("1", "Friends"),
    ChoiceOption("0", "Hidden"),
)

_WORLD_GEN_SIZE_CHOICES = ChoiceSpec(
    ChoiceOption("2048"),
    ChoiceOption("3072"),
    ChoiceOption("4096"),
    ChoiceOption("5120"),
    ChoiceOption("6144", "Small"),
    ChoiceOption("7168"),
    ChoiceOption("8192", "Medium"),
    ChoiceOption("9216"),
    ChoiceOption("10240", "Large"),
)

_UNDEAD_LEGACY_WORLD_GEN_SIZE_CHOICES = ChoiceSpec(
    *_WORLD_GEN_SIZE_CHOICES.options,
    *(ChoiceOption(str(size)) for size in range(11 * 1024, 16 * 1024, 1024)),
)

_TRADER_BIOME_CHOICES = ChoiceSpec(
    ChoiceOption("forest", "Forest"),
    ChoiceOption("burntforest", "Burnt Forest"),
    ChoiceOption("desert", "Desert"),
    ChoiceOption("snow", "Snow"),
    ChoiceOption("wasteland", "Wasteland"),
)


@dataclass(frozen=True, slots=True)
class TraderBiomeDefinition:
    key: str
    label: str
    partial_name: str
    default_biome: str


_TRADER_BIOME_DEFINITIONS: tuple[TraderBiomeDefinition, ...] = (
    TraderBiomeDefinition(
        key="TraderRektBiome",
        label="Trader Rekt Biome",
        partial_name="trader_rekt",
        default_biome="forest",
    ),
    TraderBiomeDefinition(
        key="TraderJenBiome",
        label="Trader Jen Biome",
        partial_name="trader_jen",
        default_biome="burntforest",
    ),
    TraderBiomeDefinition(
        key="TraderBobBiome",
        label="Trader Bob Biome",
        partial_name="trader_bob",
        default_biome="desert",
    ),
    TraderBiomeDefinition(
        key="TraderHughBiome",
        label="Trader Hugh Biome",
        partial_name="trader_hugh",
        default_biome="snow",
    ),
    TraderBiomeDefinition(
        key="TraderJoelBiome",
        label="Trader Joel Biome",
        partial_name="trader_joel",
        default_biome="wasteland",
    ),
)
TRADER_BIOME_KEYS: frozenset[str] = frozenset(definition.key for definition in _TRADER_BIOME_DEFINITIONS)
_TRADER_BIOME_VALUES = _TRADER_BIOME_CHOICES.raw_values()


def _quote_console_argument(raw_value: str) -> str:
    cleaned_value = " ".join(raw_value.strip().splitlines()).replace('"', "'")
    if cleaned_value == "":
        raise ValueError("Console argument cannot be empty")
    return f'"{cleaned_value}"'


@dataclass(frozen=True, slots=True)
class SevenDaysAdminAddRequest:
    subject: str
    permission_level: int


def parse_admin_add_value(raw_value: str) -> SevenDaysAdminAddRequest:
    stripped_value = raw_value.strip()
    if stripped_value == "":
        raise ValueError("Admin add requires a player or platform identifier and permission level")

    subject_part: str
    level_part: str
    if "|" in stripped_value:
        subject_part, level_part = stripped_value.rsplit("|", 1)
    else:
        subject_part, separator, level_part = stripped_value.rpartition(" ")
        if separator == "":
            raise ValueError("Admin add requires `<player or id> <permission level>`")

    subject = subject_part.strip().strip('"')
    level_text = level_part.strip()
    if subject == "":
        raise ValueError("Admin add subject cannot be empty")
    if not _is_non_negative_int(level_text):
        raise ValueError("Admin add permission level must be a whole number between 0 and 1000")

    permission_level = int(level_text)
    if permission_level < 0 or permission_level > 1000:
        raise ValueError("Admin add permission level must be between 0 and 1000")

    return SevenDaysAdminAddRequest(subject=subject, permission_level=permission_level)


async def _send_console_command(
    app: "SevenDays",
    command: str | tuple[str, ...],
    *,
    success_text: str,
    response_text: str | None = None,
) -> ConsoleActionResult:
    was_sent = await app._relay.send(command)
    if not was_sent:
        command_text = command if isinstance(command, str) else "; ".join(command)
        raise RuntimeError(f"Failed to send console command: {command_text}")
    return ConsoleActionResult(summary=success_text, text=response_text, source=ConsoleResponseSource.TELNET)


async def _console_saveworld(app_obj: object, _value: object | None) -> ConsoleActionResult:
    app = cast(SevenDays, app_obj)
    return await _send_console_command(app, "saveworld", success_text=f"{app.friendly}: world save requested.")


async def _request_graceful_shutdown(app: "SevenDays") -> tuple[bool, bool]:
    save_sent = bool(await app._relay.send("saveworld"))
    if save_sent:
        await asyncio.sleep(0.1)
    shutdown_sent = bool(await app._relay.send("shutdown"))
    return (save_sent, shutdown_sent)


async def _console_shutdown(app_obj: object, _value: object | None) -> ConsoleActionResult:
    app = cast(SevenDays, app_obj)
    save_sent, shutdown_sent = await _request_graceful_shutdown(app)
    if not save_sent:
        raise RuntimeError("Failed to send console command: saveworld")
    if not shutdown_sent:
        raise RuntimeError("Failed to send console command: shutdown")
    return ConsoleActionResult(
        summary=f"{app.friendly}: world save and shutdown requested.",
        source=ConsoleResponseSource.TELNET,
    )


async def _console_settime(app_obj: object, value: object | None) -> ConsoleActionResult:
    app = cast(SevenDays, app_obj)
    target = cast(str, value)
    return await _send_console_command(app, f"settime {target}", success_text=f"{app.friendly}: time command sent.")


async def _console_set_blood_moon_day(app_obj: object, value: object | None) -> ConsoleActionResult:
    app = cast(SevenDays, app_obj)
    day = cast(int, value)
    return await _send_console_command(
        app,
        (f"setgamestat BloodMoonDay {day}", "getgamestat BloodMoonDay"),
        success_text=f"{app.friendly}: Blood Moon day {day} requested.",
    )


async def _console_raw_command(app_obj: object, value: object | None) -> ConsoleActionResult:
    app = cast(SevenDays, app_obj)
    command = cast(str, value)
    return await _send_console_command(
        app,
        command,
        success_text=f"{app.friendly}: console command sent.",
    )


async def _console_getsandboxoptions(app_obj: object, value: object | None) -> ConsoleActionResult:
    del value
    app = cast(SevenDays, app_obj)
    if not await app.request_sandbox_options():
        raise RuntimeError("Failed to send console command: getsandboxoptions")
    return ConsoleActionResult(
        summary=f"{app.friendly}: sandbox options requested.",
        text="Sandbox options are written to the 7D2D stdout feed.",
        source=ConsoleResponseSource.TELNET,
    )


async def _console_say(app_obj: object, value: object | None) -> ConsoleActionResult:
    app = cast(SevenDays, app_obj)
    message = cast(str, value)
    command = f"say {_quote_console_argument(message)}"
    return await _send_console_command(app, command, success_text=f"{app.friendly}: broadcast sent.")


async def _console_kick(app_obj: object, value: object | None) -> ConsoleActionResult:
    app = cast(SevenDays, app_obj)
    subject = cast(str, value)
    command = f"kick {_quote_console_argument(subject)}"
    return await _send_console_command(app, command, success_text=f"{app.friendly}: kick requested for `{subject}`.")


async def _console_admin_add(app_obj: object, value: object | None) -> ConsoleActionResult:
    app = cast(SevenDays, app_obj)
    request = cast(SevenDaysAdminAddRequest, value)
    command = f"admin add {_quote_console_argument(request.subject)} {request.permission_level}"
    return await _send_console_command(
        app,
        command,
        success_text=f"{app.friendly}: admin add requested for `{request.subject}` at level `{request.permission_level}`.",
    )


async def _console_admin_remove(app_obj: object, value: object | None) -> ConsoleActionResult:
    app = cast(SevenDays, app_obj)
    subject = cast(str, value)
    command = f"admin remove {_quote_console_argument(subject)}"
    return await _send_console_command(
        app,
        command,
        success_text=f"{app.friendly}: admin removal requested for `{subject}`.",
    )


_SEVENDAYS_MESSAGE_PARAMETER = ConsoleActionParameter[str](
    key="message",
    label="Message",
    value_type=str,
    validator=_is_non_empty_text,
    desc="Broadcast message to send with `say`.",
    max_length=200,
    multiline=True,
)
_SEVENDAYS_SETTIME_PARAMETER = ConsoleActionParameter[str](
    key="time",
    label="Time",
    value_type=str,
    choices=_SETTIME_CHOICES,
    validator=_is_non_empty_text,
    desc="Use `day`, `night`, `1300`, or `<day> <hour> <minute>` like `6 15 0`.",
    max_length=32,
)
_SEVENDAYS_BLOOD_MOON_DAY_PARAMETER = ConsoleActionParameter[int](
    key="day",
    label="Blood Moon Day",
    value_type=int,
    validator=_is_blood_moon_day,
    desc="Enter a positive in-game day number, e.g. 42. Run before the horde starts.",
    max_length=len(str(_MAX_BLOOD_MOON_DAY)),
)
_SEVENDAYS_RAW_COMMAND_PARAMETER = ConsoleActionParameter[str](
    key="command",
    label="Command",
    value_type=str,
    validator=_is_non_empty_text,
    desc="Raw 7D2D console command without a leading slash.",
    max_length=500,
    multiline=True,
)
_SEVENDAYS_PLAYER_PARAMETER = ConsoleActionParameter[str](
    key="player",
    label="Player Or Id",
    value_type=str,
    validator=_is_non_empty_text,
    desc="Player name, entity id, or platform/Steam id.",
    max_length=120,
)
_SEVENDAYS_ADMIN_ADD_PARAMETER = ConsoleActionParameter[SevenDaysAdminAddRequest](
    key="admin_add",
    label="Player Or Id + Level",
    value_type=parse_admin_add_value,
    desc="Enter `<player or id> | <permission level>`. A plain trailing level like `Alice 0` also works.",
    max_length=160,
)

async def _console_check_undead_legacy(app_obj: object, _value: object | None) -> ConsoleActionResult:
    app = cast(SevenDays, app_obj)
    app._require_maintenance_idle()
    async with app._maintenance_lock:
        issues = await run_blocking(
            inspect_undead_legacy_installation,
            app.directory,
            game_version=app.cfg.version,
            deep=True,
        )
    return ConsoleActionResult(
        summary="Undead Legacy is healthy."
        if not issues
        else f"Undead Legacy needs attention: {len(issues)} issue(s).",
        success=not issues,
        text="\n".join(issue.message for issue in issues)
        or "Required files, game version, loader and launch configuration checked.",
    )


async def _console_repair_undead_legacy(app_obj: object, _value: object | None) -> ConsoleActionResult:
    app = cast(SevenDays, app_obj)
    if app.check_running():
        raise RuntimeError("Stop the server before repairing Undead Legacy.")
    app._require_maintenance_idle()
    async with app._maintenance_lock:
        messages: list[str] = []
        await repair_undead_legacy_installation(
            app.directory,
            game_version=app.cfg.version,
            cache_directory=undead_legacy_download_cache_directory(root=config.DIR_OPT, node_name=config.NODE_NAME),
            report=messages.append,
        )
    return ConsoleActionResult(summary="Undead Legacy repair completed.", text="\n".join(messages))


_UNDEAD_LEGACY_CONSOLE_ACTIONS: tuple[ConsoleAction, ...] = (
    ConsoleAction(
        key="check_undead_legacy",
        hints=console_hints.INSPECT,
        label="Check Undead Legacy",
        description="Verify the installed UL release, required files and launch configuration.",
        power_level=Power_Level.user,
        execute=_console_check_undead_legacy,
        requires_running=False,
    ),
    ConsoleAction(
        key="repair_undead_legacy",
        hints=console_hints.REPAIR,
        label="Repair Undead Legacy",
        description="Stop the server first. Restore this release's managed files and loader; keep saves, gameplay settings and add-ons.",
        power_level=Power_Level.sudo,
        execute=_console_repair_undead_legacy,
        requires_running=False,
    ),
)


_SEVENDAYS_CONSOLE_ACTIONS: tuple[ConsoleAction, ...] = (
    ConsoleAction(
        key="saveworld",
        hints=console_hints.SAVE,
        label="Save World",
        description="Flush world state to disk.",
        power_level=Power_Level.user,
        execute=_console_saveworld,
    ),
    ConsoleAction(
        key="say",
        hints=console_hints.BROADCAST,
        label="Say",
        description="Broadcast a message to all players.",
        power_level=Power_Level.user,
        execute=_console_say,
        parameter=_SEVENDAYS_MESSAGE_PARAMETER,
    ),
    ConsoleAction(
        key="settime",
        hints=console_hints.TIME,
        label="Set Time",
        description="Set the world time to day, night, or a specific value.",
        power_level=Power_Level.sudo,
        execute=_console_settime,
        parameter=_SEVENDAYS_SETTIME_PARAMETER,
    ),
    ConsoleAction(
        key="set_blood_moon_day",
        hints=console_hints.WORLD,
        label="Set Blood Moon Day",
        description="Schedule the next Blood Moon for a specific in-game day.",
        power_level=Power_Level.sudo,
        execute=_console_set_blood_moon_day,
        parameter=_SEVENDAYS_BLOOD_MOON_DAY_PARAMETER,
    ),
    ConsoleAction(
        key="raw_command",
        hints=console_hints.COMMAND,
        label="Run Command",
        description="Send a raw command to the 7D2D console.",
        power_level=Power_Level.sudo,
        execute=_console_raw_command,
        parameter=_SEVENDAYS_RAW_COMMAND_PARAMETER,
    ),
    ConsoleAction(
        key="getsandboxoptions",
        hints=console_hints.INSPECT,
        label="Get Sandbox Options",
        description="Request the sandbox option dump added in 7D2D 3.0 b259.",
        power_level=Power_Level.user,
        execute=_console_getsandboxoptions,
        min_app_version=_SEVENDAYS_SANDBOX_OPTIONS_MIN_VERSION,
    ),
    ConsoleAction(
        key="kick",
        hints=console_hints.PLAYER,
        label="Kick Player",
        description="Disconnect a player from the server.",
        power_level=Power_Level.sudo,
        execute=_console_kick,
        parameter=_SEVENDAYS_PLAYER_PARAMETER,
    ),
    ConsoleAction(
        key="admin_add",
        hints=console_hints.ConsoleHints(category="Players", icon="shield-check", confirm=True, player_suffix=" | "),
        label="Admin Add",
        description="Grant admin access to a player or platform identifier.",
        power_level=Power_Level.sudo,
        execute=_console_admin_add,
        parameter=_SEVENDAYS_ADMIN_ADD_PARAMETER,
    ),
    ConsoleAction(
        key="admin_remove",
        hints=console_hints.ACCESS,
        label="Admin Remove",
        description="Remove admin access from a player or platform identifier.",
        power_level=Power_Level.sudo,
        execute=_console_admin_remove,
        parameter=_SEVENDAYS_PLAYER_PARAMETER,
    ),
    ConsoleAction(
        key="shutdown",
        hints=console_hints.SHUTDOWN,
        label="Shutdown",
        description="Save the world, then gracefully stop the 7D2D server.",
        power_level=Power_Level.sudo,
        execute=_console_shutdown,
    ),
)


_SEVENDAYS_BUILTIN_MOD_NAMES = frozenset(
    {
        "0_TFP_Harmony",
        "TFP_CommandExtensions",
        "TFP_MapRendering",
        "TFP_WebServer",
        "Xample_MarkersMod",
    }
)
_SEVENDAYS_MOD_INFO_FILENAMES: Mapping[ModPlacement, str] = {
    ModPlacement.SERVER_ENABLED: "ModInfo.xml",
    ModPlacement.SERVER_DISABLED: "ModInfo.xml.disabled",
    ModPlacement.CLIENT_ONLY: "ModInfo.xml.client",
}


_SEVENDAYS_MANAGED_MODS = {
    definition.directory_name: definition for definition in (BAG_TIMER_MOD, SPAWN_ABUNDANCE_MOD, PROFILE_MIGRATION_MOD)
}
_SEVENDAYS_MANAGED_SETTING_KEYS = BAG_TIMER_KEYS | SPAWN_ABUNDANCE_KEYS


class Mod_7D2D(Mod):
    def __init__(self, cfg: Mod_Config):
        self._migrate_managed_mod_classification(cfg)
        installation = load_undead_legacy_installation(cfg.directory.parent)
        self._overhaul_installation = (
            installation if installation is not None and cfg.name in installation.mod_names else None
        )
        super().__init__(cfg)

    @staticmethod
    def _migrate_managed_mod_classification(cfg: Mod_Config) -> None:
        if cfg.name in _SEVENDAYS_MANAGED_MODS:
            cfg.mod_type = ModType.YUKIBOT
            if cfg.download_block_reason is ModDownloadBlockReason.BUILTIN:
                cfg.download_block_reason = None
            override = cfg.classification_override
            if override is not None and (
                override.mod_type is not ModType.YUKIBOT
                or override.download_block_reason is ModDownloadBlockReason.BUILTIN
            ):
                cfg.classification_override = ModClassificationOverride(
                    mod_type=ModType.YUKIBOT,
                    download_block_reason=(
                        None if override.download_block_reason is ModDownloadBlockReason.BUILTIN
                        else override.download_block_reason
                    ),
                )

    @staticmethod
    def name_from_upload(src: Path) -> str:
        return src.name if src.is_dir() else src.stem

    @staticmethod
    def _existing_mod_info_placements(mod_directory: Path) -> tuple[ModPlacement, ...]:
        return tuple(
            placement
            for placement, filename in _SEVENDAYS_MOD_INFO_FILENAMES.items()
            if (mod_directory / filename).is_file()
        )

    @classmethod
    def _archive_mod_info_path(cls, mod_directory: Path) -> Path:
        placements = cls._existing_mod_info_placements(mod_directory)
        if len(placements) != 1:
            raise ValueError("7D2D mod archive must contain exactly one ModInfo.xml placement at its root.")
        return mod_directory / _SEVENDAYS_MOD_INFO_FILENAMES[placements[0]]

    @classmethod
    def _validate_archive_root(cls, mod_directory: Path) -> None:
        _read_modinfo_root(cls._archive_mod_info_path(mod_directory))

    @classmethod
    def set_archive_placement(cls, mod_directory: Path, placement: ModPlacement) -> None:
        """Apply a placement marker to an already validated mod upload."""
        source = cls._archive_mod_info_path(mod_directory)
        target = mod_directory / _SEVENDAYS_MOD_INFO_FILENAMES[placement]
        if source != target:
            source.rename(target)

    @classmethod
    def iter_candidates(cls, folder: Path) -> tuple[Path, ...]:
        candidates: list[Path] = []
        for pointer in sorted(folder.iterdir(), key=lambda item: item.name.casefold()):
            if not pointer.is_dir():
                continue
            if cls._existing_mod_info_placements(pointer):
                candidates.append(pointer)
        return tuple(candidates)

    @classmethod
    def config_from_candidate(
        cls,
        candidate: Path,
        modcf_cls: type[Mod_Config],
        *,
        folder: Path,
    ) -> Mod_Config | None:
        placements = cls._existing_mod_info_placements(candidate)
        if len(placements) != 1:
            raise RuntimeError(f"7D2D mod has conflicting ModInfo.xml placements: {candidate}")
        placement = placements[0]
        return modcf_cls(
            name=candidate.name,
            directory=folder,
            placement=placement,
            mod_type=ModType.CLIENT if placement is ModPlacement.CLIENT_ONLY else ModType.REGULAR,
        )

    @property
    def mod_info_enabled_path(self) -> Path:
        return self.path_for_placement(ModPlacement.SERVER_ENABLED)

    @property
    def mod_info_disabled_path(self) -> Path:
        return self.path_for_placement(ModPlacement.SERVER_DISABLED)

    @property
    def mod_info_client_path(self) -> Path:
        return self.path_for_placement(ModPlacement.CLIENT_ONLY)

    def path_for_placement(self, placement: ModPlacement) -> Path:
        return self.enabled_path / _SEVENDAYS_MOD_INFO_FILENAMES[placement]

    @property
    def path(self) -> Path:
        return self.enabled_path

    @property
    def storage_path(self) -> Path:
        """The whole mod directory remains in place when ModInfo.xml is disabled."""
        return self.enabled_path

    def download_archive_path_rewrites(self) -> tuple[tuple[PurePosixPath, PurePosixPath], ...]:
        if self.cfg.placement is ModPlacement.SERVER_ENABLED:
            return ()
        return (
            (
                PurePosixPath(_SEVENDAYS_MOD_INFO_FILENAMES[self.cfg.placement]),
                PurePosixPath(_SEVENDAYS_MOD_INFO_FILENAMES[ModPlacement.SERVER_ENABLED]),
            ),
        )

    def default_mod_type(self) -> ModType:
        if self.name in _SEVENDAYS_MANAGED_MODS:
            return ModType.YUKIBOT
        if self.name in _SEVENDAYS_BUILTIN_MOD_NAMES or self._managed_overhaul_component:
            return ModType.BUILTIN
        return ModType.REGULAR

    @property
    def mod_type(self) -> ModType:
        if self.name in _SEVENDAYS_MANAGED_MODS:
            return ModType.YUKIBOT
        return ModType.BUILTIN if self._managed_overhaul_component else super().mod_type

    @property
    def download_block_reason(self) -> ModDownloadBlockReason | None:
        return ModDownloadBlockReason.BUILTIN if self._managed_overhaul_component else super().download_block_reason

    @property
    def _managed_overhaul_component(self) -> bool:
        return self._overhaul_installation is not None

    @property
    def file_mutation_error(self) -> str | None:
        if self.name in _SEVENDAYS_MANAGED_MODS:
            tab = "Properties" if self.name == PROFILE_MIGRATION_MOD.directory_name else "Settings"
            return f"This mod is managed in {tab}."
        if self._managed_overhaul_component:
            return "Undead Legacy components are managed by the instance and cannot be replaced, removed, or disabled as add-on mods."
        return None

    def exists(self) -> bool:
        return self.enabled_path.is_dir() and bool(
            self._existing_mod_info_placements(self.enabled_path)
        )

    def sync_enabled_state(self) -> None:
        placements = self._existing_mod_info_placements(self.enabled_path)
        if len(placements) > 1:
            raise RuntimeError(f"7D2D mod has files in multiple placements: {self.name}")
        if placements:
            self.cfg.set_placement(placements[0])
        else:
            self.cfg.set_placement(self.cfg.placement)

    def _current_mod_info_path(self) -> Path | None:
        self.sync_enabled_state()
        if self.mod_info_enabled_path.exists():
            return self.mod_info_enabled_path
        if self.mod_info_disabled_path.exists():
            return self.mod_info_disabled_path
        if self.mod_info_client_path.exists():
            return self.mod_info_client_path
        return None

    def _mod_info_value(self, field_name: str) -> str | None:
        pointer = self._current_mod_info_path()
        return None if pointer is None else _read_modinfo_value(pointer, field_name)

    def detect_version(self) -> str | None:
        if self._overhaul_installation is not None and self.name == "UndeadLegacy":
            return self._overhaul_installation.version
        return self._mod_info_value("Version")

    def detect_friendly(self) -> str | None:
        return self._mod_info_value("DisplayName")

    def detect_description(self) -> str | None:
        return self._mod_info_value("Description")

    def native_metadata_id(self) -> str | None:
        return self._mod_info_value("Name")

    def metadata_fallback_id(self) -> str:
        return (self.native_metadata_id() or self.name).casefold()

    def detect_mod_page(self) -> ModPageLink | None:
        return _mod_page_from_sevendays_website(self._mod_info_value("Website"))

    def sync_metadata(self) -> None:
        self._migrate_managed_mod_classification(self.cfg)
        super().sync_metadata()
        detected_page = self.detect_mod_page()
        if detected_page is None:
            return
        detected_provider = known_mod_page_provider_for_url(detected_page.url)
        if any(
            known_mod_page_provider_for_url(existing_page.url) is detected_provider
            for existing_page in self.cfg.mod_pages
        ):
            return
        self.cfg.mod_pages = (*self.cfg.mod_pages, detected_page)

    async def install(self, src: Path, atomic: bool = True) -> None:
        self.require_file_mutation()
        await self._handle_extr(src, atomic, validate_root=self._validate_archive_root)

    async def install_client(self, src: Path, atomic: bool = True) -> None:
        await self.install(src, atomic)

    async def _enable_file(self, override_coremod: bool = False) -> Path:
        self.require_file_mutation()
        if not override_coremod:
            self.is_coremod()
        await run_blocking(File_Utils.move, self.mod_info_disabled_path, self.mod_info_enabled_path)
        self.cfg.set_placement(ModPlacement.SERVER_ENABLED)
        return self.enabled_path

    async def _disable_file(self, override_coremod: bool = False) -> Path:
        self.require_file_mutation()
        if not override_coremod:
            self.is_coremod()
        await run_blocking(File_Utils.move, self.mod_info_enabled_path, self.mod_info_disabled_path)
        self.cfg.set_placement(ModPlacement.SERVER_DISABLED)
        return self.enabled_path


def _game_definitions(pointer: Path, selector: str) -> Mapping[str, str]:
    """Index base IDs without retaining the definitions' property and effect trees."""
    target = selector.split("/")
    tags: list[str] = []
    names: list[str] = []
    try:
        with pointer.open("rb") as stream:
            # ElementTree types the payload as Any when events are selected explicitly.
            events = cast("Iterable[tuple[str, ET.Element[str]]]", ET.iterparse(stream, events=("start", "end")))
            for event, element in events:
                if event == "start":
                    if not tags and element.tag != target[0]:
                        raise ValueError("Unexpected game definitions root.")
                    tags.append(element.tag)
                else:
                    if tags == target:
                        name = element.get("name")
                        if not name:
                            raise ValueError("Missing game definition name.")
                        names.append(name)
                    tags.pop()
                    element.clear()
    except (ET.ParseError, LookupError) as error:
        raise ValueError("Invalid game definitions.") from error
    return reference_ids(names)


@dataclass(frozen=True, slots=True)
class _WorldCatalogue:
    generated: tuple[str, ...]
    saves: tuple[tuple[str, str], ...]
    choices: ChoiceSpec
    conditions: tuple[SettingCondition, ...]


class SevenDays_Settings(App_Settings):
    def __init__(
        self,
        pointer: Path,
        *,
        rwgmixer_pointer: Path | None = None,
        version_getter: Callable[[], AppVersion | None] | None = None,
        maintenance_lock: asyncio.Lock | None = None,
    ) -> None:
        _ensure_serverconfig_userdata_redirect(pointer)
        self._undead_legacy = load_undead_legacy_installation(pointer.parent) is not None
        self._maintenance_lock = maintenance_lock
        self._loaded_timers: dict[BagTimerKey, int] = {}
        self._loaded_abundance: dict[SpawnAbundanceKey, int] = {}
        self._world_catalogue: _WorldCatalogue | None = None
        self.rwgmixer_pointer = rwgmixer_pointer or pointer.parent / "Data" / "Config" / "rwgmixer.xml"
        multiplier = IntSettingSpec.with_slider(MULTIPLIER_SLIDER_STOPS, input_unit="%")
        slots = IntSettingSpec(input_unit="slots")
        blocks = IntSettingSpec(input_unit="blocks")
        days = IntSettingSpec(input_unit="days")
        hours = IntSettingSpec(input_unit="h")
        minutes = IntSettingSpec(input_unit="minutes")
        options = [
            Setting[str](
                StringSettingSpec(),
                Setting_Label.serv_name,
                "ServerName",
                [],
                default="My Game Host",
                desc="Name shown in the server browser.",
            ),
            Setting[str](
                StringSettingSpec(),
                Setting_Label.serv_desc,
                "ServerDescription",
                [],
                default="A 7 Days to Die server",
                desc="Description shown in the server browser.",
                paragraph=True,
            ),
            Setting[str](
                StringSettingSpec(
                    allow_blank=True,
                    is_sensitive=True,
                    do_hide=Power_Level.user,
                ),
                Setting_Label.password,
                "ServerPassword",
                [],
                default="",
                power_level=Power_Level.sudo,
                desc="Password required to join. Leave blank for no password.",
            ),
            Setting[bool](
                BoolSettingSpec(),
                "Easy Anti-Cheat",
                "EACEnabled",
                [],
                default=True,
                power_level=Power_Level.sudo,
                desc="Require Easy Anti-Cheat for connecting clients.",
            ),
            Setting[str](
                StringSettingSpec(_SERVER_REGION_CHOICES),
                "Server Region",
                "Region",
                [],
                default="NorthAmericaEast",
                desc="Server browser region.",
            ),
            Setting[int](
                IntSettingSpec(_SERVER_VISIBILITY_CHOICES),
                Setting_Label.visibility,
                "ServerVisibility",
                [],
                default=2,
                desc="How the server appears in the browser.",
            ),
            Setting[int](
                IntSettingSpec(input_unit="KiB/s"),
                "World Transfer Speed (KiB/s)",
                "ServerMaxWorldTransferSpeedKiBs",
                [],
                default=512,
                power_level=Power_Level.sudo,
                desc="Maximum first-time world download rate per client in KiB/s. Game networking may impose a lower effective rate.",
            ),
            Setting[int](
                IntSettingSpec(min_value=1, input_unit="players"),
                Setting_Label.max_player,
                "ServerMaxPlayerCount",
                [],
                default=8,
                desc="Maximum concurrent players.",
            ),
            Setting[int](
                slots,
                "Reserved Slots",
                "ServerReservedSlots",
                [],
                default=0,
                power_level=Power_Level.sudo,
                desc="Slots reserved for players with the required permission level.",
            ),
            Setting[int](
                slots,
                "Admin Slots",
                "ServerAdminSlots",
                [],
                default=0,
                power_level=Power_Level.sudo,
                desc="Extra admin-only slots available after normal slots are full.",
            ),
            Setting[int](
                IntSettingSpec(),
                "Player Safe Zone Level",
                "PlayerSafeZoneLevel",
                [],
                default=5,
                desc="Spawn protection applies while the player is at or below this level.",
            ),
            Setting[int](
                hours,
                "Player Safe Zone Hours",
                "PlayerSafeZoneHours",
                [],
                default=5,
                desc="In-world hours that spawn protection remains active.",
            ),
            Setting[bool](
                BoolSettingSpec(),
                "Build Create",
                "BuildCreate",
                [],
                default=False,
                power_level=Power_Level.sudo,
                desc="Enable creative build mode cheats.",
            ),
            Setting[bool](
                BoolSettingSpec(),
                "Persistent Player Profiles",
                "PersistentPlayerProfiles",
                [],
                default=False,
                desc="Require players to keep the character profile they first joined with.",
            ),
            Setting[int](
                blocks,
                "Bedroll Dead Zone Size",
                "BedrollDeadZoneSize",
                [],
                default=15,
                desc="Radius of the no-spawn zone around a bedroll.",
            ),
            Setting[int](
                days,
                "Bedroll Expiry Time",
                "BedrollExpiryTime",
                [],
                default=45,
                desc="Real-world days a bedroll remains active after the owner was last online.",
            ),
            Setting[int](
                IntSettingSpec(
                    hints=SettingHints(special_values={"-1": "Disabled"}),
                    input_unit="days",
                    allow_negative=True,
                    min_value=0,
                ),
                "Chunk Reset Time",
                "MaxChunkAge",
                [],
                default=-1,
                desc="In-game days before unvisited, unprotected chunks reset to their original state. -1 disables resets.",
            ),
            Setting[int](
                IntSettingSpec(_ALLOW_SPAWN_NEAR_FRIEND_CHOICES),
                "Allow Spawn Near Friend",
                "AllowSpawnNearFriend",
                [],
                default=2,
                desc="Control whether first-time joins may spawn near online friends.",
                min_app_version=AppVersion(main="2.0"),
            ),
            Setting[int](
                IntSettingSpec(),
                "Max Spawned Zombies",
                "MaxSpawnedZombies",
                [],
                default=64,
                desc="World-wide zombie population cap.",
            ),
            Setting[int](
                IntSettingSpec(),
                "Max Spawned Animals",
                "MaxSpawnedAnimals",
                [],
                default=50,
                desc="World-wide wildlife population cap.",
            ),
            Setting[int](
                IntSettingSpec.with_slider(range(6, 13), min_value=6, max_value=12),
                "Server Max Allowed View Distance",
                "ServerMaxAllowedViewDistance",
                [],
                default=12,
                desc="Highest client view distance the server allows.",
            ),
            Setting[int](
                IntSettingSpec(),
                "Land Claim Count",
                "LandClaimCount",
                [],
                default=5,
                desc="Maximum active land claims per player.",
            ),
            Setting[int](
                blocks,
                "Land Claim Size",
                "LandClaimSize",
                [],
                default=41,
                desc="Protected keystone area size in blocks.",
            ),
            Setting[int](
                blocks,
                "Land Claim Dead Zone",
                "LandClaimDeadZone",
                [],
                default=30,
                desc="Minimum block distance between unrelated land claims.",
            ),
            Setting[int](
                days,
                "Land Claim Expiry Time",
                "LandClaimExpiryTime",
                [],
                default=7,
                desc="Real-world offline days before land claims expire.",
            ),
            Setting[int](
                IntSettingSpec(_LAND_CLAIM_DECAY_MODE_CHOICES),
                "Land Claim Decay Mode",
                "LandClaimDecayMode",
                [],
                default=0,
                desc="Choose how protection changes while claim owners are offline.",
            ),
            Setting[int](
                IntSettingSpec(),
                "Land Claim Online Durability Modifier",
                "LandClaimOnlineDurabilityModifier",
                [],
                default=4,
                desc="Protected block durability multiplier while the owner is online. `0` is infinite.",
            ),
            Setting[int](
                IntSettingSpec(),
                "Land Claim Offline Durability Modifier",
                "LandClaimOfflineDurabilityModifier",
                [],
                default=4,
                desc="Protected block durability multiplier while the owner is offline. `0` is infinite.",
            ),
            Setting[int](
                minutes,
                "Land Claim Offline Delay",
                "LandClaimOfflineDelay",
                [],
                default=0,
                desc="Minutes after logout before offline land-claim durability applies.",
            ),
            Setting[str](
                StringSettingSpec(
                    hints=SettingHints.for_reference("saves"), discover_choices=lambda: self._world_choices().choices,
                ),
                "Active World Save",
                _SEVENDAYS_GAME_WORLD_SETTING_KEY,
                [],
                default=_sevendays_existing_save_selection(game_world="Navezgane", game_name="MyGame"),
                power_level=Power_Level.sudo,
                desc="Choose an existing world/save pair, or choose Generate Fresh Random World below.",
            ),
            Setting[str](
                StringSettingSpec(allow_blank=True, hints=NEW_WORLD_HINTS),
                "World Gen Seed",
                "WorldGenSeed",
                [],
                default="MyGame",
                power_level=Power_Level.sudo,
                desc="Seed used only when generating a fresh random world.",
            ),
            Setting[int](
                IntSettingSpec(
                    _UNDEAD_LEGACY_WORLD_GEN_SIZE_CHOICES if self._undead_legacy else _WORLD_GEN_SIZE_CHOICES,
                    hints=NEW_WORLD_HINTS,
                ),
                "World Gen Size",
                "WorldGenSize",
                [],
                default=6144,
                power_level=Power_Level.sudo,
                desc="RWG world size in blocks, including the advanced generator's presets.",
            ),
            Setting[str](
                StringSettingSpec(
                    hints=NEW_WORLD_HINTS, raw_validator=lambda value: bool(_normalise_sevendays_game_name(value)),
                ),
                "Fresh Save Name",
                _SEVENDAYS_GAME_NAME_SETTING_KEY,
                [],
                default="MyGame",
                power_level=Power_Level.sudo,
                desc=(
                    "Used with fresh-world options. Existing world/save selections set this automatically. "
                    f"Allowed characters: {_SEVENDAYS_GAME_NAME_CHARACTERS}."
                ),
            ),
            *[
                Setting[str](
                    StringSettingSpec(_TRADER_BIOME_CHOICES, hints=NEW_WORLD_HINTS),
                    definition.label,
                    definition.key,
                    [],
                    default=definition.default_biome,
                    swap_group="trader-biomes",
                    desc="RWG unique biome assigned to this trader.",
                    power_level=Power_Level.sudo,
                )
                for definition in _TRADER_BIOME_DEFINITIONS
            ],
            Setting[int](
                IntSettingSpec(_GAME_DIFFICULTY_CHOICES),
                Setting_Label.difficulty,
                "GameDifficulty",
                [],
                default=1,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[str](
                StringSettingSpec(raw_validator=_is_non_empty_text),
                "Sandbox Code",
                "SandboxCode",
                [],
                default="AAAJABJACJADJARFBNC",
                desc="Encoded sandbox options copied from the 7D2D new game screen.",
                min_app_version=AppVersion(main="3.0"),
            ),
            Setting[int](
                multiplier,
                "Block Damage Player",
                "BlockDamagePlayer",
                [],
                default=100,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                multiplier,
                "Block Damage Ai",
                "BlockDamageAI",
                [],
                default=100,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                multiplier,
                "Block Damage Ai Blood Moon",
                "BlockDamageAIBM",
                [],
                default=100,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                multiplier,
                "Xp Multiplier",
                "XPMultiplier",
                [],
                default=100,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                minutes,
                "Day Night Length",
                "DayNightLength",
                [],
                default=60,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                hours,
                "Day Light Length",
                "DayLightLength",
                [],
                default=DEFAULT_DAYLIGHT_LENGTH,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[bool](
                BoolSettingSpec(),
                "Biome Progression",
                "BiomeProgression",
                [],
                default=True,
                min_app_version=AppVersion(main="2.0"),
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[bool](
                BoolSettingSpec(),
                "Webdashboard",
                "WebDashboardEnabled",
                [],
                default=False,
                power_level=Power_Level.sudo,
                desc="Enable the built-in web dashboard.",
            ),
            Setting[bool](
                BoolSettingSpec(),
                "Map Rendering",
                "EnableMapRendering",
                [],
                default=False,
                power_level=Power_Level.sudo,
                desc="Render explored areas to map image tiles. Enables Webdashboard.",
                forced_state_rules=(SettingStateForceRule(True, ForcedSettingState("WebDashboardEnabled", True)),),
            ),
            Setting[int](
                IntSettingSpec(),
                "Storm Frequency",
                "StormFreq",
                [],
                default=100,
                min_app_version=AppVersion(main="2.0"),
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                IntSettingSpec(_DEATH_PENALTY_CHOICES),
                "Death Penalty",
                "DeathPenalty",
                [],
                default=1,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                IntSettingSpec(_DROP_ON_DEATH_CHOICES),
                "Drop On Death",
                "DropOnDeath",
                [],
                default=1,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                IntSettingSpec(_DROP_ON_QUIT_CHOICES),
                "Drop On Quit",
                "DropOnQuit",
                [],
                default=0,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                IntSettingSpec(_CAMERA_RESTRICTION_CHOICES),
                "Camera Restriction",
                "CameraRestrictionMode",
                [],
                default=0,
                desc="Allow both camera modes or restrict players to one.",
                min_app_version=AppVersion(main="2.0"),
            ),
            Setting[int](
                IntSettingSpec(),
                "Jar Refund",
                "JarRefund",
                [],
                default=60,
                min_app_version=AppVersion(main="2.0"),
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[bool](
                BoolSettingSpec(),
                "Enemy Spawning",
                "EnemySpawnMode",
                [],
                default=True,
                desc="Enable zombie spawning in the world.",
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                IntSettingSpec(_ENEMY_DIFFICULTY_CHOICES),
                "Enemy Difficulty",
                "EnemyDifficulty",
                [],
                default=0,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                IntSettingSpec(_ZOMBIE_FERAL_SENSE_CHOICES),
                "Zombie Feral Sense",
                "ZombieFeralSense",
                [],
                default=0,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                IntSettingSpec(),
                "Zombie Move",
                "ZombieMove",
                [],
                default=0,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                IntSettingSpec(),
                "Zombie Move Night",
                "ZombieMoveNight",
                [],
                default=3,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                IntSettingSpec(),
                "Zombie Feral Move",
                "ZombieFeralMove",
                [],
                default=3,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                IntSettingSpec(),
                "Zombie Blood Moon Move",
                "ZombieBMMove",
                [],
                default=3,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                IntSettingSpec(_AI_SMELL_MODE_CHOICES),
                "Ai Smell Mode",
                "AISmellMode",
                [],
                default=3,
                min_app_version=AppVersion(main="2.0"),
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                days,
                "Blood Moon Frequency",
                "BloodMoonFrequency",
                [],
                default=7,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                days,
                "Blood Moon Range",
                "BloodMoonRange",
                [],
                default=0,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                IntSettingSpec(allow_negative=True),
                "Blood Moon Warning",
                "BloodMoonWarning",
                [],
                default=8,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                IntSettingSpec(),
                "Blood Moon Enemy Count",
                "BloodMoonEnemyCount",
                [],
                default=8,
                desc="Maximum simultaneous Blood Moon zombies per player, limited by game stage and Max Spawned Zombies.",
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                multiplier,
                "Loot Abundance",
                "LootAbundance",
                [],
                default=100,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                IntSettingSpec(allow_negative=True, input_unit="days"),
                "Loot Respawn Days",
                "LootRespawnDays",
                [],
                default=7,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                hours,
                "Air Drop Frequency",
                "AirDropFrequency",
                [],
                default=72,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[bool](
                BoolSettingSpec(),
                "Air Drop Marker",
                "AirDropMarker",
                [],
                default=True,
                max_app_version=AppVersion(main="2.6"),
            ),
            Setting[int](
                IntSettingSpec(),
                "Party Shared Kill Range",
                "PartySharedKillRange",
                [],
                default=100,
                desc="Distance for party shared kill XP and quest credit.",
            ),
            Setting[int](
                IntSettingSpec(_PLAYER_KILLING_MODE_CHOICES),
                "Player Killing Mode",
                "PlayerKillingMode",
                [],
                default=3,
                desc="Controls who players can damage in PvP.",
            ),
            Setting[int](
                IntSettingSpec(
                    min_value=0,
                    allow_negative=True,
                    hints=SettingHints(special_values={"-1": "Unlimited"}),
                ),
                "Quest Progression Daily Limit",
                "QuestProgressionDailyLimit",
                [],
                default=4,
                desc="Daily quests that count toward trader tier progression. -1 disables the limit; later quests still give rewards.",
                max_app_version=AppVersion(main="2.6"),
            ),
        ]
        if self._undead_legacy:
            options.extend(undead_legacy_settings())
            options.extend(spawn_abundance_settings())
        options.extend(bag_timer_settings())
        super().__init__(pointer, options, version_getter=version_getter)
        config_dir = pointer.parent / "Data" / "Config"
        self.register_reference_source("factions", file_reference_source(
            lambda: config_dir / "npc.xml", lambda path: _game_definitions(path, "npc/factions/faction"),
        ))
        self.register_reference_source("items", file_reference_source(
            lambda: config_dir / "items.xml", lambda path: _game_definitions(path, "items/item"),
        ))

    @staticmethod
    def _world_directories(parent: Path) -> list[Path]:
        if not parent.is_dir():
            return []
        return sorted(
            (
                path for path in parent.iterdir()
                if not path.name.startswith(".") and path.name == path.name.strip() and path.info.is_dir()
            ),
            key=lambda path: (path.name.casefold(), path.name),
        )

    def refresh_choices(self, *, load_target: tuple[str, str] | None = None) -> None:
        """Derive the choices, conditions and loaded selection from the same directory scan."""
        world_setting = self._setting_for_key(_SEVENDAYS_GAME_WORLD_SETTING_KEY)
        catalogue = self._world_choices(load_target=load_target)
        world_setting.spec.choice_spec = catalogue.choices
        self.conditions = catalogue.conditions
        if load_target is not None:
            game_world, game_name = load_target
            if load_target in catalogue.saves:
                selection = _sevendays_existing_save_selection(game_world=game_world, game_name=game_name)
            elif game_world == "RWG":
                selection = _SEVENDAYS_NEW_RWG_WORLD_SELECTION
            else:
                selection = _sevendays_fresh_generated_world_selection(game_world=game_world)
            world_setting.load_value(selection)

    def _world_choices(self, *, load_target: tuple[str, str] | None = None) -> _WorldCatalogue:
        current = load_target or self._current_save_target()
        root = self._settings_userdata_root_path()
        saves = tuple(
            (world.name, save.name)
            for world in self._world_directories(root / "Saves")
            for save in self._world_directories(world)
        )
        generated = tuple(path.name for path in self._world_directories(root / "GeneratedWorlds"))
        if current is not None and current not in saves:
            fresh = load_target is not None and (current[0] == "RWG" or current[0] in generated)
            if not fresh:
                saves = (*saves, current)
        catalogue = self._world_catalogue
        if catalogue is None or catalogue.generated != generated or catalogue.saves != saves:
            catalogue = self._build_world_catalogue(generated, saves)
            self._world_catalogue = catalogue
        return catalogue

    @staticmethod
    def _build_world_catalogue(
        generated: tuple[str, ...], saves: tuple[tuple[str, str], ...],
    ) -> _WorldCatalogue:
        fresh = (
            ChoiceOption(_SEVENDAYS_NEW_RWG_WORLD_SELECTION, "Generate Fresh Random World"),
            *(
                ChoiceOption(
                    _sevendays_fresh_generated_world_selection(game_world=game_world),
                    f"{game_world} / Fresh Characters",
                )
                for game_world in generated
            ),
        )
        choices = list(fresh)
        for game_world, game_name in saves:
            try:
                value = _sevendays_existing_save_selection(game_world=game_world, game_name=game_name)
            except ValueError:
                # Saves with game-incompatible names cannot be selected.
                continue
            choices.append(ChoiceOption(value, f"{game_world} / {game_name}"))
        conditions = (
            SettingCondition(
                source=_SEVENDAYS_GAME_WORLD_SETTING_KEY, values=tuple(choice.value for choice in fresh),
                targets=(_SEVENDAYS_GAME_NAME_SETTING_KEY,),
                reason="Choose a fresh-world option before changing the fresh save name.",
            ),
            SettingCondition(
                source=_SEVENDAYS_GAME_WORLD_SETTING_KEY, values=(_SEVENDAYS_NEW_RWG_WORLD_SELECTION,),
                targets=("WorldGenSeed", "WorldGenSize"),
                reason="Choose Generate Fresh Random World to edit the seed and size.",
            ),
        )
        return _WorldCatalogue(generated, saves, ChoiceSpec.discovered(*choices), conditions)

    def _current_save_target(self) -> tuple[str, str] | None:
        world_setting = self._setting_for_key(_SEVENDAYS_GAME_WORLD_SETTING_KEY)
        name_setting = self._setting_for_key(_SEVENDAYS_GAME_NAME_SETTING_KEY)
        if not isinstance(world_setting.value, str) or not isinstance(name_setting.value, str):
            return None
        try:
            selection = _sevendays_save_target_from_selection(world_setting.value)
            if selection.game_world is None or selection.game_name is None:
                return None
            return (selection.game_world, selection.game_name)
        except ValueError:
            try:
                return (
                    _normalise_sevendays_save_segment(world_setting.value, label="Game world"),
                    _normalise_sevendays_save_segment(name_setting.value, label="Save name"),
                )
            except ValueError:
                return None

    def _settings_userdata_root_path(self) -> Path:
        # Discovery must use the same managed location that saving writes to serverconfig.xml.
        return sevendays_content_userdata_root(
            directory=self.pointer.parent, userdata_root=_managed_userdata_path(self.pointer),
        )

    def _rwgmixer_tree(self) -> ET.ElementTree[ET.Element[str]]:
        if not self.rwgmixer_pointer.exists():
            raise FileNotFoundError(f"7D2D rwgmixer.xml missing: {self.rwgmixer_pointer}")
        return ET.parse(self.rwgmixer_pointer)

    @staticmethod
    def _find_trader_adjustments(root: ET.Element) -> dict[str, ET.Element]:
        adjustments: dict[str, ET.Element] = {}
        expected_partial_names = {definition.partial_name for definition in _TRADER_BIOME_DEFINITIONS}
        for element in root.findall(".//prefab_spawn_adjust"):
            partial_name = element.attrib.get("partial_name")
            if partial_name not in expected_partial_names:
                continue
            if partial_name in adjustments:
                raise ValueError(f"Duplicate trader rwgmixer entry for {partial_name}")
            adjustments[partial_name] = element
        return adjustments

    def _setting_for_key(self, key: str) -> Setting[object]:
        setting = self.get_setting(key)
        if setting is None:
            raise ValueError(f"Missing expected 7D2D setting: {key}")
        return setting

    def _effective_setting_value(self, key: str, drafts: Mapping[str, DraftSettingValue]) -> object:
        setting = self._setting_for_key(key)
        draft_value = drafts.get(key, hikari.UNDEFINED)
        if isinstance(draft_value, hikari.UndefinedType):
            return setting.value
        return draft_value

    def _validate_trader_biome_assignments(self) -> None:
        seen_biomes: dict[str, str] = {}
        for definition in _TRADER_BIOME_DEFINITIONS:
            setting = self._setting_for_key(definition.key)
            if not isinstance(setting.value, str):
                raise ValueError(f"{setting.label} must be a string biome value.")
            biome_value = setting.value
            if biome_value not in _TRADER_BIOME_VALUES:
                raise ValueError(f"{setting.label} has unsupported biome {biome_value!r}.")
            previous_label = seen_biomes.get(biome_value)
            if previous_label is not None:
                raise ValueError(
                    f"Trader biome assignments overlap: {previous_label} and {setting.label} both use {biome_value}."
                )
            seen_biomes[biome_value] = setting.label
        if seen_biomes.keys() != _TRADER_BIOME_VALUES:
            missing_biomes = sorted(_TRADER_BIOME_VALUES - seen_biomes.keys())
            raise ValueError(
                f"Trader biome assignments must cover each biome exactly once. Missing: {', '.join(missing_biomes)}"
            )

    def validate_draft(self, resolved: Mapping[str, object], edits: Mapping[str, object]) -> None:
        self._validate_undead_legacy_settings(resolved)
        for key in TRADER_BIOME_KEYS.intersection(edits):
            if self._effective_setting_value(key, resolved) != edits[key]:
                raise SettingValidationError.scalar(key, "Trader biome assignments must cover each biome exactly once.")

    def resolve_draft_values(
        self, drafts: Mapping[str, DraftSettingValue], *, options: Sequence[Setting[object]] | None = None,
    ) -> dict[str, object]:
        resolved = super().resolve_draft_values(drafts, options=options)
        world = resolved.get(_SEVENDAYS_GAME_WORLD_SETTING_KEY)
        if isinstance(world, str):
            # An existing save supplies its name. Never carry that name into a new-world draft.
            name = _sevendays_save_target_from_selection(world).game_name
            if name is not None:
                self._set_draft(self._setting_for_key(_SEVENDAYS_GAME_NAME_SETTING_KEY), name, resolved)
        return resolved

    @staticmethod
    def _load_serverconfig_setting[T](setting: Setting[T], raw_value: str | None) -> None:
        if raw_value is None:
            raise ValueError(f"7D2D setting {setting.key!r} is missing its value.")
        try:
            setting.load_value(raw_value)
        except ValueError:
            if raw_value.strip():
                raise
            setting.value = setting.default
            log.warning(
                "7D2D stored setting was blank; keeping default: key=%s label=%s",
                setting.key,
                setting.label,
            )

    def _require_no_maintenance(self) -> None:
        if self._maintenance_lock is not None and self._maintenance_lock.locked():
            raise RuntimeError(_SEVENDAYS_BUSY_MESSAGE)

    def _load(self) -> None:
        self._require_no_maintenance()
        data = ET.parse(self.pointer).getroot().findall("property")
        settings_by_key = {
            setting.key: setting for setting in self.available_options if setting.key not in _SEVENDAYS_MANAGED_SETTING_KEYS
        }
        seen_keys: set[str] = set()
        for setting in settings_by_key.values():
            setting.value = setting.default

        stored_world: str | None = None
        stored_name: str | None = None
        for element in data:
            property_name = element.attrib.get("name")
            raw_value = element.attrib.get("value")
            opt = settings_by_key.get(property_name) if property_name is not None else None
            if opt is None:
                continue
            if opt.key in seen_keys:
                label = "Undead Legacy" if opt.group is SevenDaysSettingGroup.UNDEAD_LEGACY else "7D2D"
                raise ValueError(f"Duplicate {label} setting in serverconfig.xml: {opt.key}")
            seen_keys.add(opt.key)
            if property_name == _SEVENDAYS_GAME_WORLD_SETTING_KEY:
                stored_world = raw_value
                continue
            if property_name == _SEVENDAYS_GAME_NAME_SETTING_KEY:
                if raw_value is None:
                    raise ValueError("7D2D setting GameName is missing its value.")
                stored_name = raw_value
                continue
            self._load_serverconfig_setting(opt, raw_value)

        name_setting = self._setting_for_key(_SEVENDAYS_GAME_NAME_SETTING_KEY)
        game_world = _normalise_sevendays_save_segment(stored_world or "Navezgane", label="Game world")
        game_name = _normalise_sevendays_game_name("MyGame" if stored_name is None else stored_name)
        name_setting.load_value(game_name)
        self.refresh_choices(load_target=(game_world, game_name))

        rwg_root = self._rwgmixer_tree().getroot()
        adjustments = self._find_trader_adjustments(rwg_root)
        for definition in _TRADER_BIOME_DEFINITIONS:
            element = adjustments.get(definition.partial_name)
            if element is None:
                raise ValueError(f"rwgmixer.xml is missing prefab_spawn_adjust for {definition.partial_name}")
            biome_value = element.attrib.get("biomeTags")
            if biome_value is None:
                raise ValueError(f"rwgmixer.xml prefab_spawn_adjust for {definition.partial_name} is missing biomeTags")
            self._setting_for_key(definition.key).load_value(biome_value)
        self._validate_trader_biome_assignments()
        self._validate_undead_legacy_settings({})
        timers = load_bag_timers(self.pointer.parent)
        for key in BAG_TIMER_KEYS:
            setting = self._setting_for_exact_key(key)
            if setting is not None:
                setting.value = timers.get(key, USE_GAME_DEFAULT)
        abundance = load_spawn_abundance(self.pointer.parent)
        for key in SPAWN_ABUNDANCE_KEYS:
            setting = self._setting_for_exact_key(key)
            if setting is not None:
                setting.value = abundance.abundance.get(key, DEFAULT_ABUNDANCE)
        self._loaded_timers = timers
        self._loaded_abundance = abundance.abundance

    def _validate_undead_legacy_settings(self, drafts: Mapping[str, DraftSettingValue]) -> None:
        if not self._undead_legacy:
            return
        count = self._effective_setting_value("WanderingHordeEnemyCount", drafts)
        random_range = self._effective_setting_value(HORDE_ENEMY_EXTRA, drafts)
        if type(count) is not int or type(random_range) is not int:
            raise TypeError("Wandering horde counts must be whole numbers.")
        if count + random_range > MAX_WANDERING_HORDE_ENEMIES:
            raise SettingValidationError.scalar(
                "WanderingHordeEnemyCount",
                f"Wandering horde enemies plus their random range must not exceed {MAX_WANDERING_HORDE_ENEMIES}.",
                HORDE_ENEMY_EXTRA,
            )

    def _managed_integer_overrides[K: str](
        self, keys: Iterable[K], saved: Mapping[K, int], *, default: int,
    ) -> dict[K, int]:
        values = dict(saved)
        for key in keys:
            setting = self.get_setting(key)
            if setting is None:
                continue
            value = setting.require_value()
            if type(value) is not int:
                raise TypeError(f"{setting.label} must be a whole number.")
            setting.spec.validate_value(value)
            if value == default:
                values.pop(key, None)
            else:
                values[key] = value
        return values

    @property
    def scalar_files(self) -> tuple[Path, ...]:
        return self.pointer, self.rwgmixer_pointer

    def structured_fields(self) -> tuple[SpawnPoolsField, ...]:
        if not self._undead_legacy or not all(self.get_setting(key) is not None for key in SPAWN_ABUNDANCE_KEYS):
            return ()
        return (spawn_pools_field(self.pointer.parent),)

    def save_structured(
        self, changes: Mapping[str, SettingChange], *, snapshot: SettingsSnapshot | None = None,
    ) -> None:
        if len(changes) != 1 or SPAWN_POOLS_KEY not in changes:
            raise ValueError("Unknown 7D2D structured setting.")
        field = snapshot.structured_field(SPAWN_POOLS_KEY) if snapshot else next(iter(self.structured_fields()), None)
        if not isinstance(field, SpawnPoolsField):
            raise ValueError("Outdoor pools are unavailable.")
        self.save(pools=edited_spawn_pools(field, changes[SPAWN_POOLS_KEY]), pools_revision=field.source_revision)

    def save(
        self, *, pools: tuple[SpawnPoolRule, ...] | None = None, pools_revision: str | None = None,
    ) -> list[ET.Element]:
        self._require_no_maintenance()
        self._validate_trader_biome_assignments()
        self._validate_undead_legacy_settings({})

        world_setting = self._setting_for_key(_SEVENDAYS_GAME_WORLD_SETTING_KEY)
        name_setting = self._setting_for_key(_SEVENDAYS_GAME_NAME_SETTING_KEY)
        if not isinstance(world_setting.value, str) or not isinstance(name_setting.value, str):
            raise TypeError("7D2D world save settings must be strings.")
        selected_target = _sevendays_save_target_from_selection(world_setting.value)
        game_world = selected_target.game_world or "RWG"
        game_name = _normalise_sevendays_game_name(
            name_setting.value if selected_target.game_name is None else selected_target.game_name
        )
        server_world_values = {
            _SEVENDAYS_GAME_WORLD_SETTING_KEY: game_world,
            _SEVENDAYS_GAME_NAME_SETTING_KEY: game_name,
        }

        tree = ET.parse(self.pointer)
        root = tree.getroot()
        data = root.findall("property")
        settings_by_key = {
            setting.key: setting for setting in self.available_options
            if setting.key not in TRADER_BIOME_KEYS and setting.key not in _SEVENDAYS_MANAGED_SETTING_KEYS
        }
        seen_keys: set[str] = set()
        for element in data:
            property_name = element.attrib.get("name")
            setting = settings_by_key.get(property_name) if property_name is not None else None
            if setting is not None:
                if setting.key in seen_keys:
                    raise ValueError(f"Duplicate 7D2D setting in serverconfig.xml: {setting.key}")
                seen_keys.add(setting.key)
            if setting is not None and setting.key not in server_world_values:
                if isinstance(setting.value, hikari.UndefinedType):
                    # Version discovery can expose settings skipped during the initial load.
                    self._load_serverconfig_setting(setting, element.attrib.get("value"))
                element.attrib["value"] = setting.serialise_value()
        for property_name, value in server_world_values.items():
            _set_serverconfig_property(root, property_name=property_name, value=value)
        stored_keys = {element.get("name") for element in data}
        for setting in settings_by_key.values():
            if setting.key in server_world_values or setting.key in stored_keys:
                continue
            if isinstance(setting.value, hikari.UndefinedType):
                setting.value = setting.default
            if setting.value != setting.default:
                _set_serverconfig_property(root, property_name=setting.key, value=setting.serialise_value())
        _set_serverconfig_property(
            root,
            property_name="UserDataFolder",
            value=str(_managed_userdata_path(self.pointer)),
            insert_after="AdminFileName",
        )

        rwg_tree = self._rwgmixer_tree()
        rwg_root = rwg_tree.getroot()
        adjustments = self._find_trader_adjustments(rwg_root)
        for definition in _TRADER_BIOME_DEFINITIONS:
            setting = self._setting_for_key(definition.key)
            if not isinstance(setting.value, str):
                raise ValueError(f"{setting.label} must serialise to a string biome value.")
            element = adjustments.get(definition.partial_name)
            if element is None:
                raise ValueError(f"rwgmixer.xml is missing prefab_spawn_adjust for {definition.partial_name}")
            element.attrib["biomeTags"] = setting.value
        saved_timers = load_bag_timers(self.pointer.parent)
        abundance = load_spawn_abundance(self.pointer.parent)
        if saved_timers != self._loaded_timers or abundance.abundance != self._loaded_abundance:
            raise SettingsConflictError("Bag timers or spawn abundance changed on disk. Reload settings before saving.")
        if pools_revision is not None:
            try:
                current = abundance.revision(spawn_catalogue_revision(self.pointer.parent))
            except OSError:
                raise SettingsConflictError("Outdoor pools are no longer available. Reload settings.") from None
            if current != pools_revision:
                raise SettingsConflictError("Outdoor pools changed on disk. Reload settings before saving.")
        timers = self._managed_integer_overrides(BAG_TIMER_KEYS, saved_timers, default=USE_GAME_DEFAULT)
        percentages = self._managed_integer_overrides(
            SPAWN_ABUNDANCE_KEYS, abundance.abundance, default=DEFAULT_ABUNDANCE,
        )
        mod_files = {
            **bag_timer_files(self.pointer.parent, timers),
            **spawn_abundance_files(
                self.pointer.parent,
                SpawnAbundanceConfig(abundance=percentages, pools=abundance.pools if pools is None else pools),
            ),
        }
        for path in mod_files:
            path.parent.mkdir(parents=True, exist_ok=True)
        self._write_settings_files({
            self.pointer: ET.tostring(root, encoding=config.STR_ENCODE),
            self.rwgmixer_pointer: ET.tostring(rwg_root, encoding=config.STR_ENCODE),
            **mod_files,
        })
        name_setting.value = game_name
        self._loaded_timers = timers
        self._loaded_abundance = percentages
        return root.findall("property")


class SevenDays(App[App_Config]):
    game_log_patterns = (
        LogPattern(_SEVENDAYS_LOG),
        LogPattern(_SEVENDAYS_LEGACY_LOG),
        *_SEVENDAYS_SESSION_LOGS,
        LogPattern("BepInEx/LogOutput.log", LogSource.MOD),
    )
    _profile_migration_active: bool = False
    _startup_sandbox_options_task: asyncio.Task[None] | None = None
    chat_relay_outbound = True
    relay_notice_player_session_supported = True
    relay_notice_player_death_supported = True
    _serverconfig_cache: _SevenDaysServerConfigCache | None = None
    _overhaul_installation: UndeadLegacyInstallation | None = None
    _rendered_map_cache: SevenDaysMapCache | None = None
    _map_rendering_at_start: bool | None = None

    @property
    def map_readiness(self) -> MapReadiness:
        return self.map_state()[0]

    def map_state(self) -> tuple[MapReadiness, SevenDaysMap | None]:
        serverconfig = self._load_serverconfig_snapshot()
        enabled = _sevendays_serverconfig_bool_from_value(
            serverconfig.value("EnableMapRendering"), property_name="EnableMapRendering",
        )
        if not enabled:
            return MapReadiness.DISABLED, None
        if self._map_rendering_at_start is False and self.check_running():
            return MapReadiness.RESTART_REQUIRED, None
        save = self._save_directory_path(serverconfig=serverconfig)
        if save is None:
            return MapReadiness.WAITING_FOR_TILES, None
        rendered = self._get_rendered_map_cache().load(
            save=save, world_id=self._save_root_id(PurePosixPath(save.parent.name, save.name)),
        )
        return (MapReadiness.READY, rendered) if rendered is not None else (MapReadiness.WAITING_FOR_TILES, None)

    def rendered_tile_index(self, rendered: SevenDaysMap) -> MapTileIndex:
        return self._get_rendered_map_cache().tile_index(rendered)

    def _get_rendered_map_cache(self) -> SevenDaysMapCache:
        if self._rendered_map_cache is None:
            self._rendered_map_cache = SevenDaysMapCache()
        return self._rendered_map_cache

    @property
    def rendered_map(self) -> SevenDaysMap | None:
        return self.map_state()[1]

    @property
    def supports_map(self) -> bool:
        return True

    def __init__(self, bot: hikari.GatewayBot, am: Activity_Manager, cfg: App_Config):
        overhaul = load_undead_legacy_installation(cfg.directory)
        self._overhaul_installation = overhaul
        self._maintenance_lock = asyncio.Lock()
        self._profile_storage_lock = Lock()
        self._rendered_map_cache = SevenDaysMapCache()
        self.manage_embed_color = 0xB91C1C if overhaul is None else 0x73E9B2
        self.proc_name = "7DaysToDie"
        self.proc_cmd = ["7DaysToDieServer", "-nographics"]

        self.process = None
        file_settings = cfg.directory.absolute() / "serverconfig.xml"
        self.cmd_start = ["bash", "startserver.sh", f"-configfile={file_settings.name}"]
        if overhaul is not None:
            self.cmd_start = ["sh", UNDEAD_LEGACY_LAUNCHER]
        settings = SevenDays_Settings(
            file_settings, version_getter=lambda: cfg.version, maintenance_lock=self._maintenance_lock,
        )
        super().__init__(bot, am, cfg, settings, Mod_7D2D)
        self.act_err_threshold = 100
        if cfg.steam_update is not None and overhaul is None:
            self.updater = self.create_steam_updater()
        self.apply_version(
            self.detect_installed_version(),
            persist=False,
        )

        serverconfig = _SevenDaysServerConfigSnapshot.load(file_settings)
        self._serverconfig_cache = _SevenDaysServerConfigCache(
            signature=_sevendays_serverconfig_signature(file_settings),
            snapshot=serverconfig,
        )
        self._telnet_port = _sevendays_telnet_port_from_snapshot(serverconfig)
        self._relay = TelnetClient(self.check_running, self._telnet_port)
        self._tail: Tailer | None = None
        self._tail_matchers: set[Callable[[str], Awaitable[None]]] = set()
        self._console_response_matchers: set[Callable[[str], Awaitable[None]]] = set()
        self._console_response_resetters: set[Callable[[], None]] = set()
        self._server_ready = asyncio.Event()
        self._telnet_startup_error: str | None = None
        self._startup_error: str | None = None
        self.am_receiver = Receiver(self)
        self._players = Players(self)
        self._activities = Activities(self)
        self._matchers = Matchers(self, on_sandbox_options=self._activities.time_provider.update_sandbox_options)

        log.debug(f"{__name__}.Created")

    def detect_installed_version(self) -> AppVersion | None:
        cached = self.cfg.version
        if cached is not None and cached.main is None and cached.steam_build is not None:
            return None
        return detect_sevendays_version(directory=self.cfg.directory, server_log=self.cfg.server_log_file)

    def create_steam_updater(self) -> SevenDaysSteamUpdater:
        return SevenDaysSteamUpdater(self, maintenance_lock=self._maintenance_lock)

    @contextlib.asynccontextmanager
    async def instance_deletion_guard(self) -> AsyncGenerator[None]:
        self._require_maintenance_idle()
        async with self._maintenance_lock:
            yield

    @property
    def undead_legacy_installation(self) -> UndeadLegacyInstallation | None:
        return self._overhaul_installation

    @property
    def install_profile(self) -> AppInstallProfile:
        if self.undead_legacy_installation is not None:
            return AppInstallProfile.UNDEAD_LEGACY
        return super().install_profile

    @property
    def version_display(self) -> str:
        game_version = super().version_display
        if self._overhaul_installation is None:
            return game_version
        return f"UL {self._overhaul_installation.version} · Game {game_version if game_version != 'none' else 'Unknown'}"

    @property
    def steam_update_supported(self) -> bool:
        return self.undead_legacy_installation is None

    def _is_update_running(self) -> bool:
        status = self.update_status
        return status is not None and status.running

    def _require_maintenance_idle(self) -> None:
        # Steam's file lock ends before its final version detection and persistence.
        if self._maintenance_lock.locked() or self._is_update_running():
            raise RuntimeError(_SEVENDAYS_BUSY_MESSAGE)

    def _load_serverconfig_snapshot(self) -> _SevenDaysServerConfigSnapshot:
        """Retain valid config data while SteamCMD temporarily replaces the file."""

        serverconfig_path = self.directory / "serverconfig.xml"
        cached = self._serverconfig_cache
        try:
            signature = _sevendays_serverconfig_signature(serverconfig_path)
        except FileNotFoundError:
            if cached is None or not self._is_update_running():
                raise
            return cached.snapshot
        if cached is not None and cached.signature == signature:
            return cached.snapshot
        try:
            snapshot = _SevenDaysServerConfigSnapshot.load(serverconfig_path)
        except (FileNotFoundError, ET.ParseError):
            if cached is None or not self._is_update_running():
                raise
            return cached.snapshot
        self._serverconfig_cache = _SevenDaysServerConfigCache(
            signature=signature,
            snapshot=snapshot,
        )
        return snapshot

    def _listening_port_claims_from_snapshot(
        self, serverconfig: _SevenDaysServerConfigSnapshot
    ) -> tuple[AppPortClaim, ...]:
        server_port = self.cfg.join_port
        if server_port is None:
            server_port = _sevendays_server_port_from_snapshot(serverconfig)
        telnet_port = _sevendays_telnet_port_from_snapshot(serverconfig)
        return (
            *_sevendays_game_port_claims(server_port),
            AppPortClaim(protocol=NetworkProtocol.TCP, port=telnet_port, purpose="Telnet"),
            *(
                AppPortClaim(protocol=NetworkProtocol.TCP, port=port, purpose="web dashboard")
                for port in _sevendays_admin_web_ports_from_snapshot(serverconfig)
            ),
        )

    @property
    def listening_port_claims(self) -> tuple[AppPortClaim, ...]:
        return self._listening_port_claims_from_snapshot(self._load_serverconfig_snapshot())

    @property
    def console_actions(self) -> tuple[ConsoleAction, ...]:
        actions = _SEVENDAYS_CONSOLE_ACTIONS
        if self._overhaul_installation is not None:
            actions += _UNDEAD_LEGACY_CONSOLE_ACTIONS
        return self.available_console_actions(actions)

    @property
    def config_file_roots(self) -> tuple[AppConfigFileRoot, ...]:
        return (
            AppConfigFileRoot(
                id="server",
                label="Server Config",
                path=self.directory / "serverconfig.xml",
                kind=AppConfigFileKind.GAME,
                recursive=False,
                suffixes=frozenset({".xml"}),
                content_validator=_validate_sevendays_serverconfig_content,
            ),
            AppConfigFileRoot(
                id="platform",
                label="Platform Config",
                path=self.directory / PLATFORM_CONFIG_NAME,
                kind=AppConfigFileKind.GAME,
                recursive=False,
                suffixes=frozenset({".cfg"}),
                write_notice=PLATFORM_PROFILE_NOTICE,
                content_validator=self._validate_platform_config_content,
            ),
            AppConfigFileRoot(
                id="rwg-mixer",
                label="RWG Mixer",
                path=self.directory / "Data" / "Config" / "rwgmixer.xml",
                kind=AppConfigFileKind.GAME,
                recursive=False,
                suffixes=frozenset({".xml"}),
            ),
        )

    def _validate_platform_config_content(self, content: str) -> None:
        self._require_profile_migration_idle()
        self._validate_platform_config(SevenDaysPlatformConfig.parse(content))

    def write_config_file(self, file_id: str, content: str) -> AppConfigFileContent:
        self._require_profile_migration_idle()
        return self._with_profile_storage(super().write_config_file, file_id, content)

    def _validate_platform_config(self, parsed: SevenDaysPlatformConfig) -> None:
        version = self.cfg.version
        steam_update = self.cfg.steam_update
        parsed.validate_compatibility(
            version=version, directory=self.directory,
            branch_id=steam_update.selected_branch if (version is None or version.main is None) and steam_update else None,
        )

    def _read_startup_platform_config(self) -> SevenDaysPlatformConfig:
        parsed = load_platform_config(self.directory)
        self._validate_platform_config(parsed)
        return parsed

    async def _prepare_startup_platform_config(self) -> None:
        parsed = await run_blocking(self._read_startup_platform_config)
        self._matchers.reset_startup(parsed)

    def _require_profile_migration_idle(self) -> None:
        if self._profile_migration_active:
            raise RuntimeError("Player profile migration is in progress.")

    def _with_profile_storage[T, **P](self, operation: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        """Exclude config/save writes across the web, runtime and worker threads."""
        if not self._profile_storage_lock.acquire(blocking=False):
            raise RuntimeError(_SEVENDAYS_BUSY_MESSAGE)
        try:
            return operation(*args, **kwargs)
        finally:
            self._profile_storage_lock.release()

    def _profile_inventory(self) -> ProfileInventory:
        saves_root = self._save_container_path()
        if saves_root is None:
            raise ValueError("Profile migration requires a configured save directory.")
        recover_profile_migrations(self.directory, saves_root)
        steam_update = self.cfg.steam_update
        return profile_inventory(
            self.directory, saves_root, self._discovered_save_directory_paths(), active_save=self._save_directory_path(),
            version=self.cfg.version, branch_id=steam_update.selected_branch if steam_update is not None else None,
            logs=_candidate_sevendays_logs(directory=self.directory, server_log=self.server_log),
        )

    async def player_profiles(self) -> ProfileInventory:
        async with self._profile_maintenance():
            return await run_blocking_cancellable(Event(), self._with_profile_storage, self._profile_inventory)

    @contextlib.asynccontextmanager
    async def _profile_maintenance(self) -> AsyncGenerator[None]:
        self._require_maintenance_idle()
        if self.check_running():
            raise RuntimeError("Stop the server before reviewing or migrating player profiles.")
        async with self._maintenance_lock:
            self._profile_migration_active = True
            try:
                yield
            finally:
                self._profile_migration_active = False

    def _preview_profile_migration(self, request: ProfileMigrationRequest) -> ProfileMigrationPreview:
        inventory = self._profile_inventory()
        saves_root = self._save_container_path()
        if saves_root is None:
            raise ValueError("Profile migration requires a configured save directory.")
        return preview_profile_migration(self.directory, saves_root, inventory, request)

    async def preview_player_profile_migration(self, request: ProfileMigrationRequest) -> ProfileMigrationPreview:
        async with self._profile_maintenance():
            return await run_blocking_cancellable(Event(), self._with_profile_storage, self._preview_profile_migration, request)

    def _execute_profile_migration(self, request: ProfileMigrationExecution) -> ProfileMigrationResult:
        inventory = self._profile_inventory()
        saves_root = self._save_container_path()
        if saves_root is None:
            raise ValueError("Profile migration requires a configured save directory.")
        return execute_profile_migration(self.directory, saves_root, inventory, request)

    async def migrate_player_profiles(self, request: ProfileMigrationExecution) -> ProfileMigrationResult:
        async with self._profile_maintenance():
            try:
                return await run_blocking_cancellable(Event(), self._with_profile_storage, self._execute_profile_migration, request)
            finally:
                self.invalidate_client_pack_content()

    @property
    def save_file_roots(self) -> tuple[AppSaveRoot, ...]:
        saves_root = self._save_container_path()
        if saves_root is None:
            return ()

        roots_by_path: dict[Path, AppSaveRoot] = {}
        for save_path in self._discovered_save_directory_paths():
            root = self._save_root_for_path(saves_root=saves_root, save_path=save_path)
            roots_by_path[root.path] = root

        configured_save_path = self._save_directory_path()
        if configured_save_path is not None and configured_save_path not in roots_by_path:
            root = self._save_root_for_path(saves_root=saves_root, save_path=configured_save_path)
            roots_by_path[root.path] = root

        generated_worlds_root = self._generated_worlds_container_path()
        if generated_worlds_root is not None:
            for generated_world_path in self._discovered_generated_world_directory_paths():
                root = self._generated_world_root_for_path(
                    generated_worlds_root=generated_worlds_root,
                    generated_world_path=generated_world_path,
                )
                roots_by_path[root.path] = root

        return tuple(sorted(roots_by_path.values(), key=self._save_root_sort_key))

    @property
    def supports_save_uploads(self) -> bool:
        return self._save_container_path() is not None

    @property
    def supports_save_delete(self) -> bool:
        return bool(self.save_file_roots)

    def upload_save_file(self, *, root_id: str, upload_name: str, source_path: Path) -> AppSaveEntry:
        self._require_profile_migration_idle()
        return self._with_profile_storage(self._upload_save_file, root_id=root_id, upload_name=upload_name, source_path=source_path)

    def _upload_save_file(self, *, root_id: str, upload_name: str, source_path: Path) -> AppSaveEntry:
        if self.check_running():
            raise ValueError("Stop the server before uploading 7 Days to Die saves.")
        serverconfig_path = self.directory / "serverconfig.xml"
        if _read_serverconfig_value(serverconfig_path, "UserDataFolder") is None:
            _ensure_serverconfig_userdata_redirect(serverconfig_path)
        target = self._save_upload_target(root_id)
        root = target.root
        if Path(upload_name).suffix.casefold() != ".zip":
            raise ValueError("7 Days to Die save uploads must be .zip archives.")
        inspection = inspect_sevendays_save_archive(source_path)
        if target.kind is SevenDaysUploadKind.WORLD:
            if not inspection.includes_generated_world:
                raise ValueError("World uploads must contain generated-world files.")
            if inspection.includes_save and target.save_root is None:
                raise ValueError("World-and-save uploads require a save name.")
        elif inspection.includes_generated_world or not inspection.includes_save:
            raise ValueError("Save uploads must contain save files only, without a generated world.")
        if target.kind is SevenDaysUploadKind.SAVE and inspection.game_world not in {None, root.label}:
            raise ValueError(
                "Save world name does not match the selected world: "
                f"{inspection.game_world!r} and {root.label!r}."
            )
        save_root = target.save_root or (root if target.kind is SevenDaysUploadKind.SAVE else None)
        destination = save_root.resolved_path if save_root is not None else None
        if destination is not None and destination.exists():
            if save_root is None:
                raise RuntimeError("Save upload target unexpectedly missing.")
            raise FileExistsError(f"7 Days to Die save already exists: {save_root.label} / {save_root.path.name}")
        generated_world_destination: Path | None = None
        if inspection.generated_world is not None:
            target_world_name = root.path.name if target.kind is SevenDaysUploadKind.WORLD else root.label
            if inspection.generated_world != target_world_name:
                raise ValueError(
                    "Generated world name does not match the selected save world: "
                    f"{inspection.generated_world!r} and {target_world_name!r}."
                )
            generated_world_destination = self._generated_world_directory_path(target_world_name)
            if generated_world_destination.exists():
                raise FileExistsError(f"7 Days to Die generated world already exists: {root.label}")
        temp_parent = (destination or root.resolved_path).parent
        temp_parent.mkdir(parents=True, exist_ok=True)
        if generated_world_destination is not None:
            generated_world_destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=temp_parent) as temp_dir:
            extracted_path = Path(temp_dir) / destination.name if inspection.includes_save and destination is not None else None
            extracted_generated_world_path = Path(temp_dir) / "GeneratedWorld"
            extract_sevendays_save_archive(
                archive_path=source_path,
                destination=extracted_path,
                generated_world_destination=(
                    extracted_generated_world_path if generated_world_destination is not None else None
                ),
                inspection=inspection,
            )
            if extracted_path is not None and destination is not None:
                File_Utils.remove(destination, silent=True, resolve=False)
                File_Utils.move(extracted_path, destination, overwrite=False)
            if generated_world_destination is not None:
                File_Utils.remove(generated_world_destination, silent=True, resolve=False)
                File_Utils.move(extracted_generated_world_path, generated_world_destination, overwrite=False)
        if not inspection.includes_save:
            if generated_world_destination is None:
                raise RuntimeError("Generated-world upload did not provide a generated world.")
            return describe_app_save_path(
                root=root,
                path=generated_world_destination,
                relative_path=generated_world_destination.name,
            )
        if save_root is None or destination is None:
            raise RuntimeError("World-and-save upload did not provide a save target.")
        return describe_app_save_path(root=save_root, path=destination, relative_path=destination.name)

    async def download_save_archive(self, file_id: str) -> tuple[str, Path] | None:
        save_path = self.resolve_save_file(file_id)
        root_id, _separator, _relative_path = file_id.partition("/")
        save_root = get_app_save_root(self.save_file_roots, root_id)
        if save_root.id.startswith("world-"):
            return None
        generated_world_path = self._generated_world_directory_path(save_root.label)
        if not generated_world_path.is_dir():
            return None
        userdata_root = self._userdata_root_path()
        if userdata_root is None:
            raise ValueError("7 Days to Die save download requires a configured UserDataFolder.")
        archive_name = f"{self.name}_{save_root.label}_{save_path.name}.zip"
        archive_path = await File_Utils.compress(
            (save_path, generated_world_path),
            archive_name,
            arc_base=userdata_root,
            unique_output=True,
        )
        return (archive_name, archive_path)

    @staticmethod
    def new_save_upload_root_id(*, game_world: str, game_name: str) -> str:
        normalised_world = _normalise_sevendays_save_segment(game_world, label="Game world")
        normalised_name = _normalise_sevendays_save_segment(game_name, label="Save name")
        return (
            f"{_SEVENDAYS_NEW_SAVE_ROOT_PREFIX}"
            f"{quote(normalised_world, safe='')}/{quote(normalised_name, safe='')}"
        )

    @staticmethod
    def new_world_upload_root_id(*, game_world: str, game_name: str | None = None) -> str:
        normalised_world = _normalise_sevendays_save_segment(game_world, label="Game world")
        if game_name is None:
            return f"{_SEVENDAYS_NEW_WORLD_ROOT_PREFIX}{quote(normalised_world, safe='')}"
        normalised_name = _normalise_sevendays_save_segment(game_name, label="Save name")
        return (
            f"{_SEVENDAYS_NEW_WORLD_ROOT_PREFIX}"
            f"{quote(normalised_world, safe='')}/{quote(normalised_name, safe='')}"
        )

    def _save_upload_target(self, root_id: str) -> SevenDaysUploadTarget:
        if root_id.startswith(_SEVENDAYS_NEW_SAVE_ROOT_PREFIX):
            return SevenDaysUploadTarget(SevenDaysUploadKind.SAVE, self._new_save_upload_target(root_id))
        if root_id.startswith(_SEVENDAYS_NEW_WORLD_ROOT_PREFIX):
            return self._new_world_upload_target(root_id)
        raise ValueError("7 Days to Die uploads must import a new world or save; delete an old one first.")

    def _new_world_upload_target(self, root_id: str) -> SevenDaysUploadTarget:
        generated_worlds_root = self._generated_worlds_container_path()
        if generated_worlds_root is None:
            raise ValueError("7 Days to Die world uploads require a configured UserDataFolder.")
        encoded_target = root_id.removeprefix(_SEVENDAYS_NEW_WORLD_ROOT_PREFIX)
        encoded_world, separator, encoded_name = encoded_target.partition("/")
        game_world = _normalise_sevendays_save_segment(
            unquote(encoded_world),
            label="Game world",
        )
        world_root = self._generated_world_root_for_path(
            generated_worlds_root=generated_worlds_root,
            generated_world_path=generated_worlds_root / game_world,
        )
        if not separator:
            return SevenDaysUploadTarget(SevenDaysUploadKind.WORLD, world_root)
        game_name = _normalise_sevendays_save_segment(unquote(encoded_name), label="Save name")
        saves_root = self._save_container_path()
        if saves_root is None:
            raise ValueError("7 Days to Die save uploads require a configured UserDataFolder.")
        return SevenDaysUploadTarget(
            SevenDaysUploadKind.WORLD,
            world_root,
            self._save_root_for_path(saves_root=saves_root, save_path=saves_root / game_world / game_name),
        )

    def _new_save_upload_target(self, root_id: str) -> AppSaveRoot:
        saves_root = self._save_container_path()
        if saves_root is None:
            raise ValueError("7 Days to Die save uploads require a configured UserDataFolder.")
        encoded_target = root_id.removeprefix(_SEVENDAYS_NEW_SAVE_ROOT_PREFIX)
        encoded_world, separator, encoded_name = encoded_target.partition("/")
        if not separator:
            raise ValueError("New 7 Days to Die save target is invalid.")
        game_world = _normalise_sevendays_save_segment(unquote(encoded_world), label="Game world")
        game_name = _normalise_sevendays_save_segment(unquote(encoded_name), label="Save name")
        return self._save_root_for_path(saves_root=saves_root, save_path=saves_root / game_world / game_name)

    def delete_save_file(self, *, file_id: str) -> AppSaveEntry:
        self._require_profile_migration_idle()
        return self._with_profile_storage(self._delete_save_file, file_id=file_id)

    def _delete_save_file(self, *, file_id: str) -> AppSaveEntry:
        if self.check_running():
            raise ValueError("Stop the server before deleting 7 Days to Die saves.")
        try:
            current_save = next(save for save in self.list_save_files() if save.id == file_id)
        except StopIteration as xcp:
            raise FileNotFoundError(f"Unknown save file: {file_id}") from xcp
        save_path = self.resolve_save_file(file_id)
        root_id, _separator, _relative_path = file_id.partition("/")
        root = get_app_save_root(self.save_file_roots, root_id)
        if root.id.startswith("world-"):
            saves_root = self._save_container_path()
            associated_saves = saves_root / save_path.name if saves_root is not None else None
            if associated_saves is not None and associated_saves.is_dir() and any(associated_saves.iterdir()):
                raise ValueError(
                    f"Delete the saves for generated world {save_path.name!r} before deleting its terrain."
                )
        File_Utils.remove(save_path, silent=False, resolve=False)
        if root.id.startswith("save-"):
            try:
                save_path.parent.rmdir()
            except OSError:
                pass
        return current_save

    def _save_directory_path(self, *, serverconfig: _SevenDaysServerConfigSnapshot | None = None) -> Path | None:
        serverconfig = serverconfig or self._load_serverconfig_snapshot()
        saves_root = self._save_container_path(serverconfig=serverconfig)
        if saves_root is None:
            return None
        game_world = serverconfig.value("GameWorld")
        game_name = serverconfig.value("GameName")
        if game_world is None or game_name is None:
            return None
        return saves_root / game_world / game_name

    def _save_container_path(self, *, serverconfig: _SevenDaysServerConfigSnapshot | None = None) -> Path | None:
        userdata_root = self._userdata_root_path(serverconfig=serverconfig)
        if userdata_root is None:
            return None
        return userdata_root / "Saves"

    def _generated_worlds_container_path(self) -> Path | None:
        userdata_root = self._userdata_root_path()
        if userdata_root is None:
            return None
        return userdata_root / "GeneratedWorlds"

    def _generated_world_directory_path(self, game_world: str) -> Path:
        world_name = _normalise_sevendays_save_segment(game_world, label="Game world")
        generated_worlds_root = self._generated_worlds_container_path()
        if generated_worlds_root is None:
            raise ValueError("7 Days to Die generated worlds require a configured UserDataFolder.")
        return generated_worlds_root / world_name

    def _discovered_save_directory_paths(self) -> tuple[Path, ...]:
        saves_root = self._save_container_path()
        if saves_root is None or not saves_root.is_dir():
            return ()
        discovered: list[Path] = []
        world_directories = sorted(
            (path for path in saves_root.iterdir() if path.is_dir() and not path.name.startswith(".")),
            key=lambda path: path.name.casefold(),
        )
        for world_directory in world_directories:
            save_directories = sorted(
                (path for path in world_directory.iterdir() if path.is_dir() and not path.name.startswith(".")),
                key=lambda path: path.name.casefold(),
            )
            discovered.extend(save_directories)
        return tuple(discovered)

    def _discovered_generated_world_directory_paths(self) -> tuple[Path, ...]:
        generated_worlds_root = self._generated_worlds_container_path()
        if generated_worlds_root is None or not generated_worlds_root.is_dir():
            return ()
        return tuple(
            sorted(
                (path for path in generated_worlds_root.iterdir() if path.is_dir() and not path.name.startswith(".")),
                key=lambda path: path.name.casefold(),
            )
        )

    def _save_root_for_path(self, *, saves_root: Path, save_path: Path) -> AppSaveRoot:
        relative_path = PurePosixPath(save_path.resolve().relative_to(saves_root.resolve()).as_posix())
        if len(relative_path.parts) < 2:
            raise ValueError(f"7 Days to Die save path must be under a world directory: {save_path}")
        return AppSaveRoot(
            id=self._save_root_id(relative_path),
            label=relative_path.parts[0],
            path=save_path,
            mode=AppSaveRootMode.SELF,
            include_files=False,
            include_directories=True,
        )

    def _generated_world_root_for_path(
        self,
        *,
        generated_worlds_root: Path,
        generated_world_path: Path,
    ) -> AppSaveRoot:
        relative_path = PurePosixPath(
            generated_world_path.resolve().relative_to(generated_worlds_root.resolve()).as_posix()
        )
        if len(relative_path.parts) != 1:
            raise ValueError(f"7 Days to Die generated world path is invalid: {generated_world_path}")
        return AppSaveRoot(
            id=self._generated_world_root_id(relative_path),
            label=f"World: {relative_path.name}",
            path=generated_world_path,
            mode=AppSaveRootMode.SELF,
            include_files=False,
            include_directories=True,
        )

    @staticmethod
    def _save_root_id(relative_path: PurePosixPath) -> str:
        digest = hashlib.sha1(relative_path.as_posix().encode(config.STR_ENCODE), usedforsecurity=False).hexdigest()
        return f"save-{digest[:12]}"

    @staticmethod
    def _generated_world_root_id(relative_path: PurePosixPath) -> str:
        digest = hashlib.sha1(relative_path.as_posix().encode(config.STR_ENCODE), usedforsecurity=False).hexdigest()
        return f"world-{digest[:12]}"

    @staticmethod
    def _save_root_sort_key(root: AppSaveRoot) -> tuple[str, str, str]:
        return (
            root.label.casefold(),
            root.path.name.casefold(),
            root.path.as_posix().casefold(),
        )

    def _userdata_root_path(self, *, serverconfig: _SevenDaysServerConfigSnapshot | None = None) -> Path | None:
        serverconfig = serverconfig or self._load_serverconfig_snapshot()
        raw_value = serverconfig.value("UserDataFolder")
        candidate = Path(raw_value or _SEVENDAYS_MANAGED_USERDATA_FOLDER).expanduser()
        if not candidate.is_absolute():
            candidate = (self.directory / candidate).resolve()
        return sevendays_content_userdata_root(directory=self.directory, userdata_root=candidate)

    def _serverconfig_setting_value(self, key: str) -> str | None:
        raw_value = self._load_serverconfig_snapshot().value(key)
        if raw_value is None:
            return None
        return raw_value.strip() or None

    async def _configure_telnet_client(self) -> None:
        telnet_port = _sevendays_telnet_port(self.directory / "serverconfig.xml")
        if telnet_port == self._telnet_port:
            return
        await self._relay.teardown()
        self._telnet_port = telnet_port
        self._relay = TelnetClient(self.check_running, telnet_port)

    async def _cleanup_runtime_component(
        self,
        label: str,
        operation: Callable[[], Awaitable[object]],
    ) -> None:
        try:
            await operation()
        except Exception:
            log.exception("Failed to clean up %s for %s", label, self.name)

    async def _cleanup_runtime_components(self) -> None:
        startup_sandbox_options_task = self._startup_sandbox_options_task
        self._startup_sandbox_options_task = None
        if startup_sandbox_options_task is not None:
            startup_sandbox_options_task.cancel()
            try:
                await startup_sandbox_options_task
            except asyncio.CancelledError:
                pass
        await self._cleanup_runtime_component("player polling", self._players.stop)
        await self._cleanup_runtime_component("activity polling", self._activities.stop)
        if self._tail is not None:
            await self._cleanup_runtime_component("log tailer", self._tail.stop)
        await self._cleanup_runtime_component("Telnet", self._relay.teardown)

    async def start(self) -> bool:
        self._require_maintenance_idle()
        async with self._maintenance_lock:
            return await self._start()

    async def _start(self) -> bool:
        log.info(f"{__name__}.start")
        if (self.directory / "serverconfig.xml").is_file():
            saves_root = self._save_container_path()
            if saves_root is not None:
                self._profile_migration_active = True
                try:
                    await run_blocking_cancellable(Event(), self._with_profile_storage, sync_profile_migration_mod, self.directory, saves_root)
                finally:
                    self._profile_migration_active = False
        await self._prepare_startup_platform_config()
        await run_blocking_cancellable(Event(), sync_bag_timer_mod, self.directory)
        await run_blocking_cancellable(Event(), sync_spawn_abundance_mod, self.directory)
        serverconfig_path = self.directory / "serverconfig.xml"
        if serverconfig_path.is_file():
            _ensure_serverconfig_userdata_redirect(serverconfig_path)
            _ensure_serverconfig_join_port(serverconfig_path, self.cfg.join_port)
            if load_undead_legacy_installation(self.directory) is not None:
                _ensure_serverconfig_property(serverconfig_path, property_name="EACEnabled", value="false")
        if self._overhaul_installation is not None:
            issues = await run_blocking(inspect_undead_legacy_installation, self.directory, game_version=self.cfg.version)
            if issues:
                raise RuntimeError(
                    "Undead Legacy preflight failed. Use Check Undead Legacy / Repair Undead Legacy in Console. "
                    + " ".join(issue.message for issue in issues)
                )
        self._server_ready.clear()
        self._telnet_startup_error = None
        self._startup_error = None
        await self._configure_telnet_client()
        previous_log_signatures = _snapshot_sevendays_runtime_logs(
            directory=self.directory,
            server_log=self.server_log,
        )
        # Poll the save selected for this launch.
        runtime_save = self._save_directory_path() if serverconfig_path.is_file() else None
        self._map_rendering_at_start = _sevendays_serverconfig_bool_from_value(
            self._load_serverconfig_snapshot().value("EnableMapRendering"), property_name="EnableMapRendering",
        ) if serverconfig_path.is_file() else None
        try:
            await self._std_launch()
            while not self.check_running():
                log.debug(f"Waiting for {self.name}.check_running...")
                await asyncio.sleep(5)

            log.debug(f"{self.name}.running...")
            runtime_log = await _discover_sevendays_runtime_log(
                directory=self.directory,
                server_log=self.server_log,
                previous_log_signatures=previous_log_signatures,
                check_running=self.check_running,
            )
            if runtime_log is not None:
                self.active_game_log = runtime_log
                File_Utils.link(runtime_log, self.file_stdout.with_name(runtime_log.name))
                self._tail = Tailer(self.check_running, runtime_log, self.file_stdout)
                await self._tail.start(self._tail_matchers)
                await self.wait_for_ready_event(
                    self._server_ready,
                    timeout_seconds=900.0,
                    ready_label="server readiness",
                    failure_reason=lambda: self._startup_error or self._telnet_startup_error,
                )
                if self._telnet_startup_error is not None:
                    raise RuntimeError(f"7D2D Telnet failed to start: {self._telnet_startup_error}")
                await self._relay.setup()
            else:
                reader = await self._relay.setup()
                self._tail = Tailer(lambda: self._relay.connected_event, reader, self.file_stdout)
                await self._tail.start(self._tail_matchers | self._console_response_matchers)
                await self.wait_for_ready_event(
                    self._server_ready,
                    timeout_seconds=900.0,
                    ready_label="server readiness",
                    failure_reason=lambda: self._startup_error or self._telnet_startup_error,
                )
            await self._players.start(save=runtime_save, read_telnet=runtime_log is not None)
            await self._activities.start()
            self._running = True
            self._schedule_startup_sandbox_options_request()
            return True
        except (asyncio.CancelledError, Exception) as error:
            self._running = False

            async def cleanup_failed_start() -> None:
                try:
                    await self._cleanup_runtime_components()
                finally:
                    await self._terminate()

            cancelled = await wait_with_deferred_cancellation(asyncio.create_task(cleanup_failed_start()))
            if cancelled and not isinstance(error, asyncio.CancelledError):
                raise asyncio.CancelledError from error
            raise

    async def stop(self) -> bool:
        log.info(f"{__name__}.stop")
        self._running = False
        try:
            save_sent, shutdown_sent = await _request_graceful_shutdown(self)
            if not save_sent:
                log.warning("Could not request a world save before stopping %s", self.name)
            if not shutdown_sent:
                log.warning("Could not request graceful shutdown for %s; terminating the process", self.name)
        except Exception:
            log.exception("Failed to send graceful shutdown commands for %s", self.name)
        finally:
            await self._cleanup_runtime_components()
            await self._terminate()
        return True

    async def kill(self) -> bool:
        self._running = False
        await self._cleanup_runtime_components()
        await self._terminate()
        return True

    async def player_count(self) -> tuple[int, int] | None:
        return await self._players.count()

    def connected_player_names(self) -> tuple[str, ...]:
        return self._players.connected_player_names()

    def map_player_snapshot(self, *, save: Path) -> "SevenDaysPlayerSnapshot | None":
        return self._players.map_snapshot(save=save)

    @property
    def sandbox_options_path(self) -> Path:
        return self.directory / _SEVENDAYS_YUKIBOT_DATA_RELATIVE_PATH / _SEVENDAYS_SANDBOX_OPTIONS_FILE_NAME

    @property
    def sandbox_options_file_exists(self) -> bool:
        return self.sandbox_options_path.is_file()

    @property
    def supports_sevendays_sandbox_options(self) -> bool:
        return _sevendays_version_supports_sandbox_options(self.cfg.version)

    async def request_sandbox_options(self) -> bool:
        cfg = getattr(self, "cfg", None)
        app_version = getattr(cfg, "version", None)
        if not _sevendays_version_supports_sandbox_options(app_version):
            return False
        return bool(await self._relay.send(_SEVENDAYS_SANDBOX_OPTIONS_COMMANDS))

    def _schedule_startup_sandbox_options_request(self) -> None:
        existing_task = self._startup_sandbox_options_task
        if existing_task is not None and not existing_task.done():
            return
        self._startup_sandbox_options_task = asyncio.create_task(
            self._request_startup_sandbox_options(),
            name=f"{self.name}-startup-sandbox-options",
        )

    async def _request_startup_sandbox_options(
        self,
        *,
        delay_seconds: float = _SEVENDAYS_STARTUP_SANDBOX_OPTIONS_DELAY_SECONDS,
        max_attempts: int = _SEVENDAYS_STARTUP_SANDBOX_OPTIONS_MAX_ATTEMPTS,
    ) -> None:
        try:
            for attempt_index in range(max_attempts):
                if delay_seconds > 0:
                    await asyncio.sleep(delay_seconds)
                was_sent = await self.request_sandbox_options()
                if was_sent:
                    return
                if self.cfg.version is not None and not self.supports_sevendays_sandbox_options:
                    return
                if attempt_index + 1 >= max_attempts:
                    break
            if self.supports_sevendays_sandbox_options:
                log.warning("%s failed to request 7D2D sandbox options during startup", self.name)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("%s failed while requesting 7D2D sandbox options during startup", self.name)
        finally:
            if self._startup_sandbox_options_task is asyncio.current_task():
                self._startup_sandbox_options_task = None

    def load_sandbox_options_snapshot(self) -> SevenDaysSandboxOptionsSnapshot:
        pointer = self.sandbox_options_path
        try:
            raw_payload = decode_json(pointer.read_text(config.STR_ENCODE))
        except json.JSONDecodeError as xcp:
            raise ValueError(f"Invalid 7D2D sandbox options JSON at {pointer}: {xcp}") from xcp
        except OSError as xcp:
            raise ValueError(f"Unable to read 7D2D sandbox options at {pointer}: {xcp}") from xcp
        return SevenDaysSandboxOptionsSnapshot.from_mapping(
            _json_object(raw_payload, label="7D2D sandbox options snapshot")
        )

    def save_sandbox_options_snapshot(self, snapshot: SevenDaysSandboxOptionsSnapshot) -> None:
        pointer = self.sandbox_options_path
        try:
            pointer.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(snapshot.to_mapping(), indent=4, sort_keys=True) + "\n"
            atomic_write_files({pointer: payload.encode(config.STR_ENCODE)})
        except OSError as xcp:
            raise ValueError(f"Unable to write 7D2D sandbox options at {pointer}: {xcp}") from xcp


class Receiver(AM_Receiver):
    def __init__(self, app: SevenDays) -> None:
        super().__init__()
        self.app = app

    async def send(self, payload: App_Bound):
        base_content = (
            payload.content_demojised_for_app(self.app)
            if hasattr(payload, "content_demojised_for_app")
            else payload.content_demojised
        )
        content = OutboundRelayFormatter.format_payload(
            payload,
            RelayOutboundFormatOptions(
                base_content=base_content,
                reference_renderer=render_plain_reference_prefix,
            ),
        )
        txt = f"say {_quote_console_argument(f'{payload.alias}: {content}')}"
        await self.app._relay.send(txt)


class Matchers:
    def __init__(
        self, app: SevenDays, *,
        on_sandbox_options: Callable[[SevenDaysSandboxOptionsSnapshot | None], None] | None = None,
    ) -> None:
        self.app: SevenDays = app
        self._on_sandbox_options = on_sandbox_options
        self._last_telnet: datetime = datetime.now()
        self._sandbox_options_active = False
        self._sandbox_code: str | None = None
        self._sandbox_section: str | None = None
        self._sandbox_options: list[SevenDaysSandboxOption] = []
        self._sandbox_write_lock = asyncio.Lock()
        self._startup_finished = False
        self._required_platforms: frozenset[NativePlatform] | None = None
        self._registered_platforms: set[NativePlatform] = set()
        app._tail_matchers.add(self.match_version)
        app._tail_matchers.add(self.match_telnet_startup_error)
        app._tail_matchers.add(self.match_ready)
        app._tail_matchers.add(self.match_transiant)
        app._tail_matchers.add(self.match_chat)
        app._tail_matchers.add(self.match_death)
        _register_console_response_matchers(app, self.match_sandbox_options, on_reset=self.reset_console_state)

    def reset_console_state(self) -> None:
        self._sandbox_options_active = False
        self._sandbox_code = None
        self._sandbox_section = None
        self._sandbox_options.clear()
        if self._on_sandbox_options is not None:
            self._on_sandbox_options(None)

    async def match_version(self, line: str) -> None:
        match = _SEVENDAYS_VERSION_RE.search(line) or _SEVENDAYS_GAME_VERSION_RE.search(line)
        if match is None:
            return
        version = _app_version_from_sevendays_text(match.group("version").strip())
        current_version = self.app.cfg.version
        if version.build is None and current_version is not None and current_version.main == version.main:
            return
        self.app.apply_version(version, persist=True)

    async def match_ready(self, line: str) -> None:
        if self._required_platforms is None or self.app._server_ready.is_set():
            return
        message = _SEVENDAYS_STARTUP_LINE_PREFIX_RE.sub("", line.strip(), count=1)
        if message.startswith("[Yukibot Profiles] FATAL:"):
            self.app._startup_error = f"7D2D profile ownership migration failed: {line}"
            return
        for platform in self._required_platforms:
            if _SEVENDAYS_PLATFORM_STARTUP_ERROR_PATTERNS[platform].fullmatch(message):
                self.app._startup_error = f"7D2D platform registration failed: {line}"
                return
        if _SEVENDAYS_READY_RE.fullmatch(message):
            self._startup_finished = True
        for platform in self._required_platforms:
            if platform not in self._registered_platforms and _SEVENDAYS_PLATFORM_READY_PATTERNS[platform].fullmatch(message):
                self._registered_platforms.add(platform)
        if (
            self._startup_finished
            and self._required_platforms <= self._registered_platforms
            and self.app._startup_error is None
        ):
            log.info("%s finished 7D2D startup and platform registration: %s", self.app.name, line)
            self.app._server_ready.set()

    def reset_startup(self, platform_config: SevenDaysPlatformConfig) -> None:
        required = {platform_config.native_platform}
        if platform_config.crossplatform is CrossPlatform.EOS:
            required.add(NativePlatform.EOS)
        required.discard(NativePlatform.LAN)
        if not required <= _SEVENDAYS_PLATFORM_READY_PATTERNS.keys():
            raise ValueError("7D2D startup readiness is unsupported for the configured native platform.")
        self._required_platforms = frozenset(required)
        self._registered_platforms.clear()
        self._startup_finished = False

    async def match_telnet_startup_error(self, line: str) -> None:
        if _SEVENDAYS_TELNET_STARTUP_ERROR_RE.search(line):
            self.app._telnet_startup_error = line

    async def match_sandbox_options(self, line: str) -> None:
        console_line = _SEVENDAYS_CONSOLE_LINE_PREFIX_RE.sub("", line.strip(), count=1)
        if match := _SEVENDAYS_SANDBOX_CODE_RE.fullmatch(console_line):
            self._sandbox_options_active = False
            self._sandbox_code = match.group("code").strip()
            self._sandbox_section = None
            self._sandbox_options = []
            return

        if _SEVENDAYS_SANDBOX_OPTIONS_RE.fullmatch(console_line):
            self._sandbox_options_active = True
            self._sandbox_options = []
            self._sandbox_section = None
            return

        if not self._sandbox_options_active:
            return

        if console_line == _SEVENDAYS_SANDBOX_INVALID_CODE:
            log.error("7D2D rejected sandbox code for %s: %s", self.app.name, self._sandbox_code)
            self.reset_console_state()
            return

        if _SEVENDAYS_GAME_TIME_RE.fullmatch(line.strip()):
            # The paired gettime reply marks the end of the synchronous options dump.
            self._sandbox_options_active = False
            snapshot = SevenDaysSandboxOptionsSnapshot(
                generated_at=datetime.now().isoformat(timespec="seconds"),
                sandbox_code=self._sandbox_code,
                app_version=self.app.cfg.version.display_value if self.app.cfg.version is not None else None,
                options=tuple(self._sandbox_options),
            )
            if self._on_sandbox_options is not None:
                self._on_sandbox_options(snapshot)
            try:
                async with self._sandbox_write_lock:
                    # A cancelled reader must finish its write before a new reader saves.
                    await run_blocking_cancellable(Event(), self.app.save_sandbox_options_snapshot, snapshot)
            except ValueError:
                log.exception("Unable to save 7D2D sandbox options for %s", self.app.name)
            return

        if section_match := _SEVENDAYS_SANDBOX_SECTION_RE.fullmatch(console_line):
            self._sandbox_section = section_match.group("section").strip().title()
            return

        if option_match := _SEVENDAYS_SANDBOX_OPTION_RE.fullmatch(console_line):
            try:
                option = SevenDaysSandboxOption(
                    section=self._sandbox_section or "Uncategorised",
                    key=option_match.group("key"),
                    value_index=int(option_match.group("value_index")),
                    value_label=option_match.group("value_label"),
                    default_index=int(option_match.group("default_index")),
                    default_label=option_match.group("default_label"),
                )
            except ValueError:
                log.exception("Invalid 7D2D sandbox option for %s: %s", self.app.name, line)
                self.reset_console_state()
                return
            self._sandbox_options.append(option)
        elif console_line.startswith("Option "):
            log.error("Invalid 7D2D sandbox option for %s: %s", self.app.name, line)
            self.reset_console_state()

    async def match_transiant(self, line: str) -> None:
        if match := _SEVENDAYS_TRANSIENT_RE.search(line):
            player = match.group(1)
            action = str(match.group(2)).lower()
            if "join" in action:
                if self.app.relay_notice_player_joined_enabled is False:
                    return
                notice_action = PlayerSessionAction.JOINED
            else:
                if self.app.relay_notice_player_left_enabled is False:
                    return
                notice_action = PlayerSessionAction.LEFT
            notice: PlayerSessionNotice = self.app.player_session_notice(
                action=notice_action,
                source=RelayNoticeSource.APP_LOG,
            )
            app_friendly = getattr(self.app, "friendly", self.app.name)
            DC_Relay.add(
                DC_Bound(
                    self.app,
                    render_notice_text(notice, author_name=player, app_name=app_friendly),
                    player or hikari.UNDEFINED,
                    notice=notice,
                )
            )

    async def match_chat(self, line: str) -> None:
        player = None
        if match := _SEVENDAYS_CHAT_RE.search(line):
            player = str(match.group(1)).strip("\r\n ")
            msg = str(match.group(2)).strip("\r\n ")
            log.debug(f"Match_Chat: {player=} | {msg=}")
            if msg and not msg.startswith(self.app.cfg.chat_ignore_symbol):
                DC_Relay.add(DC_Bound(self.app, msg, player or hikari.UNDEFINED))

    async def match_death(self, line: str) -> None:
        if self.app.relay_notice_player_death_enabled is False:
            return
        if match := _SEVENDAYS_DEATH_RE.search(line):
            player = match.group("player")
            notice: GameDeathNotice = GameDeathNotice(
                death_kind=GameDeathKind.UNKNOWN,
                detail_text="died",
                source=RelayNoticeSource.APP_LOG,
            )
            app_friendly = getattr(self.app, "friendly", self.app.name)
            DC_Relay.add(
                DC_Bound(
                    self.app,
                    render_notice_text(notice, author_name=player, app_name=app_friendly),
                    player or hikari.UNDEFINED,
                    notice=notice,
                )
            )


def _register_console_response_matchers(
    app: SevenDays, *matchers: Callable[[str], Awaitable[None]],
    on_reset: Callable[[], None] | None = None,
) -> None:
    """Keep live replies separate from replayable game logs."""
    app._console_response_matchers.update(matchers)
    if on_reset is not None:
        app._console_response_resetters.add(on_reset)


@dataclass(frozen=True, slots=True)
class SevenDaysPlayer:
    entity_id: int
    name: str
    position: MapCoordinate | None


@dataclass(frozen=True, slots=True)
class SevenDaysPlayerSnapshot:
    players: tuple[SevenDaysPlayer, ...]
    save: Path | None
    updated_at: float

    @property
    def remaining_seconds(self) -> float:
        return max(0.0, SEVENDAYS_PLAYER_SNAPSHOT_MAX_AGE_SECONDS - (time.monotonic() - self.updated_at))


class Players:
    def __init__(self, app: SevenDays) -> None:
        self.app = app
        self._players_task: asyncio.Task[None] | None = None
        self._running = False
        self._online: int | None = None
        self._max: int | None = None
        self._snapshot: SevenDaysPlayerSnapshot | None = None
        self._pending_players: dict[int, SevenDaysPlayer] = {}
        self._runtime_save: Path | None = None
        self._read_telnet = False
        self._telnet_reader: asyncio.StreamReader | None = None
        self._response_tail: Tailer | None = None
        _register_console_response_matchers(app, self.match_players, on_reset=self._clear_player_snapshot)

    async def start(self, *, save: Path | None, read_telnet: bool = False) -> None:
        if self._players_task and not self._players_task.done():
            return
        self._runtime_save = save.resolve() if save is not None else None
        self._read_telnet = read_telnet
        self._telnet_reader = None if read_telnet else self.app._relay.reader
        self._running = True
        self._players_task = asyncio.create_task(self._listplayers())

    async def stop(self) -> None:
        self._running = False
        if self._players_task:
            self._players_task.cancel()
            try:
                await self._players_task
            except asyncio.CancelledError:
                pass
            except Exception:
                log.exception("7D2D player polling task failed before shutdown for %s", self.app.name)
            finally:
                self._players_task = None
        try:
            if self._response_tail is not None:
                await self._response_tail.stop()
        finally:
            self._response_tail = None
            self._telnet_reader = None
            self._reset_console_state()
            self._runtime_save = None
            self._max = None

    def _clear_player_snapshot(self) -> None:
        self._online = None
        self._snapshot = None
        self._pending_players.clear()

    def _reset_console_state(self) -> None:
        for reset in self.app._console_response_resetters:
            reset()

    async def match_players(self, line: str) -> None:
        line = line.strip()
        if match := _SEVENDAYS_PLAYER_COUNT_RE.fullmatch(line):
            self._online = int(match.group("count"))
            if len(self._pending_players) == self._online and all(
                index in self._pending_players for index in range(self._online)
            ):
                self._snapshot = SevenDaysPlayerSnapshot(
                    players=tuple(sorted(self._pending_players.values(), key=lambda player: (player.name.casefold(), player.entity_id))),
                    save=self._runtime_save,
                    updated_at=time.monotonic(),
                )
            else:
                self._snapshot = None
            self._pending_players.clear()
        elif match := _SEVENDAYS_PLAYER_CAPACITY_RE.fullmatch(line):
            self._max = int(match.group("capacity"))
        elif match := _SEVENDAYS_PLAYER_DETAIL_RE.fullmatch(line):
            index = int(match.group("index"))
            if index == 0:
                self._pending_players.clear()
            player = match.group("player").strip()
            if player:
                self._pending_players[index] = SevenDaysPlayer(
                    entity_id=int(match.group("entity_id")), name=player,
                    position=self._parse_position(match.group("position")),
                )

    @staticmethod
    def _parse_position(raw_value: str) -> MapCoordinate | None:
        components = raw_value.split(",")
        if len(components) != 3:
            return None
        try:
            x, y, z = (float(component.strip()) for component in components)
            if not math.isfinite(y):
                return None
            return MapCoordinate(x=x, z=z)
        except ValueError:
            return None

    async def _sync_response_reader(self) -> None:
        reader = self.app._relay.reader
        tail = self._response_tail if self._read_telnet else self.app._tail
        if reader is self._telnet_reader and (tail is None or tail.is_running):
            return
        if not self._read_telnet:
            if reader is not None and tail is not None:
                await tail.replace_stream_reader(reader)
                self._telnet_reader = reader
            self._reset_console_state()
            return
        if self._response_tail is not None:
            await self._response_tail.stop()
            self._response_tail = None
        self._telnet_reader = None
        self._reset_console_state()
        if reader is not None:
            # Chat notices come from the file tail; command replies need their own stream reader.
            self._response_tail = Tailer(self.app.check_running, reader)
            await self._response_tail.start(self.app._console_response_matchers)
            self._telnet_reader = reader

    async def _listplayers(self) -> None:
        while self._running:
            self._pending_players.clear()
            if not await self.app._relay.send("listplayers"):
                self._clear_player_snapshot()
            await self._sync_response_reader()
            await asyncio.sleep(SEVENDAYS_PLAYER_POLL_INTERVAL_SECONDS)

    async def count(self) -> tuple[int, int] | None:
        if not config.SILENT_DEBUG:
            log.debug(f"Player.count={self._online}/{self._max}")
        if self._online is not None and self._max is not None:
            return (self._online, self._max)
        return None

    def connected_player_names(self) -> tuple[str, ...]:
        snapshot = self._snapshot
        return tuple(player.name for player in snapshot.players) if snapshot is not None else ()

    def map_snapshot(self, *, save: Path) -> SevenDaysPlayerSnapshot | None:
        """Return fresh positions belonging to the save this process started with."""
        snapshot = self._snapshot
        if (
            snapshot is None or snapshot.save != save or not self._running
            or snapshot.remaining_seconds <= 0
            or not self.app.check_running() or not self.app._relay.is_connected
        ):
            return None
        return snapshot


class Activities:
    def __init__(self, app: SevenDays):
        self.app = app
        self._time_task: asyncio.Task[None] | None = None
        self._running = False
        self.time_provider = Provider_Time(app)
        self.providers: list[AppActivityProvider[SevenDays]] = [self.time_provider]
        self.app.set_activity_providers(self.providers)
        self.tasks: set[asyncio.Task[None]] = set()

    async def start(self):
        self.tasks = {task for task in self.tasks if not task.done()}
        if self.tasks:
            return
        self._running = True
        self.app.register_enabled_activity_providers()
        for prov in self.providers:
            self.tasks.update(asyncio.create_task(func()) for func in prov.task_funcs)

    async def stop(self):
        self._running = False
        self.app.deregister_activity_providers()
        tasks = tuple(self.tasks)
        self.tasks.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                log.exception("7D2D activity task failed before shutdown for %s", self.app.name)


class Provider_Time(AppActivityProvider[SevenDays]):
    metadata = AppActivityProviderMetadata(provider_id="time", label="Game Time")

    def __init__(self, app: SevenDays):
        super().__init__(app)
        self._time: tuple[int, int, int] | None = None
        self._time_updated_at: float = 0.0
        self.stats: dict[str, GameStatValue] = {}
        self._stat_updated_at: dict[str, float] = {}
        self._sandbox_warning_hour: int | None = None
        self._sandbox_code: str | None = None
        self._sandbox_requested_at: float | None = None
        self._stats_refresh_requested = asyncio.Event()
        self._vagrant_enabled: bool | None = False
        self._vagrant_disable_vanilla: bool | None = None
        self._vagrant_snapshot: VagrantStormSnapshot | None = None
        _register_console_response_matchers(
            app, self.match_time, self.match_stats, self.match_horde, on_reset=self.reset_console_state,
        )
        self.task_funcs = (self._get_time, self._getgamestats)

    def reset_console_state(self) -> None:
        self._time = None
        self._vagrant_snapshot = None
        self._clear_stats()
        self._stats_refresh_requested.set()

    def update_sandbox_options(self, snapshot: SevenDaysSandboxOptionsSnapshot | None) -> None:
        if snapshot is None:
            self._sandbox_warning_hour = None
            self._sandbox_requested_at = None
            return
        if self._sandbox_code is not None and (snapshot.sandbox_code or "") != self._sandbox_code:
            return
        self._sandbox_requested_at = None
        warning = SandboxBloodMoonWarning.MORNING
        try:
            for option in snapshot.options:
                if option.key.casefold() == "bloodmoonwarning":
                    warning = SandboxBloodMoonWarning(option.value_index)
                    break
        except ValueError:
            self._sandbox_warning_hour = None
            log.exception("Invalid 7D2D blood moon warning option for %s", self.app.name)
            return
        self._sandbox_warning_hour = warning.hour

    async def get(self) -> str | None:
        game_time = self._current_time()
        if game_time is None:
            return None
        day, hour, _ = game_time
        status = self._horde_status(day, hour, scheduled_day=self._integer_stat("BloodMoonDay"))
        prefix = "!" if status.alert else ""
        return f"{prefix}D{day}/H{hour:02d}"

    async def detail(self) -> str | None:
        game_time = self._current_time()
        if game_time is None:
            return None
        day, hour, _ = game_time
        scheduled_day = self._integer_stat("BloodMoonDay")
        status = self._horde_status(day, hour, scheduled_day=scheduled_day)
        if status is HordeStatus.CLEAR:
            return None
        if status is HordeStatus.BLOOD_MOON_SCHEDULED:
            assert scheduled_day is not None
            horde_detail = f"BMD: {scheduled_day}"
        else:
            horde_detail = status.value
        return f"Day: {day}\nHour: {hour}\n{horde_detail}"

    def _current_time(self) -> tuple[int, int, int] | None:
        if time.monotonic() - self._time_updated_at > _SEVENDAYS_ACTIVITY_SNAPSHOT_MAX_AGE_SECONDS:
            return None
        return self._time

    def _integer_stat(self, key: str) -> int | None:
        value = self.stats.get(key)
        updated_at = self._stat_updated_at.get(key)
        if updated_at is None or time.monotonic() - updated_at > _SEVENDAYS_GAME_STATS_MAX_AGE_SECONDS:
            return None
        return value if type(value) is int else None

    def _horde_status(self, day: int, hour: int, *, scheduled_day: int | None) -> HordeStatus:
        warning_hour = self._integer_stat("BloodMoonWarning")
        if _sevendays_version_supports_sandbox_options(self.app.cfg.version):
            warning_hour = self._sandbox_warning_hour
        scheduled = blood_moon_status(
            day=day, hour=hour, scheduled_day=scheduled_day,
            warning_hour=warning_hour, daylight_length=self._integer_stat("DayLightLength"),
            app_version=self.app.cfg.version,
        )
        if self._vagrant_enabled is None:
            return HordeStatus.UNAVAILABLE
        if not self._vagrant_enabled:
            return scheduled
        snapshot = self._vagrant_snapshot
        if snapshot is None or time.monotonic() - snapshot.observed_at > _SEVENDAYS_ACTIVITY_SNAPSHOT_MAX_AGE_SECONDS:
            return HordeStatus.UNAVAILABLE
        if snapshot.horde_active is None:
            return HordeStatus.UNAVAILABLE
        if snapshot.horde_active or snapshot.phase is VagrantStormPhase.ACTIVE:
            if self._vagrant_disable_vanilla is False and scheduled is HordeStatus.BLOOD_MOON_ACTIVE:
                return scheduled
            return HordeStatus.VAGRANT_ACTIVE
        if snapshot.phase is VagrantStormPhase.WARNING:
            return HordeStatus.VAGRANT_WARNING
        if self._vagrant_disable_vanilla is None:
            return HordeStatus.UNAVAILABLE
        if not self._vagrant_disable_vanilla and scheduled in (
            HordeStatus.BLOOD_MOON_SCHEDULED, HordeStatus.BLOOD_MOON_WARNING, HordeStatus.UNAVAILABLE,
        ):
            return scheduled
        return HordeStatus.CLEAR

    def _load_vagrant_storms(self) -> None:
        self._vagrant_enabled = False
        self._vagrant_disable_vanilla = None
        manager = self.app.mods
        if manager is None:
            return
        for mod in manager.list_mods(state=True):
            try:
                mod_id = mod.metadata_fallback_id()
            except (OSError, ValueError, RuntimeError, ET.ParseError):
                self._vagrant_enabled = None
                log.exception("Unable to identify enabled 7D2D mod %s for %s", mod.name, self.app.name)
                continue
            if mod_id == VAGRANT_STORMS_MOD_ID:
                self._vagrant_enabled = True
                try:
                    self._vagrant_disable_vanilla = vagrant_storms_disable_vanilla(mod.enabled_path)
                except (OSError, UnicodeError, ET.ParseError, ValueError):
                    log.exception("Unable to read VagrantStorms configuration for %s", self.app.name)
                return

    async def _get_time(self) -> None:
        try:
            self._load_vagrant_storms()
            while True:
                commands = (
                    ("gettime", VAGRANT_STORMS_STATUS_COMMAND)
                    if self._vagrant_enabled else "gettime"
                )
                if not await self.app._relay.send(commands):
                    self._time = None
                    self._vagrant_snapshot = None
                await asyncio.sleep(_SEVENDAYS_ACTIVITY_POLL_INTERVAL_SECONDS)
        finally:
            self._time = None
            self._vagrant_snapshot = None
            self._vagrant_enabled = False
            self._vagrant_disable_vanilla = None

    async def match_time(self, line: str) -> None:
        match = _SEVENDAYS_GAME_TIME_RE.fullmatch(line.strip())
        if match is None:
            return
        day, hour, minute = (int(match.group(key)) for key in ("day", "hour", "minute"))
        if hour > 23 or minute > 59:
            self._time = None
            log.error("Invalid 7D2D game time for %s: %s", self.app.name, line)
            return
        self._time = (day, hour, minute)
        self._time_updated_at = time.monotonic()
        if not config.SILENT_DEBUG:
            log.debug(f"Match_Time: {self._time}")

    async def _getgamestats(self) -> None:
        try:
            while True:
                self._stats_refresh_requested.clear()
                if not await self.app._relay.send("getgamestat"):
                    self._clear_stats()
                try:
                    await asyncio.wait_for(
                        self._stats_refresh_requested.wait(), _SEVENDAYS_GAME_STATS_POLL_INTERVAL_SECONDS,
                    )
                except TimeoutError:
                    pass
        finally:
            self._clear_stats()

    def _clear_stats(self) -> None:
        self.stats.clear()
        self._stat_updated_at.clear()
        self._sandbox_warning_hour = None
        self._sandbox_code = None
        self._sandbox_requested_at = None

    async def match_horde(self, line: str) -> None:
        console_line = _SEVENDAYS_CONSOLE_LINE_PREFIX_RE.sub("", line.strip(), count=1)
        if self._vagrant_enabled:
            try:
                snapshot = VagrantStormSnapshot.from_console(console_line)
            except ValueError:
                self._vagrant_snapshot = None
                log.exception("Invalid VagrantStorms reply for %s", self.app.name)
                return
            if snapshot is not None:
                self._vagrant_snapshot = snapshot

    async def match_stats(self, line: str) -> None:
        match = _SEVENDAYS_GAME_STAT_RE.fullmatch(line.strip())
        if match is None:
            return
        key = match.group("key")
        try:
            val = parse_gamestat_value(match.group("value"))
        except ValueError:
            self.stats.pop(key, None)
            self._stat_updated_at.pop(key, None)
            log.exception("Invalid 7D2D GameStat for %s: %s", self.app.name, line)
            return

        self.stats[key] = val
        self._stat_updated_at[key] = time.monotonic()
        if key == "SandboxCode" and _sevendays_version_supports_sandbox_options(self.app.cfg.version):
            code = match.group("value").strip()
            request_expired = (
                self._sandbox_requested_at is None
                or time.monotonic() - self._sandbox_requested_at > _SEVENDAYS_ACTIVITY_SNAPSHOT_MAX_AGE_SECONDS
            )
            if code != self._sandbox_code or (self._sandbox_warning_hour is None and request_expired):
                self._sandbox_code = code
                self._sandbox_warning_hour = None
                self._sandbox_requested_at = time.monotonic()
                if not await self.app._relay.send(_SEVENDAYS_SANDBOX_OPTIONS_COMMANDS):
                    self._sandbox_code = None
                    self._sandbox_requested_at = None
        if not config.SILENT_DEBUG:
            log.debug(f"Match_Stats: {key}={self.stats[key]}")


APP_REGISTRATION = AppRegistration(
    app_type=SevenDays,
    template=AppInstanceTemplate(
        label="7 Days to Die",
        mods_dir="{WD}/Mods",
        client_mods_dir="{WD}/Mods",
        client_overrides_dir="{WD}/client-overrides",
        server_log_file="{WD}/" + _SEVENDAYS_LOG,
        join_port=26900,
        steam_update_factory=STEAM_UPDATE_PRESET.build_config,
        post_steam_install=prepare_sevendays_platform_config,
    ),
)


# AiviA APasz
