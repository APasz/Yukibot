from __future__ import annotations

import logging
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final

import config
from relay_notices import (
    MaintenanceNotice,
    MaintenanceStage,
    RelayNoticeSeverity,
    RelayNoticeSource,
    render_system_notice_text,
)
from restart_targets import (
    MAX_RESTART_INTERVAL_MINUTES,
    MIN_RESTART_INTERVAL_MINUTES,
    RestartTarget,
    coalesce_restart_targets,
    validate_restart_interval,
)

log = logging.getLogger(__name__)
_SCHEDULE_DISABLED_VALUES = frozenset({"", "off", "disabled", "none"})
RESTART_WARNING_TARGETS: Final = frozenset({RestartTarget.BOT, RestartTarget.SYSTEM})
FINAL_RESTART_WARNING_MINUTES: Final = 1
MIN_RESTART_SAVE_LEAD_MINUTES = 60


def _next_restart_timestamp(*, anchor_timestamp: int, interval_minutes: int, after_timestamp: int) -> int:
    """Return the first anchor-aligned restart strictly after the given timestamp."""
    interval_seconds = interval_minutes * 60
    intervals_to_next = (after_timestamp - anchor_timestamp) // interval_seconds + 1
    return anchor_timestamp + intervals_to_next * interval_seconds


@dataclass(frozen=True, slots=True)
class ScheduledRestartWarning:
    effective_target: RestartTarget
    matched_targets: tuple[RestartTarget, ...]
    scheduled_for: datetime
    lead_minutes: int


class MaintenanceService:
    _BOT_CONFIGURATION_PATH = Path("configuration.json")

    def __init__(self) -> None:
        self._bot_configuration_path = self._BOT_CONFIGURATION_PATH
        self._lock = threading.RLock()
        self._restart_schedules: dict[RestartTarget, config.PersistedRestartSchedule] = {}
        self._restart_warning = config.PersistedRestartWarning()
        self._warning_slots_sent: set[tuple[RestartTarget, str, int]] = set()
        self.reload()

    @property
    def restart_schedules(self) -> Mapping[RestartTarget, config.PersistedRestartSchedule]:
        with self._lock:
            return dict(self._restart_schedules)

    @property
    def restart_warning(self) -> config.PersistedRestartWarning:
        with self._lock:
            return self._restart_warning

    @property
    def restart_warning_lead_minutes(self) -> int:
        with self._lock:
            return self._restart_warning.lead_minutes

    def schedule_for(self, target: RestartTarget) -> config.PersistedRestartSchedule:
        with self._lock:
            return self._restart_schedules.get(target, config.PersistedRestartSchedule())

    def reload(self) -> bool:
        with self._lock:
            try:
                bot_config = config.load_bot_configuration(self._bot_configuration_path)
            except (OSError, ValueError) as xcp:
                log.warning(
                    "Maintenance config read failed path=%s: %s: %s",
                    self._bot_configuration_path,
                    type(xcp).__name__,
                    xcp,
                )
                return False

            self._cache_configuration(bot_config)
            return True

    def update_restart_intervals(
        self,
        schedules: Mapping[RestartTarget, int | None],
        *,
        anchor_timestamp: int | None = None,
        saved_at_timestamp: int | None = None,
    ) -> dict[RestartTarget, config.PersistedRestartSchedule]:
        with self._lock:
            if any(interval_minutes is not None for interval_minutes in schedules.values()) and anchor_timestamp is None:
                raise ValueError("Enabled restart schedules require an anchor timestamp.")
            anchor = anchor_timestamp
            if anchor is not None:
                anchor -= anchor % 60
            saved_at = saved_at_timestamp if saved_at_timestamp is not None else int(datetime.now().timestamp())
            if saved_at <= 0:
                raise ValueError("Schedule save time must be positive Unix seconds.")
            save_cutoff = saved_at + MIN_RESTART_SAVE_LEAD_MINUTES * 60
            bot_config = self._load_bot_configuration()
            next_schedules = dict(bot_config.maintenance.restart_schedules)
            for target, interval_minutes in schedules.items():
                current = next_schedules.get(target, config.PersistedRestartSchedule())
                if interval_minutes is None:
                    next_schedules[target] = current.model_copy(update={"enabled": False})
                    continue
                next_schedule = config.PersistedRestartSchedule(
                    enabled=True,
                    interval_minutes=interval_minutes,
                    anchor_timestamp=anchor,
                    last_triggered_timestamp=None,
                    skipped_through_timestamp=None,
                )
                if anchor is None:
                    raise RuntimeError("Enabled restart schedule unexpectedly has no anchor timestamp.")
                interval_seconds = interval_minutes * 60
                next_restart_timestamp = _next_restart_timestamp(
                    anchor_timestamp=anchor,
                    interval_minutes=interval_minutes,
                    after_timestamp=save_cutoff,
                )
                if next_restart_timestamp != anchor:
                    skipped_through_timestamp = next_restart_timestamp - interval_seconds
                    if skipped_through_timestamp <= 0:
                        next_schedule = next_schedule.model_copy(
                            update={"anchor_timestamp": next_restart_timestamp}
                        )
                    else:
                        next_schedule = next_schedule.model_copy(
                            update={"skipped_through_timestamp": skipped_through_timestamp}
                        )
                next_schedules[target] = next_schedule
            bot_config.maintenance = bot_config.maintenance.model_copy(update={"restart_schedules": next_schedules})
            config.save_bot_configuration(self._bot_configuration_path, bot_config)
            self._cache_configuration(bot_config)
            return dict(self._restart_schedules)

    def update_restart_warning_minutes(self, lead_minutes: int) -> int:
        with self._lock:
            warning = config.PersistedRestartWarning(lead_minutes=lead_minutes)
            bot_config = self._load_bot_configuration()
            bot_config.maintenance = bot_config.maintenance.model_copy(update={"restart_warning": warning})
            config.save_bot_configuration(self._bot_configuration_path, bot_config)
            self._cache_configuration(bot_config)
            return self.restart_warning_lead_minutes

    def due_restart_targets(
        self,
        *,
        now: datetime | None = None,
        available_targets: Sequence[RestartTarget],
    ) -> tuple[RestartTarget, ...]:
        local_now = (now or datetime.now().astimezone()).astimezone()
        return self._targets_due_by(local_now, available_targets=available_targets)

    def due_restart_target(
        self,
        *,
        now: datetime | None = None,
        available_targets: Sequence[RestartTarget],
    ) -> RestartTarget | None:
        return coalesce_restart_targets(self.due_restart_targets(now=now, available_targets=available_targets))

    def mark_triggered(
        self,
        targets: Iterable[RestartTarget],
        *,
        triggered_at: datetime | None = None,
    ) -> None:
        target_list = list(targets)
        if not target_list:
            return

        with self._lock:
            at = int((triggered_at or datetime.now().astimezone()).timestamp())
            bot_config = self._load_bot_configuration()
            next_schedules = dict(bot_config.maintenance.restart_schedules)
            for target in target_list:
                current = next_schedules.get(target, config.PersistedRestartSchedule())
                next_schedules[target] = current.model_copy(
                    update={
                        "last_triggered_timestamp": at,
                        "skipped_through_timestamp": None,
                    }
                )
            bot_config.maintenance = bot_config.maintenance.model_copy(update={"restart_schedules": next_schedules})
            config.save_bot_configuration(self._bot_configuration_path, bot_config)
            self._cache_configuration(bot_config)

    def skip_next_restart(self, target: RestartTarget) -> config.PersistedRestartSchedule:
        with self._lock:
            bot_config = self._load_bot_configuration()
            current = bot_config.maintenance.schedule_for(target)
            next_restart = self._next_restart_for_schedule(current)
            if next_restart is None:
                raise ValueError(f"Restart schedule {target.value!r} is not enabled.")
            skipped_through_timestamp = int(next_restart.timestamp())
            next_schedules = dict(bot_config.maintenance.restart_schedules)
            next_schedules[target] = current.model_copy(
                update={"skipped_through_timestamp": skipped_through_timestamp}
            )
            bot_config.maintenance = bot_config.maintenance.model_copy(update={"restart_schedules": next_schedules})
            config.save_bot_configuration(self._bot_configuration_path, bot_config)
            self._cache_configuration(bot_config)
            return self.schedule_for(target)

    def due_restart_warnings(
        self,
        *,
        now: datetime | None = None,
        available_targets: Sequence[RestartTarget],
    ) -> tuple[ScheduledRestartWarning, ...]:
        local_now = (now or datetime.now().astimezone()).astimezone()
        warnings: list[ScheduledRestartWarning] = []
        for lead_minutes in self._warning_offsets_minutes():
            scheduled_for = (local_now + timedelta(minutes=lead_minutes)).replace(second=0, microsecond=0)
            matched_targets = self._scheduled_targets_for_slot(
                scheduled_for,
                available_targets=available_targets,
            )
            if not matched_targets:
                continue
            effective_target = coalesce_restart_targets(matched_targets)
            if effective_target is None or effective_target not in RESTART_WARNING_TARGETS:
                continue
            warning_key = (effective_target, scheduled_for.isoformat(), lead_minutes)
            if warning_key in self._warning_slots_sent:
                continue
            self._warning_slots_sent.add(warning_key)
            warnings.append(
                ScheduledRestartWarning(
                    effective_target=effective_target,
                    matched_targets=matched_targets,
                    scheduled_for=scheduled_for,
                    lead_minutes=lead_minutes,
                )
            )
        return tuple(warnings)

    @staticmethod
    def parse_schedule_text(value: str) -> int | None:
        text = value.strip().lower()
        if text in _SCHEDULE_DISABLED_VALUES:
            return None
        try:
            interval_minutes = int(text)
        except ValueError as xcp:
            raise ValueError(
                f"Use whole minutes from {MIN_RESTART_INTERVAL_MINUTES} to {MAX_RESTART_INTERVAL_MINUTES}, or 'off'."
            ) from xcp
        return validate_restart_interval(interval_minutes)

    @staticmethod
    def format_schedule_text(schedule: config.PersistedRestartSchedule) -> str:
        if not schedule.enabled:
            return "off"
        return MaintenanceService.format_interval_minutes(schedule.interval_minutes)

    @staticmethod
    def format_schedule_input(schedule: config.PersistedRestartSchedule) -> str:
        if not schedule.enabled:
            return ""
        return str(schedule.interval_minutes)

    @staticmethod
    def format_interval_minutes(interval_minutes: int) -> str:
        days, remaining = divmod(interval_minutes, 24 * 60)
        hours, minutes = divmod(remaining, 60)
        parts: list[str] = []
        if days:
            parts.append(f"{days}d")
        if hours:
            parts.append(f"{hours}h")
        if minutes:
            parts.append(f"{minutes}m")
        return " ".join(parts) or "0m"

    def next_restart_at(self, target: RestartTarget) -> datetime | None:
        """Return the next unhandled restart, including an overdue occurrence."""
        return self._next_restart_for_schedule(self.schedule_for(target))

    @staticmethod
    def _next_restart_for_schedule(schedule: config.PersistedRestartSchedule) -> datetime | None:
        """Return the first unhandled restart aligned to the original anchor."""
        if not schedule.enabled or schedule.anchor_timestamp is None:
            return None
        handled_through = schedule.last_triggered_timestamp
        skipped_through = schedule.skipped_through_timestamp
        if skipped_through is not None and (handled_through is None or skipped_through > handled_through):
            handled_through = skipped_through
        next_timestamp = schedule.anchor_timestamp
        if handled_through is not None:
            next_timestamp = _next_restart_timestamp(
                anchor_timestamp=schedule.anchor_timestamp,
                interval_minutes=schedule.interval_minutes,
                after_timestamp=handled_through,
            )
        return datetime.fromtimestamp(next_timestamp).astimezone()

    @staticmethod
    def parse_warning_minutes_text(value: str) -> int:
        text = value.strip()
        if not text:
            raise ValueError("Use a whole number of minutes from 5 to 180, or 0 to disable.")
        try:
            minutes = int(text)
        except ValueError as xcp:
            raise ValueError("Use a whole number of minutes from 5 to 180, or 0 to disable.") from xcp
        try:
            return config.PersistedRestartWarning(lead_minutes=minutes).lead_minutes
        except ValueError as xcp:
            raise ValueError("Use a whole number of minutes from 5 to 180, or 0 to disable.") from xcp

    @staticmethod
    def format_warning_minutes_input(lead_minutes: int) -> str:
        return str(lead_minutes)

    @staticmethod
    def format_warning_minutes_display(lead_minutes: int) -> str:
        if lead_minutes == 0:
            return "disabled"
        return f"{lead_minutes}m"

    @classmethod
    def build_restart_warning_notice(cls, warning: ScheduledRestartWarning) -> MaintenanceNotice:
        return MaintenanceNotice(
            stage=MaintenanceStage.WARNING,
            target=warning.effective_target,
            source=RelayNoticeSource.BOT,
            severity=RelayNoticeSeverity.WARNING,
            matched_targets=warning.matched_targets,
            lead_minutes=warning.lead_minutes,
            scheduled_time_text=cls._format_scheduled_time_text(warning.scheduled_for),
        )

    @classmethod
    def build_restart_executing_notice(
        cls,
        *,
        effective_target: RestartTarget,
        matched_targets: Sequence[RestartTarget],
        scheduled_for: datetime,
    ) -> MaintenanceNotice:
        return MaintenanceNotice(
            stage=MaintenanceStage.EXECUTING,
            target=effective_target,
            source=RelayNoticeSource.BOT,
            severity=RelayNoticeSeverity.WARNING,
            matched_targets=tuple(matched_targets),
            scheduled_time_text=cls._format_scheduled_time_text(scheduled_for),
        )

    @classmethod
    def build_restart_completed_notice(
        cls,
        *,
        effective_target: RestartTarget,
        matched_targets: Sequence[RestartTarget],
        scheduled_for: datetime,
        summary_lines: Sequence[str] = (),
    ) -> MaintenanceNotice:
        return MaintenanceNotice(
            stage=MaintenanceStage.COMPLETED,
            target=effective_target,
            source=RelayNoticeSource.BOT,
            severity=RelayNoticeSeverity.INFO,
            matched_targets=tuple(matched_targets),
            scheduled_time_text=cls._format_scheduled_time_text(scheduled_for),
            summary_lines=tuple(summary_lines),
        )

    @classmethod
    def format_restart_warning_notice(cls, warning: ScheduledRestartWarning) -> str:
        return render_system_notice_text(cls.build_restart_warning_notice(warning))

    def _load_bot_configuration(self) -> config.BotConfiguration:
        if not self._bot_configuration_path.exists():
            return config.BotConfiguration()
        return config.load_bot_configuration(self._bot_configuration_path)

    def _cache_configuration(self, bot_config: config.BotConfiguration) -> None:
        self._restart_schedules = {
            target: bot_config.maintenance.schedule_for(target) for target in RestartTarget
        }
        self._restart_warning = bot_config.maintenance.restart_warning

    def _scheduled_targets_for_slot(
        self,
        slot_local: datetime,
        *,
        available_targets: Sequence[RestartTarget],
    ) -> tuple[RestartTarget, ...]:
        due_targets: list[RestartTarget] = []
        for target in available_targets:
            next_restart = self.next_restart_at(target)
            if next_restart is not None and next_restart.replace(second=0, microsecond=0) == slot_local.replace(
                second=0, microsecond=0
            ):
                due_targets.append(target)
        return tuple(due_targets)

    def _targets_due_by(
        self,
        now_local: datetime,
        *,
        available_targets: Sequence[RestartTarget],
    ) -> tuple[RestartTarget, ...]:
        due_targets: list[RestartTarget] = []
        for target in available_targets:
            next_restart = self.next_restart_at(target)
            if next_restart is None or next_restart > now_local:
                continue
            due_targets.append(target)
        return tuple(due_targets)

    def _warning_offsets_minutes(self) -> tuple[int, ...]:
        offsets = {FINAL_RESTART_WARNING_MINUTES}
        if (lead_minutes := self.restart_warning_lead_minutes) > 0:
            offsets.add(lead_minutes)
        return tuple(sorted(offsets, reverse=True))

    @staticmethod
    def _format_scheduled_time_text(scheduled_for: datetime) -> str:
        return scheduled_for.astimezone().strftime("%H:%M")
