"""Runtime control state and interactions for one app toolbar."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Literal

from apps._updater import AppUpdateOperationKind
from mod_web_auth import ModWebUser
from node_api.app_state import (
    NodeAppActionRequest,
    NodeAppMutationAction,
    NodeAppRuntimeSummary,
    NodeAppTransitionState,
)
from web_api.workspace_shell import WorkspaceAction

from .app_control_contracts import AppMutationHandler
from .constants import _DOWNLOAD_FEEDBACK_DELAY_SECONDS, log
from .nicegui_protocols import ModWebUi
from .notifications import dismiss_operation_notification, finish_operation_notification, start_operation_notification
from .types import ModWebBasePageModel, _ModWebStartStopControlState, _ModWebKillControlState

if TYPE_CHECKING:
    from nicegui.elements.button import Button
    from nicegui.elements.notification import Notification


type _StartStopAction = Literal[NodeAppMutationAction.START, NodeAppMutationAction.STOP]
type _RuntimeAction = _StartStopAction | Literal[NodeAppMutationAction.KILL]

_PENDING_ACTION_LABELS: Mapping[NodeAppMutationAction, str] = {
    NodeAppMutationAction.START: "Starting...",
    NodeAppMutationAction.STOP: "Stopping...",
    NodeAppMutationAction.KILL: "Killing...",
    NodeAppMutationAction.UPDATE: "Updating...",
    NodeAppMutationAction.VERIFY: f"{AppUpdateOperationKind.VERIFY.display_label} in progress...",
}


class AppRuntimeToolbar:
    """Own rendered controls and apply runtime snapshots without rebuilding them."""

    def __init__(
        self,
        *,
        ui: ModWebUi,
        model: ModWebBasePageModel,
        user: ModWebUser,
        mutate: AppMutationHandler,
        reload: Callable[[], None],
        can_control: bool,
        can_kill: bool,
        refresh: Callable[[], Awaitable[ModWebBasePageModel]] | None = None,
        on_state_change: Callable[
            [
                ModWebBasePageModel,
                _ModWebStartStopControlState | None,
                _ModWebKillControlState | None,
            ],
            None,
        ]
        | None = None,
    ) -> None:
        self._ui = ui
        self._model = model
        self._user = user
        self._mutate = mutate
        self._reload = reload
        self._can_control = can_control
        self._can_kill = can_kill
        self._refresh = refresh
        self._on_state_change = on_state_change
        self._start_stop_button: Button | None = None
        self._kill_button: Button | None = None
        self._current_start_stop_state: _ModWebStartStopControlState | None = None
        self._current_kill_state: _ModWebKillControlState | None = None
        self._pending_start_stop_action: _StartStopAction | None = None
        self._kill_pending = False

    @staticmethod
    def _set_button_disabled(*, button: Button, disabled: bool) -> None:
        if disabled:
            button.disable()
            return
        button.enable()

    def apply_runtime_model(
        self, runtime_model: ModWebBasePageModel, *, force: bool = False
    ) -> None:
        self._model = runtime_model
        if self._can_control and self._start_stop_button is not None:
            next_start_stop_state = self._start_stop_control_state(
                runtime_model, pending_action=self._pending_start_stop_action
            )
            if force or next_start_stop_state != self._current_start_stop_state:
                self._start_stop_button.set_text(next_start_stop_state.label)
                self._start_stop_button.classes(
                    replace=next_start_stop_state.button_classes
                )
                self._set_button_disabled(
                    button=self._start_stop_button,
                    disabled=next_start_stop_state.disabled,
                )
                self._current_start_stop_state = next_start_stop_state
        if self._can_kill and self._kill_button is not None:
            next_kill_state = self._kill_control_state(
                runtime_model,
                start_pending=self._pending_start_stop_action
                is NodeAppMutationAction.START,
                kill_pending=self._kill_pending,
            )
            if force or next_kill_state != self._current_kill_state:
                self._kill_button.set_text(next_kill_state.label)
                self._kill_button.classes(
                    replace="mod-list-button danger mod-toolbar-button"
                )
                self._set_button_disabled(
                    button=self._kill_button, disabled=next_kill_state.disabled
                )
                self._current_kill_state = next_kill_state
        if self._on_state_change is not None:
            self._on_state_change(
                self._model, self._current_start_stop_state, self._current_kill_state
            )

    async def _run_app_action(self, action: _RuntimeAction) -> None:
        if action is NodeAppMutationAction.KILL:
            if not self._can_kill or self._kill_pending:
                return
            self._kill_pending = True
        else:
            if not self._can_control or self._pending_start_stop_action is not None:
                return
            self._pending_start_stop_action = action
        notification: Notification | None = None
        try:
            self.apply_runtime_model(self._model)
            pending_message = self._app_action_pending_message(action, self._model.app_friendly)
            request_model = self._model
            try:
                if pending_message is not None:
                    notification = start_operation_notification(ui=self._ui, message=pending_message)
                result = await self._mutate(
                    model=request_model, mutation=NodeAppActionRequest(action=action), user=self._user
                )
            except Exception as error:
                log.warning(
                    "App mutation failed: node=%s app=%s action=%s error=%s",
                    request_model.node_name,
                    request_model.app_name,
                    action.value,
                    error,
                )
                finish_operation_notification(
                    ui=self._ui, notification=notification, message=f"App action failed: {error}", tone="negative"
                )
                return
            if result.app_stats is not None and self._model is request_model:
                self._model = replace(request_model, app_stats=result.app_stats)
            completion_message = self._app_action_completion_message(
                pending_message=pending_message, result_message=result.message
            )
            finish_operation_notification(
                ui=self._ui,
                notification=notification,
                message=result.message,
                tone="info" if completion_message is None else "positive",
            )
            await asyncio.sleep(_DOWNLOAD_FEEDBACK_DELAY_SECONDS)
            if self._refresh is not None:
                refresh_model = self._model
                try:
                    refreshed_model = await self._refresh()
                except Exception as error:
                    log.warning(
                        "App runtime refresh failed after action: node=%s app=%s action=%s error=%s",
                        self._model.node_name,
                        self._model.app_name,
                        action.value,
                        error,
                    )
                else:
                    # A live snapshot received during the fetch takes precedence over its response.
                    if self._model is refresh_model:
                        self._model = refreshed_model
                return
            self._reload()
        except asyncio.CancelledError:
            dismiss_operation_notification(notification)
            raise
        finally:
            if action is NodeAppMutationAction.KILL:
                self._kill_pending = False
            else:
                self._pending_start_stop_action = None
            self.apply_runtime_model(self._model)

    async def _handle_start_stop_click(self, _: object | None = None) -> None:
        state = self._current_start_stop_state
        if state is None or state.disabled or state.action is None:
            return
        await self._run_app_action(state.action)

    async def _handle_kill_click(self, _: object | None = None) -> None:
        state = self._current_kill_state
        if state is None or state.disabled:
            return
        await self._run_app_action(NodeAppMutationAction.KILL)

    def render(self) -> None:
        with self._ui.column().classes("mod-hero-toolbar w-full mod-select-form"):
            with self._ui.row().classes("mod-list-toolbar mod-hero-toolbar-surface w-full"):
                with self._ui.row().classes("mod-list-actions"):
                    if self._can_control:
                        self._start_stop_button = self._ui.button(
                            "",
                            on_click=self._handle_start_stop_click,
                        ).classes("mod-list-button mod-toolbar-button").props(
                            f"data-workspace-action={WorkspaceAction.START_STOP.value}"
                        )
                    if self._can_kill:
                        self._kill_button = self._ui.button(
                            "",
                            on_click=self._handle_kill_click,
                        ).classes("mod-list-button danger mod-toolbar-button").props(
                            f"data-workspace-action={WorkspaceAction.KILL.value}"
                        )
        self.apply_runtime_model(self._model, force=True)

    @staticmethod
    def _app_start_stop_action(
        model: ModWebBasePageModel,
    ) -> _StartStopAction | None:
        app_stats: NodeAppRuntimeSummary | None = model.app_stats
        if app_stats is not None and app_stats.transition_state is not NodeAppTransitionState.NONE:
            return None
        if app_stats is not None and app_stats.running:
            return NodeAppMutationAction.STOP
        if model.app_start_blocked:
            return None
        return NodeAppMutationAction.START

    @staticmethod
    def _app_start_stop_label(model: ModWebBasePageModel) -> str:
        app_stats: NodeAppRuntimeSummary | None = model.app_stats
        if app_stats is not None:
            if app_stats.transition_state is NodeAppTransitionState.STARTING:
                return "Starting"
            if app_stats.transition_state is NodeAppTransitionState.STOPPING:
                return "Stopping"
        if app_stats is not None and app_stats.running:
            return "Stop"
        if model.app_start_blocked:
            return "Blocked"
        return "Start"

    @staticmethod
    def _app_start_stop_button_classes(model: ModWebBasePageModel) -> str:
        app_stats: NodeAppRuntimeSummary | None = model.app_stats
        if app_stats is not None:
            if app_stats.transition_state is NodeAppTransitionState.STARTING:
                return "mod-list-button state-open"
            if app_stats.transition_state is NodeAppTransitionState.STOPPING:
                return "mod-list-button danger"
        if app_stats is not None and app_stats.running:
            return "mod-list-button danger"
        if model.app_start_blocked:
            return "mod-list-button state-blocked"
        return "mod-list-button state-enabled"

    @staticmethod
    def _app_start_stop_disabled(model: ModWebBasePageModel) -> bool:
        app_stats: NodeAppRuntimeSummary | None = model.app_stats
        if app_stats is not None and app_stats.transition_state is not NodeAppTransitionState.NONE:
            return True
        if app_stats is not None and app_stats.running:
            return False
        if model.app_start_blocked:
            return True
        return app_stats is not None and not app_stats.enabled

    @staticmethod
    def _app_kill_disabled(model: ModWebBasePageModel) -> bool:
        app_stats: NodeAppRuntimeSummary | None = model.app_stats
        if app_stats is not None and app_stats.running:
            return False
        if app_stats is not None and app_stats.transition_state is NodeAppTransitionState.STARTING:
            return False
        return True

    @classmethod
    def _start_stop_control_state(
        cls, model: ModWebBasePageModel, *, pending_action: _StartStopAction | None = None
    ) -> _ModWebStartStopControlState:
        return _ModWebStartStopControlState(
            label=cls._app_start_stop_label(model)
            if pending_action is None
            else _PENDING_ACTION_LABELS[pending_action],
            button_classes=f"{cls._app_start_stop_button_classes(model)} mod-toolbar-button",
            disabled=pending_action is not None or cls._app_start_stop_disabled(model),
            action=cls._app_start_stop_action(model) if pending_action is None else None,
        )

    @classmethod
    def _kill_control_state(
        cls, model: ModWebBasePageModel, *, start_pending: bool = False, kill_pending: bool = False
    ) -> _ModWebKillControlState:
        return _ModWebKillControlState(
            label=_PENDING_ACTION_LABELS[NodeAppMutationAction.KILL] if kill_pending else "Kill",
            disabled=kill_pending or (not start_pending and cls._app_kill_disabled(model)),
        )

    @staticmethod
    def _app_action_pending_label(action: NodeAppMutationAction) -> str | None:
        return _PENDING_ACTION_LABELS.get(action)

    @classmethod
    def _app_action_pending_message(cls, action: NodeAppMutationAction, app_friendly: str) -> str | None:
        if action is NodeAppMutationAction.START:
            return f"Start requested for {app_friendly}."
        if action is NodeAppMutationAction.STOP:
            return f"Stop requested for {app_friendly}."
        if action is NodeAppMutationAction.KILL:
            return f"Kill requested for {app_friendly}."
        if action is NodeAppMutationAction.UPDATE:
            return f"Update requested for {app_friendly}."
        if action is NodeAppMutationAction.VERIFY:
            return f"{AppUpdateOperationKind.VERIFY.display_label} requested for {app_friendly}."
        return None

    @staticmethod
    def _app_action_completion_message(*, pending_message: str | None, result_message: str) -> str | None:
        if result_message == pending_message:
            return None
        return result_message
