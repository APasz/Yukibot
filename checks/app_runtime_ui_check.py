from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Literal
from unittest.mock import AsyncMock, Mock, patch

import pytest
from nicegui import ui
from nicegui.elements.button import Button
from nicegui.elements.notification import Notification

from _security import Power_Level
from checks.mod_page_helpers import (
    app_mutation_result,
    app_runtime_summary,
    button_by_text,
    native_ui_client,
    page_context,
    run_with_client,
)
from node_api.app_state import (
    NodeAppMutationAction,
    NodeAppMutationRequest,
    NodeAppMutationResult,
    NodeAppTransitionState,
)
from web_dash.app_runtime import AppRuntimeToolbar
from web_dash.nicegui_protocols import _cast_mod_web_route_ui
from checks.legacy_dashboard import LegacyDashboard as ModWebService
from web_dash.types import ModWebBasePageModel


def _render(
    *, model: ModWebBasePageModel | None = None, refresh: AsyncMock | None = None
) -> tuple[AppRuntimeToolbar, AsyncMock, Mock]:
    page = page_context(_cast_mod_web_route_ui(ui))
    current_model = model if model is not None else replace(page.model, app_stats=app_runtime_summary())
    mutate = AsyncMock(return_value=app_mutation_result(current_model, action=NodeAppMutationAction.START))
    reload = Mock()
    toolbar = AppRuntimeToolbar(
        ui=page.ui,
        model=current_model,
        user=page.user,
        mutate=mutate,
        reload=reload,
        can_control=True,
        can_kill=True,
        refresh=refresh,
    )
    toolbar.render()
    return toolbar, mutate, reload


def test_runtime_snapshots_update_controls_and_clicks_use_the_latest_action() -> None:
    async def check() -> None:
        with native_ui_client() as client, patch.object(ui, "notify") as notify:
            toolbar, mutate, reload = _render()
            start = button_by_text(client, "Start")
            kill = button_by_text(client, "Kill")
            assert start.enabled
            assert not kill.enabled
            latest = replace(
                page_context(_cast_mod_web_route_ui(ui)).model, app_stats=app_runtime_summary(running=True)
            )
            toolbar.apply_runtime_model(latest)
            assert start.text == "Stop"
            assert kill.enabled
            mutate.side_effect = PermissionError("Insufficient access.")
            await toolbar._handle_start_stop_click()
            assert mutate.call_args.kwargs["model"] is latest
            assert mutate.call_args.kwargs["mutation"].action is NodeAppMutationAction.STOP
            assert start.text == "Stop"
            assert start.enabled
            assert kill.enabled
            reload.assert_not_called()
            notification = next(element for element in client.elements.values() if isinstance(element, Notification))
            assert notification.message == "App action failed: Insufficient access."
            assert notification.type == "negative"
            assert not notification.spinner
            notify.assert_not_called()

    asyncio.run(check())


def test_cancelling_an_action_restores_the_latest_runtime_snapshot() -> None:
    async def check() -> None:
        with native_ui_client() as client:
            toolbar, mutate, reload = _render()
            started = asyncio.Event()

            async def wait_for_cancellation(**_kwargs: object) -> None:
                started.set()
                await asyncio.Event().wait()

            mutate.side_effect = wait_for_cancellation

            task = asyncio.create_task(run_with_client(client, toolbar._handle_start_stop_click))
            try:
                await asyncio.wait_for(started.wait(), timeout=1)
                start = button_by_text(client, "Starting...")
                assert not start.enabled
                assert button_by_text(client, "Kill").enabled
                latest = replace(
                    page_context(_cast_mod_web_route_ui(ui)).model, app_stats=app_runtime_summary(running=True)
                )
                toolbar.apply_runtime_model(latest)
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            assert start.text == "Stop"
            assert start.enabled
            assert button_by_text(client, "Kill").enabled
            reload.assert_not_called()

    asyncio.run(check())


def test_success_refreshes_controls_in_place() -> None:
    async def check() -> None:
        with native_ui_client() as client, patch("web_dash.app_runtime._DOWNLOAD_FEEDBACK_DELAY_SECONDS", 0):
            latest = replace(
                page_context(_cast_mod_web_route_ui(ui)).model, app_stats=app_runtime_summary(running=True)
            )
            refresh = AsyncMock(return_value=latest)
            toolbar, mutate, reload = _render(refresh=refresh)
            await toolbar._handle_start_stop_click()
            mutate.assert_awaited_once()
            assert mutate.call_args.kwargs["mutation"].action is NodeAppMutationAction.START
            refresh.assert_awaited_once_with()
            assert button_by_text(client, "Stop").enabled
            assert button_by_text(client, "Kill").enabled
            reload.assert_not_called()

    asyncio.run(check())


def test_transition_snapshots_prevent_another_start_or_stop_request() -> None:
    async def check() -> None:
        with native_ui_client() as client:
            page = page_context(_cast_mod_web_route_ui(ui))
            model = replace(page.model, app_stats=app_runtime_summary(transition=NodeAppTransitionState.STARTING))
            toolbar, mutate, _reload = _render(model=model)
            assert not button_by_text(client, "Starting").enabled
            assert button_by_text(client, "Kill").enabled
            await toolbar._handle_start_stop_click()
            mutate.assert_not_awaited()

    asyncio.run(check())


def test_identical_snapshots_do_not_write_controls_again() -> None:
    async def check() -> None:
        with native_ui_client() as client:
            model = replace(page_context(_cast_mod_web_route_ui(ui)).model, app_stats=app_runtime_summary())
            toolbar, _mutate, _reload = _render(model=model)
            start = button_by_text(client, "Start")
            kill = button_by_text(client, "Kill")
            with (
                patch.object(start, "set_text", wraps=start.set_text) as set_start,
                patch.object(kill, "set_text", wraps=kill.set_text) as set_kill,
            ):
                toolbar.apply_runtime_model(replace(model, app_friendly="Changed elsewhere"))
                set_start.assert_not_called()
                set_kill.assert_not_called()

    asyncio.run(check())


@pytest.mark.parametrize("level", (Power_Level.visitor, Power_Level.user, Power_Level.sudo, Power_Level.root))
def test_page_composition_applies_runtime_permissions(level: Power_Level) -> None:
    async def check() -> None:
        with native_ui_client() as client:
            page = page_context(_cast_mod_web_route_ui(ui))
            model = replace(page.model, app_stats=app_runtime_summary())
            service = ModWebService()
            with patch.object(service, "_user_has_level", side_effect=lambda _user, required: required <= level):
                binding = service._render_global_app_toolbar(
                    ui=page.ui, model=model, user=page.user, poll_runtime_model=False
                )
            buttons = {element.text for element in client.elements.values() if isinstance(element, Button)}
            assert ("Start" in buttons) is (level >= Power_Level.user)
            assert ("Kill" in buttons) is (level >= Power_Level.sudo)
            assert (binding.apply_runtime_model is not None) is (level >= Power_Level.user)

    asyncio.run(check())


@pytest.mark.parametrize(
    "action", (NodeAppMutationAction.START, NodeAppMutationAction.STOP, NodeAppMutationAction.KILL)
)
def test_queued_duplicate_clicks_do_not_submit_another_request(action: NodeAppMutationAction) -> None:
    async def check() -> None:
        with native_ui_client() as client, patch("web_dash.app_runtime._DOWNLOAD_FEEDBACK_DELAY_SECONDS", 0):
            model = replace(
                page_context(_cast_mod_web_route_ui(ui)).model,
                app_stats=app_runtime_summary(running=action is not NodeAppMutationAction.START),
            )
            toolbar, mutate, _reload = _render(model=model)
            started = asyncio.Event()
            release = asyncio.Event()

            async def blocked_mutation(**_kwargs: object) -> NodeAppMutationResult:
                started.set()
                await release.wait()
                return app_mutation_result(model, action=action)

            mutate.side_effect = blocked_mutation
            click = (
                toolbar._handle_kill_click if action is NodeAppMutationAction.KILL else toolbar._handle_start_stop_click
            )
            first = asyncio.create_task(run_with_client(client, click))
            second: asyncio.Task[None] | None = None
            try:
                await asyncio.wait_for(started.wait(), timeout=1)
                second = asyncio.create_task(run_with_client(client, click))
                await asyncio.sleep(0)
                assert mutate.await_count == 1
            finally:
                release.set()
                await first
                if second is not None:
                    await second

    asyncio.run(check())


def test_live_snapshots_do_not_reenable_a_pending_start_stop_request() -> None:
    async def check() -> None:
        with native_ui_client() as client, patch("web_dash.app_runtime._DOWNLOAD_FEEDBACK_DELAY_SECONDS", 0):
            model = replace(page_context(_cast_mod_web_route_ui(ui)).model, app_stats=app_runtime_summary())
            toolbar, mutate, _reload = _render(model=model)
            start = button_by_text(client, "Start")
            entered = asyncio.Event()
            release = asyncio.Event()

            async def blocked_mutation(**_kwargs: object) -> NodeAppMutationResult:
                entered.set()
                await release.wait()
                return app_mutation_result(model, action=NodeAppMutationAction.START)

            mutate.side_effect = blocked_mutation
            task = asyncio.create_task(run_with_client(client, toolbar._handle_start_stop_click))
            try:
                await asyncio.wait_for(entered.wait(), timeout=1)
                toolbar.apply_runtime_model(replace(model, app_stats=app_runtime_summary(running=True)))
                assert start.text == "Starting..."
                assert not start.enabled
                assert button_by_text(client, "Kill").enabled
            finally:
                release.set()
                await task
            assert start.text == "Stop"
            assert start.enabled

    asyncio.run(check())


@pytest.mark.parametrize("phase", ("feedback", "refresh"))
def test_cancellation_after_acceptance_restores_the_controls(phase: Literal["feedback", "refresh"]) -> None:
    async def check() -> None:
        with (
            native_ui_client() as client,
            patch("web_dash.app_runtime._DOWNLOAD_FEEDBACK_DELAY_SECONDS", 10 if phase == "feedback" else 0),
        ):
            model = replace(page_context(_cast_mod_web_route_ui(ui)).model, app_stats=app_runtime_summary())
            reached_phase = asyncio.Event()

            async def accepted(**_kwargs: object) -> NodeAppMutationResult:
                if phase == "feedback":
                    reached_phase.set()
                return app_mutation_result(model, action=NodeAppMutationAction.START)

            async def waiting_refresh() -> ModWebBasePageModel:
                reached_phase.set()
                await asyncio.Event().wait()
                return model

            toolbar, mutate, reload = _render(model=model, refresh=AsyncMock(side_effect=waiting_refresh))
            mutate.side_effect = accepted
            start = button_by_text(client, "Start")
            task = asyncio.create_task(run_with_client(client, toolbar._handle_start_stop_click))
            try:
                await asyncio.wait_for(reached_phase.wait(), timeout=1)
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            assert start.text == "Start"
            assert start.enabled
            assert not button_by_text(client, "Kill").enabled
            reload.assert_not_called()

    asyncio.run(check())


def test_failed_followup_refresh_restores_the_controls() -> None:
    async def check() -> None:
        with native_ui_client() as client, patch("web_dash.app_runtime._DOWNLOAD_FEEDBACK_DELAY_SECONDS", 0):
            refresh = AsyncMock(side_effect=RuntimeError("Node unavailable."))
            toolbar, _mutate, reload = _render(refresh=refresh)
            start = button_by_text(client, "Start")
            await toolbar._handle_start_stop_click()
            assert start.text == "Start"
            assert start.enabled
            assert not button_by_text(client, "Kill").enabled
            reload.assert_not_called()

    asyncio.run(check())


def test_followup_refresh_does_not_overwrite_a_newer_live_snapshot() -> None:
    async def check() -> None:
        with native_ui_client() as client, patch("web_dash.app_runtime._DOWNLOAD_FEEDBACK_DELAY_SECONDS", 0):
            stale = replace(page_context(_cast_mod_web_route_ui(ui)).model, app_stats=app_runtime_summary())
            entered = asyncio.Event()
            release = asyncio.Event()

            async def delayed_refresh() -> ModWebBasePageModel:
                entered.set()
                await release.wait()
                return stale

            toolbar, _mutate, _reload = _render(model=stale, refresh=AsyncMock(side_effect=delayed_refresh))
            task = asyncio.create_task(run_with_client(client, toolbar._handle_start_stop_click))
            try:
                await asyncio.wait_for(entered.wait(), timeout=1)
                toolbar.apply_runtime_model(replace(stale, app_stats=app_runtime_summary(running=True)))
            finally:
                release.set()
                await task
            assert button_by_text(client, "Stop").enabled
            assert button_by_text(client, "Kill").enabled

    asyncio.run(check())


def test_kill_remains_available_during_a_pending_start() -> None:
    async def check() -> None:
        with native_ui_client() as client, patch("web_dash.app_runtime._DOWNLOAD_FEEDBACK_DELAY_SECONDS", 0):
            model = replace(page_context(_cast_mod_web_route_ui(ui)).model, app_stats=app_runtime_summary())
            toolbar, mutate, _reload = _render(model=model)
            entered = asyncio.Event()
            release = asyncio.Event()

            async def accept_request(*, mutation: NodeAppMutationRequest, **_kwargs: object) -> NodeAppMutationResult:
                if mutation.action is NodeAppMutationAction.START:
                    entered.set()
                    await release.wait()
                return app_mutation_result(model, action=mutation.action)

            mutate.side_effect = accept_request
            task = asyncio.create_task(run_with_client(client, toolbar._handle_start_stop_click))
            try:
                await asyncio.wait_for(entered.wait(), timeout=1)
                await toolbar._handle_kill_click()
                assert [call.kwargs["mutation"].action for call in mutate.await_args_list] == [
                    NodeAppMutationAction.START,
                    NodeAppMutationAction.KILL,
                ]
                assert not button_by_text(client, "Starting...").enabled
            finally:
                release.set()
                await task

    asyncio.run(check())


def test_accepted_runtime_snapshot_survives_a_failed_followup_refresh() -> None:
    async def check() -> None:
        with native_ui_client() as client, patch("web_dash.app_runtime._DOWNLOAD_FEEDBACK_DELAY_SECONDS", 0):
            model = replace(page_context(_cast_mod_web_route_ui(ui)).model, app_stats=app_runtime_summary())
            toolbar, mutate, _reload = _render(
                model=model, refresh=AsyncMock(side_effect=RuntimeError("Node unavailable."))
            )
            mutate.return_value = replace(
                app_mutation_result(model, action=NodeAppMutationAction.START),
                app_stats=app_runtime_summary(transition=NodeAppTransitionState.STARTING),
            )
            await toolbar._handle_start_stop_click()
            assert not button_by_text(client, "Starting").enabled
            assert button_by_text(client, "Kill").enabled

    asyncio.run(check())
