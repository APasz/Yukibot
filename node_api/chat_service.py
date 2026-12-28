"""Chat room snapshots, relay publishing, and websocket streaming for node APIs."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Protocol

from fastapi import WebSocket, WebSocketDisconnect

from _manager import App_Manager
from apps._app import App
from chat_contracts import DiscordChannelSelection
from chat_hub import (
    ChatEndpoint,
    ChatEndpointKind,
    ChatEvent,
    ChatHub,
    ChatRoomUpdate,
)
from .app_state import (
    NodeAppRuntimeSummary,
    NodeAppStateStreamEvent,
    NodeAppStateSubscriptionService,
)
from .chat import (
    NodeChatEndpointSummary,
    NodeChatRoomSnapshot,
    NodeChatStreamEvent,
    NodeChatStreamEventKind,
    NodeWebChatRequest,
)


class WebChatRelayPublisher(Protocol):
    """Publishes dashboard-originated events to the chat relay."""

    async def publish_web_chat(
        self,
        *,
        room_id: str,
        session_id: str,
        author_display_name: str,
        author_id: str | None,
        discord_user_id: int | None,
        content: str,
        reply_to_event_id: str | None = None,
    ) -> ChatEvent: ...


class LiveAppRuntimeSummaryBuilder(Protocol):
    """Builds the lightweight runtime summary used by chat stream events."""

    def __call__(self, app: App) -> Awaitable[NodeAppRuntimeSummary]: ...


class NodeChatService:
    """Owns chat-room state and live chat subscriptions for a node."""

    def __init__(
        self,
        *,
        http_exception: Callable[[int, str], Exception],
        history_limit: int,
        build_live_runtime_summary: LiveAppRuntimeSummaryBuilder,
        app_runtime_subscriptions: NodeAppStateSubscriptionService,
    ) -> None:
        if history_limit < 1:
            raise ValueError("Chat history limit must be positive.")
        self._manager: App_Manager | None = None
        self._http_exception = http_exception
        self._history_limit = history_limit
        self._build_live_runtime_summary = build_live_runtime_summary
        self._app_runtime_subscriptions = app_runtime_subscriptions
        self._relay: WebChatRelayPublisher | None = None

    def set_manager(self, manager: App_Manager) -> None:
        self._manager = manager

    def set_relay(self, relay: WebChatRelayPublisher | None) -> None:
        self._relay = relay

    def require_relay_app(self, app: App) -> None:
        if not app.supports_chat_relay:
            raise self._http_exception(
                404,
                f"{app.friendly} does not expose a chat relay.",
            )

    def build_room_snapshot(
        self,
        app: App,
        *,
        limit: int,
    ) -> NodeChatRoomSnapshot:
        self.require_relay_app(app)
        bounded_limit = max(0, min(limit, self._history_limit))
        endpoints, events, revision = ChatHub().room_state(app.name, limit=bounded_limit)
        endpoint_summaries = self._endpoint_summaries(app, endpoints=endpoints)
        return NodeChatRoomSnapshot(
            room_id=app.name,
            endpoint_count=len(endpoint_summaries),
            events=events,
            endpoint_summaries=endpoint_summaries,
            revision=revision,
        )

    async def publish_web_chat(
        self,
        *,
        app: App,
        actor_user_id: int,
        chat_request: NodeWebChatRequest,
    ) -> ChatEvent:
        self.require_relay_app(app)
        relay = self._relay
        if relay is None:
            raise self._http_exception(
                503, "Web chat relay is not available on this node."
            )
        return await relay.publish_web_chat(
            room_id=app.name,
            session_id=chat_request.session_id,
            author_display_name=chat_request.author_display_name,
            author_id=str(actor_user_id),
            discord_user_id=actor_user_id,
            content=chat_request.content,
            reply_to_event_id=chat_request.reply_to_event_id,
        )

    async def serve_stream(
        self,
        *,
        websocket: WebSocket,
        app: App,
        after_revision: int | None = None,
    ) -> None:
        await websocket.accept()
        hub = ChatHub()
        loop = asyncio.get_running_loop()
        changed = asyncio.Event()
        revision = 0
        refresh = False
        pending: list[ChatEvent] = []
        runtime: NodeAppStateStreamEvent | None = None

        def add_chat(update: ChatRoomUpdate) -> None:
            nonlocal revision, refresh
            if update.revision <= revision:
                return
            # A slow client or reordered cross-thread notifications can skip revisions.
            # Replace the timeline once instead of accumulating unbounded deltas.
            if update.event is None or update.revision != revision + 1 or len(pending) >= self._history_limit:
                refresh = True
                pending.clear()
            elif not refresh:
                pending.append(update.event)
            revision = update.revision
            changed.set()

        def enqueue_chat(update: ChatRoomUpdate) -> None:
            try:
                loop.call_soon_threadsafe(add_chat, update)
            except RuntimeError:
                if not loop.is_closed():
                    raise

        def add_runtime(update: NodeAppStateStreamEvent) -> None:
            nonlocal runtime
            runtime = update
            changed.set()

        async def wait_for_disconnect() -> None:
            while (await websocket.receive()).get("type") != "websocket.disconnect":
                pass

        subscription = hub.subscribe(app.name, enqueue_chat)
        disconnect = asyncio.create_task(wait_for_disconnect())
        disconnect.add_done_callback(lambda _: changed.set())
        unsubscribe_runtime: Callable[[], None] | None = None
        try:
            unsubscribe_runtime = self._app_runtime_subscriptions.subscribe_app_runtime(app.name, add_runtime)
            snapshot = None
            if after_revision is not None and after_revision == hub.room_revision(app.name):
                revision = after_revision
            else:
                snapshot = self.build_room_snapshot(app, limit=self._history_limit)
                revision = snapshot.revision
            initial_revision = revision
            stats = await self._build_live_runtime_summary(app)
            running = stats.running
            initial = NodeChatStreamEvent(
                kind=NodeChatStreamEventKind.INITIAL,
                room_id=app.name,
                snapshot=snapshot,
                app_stats=stats,
                revision=initial_revision,
            )
            await websocket.send_json(initial.to_mapping())
            while True:
                await changed.wait()
                if disconnect.done():
                    return
                changed.clear()
                update, runtime = runtime, None
                app_stats = None
                if update is not None:
                    app_stats = update.app_stats or await self._build_live_runtime_summary(app)
                    if app_stats.running != running:
                        running = app_stats.running
                        refresh = True

                replacement = None
                if refresh:
                    replacement = self.build_room_snapshot(app, limit=self._history_limit)
                    revision = replacement.revision
                    pending.clear()
                    refresh = False
                if not pending and replacement is None and app_stats is None:
                    continue
                outgoing = NodeChatStreamEvent(
                    kind=(
                        NodeChatStreamEventKind.RUNTIME_CHANGED if update is not None
                        else NodeChatStreamEventKind.CHAT_CHANGED
                    ),
                    room_id=app.name,
                    snapshot=replacement,
                    app_stats=app_stats,
                    events=tuple(pending),
                    revision=revision,
                )
                pending.clear()
                await websocket.send_json(outgoing.to_mapping())
        except WebSocketDisconnect:
            return
        finally:
            hub.unsubscribe(app.name, subscription)
            if unsubscribe_runtime is not None:
                unsubscribe_runtime()
            disconnect.cancel()
            with suppress(asyncio.CancelledError, WebSocketDisconnect):
                await disconnect
            await self._close_websocket_quietly(websocket)

    @staticmethod
    async def _close_websocket_quietly(websocket: WebSocket) -> None:
        with suppress(RuntimeError, WebSocketDisconnect):
            await websocket.close()

    def _endpoint_summaries(
        self,
        app: App,
        *,
        endpoints: tuple[ChatEndpoint, ...],
    ) -> tuple[NodeChatEndpointSummary, ...]:
        discord = DiscordChannelSelection()
        summaries: list[NodeChatEndpointSummary] = []
        for endpoint in endpoints:
            identifier = endpoint.id
            match identifier.kind:
                case ChatEndpointKind.APP:
                    if not app.check_running():
                        continue
                    label = f"Game: {endpoint.label or app.friendly}"
                case ChatEndpointKind.DISCORD_CHANNEL:
                    if discord.full:
                        continue
                    label = self._discord_endpoint_label(endpoint, discord)
                    if label is None:
                        continue
                case ChatEndpointKind.DISCORD_TTS:
                    label = f"Discord TTS: {endpoint.label or identifier.value}"
                case ChatEndpointKind.WEB_SESSION:
                    label = f"Web: {endpoint.label or 'Dashboard'}"
                case ChatEndpointKind.SYSTEM:
                    label = f"System: {endpoint.label or 'System'}"
                case _:
                    raise ValueError(f"Unsupported chat endpoint kind: {identifier.kind}")
            summaries.append(NodeChatEndpointSummary(label=label))
        return tuple(summaries)

    def _discord_endpoint_label(
        self, endpoint: ChatEndpoint, selection: DiscordChannelSelection,
    ) -> str | None:
        channel_id = int(endpoint.id.value)
        bot = self._manager.bot if self._manager is not None else None
        cache = bot.cache if bot is not None else None
        channel = None
        if cache is not None:
            channel = cache.get_guild_channel(channel_id) or cache.get_thread(channel_id)
        guild_id = channel.guild_id if channel is not None else None
        if not selection.add(channel_id, guild_id):
            return None
        if guild_id is not None and cache is not None:
            guild = cache.get_guild(guild_id)
            return f"Discord: {guild.name if guild is not None else guild_id}"
        return endpoint.label or f"Discord: {channel_id}"
