"""Render game activity as plain values shared by both app page renderers."""

from __future__ import annotations

import re
from typing import NamedTuple

from apps.sevendays.horde import HordeStatus
from node_api.app_state import NodeAppActivityProviderEntry
from web_api.workspace_shell import WorkspaceActivity, WorkspaceClock


class GameTime(NamedTuple):
    day: int
    hour: int
    urgent: bool


def game_time(value: str) -> GameTime | None:
    match = re.fullmatch(r"(!?)D([0-9]+)/H([0-9]+)", value)
    if match is None:
        return None
    warning, day, hour = match.groups()
    return GameTime(int(day), int(hour), bool(warning))


def activity_text(provider_id: str, label: str, value: str) -> str:
    if provider_id == "map_age":
        return value
    if provider_id == "day" and value.startswith("D") and value[1:].isdecimal():
        return f"Day {int(value[1:])}"
    if provider_id == "stage":
        tier, _, schematic = value.partition(":")
        if tier.startswith("T") and tier[1:].isdecimal():
            return f"Tier {int(tier[1:])}" + (
                f": {schematic.strip()}" if schematic.strip() else ""
            )
    return f"{label}: {value}"


def workspace_activity(provider: NodeAppActivityProviderEntry) -> WorkspaceActivity:
    value = provider.current_value
    if value is None:
        raise ValueError("Visible activity requires a current value.")
    key = provider.provider_id.casefold()
    clock = game_time(value) if key == "time" else None
    detail = provider.detail_value
    if clock is not None and clock.urgent and not detail:
        detail = HordeStatus.UNAVAILABLE.value
    return WorkspaceActivity(
        id=key,
        label=provider.label,
        value=WorkspaceClock(day=clock.day, hour=clock.hour)
        if clock
        else activity_text(key, provider.label, value),
        urgent=clock is not None and clock.urgent,
        detail=detail,
    )
