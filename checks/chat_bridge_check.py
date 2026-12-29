"""Exercise the relay from real gateway events to game, web and Discord destinations."""

import asyncio
import logging
import unittest
from collections import deque
from dataclasses import replace
from functools import cached_property
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import hikari
from fastapi import FastAPI, WebSocket
from httpx2 import ASGITransport, AsyncClient

import config
from _discord import DC_Bound, DC_Relay
from _file import File_Utils
from _resolator import Resolutator
from apps._config import RelayChannelSource
from chat_contracts import CHAT_HISTORY_LIMIT, WEB_CHAT_MESSAGE_MAX_LENGTH
from chat_hub import ChatEndpointKind, ChatHub
from checks.app_manage_helpers import ManagedAppStub, RecordingReceiver, _build_dummy_app
from checks.identity_helpers import RelayNamesStub
from checks.workspace_helpers import runtime_summary
from node_api.app_state import NodeAppStateStreamEvent
from node_api.chat import NodeChatStreamEvent, NodeWebChatRequest
from node_api.chat_routes import register_chat_routes
from node_api.service import NodeApiService


class _Bridge:
    """Isolate the singleton bindings and substitute only the external endpoints."""

    def __init__(self, test: unittest.TestCase, *, bot_id: int = 1, bot_ids: tuple[int, ...] = (1,)) -> None:
        test.enterContext(patch.dict(config.Singleton._instances))
        for singleton in (ChatHub, DC_Relay):
            config.Singleton._instances.pop(singleton, None)
        config.Singleton._instances[Resolutator] = Mock(user=AsyncMock(return_value=None))
        test.enterContext(patch.object(DC_Relay, "_chat_apps", {}))
        test.enterContext(patch.object(DC_Relay, "_chat_channels", {}))
        test.enterContext(patch.object(DC_Relay, "names", RelayNamesStub(relay_display_name="Finch")))
        bot = Mock(spec=hikari.GatewayBot)
        bot.get_me.return_value = SimpleNamespace(id=hikari.Snowflake(bot_id))
        bot.cache.get_guild.return_value = None
        self.relay = DC_Relay(bot)
        self.hub = self.relay.chat_hub
        test.enterContext(patch.object(self.relay, "_known_relay_bot_ids", return_value=frozenset(bot_ids)))
        self.relay.seen_messages_id = set()
        self.relay.seen_messages_order = deque()
        self.channels = dict[int, Mock]()
        for channel_id, guild in ((101, 1), (102, 1), (201, 2), (202, 2), (301, 3)):
            channel = Mock(
                spec=hikari.GuildTextChannel, id=hikari.Snowflake(channel_id), guild_id=hikari.Snowflake(guild)
            )
            channel.name = f"chat-{channel_id}"
            channel.send = AsyncMock(return_value=SimpleNamespace(id=hikari.Snowflake(1000 + channel_id)))
            self.channels[channel_id] = channel
        self.relay._channel_objects = {channel.id: channel for channel in self.channels.values()}
        bot.cache.get_guild_channel.side_effect = self.channels.get
        self.node = NodeApiService()
        self.node.chat.set_relay(self.relay)
        self.node.chat.set_manager(Mock(bot=bot))

    def bind(
        self,
        name: str,
        *,
        overrides: tuple[int, ...] = (),
        defaults: tuple[int, ...] = (101, 201),
        running: bool = True,
    ) -> tuple[ManagedAppStub, RecordingReceiver]:
        app = _build_dummy_app(chat_relay_outbound=True, has_receiver=True)
        app.name = name
        app._running = running
        app.am_receiver = receiver = RecordingReceiver()
        self.link(app, overrides, defaults)
        return app, receiver

    @staticmethod
    def link(app: ManagedAppStub, overrides: tuple[int, ...], defaults: tuple[int, ...]) -> None:
        app.chat_channels = tuple(map(hikari.Snowflake, overrides + defaults))
        app.chat_channel = app.chat_channels[0]
        app.chat_channel_overrides = tuple(map(hikari.Snowflake, overrides))
        app.chat_channel_source = RelayChannelSource.INSTANCE if overrides else RelayChannelSource.DEFAULT
        DC_Relay.bind_app_channel(app)

    @staticmethod
    def attachment(name: str) -> hikari.Attachment:
        return Mock(
            spec=hikari.Attachment,
            filename=f"{name}.png",
            title=name,
            media_type="image/png",
            url=f"https://cdn.example.invalid/{name}.png",
        )

    async def discord(
        self,
        channel_id: int,
        content: str,
        *,
        message_id: int = 42,
        reply_to: int | None = None,
        attachments: tuple[hikari.Attachment, ...] = (),
    ) -> None:
        channel = self.channels[channel_id]
        message = Mock(
            spec=hikari.Message,
            app=object(),
            channel_id=channel.id,
            guild_id=channel.guild_id,
            author=SimpleNamespace(id=hikari.Snowflake(7), is_bot=False),
            member=None,
            webhook_id=None,
            id=hikari.Snowflake(message_id),
            content=content,
            attachments=attachments,
            stickers=(),
            type=hikari.MessageType.REPLY if reply_to else hikari.MessageType.DEFAULT,
            get_member_mentions=Mock(return_value={}),
            user_mentions={},
            message_reference=None,
            referenced_message=SimpleNamespace(id=reply_to, channel_id=channel.id) if reply_to else None,
        )
        await self.relay.on_dc_message(hikari.GuildMessageCreateEvent(message=message, shard=Mock()))


class ChatBridgeTests(unittest.IsolatedAsyncioTestCase):
    @cached_property
    def bridge(self) -> _Bridge:
        return _Bridge(self)

    async def test_two_nodes_each_deliver_locally_and_bridge_once_in_each_direction(self) -> None:
        bot_ids = (1, 2)
        sends = {101: 0, 201: 0}
        for bot_id in bot_ids:
            node = _Bridge(self, bot_id=bot_id, bot_ids=bot_ids)
            _, receiver = node.bind("alpha")
            await node.discord(101, "first", message_id=42)
            await node.discord(201, "second", message_id=43)
            self.assertEqual([message.content for message in receiver.payloads], ["first", "second"])
            for channel_id in sends:
                sends[channel_id] += node.channels[channel_id].send.await_count
        self.assertEqual(sends, {101: 1, 201: 1})

    async def test_non_owner_keeps_local_pickup_and_only_bridges_instance_specific_routes(self) -> None:
        self.enterContext(patch.object(self.bridge.relay, "_owns_shared_relay_channel", return_value=False))
        _, first = self.bridge.bind("alpha")
        _, second = self.bridge.bind("beta")
        _, custom = self.bridge.bind("custom", overrides=(202,))
        await self.bridge.discord(101, "hello")
        for receiver in (first, second, custom):
            self.assertEqual([message.content for message in receiver.payloads], ["hello"])
        for name in ("alpha", "beta", "custom"):
            self.assertEqual([event.content for event in self.bridge.hub.history(name)], ["hello"])
        self.bridge.channels[201].send.assert_not_awaited()
        self.bridge.channels[202].send.assert_awaited_once()

    async def test_downloads_once_for_delivery_and_keeps_remote_urls_for_history_only_rooms(self) -> None:
        self.enterContext(patch.object(self.bridge.relay, "_owns_shared_relay_channel", return_value=False))
        _, running = self.bridge.bind("alpha")
        _, stopped = self.bridge.bind("beta", running=False)
        attachments = (self.bridge.attachment("cat"), self.bridge.attachment("dog"))
        downloaded = Path("/tmp/cat.png")
        with patch.object(
            File_Utils, "download_temp", side_effect=(downloaded, RuntimeError("unavailable"))
        ) as download:
            await self.bridge.discord(101, "hello", attachments=attachments)
        self.assertEqual(download.await_count, len(attachments))
        (payload,) = running.payloads
        self.assertEqual(payload.content, "hello [1 attachment failed to download]")
        self.assertEqual({file.uri for file in payload.files}, {str(downloaded), attachments[1].url})
        self.assertFalse(stopped.payloads)
        (first,) = self.bridge.hub.history("alpha")
        (second,) = self.bridge.hub.history("beta")
        self.assertEqual(first.content, payload.content)
        self.assertEqual(first.attachments[0].uri, str(downloaded))
        self.assertEqual([file.source_url for file in first.attachments], [file.url for file in attachments])
        self.assertEqual([file.uri for file in second.attachments], [file.url for file in attachments])

    async def test_ignored_and_empty_posts_skip_delivery_but_attachment_only_posts_work(self) -> None:
        _, receiver = self.bridge.bind("alpha", running=False)
        await self.bridge.discord(101, "  !private", message_id=40)
        await self.bridge.discord(101, "", message_id=41)
        attachment = self.bridge.attachment("cat")
        with patch.object(File_Utils, "download_temp", return_value=Path("/tmp/cat.png")) as download:
            await self.bridge.discord(101, "", attachments=(attachment,))
        download.assert_awaited_once_with(attachment)
        self.assertFalse(receiver.payloads)
        (event,) = self.bridge.hub.history("alpha")
        self.assertEqual(event.content, "")
        self.bridge.channels[201].send.assert_awaited_once()
        self.assertEqual(len(self.bridge.channels[201].send.await_args.kwargs["attachments"]), 1)

    async def test_active_pair_excludes_same_guild_defaults_and_inactive_third_guild(self) -> None:
        app, game = self.bridge.bind("alpha", overrides=(102,), defaults=(101, 201, 301))
        with patch.object(app, "check_running", return_value=True):
            snapshot = self.bridge.node.chat.build_room_snapshot(app, limit=1)
        self.assertEqual(
            [item.label for item in snapshot.endpoint_summaries],
            [
                f"Game: {app.friendly}",
                "Discord: 1",
                "Discord: 2",
            ],
        )
        await self.bridge.discord(101, "shadowed", message_id=40)
        await self.bridge.discord(301, "inactive", message_id=41)
        await self.bridge.discord(102, "hello")
        await self.bridge.discord(102, "hello")
        self.assertEqual([payload.content for payload in game.payloads], ["hello"])
        self.assertEqual([event.content for event in self.bridge.hub.history(app.name)], ["hello"])
        self.bridge.channels[201].send.assert_awaited_once()
        for channel_id in (101, 102, 301):
            self.bridge.channels[channel_id].send.assert_not_awaited()

    async def test_override_during_download_excludes_the_changed_room_but_keeps_shared_delivery(self) -> None:
        app, changed = self.bridge.bind("alpha")
        _, unchanged = self.bridge.bind("beta")
        attachment = self.bridge.attachment("cat")

        async def rebind(_: hikari.Attachment) -> Path:
            self.bridge.link(app, overrides=(102,), defaults=app.chat_channels)
            return Path("/tmp/cat.png")

        with patch.object(File_Utils, "download_temp", side_effect=rebind):
            await self.bridge.discord(101, "hello", attachments=(attachment,))
        self.assertFalse(changed.payloads or self.bridge.hub.history(app.name))
        self.assertEqual([payload.content for payload in unchanged.payloads], ["hello"])
        self.bridge.channels[201].send.assert_awaited_once()
        self.bridge.channels[102].send.assert_not_awaited()

    async def test_shared_channel_sends_once_per_destination_and_keeps_per_room_replies(self) -> None:
        alpha, first = self.bridge.bind("alpha")
        beta, second = self.bridge.bind("beta")
        _, stopped = self.bridge.bind("a_stopped", running=False)
        _, separate = self.bridge.bind("delta", overrides=(202,))
        await self.bridge.discord(101, "hello")
        for receiver in (first, second, separate):
            self.assertEqual([payload.content for payload in receiver.payloads], ["hello"])
        self.assertFalse(stopped.payloads)
        self.assertEqual(len(self.bridge.hub.history("a_stopped")), 1)
        self.bridge.channels[101].send.assert_not_awaited()
        self.bridge.channels[201].send.assert_awaited_once()
        self.bridge.channels[202].send.assert_awaited_once()
        original = self.bridge.hub.history(beta.name)[0]
        await self.bridge.node.chat.publish_web_chat(
            app=beta,
            actor_user_id=7,
            chat_request=NodeWebChatRequest(
                session_id="tab",
                author_display_name="Finch",
                content="web reply",
                reply_to_event_id=original.id,
            ),
        )
        self.assertEqual(self.bridge.channels[101].send.await_args.kwargs["reply"], 42)
        self.assertEqual(self.bridge.channels[201].send.await_args.kwargs["reply"], 1201)
        self.assertEqual([message.content for message in second.payloads], ["hello", "web reply"])
        self.assertEqual(len(self.bridge.hub.history(alpha.name)), 1)
        self.assertEqual(len(first.payloads), 1)
        self.bridge.channels[202].send.assert_awaited_once()

    async def test_shared_custom_pair_bridges_once_and_replies_back_to_the_source_message(self) -> None:
        self.bridge.bind("alpha", overrides=(102, 202))
        self.bridge.bind("beta", overrides=(102, 202))
        await self.bridge.discord(102, "hello")
        self.bridge.channels[202].send.assert_awaited_once()
        await self.bridge.discord(202, "reply", message_id=43, reply_to=1202)
        self.bridge.channels[102].send.assert_awaited_once()
        self.assertEqual(self.bridge.channels[102].send.await_args.kwargs["reply"], 42)
        for room in ("alpha", "beta"):
            original, reply = self.bridge.hub.history(room)
            assert reply.reference is not None
            self.assertEqual(reply.reference.event_id, original.id)

    async def test_full_length_post_splits_only_on_discord_and_tracks_each_part(self) -> None:
        _, game = self.bridge.bind("alpha")
        send = self.bridge.channels[201].send
        send.side_effect = [SimpleNamespace(id=901), SimpleNamespace(id=902)]
        content = "a" * config.DISCORD_MESSAGE_CONTENT_LIMIT
        await self.bridge.discord(101, content)
        (original,) = self.bridge.hub.history("alpha")
        self.assertEqual([message.content for message in game.payloads], [content])
        chunks = [call.kwargs["content"] for call in send.await_args_list]
        self.assertEqual(len(chunks), 2)
        self.assertTrue(all(len(chunk) <= config.DISCORD_MESSAGE_CONTENT_LIMIT for chunk in chunks))
        self.assertEqual("".join(chunks), f"<Finch>\n{content}")
        self.assertEqual(
            self.bridge.relay._discord_message_id_for_event_in_channel(event_id=original.id, channel_id=201), 901
        )
        await self.bridge.discord(201, "reply", message_id=43, reply_to=902)
        self.assertEqual(self.bridge.channels[101].send.await_args.kwargs["reply"], 42)

    async def test_game_stays_in_its_own_room_and_ignores_its_discord_echo(self) -> None:
        app, first = self.bridge.bind("alpha")
        _, second = self.bridge.bind("beta")
        await self.bridge.relay._send_dc(DC_Bound(app, "from game", "Finch", player_id=7))
        await self.bridge.discord(201, "from game", message_id=1201)
        self.bridge.channels[101].send.assert_awaited_once()
        self.bridge.channels[201].send.assert_awaited_once()
        self.assertFalse(first.payloads or second.payloads)
        self.assertFalse(self.bridge.hub.history("beta"))
        (event,) = self.bridge.hub.history("alpha")
        self.assertEqual(event.source.kind, ChatEndpointKind.APP)

    async def test_node_rejects_invalid_messages_and_expired_replies_before_delivery(self) -> None:
        app, game = self.bridge.bind("alpha")
        api = FastAPI()
        auth = Mock()
        auth.require_actor.return_value.require_actor_user_id.return_value = 7
        register_chat_routes(
            api,
            auth=auth,
            resolve_app=lambda _: app,
            chat=self.bridge.node.chat,
            api_prefix="",
            history_limit=CHAT_HISTORY_LIMIT,
            traffic_log=logging.getLogger(__name__),
        )
        payload = {"session_id": "tab", "author_display_name": "Finch", "content": "hello"}
        async with AsyncClient(transport=ASGITransport(app=api), base_url="http://test") as client:
            url = "/apps/alpha/chat"
            for content in ("  ", "x" * (WEB_CHAT_MESSAGE_MAX_LENGTH + 1)):
                result = await client.post(url, json={**payload, "content": content})
                self.assertEqual(result.status_code, 422)
            result = await client.post(url, json={**payload, "reply_to_event_id": "missing"})
            self.assertEqual(result.status_code, 409)
            self.assertFalse(game.payloads or self.bridge.hub.history(app.name))
            self.bridge.channels[101].send.assert_not_awaited()
            result = await client.post(url, json=payload)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()["author"]["discord_user_id"], 7)
            self.assertEqual([message.content for message in game.payloads], ["hello"])

    async def test_node_stream_tracks_game_state_and_replaces_oversized_batches(self) -> None:
        app, _ = self.bridge.bind("alpha", running=False)
        websocket = Mock(spec=WebSocket)
        outgoing: asyncio.Queue[NodeChatStreamEvent] = asyncio.Queue()
        websocket.send_json.side_effect = lambda data: outgoing.put_nowait(NodeChatStreamEvent.from_mapping(data))
        websocket.receive.side_effect = asyncio.Event().wait

        async def receive() -> NodeChatStreamEvent:
            return await asyncio.wait_for(outgoing.get(), 2)

        stats = runtime_summary()
        unsubscribe = Mock()
        with (
            patch.object(self.bridge.node.chat, "_build_live_runtime_summary", new=AsyncMock(return_value=stats)) as read,
            patch.object(
                self.bridge.node._app_state_subscriptions, "subscribe_app_runtime", return_value=unsubscribe
            ) as subscribe,
            patch.object(app, "check_running", side_effect=lambda: app._running),
        ):
            stream = asyncio.create_task(self.bridge.node.chat.serve_stream(websocket=websocket, app=app))
            try:
                initial = await receive()
                assert initial.snapshot is not None
                self.assertEqual(initial.snapshot.endpoint_count, 2)
                subscribe.call_args.args[1](NodeAppStateStreamEvent.runtime(app_name=app.name, app_stats=None))
                await self.bridge.discord(101, "from Discord")
                delta = await receive()
                read.assert_awaited_once()
                self.assertEqual([event.content for event in delta.events], ["from Discord"])
                self.assertEqual(delta.revision, initial.revision + 1)
                app._running = True
                subscribe.call_args.args[1](
                    NodeAppStateStreamEvent(
                        app_name=app.name,
                        runtime_changed=True,
                        app_stats=replace(stats, running=True),
                    )
                )
                started = await receive()
                assert started.snapshot is not None
                self.assertEqual(started.snapshot.endpoint_count, 3)
                for i in range(CHAT_HISTORY_LIMIT + 1):
                    self.bridge.hub.publish(replace(delta.events[0], id=str(i)))
                refreshed = await receive()
                assert refreshed.snapshot is not None
                self.assertEqual(len(refreshed.snapshot.events), CHAT_HISTORY_LIMIT)
                self.assertEqual(refreshed.snapshot.events[-1].id, str(CHAT_HISTORY_LIMIT))
                self.assertEqual(refreshed.revision, self.bridge.hub.room_revision(app.name))
                self.assertFalse(refreshed.events)
            finally:
                stream.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await stream
        unsubscribe.assert_called_once()
        websocket.close.assert_awaited_once()
        self.assertNotIn(app.name, self.bridge.hub._room_subscribers)
