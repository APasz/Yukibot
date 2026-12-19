"""System telemetry, history, and log browsing for the node API."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from hashlib import sha256
from itertools import chain, groupby
from pathlib import Path
from typing import Final

import psutil
from pydantic import TypeAdapter

import config
from _file import atomic_write_bytes, read_log_tail
from _manager import App_Manager
from _sys import Stats_System, StatsDiskSnapshot, StatsSystemSnapshot
from apps._app import App
from cache_safety import prepare_private_cache_directory
from deployment_metadata import DeploymentMetadata

from .process import NodeAppProcessSummary
from .system import (
    NodeSystemDiskSummary,
    NodeSystemHistory,
    NodeSystemLogCatalog,
    NodeSystemLogEntry,
    NodeSystemLogTail,
    NodeSystemSample,
    NodeSystemSummary,
    NodeThresholds,
)

_APP_PROCESS_MAX_INTERVAL_SECONDS: Final[float] = 30.0


@dataclass(frozen=True, slots=True)
class _TimedSystemSummary:
    captured_at_seconds: float
    summary: NodeSystemSummary


@dataclass(frozen=True, slots=True)
class _ProcessCounters:
    cpu_seconds: float
    read_bytes: int | None
    write_bytes: int | None


@dataclass(frozen=True, slots=True)
class _TimedAppProcessSummary:
    sampled_at_seconds: float
    summary: NodeAppProcessSummary
    counters: dict[tuple[int, float], _ProcessCounters]


_HISTORY = TypeAdapter(NodeSystemHistory)
_FLUSH_SECONDS = 60
# Only roll up complete, aligned buckets. Repeated compaction leaves old buckets intact.
_HISTORY_TIERS = ((6 * 3600, 300), (3600, 60))


def compact_history(
    samples: tuple[NodeSystemSample, ...], *, now: int, retention: int
) -> tuple[NodeSystemSample, ...]:
    cutoffs = tuple(
        ((now - age) // interval * interval, interval)
        for age, interval in _HISTORY_TIERS
    )

    def bucket(sample: NodeSystemSample) -> tuple[int, int]:
        timestamp = sample.captured_at_epoch_seconds
        for cutoff, interval in cutoffs:
            if timestamp < cutoff:
                return interval, timestamp // interval
        return sample.interval_seconds, timestamp

    def average(values: Iterable[int | None]) -> int | None:
        valid = [value for value in values if value is not None]
        return round(sum(valid) / len(valid)) if valid else None

    retained = (
        sample
        for sample in samples
        if now - retention <= sample.captured_at_epoch_seconds <= now
    )
    result: list[NodeSystemSample] = []
    for (interval, _), group in groupby(retained, bucket):
        items = tuple(group)
        if len(items) == 1 and items[0].interval_seconds == interval:
            result.append(items[0])
        else:
            result.append(
                NodeSystemSample(
                    captured_at_epoch_seconds=items[-1].captured_at_epoch_seconds,
                    interval_seconds=interval,
                    cpu_percent=average(item.cpu_percent for item in items),
                    ram_percent=average(item.ram_percent for item in items),
                    storage_percent=average(item.storage_percent for item in items),
                )
            )
    return tuple(result)


class NodeSystemMonitoringService:
    """Owns cached system observations and the system-log catalogue."""

    def __init__(
        self,
        *,
        node_name: Callable[[], str],
        http_exception: Callable[[int, str], Exception],
        logger: logging.Logger,
        summary_cache_ttl_seconds: float,
        history_retention_seconds: int,
        history_interval_seconds: int,
        max_log_lines: int,
    ) -> None:
        if summary_cache_ttl_seconds <= 0:
            raise ValueError("System summary cache TTL must be positive.")
        if history_retention_seconds <= 0:
            raise ValueError("System history retention must be positive.")
        if type(history_interval_seconds) is not int or history_interval_seconds <= 0:
            raise ValueError(
                "System history interval must be a positive whole number of seconds."
            )
        if max_log_lines <= 0:
            raise ValueError("System log line limit must be positive.")
        self._node_name = node_name
        self._manager: App_Manager | None = None
        self._http_exception = http_exception
        self._log = logger
        self._summary_cache_ttl_seconds = summary_cache_ttl_seconds
        self._history_retention_seconds = history_retention_seconds
        self._history_interval_seconds = history_interval_seconds
        self._max_log_lines = max_log_lines
        self._summary_cache: _TimedSystemSummary | None = None
        self._summary_cache_lock = threading.RLock()
        self._history: deque[NodeSystemSample] = deque(
            maxlen=history_retention_seconds // history_interval_seconds + 1
        )
        self._history_lock = threading.Lock()
        self._storage_lock = threading.Lock()
        self._storage: Path | None = None
        self._thresholds: NodeThresholds | None = None
        self._last_flush = 0.0
        self._process_lock = threading.RLock()
        self._process_cache: dict[str, _TimedAppProcessSummary] = {}

    def set_manager(self, manager: App_Manager) -> None:
        self._manager = manager
        with self._process_lock:
            self._process_cache.clear()

    def build_app_process_summary(self, app: App) -> NodeAppProcessSummary:
        """Sample the owned process tree without blocking for a CPU interval."""
        with self._process_lock:
            if not app.check_running():
                self._process_cache.pop(app.name, None)
                return NodeAppProcessSummary(
                    state="stopped", captured_at_ms=round(time.time() * 1000)
                )
            owned_process = app.process
            if owned_process is None:
                self._process_cache.pop(app.name, None)
                return NodeAppProcessSummary(
                    state="unavailable", captured_at_ms=round(time.time() * 1000)
                )
            try:
                root = psutil.Process(owned_process.pid)
                root_started_at = root.create_time()
                started_at_ms = round(root_started_at * 1000)
                now = time.monotonic()
                previous = self._process_cache.get(app.name)
                if (
                    previous is not None
                    and previous.summary.pid == root.pid
                    and (root.pid, root_started_at) in previous.counters
                    and now - previous.sampled_at_seconds
                    < self._summary_cache_ttl_seconds
                ):
                    return previous.summary
                counters: dict[tuple[int, float], _ProcessCounters] = {}
                memory_rss_bytes = 0
                thread_count = 0
                for process in (root, *root.children(recursive=True)):
                    try:
                        with process.oneshot():
                            identity = (process.pid, process.create_time())
                            cpu = process.cpu_times()
                            memory = process.memory_info().rss
                            threads = process.num_threads()
                            try:
                                io = process.io_counters()
                            except (
                                AttributeError,
                                NotImplementedError,
                                psutil.AccessDenied,
                            ):
                                read_bytes = write_bytes = None
                            else:
                                read_bytes, write_bytes = io.read_bytes, io.write_bytes
                            if not process.is_running():
                                raise psutil.NoSuchProcess(process.pid)
                            counters[identity] = _ProcessCounters(
                                cpu.user + cpu.system, read_bytes, write_bytes
                            )
                            memory_rss_bytes += memory
                            thread_count += threads
                    except psutil.NoSuchProcess, psutil.ZombieProcess:
                        if process is root:
                            raise
                if app.process is not owned_process or not app.check_running():
                    raise psutil.NoSuchProcess(root.pid)
            except psutil.Error, OSError:
                self._process_cache.pop(app.name, None)
                return NodeAppProcessSummary(
                    state="unavailable", captured_at_ms=round(time.time() * 1000)
                )

            sampled_at = time.monotonic()
            cpu_percent = read_rate = write_rate = None
            # Changing tree membership starts a fresh interval, including after PID reuse.
            if previous is not None and counters.keys() == previous.counters.keys():
                elapsed = sampled_at - previous.sampled_at_seconds
                if 0 < elapsed <= _APP_PROCESS_MAX_INTERVAL_SECONDS:
                    cpu_percent = (
                        sum(
                            max(
                                0,
                                value.cpu_seconds - previous.counters[key].cpu_seconds,
                            )
                            for key, value in counters.items()
                        )
                        / elapsed
                        * 100
                    )
                    read_rate = self._process_io_rate(
                        counters, previous.counters, elapsed, read=True
                    )
                    write_rate = self._process_io_rate(
                        counters, previous.counters, elapsed, read=False
                    )
            summary = NodeAppProcessSummary(
                state="running",
                captured_at_ms=round(time.time() * 1000),
                pid=root.pid,
                started_at_ms=started_at_ms,
                process_count=len(counters),
                cpu_percent=cpu_percent,
                memory_rss_bytes=memory_rss_bytes,
                thread_count=thread_count,
                read_bytes_per_second=read_rate,
                write_bytes_per_second=write_rate,
            )
            self._process_cache[app.name] = _TimedAppProcessSummary(
                sampled_at, summary, counters
            )
            return summary

    @staticmethod
    def _process_io_rate(
        current: dict[tuple[int, float], _ProcessCounters],
        previous: dict[tuple[int, float], _ProcessCounters],
        elapsed: float,
        *,
        read: bool,
    ) -> float | None:
        total = 0
        for key, value in current.items():
            before = previous[key]
            new = value.read_bytes if read else value.write_bytes
            old = before.read_bytes if read else before.write_bytes
            if new is None or old is None:
                return None
            total += max(0, new - old)
        return total / elapsed

    def invalidate_summary_cache(self) -> None:
        with self._summary_cache_lock:
            self._summary_cache = None

    def build_summary(self, *, force_refresh: bool = False) -> NodeSystemSummary:
        with self._summary_cache_lock:
            now = time.monotonic()
            cached = self._summary_cache
            if (
                not force_refresh
                and cached is not None
                and now - cached.captured_at_seconds < self._summary_cache_ttl_seconds
            ):
                return cached.summary
            summary = self._build_summary_uncached()
            self._record_sample(summary)
            self._summary_cache = _TimedSystemSummary(
                captured_at_seconds=time.monotonic(),
                summary=summary,
            )
            return summary

    def open_storage(self, root: Path) -> None:
        """Initialise node-local storage once the node identity is configured."""
        identity = sha256(self._node_name().casefold().encode()).hexdigest()
        directory = root / identity
        with self._storage_lock:
            prepare_private_cache_directory(root)
            prepare_private_cache_directory(directory)
            self._storage = directory
            settings = directory / "thresholds.json"
            try:
                thresholds = (
                    NodeThresholds.model_validate_json(settings.read_bytes())
                    if settings.exists()
                    else NodeThresholds.defaults()
                )
            except OSError, ValueError:
                self._log.exception(
                    "Unreadable monitoring thresholds for %s", self._node_name()
                )
                thresholds = None
            with self._summary_cache_lock:
                self._thresholds = thresholds
                self._summary_cache = None
            path = directory / "history.json"
            if not path.exists():
                return
            try:
                history = _HISTORY.validate_json(path.read_bytes(), strict=True)
                restored = compact_history(
                    history.samples,
                    now=int(time.time()),
                    retention=self._history_retention_seconds,
                )
            except OSError, ValueError:
                self._log.exception("Unreadable history for %s", self._node_name())
                return
            with self._history_lock:
                if self._history:
                    first = self._history[0].captured_at_epoch_seconds
                    restored = tuple(
                        item
                        for item in restored
                        if item.captured_at_epoch_seconds < first
                    )
                self._history = deque(
                    chain(restored, self._history), maxlen=self._history.maxlen
                )

    def save_thresholds(self, thresholds: NodeThresholds) -> NodeThresholds:
        with self._storage_lock:
            if self._storage is None:
                raise self._http_exception(503, "Monitoring storage is unavailable.")
            atomic_write_bytes(
                self._storage / "thresholds.json",
                thresholds.model_dump_json().encode(),
                private=True,
            )
            with self._summary_cache_lock:
                self._thresholds = thresholds
                self._summary_cache = None
        return thresholds

    def sample_history(self) -> None:
        self.build_summary(force_refresh=True)
        self.flush_history()

    def flush_history(self, *, force: bool = False) -> None:
        """Serialise flushes so a slow worker cannot overwrite the shutdown snapshot."""
        with self._storage_lock:
            if not force and time.monotonic() - self._last_flush < _FLUSH_SECONDS:
                return
            with self._history_lock:
                samples = compact_history(
                    tuple(self._history),
                    now=int(time.time()),
                    retention=self._history_retention_seconds,
                )
                self._history.clear()
                self._history.extend(samples)
            if self._storage is not None:
                atomic_write_bytes(
                    self._storage / "history.json",
                    _HISTORY.dump_json(self._history_snapshot(samples)),
                    private=True,
                )
            self._last_flush = time.monotonic()

    def build_history(self) -> NodeSystemHistory:
        with self._history_lock:
            samples = tuple(self._history)
        return self._history_snapshot(samples)

    def _history_snapshot(
        self, samples: tuple[NodeSystemSample, ...]
    ) -> NodeSystemHistory:
        return NodeSystemHistory(
            retention_seconds=self._history_retention_seconds,
            sample_interval_seconds=self._history_interval_seconds,
            samples=samples,
        )

    def build_log_catalog(self) -> NodeSystemLogCatalog:
        return NodeSystemLogCatalog(
            node=self._node_name(),
            entries=tuple(entry for entry, _path in self._log_entries_with_paths()),
        )

    def build_log_tail(
        self, *, log_path: str, max_lines: int = 200
    ) -> NodeSystemLogTail:
        if max_lines < 1 or max_lines > self._max_log_lines:
            raise ValueError(
                f"System log line limit must be between 1 and {self._max_log_lines}."
            )
        path_by_relative_path = {
            entry.relative_path: (entry, path)
            for entry, path in self._log_entries_with_paths()
        }
        resolved = path_by_relative_path.get(log_path)
        if resolved is None:
            raise self._http_exception(404, "Unknown system log.")
        entry, path = resolved
        try:
            tail = read_log_tail(path, max_lines=max_lines)
        except OSError as xcp:
            raise self._http_exception(500, f"System log read failed: {xcp}") from xcp
        return NodeSystemLogTail(
            node=self._node_name(),
            entry=entry,
            lines=tail.lines,
            truncated=tail.truncated,
        )

    def _record_sample(self, summary: NodeSystemSummary) -> None:
        sample = NodeSystemSample.from_summary(
            summary, interval_seconds=self._history_interval_seconds
        )
        with self._history_lock:
            if self._history:
                previous = self._history[-1]
                elapsed = (
                    sample.captured_at_epoch_seconds
                    - previous.captured_at_epoch_seconds
                )
                if elapsed < 0:
                    self._history.clear()
                elif elapsed < self._history_interval_seconds:
                    return
            self._history.append(sample)

    def _log_entries_with_paths(self) -> tuple[tuple[NodeSystemLogEntry, Path], ...]:
        log_root = config.DIR_LOG.resolve(strict=False)
        if not log_root.exists():
            return ()
        if not log_root.is_dir():
            raise RuntimeError(f"System log directory is not a directory: {log_root}")

        candidates = sorted(
            (candidate for candidate in log_root.rglob("*") if candidate.is_file()),
            key=lambda candidate: (
                len(candidate.relative_to(log_root).parts),
                candidate.as_posix().casefold(),
            ),
        )
        entries_by_target: dict[Path, tuple[NodeSystemLogEntry, Path]] = {}
        for candidate in candidates:
            relative_path = candidate.relative_to(log_root).as_posix()
            try:
                target_path = candidate.resolve(strict=True)
                if not target_path.is_relative_to(log_root):
                    self._log.warning(
                        "Skipping system log outside log directory: path=%s", candidate
                    )
                    continue
                stat = target_path.stat()
            except OSError as xcp:
                self._log.warning(
                    "Skipping unreadable system log: path=%s error=%s", candidate, xcp
                )
                continue
            entries_by_target.setdefault(
                target_path,
                (
                    NodeSystemLogEntry(
                        relative_path=relative_path,
                        size_bytes=stat.st_size,
                        modified_at_epoch_seconds=max(0, int(stat.st_mtime)),
                    ),
                    target_path,
                ),
            )
        return tuple(
            sorted(
                entries_by_target.values(),
                key=lambda item: item[0].relative_path.casefold(),
            )
        )

    def _build_summary_uncached(self) -> NodeSystemSummary:
        cpu_percent: int | None = None
        cpu_per_core_percent: tuple[int, ...] = ()
        ram_percent: int | None = None
        ram_used_bytes: int | None = None
        ram_total_bytes: int | None = None
        storage_percent: int | None = None
        storage_free_bytes: int | None = None
        storage_total_bytes: int | None = None
        disks: tuple[NodeSystemDiskSummary, ...] = ()
        bot_uptime_seconds: int | None = None
        uptime_seconds: int | None = None
        cpu_points_available: int | None = None
        cpu_points_capacity: int | None = None
        ram_points_available: int | None = None
        ram_points_capacity: int | None = None
        running_names: tuple[str, ...] = ()
        running_app_ids: tuple[str, ...] = ()
        running_app_scopes: tuple[str, ...] = ()
        start_blocked_app_ids: tuple[str, ...] = ()
        deployment_metadata: DeploymentMetadata | None = (
            config.MOD_WEB_DEPLOYMENT_METADATA
        )
        deployment_version = (
            deployment_metadata.version
            if deployment_metadata is not None
            else "indev"
            if config.INDEV
            else None
        )
        deployment_revision = (
            config.MOD_WEB_BUILD_SHA
            if deployment_metadata is None
            else deployment_metadata.revision
        )
        deployed_at_epoch_seconds = (
            None
            if deployment_metadata is None
            else int(deployment_metadata.deployed_at.timestamp())
        )

        try:
            system_stats = Stats_System()
            snapshot: StatsSystemSnapshot = system_stats.system_snapshot(refresh=True)
        except Exception as xcp:
            self._log.warning(
                "Node API system stats failed: node=%s error=%s", self._node_name(), xcp
            )
        else:
            cpu_percent = snapshot.cpu_percent
            cpu_per_core_percent = snapshot.cpu_per_core_percent
            ram_percent = snapshot.ram_percent
            ram_used_bytes = snapshot.ram_used_bytes
            ram_total_bytes = snapshot.ram_total_bytes
            primary_disk: StatsDiskSnapshot | None = snapshot.primary_disk
            if primary_disk is not None:
                storage_percent = primary_disk.percent
                storage_free_bytes = primary_disk.free_bytes
                storage_total_bytes = primary_disk.total_bytes
            disks = tuple(
                NodeSystemDiskSummary(
                    mountpoint=disk.mountpoint_text,
                    label=disk.display_name,
                    percent=disk.percent,
                    free_bytes=disk.free_bytes,
                    total_bytes=disk.total_bytes,
                )
                for disk in snapshot.disks
            )
        try:
            bot_uptime_seconds = max(
                0, int(time.time() - psutil.Process().create_time())
            )
        except Exception as xcp:
            self._log.warning(
                "Node API bot uptime probe failed: node=%s error=%s",
                self._node_name(),
                xcp,
            )
        try:
            uptime_seconds = max(0, int(time.time() - psutil.boot_time()))
        except Exception as xcp:
            self._log.warning(
                "Node API uptime probe failed: node=%s error=%s", self._node_name(), xcp
            )

        manager = self._manager
        if manager is not None:
            try:
                admission = manager.admission_summary()
            except Exception as xcp:
                self._log.warning(
                    "Node API admission summary failed: node=%s error=%s",
                    self._node_name(),
                    xcp,
                )
                running = manager.running_apps()
            else:
                running = admission.running
                start_blocked_app_ids = admission.blocked_ids
                cpu_points_capacity = admission.capacity.cpu_points_available
                ram_points_capacity = admission.capacity.ram_points_available
                # Preserve deficits so monitoring can distinguish overcommit from full utilisation.
                cpu_points_available = cpu_points_capacity - admission.usage.cpu_points
                ram_points_available = ram_points_capacity - admission.usage.ram_points
            running_names = tuple(app.friendly for app in running)
            running_app_ids = tuple(app.name for app in running)
            running_app_scopes = tuple(app.scope for app in running)

        return NodeSystemSummary(
            cpu_percent=cpu_percent,
            ram_percent=ram_percent,
            ram_used_bytes=ram_used_bytes,
            ram_total_bytes=ram_total_bytes,
            storage_percent=storage_percent,
            storage_free_bytes=storage_free_bytes,
            storage_total_bytes=storage_total_bytes,
            cpu_per_core_percent=cpu_per_core_percent,
            disks=disks,
            bot_uptime_seconds=bot_uptime_seconds,
            uptime_seconds=uptime_seconds,
            cpu_points_available=cpu_points_available,
            cpu_points_capacity=cpu_points_capacity,
            ram_points_available=ram_points_available,
            ram_points_capacity=ram_points_capacity,
            running_names=running_names,
            running_app_ids=running_app_ids,
            running_app_scopes=running_app_scopes,
            start_blocked_app_ids=start_blocked_app_ids,
            captured_at_epoch_seconds=int(time.time()),
            deployment_version=deployment_version,
            deployment_revision=deployment_revision,
            deployed_at_epoch_seconds=deployed_at_epoch_seconds,
            thresholds=self._thresholds,
        )
