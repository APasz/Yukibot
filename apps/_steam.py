"""Steam integration helpers shared by Steam-backed apps."""

from __future__ import annotations

import asyncio
import importlib
import logging
import os
import re
import signal
import threading
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, TypeGuard, cast

from _async_utils import wait_with_deferred_cancellation
from apps._config import SteamUpdateBranch, SteamUpdateConfig, SteamUpdatePreset
from apps._install_types import STEAM_GAME_SERVER_LOGIN_TOKEN_MANAGEMENT_URL as STEAM_GAME_SERVER_LOGIN_TOKEN_MANAGEMENT_URL

log = logging.getLogger(__name__)

STEAM_BRANCH_CACHE_TTL_SECONDS: Final[float] = 12 * 60 * 60
_STEAM_APP_INFO_TIMEOUT_SECONDS: Final[float] = 30.0
_STEAM_STOP_TIMEOUT_SECONDS: Final[float] = 10.0


@dataclass(frozen=True, slots=True)
class SteamGameServerLoginTokenStatus:
    """Non-secret status for an app's Steam Game Server Login Token."""

    game_app_id: int
    configured: bool

    def __post_init__(self) -> None:
        if type(self.game_app_id) is not int:
            raise TypeError("Steam game server game app ID must be an integer.")
        if self.game_app_id <= 0:
            raise ValueError("Steam game server game app ID must be positive.")
        if type(self.configured) is not bool:
            raise TypeError("Steam game server login token configured state must be boolean.")

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> "SteamGameServerLoginTokenStatus":
        game_app_id = payload.get("game_app_id")
        configured = payload.get("configured")
        if isinstance(game_app_id, bool) or not isinstance(game_app_id, int):
            raise ValueError("Steam game server login token status is invalid.")
        if not isinstance(configured, bool):
            raise ValueError("Steam game server login token status is invalid.")
        try:
            return cls(game_app_id=game_app_id, configured=configured)
        except ValueError as xcp:
            raise ValueError("Steam game server login token status is invalid.") from xcp

    def to_mapping(self) -> dict[str, object]:
        return {
            "game_app_id": self.game_app_id,
            "configured": self.configured,
        }


@dataclass(frozen=True, slots=True)
class _SteamBranchCacheEntry:
    branches: tuple[SteamUpdateBranch, ...]
    captured_at_seconds: float


_STEAM_BRANCH_CACHE_LOCK = threading.RLock()
_STEAM_BRANCH_CACHE: dict[int, _SteamBranchCacheEntry] = {}
_STEAM_BRANCH_FETCHES: dict[int, asyncio.Task[tuple[SteamUpdateBranch, ...]]] = {}


def normalise_steam_game_server_login_token(raw: object) -> str:
    """Validate and normalise a write-only Steam Game Server Login Token."""

    if not isinstance(raw, str):
        raise TypeError("Steam game server login token must be text.")
    token = raw.strip()
    if not token:
        raise ValueError("Steam game server login token must not be empty.")
    if any(character.isspace() for character in token):
        raise ValueError("Steam game server login token must not contain whitespace.")
    return token


def steam_update_preset_for_scope(scope: str | None) -> SteamUpdatePreset | None:
    """Return the SteamCMD preset exported by the app module for *scope*."""

    if scope is None:
        return None
    scope_key = scope.strip().casefold()
    if not scope_key or not scope_key.isidentifier():
        return None

    module_name = f"apps.{scope_key}"
    try:
        app_module = importlib.import_module(module_name)
    except ModuleNotFoundError as xcp:
        if xcp.name == module_name:
            return None
        raise

    preset = getattr(app_module, "STEAM_UPDATE_PRESET", None)
    if preset is None:
        return None
    if not isinstance(preset, SteamUpdatePreset):
        raise TypeError(
            f"{module_name}.STEAM_UPDATE_PRESET must be a SteamUpdatePreset."
        )
    return preset


def cached_steam_update_branches(
    app_id: int,
    *,
    allow_stale: bool = False,
) -> tuple[SteamUpdateBranch, ...] | None:
    """Return cached Steam branches for an app, if they are still usable."""

    with _STEAM_BRANCH_CACHE_LOCK:
        entry = _STEAM_BRANCH_CACHE.get(app_id)
        if entry is None:
            return None
        if (
            not allow_stale
            and time.monotonic() - entry.captured_at_seconds
            >= STEAM_BRANCH_CACHE_TTL_SECONDS
        ):
            return None
        return entry.branches


async def load_steam_update_branches(
    steam_update: SteamUpdateConfig,
    *,
    command_prefix: tuple[str, ...],
    working_directory: Path,
    refresh: bool = False,
) -> tuple[SteamUpdateBranch, ...]:
    """Only anonymous results may enter the shared installer cache."""
    if not steam_update.login.anonymous:
        return await _fetch_steam_update_branches(
            steam_update=steam_update, command_prefix=command_prefix, working_directory=working_directory,
        )

    loop = asyncio.get_running_loop()
    with _STEAM_BRANCH_CACHE_LOCK:
        if not refresh:
            cached = cached_steam_update_branches(steam_update.app_id)
            if cached is not None:
                return cached
        task = _STEAM_BRANCH_FETCHES.get(steam_update.app_id)
        if task is None or task.done() or task.get_loop() is not loop:
            task = loop.create_task(
                _fetch_steam_update_branches(
                    steam_update=steam_update,
                    command_prefix=command_prefix,
                    working_directory=working_directory,
                ),
                name=f"steam-branch-discovery-{steam_update.app_id}",
            )
            _STEAM_BRANCH_FETCHES[steam_update.app_id] = task
            task.add_done_callback(
                lambda completed_task, app_id=steam_update.app_id: _discard_completed_steam_branch_fetch(
                    app_id=app_id,
                    task=completed_task,
                )
            )

    return await asyncio.shield(task)


def merge_steam_update_branches(
    discovered_branches: Iterable[SteamUpdateBranch],
    configured_branches: Iterable[SteamUpdateBranch],
    *,
    include_unlisted: bool = True,
) -> tuple[SteamUpdateBranch, ...]:
    """Merge live Steam branches with local labels and beta-password overrides."""

    configured_branch_list = tuple(configured_branches)
    configured_by_key = {
        branch.branch_id.casefold(): branch for branch in configured_branch_list
    }
    merged_branches: list[SteamUpdateBranch] = []
    discovered_keys: set[str] = set()
    for discovered_branch in discovered_branches:
        branch_key = discovered_branch.branch_id.casefold()
        configured_branch = configured_by_key.get(branch_key)
        if configured_branch is None:
            merged_branches.append(discovered_branch)
        else:
            merged_branches.append(
                discovered_branch.model_copy(
                    update={
                        "label": configured_branch.label or discovered_branch.label,
                        "beta_password": configured_branch.beta_password,
                    }
                )
            )
        if branch_key in discovered_keys:
            raise ValueError("Steam returned duplicate branch identifiers.")
        discovered_keys.add(branch_key)
    if include_unlisted:
        merged_branches.extend(
            branch for branch in configured_branch_list if branch.branch_id.casefold() not in discovered_keys
        )
    return tuple(merged_branches)


def build_steamcmd_login_arguments(steam_update: SteamUpdateConfig) -> tuple[str, ...]:
    """Return the SteamCMD login arguments for a configured account."""

    login = steam_update.login
    if login.anonymous:
        return ("+login", login.username)
    if login.password is None:
        raise ValueError("Steam login password is required for non-anonymous logins.")
    return ("+login", login.username, login.password)


def build_steamcmd_app_info_command(
    *,
    steam_update: SteamUpdateConfig,
    command_prefix: tuple[str, ...],
) -> list[str]:
    """Build the SteamCMD command used to discover an app's release branches."""

    command = [*command_prefix, *build_steamcmd_login_arguments(steam_update)]
    command.extend(
        ["+app_info_update", "1", "+app_info_print", str(steam_update.app_id), "+quit"]
    )
    return command


class SteamCmdLaunchError(RuntimeError):
    """SteamCMD could not start and has not touched the installation."""


async def launch_steamcmd(command: Sequence[str], *, cwd: Path) -> asyncio.subprocess.Process:
    """Keep ownership through cancellation, even before the OS returns a process handle."""
    creation = asyncio.create_task(asyncio.create_subprocess_exec(
        *command, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        start_new_session=os.name == "posix",
    ))
    try:
        cancelled = await wait_with_deferred_cancellation(creation)
    except (OSError, ValueError) as error:
        raise SteamCmdLaunchError(f"Could not start SteamCMD ({type(error).__name__}).") from None
    process = creation.result()
    if cancelled:
        await stop_steamcmd(process)
        raise asyncio.CancelledError
    return process


def _signal_steamcmd(process: asyncio.subprocess.Process, *, kill: bool) -> None:
    try:
        if os.name == "posix":
            # SteamCMD can be a shell script. Its worker inherits the private process group.
            os.killpg(process.pid, signal.SIGKILL if kill else signal.SIGTERM)
        elif kill:
            process.kill()
        else:
            process.terminate()
    except ProcessLookupError:
        pass


async def stop_steamcmd(process: asyncio.subprocess.Process) -> None:
    """Reap the process and drain both pipes before releasing its installation."""
    async def drain(stream: asyncio.StreamReader | None) -> None:
        if stream is not None:
            while await stream.read(65536):
                pass

    async def stop() -> None:
        _signal_steamcmd(process, kill=False)
        # A wrapper can exit before its children, leaving its output pipes open.
        completion = asyncio.gather(process.wait(), drain(process.stdout), drain(process.stderr))
        try:
            async with asyncio.timeout(_STEAM_STOP_TIMEOUT_SECONDS):
                await asyncio.shield(completion)
        except TimeoutError:
            _signal_steamcmd(process, kill=True)
            await completion

    await wait_with_deferred_cancellation(asyncio.create_task(stop()))


async def _fetch_steam_update_branches(
    *,
    steam_update: SteamUpdateConfig,
    command_prefix: tuple[str, ...],
    working_directory: Path,
) -> tuple[SteamUpdateBranch, ...]:
    working_directory.mkdir(parents=True, exist_ok=True)
    command = build_steamcmd_app_info_command(
        steam_update=steam_update,
        command_prefix=command_prefix,
    )
    log.info(
        "Discovering Steam branches: app_id=%s cwd=%s",
        steam_update.app_id,
        working_directory,
    )
    process = await launch_steamcmd(command, cwd=working_directory)
    try:
        stdout, stderr = await asyncio.wait_for(
            process.communicate(), timeout=_STEAM_APP_INFO_TIMEOUT_SECONDS
        )
    except BaseException as xcp:
        await stop_steamcmd(process)
        if isinstance(xcp, TimeoutError):
            raise RuntimeError(
                f"SteamCMD branch discovery timed out for app {steam_update.app_id}."
            ) from xcp
        raise

    output = _decode_steamcmd_output(stdout) + "\n" + _decode_steamcmd_output(stderr)
    if process.returncode != 0:
        raise RuntimeError(
            f"SteamCMD branch discovery failed for app {steam_update.app_id} with exit code {process.returncode}."
        )
    branches = parse_steam_app_info_branches(output, app_id=steam_update.app_id)
    if steam_update.login.anonymous:
        with _STEAM_BRANCH_CACHE_LOCK:
            _STEAM_BRANCH_CACHE[steam_update.app_id] = _SteamBranchCacheEntry(
                branches=branches, captured_at_seconds=time.monotonic(),
            )
    log.info(
        "Discovered Steam branches: app_id=%s count=%s",
        steam_update.app_id,
        len(branches),
    )
    return branches


def parse_steam_app_info_branches(
    text: str, *, app_id: int
) -> tuple[SteamUpdateBranch, ...]:
    """Parse the ``depots.branches`` table printed by ``steamcmd +app_info_print``."""

    app_info_mapping = parse_steam_keyvalues_mapping(
        _extract_steam_app_info_vdf(text, app_id=app_id),
        source_label=f"Steam app info for {app_id}",
    )
    raw_app_info = _required_string_key_mapping(
        app_info_mapping.get(str(app_id)),
        error=f"Steam app info for {app_id} does not contain its root mapping.",
    )
    raw_depots = _required_string_key_mapping(
        raw_app_info.get("depots"),
        error=f"Steam app info for {app_id} does not contain depots.",
    )
    raw_branches = _required_string_key_mapping(
        raw_depots.get("branches"),
        error=f"Steam app info for {app_id} does not contain depot branches.",
    )

    branches: list[SteamUpdateBranch] = []
    for raw_branch_id, raw_branch in raw_branches.items():
        raw_branch = _required_string_key_mapping(
            raw_branch,
            error=f"Steam app info branch {raw_branch_id!r} is invalid.",
        )
        raw_description = raw_branch.get("description")
        if raw_description is not None and not isinstance(raw_description, str):
            raise ValueError(
                f"Steam app info branch {raw_branch_id!r} has an invalid description."
            )
        label = (
            raw_description.strip()
            if isinstance(raw_description, str) and raw_description.strip()
            else None
        )
        raw_build = raw_branch.get("buildid")
        build = None if raw_build in (None, "", "0") else raw_build
        if build is not None and (not isinstance(build, str) or not build.isdecimal()):
            raise ValueError("Steam branch build ID is invalid.")
        password_required = raw_branch.get("pwdrequired", "0")
        if password_required not in ("0", "1"):
            raise ValueError("Steam branch password requirement is invalid.")
        branches.append(SteamUpdateBranch(
            branch_id=raw_branch_id, label=label, build_id=int(build) if build is not None else None,
            password_required=password_required == "1",
        ))
    if not branches:
        raise ValueError(
            f"Steam app info for {app_id} does not list any depot branches."
        )
    return tuple(branches)


def parse_steam_keyvalues_mapping(text: str, *, source_label: str) -> dict[str, object]:
    """Parse a quoted Steam KeyValues document into a nested mapping."""

    tokens = _steam_keyvalues_tokens(text, source_label=source_label)
    payload, index = _parse_steam_keyvalues_block(
        tokens=tokens,
        index=0,
        stop_on_brace=False,
        source_label=source_label,
    )
    if index != len(tokens):
        raise ValueError(f"{source_label} has trailing tokens.")
    return payload


def _required_string_key_mapping(value: object, *, error: str) -> Mapping[str, object]:
    if not _is_string_key_mapping(value):
        raise ValueError(error)
    return value


def _is_string_key_mapping(value: object) -> TypeGuard[Mapping[str, object]]:
    if not isinstance(value, Mapping):
        return False
    mapping = cast(Mapping[object, object], value)
    return all(isinstance(key, str) for key in mapping)


def _extract_steam_app_info_vdf(text: str, *, app_id: int) -> str:
    root_match = re.search(rf'"{re.escape(str(app_id))}"\s*\{{', text)
    if root_match is None:
        raise ValueError(f"SteamCMD did not print app info for {app_id}.")
    opening_brace_index = text.find("{", root_match.start(), root_match.end())
    depth = 0
    in_string = False
    escaped = False
    for index in range(opening_brace_index, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[root_match.start() : index + 1]
    raise ValueError(f"Steam app info for {app_id} is missing a closing brace.")


def _steam_keyvalues_tokens(text: str, *, source_label: str) -> tuple[str, ...]:
    tokens: list[str] = []
    position = 0
    length = len(text)
    while position < length:
        char = text[position]
        if char.isspace():
            position += 1
            continue
        if text.startswith("//", position):
            newline_index = text.find("\n", position + 2)
            position = length if newline_index == -1 else newline_index + 1
            continue
        if char in "{}":
            tokens.append(char)
            position += 1
            continue
        if char != '"':
            raise ValueError(
                f"{source_label} contains an unexpected token near position {position}."
            )
        position += 1
        value_chars: list[str] = []
        while position < length:
            next_char = text[position]
            if next_char == "\\":
                if position + 1 >= length:
                    raise ValueError(
                        f"{source_label} contains an incomplete escape sequence."
                    )
                value_chars.append(text[position + 1])
                position += 2
                continue
            if next_char == '"':
                position += 1
                break
            value_chars.append(next_char)
            position += 1
        else:
            raise ValueError(f"{source_label} contains an unterminated string.")
        tokens.append("".join(value_chars))
    return tuple(tokens)


def _parse_steam_keyvalues_block(
    *,
    tokens: tuple[str, ...],
    index: int,
    stop_on_brace: bool,
    source_label: str,
) -> tuple[dict[str, object], int]:
    payload: dict[str, object] = {}
    while index < len(tokens):
        token = tokens[index]
        if token == "}":
            if not stop_on_brace:
                raise ValueError(
                    f"{source_label} contains an unexpected closing brace."
                )
            return payload, index + 1
        if token == "{":
            raise ValueError(f"{source_label} contains an unexpected opening brace.")
        key = token
        if key in payload:
            raise ValueError(f"{source_label} contains a duplicate key {key!r}.")
        index += 1
        if index >= len(tokens):
            raise ValueError(f"{source_label} is missing a value for {key!r}.")
        next_token = tokens[index]
        if next_token == "{":
            value, index = _parse_steam_keyvalues_block(
                tokens=tokens,
                index=index + 1,
                stop_on_brace=True,
                source_label=source_label,
            )
            payload[key] = value
            continue
        if next_token == "}":
            raise ValueError(f"{source_label} is missing a value for {key!r}.")
        payload[key] = next_token
        index += 1
    if stop_on_brace:
        raise ValueError(f"{source_label} is missing a closing brace.")
    return payload, index


def _decode_steamcmd_output(value: bytes | None) -> str:
    return "" if value is None else value.decode(encoding="utf-8", errors="replace")


def _discard_completed_steam_branch_fetch(
    *,
    app_id: int,
    task: asyncio.Future[tuple[SteamUpdateBranch, ...]],
) -> None:
    # A shielded discovery can outlive every waiter.
    if not task.cancelled():
        task.exception()
    with _STEAM_BRANCH_CACHE_LOCK:
        if _STEAM_BRANCH_FETCHES.get(app_id) is task:
            _STEAM_BRANCH_FETCHES.pop(app_id, None)
