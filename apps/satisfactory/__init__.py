from __future__ import annotations

import asyncio
import enum
import json
import logging
import os
import re
import signal
import ssl
from asyncio.events import AbstractEventLoop
from asyncio.locks import Lock
from collections import Counter, defaultdict, deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from logging import Logger
from operator import not_
from pathlib import Path
from re import Pattern
from ssl import SSLContext
from typing import Final, Literal, Protocol, Self, TypeVar, cast
from urllib.parse import SplitResult, urlsplit

import aiohttp
import hikari
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator
from satisfactory_api_client import AsyncSatisfactoryAPI
from satisfactory_api_client.data.advanced_game_settings import AdvancedGameSettings
from satisfactory_api_client.data.minimum_privilege_level import MinimumPrivilegeLevel
from satisfactory_api_client.data.response import Response as SatisfactoryAPIResponse
from satisfactory_api_client.data.server_options import ServerOptions
from satisfactory_api_client.exceptions import APIError

import config
from _async_utils import run_blocking_owned
from _discord import DC_Bound, DC_Relay
from _file import File_Utils
from _json_data import decode_json, is_dict, is_mapping
from _security import Power_Level
from apps._logs import LogPattern
from apps._app import (
    App,
    AppActivityProvider,
    AppActivityProviderMetadata,
    AppPortClaim,
    NetworkProtocol,
    tcp_udp_port_claims,
)
from apps._blueprint_files import AppBlueprintEntry, BlueprintUploadPair, validate_blueprint_session_name
from apps._config import App_Config, AppVersion, SteamUpdatePreset, normalise_optional_port, resolve_config_field_path
from apps._config_files import prepare_instance_config_update
from apps import _console_hints as console_hints
from apps._console import ConsoleAction, ConsoleActionParameter, ConsoleActionResult, ConsoleResponseSource
from apps._installation_models import AppInstallInput, AppInstanceTemplate
from apps._registry import AppRegistration
from apps._save_models import SaveFormat, SavePolicy
from apps._save_files import AppSaveEntry, AppSaveEntryKind, AppSaveRoot, AppSaveRootMode, SaveApiUnavailable
from apps._setting_metadata import RESTART_HINTS, ZERO_DISABLED, ApplyTiming, SettingHints, SettingsConflictError
from apps._settings import (
    PROGRESSION_GROUP_LABEL,
    App_Settings,
    BoolSettingSpec,
    ChoiceOption,
    ChoiceSpec,
    IntSettingSpec,
    Privacy,
    Setting,
    Setting_Group,
    StringSettingSpec,
    watch_settings_files,
)
from apps._tailer import Tailer
from apps._updater import SteamCmd_Update_Manager
from config import Activity_Manager
from relay_notices import PlayerSessionAction, RelayNoticeSource, render_notice_text

from .blueprints import BLUEPRINT_ROOT, SHARED_SESSION, BlueprintStorage

log: Logger = logging.getLogger(__name__)

_DEFAULT_API_PORT: int = 7777
_DEFAULT_RELIABLE_MESSAGING_PORT: int = 8888
_API_READY_RETRIES: int = 15
_API_READY_SLEEP_SECONDS: float = 2.0
_API_RETRY_AFTER_UNAVAILABLE_SECONDS: float = 10.0
_PLAYER_POLL_SECONDS: float = 15.0
_STOP_WAIT_SECONDS: float = 15.0
_NETWORK_QUALITY_CHOICES: tuple[ChoiceOption, ...] = (
    ChoiceOption("0", "Low"),
    ChoiceOption("1", "Medium"),
    ChoiceOption("2", "High"),
    ChoiceOption("3", "Ultra"),
)
_NETWORK_QUALITY_CHOICE_SPEC: ChoiceSpec = ChoiceSpec(*_NETWORK_QUALITY_CHOICES)
_NETWORK_QUALITY_VALUES: frozenset[str] = frozenset(opt.value for opt in _NETWORK_QUALITY_CHOICES)
_SATISFACTORY_SCHEMATIC_NAMES: Mapping[str, str] = {
    "Schematic_1-1": "Base Building",
    "Schematic_1-2": "Logistics",
    "Schematic_1-3": "Field Research",
    "Schematic_2-1": "Part Assembly",
    "Schematic_2-2": "Obstacle Clearing",
    "Schematic_2-3": "Jump Pads",
    "Schematic_2-5": "Resource Sink Bonus Program",
    "Schematic_3-1": "Coal Power",
    "Schematic_3-2": "Logistics Mk.2",
    "Schematic_3-3": "Vehicular Transport",
    "Schematic_3-4": "Basic Steel Production",
    "Schematic_4-1": "Advanced Steel Production",
    "Schematic_4-2": "Enhanced Asset Security",
    "Schematic_4-3": "Expanded Power Infrastructure",
    "Schematic_4-4": "Hypertubes",
    "Schematic_4-5": "FICSIT Blueprints",
    "Schematic_5-1": "Oil Processing",
    "Schematic_5-2": "Industrial Manufacturing",
    "Schematic_5-3": "Logistics Mk.3",
    "Schematic_5-4": "Fluid Packaging",
    "Schematic_5-5": "Petroleum Power",
    "Schematic_6-1": "Logistics Mk.4",
    "Schematic_6-2": "Jetpack",
    "Schematic_6-3": "Monorail Train Technology",
    "Schematic_6-5": "Pipeline Engineering Mk.2",
    "Schematic_6-6": "FICSIT Blueprints Mk.2",
    "Schematic_6-7": "Railway Signalling",
    "Schematic_7-1": "Bauxite Refinement",
    "Schematic_7-2": "Logistics Mk.5",
    "Schematic_7-3": "Hazmat Suit",
    "Schematic_7-4": "Aeronautical Engineering",
    "Schematic_7-5": "Control System Development",
    "Schematic_8-1": "Nuclear Power",
    "Schematic_8-2": "Advanced Aluminum Production",
    "Schematic_8-3": "Hoverpack",
    "Schematic_8-4": "Leading-edge Production",
    "Schematic_8-5": "Particle Enrichment",
    "Schematic_9-1": "Matter Conversion",
    "Schematic_9-2": "Quantum Encoding",
    "Schematic_9-3": "FICSIT Blueprints Mk.3",
    "Schematic_9-4": "Spatial Energy Regulation",
    "Schematic_9-5": "Peak Efficiency",
}
_SATISFACTORY_BUILD_RE: Pattern[str] = re.compile(
    r"LogInit:\s+Build:\s+\+\+FactoryGame\+rel-main-(?P<version>\d+\.\d+\.\d+)-CL-(?P<build>\d+)",
    re.IGNORECASE,
)
_SATISFACTORY_LOGIN_RE: Pattern[str] = re.compile(
    r"LogNet:\s+Login request: .*?\?Name=(?P<player>[^?\s]+)\s+userId:\s+(?P<identity>.+?)\s+platform:",
    re.IGNORECASE,
)
_SATISFACTORY_JOIN_SUCCEEDED_RE: Pattern[str] = re.compile(
    r"LogNet:\s+Join succeeded:\s+(?P<player>\S+)",
    re.IGNORECASE,
)
_SATISFACTORY_CONNECTION_CLOSE_RE: Pattern[str] = re.compile(
    r"LogNet:\s+UNetConnection::Close:\s+.*?UniqueId:\s+(?P<identity>.+?)(?:,\s+Channels:|$)",
    re.IGNORECASE,
)
_SATISFACTORY_CONNECTION_REMOVED_RE: Pattern[str] = re.compile(
    r"LogNet:\s+UNetDriver::RemoveClientConnection\s+-\s+Removed address .*?UniqueId:\s+(?P<identity>.+)$",
    re.IGNORECASE,
)
_SATISFACTORY_FOREIGN_ID_RE: Pattern[str] = re.compile(r"RepData=\[(?P<foreign_id>[^\]]+)\]", re.IGNORECASE)
_SATISFACTORY_SAVE_DATETIME_RE: Pattern[str] = re.compile(
    r"^(?P<year>\d{4})\.(?P<month>\d{2})\.(?P<day>\d{2})-"
    r"(?P<hour>\d{2})\.(?P<minute>\d{2})\.(?P<second>\d{2})$"
)
_SML_UPLUGIN_FILES: tuple[Path, Path] = (
    Path("FactoryGame") / "Mods" / "SML" / "SML.uplugin",
    Path("Mods") / "SML" / "SML.uplugin",
)
_SATISFACTORY_SERVER_SAVE_ROOT: Path = Path(
    "~/.config/Epic/FactoryGame/Saved/SaveGames/server"
).expanduser()
_SATISFACTORY_SAVE_ROOT_ID = "saves"
_SATISFACTORY_SAVE_ROOT_LABEL = "Server Saves"
STEAM_APP_ID: Final[int] = 1690800
STEAM_UPDATE_PRESET: Final[SteamUpdatePreset] = SteamUpdatePreset(app_id=STEAM_APP_ID)


def _satisfactory_game_port(join_port: int | None) -> int:
    return _DEFAULT_API_PORT if join_port is None else join_port


def _game_port_argument(join_port: int | None) -> str:
    return f"-Port={_satisfactory_game_port(join_port)}"


def _satisfactory_start_command(
    join_port: int | None,
    *,
    reliable_messaging_port: int = _DEFAULT_RELIABLE_MESSAGING_PORT,
) -> list[str]:
    return [
        "bash",
        "FactoryServer.sh",
        _game_port_argument(join_port),
        f"-ReliablePort={reliable_messaging_port}",
    ]


class SatisfactoryNetworkQuality(enum.IntEnum):
    LOW = 0
    MEDIUM = 1
    HIGH = 2
    ULTRA = 3


@dataclass(frozen=True, slots=True)
class SatisfactoryPlayerIdentity:
    player_name: str
    session_key: str


def _normalise_satisfactory_player_name(raw: str) -> str:
    player_name: str = raw.strip()
    if not player_name:
        raise ValueError("Satisfactory player name must not be empty.")
    return player_name


def _satisfactory_player_key(player_name: str) -> str:
    return _normalise_satisfactory_player_name(player_name).casefold()


def _satisfactory_session_key(identity_text: str) -> str:
    raw_identity: str = identity_text.strip()
    if not raw_identity:
        raise ValueError("Satisfactory player identity must not be empty.")
    if foreign_id_match := _SATISFACTORY_FOREIGN_ID_RE.search(raw_identity):
        foreign_id: str = foreign_id_match.group("foreign_id").strip()
        if foreign_id:
            return foreign_id.casefold()
    return raw_identity.casefold()


def _validated_blueprint_session_name_or_none(raw: str | None) -> str | None:
    if raw is None:
        return None
    if not raw.strip():
        return None
    try:
        return validate_blueprint_session_name(raw)
    except ValueError:
        log.warning("Ignoring invalid Satisfactory blueprint session name: %r", raw)
        return None


_FACTORY_LOG = LogPattern("FactoryGame/Saved/Logs/FactoryGame.log")
_FACTORY_BACKUPS = LogPattern("FactoryGame/Saved/Logs/FactoryGame-backup-*.log", historical=True)


def _candidate_satisfactory_logs(*, directory: Path, server_log: Path | None) -> tuple[Path, ...]:
    backups = sorted(directory.glob(_FACTORY_BACKUPS.pattern), reverse=True)
    candidates = [server_log, directory / _FACTORY_LOG.pattern, *backups[:3]]

    existing: list[Path] = []
    seen: set[Path] = set[Path]()
    for pointer in candidates:
        if pointer is None or pointer in seen or not pointer.exists():
            continue
        seen.add(pointer)
        existing.append(pointer)
    return tuple[Path, ...](existing)


def _app_version_from_satisfactory_build_match(
    match: re.Match[str],
    *,
    framework: str | None = None,
    loader: str | None = None,
    current: AppVersion | None = None,
) -> AppVersion:
    return AppVersion(
        main=match.group("version").strip(),
        build=int(match.group("build")),
        framework=framework if framework is not None else current.framework if current is not None else None,
        loader=loader if loader is not None else current.loader if current is not None else None,
    )


def detect_satisfactory_version(*, directory: Path, server_log: Path | None) -> AppVersion | None:
    game_version: str | None = None
    game_build: int | None = None
    for pointer in _candidate_satisfactory_logs(directory=directory, server_log=server_log):
        try:
            for line in pointer.read_text(config.STR_ENCODE, errors="ignore").splitlines():
                if match := _SATISFACTORY_BUILD_RE.search(line):
                    game_version = match.group("version").strip()
                    game_build = int(match.group("build"))
                    break
        except OSError as xcp:
            log.warning("Failed to inspect Satisfactory log %s: %s", pointer, xcp)
        if game_version is not None:
            break
    if game_version is None:
        return None

    for relative_pointer in _SML_UPLUGIN_FILES:
        pointer: Path = directory / relative_pointer
        if not pointer.exists():
            continue
        try:
            payload = decode_json(pointer.read_text(config.STR_ENCODE))
        except (OSError, json.JSONDecodeError) as xcp:
            log.warning("Failed to inspect SML plugin manifest %s: %s", pointer, xcp)
            continue
        if not isinstance(payload, dict):
            raise ValueError(f"SML plugin manifest must be a JSON object: {pointer}")
        framework_raw: object | None = payload.get("VersionName") or payload.get("SemVersion")
        framework: str | None = str(framework_raw).strip() if framework_raw is not None else None
        return AppVersion(main=game_version, build=game_build, framework=framework or None, loader="sml")

    return AppVersion(main=game_version, build=game_build)


def _normalise_api_address(raw: str) -> str:
    normalised_address: str = raw.strip().rstrip("/")
    if normalised_address.startswith("https://"):
        normalised_address = normalised_address.removeprefix("https://")
    elif normalised_address.startswith("http://"):
        normalised_address = normalised_address.removeprefix("http://")

    if normalised_address.startswith("["):
        has_port: bool = "]:" in normalised_address
    else:
        has_port = normalised_address.count(":") == 1

    if not has_port:
        normalised_address = f"{normalised_address}:{_DEFAULT_API_PORT}"
    return normalised_address


def _parse_api_endpoint(address: str) -> tuple[str, int]:
    split: SplitResult = urlsplit(f"https://{_normalise_api_address(address)}")
    host: str | None = split.hostname
    try:
        port: int | None = split.port
    except ValueError as xcp:
        raise ValueError("address must include a valid numeric port") from xcp
    if host is None or port is None:
        raise ValueError("address must include a host and port")
    return (host, port)


def _coerce_integral_value(raw: object, *, label: str) -> int:
    if raw is None:
        raise ValueError(f"{label} must not be empty")
    if isinstance(raw, bool):
        raise ValueError(f"{label} must not be boolean")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        if raw.is_integer():
            return int(raw)
        raise ValueError(f"{label} must be an integer value")

    text: str = str(raw).strip()
    if not text:
        raise ValueError(f"{label} must not be empty")
    try:
        numeric: float = float(text)
    except ValueError as xcp:
        raise ValueError(f"{label} must be numeric") from xcp
    if not numeric.is_integer():
        raise ValueError(f"{label} must be an integer value")
    return int(numeric)


def _string_object_mapping(value: object, *, label: str) -> dict[str, object]:
    if not is_mapping(value):
        raise ValueError(f"{label} must be a mapping")
    result: dict[str, object] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise ValueError(f"{label} keys must be strings")
        result[key] = item
    return result


def _is_non_empty_text(value: str) -> bool:
    return bool(value.strip())


def _satisfactory_api_response_text(payload: object) -> str | None:
    if payload is None:
        return None
    if isinstance(payload, str):
        stripped_payload: str = payload.strip()
        return stripped_payload or None
    if is_mapping(payload):
        return json.dumps(dict(payload), ensure_ascii=True, sort_keys=True)
    if isinstance(payload, (list, tuple)):
        return json.dumps(payload, ensure_ascii=True)
    return str(payload)


class Satisfactory_Config(App_Config):
    api_host: str | None = "127.0.0.1"
    api_token: str | None = None
    admin_password: str
    verify_ssl_chain_path: Path | None = None
    reliable_messaging_port: int = _DEFAULT_RELIABLE_MESSAGING_PORT

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_address(cls, raw: object) -> object:
        if not is_dict(raw):
            return raw
        payload = _string_object_mapping(raw, label="Satisfactory config")
        address: object | None = payload.get("address")
        if address is None:
            return payload
        if "api_host" in payload or "api_port" in payload:
            return payload
        if not isinstance(address, str):
            raise TypeError("address must be a string")
        host, port = _parse_api_endpoint(address)
        payload["api_host"] = host
        payload["api_port"] = port
        return payload

    @field_validator("api_token", mode="before")
    def blank_string_to_none(cls, raw: object) -> str | None:
        if raw is None:
            return None
        text = str(raw).strip()
        return text or None

    @field_validator("admin_password", mode="before")
    def validate_admin_password(cls, raw: object) -> str:
        if raw is None:
            raise ValueError("admin_password must not be empty")
        text: str = str(raw).strip()
        if not text:
            raise ValueError("admin_password must not be empty")
        return text

    @field_validator("reliable_messaging_port", mode="before")
    @classmethod
    def validate_reliable_messaging_port(cls, raw: object) -> int:
        port = normalise_optional_port(raw)
        if port is None:
            raise ValueError("reliable_messaging_port must not be empty")
        return port

    @field_validator("verify_ssl_chain_path", mode="before")
    def resolve_verify_ssl_chain_path(cls, raw: str | Path | None, info: ValidationInfo) -> Path | None:
        return resolve_config_field_path(raw, info)


class SatisfactoryServerState(BaseModel):
    active_session_name: str | None = Field(
        default=None,
        validation_alias=AliasChoices("activeSessionName", "ActiveSessionName"),
    )
    auto_load_session_name: str | None = Field(
        default=None,
        validation_alias=AliasChoices("autoLoadSessionName", "AutoLoadSessionName"),
    )
    num_connected_players: int | None = Field(
        default=None,
        validation_alias=AliasChoices("numConnectedPlayers", "NumConnectedPlayers"),
    )
    player_limit: int | None = Field(
        default=None,
        validation_alias=AliasChoices("playerLimit", "PlayerLimit"),
    )
    tech_tier: int | None = Field(
        default=None,
        validation_alias=AliasChoices("techTier", "TechTier"),
    )
    active_schematic: str | None = Field(
        default=None,
        validation_alias=AliasChoices("activeSchematic", "ActiveSchematic"),
    )
    is_game_running: bool | None = Field(
        default=None,
        validation_alias=AliasChoices("isGameRunning", "IsGameRunning"),
    )
    total_game_duration: int | None = Field(
        default=None,
        validation_alias=AliasChoices("totalGameDuration", "TotalGameDuration"),
    )
    average_tick_rate: float | None = Field(
        default=None,
        validation_alias=AliasChoices("averageTickRate", "AverageTickRate"),
    )

    model_config = ConfigDict(extra="ignore", populate_by_name=True, str_strip_whitespace=True)

    @field_validator("tech_tier", mode="before")
    def normalise_tech_tier(cls, raw: object) -> int | None:
        if raw is None:
            return None
        value: int = _coerce_integral_value(raw, label="tech tier")
        if value < 0:
            raise ValueError("tech tier must not be negative")
        return value

    @field_validator("total_game_duration", mode="before")
    def normalise_total_game_duration(cls, raw: object) -> int | None:
        if raw is None:
            return None
        value: int = _coerce_integral_value(raw, label="total game duration")
        if value < 0:
            raise ValueError("total game duration must not be negative")
        return value

    @classmethod
    def from_api_payload(cls, payload: Mapping[str, object]) -> Self:
        state_payload: object | None = payload.get("serverGameState")
        if state_payload is None:
            state_payload = payload.get("ServerGameState")
        return cls.model_validate(_string_object_mapping(state_payload, label="server game state payload"))


def _current_server_options(payload: Mapping[str, object]) -> dict[str, object] | None:
    options = payload.get("serverOptions")
    if options is None:
        options = payload.get("ServerOptions")
    return None if options is None else _string_object_mapping(options, label="server options payload")


class SatisfactoryServerOptionsSnapshot(BaseModel):
    auto_pause: bool | None = Field(default=None, validation_alias=AliasChoices("FG.DSAutoPause", "DSAutoPause"))
    auto_save_on_disconnect: bool | None = Field(
        default=None,
        validation_alias=AliasChoices("FG.DSAutoSaveOnDisconnect", "DSAutoSaveOnDisconnect"),
    )
    autosave_interval_seconds: int | None = Field(
        default=None,
        validation_alias=AliasChoices("FG.AutosaveInterval", "AutosaveInterval"),
    )
    send_gameplay_data: bool | None = Field(
        default=None,
        validation_alias=AliasChoices("FG.SendGameplayData", "SendGameplayData"),
    )
    network_quality: SatisfactoryNetworkQuality | None = Field(
        default=None,
        validation_alias=AliasChoices("FG.NetworkQuality", "NetworkQuality"),
    )

    model_config = ConfigDict(extra="ignore", populate_by_name=True, str_strip_whitespace=True)

    @field_validator("autosave_interval_seconds", mode="before")
    def normalise_autosave_interval_seconds(cls, raw: object) -> int | None:
        if raw is None:
            return None
        value: int = _coerce_integral_value(raw, label="autosave interval")
        if value < 0:
            raise ValueError("autosave interval must not be negative")
        return value

    @field_validator("network_quality", mode="before")
    def normalise_network_quality(cls, raw: object) -> SatisfactoryNetworkQuality | None:
        if raw is None:
            return None
        quality: int = _coerce_integral_value(raw, label="network quality")
        return SatisfactoryNetworkQuality(quality)

    @classmethod
    def from_api_payload(cls, payload: Mapping[str, object]) -> Self:
        effective_options = _current_server_options(payload) or {}
        pending_options = payload.get("pendingServerOptions")
        if pending_options is None:
            pending_options = payload.get("PendingServerOptions")
        if pending_options is not None:
            effective_options.update(_string_object_mapping(pending_options, label="pending server options payload"))
        return cls.model_validate(effective_options)

    def to_sdk_server_options(self) -> ServerOptions:
        return ServerOptions(
            DSAutoPause=self.auto_pause,
            DSAutoSaveOnDisconnect=self.auto_save_on_disconnect,
            AutosaveInterval=(
                None if self.autosave_interval_seconds is None else float(self.autosave_interval_seconds)
            ),
            SendGameplayData=self.send_gameplay_data,
            NetworkQuality=None if self.network_quality is None else self.network_quality.value,
        )


def _rule_key(name: str) -> str:
    group = "PlayerRules" if name in {"NoBuildCost", "GodMode", "FlightMode"} else "GameRules"
    return f"FG.{group}.{name}"


def _rule_aliases(name: str) -> AliasChoices:
    return AliasChoices(_rule_key(name), f"FG.{name}", name)


class SatisfactoryAdvancedGameSettingsSnapshot(BaseModel):
    # Detect the API format from each live response, never from a cached game version.
    uses_rule_keys: bool = Field(default=False, exclude=True)
    creative_mode_enabled: bool | None = Field(
        default=None,
        validation_alias=AliasChoices("creativeModeEnabled", "CreativeModeEnabled"),
    )
    no_power: bool | None = Field(default=None, validation_alias=_rule_aliases("NoPower"))
    disable_arachnid_creatures: bool | None = Field(default=None, validation_alias=_rule_aliases("DisableArachnidCreatures"))
    no_unlock_cost: bool | None = Field(default=None, validation_alias=_rule_aliases("NoUnlockCost"))
    set_game_phase: int | None = Field(default=None, validation_alias=_rule_aliases("SetGamePhase"))
    give_all_tiers: bool | None = Field(default=None, validation_alias=_rule_aliases("GiveAllTiers"))
    unlock_all_research_schematics: bool | None = Field(
        default=None, validation_alias=_rule_aliases("UnlockAllResearchSchematics"),
    )
    unlock_instant_alt_recipes: bool | None = Field(default=None, validation_alias=_rule_aliases("UnlockInstantAltRecipes"))
    unlock_all_resource_sink_schematics: bool | None = Field(
        default=None, validation_alias=_rule_aliases("UnlockAllResourceSinkSchematics"),
    )
    give_items: str | None = Field(default=None, validation_alias=_rule_aliases("GiveItems"))
    no_build_cost: bool | None = Field(default=None, validation_alias=_rule_aliases("NoBuildCost"))
    god_mode: bool | None = Field(default=None, validation_alias=_rule_aliases("GodMode"))
    flight_mode: bool | None = Field(default=None, validation_alias=_rule_aliases("FlightMode"))

    model_config = ConfigDict(extra="ignore", populate_by_name=True, str_strip_whitespace=True)

    @field_validator("set_game_phase", mode="before")
    def normalise_set_game_phase(cls, raw: object) -> int | None:
        if raw is None:
            return None
        value: int = _coerce_integral_value(raw, label="advanced game phase")
        if value < 0:
            raise ValueError("advanced game phase must not be negative")
        return value

    @field_validator("give_items", mode="before")
    def normalise_give_items(cls, raw: object) -> str | None:
        if raw is None:
            return None
        text: str = str(raw).strip()
        return text or None

    @classmethod
    def from_api_payload(cls, payload: Mapping[str, object]) -> Self:
        options: dict[str, object] = {}
        for key in ("advancedGameSettings", "AdvancedGameSettings", "appliedAdvancedGameSettings", "AppliedAdvancedGameSettings"):
            if payload.get(key) is not None:
                options = _string_object_mapping(payload[key], label="advanced game settings payload")
                break
        options["uses_rule_keys"] = any(key.startswith(("FG.GameRules.", "FG.PlayerRules.")) for key in options)
        options["creativeModeEnabled"] = payload.get("creativeModeEnabled", payload.get("CreativeModeEnabled"))
        return cls.model_validate(options)

    def rules(self) -> dict[str, bool | int | str]:
        """Only game and player rules are writable. Creative Mode comes from the save."""
        return self.model_dump(exclude_none=True, exclude={"creative_mode_enabled"})

    def to_sdk_advanced_game_settings(self) -> AdvancedGameSettings:
        return AdvancedGameSettings(
            NoPower=self.no_power,
            DisableArachnidCreatures=self.disable_arachnid_creatures,
            NoUnlockCost=self.no_unlock_cost,
            SetGamePhase=self.set_game_phase,
            GiveAllTiers=self.give_all_tiers,
            UnlockAllResearchSchematics=self.unlock_all_research_schematics,
            UnlockInstantAltRecipes=self.unlock_instant_alt_recipes,
            UnlockAllResourceSinkSchematics=self.unlock_all_resource_sink_schematics,
            GiveItems=self.give_items,
            NoBuildCost=self.no_build_cost,
            GodMode=self.god_mode,
            FlightMode=self.flight_mode,
        )


class SatisfactorySettingsSnapshot(BaseModel):
    auto_load_session_name: str | None = None
    server_options: SatisfactoryServerOptionsSnapshot = Field(default_factory=SatisfactoryServerOptionsSnapshot)
    advanced_game_settings: SatisfactoryAdvancedGameSettingsSnapshot = Field(
        default_factory=SatisfactoryAdvancedGameSettingsSnapshot
    )
    pending_rules: tuple[str, ...] = Field(default=(), exclude_if=not_)

    model_config = ConfigDict(extra="ignore", populate_by_name=True, str_strip_whitespace=True)

    @model_validator(mode="after")
    def check_pending_rules(self) -> Self:
        if self.pending_rules and (
            self.advanced_game_settings.creative_mode_enabled is not True
            or not set(self.pending_rules).issubset(self.advanced_game_settings.rules())
        ):
            raise ValueError("Pending rules require known values and a Creative Mode save.")
        return self

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_flat_payload(cls, raw: object) -> object:
        if not is_mapping(raw):
            return raw
        payload = _string_object_mapping(raw, label="satisfactory settings snapshot")
        if "server_options" in payload or "advanced_game_settings" in payload:
            return payload

        # Each nested model recognises its own aliases and ignores unrelated flat keys.
        return {**payload, "server_options": payload, "advanced_game_settings": payload}

    @classmethod
    def from_api_payloads(
        cls,
        state: SatisfactoryServerState,
        server_options_payload: Mapping[str, object],
        advanced_game_settings_payload: Mapping[str, object],
    ) -> Self:
        return cls(
            auto_load_session_name=state.auto_load_session_name,
            server_options=SatisfactoryServerOptionsSnapshot.from_api_payload(server_options_payload),
            advanced_game_settings=SatisfactoryAdvancedGameSettingsSnapshot.from_api_payload(
                advanced_game_settings_payload
            ),
        )


class SatisfactorySaveHeader(BaseModel):
    save_name: str = Field(validation_alias=AliasChoices("saveName", "SaveName"))
    session_name: str = Field(validation_alias=AliasChoices("sessionName", "SessionName"))
    save_date_time: datetime = Field(validation_alias=AliasChoices("saveDateTime", "SaveDateTime"))

    model_config = ConfigDict(extra="ignore", populate_by_name=True, str_strip_whitespace=True)

    @field_validator("save_name", "session_name")
    def validate_required_text(cls, text: str) -> str:
        if text in {"", ".", ".."} or any(ord(char) < 32 or char in "/\\" for char in text):
            raise ValueError("Save and session names must be non-empty path segments.")
        return text

    @field_validator("save_date_time", mode="before")
    def normalise_save_date_time(cls, raw: object) -> datetime | object:
        if isinstance(raw, datetime):
            return raw

        text: str = str(raw).strip()
        if not text:
            raise ValueError("save date time must not be empty")

        match: re.Match[str] | None = _SATISFACTORY_SAVE_DATETIME_RE.fullmatch(text)
        if match is None:
            return raw

        try:
            return datetime(
                int(match.group("year")),
                int(match.group("month")),
                int(match.group("day")),
                int(match.group("hour")),
                int(match.group("minute")),
                int(match.group("second")),
                tzinfo=timezone.utc,
            )
        except ValueError as xcp:
            raise ValueError("save date time must be a valid Satisfactory timestamp") from xcp

    @field_validator("save_date_time")
    def ensure_timezone(cls, value: datetime) -> datetime:
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)

    def to_app_save_entry(self, *, ambiguous: bool = False) -> AppSaveEntry:
        relative_path = f"{self.session_name}/{self.save_name}"
        return AppSaveEntry(
            id=f"{_SATISFACTORY_SAVE_ROOT_ID}/{relative_path}",
            label=self.save_name,
            relative_path=relative_path,
            root_id=_SATISFACTORY_SAVE_ROOT_ID,
            root_label=_SATISFACTORY_SAVE_ROOT_LABEL,
            kind=AppSaveEntryKind.FILE,
            size_bytes=0,
            modified_at=self.save_date_time,
            world=self.session_name,
            unavailable_reason="This filename occurs in multiple live sessions." if ambiguous else None,
        )


class SatisfactorySessionSaveSnapshot(BaseModel):
    session_name: str = Field(validation_alias=AliasChoices("sessionName", "SessionName"))
    save_headers: tuple[SatisfactorySaveHeader, ...] = Field(
        validation_alias=AliasChoices("saveHeaders", "SaveHeaders")
    )

    model_config = ConfigDict(extra="ignore", populate_by_name=True, str_strip_whitespace=True)

    @field_validator("session_name", mode="before")
    def normalise_session_name(cls, raw: object) -> str:
        text: str = str(raw).strip()
        if not text:
            raise ValueError("session name must not be empty")
        return text

    @field_validator("save_headers", mode="before")
    def normalise_save_headers(
        cls, raw: object
    ) -> tuple[Mapping[str, object] | SatisfactorySaveHeader, ...]:
        if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
            raise TypeError("save headers payload must be a sequence")
        headers: list[Mapping[str, object] | SatisfactorySaveHeader] = []
        for item in raw:
            if isinstance(item, SatisfactorySaveHeader):
                headers.append(item)
                continue
            if not is_mapping(item):
                raise TypeError("save header payload must be a mapping")
            headers.append(_string_object_mapping(item, label="save header payload"))
        return tuple(headers)


class SatisfactorySessionEnumerationSnapshot(BaseModel):
    sessions: tuple[SatisfactorySessionSaveSnapshot, ...]
    current_session_index: int | None = Field(
        default=None,
        validation_alias=AliasChoices("currentSessionIndex", "CurrentSessionIndex"),
    )

    model_config = ConfigDict(extra="ignore", populate_by_name=True, str_strip_whitespace=True)

    @field_validator("sessions", mode="before")
    def normalise_sessions(
        cls, raw: object
    ) -> tuple[Mapping[str, object] | SatisfactorySessionSaveSnapshot, ...]:
        if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
            raise TypeError("sessions payload must be a sequence")
        sessions: list[Mapping[str, object] | SatisfactorySessionSaveSnapshot] = []
        for item in raw:
            if isinstance(item, SatisfactorySessionSaveSnapshot):
                sessions.append(item)
                continue
            if not is_mapping(item):
                raise TypeError("session payload must be a mapping")
            sessions.append(_string_object_mapping(item, label="session payload"))
        return tuple(sessions)

    @field_validator("current_session_index", mode="before")
    def normalise_current_session_index(cls, raw: object) -> int | None:
        if raw is None:
            return None
        value: int = _coerce_integral_value(raw, label="current session index")
        if value < 0:
            raise ValueError("current session index must not be negative")
        return value

    @classmethod
    def from_api_payload(cls, payload: Mapping[str, object]) -> Self:
        return cls.model_validate(_string_object_mapping(payload, label="enumerate sessions payload"))

    def save_entries(self) -> tuple[AppSaveEntry, ...]:
        # The server accepts only a filename for downloads and deletes.
        names = Counter(header.save_name for session in self.sessions for header in session.save_headers)
        entries = [
            header.to_app_save_entry(ambiguous=names[header.save_name] > 1)
            for session in self.sessions for header in session.save_headers
        ]
        entries.sort(key=lambda entry: (entry.relative_path.casefold(), entry.relative_path))
        return tuple(entries)


@dataclass(frozen=True, slots=True)
class SatisfactoryBridgeConfig:
    host: str
    port: int
    token: str | None = None
    password: str | None = None
    verify_ssl_chain_path: Path | None = None


class SatisfactoryAPIClient(AsyncSatisfactoryAPI):
    async def apply_rules(self, settings: AdvancedGameSettings) -> SatisfactoryAPIResponse:
        """The SDK only writes the older AdvancedGameSettings envelope and flat keys."""
        fields = cast(Mapping[str, object], vars(settings))
        values = {_rule_key(name): str(value) for name, value in fields.items() if value is not None}
        post = cast(Callable[[str, dict[str, object]], Awaitable[object]], self._post)
        await post("ApplyAdvancedGameSettings", {"appliedAdvancedGameSettings": values})
        return SatisfactoryAPIResponse(success=True, data={})

    def use_verify_ssl_chain(self, chain_path: Path) -> None:
        ssl_context: SSLContext = ssl.create_default_context()
        ssl_context.load_verify_locations(str(chain_path))
        self.cert_path = str(chain_path)
        self._ssl_context = ssl_context

    async def upload_save_game_file(
        self,
        *,
        save_name: str,
        source_path: Path,
        load_save_game: bool = False,
        enable_advanced_game_settings: bool = False,
    ) -> SatisfactoryAPIResponse:
        url = f"https://{self.host}:{self.port}/api/v1"
        headers: dict[str, str] = {}
        if self.auth_token:
            headers["Authorization"] = f"Bearer {self.auth_token}"

        envelope = {
            "function": "UploadSaveGame",
            "data": {
                "SaveName": save_name,
                "LoadSaveGame": load_save_game,
                "EnableAdvancedGameSettings": enable_advanced_game_settings,
            },
        }
        form = aiohttp.FormData()
        form.add_field("_charset_", "utf-8")
        form.add_field("data", json.dumps(envelope), content_type="application/json")
        with source_path.open("rb") as stream:
            form.add_field(
                "saveGameFile",
                stream,
                filename=save_name,
                content_type="application/octet-stream",
            )

            async with aiohttp.ClientSession() as session:
                async with session.post(url, data=form, headers=headers, ssl=self._get_ssl()) as response:
                    if response.status == 204:
                        return SatisfactoryAPIResponse(success=True, data={})
                    body = await response.read()
                    failed = response.status not in (200, 201, 202)
                    if not failed and response.content_type != "application/json":
                        return SatisfactoryAPIResponse(success=True, data=body)
                    result = decode_json(body)
                    if not isinstance(result, dict):
                        raise ValueError("Invalid save upload response.")
                    if failed or result.get("errorCode"):
                        raise APIError(
                            error_code=str(result.get("errorCode", "upload_failed")),
                            message=str(result.get("errorMessage", "Save upload failed")),
                        )
                    data = result.get("data")
                    if data is not None and not isinstance(data, dict):
                        raise ValueError("Invalid save upload response data.")
                    return SatisfactoryAPIResponse(success=True, data=data if data is not None else {})


class _SDKResponse(Protocol):
    @property
    def data(self) -> Mapping[str, object] | bytes: ...


def _has_sdk_options(options: ServerOptions) -> bool:
    """Skip empty requests without serialising the SDK dataclass twice."""
    fields = cast(Mapping[str, object], vars(options))
    return any(value is not None for value in fields.values())


class SatisfactoryBridge:
    def __init__(self, cfg: SatisfactoryBridgeConfig) -> None:
        self._cfg: SatisfactoryBridgeConfig = cfg
        self._api: SatisfactoryAPIClient | None = None
        self._lock: Lock = asyncio.Lock()

    async def _build_api(self) -> SatisfactoryAPIClient:
        api = SatisfactoryAPIClient(host=self._cfg.host, port=self._cfg.port)
        api.auth_token = self._cfg.token
        if self._cfg.verify_ssl_chain_path is not None:
            api.use_verify_ssl_chain(self._cfg.verify_ssl_chain_path)
        if self._cfg.token is not None:
            # 1.2.6 rejects the SDK's VerifyAuthenticationToken request even for valid application tokens.
            payload = await self._server_options_payload(api)
            if _current_server_options(payload) is None:
                raise ValueError("Satisfactory token check returned no server options.")
        elif self._cfg.password is not None:
            await api.password_login(MinimumPrivilegeLevel.ADMINISTRATOR, self._cfg.password)
        return api

    async def _client(self) -> SatisfactoryAPIClient:
        async with self._lock:
            if self._api is None:
                self._api = await self._build_api()
            return self._api

    @staticmethod
    async def _call[**P](method: Callable[P, Awaitable[object]], *args: P.args, **kwargs: P.kwargs) -> object:
        response = await method(*args, **kwargs)
        if not isinstance(response, SatisfactoryAPIResponse):
            raise TypeError(f"{method.__name__} returned {type(response).__name__}, expected Response")
        if not response.success:
            raise APIError(error_code="request_failed", message="The server declined the request.")
        return cast(_SDKResponse, response).data

    async def query_server_state(self) -> SatisfactoryServerState:
        client = await self._client()
        payload = await self._call(client.query_server_state)
        return SatisfactoryServerState.from_api_payload(
            _string_object_mapping(payload, label="query_server_state payload")
        )

    async def _server_options_payload(self, client: SatisfactoryAPIClient) -> dict[str, object]:
        payload = await self._call(client.get_server_options)
        return _string_object_mapping(payload, label="get_server_options payload")

    async def read_server_options(self) -> SatisfactoryServerOptionsSnapshot:
        client = await self._client()
        return SatisfactoryServerOptionsSnapshot.from_api_payload(await self._server_options_payload(client))

    async def apply_server_options(
        self,
        settings: SatisfactoryServerOptionsSnapshot,
        *,
        auto_load_session_name: str | None = None,
    ) -> None:
        client = None
        if auto_load_session_name is not None:
            client = await self._client()
            await self._call(client.set_auto_load_session_name, auto_load_session_name)
        server_options = settings.to_sdk_server_options()
        if _has_sdk_options(server_options):
            if client is None:
                client = await self._client()
            await self._call(client.apply_server_options, server_options)

    async def read_advanced_game_settings(self) -> SatisfactoryAdvancedGameSettingsSnapshot:
        client = await self._client()
        payload = await self._call(client.get_advanced_game_settings)
        return SatisfactoryAdvancedGameSettingsSnapshot.from_api_payload(
            _string_object_mapping(payload, label="get_advanced_game_settings payload")
        )

    async def apply_advanced_game_settings(self, settings: SatisfactoryAdvancedGameSettingsSnapshot) -> None:
        desired = settings.rules()
        if not desired:
            return
        current = await self.read_advanced_game_settings()
        # Applying even one rule can permanently enable Creative Mode on a different save.
        if current.creative_mode_enabled is not True:
            log.warning("Skipping advanced settings because the server has not confirmed Creative Mode.")
            return
        changes = {key: value for key, value in desired.items() if value != getattr(current, key)}
        if changes:
            client = await self._client()
            apply = client.apply_rules if current.uses_rule_keys else client.apply_advanced_game_settings
            update = SatisfactoryAdvancedGameSettingsSnapshot.model_validate(changes)
            await self._call(apply, update.to_sdk_advanced_game_settings())

    async def read_settings(self) -> SatisfactorySettingsSnapshot:
        state: SatisfactoryServerState = await self.query_server_state()
        server_options: SatisfactoryServerOptionsSnapshot = await self.read_server_options()
        advanced_game_settings: SatisfactoryAdvancedGameSettingsSnapshot = await self.read_advanced_game_settings()
        return SatisfactorySettingsSnapshot(
            auto_load_session_name=state.auto_load_session_name,
            server_options=server_options,
            advanced_game_settings=advanced_game_settings,
        )

    async def apply_settings(self, settings: SatisfactorySettingsSnapshot) -> None:
        await self.apply_server_options(
            settings.server_options,
            auto_load_session_name=settings.auto_load_session_name,
        )
        if settings.advanced_game_settings.creative_mode_enabled is True:
            await self.apply_advanced_game_settings(settings.advanced_game_settings)

    async def enumerate_sessions(self) -> SatisfactorySessionEnumerationSnapshot:
        client = await self._client()
        payload = await self._call(client.enumerate_sessions)
        return SatisfactorySessionEnumerationSnapshot.from_api_payload(
            _string_object_mapping(payload, label="enumerate_sessions payload")
        )

    async def save_game(self, save_name: str) -> str | None:
        client = await self._client()
        payload = await self._call(client.save_game, save_name)
        return _satisfactory_api_response_text(payload)

    async def delete_save_file(self, save_name: str) -> str | None:
        client = await self._client()
        payload = await self._call(client.delete_save_file, save_name)
        return _satisfactory_api_response_text(payload)

    async def download_save_game(self, save_name: str) -> bytes:
        client = await self._client()
        payload = await self._call(client.download_save_game, save_name)
        if not isinstance(payload, bytes):
            raise TypeError(f"download_save_game returned {type(payload).__name__}, expected bytes")
        return payload

    async def upload_save_game(self, *, save_name: str, source_path: Path) -> str | None:
        client = await self._client()
        payload = await self._call(client.upload_save_game_file, save_name=save_name, source_path=source_path)
        return _satisfactory_api_response_text(payload)

    async def shutdown(self) -> str | None:
        client = await self._client()
        payload = await self._call(client.shutdown)
        return _satisfactory_api_response_text(payload)

    async def run_command(self, command: str) -> str | None:
        client = await self._client()
        payload = await self._call(client.run_command, command)
        return _satisfactory_api_response_text(payload)

    def update_password(self, password: str) -> None:
        self._cfg = SatisfactoryBridgeConfig(
            host=self._cfg.host,
            port=self._cfg.port,
            token=self._cfg.token,
            password=password,
            verify_ssl_chain_path=self._cfg.verify_ssl_chain_path,
        )


class SatisfactorySettingsBridge(Protocol):
    async def read_settings(self) -> SatisfactorySettingsSnapshot: ...

    async def apply_settings(self, settings: SatisfactorySettingsSnapshot) -> None: ...


class SatisfactorySettingGroup(Setting_Group):
    SERVER = "Server"
    SESSION_SAVES = "Session & Saves"
    GAME_RULES = "Game Rules"
    PROGRESSION = PROGRESSION_GROUP_LABEL


SettingValueT = TypeVar("SettingValueT")


def _advanced_game_toggle(group: SatisfactorySettingGroup, key: str, label: str, desc: str) -> Setting[bool]:
    return Setting(
        BoolSettingSpec(), label, key, [], default=False, group=group, desc=desc, power_level=Power_Level.sudo,
    )


class SatisfactorySettings(App_Settings):
    """Caches desired Satisfactory API settings locally and applies them when the server is reachable."""

    # Saving schedules a live API update on the current loop.
    mutations_require_event_loop = True
    default_hints = SettingHints(applies=ApplyTiming.IMMEDIATE)

    def __init__(
        self,
        pointer: Path,
        bridge: SatisfactorySettingsBridge,
        is_running: Callable[[], bool],
        cfg: Satisfactory_Config,
        instances_path: Path,
        *,
        version_getter: Callable[[], AppVersion | None] | None = None,
    ) -> None:
        self._bridge: SatisfactorySettingsBridge = bridge
        self._is_running: Callable[[], bool] = is_running
        self._cfg: Satisfactory_Config = cfg
        self._instances_path: Path = instances_path
        self._apply_task: asyncio.Task[None] | None = None
        self._apply_requested = False
        self._cached: SatisfactorySettingsSnapshot

        self._auto_load_session_name: Setting[str] = Setting[str](
            StringSettingSpec(allow_blank=True, hints=RESTART_HINTS),
            "Auto Load Session",
            "auto_load_session_name",
            [],
            default="",
            group=SatisfactorySettingGroup.SESSION_SAVES,
            desc="Session name that should load automatically when the server starts.",
            power_level=Power_Level.sudo,
        )
        self._auto_pause: Setting[bool] = Setting[bool](
            BoolSettingSpec(),
            "Auto Pause",
            "FG.DSAutoPause",
            [],
            default=False,
            group=SatisfactorySettingGroup.SESSION_SAVES,
            desc="Pause the simulation when no players are connected.",
            power_level=Power_Level.sudo,
        )
        self._auto_save_on_disconnect: Setting[bool] = Setting[bool](
            BoolSettingSpec(),
            "Auto Save On Disconnect",
            "FG.DSAutoSaveOnDisconnect",
            [],
            default=True,
            group=SatisfactorySettingGroup.SESSION_SAVES,
            desc="Save automatically when a player disconnects.",
            power_level=Power_Level.sudo,
        )
        self._autosave_interval_seconds: Setting[int] = Setting[int](
            IntSettingSpec.with_slider(
                tuple(minutes * 60 for minutes in (1, 2, 5, 10, 15, 30, 60, 120)),
                input_unit="seconds", hints=ZERO_DISABLED.model_copy(update={"editor": "duration"}),
            ),
            "Autosave Interval (s)",
            "FG.AutosaveInterval",
            [],
            default=300,
            group=SatisfactorySettingGroup.SESSION_SAVES,
            desc="Seconds between automatic saves.",
        )
        self._send_gameplay_data: Setting[bool] = Setting[bool](
            BoolSettingSpec(),
            "Send Gameplay Data",
            "FG.SendGameplayData",
            [],
            default=True,
            group=SatisfactorySettingGroup.SERVER,
            desc="Allow gameplay telemetry to be sent.",
            power_level=Power_Level.sudo,
        )
        self._network_quality: Setting[int] = Setting[int](
            IntSettingSpec(
                _NETWORK_QUALITY_CHOICE_SPEC,
                raw_validator=lambda raw: raw in _NETWORK_QUALITY_VALUES,
            ),
            "Network Quality",
            "FG.NetworkQuality",
            [],
            default=SatisfactoryNetworkQuality.MEDIUM.value,
            group=SatisfactorySettingGroup.SERVER,
            desc="Higher values can improve network responsiveness at the cost of server performance.",
        )
        rules = SatisfactorySettingGroup.GAME_RULES
        progression = SatisfactorySettingGroup.PROGRESSION
        self._advanced_game_bool_settings = {
            "no_power": _advanced_game_toggle(
                rules, "FG.NoPower", "No Power", "Disable power requirements. Server 1.2.6 may ignore switching this off.",
            ),
            "disable_arachnid_creatures": _advanced_game_toggle(
                rules, "FG.DisableArachnidCreatures", "Disable Arachnid Creatures",
                "Disable arachnid creatures for the loaded save.",
            ),
            "no_unlock_cost": _advanced_game_toggle(
                rules, "FG.NoUnlockCost", "No Unlock Cost", "Remove unlock costs for milestones and research.",
            ),
            "give_all_tiers": _advanced_game_toggle(
                progression, "FG.GiveAllTiers", "Give All Tiers", "Unlock all HUB tiers for the loaded save.",
            ),
            "unlock_all_research_schematics": _advanced_game_toggle(
                progression, "FG.UnlockAllResearchSchematics", "Unlock All Research Schematics",
                "Unlock all MAM research schematics.",
            ),
            "unlock_instant_alt_recipes": _advanced_game_toggle(
                progression, "FG.UnlockInstantAltRecipes", "Unlock Instant Alt Recipes",
                "Unlock alternate recipes immediately.",
            ),
            "unlock_all_resource_sink_schematics": _advanced_game_toggle(
                progression, "FG.UnlockAllResourceSinkSchematics", "Unlock All Resource Sink Schematics",
                "Unlock all AWESOME Shop schematics.",
            ),
            "no_build_cost": _advanced_game_toggle(
                rules, "FG.NoBuildCost", "No Build Cost", "Remove build costs for construction.",
            ),
            "god_mode": _advanced_game_toggle(rules, "FG.GodMode", "God Mode", "Prevent player damage."),
            "flight_mode": _advanced_game_toggle(rules, "FG.FlightMode", "Flight Mode", "Allow free flight for players."),
        }
        self._set_game_phase: Setting[int] = Setting[int](
            IntSettingSpec.with_slider(range(8), min_value=0),
            "Set Game Phase",
            "FG.SetGamePhase",
            [],
            default=0,
            group=progression,
            desc="Set the Project Assembly phase. Server 1.2.6 may ignore a reset to phase 0.",
            power_level=Power_Level.sudo,
        )
        self._give_items: Setting[str] = Setting[str](
            StringSettingSpec(allow_blank=True),
            "Give Items",
            "FG.GiveItems",
            [],
            default="",
            group=progression,
            desc="Item grant payload forwarded to Satisfactory advanced game settings.",
            power_level=Power_Level.sudo,
        )
        self._admin_password: Setting[str] = Setting[str](
            StringSettingSpec(privacy=Privacy.secret(Power_Level.sudo)),
            "Admin Password",
            "admin_password",
            [],
            default="",
            group=SatisfactorySettingGroup.SERVER,
            desc="Local API login password stored in the instance config.",
            power_level=Power_Level.sudo,
        )
        super().__init__(
            pointer,
            [
                self._auto_load_session_name,
                self._auto_pause,
                self._auto_save_on_disconnect,
                self._autosave_interval_seconds,
                self._send_gameplay_data,
                self._network_quality,
                *self._advanced_game_bool_settings.values(),
                self._set_game_phase,
                self._give_items,
                self._admin_password,
            ],
            version_getter=version_getter,
        )

    def _snapshot_from_settings(self, *, pending_only: bool = False) -> SatisfactorySettingsSnapshot:
        previous = self._cached.advanced_game_settings
        rules: dict[str, bool | int | str | None] = {
            name: self._optional_setting_value(setting, bool)
            for name, setting in self._advanced_game_bool_settings.items()
        }
        rules["set_game_phase"] = self._optional_setting_value(self._set_game_phase, int)
        rules["give_items"] = self._optional_setting_value(self._give_items, str) or None
        # Old caches contain observations, including one-shot actions such as Give Items.
        # Only explicitly changed rules may be replayed when the server becomes reachable.
        pending = tuple(
            name for name, value in rules.items()
            if value is not None and (name in self._cached.pending_rules or value != getattr(previous, name))
        )
        if pending_only:
            rules = {name: rules[name] for name in pending}
        return SatisfactorySettingsSnapshot(
            auto_load_session_name=self._optional_setting_value(self._auto_load_session_name, str),
            server_options=SatisfactoryServerOptionsSnapshot(
                auto_pause=self._optional_setting_value(self._auto_pause, bool),
                auto_save_on_disconnect=self._optional_setting_value(self._auto_save_on_disconnect, bool),
                autosave_interval_seconds=self._optional_setting_value(self._autosave_interval_seconds, int),
                send_gameplay_data=self._optional_setting_value(self._send_gameplay_data, bool),
                network_quality=(
                    None
                    if (quality := self._optional_setting_value(self._network_quality, int)) is None
                    else SatisfactoryNetworkQuality(quality)
                ),
            ),
            advanced_game_settings=SatisfactoryAdvancedGameSettingsSnapshot.model_validate(
                {"creative_mode_enabled": previous.creative_mode_enabled, **rules}
            ),
            pending_rules=pending,
        )

    @staticmethod
    def _optional_setting_value(setting: Setting[SettingValueT], expected_type: type[SettingValueT]) -> SettingValueT | None:
        if isinstance(setting.value, hikari.UndefinedType):
            return None
        if expected_type is int and isinstance(setting.value, bool):
            raise TypeError(f"{setting.key} must be {expected_type.__name__}")
        if not isinstance(setting.value, expected_type):
            raise TypeError(f"{setting.key} must be {expected_type.__name__}")
        return setting.value

    @staticmethod
    def _assign_setting(setting: Setting[SettingValueT], value: SettingValueT | None) -> None:
        setting.value = hikari.UNDEFINED if value is None else value

    def _apply_snapshot(self, snapshot: SatisfactorySettingsSnapshot) -> None:
        self._assign_setting(self._auto_load_session_name, snapshot.auto_load_session_name)
        self._assign_setting(self._auto_pause, snapshot.server_options.auto_pause)
        self._assign_setting(self._auto_save_on_disconnect, snapshot.server_options.auto_save_on_disconnect)
        self._assign_setting(self._autosave_interval_seconds, snapshot.server_options.autosave_interval_seconds)
        self._assign_setting(self._send_gameplay_data, snapshot.server_options.send_gameplay_data)
        self._assign_setting(
            self._network_quality,
            None if snapshot.server_options.network_quality is None else snapshot.server_options.network_quality.value,
        )
        for field_name, setting in self._advanced_game_bool_settings.items():
            value = cast(object, getattr(snapshot.advanced_game_settings, field_name))
            if value is not None and not isinstance(value, bool):
                raise TypeError(f"Expected a boolean for {field_name}.")
            self._assign_setting(setting, value)
        self._assign_setting(self._set_game_phase, snapshot.advanced_game_settings.set_game_phase)
        self._assign_setting(self._give_items, snapshot.advanced_game_settings.give_items)
        creative = snapshot.advanced_game_settings.creative_mode_enabled
        reason = None if creative is True else (
            "Creative Mode permanently disables achievements for this save. "
            "If you enable it in-game, reload Settings to edit these rules."
        )
        for item in (*self._advanced_game_bool_settings.values(), self._set_game_phase, self._give_items):
            item.edit_block_reason = reason
        self._assign_setting(self._admin_password, self._cfg.admin_password)
        self._cached = snapshot

    def _cache_contents(self, snapshot: SatisfactorySettingsSnapshot) -> dict[Path, bytes]:
        return {self.pointer: snapshot.model_dump_json(indent=4, exclude_none=True).encode(config.STR_ENCODE)}

    def _write_snapshot(self, snapshot: SatisfactorySettingsSnapshot) -> None:
        if snapshot.model_dump() == self._cached.model_dump():
            self.check_files_current()
            return
        self._write_settings_files(self._cache_contents(snapshot))

    def _load(self) -> None:
        raw = self.pointer.read_text(config.STR_ENCODE).strip()
        if not raw:
            snapshot = SatisfactorySettingsSnapshot()
        else:
            snapshot = SatisfactorySettingsSnapshot.model_validate_json(raw)
        self._apply_snapshot(snapshot)

    def save(self) -> dict[str, object]:
        snapshot = self._snapshot_from_settings()
        contents = self._cache_contents(snapshot)
        password = self._cfg.validate_admin_password(self._optional_setting_value(self._admin_password, str))
        check = None
        if password != self._cfg.admin_password:
            check = watch_settings_files(self._instances_path)
            contents[self._instances_path] = prepare_instance_config_update(
                self._instances_path, self._cfg.instance_key, {"admin_password": password},
                expected={"admin_password": self._cfg.admin_password},
            )

        self._write_settings_files(contents, check_merged=check)
        self._cached = snapshot
        self._admin_password.value = password
        if password != self._cfg.admin_password:
            self._cfg.admin_password = password
            if isinstance(self._bridge, SatisfactoryBridge):
                self._bridge.update_password(password)
        if self._is_running():
            self._schedule_apply()
        return snapshot.model_dump(mode="json", exclude_none=True)

    def _schedule_apply(self) -> None:
        try:
            loop: AbstractEventLoop = asyncio.get_running_loop()
        except RuntimeError:
            log.debug("No running event loop; Satisfactory settings will apply on next start.")
            return
        # Cancelling an in-flight POST can repeat an item grant on the next save.
        self._apply_requested = True
        if self._apply_task is None or self._apply_task.done():
            self._apply_task = loop.create_task(self._apply_and_log())

    async def _apply_and_log(self) -> None:
        while self._apply_requested:
            self._apply_requested = False
            try:
                await self.apply_current_values()
            except Exception:
                log.exception("Failed to apply Satisfactory settings")

    async def prepare_live_reload(self) -> Callable[[], None] | None:
        if not self._is_running():
            return None
        if self._apply_task and not self._apply_task.done():
            await asyncio.wait({self._apply_task})
        if self.files_changed():
            # Reload external edits first. Never overwrite a cache we haven't read.
            return None
        try:
            snapshot = await self._read_live_settings()
        except (APIError, RuntimeError) as error:
            raise SettingsConflictError("Could not refresh settings from the Satisfactory server.") from error
        return lambda: self._store_live_snapshot(snapshot)

    async def _read_live_settings(self) -> SatisfactorySettingsSnapshot:
        return await self._call_live_bridge(
            self._bridge.read_settings,
            unavailable_detail=f"{self._cfg.friendly_name} API is unavailable.",
        )

    def _store_live_snapshot(self, snapshot: SatisfactorySettingsSnapshot) -> None:
        self._write_snapshot(snapshot)
        self._apply_snapshot(snapshot)

    async def refresh_from_server(self) -> SatisfactorySettingsSnapshot:
        loaded = self._loaded_files
        snapshot = await self._read_live_settings()

        def commit() -> None:
            # A save completed while the API was reading the previous state.
            if self._loaded_files == loaded:
                self._store_live_snapshot(snapshot)

        self._commit_live_update(commit)
        return self._cached

    async def apply_current_values(self) -> bool:
        if not self._is_running():
            return False
        loaded = self._loaded_files
        snapshot = self._snapshot_from_settings(pending_only=True)
        await self._call_live_bridge(
            lambda: self._bridge.apply_settings(snapshot),
            unavailable_detail=f"{self._cfg.friendly_name} API is unavailable.",
        )
        try:
            if self._loaded_files == loaded:
                actual = await self.refresh_from_server()
                if snapshot.pending_rules and actual.advanced_game_settings.creative_mode_enabled is True:
                    # 1.2.6 can accept the request but keep a non-default phase or boolean.
                    ignored = [
                        key for key, value in snapshot.advanced_game_settings.rules().items()
                        if key != "give_items" and value != getattr(actual.advanced_game_settings, key)
                    ]
                    if ignored:
                        log.warning("Satisfactory did not apply advanced settings: %s", ", ".join(sorted(ignored)))
        finally:
            # A failed readback or a newer save must not cause confirmed actions to be sent again.
            if snapshot.pending_rules and self._cached.pending_rules:
                self._commit_live_update(lambda: self._retire_rules(snapshot.advanced_game_settings))
        return True

    def _retire_rules(self, applied: SatisfactoryAdvancedGameSettingsSnapshot) -> None:
        sent = applied.rules()
        remaining = tuple(
            name for name in self._cached.pending_rules
            if getattr(self._cached.advanced_game_settings, name) != sent.get(name)
        )
        if remaining != self._cached.pending_rules:
            updated = self._cached.model_copy(update={"pending_rules": remaining})
            self._write_snapshot(updated)
            self._cached = updated

    async def _call_live_bridge(
        self,
        operation: Callable[[], Awaitable[SettingValueT]],
        *,
        unavailable_detail: str,
    ) -> SettingValueT:
        if not self._is_running():
            raise RuntimeError(f"{self._cfg.friendly_name} is not running.")
        try:
            return await operation()
        except (aiohttp.ClientError, OSError, TimeoutError) as xcp:
            raise RuntimeError(unavailable_detail) from xcp


def _require_satisfactory_app(app_obj: object) -> "Satisfactory":
    return app_obj if isinstance(app_obj, Satisfactory) else cast(Satisfactory, app_obj)


_SATISFACTORY_RAW_COMMAND_PARAMETER: ConsoleActionParameter[str] = ConsoleActionParameter[str](
    key="command",
    label="Command",
    value_type=str,
    validator=_is_non_empty_text,
    desc="Raw Satisfactory server command sent through the HTTPS API.",
    max_length=500,
    multiline=True,
)


async def _console_raw_command(app_obj: object, value: object | None) -> ConsoleActionResult:
    app: Satisfactory = _require_satisfactory_app(app_obj)
    command: str = cast(str, value)
    response_text: str | None = await app.run_console_command(command)
    return ConsoleActionResult(
        summary=f"{app.friendly}: API command sent.",
        text=response_text,
        source=ConsoleResponseSource.API,
    )


async def _console_save_game(app_obj: object, value: object | None) -> ConsoleActionResult:
    del value
    app: Satisfactory = _require_satisfactory_app(app_obj)
    save_name, response_text = await app.request_manual_save()
    return ConsoleActionResult(
        summary=f"{app.friendly}: save requested as `{save_name}`.",
        text=response_text,
        source=ConsoleResponseSource.API,
    )


async def _console_shutdown(app_obj: object, value: object | None) -> ConsoleActionResult:
    del value
    app: Satisfactory = _require_satisfactory_app(app_obj)
    save_name, response_text = await app.request_api_shutdown_with_save()
    summary = f"{app.friendly}: shutdown requested via API."
    if save_name is not None:
        summary = f"{app.friendly}: save requested as `{save_name}` and shutdown requested via API."
    return ConsoleActionResult(
        summary=summary,
        text=response_text,
        source=ConsoleResponseSource.API,
    )


_SATISFACTORY_CONSOLE_ACTIONS: tuple[ConsoleAction, ...] = (
    ConsoleAction(
        key="save_game",
        hints=console_hints.SAVE,
        label="Save Game",
        description="Create a timestamped save through the Satisfactory HTTPS API.",
        power_level=Power_Level.user,
        execute=_console_save_game,
    ),
    ConsoleAction(
        key="run_command",
        hints=console_hints.COMMAND,
        label="Run Command",
        description="Send a raw command through the Satisfactory HTTPS API.",
        power_level=Power_Level.sudo,
        execute=_console_raw_command,
        parameter=_SATISFACTORY_RAW_COMMAND_PARAMETER,
    ),
    ConsoleAction(
        key="shutdown",
        hints=console_hints.SHUTDOWN,
        label="Shutdown",
        description="Create a stop save, then gracefully stop the Satisfactory server through the HTTPS API.",
        power_level=Power_Level.sudo,
        execute=_console_shutdown,
    ),
)


def _normalise_active_schematic_label(raw: str | None) -> str | None:
    if raw is None:
        return None
    text: str = raw.strip().strip("\"'")
    if not text:
        return None
    text = text.rsplit("/", 1)[-1]
    if "." in text:
        text = text.rsplit(".", 1)[-1]
    schematic_id: str = text.removesuffix("_C")
    if schematic_name := _SATISFACTORY_SCHEMATIC_NAMES.get(schematic_id):
        return schematic_name
    return schematic_id.replace("_", " ").strip() or None


class Provider_SatisfactoryDay(AppActivityProvider["Satisfactory"]):
    metadata = AppActivityProviderMetadata(provider_id="day", label="Day Counter")

    async def get(self) -> str | None:
        state: SatisfactoryServerState | None = self.app._players.state
        if state is None or state.total_game_duration is None:
            return None
        return f"D{state.total_game_duration // 86400}"


class Provider_SatisfactoryStage(AppActivityProvider["Satisfactory"]):
    metadata = AppActivityProviderMetadata(provider_id="stage", label="Stage")

    async def get(self) -> str | None:
        state: SatisfactoryServerState | None = self.app._players.state
        if state is None:
            return None

        status_parts: list[str] = []
        if state.tech_tier is not None:
            status_parts.append(f"T{state.tech_tier}")
        if active_schematic := _normalise_active_schematic_label(state.active_schematic):
            status_parts.append(active_schematic)
        if not status_parts:
            return None
        return ": ".join(status_parts)


def _build_satisfactory_activity_providers(app: "Satisfactory") -> tuple[AppActivityProvider["Satisfactory"], ...]:
    return (
        Provider_SatisfactoryDay(app),
        Provider_SatisfactoryStage(app),
    )


class SatisfactoryPlayers:
    def __init__(self, app: Satisfactory) -> None:
        self.app: Satisfactory = app
        self._players_task: asyncio.Task[None] | None = None
        self._running = False
        self._state: SatisfactoryServerState | None = None
        self._poll_failed = False

    @property
    def state(self) -> SatisfactoryServerState | None:
        return self._state

    async def set_state(self, state: SatisfactoryServerState) -> None:
        self._state = state
        self.app._sync_provider_text(state)
        await self.app._prepare_blueprints()

    async def start(self) -> None:
        self._running = True
        if self._players_task and not self._players_task.done():
            return
        self._players_task = asyncio.create_task(self._poll())

    async def stop(self) -> None:
        self._running = False
        task = self._players_task
        self._players_task = None
        await self.app._cancel_background_task(cast(asyncio.Task[object] | None, task), label="player poll task")

    async def _poll(self) -> None:
        while self._running:
            try:
                state: SatisfactoryServerState = await self.app._bridge.query_server_state()
            except asyncio.CancelledError:
                raise
            except Exception as xcp:
                if not self._poll_failed:
                    log.warning(f"{self.app.friendly} player poll failed: {xcp}")
                else:
                    log.debug(f"{self.app.friendly} player poll still failing: {xcp}")
                self._poll_failed = True
            else:
                if self._poll_failed:
                    log.info(f"{self.app.friendly} player poll recovered.")
                self._poll_failed = False
                await self.set_state(state)
            await asyncio.sleep(_PLAYER_POLL_SECONDS)

    async def count(self) -> tuple[int, int] | None:
        state: SatisfactoryServerState | None = self._state
        if state is None:
            return None
        if state.num_connected_players is None or state.player_limit is None:
            return None
        return (state.num_connected_players, state.player_limit)


class SatisfactoryPlayerSessionMatcher:
    def __init__(self, app: "Satisfactory") -> None:
        self.app: Satisfactory = app
        self._pending_by_player: dict[str, deque[SatisfactoryPlayerIdentity]] = defaultdict(deque)
        self._active_by_session: dict[str, SatisfactoryPlayerIdentity] = {}

    def reset(self) -> None:
        self._pending_by_player.clear()
        self._active_by_session.clear()

    async def match(self, line: str) -> None:
        if identity := self._match_login(line):
            self._note_login(identity)
            return
        if player_name := self._match_join(line):
            self._note_join(player_name)
            return
        if session_key := self._match_leave(line):
            self._note_leave(session_key)

    @staticmethod
    def _match_login(line: str) -> SatisfactoryPlayerIdentity | None:
        if match := _SATISFACTORY_LOGIN_RE.search(line):
            return SatisfactoryPlayerIdentity(
                player_name=_normalise_satisfactory_player_name(match.group("player")),
                session_key=_satisfactory_session_key(match.group("identity")),
            )
        return None

    @staticmethod
    def _match_join(line: str) -> str | None:
        if match := _SATISFACTORY_JOIN_SUCCEEDED_RE.search(line):
            return _normalise_satisfactory_player_name(match.group("player"))
        return None

    @staticmethod
    def _match_leave(line: str) -> str | None:
        close_match: re.Match[str] | None = _SATISFACTORY_CONNECTION_CLOSE_RE.search(line)
        if close_match is None:
            close_match = _SATISFACTORY_CONNECTION_REMOVED_RE.search(line)
        if close_match is None:
            return None
        return _satisfactory_session_key(close_match.group("identity"))

    def _note_login(self, identity: SatisfactoryPlayerIdentity) -> None:
        session_key: str = identity.session_key
        if session_key in self._active_by_session:
            return
        pending_logins = self._pending_by_player[_satisfactory_player_key(identity.player_name)]
        if any(candidate.session_key == session_key for candidate in pending_logins):
            return
        pending_logins.append(identity)

    def _note_join(self, player_name: str) -> None:
        player_key: str = _satisfactory_player_key(player_name)
        pending_logins = self._pending_by_player.get(player_key)
        if not pending_logins:
            return
        identity: SatisfactoryPlayerIdentity = pending_logins.popleft()
        if not pending_logins:
            self._pending_by_player.pop(player_key, None)
        if identity.session_key in self._active_by_session:
            return
        self._active_by_session[identity.session_key] = identity
        self._emit_notice(player_name=identity.player_name, action=PlayerSessionAction.JOINED)

    def _note_leave(self, session_key: str) -> None:
        identity: SatisfactoryPlayerIdentity | None = self._active_by_session.pop(session_key, None)
        if identity is None:
            return
        self._remove_pending_session(session_key=session_key, player_name=identity.player_name)
        self._emit_notice(player_name=identity.player_name, action=PlayerSessionAction.LEFT)

    def _remove_pending_session(self, *, session_key: str, player_name: str) -> None:
        player_key: str = _satisfactory_player_key(player_name)
        pending_logins = self._pending_by_player.get(player_key)
        if not pending_logins:
            return
        remaining_logins = deque(
            candidate for candidate in pending_logins if candidate.session_key != session_key
        )
        if remaining_logins:
            self._pending_by_player[player_key] = remaining_logins
            return
        self._pending_by_player.pop(player_key, None)

    def _emit_notice(self, *, player_name: str, action: PlayerSessionAction) -> None:
        if action is PlayerSessionAction.JOINED:
            if self.app.relay_notice_player_joined_enabled is False:
                return
        elif action is PlayerSessionAction.LEFT and self.app.relay_notice_player_left_enabled is False:
            return
        notice = self.app.player_session_notice(action=action, source=RelayNoticeSource.APP_LOG)
        app_friendly: str = getattr(self.app, "friendly", self.app.name)
        DC_Relay.add(
            DC_Bound(
                self.app,
                render_notice_text(notice, author_name=player_name, app_name=app_friendly),
                player_name,
                notice=notice,
            )
        )


type _ShutdownMode = Literal["stop", "kill", "exited"]


class Satisfactory(App[Satisfactory_Config]):
    game_log_patterns = (_FACTORY_LOG, _FACTORY_BACKUPS)
    cfg_cls: type[Satisfactory_Config] = Satisfactory_Config
    uses_process_group_termination = True
    relay_notice_player_session_supported = True
    name_platforms: tuple[str, ...] = ("steam", "egs")
    preferred_name_platform: str | None = "steam"
    _prepared_sessions: tuple[str | None, ...] | None = None
    _blueprint_setup_failed = False

    def __init__(self, bot: hikari.GatewayBot, am: Activity_Manager, cfg: Satisfactory_Config):
        self.manage_embed_color = 0xF59E0B
        self.proc_name = "FactoryServer-Linux-Shipping"
        self.proc_cmd = [self.proc_name]
        self.cmd_start = _satisfactory_start_command(
            cfg.join_port,
            reliable_messaging_port=cfg.reliable_messaging_port,
        )
        self.process = None

        host: str | None = cfg.effective_api_host
        port: int | None = cfg.effective_api_port
        if host is None or port is None:
            raise ValueError("Satisfactory requires an API host and port.")
        bridge_cfg: SatisfactoryBridgeConfig = SatisfactoryBridgeConfig(
            host=host,
            port=port,
            token=cfg.api_token,
            password=cfg.admin_password,
            verify_ssl_chain_path=cfg.verify_ssl_chain_path,
        )
        self._bridge: SatisfactoryBridge = SatisfactoryBridge(bridge_cfg)

        settings_cache = config.DIR_LOG / cfg.name / "satisfactory-settings.json"
        settings_cache.parent.mkdir(parents=True, exist_ok=True)
        if not settings_cache.exists():
            settings_cache.write_text("{}", config.STR_ENCODE)
        super().__init__(bot, am, cfg)
        if cfg.steam_update is not None:
            self.updater = SteamCmd_Update_Manager(self)
        self.blueprints = BlueprintStorage(BLUEPRINT_ROOT, logs=config.DIR_LOG)
        self._settings: SatisfactorySettings = SatisfactorySettings(
            settings_cache,
            self._bridge,
            lambda: self._running,
            cfg,
            self.file_instances,
            version_getter=lambda: cfg.version,
        )
        self.settings = self._settings_manager(self._settings)
        self.act_err_threshold = 50
        self.apply_version(
            detect_satisfactory_version(directory=cfg.directory, server_log=cfg.server_log_file),
            persist=False,
        )

        self._process_lock = asyncio.Lock()
        self._tail: Tailer | None = None
        self._tail_matchers: set[Callable[[str], Awaitable[None]]] = set()
        self._tail_matchers.add(self._match_version)
        self._player_session_matcher: SatisfactoryPlayerSessionMatcher = SatisfactoryPlayerSessionMatcher(self)
        self._tail_matchers.add(self._player_session_matcher.match)
        self._players: SatisfactoryPlayers = SatisfactoryPlayers(self)
        self._runtime_api_task: asyncio.Task[None] | None = None
        self._api_claim_pending = False
        self.set_activity_providers(_build_satisfactory_activity_providers(self))

    def detect_installed_version(self) -> AppVersion | None:
        return detect_satisfactory_version(directory=self.cfg.directory, server_log=self.cfg.server_log_file)

    def _matches_leftover_process(
        self,
        *,
        command_line: tuple[str, ...],
        expected_command_parts: tuple[str, ...],
        process_cwd: str | None,
    ) -> bool:
        """Match this installation and the exact game port, even when servers share binaries."""
        if process_cwd is None or _game_port_argument(self.cfg.join_port).casefold() not in command_line:
            return False
        if not super()._matches_leftover_process(
            command_line=command_line, expected_command_parts=expected_command_parts, process_cwd=process_cwd,
        ):
            return False
        try:
            return Path(process_cwd).resolve().is_relative_to(self.directory.resolve())
        except OSError:
            return False

    @property
    def listening_port_claims(self) -> tuple[AppPortClaim, ...]:
        port = _satisfactory_game_port(self.cfg.join_port)
        return (
            *tcp_udp_port_claims(port=port, purpose="game server and HTTPS API"),
            AppPortClaim(
                protocol=NetworkProtocol.TCP,
                port=self.cfg.reliable_messaging_port,
                purpose="reliable messaging",
            ),
        )

    @property
    def console_actions(self) -> tuple[ConsoleAction, ...]:
        return self.available_console_actions(_SATISFACTORY_CONSOLE_ACTIONS)

    @property
    def save_file_roots(self) -> tuple[AppSaveRoot, ...]:
        return (
            AppSaveRoot(
                id=_SATISFACTORY_SAVE_ROOT_ID,
                label=_SATISFACTORY_SAVE_ROOT_LABEL,
                path=_SATISFACTORY_SERVER_SAVE_ROOT,
                mode=AppSaveRootMode.CHILDREN,
                recursive=True,
                suffixes=frozenset({".sav"}),
                include_files=True,
                include_directories=False,
            ),
        )

    save_policy = SavePolicy(format=SaveFormat.LIVE, extensions=(".sav",))

    @property
    def supports_blueprints(self) -> bool:
        return True

    async def run_console_command(self, command: str) -> str | None:
        return await self._call_live_api(
            lambda: self._bridge.run_command(command),
            unavailable_detail=f"{self.friendly} API is unavailable.",
        )

    async def request_manual_save(self) -> tuple[str, str | None]:
        self._require_live_runtime_api()
        save_name: str | None = self._build_session_save_name(reason="manual")
        if save_name is None:
            raise RuntimeError(f"{self.friendly} does not have an active game session to save.")
        response_text = await self._call_live_api(
            lambda: self._bridge.save_game(save_name),
            unavailable_detail=f"{self.friendly} API is unavailable.",
        )
        return (save_name, response_text)

    async def request_api_shutdown(self) -> str | None:
        return await self._call_live_api(
            self._bridge.shutdown,
            unavailable_detail=f"{self.friendly} API is unavailable.",
        )

    async def request_api_shutdown_with_save(self) -> tuple[str | None, str | None]:
        self._require_live_runtime_api()
        process = self.process
        save_name = self._build_stop_save_name()
        if save_name is not None:
            await self._call_live_api(
                lambda: self._bridge.save_game(save_name),
                unavailable_detail=f"{self.friendly} API is unavailable.",
            )
            if self.process is not process:
                raise RuntimeError(f"{self.friendly} process changed during save.")
        return save_name, await self.request_api_shutdown()

    async def list_save_files_async(self) -> tuple[AppSaveEntry, ...]:
        if not self.check_running():
            return ()
        return (await self._enumerate_live_save_sessions()).save_entries()

    async def _save_api[T](self, operation: Callable[[], Awaitable[T]]) -> T:
        self._require_live_runtime_api()
        try:
            return await operation()
        except (APIError, aiohttp.ClientError, OSError, TypeError, ValueError) as error:
            raise SaveApiUnavailable(f"{self.friendly} save API is unavailable.") from error

    async def download_save_content(self, file_id: str) -> tuple[str, bytes] | None:
        self._require_live_runtime_api()
        save = next((item for item in await self.list_save_files_async() if item.id == file_id), None)
        if save is None:
            raise FileNotFoundError("Unknown save file.")
        if save.unavailable_reason:
            raise RuntimeError(save.unavailable_reason)
        content = await self._save_api(lambda: self._bridge.download_save_game(save.label))
        if not content:
            raise SaveApiUnavailable("The server returned an empty save.")
        return save.label, content

    async def upload_live_save(self, source: Path) -> None:
        # An accepted upload can take time to appear in the next session enumeration.
        await self._save_api(lambda: self._bridge.upload_save_game(save_name=source.name, source_path=source))

    async def delete_reviewed_save_async(self, save: AppSaveEntry) -> None:
        if save.unavailable_reason:
            raise RuntimeError(save.unavailable_reason)
        await self._save_api(lambda: self._bridge.delete_save_file(save.label))

    @property
    def default_blueprint_session_name(self) -> str | None:
        return SHARED_SESSION

    def _require_live_runtime_api(self) -> None:
        if not self.check_running():
            raise RuntimeError(f"{self.friendly} is not running.")

    async def _enumerate_live_save_sessions(self) -> SatisfactorySessionEnumerationSnapshot:
        return await self._save_api(self._bridge.enumerate_sessions)

    async def _call_live_api(
        self,
        operation: Callable[[], Awaitable[SettingValueT]],
        *,
        unavailable_detail: str,
    ) -> SettingValueT:
        self._require_live_runtime_api()
        try:
            return await operation()
        except (APIError, aiohttp.ClientError, OSError, TimeoutError) as xcp:
            raise RuntimeError(unavailable_detail) from xcp

    async def post_init(self) -> None:
        await super().post_init()
        await self._prepare_blueprints()

    async def _prepare_blueprints(self) -> None:
        state = self._players.state
        setting = self._settings.get_setting("auto_load_session_name")
        sessions = (
            state.active_session_name if state else None,
            state.auto_load_session_name if state else None,
            setting.value if setting is not None and isinstance(setting.value, str) else None,
        )
        if sessions == self._prepared_sessions:
            return
        names = tuple(name for raw in sessions if (name := _validated_blueprint_session_name_or_none(raw)))
        try:
            self._prepared_sessions = None
            await run_blocking_owned(self.blueprints.prepare, names)
        except (OSError, ValueError, RuntimeError):
            if not self._blueprint_setup_failed:
                log.exception("Blueprint storage unavailable for %s", self.name)
            self._blueprint_setup_failed = True
        else:
            self._prepared_sessions = sessions
            self._blueprint_setup_failed = False

    def list_blueprint_files(self) -> tuple[AppBlueprintEntry, ...]:
        return self.blueprints.catalogue()

    def upload_blueprint_file(
        self, *, session_name: str, upload_name: str, source_path: Path, actor_user_id: int,
        config_upload_name: str | None = None, config_source_path: Path | None = None,
    ) -> AppBlueprintEntry:
        return self.blueprints.upload(
            BlueprintUploadPair(upload_name, config_upload_name), source_path, config_source_path,
            actor_user_id=actor_user_id, session_name=session_name,
        )

    def delete_blueprint_file(
        self, *, file_id: str, actor_user_id: int, actor_is_sudo: bool, revision: str | None = None,
    ) -> AppBlueprintEntry:
        return self.blueprints.delete(
            file_id, actor_user_id=actor_user_id, actor_is_sudo=actor_is_sudo, revision=revision,
        )

    async def _warm_bridge(self) -> None:
        for attempt in range(_API_READY_RETRIES):
            try:
                state: SatisfactoryServerState = await self._bridge.query_server_state()
            except Exception as xcp:
                if attempt == _API_READY_RETRIES - 1:
                    raise TimeoutError(f"{self.friendly} API did not become ready after startup.") from xcp
                await asyncio.sleep(_API_READY_SLEEP_SECONDS)
            else:
                await self._players.set_state(state)
                return

    async def _activate_runtime_api(self) -> None:
        try:
            await self._settings.apply_current_values()
        except Exception as xcp:
            log.warning(f"{self.friendly} pending settings were not applied: {xcp}")
        await self._players.start()
        self.register_enabled_activity_providers()

    async def _wait_for_runtime_api(self) -> None:
        while self._running and self.check_running():
            try:
                await self._warm_bridge()
                await self._activate_runtime_api()
            except asyncio.CancelledError:
                raise
            except Exception as xcp:
                if self._api_claim_pending:
                    log.debug("%s API is still unavailable: %s", self.friendly, xcp)
                else:
                    log.info(
                        "%s API is unavailable. For a new server, claim it in the game client using the configured "
                        "admin password; Yukibot will begin managing it automatically afterwards.",
                        self.friendly,
                    )
                    self._api_claim_pending = True
                await asyncio.sleep(_API_RETRY_AFTER_UNAVAILABLE_SECONDS)
            else:
                self._api_claim_pending = False
                return

    async def _cancel_runtime_api_task(self) -> None:
        task = getattr(self, "_runtime_api_task", None)
        self._runtime_api_task = None
        await self._cancel_background_task(cast(asyncio.Task[object] | None, task), label="API readiness task")

    def _sync_provider_text(self, state: SatisfactoryServerState) -> None:
        alt_text: str | None = state.active_session_name or state.auto_load_session_name
        if alt_text:
            self.cfg.provider_alt_text = alt_text

    async def _match_version(self, line: str) -> None:
        if match := _SATISFACTORY_BUILD_RE.search(line):
            current_version = self.cfg.version
            self.apply_version(
                _app_version_from_satisfactory_build_match(match, current=current_version),
                persist=True,
            )

    async def start(self) -> bool:
        log.info(f"{__name__}.start")
        async with self._process_lock:
            await self._cancel_runtime_api_task()
            self._player_session_matcher.reset()
            await self._std_launch()
            if not self.check_running():
                raise RuntimeError(f"{self.friendly} exited during launch.")
            try:
                await self._start_tailer()
            except (Exception, asyncio.CancelledError):
                await self._finish_shutdown("kill" if self.check_running() else "exited")
                raise
            self._running = True
            self._api_claim_pending = False
            self._runtime_api_task = asyncio.create_task(
                self._wait_for_runtime_api(),
                name=f"{self.name}-api-ready",
            )
            return True

    async def _start_tailer(self) -> None:
        if self.server_log and self.server_log.exists():
            File_Utils.link(self.server_log, self.file_stdout.with_name(self.server_log.name))

        if self.process and self.process.stdout:
            self._tail = Tailer(self.check_running, self.process.stdout, self.file_stdout)
        elif self.server_log:
            self._tail = Tailer(self.check_running, self.server_log, self.file_stdout)
        else:
            raise SystemError("No log source available for Satisfactory tailing")
        await self._tail.start(self._tail_matchers, wait_for_app=False)

    async def _wait_for_exit(self, timeout_seconds: float) -> None:
        process = self.process
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_seconds
        while self.process is process and self.check_running() and loop.time() < deadline:
            await asyncio.sleep(0.5)

    def _build_session_save_name(self, *, reason: str) -> str | None:
        state: SatisfactoryServerState | None = self._players.state
        if state is None or not state.is_game_running or not state.active_session_name:
            return None
        safe_session = re.sub(r"[^A-Za-z0-9._-]+", "-", state.active_session_name).strip("-")
        safe_session = safe_session or "satisfactory"
        timestamp: str = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        return f"{safe_session}-{reason}-{timestamp}"

    def _build_stop_save_name(self) -> str | None:
        return self._build_session_save_name(reason="stop")

    async def _graceful_shutdown(self) -> bool:
        process = self.process
        try:
            await self.request_api_shutdown_with_save()
            return self.process is process
        except Exception as xcp:
            if process is None or self.process is not process or process.poll() is not None:
                return False
            log.warning("%s API shutdown failed, falling back to SIGINT: %s", self.friendly, xcp)

        try:
            # FactoryServer.sh waits for the game and does not forward signals.
            if self.uses_process_group_termination and os.name == "posix":
                os.killpg(process.pid, signal.SIGINT)
            else:
                process.send_signal(signal.SIGINT)
        except Exception as xcp:
            log.warning(f"{self.friendly} SIGINT fallback failed: {xcp}")
            return False
        return True

    async def stop(self) -> bool:
        log.info(f"{__name__}.stop")
        await self._shutdown("stop")
        return True

    async def kill(self) -> bool:
        log.info(f"{__name__}.kill")
        await self._shutdown("kill")
        return True

    async def handle_unexpected_stop(self) -> None:
        await self._shutdown("exited")

    async def _shutdown(self, mode: _ShutdownMode) -> None:
        requested = self.process
        async with self._process_lock:
            if requested is not None and self.process is not requested:
                return
            if mode == "exited" and self.check_running():
                return
            process = self.process
            self._running = False
            await self._cancel_runtime_api_task()
            await self._players.stop()
            self.deregister_activity_providers()
            if mode != "stop":
                await self._finish_shutdown(mode)
                return

        # Allow Kill during the save and exit wait, without reaping a later launch.
        if await self._graceful_shutdown():
            await self._wait_for_exit(_STOP_WAIT_SECONDS)
        async with self._process_lock:
            if self.process is process:
                await self._finish_shutdown(mode)

    async def _finish_shutdown(self, mode: _ShutdownMode) -> None:
        tail, self._tail = self._tail, None
        try:
            if mode == "exited":
                await super().handle_unexpected_stop()
            elif mode == "kill" or self.check_running():
                await self._terminate()
            else:
                await self._drain_stderr_task()
                self.process = None
        finally:
            if tail is not None:
                await tail.stop()
            self._player_session_matcher.reset()

    async def player_count(self) -> tuple[int, int] | None:
        return await self._players.count()


APP_REGISTRATION = AppRegistration(
    app_type=Satisfactory,
    template=AppInstanceTemplate(
        label="Satisfactory",
        install_inputs=(AppInstallInput.ADMIN_PASSWORD,),
        join_port=7777,
        api_host="127.0.0.1",
        steam_update_factory=STEAM_UPDATE_PRESET.build_config,
    ),
)


# AiviA APasz
