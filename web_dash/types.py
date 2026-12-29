from __future__ import annotations

from dataclasses import dataclass, field

from _security import Power_Level
from chat_hub import ChatEvent
from node_api.app_state import NodeAppRuntimeSummary
from node_api.chat import NodeChatRoomSnapshot
from node_api.console import NodeConsoleStdoutSnapshot
from node_api.route_contracts import DiscordServiceState
from web_api.workspace_shell import ConsoleConnection

from .constants import _PORTAL_HEALTH_PATH


class RemoteNodeCircuitOpenError(RuntimeError):
    def __init__(self, *, node_name: str, retry_after_seconds: float) -> None:
        self.node_name = node_name
        self.retry_after_seconds = retry_after_seconds
        super().__init__(f"Remote node {node_name!r} is temporarily unavailable; retry shortly.")


@dataclass(frozen=True, slots=True)
class ModWebConsoleStdoutUpdate:
    connection: ConsoleConnection
    snapshot: NodeConsoleStdoutSnapshot | None


@dataclass(slots=True)
class RemoteNodeCircuitState:
    retry_after_seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class _ModWebLoginAdministrator:
    user_id: int
    display_name: str
    level: Power_Level
    avatar_hash: str | None


@dataclass(frozen=True, slots=True)
class _ModWebChatPanelSignal:
    chat_changed: bool = False
    runtime_changed: bool = False
    snapshot: NodeChatRoomSnapshot | None = None
    app_stats: NodeAppRuntimeSummary | None = None
    events: tuple[ChatEvent, ...] = ()
    revision: int = 0

    def __post_init__(self) -> None:
        if not self.chat_changed and not self.runtime_changed:
            raise ValueError("Chat panel signal must refresh chat or runtime state.")
        if self.snapshot is not None and not self.chat_changed:
            raise ValueError("Chat panel signal snapshot requires chat refresh.")
        if self.events and not self.chat_changed:
            raise ValueError("Chat panel signal deltas require chat refresh.")
        if self.app_stats is not None and not self.runtime_changed:
            raise ValueError("Chat panel signal runtime payload requires runtime refresh.")

    @classmethod
    def chat(
        cls,
        *,
        snapshot: NodeChatRoomSnapshot | None = None,
        events: tuple[ChatEvent, ...] = (),
    ) -> "_ModWebChatPanelSignal":
        return cls(chat_changed=True, snapshot=snapshot, events=events)

    @classmethod
    def runtime(cls, *, app_stats: NodeAppRuntimeSummary | None = None) -> "_ModWebChatPanelSignal":
        return cls(runtime_changed=True, app_stats=app_stats)

    @classmethod
    def both(
        cls,
        *,
        snapshot: NodeChatRoomSnapshot | None = None,
        app_stats: NodeAppRuntimeSummary | None = None,
        events: tuple[ChatEvent, ...] = (),
    ) -> "_ModWebChatPanelSignal":
        return cls(
            chat_changed=True,
            runtime_changed=True,
            snapshot=snapshot,
            app_stats=app_stats,
            events=events,
        )


@dataclass(frozen=True, slots=True)
class RemoteChatBrokerEvent:
    signal: _ModWebChatPanelSignal | None = None
    stream_healthy: bool | None = None

    def __post_init__(self) -> None:
        if self.signal is None and self.stream_healthy is None:
            raise ValueError("Remote chat broker events require a signal or health state.")


@dataclass(frozen=True, slots=True)
class ModWebNodeLink:
    node_name: str
    label: str
    url: str
    api_base_url: str
    api_url: str
    is_current: bool
    latency_probe_url: str | None = field(default=None, kw_only=True)

    def browser_probe_url(self, *, is_portal: bool) -> str | None:
        """Only the local Portal uses a loopback API that the browser cannot reach."""
        return _PORTAL_HEALTH_PATH if self.is_current and is_portal else self.latency_probe_url


@dataclass(frozen=True, slots=True)
class ModWebNodeStatus:
    node: ModWebNodeLink
    alive: bool
    detail: str | None = None
    latency_ms: int | None = None
    discord_service_state: DiscordServiceState | None = None
