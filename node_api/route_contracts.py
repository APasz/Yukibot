"""Shared contracts for independently registered node API route domains."""

from __future__ import annotations

import enum
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Protocol, TypeAlias, TypeVar

from fastapi import HTTPException, Request, WebSocket, WebSocketException

from _json_data import MAX_SAFE_INTEGER
from node_auth import NodeApiScope

if TYPE_CHECKING:
    from _security import Power_Level
    from .request_auth import NodeRequestContext


HttpExceptionFactory: TypeAlias = Callable[[int, str], Exception]
_DiscordHealthEnum = TypeVar("_DiscordHealthEnum", bound=enum.StrEnum)
NODE_DISCORD_HEARTBEAT_LATENCY_HEADER: str = "X-Yukibot-Discord-Latency-Ms"
NODE_DISCORD_SERVICE_STATE_HEADER: str = "X-Yukibot-Discord-Service-State"
BANDWIDTH_COOLDOWN_HEADER: str = "X-Yukibot-Bandwidth-Cooldown-Seconds"
PORTAL_NODE_LATENCY_REFRESH_INTERVAL_SECONDS: float = 15.0
NODE_LATENCY_TIMEOUT_SECONDS = 4.0
NODE_LATENCY_WARMUP = True
NODE_LATENCY_WARNING_MS = 500
_MAX_HEADER_DIGITS = len(str(MAX_SAFE_INTEGER))


def node_ping_url(base_url: str) -> str:
    return f"{base_url.rstrip('/')}/ping"


def heartbeat_latency_ms(seconds: float) -> int | None:
    """Return the gateway reading only if browsers can represent it in milliseconds."""
    milliseconds = seconds * 1000
    return round(milliseconds) if 0 <= milliseconds <= MAX_SAFE_INTEGER else None


def unsigned_header_integer(raw: str | None) -> int | None:
    """Read an unsigned decimal header that browsers can represent exactly."""
    if not raw or len(raw) > _MAX_HEADER_DIGITS or not raw.isascii() or not raw.isdecimal():
        return None
    value = int(raw)
    return value if value <= MAX_SAFE_INTEGER else None


def discord_latency_from_headers(headers: Mapping[str, str]) -> int | None:
    return unsigned_header_integer(headers.get(NODE_DISCORD_HEARTBEAT_LATENCY_HEADER))


def high_node_latency(latency_ms: int | None) -> bool:
    return latency_ms is not None and latency_ms >= NODE_LATENCY_WARNING_MS


class DiscordServiceState(enum.StrEnum):
    """Discord command and gateway readiness reported by a bot node."""

    STARTING = "starting"
    COMMANDS_READY = "commands_ready"
    READY = "ready"
    DEGRADED = "degraded"
    GATEWAY_DEGRADED = "gateway_degraded"
    FAILED = "failed"

    @classmethod
    def from_headers(cls, headers: Mapping[str, str]) -> DiscordServiceState | None:
        raw = headers.get(NODE_DISCORD_SERVICE_STATE_HEADER)
        try:
            return cls(raw) if raw is not None else None
        except ValueError:
            return None


class DiscordHealthComponentState(enum.StrEnum):
    """Readiness of one independently observed Discord component."""

    UNKNOWN = "unknown"
    STARTING = "starting"
    READY = "ready"
    DEGRADED = "degraded"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class DiscordHealthSnapshot:
    """Detailed Discord health observation projected to ``service_state`` for clients."""

    service_state: DiscordServiceState
    command_state: DiscordHealthComponentState
    gateway_state: DiscordHealthComponentState
    rest_state: DiscordHealthComponentState
    state_changed_at: datetime
    last_rest_success_at: datetime | None
    last_rest_failure_at: datetime | None
    next_retry_at: datetime | None
    last_error: str | None
    gateway_latency_ms: int | None
    reconnecting_shard_ids: tuple[int, ...]

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> "DiscordHealthSnapshot":
        def _required_enum(
            field_name: str,
            enum_type: type[_DiscordHealthEnum],
        ) -> _DiscordHealthEnum:
            value = payload.get(field_name)
            if not isinstance(value, str):
                raise ValueError(f"Discord health {field_name} is invalid.")
            try:
                return enum_type(value)
            except ValueError as xcp:
                raise ValueError(f"Discord health {field_name} is invalid.") from xcp

        def _optional_datetime(field_name: str) -> datetime | None:
            value = payload.get(field_name)
            if value is None:
                return None
            if not isinstance(value, str):
                raise ValueError(f"Discord health {field_name} is invalid.")
            try:
                parsed = datetime.fromisoformat(value)
            except ValueError as xcp:
                raise ValueError(f"Discord health {field_name} is invalid.") from xcp
            if parsed.tzinfo is None:
                raise ValueError(f"Discord health {field_name} must include a timezone.")
            return parsed

        raw_latency = payload.get("gateway_latency_ms")
        if raw_latency is not None and (
            isinstance(raw_latency, bool) or not isinstance(raw_latency, int) or not 0 <= raw_latency <= MAX_SAFE_INTEGER
        ):
            raise ValueError("Discord health gateway_latency_ms is invalid.")
        raw_error = payload.get("last_error")
        if raw_error is not None and not isinstance(raw_error, str):
            raise ValueError("Discord health last_error is invalid.")
        raw_reconnecting_shard_ids = payload.get("reconnecting_shard_ids")
        if not isinstance(raw_reconnecting_shard_ids, Sequence) or isinstance(raw_reconnecting_shard_ids, str | bytes):
            raise ValueError("Discord health reconnecting_shard_ids is invalid.")
        reconnecting_shard_ids: list[int] = []
        for raw_shard_id in raw_reconnecting_shard_ids:
            if isinstance(raw_shard_id, bool) or not isinstance(raw_shard_id, int) or raw_shard_id < 0:
                raise ValueError("Discord health reconnecting_shard_ids is invalid.")
            reconnecting_shard_ids.append(raw_shard_id)
        if len(reconnecting_shard_ids) != len(set(reconnecting_shard_ids)):
            raise ValueError("Discord health reconnecting_shard_ids must be unique.")

        state_changed_at = _optional_datetime("state_changed_at")
        if state_changed_at is None:
            raise ValueError("Discord health state_changed_at is invalid.")
        return cls(
            service_state=_required_enum("state", DiscordServiceState),
            command_state=_required_enum("command_state", DiscordHealthComponentState),
            gateway_state=_required_enum("gateway_state", DiscordHealthComponentState),
            rest_state=_required_enum("rest_state", DiscordHealthComponentState),
            state_changed_at=state_changed_at,
            last_rest_success_at=_optional_datetime("last_rest_success_at"),
            last_rest_failure_at=_optional_datetime("last_rest_failure_at"),
            next_retry_at=_optional_datetime("next_retry_at"),
            last_error=raw_error,
            gateway_latency_ms=raw_latency,
            reconnecting_shard_ids=tuple(reconnecting_shard_ids),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "state": self.service_state.value,
            "command_state": self.command_state.value,
            "gateway_state": self.gateway_state.value,
            "rest_state": self.rest_state.value,
            "state_changed_at": self.state_changed_at.isoformat(),
            "last_rest_success_at": (
                self.last_rest_success_at.isoformat() if self.last_rest_success_at is not None else None
            ),
            "last_rest_failure_at": (
                self.last_rest_failure_at.isoformat() if self.last_rest_failure_at is not None else None
            ),
            "next_retry_at": self.next_retry_at.isoformat() if self.next_retry_at is not None else None,
            "last_error": self.last_error,
            "gateway_latency_ms": self.gateway_latency_ms,
            "reconnecting_shard_ids": self.reconnecting_shard_ids,
        }


class MappingResponse(Protocol):
    """A domain response that can be encoded for the HTTP API."""

    def to_mapping(self) -> dict[str, object]: ...


class NodeAuthenticatedRouteService(Protocol):
    """Public request-authentication operations used by node API route registrars."""

    @property
    def node_name(self) -> str: ...

    def require_access(
        self,
        request: Request,
        access_token: str | None,
        *,
        app_name: str | None,
        scopes: tuple[NodeApiScope, ...],
        token_node_names: Sequence[str] | None = None,
    ) -> NodeRequestContext: ...

    def with_current_web_user(
        self,
        context: NodeRequestContext,
        request: Request,
    ) -> NodeRequestContext: ...

    def require_actor(self, context: NodeRequestContext) -> NodeRequestContext: ...

    def resolve_actor_if_available(
        self, context: NodeRequestContext
    ) -> NodeRequestContext: ...

    async def require_actor_level(
        self,
        context: NodeRequestContext,
        required_level: Power_Level,
    ) -> NodeRequestContext: ...

    def require_websocket_token_access(
        self,
        *,
        websocket: WebSocket,
        access_token: str | None,
        app_name: str | None,
        scopes: tuple[NodeApiScope, ...],
    ) -> NodeRequestContext: ...

    @staticmethod
    def websocket_exception_from_http(error: HTTPException) -> WebSocketException: ...
