"""Per-group editor for mod-provided name pools."""

from __future__ import annotations

from collections import Counter
from collections.abc import Awaitable, Callable
from typing import Literal, cast
from urllib.parse import quote

from nicegui.element import Element
from nicegui.elements.button import Button
from nicegui.events import ValueChangeEventArguments

from apps._mod_models import mod_capabilities_for_scope
from apps._names import (
    NAMES_DOWNLOAD_ROUTE, NameGroup, NameGroupEntry, NameGroupError, NodeNameGroupUpdate, name_list_archive_filename,
    unique_name_groups,
)

from .app_names import write_name_group
from .constants import _SAME_ORIGIN_NODE_PROXY_BASE
from .names import NameGroupEditorState
from .nicegui_protocols import ModWebUi
from .runtime_imports import ModWebUser
from .service_base import ModWebServiceSupport
from .types import ModWebAppTabDefinition, ModWebBasePageModel, ModWebPageModel
from .utils import _resolve_app_scope

type NameSortOrder = Literal["original", "ascending", "descending", "duplicates"]

_NAME_SORT_OPTIONS: dict[NameSortOrder, str] = {
    "original": "Original order",
    "ascending": "A-Z",
    "descending": "Z-A",
    "duplicates": "Duplicates",
}

type NameGroupSave = Callable[[NameGroup, tuple[str, ...]], Awaitable[NameGroup]]


def _name_apply_message(group: NameGroup, *, client_installation_required: bool) -> str:
    if client_installation_required:
        if group.restart_required:
            return "Each player must install the updated name files and restart their game."
        return (
            "Each player uses their own name files. After installation, new name assignments use the updated list "
            "within about 5 seconds; existing names stay unchanged."
        )
    return (
        "Restart the app to apply changes."
        if group.restart_required
        else "Reloads in about 5 seconds; existing names stay unchanged."
    )


def render_names_editor(
    *,
    ui: ModWebUi,
    groups: tuple[NameGroupEntry, ...],
    can_write: bool,
    on_save: NameGroupSave | None = None,
    client_installation_required: bool = False,
) -> None:
    """Keep each draft independent, accepting changes only after persistence succeeds."""
    unique_name_groups(groups)

    if not groups:
        raise ValueError("The Names editor requires at least one supported name group.")

    if on_save is None:
        ui.label("Editor preview · saves last for this page session. Game files are not connected yet.").classes(
            "mod-subtitle text-sm"
        )
    else:
        ui.label("Save groups separately. Repeated names are more likely to be chosen.").classes("mod-subtitle text-sm")
    if not can_write:
        ui.label("You have read-only access to these name groups.").classes("mod-subtitle text-sm")
    with ui.column().classes("mod-names-groups w-full gap-4"):
        first_group = True
        for group in groups:
            if isinstance(group, NameGroupError):
                with ui.card().classes("mod-card mod-names-group w-full"):
                    ui.label(group.label).classes("mod-title text-lg")
                    ui.label(f"Could not load names: {group.load_error}").classes("text-negative text-sm")
                continue
            _render_name_group(
                ui=ui,
                state=NameGroupEditorState(group),
                can_write=can_write,
                on_save=on_save,
                initially_open=first_group,
                client_installation_required=client_installation_required,
            )
            first_group = False


def _render_name_group(
    *,
    ui: ModWebUi,
    state: NameGroupEditorState,
    can_write: bool,
    on_save: NameGroupSave | None,
    initially_open: bool,
    client_installation_required: bool,
) -> None:
    rendered_names: tuple[str, ...] | None = None
    list_revision = 0
    rendered_filter: str | None = None
    rendered_chips: list[tuple[str, Element]] = []
    visible_count = 0
    rendered_sort: NameSortOrder = "original"
    counted_names: tuple[str, ...] | None = None
    name_counts: Counter[str] = Counter()
    is_saving = False

    def can_save() -> bool:
        return can_write and not is_saving and state.dirty and state.save_error is None

    def included_in_sort(name: str, sort_order: NameSortOrder) -> bool:
        return sort_order != "duplicates" or name_counts[name] > 1

    def update_selection_controls() -> None:
        count = len(state.selected_indices)
        delete_button.set_text(f"Delete selected ({count})" if count else "Delete selected")
        delete_button.set_enabled(can_write and not is_saving and bool(count))
        query = (filter_input.value or "").strip().casefold()
        sort_order = cast(NameSortOrder, sort_input.value)
        hidden = sum(
            not included_in_sort(state.names[index], sort_order) or query not in state.names[index].casefold()
            for index in state.selected_indices
        )
        hidden_selection_label.set_text(f"{hidden} selected hidden by filter" if hidden else "")
        hidden_selection_label.set_visibility(hidden > 0)

    def sync_views() -> None:
        nonlocal rendered_names, rendered_filter, rendered_sort, list_revision, visible_count, counted_names
        validation_message = state.validation_error
        dirty = state.dirty
        names = () if validation_message is not None else state.names
        save_validation_message = state.save_error if dirty else validation_message
        if validation_message is not None:
            count_label.set_text("Invalid names")
            counted_names = None
        elif names is not counted_names:
            name_counts.clear()
            name_counts.update(names)
            count_label.set_text(f"{len(names)} name{'s' if len(names) != 1 else ''} · {len(name_counts)} unique")
            counted_names = names
        status_label.set_text("Saving…" if is_saving else "Unsaved changes" if dirty else "")
        error_label.set_text(save_validation_message or "")
        error_label.set_visibility(bool(save_validation_message))
        query = (filter_input.value or "").strip().casefold()
        sort_order = cast(NameSortOrder, sort_input.value)
        if sort_order not in _NAME_SORT_OPTIONS:
            raise ValueError(f"Invalid name sort order: {sort_order!r}")
        if view_tabs.value == "list" and validation_message is None:
            if names != rendered_names or sort_order != rendered_sort:
                list_revision += 1
                chips.clear()
                rendered_chips.clear()
                ordered_names = [(index, name) for index, name in enumerate(names) if included_in_sort(name, sort_order)]
                if sort_order in {"ascending", "descending"}:
                    ordered_names.sort(key=lambda item: item[1].casefold(), reverse=sort_order == "descending")
                with chips:
                    for index, name in ordered_names:
                        chip = (
                            add_chip(index, name, list_revision)
                            if can_write
                            else ui.label(name).classes("mod-names-chip")
                        )
                        rendered_chips.append((name.casefold(), chip))
                rendered_names = names
                rendered_sort = sort_order
                rendered_filter = None
            if query != rendered_filter:
                visible_count = 0
                for name, chip in rendered_chips:
                    visible = query in name
                    chip.set_visibility(visible)
                    visible_count += int(visible)
                empty_label.set_text(
                    "No names yet."
                    if not names
                    else "No duplicate names."
                    if sort_order == "duplicates" and not query
                    else "No matching names."
                )
                rendered_filter = query
        chips.set_visibility(validation_message is None)
        empty_label.set_visibility(validation_message is None and visible_count == 0)
        save_button.set_enabled(can_save())
        revert_button.set_enabled(can_write and not is_saving and dirty)
        add_button.set_enabled(can_write and not is_saving and validation_message is None)
        name_input.set_enabled(can_write and not is_saving)
        raw_editor.set_enabled(not is_saving)
        update_selection_controls()

    def raw_changed(event: ValueChangeEventArguments[str]) -> None:
        nonlocal rendered_names, list_revision
        if not can_write or is_saving:
            return
        text = event.value
        if text != state.raw_text:
            state.set_raw_text(text)
            rendered_names = None
            list_revision += 1
            sync_views()

    def add_name() -> None:
        if not can_write or is_saving:
            return
        try:
            state.add_name(name_input.value or "")
        except ValueError as xcp:
            ui.notify(str(xcp), type="warning")
            return
        name_input.set_value("")
        raw_editor.set_value(state.raw_text)
        sync_views()

    def add_chip(index: int, name: str, revision: int) -> Button:
        def toggle() -> None:
            if not can_write or is_saving or revision != list_revision:
                return
            selected = state.selected_indices.copy()
            if index in selected:
                selected.remove(index)
            else:
                selected.add(index)
            state.select(selected)
            chip.classes(
                add="selected" if index in selected else None, remove=None if index in selected else "selected"
            )
            chip.props(f'aria-pressed="{"true" if index in selected else "false"}"')
            update_selection_controls()

        selected = index in state.selected_indices
        chip = (
            ui.button(name, on_click=toggle)
            .props(f'no-caps flat aria-pressed="{str(selected).lower()}"')
            .classes("mod-names-chip selected" if selected else "mod-names-chip")
        )
        return chip

    def delete_selected() -> None:
        if can_write and not is_saving:
            state.delete_selected()
            raw_editor.set_value(state.raw_text)
            sync_views()

    async def persist() -> None:
        nonlocal is_saving, rendered_names
        if not can_save() or on_save is None:
            return
        state.select(set())
        rendered_names = None
        is_saving = True
        sync_views()
        try:
            saved = await on_save(state.group, state.names)
            state.save(saved)
            raw_editor.set_value(state.raw_text)
            message = _name_apply_message(saved, client_installation_required=client_installation_required)
            if saved.warning:
                ui.notify(f"{saved.warning} {message}", type="warning")
            else:
                ui.notify(f"{saved.label} saved. {message}", type="positive")
        except Exception as xcp:
            ui.notify(f"Could not save names: {xcp}", type="negative")
        finally:
            is_saving = False
            sync_views()

    def save() -> Awaitable[None] | None:
        nonlocal rendered_names
        if not can_save():
            return None
        if on_save is not None:
            return persist()
        state.save()
        raw_editor.set_value(state.raw_text)
        rendered_names = None
        sync_views()
        ui.notify(f"{state.group.label} saved for this page session.", type="positive")
        return None

    def revert() -> None:
        if can_write and not is_saving:
            state.revert()
            raw_editor.set_value(state.raw_text)
            sync_views()

    with ui.element("details").classes("mod-card mod-names-group w-full").props("open" if initially_open else ""):
        with ui.element("summary").classes("mod-names-summary w-full"):
            with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                with ui.column().classes("gap-1"):
                    ui.label(state.group.label).classes("mod-title text-lg")
                    count_label = ui.label("").classes("mod-subtitle text-sm")
                status_label = ui.label("").classes("mod-names-status text-xs")

        if on_save is not None:
            ui.label(
                _name_apply_message(state.group, client_installation_required=client_installation_required)
            ).classes("mod-subtitle text-sm")
        if not state.group.supports_commas:
            ui.label("Commas in names become spaces when saved.").classes("mod-subtitle text-sm")

        error_label = ui.label("").classes("text-negative text-sm")
        with ui.row().classes("w-full items-center gap-3 flex-wrap"):
            with ui.row().classes("items-center gap-2"):
                save_button = (
                    ui.button("Save group", icon="save", on_click=save).props("no-caps").classes("mod-list-button")
                )
                revert_button = (
                    ui.button("Revert changes", on_click=revert)
                    .props("no-caps flat")
                    .classes("mod-list-button secondary")
                )

            with ui.element("div").classes("mod-section-tabs-shell"):
                with (
                    ui.tabs()
                    .classes("mod-section-tabs mod-names-tabs")
                    .props('aria-label="Name editor views"') as view_tabs
                ):
                    list_tab = ui.tab("list", label="List", icon="list").props('aria-label="List"').tooltip("List view")
                    raw_tab = (
                        ui.tab("raw", label="Raw text", icon="notes")
                        .props('aria-label="Raw text"')
                        .tooltip("Edit names as raw text")
                    )
        with ui.tab_panels(view_tabs, value="list", animated=False).classes("mod-names-view-panels w-full"):
            with ui.tab_panel(list_tab).classes("p-0"):
                with ui.row().classes("mod-names-add w-full items-center gap-2"):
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
                hidden_selection_label = ui.label("").classes("mod-subtitle text-xs")
                with ui.row().classes("mod-names-filter-bar w-full items-center gap-2"):
                    filter_input = (
                        ui.input("Filter names", placeholder="Search names", on_change=lambda: sync_views())
                        .props("filled square dense stack-label hide-bottom-space clearable color=accent")
                        .classes("mod-config-input mod-names-filter grow min-w-0")
                    )
                    sort_input = (
                        ui.select(
                            _NAME_SORT_OPTIONS,
                            value="original",
                            label="Sort",
                            on_change=lambda: sync_views(),
                        )
                        .props(
                            "filled square dense stack-label hide-bottom-space color=accent options-dark "
                            "popup-content-class=mod-setting-menu"
                        )
                        .classes("mod-config-input mod-names-sort")
                    )
                chips = ui.row().classes("mod-names-chips w-full")
                empty_label = ui.label("").classes("mod-subtitle text-sm")
            with ui.tab_panel(raw_tab).classes("p-0"):
                ui.label(
                    "Separate names with commas or line breaks. Quote names containing commas and double any quotes "
                    "inside them. Blank entries are ignored."
                ).classes("mod-subtitle text-sm")
                raw_editor = (
                    ui.textarea("Names", value=state.raw_text, on_change=raw_changed)
                    .props("filled square stack-label hide-bottom-space rows=10 spellcheck=false color=accent")
                    .classes("mod-config-input mod-names-raw w-full")
                )
                if not can_write:
                    raw_editor.props("readonly")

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
        on_saved: Callable[[], None] | None = None,
    ) -> None:
        del tab
        if not isinstance(model, ModWebPageModel):
            raise TypeError("The Names tab requires a full mod page model.")
        app_scope = _resolve_app_scope(app_name=model.app_name, app_scope=model.app_scope)
        client_installation_required = mod_capabilities_for_scope(app_scope).requires_client_name_files
        if model.name_groups is not None and client_installation_required:

            async def download_names() -> None:
                await self._start_download(
                    ui=ui,
                    user=user,
                    model=model,
                    url=(
                        f"{_SAME_ORIGIN_NODE_PROXY_BASE}/{quote(model.node_name, safe='')}"
                        f"/apps/{quote(model.app_name, safe='')}{NAMES_DOWNLOAD_ROUTE}"
                    ),
                    message=f"Preparing name files for {model.app_friendly}.",
                    filenames=(name_list_archive_filename(model.app_name),),
                )

            ui.button("Download names", icon="download", on_click=download_names).props("no-caps").classes(
                "mod-list-button"
            )
            ui.label(
                "Download the saved name files and extract the ZIP into your game’s Mods directory, "
                "replacing the existing files. Requires the matching naming mods from the client pack."
            ).classes("mod-subtitle text-sm")
        if not self._user_has_level(user, model.config_read_level):
            self._render_flat_tab_empty_state(
                ui=ui,
                title="Names",
                description=f"{model.config_read_level.name.title()} access is required to use the Names editor.",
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

        async def save_group(group: NameGroup, names: tuple[str, ...]) -> NameGroup:
            saved = await write_name_group(
                self, self._remote_node_link(model.node_name), model.app_name, user, group.group_id,
                NodeNameGroupUpdate(names=names, expected_revision=group.revision), required_level=model.config_write_level,
            )
            if on_saved is not None and saved.revision != group.revision:
                on_saved()
            return saved

        render_names_editor(
            ui=ui,
            groups=model.name_groups,
            can_write=self._user_has_level(user, model.config_write_level),
            on_save=save_group,
            client_installation_required=client_installation_required,
        )
