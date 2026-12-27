"""Render game activity as plain values shared by both app page renderers."""

from __future__ import annotations

import re
from typing import NamedTuple

from apps._app import AppVersionSource
from apps.sevendays.horde import HordeStatus
from node_api.app_state import NodeAppActivityProviderEntry, NodeAppRuntimeSummary, NodeAppTransitionState
from web_api.theme import BadgeTone
from web_api.workspace_shell import WorkspaceActivity, WorkspaceClock

from .app_control_contracts import RuntimeModel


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


def enabled_activity_providers(model: RuntimeModel) -> tuple[NodeAppActivityProviderEntry, ...]:
    return tuple(provider for provider in model.activity_providers if provider.enabled)


def visible_activity_providers(
    *,
    app_stats: NodeAppRuntimeSummary | None,
    activity_providers: tuple[NodeAppActivityProviderEntry, ...],
) -> tuple[NodeAppActivityProviderEntry, ...]:
    if app_stats is None or not app_stats.running:
        return ()
    if activity_providers is app_stats.activity_providers:
        return tuple(provider for provider in activity_providers if provider.enabled and provider.current_value is not None)
    live = {
        provider.provider_id.casefold(): provider
        for provider in app_stats.activity_providers
        if provider.enabled and provider.current_value is not None
    }
    return tuple(
        current for provider in activity_providers
        if provider.enabled and (current := live.get(provider.provider_id.casefold())) is not None
    )
