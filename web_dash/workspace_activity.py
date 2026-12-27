"""Project game activity and runtime status for the app workspace."""

from __future__ import annotations

import re
from typing import NamedTuple

from _utils import format_player_capacity
from apps._app import AppVersionSource
from apps.sevendays.horde import HordeStatus
from node_api.app_state import NodeAppActivityProviderEntry, NodeAppEntry, NodeAppRuntimeSummary, NodeAppTransitionState
from web_api.theme import BadgeTone
from web_api.workspace_shell import WorkspaceActivity, WorkspaceClock, WorkspaceControl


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


def player_count_text(
    stats: NodeAppEntry | NodeAppRuntimeSummary | None, *, require_capacity: bool = False,
) -> str | None:
    """Chat shows only complete counts. Home and the workspace also display a count on its own."""
    if stats is None or stats.player_count is None:
        return None
    capacity = format_player_capacity(stats.player_capacity)
    if capacity is None:
        return None if require_capacity else str(stats.player_count)
    return f"{stats.player_count} / {capacity}"


def runtime_status(stats: NodeAppRuntimeSummary | None) -> tuple[str, BadgeTone]:
    if stats is None:
        return "Unknown", "grey"
    if stats.transition_state is NodeAppTransitionState.STOPPING:
        return "Stopping", "warn"
    if stats.transition_state is NodeAppTransitionState.STARTING:
        return "Starting", "purple"
    if stats.running:
        return "Running", "purple"
    if not stats.enabled:
        return "Disabled", "red"
    if stats.runtime_fault is not None:
        return stats.runtime_fault.status_label, "red"
    return "Stopped", "warn"


def version_tooltip(version_source: AppVersionSource) -> str:
    if version_source is AppVersionSource.INSTALLED_FILES:
        return "Game version updated live"
    return "Game version updated upon start"


def start_stop_control(stats: NodeAppRuntimeSummary | None, *, start_blocked: bool) -> WorkspaceControl:
    """Resolve action, label, colour and availability from the same runtime snapshot."""
    if stats is not None:
        if stats.transition_state is NodeAppTransitionState.STARTING:
            return WorkspaceControl(action=None, label="Starting", disabled=True, tone="danger" if stats.running else "primary")
        if stats.transition_state is NodeAppTransitionState.STOPPING:
            return WorkspaceControl(action=None, label="Stopping", disabled=True, tone="danger")
        if stats.running:
            return WorkspaceControl(action="stop", label="Stop", disabled=False, tone="danger")
    if start_blocked:
        return WorkspaceControl(action=None, label="Blocked", disabled=True, tone="primary")
    return WorkspaceControl(action="start", label="Start", disabled=stats is None or not stats.enabled, tone="primary")


def kill_disabled(stats: NodeAppRuntimeSummary | None) -> bool:
    return stats is None or (not stats.running and stats.transition_state is not NodeAppTransitionState.STARTING)
