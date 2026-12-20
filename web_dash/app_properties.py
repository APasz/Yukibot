"""App properties form, capability controls, and mutation handlers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Literal

from _manager import app_scope_from_name
from apps._config import (
    APP_FRIENDLY_NAME_MAX_LENGTH,
    SteamUpdatePreset,
    app_title_font_default_label,
    app_title_font_options,
    normalise_app_title_font,
    validate_required_friendly_name,
)
from apps._steam import (
    STEAM_GAME_SERVER_LOGIN_TOKEN_MANAGEMENT_URL,
    cached_steam_update_branches,
    merge_steam_update_branches,
    steam_update_preset_for_scope,
)
from apps._updater import AppUpdateInfo
from font_assets import font_assets
from mod_web_auth import ModWebUser
from node_api.app_state import (
    NodeAppActionRequest,
    NodeAppDetailsRequest,
    NodeAppMutationAction,
    NodeAppMutationRequest,
    NodeAppMutationResult,
    NodeAppRuntimeSummary,
    NodeAppTokenRequest,
)

from .app_control_contracts import AppMutationHandler, LoadingButtonHandler
from .app_update_options import update_branch_option_label, update_branch_options
from .constants import log
from .links import mod_web_node_path
from .nicegui_protocols import ModWebUi, _value_as_object, _value_as_text
from .types import ModWebBasePageModel

if TYPE_CHECKING:
    from nicegui.elements.button import Button
    from nicegui.elements.checkbox import Checkbox
    from nicegui.elements.dialog import Dialog
    from nicegui.elements.input import Input
    from nicegui.elements.select import Select


class AppPropertiesSection:
    """Own one rendered properties form and keep runtime state separate from draft inputs."""

    def __init__(
        self,
        *,
        ui: ModWebUi,
        model: ModWebBasePageModel,
        user: ModWebUser,
        mutate: AppMutationHandler,
        with_loading_button: LoadingButtonHandler,
        reload: Callable[[], None],
        can_edit_app_details: bool,
        can_manage_app_state: bool,
        can_delete_instance: bool,
        can_manage_steam_game_server_login_token: bool,
        card_classes: str,
        render_utilities: Callable[[], None] | None = None,
    ) -> None:
        self._ui = ui
        self._model = model
        self._user = user
        self._mutate = mutate
        self._with_loading_button = with_loading_button
        self._reload = reload
        self._can_edit_app_details = can_edit_app_details
        self._can_manage_app_state = can_manage_app_state
        self._can_delete_instance = can_delete_instance
        self._can_manage_steam_game_server_login_token = can_manage_steam_game_server_login_token
        self._card_classes = card_classes
        self._render_utilities = render_utilities
        self._pending_buttons: set[Button] = set()
        self._friendly_name_input: Input | None = None
        self._title_font_select: Select | None = None
        self._notes_input: Input | None = None
        self._running_cpu_points_input: Input | None = None
        self._running_ram_points_input: Input | None = None
        self._startup_cpu_points_input: Input | None = None
        self._startup_ram_points_input: Input | None = None
        self._steam_update_enabled_checkbox: Checkbox | None = None
        self._steam_update_branch_select: Select | None = None
        self._steam_game_server_login_token_input: Input | None = None
        self._steam_game_server_login_token_save_button: Button | None = None
        self._steam_game_server_login_token_clear_dialog: Dialog | None = None
        self._steam_game_server_login_token_clear_submit_button: Button | None = None
        self._lifecycle_started_checkbox: Checkbox | None = None
        self._lifecycle_stopped_checkbox: Checkbox | None = None
        self._lifecycle_crashed_checkbox: Checkbox | None = None
        self._relay_notice_player_session_checkbox: Checkbox | None = None
        self._relay_notice_player_death_checkbox: Checkbox | None = None
        self._relay_notice_progress_checkbox: Checkbox | None = None
        self._relay_advancements_checkbox: Checkbox | None = None
        self._factorio_chat_relay_use_shout_checkbox: Checkbox | None = None
        self._rcon_requires_online_players_checkbox: Checkbox | None = None
        self._save_properties_button: Button | None = None
        self._instance_state_button: Button | None = None
        self._delete_instance_dialog: Dialog | None = None
        self._delete_instance_submit_button: Button | None = None
        self._activity_provider_checkboxes: list[tuple[str, Checkbox]] = []
        self._steam_update_preset = (
            self._details_steam_update_preset(model.app_name) if model.steam_update_supported else None
        )
        self._steam_update_branch_options = (
            {}
            if self._steam_update_preset is None
            else self._details_steam_update_branch_options(app_name=model.app_name, update_info=model.update_info)
        )
        self._steam_update_selected_branch = (
            None
            if self._steam_update_preset is None
            else self._details_steam_update_selected_branch(app_name=model.app_name, update_info=model.update_info)
        )

    @staticmethod
    def _app_title_font_options(*, app_name: str, selected_value: str | None = None) -> dict[str, str]:
        return app_title_font_options(
            custom_font_families=font_assets.available_font_families(scope=app_scope_from_name(app_name)),
            selected_value=selected_value,
        )

    @staticmethod
    def _app_title_font_default_label(*, app_name: str) -> str:
        return app_title_font_default_label(scope=app_scope_from_name(app_name))

    @staticmethod
    def _details_steam_update_preset(app_name: str) -> SteamUpdatePreset | None:
        return steam_update_preset_for_scope(app_scope_from_name(app_name))

    @classmethod
    def _details_steam_update_branch_options(
        cls,
        *,
        app_name: str,
        update_info: AppUpdateInfo | None,
    ) -> dict[str, str]:
        if update_info is not None:
            return update_branch_options(update_info)
        preset = cls._details_steam_update_preset(app_name)
        if preset is None:
            return {}
        fallback_config = preset.build_config()
        branches = merge_steam_update_branches(
            cached_steam_update_branches(preset.app_id, allow_stale=True) or (),
            fallback_config.branches,
        )
        branches = preset.normalise_config(fallback_config.model_copy(update={"branches": branches})).branches
        return {
            branch.branch_id: update_branch_option_label(
                branch_id=branch.branch_id,
                label=branch.display_label,
            )
            for branch in branches
        }

    @classmethod
    def _details_steam_update_selected_branch(
        cls,
        *,
        app_name: str,
        update_info: AppUpdateInfo | None,
    ) -> str | None:
        if update_info is not None:
            return update_info.selected_branch_id
        preset = cls._details_steam_update_preset(app_name)
        if preset is None:
            return None
        return preset.default_selected_branch

    @staticmethod
    def _parse_required_non_negative_int(*, raw_value: str, field_label: str) -> int:
        value = raw_value.strip()
        if not value:
            raise ValueError(f"{field_label} must not be empty.")
        try:
            parsed = int(value)
        except ValueError as xcp:
            raise ValueError(f"{field_label} must be a whole number.") from xcp
        if parsed < 0:
            raise ValueError(f"{field_label} must not be negative.")
        return parsed

    def _parse_optional_positive_int(self, *, raw_value: str, field_label: str) -> int | None:
        if not raw_value.strip():
            return None
        return self._parse_required_non_negative_int(raw_value=raw_value, field_label=field_label) or None

    def _sync_steam_update_controls(self) -> None:
        if self._steam_update_enabled_checkbox is None or self._steam_update_branch_select is None:
            return
        if bool(_value_as_object(self._steam_update_enabled_checkbox)):
            self._steam_update_branch_select.enable()
            return
        self._steam_update_branch_select.disable()

    def _properties_toggle(
        self, *, label: str, value: bool, on_change: Callable[[object], object] | None = None
    ) -> Checkbox:
        return (
            self._ui.checkbox(label, value=value, on_change=on_change).props("dense").classes("mod-app-details-toggle")
        )

    async def _submit_steam_game_server_login_token(self) -> None:
        token_input = self._steam_game_server_login_token_input
        if token_input is None:
            raise RuntimeError("Steam game server login token input was not rendered.")
        token = _value_as_text(token_input).strip()
        if not token:
            self._ui.notify("Steam game server login token must not be empty.", type="negative")
            return
        try:
            mutation = NodeAppTokenRequest(steam_game_server_login_token=token)
        except ValueError:
            self._ui.notify("Unable to update the Steam game server login token.", type="negative")
            return
        result = await self._perform_mutation(
            mutation, failure_message="Unable to update the Steam game server login token."
        )
        if result is not None:
            draft_changed = _value_as_text(token_input).strip() != token
            if not draft_changed:
                token_input.set_value("")
            self._finish_save(result, draft_changed=draft_changed)

    async def _handle_steam_game_server_login_token_save(self, _: object | None = None) -> None:
        if self._steam_game_server_login_token_save_button is None:
            raise RuntimeError("Steam game server login token Save button was not rendered.")
        await self._run_button_action(
            button=self._steam_game_server_login_token_save_button,
            action=self._submit_steam_game_server_login_token,
        )

    async def _clear_steam_game_server_login_token(self) -> None:
        result = await self._perform_mutation(
            NodeAppActionRequest(action=NodeAppMutationAction.CLEAR_STEAM_GAME_SERVER_LOGIN_TOKEN),
            failure_message="Unable to remove the Steam game server login token.",
        )
        if result is not None:
            if self._steam_game_server_login_token_clear_dialog is not None:
                self._steam_game_server_login_token_clear_dialog.close()
            self._ui.notify(result.message, type="positive")
            self._reload()

    async def _handle_steam_game_server_login_token_clear(self, _: object | None = None) -> None:
        if self._steam_game_server_login_token_clear_submit_button is None:
            raise RuntimeError("Steam game server login token removal button was not rendered.")
        await self._run_button_action(
            button=self._steam_game_server_login_token_clear_submit_button,
            action=self._clear_steam_game_server_login_token,
        )

    def _open_steam_game_server_login_token_clear_dialog(self) -> None:
        if self._steam_game_server_login_token_clear_dialog is None:
            (
                self._steam_game_server_login_token_clear_dialog,
                self._steam_game_server_login_token_clear_submit_button,
            ) = self._confirmation_dialog(
                title="Remove Steam game server login token?",
                description="The app will use anonymous Steam server login after its next restart.",
                submit_label="Remove Token",
                on_confirm=self._handle_steam_game_server_login_token_clear,
            )
        self._steam_game_server_login_token_clear_dialog.open()

    def _confirmation_dialog(
        self, *, title: str, description: str, submit_label: str, on_confirm: Callable[[], Awaitable[None]]
    ) -> tuple[Dialog, Button]:
        with self._ui.dialog() as dialog:
            with self._ui.card().classes("mod-card mod-dialog-card"):
                with self._ui.column().classes("w-full gap-4 p-5"):
                    with self._ui.column().classes("gap-1"):
                        self._ui.label(title).classes("text-xl font-black mod-title-small")
                        self._ui.label(description).classes("mod-subtitle text-sm")
                    with self._ui.row().classes("w-full justify-end gap-2"):
                        self._ui.button("Cancel", on_click=dialog.close).classes("mod-list-button secondary")
                        button = self._ui.button(submit_label, on_click=on_confirm).classes("mod-list-button danger")
        return dialog, button

    def _build_details_request(self) -> NodeAppDetailsRequest:
        """Read the draft controls without changing the current runtime model."""
        if (
            self._friendly_name_input is None
            or self._title_font_select is None
            or self._notes_input is None
            or self._running_cpu_points_input is None
            or self._running_ram_points_input is None
            or self._startup_cpu_points_input is None
            or self._startup_ram_points_input is None
            or self._lifecycle_started_checkbox is None
            or self._lifecycle_stopped_checkbox is None
            or self._lifecycle_crashed_checkbox is None
        ):
            raise RuntimeError("App property controls were not rendered.")
        friendly_name = validate_required_friendly_name(_value_as_text(self._friendly_name_input))
        title_font = normalise_app_title_font(_value_as_text(self._title_font_select))
        running_cpu = self._parse_required_non_negative_int(
            raw_value=_value_as_text(self._running_cpu_points_input), field_label="Running CPU points"
        )
        running_ram = self._parse_required_non_negative_int(
            raw_value=_value_as_text(self._running_ram_points_input), field_label="Running RAM points"
        )
        startup_cpu = self._parse_optional_positive_int(
            raw_value=_value_as_text(self._startup_cpu_points_input), field_label="Startup CPU points"
        )
        startup_ram = self._parse_optional_positive_int(
            raw_value=_value_as_text(self._startup_ram_points_input), field_label="Startup RAM points"
        )
        steam_enabled: bool | None = None
        selected_branch: str | None = None
        if self._steam_update_preset is not None:
            if self._steam_update_enabled_checkbox is None or self._steam_update_branch_select is None:
                raise RuntimeError("Steam update controls were not rendered.")
            steam_enabled = bool(_value_as_object(self._steam_update_enabled_checkbox))
            if steam_enabled:
                selected_branch = _value_as_text(self._steam_update_branch_select).strip()
                if selected_branch not in self._steam_update_branch_options:
                    raise ValueError("Steam update version or beta is invalid.")
        return NodeAppDetailsRequest(
            friendly_name=friendly_name,
            title_font_preset=title_font,
            notes=_value_as_text(self._notes_input),
            lifecycle_notice_started=bool(_value_as_object(self._lifecycle_started_checkbox)),
            lifecycle_notice_stopped=bool(_value_as_object(self._lifecycle_stopped_checkbox)),
            lifecycle_notice_crashed=bool(_value_as_object(self._lifecycle_crashed_checkbox)),
            relay_notice_player_session=self._optional_toggle(self._relay_notice_player_session_checkbox),
            relay_notice_player_death=self._optional_toggle(self._relay_notice_player_death_checkbox),
            relay_notice_progress=self._optional_toggle(self._relay_notice_progress_checkbox),
            relay_advancements_enabled=self._optional_toggle(self._relay_advancements_checkbox),
            factorio_chat_relay_use_shout=self._optional_toggle(self._factorio_chat_relay_use_shout_checkbox),
            rcon_requires_online_players=self._optional_toggle(self._rcon_requires_online_players_checkbox),
            disabled_activity_provider_ids=tuple(
                provider_id
                for provider_id, checkbox in self._activity_provider_checkboxes
                if not bool(_value_as_object(checkbox))
            ),
            running_cpu_points=running_cpu,
            running_ram_points=running_ram,
            startup_cpu_points=startup_cpu,
            startup_ram_points=startup_ram,
            steam_update_enabled=steam_enabled,
            steam_update_selected_branch=selected_branch,
        )

    @staticmethod
    def _optional_toggle(checkbox: Checkbox | None) -> bool | None:
        return None if checkbox is None else bool(_value_as_object(checkbox))

    async def _perform_mutation(
        self, mutation: NodeAppMutationRequest, *, failure_message: str
    ) -> NodeAppMutationResult | None:
        include_error = mutation.action not in {
            NodeAppMutationAction.SET_STEAM_GAME_SERVER_LOGIN_TOKEN,
            NodeAppMutationAction.CLEAR_STEAM_GAME_SERVER_LOGIN_TOKEN,
        }
        try:
            return await self._mutate(model=self._model, mutation=mutation, user=self._user)
        except Exception as error:
            log.warning(
                "App properties action failed: node=%s app=%s action=%s error=%s",
                self._model.node_name,
                self._model.app_name,
                mutation.action.value,
                error if include_error else type(error).__name__,
            )
            self._ui.notify(f"{failure_message}: {error}" if include_error else failure_message, type="negative")
            return None

    async def _run_button_action(self, *, button: Button, action: Callable[[], Awaitable[None]]) -> None:
        if button in self._pending_buttons:
            return
        self._pending_buttons.add(button)
        try:
            await self._with_loading_button(button=button, action=action)
        finally:
            self._pending_buttons.remove(button)

    def _finish_save(self, result: NodeAppMutationResult, *, draft_changed: bool) -> None:
        if draft_changed:
            self._ui.notify(f"{result.message} Newer edits remain unsaved.", type="info")
            return
        self._ui.notify(result.message, type="positive")
        self._reload()

    async def _submit_properties(self) -> None:
        try:
            mutation = self._build_details_request()
        except (TypeError, ValueError) as error:
            self._ui.notify(str(error) or "Title font is invalid.", type="negative")
            return
        result = await self._perform_mutation(mutation, failure_message="App properties update failed")
        if result is not None:
            try:
                draft_changed = self._build_details_request() != mutation
            except TypeError, ValueError:
                draft_changed = True
            self._finish_save(result, draft_changed=draft_changed)

    async def _handle_property_save(self, _: object | None = None) -> None:
        if self._save_properties_button is None:
            raise RuntimeError("App properties Save button was not rendered.")
        await self._run_button_action(button=self._save_properties_button, action=self._submit_properties)

    async def _change_instance_state(self, _: object | None = None) -> None:
        if self._instance_state_button is None:
            raise RuntimeError("App properties state button was not rendered.")
        await self._run_button_action(button=self._instance_state_button, action=self._submit_instance_state)

    async def _submit_instance_state(self) -> None:
        result = await self._perform_mutation(
            NodeAppActionRequest(action=self._app_enable_disable_action(self._model)),
            failure_message="App state update failed",
        )
        if result is not None:
            self._ui.notify(result.message, type="positive")
            self._reload()

    async def _delete_instance(self) -> None:
        result = await self._perform_mutation(
            NodeAppActionRequest(action=NodeAppMutationAction.DELETE), failure_message="App instance deletion failed"
        )
        if result is not None:
            if self._delete_instance_dialog is not None:
                self._delete_instance_dialog.close()
            self._ui.notify(result.message, type="positive")
            self._ui.navigate.to(mod_web_node_path(self._model.node_name))

    async def _handle_instance_delete(self, _: object | None = None) -> None:
        if self._delete_instance_submit_button is None:
            raise RuntimeError("App instance Delete button was not rendered.")
        await self._run_button_action(button=self._delete_instance_submit_button, action=self._delete_instance)

    def _open_instance_delete_dialog(self) -> None:
        if self._delete_instance_dialog is None:
            self._delete_instance_dialog, self._delete_instance_submit_button = self._confirmation_dialog(
                title=f"Delete {self._model.app_friendly}?",
                description=(
                    "Back up saves and mods first. This permanently removes the managed install "
                    "directory and instance configuration; save data outside the install directory "
                    "may need separate cleanup."
                ),
                submit_label="Delete Instance",
                on_confirm=self._handle_instance_delete,
            )
        self._delete_instance_dialog.open()

    def render(self, *, close: Callable[[], object] | None = None) -> None:
        with self._ui.card().classes(f"{self._card_classes} mod-app-properties-card"):
            with self._ui.column().classes("w-full gap-4 mod-app-details-layout"):
                with self._ui.row().classes("w-full items-center justify-between workspace-properties-heading"):
                    self._ui.label("Properties").classes("text-xl font-black mod-title-small")
                    if close is not None:
                        self._ui.button(icon="close", on_click=close).props('flat aria-label="Close properties"')
                self._ui.label("Update instance-level details shown across web and relay surfaces.").classes(
                    "mod-subtitle text-sm"
                )
                if self._can_edit_app_details:
                    with self._ui.column().classes("mod-app-details-section"):
                        self._render_identity_fields()
                        self._render_update_configuration()
                        self._render_token_configuration()
                        self._render_resource_points()
                        self._render_relay_notices()
                        self._render_activity_providers()
                if self._can_manage_app_state:
                    self._render_instance_state()
                if self._render_utilities is not None:
                    self._render_utilities()
                if self._can_edit_app_details:
                    with self._ui.row().classes("w-full justify-end gap-2 mod-app-details-actions"):
                        self._save_properties_button = self._ui.button(
                            "Save", on_click=self._handle_property_save
                        ).classes("mod-list-button")

    def _render_identity_fields(self) -> None:
        self._friendly_name_input = (
            self._ui.input("Friendly name", value=self._model.app_friendly)
            .props(
                "filled square dense clearable hide-bottom-space "
                f"color=accent autofocus maxlength={APP_FRIENDLY_NAME_MAX_LENGTH}"
            )
            .classes("mod-app-details-field")
        )
        self._title_font_select = (
            self._ui.select(
                self._app_title_font_options(
                    app_name=self._model.app_name,
                    selected_value=self._model.app_title_font_preset,
                ),
                value=self._model.app_title_font_preset,
                label=f"Title font [{self._app_title_font_default_label(app_name=self._model.app_name)}]",
            )
            .props("filled square dense hide-bottom-space color=accent options-dark")
            .classes("mod-app-details-field")
        )
        self._notes_input = (
            self._ui.input("Shared instance notes", value=self._model.app_notes or "")
            .props("filled square type=textarea autogrow hide-bottom-space color=accent")
            .classes("mod-app-details-field mod-app-details-notes")
        )

    def _render_update_configuration(self) -> None:
        if self._steam_update_preset is not None:
            with self._ui.column().classes("mod-app-details-subsection"):
                self._ui.label("Update Configuration").classes("mod-stat-label")
                self._ui.label("Enable Steam updates, then choose a listed release version or beta branch.").classes(
                    "mod-subtitle text-xs"
                )
                self._steam_update_enabled_checkbox = self._properties_toggle(
                    label="Enable Steam updates",
                    value=self._model.update_info is not None,
                    on_change=lambda _: self._sync_steam_update_controls(),
                )
                self._steam_update_branch_select = (
                    self._ui.select(
                        self._steam_update_branch_options,
                        value=self._steam_update_selected_branch,
                        label="Configured target version / beta",
                    )
                    .props("filled square dense hide-bottom-space color=accent options-dark")
                    .classes("mod-app-details-field")
                )
                self._sync_steam_update_controls()

    def _render_token_configuration(self) -> None:
        steam_game_server_login_token_status = self._model.steam_game_server_login_token_status
        if steam_game_server_login_token_status is not None:
            with self._ui.column().classes("mod-app-details-subsection"):
                self._ui.label("Steam Game Server Login Token").classes("mod-stat-label")
                self._ui.label(
                    "Status: " + ("Configured" if steam_game_server_login_token_status.configured else "Not configured")
                ).classes("mod-subtitle text-xs")
                self._ui.label(f"Game App ID: {steam_game_server_login_token_status.game_app_id}").classes(
                    "mod-subtitle text-xs"
                )
                self._ui.link(
                    "Manage tokens on Steam",
                    STEAM_GAME_SERVER_LOGIN_TOKEN_MANAGEMENT_URL,
                ).props('target="_blank" rel="noopener noreferrer"').classes("mod-list-button secondary")
                if self._can_manage_steam_game_server_login_token:
                    self._steam_game_server_login_token_input = (
                        self._ui.input(
                            "Replace token" if steam_game_server_login_token_status.configured else "Login token",
                            value="",
                        )
                        .props(
                            "filled square dense hide-bottom-space color=accent "
                            "type=password autocomplete=off spellcheck=false autocorrect=off "
                            "autocapitalize=off"
                        )
                        .classes("mod-app-details-field")
                    )
                    with self._ui.row().classes("w-full gap-2 flex-wrap"):
                        self._steam_game_server_login_token_save_button = self._ui.button(
                            "Save Token",
                            on_click=self._handle_steam_game_server_login_token_save,
                        ).classes("mod-list-button")
                        if steam_game_server_login_token_status.configured:
                            self._ui.button(
                                "Remove Token",
                                on_click=self._open_steam_game_server_login_token_clear_dialog,
                            ).classes("mod-list-button danger")
                else:
                    self._ui.label("Root access is required to change this token.").classes("mod-subtitle text-xs")

    def _point_input(self, label: str, value: str) -> Input:
        return (
            self._ui.input(label, value=value)
            .props("filled square dense hide-bottom-space color=accent type=number inputmode=numeric step=1 min=0")
            .classes("mod-app-details-field mod-app-details-point-field")
        )

    def _render_resource_points(self) -> None:
        resource_points = self._model.resource_points
        running_cpu_points_value = "0" if resource_points is None else str(resource_points.cpu_points_running)
        running_ram_points_value = "0" if resource_points is None else str(resource_points.ram_points_running)
        startup_cpu_points_value = (
            ""
            if (
                resource_points is None
                or not resource_points.startup_defined
                or resource_points.cpu_points_startup == resource_points.cpu_points_running
            )
            else str(resource_points.cpu_points_startup)
        )
        startup_ram_points_value = (
            ""
            if (
                resource_points is None
                or not resource_points.startup_defined
                or resource_points.ram_points_startup == resource_points.ram_points_running
            )
            else str(resource_points.ram_points_startup)
        )
        with self._ui.column().classes("mod-app-details-subsection"):
            self._ui.label("Resource Points").classes("mod-stat-label")
            self._ui.label(
                "Leave a startup field blank, or set it to 0, to use that resource's running points."
            ).classes("mod-subtitle text-xs")
            with self._ui.row().classes("w-full gap-2 flex-wrap"):
                self._running_cpu_points_input = self._point_input("Running CPU", running_cpu_points_value)
                self._running_ram_points_input = self._point_input("Running RAM", running_ram_points_value)
            with self._ui.row().classes("w-full gap-2 flex-wrap"):
                self._startup_cpu_points_input = self._point_input("Startup CPU", startup_cpu_points_value)
                self._startup_ram_points_input = self._point_input("Startup RAM", startup_ram_points_value)

    def _render_relay_notices(self) -> None:
        with self._ui.column().classes("mod-app-details-subsection"):
            self._ui.label("Relay Notices").classes("mod-stat-label")
            self._lifecycle_started_checkbox = self._properties_toggle(
                label="Started", value=self._model.lifecycle_notice_started
            )
            self._lifecycle_stopped_checkbox = self._properties_toggle(
                label="Stopped", value=self._model.lifecycle_notice_stopped
            )
            self._lifecycle_crashed_checkbox = self._properties_toggle(
                label="Crash / Unexpected Stop", value=self._model.lifecycle_notice_crashed
            )
            if self._model.relay_notice_player_session is not None:
                self._relay_notice_player_session_checkbox = self._properties_toggle(
                    label="Player Join/Leave", value=self._model.relay_notice_player_session
                )
            if self._model.relay_notice_player_death is not None:
                self._relay_notice_player_death_checkbox = self._properties_toggle(
                    label="Death", value=self._model.relay_notice_player_death
                )
            if self._model.relay_notice_progress is not None:
                self._relay_notice_progress_checkbox = self._properties_toggle(
                    label=self._model.relay_notice_progress_label or "Progress",
                    value=self._model.relay_notice_progress,
                )
            if self._model.relay_advancements_enabled is not None:
                self._relay_advancements_checkbox = self._properties_toggle(
                    label=self._model.relay_advancement_term or "Advancement",
                    value=self._model.relay_advancements_enabled,
                )
            if self._model.factorio_chat_relay_use_shout is not None:
                self._factorio_chat_relay_use_shout_checkbox = self._properties_toggle(
                    label="Chat via /say or /shout",
                    value=self._model.factorio_chat_relay_use_shout,
                )
            if self._model.rcon_requires_online_players is not None:
                self._rcon_requires_online_players_checkbox = self._properties_toggle(
                    label="Gate RCON commands behind online players",
                    value=self._model.rcon_requires_online_players,
                )

    def _render_activity_providers(self) -> None:
        if self._model.activity_providers:
            with self._ui.column().classes("mod-app-details-subsection"):
                self._ui.label("Activity Providers").classes("mod-stat-label")
                for provider in self._model.activity_providers:
                    checkbox = self._properties_toggle(label=provider.label, value=provider.enabled)
                    self._activity_provider_checkboxes.append((provider.provider_id, checkbox))

    def _render_instance_state(self) -> None:
        with self._ui.column().classes("mod-app-details-section"):
            self._ui.label("Instance State").classes("mod-stat-label")
            self._instance_state_button = self._ui.button(
                self._app_enable_disable_label(self._model),
                on_click=self._change_instance_state,
            ).classes(f"{self._app_enable_disable_button_classes(self._model)} mod-app-details-state-button")
            if self._can_delete_instance:
                self._ui.button("Delete Instance", on_click=self._open_instance_delete_dialog).classes(
                    "mod-list-button danger mod-app-details-state-button"
                )

    def apply_runtime_model(self, runtime_model: ModWebBasePageModel) -> None:
        previous_action = self._app_enable_disable_action(self._model)
        self._model = runtime_model
        button = self._instance_state_button
        if button is None or previous_action is self._app_enable_disable_action(runtime_model):
            return
        button.set_text(self._app_enable_disable_label(runtime_model))
        button.classes(replace=f"{self._app_enable_disable_button_classes(runtime_model)} mod-app-details-state-button")

    @staticmethod
    def _app_enable_disable_action(
        model: ModWebBasePageModel,
    ) -> Literal[NodeAppMutationAction.ENABLE, NodeAppMutationAction.DISABLE]:
        app_stats: NodeAppRuntimeSummary | None = model.app_stats
        if app_stats is not None and app_stats.enabled:
            return NodeAppMutationAction.DISABLE
        return NodeAppMutationAction.ENABLE

    @classmethod
    def _app_enable_disable_label(cls, model: ModWebBasePageModel) -> str:
        if cls._app_enable_disable_action(model) is NodeAppMutationAction.DISABLE:
            return "Disable"
        return "Enable"

    @classmethod
    def _app_enable_disable_button_classes(cls, model: ModWebBasePageModel) -> str:
        if cls._app_enable_disable_action(model) is NodeAppMutationAction.DISABLE:
            return "mod-list-button state-enabled"
        return "mod-list-button state-disabled"
