"""Dashboard-only name editor; mod discovery and persistence are added separately."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from nicegui.events import TableSelectionEventArguments, ValueChangeEventArguments

from .names import NameGroup, NameGroupEditorState
from .nicegui_protocols import ModWebUi
from .runtime_imports import ModWebUser
from .service_base import ModWebServiceSupport
from .types import ModWebAppTabDefinition, ModWebBasePageModel, ModWebPageModel


def render_names_editor(*, ui: ModWebUi, groups: tuple[NameGroup, ...], can_write: bool) -> None:
    """Render independent group drafts without writing game files."""
    group_ids = [group.group_id for group in groups]
    if len(group_ids) != len(set(group_ids)):
        raise ValueError("Name group ids must be unique.")

    if not groups:
        raise ValueError("The Names editor requires at least one supported name group.")

    ui.label("Editor preview · saves last for this page session. Game files are not connected yet.").classes(
        "mod-subtitle text-sm"
    )
    if not can_write:
        ui.label("You have read-only access to these name groups.").classes("mod-subtitle text-sm")
    with ui.column().classes("mod-names-groups w-full gap-4"):
        for group in groups:
            _render_name_group(ui=ui, state=NameGroupEditorState(group), can_write=can_write)


def _render_name_group(*, ui: ModWebUi, state: NameGroupEditorState, can_write: bool) -> None:
    rendered_names: tuple[str, ...] | None = None
    table_revision = 0

    def update_selection_controls() -> None:
        count = len(state.selected_indices)
        delete_button.set_text(f"Delete selected ({count})" if count else "Delete selected")
        delete_button.set_enabled(can_write and bool(count))

    def sync_views() -> None:
        nonlocal rendered_names, table_revision
        validation_message = state.validation_error
        dirty = state.dirty
        names = () if validation_message is not None else state.names
        count_label.set_text(
            "Invalid names" if validation_message is not None else f"{len(names)} name{'s' if len(names) != 1 else ''}"
        )
        status_label.set_text("Unsaved changes" if dirty else "No unsaved changes")
        error_label.set_text(validation_message or "")
        error_label.set_visibility(bool(validation_message))
        if view_tabs.value == "list":
            name_table.set_visibility(validation_message is None)
            if validation_message is None and names != rendered_names:
                # An old index can point to a different occurrence after an edit.
                table_revision += 1
                name_table.rows = [
                    {"id": f"{table_revision}:{index}", "index": index, "name": name}
                    for index, name in enumerate(names)
                ]
            if validation_message is None:
                rendered_names = names
            if not state.selected_indices and name_table.selected:
                name_table.selected.clear()
        raw_editor.set_value(state.raw_text)
        save_button.set_enabled(can_write and dirty and validation_message is None)
        revert_button.set_enabled(can_write and dirty)
        add_button.set_enabled(can_write and not validation_message)
        update_selection_controls()

    def raw_changed(event: ValueChangeEventArguments[str]) -> None:
        if not can_write:
            return
        text = event.value
        if text != state.raw_text:
            state.set_raw_text(text)
            sync_views()

    def add_name() -> None:
        if not can_write:
            return
        try:
            state.add_name(name_input.value or "")
        except ValueError as xcp:
            ui.notify(str(xcp), type="warning")
            return
        name_input.set_value("")
        sync_views()

    def selection_changed(event: TableSelectionEventArguments) -> None:
        if not can_write:
            return
        selection_is_current = state.validation_error is None and rendered_names == state.names
        indices: set[int] = set()
        for row in cast(list[object], event.selection):
            if not isinstance(row, Mapping):
                raise ValueError("Name selection must contain a row index.")
            selected_row = cast(Mapping[str, object], row)
            index = selected_row.get("index")
            row_id = selected_row.get("id")
            if type(index) is not int or not isinstance(row_id, str):
                raise ValueError("Name selection must contain a row id and index.")
            if not selection_is_current or row_id != f"{table_revision}:{index}":
                state.selected_indices.clear()
                name_table.selected.clear()
                update_selection_controls()
                ui.notify("The name list changed. Select names again.", type="warning")
                return
            indices.add(index)
        state.select(indices)
        update_selection_controls()

    def delete_selected() -> None:
        if can_write:
            state.delete_selected()
            sync_views()

    def save() -> None:
        if can_write:
            state.save()
            sync_views()
            ui.notify(f"{state.group.label} saved for this page session.", type="positive")

    def revert() -> None:
        if can_write:
            state.revert()
            sync_views()

    with ui.card().classes("mod-card mod-names-group w-full"):
        with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
            with ui.column().classes("gap-1"):
                ui.label(state.group.label).classes("mod-title text-lg")
                count_label = ui.label("").classes("mod-subtitle text-sm")
            status_label = ui.label("").classes("mod-subtitle text-xs")

        with ui.element("div").classes("mod-section-tabs-shell w-full"):
            with ui.tabs().classes("mod-section-tabs").props('aria-label="Name editor views"') as view_tabs:
                list_tab = ui.tab("list", label="List", icon="list").props('aria-label="List"').tooltip("List view")
                raw_tab = (
                    ui.tab("raw", label="Raw text", icon="notes")
                    .props('aria-label="Raw text"')
                    .tooltip("Edit names as raw text")
                )
        with ui.tab_panels(view_tabs, value="list", animated=False).classes("mod-names-view-panels w-full"):
            with ui.tab_panel(list_tab).classes("p-0"):
                with ui.row().classes("mod-names-add w-full items-start gap-2"):
                    name_input = (
                        ui.input("Name", placeholder="Enter a name")
                        .props("filled square dense stack-label hide-bottom-space color=accent")
                        .classes("mod-config-input grow min-w-0")
                    )
                    name_input.set_enabled(can_write)
                    name_input.on(
                        "keydown.enter",
                        add_name,
                        js_handler="""(event) => {
                            // Keep Enter available for confirming an IME candidate.
                            if (event.isComposing || event.keyCode === 229 || event.repeat) return;
                            emit();
                        }""",
                    )
                    add_button = (
                        ui.button("Add name", icon="add", on_click=add_name).props("no-caps").classes("mod-list-button")
                    )
                delete_button = (
                    ui.button("Delete selected", icon="delete", on_click=delete_selected)
                    .props("no-caps flat")
                    .classes("mod-list-button danger")
                )
                name_table = (
                    ui.table(
                        columns=[{"name": "name", "label": "Name", "field": "name", "align": "left"}],
                        rows=[],
                        row_key="id",
                        selection="multiple" if can_write else None,
                        pagination=25,
                        on_select=selection_changed,
                    )
                    .props("dark flat bordered wrap-cells")
                    .classes("mod-names-table w-full")
                )
                name_table.add_slot("no-data", '<div class="mod-subtitle q-pa-md">No names in this group.</div>')
            with ui.tab_panel(raw_tab).classes("p-0"):
                ui.label("Separate names with commas or line breaks. Blank entries are ignored.").classes(
                    "mod-subtitle text-sm"
                )
                raw_editor = (
                    ui.textarea("Names", value=state.raw_text, on_change=raw_changed)
                    .props("filled square stack-label hide-bottom-space rows=10 spellcheck=false color=accent")
                    .classes("mod-config-input mod-names-raw w-full")
                )
                if not can_write:
                    raw_editor.props("readonly")

        error_label = ui.label("").classes("text-negative text-sm")
        with ui.row().classes("w-full items-center gap-2"):
            save_button = (
                ui.button("Save group", icon="save", on_click=save).props("no-caps").classes("mod-list-button")
            )
            revert_button = (
                ui.button("Revert changes", on_click=revert).props("no-caps flat").classes("mod-list-button secondary")
            )
        view_tabs.on_value_change(sync_views)
        sync_views()


class ModWebAppPageNamesMixin(ModWebServiceSupport):
    def _render_names_section(
        self,
        *,
        ui: ModWebUi,
        model: ModWebBasePageModel,
        user: ModWebUser,
        tab: ModWebAppTabDefinition,
    ) -> None:
        del tab
        if not isinstance(model, ModWebPageModel):
            raise TypeError("The Names tab requires a full mod page model.")
        if not self._user_has_level(user, model.config_read_level):
            self._render_flat_tab_empty_state(
                ui=ui,
                title="Names",
                description=f"{model.config_read_level.name.title()} access is required to view names.",
            )
            return
        if model.name_groups is None:
            self._render_flat_tab_empty_state(
                ui=ui,
                title="Names",
                description="Names are not available for this app.",
                detail_text="A supported naming mod is required.",
            )
            return
        if not model.name_groups:
            self._render_flat_tab_empty_state(
                ui=ui,
                title="Names",
                description="No name groups available yet.",
                detail_text="The naming mod has not provided any groups.",
            )
            return
        render_names_editor(
            ui=ui,
            groups=model.name_groups,
            can_write=self._user_has_level(user, model.config_write_level),
        )
