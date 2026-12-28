import asyncio
import contextlib
import json
import logging
import os
import re
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType
from typing import ClassVar, Final, Literal, cast

import hikari

import config
from _async_utils import run_blocking
from _discord import DC_Bound, DC_Relay
from _file import atomic_write_files
from _security import Power_Level
from apps._app import (
    App,
    AppPortClaim,
    AppRuntimeFault,
    AppRuntimeFaultCode,
    AppRuntimeFaultKind,
    signal_app_process,
    tcp_udp_port_claims,
)
from apps._config import App_Config, AppVersion, ClientPackConfig, ModPageLink, ModPlacement, ModType, SteamUpdatePreset
from apps._config_files import AppConfigFileRoot
from apps._config_models import AppConfigFileKind, ConfigRootMode
from apps._installation_models import AppInstallInput, AppInstanceCreateRequest, AppInstanceTemplate
from apps._mod import Mod
from apps._mod_catalog import (
    ModInventoryEntry,
    ModReference,
    ModSourceKind,
    ModSourceStatus,
)
from apps._save_models import SaveFormat, SavePolicy, SaveKind
from apps._save_transactions import require_save_path
from apps._save_storage import PreparedSave, file_import
from apps._save_files import (
    AppSaveRoot,
    AppSaveRootMode,
)
from apps._settings import (
    SERVER_ACCESS_GROUP_LABEL,
    App_Settings,
    BoolSettingSpec,
    IntSettingSpec,
    Setting,
    Setting_Group,
    Setting_Label,
    StringSettingSpec,
    watch_settings_files,
)
from apps._steam import SteamGameServerLoginTokenStatus, normalise_steam_game_server_login_token
from apps._tailer import Tailer
from apps._updater import SteamCmd_Update_Manager
from apps._workshop_models import workshop_url
from config import Activity_Manager
from relay_notices import (
    PlayerSessionAction,
    RelayNoticeSource,
    render_notice_text,
)

log = logging.getLogger(__name__)

_SCS_DATA_HOME_DIRECTORY_NAME: Final[str] = "home_data"
_SCS_SERVER_CONFIG_FILENAME: Final[str] = "server_config.sii"
_SCS_SERVER_LOG_FILENAME: Final[str] = "server.log.txt"
_SCS_SERVER_PACKAGE_CONFIG_FILENAME: Final[str] = "server_packages.sii"
_SCS_SERVER_PACKAGE_DATA_FILENAME: Final[str] = "server_packages.dat"
_SCS_SERVER_PACKAGE_CONFIG_ROOT_ID: Final[str] = "server-packages-config"
_SCS_SERVER_PACKAGE_DATA_ROOT_ID: Final[str] = "server-packages-data"
_SCS_SERVER_PACKAGE_CONFIG_ROOT_LABEL: Final[str] = "Server packages config (.sii)"
_SCS_SERVER_PACKAGE_DATA_ROOT_LABEL: Final[str] = "Server packages data (.dat)"
_SCS_SERVER_LOGON_TOKEN_FIELD: Final[str] = "server_logon_token"
_SCS_INITIAL_CONFIG_WAIT_SECONDS: Final[float] = 20.0
_SCS_INITIAL_CONFIG_POLL_SECONDS: Final[float] = 0.1
_SCS_INITIAL_PROCESS_STOP_WAIT_SECONDS: Final[float] = 5.0
_SCS_CONNECTION_PORT_FIELD: Final = "connection_dedicated_port"
_SCS_QUERY_PORT_FIELD: Final = "query_dedicated_port"
_SCS_SERVER_PORT_FIELDS: Final = (_SCS_CONNECTION_PORT_FIELD, _SCS_QUERY_PORT_FIELD)
_SCS_SHORT_TEXT_MAX_LENGTH: Final[int] = 63
_SCS_WELCOME_MESSAGE_MAX_LENGTH: Final[int] = 127
_SCS_SERVER_CONFIG_ASSIGNMENT_RE = re.compile(
    r"^\s*(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s*:(?P<value>.*)$"
)
_SCS_SERVER_CONFIG_BARE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_SCS_PACKAGE_UNIT_RE = re.compile(
    r"(?P<kind>server_packages_info|server_mod_detail)\s*:\s*(?P<name>[\w.]+)\s*\{"
)
_SCS_PACKAGE_FIELD_RE = re.compile(r"(?P<key>\w+(?:\[\d+\])?)\s*:\s*(?P<value>.+)")
_SCS_STRING_TOKEN_RE = re.compile(
    r'(?P<literal>[^"\\]+)|\\x(?P<byte>[0-9a-fA-F]{2})|\\(?P<escape>[\\"nrt])'
)
_SCS_STRING_ESCAPES: Final[Mapping[str, bytes]] = MappingProxyType(
    {"n": b"\n", "r": b"\r", "t": b"\t", '"': b'"', "\\": b"\\"}
)
_SCS_LOG_TIMESTAMP_PATTERN: Final[str] = r"(?:(?P<timestamp>\d+:\d{2}:\d{2}\.\d+)\s*:\s*)?"
_SCS_PLAYER_SESSION_PATTERN: Final[str] = r"(?P<player>.*?\S)\s+(?P<action>connected|disconnected)"
_SCS_CHAT_SESSION_WAIT: Final[timedelta] = timedelta(milliseconds=250)
_SCS_GAME_VERSION_RE = re.compile(
    rf"^{_SCS_LOG_TIMESTAMP_PATTERN}\[MP\]\s+Game version:\s*(?P<version>\S+)\s*$",
    re.IGNORECASE,
)
_SCS_PACKSET_VERSION_RE = re.compile(
    rf"^{_SCS_LOG_TIMESTAMP_PATTERN}\[ufs\]\s+Loaded pack set version\s+(?P<version>\S+)",
    re.IGNORECASE,
)
_SCS_GSLT_EXPIRED_RE = re.compile(
    r"(?:\*{3}\s*ERROR\s*\*{3}\s*:\s*)?"
    r"\[(?:SERVICES|MP)\]\s*(?:Error:\s*)?Steam log on failed\s*-\s*code\s+106\s*\.\s*",
    re.IGNORECASE,
)
_SCS_PLAYER_SESSION_RE = re.compile(
    rf"^{_SCS_LOG_TIMESTAMP_PATTERN}\[MP\]\s+(?!\[Chat\]\s)"
    rf"{_SCS_PLAYER_SESSION_PATTERN},\s*client_id\s*=\s*\d+(?:\s+.*)?$",
    re.IGNORECASE,
)
_SCS_CHAT_RE = re.compile(
    rf"^{_SCS_LOG_TIMESTAMP_PATTERN}\[MP\]\s+\[Chat\]\s(?P<message>.*)$",
    re.IGNORECASE,
)
_SCS_CHAT_PLAYER_SESSION_RE = re.compile(rf"{_SCS_PLAYER_SESSION_PATTERN}\s*", re.IGNORECASE)

# English quick replies from locale/en_gb/localization.sui, shared by ETS2 and ATS 1.62.
_SCS_QUICK_REPLIES: Final[Mapping[str, str]] = MappingProxyType(
    {
        "@@qr_dire_001@@": "Left.",
        "@@qr_dire_002@@": "Right.",
        "@@qr_dire_003@@": "Straight on.",
        "@@qr_dire_004@@": "Turn around.",
        "@@qr_dire_005@@": "Wrong way!",
        "@@qr_dire_006@@": "Slow down.",
        "@@qr_dire_007@@": "Stop.",
        "@@qr_conv_001@@": "Let me go first!",
        "@@qr_conv_002@@": "I'm following!",
        "@@qr_conv_003@@": "Follow me.",
        "@@qr_conv_004@@": "Let's take a break.",
        "@@qr_conv_005@@": "Wait for me please!",
        "@@qr_conv_006@@": "Check behind!",
        "@@qr_conv_007@@": "I'll find the job!",
        "@@qr_soci_001@@": "Let's do this!",
        "@@qr_soci_002@@": "Ready?",
        "@@qr_soci_003@@": "Ready!",
        "@@qr_soci_004@@": "One more delivery?",
        "@@qr_soci_005@@": "Group photo?",
        "@@qr_soci_006@@": "Emergency stop!",
        "@@qr_soci_007@@": "Be right back.",
        "@@qr_serv_001@@": "Going to service!",
        "@@qr_serv_002@@": "Repairs needed.",
        "@@qr_serv_003@@": "I'm going to upgrade.",
        "@@qr_serv_004@@": "Out of fuel.",
        "@@qr_serv_005@@": "Crashed!",
        "@@qr_serv_006@@": "Let's stop for fuel.",
        "@@qr_serv_007@@": "Let's stop at the service.",
        "@@qr_reac_001@@": "Yes!",
        "@@qr_reac_002@@": "No.",
        "@@qr_reac_003@@": "Okay.",
        "@@qr_reac_004@@": "No problem.",
        "@@qr_reac_005@@": "Sure.",
        "@@qr_reac_006@@": "Sorry!",
        "@@qr_reac_007@@": "Oops!",
        "@@qr_comp_001@@": "Thanks!",
        "@@qr_comp_002@@": "Good job!",
        "@@qr_comp_003@@": "Good driving!",
        "@@qr_comp_004@@": "Nice truck!",
        "@@qr_comp_005@@": "Nice trailer!",
        "@@qr_comp_006@@": "Nice paint job!",
        "@@qr_comp_007@@": "Cool accessories!",
        "@@qr_gree_001@@": "Hi!",
        "@@qr_gree_002@@": "Welcome.",
        "@@qr_gree_003@@": "Good to see you!",
        "@@qr_gree_004@@": "Happy journey!",
        "@@qr_gree_005@@": "See you!",
        "@@qr_gree_006@@": "I'm going to go now.",
        "@@qr_gree_007@@": "I'm done for today.",
    }
)

SCS_DEFAULT_CONNECTION_PORT: Final[int] = 27015


@dataclass(frozen=True, slots=True)
class ScsTruckSimulatorProfile:
    """The product-specific details shared by SCS dedicated-server integrations."""

    scope: str
    display_name: str
    abbreviation: str
    server_home_directory_name: str
    process_name: str
    steam_game_app_id: int
    steam_dedicated_server_app_id: int
    manage_embed_color: int

    def __post_init__(self) -> None:
        if not self.scope.isidentifier() or self.scope != self.scope.casefold():
            raise ValueError("SCS truck simulator scope must be a lowercase Python identifier.")
        for field_name, value in (
            ("display name", self.display_name),
            ("abbreviation", self.abbreviation),
            ("server home directory name", self.server_home_directory_name),
            ("process name", self.process_name),
        ):
            if not value.strip():
                raise ValueError(f"SCS truck simulator {field_name} must not be blank.")
        for field_name, value in (
            ("Steam game app ID", self.steam_game_app_id),
            ("Steam dedicated-server app ID", self.steam_dedicated_server_app_id),
        ):
            if type(value) is not int or value <= 0:
                raise ValueError(f"SCS truck simulator {field_name} must be a positive integer.")
        if type(self.manage_embed_color) is not int or not 0 <= self.manage_embed_color <= 0xFFFFFF:
            raise ValueError("SCS truck simulator embed colour must be an RGB integer.")


ETS2_PROFILE: Final[ScsTruckSimulatorProfile] = ScsTruckSimulatorProfile(
    scope="ets",
    display_name="Euro Truck Simulator 2",
    abbreviation="ETS2",
    server_home_directory_name="Euro Truck Simulator 2",
    process_name="eurotrucks2_server",
    steam_game_app_id=227300,
    steam_dedicated_server_app_id=1948160,
    manage_embed_color=0x2563EB,
)
ATS_PROFILE: Final[ScsTruckSimulatorProfile] = ScsTruckSimulatorProfile(
    scope="ats",
    display_name="American Truck Simulator",
    abbreviation="ATS",
    server_home_directory_name="American Truck Simulator",
    process_name="amtrucks_server",
    steam_game_app_id=270880,
    steam_dedicated_server_app_id=2239530,
    manage_embed_color=0xB91C1C,
)
SCS_TRUCK_SIMULATOR_PROFILES_BY_SCOPE: Final[Mapping[str, ScsTruckSimulatorProfile]] = MappingProxyType(
    {
        ETS2_PROFILE.scope: ETS2_PROFILE,
        ATS_PROFILE.scope: ATS_PROFILE,
    }
)


def scs_steam_update_preset(profile: ScsTruckSimulatorProfile) -> SteamUpdatePreset:
    """Build the SteamCMD update preset for an SCS dedicated server profile."""

    return SteamUpdatePreset(app_id=profile.steam_dedicated_server_app_id)


@dataclass(frozen=True, slots=True)
class _ScsServerConfigAssignment:
    index: int
    key: str
    prefix: str
    value_text: str
    suffix: str
    line_ending: str


@dataclass(frozen=True, slots=True)
class _ScsServerConfigBlockLocation:
    opening_line_index: int
    closing_line_index: int
    closing_column: int


@dataclass(frozen=True, slots=True)
class ScsServerNetworkPorts:
    """The physical listener ports configured for one SCS dedicated server."""

    connection_port: int
    query_port: int


def scs_data_home(directory: Path) -> Path:
    """Return the XDG data home isolated inside an app installation."""

    return directory.absolute() / _SCS_DATA_HOME_DIRECTORY_NAME


def scs_server_home(directory: Path, *, profile: ScsTruckSimulatorProfile) -> Path:
    return scs_data_home(directory) / profile.server_home_directory_name


def scs_server_config_path(directory: Path, *, profile: ScsTruckSimulatorProfile) -> Path:
    return scs_server_home(directory, profile=profile) / _SCS_SERVER_CONFIG_FILENAME


def scs_server_log_path(directory: Path, *, profile: ScsTruckSimulatorProfile) -> Path:
    return scs_server_home(directory, profile=profile) / _SCS_SERVER_LOG_FILENAME


def scs_server_package_paths(directory: Path, *, profile: ScsTruckSimulatorProfile) -> tuple[Path, Path]:
    server_home = scs_server_home(directory, profile=profile)
    return (
        server_home / _SCS_SERVER_PACKAGE_CONFIG_FILENAME,
        server_home / _SCS_SERVER_PACKAGE_DATA_FILENAME,
    )


def scs_launch_environment(directory: Path) -> dict[str, str]:
    return {"XDG_DATA_HOME": str(scs_data_home(directory))}


def scs_server_log_file_template(profile: ScsTruckSimulatorProfile) -> str:
    """Return the instance-config template for the server's primary log."""

    return (
        f"{{WD}}/{_SCS_DATA_HOME_DIRECTORY_NAME}/"
        f"{profile.server_home_directory_name}/{_SCS_SERVER_LOG_FILENAME}"
    )


def resolve_scs_connection_port(*, profile: ScsTruckSimulatorProfile, port: int | None) -> int:
    resolved_port = SCS_DEFAULT_CONNECTION_PORT if port is None else port
    if type(resolved_port) is not int:
        raise TypeError(f"{profile.abbreviation} connection port must be an integer.")
    if not 1 <= resolved_port < 65535:
        raise ValueError(
            f"{profile.abbreviation} connection port must be between 1 and 65534 because its query port is one higher."
        )
    return resolved_port


def missing_scs_server_package_names(
    *,
    directory: Path,
    profile: ScsTruckSimulatorProfile,
) -> tuple[str, ...]:
    return tuple(
        path.name for path in scs_server_package_paths(directory, profile=profile) if not _is_nonempty_regular_file(path)
    )


def _scs_port_updates(profile: ScsTruckSimulatorProfile, port: int | None) -> dict[str, str]:
    connection = resolve_scs_connection_port(profile=profile, port=port)
    return {
        _SCS_CONNECTION_PORT_FIELD: str(connection),
        _SCS_QUERY_PORT_FIELD: str(connection + 1),
    }


def configure_scs_server_ports(
    *,
    config_path: Path,
    connection_port: int | None,
    profile: ScsTruckSimulatorProfile,
) -> None:
    """Set the dedicated connection/query port pair in a generated SCS config."""
    _write_scs_server_config_fields(
        config_path=config_path, profile=profile, updates=_scs_port_updates(profile, connection_port),
    )


async def prepare_scs_server_installation(
    *,
    directory: Path,
    connection_port: int | None,
    profile: ScsTruckSimulatorProfile,
    game_server_login_token: str | None = None,
) -> None:
    """Initialise an SCS dedicated server home, ports, and optional Steam token."""

    updates = _scs_port_updates(profile, connection_port)
    if game_server_login_token is not None:
        token = normalise_steam_game_server_login_token(game_server_login_token)
        updates[_SCS_SERVER_LOGON_TOKEN_FIELD] = _serialise_scs_server_logon_token(token)
    config_path = scs_server_config_path(directory, profile=profile)
    if config_path.exists() and not config_path.is_file():
        raise ValueError(f"{profile.abbreviation} server config path is not a file: {config_path}")
    if not config_path.is_file():
        await _create_scs_server_config(directory=directory, config_path=config_path, profile=profile)
    _write_scs_server_config_fields(config_path=config_path, profile=profile, updates=updates)


async def _create_scs_server_config(
    *,
    directory: Path,
    config_path: Path,
    profile: ScsTruckSimulatorProfile,
) -> None:
    launch_directory = directory / "bin" / "linux_x64"
    launch_script = launch_directory / "server_launch.sh"
    if not launch_script.is_file():
        raise FileNotFoundError(f"{profile.abbreviation} server launcher is missing after SteamCMD install: {launch_script}")

    config_path.parent.mkdir(parents=True, exist_ok=True)
    environment = os.environ.copy()
    environment.update(scs_launch_environment(directory))
    log.info("Creating %s server config: directory=%s data_home=%s", profile.abbreviation, directory, config_path.parent)
    process = await asyncio.create_subprocess_exec(
        "bash",
        launch_script.name,
        cwd=str(launch_directory),
        env=environment,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        deadline = asyncio.get_running_loop().time() + _SCS_INITIAL_CONFIG_WAIT_SECONDS
        while not _scs_server_config_has_dedicated_port_fields(config_path):
            if process.returncode is not None:
                await process.wait()
                break
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError(
                    f"{profile.abbreviation} did not create {config_path.name} within "
                    f"{_SCS_INITIAL_CONFIG_WAIT_SECONDS:.0f}s."
                )
            await asyncio.sleep(_SCS_INITIAL_CONFIG_POLL_SECONDS)
        if not _scs_server_config_has_dedicated_port_fields(config_path):
            raise RuntimeError(
                f"{profile.abbreviation} did not create a usable server configuration during initialisation. "
                "Check the SteamCMD installation and server log."
            )
    finally:
        await _stop_scs_initialisation_process(process)


async def _stop_scs_initialisation_process(process: asyncio.subprocess.Process) -> None:
    # The server may still be running in the group after the launcher exits.
    with contextlib.suppress(ProcessLookupError):
        signal_app_process(process, group=True, force=False)
    try:
        await asyncio.wait_for(process.wait(), timeout=_SCS_INITIAL_PROCESS_STOP_WAIT_SECONDS)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            signal_app_process(process, group=True, force=True)
        await process.wait()


def _split_line_ending(line: str) -> tuple[str, str]:
    content = line.removesuffix("\n").removesuffix("\r")
    return (content, line[len(content) :])


def _parse_scs_server_config_assignment(
    index: int,
    line: str,
    *,
    in_block_comment: bool,
) -> tuple[_ScsServerConfigAssignment | None, bool]:
    content, line_ending = _split_line_ending(line)
    code_content, next_block_comment = _mask_scs_server_config_comments(
        content,
        in_block_comment=in_block_comment,
    )
    match = _SCS_SERVER_CONFIG_ASSIGNMENT_RE.fullmatch(code_content)
    if match is None:
        return None, next_block_comment
    raw_value = match.group("value")
    value_text = raw_value.strip()
    value_start = len(content) - len(raw_value.lstrip())
    suffix = content[value_start + len(value_text):]
    if not value_text:
        # Masking turns a comment after an empty value into leading whitespace.
        comment = content[match.start("value"):].lstrip()
        if comment:
            value_start -= len(comment)
            suffix = f" {comment}"
    return _ScsServerConfigAssignment(
        index=index,
        key=match.group("key").casefold(),
        prefix=content[:value_start],
        value_text=value_text,
        suffix=suffix,
        line_ending=line_ending,
    ), next_block_comment


def _mask_scs_server_config_comments(
    content: str,
    *,
    in_block_comment: bool,
) -> tuple[str, bool]:
    """Mask SII comments while preserving character offsets for rewrites."""

    characters = list(content)
    in_string = False
    escaped = False
    index = 0
    while index < len(content):
        character = content[index]
        next_character = content[index + 1] if index + 1 < len(content) else ""
        if in_block_comment:
            characters[index] = " "
            if character == "*" and next_character == "/":
                characters[index + 1] = " "
                index += 2
                in_block_comment = False
                continue
            index += 1
            continue
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            index += 1
            continue
        if character == '"':
            in_string = True
            index += 1
            continue
        if character == "#" or (character == "/" and next_character == "/"):
            characters[index:] = " " * (len(content) - index)
            break
        if character == "/" and next_character == "*":
            characters[index] = " "
            characters[index + 1] = " "
            index += 2
            in_block_comment = True
            continue
        index += 1
    return "".join(characters), in_block_comment


def _parse_scs_server_config_string(raw_value: str) -> str:
    if not raw_value:
        return ""
    if not raw_value.startswith('"'):
        if '"' in raw_value:
            raise ValueError("SCS server config text value has an invalid quote.")
        return raw_value
    try:
        parsed_value: object = cast(object, json.loads(raw_value))
    except json.JSONDecodeError as xcp:
        raise ValueError("SCS server config quoted text value is invalid.") from xcp
    if not isinstance(parsed_value, str):
        raise ValueError("SCS server config text values must be strings.")
    return parsed_value


def _serialise_scs_server_config_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _serialise_scs_server_config_setting_value(setting: Setting[object]) -> str:
    value_text = setting.serialise_value()
    if setting.value_type is str:
        return _serialise_scs_server_config_string(value_text)
    return value_text


def _scs_server_config_leading_whitespace(value: str) -> str:
    return value[: len(value) - len(value.lstrip())]


def _find_scs_server_config_block(
    *,
    lines: list[str],
    config_path: Path,
    profile: ScsTruckSimulatorProfile,
) -> _ScsServerConfigBlockLocation | None:
    """Locate the enclosing SII object for managed server settings."""

    opening_line_index: int | None = None
    brace_depth = 0
    in_block_comment = False
    for line_index, line in enumerate(lines):
        content, _ = _split_line_ending(line)
        code_content, in_block_comment = _mask_scs_server_config_comments(
            content,
            in_block_comment=in_block_comment,
        )
        is_server_config_declaration = False
        if opening_line_index is None:
            assignment_match = _SCS_SERVER_CONFIG_ASSIGNMENT_RE.fullmatch(code_content)
            is_server_config_declaration = (
                assignment_match is not None and assignment_match.group("key").casefold() == "server_config"
            )

        in_string = False
        escaped = False
        for column, character in enumerate(code_content):
            if in_string:
                if escaped:
                    escaped = False
                elif character == "\\":
                    escaped = True
                elif character == '"':
                    in_string = False
                continue
            if character == '"':
                in_string = True
                continue
            if opening_line_index is None:
                if is_server_config_declaration and character == "{":
                    opening_line_index = line_index
                    brace_depth = 1
                continue
            if character == "{":
                brace_depth += 1
                continue
            if character == "}":
                brace_depth -= 1
                if brace_depth == 0:
                    return _ScsServerConfigBlockLocation(
                        opening_line_index=opening_line_index,
                        closing_line_index=line_index,
                        closing_column=column,
                    )

    if opening_line_index is not None:
        raise ValueError(f"{profile.abbreviation} server config has an unterminated server_config block: {config_path}")
    return None


def _scs_server_config_indentation(
    *,
    lines: list[str],
    block: _ScsServerConfigBlockLocation,
    last_setting: _ScsServerConfigAssignment | None,
) -> str:
    if (
        last_setting is not None
        and block.opening_line_index < last_setting.index < block.closing_line_index
    ):
        return _scs_server_config_leading_whitespace(last_setting.prefix)

    in_block_comment = False
    for line_index, line in enumerate(lines):
        assignment, in_block_comment = _parse_scs_server_config_assignment(
            line_index, line, in_block_comment=in_block_comment,
        )
        if (
            assignment is not None
            and block.opening_line_index < line_index < block.closing_line_index
        ):
            return _scs_server_config_leading_whitespace(assignment.prefix)

    opening_content, _ = _split_line_ending(lines[block.opening_line_index])
    return f"{_scs_server_config_leading_whitespace(opening_content)} "


def _scs_server_config_line_ending(lines: list[str]) -> str:
    for line in lines:
        _, line_ending = _split_line_ending(line)
        if line_ending:
            return line_ending
    return "\n"


def _append_missing_scs_server_config_settings(
    *,
    lines: list[str],
    assignments: list[str],
    block: _ScsServerConfigBlockLocation | None,
    last_setting: _ScsServerConfigAssignment | None,
) -> None:
    if not assignments:
        return

    line_ending = _scs_server_config_line_ending(lines)
    if block is not None:
        indentation = _scs_server_config_indentation(
            lines=lines,
            block=block,
            last_setting=last_setting,
        )
        inserted_lines = [f"{indentation}{assignment}{line_ending}" for assignment in assignments]
        if block.opening_line_index != block.closing_line_index:
            lines[block.closing_line_index:block.closing_line_index] = inserted_lines
            return

        content, closing_line_ending = _split_line_ending(lines[block.closing_line_index])
        before_closing_brace = content[: block.closing_column].rstrip()
        after_closing_brace = content[block.closing_column :]
        closing_indentation = _scs_server_config_leading_whitespace(content)
        lines[block.closing_line_index] = (
            f"{before_closing_brace}{line_ending}{''.join(inserted_lines)}"
            f"{closing_indentation}{after_closing_brace}{closing_line_ending}"
        )
        return

    # Wrapper-free configs have no enclosing SII object to target.
    insertion_index = len(lines)
    indentation = ""
    if last_setting is not None:
        insertion_index = last_setting.index + 1
        indentation = _scs_server_config_leading_whitespace(last_setting.prefix)
        content, existing_line_ending = _split_line_ending(lines[last_setting.index])
        if not existing_line_ending:
            lines[last_setting.index] = f"{content}{line_ending}"
    elif lines:
        content, existing_line_ending = _split_line_ending(lines[-1])
        if not existing_line_ending:
            lines[-1] = f"{content}{line_ending}"
    lines[insertion_index:insertion_index] = [f"{indentation}{assignment}{line_ending}" for assignment in assignments]


class _ScsServerConfig:
    """One SII snapshot, indexed only for the fields needed by this operation."""

    def __init__(self, path: Path, *, keys: Collection[str], profile: ScsTruckSimulatorProfile) -> None:
        self.path = path
        self.profile = profile
        self.original = path.read_text(config.STR_ENCODE, newline="")
        self.lines = self.original.splitlines(keepends=True)
        self.fields: dict[str, _ScsServerConfigAssignment] = {}
        in_block_comment = False
        for index, line in enumerate(self.lines):
            field, in_block_comment = _parse_scs_server_config_assignment(
                index, line, in_block_comment=in_block_comment,
            )
            if field is None or field.key not in keys:
                continue
            if field.key in self.fields:
                raise ValueError(f"{profile.abbreviation} server config contains multiple {field.key} entries: {path}")
            self.fields[field.key] = field
        if in_block_comment:
            raise ValueError(f"{profile.abbreviation} server config has an unterminated block comment: {path}")

    def _require_field(self, key: str) -> _ScsServerConfigAssignment:
        field = self.fields.get(key)
        if field is None:
            raise ValueError(f"{self.profile.abbreviation} server config is missing {key}: {self.path}")
        if key in _SCS_SERVER_PORT_FIELDS and not field.value_text.isdecimal():
            raise ValueError(f"{self.profile.abbreviation} server config {key} must be an integer: {self.path}")
        return field

    def physical_port(self, key: str) -> int:
        port = int(self._require_field(key).value_text)
        if not 1 <= port <= 65535:
            raise ValueError(f"{self.profile.abbreviation} server config {key} must be between 1 and 65535: {self.path}")
        return port

    def replace_value(self, key: str, value: str) -> None:
        field = self._require_field(key)
        self.lines[field.index] = f"{field.prefix}{value}{field.suffix}{field.line_ending}"

    def encode(self) -> bytes:
        return "".join(self.lines).encode(config.STR_ENCODE)


def _read_scs_server_config_field(
    *,
    config_path: Path,
    key: str,
    profile: ScsTruckSimulatorProfile,
) -> str | None:
    document = _ScsServerConfig(config_path, keys=(key,), profile=profile)
    field = document.fields.get(key)
    return field.value_text if field is not None else None


def scs_server_network_ports(
    *,
    directory: Path,
    fallback_connection_port: int | None,
    profile: ScsTruckSimulatorProfile,
) -> ScsServerNetworkPorts:
    """Read both listener ports from one config snapshot, with a new-install fallback."""

    config_path = scs_server_config_path(directory, profile=profile)
    if not config_path.exists():
        connection_port = resolve_scs_connection_port(profile=profile, port=fallback_connection_port)
        return ScsServerNetworkPorts(connection_port=connection_port, query_port=connection_port + 1)
    if not config_path.is_file():
        raise ValueError(f"{profile.abbreviation} server config is not a file: {config_path}")
    document = _ScsServerConfig(config_path, keys=_SCS_SERVER_PORT_FIELDS, profile=profile)
    return ScsServerNetworkPorts(
        connection_port=document.physical_port(_SCS_CONNECTION_PORT_FIELD),
        query_port=document.physical_port(_SCS_QUERY_PORT_FIELD),
    )


def _write_scs_server_config_fields(
    *,
    config_path: Path,
    updates: Mapping[str, str],
    profile: ScsTruckSimulatorProfile,
) -> None:
    """Apply all requested changes together, preserving comments and line endings."""
    check = watch_settings_files(config_path)
    document = _ScsServerConfig(config_path, keys=updates, profile=profile)
    for key, value in updates.items():
        document.replace_value(key, value)
    atomic_write_files({config_path: document.encode()}, before_replace=check)


def _scs_server_logon_token_is_configured(raw_value: str | None) -> bool:
    if raw_value is None:
        return False
    value = raw_value.strip()
    if not value:
        return False
    if not value.startswith('"'):
        return True
    try:
        return bool(_parse_scs_server_config_string(value).strip())
    except ValueError:
        # A malformed stored token can still be replaced or cleared through Properties.
        return True


def _serialise_scs_server_logon_token(token: str | None) -> str:
    if token is None:
        return _serialise_scs_server_config_string("")
    if _SCS_SERVER_CONFIG_BARE_TOKEN_RE.fullmatch(token):
        return token
    return _serialise_scs_server_config_string(token)


def _is_nonempty_regular_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _validate_scs_server_package_source(*, source_path: Path, profile: ScsTruckSimulatorProfile) -> None:
    if not source_path.is_file():
        raise FileNotFoundError(f"{profile.abbreviation} server package upload does not exist: {source_path}")
    if source_path.stat().st_size <= 0:
        raise ValueError(f"{profile.abbreviation} server package uploads must not be empty.")


def _scs_server_config_has_dedicated_port_fields(config_path: Path) -> bool:
    try:
        data = config_path.read_text(config.STR_ENCODE)
    except OSError:
        return False
    fields: set[str] = set()
    in_block_comment = False
    for index, line in enumerate(data.splitlines()):
        assignment, in_block_comment = _parse_scs_server_config_assignment(
            index, line, in_block_comment=in_block_comment,
        )
        if assignment is not None and assignment.key in _SCS_SERVER_PORT_FIELDS and assignment.value_text.isdecimal():
            fields.add(assignment.key)
    return all(field in fields for field in _SCS_SERVER_PORT_FIELDS)


def _candidate_scs_logs(
    *,
    directory: Path,
    server_log: Path | None,
    profile: ScsTruckSimulatorProfile,
) -> tuple[Path, ...]:
    candidates = [
        server_log,
        scs_server_log_path(directory, profile=profile),
    ]
    existing: list[Path] = []
    seen: set[Path] = set()
    for pointer in candidates:
        if pointer is None or pointer in seen or not pointer.exists():
            continue
        seen.add(pointer)
        existing.append(pointer)
    return tuple(existing)


def detect_scs_version(
    *,
    directory: Path,
    server_log: Path | None,
    profile: ScsTruckSimulatorProfile,
) -> AppVersion | None:
    version: AppVersion | None = None
    for pointer in _candidate_scs_logs(directory=directory, server_log=server_log, profile=profile):
        try:
            with pointer.open(encoding=config.STR_ENCODE, errors="replace") as lines:
                for line in lines:
                    if match := _SCS_GAME_VERSION_RE.match(line):
                        return AppVersion(main=match.group("version"))
                    if version is None and (match := _SCS_PACKSET_VERSION_RE.match(line)):
                        version = AppVersion(main=match.group("version"))
        except OSError as xcp:
            log.warning("Failed to inspect %s log %s: %s", profile.abbreviation, pointer, xcp)
    return version


@dataclass(frozen=True, slots=True)
class _ScsPackageUnit:
    kind: Literal["server_packages_info", "server_mod_detail"]
    name: str
    fields: Mapping[str, str]

    def require(self, key: str) -> str:
        value = self.fields.get(key)
        if value is None:
            raise ValueError(f"{self.kind} {self.name} is missing {key}.")
        return value

    def integer(self, key: str) -> int:
        value = self.require(key)
        if not value.isascii() or not value.isdecimal():
            raise ValueError(f"{self.kind} {key} must be a non-negative integer.")
        return int(value)

    def boolean(self, key: str) -> bool:
        value = self.require(key)
        if value not in ("true", "false"):
            raise ValueError(f"{self.kind} {key} must be true or false.")
        return value == "true"

    def string(self, key: str, *, allow_truncated_utf8: bool = False) -> str:
        value = self.require(key)
        if len(value) < 2 or not value.startswith('"') or not value.endswith('"'):
            raise ValueError(f"{self.kind} {key} must be quoted text.")
        content = value[1:-1]
        decoded = bytearray()
        position = 0
        while position < len(content):
            match = _SCS_STRING_TOKEN_RE.match(content, position)
            if match is None:
                raise ValueError(f"{self.kind} {key} has an invalid string escape.")
            if (literal := match.group("literal")) is not None:
                decoded.extend(literal.encode("utf-8"))
            elif (byte := match.group("byte")) is not None:
                decoded.append(int(byte, 16))
            else:
                decoded.extend(_SCS_STRING_ESCAPES[match.group("escape")])
            position = match.end()
        try:
            return decoded.decode("utf-8")
        except UnicodeDecodeError as xcp:
            if not allow_truncated_utf8 or xcp.reason != "unexpected end of data":
                raise ValueError(f"{self.kind} {key} contains invalid UTF-8.") from xcp
            # The game may truncate a display name partway through its final character.
            return decoded[: xcp.start].decode("utf-8") + "\N{REPLACEMENT CHARACTER}"


def _parse_scs_package_units(text: str) -> tuple[_ScsPackageUnit, ...]:
    lines: list[str] = []
    in_block_comment = False
    for line in text.lstrip("\ufeff").splitlines():
        code, in_block_comment = _mask_scs_server_config_comments(
            line, in_block_comment=in_block_comment
        )
        if code.strip():
            lines.append(code.strip())
    if in_block_comment:
        raise ValueError("Server packages contain an unterminated block comment.")
    if len(lines) < 3 or lines[:2] != ["SiiNunit", "{"] or lines[-1] != "}":
        raise ValueError("Server packages must be a complete SiiNunit document.")
    units: list[_ScsPackageUnit] = []
    unit_names: set[str] = set()
    declaration: re.Match[str] | None = None
    fields: dict[str, str] = {}
    for line in lines[2:-1]:
        if declaration is None:
            declaration = _SCS_PACKAGE_UNIT_RE.fullmatch(line)
            if declaration is None:
                raise ValueError("Server packages contain an invalid unit declaration.")
            unit_name = declaration.group("name")
            if unit_name in unit_names:
                raise ValueError(f"Server packages contain duplicate unit {unit_name}.")
            unit_names.add(unit_name)
            fields = {}
        elif line == "}":
            units.append(
                _ScsPackageUnit(
                    cast(
                        Literal["server_packages_info", "server_mod_detail"],
                        declaration.group("kind"),
                    ),
                    declaration.group("name"),
                    fields,
                )
            )
            declaration = None
        else:
            assignment = _SCS_PACKAGE_FIELD_RE.fullmatch(line)
            if assignment is None:
                raise ValueError("Server packages contain an invalid field.")
            key = assignment.group("key")
            if key in fields:
                raise ValueError(f"Server packages contain duplicate {key} fields.")
            fields[key] = assignment.group("value").strip()
    if declaration is not None:
        raise ValueError("Server packages contain an unterminated unit.")
    return tuple(units)


class ScsServerPackageModSource:
    """Read the exported Convoy mod list without managing client mod files."""

    kind = ModSourceKind.SCS_SERVER_PACKAGES
    label = ModSourceKind.SCS_SERVER_PACKAGES.label

    def __init__(self, directory: Path, *, profile: ScsTruckSimulatorProfile) -> None:
        self._directory = directory
        self._profile = profile
        self._entries: tuple[ModInventoryEntry, ...] = ()
        self._status = ModSourceStatus.ready(self.kind)

    @property
    def status(self) -> ModSourceStatus:
        return self._status

    def list_entries(self) -> tuple[ModInventoryEntry, ...]:
        return self._entries

    async def refresh(self) -> None:
        package_path, _ = scs_server_package_paths(
            self._directory, profile=self._profile
        )
        try:
            entries = await run_blocking(self._read_entries, package_path)
        except (FileNotFoundError, ValueError) as xcp:
            # Never show stale requirements after an export was removed or replaced.
            self._entries = ()
            warning = (
                f"Upload {_SCS_SERVER_PACKAGE_CONFIG_FILENAME} and {_SCS_SERVER_PACKAGE_DATA_FILENAME} "
                "in Saves to view the exported mod list."
                if isinstance(xcp, FileNotFoundError)
                else f"Cannot read the server package mod list: {xcp}"
            )
            self._status = ModSourceStatus.unavailable(self.kind, warning=warning)
            return
        self._entries = entries
        self._status = ModSourceStatus.ready(self.kind)

    def _read_entries(self, package_path: Path) -> tuple[ModInventoryEntry, ...]:
        with package_path.open(encoding=config.STR_ENCODE) as package:
            units = _parse_scs_package_units(package.read())
            added = datetime.fromtimestamp(os.fstat(package.fileno()).st_mtime, tz=timezone.utc)
        info_units = tuple(
            unit for unit in units if unit.kind == "server_packages_info"
        )
        if len(info_units) != 1:
            raise ValueError(
                "Server packages require exactly one server_packages_info unit."
            )
        info = info_units[0]
        if info.integer("version") != 1:
            raise ValueError("Unsupported server packages version.")
        details = {
            unit.name: unit for unit in units if unit.kind == "server_mod_detail"
        }
        count = info.integer("mod_list")
        references = {key for key in info.fields if key.startswith("mod_list[")}
        if len(references) != count:
            raise ValueError(
                "Server packages mod_list count does not match its entries."
            )
        config_path = scs_server_config_path(self._directory, profile=self._profile)
        try:
            optional_setting = _read_scs_server_config_field(
                config_path=config_path,
                key="mods_optioning",
                profile=self._profile,
            )
        except FileNotFoundError as xcp:
            raise ValueError(f"{config_path.name} is missing.") from xcp
        if optional_setting not in (None, "true", "false"):
            raise ValueError("Server config mods_optioning must be true or false.")
        entries: list[ModInventoryEntry] = []
        packages: set[str] = set()
        for index in range(count):
            unit_name = info.require(f"mod_list[{index}]")
            detail = details.get(unit_name)
            if detail is None:
                raise ValueError(
                    f"Server packages mod_list[{index}] references a missing mod detail."
                )
            package_name = detail.string("package_name")
            full_name = detail.boolean("full_name")
            name = detail.string("mod_name", allow_truncated_utf8=not full_name)
            if not package_name.strip() or not name.strip() or package_name in packages:
                raise ValueError(
                    "Server packages require unique package names and non-empty mod names."
                )
            packages.add(package_name)
            workshop = detail.boolean("workshop_mod")
            mod_id = detail.integer("mod_id")
            if workshop and mod_id == 0:
                raise ValueError("Workshop mod IDs must be positive.")
            optional = detail.boolean("optional_mod") and optional_setting == "true"
            description = f"Export order: {index + 1}. {'Optional' if optional else 'Required'} for players."
            if not full_name:
                description += " The exported display name is truncated."
            entries.append(
                ModInventoryEntry(
                    reference=ModReference(self.kind, package_name),
                    available_actions=frozenset(),
                    name=package_name,
                    friendly=name,
                    enabled=True,
                    mod_type=ModType.REGULAR,
                    coremod=False,
                    downloadable=False,
                    download_block_reason=None,
                    download_block_label=None,
                    origin="Steam Workshop" if workshop else "Manual mod",
                    version=None,
                    added=added,
                    placement=ModPlacement.SERVER_ENABLED,
                    server_loadable=True,
                    client_pack_eligible=False,
                    artifact=None,
                    client_required=not optional,
                    title_truncated=not full_name,
                    description=description,
                    mod_pages=(ModPageLink(name="Workshop", url=workshop_url(str(mod_id))),) if workshop else (),
                    client_pack=ClientPackConfig(included_in_client=False),
                )
            )
        return tuple(entries)


class ScsTruckSimulatorMod(Mod):
    async def install(self, src: Path, atomic: bool = True) -> None:
        await self._handle_drop(src, atomic)


class ScsSettingGroup(Setting_Group):
    SERVER_ACCESS = SERVER_ACCESS_GROUP_LABEL
    TRAFFIC = "Traffic"
    DRIVING_COLLISIONS = "Driving & Collisions"
    VISIBILITY = "Visibility"


class ScsTruckSimulatorSettings(App_Settings):
    def __init__(
        self,
        pointer: Path,
        *,
        profile: ScsTruckSimulatorProfile,
        version_getter: Callable[[], AppVersion | None] | None = None,
        allow_incompatible: bool = False,
    ) -> None:
        self.profile = profile
        short_text = StringSettingSpec(max_length=_SCS_SHORT_TEXT_MAX_LENGTH, allow_blank=True)
        welcome_message = StringSettingSpec(
            max_length=_SCS_WELCOME_MESSAGE_MAX_LENGTH,
            allow_blank=True,
        )
        password = StringSettingSpec(
            max_length=_SCS_SHORT_TEXT_MAX_LENGTH,
            allow_blank=True,
            is_sensitive=True,
            do_hide=Power_Level.user,
        )
        ai_vehicle_stops = (0, 25, 50, 100, 200, 300)
        boolean = BoolSettingSpec()
        options = [
            Setting[str](
                short_text,
                Setting_Label.serv_name,
                "lobby_name",
                [],
                default="",
                group=ScsSettingGroup.SERVER_ACCESS,
                desc="Session name, limited to 63 characters.",
            ),
            Setting[str](
                short_text,
                Setting_Label.serv_desc,
                "description",
                [],
                default="",
                group=ScsSettingGroup.SERVER_ACCESS,
                paragraph=True,
                desc="Session description, limited to 63 characters.",
            ),
            Setting[str](
                welcome_message,
                Setting_Label.motd,
                "welcome_message",
                [],
                default="",
                group=ScsSettingGroup.SERVER_ACCESS,
                paragraph=True,
                desc="Message shown when players join, limited to 127 characters.",
            ),
            Setting[str](
                password,
                Setting_Label.password,
                "password",
                [],
                default="",
                group=ScsSettingGroup.SERVER_ACCESS,
                power_level=Power_Level.sudo,
                desc="Optional session password, limited to 63 characters.",
            ),
            Setting[int](
                IntSettingSpec.with_slider(range(1, 9), min_value=1, max_value=8),
                Setting_Label.max_player,
                "max_players",
                [],
                default=8,
                group=ScsSettingGroup.SERVER_ACCESS,
                power_level=Power_Level.sudo,
                desc=f"Maximum players in the session. {profile.abbreviation} supports up to 8.",
            ),
            Setting[int](
                IntSettingSpec.with_slider((0, 50, 100, 200, 300, 400, 500)),
                "Max Total Vehicles",
                "max_vehicles_total",
                [],
                default=100,
                group=ScsSettingGroup.TRAFFIC,
                desc="Maximum total vehicles the session may maintain.",
            ),
            Setting[int](
                IntSettingSpec.with_slider((*ai_vehicle_stops, 400)),
                "Max AI Vehicles per Player",
                "max_ai_vehicles_player",
                [],
                default=50,
                group=ScsSettingGroup.TRAFFIC,
                desc="Maximum AI vehicles allocated per player.",
            ),
            Setting[int](
                IntSettingSpec.with_slider((*ai_vehicle_stops, 350)),
                "Max AI Vehicle Spawns per Player",
                "max_ai_vehicles_player_spawn",
                [],
                default=50,
                group=ScsSettingGroup.TRAFFIC,
                desc="Maximum AI vehicles spawned per player.",
            ),
            Setting[bool](
                boolean,
                "Player Damage",
                "player_damage",
                [],
                default=True,
                group=ScsSettingGroup.DRIVING_COLLISIONS,
                desc="Allow players to receive damage from other players.",
            ),
            Setting[bool](
                boolean,
                "Traffic",
                "traffic",
                [],
                default=True,
                group=ScsSettingGroup.TRAFFIC,
                desc="Enable AI traffic.",
            ),
            Setting[bool](
                boolean,
                "Hide Players in Company Areas",
                "hide_in_company",
                [],
                default=False,
                group=ScsSettingGroup.VISIBILITY,
                desc="Hide remote players in company areas.",
            ),
            Setting[bool](
                boolean,
                "Hide Colliding Vehicles",
                "hide_colliding",
                [],
                default=True,
                group=ScsSettingGroup.VISIBILITY,
                desc="Hide colliding vehicles after teleporting.",
            ),
            Setting[bool](
                boolean,
                "Force Speed Limiter",
                "force_speed_limiter",
                [],
                default=False,
                group=ScsSettingGroup.DRIVING_COLLISIONS,
                desc="Force the speed limiter for all players.",
            ),
            Setting[bool](
                boolean,
                "Optional Mods",
                "mods_optioning",
                [],
                default=False,
                group=ScsSettingGroup.SERVER_ACCESS,
                desc="Allow mods marked optional to remain optional.",
            ),
            Setting[bool](
                boolean,
                "No Collision in Service Areas",
                "service_no_collision",
                [],
                default=False,
                group=ScsSettingGroup.DRIVING_COLLISIONS,
                desc="Disable collisions in service areas.",
            ),
            Setting[bool](
                boolean,
                "Menu Ghosting",
                "in_menu_ghosting",
                [],
                default=False,
                group=ScsSettingGroup.DRIVING_COLLISIONS,
                desc="Disable collisions while a player is paused in a menu.",
            ),
            Setting[bool](
                boolean,
                "Name Tags",
                "name_tags",
                [],
                default=True,
                group=ScsSettingGroup.VISIBILITY,
                desc="Show player name tags above vehicles.",
            ),
        ]
        super().__init__(pointer, options, version_getter=version_getter, allow_incompatible=allow_incompatible)

    def _read_settings(self) -> _ScsServerConfig:
        document = _ScsServerConfig(self.pointer, keys=self._settings_by_key, profile=self.profile)
        if not document.original:
            raise ValueError("config must not be empty")
        return document

    def _load(self) -> None:
        document = self._read_settings()
        for setting in self.options:
            setting.value = setting.default
        for key, field in document.fields.items():
            setting = self._settings_by_key[key]
            try:
                value_text = field.value_text
                if setting.value_type is str:
                    value_text = _parse_scs_server_config_string(value_text)
                setting.load_value(value_text)
            except (IndexError, ValueError) as xcp:
                if setting.is_sensitive:
                    raise ValueError(f"Invalid stored value for {setting.label}.") from xcp
                raise ValueError(
                    f"Invalid {self.profile.abbreviation} server config value for {setting.key}: {xcp}"
                ) from xcp

    def save(self) -> str:
        document = self._read_settings()
        for key in document.fields:
            document.replace_value(key, _serialise_scs_server_config_setting_value(self._settings_by_key[key]))
        missing_assignments = [
            f"{setting.key}: {_serialise_scs_server_config_setting_value(setting)}"
            for setting in self.options
            if setting.key.casefold() not in document.fields
        ]
        if missing_assignments:
            block = _find_scs_server_config_block(
                lines=document.lines, config_path=self.pointer, profile=self.profile,
            )
            _append_missing_scs_server_config_settings(
                lines=document.lines,
                assignments=missing_assignments,
                block=block,
                last_setting=next(reversed(document.fields.values()), None),
            )
        self._write_settings_files({self.pointer: document.encode()})
        return document.original


class ScsTruckSimulator(App[App_Config]):
    profile: ClassVar[ScsTruckSimulatorProfile]
    chat_relay_outbound = True
    relay_notice_player_session_supported = True
    # server_launch.sh starts the server as a child process.
    uses_process_group_termination = True
    # The server writes its console output to server.log.txt as well.
    pipe_stdout = False

    def __init__(self, bot: hikari.GatewayBot, am: Activity_Manager, cfg: App_Config):
        self.manage_embed_color = self.profile.manage_embed_color
        self.proc_name = self.profile.process_name
        self.proc_cmd = [self.proc_name]
        file_settings = scs_server_config_path(cfg.directory, profile=self.profile)
        self.cmd_start = ["./server_launch.sh"]
        self.cmd_cwd = cfg.directory.absolute() / "bin" / "linux_x64"

        self.process = None
        super().__init__(
            bot,
            am,
            cfg,
            ScsTruckSimulatorSettings(
                file_settings, profile=self.profile, allow_incompatible=True, version_getter=lambda: cfg.version,
            ),
        )
        self.add_mod_source(ScsServerPackageModSource(cfg.directory, profile=self.profile))
        self.act_err_threshold = 100
        if cfg.steam_update is not None:
            self.updater = SteamCmd_Update_Manager(self)
        self.apply_version(
            detect_scs_version(directory=cfg.directory, server_log=cfg.server_log_file, profile=self.profile),
            persist=False,
        )

        self._tail: Tailer | None = None
        self._stderr_capture_started: bool = False
        self._tail_matchers: set[Callable[[str], Awaitable[None]]] = set()
        self._matchers = ScsTruckSimulatorMatchers(self)

    def detect_installed_version(self) -> AppVersion | None:
        return detect_scs_version(directory=self.cfg.directory, server_log=self.cfg.server_log_file, profile=self.profile)

    @property
    def listening_port_claims(self) -> tuple[AppPortClaim, ...]:
        ports = scs_server_network_ports(
            directory=self.directory,
            fallback_connection_port=self.cfg.join_port,
            profile=self.profile,
        )
        return (
            *tcp_udp_port_claims(port=ports.connection_port, purpose="game server"),
            *tcp_udp_port_claims(port=ports.query_port, purpose="server query"),
        )

    def launch_environment(self) -> Mapping[str, str]:
        return scs_launch_environment(self.directory)

    @property
    def steam_game_server_login_token_status(self) -> SteamGameServerLoginTokenStatus:
        token = _read_scs_server_config_field(
            config_path=scs_server_config_path(self.directory, profile=self.profile),
            key=_SCS_SERVER_LOGON_TOKEN_FIELD,
            profile=self.profile,
        )
        return SteamGameServerLoginTokenStatus(
            game_app_id=self.profile.steam_game_app_id,
            configured=_scs_server_logon_token_is_configured(token),
        )

    def _set_steam_game_server_login_token(self, token: str | None) -> None:
        pointer = scs_server_config_path(self.directory, profile=self.profile)
        with self.reserve_save_settings():
            _write_scs_server_config_fields(
                config_path=pointer, profile=self.profile,
                updates={_SCS_SERVER_LOGON_TOKEN_FIELD: _serialise_scs_server_logon_token(token)},
            )
            if self.settings is not None:
                self.settings.refresh_from_config((pointer.resolve(),))

    def _matches_leftover_process(
        self,
        *,
        command_line: tuple[str, ...],
        expected_command_parts: tuple[str, ...],
        process_cwd: str | None,
    ) -> bool:
        if not super()._matches_leftover_process(
            command_line=command_line,
            expected_command_parts=expected_command_parts,
            process_cwd=process_cwd,
        ):
            return False
        if process_cwd is None:
            return False
        try:
            return Path(process_cwd).resolve() == self.resolved_cmd_cwd.resolve()
        except OSError:
            return False

    @property
    def config_file_roots(self) -> tuple[AppConfigFileRoot, ...]:
        return (
            AppConfigFileRoot(
                id="server",
                label="Server Config",
                path=scs_server_config_path(self.directory, profile=self.profile),
                kind=AppConfigFileKind.GAME,
                mode=ConfigRootMode.FILE,
                suffixes=frozenset[str]({".sii"}),
                # This file contains the write-only Steam login token.
                read_power_level_override=Power_Level.root,
                write_power_level_override=Power_Level.root,
            ),
        )

    @property
    def save_file_roots(self) -> tuple[AppSaveRoot, ...]:
        package_config_path, package_data_path = scs_server_package_paths(self.directory, profile=self.profile)
        require_save_path(self.directory.absolute(), package_config_path.parent)
        return (
            AppSaveRoot(
                id=_SCS_SERVER_PACKAGE_CONFIG_ROOT_ID,
                label=_SCS_SERVER_PACKAGE_CONFIG_ROOT_LABEL,
                path=package_config_path,
                mode=AppSaveRootMode.SELF,
                role=SaveKind.PACKAGE,
                suffixes=frozenset({".sii"}),
                include_files=True,
                include_directories=False,
            ),
            AppSaveRoot(
                id=_SCS_SERVER_PACKAGE_DATA_ROOT_ID,
                label=_SCS_SERVER_PACKAGE_DATA_ROOT_LABEL,
                path=package_data_path,
                mode=AppSaveRootMode.SELF,
                role=SaveKind.PACKAGE,
                suffixes=frozenset({".dat"}),
                include_files=True,
                include_directories=False,
            ),
        )

    save_policy = SavePolicy(
        format=SaveFormat.PACKAGES, extensions=(".sii", ".dat"), can_delete=False,
        filenames=(_SCS_SERVER_PACKAGE_CONFIG_FILENAME, _SCS_SERVER_PACKAGE_DATA_FILENAME),
    )

    def prepare_save_import(self, files: tuple[Path, ...]) -> PreparedSave:
        if self.check_running():
            raise ValueError(f"Stop the {self.profile.abbreviation} server before replacing server packages.")
        roots = {root.path.name: root for root in self.save_file_roots}
        if len(files) != len(roots) or {p.name for p in files} != roots.keys():
            raise ValueError(f"Upload {' and '.join(roots)} together.")
        targets: dict[Path, tuple[Path, str]] = {}
        for source in files:
            root = roots[source.name]
            require_save_path(self.directory.absolute(), root.path)
            _validate_scs_server_package_source(source_path=source, profile=self.profile)
            targets[root.path] = source, root.entry_id(source.name)
        return file_import(self.directory.absolute(), targets, includes_save=False)

    async def _stop_tailer(self) -> None:
        tailer = self._tail
        try:
            if tailer is not None:
                await tailer.stop()
        finally:
            self._matchers.flush_pending_chat()
        if self._tail is tailer:
            self._tail = None

    async def handle_unexpected_stop(self) -> None:
        try:
            await self._stop_tailer()
        finally:
            await super().handle_unexpected_stop()

    def diagnose_unexpected_stop(self) -> AppRuntimeFault | None:
        """Recognise Steam token expiry after the current launch's stderr has drained."""

        stderr_task = self._stderr_task
        if (
            not self._stderr_capture_started
            or stderr_task is None
            or not stderr_task.done()
            or stderr_task.cancelled()
        ):
            return None
        stderr_task.result()
        if not any(_SCS_GSLT_EXPIRED_RE.fullmatch(line) for line in self.read_stderr_tail().lines):
            return None
        return AppRuntimeFault(
            kind=AppRuntimeFaultKind.UNEXPECTED_EXIT,
            code=AppRuntimeFaultCode.STEAM_GAME_SERVER_LOGIN_TOKEN_EXPIRED,
            summary="The Steam Game Server Login Token (GSLT) has expired.",
            remediation=(
                f"Regenerate the GSLT for {self.profile.abbreviation} (App ID {self.profile.steam_game_app_id}), "
                "replace it in Properties → Steam Game Server Login Token, then restart."
            ),
        )

    async def start(self) -> bool:
        log.info(f"{__name__}.start")
        self._stderr_capture_started = False
        self.clear_runtime_fault()
        config_path = scs_server_config_path(self.directory, profile=self.profile)
        if not config_path.is_file():
            raise RuntimeError(
                f"{self.profile.abbreviation} server config is missing. Reinstall the server or create its "
                "server_config.sii before starting."
            )
        missing_packages = missing_scs_server_package_names(directory=self.directory, profile=self.profile)
        if missing_packages:
            raise RuntimeError(
                f"{self.profile.abbreviation} requires exported server packages before it can start: "
                f"{', '.join(missing_packages)}. In a matching {self.profile.abbreviation} client, run export_server_packages "
                "while a map is loaded, then upload both files in Server Packages."
            )
        server_log = self.server_log
        if server_log is None:
            raise RuntimeError(f"{self.profile.abbreviation} requires a server log path before starting.")
        await self._stop_tailer()
        try:
            await self._std_launch()
            self._stderr_capture_started = True
            if not self.check_running():
                raise RuntimeError(f"{self.profile.abbreviation} stopped before startup completed.")
            log.debug("%s Tailing: server log", self.name)
            self._tail = Tailer(self.check_running, server_log, self.file_stdout)
            await self._tail.start(self._tail_matchers, wait_for_app=False)
        except BaseException:
            try:
                if self.check_running():
                    await self.stop()
                else:
                    await self.handle_unexpected_stop()
            except Exception:
                log.exception("Failed to clean up %s after startup failed.", self.name)
            raise

        self._running = True
        return True

    async def stop(self) -> bool:
        log.info(f"{__name__}.stop")
        self._running = False

        try:
            await self._stop_tailer()
        finally:
            await self._terminate()
        return True

    async def kill(self) -> bool:
        return await self.stop()

    async def player_count(self) -> tuple[int, int] | None:
        return None


class ScsTruckSimulatorMatchers:
    def __init__(self, app: ScsTruckSimulator) -> None:
        self.app = app
        self._pending_chat: re.Match[str] | None = None
        self._pending_chat_timestamp: timedelta | None = None
        self._pending_chat_timer: asyncio.TimerHandle | None = None
        app._tail_matchers.add(self.match_line)

    async def match_line(self, line: str) -> None:
        chat = _SCS_CHAT_RE.fullmatch(line)
        session = _SCS_PLAYER_SESSION_RE.fullmatch(line) if chat is None else None
        self.flush_pending_chat(session)
        if chat is not None:
            message = chat.group("message").strip()
            if not message:
                return
            if candidate := _SCS_CHAT_PLAYER_SESSION_RE.fullmatch(message):
                # SCS writes the chat copy immediately before its authoritative player event.
                self._pending_chat = candidate
                self._pending_chat_timestamp = self._log_timestamp(chat)
                self._pending_chat_timer = asyncio.get_running_loop().call_later(
                    _SCS_CHAT_SESSION_WAIT.total_seconds(), self.flush_pending_chat
                )
            else:
                self._relay_chat(message)
            return
        if session is not None:
            self._relay_player_session(session)
            return
        if match := _SCS_GAME_VERSION_RE.match(line) or _SCS_PACKSET_VERSION_RE.match(line):
            self.app.apply_version(match.group("version"), persist=True)

    @staticmethod
    def _log_timestamp(match: re.Match[str]) -> timedelta | None:
        """Read elapsed game time, including timestamps beyond 24 hours."""
        timestamp = match.group("timestamp")
        if timestamp is None:
            return None
        hours, minutes, seconds = timestamp.split(":")
        return timedelta(hours=int(hours), minutes=int(minutes), seconds=float(seconds))

    def flush_pending_chat(self, session: re.Match[str] | None = None) -> None:
        if self._pending_chat_timer is not None:
            self._pending_chat_timer.cancel()
            self._pending_chat_timer = None
        pending = self._pending_chat
        pending_timestamp = self._pending_chat_timestamp
        self._pending_chat = None
        self._pending_chat_timestamp = None
        if pending is None:
            return
        if session is not None and (
            pending.group("player") == session.group("player")
            and pending.group("action").casefold() == session.group("action").casefold()
        ):
            session_timestamp = self._log_timestamp(session)
            if pending_timestamp is None and session_timestamp is None:
                return
            if pending_timestamp is not None and session_timestamp is not None:
                if pending_timestamp <= session_timestamp <= pending_timestamp + _SCS_CHAT_SESSION_WAIT:
                    return
        self._relay_chat(pending.string)

    def _relay_chat(self, message: str) -> None:
        # SCS logs only the message body; a name-like prefix is still user text.
        DC_Relay.add(DC_Bound(self.app, _SCS_QUICK_REPLIES.get(message, message), hikari.UNDEFINED))

    def _relay_player_session(self, match: re.Match[str]) -> None:
        player = match.group("player")
        if match.group("action").casefold() == "disconnected":
            if self.app.relay_notice_player_left_enabled is False:
                return
            notice_action = PlayerSessionAction.LEFT
        else:
            if self.app.relay_notice_player_joined_enabled is False:
                return
            notice_action = PlayerSessionAction.JOINED
        notice = self.app.player_session_notice(action=notice_action, source=RelayNoticeSource.APP_LOG)
        DC_Relay.add(
            DC_Bound(
                self.app,
                render_notice_text(notice, author_name=player, app_name=self.app.friendly),
                player,
                notice=notice,
            )
        )


def scs_instance_template(
    profile: ScsTruckSimulatorProfile, *, steam_update: SteamUpdatePreset,
) -> AppInstanceTemplate:
    """Declare installation metadata and rules for an SCS game adapter."""

    def validate_request(request: AppInstanceCreateRequest) -> None:
        resolve_scs_connection_port(profile=profile, port=request.port)

    async def prepare_install(directory: Path, request: AppInstanceCreateRequest) -> None:
        token = request.steam_game_server_login_token
        if token is None:
            raise ValueError("Steam Game Server Login Token is required.")
        await prepare_scs_server_installation(
            directory=directory, connection_port=request.port, profile=profile, game_server_login_token=token,
        )

    return AppInstanceTemplate(
        label=profile.display_name,
        install_inputs=(AppInstallInput.GAME_SERVER_LOGIN_TOKEN,),
        game_server_login_token_app_id=profile.steam_game_app_id,
        server_log_file=scs_server_log_file_template(profile),
        join_port=SCS_DEFAULT_CONNECTION_PORT,
        steam_update_factory=steam_update.build_config,
        post_steam_install=prepare_install,
        validate_install_request=validate_request,
    )
