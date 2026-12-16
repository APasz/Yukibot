"""Reviewable 7D2D profile migration dialog."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from functools import partial

from nicegui.elements.button import Button
from nicegui.elements.checkbox import Checkbox
from nicegui.elements.column import Column
from nicegui.elements.dialog import Dialog
from nicegui.elements.input import Input
from nicegui.elements.label import Label
from nicegui.elements.select import Select
from pydantic import ValidationError

from apps.sevendays.platform_config import NativePlatform
from apps.sevendays.profiles import (
    PlayerProfile, ProfileBackend, ProfileIdentity, ProfileInventory, ProfileMigrationExecution,
    ProfileMigrationPreview, ProfileMigrationRequest, ProfileMigrationResult, ProfileSelection,
)
from .nicegui_protocols import ModWebUi, _value_as_text
from .node_transport import NodeHttpError


_FIELD_PROPS = "filled square dense stack-label hide-bottom-space color=accent"
_SELECT_PROPS = (
    f"{_FIELD_PROPS} options-dense options-dark "
    'options-selected-class="" popup-content-class=mod-setting-menu'
)
_CHECKBOX_PROPS = "dense color=accent keep-color"


def _error_message(error: Exception) -> str:
    return error.detail if isinstance(error, NodeHttpError) else str(error)


@dataclass(slots=True)
class _ProfileRow:
    profile: PlayerProfile
    container: Column
    selected: Checkbox
    target: Input
    replace: Checkbox
    conflict: Label


class ProfileMigrationDialog:
    def __init__(
        self, *, ui: ModWebUi, load: Callable[[], Awaitable[ProfileInventory]],
        preview: Callable[[ProfileMigrationRequest], Awaitable[ProfileMigrationPreview]],
        migrate: Callable[[ProfileMigrationExecution], Awaitable[ProfileMigrationResult]],
    ) -> None:
        self._ui = ui
        self._load = load
        self._preview_request = preview
        self._migrate = migrate
        self._dialog: Dialog | None = None
        self._inventory: ProfileInventory | None = None
        self._target: Select | None = None
        self._saves: Select | None = None
        self._switch: Checkbox | None = None
        self._switch_section: Column | None = None
        self._switch_notice: Label | None = None
        self._rows_container: Column | None = None
        self._empty_notice: Label | None = None
        self._feedback: Label | None = None
        self._review_button: Button | None = None
        self._migrate_button: Button | None = None
        self._close_button: Button | None = None
        self._rows: list[_ProfileRow] = []
        self._reviewed: tuple[ProfileMigrationRequest, ProfileMigrationPreview] | None = None
        self._revision = 0
        self._busy = False
        self._finished = False

    async def open(self) -> None:
        if self._busy:
            return
        self._busy = True
        try:
            inventory = await self._load()
        except Exception as error:
            self._ui.notify(f"Cannot load profiles: {_error_message(error)}", type="negative")
            return
        finally:
            self._busy = False
        self._inventory = inventory
        self._finished = False
        self._reviewed = None
        self._rows.clear()
        if self._dialog is not None:
            self._dialog.delete()
        with self._ui.dialog().props("persistent") as dialog:
            self._dialog = dialog
            with self._ui.card().classes("mod-card mod-profile-dialog"):
                with self._ui.column().classes("mod-profile-header"):
                    self._ui.label("Migrate Player Profiles").classes("text-xl font-black").props("role=heading aria-level=2")
                    self._ui.label("Select saves and confirm destination IDs; enter missing IDs.").classes("mod-subtitle text-sm")
                targets = {NativePlatform.STEAM.value: "Steam"}
                if inventory.eos_available:
                    targets[NativePlatform.EOS.value] = "EOS"
                if not inventory.eos_available:
                    default = NativePlatform.STEAM
                elif any(profile.identity.backend is not inventory.current_backend for profile in inventory.profiles):
                    default = inventory.current_backend
                else:
                    default = NativePlatform.EOS if inventory.current_backend is NativePlatform.STEAM else NativePlatform.STEAM
                with self._ui.column().classes("mod-profile-body"):
                    with self._ui.row().classes("mod-profile-filters"):
                        self._target = self._ui.select(
                            targets, label="Destination backend", value=default.value, on_change=self._rebuild_rows,
                        ).props(_SELECT_PROPS).classes("mod-app-details-field mod-config-select")
                        if not inventory.eos_available:
                            self._target.props("readonly hide-dropdown-icon")
                        self._saves = self._ui.select(
                            {save.id: save.id + (" (configured save)" if save.active else "") for save in inventory.saves},
                            label="Saves", value=[save.id for save in inventory.saves], multiple=True,
                            on_change=self._rebuild_rows,
                        ).props(_SELECT_PROPS).classes("mod-app-details-field mod-config-select")
                    if inventory.eos_unavailable_reason is not None:
                        self._ui.label(inventory.eos_unavailable_reason).classes("mod-subtitle text-xs")
                    self._ui.label(inventory.ownership_notice).classes("mod-profile-warning text-sm")
                    with self._ui.column().classes("w-full gap-1") as self._switch_section:
                        self._switch = self._ui.checkbox(
                            "Switch server backend", value=True, on_change=self._invalidate,
                        ).props(_CHECKBOX_PROPS).classes("mod-app-details-toggle")
                        self._switch_notice = self._ui.label(
                            "Unselected profiles may appear reset after switching."
                        ).classes("mod-subtitle text-xs")
                    self._rows_container = self._ui.column().classes("w-full gap-2")
                    self._empty_notice = self._ui.label().classes("mod-profile-empty mod-subtitle text-sm")
                with self._ui.column().classes("mod-profile-footer"):
                    self._feedback = self._ui.label().classes("mod-profile-feedback text-sm whitespace-pre-wrap break-all").props("role=status aria-live=polite")
                    with self._ui.row().classes("mod-profile-actions"):
                        self._close_button = self._ui.button("Close", color=None, on_click=dialog.close).classes("mod-list-button secondary")
                        self._review_button = self._ui.button("Review", color=None, on_click=self._review).classes("mod-list-button secondary")
                        self._migrate_button = self._ui.button("Migrate", color=None, on_click=self._execute).classes("mod-list-button mod-toolbar-primary")
                self._rebuild_rows()
        dialog.open()

    def _backend(self) -> ProfileBackend:
        if self._target is None:
            raise RuntimeError("Profile migration controls are unavailable.")
        value = _value_as_text(self._target)
        if value == NativePlatform.STEAM.value:
            return NativePlatform.STEAM
        if value == NativePlatform.EOS.value:
            return NativePlatform.EOS
        raise ValueError("Select a destination backend.")

    def _invalidate(self, *_args: object) -> None:
        if self._finished:
            return
        self._revision += 1
        self._reviewed = None
        if self._migrate_button is not None:
            self._migrate_button.disable()
        selected = sum(bool(row.selected.value) for row in self._visible_rows())
        if self._feedback is not None:
            self._feedback.set_text(f"{selected} selected · Review before migrating." if selected else "Select at least one profile.")
        if self._switch_notice is not None and self._switch is not None:
            self._switch_notice.set_visibility(bool(self._switch.value))
        self._sync_actions()

    def _rebuild_rows(self, *_args: object) -> None:
        if self._finished or self._inventory is None or self._rows_container is None or self._saves is None:
            return
        backend = self._backend()
        selected_saves = self._saves.value
        if not isinstance(selected_saves, list):
            raise ValueError("Select one or more saves.")
        selected_saves = set(selected_saves)
        existing = {(row.profile.save_id, row.profile.identity) for row in self._rows}
        with self._rows_container:
            for profile in self._inventory.profiles:
                if (
                    profile.identity.backend is backend or profile.save_id not in selected_saves
                    or (profile.save_id, profile.identity) in existing
                ):
                    continue
                with self._ui.column().classes("mod-profile-row") as container:
                    with self._ui.column().classes("min-w-0 gap-1"):
                        selected = self._ui.checkbox(
                            f"{profile.player_name} — {profile.save_id}", value=True, on_change=self._invalidate,
                        ).props(_CHECKBOX_PROPS).classes("mod-app-details-toggle break-words")
                        self._ui.label(profile.identity.combined).classes("mod-subtitle font-mono text-xs break-all")
                        if profile.ul_repair_only:
                            self._ui.label("Repair UL data for an already migrated character.").classes("mod-subtitle text-xs")
                    target = self._ui.input(
                        "Steam ID64" if backend is NativePlatform.STEAM else "EOS product user ID",
                        value=profile.suggested_target.user_id if profile.suggested_target is not None else "",
                    ).props(f"{_FIELD_PROPS} spellcheck=false autocomplete=off").classes("mod-app-details-field mod-config-input")
                    if profile.ul_repair_only:
                        target.props("readonly")
                    replacement = self._ui.checkbox(
                        "Replace existing UL progression (backed up)" if profile.ul_repair_only else "Replace existing profile (backed up)", value=False,
                        on_change=self._invalidate,
                    ).props(_CHECKBOX_PROPS).classes("mod-app-details-toggle mod-profile-row-wide")
                    replacement.set_visibility(False)
                    conflict = self._ui.label("").classes("mod-profile-warning mod-profile-row-wide text-xs break-all")
                    conflict.set_visibility(False)
                    target.on_value_change(partial(self._target_changed, replacement, conflict))
                    self._rows.append(_ProfileRow(profile, container, selected, target, replacement, conflict))
        for row in self._rows:
            row.container.set_visibility(row.profile.identity.backend is not backend and row.profile.save_id in selected_saves)
        has_profiles = any(self._visible_rows())
        self._rows_container.set_visibility(has_profiles)
        if len(selected_saves) > 1:
            self._saves.props["display-value"] = (
                f"All saves ({len(selected_saves)})" if len(selected_saves) == len(self._inventory.saves)
                else f"{len(selected_saves)} of {len(self._inventory.saves)} saves"
            )
        else:
            self._saves.props.pop("display-value", None)
        if self._switch_section is not None:
            self._switch_section.set_visibility(has_profiles and backend is not self._inventory.current_backend)
        if self._switch is not None:
            self._switch.set_text(f"Switch server backend to {backend.value}")
        if self._empty_notice is not None:
            if not self._inventory.saves:
                message = "No saves found."
            elif not selected_saves:
                message = "Select at least one save."
            elif any(profile.save_id in selected_saves for profile in self._inventory.profiles):
                message = f"Profiles in the selected saves already use {backend.value}."
            else:
                message = "No player profiles found in the selected saves."
            self._empty_notice.set_text(message)
            self._empty_notice.set_visibility(not has_profiles)
        self._invalidate()

    def _visible_rows(self) -> Iterator[_ProfileRow]:
        return (row for row in self._rows if row.container.visible)

    def _target_changed(self, replacement: Checkbox, conflict: Label, *_args: object) -> None:
        replacement.set_value(False)
        replacement.set_visibility(False)
        conflict.set_visibility(False)
        self._invalidate()

    def _request(self) -> ProfileMigrationRequest:
        if self._switch is None:
            raise RuntimeError("Profile migration controls are unavailable.")
        backend = self._backend()
        selections: list[ProfileSelection] = []
        for row in self._visible_rows():
            if not row.selected.value:
                continue
            try:
                target = ProfileIdentity(backend=backend, user_id=_value_as_text(row.target))
            except ValueError as error:
                label = "Steam ID64" if backend is NativePlatform.STEAM else "EOS product user ID"
                raise ValueError(f"{row.profile.player_name}: enter a valid {label}.") from error
            selections.append(ProfileSelection(
                save_id=row.profile.save_id, source=row.profile.identity, target=target,
                replace_existing=bool(row.replace.value),
            ))
        if not selections:
            raise ValueError("Select at least one profile.")
        try:
            return ProfileMigrationRequest(
                target_backend=backend, switch_backend=bool(self._switch.value), profiles=tuple(selections),
            )
        except ValidationError as error:
            message = error.errors(include_url=False, include_input=False)[0]["msg"]
            raise ValueError(message.removeprefix("Value error, ")) from error

    def _set_busy(self, busy: bool, *, editing: bool = False) -> None:
        self._busy = busy
        if self._review_button is not None:
            self._review_button.props["loading"] = busy and not editing
        if self._migrate_button is not None:
            self._migrate_button.props["loading"] = busy and editing
        self._sync_actions()
        if editing:
            for control in (self._target, self._saves, self._switch):
                if control is not None:
                    control.set_enabled(not busy and not self._finished)
            for row in self._rows:
                for control in (row.selected, row.target, row.replace):
                    control.set_enabled(not busy and not self._finished)

    def _sync_actions(self) -> None:
        has_profiles = any(self._visible_rows())
        has_selection = any(row.selected.value for row in self._visible_rows())
        if self._feedback is not None:
            self._feedback.set_visibility(has_profiles or self._finished)
        if self._review_button is not None:
            self._review_button.set_visibility(has_profiles and not self._finished)
            self._review_button.set_enabled(not self._busy and has_selection and not self._finished)
        if self._close_button is not None:
            self._close_button.set_enabled(not self._busy)
        if self._migrate_button is not None:
            self._migrate_button.set_visibility(has_profiles and not self._finished)
            self._migrate_button.set_enabled(not self._busy and self._reviewed is not None and self._reviewed[1].ready)

    async def _review(self) -> None:
        if self._busy or self._finished:
            return
        try:
            request = self._request()
        except ValueError as error:
            self._ui.notify(f"Cannot review migration: {error}", type="negative")
            return
        revision = self._revision
        self._set_busy(True)
        try:
            preview = await self._preview_request(request)
            if revision != self._revision:
                return
            self._reviewed = request, preview
            conflicts = {(conflict.save_id, conflict.target.combined): conflict for conflict in preview.conflicts}
            for row in self._visible_rows():
                if not row.selected.value:
                    continue
                target = ProfileIdentity(backend=request.target_backend, user_id=_value_as_text(row.target))
                conflict = conflicts.get((row.profile.save_id, target.combined))
                row.replace.set_visibility(conflict is not None)
                row.conflict.set_visibility(conflict is not None)
                if conflict is not None:
                    row.conflict.set_text(
                        f"Existing target: {conflict.file_count} files/records. {', '.join(conflict.sample_files)}"
                    )
            if self._feedback is not None:
                conflict_count = sum(not conflict.replacement_allowed for conflict in preview.conflicts)
                message = (
                    f"{preview.profile_count} profiles · {preview.save_count} saves · "
                    f"{preview.changed_file_count} files. Backup included."
                )
                if preview.backend_changed:
                    message += f" Backend: {request.target_backend.value}."
                if conflict_count:
                    message += f" Resolve {conflict_count} conflicts, then review again."
                self._feedback.set_text(message)
        except Exception as error:
            self._invalidate()
            self._ui.notify(f"Preview failed: {_error_message(error)}", type="negative")
        finally:
            self._set_busy(False)

    async def _execute(self) -> None:
        if self._busy or self._finished or self._reviewed is None:
            return
        request, preview = self._reviewed
        try:
            current_request = self._request()
        except ValueError:
            self._invalidate()
            return
        if not preview.ready or request != current_request:
            self._invalidate()
            return
        self._set_busy(True, editing=True)
        try:
            result = await self._migrate(ProfileMigrationExecution(migration=request, revision=preview.revision))
            self._finished = True
            self._reviewed = None
            if self._feedback is not None:
                self._feedback.set_text(f"{result.message}\nBackup: {result.backup_path}")
            self._ui.notify(result.message, type="positive")
        except Exception as error:
            self._invalidate()
            self._ui.notify(f"Migration failed: {_error_message(error)}", type="negative")
        finally:
            self._set_busy(False, editing=True)
