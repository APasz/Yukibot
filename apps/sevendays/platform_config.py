"""7D2D platform configuration and compatibility with retired EOS releases."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
import logging
from pathlib import Path
import re
import stat
from typing import Final

from _async_utils import run_blocking, run_blocking_owned, wait_with_deferred_cancellation
from _file import atomic_write_bytes
from apps._profile_models import NativePlatform as NativePlatform
from apps._config import AppVersion, SteamUpdateBranch
from apps._config_models import MAX_CONFIG_FILE_BYTES
from apps._installation_models import AppInstanceCreateRequest
from apps._settings import SettingsConflictError, watch_settings_files
from apps._steam import SteamCmdLaunchError
from apps._updater import (
    SteamAppManifestState, SteamCmd_Update_Manager, UpdateManagerApp, find_steam_app_manifest, read_steam_app_manifest,
)


log = logging.getLogger(__name__)
STEAM_APP_ID: Final[int] = 294420
SEVENDAYS_BUSY_MESSAGE = "7D2D startup or maintenance is already in progress."
PLATFORM_CONFIG_NAME = "platform.cfg"
PLATFORM_PROFILE_NOTICE = (
    "Changing crossplatform can change player profile IDs between EOS and Steam. "
    "Existing characters may appear reset until their player saves are migrated. "
    "Back up the save before changing this setting."
)
EOS_RETIREMENT_NOTICE = "EOS support ended on 14 December 2026 for game versions older than 3.0."
EOS_RETIREMENT_URL = (
    "https://support.7daystodie.com/hc/en-us/articles/"
    "56459240530452-Older-Builds-Pre-V3-0-Epic-Online-Services-Support-Ends-December-14"
)
_RELEASE_VERSION_RE = re.compile(r"[vV]?\s*(?P<major>\d+)\.\d+(?:\.\d+)*(?:\s*\([bB]\d+\))?")
_ALPHA_VERSION_RE = re.compile(r"(?:alpha|[aA])\s*\d+(?:\.\d+)*(?:[ _-].*)?", re.IGNORECASE)
_PROPERTY_KEY_RE = re.compile(r"[a-z][a-z0-9_]*")
_MOVING_STEAM_BRANCHES = frozenset({"public", "latest_experimental"})


class UnknownSevenDaysVersion(ValueError):
    """The installed game version cannot establish EOS compatibility."""


class CrossPlatform(StrEnum):
    NONE = "NONE"
    EOS = "EOS"


@dataclass(frozen=True, slots=True)
class SevenDaysPlatformConfig:
    native_platform: NativePlatform
    crossplatform: CrossPlatform
    content: str = field(repr=False)
    crossplatform_span: tuple[int, int] = field(repr=False)
    backend_platform: str | None = None
    server_platforms_span: tuple[int, int] | None = field(default=None, repr=False)

    @classmethod
    def parse(cls, content: str) -> SevenDaysPlatformConfig:
        if len(content.encode("utf-8")) > MAX_CONFIG_FILE_BYTES:
            raise ValueError(f"platform.cfg exceeds {MAX_CONFIG_FILE_BYTES} bytes.")
        values: dict[str, str] = {}
        spans: dict[str, tuple[int, int]] = {}
        offset = 0
        for number, raw_line in enumerate(content.splitlines(keepends=True), start=1):
            line = raw_line.rstrip("\r\n")
            line_offset = offset
            offset += len(raw_line)
            if not line.strip() or line.lstrip().startswith(("#", ";", "//")):
                continue
            key, separator, value = line.partition("=")
            if not separator or _PROPERTY_KEY_RE.fullmatch(key) is None or "=" in value:
                raise ValueError(f"Invalid platform.cfg assignment on line {number}; use key=value.")
            if key in values:
                raise ValueError(f"Duplicate platform.cfg setting: {key}.")
            values[key] = value.strip()
            if key in {"crossplatform", "serverplatforms"}:
                start = line_offset + len(key) + 1 + len(value) - len(value.lstrip())
                spans[key] = start, start + len(values[key])
        native_name = values.get("platform", "").casefold()
        native_platform = next((platform for platform in NativePlatform if platform.value.casefold() == native_name), None)
        if native_platform is None:
            raise ValueError("platform.cfg requires a valid platform setting (Steam, EOS, LAN, XBL or PSN).")
        try:
            crossplatform = CrossPlatform(values.get("crossplatform", "").upper())
        except ValueError as error:
            raise ValueError("platform.cfg requires one crossplatform setting: EOS or NONE.") from error
        backend_platform = values.get("backendplatform")
        if backend_platform is not None and not backend_platform:
            raise ValueError("platform.cfg backendplatform must not be empty.")
        return cls(
            native_platform, crossplatform, content, spans["crossplatform"],
            backend_platform=backend_platform, server_platforms_span=spans.get("serverplatforms"),
        )

    def _psn_removal(self) -> tuple[int, int, str] | None:
        """Game 1.4 aborts startup before it can discard PSN when EOS is off."""
        if self.server_platforms_span is None:
            return None
        start, end = self.server_platforms_span
        platforms = self.content[start:end]
        if NativePlatform.PSN not in platforms.upper():
            return None
        entries = platforms.split(",")
        remaining = [entry for entry in entries if entry.strip().upper() != NativePlatform.PSN]
        if len(remaining) == len(entries):
            return None
        if not any(entry.strip() for entry in remaining):
            raise ValueError("PSN requires EOS. Add another platform to serverplatforms and remove PSN.")
        return start, end, ",".join(remaining)

    def with_crossplatform(self, crossplatform: CrossPlatform) -> str:
        edits: list[tuple[int, int, str]] = []
        if self.crossplatform is not crossplatform:
            edits.append((*self.crossplatform_span, crossplatform.value))
        if crossplatform is CrossPlatform.NONE and (edit := self._psn_removal()) is not None:
            edits.append(edit)
        if not edits:
            return self.content
        content = self.content
        for start, end, value in sorted(edits, reverse=True):
            content = content[:start] + value + content[end:]
        return content

    def normalised(self, *, crossplatform: CrossPlatform | None = None) -> SevenDaysPlatformConfig:
        """Preview server platform repairs, preserving the identity provider unless explicitly changed."""
        content = self.with_crossplatform(crossplatform or self.crossplatform)
        return self if content == self.content else self.parse(content)

    def validate_compatibility(
        self, *, version: AppVersion | None, branch_id: str | None = None, directory: Path | None = None,
    ) -> None:
        if self.crossplatform is CrossPlatform.NONE:
            if self._psn_removal() is not None:
                raise ValueError("PSN requires EOS. In Configs > Platform Config, remove PSN from serverplatforms.")
            return
        if requires_disabled_crossplatform(version, branch_id=branch_id, directory=directory):
            raise ValueError(
                f"{EOS_RETIREMENT_NOTICE} Set crossplatform=NONE in Configs > Platform Config. "
                f"Remove PSN from serverplatforms if present. {PLATFORM_PROFILE_NOTICE}"
            )


def requires_disabled_crossplatform(
    version: AppVersion | None, *, branch_id: str | None = None, directory: Path | None = None,
) -> bool:
    """For installed servers prefer a pinned mount, then the game version, then the selected branch."""
    if directory is not None:
        known_version = version is not None and version.main is not None
        manifest = find_steam_app_manifest(directory, app_id=STEAM_APP_ID)
        if manifest is not None:
            # UserConfig can be a pending request. Only a mounted branch can override a detected version.
            branch_id = read_steam_app_manifest(manifest, app_id=STEAM_APP_ID, mounted_only=known_version).branch_id
        if known_version and (manifest is None or branch_id in _MOVING_STEAM_BRANCHES):
            branch_id = None
    candidate = branch_id
    if candidate is None and version is not None:
        candidate = version.main
    if candidate is not None:
        candidate = candidate.strip()
        if _ALPHA_VERSION_RE.fullmatch(candidate):
            return True
        if match := _RELEASE_VERSION_RE.fullmatch(candidate):
            return int(match.group("major")) < 3
        # Both moving channels have passed the EOS retirement's 3.0 boundary.
        if branch_id is not None and candidate in _MOVING_STEAM_BRANCHES:
            return False
    raise UnknownSevenDaysVersion("Cannot determine 7D2D EOS compatibility without a recognised game version or Steam branch.")


def load_platform_config(directory: Path) -> SevenDaysPlatformConfig:
    pointer = directory / PLATFORM_CONFIG_NAME
    mode = pointer.lstat().st_mode
    if stat.S_ISLNK(mode):
        raise ValueError("platform.cfg must not be a symbolic link.")
    if not stat.S_ISREG(mode):
        raise ValueError("platform.cfg must be a regular file.")
    with pointer.open("rb") as source:
        content = source.read(MAX_CONFIG_FILE_BYTES + 1)
    if len(content) > MAX_CONFIG_FILE_BYTES:
        raise ValueError(f"platform.cfg exceeds {MAX_CONFIG_FILE_BYTES} bytes.")
    return SevenDaysPlatformConfig.parse(content.decode("utf-8"))


def _write_platform_config(directory: Path, content: str, *, check: Callable[[], None] | None = None) -> None:
    pointer = directory / PLATFORM_CONFIG_NAME
    if pointer.is_symlink():
        raise ValueError("platform.cfg must not be a symbolic link.")
    atomic_write_bytes(pointer, content.encode("utf-8"), before_replace=check)


def configure_platform_file(
    directory: Path, *, version: AppVersion | None = None, branch_id: str | None = None,
    previous_crossplatform: CrossPlatform | None = None,
) -> None:
    crossplatform = (
        CrossPlatform.NONE if requires_disabled_crossplatform(version, branch_id=branch_id)
        else previous_crossplatform
    )
    sync_platform_config(directory, crossplatform=crossplatform)


def sync_platform_config(
    directory: Path, *, crossplatform: CrossPlatform | None = None,
    validate: Callable[[SevenDaysPlatformConfig], None] | None = None,
) -> SevenDaysPlatformConfig:
    """Apply platform repairs atomically and reject stale reads even when no write is needed."""
    check = watch_settings_files(directory / PLATFORM_CONFIG_NAME)
    parsed = load_platform_config(directory)
    updated = parsed.normalised(crossplatform=crossplatform)
    if validate is not None:
        validate(updated)
    if updated is parsed:
        check()
        return parsed
    _write_platform_config(directory, updated.content, check=check)
    if parsed.crossplatform is not updated.crossplatform:
        log.warning("Set %s crossplatform=%s. %s", directory / PLATFORM_CONFIG_NAME, updated.crossplatform, PLATFORM_PROFILE_NOTICE)
    else:
        log.info("Removed PSN from %s because EOS is disabled.", directory / PLATFORM_CONFIG_NAME)
    return updated


async def prepare_sevendays_platform_config(directory: Path, request: AppInstanceCreateRequest) -> None:
    await run_blocking_owned(configure_platform_file, directory, branch_id=request.steam_branch)


class SevenDaysSteamUpdater(SteamCmd_Update_Manager):
    """Retain the chosen identity provider when Steam replaces platform.cfg."""

    _post_update_version: AppVersion | None = None

    def __init__(self, app: UpdateManagerApp, *, maintenance_lock: asyncio.Lock) -> None:
        super().__init__(app)
        self._maintenance_lock = maintenance_lock

    def _detect_installed_version(self) -> AppVersion | None:
        return self._post_update_version or super()._detect_installed_version()

    async def _install_branch(self, *, branch: SteamUpdateBranch, validate: bool) -> SteamAppManifestState:
        if self._maintenance_lock.locked():
            raise RuntimeError(SEVENDAYS_BUSY_MESSAGE)
        async with self._maintenance_lock:
            return await self._install_platform_branch(branch=branch, validate=validate)

    async def _install_platform_branch(self, *, branch: SteamUpdateBranch, validate: bool) -> SteamAppManifestState:
        requires_disabled_crossplatform(None, branch_id=branch.branch_id)
        self._post_update_version = None
        previous_manifest = await run_blocking(self._safe_read_installed_manifest)
        previous: SevenDaysPlatformConfig | None = None
        pointer = self.app.directory / PLATFORM_CONFIG_NAME
        if pointer.exists() or pointer.is_symlink():
            previous = await run_blocking(load_platform_config, self.app.directory)
        succeeded = False
        try:
            current_manifest = await super()._install_branch(branch=branch, validate=validate)
            await run_blocking_owned(
                configure_platform_file, self.app.directory, branch_id=branch.branch_id,
                previous_crossplatform=previous.crossplatform if previous is not None else None,
            )
            if current_manifest.build_id is not None and current_manifest != previous_manifest:
                self._post_update_version = AppVersion(
                    steam_build=current_manifest.build_id, steam_branch=current_manifest.branch_id,
                )
            succeeded = True
            return current_manifest
        except (SettingsConflictError, SteamCmdLaunchError):
            # Leave concurrent edits and untouched preflight files alone.
            previous = None
            raise
        finally:
            if not succeeded and previous is not None:
                restoration = asyncio.create_task(run_blocking(_write_platform_config, self.app.directory, previous.content))
                if await wait_with_deferred_cancellation(restoration):
                    raise asyncio.CancelledError
