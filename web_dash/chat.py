from __future__ import annotations

import asyncio
import json
import mimetypes
import re
import time
from collections.abc import AsyncGenerator, Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from html import escape
from pathlib import PurePosixPath
from typing import Literal, TypedDict, assert_never, cast
from urllib.parse import quote, urlencode, urlsplit
from zlib import crc32

import aiohttp
from fastapi import HTTPException, Request

import identity
from _async_utils import run_blocking
from _manager import App_Manager
from _security import Power_Level
from chat_contracts import CHAT_HEARTBEAT_SECONDS, CHAT_HISTORY_LIMIT, ChatMediaPreviewKind
from chat_hub import (
    DEFAULT_CHAT_AUTHOR_COLOR_HEX,
    ChatAttachment,
    ChatAuthorKind,
    ChatEndpointKind,
    ChatEvent,
    ChatLink,
    ChatMessageReference,
    ChatReferenceKind,
)
from discord_time import DISCORD_TIMESTAMP_RE, TimestampStyle, timestamp_preview
from mod_web_auth import ModWebUser
from node_api.app_state import NodeAppEntry, NodeAppRuntimeSummary
from node_api.chat import NodeChatRoomSnapshot, NodeChatStreamEvent, NodeChatStreamEventKind
from node_auth import NodeApiScope
from relay_notices import (
    notice_badge_spec,
    notice_hides_body_content,
    relay_notice_badge_spec_from_label,
)
from web_api.chat_models import (
    ChatAsset,
    ChatBadge,
    ChatConfiguration,
    ChatGrouping,
    ChatMessage,
    ChatReference,
    ChatSend,
    ChatSnapshot,
    ChatSourceKind,
    is_chat_media_url,
)
from web_api.chat_preview import ChatPreviewConversation, ChatPreviewResult
from web_api.theme import CHAT_AUTHOR_COLORS

from .app_properties import node_request
from .avatars import _discord_avatar_uri
from .constants import (
    _CHAT_GROUP_WINDOW_SECONDS,
    _CHAT_HISTORY_REFRESH_INTERVAL_SECONDS,
    _CHAT_MARKUP_BOLD_RE,
    _CHAT_MARKUP_DISCORD_CHANNEL_RE,
    _CHAT_MARKUP_DISCORD_MENTION_RE,
    _CHAT_MARKUP_DISCORD_ROLE_RE,
    _CHAT_MARKUP_FRAGMENT_RE,
    _CHAT_MARKUP_HEADER_RE,
    _CHAT_MARKUP_ITALIC_STAR_RE,
    _CHAT_MARKUP_ITALIC_UNDERSCORE_RE,
    _CHAT_MARKUP_LINK_RE,
    _CHAT_MARKUP_LITERAL_RE,
    _CHAT_MARKUP_ORDERED_LIST_RE,
    _CHAT_MARKUP_RAW_URL_RE,
    _CHAT_MARKUP_SPOILER_RE,
    _CHAT_MARKUP_STRIKETHROUGH_RE,
    _CHAT_MARKUP_SUBTEXT_RE,
    _CHAT_MARKUP_UNDERLINE_RE,
    _CHAT_MARKUP_UNORDERED_LIST_RE,
    _CHAT_MEDIA_AUDIO_EXTENSIONS,
    _CHAT_MEDIA_IMAGE_EXTENSIONS,
    _CHAT_MEDIA_VIDEO_EXTENSIONS,
    _REMOTE_CHAT_STREAM_HEARTBEAT_SECONDS,
    _REMOTE_CHAT_STREAM_RECONNECT_DELAY_SECONDS,
    log,
)
from .json_helpers import _json_object_from_text
from .links import mod_web_node_chat_path
from .service_base import ModWebServiceSupport
from .stream_broker import RemoteChatStreamKey
from .streams import ModWebStreamsMixin
from .types import (
    ModWebNodeLink,
    RemoteChatBrokerEvent,
    _ModWebChatPanelSignal,
)
from .utils import _resolve_app_scope
from .workspace_activity import player_count_text, runtime_status


class _ChatNameOptions(TypedDict):
    scope: str | None
    platforms: tuple[str, ...]
    preferred_platform: str | None


@dataclass(slots=True)
class _ChatUpdates:
    """Bound each subscriber's pending work while the browser is reading a previous event."""

    snapshot: NodeChatRoomSnapshot | None = None
    events: dict[str, ChatEvent] = field(default_factory=dict)
    revision: int = 0
    refresh_chat: bool = False
    runtime_changed: bool = False
    stats: NodeAppRuntimeSummary | None = None

    def add(self, signal: _ModWebChatPanelSignal) -> None:
        if signal.runtime_changed:
            self.runtime_changed = True
            self.stats = signal.app_stats
        if not signal.chat_changed:
            return
        if signal.snapshot is not None or not signal.events:
            self.snapshot = signal.snapshot
            self.refresh_chat = signal.snapshot is None
            self.events.clear()
            self.revision = 0
        self.revision = max(self.revision, signal.revision)
        for event in signal.events:
            self.events[event.id] = event
            if len(self.events) > CHAT_HISTORY_LIMIT:
                del self.events[next(iter(self.events))]

    def endpoints_changed(self, previous: NodeAppRuntimeSummary | None) -> bool:
        """Starting or stopping changes the endpoints even at the same chat revision."""
        return previous is not None and self.stats is not None and previous.running != self.stats.running

    def merge(self, base: NodeChatRoomSnapshot) -> NodeChatRoomSnapshot:
        snapshot = self.snapshot or base
        if not self.events:
            return snapshot
        merged = {event.id: event for event in snapshot.events}
        for key, event in self.events.items():
            merged.setdefault(key, event)
        return replace(
            snapshot,
            events=tuple(merged.values())[-CHAT_HISTORY_LIMIT:],
            revision=max(snapshot.revision, self.revision),
        )


class ModWebChatMixin(ModWebServiceSupport):
    def browser_chat_authorize(self, request: Request) -> ModWebUser:
        return self._require_http_user(request=request, required_level=Power_Level.visitor)

    def preview_chat_messages(self, conversation: ChatPreviewConversation) -> tuple[ChatPreviewResult, ...]:
        previous: ChatEvent | None = None
        results: list[ChatPreviewResult] = []
        for sample in conversation.events:
            event = sample.event()
            grouping = self._chat_grouping(previous, event)
            results.append(ChatPreviewResult(
                message=self._browser_chat_message(event, grouping, app_name=sample.app_name),
                grouping=grouping,
                event_json=json.dumps(event.to_mapping(), ensure_ascii=False, indent=2),
            ))
            previous = event
        return tuple(results)

    def browser_chat_legacy_path(self, app_name: str) -> str:
        return mod_web_node_chat_path(self._default_mod_web_node_name(), app_name)

    def _browser_chat_message(
        self,
        event: ChatEvent,
        grouping: ChatGrouping = ChatGrouping.FIRST,
        *,
        app_name: str | None = None,
        viewer: ModWebUser | None = None,
    ) -> ChatMessage:
        def markup(text: str, mentioned_ids: set[int] | None = None) -> str:
            return self._chat_markup_html(
                text,
                text_transform=lambda plain: self._resolve_chat_mentions(
                    plain,
                    room_id=event.room_id,
                    mentioned_ids=mentioned_ids,
                ),
            )

        source_kind, source = self._chat_event_source(event)
        avatar = self._chat_author_avatar_uri(event)
        discord_avatar = self._chat_discord_avatar(event.author.discord_user_id, viewer)
        reference = event.reference
        content = self._chat_event_content(event, app_name=app_name).strip()
        attachments = tuple(self._chat_asset(item) for item in event.attachments)
        hide_body = (
            self._chat_event_hides_body_content(event)
            or self._chat_content_matches_rendered_link(event, content)
            or self._chat_content_matches_previewed_sticker(attachments, content)
        )
        # Collect IDs only while parsing visible body text, never the quoted preview.
        mentions: set[int] | None = set() if viewer and "@" in content and not hide_body else None
        html = "" if hide_body else markup(content, mentions)
        addressed_to_viewer = viewer is not None and (
            (mentions is not None and viewer.discord_id in mentions)
            or (
                event.reference_kind is ChatReferenceKind.REPLY
                and reference is not None
                and reference.discord_user_id == viewer.discord_id
            )
        )
        return ChatMessage(
            id=event.id,
            author=self._chat_event_author_display_name(event),
            avatar=avatar or discord_avatar,
            avatar_fallback=discord_avatar if avatar and avatar != discord_avatar else None,
            color=self._chat_author_color_hex(event),
            source=source,
            source_kind=source_kind,
            badges=self._chat_event_badges(event),
            timestamp=event.created_at,
            html=html,
            addressed_to_viewer=addressed_to_viewer,
            copy_text=content or (reference.content.strip() if reference else ""),
            reference=ChatReference(
                label=self._chat_reference_label(
                    event.reference_kind,
                    reference,
                    room_id=event.room_id,
                ),
                html=markup(reference.content),
            )
            if reference is not None
            else None,
            assets=tuple(self._chat_asset(link) for link in event.links) + attachments,
            group_with_previous=grouping is ChatGrouping.GROUPED,
        )

    def _browser_chat_snapshot(
        self,
        snapshot: NodeChatRoomSnapshot,
        stats: NodeAppRuntimeSummary | None,
        *,
        viewer: ModWebUser | None = None,
        previous: ChatSnapshot | None = None,
        updates: _ChatUpdates | None = None,
    ) -> ChatSnapshot:
        status = runtime_status(stats).label if stats is not None else "Status unknown"
        players = player_count_text(stats, require_capacity=True)
        loader = stats.minecraft_loader if stats else None
        if previous is not None and updates is not None:
            if updates.refresh_chat or updates.snapshot is not None:
                # A replacement can change names or messages without advancing the revision.
                previous = None
            elif not updates.events:
                if previous.status == status and previous.players == players and previous.minecraft_loader is loader:
                    return previous
                return previous.model_copy(update={"status": status, "players": players, "minecraft_loader": loader})

        cached = {message.id: message for message in previous.messages} if previous else {}
        prior: ChatEvent | None = None
        messages: list[ChatMessage] = []
        for event in snapshot.events[-CHAT_HISTORY_LIMIT:]:
            message = cached.get(event.id)
            if message is None or (prior is None and message.group_with_previous):
                message = self._browser_chat_message(event, self._chat_grouping(prior, event), viewer=viewer)
            messages.append(message)
            prior = event
        return ChatSnapshot(
            messages=tuple(messages),
            endpoint_count=snapshot.endpoint_count,
            endpoints=tuple(endpoint.label for endpoint in snapshot.endpoint_summaries),
            status=status,
            players=players,
            minecraft_loader=loader,
            revision=snapshot.revision,
        )

    async def browser_chat_access(
        self,
        request: Request,
        node_name: str,
        app_name: str,
        *,
        properties_only: bool = True,
    ) -> tuple[ModWebUser, ModWebNodeLink, NodeAppEntry]:
        user = await run_blocking(self.browser_chat_authorize, request)
        node = self._remote_node_link(node_name)
        with node_request():
            entry = await self._remote_app_entry_async(node, app_name, user, properties_only=properties_only)
        if not entry.supports_chat:
            raise HTTPException(404, f"{entry.friendly} does not expose a chat relay.")
        return user, node, entry

    async def _chat_state(
        self,
        node: ModWebNodeLink,
        app_name: str,
        user: ModWebUser,
    ) -> tuple[NodeChatRoomSnapshot, NodeAppRuntimeSummary]:
        with node_request():
            snapshot, stats = await asyncio.gather(
                self._remote_chat_snapshot_async(node, app_name, user),
                self._remote_app_runtime_summary_async(node, app_name, user),
            )
        return snapshot, stats

    async def browser_chat_configuration(
        self, request: Request, node_name: str, app_name: str
    ) -> ChatConfiguration:
        # Only the initial configuration needs the full entry's map URL.
        user, node, entry = await self.browser_chat_access(request, node_name, app_name, properties_only=False)
        settings, (snapshot, stats) = await asyncio.gather(
            run_blocking(self._backend.user_settings_for, user_id=user.discord_id),
            self._chat_state(node, entry.name, user),
        )
        return ChatConfiguration(
            identity=await run_blocking(self.browser_identity_for, user, settings=settings),
            use_24_hour_time=settings.web_chat.use_24_hour_time,
            title=entry.friendly,
            scope=_resolve_app_scope(app_name=entry.name, app_scope=entry.scope),
            install_profile=entry.install_profile,
            node=node.node_name,
            color=self._resolved_app_color_hex(app_name=entry.name, scope=entry.scope, color_hex=entry.color_hex),
            map_url=entry.map_url,
            app_url=self.node_app_path(node.node_name, entry.name),
            can_send=True,
            snapshot=self._browser_chat_snapshot(snapshot, stats, viewer=user),
        )

    async def browser_chat_send(
        self,
        request: Request,
        node_name: str,
        app_name: str,
        payload: ChatSend,
    ) -> ChatMessage:
        user, node, entry = await self.browser_chat_access(request, node_name, app_name)
        options = self._chat_name_options(entry.name)
        options["scope"] = entry.scope
        author = self._web_chat_author_display_name(user, **options)
        with node_request():
            event = await self._remote_publish_web_chat_async(
                node=node,
                app_name=entry.name,
                user=user,
                request=payload,
                author_display_name=author,
            )
        return self._browser_chat_message(event, viewer=user)

    async def browser_chat_events(
        self,
        request: Request,
        user: ModWebUser,
        node: ModWebNodeLink,
        app_name: str,
    ) -> AsyncGenerator[str]:
        loop = asyncio.get_running_loop()
        changed = asyncio.Event()
        pending = _ChatUpdates()

        def enqueue(signal: _ModWebChatPanelSignal) -> None:
            pending.add(signal)
            changed.set()

        def updated(signal: _ModWebChatPanelSignal) -> None:
            loop.call_soon_threadsafe(enqueue, signal)

        # Subscribe before reading history so messages arriving during the fetch are retained.
        unsubscribe = self._subscribe_chat_updates(node, app_name, user, updated)
        try:
            snapshot, stats = await self._chat_state(node, app_name, user)
            previous: ChatSnapshot | None = None
            while True:
                if previous is not None:
                    try:
                        await asyncio.wait_for(changed.wait(), timeout=CHAT_HEARTBEAT_SECONDS)
                    except TimeoutError:
                        pass
                try:
                    current_user = await run_blocking(self.browser_chat_authorize, request)
                except HTTPException as error:
                    if error.status_code not in {401, 403}:
                        raise
                    yield f"event: {'signed-out' if error.status_code == 401 else 'forbidden'}\ndata: {{}}\n\n"
                    return
                if current_user.discord_id != user.discord_id:
                    yield "event: forbidden\ndata: {}\n\n"
                    return
                if previous is not None and not changed.is_set():
                    yield "event: heartbeat\ndata: {}\n\n"
                    continue
                batch, pending = pending, _ChatUpdates()
                changed.clear()
                if batch.refresh_chat and batch.runtime_changed and batch.stats is None:
                    snapshot, stats = await self._chat_state(node, app_name, user)
                elif batch.refresh_chat or batch.runtime_changed:
                    with node_request():
                        if batch.runtime_changed:
                            if batch.stats is None:
                                batch.stats = await self._remote_app_runtime_summary_async(node, app_name, user)
                            if batch.snapshot is None and batch.endpoints_changed(stats):
                                batch.refresh_chat = True
                            stats = batch.stats
                        if batch.refresh_chat:
                            snapshot = await self._remote_chat_snapshot_async(node, app_name, user)
                snapshot = batch.merge(snapshot)
                payload = self._browser_chat_snapshot(
                    snapshot, stats, viewer=current_user, previous=previous, updates=batch,
                )
                if payload == previous:
                    yield "event: heartbeat\ndata: {}\n\n"
                else:
                    previous = payload
                    yield f"event: snapshot\ndata: {payload.model_dump_json()}\n\n"
        except HTTPException:
            # SSE headers are already sent. Closing lets the next bootstrap report the node failure.
            return
        finally:
            unsubscribe()

    def _subscribe_chat_updates(
        self,
        node: ModWebNodeLink,
        app_name: str,
        user: ModWebUser,
        on_update: Callable[[_ModWebChatPanelSignal], None],
    ) -> Callable[[], None]:
        stream_healthy = False
        fallback_wakeup = asyncio.Event()

        def _apply_health(event: RemoteChatBrokerEvent) -> None:
            nonlocal stream_healthy
            if event.stream_healthy is not None and stream_healthy != event.stream_healthy:
                stream_healthy = event.stream_healthy
                fallback_wakeup.set()

        key = RemoteChatStreamKey(node=node, app_name=app_name)

        def _apply_broker_event(event: RemoteChatBrokerEvent) -> None:
            _apply_health(event)
            if event.signal is not None:
                on_update(event.signal)

        async def _listen(publish: Callable[[RemoteChatBrokerEvent], None]) -> None:
            await self._remote_chat_stream_listener(
                node=node,
                app_name=app_name,
                user=user,
                on_update=lambda signal: publish(RemoteChatBrokerEvent(signal=signal, stream_healthy=True)),
                on_stream_health_change=lambda healthy: publish(RemoteChatBrokerEvent(stream_healthy=healthy)),
            )
            await asyncio.Event().wait()

        unsubscribe_stream = self._remote_chat_broker.subscribe(
            key=key,
            callback=_apply_broker_event,
            listener_factory=_listen,
            on_replay=_apply_health,
        )
        fallback_task = asyncio.create_task(
            self._chat_stream_fallback_loop(
                fallback_signal=_ModWebChatPanelSignal.both(),
                is_stream_healthy=lambda: stream_healthy,
                on_update=on_update,
                wakeup=fallback_wakeup,
                refresh_interval_seconds=_CHAT_HISTORY_REFRESH_INTERVAL_SECONDS,
            )
        )

        def _unsubscribe() -> None:
            unsubscribe_stream()
            fallback_task.cancel()
            fallback_wakeup.set()

        return _unsubscribe

    async def _remote_chat_snapshot_async(
        self,
        node: ModWebNodeLink,
        app_name: str,
        user: ModWebUser,
    ) -> NodeChatRoomSnapshot:
        payload = await self._remote_json_async(
            node=node,
            app_name=app_name,
            path=f"/apps/{quote(app_name, safe='')}/chat?{urlencode({'limit': CHAT_HISTORY_LIMIT})}",
            scopes=(NodeApiScope.CHAT_READ,),
            user=user,
            passthrough_errors=True,
        )
        return NodeChatRoomSnapshot.from_mapping(payload)

    async def _remote_chat_stream_listener(
        self,
        *,
        node: ModWebNodeLink,
        app_name: str,
        user: ModWebUser,
        on_update: Callable[[_ModWebChatPanelSignal], None],
        on_stream_health_change: Callable[[bool], None] | None = None,
    ) -> None:
        resume_revision: int | None = None
        while True:
            stream_healthy = False
            try:
                token = self._remote_token(
                    node=node,
                    app_name=app_name,
                    scopes=(NodeApiScope.CHAT_READ, NodeApiScope.MODS_READ),
                    user=user,
                )
                session = await self._remote_websocket_client()
                async with session.ws_connect(
                    self._remote_chat_stream_url(
                        node=node,
                        app_name=app_name,
                        after_revision=resume_revision,
                    ),
                    headers={"Authorization": f"Bearer {token}"},
                    heartbeat=_REMOTE_CHAT_STREAM_HEARTBEAT_SECONDS,
                ) as websocket:
                    stream_healthy = True
                    if on_stream_health_change is not None:
                        on_stream_health_change(True)
                    async for message in websocket:
                        if message.type == aiohttp.WSMsgType.TEXT:
                            payload_text: object = cast(object, message.data)
                            payload = _json_object_from_text(
                                payload_text,
                                context="Remote chat stream message",
                            )
                            event = NodeChatStreamEvent.from_mapping(payload)
                            if event.room_id != app_name:
                                raise RuntimeError(
                                    "Remote chat stream room id mismatch: "
                                    f"expected={app_name!r} got={event.room_id!r}"
                                )
                            if event.kind is NodeChatStreamEventKind.INITIAL or event.revision:
                                resume_revision = event.revision
                            on_update(self._remote_chat_stream_signal(event))
                            continue
                        if message.type in {
                            aiohttp.WSMsgType.CLOSE,
                            aiohttp.WSMsgType.CLOSED,
                            aiohttp.WSMsgType.CLOSING,
                        }:
                            break
                        if message.type == aiohttp.WSMsgType.ERROR:
                            raise RuntimeError(f"Remote chat stream websocket error: {websocket.exception()}")
            except asyncio.CancelledError:
                raise
            except Exception as xcp:
                if ModWebStreamsMixin._remote_websocket_stream_is_unsupported(xcp):
                    log.warning(
                        "Remote chat stream websocket unsupported: node=%s app=%s status=%s; falling back to polling",
                        node.node_name,
                        app_name,
                        getattr(xcp, "status", None),
                    )
                    return
                log.warning(
                    "Remote chat stream failed: node=%s app=%s error=%s",
                    node.node_name,
                    app_name,
                    xcp,
                )
            finally:
                if stream_healthy and on_stream_health_change is not None:
                    on_stream_health_change(False)
            await asyncio.sleep(_REMOTE_CHAT_STREAM_RECONNECT_DELAY_SECONDS)

    @staticmethod
    async def _chat_stream_fallback_loop(
        *,
        fallback_signal: _ModWebChatPanelSignal,
        is_stream_healthy: Callable[[], bool],
        on_update: Callable[[_ModWebChatPanelSignal], None],
        wakeup: asyncio.Event,
        refresh_interval_seconds: float,
    ) -> None:
        while True:
            if is_stream_healthy():
                await wakeup.wait()
                wakeup.clear()
                continue
            try:
                await asyncio.wait_for(wakeup.wait(), timeout=refresh_interval_seconds)
            except asyncio.TimeoutError:
                on_update(fallback_signal)
            finally:
                wakeup.clear()

    @staticmethod
    def _remote_chat_stream_signal(event: NodeChatStreamEvent) -> _ModWebChatPanelSignal:
        return _ModWebChatPanelSignal(
            chat_changed=bool(event.events)
            or event.snapshot is not None
            or event.kind is NodeChatStreamEventKind.CHAT_CHANGED,
            runtime_changed=event.app_stats is not None
            or event.kind
            in {
                NodeChatStreamEventKind.INITIAL,
                NodeChatStreamEventKind.RUNTIME_CHANGED,
            },
            snapshot=event.snapshot,
            app_stats=event.app_stats,
            events=event.events,
            revision=event.revision,
        )

    @staticmethod
    def _remote_chat_stream_url(
        *,
        node: ModWebNodeLink,
        app_name: str,
        after_revision: int | None = None,
    ) -> str:
        url = ModWebStreamsMixin._remote_websocket_url(
            node=node,
            path=f"/apps/{quote(app_name, safe='')}/chat/stream",
        )
        if after_revision is None:
            return url
        return f"{url}?{urlencode({'after_revision': after_revision})}"

    async def _remote_publish_web_chat_async(
        self,
        node: ModWebNodeLink,
        app_name: str,
        user: ModWebUser,
        request: ChatSend,
        author_display_name: str,
    ) -> ChatEvent:
        payload = await self._remote_json_async(
            node=node,
            app_name=app_name,
            path=f"/apps/{quote(app_name, safe='')}/chat",
            scopes=(NodeApiScope.CHAT_WRITE,),
            user=user,
            method="POST",
            passthrough_errors=True,
            json_payload={
                "session_id": f"{user.discord_id}-{request.session_id}",
                "author_display_name": author_display_name,
                "content": request.content,
                "reply_to_event_id": request.reply_to_event_id,
            },
        )
        return ChatEvent.from_mapping(payload)

    @classmethod
    def _chat_grouping(cls, previous: ChatEvent | None, current: ChatEvent) -> ChatGrouping:
        if previous is None:
            return ChatGrouping.FIRST
        if previous.notice is not None or current.notice is not None:
            return ChatGrouping.NOTICE
        if previous.embed is not None or current.embed is not None:
            return ChatGrouping.EMBED
        if previous.author.kind is ChatAuthorKind.SYSTEM or current.author.kind is ChatAuthorKind.SYSTEM:
            return ChatGrouping.SYSTEM
        if cls._chat_event_author_key(previous) != cls._chat_event_author_key(current):
            return ChatGrouping.AUTHOR
        if previous.room_id != current.room_id or previous.source != current.source:
            return ChatGrouping.SOURCE
        if not 0 <= current.created_at - previous.created_at <= _CHAT_GROUP_WINDOW_SECONDS:
            return ChatGrouping.TIME
        return ChatGrouping.GROUPED

    @staticmethod
    def _chat_event_author_key(event: ChatEvent) -> str:
        if event.author.discord_user_id is not None:
            return f"discord:{event.author.discord_user_id}"
        if event.author.id is not None:
            return f"id:{event.author.id}"
        return f"name:{event.author.display_name.casefold()}"

    def _chat_reference_label(
        self,
        reference_kind: ChatReferenceKind,
        reference: ChatMessageReference,
        *,
        room_id: str,
    ) -> str:
        author_display_name = self._chat_reference_author_display_name(
            reference,
            room_id=room_id,
        )
        if reference_kind is ChatReferenceKind.FORWARD:
            return f"Forwarded from {author_display_name}"
        return f"Replying to {author_display_name}"

    @classmethod
    def _chat_markup_html(
        cls,
        text: str,
        *,
        text_transform: Callable[[str], str] | None = None,
    ) -> str:
        if not text:
            return ""
        # NUL cannot occur in rendered HTML. Restore protected fragments in one pass,
        # without interpreting literal text in code or rescanning every line per fragment.
        fragments: dict[str, str] = {}

        def protect(html: str) -> str:
            token = f"\x00{len(fragments)}\x00"
            fragments[token] = html
            return token

        def restore(value: str) -> str:
            if "\x00" not in value:
                return value
            return _CHAT_MARKUP_FRAGMENT_RE.sub(lambda match: fragments[match[0]], value)

        def literal(match: re.Match[str]) -> str:
            if match["block"] is not None:
                code = escape(match["block"].strip("\n"))
                return protect(f'<pre class="mod-chat-code-block"><code>{code}</code></pre>')
            if match["inline"] is not None:
                return protect(f'<code class="mod-chat-inline-code">{escape(match["inline"])}</code>')
            return protect(escape(match["escaped"]))

        def timestamp(match: re.Match[str]) -> str:
            try:
                return protect(cls._client_local_time_markup(
                    unix_timestamp=int(match["unix"]), style=match["style"] or "f",
                ))
            except (OverflowError, ValueError, OSError):
                return match[0]

        def link(match: re.Match[str]) -> str:
            url = restore(match["url"])
            if "<" in url or not is_chat_media_url(url):
                return protect(restore(escape(match[0])))
            label = match["label"]
            if text_transform is not None:
                label = text_transform(label)
            return protect(cls._chat_anchor(url, restore(cls._chat_markup_inline_html(label))))

        def raw_url(match: re.Match[str]) -> str:
            url, trailing = cls._split_chat_trailing_url_punctuation(match)
            if not is_chat_media_url(url):
                return match[0]
            return protect(cls._chat_anchor(url, escape(url))) + trailing

        text = _CHAT_MARKUP_LITERAL_RE.sub(literal, text.replace("\x00", "\ufffd"))
        text = _CHAT_MARKUP_LINK_RE.sub(link, text)
        text = DISCORD_TIMESTAMP_RE.sub(timestamp, text)
        text = _CHAT_MARKUP_RAW_URL_RE.sub(raw_url, text)
        if text_transform is not None:
            text = text_transform(text)
        return restore("".join(cls._chat_markup_segments(text)))

    @staticmethod
    def _chat_anchor(url: str, label_html: str) -> str:
        return f'<a href="{escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">{label_html}</a>'

    def _resolve_chat_mentions(
        self,
        text: str,
        *,
        room_id: str,
        prefix: Literal["@", ""] = "@",
        mentioned_ids: set[int] | None = None,
    ) -> str:
        if "@" not in text and "<#" not in text:
            return text
        options = self._chat_name_options(room_id)
        name_cache = identity.Name_Cache()

        def replace_user_mention(match: re.Match[str]) -> str:
            raw_user_id = match.group("discord_user_id") or match.group("raw_discord_user_id")
            if raw_user_id is None:
                raise ValueError("Chat mention match is missing a Discord user ID.")
            user_id = int(raw_user_id)
            if mentioned_ids is not None:
                mentioned_ids.add(user_id)
            display_name = name_cache.web_mention_name(
                user_id,
                default=str(user_id),
                **options,
            )
            return f"{prefix}{display_name}"

        def replace_channel_mention(match: re.Match[str]) -> str:
            channel_id = int(match.group("channel_id"))
            channel_name = self._discord_chat_channel_name_by_id(channel_id)
            return f"#{channel_name or channel_id}"

        def replace_role_mention(match: re.Match[str]) -> str:
            role_id = int(match.group("role_id"))
            role_name = self._discord_role_name_by_id(role_id)
            return f"@{role_name or role_id}"

        resolved = _CHAT_MARKUP_DISCORD_MENTION_RE.sub(replace_user_mention, text)
        resolved = _CHAT_MARKUP_DISCORD_CHANNEL_RE.sub(replace_channel_mention, resolved)
        return _CHAT_MARKUP_DISCORD_ROLE_RE.sub(replace_role_mention, resolved)

    def _chat_event_author_display_name(self, event: ChatEvent) -> str:
        return self._chat_identity_display_name(
            display_name=event.author.display_name,
            room_id=event.room_id,
            discord_user_id=event.author.discord_user_id,
        )

    def _chat_reference_author_display_name(
        self,
        reference: ChatMessageReference,
        *,
        room_id: str,
    ) -> str:
        discord_user_id = reference.discord_user_id
        if discord_user_id is None:
            match = _CHAT_MARKUP_DISCORD_MENTION_RE.fullmatch(reference.author_display_name.strip())
            if match is not None:
                raw_user_id = match.group("discord_user_id") or match.group("raw_discord_user_id")
                if raw_user_id is not None:
                    discord_user_id = int(raw_user_id)
        return self._chat_identity_display_name(
            display_name=reference.author_display_name,
            room_id=room_id,
            discord_user_id=discord_user_id,
        )

    def _chat_identity_display_name(
        self,
        *,
        display_name: str,
        room_id: str,
        discord_user_id: int | None = None,
    ) -> str:
        if not display_name:
            return display_name
        if discord_user_id is not None:
            return identity.Name_Cache().web_display_name(
                discord_user_id,
                display_name
                if not self._is_raw_chat_discord_mention(display_name, discord_user_id)
                else str(discord_user_id),
                **self._chat_name_options(room_id),
            )
        return self._resolve_chat_mentions(display_name, room_id=room_id, prefix="")

    @staticmethod
    def _is_raw_chat_discord_mention(text: str, discord_user_id: int) -> bool:
        match = _CHAT_MARKUP_DISCORD_MENTION_RE.fullmatch(text.strip())
        if match is None:
            return False
        raw_user_id = match.group("discord_user_id") or match.group("raw_discord_user_id")
        if raw_user_id is None:
            return False
        return int(raw_user_id) == discord_user_id

    @staticmethod
    def _split_chat_trailing_url_punctuation(match: re.Match[str]) -> tuple[str, str]:
        url = match["url"]
        if url[-1].isalnum() or url[-1] == "/":
            return url, ""
        end = len(url)
        excess = url.count(")") - url.count("(")
        # Only close formatting opened on this line. A marker can also be part of a URL.
        prefix = match.string
        start = match.start()
        line = prefix.rfind("\n", 0, start) + 1
        closed: set[str] = set()
        while end:
            if url[end - 1] in ".,!?;:":
                end -= 1
            elif url[end - 1] == ")" and excess > 0:
                end -= 1
                excess -= 1
            else:
                marker = url[end - 2 : end]
                if marker not in ("||", "**", "__", "~~"):
                    marker = url[end - 1]
                    if marker not in "*_":
                        break
                if marker in closed or prefix.count(marker, line, start) % 2 == 0:
                    break
                closed.add(marker)
                end -= len(marker)
        return url[:end], url[end:]

    @staticmethod
    def _client_local_time_markup(*, unix_timestamp: int, style: str) -> str:
        safe_style = escape(style, quote=True)
        target = datetime.fromtimestamp(unix_timestamp, UTC)
        fallback = timestamp_preview(target, TimestampStyle(style), use_24_hour_time=True, now_epoch=int(time.time()))
        fallback_text = escape(fallback if style == TimestampStyle.RELATIVE else f"{fallback} UTC")
        iso_datetime = target.isoformat().replace("+00:00", "Z")
        return (
            '<time class="mod-chat-client-time"'
            f' datetime="{iso_datetime}"'
            f' data-mod-chat-unix="{unix_timestamp}"'
            f' data-mod-chat-time-style="{safe_style}">{fallback_text}</time>'
        )

    @classmethod
    def _chat_markup_segments(cls, text: str) -> tuple[str, ...]:
        lines: list[str] = text.splitlines()
        if not lines:
            inline_html: str = cls._chat_markup_inline_html(text)
            if not inline_html:
                return ()
            return (f'<div class="mod-chat-markup-block">{inline_html}</div>',)

        segments: list[str] = []
        normal_lines: list[str] = []
        index = 0
        line_count: int = len(lines)

        def flush_normal_lines() -> None:
            if not normal_lines:
                return
            rendered_lines: list[str] = [cls._chat_markup_inline_html(line) for line in normal_lines]
            segments.append(f'<div class="mod-chat-markup-block">{"<br>".join(rendered_lines)}</div>')
            normal_lines.clear()

        while index < line_count:
            line: str = lines[index]
            header_match = _CHAT_MARKUP_HEADER_RE.fullmatch(line)
            if header_match is not None:
                flush_normal_lines()
                content = cls._chat_markup_inline_html(header_match.group("content"))
                level = len(header_match.group("level"))
                segments.append(
                    f'<div class="mod-chat-markup-heading mod-chat-markup-heading-{level}">{content}</div>'
                )
                index += 1
                continue
            subtext_match = _CHAT_MARKUP_SUBTEXT_RE.fullmatch(line)
            if subtext_match is not None:
                flush_normal_lines()
                content = cls._chat_markup_inline_html(subtext_match.group("content"))
                segments.append(f'<div class="mod-chat-markup-subtext">{content}</div>')
                index += 1
                continue
            if cls._chat_markup_list_item_info(line) is not None:
                flush_normal_lines()
                list_markup, index = cls._chat_markup_list_html(lines, index)
                segments.append(list_markup)
                continue
            if line.startswith(">>>"):
                flush_normal_lines()
                quote_lines = [cls._chat_markup_strip_quote_prefix(line, prefix=">>>")]
                quote_lines.extend(lines[index + 1 :])
                rendered_quote = "<br>".join(
                    cls._chat_markup_inline_html(quote_line) for quote_line in quote_lines
                )
                segments.append(f'<blockquote class="mod-chat-quote">{rendered_quote}</blockquote>')
                break
            if line.startswith(">") and not line.startswith(">>>"):
                flush_normal_lines()
                quote_lines: list[str] = []
                while index < line_count and lines[index].startswith(">") and not lines[index].startswith(">>>"):
                    quote_lines.append(cls._chat_markup_strip_quote_prefix(lines[index], prefix=">"))
                    index += 1
                rendered_quote: str = "<br>".join(
                    cls._chat_markup_inline_html(quote_line) for quote_line in quote_lines
                )
                segments.append(f'<blockquote class="mod-chat-quote">{rendered_quote}</blockquote>')
                continue
            normal_lines.append(line)
            index += 1
        flush_normal_lines()
        return tuple[str, ...](segments)

    @classmethod
    def _chat_markup_list_html(
        cls,
        lines: list[str],
        start_index: int,
    ) -> tuple[str, int]:
        first_item = cls._chat_markup_list_item_info(lines[start_index])
        if first_item is None:
            raise ValueError("List markup rendering requires a list item at the starting index.")
        return cls._chat_markup_render_list_block(
            lines,
            start_index,
            expected_depth=first_item[0],
        )

    @classmethod
    def _chat_markup_render_list_block(
        cls,
        lines: list[str],
        start_index: int,
        *,
        expected_depth: int,
    ) -> tuple[str, int]:
        first_item = cls._chat_markup_list_item_info(lines[start_index])
        if first_item is None or first_item[0] != expected_depth:
            raise ValueError("List block rendering requires a matching starting depth.")
        ordered = first_item[1]
        start_number = first_item[2]
        list_tag = "ol" if ordered else "ul"
        list_classes = (
            "mod-chat-markup-list mod-chat-markup-list-ordered"
            if ordered
            else "mod-chat-markup-list mod-chat-markup-list-unordered"
        )
        start_attribute = ""
        if ordered and start_number is not None and start_number != 1:
            start_attribute = f' start="{start_number}"'
        html_parts: list[str] = [f"<{list_tag} class=\"{list_classes}\"{start_attribute}>"]
        index = start_index
        opened_item = False
        while index < len(lines):
            item = cls._chat_markup_list_item_info(lines[index])
            if item is None or item[0] < expected_depth:
                break
            if item[0] > expected_depth:
                if item[0] != expected_depth + 1 or not opened_item:
                    break
                nested_html, index = cls._chat_markup_render_list_block(
                    lines,
                    index,
                    expected_depth=item[0],
                )
                html_parts.append(nested_html)
                continue
            if item[1] != ordered:
                break
            if opened_item:
                html_parts.append("</li>")
            html_parts.append("<li>")
            html_parts.append(cls._chat_markup_inline_html(item[3]))
            opened_item = True
            index += 1
        if opened_item:
            html_parts.append("</li>")
        html_parts.append(f"</{list_tag}>")
        return "".join(html_parts), index

    @staticmethod
    def _chat_markup_list_item_info(line: str) -> tuple[int, bool, int | None, str] | None:
        ordered_match = _CHAT_MARKUP_ORDERED_LIST_RE.fullmatch(line)
        if ordered_match is not None:
            indent = ordered_match.group("indent")
            if len(indent) % 2 != 0:
                return None
            return (
                len(indent) // 2,
                True,
                int(ordered_match.group("number")),
                ordered_match.group("content"),
            )
        unordered_match = _CHAT_MARKUP_UNORDERED_LIST_RE.fullmatch(line)
        if unordered_match is None:
            return None
        indent = unordered_match.group("indent")
        if len(indent) % 2 != 0:
            return None
        return (
            len(indent) // 2,
            False,
            None,
            unordered_match.group("content"),
        )

    @staticmethod
    def _chat_markup_strip_quote_prefix(line: str, *, prefix: str) -> str:
        stripped_line: str = line[len(prefix) :]
        if stripped_line.startswith(" "):
            return stripped_line[1:]
        return stripped_line

    @staticmethod
    def _chat_markup_inline_html(text: str) -> str:
        rendered_text = escape(text)
        rendered_text = _CHAT_MARKUP_UNDERLINE_RE.sub(r"<u>\1</u>", rendered_text)
        rendered_text = _CHAT_MARKUP_BOLD_RE.sub(r"<strong>\1</strong>", rendered_text)
        rendered_text = _CHAT_MARKUP_STRIKETHROUGH_RE.sub(r"<s>\1</s>", rendered_text)
        rendered_text = _CHAT_MARKUP_ITALIC_STAR_RE.sub(r"<em>\1</em>", rendered_text)
        rendered_text = _CHAT_MARKUP_ITALIC_UNDERSCORE_RE.sub(r"<em>\1</em>", rendered_text)
        rendered_text = _CHAT_MARKUP_SPOILER_RE.sub(
            r'<span class="mod-chat-spoiler" tabindex="0">\1</span>',
            rendered_text,
        )
        return rendered_text

    @classmethod
    def _chat_asset(cls, source: ChatLink | ChatAttachment) -> ChatAsset:
        if isinstance(source, ChatLink):
            label = source.label or source.url
            url = source.url
            media_type = source.media_type
            extension = source.extension
        else:
            label = source.name
            url = source.source_url if source.source_url and is_chat_media_url(source.source_url) else source.uri
            media_type = None
            extension = PurePosixPath(label).suffix
        if not is_chat_media_url(url):
            return ChatAsset(label=label, url=None)
        kind = cls._chat_media_preview_kind(url=url, label=label, media_type=media_type, extension=extension)
        return ChatAsset(label=label, url=url, kind=kind)

    @staticmethod
    def _chat_media_preview_kind(
        *,
        url: str,
        label: str | None,
        media_type: str | None,
        extension: str | None,
    ) -> ChatMediaPreviewKind | None:
        path = urlsplit(url).path
        guessed_type = media_type or mimetypes.guess_type(path)[0]
        if guessed_type is None and label is not None:
            guessed_type: str | None = mimetypes.guess_type(label)[0]
        if guessed_type is not None:
            normalised_type: str = guessed_type.casefold()
            if normalised_type.startswith("image/"):
                return "image"
            if normalised_type.startswith("video/"):
                return "video"
            if normalised_type.startswith("audio/"):
                return "audio"

        extensions: tuple[str | None, str, str | None] = (
            extension,
            PurePosixPath(path).suffix,
            PurePosixPath(label).suffix if label is not None else None,
        )
        normalised_extensions: set[str] = {candidate.casefold() for candidate in extensions if candidate}
        if normalised_extensions & _CHAT_MEDIA_IMAGE_EXTENSIONS:
            return "image"
        if normalised_extensions & _CHAT_MEDIA_VIDEO_EXTENSIONS:
            return "video"
        if normalised_extensions & _CHAT_MEDIA_AUDIO_EXTENSIONS:
            return "audio"
        return None

    def _chat_event_content(self, event: ChatEvent, *, app_name: str | None = None) -> str:
        if event.embed is not None:
            description: str = event.embed.description.strip()
            if description:
                return description
        if event.resolved_notice() is None:
            return event.content
        return event.render_content(app_name=app_name or self._chat_room_label(event.room_id))

    @staticmethod
    def _chat_content_matches_rendered_link(event: ChatEvent, content: str) -> bool:
        return bool(content) and any(content in (link.url, link.original_url) for link in event.links)

    @classmethod
    def _chat_content_matches_previewed_sticker(cls, attachments: tuple[ChatAsset, ...], content: str) -> bool:
        if not attachments:
            return False
        sticker_names = cls._chat_sticker_content_names(content)
        if not sticker_names:
            return False
        previewed = {
            cls._normalise_chat_media_name(PurePosixPath(asset.label).stem)
            for asset in attachments if asset.kind is not None
        }
        return sticker_names <= previewed

    @classmethod
    def _chat_sticker_content_names(cls, content: str) -> set[str]:
        prefix, separator, raw_names = content.partition(";")
        if separator != ";":
            return set()
        if prefix.strip().casefold() not in {"sticker", "stickers"}:
            return set()
        return {
            normalised_name
            for raw_name in raw_names.split(",")
            if (normalised_name := cls._normalise_chat_media_name(raw_name))
        }

    @staticmethod
    def _normalise_chat_media_name(value: str) -> str:
        return re.sub(r"\s+", " ", value).strip().casefold()

    @staticmethod
    def _chat_event_hides_body_content(event: ChatEvent) -> bool:
        notice = event.resolved_notice()
        if notice is None:
            return False
        return notice_hides_body_content(notice)

    @staticmethod
    def _chat_event_badges(event: ChatEvent) -> tuple[ChatBadge, ...]:
        notice = event.resolved_notice()
        if notice is not None:
            badge = notice_badge_spec(notice)
        elif event.embed is not None:
            badge = relay_notice_badge_spec_from_label(event.embed.title)
        else:
            return ()
        return (ChatBadge(text=badge.text, tone=badge.tone),) if badge else ()

    @classmethod
    def _chat_author_color_hex(cls, event: ChatEvent) -> str:
        author = event.author
        if author.color_hex is not None:
            return author.color_hex.strip()
        if author.kind is ChatAuthorKind.SYSTEM or author.discord_user_id is not None:
            return DEFAULT_CHAT_AUTHOR_COLOR_HEX
        # Python's built-in string hash changes on restart.
        index = crc32(cls._chat_event_author_key(event).encode()) % len(CHAT_AUTHOR_COLORS)
        return CHAT_AUTHOR_COLORS[index]

    @staticmethod
    def _chat_discord_avatar(user_id: int | None, viewer: ModWebUser | None) -> str | None:
        if user_id is None:
            return None
        avatar_hash = identity.Name_Cache().discord_avatar_hash(user_id)
        if avatar_hash is None and viewer is not None and viewer.discord_id == user_id:
            avatar_hash = viewer.avatar_hash
        return _discord_avatar_uri(user_id=user_id, avatar_hash=avatar_hash)

    @staticmethod
    def _chat_author_avatar_uri(event: ChatEvent) -> str | None:
        avatar_uri: str | None = event.author.avatar_uri
        if avatar_uri is None:
            return None
        normalised_avatar_uri: str = avatar_uri.strip()
        if is_chat_media_url(normalised_avatar_uri):
            return normalised_avatar_uri
        if re.fullmatch(r"data:image/(?:png|svg\+xml);base64,[A-Za-z0-9+/=]+", normalised_avatar_uri):
            return normalised_avatar_uri
        return None

    def _chat_event_source(self, event: ChatEvent, *, room_id: str | None = None) -> tuple[ChatSourceKind, str]:
        if event.author.kind is ChatAuthorKind.SYSTEM or event.source.kind is ChatEndpointKind.SYSTEM:
            return "system", "SYSTEM"
        if event.source.kind is ChatEndpointKind.APP:
            return "game", self._app_chat_event_source_label(event, room_id=room_id)
        if event.source.kind is ChatEndpointKind.DISCORD_CHANNEL:
            return "discord", self._discord_chat_event_source_label(event)
        if event.source.kind is ChatEndpointKind.DISCORD_TTS:
            return "discord", "Discord TTS"
        if event.source.kind is ChatEndpointKind.WEB_SESSION:
            return "web", "WEB"
        assert_never(event.source.kind)

    def _app_chat_event_source_label(self, event: ChatEvent, *, room_id: str | None = None) -> str:
        source_room_id = event.source.value
        current_room_id = room_id or event.room_id
        if source_room_id.casefold() == current_room_id.casefold():
            return "GAME"
        return self._chat_room_label(source_room_id)

    def _chat_room_label(self, room_id: str) -> str:
        app: object | None = self._chat_room_app(room_id)
        if app is None:
            return room_id
        friendly = getattr(app, "friendly", None)
        if isinstance(friendly, str) and friendly.strip():
            return friendly.strip()
        return room_id

    def _discord_chat_event_source_label(self, event: ChatEvent) -> str:
        guild_id: int | None = self._discord_chat_event_guild_id(event)
        guild_name: str | None = self._discord_chat_event_guild_name(event)
        channel_name: str | None = self._discord_chat_event_channel_name(event)
        guild_label = guild_name or "Discord"
        if self._discord_guild_has_multiple_room_channels(event.room_id, guild_id=guild_id):
            if channel_name is not None:
                return f"{guild_label}.{channel_name}"
        if guild_id is not None:
            return guild_label
        return channel_name or event.source_label or "Discord"

    def _discord_chat_event_guild_id(self, event: ChatEvent) -> int | None:
        if event.source_guild_id is not None:
            return event.source_guild_id
        source_channel: object | None = self._discord_chat_source_channel(event)
        cached_guild_id = getattr(source_channel, "guild_id", None)
        if isinstance(cached_guild_id, int | str):
            return int(cached_guild_id)
        return None

    def _discord_chat_event_guild_name(self, event: ChatEvent) -> str | None:
        if event.source_guild_name is not None and event.source_guild_name.strip():
            return event.source_guild_name
        guild_id: int | None = self._discord_chat_event_guild_id(event)
        if guild_id is None:
            return None
        manager: App_Manager | None = self._manager
        if manager is None:
            return None
        manager_object: object = manager
        bot: object | None = getattr(manager_object, "bot", None)
        cache: object | None = getattr(bot, "cache", None) if bot is not None else None
        get_guild_candidate: object | None = getattr(cache, "get_guild", None) if cache is not None else None
        get_guild = cast(
            Callable[[int], object | None] | None,
            get_guild_candidate if callable(get_guild_candidate) else None,
        )
        guild: object | None = get_guild(guild_id) if get_guild is not None else None
        guild_name = getattr(guild, "name", None)
        if isinstance(guild_name, str) and guild_name.strip():
            return guild_name
        return None

    def _discord_chat_event_channel_name(self, event: ChatEvent) -> str | None:
        source_channel: object | None = self._discord_chat_source_channel(event)
        channel_name = getattr(source_channel, "name", None)
        if isinstance(channel_name, str) and channel_name.strip():
            return channel_name
        if event.source_label is not None and event.source_label.strip():
            return event.source_label
        return None

    def _discord_chat_source_channel(self, event: ChatEvent) -> object | None:
        return self._discord_chat_source_channel_by_id(event.source_channel_id)

    def _discord_chat_source_channel_by_id(self, channel_id: int | None) -> object | None:
        if channel_id is None:
            return None
        manager = self._manager
        if manager is None:
            return None
        manager_object: object = manager
        bot: object | None = getattr(manager_object, "bot", None)
        cache: object | None = getattr(bot, "cache", None) if bot is not None else None
        get_guild_channel_candidate: object | None = (
            getattr(cache, "get_guild_channel", None) if cache is not None else None
        )
        get_guild_channel = cast(
            Callable[[int], object | None] | None,
            get_guild_channel_candidate if callable(get_guild_channel_candidate) else None,
        )
        if get_guild_channel is not None:
            channel: object | None = get_guild_channel(channel_id)
            if channel is not None:
                return channel
        return None

    def _discord_chat_channel_name_by_id(self, channel_id: int) -> str | None:
        channel = self._discord_chat_source_channel_by_id(channel_id)
        channel_name = getattr(channel, "name", None)
        if isinstance(channel_name, str) and channel_name.strip():
            return channel_name
        return None

    def _discord_role_name_by_id(self, role_id: int) -> str | None:
        manager = self._manager
        if manager is None:
            return None
        manager_object: object = manager
        bot: object | None = getattr(manager_object, "bot", None)
        cache: object | None = getattr(bot, "cache", None) if bot is not None else None
        get_role_candidate: object | None = getattr(cache, "get_role", None) if cache is not None else None
        get_role = cast(
            Callable[[int], object | None] | None,
            get_role_candidate if callable(get_role_candidate) else None,
        )
        if get_role is None:
            return None
        role = get_role(role_id)
        role_name = getattr(role, "name", None)
        if isinstance(role_name, str) and role_name.strip():
            return role_name
        return None

    def _discord_guild_has_multiple_room_channels(self, room_id: str, *, guild_id: int | None) -> bool:
        if guild_id is None:
            return False
        app: object | None = self._chat_room_app(room_id)
        if app is None:
            return False
        channel_ids: tuple[int, ...] = self._chat_room_channel_ids(app)
        if len(channel_ids) < 2:
            return False

        matching_channel_count = 0
        for channel_id in channel_ids:
            channel: object | None = self._discord_chat_source_channel_by_id(channel_id)
            channel_guild_id = getattr(channel, "guild_id", None)
            if isinstance(channel_guild_id, int | str) and int(channel_guild_id) == guild_id:
                matching_channel_count += 1
                if matching_channel_count > 1:
                    return True
        return False

    def _chat_room_app(self, room_id: str) -> object | None:
        manager: App_Manager | None = self._manager
        if manager is None:
            return None
        app = manager.apps.get(room_id)
        if app is not None:
            return app
        try:
            return manager.get(room_id)
        except Exception:
            return None

    def _chat_name_options(self, room_id: str) -> _ChatNameOptions:
        app = self._chat_room_app(room_id)
        scope: object = getattr(app, "scope", None)
        preferred: object = getattr(app, "preferred_name_platform", None)
        raw: object = getattr(app, "name_platforms", ())
        platforms: tuple[str, ...] = ()
        if isinstance(raw, tuple | list):
            platforms = tuple(
                name for item in cast(Iterable[object], raw) if (name := str(item).strip().lower())
            )
        return {
            "scope": scope if isinstance(scope, str) and scope.strip() else None,
            "platforms": platforms,
            "preferred_platform": preferred.strip().lower() or None if isinstance(preferred, str) else None,
        }

    @staticmethod
    def _chat_room_channel_ids(app: object) -> tuple[int, ...]:
        raw_channels: object = getattr(app, "chat_channels", ())
        channel_ids: list[int] = []
        seen_channel_ids: set[int] = set[int]()
        if isinstance(raw_channels, tuple | list | set | frozenset):
            for channel_id in cast(Iterable[object], raw_channels):
                if not isinstance(channel_id, int | str):
                    continue
                resolved_channel_id: int = int(channel_id)
                if resolved_channel_id in seen_channel_ids:
                    continue
                channel_ids.append(resolved_channel_id)
                seen_channel_ids.add(resolved_channel_id)
        if channel_ids:
            return tuple[int, ...](channel_ids)
        raw_channel: object | None = getattr(app, "chat_channel", None)
        if raw_channel is None:
            return ()
        if not isinstance(raw_channel, int | str):
            return ()
        return (int(raw_channel),)
