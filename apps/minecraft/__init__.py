from __future__ import annotations

import asyncio
import enum
import json
import logging
import os
import re
import shlex
import tomllib
import zipfile
from asyncio.locks import Event
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path, PureWindowsPath
from subprocess import Popen
from typing import BinaryIO, cast
from urllib.parse import parse_qs, urlencode, urlparse, urlsplit, urlunsplit

import hikari
from pydantic import field_validator, model_validator

import identity
import config
from _async_utils import run_blocking, run_blocking_owned
from _discord import (
    App_Bound,
    DC_Bound,
    DC_Relay,
    Fileish,
    MediaProvider,
    OutboundRelayFormatter,
    RelayEmbedPayload,
    RelayOutboundFormatOptions,
    URLish,
    URLVariant,
    render_plain_reference_prefix,
)
from _file import atomic_write_bytes, has_linked_component, require_free_disk_space
from _json_data import decode_json
from _minecraft_heads import minecraft_avatar_uri
from _security import Power_Level
from apps._logs import LogPattern, LogSource
from apps._app import (
    AM_Receiver,
    AppActivityProvider,
    AppActivityProviderMetadata,
    AppPortClaim,
    AppRuntimeFaultKind,
    NetworkProtocol,
    RelayAdvancementTerms,
)
from apps._config import (
    App_Config,
    AppVersion,
    ModPageLink,
    ModType,
    known_mod_page_provider_for_url,
    normalise_app_version,
    normalise_optional_text,
)
from apps._config_files import AppConfigFileRoot, read_config_bytes
from apps._config_models import AppConfigFileKind, ConfigRootMode
from apps._config_syntax import ConfigSyntax
from apps import _console_hints as console_hints
from apps._console import ConsoleAction, ConsoleActionParameter, ConsoleActionResult, ConsoleResponseSource
from apps._installation_models import AppInstanceTemplate
from apps._install_types import DEFAULT_MINECRAFT_RCON_PORT, DEFAULT_MINECRAFT_SERVER_PORT, MinecraftLoader
from apps._mod import Mod, humanise_mod_identifier
from apps._player_access import MINECRAFT_NAME as _PLAYER_NAME_PATTERN, PlayerProfile, PlayerRole
from apps._rcon import RconClient, rcon_password
from apps._rcon_app import RconApp
from apps._registry import AppRegistration
from apps._save_files import AppSaveEntry, AppSaveRoot, AppSaveRootMode, describe_app_save_path
from apps._save_models import SaveDestination, SaveFormat, SavePolicy, WorldImport
from apps._save_transactions import commit_saves, require_save_path
from apps._save_storage import (
    PreparedSave, extract_save_member, open_save_archive, save_archive_root,
)
from apps._setting_metadata import NEW_WORLD_HINTS, ZERO_DISABLED, SettingHints
from apps._setting_models import SettingCondition
from apps._settings import (
    SERVER_ACCESS_GROUP_LABEL,
    App_Settings,
    BoolSettingSpec,
    ChoiceOption,
    ChoiceSpec,
    IntSettingSpec,
    Setting,
    Setting_Group,
    Setting_Label,
    SettingsConflictError,
    SettingsFiles,
    SettingsSnapshot,
    StringSettingSpec,
    file_reference_source,
    reference_ids,
    watch_settings_files,
)
from apps._structured_settings import SettingChange, StructuredField
from apps._tailer import Tailer
from apps._recipe_models import RecipeAddon, RecipeUnificationMode
from apps.minecraft import computercraft, loaders, recipes
from apps.minecraft.files import jar_text, managed_path, manifest_attributes
from apps.minecraft.item_icons import ItemIcons
from apps.minecraft.installation import install_releases, validate_install_request
from apps._java_properties import parse_properties, replace_properties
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

log = logging.getLogger(__name__)


CHATIMAGE_IMAGE_FORMATS = frozenset({"png", "jpg", "jpeg", "jfif", "gif", "ico", "bmp"})
_CICODE_ARGUMENT_KEYS = ("url", "name", "nsfw", "pre", "suf")

JOIN_RE = re.compile(r"\[.*?\]:\s+[<('\"]*([^>'\"\)\(\s]+)[>'\"\)\(]* joined the game", re.IGNORECASE)
LEAVE_RE = re.compile(r"\[.*?\]:\s+[<('\"]*([^>'\"\)\(\s]+)[>'\"\)\(]* left the game", re.IGNORECASE)
MINECRAFT_DEATH_CAUSE_PHRASE_OPENERS: tuple[str, ...] = (
    "accidentally walked into a Fire Jet",
    "became an ice cube",
    "bit down on a gumball",
    "bled to death",
    "could not let go of their tool",
    "couldn't breathe anymore",
    "didn't duck and cover",
    "discovered intentional game design",
    "extracted too much",
    "failed to hack a Security Station",
    "had their ears melted",
    "has become one with the smeltery",
    "impaled on a spike",
    "lost their breath",
    "met death, the destroyer of worlds",
    "self destructed",
    "stepped on something unreasonably painful",
    "stood too close to a Carminite Reactor",
    "succumbed to radiation poisoning",
    "took a fatal steam bath",
    "touched the primary circuit of a running Tesla coil",
    "was ran over by",
    "was run over by",
    "wasn't careful enough around live wiring",
    "went dancing in the acid rain",
)
MINECRAFT_DEATH_CAUSE_WORD_OPENERS: tuple[str, ...] = (
    "drowned",
    "was",
    "fell",
    "died",
    "tried",
    "blew",
    "hit",
    "walked",
    "got",
    "froze",
    "burned",
    "exploded",
    "starved",
    "suffocated",
    "struck",
    "shot",
    "slain",
)


def _compile_minecraft_death_re() -> re.Pattern[str]:
    phrase_pattern = "|".join(re.escape(opener) for opener in MINECRAFT_DEATH_CAUSE_PHRASE_OPENERS)
    word_pattern = "|".join(re.escape(opener) for opener in MINECRAFT_DEATH_CAUSE_WORD_OPENERS)
    cause_pattern = rf"(?:(?:{phrase_pattern}).*|(?:{word_pattern}).+)"
    return re.compile(rf"\[.*?\]: (?P<player>{_PLAYER_NAME_PATTERN})\s+(?P<cause>{cause_pattern})", re.IGNORECASE)


_MINECRAFT_DEATH_PLAYER_REFERENCE_SUFFIX_PATTERN = (
    r"(?=$|\s+using\b|\s+with\b|\s+\[|\s+\(|\s+while\b|\s+whilst\b|\s+trying\b|[.,!?])"
)
MINECRAFT_DEATH_PLAYER_REFERENCE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        rf"(?P<prefix>\bby\s+)(?P<player>{_PLAYER_NAME_PATTERN})"
        rf"{_MINECRAFT_DEATH_PLAYER_REFERENCE_SUFFIX_PATTERN}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?P<prefix>\b(?:while|whilst)\s+fighting\s+)(?P<player>{_PLAYER_NAME_PATTERN})"
        rf"{_MINECRAFT_DEATH_PLAYER_REFERENCE_SUFFIX_PATTERN}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?P<prefix>\btrying\s+to\s+escape\s+)(?P<player>{_PLAYER_NAME_PATTERN})"
        rf"{_MINECRAFT_DEATH_PLAYER_REFERENCE_SUFFIX_PATTERN}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?P<prefix>\btrying\s+to\s+hurt\s+)(?P<player>{_PLAYER_NAME_PATTERN})"
        rf"{_MINECRAFT_DEATH_PLAYER_REFERENCE_SUFFIX_PATTERN}",
        re.IGNORECASE,
    ),
)

DEATH_RE = _compile_minecraft_death_re()
CHAT_RE = re.compile(r"\[.*?\]: <([^>]+)>\s+(.*)")
UUID_RE = re.compile(r"UUID of player (?P<name>\w+) is (?P<uuid>[0-9a-fA-F-]{36})", re.IGNORECASE)
CICODE_RE = re.compile(r"\[\[CICode,(?P<body>.*?)\]\]", re.IGNORECASE)
ADVANCEMENT_RE = re.compile(
    r"\[.*?\]: (?P<player>\S+)\s+(?P<kind>has made the advancement|has reached the goal|has completed the challenge|has just earned the achievement)\s+\[(?P<title>[^\]]+)\]",
    re.IGNORECASE,
)
READY_RE = re.compile(r'Done \([^)]+\)! For help, type "help"', re.IGNORECASE)
PLAYER_LIST_COUNT_RE = re.compile(
    r"There are (?P<online>\d+)\s+(?:of|/)\s+(?:a max of\s+)?(?P<max>\d+)\s+players\s+online",
    re.IGNORECASE,
)
PLAYER_LIST_FALLBACK_RE = re.compile(r"(?P<online>\d+)\D+(?P<max>\d+)")
_PLAYER_NAME_RE = re.compile(_PLAYER_NAME_PATTERN)
DEFAULT_SQUAREMAP_WEBSERVER_PORT = 8080
GAMEMODE_CHOICES = ChoiceSpec(
    ChoiceOption("survival"),
    ChoiceOption("creative"),
    ChoiceOption("adventure"),
    ChoiceOption("spectator"),
)
DIFFICULTY_CHOICES = ChoiceSpec(
    ChoiceOption("peaceful", "Peaceful"),
    ChoiceOption("easy", "Easy"),
    ChoiceOption("normal", "Normal"),
    ChoiceOption("hard", "Hard"),
)
# Before 1.14, the on-disk values are the indices of these choices.
_NUMERIC_PROPERTIES = {
    "gamemode": tuple(GAMEMODE_CHOICES.raw_values()),
    "difficulty": tuple(DIFFICULTY_CHOICES.raw_values()),
}
_NAMED_PROPERTIES = AppVersion(main="1.14")
_ENFORCE_WHITELIST = AppVersion(main="1.13")
_LAST_GAMEPLAY_PROPERTIES = AppVersion(main="1.21.8")
_WHITELIST_DEFAULT_ON = AppVersion(main="26.3")
_GAME_TIME_RE = re.compile(r"(?:The )?(?:game )?time is (?P<ticks>[0-9]+)(?: tick\(s\))?", re.IGNORECASE)
_TICKS_PER_DAY = 24_000
WEATHER_CHOICES = ChoiceSpec(
    ChoiceOption("clear"),
    ChoiceOption("rain"),
    ChoiceOption("thunder"),
)
TIME_CHOICES = ChoiceSpec(
    ChoiceOption("day", "Day"),
    ChoiceOption("noon", "Noon"),
    ChoiceOption("night", "Night"),
    ChoiceOption("midnight", "Midnight"),
)
_MINECRAFT_VERSION_TEXT_RE = re.compile(r"\d+\.\d+(?:\.\d+)?(?:[-+][A-Za-z0-9_.-]+)?")
_FORGE_LOG_RUNTIME_RE = re.compile(
    r"(?P<loader>NeoForge|Forge) mod loading, version (?P<version>\S+), for MC (?P<mc>\S+)",
    re.IGNORECASE,
)
_LOADER_LOG_RUNTIME_RE = re.compile(
    r"Loading Minecraft (?P<mc>\S+) with (?P<loader>Fabric|Quilt) Loader (?P<version>\S+)",
    re.IGNORECASE,
)
_VANILLA_LOG_RUNTIME_RE = re.compile(r"Starting minecraft server version (?P<mc>\S+)", re.IGNORECASE)
_MODLAUNCHER_ARGS_RUNTIME_RE = re.compile(
    r"ModLauncher running: args \[(?P<body>.*)\]",
    re.IGNORECASE,
)
_FABRIC_SERVER_JAR_RE = re.compile(
    r"fabric-server-mc\.(?P<mc>[^-]+)-loader\.(?P<loader>[^-]+)-launcher\.(?P<launcher>.+)\.jar",
    re.IGNORECASE,
)
_MINECRAFT_SERVER_JAR_RE = re.compile(
    rf"(?:minecraft_server[.-]|server[.-])(?P<mc>{_MINECRAFT_VERSION_TEXT_RE.pattern})\.jar",
    re.IGNORECASE,
)
_MINECRAFT_MOD_VERSION_RE_PATTERNS = (
    re.compile(
        r"[-_](?P<version>v?\d+(?:\.\d+)+)(?:\+(?:mc)?\d+(?:\.\d+)+)?(?:\+(?:forge|fabric|quilt|neoforge))?$",
        re.IGNORECASE,
    ),
    re.compile(
        r"[-_](?P<version>v?\d+(?:\.\d+)+)[-_](?:forge|fabric|quilt|neoforge)$",
        re.IGNORECASE,
    ),
    re.compile(r"[-_](?P<version>v?\d+(?:\.\d+)+)$", re.IGNORECASE),
)
_MINECRAFT_MOD_COMPATIBILITY_SUFFIX_RE = re.compile(
    r"^(?P<base>.+)-(?P<version>v?\d+(?:\.\d+)+)"
    r"-(?:mc)?\d+(?:\.(?:\d+|x))+"
    r"-[a-z][a-z0-9_]*\d+(?:\.\d+)*\+?$",
    re.IGNORECASE,
)
_MINECRAFT_MOD_LOADER_TOKENS = frozenset({"forge", "fabric", "quilt", "neoforge"})
_MINECRAFT_FORGE_METADATA_PATHS = ("META-INF/neoforge.mods.toml", "META-INF/mods.toml")
_MINECRAFT_FABRIC_METADATA_PATH = "fabric.mod.json"
_MINECRAFT_QUILT_METADATA_PATH = "quilt.mod.json"
_KUBEJS_SERVER_SCRIPTS_RELATIVE_PATH = recipes.SCRIPT_PATH.parent
_KUBEJS_STARTUP_SCRIPTS_RELATIVE_PATH = Path("kubejs/startup_scripts")
_KUBEJS_CLIENT_SCRIPTS_RELATIVE_PATH = Path("kubejs/client_scripts")
_KUBEJS_YUKI_LOG_SCRIPT_NAME = "yuki_log.js"
_KUBEJS_YUKI_ITEM_REGISTRY_SCRIPT_NAME = "yuki_item_registry.js"
_KUBEJS_SCRIPT_SUFFIXES = frozenset[str]({".js"})
_KUBEJS_MANAGED_SCRIPT_NAMES = frozenset(
    {
        _KUBEJS_YUKI_LOG_SCRIPT_NAME,
        recipes.SCRIPT_PATH.name,
        _KUBEJS_YUKI_ITEM_REGISTRY_SCRIPT_NAME,
    }
)


@dataclass(frozen=True, slots=True)
class _KubeJsScriptConfigRoot:
    id: str
    label: str
    relative_path: Path
    write_notice: str


_KUBEJS_SCRIPT_CONFIG_ROOTS: tuple[_KubeJsScriptConfigRoot, ...] = (
    _KubeJsScriptConfigRoot(
        id="kubejs-server-scripts",
        label="KubeJS Server Scripts",
        relative_path=_KUBEJS_SERVER_SCRIPTS_RELATIVE_PATH,
        write_notice="KubeJS server script saved. Run /kubejs reload server_scripts or restart Minecraft.",
    ),
    _KubeJsScriptConfigRoot(
        id="kubejs-startup-scripts",
        label="KubeJS Startup Scripts",
        relative_path=_KUBEJS_STARTUP_SCRIPTS_RELATIVE_PATH,
        write_notice="KubeJS startup script saved. Restart Minecraft to apply it.",
    ),
    _KubeJsScriptConfigRoot(
        id="kubejs-client-scripts",
        label="KubeJS Client Scripts",
        relative_path=_KUBEJS_CLIENT_SCRIPTS_RELATIVE_PATH,
        write_notice="KubeJS client script saved. Restart clients to apply it.",
    ),
)
_KUBEJS_YUKI_LOG_SOURCE_PATH = (
    Path(__file__).resolve().parents[2] / "resources" / "minecraft" / "kubejs" / _KUBEJS_YUKI_LOG_SCRIPT_NAME
)
_KUBEJS_YUKI_ITEM_REGISTRY_SOURCE_PATH = (
    Path(__file__).resolve().parents[2] / "resources" / "minecraft" / "kubejs" / _KUBEJS_YUKI_ITEM_REGISTRY_SCRIPT_NAME
)
_KUBEJS_YUKI_LOG_FALLBACK_SOURCE = """var PREFIX = '[YUKI_MC_EVENT] '

function emit(type, data) {
    var out = {}

    out.type = String(type)
    out.time = Date.now()

    for (var key in data) {
        if (data.hasOwnProperty(key)) {
            out[key] = data[key]
        }
    }

    console.info(PREFIX + JSON.stringify(out))
}

function playerName(player) {
    if (player.username) return String(player.username)
    if (player.name && player.name.string) return String(player.name.string)
    return String(player)
}

function playerUUID(player) {
    if (player.uuid) return String(player.uuid)
    return ''
}

PlayerEvents.loggedIn(function (event) {
    emit('player_join', {
        player: playerName(event.player),
        uuid: playerUUID(event.player)
    })
})

PlayerEvents.loggedOut(function (event) {
    emit('player_leave', {
        player: playerName(event.player),
        uuid: playerUUID(event.player)
    })
})

PlayerEvents.chat(function (event) {
    emit('chat', {
        player: playerName(event.player),
        uuid: playerUUID(event.player),
        message: String(event.message)
    })
})

EntityEvents.death(function (event) {
    var entity = event.entity

    if (!entity) return
    if (String(entity.type) != 'minecraft:player') return

    emit('player_death', {
        player: playerName(entity),
        uuid: playerUUID(entity),
        source: String(event.source)
    })
})
"""
_KUBEJS_YUKI_ITEM_REGISTRY_FALLBACK_SOURCE = """const YUKIBOT_ITEM_REGISTRY_OUTPUT_PATH = '.yukibot/registries/items.json'
const YUKIBOT_ITEM_REGISTRY_SCHEMA_VERSION = 1
const BuiltInRegistries = Java.loadClass('net.minecraft.core.registries.BuiltInRegistries')

const itemIds = []
const blockItemIds = []

BuiltInRegistries.ITEM.keySet().forEach(id => {
    itemIds.push(String(id))
    if (BuiltInRegistries.BLOCK.containsKey(id)) {
        blockItemIds.push(String(id))
    }
})

itemIds.sort()
blockItemIds.sort()
JsonIO.write(YUKIBOT_ITEM_REGISTRY_OUTPUT_PATH, {
    schema_version: YUKIBOT_ITEM_REGISTRY_SCHEMA_VERSION,
    generated_at_epoch_ms: Date.now(),
    item_ids: itemIds,
    block_item_ids: blockItemIds
})
console.info(`[YUKI_MC_ITEM_REGISTRY] wrote ${itemIds.length} item ids (${blockItemIds.length} blocks) to ${YUKIBOT_ITEM_REGISTRY_OUTPUT_PATH}`)
"""
_KUBEJS_SCRIPT_LOADED_RE = re.compile(
    r"\[KubeJS Server/\]:\s+Loaded script server_scripts:yuki_log\.js\b",
    re.IGNORECASE,
)
_KUBEJS_EVENT_RE = re.compile(
    r"\[KubeJS Server/\]:\s+yuki_log\.js#\d+:\s+\[YUKI_MC_EVENT\]\s+(?P<payload>\{.*\})\s*$",
    re.IGNORECASE,
)
_SQUAREMAP_MOD_BASE_NAME = "squaremap"
_SQUAREMAP_PUBLIC_PATH = "/squaremap/"
_SQUAREMAP_CONFIG_RELATIVE_PATHS: tuple[Path, ...] = (
    Path("squaremap/config.yml"),
    Path("config/squaremap/config.yml"),
)
_SQUAREMAP_WORLD_NAME = "minecraft_overworld"
_MINECRAFT_CRASH_SUMMARY_IGNORED_PREFIXES: tuple[str, ...] = ("Preparing crash report with UUID ",)


def _minecraft_crash_summary_from_log_line(line: str) -> str | None:
    if "FATAL" not in line:
        return None
    if "[main/FATAL]" not in line and "[main/ERROR]" not in line:
        return None
    if "]:" not in line:
        return None
    summary = line.rsplit("]:", 1)[1].strip()
    if not summary:
        return None
    if any(summary.startswith(prefix) for prefix in _MINECRAFT_CRASH_SUMMARY_IGNORED_PREFIXES):
        return None
    return summary


class Minecraft_Setting_Group(Setting_Group):
    SERVER_ACCESS = SERVER_ACCESS_GROUP_LABEL
    WORLD = "World"
    GAMEPLAY = "Gameplay"
    HTTP_PROXY = "HTTP & Proxy"
    PERIPHERALS = "Peripherals"


@dataclass(frozen=True, slots=True)
class MinecraftRuntimeInfo:
    minecraft_version: str | None = None
    loader: MinecraftLoader | None = None
    loader_version: str | None = None

    @property
    def version(self) -> AppVersion | None:
        if self.minecraft_version is None:
            return None
        return AppVersion(
            main=self.minecraft_version,
            framework=self.loader_version,
            loader=self.loader.value if self.loader is not None else None,
        )

    @property
    def loader_display_value(self) -> str | None:
        if self.loader is None:
            return None
        if self.loader_version:
            return f"{self.loader.display_name} {self.loader_version}"
        return self.loader.display_name


def _normalise_minecraft_version(raw: object) -> str | None:
    text = normalise_optional_text(raw)
    if text is None:
        return None
    if _MINECRAFT_VERSION_TEXT_RE.fullmatch(text) is None:
        raise ValueError(f"invalid Minecraft version {text!r}")
    return text


def _overlay_runtime_info(
    base: MinecraftRuntimeInfo | None, incoming: MinecraftRuntimeInfo | None
) -> MinecraftRuntimeInfo | None:
    if incoming is None:
        return base
    if base is None:
        return incoming
    return MinecraftRuntimeInfo(
        minecraft_version=incoming.minecraft_version or base.minecraft_version,
        loader=_overlay_runtime_loader(base.loader, incoming.loader),
        loader_version=incoming.loader_version or base.loader_version,
    )


def _fill_runtime_info(
    base: MinecraftRuntimeInfo | None, fallback: MinecraftRuntimeInfo | None
) -> MinecraftRuntimeInfo | None:
    if fallback is None:
        return base
    if base is None:
        return fallback
    return MinecraftRuntimeInfo(
        minecraft_version=base.minecraft_version or fallback.minecraft_version,
        loader=base.loader or fallback.loader,
        loader_version=base.loader_version or fallback.loader_version,
    )


def _overlay_runtime_loader(
    base: MinecraftLoader | None, incoming: MinecraftLoader | None
) -> MinecraftLoader | None:
    if incoming is None:
        return base
    if base is None:
        return incoming
    if incoming is MinecraftLoader.VANILLA and base is not MinecraftLoader.VANILLA:
        return base
    return incoming


def _runtime_info_from_config(cfg: "Minecraft_Config") -> MinecraftRuntimeInfo | None:
    version = cfg.version
    if version is None:
        return None
    loader: MinecraftLoader | None = None
    if version.loader is not None:
        loader = MinecraftLoader(version.loader)
    runtime = MinecraftRuntimeInfo(
        minecraft_version=version.semantic_main,
        loader=loader,
        loader_version=version.framework,
    )
    if runtime.minecraft_version is None and runtime.loader is None and runtime.loader_version is None:
        return None
    return runtime


def _launcher_runtime(tokens: Sequence[str], *, loader: MinecraftLoader | None = None) -> MinecraftRuntimeInfo | None:
    """Read the same launcher flags from an argument file or a ModLauncher startup message."""
    values = {
        key: tokens[index + 1]
        for index, key in enumerate(tokens)
        if key.startswith("--") and index + 1 < len(tokens) and not tokens[index + 1].startswith("--")
    }
    neo_version = values.get("--fml.neoforgeVersion") or values.get("--fml.neoForgeVersion")
    forge_version = values.get("--fml.forgeVersion")
    if loader is None:
        target = values.get("--launchTarget")
        if neo_version or target == "neoforgeserver":
            loader = MinecraftLoader.NEOFORGE
        elif forge_version or target == "forgeserver":
            loader = MinecraftLoader.FORGE
        else:
            return None
    version = _normalise_minecraft_version(values.get("--fml.mcVersion"))
    framework = normalise_optional_text(neo_version or forge_version)
    if version is None and framework is None:
        return None
    return MinecraftRuntimeInfo(version, loader, framework)


def _runtime_info_from_forge_like_coordinate(
    coordinate: str, *, loader: MinecraftLoader
) -> MinecraftRuntimeInfo | None:
    coordinate_parts = coordinate.split("-", 1)
    if len(coordinate_parts) != 2:
        return None
    runtime = MinecraftRuntimeInfo(
        minecraft_version=_normalise_minecraft_version(coordinate_parts[0]),
        loader=loader,
        loader_version=normalise_optional_text(coordinate_parts[1]),
    )
    if runtime.minecraft_version is None and runtime.loader_version is None:
        return None
    return runtime


def _detect_forge_like_runtime(
    directory: Path, *, glob_pattern: str, loader: MinecraftLoader
) -> MinecraftRuntimeInfo | None:
    for coordinate_directory in sorted(directory.glob(glob_pattern)):
        if not coordinate_directory.is_dir():
            continue
        runtime = None
        for pointer in sorted(coordinate_directory.glob("*_args.txt")):
            tokens = shlex.split(pointer.read_text(config.STR_ENCODE))
            if runtime := _launcher_runtime(tokens, loader=loader):
                if runtime.minecraft_version and runtime.loader_version:
                    return runtime
                break
        coordinate = _runtime_info_from_forge_like_coordinate(coordinate_directory.name, loader=loader)
        if runtime or coordinate:
            return _fill_runtime_info(runtime, coordinate)
    return None


def _detect_forge_runtime(directory: Path) -> MinecraftRuntimeInfo | None:
    return _detect_forge_like_runtime(
        directory,
        glob_pattern="libraries/net/minecraftforge/forge/*",
        loader=MinecraftLoader.FORGE,
    )


def _detect_neoforge_runtime(directory: Path) -> MinecraftRuntimeInfo | None:
    return _detect_forge_like_runtime(
        directory,
        glob_pattern="libraries/net/neoforged/neoforge/*",
        loader=MinecraftLoader.NEOFORGE,
    )


def _detect_fabric_runtime(directory: Path) -> MinecraftRuntimeInfo | None:
    for pointer in sorted(directory.glob("fabric-server-mc.*-loader.*-launcher.*.jar")):
        match = _FABRIC_SERVER_JAR_RE.fullmatch(pointer.name)
        if match is None:
            continue
        return MinecraftRuntimeInfo(
            minecraft_version=_normalise_minecraft_version(match.group("mc")),
            loader=MinecraftLoader.FABRIC,
            loader_version=normalise_optional_text(match.group("loader")),
        )
    if (directory / "fabric-server-launch.jar").exists():
        return MinecraftRuntimeInfo(loader=MinecraftLoader.FABRIC)
    if (directory / "legacy-fabric-server-launch.jar").exists():
        return MinecraftRuntimeInfo(loader=MinecraftLoader.LEGACY_FABRIC)
    return None


def _detect_quilt_runtime(directory: Path) -> MinecraftRuntimeInfo | None:
    loader_version: str | None = None
    for pointer in sorted(directory.glob("libraries/org/quiltmc/quilt-loader/*")):
        if pointer.is_dir():
            loader_version = pointer.name
            break
    if (directory / "quilt-server-launch.jar").exists():
        return MinecraftRuntimeInfo(loader=MinecraftLoader.QUILT, loader_version=loader_version)
    return None


def _detect_vanilla_runtime(directory: Path) -> MinecraftRuntimeInfo | None:
    for pointer in sorted(directory.glob("*.jar")):
        match = _MINECRAFT_SERVER_JAR_RE.fullmatch(pointer.name)
        if match is None:
            continue
        return MinecraftRuntimeInfo(
            minecraft_version=_normalise_minecraft_version(match.group("mc")),
            loader=MinecraftLoader.VANILLA,
        )
    return None


_MINECRAFT_LOG = "logs/latest.log"


def _candidate_runtime_logs(*, directory: Path, server_log: Path | None) -> tuple[Path, ...]:
    candidates: list[Path] = []
    if server_log is not None:
        candidates.append(server_log)
    candidates.append(directory / _MINECRAFT_LOG)
    unique: list[Path] = []
    seen: set[Path] = set()
    for pointer in candidates:
        if pointer in seen or not pointer.exists():
            continue
        seen.add(pointer)
        unique.append(pointer)
    return tuple(unique)


def _runtime_info_from_log_line(line: str) -> MinecraftRuntimeInfo | None:
    """Only startup messages identify the runtime. Chat can quote the same text."""
    message = line.partition("]:")[2].lstrip() if line.startswith("[") else line
    if match := _VANILLA_LOG_RUNTIME_RE.match(message):
        return MinecraftRuntimeInfo(_normalise_minecraft_version(match["mc"]), MinecraftLoader.VANILLA)
    if match := _MODLAUNCHER_ARGS_RUNTIME_RE.match(message):
        return _launcher_runtime([token.strip() for token in match["body"].split(",")])
    if match := _FORGE_LOG_RUNTIME_RE.match(message) or _LOADER_LOG_RUNTIME_RE.match(message):
        return MinecraftRuntimeInfo(
            minecraft_version=_normalise_minecraft_version(match["mc"]),
            loader=MinecraftLoader(match["loader"].casefold()),
            loader_version=match["version"],
        )
    return None


def _detect_runtime_from_logs(*, directory: Path, server_log: Path | None) -> MinecraftRuntimeInfo | None:
    runtime: MinecraftRuntimeInfo | None = None
    for pointer in _candidate_runtime_logs(directory=directory, server_log=server_log):
        try:
            with pointer.open(encoding=config.STR_ENCODE, errors="ignore") as stream:
                for line in stream:
                    if detected := _runtime_info_from_log_line(line):
                        runtime = _overlay_runtime_info(runtime, detected)
        except OSError as xcp:
            log.warning("Failed to inspect Minecraft log %s: %s", pointer, xcp)
    return runtime


def _detect_minecraft_runtime(
    *, directory: Path, server_log: Path | None, cfg: "Minecraft_Config"
) -> MinecraftRuntimeInfo | None:
    if cfg.managed_install:
        return _runtime_info_from_config(cfg)
    detected_runtime: MinecraftRuntimeInfo | None = None
    for detector in (
        _detect_forge_runtime,
        _detect_neoforge_runtime,
        _detect_fabric_runtime,
        _detect_quilt_runtime,
        _detect_vanilla_runtime,
    ):
        detected_runtime = _fill_runtime_info(detected_runtime, detector(directory))
        if detected_runtime and detected_runtime.minecraft_version and (
            detected_runtime.loader is MinecraftLoader.VANILLA or detected_runtime.loader_version
        ):
            return detected_runtime
    detected_runtime = _fill_runtime_info(
        detected_runtime,
        _detect_runtime_from_logs(directory=directory, server_log=server_log),
    )
    return _fill_runtime_info(detected_runtime, _runtime_info_from_config(cfg))


def _build_cicode_argument_pattern(key: str) -> re.Pattern[str]:
    other_keys = "|".join(_CICODE_ARGUMENT_KEYS)
    return re.compile(rf"(?:^|,){key}=(?P<value>.*?)(?=,(?:{other_keys})=|$)", re.IGNORECASE)


CICODE_URL_RE = _build_cicode_argument_pattern("url")
CICODE_NAME_RE = _build_cicode_argument_pattern("name")


def _is_non_empty_text(text: str) -> bool:
    return bool(text.strip())


def is_player_name(text: str) -> bool:
    return _PLAYER_NAME_RE.fullmatch(text.strip()) is not None


def _resolve_minecraft_player_user_id(player: str, *, app: "Minecraft") -> int | None:
    players = getattr(app, "_players", None)
    has_seen = getattr(players, "has_seen", None)
    if not callable(has_seen) or not has_seen(player):
        return None

    name_cache = getattr(app, "name_cache", None)
    resolve_name = getattr(name_cache, "resolve_name", None)
    if not callable(resolve_name):
        return None

    scope = getattr(app, "scope", None)
    resolution = cast(
        identity.NameResolutionResult,
        resolve_name(player, scope if isinstance(scope, str) else None),
    )
    if resolution.status is not identity.NameResolutionStatus.UNIQUE or resolution.user_id is None:
        return None
    return resolution.user_id


def _resolve_minecraft_player_mention(player: str, *, app: "Minecraft") -> str | None:
    user_id = _resolve_minecraft_player_user_id(player, app=app)
    if user_id is None:
        return None
    return f"<@{user_id}>"


def _resolve_minecraft_death_mentions(cause: str, *, app: "Minecraft") -> str:
    def replace_reference(match: re.Match[str]) -> str:
        mention = _resolve_minecraft_player_mention(match.group("player"), app=app)
        if mention is None:
            return match.group(0)
        return f"{match.group('prefix')}{mention}"

    resolved_cause = cause
    for pattern in MINECRAFT_DEATH_PLAYER_REFERENCE_PATTERNS:
        resolved_cause = pattern.sub(replace_reference, resolved_cause)
    return resolved_cause


def _normalise_extension(value: str | None) -> str | None:
    if value is None:
        return None
    normalised = value.strip().lower().removeprefix(".")
    if not normalised:
        return None
    return normalised


def _supports_chatimage_extension(extension: str | None) -> bool:
    return _normalise_extension(extension) in CHATIMAGE_IMAGE_FORMATS


def _mc_heads_avatar_uri(identifier: str) -> str:
    return minecraft_avatar_uri(identifier)


def _build_chatimage_code(url: str, *, name: str | None = None) -> str:
    if name:
        return f"[[CICode,url={url},name={name}]]"
    return f"[[CICode,url={url}]]"


def _is_discord_cdn_url(url: str | None) -> bool:
    if not url:
        return False
    host = (urlparse(url).hostname or "").casefold()
    return host in {"cdn.discordapp.com", "media.discordapp.net"}


def _is_signed_discord_cdn_url(url: str | None) -> bool:
    if not _is_discord_cdn_url(url):
        return False
    parsed_query = urlparse(url).query
    query_text = parsed_query.decode() if isinstance(parsed_query, bytes) else parsed_query
    query = parse_qs(query_text, keep_blank_values=False)
    return all(key in query and any(value.strip() for value in query[key]) for key in ("ex", "is", "hm"))


def _preferred_minecraft_link_url(link: URLish) -> str:
    for candidate in (link.url, link.orig_url):
        if candidate is not None and _is_signed_discord_cdn_url(candidate):
            return candidate
    return link.url


def _render_chatimage_variants(variants: tuple[URLVariant, ...]) -> str | None:
    rendered_variants = [
        _build_chatimage_code(variant.url, name=variant.label)
        for variant in variants
        if _supports_chatimage_extension(variant.extension)
    ]
    if len(rendered_variants) < 2:
        return None
    return " ".join(rendered_variants)


def _render_minecraft_link(link: URLish) -> str | None:
    if not link.is_media:
        return None
    if link.provider is MediaProvider.TENOR and link.orig_url:
        rendered_variants = _render_chatimage_variants(link.variants)
        if rendered_variants is not None:
            return rendered_variants
        return link.orig_url
    preferred_url = _preferred_minecraft_link_url(link)
    if _supports_chatimage_extension(link.extension):
        return _build_chatimage_code(preferred_url, name=link.label)
    return preferred_url


def _render_minecraft_file(file: Fileish, public_url: str) -> str | None:
    if _supports_chatimage_extension(Path(file.name).suffix):
        image_url = file.source_url or public_url
        return _build_chatimage_code(image_url, name=file.name)
    return public_url


@dataclass(frozen=True, slots=True)
class ChatImageCode:
    url: str
    name: str | None = None

    @classmethod
    def parse(cls, raw: str) -> "ChatImageCode | None":
        url_match = CICODE_URL_RE.search(raw)
        if url_match is None:
            return None
        name_match = CICODE_NAME_RE.search(raw)
        url = url_match.group("value").strip()
        name = name_match.group("value").strip() if name_match is not None else None
        return cls(url=url, name=name or None)

    def to_markdown(self) -> str:
        if self.name:
            return f"[{self.name}]({self.url})"
        return self.url


def _validate_advancement_kind(kind: str) -> None:
    normalised = kind.casefold().strip()
    if normalised in {
        "has made the advancement",
        "has reached the goal",
        "has completed the challenge",
        "has just earned the achievement",
    }:
        return
    raise ValueError(f"unsupported advancement kind {kind!r}")


def _minecraft_progress_kind(kind: str) -> GameProgressKind:
    normalised = kind.casefold().strip()
    if normalised == "has made the advancement":
        return GameProgressKind.ADVANCEMENT
    if normalised == "has reached the goal":
        return GameProgressKind.GOAL
    if normalised == "has completed the challenge":
        return GameProgressKind.CHALLENGE
    if normalised == "has just earned the achievement":
        return GameProgressKind.ACHIEVEMENT
    raise ValueError(f"unsupported advancement kind {kind!r}")


def _parse_optional_server_bool(raw: str | None, *, key: str) -> bool | None:
    if raw is None:
        return None
    value = raw.strip().casefold()
    if not value:
        return None
    if value == "true":
        return True
    if value == "false":
        return False
    raise ValueError(f"{key} must be `true` or `false`, got {raw!r}")


def _parse_optional_server_int(raw: str | None, *, key: str) -> int | None:
    if raw is None:
        return None
    value = raw.strip()
    if not value:
        return None
    if not value.isdecimal():
        raise ValueError(f"{key} must be an integer, got {raw!r}")
    return int(value)


def _load_server_properties_map(pointer: Path) -> dict[str, str]:
    return {entry.key: entry.value for entry in parse_properties(pointer.read_text(config.STR_ENCODE))}


def online_mode_enabled(properties: Mapping[str, str]) -> bool:
    return properties.get("online-mode", "true").casefold() == "true"


def _describe_password_match(server_password: str | None) -> str:
    if server_password is None:
        return "missing-in-server-properties"
    if not server_password.strip():
        return "empty-in-server-properties"
    return "match" if server_password == rcon_password() else "mismatch"


@dataclass(frozen=True, slots=True)
class MinecraftServerPropertiesSnapshot:
    enable_rcon: bool | None
    rcon_port: int | None
    rcon_password: str | None = field(repr=False)
    max_players: int | None
    server_port: int | None = None
    enable_query: bool | None = None
    query_port: int | None = None
    management_server_enabled: bool | None = None
    management_server_port: int | None = None
    online_mode: bool = True

    @classmethod
    def load(cls, pointer: Path) -> "MinecraftServerPropertiesSnapshot":
        properties = _load_server_properties_map(pointer)
        try:
            max_players = _parse_optional_server_int(properties.get("max-players"), key="max-players")
        except ValueError:
            # Player capacity is diagnostic only. Unsupported values must not block port reservations.
            max_players = None
        return cls(
            online_mode=online_mode_enabled(properties),
            server_port=_parse_optional_server_int(properties.get("server-port"), key="server-port"),
            enable_rcon=_parse_optional_server_bool(properties.get("enable-rcon"), key="enable-rcon"),
            rcon_port=_parse_optional_server_int(properties.get("rcon.port"), key="rcon.port"),
            rcon_password=properties.get("rcon.password"),
            max_players=max_players,
            enable_query=_parse_optional_server_bool(properties.get("enable-query"), key="enable-query"),
            query_port=_parse_optional_server_int(properties.get("query.port"), key="query.port"),
            management_server_enabled=_parse_optional_server_bool(
                properties.get("management-server-enabled"),
                key="management-server-enabled",
            ),
            management_server_port=_parse_optional_server_int(
                properties.get("management-server-port"),
                key="management-server-port",
            ),
        )


def _load_server_properties_snapshot(pointer: Path) -> MinecraftServerPropertiesSnapshot | None:
    if not pointer.exists():
        return None
    try:
        return MinecraftServerPropertiesSnapshot.load(pointer)
    except (OSError, ValueError) as xcp:
        log.warning("Failed to parse Minecraft server properties at %s: %s", pointer, xcp)
        return None


def _load_server_properties_for_port_claims(pointer: Path) -> MinecraftServerPropertiesSnapshot | None:
    """Load the current server properties, rejecting an unreadable live configuration."""

    if not pointer.exists():
        return None
    if not pointer.is_file():
        raise ValueError(f"Minecraft server properties path is not a file: {pointer}")
    return MinecraftServerPropertiesSnapshot.load(pointer)


def _normalise_minecraft_mod_version_token(raw: str) -> tuple[str, bool] | None:
    text = raw.strip()
    if not text:
        return None
    is_mc_token = text.casefold().startswith("mc")
    if is_mc_token:
        text = text[2:]
    text = text.removeprefix("v").removeprefix("V")
    if re.fullmatch(r"\d+(?:\.\d+)+", text) is None:
        return None
    return (text, is_mc_token)


def _choose_loader_adjacent_version(before_raw: str | None, after_raw: str | None) -> str | None:
    before = _normalise_minecraft_mod_version_token(before_raw or "")
    after = _normalise_minecraft_mod_version_token(after_raw or "")
    if before is None and after is None:
        return None
    if before is None:
        return None if after is None or after[1] else after[0]
    if after is None:
        return None if before[1] else before[0]
    if before[1] and not after[1]:
        return after[0]
    if after[1] and not before[1]:
        return before[0]

    before_text, _ = before
    after_text, _ = after
    before_segments = before_text.split(".")
    after_segments = after_text.split(".")
    if before_text.startswith("1.") != after_text.startswith("1."):
        return after_text if before_text.startswith("1.") else before_text
    if len(before_segments) != len(after_segments):
        return before_text if len(before_segments) > len(after_segments) else after_text
    before_tuple = tuple(int(part) for part in before_segments)
    after_tuple = tuple(int(part) for part in after_segments)
    if before_tuple != after_tuple:
        return before_text if before_tuple > after_tuple else after_text
    return after_text


def _detect_minecraft_mod_version(name: str) -> str | None:
    stem = Path(name).stem
    if compatibility_match := _MINECRAFT_MOD_COMPATIBILITY_SUFFIX_RE.fullmatch(stem):
        return compatibility_match.group("version").removeprefix("v")
    tokens = stem.split("-")
    for index, token in enumerate(tokens):
        if token.casefold() not in _MINECRAFT_MOD_LOADER_TOKENS:
            continue
        after = _normalise_minecraft_mod_version_token(tokens[index + 1] if index + 1 < len(tokens) else "")
        after_next = _normalise_minecraft_mod_version_token(tokens[index + 2] if index + 2 < len(tokens) else "")
        if after is not None and after_next is not None:
            return after_next[0]
        version = _choose_loader_adjacent_version(
            tokens[index - 1] if index > 0 else None,
            tokens[index + 1] if index + 1 < len(tokens) else None,
        )
        if version is not None:
            return version
    for pattern in _MINECRAFT_MOD_VERSION_RE_PATTERNS:
        if match := pattern.search(stem):
            return match.group("version").removeprefix("v")
    return None


def _detect_minecraft_mod_base_name(name: str) -> str:
    stem = Path(name).stem
    if compatibility_match := _MINECRAFT_MOD_COMPATIBILITY_SUFFIX_RE.fullmatch(stem):
        return compatibility_match.group("base")
    patterns = (
        re.compile(
            r"^(?P<base>.+)-(?P<version>v?\d+(?:\.\d+)+)(?:\+(?:mc)?\d+(?:\.\d+)+)?\+(?:forge|fabric|quilt|neoforge)$",
            re.IGNORECASE,
        ),
        re.compile(
            r"^(?P<base>.+)-(?P<version>v?\d+(?:\.\d+)+)-(?:forge|fabric|quilt|neoforge)-\d+(?:\.\d+)+$",
            re.IGNORECASE,
        ),
        re.compile(
            r"^(?P<base>.+)-(?:forge|fabric|quilt|neoforge)-(?:mc)?\d+(?:\.\d+)+-(?P<version>v?\d+(?:\.\d+)+)$",
            re.IGNORECASE,
        ),
        re.compile(
            r"^(?P<base>.+)-(?P<version>v?\d+(?:\.\d+)+)-(?:forge|fabric|quilt|neoforge)$",
            re.IGNORECASE,
        ),
        re.compile(
            r"^(?P<base>.+)-\d+(?:\.\d+)+-(?P<version>v?\d+(?:\.\d+)+)$",
            re.IGNORECASE,
        ),
        re.compile(r"^(?P<base>.+)-(?P<version>v?\d+(?:\.\d+)+)$", re.IGNORECASE),
    )
    for pattern in patterns:
        if match := pattern.fullmatch(stem):
            return match.group("base")
    return stem


def _detect_minecraft_mod_friendly(name: str) -> str:
    base_name = _detect_minecraft_mod_base_name(name)
    return humanise_mod_identifier(base_name, split_single_camel=True)


def _string_mapping(value: object) -> Mapping[str, object] | None:
    if not isinstance(value, Mapping):
        return None
    mapping = cast(Mapping[object, object], value)
    if not all(isinstance(key, str) for key in mapping):
        return None
    return cast(Mapping[str, object], mapping)


def _nonempty_metadata_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


@dataclass(frozen=True, slots=True)
class MinecraftModMetadata:
    mod_id: str | None = None
    display_name: str | None = None
    version: str | None = None
    homepage: str | None = None
    description: str | None = None


def _usable_minecraft_mod_version(value: object) -> str | None:
    version = _nonempty_metadata_text(value)
    if version is None or (version.startswith("${") and version.endswith("}")):
        return None
    return version


def _forge_mod_metadata(payload: object) -> MinecraftModMetadata | None:
    metadata = _string_mapping(payload)
    if metadata is None:
        return None
    raw_mods = metadata.get("mods")
    if not isinstance(raw_mods, list):
        return None
    for raw_mod in cast(list[object], raw_mods):
        mod = _string_mapping(raw_mod)
        if mod is not None:
            return MinecraftModMetadata(
                mod_id=_nonempty_metadata_text(mod.get("modId")),
                display_name=_nonempty_metadata_text(mod.get("displayName")),
                version=_usable_minecraft_mod_version(mod.get("version")),
                homepage=_nonempty_metadata_text(mod.get("displayURL")),
                description=_nonempty_metadata_text(mod.get("description")),
            )
    return None


def _fabric_mod_metadata(payload: object) -> MinecraftModMetadata | None:
    metadata = _string_mapping(payload)
    if metadata is None:
        return None
    contact = _string_mapping(metadata.get("contact"))
    return MinecraftModMetadata(
        mod_id=_nonempty_metadata_text(metadata.get("id")),
        display_name=_nonempty_metadata_text(metadata.get("name")),
        version=_usable_minecraft_mod_version(metadata.get("version")),
        homepage=None if contact is None else _nonempty_metadata_text(contact.get("homepage")),
        description=_nonempty_metadata_text(metadata.get("description")),
    )


def _quilt_mod_metadata(payload: object) -> MinecraftModMetadata | None:
    metadata = _string_mapping(payload)
    quilt_loader = None if metadata is None else _string_mapping(metadata.get("quilt_loader"))
    quilt_metadata = None if quilt_loader is None else _string_mapping(quilt_loader.get("metadata"))
    if quilt_loader is None:
        return None
    contact = None if quilt_metadata is None else _string_mapping(quilt_metadata.get("contact"))
    return MinecraftModMetadata(
        mod_id=_nonempty_metadata_text(quilt_loader.get("id")),
        display_name=None if quilt_metadata is None else _nonempty_metadata_text(quilt_metadata.get("name")),
        version=_usable_minecraft_mod_version(quilt_loader.get("version")),
        homepage=None if contact is None else _nonempty_metadata_text(contact.get("homepage")),
        description=(None if quilt_metadata is None else _nonempty_metadata_text(quilt_metadata.get("description"))),
    )


def _minecraft_metadata_with_manifest_version(
    archive: zipfile.ZipFile,
    metadata: MinecraftModMetadata,
) -> MinecraftModMetadata:
    if metadata.version is not None:
        return metadata
    manifest_version = _usable_minecraft_mod_version(manifest_attributes(archive).get("implementation-version"))
    return metadata if manifest_version is None else replace(metadata, version=manifest_version)


def _minecraft_mod_metadata(pointer: Path) -> MinecraftModMetadata | None:
    if not pointer.is_file():
        return None
    try:
        with zipfile.ZipFile(pointer, "r") as archive:
            for member_name in _MINECRAFT_FORGE_METADATA_PATHS:
                raw_metadata = jar_text(archive, member_name)
                if raw_metadata is None:
                    continue
                try:
                    metadata = _forge_mod_metadata(tomllib.loads(raw_metadata))
                except tomllib.TOMLDecodeError:
                    continue
                if metadata is not None:
                    return _minecraft_metadata_with_manifest_version(archive, metadata)

            raw_fabric_metadata = jar_text(archive, _MINECRAFT_FABRIC_METADATA_PATH)
            if raw_fabric_metadata is not None:
                try:
                    fabric_payload = cast(object, json.loads(raw_fabric_metadata))
                    metadata = _fabric_mod_metadata(fabric_payload)
                except json.JSONDecodeError:
                    metadata = None
                if metadata is not None:
                    return _minecraft_metadata_with_manifest_version(archive, metadata)

            raw_quilt_metadata = jar_text(archive, _MINECRAFT_QUILT_METADATA_PATH)
            if raw_quilt_metadata is not None:
                try:
                    quilt_payload = cast(object, json.loads(raw_quilt_metadata))
                    metadata = _quilt_mod_metadata(quilt_payload)
                except json.JSONDecodeError:
                    metadata = None
                if metadata is not None:
                    return _minecraft_metadata_with_manifest_version(archive, metadata)
    except (OSError, zipfile.BadZipFile):
        return None
    return None


def _minecraft_mod_page(raw_url: str | None) -> ModPageLink | None:
    if raw_url is None:
        return None
    provider = known_mod_page_provider_for_url(raw_url)
    try:
        return ModPageLink(
            name="Homepage" if provider is None else provider.value,
            url=raw_url,
        )
    except ValueError:
        return None


def _sync_bundled_script(directory: Path, source: Path, fallback: str) -> None:
    target = managed_path(directory, _KUBEJS_SERVER_SCRIPTS_RELATIVE_PATH / source.name)
    try:
        content = source.read_bytes()
    except OSError as error:
        log.info("Bundled KubeJS script unavailable at %s, using fallback: %s", source, error)
        content = fallback.encode(config.STR_ENCODE)
    try:
        if target.exists() and target.read_bytes() == content:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(target, content)
    except OSError as error:
        log.warning("Failed to sync KubeJS script at %s: %s", target, error)
    else:
        log.info("Synced KubeJS script: %s", target)


def _normalised_minecraft_mod_base_name(name: str) -> str:
    return _detect_minecraft_mod_base_name(name).strip().casefold().replace("_", "-")


def _is_kubejs(base: str) -> bool:
    name, _, suffix = base.partition("-")
    return name == "kubejs" and (not suffix or suffix.partition("-")[0] in _MINECRAFT_MOD_LOADER_TOKENS)


def _is_kubejs_mod(name: str) -> bool:
    return name.casefold().startswith("kubejs") and _is_kubejs(_normalised_minecraft_mod_base_name(name))


def _is_squaremap_mod_name(name: str) -> bool:
    return _detect_minecraft_mod_base_name(name).casefold() == _SQUAREMAP_MOD_BASE_NAME


class KubeJsEventType(enum.StrEnum):
    PLAYER_JOIN = "player_join"
    PLAYER_LEAVE = "player_leave"
    CHAT = "chat"
    PLAYER_DEATH = "player_death"


@dataclass(frozen=True, slots=True)
class KubeJsEvent:
    event_type: KubeJsEventType
    player: str
    uuid: str | None = None
    message: str | None = None
    source: str | None = None

    def __post_init__(self) -> None:
        if not _PLAYER_NAME_RE.fullmatch(self.player):
            raise ValueError("KubeJS event player is invalid.")
        if self.uuid is not None and not self.uuid.strip():
            raise ValueError("KubeJS event uuid must not be blank.")
        if self.event_type is KubeJsEventType.CHAT and (self.message is None or not self.message.strip()):
            raise ValueError("KubeJS chat event message must not be blank.")


def _required_kubejs_player(payload: Mapping[str, object]) -> str:
    raw_player = payload.get("player")
    if not isinstance(raw_player, str):
        raise ValueError("KubeJS event player is invalid.")
    player = raw_player.strip()
    if not _PLAYER_NAME_RE.fullmatch(player):
        raise ValueError("KubeJS event player is invalid.")
    return player


def _optional_kubejs_text(payload: Mapping[str, object], key: str) -> str | None:
    raw_value = payload.get(key)
    if raw_value is None:
        return None
    if not isinstance(raw_value, str):
        raise ValueError(f"KubeJS event {key} is invalid.")
    value = raw_value.strip()
    if not value:
        return None
    return value


def _parse_kubejs_event(line: str) -> KubeJsEvent | None:
    match = _KUBEJS_EVENT_RE.search(line)
    if match is None:
        return None
    try:
        payload = decode_json(match.group("payload"))
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    raw_type = payload.get("type")
    if not isinstance(raw_type, str):
        return None
    try:
        event_type = KubeJsEventType(raw_type)
        return KubeJsEvent(
            event_type=event_type,
            player=_required_kubejs_player(payload),
            uuid=_optional_kubejs_text(payload, "uuid"),
            message=_optional_kubejs_text(payload, "message"),
            source=_optional_kubejs_text(payload, "source"),
        )
    except ValueError:
        return None


def _build_squaremap_public_url(*, public_base_url: str, world: str) -> str:
    parsed = urlsplit(public_base_url)
    if not parsed.scheme or parsed.hostname is None:
        raise ValueError("PUBLIC_BASE_URL must include a scheme and host.")
    return urlunsplit((parsed.scheme, parsed.netloc, _SQUAREMAP_PUBLIC_PATH, urlencode({"world": world}), ""))


def _squaremap_config_path(directory: Path) -> Path:
    for relative_path in _SQUAREMAP_CONFIG_RELATIVE_PATHS:
        pointer = directory / relative_path
        if pointer.is_file():
            return pointer
    return directory / _SQUAREMAP_CONFIG_RELATIVE_PATHS[0]


def _squaremap_internal_webserver_port(pointer: Path) -> int | None:
    """Return Squaremap's enabled internal HTTP listener, if any."""

    if not pointer.exists():
        return DEFAULT_SQUAREMAP_WEBSERVER_PORT
    if not pointer.is_file():
        raise ValueError(f"Squaremap config is not a file: {pointer}")
    lines = pointer.read_text(encoding="utf-8").splitlines()

    settings_indent: int | None = None
    webserver_indent: int | None = None
    webserver_enabled = True
    webserver_port = DEFAULT_SQUAREMAP_WEBSERVER_PORT
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indentation = len(line) - len(line.lstrip())

        if settings_indent is None:
            if re.fullmatch(r"settings\s*:\s*(?:#.*)?", stripped):
                settings_indent = indentation
            continue

        if webserver_indent is None:
            if indentation <= settings_indent:
                settings_indent = None
                continue
            if re.fullmatch(r"internal-webserver\s*:\s*(?:#.*)?", stripped):
                webserver_indent = indentation
            continue

        if indentation <= webserver_indent:
            webserver_indent = None
            continue
        if scalar_match := re.fullmatch(r"(?P<key>enabled|port)\s*:\s*(?P<value>.*?)\s*(?:#.*)?", stripped):
            raw_value = scalar_match.group("value").strip().strip("\"'")
            if scalar_match.group("key") == "enabled":
                normalised = raw_value.casefold()
                if normalised not in {"true", "false"}:
                    raise ValueError(f"Squaremap internal webserver enabled value is invalid: {raw_value!r}")
                webserver_enabled = normalised == "true"
            else:
                if not raw_value.isdecimal():
                    raise ValueError(f"Squaremap internal webserver port is invalid: {raw_value!r}")
                webserver_port = int(raw_value)

    if not webserver_enabled:
        return None
    if not 1 <= webserver_port <= 65535:
        raise ValueError(f"Squaremap internal webserver port must be between 1 and 65535, got {webserver_port}")
    return webserver_port


_EMPTY_MOD_METADATA = MinecraftModMetadata()


class Mod_MC(Mod):
    _detected_metadata = _EMPTY_MOD_METADATA

    async def install(self, src: Path, atomic: bool = True):
        await self._handle_drop(src, atomic)

    def _read_metadata(self) -> None:
        self._detected_metadata = _minecraft_mod_metadata(self.path) or _EMPTY_MOD_METADATA
        detected_page = _minecraft_mod_page(self._detected_metadata.homepage)
        if detected_page is not None:
            detected_provider = known_mod_page_provider_for_url(detected_page.url)
            has_page = any(
                existing_page.url == detected_page.url
                or (
                    detected_provider is not None
                    and known_mod_page_provider_for_url(existing_page.url) is detected_provider
                )
                for existing_page in self.cfg.mod_pages
            )
            if not has_page:
                self.cfg.mod_pages = (*self.cfg.mod_pages, detected_page)
        if _is_squaremap_mod_name(self.name) and self.cfg.classification_override is None:
            self.cfg.mod_type = ModType.SERVER

    def default_mod_type(self) -> ModType:
        if _is_squaremap_mod_name(self.name):
            return ModType.SERVER
        return super().default_mod_type()

    def detect_version(self) -> str | None:
        return self._detected_metadata.version or _detect_minecraft_mod_version(self.name)

    def detect_friendly(self) -> str | None:
        return self._detected_metadata.display_name or _detect_minecraft_mod_friendly(self.name)

    def detect_description(self) -> str | None:
        return self._detected_metadata.description

    def native_metadata_id(self) -> str | None:
        return self._detected_metadata.mod_id

    def metadata_fallback_id(self) -> str:
        return _detect_minecraft_mod_base_name(self.name).casefold()


@dataclass(frozen=True, slots=True)
class PlayerListSnapshot:
    online: int
    maximum: int
    players: frozenset[str]


async def _run_console_command(app: "Minecraft", command: str, *, success_text: str) -> ConsoleActionResult:
    response = await app._relay.send(command)
    if response:
        return ConsoleActionResult(
            summary=success_text,
            text=response,
            source=ConsoleResponseSource.RCON,
        )
    return ConsoleActionResult(summary=success_text)


async def _console_save_all(app_obj: object, _value: object | None) -> ConsoleActionResult:
    app: Minecraft = cast(Minecraft, app_obj)
    return await _run_console_command(app, "save-all", success_text=f"{app.friendly}: world save requested.")


async def _request_graceful_stop(app: "Minecraft", *, save_delay_seconds: float = 0.2) -> str | None:
    await app._relay.send("save-all")
    if save_delay_seconds > 0:
        await asyncio.sleep(save_delay_seconds)
    return await app._relay.send("stop")


async def _console_stop_server(app_obj: object, _value: object | None) -> ConsoleActionResult:
    app: Minecraft = cast(Minecraft, app_obj)
    response = await _request_graceful_stop(app)
    if response:
        return ConsoleActionResult(
            summary=f"{app.friendly}: save-all and stop requested.",
            text=response,
            source=ConsoleResponseSource.RCON,
        )
    return ConsoleActionResult(summary=f"{app.friendly}: save-all and stop requested.")


async def _console_say(app_obj: object, value: object | None) -> ConsoleActionResult:
    app: Minecraft = cast(Minecraft, app_obj)
    message: str = cast(str, value)
    return await _run_console_command(app, f"say {message}", success_text=f"{app.friendly}: broadcast sent.")


def access_command(role: PlayerRole, *, enabled: bool) -> str:
    match role:
        case PlayerRole.WHITELIST:
            return "whitelist add" if enabled else "whitelist remove"
        case PlayerRole.OPERATOR:
            return "op" if enabled else "deop"
        case PlayerRole.BAN:
            return "ban" if enabled else "pardon"


def _console_access(
    role: PlayerRole, *, enabled: bool,
) -> Callable[[object, object | None], Awaitable[ConsoleActionResult]]:
    command = access_command(role, enabled=enabled)
    action = "whitelist removal" if role == PlayerRole.WHITELIST and not enabled else command

    async def execute(app_obj: object, value: object | None) -> ConsoleActionResult:
        app = cast(Minecraft, app_obj)
        return await _run_console_command(
            app, f"{command} {value}", success_text=f"{app.friendly}: {action} requested for `{value}`.",
        )

    return execute


async def _console_kick(app_obj: object, value: object | None) -> ConsoleActionResult:
    app: Minecraft = cast(Minecraft, app_obj)
    player: str = cast(str, value)
    return await _run_console_command(
        app, f"kick {player}", success_text=f"{app.friendly}: kick requested for `{player}`."
    )


async def _console_weather(app_obj: object, value: object | None) -> ConsoleActionResult:
    app: Minecraft = cast(Minecraft, app_obj)
    weather: str = cast(str, value)
    return await _run_console_command(
        app, f"weather {weather}", success_text=f"{app.friendly}: weather set to `{weather}`."
    )


async def _console_time_set(app_obj: object, value: object | None) -> ConsoleActionResult:
    app: Minecraft = cast(Minecraft, app_obj)
    target: str = cast(str, value)
    return await _run_console_command(
        app, f"time set {target}", success_text=f"{app.friendly}: time set to `{target}`."
    )


async def _console_raw_command(app_obj: object, value: object | None) -> ConsoleActionResult:
    app: Minecraft = cast(Minecraft, app_obj)
    command: str = cast(str, value)
    return await _run_console_command(
        app,
        command,
        success_text=f"{app.friendly}: console command sent.",
    )


_PLAYER_PARAMETER: ConsoleActionParameter[str] = ConsoleActionParameter[str](
    key="player",
    label="Player",
    value_type=str,
    validator=is_player_name,
    desc="Minecraft username (letters, numbers, underscore; up to 16 characters).",
    max_length=16,
)
_MESSAGE_PARAMETER: ConsoleActionParameter[str] = ConsoleActionParameter[str](
    key="message",
    label="Message",
    value_type=str,
    validator=_is_non_empty_text,
    desc="Broadcast message to send with `say`.",
    max_length=200,
    multiline=True,
)
_WEATHER_PARAMETER: ConsoleActionParameter[str] = ConsoleActionParameter[str](
    key="weather",
    label="Weather",
    value_type=str,
    choices=WEATHER_CHOICES,
    desc="Server weather target.",
)
_TIME_PARAMETER: ConsoleActionParameter[str] = ConsoleActionParameter[str](
    key="time",
    label="Time",
    value_type=str,
    choices=TIME_CHOICES,
    desc="Preset time of day.",
)
_RAW_COMMAND_PARAMETER: ConsoleActionParameter[str] = ConsoleActionParameter[str](
    key="command",
    label="Command",
    value_type=str,
    validator=_is_non_empty_text,
    desc="Raw Minecraft console command without a leading slash.",
    max_length=500,
    multiline=True,
)
_MINECRAFT_CONSOLE_ACTIONS: tuple[ConsoleAction, ...] = (
    ConsoleAction(
        key="save_all",
        hints=console_hints.SAVE,
        label="Save All",
        description="Flush world state to disk.",
        power_level=Power_Level.user,
        execute=_console_save_all,
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="say",
        hints=console_hints.BROADCAST,
        label="Say",
        description="Broadcast a message to all players.",
        power_level=Power_Level.user,
        execute=_console_say,
        parameter=_MESSAGE_PARAMETER,
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="weather",
        hints=console_hints.WORLD,
        label="Weather",
        description="Set the server weather.",
        power_level=Power_Level.user,
        execute=_console_weather,
        parameter=_WEATHER_PARAMETER,
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="time_set",
        hints=console_hints.TIME,
        label="Time Set",
        description="Set the world time to a preset.",
        power_level=Power_Level.user,
        execute=_console_time_set,
        parameter=_TIME_PARAMETER,
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="raw_command",
        hints=console_hints.COMMAND,
        label="Run Command",
        description="Send a raw command to the Minecraft console.",
        power_level=Power_Level.sudo,
        execute=_console_raw_command,
        parameter=_RAW_COMMAND_PARAMETER,
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="op",
        hints=console_hints.ACCESS,
        label="Op Player",
        description="Grant operator access to a player.",
        power_level=Power_Level.sudo,
        execute=_console_access(PlayerRole.OPERATOR, enabled=True),
        parameter=_PLAYER_PARAMETER,
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="deop",
        hints=console_hints.ACCESS,
        label="Deop Player",
        description="Remove operator access from a player.",
        power_level=Power_Level.sudo,
        execute=_console_access(PlayerRole.OPERATOR, enabled=False),
        parameter=_PLAYER_PARAMETER,
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="whitelist_add",
        hints=console_hints.ACCESS,
        label="Whitelist Add",
        description="Add a player to the whitelist.",
        power_level=Power_Level.sudo,
        execute=_console_access(PlayerRole.WHITELIST, enabled=True),
        parameter=_PLAYER_PARAMETER,
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="whitelist_remove",
        hints=console_hints.ACCESS,
        label="Whitelist Remove",
        description="Remove a player from the whitelist.",
        power_level=Power_Level.sudo,
        execute=_console_access(PlayerRole.WHITELIST, enabled=False),
        parameter=_PLAYER_PARAMETER,
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="kick",
        hints=console_hints.PLAYER,
        label="Kick Player",
        description="Disconnect a player from the server.",
        power_level=Power_Level.sudo,
        execute=_console_kick,
        parameter=_PLAYER_PARAMETER,
        transport=ConsoleResponseSource.RCON,
    ),
    ConsoleAction(
        key="stop_server",
        hints=console_hints.SHUTDOWN,
        label="Stop Server",
        description="Save the world, then stop the server process through RCON.",
        power_level=Power_Level.sudo,
        execute=_console_stop_server,
        transport=ConsoleResponseSource.RCON,
    ),
)


_COMPUTERCRAFT_PROXY_TYPE_CHOICES = ChoiceSpec(
    ChoiceOption("HTTP"),
    ChoiceOption("HTTPS"),
    ChoiceOption("SOCKS4"),
    ChoiceOption("SOCKS5"),
)
_COMPUTERCRAFT_MODEM_MAX_RANGE = 100_000
_DEFAULT_WORLD = "world"
_COMPUTERCRAFT_CONFIG_FILE_NAME = "computercraft-server.toml"
_COMPUTERCRAFT_WORLD_CHANGE = "Save Level Name separately and reload settings before editing ComputerCraft."
_COMPUTERCRAFT_MISSING = "The ComputerCraft configuration is missing. Reload settings."


def _valid_world_name(level: str) -> bool:
    """Validate names, including defaults, independently of the currently installed worlds."""
    relative = PureWindowsPath(level)
    return bool(level.strip() and relative.parts) and not relative.anchor and ".." not in relative.parts and "\0" not in level


def _world_folders(directory: Path) -> tuple[str, ...]:
    """Share recursive discovery with Level Name, pruning installed worlds and managed files."""
    worlds: list[str] = []
    root = os.fspath(directory)
    pending = [root]
    while pending:
        parent = pending.pop()
        children: list[str] = []
        with os.scandir(parent) as entries:
            for entry in entries:
                if entry.name == "level.dat" and parent != root and entry.is_file(follow_symlinks=False):
                    relative = Path(parent).relative_to(directory).as_posix()
                    if _valid_world_name(relative):
                        worlds.append(relative)
                    break
                if entry.is_dir(follow_symlinks=False) and not entry.name.startswith(".") and not entry.is_junction():
                    children.append(entry.path)
            else:
                pending.extend(children)
    return tuple(sorted(worlds, key=lambda value: (value.casefold(), value)))


def _world_path(directory: Path, level: object, *children: str) -> Path:
    """Resolve the exact Java level name and keep every managed path under its root."""
    if not isinstance(level, str) or not _valid_world_name(level):
        raise ValueError("Level Name must be a relative folder inside the instance.")

    def resolve_child(root: Path, name: str) -> Path:
        path = root / name
        if not path.is_relative_to(root) or path == root or has_linked_component(root, path):
            raise ValueError("The world and its configuration must stay inside the instance without links.")
        return path

    path = resolve_child(directory.resolve(), level)
    if path.exists() and not path.is_dir():
        raise ValueError("Level Name must be a folder.")
    for child in children:
        path = resolve_child(path, child)
    return path


def _stored_world_name(source: str) -> str:
    levels = [entry.value for entry in parse_properties(source) if entry.key == "level-name"]
    if len(levels) > 1:
        raise ValueError("Duplicate Minecraft server property: level-name")
    return levels[0] if levels else _DEFAULT_WORLD


def _validate_world_properties(directory: Path, source: str) -> None:
    _world_path(directory, _stored_world_name(source), "serverconfig", _COMPUTERCRAFT_CONFIG_FILE_NAME)


def _computer_craft_settings() -> tuple[Setting[bool] | Setting[int] | Setting[str], ...]:
    settings = (
        Setting[bool](
            BoolSettingSpec(),
            "HTTP Enabled",
            "computercraft.http.enabled",
            [],
            default=True,
            group=Minecraft_Setting_Group.HTTP_PROXY,
            desc="Enables ComputerCraft's HTTP API, including wget and pastebin.",
            power_level=computercraft.ACCESS,
        ),
        Setting[bool](
            BoolSettingSpec(),
            "HTTP Websockets",
            "computercraft.http.websocket_enabled",
            [],
            default=True,
            group=Minecraft_Setting_Group.HTTP_PROXY,
            power_level=computercraft.ACCESS,
        ),
        Setting[str](
            StringSettingSpec(_COMPUTERCRAFT_PROXY_TYPE_CHOICES),
            "HTTP Proxy Type",
            "computercraft.http.proxy.type",
            [],
            default="HTTP",
            group=Minecraft_Setting_Group.HTTP_PROXY,
            power_level=computercraft.ACCESS,
        ),
        Setting[str](
            StringSettingSpec(allow_blank=True),
            "HTTP Proxy Host",
            "computercraft.http.proxy.host",
            [],
            default="",
            group=Minecraft_Setting_Group.HTTP_PROXY,
            power_level=computercraft.ACCESS,
        ),
        Setting[int](
            IntSettingSpec(min_value=1, max_value=65_536),
            "HTTP Proxy Port",
            "computercraft.http.proxy.port",
            [],
            default=8080,
            group=Minecraft_Setting_Group.HTTP_PROXY,
            power_level=computercraft.ACCESS,
        ),
        Setting[bool](
            BoolSettingSpec(),
            "Command Block Peripheral",
            "computercraft.peripheral.command_block_enabled",
            [],
            default=False,
            group=Minecraft_Setting_Group.PERIPHERALS,
            power_level=computercraft.ACCESS,
        ),
        Setting[int](
            IntSettingSpec(min_value=0, max_value=_COMPUTERCRAFT_MODEM_MAX_RANGE),
            "Modem Range",
            "computercraft.peripheral.modem_range",
            [],
            default=64,
            group=Minecraft_Setting_Group.PERIPHERALS,
            desc="Wireless modem range at low altitude in clear weather, in metres.",
            power_level=computercraft.ACCESS,
        ),
        Setting[int](
            IntSettingSpec(min_value=0, max_value=_COMPUTERCRAFT_MODEM_MAX_RANGE),
            "High-Altitude Modem Range",
            "computercraft.peripheral.modem_high_altitude_range",
            [],
            default=384,
            group=Minecraft_Setting_Group.PERIPHERALS,
            desc="Wireless modem range at maximum altitude in clear weather, in metres.",
            power_level=computercraft.ACCESS,
        ),
        Setting[int](
            IntSettingSpec(min_value=0, max_value=_COMPUTERCRAFT_MODEM_MAX_RANGE),
            "Storm Modem Range",
            "computercraft.peripheral.modem_range_during_storm",
            [],
            default=64,
            group=Minecraft_Setting_Group.PERIPHERALS,
            desc="Wireless modem range at low altitude in stormy weather, in metres.",
            power_level=computercraft.ACCESS,
        ),
        Setting[int](
            IntSettingSpec(min_value=0, max_value=_COMPUTERCRAFT_MODEM_MAX_RANGE),
            "High-Altitude Storm Modem Range",
            "computercraft.peripheral.modem_high_altitude_range_during_storm",
            [],
            default=384,
            group=Minecraft_Setting_Group.PERIPHERALS,
            desc="Wireless modem range at maximum altitude in stormy weather, in metres.",
            power_level=computercraft.ACCESS,
        ),
    )
    for setting in settings:
        setting.source_label = computercraft.SOURCE_LABEL
    return settings


class Minecraft_Settings(App_Settings):
    def __init__(
        self, pointer: Path, *, version_getter: Callable[[], AppVersion | None] | None = None,
        allow_incompatible: bool = False,
    ) -> None:
        self._level_name = Setting[str](
            StringSettingSpec(raw_validator=_valid_world_name, hints=SettingHints.for_reference("worlds", strict=False)),
            "Level Name",
            "level-name",
            [],
            default=_DEFAULT_WORLD,
            group=Minecraft_Setting_Group.WORLD,
            desc="World folder relative to the instance directory. Nested folders are allowed.",
            power_level=Power_Level.sudo,
        )
        self._computer_craft = {setting.key: setting for setting in _computer_craft_settings()}
        self._computer_craft_source: tuple[str, Path] | None = None
        self._computer_craft_rules: StructuredField | None = None
        self._loaded_computer_craft_values: dict[str, computercraft.Scalar] = {}
        options = [
            Setting[int](
                IntSettingSpec.with_slider((*range(1, 9), 16, 64, 128, 256)),
                Setting_Label.max_player,
                "max-players",
                [],
                default=20,
                group=Minecraft_Setting_Group.SERVER_ACCESS,
                power_level=Power_Level.sudo,
            ),
            Setting[bool](
                BoolSettingSpec(),
                "Allow Flight",
                "allow-flight",
                [],
                default=False,
                group=Minecraft_Setting_Group.GAMEPLAY,
                power_level=Power_Level.sudo,
            ),
            Setting[bool](
                BoolSettingSpec(),
                "Command Blocks",
                "enable-command-block",
                [],
                default=False,
                group=Minecraft_Setting_Group.GAMEPLAY,
                power_level=Power_Level.sudo,
            ),
            Setting[bool](
                BoolSettingSpec(),
                "Force Gamemode",
                "force-gamemode",
                [],
                default=False,
                group=Minecraft_Setting_Group.GAMEPLAY,
                power_level=Power_Level.sudo,
            ),
            Setting[str](
                StringSettingSpec(GAMEMODE_CHOICES),
                "Gamemode",
                "gamemode",
                [],
                default="survival",
                group=Minecraft_Setting_Group.GAMEPLAY,
                power_level=Power_Level.sudo,
            ),
            self._level_name,
            Setting[str](
                StringSettingSpec(allow_blank=True, hints=NEW_WORLD_HINTS),
                "Level Seed",
                "level-seed",
                [],
                default="",
                group=Minecraft_Setting_Group.WORLD,
                desc="Only used when generating a new world.",
                power_level=Power_Level.sudo,
            ),
            Setting[str](
                StringSettingSpec(allow_blank=True),
                Setting_Label.motd,
                "motd",
                [],
                default="A Minecraft Server",
                group=Minecraft_Setting_Group.SERVER_ACCESS,
                paragraph=True,
            ),
            Setting[bool](
                BoolSettingSpec(),
                "Whitelist",
                "white-list",
                [],
                default=False,
                power_level=Power_Level.sudo,
                group=Minecraft_Setting_Group.SERVER_ACCESS,
            ),
            Setting[bool](
                BoolSettingSpec(),
                "Enforce Whitelist",
                "enforce-whitelist",
                [],
                default=False,
                power_level=Power_Level.sudo,
                group=Minecraft_Setting_Group.SERVER_ACCESS,
            ),
            Setting[bool](
                BoolSettingSpec(),
                "Pvp",
                "pvp",
                [],
                default=True,
                group=Minecraft_Setting_Group.GAMEPLAY,
                power_level=Power_Level.sudo,
            ),
            Setting[int](
                IntSettingSpec.with_slider((4, 8, 16, 32, 64, 128), hints=ZERO_DISABLED, input_unit="blocks"),
                "Spawn Protection",
                "spawn-protection",
                [],
                default=16,
                group=Minecraft_Setting_Group.WORLD,
                power_level=Power_Level.sudo,
            ),
            Setting[int](
                IntSettingSpec.with_slider((2, 4, 6, 8, 10, 12, 16, 24, 32), input_unit="chunks"),
                "View Distance",
                "view-distance",
                [],
                default=10,
                group=Minecraft_Setting_Group.WORLD,
                power_level=Power_Level.sudo,
            ),
            Setting[str](
                StringSettingSpec(DIFFICULTY_CHOICES),
                Setting_Label.difficulty,
                "difficulty",
                [],
                default="easy",
                group=Minecraft_Setting_Group.GAMEPLAY,
            ),
        ]
        self._server_setting_keys = frozenset(setting.key for setting in options)
        options.extend(self._computer_craft.values())
        super().__init__(pointer, options, version_getter=version_getter, allow_incompatible=allow_incompatible)
        self.register_reference_source("worlds", self._world_references)

    def _world_references(self) -> Mapping[str, str]:
        return reference_ids(_world_folders(self.pointer.parent))

    @property
    def available_options(self) -> list[Setting]:
        options = super().available_options
        if self._computer_craft_available:
            return options
        return [option for option in options if option.key not in self._computer_craft]

    @property
    def _computer_craft_available(self) -> bool:
        source = self._computer_craft_source
        return source is not None and source[0] == self._level_name.value

    def _clear_computer_craft(self) -> None:
        self.conditions = ()
        self._computer_craft_source = None
        self._computer_craft_rules = None
        self._loaded_computer_craft_values = {}

    def _computer_craft_target(self) -> tuple[str, Path]:
        level = self._level_name.require_value()
        return level, _world_path(self.pointer.parent, level, "serverconfig", _COMPUTERCRAFT_CONFIG_FILE_NAME)

    def get_setting(self, ident: str) -> Setting | None:
        setting = super().get_setting(ident)
        if setting is None:
            return None
        if setting.key in self._computer_craft and not self._computer_craft_available:
            return None
        return setting

    def _apply_version_defaults(self, version: AppVersion | None) -> None:
        """An existing server may report its version only after the first start."""
        settings = self._settings_by_key
        settings["white-list"].default = version is not None and version.is_at_least(_WHITELIST_DEFAULT_ON)
        settings["enforce-whitelist"].min_app_version = _ENFORCE_WHITELIST if version else None
        # PvP and command blocks moved to game rules in 1.21.9.
        for key in ("pvp", "enable-command-block"):
            settings[key].max_app_version = _LAST_GAMEPLAY_PROPERTIES if version else None

    def _load(self) -> None:
        data: str = self.pointer.read_text(config.STR_ENCODE)
        if not data:
            raise ValueError("config must not be empty")

        version = self.app_version
        self._apply_version_defaults(version)
        for setting in self._options:
            setting.value = setting.default
        seen_keys: set[str] = set()
        for entry in parse_properties(data):
            if entry.key not in self._server_setting_keys:
                continue
            setting = self._settings_by_key[entry.key]
            if not setting.supports_app_version(version):
                continue
            if setting.key in seen_keys:
                raise ValueError(f"Duplicate Minecraft server property: {setting.key}")
            seen_keys.add(setting.key)
            value = entry.value if setting.value_type is str else entry.value.strip()
            choices = _NUMERIC_PROPERTIES.get(entry.key)
            if choices and len(value) == 1 and value.isdecimal() and int(value) < len(choices):
                value = choices[int(value)]
            setting.load_value(value)

        level_name, computer_craft_pointer = self._computer_craft_target()
        if not computer_craft_pointer.is_file():
            self._clear_computer_craft()
            return

        document = computercraft.ComputerCraftConfig(computer_craft_pointer)
        for key, setting in self._computer_craft.items():
            setting.load_value(document.scalar_input(key))
        self._computer_craft_rules = document.rules_field(Minecraft_Setting_Group.HTTP_PROXY.value)
        self._computer_craft_source = level_name, computer_craft_pointer
        self._loaded_computer_craft_values = self._computer_craft_values()
        self.conditions = (
            SettingCondition(
                source=self._level_name.key, values=(level_name,),
                targets=(*self._computer_craft, computercraft.RULES_KEY), on_inactive="block",
                reason=_COMPUTERCRAFT_WORLD_CHANGE,
            ),
        )

    def uses_config_file(self, path: Path) -> bool:
        if super().uses_config_file(path):
            return True
        return path.name == _COMPUTERCRAFT_CONFIG_FILE_NAME and (
            self.config_warning is not None or self.files_changed() or path == self._computer_craft_target()[1]
        )

    def _computer_craft_values(self) -> dict[str, computercraft.Scalar]:
        return {key: setting.require_value() for key, setting in self._computer_craft.items()}

    def structured_fields(self) -> tuple[StructuredField, ...]:
        source = self._computer_craft_source
        if source is None or not self._computer_craft_available:
            return ()
        try:
            if self._computer_craft_target() != source:
                raise SettingsConflictError(_COMPUTERCRAFT_WORLD_CHANGE)
            document = computercraft.ComputerCraftConfig(source[1])
        except (FileNotFoundError, IsADirectoryError, ValueError) as error:
            # The loaded scalar fields and their condition still refer to these rules until reload.
            if self._computer_craft_rules is None:
                raise
            return (self._computer_craft_rules.model_copy(update={
                "unavailable": str(error) if isinstance(error, ValueError) else _COMPUTERCRAFT_MISSING,
                "value": [], "source_revision": "",
            }),)
        self._computer_craft_rules = document.rules_field(
            Minecraft_Setting_Group.HTTP_PROXY.value, self._computer_craft_rules,
        )
        return (self._computer_craft_rules,)

    def save_structured(
        self, changes: Mapping[str, SettingChange], *, snapshot: SettingsSnapshot | None = None,
        access: SettingsFiles | None = None,
    ) -> None:
        if (not changes and access is None) or changes.keys() - {computercraft.RULES_KEY}:
            raise ValueError("Unknown Minecraft structured setting.")
        revision = snapshot.structured_field(computercraft.RULES_KEY).source_revision if changes and snapshot else None
        self.save(rules=changes.get(computercraft.RULES_KEY), rules_revision=revision, access=access)

    def save(
        self, *, rules: SettingChange | None = None, rules_revision: str | None = None,
        access: SettingsFiles | None = None,
    ) -> str:
        data: str = self.pointer.read_text(config.STR_ENCODE)
        if not data:
            raise ValueError("config must not be empty")

        stored = {entry.key: entry.value for entry in parse_properties(data)}
        version = self.app_version
        values = {
            setting.key: setting.serialise_value()
            for setting in self._options
            if setting.key in self._server_setting_keys
            and setting.supports_app_version(version)
            and (setting.key in stored or setting.value != setting.default)
        }

        for key, choices in _NUMERIC_PROPERTIES.items():
            numeric = not version.is_at_least(_NAMED_PROPERTIES) if version else stored.get(key, "").strip().isdecimal()
            if numeric and key in values:
                values[key] = str(choices.index(values[key]))
        string = replace_properties(data, values)
        computer_craft_values = self._computer_craft_values()
        target = self._computer_craft_target()
        world_changed = self._computer_craft_source is not None and self._computer_craft_source != target
        check = watch_settings_files(target[1]) if self._computer_craft_available else None
        contents = self._computer_craft_settings_contents(
            computer_craft_values, rules, rules_revision, world_changed=world_changed,
        )

        files = {self.pointer: string.encode(config.STR_ENCODE), **contents}
        self._write_settings_files(files, check_merged=check if contents else None, extra=access)
        if world_changed:
            self._clear_computer_craft()
            log.info("Minecraft world changed; reload required for ComputerCraft settings: file=%s", self.pointer)
        elif self._computer_craft_available:
            self._loaded_computer_craft_values = computer_craft_values
        return data

    def _computer_craft_settings_contents(
        self, values: Mapping[str, computercraft.Scalar], rules: SettingChange | None, rules_revision: str | None,
        *, world_changed: bool,
    ) -> dict[Path, bytes]:
        if self._computer_craft_source is None:
            if rules is not None:
                raise ValueError("ComputerCraft settings are unavailable for this world.")
            return {}
        changed = {key: value for key, value in values.items() if value != self._loaded_computer_craft_values[key]}
        if not changed and rules is None:
            return {}
        if world_changed:
            raise SettingsConflictError(_COMPUTERCRAFT_WORLD_CHANGE)
        _, computer_craft_pointer = self._computer_craft_source
        try:
            document = computercraft.ComputerCraftConfig(computer_craft_pointer)
        except (FileNotFoundError, IsADirectoryError):
            raise SettingsConflictError(_COMPUTERCRAFT_MISSING) from None
        if rules_revision is not None and document.revision != rules_revision:
            raise SettingsConflictError("ComputerCraft rules changed on disk. Reload settings before saving.")
        for key in changed:
            setting = self._computer_craft[key]
            current = setting.spec.parse_loaded_input(document.scalar_input(key))
            if current != self._loaded_computer_craft_values[key]:
                raise SettingsConflictError(f"{setting.label} changed on disk. Reload settings before saving.")
        contents = document.render(changed, rules)
        return {} if contents == document.source else {computer_craft_pointer: contents}


class Minecraft_Config(App_Config):
    # Older vanilla installations can have manually replaced launch scripts.
    managed_vanilla: bool = False
    managed_install: bool = False
    relay_advancements: bool = True
    pack_author: str = "Yukibot"

    @model_validator(mode="after")
    def validate_managed_runtime(self) -> "Minecraft_Config":
        if self.managed_install:
            if self.version is None or not self.version.loader:
                raise ValueError("Managed Minecraft installations require a game version and loader.")
            if self.version.loader != MinecraftLoader.VANILLA and not self.version.framework:
                raise ValueError("Managed modded servers require a loader version.")
        return self

    @property
    def managed_properties(self) -> bool:
        return self.managed_install or self.managed_vanilla

    @property
    def managed_modded(self) -> bool:
        return self.managed_install and self.version is not None and self.version.loader != MinecraftLoader.VANILLA

    @field_validator("pack_author", mode="before")
    @classmethod
    def validate_pack_author(cls, raw: object) -> str:
        author = normalise_optional_text(raw)
        if author is None:
            raise ValueError("Minecraft pack author must not be empty")
        return author

    @field_validator("version", mode="before")
    def validate_version(cls, raw: object) -> AppVersion | None:
        version: AppVersion | None = normalise_app_version(raw)
        if version is None:
            return None
        return cls._normalise_runtime_version(version)

    @classmethod
    def _normalise_runtime_version(cls, version: AppVersion) -> AppVersion:
        main: str | None = _normalise_minecraft_version(version.main)
        if main is None:
            raise ValueError("Minecraft version must define a main version.")
        loader: str | None = version.loader
        if loader is not None:
            loader = MinecraftLoader(loader).value
        return AppVersion(
            main=main,
            build=version.build,
            framework=normalise_optional_text(version.framework),
            loader=loader,
        )


def _minecraft_mod_class(cfg: Minecraft_Config, runtime: MinecraftRuntimeInfo | None) -> type[Mod_MC] | None:
    """Keep mod support for legacy instances until the loader is known."""
    loader = runtime.loader if runtime is not None else None
    vanilla = cfg.managed_properties if loader is None else loader is MinecraftLoader.VANILLA
    return None if vanilla else Mod_MC


class Minecraft(RconApp[Minecraft_Config, "Players", "Activities"]):
    game_log_patterns = (
        LogPattern(_MINECRAFT_LOG),
        LogPattern("logs/debug.log"),
        LogPattern("logs/*.log.gz", historical=True),
        LogPattern("crash-reports/crash-*.txt", LogSource.CRASH, historical=True),
        LogPattern("logs/kubejs/server.log", LogSource.MOD),
    )
    cfg_cls: type[Minecraft_Config] = Minecraft_Config
    match_leftover_cwd = True
    _rcon_host: str
    _rcon_port: int
    _runtime: MinecraftRuntimeInfo | None = None
    _properties_access: Power_Level | None = None
    chat_relay_outbound = True
    relay_advancement_terms = RelayAdvancementTerms("Advancement", "Advancements")
    relay_notice_player_session_supported = True
    relay_notice_player_death_supported = True
    rcon_requires_online_players_default = True

    def __init__(self, bot: hikari.GatewayBot, am: Activity_Manager, cfg: Minecraft_Config):
        self.manage_embed_color = 0x22C55E
        self.proc_name = "java"
        self.proc_cmd = [self.proc_name, "nogui"]
        file_settings: Path = cfg.directory.absolute() / "server.properties"
        self.cmd_start = ["bash", "run.sh"]
        if cfg.managed_properties:
            self._properties_access = Power_Level.root
        self.process = None
        self._runtime = _detect_minecraft_runtime(
            directory=cfg.directory, server_log=cfg.server_log_file, cfg=cfg,
        )
        if self._runtime is not None:
            cfg.version = self._runtime.version
        settings = Minecraft_Settings(file_settings, allow_incompatible=True, version_getter=lambda: cfg.version)
        settings.register_reference_source("items", file_reference_source(
            lambda: recipes.existing_path(self.directory, recipes.REGISTRY_PATH),
            lambda path: {item: item for item in recipes.read_registry(path).item_ids},
        ))
        super().__init__(bot, am, cfg, settings, _minecraft_mod_class(cfg, self._runtime))

        self._file_settings: Path = file_settings
        self._server_properties: MinecraftServerPropertiesSnapshot | None = _load_server_properties_snapshot(
            file_settings
        )
        self._rcon_host, self._rcon_port = self._rcon_endpoint()
        self._relay = self._rcon_client()
        self._tail_machers: set[Callable[[str], Awaitable[None]]] = set()
        self.item_icons = ItemIcons(self.directory)
        self._kubejs_event_stream_ready = False
        self._server_ready: Event = asyncio.Event()
        self._players: Players = Players(self)
        self.am_receiver = Receiver(self)
        self._activities: Activities = Activities(self)
        self._matchers: Matchers = Matchers(self)

        log.debug(f"{__name__}.Created")

    def _process_environment(self) -> Mapping[str, str]:
        if self.cfg.managed_modded:
            return loaders.java_environment(self.directory)
        return super()._process_environment()

    @property
    def listening_port_claims(self) -> tuple[AppPortClaim, ...]:
        server_properties = _load_server_properties_for_port_claims(self.directory / "server.properties")
        game_port = (
            server_properties.server_port
            if server_properties is not None and server_properties.server_port is not None
            else DEFAULT_MINECRAFT_SERVER_PORT
        )
        claims = [AppPortClaim(protocol=NetworkProtocol.TCP, port=game_port, purpose="game server")]
        if server_properties is not None and server_properties.enable_query is True:
            query_port = (
                game_port if server_properties.query_port is None else server_properties.query_port
            )
            claims.append(AppPortClaim(protocol=NetworkProtocol.UDP, port=query_port, purpose="server query"))
        if server_properties is not None and server_properties.enable_rcon is True:
            rcon_port = (
                DEFAULT_MINECRAFT_RCON_PORT if server_properties.rcon_port is None else server_properties.rcon_port
            )
            claims.append(AppPortClaim(protocol=NetworkProtocol.TCP, port=rcon_port, purpose="RCON"))
        if server_properties is not None and server_properties.management_server_enabled is True:
            management_port = server_properties.management_server_port
            if management_port is None or management_port == 0:
                raise ValueError(
                    "Minecraft Server Management Protocol requires a fixed management-server-port so YukiBot can reserve it."
                )
            claims.append(
                AppPortClaim(
                    protocol=NetworkProtocol.TCP,
                    port=management_port,
                    purpose="Minecraft Server Management Protocol",
                )
            )
        if self._has_squaremap_mod():
            squaremap_port = _squaremap_internal_webserver_port(_squaremap_config_path(self.directory))
            if squaremap_port is not None:
                claims.append(
                    AppPortClaim(protocol=NetworkProtocol.TCP, port=squaremap_port, purpose="Squaremap web server")
                )
        return tuple(claims)

    async def post_init(self):
        await super().post_init()
        await run_blocking(self._sync_kubejs_scripts)

    @property
    def console_actions(self) -> tuple[ConsoleAction, ...]:
        return self.available_console_actions(_MINECRAFT_CONSOLE_ACTIONS)

    @property
    def config_access_roots(self) -> tuple[AppConfigFileRoot, ...]:
        return (
            AppConfigFileRoot(
                id="server",
                label="Server Properties",
                read_power_level_override=self._properties_access,
                write_power_level_override=self._properties_access,
                path=self._file_settings,
                kind=AppConfigFileKind.GAME,
                mode=ConfigRootMode.FILE,
                suffixes=frozenset[str]({".properties"}),
                syntax=ConfigSyntax.TEXT,  # The world validator already parses Java properties.
                content_validator=lambda source: _validate_world_properties(self.directory, source),
            ),
            AppConfigFileRoot(
                id="mod-configs",
                label="Mod Configs",
                path=self.directory / "config",
                kind=AppConfigFileKind.MOD,
                read_power_level_override=Power_Level.visitor,
            ),
        )

    @property
    def config_file_roots(self) -> tuple[AppConfigFileRoot, ...]:
        roots = list(self.config_access_roots)
        try:
            world_configs = self._world_directory_path("serverconfig")
        except (OSError, ValueError) as error:
            # Keep server.properties accessible for repair even if the world cannot be resolved.
            log.warning("World configs unavailable in %s (%s)", self.directory, type(error).__name__)
        else:
            roots.append(AppConfigFileRoot(
                id="server-config", label="Server Config", path=world_configs, kind=AppConfigFileKind.GAME,
            ))
        if self.mods_with_kubejs():
            roots.extend(
                AppConfigFileRoot(
                    id=script_root.id,
                    label=script_root.label,
                    path=self.directory / script_root.relative_path,
                    kind=AppConfigFileKind.MOD,
                    suffixes=_KUBEJS_SCRIPT_SUFFIXES,
                    read_power_level_override=Power_Level.sudo,
                    write_power_level_override=Power_Level.sudo,
                    allow_file_creation=True,
                    allow_file_deletion=True,
                    protected_relative_paths=_KUBEJS_MANAGED_SCRIPT_NAMES,
                    write_notice=script_root.write_notice,
                )
                for script_root in _KUBEJS_SCRIPT_CONFIG_ROOTS
            )
        return tuple(roots)

    save_policy = SavePolicy(format=SaveFormat.WORLD, extensions=(".zip",), setting_key="level-name")

    @property
    def save_file_roots(self) -> tuple[AppSaveRoot, ...]:
        return (AppSaveRoot("world", "Worlds", self.directory, AppSaveRootMode.CHILDREN, include_files=False),)

    def list_save_files(self) -> tuple[AppSaveEntry, ...]:
        root, = self.save_file_roots
        return tuple(
            describe_app_save_path(root=root, path=self.directory / folder, relative_path=folder, selection=folder)
            for folder in _world_folders(self.directory)
        )

    def prepare_save_archive(self, archive: Path | BinaryIO, *, directory: Path, name: str) -> PreparedSave:
        staged = directory / "world"
        with open_save_archive(archive) as (zipped, entries):
            prefix = save_archive_root(entries, frozenset({"level.dat"}))
            require_free_disk_space(directory, sum(member.file_size for member, _ in entries))
            for member, path in entries:
                extract_save_member(zipped, member, staged / path.relative_to(prefix))

        def install(destination: SaveDestination, replacements: Mapping[str, str]) -> None:
            if not isinstance(destination, WorldImport):
                raise ValueError("Choose a Minecraft world folder.")
            folder = destination.folder
            if (
                not _valid_world_name(folder) or Path(folder).as_posix() != folder or "\\" in folder
                or any(part.startswith(".") or not part.strip() for part in Path(folder).parts)
            ):
                raise ValueError("Invalid world folder.")
            path = self.directory / folder
            require_save_path(self.directory, path)
            if path.exists() and not (path / "level.dat").is_file(follow_symlinks=False):
                raise FileExistsError("Only existing Minecraft worlds can be replaced.")
            for parent in path.parents:
                if parent == self.directory:
                    break
                if (parent / "level.dat").is_file(follow_symlinks=False):
                    raise ValueError("A world cannot be installed inside another world.")
            root, = self.save_file_roots
            commit_saves({path: (staged, root.entry_id(folder))}, root=self.directory, replacements=replacements)

        return PreparedSave(WorldImport(folder=Path(name).stem), install)

    def configured_save_ids(self, entries: Sequence[AppSaveEntry]) -> frozenset[str]:
        configured = self._world_directory_path()
        return frozenset(entry.id for entry in entries if entry.path == configured)

    def _world_directory_path(self, *children: str) -> Path:
        # A game or external editor can change the destination independently of Settings.
        try:
            data = read_config_bytes(self.directory / "server.properties")
        except FileNotFoundError:
            level = _DEFAULT_WORLD
        else:
            level = _stored_world_name(data.decode(config.STR_ENCODE))
        return _world_path(self.directory, level, *children)

    @property
    def relay_advancements_enabled(self) -> bool | None:
        return self.cfg.relay_advancements

    @property
    def manager_status_lines(self) -> tuple[str, ...]:
        runtime = self._runtime
        lines = [
            f"scope: {self.scope}",
            f"version: {runtime.minecraft_version if runtime and runtime.minecraft_version else 'none'}",
        ]
        if runtime and runtime.loader_display_value is not None:
            lines.append(f"loader: {runtime.loader_display_value}")
        return tuple(lines)

    def lifecycle_relay_description_lines(
        self,
        *,
        started: bool,
        uptime: timedelta | None = None,
    ) -> tuple[str, ...]:
        base_lines = super().lifecycle_relay_description_lines(started=started, uptime=uptime)
        if not started:
            return base_lines
        squaremap_url = self._squaremap_public_url()
        if squaremap_url is None:
            return base_lines
        return (*base_lines, f"[Squaremap]({squaremap_url})")

    @property
    def public_map_url(self) -> str | None:
        return self._squaremap_public_url()

    def apply_relay_advancements_enabled(self, enabled: bool) -> None:
        self.cfg.relay_advancements = enabled

    def _squaremap_public_url(self) -> str | None:
        if not self._has_squaremap_mod():
            return None
        try:
            return _build_squaremap_public_url(
                public_base_url=config.PUBLIC_BASE_URL,
                world=_SQUAREMAP_WORLD_NAME,
            )
        except ValueError as xcp:
            log.warning("Failed to build squaremap public URL for %s: %s", self.name, xcp)
            return None

    def _has_squaremap_mod(self) -> bool:
        return self.mods is not None and any(_is_squaremap_mod_name(mod.name) for mod in self.mods.list_mods(True))

    def mods_with_kubejs(self) -> list[Mod]:
        """Return the enabled mods in pack order, or an empty list when KubeJS is unavailable."""
        mods = self.mods.list_mods(True) if self.mods is not None else []
        return mods if any(_is_kubejs_mod(mod.name) for mod in mods) else []

    def kubejs_recipe_support_status(self) -> recipes.RecipeSupport | None:
        mods = self.mods_with_kubejs()
        if not mods:
            return None
        addons: dict[RecipeAddon, str] = {}
        unified = RecipeUnificationMode.DISABLED
        for mod in mods:
            if not mod.name.casefold().startswith(("kubejs", "almostunified")):
                continue
            base = _normalised_minecraft_mod_base_name(mod.name)
            if base == "almostunified":
                unified = RecipeUnificationMode.EXPECTED_PRESENT
                continue
            for name, addon in recipes.ADDONS.items():
                if base == name or base.startswith(f"{name}-"):
                    addons.setdefault(addon, mod.name)
                    break
        return recipes.RecipeSupport(addons, unified)

    def _kubejs_yuki_log_path(self) -> Path:
        return self.directory / _KUBEJS_SERVER_SCRIPTS_RELATIVE_PATH / _KUBEJS_YUKI_LOG_SCRIPT_NAME

    def _uses_kubejs_event_stream(self) -> bool:
        return (
            bool(self.mods_with_kubejs())
            and self._kubejs_yuki_log_path().is_file()
            and getattr(self, "_kubejs_event_stream_ready", False)
        )

    def _sync_kubejs_scripts(self) -> None:
        recipes.migrate_legacy_data(self.directory)
        status = self.kubejs_recipe_support_status()
        if status is None:
            return
        _sync_bundled_script(self.directory, _KUBEJS_YUKI_LOG_SOURCE_PATH, _KUBEJS_YUKI_LOG_FALLBACK_SOURCE)
        recipes.sync_script(self.directory, status)
        registry = managed_path(self.directory, recipes.REGISTRY_PATH)
        try:
            registry.parent.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            log.warning("Failed to prepare KubeJS item registry at %s: %s", registry, error)
            return
        _sync_bundled_script(
            self.directory, _KUBEJS_YUKI_ITEM_REGISTRY_SOURCE_PATH, _KUBEJS_YUKI_ITEM_REGISTRY_FALLBACK_SOURCE,
        )

    async def _apply_runtime_snapshot(self, runtime: MinecraftRuntimeInfo) -> bool:
        current_runtime = self._runtime
        next_runtime = _overlay_runtime_info(current_runtime, runtime)
        if next_runtime == current_runtime or next_runtime is None:
            return False
        if self.cfg.managed_install:
            log.warning(
                "%s runtime differs from the installed version. Expected %s, observed %s.",
                self.name, current_runtime, next_runtime,
            )
            return False
        mod_cls = _minecraft_mod_class(self.cfg, next_runtime)
        if mod_cls is not _minecraft_mod_class(self.cfg, current_runtime):
            mods, catalog = await run_blocking(self._build_local_mods, mod_cls)
            if catalog is not None:
                await catalog.refresh()
            self.mods, self.mod_catalog = mods, catalog
        self._runtime = next_runtime
        self.cfg.version = next_runtime.version
        self.persist_instance_config_overrides()
        return True

    def _rcon_endpoint(self) -> tuple[str, int]:
        port = self._server_properties.rcon_port if self._server_properties else None
        return self.cfg.api_host or "localhost", self.cfg.api_port or port or DEFAULT_MINECRAFT_RCON_PORT

    def _rcon_client(self) -> RconClient:
        return RconClient(self.check_running, self._rcon_port, host=self._rcon_host, label=f"minecraft:{self.name}")

    async def _refresh_rcon(self) -> None:
        """Keep a live relay on its original endpoint until the server restarts."""
        self._server_properties = await run_blocking(_load_server_properties_for_port_claims, self._file_settings)
        endpoint = self._rcon_endpoint()
        if endpoint != (self._rcon_host, self._rcon_port):
            await self._relay.teardown()
            self._rcon_host, self._rcon_port = endpoint
            self._relay = self._rcon_client()

    async def start(self) -> bool:
        log.info(f"{__name__}.start")
        self.clear_runtime_fault()
        self._server_ready.clear()
        self._kubejs_event_stream_ready = False
        await run_blocking(self._sync_kubejs_scripts)
        await self._refresh_rcon()
        log.info(
            "Minecraft config for %s: server_properties=%s exists=%s rcon_host=%s rcon_port=%s "
            "file_enable_rcon=%s file_rcon_port=%s file_max_players=%s password_match=%s",
            self.name,
            self._file_settings,
            self._file_settings.exists(),
            self._rcon_host,
            self._rcon_port,
            self._server_properties.enable_rcon if self._server_properties else None,
            self._server_properties.rcon_port if self._server_properties else None,
            self._server_properties.max_players if self._server_properties else None,
            _describe_password_match(self._server_properties.rcon_password if self._server_properties else None),
        )
        if self._server_properties and self._server_properties.enable_rcon is False:
            log.warning(
                "%s has enable-rcon=false in %s; player count will not work until RCON is enabled.",
                self.name,
                self._file_settings,
            )
        if (
            self._server_properties
            and self._server_properties.rcon_port is not None
            and self._server_properties.rcon_port != self._rcon_port
        ):
            log.warning(
                "%s RCON port mismatch: configured_port=%s server_properties_port=%s",
                self.name,
                self._rcon_port,
                self._server_properties.rcon_port,
            )
        await self._std_launch()

        await self._start_runtime()
        return True

    async def _start_readers(self) -> None:
        await self._check_startup_process()
        self._players.reset_session()
        if self.process and self.process.stdout:
            log.debug(f"{self.name} Tailing: Process")
            self._tail = Tailer(self.check_running, self.process.stdout, self.file_stdout)
        elif self.server_log:
            log.debug(f"{self.name} Tailing: server log")
            self._tail = Tailer(self.check_running, self.server_log, self.file_stdout)
        else:
            raise SystemError("No Log to be passed to Tailer")
        await self._tail.start(self._tail_machers, wait_for_app=False)

    async def _wait_for_startup_ready(self) -> None:
        await self.wait_for_ready_event(
            self._server_ready,
            timeout_seconds=900.0,
            ready_label="server readiness",
        )
        await self._relay.setup()
        # Minecraft writes its defaults and can first identify its version during startup.
        if self.settings is not None:
            try:
                await run_blocking_owned(self.settings.refresh_from_disk, force=True)
            except (OSError, SettingsConflictError) as error:
                log.warning("%s could not refresh settings after startup: %s", self.name, error)

    async def stop(self) -> bool:
        self.clear_runtime_fault()
        try:
            await self._stop_runtime_services()
            if await self._request_graceful_process_stop():
                return False
            await self._terminate()
            return True
        finally:
            await self._close_runtime_io()

    async def _request_graceful_process_stop(self) -> bool:
        async def shutdown(_process: Popen[str]) -> None:
            # Cancelling an active player poll can close the socket. send() reconnects on demand.
            await _request_graceful_stop(self)
            # Older servers can wait for the RCON client to disconnect before exiting.
            await self._relay.teardown()

        try:
            return await self._request_async_process_exit(shutdown)
        except RuntimeError as exc:
            log.warning("%s could not request shutdown over RCON: %s", self.name, exc)
            return False

    async def kill(self) -> bool:
        self.clear_runtime_fault()
        return await super().kill()

    async def player_count(self):
        return await self._players.count()

    def connected_player_names(self) -> tuple[str, ...]:
        return self._players.connected_player_names()

    @property
    def online_mode(self) -> bool:
        return self._server_properties is not None and self._server_properties.online_mode

    def session_profiles(self) -> tuple[PlayerProfile, ...]:
        return self._players.session_profiles()

    async def current_player_names(self) -> frozenset[str]:
        snapshot = await self._players.fetch_snapshot()
        if snapshot is None or len(snapshot.players) != snapshot.online or not all(map(is_player_name, snapshot.players)):
            raise SettingsConflictError("Cannot check connected players. Try again.")
        return snapshot.players

    async def send_access_command(self, command: str) -> None:
        await self._relay.send(command)


class Receiver(AM_Receiver):
    def __init__(self, app: Minecraft) -> None:
        super().__init__()
        self.app = app

    async def send(self, payload: App_Bound):
        base_content = payload.content_for_app(self.app) if hasattr(payload, "content_for_app") else payload.content
        content = OutboundRelayFormatter.format_payload(
            payload,
            RelayOutboundFormatOptions(
                base_content=base_content,
                link_renderer=_render_minecraft_link,
                file_renderer=_render_minecraft_file,
                reference_renderer=render_plain_reference_prefix,
            ),
        )
        log.debug("Receiver.formatted_content=%r | %s", content, payload)

        colour = "white"
        json_obj = {
            "text": f"<{payload.alias}> {content} ",
            "color": colour,
        }
        txt = f"tellraw @a {json.dumps(json_obj)}\n"
        await self.app._relay.send(txt)


class Matchers:
    def __init__(self, app: Minecraft):
        self.app = app
        app._tail_machers.add(self.match_runtime)
        app._tail_machers.add(self.match_crash)
        app._tail_machers.add(self.match_kubejs_script_loaded)
        app._tail_machers.add(self.match_kubejs_event)
        app._tail_machers.add(self.match_ready)
        app._tail_machers.add(self.match_uuid)
        app._tail_machers.add(self.match_chat)
        app._tail_machers.add(self.match_advancement)
        app._tail_machers.add(self.match_death)
        app._tail_machers.add(self.match_join)
        app._tail_machers.add(self.match_left)

    @staticmethod
    def _deCICodeify(match: re.Match[str]) -> str:
        parsed = ChatImageCode.parse(match.group("body"))
        if parsed is None:
            return match.group(0)
        return parsed.to_markdown()

    async def match_runtime(self, line: str) -> None:
        runtime = _runtime_info_from_log_line(line)
        if runtime is None:
            return
        if await self.app._apply_runtime_snapshot(runtime):
            loader_value = None
            if self.app.cfg.version is not None:
                loader_value = self.app.cfg.version.loader
                if self.app.cfg.version.framework is not None and loader_value is not None:
                    loader_value = f"{loader_value} {self.app.cfg.version.framework}"
            log.info(
                "%s detected Minecraft runtime: version=%s loader=%s",
                self.app.name,
                self.app.cfg.version.semantic_main if self.app.cfg.version is not None else None,
                loader_value,
            )

    async def match_crash(self, line: str) -> None:
        summary = _minecraft_crash_summary_from_log_line(line)
        if summary is None:
            return
        if self.app.record_runtime_fault(kind=AppRuntimeFaultKind.CRASH, summary=summary):
            log.warning("%s detected Minecraft crash signal: %s", self.app.name, summary)

    async def match_kubejs_script_loaded(self, line: str) -> None:
        if _KUBEJS_SCRIPT_LOADED_RE.search(line) is None:
            return
        if not self.app.mods_with_kubejs():
            return
        self.app._kubejs_event_stream_ready = True

    async def match_kubejs_event(self, line: str) -> None:
        if not self.app._uses_kubejs_event_stream():
            return
        event = _parse_kubejs_event(line)
        if event is None:
            return
        self.app._players.note_uuid(event.player, event.uuid or "")
        if event.event_type is KubeJsEventType.PLAYER_JOIN:
            self.app._players.note_join(event.player, source=RelayNoticeSource.APP_LOG)
            return
        if event.event_type is KubeJsEventType.PLAYER_LEAVE:
            self.app._players.note_leave(event.player, source=RelayNoticeSource.APP_LOG)
            return
        if event.event_type is KubeJsEventType.CHAT:
            assert event.message is not None
            content = event.message
            if "CICode" in content:
                content = CICODE_RE.sub(self._deCICodeify, content).strip()
            if not content or content.startswith(self.app.cfg.chat_ignore_symbol):
                return
            DC_Relay.add(
                DC_Bound(
                    self.app,
                    content,
                    event.player,
                    player_avatar_uri=self._player_avatar_uri(event.player),
                )
            )
            return
        return

    async def match_chat(self, line: str):
        if self.app._uses_kubejs_event_stream():
            return
        if match := CHAT_RE.match(line):
            player, content = match.groups()
            if content and "CICode" in content:
                content = CICODE_RE.sub(self._deCICodeify, content).strip()
            if content and not content.startswith(self.app.cfg.chat_ignore_symbol):
                DC_Relay.add(
                    DC_Bound(
                        self.app,
                        content,
                        player,
                        player_avatar_uri=self._player_avatar_uri(player),
                    )
                )

    async def match_advancement(self, line: str):
        if not self.app.cfg.relay_advancements:
            return
        if match := ADVANCEMENT_RE.match(line):
            player = match.group("player")
            raw_kind = match.group("kind")
            _validate_advancement_kind(raw_kind)
            advancement_type = self.app.relay_advancement_term
            advancement_title = match.group("title").strip()
            app_friendly = getattr(self.app, "friendly", self.app.name)
            notice = GameProgressNotice(
                progress_kind=_minecraft_progress_kind(raw_kind),
                label=advancement_type,
                title=advancement_title,
                source=RelayNoticeSource.APP_LOG,
            )
            embed_spec = notice_embed_spec(notice, app_name=app_friendly, author_name=player)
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
                    f"{advancement_type}: {advancement_title}",
                    player,
                    relay_embed=relay_embed,
                    notice=notice,
                    player_avatar_uri=self._player_avatar_uri(player),
                )
            )

    async def match_death(self, line: str):
        if self.app.relay_notice_player_death_enabled is False:
            return
        if match := DEATH_RE.match(line):
            player, content = match.groups()
            content = _resolve_minecraft_death_mentions(content, app=self.app)
            notice = GameDeathNotice(
                death_kind=GameDeathKind.UNKNOWN,
                detail_text=content,
                source=RelayNoticeSource.APP_LOG,
            )
            DC_Relay.add(
                DC_Bound(
                    self.app,
                    content,
                    player,
                    notice=notice,
                    player_avatar_uri=self._player_avatar_uri(player),
                )
            )

    async def match_uuid(self, line: str) -> None:
        if match := UUID_RE.search(line):
            players = getattr(self.app, "_players", None)
            note_uuid = getattr(players, "note_uuid", None)
            if callable(note_uuid):
                note_uuid(match.group("name"), match.group("uuid"))

    async def match_join(self, line: str):
        if self.app._uses_kubejs_event_stream():
            return
        if match := JOIN_RE.match(line):
            player = match.group(1)
            self.app._players.note_join(player, source=RelayNoticeSource.APP_LOG)

    async def match_left(self, line: str):
        if self.app._uses_kubejs_event_stream():
            return
        if match := LEAVE_RE.match(line):
            player = match.group(1)
            self.app._players.note_leave(player, source=RelayNoticeSource.APP_LOG)

    async def match_ready(self, line: str):
        if READY_RE.search(line):
            if not self.app._server_ready.is_set():
                log.info("%s matched Minecraft ready line: %s", self.app.name, line)
                self.app._server_ready.set()

    def _player_avatar_uri(self, player: str) -> str | None:
        players = getattr(self.app, "_players", None)
        avatar_uri = getattr(players, "avatar_uri", None)
        if not callable(avatar_uri):
            return None
        return cast(str | None, avatar_uri(player))


class Players:
    def __init__(self, app: Minecraft):
        self.app = app
        self._players_task: asyncio.Task[None] | None = None
        self._running = False
        self._online: int | None = None
        self._max: int | None = None
        self._players: set[str] = set()
        self._player_uuids: dict[str, str] = {}
        self._logged_empty_response = False
        self._logged_unrecognised_response = False

    def reset_session(self) -> None:
        """Clear the previous session before the log reader can report new joins."""
        self._online = None
        self._max = None
        self._players.clear()
        self._player_uuids.clear()
        self._logged_empty_response = False
        self._logged_unrecognised_response = False

    async def start(self) -> None:
        if self._players_task and not self._players_task.done():
            return
        self._running = True
        self._players_task = asyncio.create_task(self._listplayers())

    async def stop(self) -> None:
        self._running = False
        task, self._players_task = self._players_task, None
        await self.app._cancel_background_task(task, label="player poll task")
        self.reset_session()

    async def _listplayers(self):
        while self._running:
            await asyncio.sleep(1)
            snapshot = await self.fetch_snapshot()
            if snapshot is None:
                continue
            if not config.SILENT_DEBUG:
                log.debug("List Return: %s", snapshot)
            self._apply_snapshot(snapshot)
            await self._reconcile_players(set(snapshot.players))

    async def count(self) -> tuple[int, int] | None:
        if not config.SILENT_DEBUG:
            log.debug(f"Player.count={self._online}/{self._max}")
        if self._online is not None and self._max is not None:
            return (self._online, self._max)
        if not self.app.is_started:
            if not config.SILENT_DEBUG:
                log.debug("%s player count requested before startup completed.", self.app.name)
            return None
        snapshot = await self.fetch_snapshot()
        if snapshot is None:
            return None
        self._apply_snapshot(snapshot)
        return (snapshot.online, snapshot.maximum)

    @staticmethod
    def parse_count_response(text: str) -> tuple[int, int] | None:
        snapshot = Players.parse_list_response(text)
        if snapshot is None:
            return None
        return (snapshot.online, snapshot.maximum)

    @staticmethod
    def parse_list_response(text: str) -> PlayerListSnapshot | None:
        summary = text.split(":", 1)[0].strip()
        if match := PLAYER_LIST_COUNT_RE.search(summary):
            online = int(match.group("online"))
            maximum = int(match.group("max"))
        elif match := PLAYER_LIST_FALLBACK_RE.search(summary):
            online = int(match.group("online"))
            maximum = int(match.group("max"))
        else:
            return None

        player_text = text.split(":", 1)[1].strip() if ":" in text else ""
        players = frozenset(player.strip() for player in player_text.split(",") if player.strip())
        return PlayerListSnapshot(
            online=online,
            maximum=maximum,
            players=players,
        )

    async def fetch_snapshot(self) -> PlayerListSnapshot | None:
        try:
            response = await self.app._relay.send("list")
        except Exception as xcp:
            log.warning("%s player list query failed: %s", self.app.name, xcp)
            return None
        if not response:
            if not self._logged_empty_response:
                log.warning("%s returned an empty response to the Minecraft `list` command.", self.app.name)
                self._logged_empty_response = True
            if not config.SILENT_DEBUG:
                log.debug("%s returned an empty response to the Minecraft `list` command.", self.app.name)
            return None
        if not config.SILENT_DEBUG:
            log.debug("%s raw Minecraft `list` response: %r", self.app.name, response)
        snapshot = self.parse_list_response(response)
        if snapshot is None and not self._logged_unrecognised_response:
            log.warning("%s returned an unrecognised Minecraft player list response: %r", self.app.name, response)
            self._logged_unrecognised_response = True
        elif snapshot is not None and not config.SILENT_DEBUG:
            log.debug(
                "%s parsed Minecraft player snapshot: online=%s maximum=%s players=%s",
                self.app.name,
                snapshot.online,
                snapshot.maximum,
                sorted(snapshot.players),
            )
        return snapshot

    def _apply_snapshot(self, snapshot: PlayerListSnapshot) -> None:
        self._online = snapshot.online
        self._max = snapshot.maximum
        self._logged_empty_response = False
        self._logged_unrecognised_response = False

    async def _reconcile_players(self, players: set[str]) -> None:
        joins = players.difference(self._players)
        leaves = self._players.difference(players)

        for player in sorted(leaves):
            self.note_leave(player)
        for player in sorted(joins):
            self.note_join(player)

    def note_join(self, player: str, *, source: RelayNoticeSource = RelayNoticeSource.APP_POLL) -> None:
        if player in self._players:
            return
        self._players.add(player)
        if self.app.relay_notice_player_joined_enabled is False:
            return
        relay_player_id = _resolve_minecraft_player_user_id(player, app=self.app)
        notice = self.app.player_session_notice(action=PlayerSessionAction.JOINED, source=source)
        app_friendly = getattr(self.app, "friendly", self.app.name)
        DC_Relay.add(
            DC_Bound(
                self.app,
                render_notice_text(notice, author_name=player, app_name=app_friendly),
                player,
                notice=notice,
                player_id=relay_player_id,
                player_avatar_uri=self.avatar_uri(player),
            )
        )

    def note_leave(self, player: str, *, source: RelayNoticeSource = RelayNoticeSource.APP_POLL) -> None:
        if player not in self._players:
            return
        relay_player_id = _resolve_minecraft_player_user_id(player, app=self.app)
        self._players.discard(player)
        if self.app.relay_notice_player_left_enabled is False:
            return
        notice = self.app.player_session_notice(action=PlayerSessionAction.LEFT, source=source)
        app_friendly = getattr(self.app, "friendly", self.app.name)
        DC_Relay.add(
            DC_Bound(
                self.app,
                render_notice_text(notice, author_name=player, app_name=app_friendly),
                player,
                notice=notice,
                player_id=relay_player_id,
                player_avatar_uri=self.avatar_uri(player),
            )
        )

    @staticmethod
    def _player_key(player: str) -> str:
        return player.strip().casefold()

    def note_uuid(self, player: str, player_uuid: str) -> None:
        normalised_player = player.strip()
        normalised_uuid = player_uuid.strip().lower()
        if not normalised_player or not normalised_uuid:
            return
        self._player_uuids[self._player_key(normalised_player)] = normalised_uuid

    def has_seen(self, player: str) -> bool:
        player_key = self._player_key(player)
        if not player_key:
            return False
        if any(self._player_key(seen_player) == player_key for seen_player in self._players):
            return True
        return player_key in self._player_uuids

    def _cached_profile_uuid(self, player: str) -> str | None:
        name_cache = getattr(self.app, "name_cache", None)
        resolve_game_alias_to_id = getattr(name_cache, "resolve_game_alias_to_id", None)
        get_game_uuid = getattr(name_cache, "get_game_uuid", None)
        scope = getattr(self.app, "scope", None)
        if not callable(resolve_game_alias_to_id) or not callable(get_game_uuid) or not isinstance(scope, str):
            return None
        user_id = cast(int | None, resolve_game_alias_to_id(player, scope))
        if user_id is None:
            return None
        return cast(str | None, get_game_uuid(user_id, scope))

    def avatar_uri(self, player: str) -> str | None:
        normalised_player = player.strip()
        if not normalised_player or normalised_player.casefold() == "system":
            return None
        identifier = self._player_uuids.get(self._player_key(normalised_player))
        if identifier is None:
            identifier = self._cached_profile_uuid(normalised_player)
        if identifier is None:
            if not is_player_name(normalised_player):
                return None
            identifier = normalised_player
        return _mc_heads_avatar_uri(identifier)

    def connected_player_names(self) -> tuple[str, ...]:
        return tuple[str, ...](sorted(self._players, key=str.casefold))

    def session_profiles(self) -> tuple[PlayerProfile, ...]:
        return tuple(
            PlayerProfile.model_validate({"name": name, "uuid": uuid})
            for name in self.connected_player_names() if (uuid := self._player_uuids.get(self._player_key(name)))
        )


class Activities:
    def __init__(self, app: Minecraft):
        self.app = app
        self._time_task: asyncio.Task[None] | None = None
        self._running = False
        self.providers: list[AppActivityProvider[Minecraft]] = [Provider_Day(app)]
        self.app.set_activity_providers(self.providers)
        self.tasks: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        self.tasks = {task for task in self.tasks if not task.done()}
        if self.tasks:
            return
        self._running = True
        self.app.register_enabled_activity_providers()
        for prov in self.providers:
            self.tasks.update(asyncio.create_task(func()) for func in prov.task_funcs)

    async def stop(self) -> None:
        self._running = False
        self.app.deregister_activity_providers()
        tasks = tuple(self.tasks)
        self.tasks.clear()
        for task in tasks:
            await self.app._cancel_background_task(task, label="activity task")


class Provider_Day(AppActivityProvider[Minecraft]):
    metadata = AppActivityProviderMetadata(provider_id="day", label="Day Counter")

    def __init__(self, app: Minecraft):
        super().__init__(app)
        self._day: int | None = None
        self.task_funcs = (self._get_time,)

    async def get(self) -> str | None:
        return f"D{self._day}" if self._day is not None else None

    async def _get_time(self) -> None:
        while True:
            await asyncio.sleep(10)
            text = await self.app._relay.send("time query gametime")
            if text and (match := _GAME_TIME_RE.fullmatch(text.strip())):
                self._day = int(match["ticks"]) // _TICKS_PER_DAY


APP_REGISTRATION = AppRegistration(
    app_type=Minecraft,
    template=AppInstanceTemplate(
        mods_dir="{WD}/mods",
        client_mods_dir="{WD}/mods",
        client_overrides_dir="{WD}/client-overrides",
        join_port=DEFAULT_MINECRAFT_SERVER_PORT,
        native_releases=install_releases,
        validate_install_request=validate_install_request,
        inherit_instance_settings=False,
    ),
)


# AiviA APasz
