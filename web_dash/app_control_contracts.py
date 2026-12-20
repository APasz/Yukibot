"""Explicit service dependencies used by app controls."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from mod_web_auth import ModWebUser
from node_api.app_state import (
    NodeAppActivityProviderEntry,
    NodeAppMutationRequest,
    NodeAppMutationResult,
    NodeAppRuntimeSummary,
)

from .constants import _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS
from .types import ModWebBasePageModel

if TYPE_CHECKING:
    from nicegui.elements.button import Button


@dataclass(frozen=True, slots=True)
class RuntimeState:
    app_stats: NodeAppRuntimeSummary
    app_start_blocked: bool

    @property
    def activity_providers(self) -> tuple[NodeAppActivityProviderEntry, ...]:
        return self.app_stats.activity_providers


type RuntimeModel = RuntimeState | ModWebBasePageModel


class AppMutationHandler(Protocol):
    async def __call__(
        self,
        *,
        model: ModWebBasePageModel,
        mutation: NodeAppMutationRequest,
        user: ModWebUser,
        timeout_seconds: float = _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
    ) -> NodeAppMutationResult: ...


class LoadingButtonHandler(Protocol):
    async def __call__(self, *, button: Button, action: Callable[[], Awaitable[None]]) -> None: ...
