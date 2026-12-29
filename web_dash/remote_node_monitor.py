"""Portal-owned remote node state supervision."""

from __future__ import annotations

import asyncio
import logging
import stat
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, ConfigDict, TypeAdapter, with_config

from _async_utils import run_blocking, run_blocking_cancellable
from _file import atomic_write_bytes
from cache_safety import prepare_private_cache_directory
from node_api.app_state import NodeAppEntry, NodeStateStreamEvent
from node_api.system import NodeSystemSummary
from node_api.transport import NodeMapping
from web_api.home_models import HomeAvailability as RemoteNodeAvailability

from .types import ModWebNodeLink

log = logging.getLogger(__name__)
_PERSIST_INTERVAL_SECONDS = 10.0


@dataclass(frozen=True, slots=True)
class RemoteNodeMonitorSnapshot:
    """Latest cached node state, retained while a node reconnects."""

    node: ModWebNodeLink
    availability: RemoteNodeAvailability
    app_entries: tuple[NodeAppEntry, ...] | None = None
    system_summary: NodeSystemSummary | None = None
    last_event: NodeStateStreamEvent | None = None
    last_error: Exception | None = None
    updated_at: datetime | None = None
    last_offline_epoch_ms: int | None = None


def _validate_apps(node: ModWebNodeLink, entries: tuple[NodeAppEntry, ...]) -> None:
    """Reject invalid card keys and data from the wrong node before publishing it."""
    names: set[str] = set()
    for entry in entries:
        if entry.node.casefold() != node.node_name.casefold():
            raise ValueError("App entry does not belong to this node.")
        name = entry.name.strip().casefold()
        if not name or name in names:
            raise ValueError(f"Invalid or duplicate app name: {entry.name!r}")
        if entry.player_count is not None and entry.player_count < 0:
            raise ValueError(f"Negative player count for app {entry.name!r}.")
        names.add(name)


@with_config(ConfigDict(extra="forbid", strict=True))
@dataclass(frozen=True, slots=True)
class _StoredNodeState:
    source: str
    updated_at: AwareDatetime
    app_entries: tuple[NodeMapping[NodeAppEntry], ...] | None
    system_summary: NodeMapping[NodeSystemSummary] | None
    version: Literal[1] = 1


_STORED_STATE = TypeAdapter(_StoredNodeState)


def node_state_source(node: ModWebNodeLink) -> str:
    """Use the same identity for in-memory monitors and persisted snapshots."""
    return f"{node.node_name.casefold()}\n{node.api_base_url.rstrip('/')}"


class RemoteNodeStateStore:
    """Atomic, private cache bound to the node's identity and API origin."""

    def __init__(self, *, root: Path, node: ModWebNodeLink) -> None:
        self._source = node_state_source(node)
        self._path = root / f"{sha256(self._source.encode()).hexdigest()}.json"

    def load(self, node: ModWebNodeLink) -> RemoteNodeMonitorSnapshot | None:
        if node_state_source(node) != self._source:
            raise ValueError("Node cache cannot be reused for a different source.")
        prepare_private_cache_directory(self._path.parent)
        try:
            if not stat.S_ISREG(self._path.lstat().st_mode):
                raise ValueError("Node cache must be a regular file.")
            saved = _STORED_STATE.validate_json(self._path.read_bytes())
        except FileNotFoundError:
            return None
        if saved.source != self._source:
            raise ValueError("Cached node identity does not match its source.")
        if saved.app_entries is not None:
            _validate_apps(node, saved.app_entries)
        return RemoteNodeMonitorSnapshot(
            node=node,
            availability=RemoteNodeAvailability.CONNECTING,
            app_entries=saved.app_entries,
            system_summary=saved.system_summary,
            updated_at=saved.updated_at,
        )

    def save(self, snapshot: RemoteNodeMonitorSnapshot) -> None:
        if node_state_source(snapshot.node) != self._source:
            raise ValueError("Node cache cannot be reused for a different source.")
        if snapshot.updated_at is None:
            return
        saved = _StoredNodeState(
            source=self._source,
            updated_at=snapshot.updated_at,
            app_entries=snapshot.app_entries,
            system_summary=snapshot.system_summary,
        )
        prepare_private_cache_directory(self._path.parent)
        atomic_write_bytes(self._path, _STORED_STATE.dump_json(saved), private=True)


RemoteNodeStateListener = Callable[[NodeStateStreamEvent], None]
RemoteNodeOnlineListener = Callable[[], None]
RemoteNodeOfflineListener = Callable[[Exception], None]
RemoteNodeMonitorListener = Callable[
    [RemoteNodeStateListener, RemoteNodeOnlineListener, RemoteNodeOfflineListener],
    Awaitable[None],
]
RemoteNodeMonitorCallback = Callable[[RemoteNodeMonitorSnapshot], None]


class RemoteNodeMonitor:
    """Keeps one Portal-owned state connection and cache for a remote node."""

    def __init__(
        self,
        *,
        node: ModWebNodeLink,
        listener: RemoteNodeMonitorListener,
        store: RemoteNodeStateStore | None = None,
    ) -> None:
        self._listener = listener
        self._store = store
        self._persist_task: asyncio.Task[None] | None = None
        self._saved_at: datetime | None = None
        self._cache_loaded = False
        self._snapshot = RemoteNodeMonitorSnapshot(
            node=node, availability=RemoteNodeAvailability.CONNECTING
        )
        self._callbacks: dict[str, RemoteNodeMonitorCallback] = {}
        self._task: asyncio.Task[None] | None = None
        self._lock = threading.RLock()

    @property
    def snapshot(self) -> RemoteNodeMonitorSnapshot:
        with self._lock:
            return self._snapshot

    @property
    def has_subscribers(self) -> bool:
        with self._lock:
            return bool(self._callbacks)

    def start(self) -> None:
        with self._lock:
            task = self._task
            if task is not None and not task.done():
                return
            self._task = asyncio.create_task(
                self._run(), name=f"remote-node-monitor:{self._snapshot.node.node_name}"
            )

    def subscribe(
        self, callback: RemoteNodeMonitorCallback, *, replay: bool = True
    ) -> Callable[[], None]:
        subscription_id = uuid.uuid4().hex
        with self._lock:
            self._callbacks[subscription_id] = callback
            snapshot = self._snapshot
        if replay:
            self._invoke_callback(callback=callback, snapshot=snapshot)

        def _unsubscribe() -> None:
            with self._lock:
                self._callbacks.pop(subscription_id, None)

        return _unsubscribe

    async def close(self) -> None:
        with self._lock:
            task = self._task
            self._task = None
            self._callbacks.clear()
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if self._persist_task is not None:
            self._persist_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._persist_task
            self._persist_task = None
        await self._persist()

    async def _run(self) -> None:
        try:
            if self._store is not None and not self._cache_loaded:
                self._cache_loaded = True
                try:
                    cached = await run_blocking(self._store.load, self._snapshot.node)
                    if cached is not None:
                        self._saved_at = cached.updated_at
                        self._replace_snapshot(cached)
                except OSError, ValueError:
                    log.exception(
                        "Cached node state could not be loaded: node=%s",
                        self._snapshot.node.node_name,
                    )
            if self._store is not None and self._persist_task is None:
                self._persist_task = asyncio.create_task(self._persist_periodically())
            await self._listener(
                self._accept_event, self._mark_online, self._mark_offline
            )
            self._mark_offline(ConnectionError("Remote node state listener stopped."))
        except asyncio.CancelledError:
            raise
        except Exception as xcp:
            log.exception(
                "Remote node monitor stopped unexpectedly: node=%s",
                self._snapshot.node.node_name,
            )
            self._mark_offline(xcp)

    async def _persist(self) -> None:
        snapshot = self.snapshot
        if (
            self._store is None
            or snapshot.updated_at is None
            or snapshot.updated_at == self._saved_at
        ):
            return
        try:
            await run_blocking_cancellable(
                threading.Event(), self._store.save, snapshot
            )
        except OSError, ValueError:
            log.exception(
                "Cached node state could not be saved: node=%s", snapshot.node.node_name
            )
        else:
            self._saved_at = snapshot.updated_at

    async def _persist_periodically(self) -> None:
        while True:
            await asyncio.sleep(_PERSIST_INTERVAL_SECONDS)
            await self._persist()

    def _accept_event(self, event: NodeStateStreamEvent) -> None:
        with self._lock:
            current = self._snapshot
            if event.node_name.casefold() != current.node.node_name.casefold():
                raise ValueError("State event does not belong to this node.")
            if event.app_entries is not None:
                _validate_apps(current.node, event.app_entries)
            # System readings alone cannot make cached game controls safe to use.
            fresh = event.app_entries is not None or (
                event.system_summary is not None
                and (current.app_entries is None or current.availability is RemoteNodeAvailability.ONLINE)
            )
            next_snapshot = replace(
                current,
                availability=RemoteNodeAvailability.ONLINE if fresh else current.availability,
                app_entries=event.app_entries
                if event.app_entries is not None
                else current.app_entries,
                system_summary=event.system_summary
                if event.system_summary is not None
                else current.system_summary,
                last_event=event,
                last_error=None if fresh else current.last_error,
                updated_at=datetime.now(UTC) if fresh else current.updated_at,
            )
        self._replace_snapshot(next_snapshot)

    def _mark_online(self) -> None:
        with self._lock:
            current = self._snapshot
            # A successful handshake alone cannot make retained data current.
            if current.availability is RemoteNodeAvailability.ONLINE:
                return
            availability = (
                RemoteNodeAvailability.CONNECTING
                if current.updated_at is not None
                else RemoteNodeAvailability.ONLINE
            )
            next_snapshot = replace(current, availability=availability, last_error=None)
        self._replace_snapshot(next_snapshot)

    def _mark_offline(self, error: Exception) -> None:
        with self._lock:
            current = self._snapshot
            if current.availability is RemoteNodeAvailability.OFFLINE:
                return
            next_snapshot = replace(
                current,
                availability=RemoteNodeAvailability.OFFLINE,
                last_event=None,
                last_error=error,
                last_offline_epoch_ms=round(time.time() * 1000),
            )
        self._replace_snapshot(next_snapshot)

    def _replace_snapshot(self, snapshot: RemoteNodeMonitorSnapshot) -> None:
        with self._lock:
            if snapshot == self._snapshot:
                return
            self._snapshot = snapshot
            callbacks = tuple(self._callbacks.values())
        for callback in callbacks:
            self._invoke_callback(callback=callback, snapshot=snapshot)

    @staticmethod
    def _invoke_callback(
        *, callback: RemoteNodeMonitorCallback, snapshot: RemoteNodeMonitorSnapshot
    ) -> None:
        try:
            callback(snapshot)
        except Exception:
            log.exception(
                "Remote node monitor subscriber failed: node=%s",
                snapshot.node.node_name,
            )
