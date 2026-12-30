from __future__ import annotations

import asyncio
import base64
import json
import unittest
from calendar import Day
from collections.abc import AsyncIterator, Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Callable, cast
from unittest.mock import AsyncMock, MagicMock, Mock, call, patch
from urllib.parse import parse_qs, urlsplit

import aiohttp
import requests
from aiohttp.client_reqrep import RequestInfo
from multidict import CIMultiDict, CIMultiDictProxy
from PIL import Image
from starlette.responses import Response
from starlette.types import Message
from yarl import URL

import authority_service
import config
import identity
from _manager import AppInstallInput
from _minecraft_heads import minecraft_dev_bypass_head_data_uri
from _security import Access_Control, Power_Level
from apps._app import ChatRelaySupport
from apps._config import (
    AppTitleFont,
    ClientPackConfig,
    ClientPackPolicy,
    ClientPackRelease,
    ModPlacement,
    ModType,
)
from apps._mod_catalog import ModSourceKind
from apps._steam import steam_update_preset_for_scope
from apps.minecraft.pack_export import PackFormat, PackPurpose
from chat_hub import (
    DEFAULT_CHAT_AUTHOR_COLOR_HEX,
    ChatAttachment,
    ChatAuthor,
    ChatAuthorKind,
    ChatEmbed,
    ChatEndpointId,
    ChatEvent,
    ChatLink,
    ChatMessageReference,
    ChatReferenceKind,
)
from checks.mod_page_helpers import mod_entry
from config import BotConfiguration, BotMetadataSnapshot, ModWebServerConfig
from deployment_metadata import DeploymentMetadata
from font_assets import FontAssetEntry, font_assets
from mod_web_auth import ModWebUser
from node_api.app_installer import (
    NodeAppInstallerSettingsState,
    NodeAppInstallPreflight,
    NodeAppInstallRequest,
    NodeAppInstallScopeOption,
)
from node_api.app_state import (
    NodeAppDetailsRequest,
    NodeAppEntry,
    NodeAppMutationAction,
    NodeAppRuntimeSummary,
    NodeAppStateStreamEvent,
    NodeAppTokenRequest,
    NodeAppTransitionState,
    NodeStateStreamEvent,
)
from node_api.chat import (
    NodeChatEndpointSummary,
    NodeChatRoomSnapshot,
    NodeChatStreamEvent,
    NodeChatStreamEventKind,
)
from node_api.console import NodeConsoleStdoutSnapshot
from node_api.mod import (
    NodeModEntry,
    required_mod_download_level,
)
from node_api.node import (
    NodeDiskEntry,
    NodeDiskManagementState,
)
from node_api.route_contracts import DiscordServiceState
from node_api.settings import (
    NodeSettingChoice,
    NodeSettingEntry,
)
from node_api.system import (
    NodeSystemAction,
    NodeSystemLogEntry,
    NodeSystemSummary,
)
from node_auth import NodeApiScope, verify_node_token
from relay_notices import (
    AppLifecycleNotice,
    AppLifecycleState,
    GameDeathKind,
    GameDeathNotice,
    PlayerSessionAction,
    PlayerSessionNotice,
    RelayNoticeSource,
)
from web_api.chat_models import ChatBadge, ChatGrouping
from web_api.mod_models import ModWebModlistFormat
from web_api.workspace_shell import ConsoleConnection
from web_dash import avatars
from web_dash.app_installer import (
    _preflight_install_request,
    _redact_install_error_detail,
    _validate_preflight_result,
)
from web_dash.app_properties import title_font_style, title_fonts
from web_dash.browser import browser_deployment
from web_dash.constants import _REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT
from web_dash.links import current_node_app_url, mod_web_node_system_path
from web_dash.monitor_controls import (
    build_app_installer_settings,
    build_node_disk_preferences,
    deployment_commit_url,
    restart_anchor_timestamp,
    scope_states,
)
from web_dash.monitor_controls import (
    machine_logs as project_machine_logs,
)
from web_dash.remote_node_monitor import (
    RemoteNodeAvailability,
    RemoteNodeMonitor,
)
from web_dash.routes import _ModWebGZipMiddleware
from web_dash.service import ModWebService
from web_dash.stream_broker import SharedAsyncStreamBroker
from web_dash.types import (
    ModWebConsoleStdoutUpdate,
    ModWebNodeLink,
    ModWebNodeStatus,
    RemoteNodeCircuitOpenError,
    _ModWebChatPanelSignal,
    _ModWebLoginAdministrator,
)
from web_dash.utils import _format_uptime_seconds

if TYPE_CHECKING:
    from _manager import App_Manager


@contextmanager
def _deployment_config(
    *, sha: str | None = None, metadata: DeploymentMetadata | None = None,
) -> Generator[None]:
    """Isolate deployment tests from lazy runtime configuration and its network probes."""
    settings = SimpleNamespace(INDEV=True, MOD_WEB_BUILD_SHA=sha, MOD_WEB_DEPLOYMENT_METADATA=metadata)
    with patch("web_dash.browser.config", settings):
        yield


def _manager_stub(**attrs: object) -> "App_Manager":
    return cast("App_Manager", cast(object, SimpleNamespace(**attrs)))


def _request_info(url: str) -> RequestInfo:
    parsed_url = URL(url)
    return RequestInfo(
        url=parsed_url,
        method="GET",
        headers=CIMultiDictProxy(CIMultiDict[str]()),
        real_url=parsed_url,
    )


@dataclass(frozen=True, slots=True)
class _FakeRole:
    color: int
    position: int


class _FakeRoleMember:
    def __init__(self, role_color: int, *, roles: tuple[_FakeRole, ...] | None = None) -> None:
        self._roles: tuple[_FakeRole, ...] | tuple[_FakeRole] = roles or (_FakeRole(color=role_color, position=1),)
        self._top_role: _FakeRole = max(self._roles, key=lambda role: role.position)

    def get_top_role(self) -> _FakeRole:
        return self._top_role

    def get_roles(self) -> tuple[_FakeRole, ...]:
        return self._roles


class _FakeRoleCache:
    def __init__(
        self,
        member: _FakeRoleMember | None,
        *,
        members_by_user_id: dict[int, _FakeRoleMember] | None = None,
    ) -> None:
        self._member: _FakeRoleMember | None = member
        self._members_by_user_id: dict[int, _FakeRoleMember] = members_by_user_id or {}

    def get_member(self, guild_id: int, user_id: int) -> _FakeRoleMember | None:
        del guild_id
        return self._members_by_user_id.get(user_id, self._member)


class _FakeRoleBot:
    def __init__(
        self,
        member: _FakeRoleMember | None,
        *,
        user_id: int = 123456789,
        members_by_user_id: dict[int, _FakeRoleMember] | None = None,
    ) -> None:
        self.cache: _FakeRoleCache = _FakeRoleCache(member, members_by_user_id=members_by_user_id)
        self._me: SimpleNamespace = SimpleNamespace(id=user_id)

    def get_me(self) -> SimpleNamespace:
        return self._me


class ModWebTests(unittest.TestCase):
    def test_replaced_stream_ignores_late_events_and_does_not_reconnect(self) -> None:
        async def exercise() -> None:
            broker = SharedAsyncStreamBroker[str, int](reconnect_delay_seconds=0)
            old_started = asyncio.Event()
            new_started = asyncio.Event()
            released = asyncio.Event()
            received: list[int] = []

            async def old_listener(publish: Callable[[int], None]) -> None:
                old_started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    await new_started.wait()
                    publish(1)
                    released.set()

            async def new_listener(publish: Callable[[int], None]) -> None:
                publish(2)
                new_started.set()
                await asyncio.Event().wait()

            unsubscribe = broker.subscribe(key="node", callback=received.append, listener_factory=old_listener)
            await old_started.wait()
            unsubscribe()
            broker.subscribe(key="node", callback=received.append, listener_factory=new_listener)
            await asyncio.wait_for(released.wait(), timeout=1)
            broker.subscribe(key="node", callback=received.append, listener_factory=new_listener, on_replay=received.append)
            await broker.close()
            self.assertEqual(received, [2, 2])

        asyncio.run(exercise())

    def test_shared_stream_broker_reuses_listener_and_replays_latest_event(
        self,
    ) -> None:
        async def exercise() -> None:
            broker = SharedAsyncStreamBroker[str, int](reconnect_delay_seconds=0)
            listener_started = asyncio.Event()
            listener_cancelled = asyncio.Event()
            listener_calls = 0
            first_events: list[int] = []
            second_events: list[int] = []

            async def listener(publish: Callable[[int], None]) -> None:
                nonlocal listener_calls
                listener_calls += 1
                publish(7)
                listener_started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    listener_cancelled.set()

            unsubscribe_first = broker.subscribe(
                key="node",
                callback=first_events.append,
                listener_factory=listener,
            )
            await asyncio.wait_for(listener_started.wait(), timeout=0.2)
            unsubscribe_second = broker.subscribe(
                key="node",
                callback=second_events.append,
                listener_factory=listener,
                on_replay=second_events.append,
            )

            self.assertEqual(listener_calls, 1)
            self.assertEqual(first_events, [7])
            self.assertEqual(second_events, [7])
            self.assertEqual(broker.subscriber_count("node"), 2)

            unsubscribe_first()
            self.assertEqual(broker.subscriber_count("node"), 1)
            unsubscribe_second()
            await asyncio.wait_for(listener_cancelled.wait(), timeout=0.2)
            self.assertEqual(broker.subscriber_count("node"), 0)
            await broker.close()

        asyncio.run(exercise())

    def test_console_subscribers_receive_existing_output_without_waiting_for_new_lines(self) -> None:
        async def exercise() -> None:
            service = ModWebService()
            node = ModWebNodeLink(
                node_name="erin", label="Erin", url="/mod-web/nodes/erin/system",
                api_base_url="https://erin.example.test/api/node", api_url="/api/node/erin", is_current=False,
            )
            user = ModWebUser(discord_id=42, username="tester", global_name=None, avatar_hash=None)
            snapshot = NodeConsoleStdoutSnapshot(
                app_name="sevendays_udl", app_friendly="Undead Legacy", node="erin",
                lines=("Startup failed",), truncated=False, running=False,
            )
            published = asyncio.Event()
            update = ModWebConsoleStdoutUpdate(ConsoleConnection.DISCONNECTED, snapshot)
            first: list[ModWebConsoleStdoutUpdate] = []
            second: list[ModWebConsoleStdoutUpdate] = []

            async def listen(*, on_update: Callable[[ModWebConsoleStdoutUpdate], None], **_: object) -> None:
                on_update(update)
                published.set()
                await asyncio.Event().wait()

            with patch.object(service, "_remote_console_stdout_stream_listener", new=listen):
                unsubscribe_first = service._create_remote_console_stdout_subscription(
                    node=node, app_name=snapshot.app_name, max_lines=200, user=user, on_update=first.append,
                )
                try:
                    await asyncio.wait_for(published.wait(), timeout=1)
                    unsubscribe_second = service._create_remote_console_stdout_subscription(
                        node=node, app_name=snapshot.app_name, max_lines=200, user=user, on_update=second.append,
                    )
                    try:
                        self.assertEqual(first, [update])
                        self.assertEqual(second, [update])
                    finally:
                        unsubscribe_second()
                finally:
                    unsubscribe_first()
                    await service._console_stdout_broker.close()

        asyncio.run(exercise())

    def test_console_polling_reports_disconnect_and_recovery_without_new_output(self) -> None:
        async def exercise() -> None:
            snapshot = NodeConsoleStdoutSnapshot(
                app_name="minecraft_alpha", app_friendly="Minecraft Alpha", node="yuki",
                lines=("Server ready",), truncated=False, running=True,
            )
            updates: list[ModWebConsoleStdoutUpdate] = []
            read_snapshot = AsyncMock(side_effect=[
                snapshot, OSError("Connection lost"), OSError("Still offline"), snapshot, asyncio.CancelledError(),
            ])
            with patch("web_dash.streams.log.warning") as warning, self.assertRaises(asyncio.CancelledError):
                await ModWebService._console_stdout_polling_listener(
                    read_snapshot=read_snapshot, on_update=updates.append, interval_seconds=0,
                    node_name=snapshot.node, app_name=snapshot.app_name,
                )
            self.assertEqual([update.connection for update in updates], [
                ConsoleConnection.LIVE,
                ConsoleConnection.DISCONNECTED,
                ConsoleConnection.LIVE,
            ])
            self.assertTrue(all(update.snapshot == snapshot for update in updates))
            warning.assert_called_once()

        asyncio.run(exercise())

    def test_console_websocket_reports_connection_lifecycle_and_retains_output(self) -> None:
        async def exercise(*, initial_failure: bool) -> None:
            service = ModWebService()
            node = ModWebNodeLink(
                node_name="erin", label="Erin", url="/mod-web/nodes/erin/system",
                api_base_url="https://erin.example.test/api/node", api_url="/api/node/erin", is_current=False,
            )
            user = ModWebUser(discord_id=42, username="tester", global_name=None, avatar_hash=None)
            snapshot = NodeConsoleStdoutSnapshot(
                app_name="minecraft_alpha", app_friendly="Minecraft Alpha", node="erin",
                lines=("Server ready",), truncated=False, running=True,
            )
            websocket = MagicMock()

            async def messages() -> AsyncIterator[SimpleNamespace]:
                if initial_failure:
                    self.assertIsNot(updates[-1].connection, ConsoleConnection.LIVE)
                yield SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps(snapshot.to_mapping()))
                yield SimpleNamespace(type=aiohttp.WSMsgType.CLOSE)

            websocket.__aiter__.side_effect = messages
            connected = MagicMock()
            connected.__aenter__.return_value = websocket
            disconnected = MagicMock()
            disconnected.__aenter__.side_effect = OSError("Node offline")
            cancelled = MagicMock()
            cancelled.__aenter__.side_effect = asyncio.CancelledError()
            session = MagicMock()
            session.ws_connect.side_effect = [connected, disconnected, cancelled]
            updates: list[ModWebConsoleStdoutUpdate] = []
            with (
                patch.object(service, "_remote_console_stdout_async", new=AsyncMock(
                    side_effect=OSError("Initial fetch failed") if initial_failure else None, return_value=snapshot,
                )),
                patch.object(service, "_remote_http_client", new=AsyncMock(return_value=session)),
                patch.object(service, "_remote_token", return_value="test-token"),
                patch("web_dash.streams._REMOTE_CHAT_STREAM_RECONNECT_DELAY_SECONDS", 0),
                self.assertRaises(asyncio.CancelledError),
            ):
                await service._remote_console_stdout_stream_listener(
                    node=node, app_name=snapshot.app_name, max_lines=200, user=user, on_update=updates.append,
                )
            self.assertEqual([update.connection for update in updates], [
                ConsoleConnection.CONNECTING,
                ConsoleConnection.DISCONNECTED if initial_failure else ConsoleConnection.LIVE,
                ConsoleConnection.LIVE,
                ConsoleConnection.RECONNECTING,
                ConsoleConnection.DISCONNECTED,
            ])
            self.assertIsNone(updates[0].snapshot)
            self.assertTrue(all(update.snapshot == snapshot for update in updates[2:]))
            self.assertEqual(updates[1].snapshot, None if initial_failure else snapshot)

        for initial_failure in (False, True):
            with self.subTest(initial_failure=initial_failure):
                asyncio.run(exercise(initial_failure=initial_failure))

    def test_custom_node_names_preserve_portal_and_discord_identity(self) -> None:
        portal_snapshot = config.BotMetadataSnapshot(
            profile=config.BotMetadataProfile(
                id="900",
                label="Portal",
                bot_profile=config.BotProfileName.PORTAL,
            ),
            features=config.BotMetadataFeatures(
                mod_web=config.BotMetadataModWeb(
                    node_name="helios",
                    public_base_url="https://portal.example",
                    node_api_base_url="https://portal.example/api/node",
                )
            ),
        )
        yuki_snapshot = config.BotMetadataSnapshot(
            profile=config.BotMetadataProfile(
                id="901",
                label="Yuki",
                bot_profile=config.BotProfileName.YUKI,
            ),
            features=config.BotMetadataFeatures(
                mod_web=config.BotMetadataModWeb(
                    node_name="wakusei",
                    public_base_url="https://yuki.example",
                    node_api_base_url="https://yuki.example/api/node",
                )
            ),
        )
        service = ModWebService()
        portal_node = ModWebNodeLink(
            node_name="helios",
            label="Portal",
            url="/mod-web/nodes/helios",
            api_base_url="https://portal.example/api/node",
            api_url="/api/node-proxy/helios/apps",
            is_current=False,
        )
        yuki_node = ModWebNodeLink(
            node_name="wakusei",
            label="Yuki",
            url="/mod-web/nodes/wakusei",
            api_base_url="https://yuki.example/api/node",
            api_url="/api/node-proxy/wakusei/apps",
            is_current=False,
        )

        with patch.object(
            service,
            "_known_bot_snapshots",
            return_value=(portal_snapshot, yuki_snapshot),
        ):
            self.assertTrue(service._node_is_portal(portal_node))
            self.assertFalse(service._node_is_portal(yuki_node))

    def test_local_node_role_color_hex_uses_cached_top_role_color(self) -> None:
        service: ModWebService = ModWebService()
        service._manager = _manager_stub(bot=_FakeRoleBot(_FakeRoleMember(0x7C3AED)))

        self.assertEqual(service._node_role_color_hex(node_name=config.MOD_WEB_SERVER.node_name), "#7c3aed")

    def test_local_node_role_color_hex_skips_uncoloured_top_role(self) -> None:
        service: ModWebService = ModWebService()
        service._manager = _manager_stub(
            bot=_FakeRoleBot(
                _FakeRoleMember(
                    0,
                    roles=(
                        _FakeRole(color=0, position=20),
                        _FakeRole(color=0x22C55E, position=10),
                    ),
                )
            )
        )

        self.assertEqual(service._node_role_color_hex(node_name=config.MOD_WEB_SERVER.node_name), "#22c55e")

    def test_local_node_role_color_hex_falls_back_to_app_bot(self) -> None:
        service: ModWebService = ModWebService()
        service._manager = _manager_stub(
            bot=None,
            apps={"factorio": SimpleNamespace(bot=_FakeRoleBot(_FakeRoleMember(0xDC6B0F)))},
        )

        self.assertEqual(service._node_role_color_hex(node_name=config.MOD_WEB_SERVER.node_name), "#dc6b0f")

    def test_node_role_color_hex_uses_represented_remote_node_bot_member(self) -> None:
        service: ModWebService = ModWebService()
        service._manager = _manager_stub(
            bot=_FakeRoleBot(
                None,
                members_by_user_id={1350601198637551659: _FakeRoleMember(0xDC2626)},
            ),
            apps={},
        )
        remote_snapshot: BotMetadataSnapshot = config.BotMetadataSnapshot(
            profile=config.BotMetadataProfile(
                id="1350601198637551659",
                label="Erin",
                bot_profile=config.BotProfileName.ERIN,
            ),
            features=config.BotMetadataFeatures(
                mod_web=config.BotMetadataModWeb(
                    node_name="erin",
                    public_base_url="http://erin.example:3180",
                    node_api_base_url="http://erin.example:3180/api/node",
                )
            ),
        )

        with patch.object(ModWebService, "_known_bot_snapshots", return_value=(remote_snapshot,)):
            self.assertEqual(service._node_role_color_hex(node_name="erin"), "#dc2626")

    def test_node_role_color_hex_falls_back_to_snapshot_presentation(self) -> None:
        service: ModWebService = ModWebService()
        service._manager = _manager_stub(bot=None, apps={})
        remote_snapshot: BotMetadataSnapshot = config.BotMetadataSnapshot(
            profile=config.BotMetadataProfile(
                id="1350601198637551659",
                label="Erin",
                bot_profile=config.BotProfileName.ERIN,
            ),
            features=config.BotMetadataFeatures(
                mod_web=config.BotMetadataModWeb(
                    node_name="erin",
                    public_base_url="http://erin.example:3180",
                    node_api_base_url="http://erin.example:3180/api/node",
                ),
                presentation=config.BotMetadataPresentation(
                    avatar_uri="https://cdn.example.com/erin.png",
                    accent_color_hex="#dc2626",
                ),
            ),
        )

        with patch.object(ModWebService, "_known_bot_snapshots", return_value=(remote_snapshot,)):
            self.assertEqual(service._node_role_color_hex(node_name="erin"), "#dc2626")

    def test_dashboard_sizes_discord_node_avatars_only(self) -> None:
        cdn = "https://cdn.discordapp.com"
        for path in ("avatars/42/abc.png", "guilds/1/users/42/avatars/abc.gif"):
            self.assertEqual(
                avatars._node_avatar_uri(f"{cdn}/{path}?size=4096&quality=lossless"),
                f"{cdn}/{path}?size=128&quality=lossless",
            )
        for uri in (f"{cdn}/embed/avatars/1.png", "https://example.org/avatars/icon.png?size=24"):
            self.assertEqual(avatars._node_avatar_uri(uri), uri)

    def test_node_bot_avatar_uri_falls_back_to_snapshot_presentation(self) -> None:
        service: ModWebService = ModWebService()
        service._manager = _manager_stub(bot=None, apps={})
        remote_snapshot: BotMetadataSnapshot = config.BotMetadataSnapshot(
            profile=config.BotMetadataProfile(
                id="1350601198637551659",
                label="Erin",
                bot_profile=config.BotProfileName.ERIN,
            ),
            features=config.BotMetadataFeatures(
                mod_web=config.BotMetadataModWeb(
                    node_name="erin",
                    public_base_url="http://erin.example:3180",
                    node_api_base_url="http://erin.example:3180/api/node",
                ),
                presentation=config.BotMetadataPresentation(
                    avatar_uri="https://cdn.example.com/erin.png",
                    accent_color_hex="#dc2626",
                ),
            ),
        )

        with patch.object(ModWebService, "_known_bot_snapshots", return_value=(remote_snapshot,)):
            self.assertEqual(
                service._node_bot_avatar_uri(node_name="erin"),
                "https://cdn.example.com/erin.png",
            )

    def test_probe_node_status_requires_ping_success_status(self) -> None:
        node: ModWebNodeLink = ModWebNodeLink(
            node_name="erin",
            label="Erin",
            url="/mod-web/nodes/erin",
            api_base_url="https://erin.example/api/node",
            api_url="/api/node-proxy/erin/apps",
            is_current=False,
        )

        class ResponseContext:
            async def __aenter__(self) -> SimpleNamespace:
                return SimpleNamespace(status=401)

            async def __aexit__(self, *_args: object) -> None:
                return None

        session = Mock()
        session.get.return_value = ResponseContext()
        with patch.object(ModWebService, "_remote_http_client", new=AsyncMock(return_value=session)):
            status = asyncio.run(ModWebService()._probe_node_status_async(node))

        self.assertEqual(
            status,
            ModWebNodeStatus(node=node, alive=False, detail="Unexpected HTTP 401"),
        )

    def test_probe_node_status_reads_discord_service_state(self) -> None:
        node = ModWebNodeLink(
            node_name="erin",
            label="Erin",
            url="/mod-web/nodes/erin",
            api_base_url="https://erin.example/api/node",
            api_url="/api/node-proxy/erin/apps",
            is_current=False,
        )

        class ResponseContext:
            async def __aenter__(self) -> SimpleNamespace:
                return SimpleNamespace(
                    status=204,
                    headers={"X-Yukibot-Discord-Service-State": "degraded"},
                )

            async def __aexit__(self, *_args: object) -> None:
                return None

        session = Mock()
        session.get.return_value = ResponseContext()
        with patch.object(ModWebService, "_remote_http_client", new=AsyncMock(return_value=session)):
            status = asyncio.run(ModWebService()._probe_node_status_async(node))

        self.assertTrue(status.alive)
        self.assertEqual(status.discord_service_state, DiscordServiceState.DEGRADED)

    def test_probe_node_status_uses_presence_timeout(self) -> None:
        node: ModWebNodeLink = ModWebNodeLink(
            node_name="erin",
            label="Erin",
            url="/mod-web/nodes/erin",
            api_base_url="https://erin.example/api/node",
            api_url="/api/node-proxy/erin/apps",
            is_current=False,
        )

        class ResponseContext:
            async def __aenter__(self) -> SimpleNamespace:
                return SimpleNamespace(status=200)

            async def __aexit__(self, *_args: object) -> None:
                return None

        session = Mock()
        session.get.return_value = ResponseContext()
        with patch.object(ModWebService, "_remote_http_client", new=AsyncMock(return_value=session)):
            asyncio.run(ModWebService()._probe_node_status_async(node))

        session.get.assert_called_once()
        call_kwargs = session.get.call_args.kwargs
        self.assertEqual(session.get.call_args.args, ("https://erin.example/api/node/ping",))
        self.assertEqual(call_kwargs["timeout"].total, 6.0)
        self.assertEqual(call_kwargs["timeout"].connect, 2.0)
        self.assertEqual(call_kwargs["timeout"].sock_read, 4.0)

    def test_probe_node_status_marks_request_failure_down(self) -> None:
        node: ModWebNodeLink = ModWebNodeLink(
            node_name="erin",
            label="Erin",
            url="/mod-web/nodes/erin",
            api_base_url="https://erin.example/api/node",
            api_url="/api/node-proxy/erin/apps",
            is_current=False,
        )

        session = Mock()
        session.get.side_effect = aiohttp.ClientConnectionError("timeout")
        with patch.object(ModWebService, "_remote_http_client", new=AsyncMock(return_value=session)):
            status = asyncio.run(ModWebService()._probe_node_status_async(node))

        self.assertFalse(status.alive)
        self.assertEqual(status.node, node)
        self.assertEqual(status.detail, "timeout")

    def test_friendly_remote_node_error_text_hides_connection_details(self) -> None:
        try:
            raise RuntimeError("Remote node request failed: url=https://erin.example/api/node/apps") from (
                requests.ConnectionError("Connection refused")
            )
        except RuntimeError as xcp:
            message = ModWebService._friendly_remote_node_error_text(xcp)

        self.assertEqual(
            message,
            "This node is unreachable right now. It may be offline or still waking up.",
        )

    def test_friendly_remote_node_error_text_hides_timeout_details(self) -> None:
        try:
            raise RuntimeError("Remote node request failed: url=https://erin.example/api/node/apps") from (
                requests.Timeout("Read timed out")
            )
        except RuntimeError as xcp:
            message = ModWebService._friendly_remote_node_error_text(xcp)

        self.assertEqual(
            message,
            "This node is taking too long to respond. It may be offline or still waking up.",
        )

    def test_remote_node_system_action_sends_auto_restart_option(self) -> None:
        node = ModWebNodeLink(
            node_name="erin",
            label="Erin",
            url="/mod-web/nodes/erin",
            api_base_url="https://erin.example/api/node",
            api_url="/api/node-proxy/erin/apps",
            is_current=False,
        )
        user = ModWebUser(discord_id=42, username="tester", global_name=None, avatar_hash=None)
        payload = {
            "node": "erin",
            "action": NodeSystemAction.REBOOT_HOST.value,
            "message": "Scheduled host reboot for erin.",
        }

        with patch.object(
            ModWebService,
            "_remote_json_async",
            new=AsyncMock(return_value=payload),
        ) as remote_json:
            result = asyncio.run(
                ModWebService()._remote_node_system_action_async(
                    node,
                    NodeSystemAction.REBOOT_HOST,
                    False,
                    True,
                    user,
                )
            )

        self.assertEqual(result.action, NodeSystemAction.REBOOT_HOST)
        remote_json.assert_awaited_once_with(
            node=node,
            app_name=None,
            path="/system/actions",
            scopes=(NodeApiScope.NODE_OPERATE,),
            user=user,
            method="POST",
            json_payload={
                "action": NodeSystemAction.REBOOT_HOST.value,
                "auto_restart_running_apps": False,
                "silent": True,
            },
        )

    def test_remote_app_mutation_sends_rcon_online_player_gate(self) -> None:
        node = ModWebNodeLink(
            node_name="erin",
            label="Erin",
            url="/mod-web/nodes/erin",
            api_base_url="https://erin.example/api/node",
            api_url="/api/node-proxy/erin/apps",
            is_current=False,
        )
        user = ModWebUser(discord_id=42, username="tester", global_name=None, avatar_hash=None)
        payload = {
            "app_name": "factorio_alpha",
            "app_friendly": "Factorio Alpha",
            "node": "erin",
            "action": NodeAppMutationAction.UPDATE_DETAILS.value,
            "message": "Updated details for Factorio Alpha.",
            "app_stats": None,
        }

        with patch.object(
            ModWebService,
            "_remote_json_async",
            new=AsyncMock(return_value=payload),
        ) as remote_json:
            result = asyncio.run(
                ModWebService()._remote_app_mutation_async(
                    node,
                    "factorio_alpha",
                    NodeAppDetailsRequest(
                        rcon_requires_online_players=False,
                        friendly_name="Factorio Alpha",
                        lifecycle_notice_started=True,
                        lifecycle_notice_stopped=True,
                        lifecycle_notice_crashed=True,
                        running_cpu_points=0,
                        running_ram_points=0,
                    ),
                    user,
                )
            )

        self.assertEqual(result.action, NodeAppMutationAction.UPDATE_DETAILS)
        remote_json.assert_awaited_once_with(
            node=node,
            app_name="factorio_alpha",
            path="/apps/factorio_alpha/mutate",
            scopes=(NodeApiScope.APP_MANAGE,),
            user=user,
            method="POST",
            json_payload={
                "action": "update_details",
                "friendly_name": "Factorio Alpha",
                "lifecycle_notice_started": True,
                "lifecycle_notice_stopped": True,
                "lifecycle_notice_crashed": True,
                "rcon_requires_online_players": False,
                "running_cpu_points": 0,
                "running_ram_points": 0,
            },
            timeout=15.0,
        )

    def test_remote_app_mutation_sends_steam_game_server_login_token(self) -> None:
        node = ModWebNodeLink(
            node_name="erin",
            label="Erin",
            url="/mod-web/nodes/erin",
            api_base_url="https://erin.example/api/node",
            api_url="/api/node-proxy/erin/apps",
            is_current=False,
        )
        user = ModWebUser(discord_id=42, username="tester", global_name=None, avatar_hash=None)
        payload = {
            "app_name": "factorio_alpha",
            "app_friendly": "Factorio Alpha",
            "node": "erin",
            "action": NodeAppMutationAction.SET_STEAM_GAME_SERVER_LOGIN_TOKEN.value,
            "message": "Updated Steam game server login token for Factorio Alpha.",
            "app_stats": None,
        }

        with patch.object(
            ModWebService,
            "_remote_json_async",
            new=AsyncMock(return_value=payload),
        ) as remote_json:
            result = asyncio.run(
                ModWebService()._remote_app_mutation_async(
                    node,
                    "factorio_alpha",
                    NodeAppTokenRequest(steam_game_server_login_token="token-value"),
                    user,
                )
            )

        self.assertEqual(result.action, NodeAppMutationAction.SET_STEAM_GAME_SERVER_LOGIN_TOKEN)
        remote_json.assert_awaited_once_with(
            node=node,
            app_name="factorio_alpha",
            path="/apps/factorio_alpha/mutate",
            scopes=(NodeApiScope.APP_MANAGE,),
            user=user,
            method="POST",
            json_payload={
                "action": NodeAppMutationAction.SET_STEAM_GAME_SERVER_LOGIN_TOKEN.value,
                "steam_game_server_login_token": "token-value",
            },
            timeout=15.0,
        )

    def test_node_system_path_quotes_node_name(self) -> None:
        self.assertEqual(mod_web_node_system_path("node alpha"), "/mod-web/nodes/node%20alpha/system")

    def test_node_system_scopes_deduplicate_installed_app_scopes(self) -> None:
        entries = (
            NodeAppEntry(
                name="factorio_lab",
                friendly="Factorio Lab",
                node="erin",
                running=True,
                enabled=True,
                supports_mods=True,
                supports_configs=True,
            ),
            NodeAppEntry(
                name="minecraft_alpha",
                friendly="Minecraft Alpha",
                node="erin",
                running=False,
                enabled=False,
                supports_mods=True,
                supports_configs=True,
            ),
            NodeAppEntry(
                name="minecraft_beta",
                friendly="Minecraft Beta",
                node="erin",
                running=True,
                enabled=True,
                supports_mods=True,
                supports_configs=True,
            ),
            NodeAppEntry(
                name="custom_worker",
                friendly="Custom Worker",
                node="erin",
                running=False,
                enabled=True,
                supports_mods=False,
                supports_configs=False,
                scope="custom_scope",
            ),
        )

        self.assertEqual(scope_states(entries), {"Minecraft": True, "Factorio": True, "Custom Scope": False})

    def test_machine_log_entries_only_include_structured_machine_sessions(self) -> None:
        entries = (
            NodeSystemLogEntry(
                relative_path="_machine/System.jsonl",
                size_bytes=120,
                modified_at_epoch_seconds=100,
            ),
            NodeSystemLogEntry(
                relative_path="_machine/System.1.jsonl",
                size_bytes=90,
                modified_at_epoch_seconds=90,
            ),
            NodeSystemLogEntry(
                relative_path="_machine/Audit.2.jsonl",
                size_bytes=60,
                modified_at_epoch_seconds=80,
            ),
            NodeSystemLogEntry(
                relative_path="_user/System.log",
                size_bytes=80,
                modified_at_epoch_seconds=70,
            ),
            NodeSystemLogEntry(
                relative_path="minecraft/server.log",
                size_bytes=40,
                modified_at_epoch_seconds=60,
            ),
        )

        machine_logs = project_machine_logs(entries)

        self.assertEqual(
            [(item.category, item.session, item.path) for item in machine_logs],
            [
                ("Audit", 2, "_machine/Audit.2.jsonl"),
                ("System", 0, "_machine/System.jsonl"),
                ("System", 1, "_machine/System.1.jsonl"),
            ],
        )
        self.assertEqual(machine_logs[1].category, "System")

    def test_deployment_link_identifies_the_current_node_release(self) -> None:
        summary = NodeSystemSummary(
            cpu_percent=None,
            ram_percent=None,
            ram_used_bytes=None,
            ram_total_bytes=None,
            storage_percent=None,
            storage_free_bytes=None,
            storage_total_bytes=None,
            deployment_version="v2026.08.01.1",
            deployment_revision="abcdef1234567890",
            deployed_at_epoch_seconds=1_785_558_600,
        )
        self.assertEqual(
            deployment_commit_url(summary),
            "https://github.com/APasz/Yukibot/commit/abcdef1234567890",
        )

    def test_node_system_deployment_commit_url_omits_missing_build(self) -> None:
        summary = NodeSystemSummary(
            cpu_percent=None,
            ram_percent=None,
            ram_used_bytes=None,
            ram_total_bytes=None,
            storage_percent=None,
            storage_free_bytes=None,
            storage_total_bytes=None,
            deployment_version="indev",
        )

        self.assertIsNone(deployment_commit_url(summary))

    def test_restart_anchor_uses_named_timezones(self) -> None:
        timestamp = restart_anchor_timestamp(
            Day.WEDNESDAY,
            "12:30",
            "UTC",
            now_timestamp=1_782_820_800,
        )

        self.assertEqual(timestamp, 1_782_909_000)

    def test_restart_anchor_rejects_nonexistent_dst_time(self) -> None:
        with self.assertRaisesRegex(ValueError, "does not exist"):
            restart_anchor_timestamp(
                Day.SUNDAY,
                "02:30",
                "Australia/Melbourne",
                now_timestamp=1_790_776_800,
            )

    def test_restart_anchor_uses_next_week_when_day_time_has_passed(self) -> None:
        timestamp = restart_anchor_timestamp(
            Day.WEDNESDAY,
            "11:30",
            "UTC",
            now_timestamp=1_782_909_000,
        )

        self.assertEqual(timestamp, 1_783_510_200)

    def test_build_node_disk_preferences_preserves_unknown_labels_and_supports_secondary_disk(
        self,
    ) -> None:
        initial_settings = NodeDiskManagementState(
            node="erin",
            disks=(
                NodeDiskEntry(
                    mountpoint="/mnt/data",
                    display_name="Data",
                    is_activity=True,
                    is_primary=True,
                    is_secondary=False,
                    is_bot_disk=True,
                ),
                NodeDiskEntry(
                    mountpoint="/mnt/backups",
                    display_name="Backups",
                    is_activity=True,
                    is_primary=False,
                    is_secondary=True,
                    is_bot_disk=False,
                ),
            ),
            preferences=config.PersistedDiskPreferences(
                activity_mounts=["/mnt/data", "/mnt/offline", "/mnt/backups"],
                labels={"/mnt/data": "Fast", "/mnt/offline": "Offline"},
                secondary_mount="/mnt/backups",
            ),
        )

        preferences = build_node_disk_preferences(
            initial_settings=initial_settings,
            selected_activity_mounts=("/mnt/backups",),
            primary_mount="/mnt/backups",
            secondary_mount=None,
            label_values={"/mnt/data": "", "/mnt/backups": "Archive"},
        )

        self.assertEqual(preferences.activity_mounts, ["/mnt/offline", "/mnt/backups"])
        self.assertEqual(preferences.primary_mount, "/mnt/backups")
        self.assertIsNone(preferences.secondary_mount)
        self.assertEqual(
            preferences.labels,
            {"/mnt/offline": "Offline", "/mnt/backups": "Archive"},
        )

        automatic = replace(initial_settings, preferences=config.PersistedDiskPreferences())
        for selected, expected in (
            (("/mnt/data", "/mnt/backups"), None),
            (("/mnt/backups",), ["/mnt/backups"]),
            ((), []),
        ):
            with self.subTest(selected=selected):
                preferences = build_node_disk_preferences(
                    initial_settings=automatic,
                    selected_activity_mounts=selected,
                    primary_mount=None,
                    secondary_mount=None,
                    label_values={"/mnt/data": "", "/mnt/backups": ""},
                )
                self.assertEqual(preferences.activity_mounts, expected)

    def test_build_app_installer_settings_uses_global_enable_toggle(self) -> None:
        all_apps = NodeAppInstallerSettingsState(
            node="erin",
            settings=config.AppInstallerSettings(),
            available_apps=(
                NodeAppInstallScopeOption(scope="satisfactory", label="Satisfactory"),
                NodeAppInstallScopeOption(scope="sevendays", label="7 Days to Die"),
            ),
        )
        selected_apps = NodeAppInstallerSettingsState(
            node="erin",
            settings=config.AppInstallerSettings(allowed_scopes=("satisfactory",)),
            available_apps=all_apps.available_apps,
        )

        self.assertEqual(
            build_app_installer_settings(
                initial_settings=all_apps,
                app_installs_enabled=True,
                selected_scopes=("satisfactory", "sevendays"),
            ),
            config.AppInstallerSettings(),
        )
        self.assertEqual(
            build_app_installer_settings(
                initial_settings=selected_apps,
                app_installs_enabled=False,
                selected_scopes=("satisfactory",),
            ),
            config.AppInstallerSettings(allowed_scopes=()),
        )
        self.assertEqual(
            build_app_installer_settings(
                initial_settings=selected_apps,
                app_installs_enabled=True,
                selected_scopes=("sevendays",),
            ),
            config.AppInstallerSettings(allowed_scopes=("sevendays",)),
        )
        with self.assertRaisesRegex(ValueError, "at least one allowed app"):
            build_app_installer_settings(
                initial_settings=selected_apps,
                app_installs_enabled=True,
                selected_scopes=(),
            )

    def test_app_installer_preflight_replaces_write_only_values(self) -> None:
        secret = "write-only-token"
        request = NodeAppInstallRequest(
            scope="gmod",
            instance_key="alpha",
            friendly_name="GMod Alpha",
            subfolder="gmod-alpha",
            branch_id="public",
            inputs={AppInstallInput.GAME_SERVER_LOGIN_TOKEN: secret},
        )

        preflight_request = _preflight_install_request(request)

        self.assertEqual(
            preflight_request.inputs,
            {AppInstallInput.GAME_SERVER_LOGIN_TOKEN: "preflight-secret"},
        )
        self.assertNotIn(secret, str(preflight_request.model_dump(mode="json")))

    def test_app_installer_preflight_result_must_match_the_selected_target(self) -> None:
        result = NodeAppInstallPreflight(
            node="Erin",
            scope="ets",
            message="Server setup is ready to install.",
        )

        _validate_preflight_result(result=result, node_name="erin", scope="ETS")
        with self.assertRaisesRegex(ValueError, "different node"):
            _validate_preflight_result(result=result, node_name="yuki", scope="ets")
        with self.assertRaisesRegex(ValueError, "different app"):
            _validate_preflight_result(result=result, node_name="erin", scope="ats")

    def test_app_installer_error_redacts_secret_recipe_values(self) -> None:
        token = "gmod-secret-token"

        detail = _redact_install_error_detail(
            ValueError(f"Invalid Steam Game Server Login Token: {token}"),
            inputs={AppInstallInput.GAME_SERVER_LOGIN_TOKEN: f"  {token}  "},
        )

        self.assertNotIn(token, detail)
        self.assertIn("[REDACTED]", detail)

    def test_remote_node_connection_errors_are_transient(self) -> None:
        wrapped = RuntimeError("Remote node request failed")
        wrapped.__cause__ = aiohttp.ClientConnectionError("node restarting")

        self.assertTrue(ModWebService._remote_node_error_is_transient(wrapped))
        self.assertEqual(
            ModWebService._friendly_remote_node_error_text(wrapped),
            "This node is unreachable right now. It may be offline or still waking up.",
        )
        self.assertFalse(ModWebService._remote_node_error_is_transient(ValueError("invalid payload")))

    def test_format_uptime_seconds_compacts_duration(self) -> None:
        self.assertEqual(_format_uptime_seconds(59), "<1m")
        self.assertEqual(_format_uptime_seconds(3661), "1h 1m")
        self.assertEqual(_format_uptime_seconds(90061), "1d 1h 1m")

    def test_details_steam_update_preset_resolves_scope_default(self) -> None:
        preset = steam_update_preset_for_scope("sevendays")

        self.assertIsNotNone(preset)
        assert preset is not None
        self.assertEqual(preset.app_id, 294420)
        self.assertEqual(preset.default_selected_branch, "public")

    def test_user_level_helpers_reflect_acl_level(self) -> None:
        with TemporaryDirectory[str]() as tmp:
            pointer: Path = Path(tmp) / "users.json"
            pointer.write_text('{"sudo": [42]}')
            service: ModWebService = ModWebService()
            service.set_acl(Access_Control(pointer))

        user: ModWebUser = ModWebUser(discord_id=42, username="tester", global_name=None, avatar_hash=None)

        self.assertEqual(service._user_level(user), Power_Level.sudo)
        self.assertEqual(service._user_level_label(user), "Sudo")
        self.assertEqual(service._user_level_tone(user), "red")

    def test_user_avatar_uri_prefers_discord_profile_avatar(self) -> None:
        user = ModWebUser(discord_id=42, username="tester", global_name="Tester", avatar_hash="abc123")

        avatar_uri = ModWebService()._user_avatar_uri(user)

        self.assertEqual(avatar_uri, "https://cdn.discordapp.com/avatars/42/abc123.png?size=128")

    def test_user_avatar_uri_falls_back_to_power_level_icon(self) -> None:
        avatars._user_avatar_icon_data_uri.cache_clear()
        self.addCleanup(avatars._user_avatar_icon_data_uri.cache_clear)
        with TemporaryDirectory[str]() as tmp:
            pointer = Path(tmp) / "users.json"
            pointer.write_text('{"sudo": [42]}')
            service = ModWebService()
            service.set_acl(Access_Control(pointer))
            icon = Path(tmp) / "sudo.png"
            Image.new("RGBA", (32, 32), "purple").save(icon)
            original = icon.read_bytes()
            user = ModWebUser(discord_id=42, username="tester", global_name="Tester", avatar_hash=None)
            with patch.dict(avatars._USER_AVATAR_ICON_PATH_BY_LEVEL, {Power_Level.sudo: icon}):
                avatar_uri = service._user_avatar_uri(user)

        self.assertEqual(avatar_uri, "data:image/png;base64," + base64.b64encode(original).decode("ascii"))

    def test_large_node_avatar_is_downsized_once_without_changing_the_source(self) -> None:
        avatars._user_avatar_icon_data_uri.cache_clear()
        self.addCleanup(avatars._user_avatar_icon_data_uri.cache_clear)
        with TemporaryDirectory[str]() as tmp:
            icon = Path(tmp) / "user.png"
            Image.new("RGBA", (512, 256), (32, 64, 128, 128)).save(icon)
            original = icon.read_bytes()
            service = ModWebService()
            with (
                patch.dict(avatars._USER_AVATAR_ICON_PATH_BY_LEVEL, {Power_Level.user: icon}),
                patch.object(service, "_known_bot_snapshot_for_node", return_value=None),
            ):
                uri = service._node_bot_avatar_uri(node_name="erin", allow_local_icon=True)
                self.assertIs(uri, service._node_bot_avatar_uri(node_name="erin", allow_local_icon=True))
            self.assertEqual(icon.read_bytes(), original)
        self.assertTrue(uri.startswith("data:image/webp;base64,"))
        thumbnail = base64.b64decode(uri.split(",", 1)[1])
        self.assertLess(len(thumbnail), len(original))
        with Image.open(BytesIO(thumbnail)) as image:
            self.assertEqual(image.size, (128, 64))
            self.assertEqual(image.getchannel("A").getpixel((0, 0)), 128)

    def test_avatar_thumbnail_preserves_png_transparency_and_greyscale(self) -> None:
        for mode, colour, key in (("RGB", "green", (255, 0, 0)), ("I;16", 32768, 65535)):
            with self.subTest(mode=mode):
                image = Image.new(mode, (512, 512), colour)
                image.paste(key, (0, 0, 256, 512))
                data = BytesIO()
                image.save(data, "PNG", transparency=key)
                thumbnail = avatars._avatar_thumbnail(data.getvalue(), "PNG")
                assert thumbnail is not None
                with Image.open(BytesIO(thumbnail)) as result:
                    self.assertEqual(result.getchannel("A").getextrema(), (0, 255))
                    if mode == "I;16":
                        grey = result.getchannel("R").getpixel((100, 0))
                        assert isinstance(grey, int)
                        self.assertAlmostEqual(grey, 128, delta=2)

    def test_missing_local_icon_uses_public_versioned_bundled_svg(self) -> None:
        with TemporaryDirectory[str]() as tmp:
            pointer = Path(tmp) / "users.json"
            pointer.write_text('{"admin": [42]}')
            service = ModWebService()
            service.set_acl(Access_Control(pointer))

        user = ModWebUser(discord_id=42, username="tester", global_name="Tester", avatar_hash=None)

        with patch.object(avatars, "_user_avatar_icon_data_uri", return_value=None):
            uri = service._user_avatar_uri(user)

        self.assertEqual(uri, avatars.fallback_avatar_uri(Power_Level.admin))

    def test_page_unavailable_icon_markup_loads_svg_resource(self) -> None:
        svg_markup = ModWebService._page_unavailable_icon_markup()

        self.assertIn("<svg", svg_markup)
        self.assertIn('viewBox="0 0 80 80"', svg_markup)
        self.assertIn('data-part="missing-page"', svg_markup)

    def test_error_page_icon_markup_uses_chat_specific_icon(self) -> None:
        svg_markup = ModWebService()._error_page_icon_markup("Chat unavailable")

        self.assertIn("<svg", svg_markup)
        self.assertIn('viewBox="0 0 80 80"', svg_markup)
        self.assertIn('data-part="muted-chat"', svg_markup)

    def test_error_page_icon_markup_falls_back_to_generic_icon(self) -> None:
        svg_markup = ModWebService()._error_page_icon_markup("Unexpected error")

        self.assertIn("<svg", svg_markup)
        self.assertIn('viewBox="0 0 80 80"', svg_markup)
        self.assertEqual(svg_markup, ModWebService._generic_error_icon_markup())

    def test_node_links_include_current_and_known_mod_web_nodes(self) -> None:
        remote_snapshot: BotMetadataSnapshot = config.BotMetadataSnapshot(
            profile=config.BotMetadataProfile(
                id="123456789012345678",
                label="Erin",
                bot_profile=config.BotProfileName.ERIN,
            ),
            features=config.BotMetadataFeatures(
                mod_web=config.BotMetadataModWeb(
                    node_name="erin",
                    public_base_url="http://erin.example:3180",
                    node_api_base_url="http://erin.example:3180/api/node",
                )
            ),
        )
        bot_config: BotConfiguration = config.BotConfiguration(KnownBots={remote_snapshot.profile.id: remote_snapshot})
        server: ModWebServerConfig = replace(
            config.MOD_WEB_SERVER,
            node_name="yuki",
            public_base_url="http://yuki.example:3180",
            node_api_base_url="http://yuki.example:3180/api/node",
            token_secret=None,
        )

        with TemporaryDirectory[str]() as temp_dir:
            missing_cache: Path = Path(temp_dir) / "bots.json"
            with (
                patch.object(config, "MOD_WEB_SERVER", server),
                patch.object(config, "load_bot_configuration", return_value=bot_config),
                patch.object(authority_service, "authority_cache_path", return_value=missing_cache),
            ):
                links: tuple[ModWebNodeLink, ...] = ModWebService()._node_links()

        self.assertEqual([link.node_name for link in links], ["yuki", "erin"])
        self.assertEqual(links[0].label, "Yuki")
        self.assertTrue(links[0].is_current)
        self.assertEqual(links[0].url, "/mod-web/nodes/yuki/system")
        self.assertEqual(links[0].latency_probe_url, "http://yuki.example:3180/api/node/ping")
        self.assertEqual(links[1].url, "/mod-web/nodes/erin/system")
        self.assertEqual(links[1].api_base_url, "http://erin.example:3180/api/node")
        self.assertEqual(links[1].api_url, "/api/node-proxy/erin/apps")
        self.assertEqual(links[1].latency_probe_url, "http://erin.example:3180/api/node/ping")

    def test_reina_is_discovered_as_a_game_node_and_default_fallback(self) -> None:
        snapshot = config.BotMetadataSnapshot(
            profile=config.BotMetadataProfile(
                id="987654321098765432",
                label="Reina",
                bot_profile=config.BotProfileName.REINA,
            ),
            features=config.BotMetadataFeatures(
                mod_web=config.BotMetadataModWeb(
                    node_name="reina",
                    public_base_url="https://reina.example",
                    node_api_base_url="https://reina.example/api/node",
                )
            ),
        )
        service = ModWebService()
        with (
            patch.object(config, "env_opt", return_value=None),
            patch.object(ModWebService, "_known_bot_snapshots", return_value=(snapshot,)),
        ):
            links = [link for link in service._node_links() if not link.is_current]
            self.assertEqual([link.node_name for link in links], ["reina"])
            self.assertEqual(links[0].api_url, "/api/node-proxy/reina/apps")
            self.assertFalse(service._node_is_portal(links[0]))
            self.assertEqual(service._portal_default_node_name(), "reina")

    def test_default_node_profile_preference_is_independent_of_registry_order(self) -> None:
        snapshots = tuple(
            config.BotMetadataSnapshot(
                profile=config.BotMetadataProfile(id=str(index), bot_profile=profile_name),
                features=config.BotMetadataFeatures(
                    mod_web=config.BotMetadataModWeb(
                        node_name=f"custom-{profile_name.value}",
                        public_base_url=f"https://{profile_name.value}.example",
                        node_api_base_url=f"https://{profile_name.value}.example/api/node",
                    )
                ),
            )
            for index, profile_name in enumerate(
                (config.BotProfileName.REINA, config.BotProfileName.ERIN, config.BotProfileName.YUKI),
                start=1,
            )
        )
        for count, expected in ((3, "custom-yuki"), (2, "custom-erin"), (1, "custom-reina")):
            with (
                self.subTest(expected=expected),
                patch.object(config, "env_opt", return_value=None),
                patch.object(ModWebService, "_known_bot_snapshots", return_value=snapshots[:count]),
            ):
                self.assertEqual(ModWebService._portal_default_node_name(), expected)

    def test_node_links_ignore_registry_nodes_without_dashboard_profiles(self) -> None:
        profiled_snapshot = config.BotMetadataSnapshot(
            profile=config.BotMetadataProfile(
                id="123456789012345678",
                label="Erin",
                bot_profile=config.BotProfileName.ERIN,
            ),
            features=config.BotMetadataFeatures(
                mod_web=config.BotMetadataModWeb(
                    node_name="erin",
                    public_base_url="http://erin.example:3180",
                    node_api_base_url="http://erin.example:3180/api/node",
                )
            ),
        )
        unprofiled_snapshot = config.BotMetadataSnapshot(
            profile=config.BotMetadataProfile(
                id="223456789012345678",
                label="Kousei",
                bot_profile=None,
            ),
            features=config.BotMetadataFeatures(
                mod_web=config.BotMetadataModWeb(
                    node_name="kousei",
                    public_base_url="http://kousei.example:3180",
                    node_api_base_url="http://kousei.example:3180/api/node",
                )
            ),
        )

        with patch.object(
            ModWebService,
            "_known_bot_snapshots",
            return_value=(profiled_snapshot, unprofiled_snapshot),
        ):
            links = ModWebService()._node_links()

        self.assertEqual([link.node_name for link in links if not link.is_current], ["erin"])

    def test_portal_default_node_name_ignores_unprofiled_registry_nodes(self) -> None:
        unprofiled_snapshot = config.BotMetadataSnapshot(
            profile=config.BotMetadataProfile(
                id="223456789012345678",
                label="Kousei",
                bot_profile=None,
            ),
            features=config.BotMetadataFeatures(
                mod_web=config.BotMetadataModWeb(
                    node_name="kousei",
                    public_base_url="http://kousei.example:3180",
                    node_api_base_url="http://kousei.example:3180/api/node",
                )
            ),
        )

        with (
            patch.object(config, "env_opt", return_value=None),
            patch.object(
                ModWebService,
                "_known_bot_snapshots",
                return_value=(unprofiled_snapshot,),
            ),
        ):
            self.assertIsNone(ModWebService()._portal_default_node_name())

    def test_portal_node_links_include_current_portal_node(self) -> None:
        yuki_snapshot = config.BotMetadataSnapshot(
            profile=config.BotMetadataProfile(
                id="764270771350142976",
                label="Yuki",
                bot_profile=config.BotProfileName.YUKI,
            ),
            features=config.BotMetadataFeatures(
                mod_web=config.BotMetadataModWeb(
                    node_name="yuki",
                    public_base_url="https://wakusei.apasz.com",
                    node_api_base_url="https://wakusei.apasz.com/api/node",
                )
            ),
        )
        erin_snapshot = config.BotMetadataSnapshot(
            profile=config.BotMetadataProfile(
                id="123456789012345678",
                label="Erin",
                bot_profile=config.BotProfileName.ERIN,
            ),
            features=config.BotMetadataFeatures(
                mod_web=config.BotMetadataModWeb(
                    node_name="erin",
                    public_base_url="https://erin.example",
                    node_api_base_url="https://erin.example/api/node",
                )
            ),
        )
        bot_config = config.BotConfiguration(
            KnownBots={
                yuki_snapshot.profile.id: yuki_snapshot,
                erin_snapshot.profile.id: erin_snapshot,
            }
        )
        portal_profile = config.BOT_PROFILES[config.BotProfileName.PORTAL]
        server = replace(config.MOD_WEB_SERVER, node_name="portal")

        with TemporaryDirectory[str]() as temp_dir:
            missing_cache = Path(temp_dir) / "bots.json"
            with (
                patch.object(config, "ACTIVE_BOT_PROFILE", portal_profile),
                patch.object(config, "MOD_WEB_SERVER", server),
                patch.object(config, "load_bot_configuration", return_value=bot_config),
                patch.object(authority_service, "authority_cache_path", return_value=missing_cache),
                patch.object(ModWebService, "_known_bot_snapshot_cache", None),
            ):
                links = ModWebService()._node_links()

        self.assertEqual([link.node_name for link in links], ["portal", "yuki", "erin"])
        self.assertTrue(links[0].is_current)

    def test_portal_node_links_include_portal(self) -> None:
        portal_snapshot = config.BotMetadataSnapshot(
            profile=config.BotMetadataProfile(
                id="987654321098765432",
                label="Portal",
                bot_profile=config.BotProfileName.PORTAL,
            ),
            features=config.BotMetadataFeatures(
                mod_web=config.BotMetadataModWeb(
                    node_name="portal",
                    public_base_url="https://portal.example",
                    node_api_base_url="https://portal.example/api/node",
                )
            ),
        )
        portal_profile = config.BOT_PROFILES[config.BotProfileName.PORTAL]
        server = replace(config.MOD_WEB_SERVER, node_name="portal")

        with (
            patch.object(config, "ACTIVE_BOT_PROFILE", portal_profile),
            patch.object(config, "MOD_WEB_SERVER", server),
            patch.object(ModWebService, "_known_bot_snapshots", return_value=(portal_snapshot,)),
        ):
            links = ModWebService()._node_links()

        self.assertEqual([link.node_name for link in links], ["portal"])
        self.assertEqual(links[0].label, "Portal")
        self.assertEqual(links[0].api_base_url, config.LOCAL_NODE_API_BASE_URL)
        self.assertEqual(links[0].latency_probe_url, f"{config.LOCAL_NODE_API_BASE_URL}/ping")

    def test_portal_node_links_prefer_dev_cluster_env_over_stale_snapshots(
        self,
    ) -> None:
        stale_yuki_snapshot = config.BotMetadataSnapshot(
            profile=config.BotMetadataProfile(
                id="764270771350142976",
                label="Yuki",
                bot_profile=config.BotProfileName.YUKI,
            ),
            features=config.BotMetadataFeatures(
                mod_web=config.BotMetadataModWeb(
                    node_name="yuki",
                    public_base_url="http://124.187.226.10",
                    node_api_base_url="http://124.187.226.10/api/node",
                )
            ),
        )
        stale_erin_snapshot = config.BotMetadataSnapshot(
            profile=config.BotMetadataProfile(
                id="123456789012345678",
                label="Erin",
                bot_profile=config.BotProfileName.ERIN,
            ),
            features=config.BotMetadataFeatures(
                mod_web=config.BotMetadataModWeb(
                    node_name="erin",
                    public_base_url="http://127.0.0.1:3181",
                    node_api_base_url="http://127.0.0.1:3181/api/node",
                )
            ),
        )
        bot_config = config.BotConfiguration(
            KnownBots={
                stale_yuki_snapshot.profile.id: stale_yuki_snapshot,
                stale_erin_snapshot.profile.id: stale_erin_snapshot,
            }
        )
        portal_profile = config.BOT_PROFILES[config.BotProfileName.PORTAL]
        server = replace(
            config.MOD_WEB_SERVER,
            node_name="portal",
            public_base_url="http://127.0.0.1:3180",
        )
        dev_cluster_payload = json.dumps(
            [
                {
                    "node_name": "yuki",
                    "label": "Yuki",
                    "node_api_public_base_url": "http://127.0.0.1:8082",
                },
                {
                    "node_name": "erin",
                    "label": "Erin",
                    "node_api_public_base_url": "http://127.0.0.1:8083",
                },
            ]
        )

        with TemporaryDirectory[str]() as temp_dir:
            missing_cache = Path(temp_dir) / "bots.json"
            with (
                patch.object(config, "ACTIVE_BOT_PROFILE", portal_profile),
                patch.object(config, "MOD_WEB_SERVER", server),
                patch.object(config, "load_bot_configuration", return_value=bot_config),
                patch.object(authority_service, "authority_cache_path", return_value=missing_cache),
                patch.object(config, "INDEV", True),
                patch.object(
                    config,
                    "env_opt",
                    side_effect=lambda name: dev_cluster_payload if name == "DEV_CLUSTER_NODE_LINKS_JSON" else None,
                ),
            ):
                links = ModWebService()._node_links()

        self.assertEqual([link.node_name for link in links], ["portal", "yuki", "erin"])
        self.assertEqual(links[1].api_base_url, "http://127.0.0.1:8082/api/node")
        self.assertEqual(links[2].api_base_url, "http://127.0.0.1:8083/api/node")
        self.assertEqual(links[1].latency_probe_url, "http://127.0.0.1:8082/api/node/ping")
        self.assertEqual(links[2].latency_probe_url, "http://127.0.0.1:8083/api/node/ping")

    def test_portal_default_node_name_prefers_dev_cluster_yuki_link(self) -> None:
        dev_cluster_payload = json.dumps(
            [
                {
                    "node_name": "erin",
                    "label": "Erin",
                    "node_api_public_base_url": "http://127.0.0.1:8083",
                },
                {
                    "node_name": "yuki",
                    "label": "Yuki",
                    "node_api_public_base_url": "http://127.0.0.1:8082",
                },
            ]
        )

        with (
            patch.object(config, "INDEV", True),
            patch.object(
                config,
                "env_opt",
                side_effect=lambda name: dev_cluster_payload if name == "DEV_CLUSTER_NODE_LINKS_JSON" else None,
            ),
        ):
            self.assertEqual(ModWebService()._portal_default_node_name(), "yuki")

    def test_mod_web_gzip_middleware_skips_binary_proxy_paths(self) -> None:
        self.assertTrue(
            _ModWebGZipMiddleware._should_skip_compression(
                "/api/workspace/yuki/sevendays_alpha/map/worlds/world/tiles/0/0_0.png"
            )
        )
        for prefix in ("/api/node/apps", "/api/node-proxy/yuki/apps", "/api/workspace/yuki"):
            app = f"{prefix}/minecraft_alpha"
            for suffix in ("mods/download", "mods/archive", "saves/download", "configs/download", "logs/archive"):
                self.assertTrue(_ModWebGZipMiddleware._should_skip_compression(f"{app}/{suffix}"))
            self.assertFalse(_ModWebGZipMiddleware._should_skip_compression(f"{app}/mods/catalogue"))
        self.assertTrue(_ModWebGZipMiddleware._should_skip_compression("/mod-web/assets/fonts/test.woff2"))
        self.assertFalse(_ModWebGZipMiddleware._should_skip_compression("/mod-web/assets/theme.css"))

    def test_remote_apps_from_payload_replaces_generic_default_app_color(self) -> None:
        payload: dict[str, object] = {
            "apps": [
                {
                    "name": "satisfactory_prime",
                    "friendly": "Satisfactory Prime",
                    "node": "erin",
                    "running": False,
                    "enabled": True,
                    "supports_mods": False,
                    "supports_configs": False,
                    "supports_chat": False,
                    "scope": "satisfactory",
                    "color_hex": "#96212B",
                }
            ]
        }

        entries = ModWebService._remote_apps_from_payload(payload)

        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].color_hex, "#F59E0B")

    def test_remote_apps_uses_standard_request_timeout(self) -> None:
        service: ModWebService = ModWebService()
        node: ModWebNodeLink = ModWebNodeLink(
            node_name="erin",
            label="Erin",
            url="/mod-web/nodes/erin",
            api_base_url="https://erin.example/api/node",
            api_url="/api/node-proxy/erin/apps",
            is_current=False,
        )
        user: ModWebUser = ModWebUser(discord_id=42, username="tester", global_name=None, avatar_hash=None)

        with patch.object(
            ModWebService,
            "_remote_json_async",
            new=AsyncMock(return_value={"apps": []}),
        ) as remote_json:
            self.assertEqual(asyncio.run(service._remote_apps_async(node, user)), ())

        remote_json.assert_awaited_once_with(
            node=node,
            app_name=None,
            path="/apps",
            scopes=(NodeApiScope.APPS_READ,),
            user=user,
            timeout=15.0,
        )

    def test_remote_app_entry_uses_app_specific_endpoint(self) -> None:
        service = ModWebService()
        node = ModWebNodeLink(
            node_name="erin",
            label="Erin",
            url="/mod-web/nodes/erin",
            api_base_url="https://erin.example/api/node",
            api_url="/api/node-proxy/erin/apps",
            is_current=False,
        )
        user = ModWebUser(discord_id=42, username="tester", global_name=None, avatar_hash=None)
        expected = NodeAppEntry(
            name="sevendays_alpha",
            friendly="7D2D Alpha",
            node="erin",
            running=True,
            enabled=True,
            supports_mods=True,
            supports_configs=True,
            client_pack_published_version="2026-07-04",
            client_pack_published_changelog="Added client performance fixes.",
            client_pack_releases=(
                ClientPackRelease(
                    version="2026-07-04",
                    changelog="Added client performance fixes.",
                ),
            ),
        )
        legacy_payload = expected.to_mapping()
        del legacy_payload["client_pack_releases"]

        with patch.object(
            service,
            "_remote_json_async",
            new=AsyncMock(return_value=legacy_payload),
        ) as remote_json:
            entry = asyncio.run(service._remote_app_entry_async(node, expected.name, user))

        self.assertEqual(entry, replace(expected, color_hex="#B91C1C"))
        remote_json.assert_awaited_once_with(
            node=node,
            app_name=expected.name,
            path="/apps/sevendays_alpha",
            scopes=(NodeApiScope.APPS_READ,),
            user=user,
        )

    def test_remote_json_async_retries_transient_get_timeout(self) -> None:
        class TimeoutContext:
            async def __aenter__(self) -> object:
                raise aiohttp.SocketTimeoutError("slow response")

            async def __aexit__(self, *_args: object) -> None:
                return None

        class SuccessResponse:
            status = 200

            async def json(self) -> dict[str, object]:
                return {"apps": []}

        class SuccessContext:
            async def __aenter__(self) -> SuccessResponse:
                return SuccessResponse()

            async def __aexit__(self, *_args: object) -> None:
                return None

        service = ModWebService()
        node = ModWebNodeLink(
            node_name="erin",
            label="Erin",
            url="/mod-web/nodes/erin",
            api_base_url="https://erin.example/api/node",
            api_url="/api/node-proxy/erin/apps",
            is_current=False,
        )
        user = ModWebUser(discord_id=42, username="tester", global_name=None, avatar_hash=None)
        session = Mock()
        session.get.side_effect = (TimeoutContext(), SuccessContext())

        with (
            patch.object(service, "_remote_token", return_value="test-token"),
            patch.object(service, "_remote_http_client", new=AsyncMock(return_value=session)),
            patch("web_dash.models.asyncio.sleep", new=AsyncMock()) as retry_sleep,
        ):
            payload = asyncio.run(
                service._remote_json_async(
                    node=node,
                    app_name=None,
                    path="/apps",
                    scopes=(NodeApiScope.APPS_READ,),
                    user=user,
                )
            )

        self.assertEqual(payload, {"apps": []})
        self.assertEqual(session.get.call_count, 2)
        retry_sleep.assert_awaited_once()

    def test_remote_json_async_opens_circuit_after_exhausted_get_timeout(self) -> None:
        class TimeoutContext:
            async def __aenter__(self) -> object:
                raise aiohttp.SocketTimeoutError("slow response")

            async def __aexit__(self, *_args: object) -> None:
                return None

        service = ModWebService()
        node = ModWebNodeLink(
            node_name="erin",
            label="Erin",
            url="/mod-web/nodes/erin",
            api_base_url="https://erin.example/api/node",
            api_url="/api/node-proxy/erin/apps",
            is_current=False,
        )
        user = ModWebUser(discord_id=42, username="tester", global_name=None, avatar_hash=None)
        session = Mock()
        session.get.side_effect = (TimeoutContext(), TimeoutContext())

        with (
            patch.object(service, "_remote_token", return_value="test-token"),
            patch.object(service, "_remote_http_client", new=AsyncMock(return_value=session)),
            patch("web_dash.models.asyncio.sleep", new=AsyncMock()),
        ):
            with self.assertRaisesRegex(RuntimeError, "Remote node request failed"):
                asyncio.run(
                    service._remote_json_async(
                        node=node,
                        app_name=None,
                        path="/apps",
                        scopes=(NodeApiScope.APPS_READ,),
                        user=user,
                    )
                )
            with self.assertRaises(RemoteNodeCircuitOpenError):
                asyncio.run(
                    service._remote_json_async(
                        node=node,
                        app_name=None,
                        path="/apps",
                        scopes=(NodeApiScope.APPS_READ,),
                        user=user,
                    )
                )

        self.assertEqual(session.get.call_count, 2)

    def test_remote_node_system_summary_or_none_async_returns_none_on_failure(
        self,
    ) -> None:
        async def exercise() -> None:
            service = ModWebService()
            node = ModWebNodeLink(
                node_name="erin",
                label="Erin",
                url="/mod-web/nodes/erin",
                api_base_url="https://erin.example/api/node",
                api_url="/api/node-proxy/erin/apps",
                is_current=False,
            )
            user = cast(Any, SimpleNamespace(discord_id=42))
            service._remote_node_system_summary_async = AsyncMock(side_effect=RuntimeError("down"))  # type: ignore[method-assign]

            summary = await service._remote_node_system_summary_or_none_async(
                node,
                user,
                error_context="Remote mod web node system summary failed",
            )

            self.assertIsNone(summary)

        asyncio.run(exercise())

    def test_app_list_view_url_preserves_existing_query_and_toggle(self) -> None:
        enabled_url = ModWebService._app_list_view_url(
            "/mod-web/nodes/erin/chat/factorio?view=compact",
            show_api_actions=True,
        )
        disabled_url = ModWebService._app_list_view_url(enabled_url, show_api_actions=False)

        self.assertEqual(enabled_url, "/mod-web/nodes/erin/chat/factorio?view=compact&dev_api=1")
        self.assertEqual(disabled_url, "/mod-web/nodes/erin/chat/factorio?view=compact")

    def test_chat_event_time_markup_uses_client_local_time_element(self) -> None:
        markup = ModWebService._client_local_time_markup(unix_timestamp=123, style="T")

        self.assertIn('class="mod-chat-client-time"', markup)
        self.assertIn('data-mod-chat-unix="123"', markup)
        self.assertIn('data-mod-chat-time-style="T"', markup)
        self.assertIn(">00:02:03 UTC<", markup)

    def test_chat_author_color_uses_default_for_linked_user_without_role_color(self) -> None:
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(kind=ChatAuthorKind.GAME_PLAYER, display_name="Yoko", discord_user_id=42),
            content="hello",
        )

        self.assertEqual(ModWebService._chat_author_color_hex(event), DEFAULT_CHAT_AUTHOR_COLOR_HEX)

    def test_chat_author_color_preserves_explicit_role_color(self) -> None:
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.discord_channel("123"),
            author=ChatAuthor(
                kind=ChatAuthorKind.DISCORD_USER,
                display_name="Yoko",
                color_hex="#336699",
            ),
            content="hello",
        )

        self.assertEqual(ModWebService._chat_author_color_hex(event), "#336699")

    def test_chat_author_avatar_uri_uses_safe_http_url(self) -> None:
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(
                kind=ChatAuthorKind.GAME_PLAYER,
                display_name="Yoko",
                avatar_uri="https://mc-heads.net/avatar/Yoko/32",
            ),
            content="hello",
        )

        self.assertEqual(
            ModWebService._chat_author_avatar_uri(event),
            "https://mc-heads.net/avatar/Yoko/32",
        )

    def test_chat_author_avatar_uri_accepts_safe_data_image_uri(self) -> None:
        avatar_uri = minecraft_dev_bypass_head_data_uri(Access_Control.dev_bypass_user_id(Power_Level.user))
        assert avatar_uri is not None
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.web_session("session-1"),
            author=ChatAuthor(
                kind=ChatAuthorKind.WEB_USER,
                display_name="Tester",
                avatar_uri=avatar_uri,
            ),
            content="hello",
        )

        self.assertEqual(ModWebService._chat_author_avatar_uri(event), avatar_uri)

    def test_chat_author_avatar_uri_rejects_non_http_url(self) -> None:
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(
                kind=ChatAuthorKind.GAME_PLAYER,
                display_name="Yoko",
                avatar_uri="javascript:alert(1)",
            ),
            content="hello",
        )

        self.assertIsNone(ModWebService._chat_author_avatar_uri(event))

    def test_chat_author_avatar_uri_rejects_non_image_data_uri(self) -> None:
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.web_session("session-1"),
            author=ChatAuthor(
                kind=ChatAuthorKind.WEB_USER,
                display_name="Tester",
                avatar_uri="data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==",
            ),
            content="hello",
        )

        self.assertIsNone(ModWebService._chat_author_avatar_uri(event))

    def test_chat_event_content_renders_typed_notice_for_web_chat(self) -> None:
        service = ModWebService()
        service.set_manager(
            _manager_stub(
                apps={
                    "minecraft_alpha": SimpleNamespace(name="minecraft_alpha", friendly="Minecraft Alpha"),
                }
            )
        )
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(kind=ChatAuthorKind.GAME_PLAYER, display_name="Yoko"),
            content="Yoko joined Minecraft Alpha",
            notice=PlayerSessionNotice(
                action=PlayerSessionAction.JOINED,
                source=RelayNoticeSource.APP_LOG,
            ),
        )

        self.assertEqual(service._chat_event_content(event), "Yoko joined Minecraft Alpha")

    def test_chat_event_content_omits_client_pack_details_for_web_chat(self) -> None:
        service = ModWebService()
        service.set_manager(
            _manager_stub(
                apps={
                    "minecraft_alpha": SimpleNamespace(name="minecraft_alpha", friendly="Minecraft Alpha"),
                }
            )
        )
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(kind=ChatAuthorKind.GAME_PLAYER, display_name="Yoko"),
            content="Yoko joined Minecraft Alpha",
            notice=PlayerSessionNotice(
                action=PlayerSessionAction.JOINED,
                source=RelayNoticeSource.APP_LOG,
                pack_version="2026-07-04",
                has_unpublished_pack_changes=True,
            ),
        )

        self.assertEqual(service._chat_event_content(event), "Yoko joined Minecraft Alpha")

    def test_chat_event_content_prefers_embed_description_for_web_chat(self) -> None:
        service = ModWebService()
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(kind=ChatAuthorKind.GAME_PLAYER, display_name="Yoko"),
            content="Advancement: Stone Age",
            embed=ChatEmbed(title="Advancement", description="Stone Age", color=0x336699),
        )

        self.assertEqual(service._chat_event_content(event), "Stone Age")

    def test_framework_http_error_config_formats_server_error_page(self) -> None:
        service = ModWebService()

        config = service._framework_http_error_config(status_code=500, exception=RuntimeError("boom"))

        self.assertEqual(config.title, "Server error")
        self.assertEqual(config.badge_text, "500")
        self.assertEqual(config.badge_tone, "red")
        self.assertEqual(config.detail_label, "Exception")
        self.assertEqual(config.detail_text, "RuntimeError: boom")
        self.assertIsNotNone(config.icon_markup)
        assert config.icon_markup is not None
        self.assertIn("<svg", config.icon_markup)
        self.assertEqual(len(config.actions), 1)
        self.assertEqual(config.actions[0].label, "Home")
        self.assertEqual(config.actions[0].url, service.index_path())

    def test_access_denied_icon_markup_loads_svg_resource(self) -> None:
        svg_markup = ModWebService._access_denied_icon_markup()

        self.assertIn("<svg", svg_markup)
        self.assertIn('viewBox="0 0 80 80"', svg_markup)
        self.assertIn('data-part="lock"', svg_markup)

    def test_framework_http_error_config_formats_not_found_page(self) -> None:
        from fastapi import HTTPException

        service = ModWebService()

        config = service._framework_http_error_config(status_code=404, exception=HTTPException(404, "Missing page"))

        self.assertEqual(config.title, "Page not found")
        self.assertEqual(config.badge_text, "404")
        self.assertEqual(config.badge_tone, "grey")
        self.assertEqual(config.detail_label, "Details")
        self.assertEqual(config.detail_text, "Missing page")
        self.assertIsNotNone(config.icon_markup)

    def test_framework_http_error_config_formats_api_conflict_page(self) -> None:
        from fastapi import HTTPException

        service = ModWebService()
        config = service._framework_http_error_config(
            status_code=409,
            exception=HTTPException(
                409,
                "Client pack content has changed; publish or regenerate it before download.",
            ),
        )

        self.assertEqual(config.title, "Request could not be completed")
        self.assertEqual(config.badge_text, "409")
        self.assertEqual(config.badge_tone, "warn")
        self.assertEqual(config.detail_label, "Details")
        self.assertEqual(
            config.detail_text,
            "Client pack content has changed; publish or regenerate it before download.",
        )

    def test_framework_http_error_config_formats_api_service_error_page(self) -> None:
        from fastapi import HTTPException

        service = ModWebService()
        config = service._framework_http_error_config(
            status_code=503,
            exception=HTTPException(503, "Node is still starting."),
        )

        self.assertEqual(config.title, "Service unavailable")
        self.assertEqual(config.badge_text, "503")
        self.assertEqual(config.badge_tone, "red")
        self.assertEqual(config.detail_label, "Details")
        self.assertEqual(config.detail_text, "Node is still starting.")

    def test_framework_http_error_config_formats_request_validation_page(self) -> None:
        from fastapi.exceptions import RequestValidationError

        service = ModWebService()
        config = service._framework_http_error_config(
            status_code=422,
            exception=RequestValidationError(
                [
                    {
                        "type": "enum",
                        "loc": ("query", "pack_format"),
                        "msg": "Input should be a supported pack format",
                        "input": "invalid",
                    }
                ]
            ),
        )

        self.assertEqual(config.title, "Request could not be completed")
        self.assertEqual(config.badge_text, "422")
        self.assertEqual(
            config.detail_text,
            "query.pack_format: Input should be a supported pack format",
        )

    def test_framework_http_error_config_formats_redirect_loop_page(self) -> None:
        service = ModWebService()

        config = service._framework_http_error_config(
            status_code=310,
            exception=RuntimeError("Remote mod web attempted to redirect this request back to the same URL."),
        )

        self.assertEqual(config.title, "Too many redirects")
        self.assertEqual(config.badge_text, "310")
        self.assertEqual(config.badge_tone, "warn")
        self.assertEqual(config.detail_label, "Details")
        self.assertEqual(
            config.detail_text,
            "RuntimeError: Remote mod web attempted to redirect this request back to the same URL.",
        )
        self.assertIsNotNone(config.icon_markup)

    def test_login_administrators_lists_admin_and_above_with_cached_names(self) -> None:
        with TemporaryDirectory() as tmp:
            pointer = Path(tmp) / "users.json"
            pointer.write_text(
                json.dumps(
                    {
                        "visitor": [1],
                        "user": [2],
                        "admin": [3],
                        "sudo": [4],
                        "root": [5, 792857784508219404],
                    }
                ),
                encoding="utf-8",
            )
            acl = Access_Control(pointer)

        display_names = {
            3: "Admin Alice",
            4: "Sudo Sam",
            5: "Root Riley",
            792857784508219404: "AiviA",
        }
        name_cache = Mock()
        name_cache.discord_avatar_hash.side_effect = lambda user_id: f"avatar-{user_id}"
        name_cache.web_display_name.side_effect = lambda user_id, default: display_names.get(user_id, default)
        service = ModWebService()
        service.set_acl(acl)

        with patch("web_dash.status_pages.identity.Name_Cache", return_value=name_cache):
            administrators = service._login_administrators()

        self.assertEqual([administrator.user_id for administrator in administrators], [5, 4, 3])
        self.assertNotIn(
            792857784508219404,
            [administrator.user_id for administrator in administrators],
        )
        self.assertEqual(
            [administrator.display_name for administrator in administrators],
            ["Root Riley", "Sudo Sam", "Admin Alice"],
        )
        self.assertEqual(
            [administrator.avatar_hash for administrator in administrators],
            ["avatar-5", "avatar-4", "avatar-3"],
        )

    def test_login_administrator_rows_use_descending_power_order(self) -> None:
        self.assertEqual(
            ModWebService._login_administrator_levels(),
            (Power_Level.root, Power_Level.sudo, Power_Level.admin),
        )

    def test_login_administrator_avatar_requires_cached_discord_avatar(self) -> None:
        without_avatar = _ModWebLoginAdministrator(
            user_id=42,
            display_name="Admin Alice",
            level=Power_Level.admin,
            avatar_hash=None,
        )
        with_avatar = _ModWebLoginAdministrator(
            user_id=42,
            display_name="Admin Alice",
            level=Power_Level.admin,
            avatar_hash="avatar-123",
        )

        self.assertIsNone(ModWebService._login_administrator_avatar_uri(without_avatar))
        self.assertEqual(
            ModWebService._login_administrator_avatar_uri(with_avatar),
            "https://cdn.discordapp.com/avatars/42/avatar-123.png?size=128",
        )

    def test_login_information_actions_include_source_about_and_optional_build(
        self,
    ) -> None:
        with _deployment_config(sha="abcdef1234567890"):
            actions = ModWebService._login_information_actions()

        self.assertEqual([action.label for action in actions], ["About", "GitHub", "Build abcdef1"])
        self.assertEqual(actions[0].href, "/auth/about")
        self.assertEqual(actions[1].href, "https://github.com/APasz/Yukibot")
        self.assertEqual([action.icon for action in actions[:2]], ["info", "github"])
        assert actions[2].deployment is not None
        self.assertEqual(actions[2].deployment.revision, "abcdef1234567890")
        self.assertEqual(
            actions[2].href,
            "https://github.com/APasz/Yukibot/commit/abcdef1234567890",
        )
        self.assertFalse(actions[0].new_tab)
        self.assertTrue(actions[1].new_tab)
        self.assertTrue(actions[2].new_tab)

    def test_login_information_actions_omit_unconfigured_build(self) -> None:
        with _deployment_config():
            self.assertIsNotNone(browser_deployment())
            actions = ModWebService._login_information_actions()

        self.assertEqual([action.label for action in actions], ["About", "GitHub"])

    def test_browser_deployment_preserves_revision_version_and_timestamp(
        self,
    ) -> None:
        metadata = DeploymentMetadata(
            revision="abcdef1234567890",
            deployed_at=datetime(2026, 7, 31, 4, 30, tzinfo=timezone.utc),
            target_name="portal",
            version="v2026.07.31.1",
        )
        with _deployment_config(sha="1234567", metadata=metadata):
            deployment = browser_deployment()

        self.assertIsNotNone(deployment)
        assert deployment is not None
        self.assertEqual(deployment.revision, metadata.revision)
        self.assertEqual(deployment.deployed_at, metadata.deployed_at)
        self.assertEqual(deployment.version, metadata.version)

    def test_browser_deployment_uses_legacy_build_without_inventing_a_timestamp(self) -> None:
        with _deployment_config(sha="abcdef1234567890"):
            deployment = browser_deployment()

        self.assertIsNotNone(deployment)
        assert deployment is not None
        self.assertEqual(deployment.revision, "abcdef1234567890")
        self.assertIsNone(deployment.deployed_at)

    def test_about_supported_apps_follow_configured_app_scopes(self) -> None:
        applications = ModWebService._about_supported_apps()
        self.assertEqual(
            tuple(app.label for app in applications),
            (
                "Minecraft",
                "7 Days to Die",
                "Undead Legacy",
                "BeamMP",
                "Euro Truck Simulator 2",
                "American Truck Simulator",
                "Factorio",
                "Satisfactory",
                "Garry's Mod",
            ),
        )
        self.assertEqual(
            {app.scope for app in applications},
            {
                module.parent.name
                for module in (Path(__file__).resolve().parents[1] / "apps").glob("*/__init__.py")
                if not module.parent.name.startswith("_")
            },
        )

    def test_exception_detail_text_formats_class_and_message(self) -> None:
        self.assertEqual(
            ModWebService._exception_detail_text(RuntimeError("boom")),
            "RuntimeError: boom",
        )
        self.assertEqual(ModWebService._exception_detail_text(ValueError()), "ValueError")

    def test_should_render_framework_error_page_only_for_html_navigation_requests(
        self,
    ) -> None:
        self.assertTrue(
            ModWebService._should_render_framework_error_page(
                method="GET",
                path="/mod-web/missing",
                accept_header="text/html,application/xhtml+xml",
            )
        )
        self.assertFalse(
            ModWebService._should_render_framework_error_page(
                method="GET",
                path="/api/node/apps",
                accept_header="text/html,application/xhtml+xml",
            )
        )
        self.assertFalse(
            ModWebService._should_render_framework_error_page(
                method="GET",
                path="/api/node/apps",
                accept_header="application/json",
            )
        )
        self.assertFalse(
            ModWebService._should_render_framework_error_page(
                method="GET",
                path="/favicon.ico",
                accept_header="image/avif,image/webp,image/*,*/*;q=0.8",
            )
        )
        self.assertFalse(
            ModWebService._should_render_framework_error_page(
                method="POST",
                path="/mod-web/missing",
                accept_header="text/html,application/xhtml+xml",
            )
        )

    def test_chat_event_display_content_hides_join_and_leave_body_text(self) -> None:
        service = ModWebService()
        join_event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(kind=ChatAuthorKind.GAME_PLAYER, display_name="Yoko"),
            content="Yoko joined Minecraft Alpha",
            notice=PlayerSessionNotice(
                action=PlayerSessionAction.JOINED,
                source=RelayNoticeSource.APP_LOG,
            ),
        )
        leave_event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(kind=ChatAuthorKind.GAME_PLAYER, display_name="Yoko"),
            content="Yoko left Minecraft Alpha",
            notice=PlayerSessionNotice(
                action=PlayerSessionAction.LEFT,
                source=RelayNoticeSource.APP_LOG,
            ),
        )

        self.assertEqual(service._browser_chat_message(join_event).html, "")
        self.assertEqual(service._browser_chat_message(leave_event).html, "")

    def test_chat_event_display_content_keeps_typed_death_body_text(self) -> None:
        service = ModWebService()
        death_event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(kind=ChatAuthorKind.GAME_PLAYER, display_name="Yoko"),
            content="Yoko died to Skeleton",
            notice=GameDeathNotice(
                death_kind=GameDeathKind.PVE,
                detail_text="died to Skeleton",
                source=RelayNoticeSource.APP_LOG,
            ),
        )

        message = service._browser_chat_message(death_event)
        self.assertEqual(message.copy_text, "Yoko died to Skeleton")
        self.assertEqual(message.html, service._chat_markup_html(message.copy_text))

    def test_chat_event_copy_text_prefers_event_body_content(self) -> None:
        service = ModWebService()
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(kind=ChatAuthorKind.GAME_PLAYER, display_name="Yoko"),
            content="Hello from chat",
            reference_kind=ChatReferenceKind.REPLY,
            reference=ChatMessageReference(author_display_name="Ken", content="Referenced text"),
        )

        self.assertEqual(service._browser_chat_message(event).copy_text, "Hello from chat")

    def test_chat_event_copy_text_falls_back_to_reference_content(self) -> None:
        service = ModWebService()
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(kind=ChatAuthorKind.SYSTEM, display_name="System"),
            content="   ",
            reference_kind=ChatReferenceKind.REPLY,
            reference=ChatMessageReference(author_display_name="Ken", content="Referenced text"),
        )

        self.assertEqual(service._browser_chat_message(event).copy_text, "Referenced text")

    def test_chat_markup_html_supports_discord_style_formatting(self) -> None:
        markup = ModWebService._chat_markup_html("**bold** _italic_ __underline__ ~~strike~~ ||spoiler||\n> quoted")

        self.assertIn("<strong>bold</strong>", markup)
        self.assertIn("<em>italic</em>", markup)
        self.assertIn("<u>underline</u>", markup)
        self.assertIn("<s>strike</s>", markup)
        self.assertIn('<span class="mod-chat-spoiler" tabindex="0">spoiler</span>', markup)
        self.assertIn('<blockquote class="mod-chat-quote">quoted</blockquote>', markup)

    def test_chat_markup_html_renders_inline_markdown_links(self) -> None:
        markup = ModWebService._chat_markup_html("look [Cat](https://cdn.example.com/cat.png)")

        self.assertIn(
            '<a href="https://cdn.example.com/cat.png" target="_blank" rel="noopener noreferrer">Cat</a>',
            markup,
        )
        self.assertNotIn("[Cat](https://cdn.example.com/cat.png)", markup)

    def test_chat_markup_html_autolinks_raw_urls(self) -> None:
        markup = ModWebService._chat_markup_html("look https://cdn.example.com/cat.png.")

        self.assertIn(
            '<a href="https://cdn.example.com/cat.png" target="_blank" rel="noopener noreferrer">'
            "https://cdn.example.com/cat.png</a>.",
            markup,
        )

    def test_chat_markup_html_preserves_code_and_escapes_html(self) -> None:
        markup = ModWebService._chat_markup_html("`<b>safe</b>`\n```\n**literal**\n```")

        self.assertIn('<code class="mod-chat-inline-code">&lt;b&gt;safe&lt;/b&gt;</code>', markup)
        self.assertIn('<pre class="mod-chat-code-block"><code>**literal**</code></pre>', markup)
        self.assertNotIn("<strong>literal</strong>", markup)

    def test_chat_markup_html_does_not_render_unsafe_markdown_links(self) -> None:
        markup = ModWebService._chat_markup_html("[Danger](javascript:alert(1))")

        self.assertIn("[Danger](javascript:alert(1))", markup)
        self.assertNotIn("<a ", markup)

    def test_chat_markup_html_respects_escaped_markdown_and_quote_prefixes(
        self,
    ) -> None:
        markup = ModWebService._chat_markup_html(r"\*\*literal\*\* \> not a quote")

        self.assertIn("**literal** &gt; not a quote", markup)
        self.assertNotIn("<strong>", markup)
        self.assertNotIn("<blockquote", markup)

    def test_chat_markup_html_supports_discord_multiline_quote_blocks(self) -> None:
        markup = ModWebService._chat_markup_html(">>> quoted\nstill quoted")

        self.assertIn(
            '<blockquote class="mod-chat-quote">quoted<br>still quoted</blockquote>',
            markup,
        )

    def test_chat_markup_html_supports_discord_headers_and_subtext(self) -> None:
        markup = ModWebService._chat_markup_html("# Big\n## Mid\n### Small\n-# Fine print")

        self.assertIn(
            '<div class="mod-chat-markup-heading mod-chat-markup-heading-1">Big</div>',
            markup,
        )
        self.assertIn(
            '<div class="mod-chat-markup-heading mod-chat-markup-heading-2">Mid</div>',
            markup,
        )
        self.assertIn(
            '<div class="mod-chat-markup-heading mod-chat-markup-heading-3">Small</div>',
            markup,
        )
        self.assertIn('<div class="mod-chat-markup-subtext">Fine print</div>', markup)

    def test_chat_markup_html_only_treats_headers_and_subtext_at_start_of_line(
        self,
    ) -> None:
        markup = ModWebService._chat_markup_html("plain # not a header\nplain -# not subtext")

        self.assertNotIn("mod-chat-markup-heading", markup)
        self.assertNotIn("mod-chat-markup-subtext", markup)
        self.assertIn("plain # not a header", markup)
        self.assertIn("plain -# not subtext", markup)

    def test_chat_markup_html_mixes_headers_subtext_quotes_and_normal_lines(
        self,
    ) -> None:
        markup = ModWebService._chat_markup_html("# Title\nbody\n-# note\n> quote")

        self.assertIn(
            '<div class="mod-chat-markup-heading mod-chat-markup-heading-1">Title</div>',
            markup,
        )
        self.assertIn('<div class="mod-chat-markup-block">body</div>', markup)
        self.assertIn('<div class="mod-chat-markup-subtext">note</div>', markup)
        self.assertIn('<blockquote class="mod-chat-quote">quote</blockquote>', markup)

    def test_chat_markup_html_supports_discord_unordered_and_ordered_lists(
        self,
    ) -> None:
        markup = ModWebService._chat_markup_html("- one\n* two\n1. first\n2. second")

        self.assertIn(
            '<ul class="mod-chat-markup-list mod-chat-markup-list-unordered"><li>one</li><li>two</li></ul>',
            markup,
        )
        self.assertIn(
            '<ol class="mod-chat-markup-list mod-chat-markup-list-ordered"><li>first</li><li>second</li></ol>',
            markup,
        )

    def test_chat_markup_html_supports_nested_discord_lists_with_two_space_indent(
        self,
    ) -> None:
        markup = ModWebService._chat_markup_html("- top\n  - child\n  3. third\n- next")

        self.assertIn(
            '<ul class="mod-chat-markup-list mod-chat-markup-list-unordered"><li>top'
            '<ul class="mod-chat-markup-list mod-chat-markup-list-unordered"><li>child</li></ul>'
            '<ol class="mod-chat-markup-list mod-chat-markup-list-ordered" start="3"><li>third</li></ol>'
            "</li><li>next</li></ul>",
            markup,
        )

    def test_chat_markup_html_only_treats_even_indented_list_markers_as_nested_lists(
        self,
    ) -> None:
        markup = ModWebService._chat_markup_html(" - not nested\n   - still plain")

        self.assertNotIn("mod-chat-markup-list", markup)
        self.assertIn(" - not nested", markup)
        self.assertIn("   - still plain", markup)

    def test_chat_markup_html_supports_language_tagged_code_blocks(self) -> None:
        markup = ModWebService._chat_markup_html("```py\n**literal**\n```")

        self.assertIn('<pre class="mod-chat-code-block"><code>**literal**</code></pre>', markup)
        self.assertNotIn("<strong>literal</strong>", markup)

    def test_chat_markup_html_applies_text_transform_after_code_placeholders(
        self,
    ) -> None:
        markup = ModWebService._chat_markup_html(
            "hi <@42> `keep <@43>`",
            text_transform=lambda text: text.replace("<@42>", "@Alice").replace("<@43>", "@Bob"),
        )

        self.assertIn("@Alice", markup)
        self.assertIn("keep &lt;@43&gt;", markup)
        self.assertNotIn("@Bob", markup)

    def test_resolve_chat_markup_mentions_uses_name_cache_for_discord_ids(self) -> None:
        service = ModWebService()
        service.set_manager(
            _manager_stub(
                apps={
                    "minecraft_alpha": SimpleNamespace(name="minecraft_alpha", scope="minecraft"),
                }
            )
        )
        web_mention_name = Mock(side_effect=lambda user_id, **_: f"user-{user_id}")

        with patch(
            "web_dash.chat.identity.Name_Cache",
            return_value=SimpleNamespace(web_mention_name=web_mention_name),
        ):
            resolved = service._resolve_chat_mentions(
                "hi <@42> and @43",
                room_id="minecraft_alpha",
            )

        self.assertEqual(resolved, "hi @user-42 and @user-43")
        self.assertEqual(
            web_mention_name.call_args_list,
            [
                call(
                    42,
                    scope="minecraft",
                    platforms=(),
                    preferred_platform=None,
                    default="42",
                ),
                call(
                    43,
                    scope="minecraft",
                    platforms=(),
                    preferred_platform=None,
                    default="43",
                ),
            ],
        )

    def test_resolve_chat_markup_mentions_resolves_channel_and_role_entities(
        self,
    ) -> None:
        service = ModWebService()
        service._manager = _manager_stub(
            apps={},
            bot=SimpleNamespace(
                cache=SimpleNamespace(
                    get_guild_channel=lambda channel_id: (
                        SimpleNamespace(name="relay-main") if int(channel_id) == 123 else None
                    ),
                    get_role=lambda role_id: SimpleNamespace(name="Raiders") if int(role_id) == 456 else None,
                )
            ),
        )

        resolved = service._resolve_chat_mentions(
            "see <#123> ping <@&456> at <t:123:T>",
            room_id="minecraft_alpha",
        )

        self.assertEqual(resolved, "see #relay-main ping @Raiders at <t:123:T>")

    def test_chat_markup_html_renders_discord_timestamps_as_client_local_time_elements(
        self,
    ) -> None:
        service = ModWebService()

        with patch("web_dash.chat.time.time", return_value=90.0):
            markup = service._chat_markup_html(
                "started <t:120:R> at <t:123:T>",
                text_transform=lambda text: service._resolve_chat_mentions(
                    text,
                    room_id="minecraft_alpha",
                ),
            )

        self.assertIn('class="mod-chat-client-time"', markup)
        self.assertIn('data-mod-chat-unix="120"', markup)
        self.assertIn('data-mod-chat-time-style="R"', markup)
        self.assertIn(">in 30 seconds<", markup)
        self.assertIn('data-mod-chat-unix="123"', markup)
        self.assertIn('data-mod-chat-time-style="T"', markup)
        self.assertIn(">00:02:03 UTC<", markup)

    def test_resolve_chat_markup_mentions_preserves_relative_timestamp_tokens_for_markup_rendering(
        self,
    ) -> None:
        service = ModWebService()

        resolved = service._resolve_chat_mentions(
            "started <t:120:R> ended <t:30:R>",
            room_id="minecraft_alpha",
        )

        self.assertEqual(resolved, "started <t:120:R> ended <t:30:R>")

    def test_chat_markup_html_preserves_inline_discord_timestamps_inside_code(
        self,
    ) -> None:
        markup = ModWebService._chat_markup_html("`<t:123:T>` outside <t:123:T>")

        self.assertIn("&lt;t:123:T&gt;", markup)
        self.assertIn('data-mod-chat-unix="123"', markup)
        self.assertEqual(markup.count('data-mod-chat-unix="123"'), 1)

    def test_chat_markup_html_renders_relative_timestamp_fallback_text(self) -> None:
        service = ModWebService()

        with patch("web_dash.chat.time.time", return_value=90.0):
            markup = service._chat_markup_html(
                "started <t:120:R> ended <t:30:R>",
                text_transform=lambda text: service._resolve_chat_mentions(
                    text,
                    room_id="minecraft_alpha",
                ),
            )

        self.assertIn(">in 30 seconds<", markup)
        self.assertIn(">1 minute ago<", markup)

    def test_chat_event_author_display_name_resolves_raw_discord_mentions(self) -> None:
        service = ModWebService()
        service.set_manager(
            _manager_stub(
                apps={
                    "minecraft_alpha": SimpleNamespace(name="minecraft_alpha", scope="minecraft"),
                }
            )
        )
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(
                kind=ChatAuthorKind.GAME_PLAYER,
                display_name="<@42>",
                discord_user_id=42,
            ),
            content="Yoko joined Minecraft Alpha",
            notice=PlayerSessionNotice(
                action=PlayerSessionAction.JOINED,
                source=RelayNoticeSource.APP_LOG,
            ),
            source_guild_id=99,
        )
        web_display_name = Mock(return_value="Yoko")

        with patch(
            "web_dash.chat.identity.Name_Cache",
            return_value=SimpleNamespace(web_display_name=web_display_name),
        ):
            resolved = service._chat_event_author_display_name(event)

        self.assertEqual(resolved, "Yoko")
        web_display_name.assert_called_once_with(
            42,
            "42",
            scope="minecraft",
            platforms=(),
            preferred_platform=None,
        )

    def test_chat_reference_label_resolves_raw_discord_mentions(self) -> None:
        service = ModWebService()
        service.set_manager(
            _manager_stub(
                apps={
                    "minecraft_alpha": SimpleNamespace(name="minecraft_alpha", scope="minecraft"),
                }
            )
        )
        web_display_name = Mock(return_value="Yoko")

        with patch(
            "web_dash.chat.identity.Name_Cache",
            return_value=SimpleNamespace(web_display_name=web_display_name),
        ):
            label = service._chat_reference_label(
                ChatReferenceKind.REPLY,
                ChatMessageReference("<@42>", "Joined the game"),
                room_id="minecraft_alpha",
            )

        self.assertEqual(label, "Replying to Yoko")
        web_display_name.assert_called_once_with(
            42,
            "42",
            scope="minecraft",
            platforms=(),
            preferred_platform=None,
        )

    def test_chat_event_badges_include_join_notice_badge(self) -> None:
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(kind=ChatAuthorKind.GAME_PLAYER, display_name="Yoko"),
            content="Yoko joined Minecraft Alpha",
            notice=PlayerSessionNotice(
                action=PlayerSessionAction.JOINED,
                source=RelayNoticeSource.APP_LOG,
            ),
        )

        self.assertEqual(
            ModWebService._chat_event_badges(event),
            (ChatBadge(text="Joined", tone="success"),),
        )

    def test_chat_event_badges_omit_client_pack_badge_for_join_notice(self) -> None:
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(kind=ChatAuthorKind.GAME_PLAYER, display_name="Yoko"),
            content="Yoko joined Minecraft Alpha",
            notice=PlayerSessionNotice(
                action=PlayerSessionAction.JOINED,
                source=RelayNoticeSource.APP_LOG,
                pack_version="2026-07-04",
                has_unpublished_pack_changes=True,
            ),
        )

        self.assertEqual(
            ModWebService._chat_event_badges(event),
            (ChatBadge(text="Joined", tone="success"),),
        )

    def test_chat_event_badges_prefer_typed_notice_over_embed_title(self) -> None:
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(kind=ChatAuthorKind.SYSTEM, display_name="System"),
            content="Stopped",
            notice=AppLifecycleNotice(
                state=AppLifecycleState.STOPPED,
                source=RelayNoticeSource.APP_MANAGER,
            ),
            embed=ChatEmbed(
                title="Minecraft Alpha Ended",
                description="Uptime: `1h 2m 3s`",
                color=0x336699,
            ),
        )

        self.assertEqual(
            ModWebService._chat_event_badges(event),
            (ChatBadge(text="Ended", tone="neutral"),),
        )

    def test_chat_event_badges_include_embed_title_badge(self) -> None:
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(kind=ChatAuthorKind.GAME_PLAYER, display_name="Yoko"),
            content="Research: Electronics 1",
            embed=ChatEmbed(title="Research", description="Electronics 1", color=0x336699),
        )

        self.assertEqual(
            ModWebService._chat_event_badges(event),
            (ChatBadge(text="Research", tone="progress"),),
        )

    def test_chat_event_badges_treat_ended_embed_titles_as_stopped(self) -> None:
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(kind=ChatAuthorKind.SYSTEM, display_name="System"),
            content="Stopped",
            embed=ChatEmbed(
                title="Minecraft Alpha Ended",
                description="Uptime: `1h 2m 3s`",
                color=0x336699,
            ),
        )

        self.assertEqual(
            ModWebService._chat_event_badges(event),
            (ChatBadge(text="Minecraft Alpha Ended", tone="neutral"),),
        )

    def test_chat_event_badges_treat_crashed_embed_titles_as_crash_notices(
        self,
    ) -> None:
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(kind=ChatAuthorKind.SYSTEM, display_name="System"),
            content="Crashed",
            embed=ChatEmbed(
                title="Minecraft Alpha Crashed",
                description="Out of memory",
                color=0x336699,
            ),
        )

        self.assertEqual(
            ModWebService._chat_event_badges(event),
            (ChatBadge(text="Minecraft Alpha Crashed", tone="error"),),
        )

    def test_discord_chat_source_label_uses_guild_name_for_single_guild_channel(
        self,
    ) -> None:
        service = ModWebService()
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.discord_channel("123"),
            author=ChatAuthor(kind=ChatAuthorKind.DISCORD_USER, display_name="Yoko"),
            content="hello",
            source_guild_id=1,
            source_channel_id=123,
            source_label="relay-main",
        )
        service._manager = _manager_stub(
            apps={"minecraft_alpha": SimpleNamespace(chat_channels=(123, 789))},
            bot=SimpleNamespace(
                cache=SimpleNamespace(
                    get_guild=lambda guild_id: SimpleNamespace(name="Friends") if int(guild_id) == 1 else None,
                    get_guild_channel=lambda channel_id: {
                        123: SimpleNamespace(guild_id=1, name="relay-main"),
                        789: SimpleNamespace(guild_id=2, name="other-guild"),
                    }.get(int(channel_id)),
                )
            ),
        )

        self.assertEqual(service._chat_event_source(event), ("discord", "Friends"))

    def test_discord_chat_source_label_includes_channel_when_guild_has_multiple_room_channels(
        self,
    ) -> None:
        service = ModWebService()
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.discord_channel("123"),
            author=ChatAuthor(kind=ChatAuthorKind.DISCORD_USER, display_name="Yoko"),
            content="hello",
            source_guild_id=1,
            source_channel_id=123,
            source_label="relay-main",
        )
        service._manager = cast(
            Any,
            SimpleNamespace(
                apps={"minecraft_alpha": SimpleNamespace(chat_channels=(123, 456))},
                bot=SimpleNamespace(
                    cache=SimpleNamespace(
                        get_guild=lambda guild_id: SimpleNamespace(name="Friends") if int(guild_id) == 1 else None,
                        get_guild_channel=lambda channel_id: {
                            123: SimpleNamespace(guild_id=1, name="relay-main"),
                            456: SimpleNamespace(guild_id=1, name="relay-side"),
                        }.get(int(channel_id)),
                    )
                ),
            ),
        )

        self.assertEqual(service._chat_event_source(event), ("discord", "Friends.relay-main"))

    def test_discord_chat_source_label_uses_serialized_guild_name_without_manager_context(
        self,
    ) -> None:
        service = ModWebService()
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.discord_channel("123"),
            author=ChatAuthor(kind=ChatAuthorKind.DISCORD_USER, display_name="Yoko"),
            content="hello",
            source_guild_id=1,
            source_guild_name="Friends",
            source_channel_id=123,
            source_label="relay-main",
        )

        self.assertEqual(service._chat_event_source(event), ("discord", "Friends"))

    def test_discord_chat_source_label_falls_back_to_channel_name_without_manager_context(
        self,
    ) -> None:
        service = ModWebService()
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.discord_channel("123"),
            author=ChatAuthor(kind=ChatAuthorKind.DISCORD_USER, display_name="Yoko"),
            content="hello",
            source_channel_id=123,
            source_label="relay-main",
        )

        self.assertEqual(service._chat_event_source(event), ("discord", "relay-main"))

    def test_discord_chat_source_label_uses_discord_fallback_when_guild_id_has_no_name(
        self,
    ) -> None:
        service = ModWebService()
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.discord_channel("123"),
            author=ChatAuthor(kind=ChatAuthorKind.DISCORD_USER, display_name="Yoko"),
            content="hello",
            source_guild_id=1,
            source_channel_id=123,
            source_label="relay-main",
        )

        self.assertEqual(service._chat_event_source(event), ("discord", "Discord"))

    def test_app_chat_source_label_uses_game_badge_text(self) -> None:
        service = ModWebService()
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(kind=ChatAuthorKind.GAME_PLAYER, display_name="Yoko"),
            content="hello",
        )

        self.assertEqual(service._chat_event_source(event), ("game", "GAME"))

    def test_app_chat_source_label_uses_source_instance_name_in_other_room(
        self,
    ) -> None:
        service = ModWebService()
        service._manager = _manager_stub(
            apps={
                "sevendays_1": SimpleNamespace(name="sevendays_1", friendly="7D2D-1"),
                "sevendays_2": SimpleNamespace(name="sevendays_2", friendly="7D2D-2"),
            }
        )
        event = ChatEvent(
            room_id="sevendays_2",
            source=ChatEndpointId.app("sevendays_1"),
            author=ChatAuthor(kind=ChatAuthorKind.GAME_PLAYER, display_name="Yoko"),
            content="hello",
        )

        self.assertEqual(service._chat_event_source(event, room_id="sevendays_2"), ("game", "7D2D-1"))

    def test_app_chat_source_label_falls_back_to_source_room_id_in_other_room_without_manager_context(
        self,
    ) -> None:
        service = ModWebService()
        event = ChatEvent(
            room_id="sevendays_2",
            source=ChatEndpointId.app("sevendays_1"),
            author=ChatAuthor(kind=ChatAuthorKind.GAME_PLAYER, display_name="Yoko"),
            content="hello",
        )

        self.assertEqual(
            service._chat_event_source(event, room_id="sevendays_2"),
            ("game", "sevendays_1"),
        )

    def test_web_chat_source_label_uses_web_badge_text(self) -> None:
        service = ModWebService()
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.web_session("session-1"),
            author=ChatAuthor(kind=ChatAuthorKind.WEB_USER, display_name="Yoko"),
            content="hello",
        )

        self.assertEqual(service._chat_event_source(event), ("web", "WEB"))

    def test_system_chat_source_label_overrides_app_source(self) -> None:
        service = ModWebService()
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(kind=ChatAuthorKind.SYSTEM, display_name="System"),
            content="Research: Electronics 1",
        )

        self.assertEqual(service._chat_event_source(event), ("system", "SYSTEM"))

    def test_chat_media_preview_embeds_image_links(self) -> None:
        preview = ModWebService._chat_asset(
            ChatLink(
                url="https://example.invalid/cat.gif",
                label="cat gif",
                media_type="image/gif",
                is_media=True,
            )
        )

        self.assertEqual(preview.kind, "image")
        self.assertEqual(preview.url, "https://example.invalid/cat.gif")

    def test_chat_media_preview_embeds_video_attachments_by_extension(self) -> None:
        preview = ModWebService._chat_asset(
            ChatAttachment(
                uri="/tmp/upload",
                source_url="https://cdn.example.invalid/clip",
                name="clip.webm",
            )
        )

        self.assertEqual(preview.kind, "video")

    def test_chat_event_display_content_hides_previewed_sticker_fallback_text(
        self,
    ) -> None:
        service = ModWebService()
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.discord_channel("123"),
            author=ChatAuthor(kind=ChatAuthorKind.DISCORD_USER, display_name="APasz"),
            content="sticker; Wave",
            attachments=(
                ChatAttachment(
                    uri="https://media.discordapp.net/stickers/123.png",
                    source_url="https://media.discordapp.net/stickers/123.png",
                    name="Wave.png",
                ),
            ),
        )

        self.assertEqual(service._browser_chat_message(event).html, "")
        self.assertEqual(service._browser_chat_message(event).copy_text, "sticker; Wave")

    def test_chat_event_display_content_hides_previewed_media_link_url(self) -> None:
        service = ModWebService()
        event = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.discord_channel("123"),
            author=ChatAuthor(kind=ChatAuthorKind.DISCORD_USER, display_name="Mea"),
            content="https://klipy.com/gifs/frieren-anime-54",
            links=(
                ChatLink(
                    url="https://klipy.com/gifs/frieren-anime-54",
                    media_type="image/gif",
                    is_media=True,
                ),
            ),
        )

        self.assertEqual(service._browser_chat_message(event).html, "")
        self.assertEqual(
            service._browser_chat_message(event).copy_text,
            "https://klipy.com/gifs/frieren-anime-54",
        )

    def test_chat_event_display_content_hides_rendered_link_url(self) -> None:
        service = ModWebService()
        event = ChatEvent(
            room_id="factorio_alpha",
            source=ChatEndpointId.discord_channel("123"),
            author=ChatAuthor(kind=ChatAuthorKind.DISCORD_USER, display_name="CoffeeCreamTV"),
            content="https://mods.factorio.com/mod/factorio-rate-calculator-tooltip",
            links=(
                ChatLink(
                    url="https://mods.factorio.com/mod/factorio-rate-calculator-tooltip",
                    label="https://mods.factorio.com/mod/factorio-rate-calculator-tooltip",
                    is_media=False,
                ),
            ),
        )

        self.assertEqual(service._browser_chat_message(event).html, "")
        self.assertEqual(
            service._browser_chat_message(event).copy_text,
            "https://mods.factorio.com/mod/factorio-rate-calculator-tooltip",
        )

    def test_chat_media_preview_rejects_non_http_urls(self) -> None:
        preview = ModWebService._chat_asset(
            ChatLink(
                url="javascript:alert(1)",
                label="bad",
                media_type="image/png",
                is_media=True,
            )
        )

        self.assertIsNone(preview.kind)
        self.assertIsNone(preview.url)

    def test_remote_chat_stream_signal_maps_event_kinds(self) -> None:
        snapshot = NodeChatRoomSnapshot(
            room_id="minecraft_alpha",
            endpoint_count=1,
            events=(),
            endpoint_summaries=(NodeChatEndpointSummary(label="Game: Minecraft Alpha"),),
        )
        app_stats = NodeAppRuntimeSummary(
            running=True,
            enabled=True,
            version="1.20.1",
            player_count=3,
            player_capacity=12,
            relay_support=ChatRelaySupport.BIDIRECTIONAL,
            storage_percent=None,
            storage_free_bytes=None,
            storage_total_bytes=None,
            footprint_bytes=None,
            transition_state=NodeAppTransitionState.NONE,
        )
        self.assertEqual(
            ModWebService._remote_chat_stream_signal(
                NodeChatStreamEvent(
                    kind=NodeChatStreamEventKind.INITIAL,
                    room_id="minecraft_alpha",
                    snapshot=snapshot,
                    app_stats=app_stats,
                )
            ),
            _ModWebChatPanelSignal.both(snapshot=snapshot, app_stats=app_stats),
        )
        delta = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.web_session("session-1"),
            author=ChatAuthor(ChatAuthorKind.WEB_USER, "Tester"),
            content="hello",
        )
        self.assertEqual(
            ModWebService._remote_chat_stream_signal(
                NodeChatStreamEvent(
                    kind=NodeChatStreamEventKind.CHAT_CHANGED,
                    room_id="minecraft_alpha",
                    events=(delta,),
                )
            ),
            _ModWebChatPanelSignal.chat(events=(delta,)),
        )
        self.assertEqual(
            ModWebService._remote_chat_stream_signal(
                NodeChatStreamEvent(
                    kind=NodeChatStreamEventKind.CHAT_CHANGED,
                    room_id="minecraft_alpha",
                    snapshot=snapshot,
                )
            ),
            _ModWebChatPanelSignal.chat(snapshot=snapshot),
        )
        self.assertEqual(
            ModWebService._remote_chat_stream_signal(
                NodeChatStreamEvent(
                    kind=NodeChatStreamEventKind.RUNTIME_CHANGED,
                    room_id="minecraft_alpha",
                    app_stats=app_stats,
                ),
            ),
            _ModWebChatPanelSignal.runtime(app_stats=app_stats),
        )
        self.assertEqual(
            ModWebService._remote_chat_stream_signal(
                NodeChatStreamEvent(
                    kind=NodeChatStreamEventKind.RUNTIME_CHANGED,
                    room_id="minecraft_alpha",
                    snapshot=snapshot,
                    app_stats=app_stats,
                )
            ),
            _ModWebChatPanelSignal.both(snapshot=snapshot, app_stats=app_stats),
        )

    def test_remote_chat_stream_listener_emits_typed_updates(self) -> None:
        class _FakeWebSocket:
            def __init__(self, messages: list[object]) -> None:
                self.messages = messages

            async def __aenter__(self) -> "_FakeWebSocket":
                return self

            async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
                del exc_type, exc, tb
                return False

            def __aiter__(self) -> "_FakeWebSocket":
                return self

            async def __anext__(self) -> object:
                if not self.messages:
                    await asyncio.Event().wait()
                return self.messages.pop(0)

            def exception(self) -> None:
                return None

        class _FakeClientSession:
            def __init__(self, websocket: _FakeWebSocket) -> None:
                self.websocket = websocket
                self.ws_connect_calls: list[tuple[str, dict[str, str], float]] = []

            async def __aenter__(self) -> "_FakeClientSession":
                return self

            async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
                del exc_type, exc, tb
                return False

            def ws_connect(self, url: str, *, headers: dict[str, str], heartbeat: float) -> _FakeWebSocket:
                self.ws_connect_calls.append((url, headers, heartbeat))
                return self.websocket

        async def exercise() -> None:
            service = ModWebService()
            service._remote_token = Mock(return_value="stream-token")  # type: ignore[method-assign]
            node = ModWebNodeLink(
                node_name="erin",
                label="Erin",
                url="/mod-web/nodes/erin",
                api_base_url="https://erin.example/api/node",
                api_url="/api/node-proxy/erin/apps",
                is_current=False,
            )
            snapshot = NodeChatRoomSnapshot(
                room_id="minecraft_alpha",
                endpoint_count=1,
                events=(),
                endpoint_summaries=(NodeChatEndpointSummary(label="Game: Minecraft Alpha"),),
            )
            app_stats = NodeAppRuntimeSummary(
                running=True,
                enabled=True,
                version="1.20.1",
                player_count=2,
                player_capacity=8,
                relay_support=ChatRelaySupport.BIDIRECTIONAL,
                storage_percent=None,
                storage_free_bytes=None,
                storage_total_bytes=None,
                footprint_bytes=None,
                transition_state=NodeAppTransitionState.NONE,
            )
            websocket = _FakeWebSocket(
                [
                    SimpleNamespace(
                        type=aiohttp.WSMsgType.TEXT,
                        data=json.dumps(
                            NodeChatStreamEvent(
                                kind=NodeChatStreamEventKind.INITIAL,
                                room_id="minecraft_alpha",
                                snapshot=snapshot,
                                app_stats=app_stats,
                            ).to_mapping()
                        ),
                    ),
                    SimpleNamespace(
                        type=aiohttp.WSMsgType.TEXT,
                        data=json.dumps(
                            NodeChatStreamEvent(
                                kind=NodeChatStreamEventKind.RUNTIME_CHANGED,
                                room_id="minecraft_alpha",
                                snapshot=snapshot,
                                app_stats=app_stats,
                            ).to_mapping()
                        ),
                    ),
                ]
            )
            session = _FakeClientSession(websocket)
            updates: list[_ModWebChatPanelSignal] = []
            received_two_updates = asyncio.Event()

            def on_update(signal: _ModWebChatPanelSignal) -> None:
                updates.append(signal)
                if len(updates) >= 2:
                    received_two_updates.set()

            with patch("web_dash.chat.aiohttp.ClientSession", return_value=session):
                task = asyncio.create_task(
                    service._remote_chat_stream_listener(
                        node=node,
                        app_name="minecraft_alpha",
                        user=cast(Any, SimpleNamespace(discord_id=42)),
                        on_update=on_update,
                    )
                )
                try:
                    await asyncio.wait_for(received_two_updates.wait(), timeout=0.2)
                finally:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task

            self.assertEqual(
                updates,
                [
                    _ModWebChatPanelSignal.both(snapshot=snapshot, app_stats=app_stats),
                    _ModWebChatPanelSignal.both(snapshot=snapshot, app_stats=app_stats),
                ],
            )
            self.assertEqual(
                session.ws_connect_calls,
                [
                    (
                        "wss://erin.example/api/node/apps/minecraft_alpha/chat/stream",
                        {"Authorization": "Bearer stream-token"},
                        30.0,
                    )
                ],
            )

        asyncio.run(exercise())

    def test_remote_chat_stream_listener_stops_retrying_after_unsupported_websocket(
        self,
    ) -> None:
        class _FailingClientSession:
            def __init__(self) -> None:
                self.ws_connect_calls: list[tuple[str, dict[str, str], float]] = []

            async def __aenter__(self) -> "_FailingClientSession":
                return self

            async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
                del exc_type, exc, tb
                return False

            def ws_connect(self, url: str, *, headers: dict[str, str], heartbeat: float) -> object:
                self.ws_connect_calls.append((url, headers, heartbeat))
                raise aiohttp.WSServerHandshakeError(
                    _request_info(url),
                    (),
                    status=404,
                    message="Not Found",
                    headers=None,
                )

        async def exercise() -> None:
            service = ModWebService()
            service._remote_token = Mock(return_value="stream-token")  # type: ignore[method-assign]
            node = ModWebNodeLink(
                node_name="erin",
                label="Erin",
                url="/mod-web/nodes/erin",
                api_base_url="https://erin.example/api/node",
                api_url="/api/node-proxy/erin/apps",
                is_current=False,
            )
            session = _FailingClientSession()
            updates: list[_ModWebChatPanelSignal] = []

            with patch("web_dash.chat.aiohttp.ClientSession", return_value=session):
                await asyncio.wait_for(
                    service._remote_chat_stream_listener(
                        node=node,
                        app_name="minecraft_alpha",
                        user=cast(Any, SimpleNamespace(discord_id=42)),
                        on_update=updates.append,
                    ),
                    timeout=0.2,
                )

            self.assertEqual(updates, [])
            self.assertEqual(
                session.ws_connect_calls,
                [
                    (
                        "wss://erin.example/api/node/apps/minecraft_alpha/chat/stream",
                        {"Authorization": "Bearer stream-token"},
                        30.0,
                    )
                ],
            )

        asyncio.run(exercise())

    def test_remote_app_state_stream_listener_emits_updates(self) -> None:
        class _FakeWebSocket:
            def __init__(self, messages: list[object]) -> None:
                self.messages = messages

            async def __aenter__(self) -> "_FakeWebSocket":
                return self

            async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
                del exc_type, exc, tb
                return False

            def __aiter__(self) -> "_FakeWebSocket":
                return self

            async def __anext__(self) -> object:
                if not self.messages:
                    await asyncio.Event().wait()
                return self.messages.pop(0)

            def exception(self) -> None:
                return None

        class _FakeClientSession:
            def __init__(self, websocket: _FakeWebSocket) -> None:
                self.websocket = websocket
                self.ws_connect_calls: list[tuple[str, dict[str, str], float]] = []

            async def __aenter__(self) -> "_FakeClientSession":
                return self

            async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
                del exc_type, exc, tb
                return False

            def ws_connect(self, url: str, *, headers: dict[str, str], heartbeat: float) -> _FakeWebSocket:
                self.ws_connect_calls.append((url, headers, heartbeat))
                return self.websocket

        async def exercise() -> None:
            service = ModWebService()
            service._remote_token = Mock(return_value="stream-token")  # type: ignore[method-assign]
            node = ModWebNodeLink(
                node_name="erin",
                label="Erin",
                url="/mod-web/nodes/erin",
                api_base_url="https://erin.example/api/node",
                api_url="/api/node-proxy/erin/apps",
                is_current=False,
            )
            app_stats = NodeAppRuntimeSummary(
                running=True,
                enabled=True,
                version="1.20.1",
                player_count=2,
                player_capacity=8,
                relay_support=ChatRelaySupport.BIDIRECTIONAL,
                storage_percent=None,
                storage_free_bytes=None,
                storage_total_bytes=None,
                footprint_bytes=None,
                transition_state=NodeAppTransitionState.NONE,
            )
            system_summary = NodeSystemSummary(
                cpu_percent=20,
                ram_percent=30,
                ram_used_bytes=3,
                ram_total_bytes=10,
                storage_percent=40,
                storage_free_bytes=20,
                storage_total_bytes=30,
                running_names=("Minecraft Alpha",),
            )
            websocket = _FakeWebSocket(
                [
                    SimpleNamespace(
                        type=aiohttp.WSMsgType.TEXT,
                        data=json.dumps(
                            NodeAppStateStreamEvent.initial(
                                app_name="minecraft_alpha",
                                app_stats=app_stats,
                                system_summary=system_summary,
                            ).to_mapping()
                        ),
                    ),
                    SimpleNamespace(
                        type=aiohttp.WSMsgType.TEXT,
                        data=json.dumps(
                            NodeAppStateStreamEvent.runtime(
                                app_name="minecraft_alpha",
                                app_stats=app_stats,
                            ).to_mapping()
                        ),
                    ),
                    SimpleNamespace(type=aiohttp.WSMsgType.CLOSE),
                ]
            )
            session = _FakeClientSession(websocket)
            updates: list[NodeAppStateStreamEvent] = []
            update_seen = asyncio.Event()

            def on_update(event: NodeAppStateStreamEvent) -> None:
                updates.append(event)
                if len(updates) >= 3:
                    update_seen.set()

            with patch("web_dash.streams.aiohttp.ClientSession", return_value=session):
                task = asyncio.create_task(
                    service._remote_app_state_stream_listener(
                        node=node,
                        app_name="minecraft_alpha",
                        user=cast(Any, SimpleNamespace(discord_id=42)),
                        on_update=on_update,
                    )
                )
                try:
                    await asyncio.wait_for(update_seen.wait(), timeout=0.2)
                finally:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task

            self.assertEqual(
                updates,
                [
                    NodeAppStateStreamEvent.initial(
                        app_name="minecraft_alpha",
                        app_stats=app_stats,
                        system_summary=system_summary,
                    ),
                    NodeAppStateStreamEvent.runtime(
                        app_name="minecraft_alpha",
                        app_stats=app_stats,
                    ),
                    NodeAppStateStreamEvent(app_name="minecraft_alpha", runtime_changed=True),
                ],
            )
            self.assertEqual(
                session.ws_connect_calls,
                [
                    (
                        "wss://erin.example/api/node/apps/minecraft_alpha/state/stream",
                        {"Authorization": "Bearer stream-token"},
                        30.0,
                    )
                ],
            )

        asyncio.run(exercise())

    def test_remote_polled_app_state_event_keeps_runtime_updates_when_system_summary_is_unavailable(
        self,
    ) -> None:
        app_stats = NodeAppRuntimeSummary(
            running=True,
            enabled=True,
            version="1.20.1",
            player_count=2,
            player_capacity=8,
            relay_support=ChatRelaySupport.BIDIRECTIONAL,
            storage_percent=None,
            storage_free_bytes=None,
            storage_total_bytes=None,
            footprint_bytes=None,
            transition_state=NodeAppTransitionState.NONE,
        )

        event = ModWebService._remote_polled_app_state_event(
            app_name="minecraft_alpha",
            app_stats=app_stats,
            system_summary=None,
            previous_app_stats=None,
            update_progress=None,
            previous_system_summary=NodeSystemSummary(
                cpu_percent=20,
                ram_percent=30,
                ram_used_bytes=3,
                ram_total_bytes=10,
                storage_percent=40,
                storage_free_bytes=20,
                storage_total_bytes=30,
            ),
            previous_update_progress=None,
        )

        self.assertEqual(
            event,
            NodeAppStateStreamEvent.initial(
                app_name="minecraft_alpha",
                app_stats=app_stats,
            ),
        )

    def test_remote_app_state_stream_listener_falls_back_to_polling_after_unsupported_websocket(
        self,
    ) -> None:
        class _FailingClientSession:
            def __init__(self) -> None:
                self.ws_connect_calls: list[tuple[str, dict[str, str], float]] = []

            async def __aenter__(self) -> "_FailingClientSession":
                return self

            async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
                del exc_type, exc, tb
                return False

            def ws_connect(self, url: str, *, headers: dict[str, str], heartbeat: float) -> object:
                self.ws_connect_calls.append((url, headers, heartbeat))
                raise aiohttp.WSServerHandshakeError(
                    _request_info(url),
                    (),
                    status=404,
                    message="Not Found",
                    headers=None,
                )

        async def exercise() -> None:
            service = ModWebService()
            service._remote_token = Mock(return_value="stream-token")  # type: ignore[method-assign]
            node = ModWebNodeLink(
                node_name="erin",
                label="Erin",
                url="/mod-web/nodes/erin",
                api_base_url="https://erin.example/api/node",
                api_url="/api/node-proxy/erin/apps",
                is_current=False,
            )
            app_stats = NodeAppRuntimeSummary(
                running=True,
                enabled=True,
                version="1.20.1",
                player_count=2,
                player_capacity=8,
                relay_support=ChatRelaySupport.BIDIRECTIONAL,
                storage_percent=None,
                storage_free_bytes=None,
                storage_total_bytes=None,
                footprint_bytes=None,
                transition_state=NodeAppTransitionState.NONE,
            )
            system_summary = NodeSystemSummary(
                cpu_percent=20,
                ram_percent=30,
                ram_used_bytes=3,
                ram_total_bytes=10,
                storage_percent=40,
                storage_free_bytes=20,
                storage_total_bytes=30,
                running_names=("Minecraft Alpha",),
            )
            service._remote_app_runtime_summary_async = AsyncMock(  # type: ignore[method-assign]
                side_effect=[app_stats, ConnectionError("Lost runtime"), ConnectionError("Still offline"), app_stats]
            )
            service._remote_app_entry_async = AsyncMock(  # type: ignore[method-assign]
                return_value=SimpleNamespace(update_progress=None)
            )
            service._remote_node_system_summary_or_none_async = AsyncMock(return_value=system_summary)  # type: ignore[method-assign]
            session = _FailingClientSession()
            updates: list[NodeAppStateStreamEvent] = []
            update_seen = asyncio.Event()

            def on_update(event: NodeAppStateStreamEvent) -> None:
                updates.append(event)
                if len(updates) >= 3:
                    update_seen.set()

            with (
                patch("web_dash.streams.aiohttp.ClientSession", return_value=session),
                patch("web_dash.streams._APP_RUNTIME_REFRESH_INTERVAL_SECONDS", 0.01),
            ):
                task = asyncio.create_task(
                    service._remote_app_state_stream_listener(
                        node=node,
                        app_name="minecraft_alpha",
                        user=cast(Any, SimpleNamespace(discord_id=42)),
                        on_update=on_update,
                    )
                )
                try:
                    await asyncio.wait_for(update_seen.wait(), timeout=0.2)
                finally:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task

            self.assertEqual(
                updates,
                [
                    NodeAppStateStreamEvent.initial(
                        app_name="minecraft_alpha",
                        app_stats=app_stats,
                        system_summary=system_summary,
                    ),
                    NodeAppStateStreamEvent(app_name="minecraft_alpha", runtime_changed=True),
                    NodeAppStateStreamEvent.initial(
                        app_name="minecraft_alpha", app_stats=app_stats, system_summary=system_summary,
                    ),
                ],
            )
            self.assertEqual(
                session.ws_connect_calls,
                [
                    (
                        "wss://erin.example/api/node/apps/minecraft_alpha/state/stream",
                        {"Authorization": "Bearer stream-token"},
                        30.0,
                    )
                ],
            )

        asyncio.run(exercise())

    def test_remote_node_state_stream_listener_emits_updates(self) -> None:
        class _FakeWebSocket:
            def __init__(self, messages: list[object]) -> None:
                self.messages = messages

            async def __aenter__(self) -> "_FakeWebSocket":
                return self

            async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
                del exc_type, exc, tb
                return False

            def __aiter__(self) -> "_FakeWebSocket":
                return self

            async def __anext__(self) -> object:
                if not self.messages:
                    await asyncio.Event().wait()
                return self.messages.pop(0)

            def exception(self) -> None:
                return None

        class _FakeClientSession:
            def __init__(self, websocket: _FakeWebSocket) -> None:
                self.websocket = websocket
                self.ws_connect_calls: list[tuple[str, dict[str, str], float]] = []

            async def __aenter__(self) -> "_FakeClientSession":
                return self

            async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
                del exc_type, exc, tb
                return False

            def ws_connect(self, url: str, *, headers: dict[str, str], heartbeat: float) -> _FakeWebSocket:
                self.ws_connect_calls.append((url, headers, heartbeat))
                return self.websocket

        async def exercise() -> None:
            service = ModWebService()
            service._remote_token = Mock(return_value="stream-token")  # type: ignore[method-assign]
            node = ModWebNodeLink(
                node_name="erin",
                label="Erin",
                url="/mod-web/nodes/erin",
                api_base_url="https://erin.example/api/node",
                api_url="/api/node-proxy/erin/apps",
                is_current=False,
            )
            app_entry = NodeAppEntry(
                name="minecraft_alpha",
                friendly="Minecraft Alpha",
                node="erin",
                running=True,
                enabled=True,
                supports_mods=True,
                supports_configs=True,
                transition_state=NodeAppTransitionState.NONE,
                player_count=1,
                player_capacity=8,
                supports_saves=True,
                supports_settings=True,
                supports_chat=True,
                color_hex="#336699",
            )
            system_summary = NodeSystemSummary(
                cpu_percent=20,
                ram_percent=30,
                ram_used_bytes=3,
                ram_total_bytes=10,
                storage_percent=40,
                storage_free_bytes=20,
                storage_total_bytes=30,
                running_names=("Minecraft Alpha",),
            )
            websocket = _FakeWebSocket(
                [
                    SimpleNamespace(
                        type=aiohttp.WSMsgType.TEXT,
                        data=json.dumps(
                            NodeStateStreamEvent.initial(
                                node_name="erin",
                                app_entries=(app_entry,),
                                system_summary=system_summary,
                            ).to_mapping()
                        ),
                    ),
                    SimpleNamespace(
                        type=aiohttp.WSMsgType.TEXT,
                        data=json.dumps(
                            NodeStateStreamEvent.apps(
                                node_name="erin",
                                app_entries=(app_entry,),
                            ).to_mapping()
                        ),
                    ),
                ]
            )
            session = _FakeClientSession(websocket)
            updates: list[NodeStateStreamEvent] = []
            online_at: list[int] = []
            update_seen = asyncio.Event()

            def on_update(event: NodeStateStreamEvent) -> None:
                updates.append(event)
                if len(updates) >= 2:
                    update_seen.set()

            with patch("web_dash.streams.aiohttp.ClientSession", return_value=session):
                task = asyncio.create_task(
                    service._remote_node_state_stream_listener(
                        node=node,
                        user=cast(Any, SimpleNamespace(discord_id=42)),
                        on_update=on_update,
                        on_online=lambda: online_at.append(len(updates)),
                    )
                )
                try:
                    await asyncio.wait_for(update_seen.wait(), timeout=0.2)
                finally:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task

            self.assertEqual(online_at, [1])
            self.assertEqual(
                updates,
                [
                    NodeStateStreamEvent.initial(
                        node_name="erin",
                        app_entries=(app_entry,),
                        system_summary=system_summary,
                    ),
                    NodeStateStreamEvent.apps(
                        node_name="erin",
                        app_entries=(app_entry,),
                    ),
                ],
            )
            self.assertEqual(
                session.ws_connect_calls,
                [
                    (
                        "wss://erin.example/api/node/state/stream",
                        {"Authorization": "Bearer stream-token"},
                        30.0,
                    )
                ],
            )

        asyncio.run(exercise())

    def test_remote_polled_node_state_event_keeps_app_updates_when_system_summary_is_unavailable(
        self,
    ) -> None:
        app_entry = NodeAppEntry(
            name="minecraft_alpha",
            friendly="Minecraft Alpha",
            node="erin",
            running=True,
            enabled=True,
            supports_mods=True,
            supports_configs=True,
        )

        event = ModWebService._remote_polled_node_state_event(
            node_name="erin",
            app_entries=(app_entry,),
            system_summary=None,
            previous_app_entries=None,
            previous_system_summary=NodeSystemSummary(
                cpu_percent=20,
                ram_percent=30,
                ram_used_bytes=3,
                ram_total_bytes=10,
                storage_percent=40,
                storage_free_bytes=20,
                storage_total_bytes=30,
            ),
        )

        self.assertEqual(
            event,
            NodeStateStreamEvent.apps(
                node_name="erin",
                app_entries=(app_entry,),
            ),
        )

    def test_remote_node_monitor_retains_cached_apps_while_offline(self) -> None:
        async def exercise() -> None:
            node = ModWebNodeLink(
                node_name="erin",
                label="Erin",
                url="/mod-web/nodes/erin",
                api_base_url="https://erin.example/api/node",
                api_url="/api/node-proxy/erin/apps",
                is_current=False,
            )
            app_entry = NodeAppEntry(
                name="minecraft_alpha",
                friendly="Minecraft Alpha",
                node="erin",
                running=True,
                enabled=True,
                supports_mods=True,
                supports_configs=True,
            )
            state_processed = asyncio.Event()
            wait_until_cancelled = asyncio.Event()

            async def listener(
                on_update: Callable[[NodeStateStreamEvent], None],
                on_online: Callable[[], None],
                on_offline: Callable[[Exception], None],
            ) -> None:
                on_online()
                on_update(NodeStateStreamEvent.apps(node_name="erin", app_entries=(app_entry,)))
                on_offline(ConnectionError("Erin is restarting."))
                state_processed.set()
                await wait_until_cancelled.wait()

            monitor = RemoteNodeMonitor(node=node, listener=listener)
            observed_availability: list[RemoteNodeAvailability] = []
            unsubscribe = monitor.subscribe(lambda snapshot: observed_availability.append(snapshot.availability))
            try:
                monitor.start()
                await asyncio.wait_for(state_processed.wait(), timeout=0.2)
                snapshot = monitor.snapshot
            finally:
                unsubscribe()
                await monitor.close()

            self.assertEqual(snapshot.availability, RemoteNodeAvailability.OFFLINE)
            self.assertEqual(snapshot.app_entries, (app_entry,))
            self.assertIsInstance(snapshot.last_error, ConnectionError)
            self.assertEqual(
                observed_availability,
                [
                    RemoteNodeAvailability.CONNECTING,
                    RemoteNodeAvailability.ONLINE,
                    RemoteNodeAvailability.ONLINE,
                    RemoteNodeAvailability.OFFLINE,
                ],
            )

        asyncio.run(exercise())

    def test_remote_node_state_stream_listener_falls_back_to_polling_after_unsupported_websocket(
        self,
    ) -> None:
        class _FailingClientSession:
            def __init__(self) -> None:
                self.ws_connect_calls: list[tuple[str, dict[str, str], float]] = []

            async def __aenter__(self) -> "_FailingClientSession":
                return self

            async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
                del exc_type, exc, tb
                return False

            def ws_connect(self, url: str, *, headers: dict[str, str], heartbeat: float) -> object:
                self.ws_connect_calls.append((url, headers, heartbeat))
                raise aiohttp.WSServerHandshakeError(
                    _request_info(url),
                    (),
                    status=404,
                    message="Not Found",
                    headers=None,
                )

        async def exercise() -> None:
            service = ModWebService()
            service._remote_token = Mock(return_value="stream-token")  # type: ignore[method-assign]
            node = ModWebNodeLink(
                node_name="erin",
                label="Erin",
                url="/mod-web/nodes/erin",
                api_base_url="https://erin.example/api/node",
                api_url="/api/node-proxy/erin/apps",
                is_current=False,
            )
            app_entry = NodeAppEntry(
                name="minecraft_alpha",
                friendly="Minecraft Alpha",
                node="erin",
                running=True,
                enabled=True,
                supports_mods=True,
                supports_configs=True,
                transition_state=NodeAppTransitionState.NONE,
                player_count=1,
                player_capacity=8,
                supports_saves=True,
                supports_settings=True,
                supports_chat=True,
                color_hex="#336699",
            )
            system_summary = NodeSystemSummary(
                cpu_percent=20,
                ram_percent=30,
                ram_used_bytes=3,
                ram_total_bytes=10,
                storage_percent=40,
                storage_free_bytes=20,
                storage_total_bytes=30,
                running_names=("Minecraft Alpha",),
            )
            service._remote_apps_async = AsyncMock(return_value=(app_entry,))  # type: ignore[method-assign]
            service._remote_node_system_summary_or_none_async = AsyncMock(return_value=system_summary)  # type: ignore[method-assign]
            session = _FailingClientSession()
            updates: list[NodeStateStreamEvent] = []
            update_seen = asyncio.Event()

            def on_update(event: NodeStateStreamEvent) -> None:
                updates.append(event)
                update_seen.set()

            with (
                patch("web_dash.streams.aiohttp.ClientSession", return_value=session),
                patch("web_dash.streams._APP_RUNTIME_REFRESH_INTERVAL_SECONDS", 0.01),
            ):
                task = asyncio.create_task(
                    service._remote_node_state_stream_listener(
                        node=node,
                        user=cast(Any, SimpleNamespace(discord_id=42)),
                        on_update=on_update,
                    )
                )
                try:
                    await asyncio.wait_for(update_seen.wait(), timeout=0.2)
                finally:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task

            self.assertEqual(
                updates,
                [
                    NodeStateStreamEvent.both(
                        node_name="erin",
                        app_entries=(app_entry,),
                        system_summary=system_summary,
                    )
                ],
            )
            self.assertEqual(
                session.ws_connect_calls,
                [
                    (
                        "wss://erin.example/api/node/state/stream",
                        {"Authorization": "Bearer stream-token"},
                        30.0,
                    )
                ],
            )

        asyncio.run(exercise())

    def test_chat_stream_fallback_loop_polls_while_stream_is_unhealthy(self) -> None:
        async def exercise() -> None:
            updates: list[_ModWebChatPanelSignal] = []
            wakeup = asyncio.Event()
            stream_healthy = False
            update_seen = asyncio.Event()

            def on_update(signal: _ModWebChatPanelSignal) -> None:
                updates.append(signal)
                update_seen.set()

            task = asyncio.create_task(
                ModWebService._chat_stream_fallback_loop(
                    fallback_signal=_ModWebChatPanelSignal.both(),
                    is_stream_healthy=lambda: stream_healthy,
                    on_update=on_update,
                    wakeup=wakeup,
                    refresh_interval_seconds=0.01,
                )
            )
            try:
                await asyncio.wait_for(update_seen.wait(), timeout=0.2)
                self.assertEqual(updates, [_ModWebChatPanelSignal.both()])
                stream_healthy = True
                wakeup.set()
                await asyncio.sleep(0.03)
                self.assertEqual(len(updates), 1)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        asyncio.run(exercise())

    def test_browser_chat_lists_endpoint_summaries(self) -> None:
        snapshot = NodeChatRoomSnapshot(
            room_id="minecraft_alpha",
            endpoint_count=3,
            events=(),
            endpoint_summaries=(
                NodeChatEndpointSummary(label="Game: Minecraft Alpha"),
                NodeChatEndpointSummary(label="Discord: Friends"),
                NodeChatEndpointSummary(label="Discord: Builders"),
            ),
        )

        self.assertEqual(ModWebService()._browser_chat_snapshot(snapshot, None).endpoint_count, 3)
        self.assertEqual(
            ModWebService()._browser_chat_snapshot(snapshot, None).endpoints,
            ("Game: Minecraft Alpha", "Discord: Friends", "Discord: Builders"),
        )

    def test_chat_event_groups_merge_consecutive_messages_from_same_author_and_source(
        self,
    ) -> None:
        base_source = ChatEndpointId.web_session("session-1")
        first = ChatEvent(
            room_id="minecraft_alpha",
            source=base_source,
            author=ChatAuthor(kind=ChatAuthorKind.WEB_USER, display_name="Tester"),
            content="one",
            created_at=100.0,
        )
        second = ChatEvent(
            room_id="minecraft_alpha",
            source=base_source,
            author=ChatAuthor(kind=ChatAuthorKind.WEB_USER, display_name="Tester"),
            content="two",
            created_at=160.0,
        )
        third = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.discord_channel("123"),
            author=ChatAuthor(kind=ChatAuthorKind.WEB_USER, display_name="Tester"),
            content="three",
            created_at=180.0,
        )

        snapshot = ModWebService()._browser_chat_snapshot(
            NodeChatRoomSnapshot(room_id=first.room_id, endpoint_count=1, events=(first, second, third)), None,
        )
        self.assertEqual([message.group_with_previous for message in snapshot.messages], [False, True, False])
        self.assertIs(ModWebService._chat_grouping(second, first), ChatGrouping.TIME)

    def test_chat_event_groups_keep_system_and_notice_events_separate(self) -> None:
        first = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(kind=ChatAuthorKind.SYSTEM, display_name="System"),
            content="Yoko joined Minecraft Alpha",
            notice=PlayerSessionNotice(
                action=PlayerSessionAction.JOINED,
                source=RelayNoticeSource.APP_LOG,
            ),
            created_at=100.0,
        )
        second = ChatEvent(
            room_id="minecraft_alpha",
            source=ChatEndpointId.app("minecraft_alpha"),
            author=ChatAuthor(kind=ChatAuthorKind.SYSTEM, display_name="System"),
            content="Yoko left Minecraft Alpha",
            notice=PlayerSessionNotice(
                action=PlayerSessionAction.LEFT,
                source=RelayNoticeSource.APP_LOG,
            ),
            created_at=110.0,
        )

        self.assertIs(ModWebService._chat_grouping(first, second), ChatGrouping.NOTICE)

    def test_chat_reference_label_reflects_reference_kind(self) -> None:
        service = ModWebService()
        reference = ChatMessageReference(author_display_name="Yoko", content="hello")

        self.assertEqual(
            service._chat_reference_label(
                ChatReferenceKind.REPLY,
                reference,
                room_id="minecraft_alpha",
            ),
            "Replying to Yoko",
        )
        self.assertEqual(
            service._chat_reference_label(
                ChatReferenceKind.FORWARD,
                reference,
                room_id="minecraft_alpha",
            ),
            "Forwarded from Yoko",
        )

    def test_remote_stream_download_uses_authorization_header_without_url_token(self) -> None:
        server = replace(config.MOD_WEB_SERVER, node_name="yuki", token_secret="shared-secret")
        node = ModWebNodeLink(
            node_name="erin",
            label="Erin",
            url="/mod-web/nodes/erin",
            api_base_url="https://erin.example/api/node",
            api_url="/api/node-proxy/erin/apps",
            is_current=False,
        )
        user = ModWebUser(discord_id=42, username="tester", global_name=None, avatar_hash=None)

        captured: dict[str, object] = {}

        class _ResponseContent:
            async def iter_chunked(self, chunk_size: int):
                del chunk_size
                yield b"download"

        class _ResponseContext:
            async def __aenter__(self) -> object:
                return SimpleNamespace(
                    status=200,
                    headers={
                        "Content-Type": "application/octet-stream",
                        "Content-Disposition": 'attachment; filename="mods.zip"',
                        "Content-Length": "8",
                    },
                    content_length=8,
                    content=_ResponseContent(),
                )

            async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
                del exc_type, exc, traceback
                captured["closed"] = True

        class _Session:
            def get(self, url: str, *, headers: dict[str, str], timeout: object, auto_decompress: bool) -> _ResponseContext:
                captured.update(url=url, headers=headers, timeout=timeout, auto_decompress=auto_decompress)
                return _ResponseContext()

        async def _request_download() -> tuple[bytes, Response]:
            service = ModWebService()
            with (
                patch.object(config, "MOD_WEB_SERVER", server),
                patch.object(service, "_remote_http_client", new=AsyncMock(return_value=_Session())),
            ):
                response = await service._remote_stream_response_async(
                    node=node,
                    app_name="minecraft alpha",
                    path="/apps/minecraft%20alpha/mods/download",
                    timeout=_REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT,
                    query={"enabled_only": "true", "mod_name": ["one.jar", "two.jar"]},
                    scopes=(NodeApiScope.MODS_DOWNLOAD,),
                    user=user,
                )
                messages: list[Message] = []

                async def send(message: Message) -> None:
                    messages.append(message)

                async def receive() -> Message:
                    await asyncio.Event().wait()
                    return {"type": "http.disconnect"}

                await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
                return b"".join(message.get("body", b"") for message in messages), response

        body, response = asyncio.run(_request_download())
        parsed = urlsplit(cast(str, captured["url"]))
        query = parse_qs(parsed.query)
        token = cast(dict[str, str], captured["headers"])["Authorization"].removeprefix("Bearer ")
        grant = verify_node_token(
            secret="shared-secret",
            token=token,
            node="erin",
            app="minecraft alpha",
            required_scopes=(NodeApiScope.MODS_DOWNLOAD,),
        )

        self.assertEqual(body, b"download")
        self.assertEqual(parsed.scheme, "https")
        self.assertEqual(parsed.netloc, "erin.example")
        self.assertEqual(parsed.path, "/api/node/apps/minecraft%20alpha/mods/download")
        self.assertEqual(query["enabled_only"], ["true"])
        self.assertEqual(query["mod_name"], ["one.jar", "two.jar"])
        self.assertNotIn("access_token", query)
        self.assertEqual(response.headers["referrer-policy"], "no-referrer")
        self.assertEqual(response.headers["content-length"], "8")
        self.assertFalse(captured["auto_decompress"])
        self.assertTrue(captured["closed"])
        self.assertEqual(grant.subject, "web:42")
        timeout = cast(aiohttp.ClientTimeout, captured["timeout"])
        self.assertEqual(timeout.connect, 15.0)
        self.assertEqual(timeout.sock_connect, 15.0)
        self.assertEqual(timeout.sock_read, 600.0)
        self.assertIsNone(timeout.total)

    def test_download_query_preserves_pack_parameters(self) -> None:
        query = ModWebService._download_query(
            enabled_only=False,
            selected_only=True,
            mod_names=("client.jar",),
            client_pack=True,
            pack_purpose=PackPurpose.CLIENT,
            pack_format=PackFormat.MODRINTH,
        )

        self.assertEqual(
            query,
            {
                "enabled_only": "false",
                "selected_only": "true",
                "client_pack": "true",
                "pack_purpose": "client",
                "pack_format": "mrpack",
                "include_kubejs_scripts": "true",
                "include_servers_dat": "true",
                "include_options_txt": "true",
                "mod_name": ["client.jar"],
            },
        )

    def test_download_query_can_exclude_generated_client_files_from_client_pack(
        self,
    ) -> None:
        for purpose, client_pack, pack_format in (
            (PackPurpose.CLIENT, False, PackFormat.GENERIC_ZIP),
            (None, True, PackFormat.GENERIC_ZIP),
            (None, False, PackFormat.MODRINTH),
        ):
            with self.subTest(purpose=purpose, client_pack=client_pack, pack_format=pack_format):
                query = ModWebService._download_query(
                    enabled_only=False,
                    selected_only=True,
                    mod_names=("client.jar",),
                    pack_purpose=purpose,
                    client_pack=client_pack,
                    pack_format=pack_format,
                    include_kubejs_scripts=False,
                    include_servers_dat=False,
                    include_options_txt=False,
                )
                self.assertEqual(query["include_kubejs_scripts"], "false")
                self.assertEqual(query["include_servers_dat"], "false")
                self.assertEqual(query["include_options_txt"], "false")

    def test_download_query_supports_compact_excluded_mod_selection(self) -> None:
        query = ModWebService._download_query(
            enabled_only=False,
            selected_only=True,
            excluded_only=True,
            mod_names=("not-selected.jar",),
        )

        self.assertEqual(
            query,
            {
                "enabled_only": "false",
                "selected_only": "true",
                "excluded_only": "true",
                "mod_name": ["not-selected.jar"],
            },
        )

    def test_server_and_admin_pack_downloads_require_sudo(self) -> None:
        self.assertIs(required_mod_download_level(None), Power_Level.visitor)
        self.assertIs(
            required_mod_download_level(PackPurpose.CLIENT),
            Power_Level.visitor,
        )
        self.assertIs(
            required_mod_download_level(PackPurpose.SERVER),
            Power_Level.sudo,
        )
        self.assertIs(
            required_mod_download_level(PackPurpose.ADMIN),
            Power_Level.sudo,
        )

    def test_node_mod_entry_mapping_preserves_client_pack_policy(self) -> None:
        entry = mod_entry(
            name="optional.jar",
            client_pack=ClientPackConfig(policy=ClientPackPolicy.OPTIONAL),
        )

        restored = NodeModEntry.from_mapping(entry.to_mapping())

        self.assertEqual(restored, entry)

    def test_remote_node_ui_redirects_to_portal_home_page(self) -> None:
        yuki_snapshot = config.BotMetadataSnapshot(
            profile=config.BotMetadataProfile(
                id="1350601198637551659",
                label="Yuki",
                bot_profile=config.BotProfileName.YUKI,
            ),
            features=config.BotMetadataFeatures(
                mod_web=config.BotMetadataModWeb(
                    node_name="yuki",
                    public_base_url="https://wakusei.apasz.com",
                    node_api_base_url="https://wakusei.apasz.com/api/node",
                )
            ),
        )
        bot_config = config.BotConfiguration(KnownBots={yuki_snapshot.profile.id: yuki_snapshot})
        server = replace(config.MOD_WEB_SERVER, node_name="erin")
        request = SimpleNamespace(method="GET", url=SimpleNamespace(path="/", query=""))

        with TemporaryDirectory() as temp_dir:
            missing_cache = Path(temp_dir) / "bots.json"
            with (
                patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
                patch.object(config, "MOD_WEB_SERVER", server),
                patch.object(config, "load_bot_configuration", return_value=bot_config),
                patch.object(authority_service, "authority_cache_path", return_value=missing_cache),
            ):
                response = ModWebService()._remote_portal_redirect(cast(Any, request))

        self.assertIsNotNone(response)
        assert response is not None
        self.assertEqual(response.headers["location"], "https://wakusei.apasz.com/")

    def test_current_node_app_url_targets_node_specific_route(self) -> None:
        server = replace(
            config.MOD_WEB_SERVER,
            node_name="erin",
            public_base_url="https://portal.example",
        )

        with patch.object(config, "MOD_WEB_SERVER", server):
            self.assertEqual(
                current_node_app_url("minecraft_survival"),
                "https://portal.example/mod-web/nodes/erin/mods/minecraft_survival",
            )

    def test_remote_node_app_page_redirects_to_yuki_portal_app_page(self) -> None:
        server = replace(config.MOD_WEB_SERVER, node_name="erin")
        request = SimpleNamespace(
            method="GET",
            url=SimpleNamespace(path="/mod-web/mods/minecraft_survival", query="tab=mods"),
        )

        with (
            patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
            patch.object(config, "MOD_WEB_SERVER", server),
            patch.object(
                ModWebService,
                "_portal_base_url",
                return_value="https://wakusei.apasz.com",
            ),
        ):
            response = ModWebService()._remote_portal_redirect(cast(Any, request))

        self.assertIsNotNone(response)
        assert response is not None
        self.assertEqual(
            response.headers["location"],
            "https://wakusei.apasz.com/mod-web/nodes/erin/mods/minecraft_survival?tab=mods",
        )

    def test_remote_node_mirror_page_redirects_to_portal(self) -> None:
        server = replace(config.MOD_WEB_SERVER, node_name="erin")
        request = SimpleNamespace(method="GET", url=SimpleNamespace(path="/mod-web/mirrors", query=""))

        with (
            patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
            patch.object(config, "MOD_WEB_SERVER", server),
            patch.object(ModWebService, "_portal_base_url", return_value="https://wakusei.apasz.com"),
        ):
            response = ModWebService()._remote_portal_redirect(cast(Any, request))

        self.assertIsNotNone(response)
        assert response is not None
        self.assertEqual(response.headers["location"], "https://wakusei.apasz.com/mod-web/mirrors")

    def test_mirror_service_is_initialized_only_for_portal(self) -> None:
        storage_root = Path(self.enterContext(TemporaryDirectory())) / "mirrors"
        with (
            patch.object(config, "ACTIVE_BOT_PROFILE", config.BOT_PROFILES[config.BotProfileName.YUKI]),
            patch.object(config, "MIRROR_STORAGE_ROOT", storage_root),
        ):
            node_service = ModWebService()

        with (
            patch.object(config, "ACTIVE_BOT_PROFILE", config.BOT_PROFILES[config.BotProfileName.PORTAL]),
            patch.object(config, "MIRROR_STORAGE_ROOT", storage_root),
        ):
            portal_service = ModWebService()

        self.assertIsNone(node_service._mirrors)
        self.assertIsNotNone(portal_service._mirrors)

    def test_remote_node_node_page_redirect_preserves_requested_node_path(self) -> None:
        server = replace(config.MOD_WEB_SERVER, node_name="erin")
        request = SimpleNamespace(
            method="GET",
            url=SimpleNamespace(path="/mod-web/nodes/yuki/mods/minecraft_survival", query="tab=mods"),
        )

        with (
            patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
            patch.object(config, "MOD_WEB_SERVER", server),
            patch.object(
                ModWebService,
                "_portal_base_url",
                return_value="https://wakusei.apasz.com",
            ),
        ):
            response = ModWebService()._remote_portal_redirect(cast(Any, request))

        self.assertIsNotNone(response)
        assert response is not None
        self.assertEqual(
            response.headers["location"],
            "https://wakusei.apasz.com/mod-web/nodes/yuki/mods/minecraft_survival?tab=mods",
        )

    def test_portal_profile_redirects_local_alias_app_page_to_default_remote_node(
        self,
    ) -> None:
        yuki_snapshot = config.BotMetadataSnapshot(
            profile=config.BotMetadataProfile(
                id="1350601198637551659",
                label="Yuki",
                bot_profile=config.BotProfileName.YUKI,
            ),
            features=config.BotMetadataFeatures(
                mod_web=config.BotMetadataModWeb(
                    node_name="yuki",
                    public_base_url="https://wakusei.apasz.com",
                    node_api_base_url="https://wakusei.apasz.com/api/node",
                )
            ),
        )
        bot_config = config.BotConfiguration(KnownBots={yuki_snapshot.profile.id: yuki_snapshot})
        portal_profile = config.BOT_PROFILES[config.BotProfileName.PORTAL]
        server = replace(config.MOD_WEB_SERVER, node_name="portal")
        request = SimpleNamespace(
            method="GET",
            url=SimpleNamespace(path="/mods/minecraft_survival", query="tab=mods"),
        )

        with TemporaryDirectory() as temp_dir:
            missing_cache = Path(temp_dir) / "bots.json"
            with (
                patch.object(config, "ACTIVE_BOT_PROFILE", portal_profile),
                patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
                patch.object(config, "MOD_WEB_SERVER", server),
                patch.object(config, "load_bot_configuration", return_value=bot_config),
                patch.object(authority_service, "authority_cache_path", return_value=missing_cache),
            ):
                response = ModWebService()._remote_portal_redirect(cast(Any, request))

        self.assertIsNotNone(response)
        assert response is not None
        self.assertEqual(
            response.headers["location"],
            "/mod-web/nodes/yuki/mods/minecraft_survival?tab=mods",
        )

    def test_remote_node_chat_page_redirects_to_yuki_portal_app_chat_page(self) -> None:
        server = replace(config.MOD_WEB_SERVER, node_name="erin")
        request = SimpleNamespace(
            method="GET",
            url=SimpleNamespace(path="/mod-web/chat/minecraft_survival", query=""),
        )

        with (
            patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
            patch.object(config, "MOD_WEB_SERVER", server),
            patch.object(
                ModWebService,
                "_portal_base_url",
                return_value="https://wakusei.apasz.com",
            ),
        ):
            response = ModWebService()._remote_portal_redirect(cast(Any, request))

        self.assertIsNotNone(response)
        assert response is not None
        self.assertEqual(
            response.headers["location"],
            "https://wakusei.apasz.com/mod-web/nodes/erin/chat/minecraft_survival",
        )

    def test_portal_base_url_prefers_portal_snapshot_over_yuki_snapshot(self) -> None:
        yuki_snapshot = config.BotMetadataSnapshot(
            profile=config.BotMetadataProfile(
                id="1350601198637551659",
                label="Yuki",
                bot_profile=config.BotProfileName.YUKI,
            ),
            features=config.BotMetadataFeatures(
                mod_web=config.BotMetadataModWeb(
                    node_name="yuki",
                    public_base_url="https://wakusei.apasz.com",
                    node_api_base_url="https://wakusei.apasz.com/api/node",
                )
            ),
        )
        portal_snapshot = config.BotMetadataSnapshot(
            profile=config.BotMetadataProfile(
                id="764270771350142976",
                label="Portal",
                bot_profile=config.BotProfileName.PORTAL,
            ),
            features=config.BotMetadataFeatures(
                mod_web=config.BotMetadataModWeb(
                    node_name="portal",
                    public_base_url="https://portal.example",
                    node_api_base_url="https://portal.example/api/node",
                )
            ),
        )

        with patch.object(
            ModWebService,
            "_known_bot_snapshots",
            return_value=(yuki_snapshot, portal_snapshot),
        ):
            self.assertEqual(ModWebService()._portal_base_url(), "https://portal.example")

    def test_remote_node_api_is_not_redirected(self) -> None:
        request = SimpleNamespace(method="GET", url=SimpleNamespace(path="/api/node/apps", query=""))

        with patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE):
            response = ModWebService()._remote_portal_redirect(cast(Any, request))

        self.assertIsNone(response)

    def test_portal_profile_does_not_redirect_portal_owned_routes(self) -> None:
        portal_profile = config.BOT_PROFILES[config.BotProfileName.PORTAL]
        server = replace(config.MOD_WEB_SERVER, node_name="portal")
        cases: tuple[tuple[str, str], ...] = (
            ("/auth/login", "next_path=%2F"),
            ("/mod-web/nodes/yuki", ""),
            ("/mod-web/nodes/erin/mods/minecraft_survival", "tab=mods"),
            ("/mod-web/dev/error/page-unavailable", ""),
            ("/mod-web/assets/fonts/test.woff2", ""),
            ("/mod-web/mirrors", ""),
        )

        with (
            patch.object(config, "ACTIVE_BOT_PROFILE", portal_profile),
            patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
            patch.object(config, "MOD_WEB_SERVER", server),
        ):
            for path, query in cases:
                with self.subTest(path=path, query=query):
                    request = SimpleNamespace(method="GET", url=SimpleNamespace(path=path, query=query))
                    response = ModWebService()._remote_portal_redirect(cast(Any, request))
                    self.assertIsNone(response)

    def test_app_title_font_style_resolves_auto_preset_from_app_scope(self) -> None:
        minecraft_style = title_font_style(
            app_name="minecraft_alpha",
            title_font_preset=AppTitleFont.AUTO.value,
        )
        default_style = title_font_style(
            app_name="custom_alpha",
            title_font_preset=AppTitleFont.AUTO.value,
        )

        self.assertIsNotNone(minecraft_style)
        assert minecraft_style is not None
        self.assertIn("Press Start 2P", minecraft_style)
        self.assertIsNone(default_style)

    def test_app_title_font_style_for_custom_font_forces_normal_weight(self) -> None:
        custom_style = title_font_style(
            app_name="minecraft_alpha",
            title_font_preset="Black Ops One",
        )

        self.assertIsNotNone(custom_style)
        assert custom_style is not None
        self.assertIn('font-family: "Black Ops One"', custom_style)
        self.assertIn("font-weight: 400", custom_style)

    def test_app_title_font_options_include_matching_custom_fonts(self) -> None:
        original_entries = font_assets.entries
        try:
            font_assets._entries = (
                FontAssetEntry(
                    family_name="Minecraft Ten",
                    scope="minecraft",
                    source_path=Path("resources/fonts/minecraft/minecraft.ttf"),
                    woff_path=Path("resources/fonts/minecraft/minecraft.woff"),
                    woff2_path=Path("resources/fonts/minecraft/minecraft.woff2"),
                ),
                FontAssetEntry(
                    family_name="Official Block",
                    scope="minecraft",
                    source_path=Path("resources/fonts/minecraft/official.ttf"),
                    woff_path=Path("resources/fonts/minecraft/official.woff"),
                    woff2_path=Path("resources/fonts/minecraft/official.woff2"),
                ),
                FontAssetEntry(
                    family_name="Factorio Header",
                    scope="factorio",
                    source_path=Path("resources/fonts/factorio/header.ttf"),
                    woff_path=Path("resources/fonts/factorio/header.woff"),
                    woff2_path=Path("resources/fonts/factorio/header.woff2"),
                ),
            )
            options = title_fonts("minecraft")
        finally:
            font_assets._entries = original_entries

        self.assertEqual(options["Official Block"], "Official Block")
        self.assertNotIn("Factorio Header", options)

    def test_slider_transport_rejects_ambiguous_labels_and_preserves_numeric_equivalents(self) -> None:
        setting = NodeSettingEntry(
            key="scale", label="Scale", type_name="float", current_input_value="Half",
            choices=(NodeSettingChoice("Half", "0.50"), NodeSettingChoice("Double", "2.00")),
            uses_slider=True, permission_level="Admin", permission_level_name="admin",
            description=None, paragraph=False, is_sensitive=False, value_text="Half", default_text="",
            has_pending_value=False, can_edit=True, value_is_hidden=False,
            can_reveal_hidden_text=False, allows_text_input=True, allows_blank_input=False,
            strict_choice=False, recent_inputs=(),
        )
        for value in ("Half", "0.5", "0.50", "5e-1"):
            with self.subTest(value=value):
                self.assertEqual(setting.slider_input_value(value), "0.50")
        self.assertEqual(setting.slider_input_value("0.75"), "0.75")
        for choices in (
            (NodeSettingChoice("Same", "1"), NodeSettingChoice("same", "2")),
            (NodeSettingChoice("2", "1"), NodeSettingChoice("1", "2")),
        ):
            with self.subTest(choices=choices), self.assertRaises(ValueError):
                replace(setting, choices=choices)
        for unit in ("", " "):
            with self.subTest(unit=unit), self.assertRaises(ValueError):
                replace(setting, input_unit=unit)
        with self.assertRaisesRegex(ValueError, "strictness"):
            replace(setting, strict_choice=True)

    def test_scs_modlist_exports_preserve_order_and_client_requirements(self) -> None:
        required = mod_entry(
            name="required-package",
            friendly="Required",
            source=ModSourceKind.SCS_SERVER_PACKAGES,
            downloadable=False,
            client_required=True,
            client_pack=ClientPackConfig(included_in_client=False),
            client_pack_eligible=False,
        )
        optional = replace(required, name="optional-package", friendly="Optional", client_required=False)
        for output_format in ModWebModlistFormat:
            with self.subTest(output_format=output_format):
                rendered = ModWebService._render_modlist(
                    (required, optional),
                    instance_name="ETS2",
                    pack_version=None,
                    output_format=output_format,
                    include_version=False,
                    include_filename=False,
                    include_pack_version=False,
                )
                expected_items = [{"name": "Required"}, {"name": "Optional", "optional": True}]
                if output_format is ModWebModlistFormat.JSON:
                    self.assertEqual(json.loads(rendered), expected_items)
                elif output_format is ModWebModlistFormat.JSONL:
                    self.assertEqual([json.loads(line) for line in rendered.splitlines()], expected_items)
                elif output_format is ModWebModlistFormat.CSV:
                    self.assertEqual(rendered, "name,optional\nRequired,\nOptional,True")
                else:
                    self.assertEqual(rendered.count("[Optional]"), 1)
                    self.assertLess(rendered.index("Required"), rendered.index("Optional"))

    def test_discord_modlist_keeps_backticks_separate_from_code_delimiters(self) -> None:
        text = ModWebService._render_modlist(
            (mod_entry(name="mod.jar", friendly="Tools`X", version="`v``2"),),
            instance_name="Example", pack_version=None, output_format=ModWebModlistFormat.DISCORD,
            include_version=True, include_filename=False, include_pack_version=False,
        )
        self.assertEqual(text, "**Example**\n\n- **Tools\\`X** [``` `v``2 ```]")

    def test_render_modlist_supports_all_formats_and_field_options(self) -> None:
        alpha = mod_entry(
            name="alpha.jar",
            friendly="Alpha | Tools",
            version="1.2.0",
        )
        beta = mod_entry(
            name="beta.jar",
            friendly="Beta",
            version=None,
        )
        mods = (beta, alpha)

        self.assertEqual(
            ModWebService._render_modlist(
                mods,
                instance_name="Minecraft Alpha",
                pack_version="2026-07-04",
                output_format=ModWebModlistFormat.PLAINTEXT,
                include_version=True,
                include_filename=True,
            ),
            "Minecraft Alpha [2026-07-04]\n\n"
            "Beta [Unknown] (beta.jar)\n"
            "Alpha | Tools [1.2.0] (alpha.jar)",
        )
        self.assertEqual(
            ModWebService._render_modlist(
                mods,
                instance_name="Minecraft Alpha",
                pack_version="2026-07-04",
                output_format=ModWebModlistFormat.PLAINTEXT,
                include_version=False,
                include_filename=True,
            ),
            "Minecraft Alpha [2026-07-04]\n\nBeta (beta.jar)\nAlpha | Tools (alpha.jar)",
        )
        self.assertEqual(
            ModWebService._render_modlist(
                mods,
                instance_name="Minecraft Alpha",
                pack_version="2026-07-04",
                output_format=ModWebModlistFormat.PLAINTEXT,
                include_version=False,
                include_filename=False,
            ),
            "Minecraft Alpha [2026-07-04]\n\nBeta\nAlpha | Tools",
        )
        self.assertEqual(
            ModWebService._render_modlist(
                mods,
                instance_name="Factorio Alpha",
                pack_version=None,
                output_format=ModWebModlistFormat.PLAINTEXT,
                include_version=False,
                include_filename=False,
                include_pack_version=False,
            ),
            "Factorio Alpha\n\nBeta\nAlpha | Tools",
        )
        self.assertEqual(
            ModWebService._render_modlist(
                mods,
                instance_name="Minecraft Alpha",
                pack_version=None,
                output_format=ModWebModlistFormat.PLAINTEXT,
                include_version=False,
                include_filename=False,
            ),
            "Minecraft Alpha [Unpublished]\n\nBeta\nAlpha | Tools",
        )
        self.assertEqual(
            json.loads(
                ModWebService._render_modlist(
                    mods,
                    instance_name="Minecraft Alpha",
                    pack_version="2026-07-04",
                    output_format=ModWebModlistFormat.JSON,
                    include_version=False,
                    include_filename=True,
                )
            ),
            [
                {"name": "Beta", "filename": "beta.jar"},
                {"name": "Alpha | Tools", "filename": "alpha.jar"},
            ],
        )
        jsonl = ModWebService._render_modlist(
            mods,
            instance_name="Minecraft Alpha",
            pack_version="2026-07-04",
            output_format=ModWebModlistFormat.JSONL,
            include_version=True,
            include_filename=False,
        )
        self.assertEqual(
            [json.loads(line) for line in jsonl.splitlines()],
            [
                {"name": "Beta", "version": None},
                {"name": "Alpha | Tools", "version": "1.2.0"},
            ],
        )
        self.assertEqual(
            ModWebService._render_modlist(
                (
                    mod_entry(
                        name="quoted.jar",
                        friendly='Comma, "Quoted"',
                        version="2.0.0",
                    ),
                ),
                instance_name="Minecraft Alpha",
                pack_version="2026-07-04",
                output_format=ModWebModlistFormat.CSV,
                include_version=True,
                include_filename=True,
            ),
            'name,version,filename\n"Comma, ""Quoted""",2.0.0,quoted.jar',
        )
        self.assertEqual(
            ModWebService._render_modlist(
                mods,
                instance_name="Minecraft Alpha",
                pack_version="2026-07-04",
                output_format=ModWebModlistFormat.MARKDOWN_GFM,
                include_version=True,
                include_filename=False,
            ),
            "# Minecraft Alpha [2026-07-04]\n\n"
            "| Name | Version |\n"
            "| --- | --- |\n"
            "| Beta | Unknown |\n"
            "| Alpha \\| Tools | 1.2.0 |",
        )
        self.assertEqual(
            ModWebService._render_modlist(
                mods,
                instance_name="Minecraft Alpha",
                pack_version="2026-07-04",
                output_format=ModWebModlistFormat.MARKDOWN_COMMONMARK,
                include_version=True,
                include_filename=True,
            ),
            "# Minecraft Alpha [2026-07-04]\n\n"
            "- Beta [Unknown] (beta.jar)\n"
            "- Alpha | Tools [1.2.0] (alpha.jar)",
        )
        self.assertEqual(
            ModWebService._render_modlist(
                mods,
                instance_name="Minecraft Alpha",
                pack_version="2026-07-04",
                output_format=ModWebModlistFormat.DISCORD,
                include_version=True,
                include_filename=True,
            ),
            "**Minecraft Alpha [2026-07-04]**\n\n"
            "- **Beta** [`Unknown`] (`beta.jar`)\n"
            "- **Alpha \\| Tools** [`1.2.0`] (`alpha.jar`)",
        )
        self.assertEqual(
            [output_format.label for output_format in ModWebModlistFormat],
            [
                "Plaintext",
                "Discord",
                "JSON",
                "JSONL",
                "Markdown [GitHub/GFM]",
                "Markdown [CommonMark]",
                "CSV",
            ],
        )

    def test_render_modlist_filters_categories_and_marks_optional_client_mods(
        self,
    ) -> None:
        regular = mod_entry(name="regular.jar", friendly="Regular")
        disabled = mod_entry(
            name="disabled.jar",
            friendly="Disabled",
            enabled=False,
            placement=ModPlacement.SERVER_DISABLED,
        )
        builtin = mod_entry(
            name="builtin.jar",
            friendly="Built-in",
            mod_type=ModType.BUILTIN,
        )
        optional_client = mod_entry(
            name="client.jar",
            friendly="Client Optional",
            enabled=False,
            mod_type=ModType.CLIENT,
            placement=ModPlacement.CLIENT_ONLY,
            client_pack=ClientPackConfig(policy=ClientPackPolicy.OPTIONAL),
        )
        mods = (regular, disabled, builtin, optional_client)

        def render(
            output_format: ModWebModlistFormat,
            *,
            include_disabled: bool = False,
            include_builtin: bool = False,
            include_client: bool = True,
        ) -> str:
            return ModWebService._render_modlist(
                mods,
                instance_name="Minecraft Alpha",
                pack_version="2026-07-04",
                output_format=output_format,
                include_version=False,
                include_filename=False,
                include_disabled=include_disabled,
                include_builtin=include_builtin,
                include_client=include_client,
            )

        self.assertEqual(
            render(ModWebModlistFormat.PLAINTEXT),
            "Minecraft Alpha [2026-07-04]\n\nRegular\nClient Optional [Optional]",
        )
        self.assertEqual(
            render(ModWebModlistFormat.PLAINTEXT, include_client=False),
            "Minecraft Alpha [2026-07-04]\n\nRegular",
        )
        self.assertEqual(
            render(
                ModWebModlistFormat.PLAINTEXT,
                include_disabled=True,
                include_builtin=True,
                include_client=True,
            ),
            "Minecraft Alpha [2026-07-04]\n\n"
            "Regular\nDisabled\nBuilt-in\nClient Optional [Optional]",
        )
        self.assertEqual(
            json.loads(render(ModWebModlistFormat.JSON)),
            [{"name": "Regular"}, {"name": "Client Optional", "optional": True}],
        )
        self.assertIn("Client Optional [Optional]", render(ModWebModlistFormat.MARKDOWN_GFM))
        self.assertIn(
            "Client Optional [Optional]",
            render(ModWebModlistFormat.MARKDOWN_COMMONMARK),
        )
        self.assertIn("**Client Optional** [Optional]", render(ModWebModlistFormat.DISCORD))
        self.assertEqual(
            render(ModWebModlistFormat.CSV),
            "name,optional\nRegular,\nClient Optional,True",
        )

    def test_alias_target_label_does_not_duplicate_unknown_discord_id(self) -> None:
        cache = object.__new__(identity.Name_Cache)
        cache.by_id = {}
        user = ModWebUser(discord_id=123, username="viewer", global_name=None, avatar_hash=None)

        label = ModWebService._alias_target_label(name_cache=cache, user_id=42, viewer=user)

        self.assertEqual(label, "42")

    def test_alias_known_scopes_includes_configured_app_scopes_without_manager(
        self,
    ) -> None:
        service = ModWebService()

        scopes = service._alias_known_scopes()

        self.assertEqual(
            scopes,
            tuple(sorted((scope.value for scope in config.AppScopes), key=str.casefold)),
        )

    def test_sync_name_cache_with_authority_if_remote_flushes_and_refreshes(
        self,
    ) -> None:
        cache = SimpleNamespace(
            flush_pending_mutations=Mock(return_value=2),
            refresh_from_authority=Mock(return_value=True),
        )

        with (
            patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
            patch.object(
                authority_service,
                "authority_pending_names_path",
                return_value=Path("/tmp/pending-names.jsonl"),
            ),
            patch.object(Path, "exists", return_value=False),
        ):
            ModWebService._sync_name_cache_with_authority_if_remote(name_cache=cast(Any, cache))

        cache.flush_pending_mutations.assert_called_once_with()
        cache.refresh_from_authority.assert_called_once_with()

    def test_sync_name_cache_with_authority_if_remote_async_uses_sync_helper(
        self,
    ) -> None:
        cache = SimpleNamespace()

        with patch.object(ModWebService, "_sync_name_cache_with_authority_if_remote") as sync_mock:
            asyncio.run(ModWebService._sync_name_cache_with_authority_if_remote_async(name_cache=cast(Any, cache)))

        sync_mock.assert_called_once_with(name_cache=cache)

    def test_sync_name_cache_with_authority_if_remote_fails_when_pending_mutations_remain(
        self,
    ) -> None:
        cache = SimpleNamespace(
            flush_pending_mutations=Mock(return_value=1),
            refresh_from_authority=Mock(return_value=True),
        )

        with (
            patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
            patch.object(
                authority_service,
                "authority_pending_names_path",
                return_value=Path("/tmp/pending-names.jsonl"),
            ),
            patch.object(Path, "exists", return_value=True),
        ):
            with self.assertRaisesRegex(RuntimeError, "pending name mutations remain queued"):
                ModWebService._sync_name_cache_with_authority_if_remote(name_cache=cast(Any, cache))

    def test_request_path_preserves_query_string(self) -> None:
        request = SimpleNamespace(
            url=SimpleNamespace(path="/mod-web/mods/minecraft_survival", query="tab=mods&view=configs")
        )

        path = ModWebService._request_path(cast(Any, request))

        self.assertEqual(path, "/mod-web/mods/minecraft_survival?tab=mods&view=configs")


if __name__ == "__main__":
    unittest.main()
