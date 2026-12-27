"""Explicit service dependencies used by app controls."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

from mod_web_auth import ModWebUser
from node_api.app_state import (
    NodeAppActivityProviderEntry,
    NodeAppMutationAction,
    NodeAppMutationRequest,
    NodeAppMutationResult,
    NodeAppRuntimeSummary,
    NodeAppTransitionState,
)
from web_api.workspace_shell import WorkspaceControl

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
type StartStopAction = Literal[NodeAppMutationAction.START, NodeAppMutationAction.STOP]


def start_stop_control(model: RuntimeModel) -> WorkspaceControl:
    """Resolve action, label, colour and availability from the same runtime snapshot."""
    stats = model.app_stats
    if stats is not None:
        if stats.transition_state is NodeAppTransitionState.STARTING:
            return WorkspaceControl(action=None, label="Starting", disabled=True, tone="danger" if stats.running else "primary")
        if stats.transition_state is NodeAppTransitionState.STOPPING:
            return WorkspaceControl(action=None, label="Stopping", disabled=True, tone="danger")
        if stats.running:
            return WorkspaceControl(action="stop", label="Stop", disabled=False, tone="danger")
    if model.app_start_blocked:
        return WorkspaceControl(action=None, label="Blocked", disabled=True, tone="primary")
    return WorkspaceControl(action="start", label="Start", disabled=stats is not None and not stats.enabled, tone="primary")


def kill_disabled(model: RuntimeModel) -> bool:
    stats = model.app_stats
    return stats is None or (not stats.running and stats.transition_state is not NodeAppTransitionState.STARTING)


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
