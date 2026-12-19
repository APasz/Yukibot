from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum
from typing import Final


class RestartTarget(StrEnum):
    BOT = "bot"
    VOICE = "voice"
    SYSTEM = "system"


MIN_RESTART_INTERVAL_MINUTES: Final = 60
MAX_RESTART_INTERVAL_MINUTES: Final = 7 * 24 * 60
PORTAL_SYSTEMD_UNIT: Final[str] = "yukiportal.service"


def validate_restart_interval(minutes: int) -> int:
    if not MIN_RESTART_INTERVAL_MINUTES <= minutes <= MAX_RESTART_INTERVAL_MINUTES:
        raise ValueError(
            f"maintenance restart interval must be between {MIN_RESTART_INTERVAL_MINUTES} "
            f"and {MAX_RESTART_INTERVAL_MINUTES} minutes."
        )
    return minutes


def coalesce_restart_targets(targets: Iterable[RestartTarget]) -> RestartTarget | None:
    target_set: set[RestartTarget] = set[RestartTarget](targets)
    for target in (RestartTarget.SYSTEM, RestartTarget.BOT, RestartTarget.VOICE):
        if target in target_set:
            return target
    return None
