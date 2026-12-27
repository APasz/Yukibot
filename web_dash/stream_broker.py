from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Generic, TypeVar, cast

from .types import ModWebNodeLink


log = logging.getLogger(__name__)

StreamKey = TypeVar("StreamKey")
StreamEvent = TypeVar("StreamEvent")
StreamListenerFactory = Callable[[Callable[[StreamEvent], None]], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class RemoteAppStreamKey:
    node: ModWebNodeLink
    app_name: str


@dataclass(frozen=True, slots=True)
class RemoteChatStreamKey:
    node: ModWebNodeLink
    app_name: str


@dataclass(frozen=True, slots=True)
class ConsoleStreamKey:
    node: ModWebNodeLink | None
    app_name: str
    max_lines: int


@dataclass(slots=True)
class _SharedStreamEntry(Generic[StreamEvent]):
    callbacks: dict[str, Callable[[StreamEvent], None]] = field(default_factory=dict)
    task: asyncio.Task[None] | None = None
    latest_event: StreamEvent | None = None
    has_latest_event: bool = False


class SharedAsyncStreamBroker(Generic[StreamKey, StreamEvent]):
    """Shares one long-running upstream listener between local subscribers."""

    def __init__(
        self,
        *,
        reconnect_delay_seconds: float = 1.0,
        merge_for_replay: Callable[[StreamEvent, StreamEvent], StreamEvent] | None = None,
    ) -> None:
        if reconnect_delay_seconds < 0:
            raise ValueError("Stream broker reconnect delay must not be negative.")
        self._reconnect_delay_seconds = reconnect_delay_seconds
        self._merge_for_replay = merge_for_replay
        self._entries: dict[StreamKey, _SharedStreamEntry[StreamEvent]] = {}
        self._lock = threading.RLock()
        self._closed = False

    def subscribe(
        self,
        *,
        key: StreamKey,
        callback: Callable[[StreamEvent], None],
        listener_factory: StreamListenerFactory[StreamEvent],
        on_replay: Callable[[StreamEvent], None] | None = None,
    ) -> Callable[[], None]:
        """Deliver cached state synchronously, separately from new events."""
        subscription_id = uuid.uuid4().hex
        latest_event: StreamEvent | None = None
        has_latest_event = False
        with self._lock:
            if self._closed:
                raise RuntimeError("Stream broker is closed.")
            entry = self._entries.get(key)
            if entry is None:
                entry = _SharedStreamEntry[StreamEvent]()
                self._entries[key] = entry
            entry.callbacks[subscription_id] = callback
            if on_replay is not None and entry.has_latest_event:
                latest_event = entry.latest_event
                has_latest_event = True
            if entry.task is None or entry.task.done():
                entry.task = asyncio.create_task(
                    self._run_listener(key=key, entry=entry, listener_factory=listener_factory),
                    name=f"shared-stream:{key!r}",
                )

        if has_latest_event and on_replay is not None:
            self._invoke_callback(key=key, callback=on_replay, event=cast(StreamEvent, latest_event))

        def _unsubscribe() -> None:
            self._unsubscribe(key=key, subscription_id=subscription_id)

        return _unsubscribe

    def subscriber_count(self, key: StreamKey) -> int:
        with self._lock:
            entry = self._entries.get(key)
            return 0 if entry is None else len(entry.callbacks)

    def reopen(self) -> None:
        with self._lock:
            self._closed = False

    async def close(self) -> None:
        with self._lock:
            self._closed = True
            tasks = tuple(entry.task for entry in self._entries.values() if entry.task is not None)
            self._entries.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _unsubscribe(self, *, key: StreamKey, subscription_id: str) -> None:
        task: asyncio.Task[None] | None = None
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return
            entry.callbacks.pop(subscription_id, None)
            if entry.callbacks:
                return
            task = entry.task
            self._entries.pop(key, None)
        if task is not None and not task.done():
            task.cancel()

    async def _run_listener(
        self,
        *,
        key: StreamKey,
        entry: _SharedStreamEntry[StreamEvent],
        listener_factory: StreamListenerFactory[StreamEvent],
    ) -> None:
        def subscribed() -> bool:
            with self._lock:
                return self._entries.get(key) is entry

        def publish(event: StreamEvent) -> None:
            with self._lock:
                if self._entries.get(key) is not entry:
                    return
                callbacks = tuple(entry.callbacks.values())
                # Existing subscribers need only the delta. Late subscribers need a complete snapshot.
                entry.latest_event = (
                    self._merge_for_replay(cast(StreamEvent, entry.latest_event), event)
                    if self._merge_for_replay is not None and entry.has_latest_event
                    else event
                )
                entry.has_latest_event = True
            for callback in callbacks:
                self._invoke_callback(key=key, callback=callback, event=event)

        while subscribed():
            try:
                await listener_factory(publish)
            except Exception:
                log.exception("Shared stream listener failed: key=%r", key)
            if subscribed():
                await asyncio.sleep(self._reconnect_delay_seconds)

    @staticmethod
    def _invoke_callback(
        *,
        key: StreamKey,
        callback: Callable[[StreamEvent], None],
        event: StreamEvent,
    ) -> None:
        try:
            callback(event)
        except Exception:
            log.exception("Shared stream subscriber failed: key=%r", key)
