"""Pure node monitoring projections and edit validation."""

from __future__ import annotations

import re
from calendar import Day
from datetime import UTC, datetime, time, timedelta
from typing import Literal
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import config
from _manager import app_scope_from_name
from node_api.app_installer import NodeAppInstallerSettingsState
from node_api.app_state import NodeAppEntry
from node_api.node import NodeDiskManagementState
from node_api.system import NodeSystemLogEntry, NodeSystemSummary
from web_api.monitor_models import MonitorLog

from .constants import _MOD_WEB_REPOSITORY_URL

_RESTART_TIMEZONES: tuple[tuple[str, str], ...] = (
    ("UTC", "UTC"),
    ("Europe/London", "London"),
    ("Australia/Melbourne", "Melbourne"),
    ("Europe/Helsinki", "Helsinki"),
)
_NODE_SYSTEM_LOG_TAIL_LINES = 200
_MACHINE_LOG_PATH_PATTERN = re.compile(
    r"^_machine/(?P<log_class>[^/]+?)(?:\.(?P<session_index>[1-9][0-9]*))?\.jsonl$"
)


class MonitorFieldError(ValueError):
    """A domain constraint that belongs beside a specific monitor control."""

    def __init__(
        self,
        field: Literal["time", "timezone", "scopes", "primary", "secondary"],
        message: str,
    ) -> None:
        super().__init__(message)
        self.field = field


def restart_anchor_timestamp(
    weekday: Day,
    time_value: str,
    timezone_name: str,
    *,
    now_timestamp: int | None = None,
) -> int:
    try:
        local_time = time.fromisoformat(time_value)
    except ValueError as xcp:
        raise MonitorFieldError("time", "Choose an anchor time.") from xcp
    if (
        local_time.tzinfo is not None
        or local_time.second != 0
        or local_time.microsecond != 0
    ):
        raise MonitorFieldError(
            "time", "The anchor time must use local hours and minutes."
        )
    try:
        timezone = ZoneInfo(timezone_name)
    except (ValueError, ZoneInfoNotFoundError) as xcp:
        raise MonitorFieldError(
            "timezone", "The selected timezone is unavailable."
        ) from xcp
    local_now = (
        datetime.now(timezone)
        if now_timestamp is None
        else datetime.fromtimestamp(now_timestamp, timezone)
    )
    days_ahead = (weekday - local_now.weekday()) % len(Day)
    local_date = (local_now + timedelta(days=days_ahead)).date()
    local_datetime = datetime.combine(local_date, local_time)
    if local_datetime <= local_now.replace(tzinfo=None):
        local_datetime += timedelta(days=len(Day))
    earlier = local_datetime.replace(tzinfo=timezone, fold=0)
    later = local_datetime.replace(tzinfo=timezone, fold=1)
    round_trip = earlier.astimezone(UTC).astimezone(timezone).replace(tzinfo=None)
    if round_trip != local_datetime:
        raise MonitorFieldError(
            "time", "That local time does not exist because of daylight saving."
        )
    if earlier.utcoffset() != later.utcoffset():
        raise MonitorFieldError(
            "time",
            "That local time is ambiguous because of daylight saving. Choose another time or UTC.",
        )
    return int(earlier.timestamp())


def scope_states(app_entries: tuple[NodeAppEntry, ...]) -> dict[str, bool]:
    running: dict[str, bool] = {}
    for entry in app_entries:
        scope = entry.scope or app_scope_from_name(entry.name)
        if scope and (key := scope.strip().casefold()):
            running[key] = running.get(key, False) or entry.running
    states = {
        scope.display_name: running.pop(scope.value)
        for scope in config.AppScopes
        if scope.value in running
    }
    states.update(
        (name.replace("_", " ").title(), running[name]) for name in sorted(running)
    )
    return states


def machine_logs(entries: tuple[NodeSystemLogEntry, ...]) -> tuple[MonitorLog, ...]:
    logs = (
        MonitorLog(
            path=entry.relative_path,
            category=match["log_class"].replace("_", " ").title(),
            session=int(match["session_index"] or 0),
            size=entry.size_bytes,
            modified=entry.modified_at_epoch_seconds,
        )
        for entry in entries
        if (match := _MACHINE_LOG_PATH_PATTERN.fullmatch(entry.relative_path))
    )
    return tuple(sorted(logs, key=lambda log: (log.category.casefold(), log.session)))


def deployment_commit_url(system_summary: NodeSystemSummary) -> str | None:
    revision: str | None = system_summary.deployment_revision
    if revision is None:
        return None
    return f"{_MOD_WEB_REPOSITORY_URL}/commit/{quote(revision, safe='')}"


def build_node_disk_preferences(
    *,
    initial_settings: NodeDiskManagementState,
    selected_activity_mounts: tuple[str, ...],
    primary_mount: str | None,
    secondary_mount: str | None,
    label_values: dict[str, str],
) -> config.PersistedDiskPreferences:
    discovered_mounts = tuple(disk.mountpoint for disk in initial_settings.disks)
    discovered_mount_set = set(discovered_mounts)
    selected_activity_set = set(selected_activity_mounts)
    if not selected_activity_set <= discovered_mount_set:
        raise ValueError("Activity disks contain an unknown mountpoint.")

    allowed_primary_mounts = discovered_mount_set | {
        initial_settings.preferences.primary_mount
    }
    if primary_mount is not None and primary_mount not in allowed_primary_mounts:
        raise MonitorFieldError("primary", "Primary disk is not available.")
    allowed_secondary_mounts = discovered_mount_set | {
        initial_settings.preferences.secondary_mount
    }
    if secondary_mount is not None and secondary_mount not in allowed_secondary_mounts:
        raise MonitorFieldError("secondary", "Secondary disk is not available.")

    initial_activity_set = {
        disk.mountpoint for disk in initial_settings.disks if disk.is_activity
    }
    activity_mounts = initial_settings.preferences.activity_mounts
    if selected_activity_set != initial_activity_set:
        # An unplugged disk has no checkbox. Keep its selection and the configured order.
        previous = activity_mounts or ()
        existing = set(previous)
        deselected = discovered_mount_set - selected_activity_set
        activity_mounts = [mount for mount in previous if mount not in deselected]
        activity_mounts.extend(
            mount for mount in discovered_mounts if mount in selected_activity_set and mount not in existing
        )
    labels = {
        mountpoint: label
        for mountpoint, label in initial_settings.preferences.labels.items()
        if mountpoint not in discovered_mount_set
    }
    for mountpoint in discovered_mounts:
        label = label_values.get(mountpoint)
        if label is None:
            raise RuntimeError(f"Missing disk label control for {mountpoint!r}.")
        if stripped_label := label.strip():
            labels[mountpoint] = stripped_label

    return config.PersistedDiskPreferences(
        activity_mounts=activity_mounts,
        labels=labels,
        primary_mount=primary_mount,
        secondary_mount=secondary_mount,
    )


def build_app_installer_settings(
    *,
    initial_settings: NodeAppInstallerSettingsState,
    app_installs_enabled: bool,
    selected_scopes: tuple[str, ...],
) -> config.AppInstallerSettings:
    if not app_installs_enabled:
        return config.AppInstallerSettings(allowed_scopes=())

    selected_settings = config.AppInstallerSettings(allowed_scopes=selected_scopes)
    supported_scope_keys = {
        app.scope.casefold() for app in initial_settings.available_apps
    }
    selected_scope_keys = set(selected_settings.allowed_scopes or ())
    if not selected_scope_keys:
        if (
            initial_settings.settings.allowed_scopes is None
            and not supported_scope_keys
        ):
            return config.AppInstallerSettings()
        raise MonitorFieldError("scopes", "Choose at least one allowed app.")
    if (
        initial_settings.settings.allowed_scopes is None
        and selected_scope_keys == supported_scope_keys
        and len(selected_settings.allowed_scopes or ()) == len(supported_scope_keys)
    ):
        return config.AppInstallerSettings()
    return selected_settings
