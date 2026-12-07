from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Literal
from unittest.mock import AsyncMock, Mock, patch

import pytest
from nicegui import Client, ui
from nicegui.elements.button import Button
from nicegui.elements.checkbox import Checkbox
from nicegui.elements.dialog import Dialog
from nicegui.elements.input import Input
from nicegui.elements.select import Select

from _security import Power_Level
from apps._steam import SteamGameServerLoginTokenStatus
from checks.mod_page_helpers import (
    app_mutation_result,
    app_runtime_summary,
    button_by_text,
    native_ui_client,
    page_context,
    run_with_client,
)
from node_api.app_state import (
    NodeAppActivityProviderEntry,
    NodeAppDetailsRequest,
    NodeAppMutationAction,
    NodeAppMutationResult,
    NodeAppResourcePointSummary,
)
from web_dash.actions import ModWebActionsMixin
from web_dash.app_properties import AppPropertiesSection
from web_dash.links import mod_web_node_path
from web_dash.nicegui_protocols import _cast_mod_web_route_ui
from web_dash.service import ModWebService
from web_dash.types import ModWebBasePageModel


def _render(
    *, model: ModWebBasePageModel | None = None, root: bool = False
) -> tuple[AppPropertiesSection, AsyncMock, Mock]:
    page = page_context(_cast_mod_web_route_ui(ui))
    current_model = model if model is not None else replace(page.model, steam_update_supported=False)
    mutate = AsyncMock(return_value=app_mutation_result(current_model))
    reload = Mock()
    section = AppPropertiesSection(
        ui=page.ui,
        model=current_model,
        user=page.user,
        mutate=mutate,
        with_loading_button=ModWebActionsMixin._run_with_loading_button,
        reload=reload,
        can_edit_app_details=True,
        can_manage_app_state=True,
        can_delete_instance=root,
        can_manage_steam_game_server_login_token=root,
        card_classes="mod-card",
    )
    section.render()
    return section, mutate, reload


def _input(client: Client, label: str) -> Input:
    return next(
        element for element in client.elements.values() if isinstance(element, Input) and element.label == label
    )


def test_save_builds_typed_request_and_keeps_startup_inheritance() -> None:
    async def check() -> None:
        with native_ui_client() as client, patch.object(ui, "notify") as notify:
            model = replace(
                page_context(_cast_mod_web_route_ui(ui)).model,
                steam_update_supported=False,
                relay_notice_player_session=False,
                activity_providers=(
                    NodeAppActivityProviderEntry(provider_id="day", label="Day Counter", enabled=False),
                ),
            )
            section, mutate, reload = _render(model=model)
            for label, value in (
                ("Friendly name", "  Draft Alpha  "),
                ("Shared instance notes", "  Draft notes  "),
                ("Running CPU", "3"),
                ("Running RAM", "5"),
                ("Startup CPU", "0"),
                ("Startup RAM", "8"),
            ):
                _input(client, label).set_value(value)
            await section._handle_property_save()
            mutation = mutate.call_args.kwargs["mutation"]
            assert isinstance(mutation, NodeAppDetailsRequest)
            assert mutation.friendly_name == "Draft Alpha"
            assert mutation.notes == "Draft notes"
            assert (mutation.running_cpu_points, mutation.running_ram_points) == (3, 5)
            assert (mutation.startup_cpu_points, mutation.startup_ram_points) == (None, 8)
            assert mutation.relay_notice_player_session is False
            assert mutation.relay_notice_player_death is None
            assert mutation.disabled_activity_provider_ids == ("day",)
            assert mutation.steam_update_enabled is None
            assert "loading" not in button_by_text(client, "Save")._props
            notify.assert_called_once_with("Saved.", type="positive")
            reload.assert_called_once_with()

    asyncio.run(check())


@pytest.mark.parametrize(
    ("label", "value", "message"),
    (
        ("Friendly name", "  ", "Friendly name must not be empty."),
        ("Friendly name", "a" * 81, "Friendly name must be 80 characters or fewer."),
        ("Running CPU", "", "Running CPU points must not be empty."),
        ("Running RAM", "1.5", "Running RAM points must be a whole number."),
        ("Startup CPU", "-1", "Startup CPU points must not be negative."),
        ("Startup RAM", "bad", "Startup RAM points must be a whole number."),
    ),
)
def test_invalid_drafts_never_submit_or_reload(label: str, value: str, message: str) -> None:
    async def check() -> None:
        with native_ui_client() as client, patch.object(ui, "notify") as notify:
            section, mutate, reload = _render()
            _input(client, label).set_value(value)
            await section._handle_property_save()
            mutate.assert_not_awaited()
            reload.assert_not_called()
            notify.assert_called_once_with(message, type="negative")
            assert _input(client, label).value == value
            assert "loading" not in button_by_text(client, "Save")._props

    asyncio.run(check())


@pytest.mark.parametrize("error", (ValueError("Name conflict."), PermissionError("Insufficient access.")))
def test_save_failures_preserve_draft_and_restore_loading(error: Exception) -> None:
    async def check() -> None:
        with native_ui_client() as client, patch.object(ui, "notify") as notify:
            section, mutate, reload = _render()
            _input(client, "Friendly name").set_value("Draft Alpha")
            mutate.side_effect = error
            await section._handle_property_save()
            assert _input(client, "Friendly name").value == "Draft Alpha"
            assert "loading" not in button_by_text(client, "Save")._props
            reload.assert_not_called()
            notify.assert_called_once_with(f"App properties update failed: {error}", type="negative")

    asyncio.run(check())


def test_runtime_updates_preserve_draft_and_use_latest_instance_state() -> None:
    async def check() -> None:
        with native_ui_client() as client:
            section, mutate, _reload = _render()
            _input(client, "Friendly name").set_value("Unsaved Alpha")
            _input(client, "Running CPU").set_value("7")
            model = page_context(_cast_mod_web_route_ui(ui)).model
            latest = replace(
                model,
                app_stats=app_runtime_summary(),
                resource_points=NodeAppResourcePointSummary(
                    cpu_points_running=99, cpu_points_startup=99, ram_points_running=99, ram_points_startup=99
                ),
            )
            section.apply_runtime_model(latest)
            assert _input(client, "Friendly name").value == "Unsaved Alpha"
            assert _input(client, "Running CPU").value == "7"
            assert button_by_text(client, "Disable")
            await section._change_instance_state()
            assert mutate.call_args.kwargs["model"] is latest
            assert mutate.call_args.kwargs["mutation"].action is NodeAppMutationAction.DISABLE

    asyncio.run(check())


def test_token_failure_redacts_secret_and_preserves_input(caplog: pytest.LogCaptureFixture) -> None:
    async def check() -> None:
        with native_ui_client() as client, patch.object(ui, "notify") as notify:
            model = replace(
                page_context(_cast_mod_web_route_ui(ui)).model,
                steam_update_supported=False,
                steam_game_server_login_token_status=SteamGameServerLoginTokenStatus(game_app_id=440, configured=True),
            )
            section, mutate, reload = _render(model=model, root=True)
            secret = "sensitive-token"
            _input(client, "Replace token").set_value(secret)
            mutate.side_effect = ValueError(f"Cannot store {secret}.")
            await section._handle_steam_game_server_login_token_save()
            assert _input(client, "Replace token").value == secret
            assert "loading" not in button_by_text(client, "Save Token")._props
            assert secret not in caplog.text
            notify.assert_called_once_with("Unable to update the Steam game server login token.", type="negative")
            reload.assert_not_called()

    asyncio.run(check())


@pytest.mark.parametrize("level", (Power_Level.visitor, Power_Level.user, Power_Level.sudo, Power_Level.root))
def test_composition_applies_property_permissions(level: Power_Level) -> None:
    async def check() -> None:
        with native_ui_client() as client:
            page = page_context(_cast_mod_web_route_ui(ui))
            model = replace(
                page.model,
                steam_update_supported=False,
                steam_game_server_login_token_status=SteamGameServerLoginTokenStatus(game_app_id=440, configured=True),
            )
            service = ModWebService()
            with patch.object(service, "_user_has_level", side_effect=lambda _user, required: required <= level):
                binding = service._render_app_properties_section(
                    ui=page.ui, model=model, user=page.user, tab=service._app_properties_tab_definition()
                )
            buttons = {element.text for element in client.elements.values() if isinstance(element, Button)}
            assert ("Save" in buttons) is (level >= Power_Level.sudo)
            assert ("Delete Instance" in buttons) is (level >= Power_Level.root)
            assert ("Save Token" in buttons) is (level >= Power_Level.root)
            assert (binding is not None) is (level >= Power_Level.sudo)

    asyncio.run(check())


def test_steam_controls_follow_enabled_state_and_submit_selected_branch() -> None:
    async def check() -> None:
        with native_ui_client() as client:
            model = replace(page_context(_cast_mod_web_route_ui(ui)).model, app_name="satisfactory_alpha")
            section, mutate, _reload = _render(model=model)
            checkbox = next(
                element
                for element in client.elements.values()
                if isinstance(element, Checkbox) and element.text == "Enable Steam updates"
            )
            branch = next(
                element
                for element in client.elements.values()
                if isinstance(element, Select) and element.label == "Configured target version / beta"
            )
            assert not branch.enabled
            checkbox.set_value(True)
            assert branch.enabled
            await section._handle_property_save()
            mutation = mutate.call_args.kwargs["mutation"]
            assert mutation.steam_update_enabled is True
            assert mutation.steam_update_selected_branch == "public"

    asyncio.run(check())


@pytest.mark.parametrize(
    "action", (NodeAppMutationAction.DELETE, NodeAppMutationAction.CLEAR_STEAM_GAME_SERVER_LOGIN_TOKEN)
)
@pytest.mark.parametrize("succeeds", (True, False))
def test_confirmed_actions_close_and_navigate_only_after_success(
    action: Literal[NodeAppMutationAction.DELETE, NodeAppMutationAction.CLEAR_STEAM_GAME_SERVER_LOGIN_TOKEN],
    succeeds: bool,
) -> None:
    async def check() -> None:
        with (
            native_ui_client() as client,
            patch.object(ui, "notify"),
            patch.object(ui.navigate, "to") as navigate,
        ):
            model = replace(
                page_context(_cast_mod_web_route_ui(ui)).model,
                steam_update_supported=False,
                steam_game_server_login_token_status=SteamGameServerLoginTokenStatus(game_app_id=440, configured=True),
            )
            section, mutate, reload = _render(model=model, root=True)
            if not succeeds:
                mutate.side_effect = ValueError("Cannot apply this change.")
            if action is NodeAppMutationAction.DELETE:
                open_dialog = section._open_instance_delete_dialog
                confirm = section._handle_instance_delete
            else:
                open_dialog = section._open_steam_game_server_login_token_clear_dialog
                confirm = section._handle_steam_game_server_login_token_clear
            open_dialog()
            open_dialog()
            dialogs = [element for element in client.elements.values() if isinstance(element, Dialog)]
            assert len(dialogs) == 1
            assert dialogs[0].value
            await confirm()
            assert mutate.call_args.kwargs["mutation"].action is action
            assert dialogs[0].value is not succeeds
            if succeeds and action is NodeAppMutationAction.DELETE:
                navigate.assert_called_once_with(mod_web_node_path(model.node_name))
            else:
                navigate.assert_not_called()
            if succeeds and action is NodeAppMutationAction.CLEAR_STEAM_GAME_SERVER_LOGIN_TOKEN:
                reload.assert_called_once_with()
            else:
                reload.assert_not_called()

    asyncio.run(check())


@pytest.mark.parametrize(
    "action",
    (
        NodeAppMutationAction.UPDATE_DETAILS,
        NodeAppMutationAction.ENABLE,
        NodeAppMutationAction.SET_STEAM_GAME_SERVER_LOGIN_TOKEN,
        NodeAppMutationAction.CLEAR_STEAM_GAME_SERVER_LOGIN_TOKEN,
        NodeAppMutationAction.DELETE,
    ),
)
def test_queued_duplicate_property_actions_are_ignored(action: NodeAppMutationAction) -> None:
    async def check() -> None:
        with native_ui_client() as client, patch.object(ui, "notify"), patch.object(ui.navigate, "to"):
            model = replace(
                page_context(_cast_mod_web_route_ui(ui)).model,
                steam_update_supported=False,
                steam_game_server_login_token_status=SteamGameServerLoginTokenStatus(game_app_id=440, configured=True),
            )
            section, mutate, _reload = _render(model=model, root=True)
            match action:
                case NodeAppMutationAction.UPDATE_DETAILS:
                    click = section._handle_property_save
                case NodeAppMutationAction.ENABLE:
                    click = section._change_instance_state
                case NodeAppMutationAction.SET_STEAM_GAME_SERVER_LOGIN_TOKEN:
                    _input(client, "Replace token").set_value("token-value")
                    click = section._handle_steam_game_server_login_token_save
                case NodeAppMutationAction.CLEAR_STEAM_GAME_SERVER_LOGIN_TOKEN:
                    section._open_steam_game_server_login_token_clear_dialog()
                    click = section._handle_steam_game_server_login_token_clear
                case NodeAppMutationAction.DELETE:
                    section._open_instance_delete_dialog()
                    click = section._handle_instance_delete
                case _:
                    raise AssertionError(f"Unsupported test action: {action}")
            entered = asyncio.Event()
            release = asyncio.Event()

            async def blocked_mutation(**_kwargs: object) -> NodeAppMutationResult:
                entered.set()
                await release.wait()
                return app_mutation_result(model, action=action)

            mutate.side_effect = blocked_mutation
            first = asyncio.create_task(run_with_client(client, click))
            second: asyncio.Task[None] | None = None
            try:
                await asyncio.wait_for(entered.wait(), timeout=1)
                second = asyncio.create_task(run_with_client(client, click))
                await asyncio.sleep(0)
                assert mutate.await_count == 1
                if action is NodeAppMutationAction.UPDATE_DETAILS:
                    assert button_by_text(client, "Save")._props.get("loading") is True
            finally:
                release.set()
                await first
                if second is not None:
                    await second

    asyncio.run(check())


@pytest.mark.parametrize("new_value", ("Newer Alpha", " "))
def test_successful_save_preserves_edits_made_while_waiting(new_value: str) -> None:
    async def check() -> None:
        with native_ui_client() as client, patch.object(ui, "notify") as notify:
            section, mutate, reload = _render()
            _input(client, "Friendly name").set_value("Submitted Alpha")
            entered = asyncio.Event()
            release = asyncio.Event()

            async def blocked_mutation(**_kwargs: object) -> NodeAppMutationResult:
                entered.set()
                await release.wait()
                return app_mutation_result(page_context(_cast_mod_web_route_ui(ui)).model)

            mutate.side_effect = blocked_mutation
            task = asyncio.create_task(run_with_client(client, section._handle_property_save))
            try:
                await asyncio.wait_for(entered.wait(), timeout=1)
                _input(client, "Friendly name").set_value(new_value)
            finally:
                release.set()
                await task
            assert mutate.call_args.kwargs["mutation"].friendly_name == "Submitted Alpha"
            assert _input(client, "Friendly name").value == new_value
            reload.assert_not_called()
            notify.assert_called_once_with("Saved. Newer edits remain unsaved.", type="info")

    asyncio.run(check())


def test_successful_token_save_preserves_a_newer_token_draft() -> None:
    async def check() -> None:
        with native_ui_client() as client, patch.object(ui, "notify") as notify:
            model = replace(
                page_context(_cast_mod_web_route_ui(ui)).model,
                steam_update_supported=False,
                steam_game_server_login_token_status=SteamGameServerLoginTokenStatus(game_app_id=440, configured=True),
            )
            section, mutate, reload = _render(model=model, root=True)
            _input(client, "Replace token").set_value("submitted-token")
            entered = asyncio.Event()
            release = asyncio.Event()

            async def blocked_mutation(**_kwargs: object) -> NodeAppMutationResult:
                entered.set()
                await release.wait()
                return app_mutation_result(model)

            mutate.side_effect = blocked_mutation
            task = asyncio.create_task(run_with_client(client, section._handle_steam_game_server_login_token_save))
            try:
                await asyncio.wait_for(entered.wait(), timeout=1)
                _input(client, "Replace token").set_value("newer-token")
            finally:
                release.set()
                await task
            assert _input(client, "Replace token").value == "newer-token"
            reload.assert_not_called()
            notify.assert_called_once_with("Saved. Newer edits remain unsaved.", type="info")

    asyncio.run(check())


def test_identical_property_state_does_not_write_controls_again() -> None:
    async def check() -> None:
        with native_ui_client() as client:
            model = replace(
                page_context(_cast_mod_web_route_ui(ui)).model,
                steam_update_supported=False,
                app_stats=app_runtime_summary(),
            )
            section, _mutate, _reload = _render(model=model)
            button = button_by_text(client, "Disable")
            with patch.object(button, "set_text", wraps=button.set_text) as set_text:
                section.apply_runtime_model(replace(model, app_notes="Changed elsewhere."))
                set_text.assert_not_called()

    asyncio.run(check())


def test_cancelled_save_releases_its_guard_and_allows_retry() -> None:
    async def check() -> None:
        with native_ui_client() as client, patch.object(ui, "notify") as notify:
            section, mutate, reload = _render()
            entered = asyncio.Event()

            async def blocked_mutation(**_kwargs: object) -> NodeAppMutationResult:
                entered.set()
                await asyncio.Event().wait()
                raise AssertionError("The pending request must be cancelled.")

            mutate.side_effect = blocked_mutation
            task = asyncio.create_task(run_with_client(client, section._handle_property_save))
            try:
                await asyncio.wait_for(entered.wait(), timeout=1)
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            assert "loading" not in button_by_text(client, "Save")._props
            mutate.side_effect = None
            await section._handle_property_save()
            assert mutate.await_count == 2
            notify.assert_called_once_with("Saved.", type="positive")
            reload.assert_called_once_with()

    asyncio.run(check())
