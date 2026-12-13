"""Scheduled blood moons and VagrantStorms console state."""

import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from pathlib import Path
from typing import Final

from apps._config import AppVersion

DEFAULT_DAYLIGHT_LENGTH: Final[int] = 18
_DEFAULT_DUSK_HOUR: Final[int] = 22
_SANDBOX_DAYLIGHT_MIN_VERSION: Final[AppVersion] = AppVersion(main="3.0")
VAGRANT_STORMS_MOD_ID: Final[str] = "vagrantstorms"
VAGRANT_STORMS_STATUS_COMMAND: Final[str] = "vagrantstorm status"
_VAGRANT_STORMS_STATUS_RE = re.compile(
    r"\[VagrantStorms\] phase=(?P<phase>\w+), active=(?P<active>True|False), "
    r"anchor=\[[^\]]*\], bloodMoonActive=(?P<horde>True|False|), "
    r"bmPlayers=\d*, parties=\d*(?: \| nomad_clock(?:=OFF| day=\d+:.*))?"
)


class HordeStatus(StrEnum):
    CLEAR = "clear"
    BLOOD_MOON_SCHEDULED = "BM Scheduled"
    BLOOD_MOON_WARNING = "BM Warning"
    BLOOD_MOON_ACTIVE = "BM Active"
    VAGRANT_WARNING = "VagrantStorms Warning"
    VAGRANT_ACTIVE = "VagrantStorms Active"
    UNAVAILABLE = "Horde Status Unknown"

    @property
    def alert(self) -> bool:
        return self not in (HordeStatus.CLEAR, HordeStatus.BLOOD_MOON_SCHEDULED, HordeStatus.UNAVAILABLE)


class SandboxBloodMoonWarning(IntEnum):
    DISABLED = 0
    MORNING = 1
    EVENING = 2

    @property
    def hour(self) -> int:
        match self:
            case SandboxBloodMoonWarning.DISABLED:
                return -1
            case SandboxBloodMoonWarning.MORNING:
                return 8
            case SandboxBloodMoonWarning.EVENING:
                return 18


class VagrantStormPhase(StrEnum):
    IDLE = "Idle"
    WARNING = "Warning"
    ACTIVE = "Active"


@dataclass(frozen=True, slots=True)
class VagrantStormSnapshot:
    phase: VagrantStormPhase
    horde_active: bool | None
    observed_at: float

    @classmethod
    def from_console(cls, line: str) -> "VagrantStormSnapshot | None":
        match = _VAGRANT_STORMS_STATUS_RE.fullmatch(line)
        if match is None:
            if line.startswith("[VagrantStorms] phase="):
                raise ValueError(f"Invalid VagrantStorms status: {line}")
            return None
        phase = VagrantStormPhase(match.group("phase"))
        if (phase is VagrantStormPhase.ACTIVE) != (match.group("active") == "True"):
            raise ValueError(f"Inconsistent VagrantStorms phase: {line}")
        raw_horde = match.group("horde")
        return cls(
            phase=phase,
            horde_active=None if not raw_horde else raw_horde == "True",
            observed_at=time.monotonic(),
        )


def vagrant_storms_disable_vanilla(mod_directory: Path) -> bool:
    """Read the same launch-time preference as VagrantStorms."""
    pointer = mod_directory / "Config" / "vagrantstorms.xml"
    if not pointer.exists():
        return False
    for setting in ET.parse(pointer).getroot().iter("set"):
        if setting.get("name") != "disable_vanilla_bloodmoon":
            continue
        raw = setting.get("value", "").strip().casefold()
        if raw not in ("true", "false"):
            raise ValueError(
                f"Invalid VagrantStorms disable_vanilla_bloodmoon: {raw!r}"
            )
        return raw == "true"
    return False


def blood_moon_status(
    *,
    day: int,
    hour: int,
    scheduled_day: int | None,
    warning_hour: int | None,
    daylight_length: int | None,
    app_version: AppVersion | None,
) -> HordeStatus:
    """Resolve the announced schedule without treating missing inputs as clear."""
    if scheduled_day is None:
        return HordeStatus.UNAVAILABLE
    if scheduled_day < 1:
        return HordeStatus.CLEAR
    valid_daylight = daylight_length is not None and 0 <= daylight_length <= 24
    if daylight_length is not None and valid_daylight:
        # GameUtils.CalcDuskDawnHours; UL's sky lighting preferences are separate.
        dusk = max(_DEFAULT_DUSK_HOUR, min(daylight_length, 23))
        if app_version is not None and app_version.is_at_least(
            _SANDBOX_DAYLIGHT_MIN_VERSION
        ):
            if daylight_length in (0, 24):
                daylight_length = DEFAULT_DAYLIGHT_LENGTH
                dusk = _DEFAULT_DUSK_HOUR
            elif daylight_length < DEFAULT_DAYLIGHT_LENGTH:
                dusk = 12 + daylight_length // 2
        dawn = max(0, dusk - daylight_length)
        if (day == scheduled_day and hour >= dusk) or (
            day == scheduled_day + 1 and hour < dawn
        ):
            return HordeStatus.BLOOD_MOON_ACTIVE
    if day == scheduled_day:
        if warning_hour is None or not -1 <= warning_hour <= 23:
            return HordeStatus.UNAVAILABLE
        if 0 <= warning_hour <= hour:
            return HordeStatus.BLOOD_MOON_WARNING
    if day in (scheduled_day, scheduled_day + 1) and not valid_daylight:
        return HordeStatus.UNAVAILABLE
    if day <= scheduled_day:
        return HordeStatus.BLOOD_MOON_SCHEDULED
    return HordeStatus.CLEAR
