"""Project game activity and runtime status for the app workspace."""

from __future__ import annotations

import re
from typing import NamedTuple

from _utils import format_player_capacity
from apps._app import AppVersionSource
from apps.sevendays.horde import HordeStatus
from node_api.app_state import NodeAppActivityProviderEntry, NodeAppEntry, NodeAppRuntimeSummary, NodeAppTransitionState
from web_api.theme import BadgeTone
from web_api.workspace_shell import AppState, PowerControl, WorkspaceActivity, WorkspaceClock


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


class RuntimeStatus(NamedTuple):
    state: AppState
    label: str
    tone: BadgeTone


_STARTING = RuntimeStatus("starting", "Starting", "purple")
_STOPPING = RuntimeStatus("stopping", "Stopping", "warn")
_RUNNING = RuntimeStatus("running", "Running", "purple")
_DISABLED = RuntimeStatus("disabled", "Disabled", "red")
_STOPPED = RuntimeStatus("stopped", "Stopped", "warn")


def runtime_status(stats: NodeAppEntry | NodeAppRuntimeSummary) -> RuntimeStatus:
    """Keep Home, workspace and chat in sync even while the process is transitioning."""
    if stats.transition_state is NodeAppTransitionState.STOPPING:
        return _STOPPING
    if stats.transition_state is NodeAppTransitionState.STARTING:
        return _STARTING
    if stats.running:
        return _RUNNING
    if not stats.enabled:
        return _DISABLED
    if stats.runtime_fault is not None:
        return RuntimeStatus("crashed", stats.runtime_fault.status_label, "red")
    return _STOPPED


def version_tooltip(version_source: AppVersionSource) -> str:
    match version_source:
        case AppVersionSource.INSTALLED_FILES:
            return "Installed files (live)"
        case AppVersionSource.INSTANCE_CONFIG:
            return "Instance configuration"
        case AppVersionSource.STARTUP:
            return "Server startup"


# Frozen controls are shared across cards and live updates, including player-only changes.
_LIVE_CONTROLS = {
    _RUNNING.state: PowerControl(action="stop", label="Stop", disabled=False),
    _STARTING.state: PowerControl(action=None, label=_STARTING.label, disabled=True),
    _STOPPING.state: PowerControl(action=None, label=_STOPPING.label, disabled=True),
}
_BLOCKED_START = PowerControl(action=None, label="Blocked", disabled=True)
_START = PowerControl(action="start", label="Start", disabled=False)
_DISABLED_START = _START.model_copy(update={"disabled": True})


def start_stop_control(status: RuntimeStatus | None, *, start_blocked: bool) -> PowerControl:
    """Admission only affects Start. A running app can still be stopped at capacity."""
    if status is not None and (control := _LIVE_CONTROLS.get(status.state)) is not None:
        return control
    if start_blocked:
        return _BLOCKED_START
    return _DISABLED_START if status is None or status.state == "disabled" else _START


def kill_disabled(stats: NodeAppRuntimeSummary | None) -> bool:
    return stats is None or (not stats.running and stats.transition_state is not NodeAppTransitionState.STARTING)
