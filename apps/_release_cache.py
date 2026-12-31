"""Node-local snapshots of publisher data, before installation-specific overrides."""

import asyncio
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import monotonic, time

from _async_utils import create_deferred_task

_INSTALL_CACHE_SECONDS = 15 * 60


def unix_ms_now() -> int:
    return int(time() * 1000)


@dataclass(frozen=True, slots=True)
class ReleaseSnapshot[T]:
    value: T
    checked_at_unix_ms: int
    captured_at_seconds: float

    def map[U](self, transform: Callable[[T], U]) -> "ReleaseSnapshot[U]":
        return ReleaseSnapshot(transform(self.value), self.checked_at_unix_ms, self.captured_at_seconds)


class ReleaseCache[T]:
    """Share a single publisher check. Only the installer may request a stale fallback."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._snapshot: ReleaseSnapshot[T] | None = None
        self._task: asyncio.Task[ReleaseSnapshot[T]] | None = None
        self._failed = False

    def cached(self, max_age_seconds: float | None) -> ReleaseSnapshot[T] | None:
        with self._lock:
            snapshot = self._snapshot
            if snapshot is None or max_age_seconds is None:
                return snapshot
            if self._failed or monotonic() - snapshot.captured_at_seconds >= max_age_seconds:
                return None
            return snapshot

    async def for_install(
        self, loader: Callable[[], Awaitable[T]], *, name: str, accepts: Callable[[T], bool] | None = None,
    ) -> T:
        """Reuse fresh metadata across release selection, preflight and installation."""
        snapshot = self.cached(_INSTALL_CACHE_SECONDS)
        if snapshot is not None and (accepts is None or accepts(snapshot.value)):
            return snapshot.value
        return (await self.fetch(loader, name=name)).value

    async def fetch(self, loader: Callable[[], Awaitable[T]], *, name: str) -> ReleaseSnapshot[T]:
        with self._lock:
            task = self._task
            if task is None or task.done() or task.get_loop() is not asyncio.get_running_loop():
                task = create_deferred_task(self._load(loader), name=name)
                self._task = task
                task.add_done_callback(self._done)
        return await asyncio.shield(task)

    async def _load(self, loader: Callable[[], Awaitable[T]]) -> ReleaseSnapshot[T]:
        # A check started on another event loop can supersede this task.
        owner = asyncio.current_task()
        try:
            snapshot = ReleaseSnapshot(await loader(), unix_ms_now(), monotonic())
        except Exception:
            with self._lock:
                if self._task is owner:
                    self._failed = True
            raise
        with self._lock:
            if self._task is owner:
                self._snapshot = snapshot
                self._failed = False
        return snapshot

    def _done(self, task: asyncio.Task[ReleaseSnapshot[T]]) -> None:
        # A shielded check can outlive every waiter.
        if not task.cancelled():
            task.exception()
        with self._lock:
            if self._task is task:
                self._task = None
