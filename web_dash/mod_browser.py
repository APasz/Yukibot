from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import Literal, TypedDict, cast
from urllib.parse import urlencode

from nicegui.elements.button import Button
from nicegui.elements.checkbox import Checkbox
from nicegui.elements.dialog import Dialog
from nicegui.elements.label import Label
from nicegui.elements.notification import Notification
from nicegui.elements.table import Table
from nicegui.events import TableSelectionEventArguments

import config
from _security import Power_Level
from apps._config import ClientPackPolicy, ModDownloadBlockReason, ModPlacement, ModType
from apps._mod_catalog import ModAction, ModSourceKind
from node_api.mod import (
    NodeModEntry,
    NodeModMutationAction,
    required_mod_mutation_level,
)
from node_api.operations import NodeOperationKind

from .constants import log
from .mod_client_pack import ClientPackPanel
from .mod_metadata import ModMetadataPanel
from .mod_page_context import VIRTUALIZED_LIST_MIN_ITEMS as _VIRTUALIZED_LIST_MIN_ITEMS
from .mod_page_context import ModPageContext
from .mod_page_services import ModBrowserServices, ModPageServices
from .mod_upload_controls import ModUploadControls
from .nicegui_protocols import (
    ModWebEventArgumentsContainer,
    ModWebValueContainer,
    _value_as_object,
    _value_as_text,
)
from .notifications import (
    dismiss_operation_notification,
    finish_operation_notification,
    start_operation_notification,
)
from .types import (
    ModDownloadKind,
    ModWebModlistFormat,
    ModWebModSortOrder,
    _ModWebEnableableControl,
    _ModWebModToolbarBindings,
)
from .ui_helpers import copy_text_to_clipboard


class _VirtualModRow(TypedDict):
    id: str
    friendly: str
    file: str
    source: str
    size: str
    update_available: bool
    placement: str
    policy: str
    type: str
    type_tone: str
    downloadable: bool
    download_block_label: str
    download_status: str
    download_status_blocked: bool
    source_page_label: str
    source_page_url: str | None
    show_source: bool
    selection_mode: bool
    selectable: bool
    show_download_block: bool
    show_placement: bool
    show_policy: bool
    client_requirement_label: str | None
    state_class: str


_VirtualModAction = Literal["details", "download"]


class ModBrowser:
    """Browse indexed mods and coordinate independently owned page features."""

    def __init__(
        self,
        *,
        page: ModPageContext,
        services: ModPageServices,
        mod_update_check_badge: Label | None = None,
    ) -> None:
        self.page = page
        self.services: ModBrowserServices = services
        self.checkboxes: dict[str, Checkbox] = {}
        self.virtual_mod_table: Table | None = None
        self.virtual_mod_rows: list[_VirtualModRow] = []
        self.mod_options = self.services._mod_options(self.page.model.mods.mods)
        self.show_search: bool = len(self.mod_options) > 1
        self.show_sort: bool = len(self.mod_options) > 1
        self.current_search_query: str = self.page.model.search_query
        self.current_sort_order: ModWebModSortOrder = self.page.model.mod_sort_order
        self.downloadable_entries_by_id: dict[str, NodeModEntry] = {
            entry.id: entry
            for entry in self.page.model.mods.mods
            if entry.source is ModSourceKind.LOCAL
            and entry.supports_action(ModAction.DOWNLOAD)
        }
        self.downloadable_ids: tuple[str, ...] = tuple(self.downloadable_entries_by_id)
        self.selected_mod_ids: set[str] = set()
        self._updating_selection_controls = False
        self.entries_by_id = {entry.id: entry for entry in page.model.mods.mods}
        self.mod_selection_mode: bool = False
        self.deletable_ids: tuple[str, ...] = tuple(
            entry.id
            for entry in self.page.model.mods.mods
            if NodeModMutationAction.DELETE
            in self.services._available_mod_actions(user=self.page.user, entry=entry)
        )
        self.downloadable_id_set: frozenset[str] = frozenset(self.downloadable_ids)
        self.deletable_id_set: frozenset[str] = frozenset(self.deletable_ids)
        self.selectable_ids: tuple[str, ...] = tuple(
            entry.id
            for entry in self.page.model.mods.mods
            if entry.id in self.downloadable_id_set or entry.id in self.deletable_id_set
        )
        self.selectable_id_set: frozenset[str] = frozenset(self.selectable_ids)
        self.selection_button: Button | None = None
        self.select_all_button: Button | None = None
        self.clear_selection_button: Button | None = None
        self.download_button: Button | None = None
        self.selection_delete_button: Button | None = None
        self.normal_action_buttons: tuple[Button, ...] = ()
        self.delete_control: _ModWebEnableableControl | None = None
        self.result_count_label: Label | None = None
        self.delete_selected_button: Button | None = None
        self.update_check_entries: tuple[NodeModEntry, ...] = tuple(
            entry
            for entry in self.page.model.mods.mods
            if entry.source is ModSourceKind.LOCAL
        )
        self.available_update_mod_ids: set[str] = (
            set(
                self.services._cached_mod_update_ids(
                    model=self.page.model, entries=self.update_check_entries
                )
            )
            if self.page.model.app_scope == config.AppScopes.factorio.value
            and self.services._user_has_level(self.page.user, Power_Level.user)
            else set()
        )
        self.checking_all_mod_updates = False
        self._update_check_task: asyncio.Task[None] | None = None
        self._closed = False
        self.mod_update_check_badge = mod_update_check_badge
        self._mod_download_rows = page.ui.refreshable(self._render_mod_download_rows)
        self.modlist_dialog = page.ui.dialog()
        self.delete_dialog = page.ui.dialog()
        self.uploads = ModUploadControls(page=page, services=services)
        self.client_pack = ClientPackPanel(page=page, services=services)
        self.metadata = ModMetadataPanel(page=page, services=services)
        services._register_client_cleanup(ui=page.ui, cleanup=self.close)

    def close(self) -> None:
        """Stop update checks when the rendered section is removed."""
        self._closed = True
        if self._update_check_task is not None:
            self._update_check_task.cancel()

    def update_result_count(self, visible_count: int) -> None:
        if self.result_count_label is None:
            return
        self.result_count_label.set_text(
            self.services._mod_result_count_label(
                visible_count=visible_count,
                total_count=len(self.page.model.mods.mods),
            )
        )

    def set_current_update_check(self, entry: NodeModEntry | None) -> None:
        if self._closed or self.mod_update_check_badge is None:
            return
        if entry is None:
            self.services._set_element_visibility(
                self.mod_update_check_badge, visible=False
            )
            return
        self.mod_update_check_badge.set_text(f"Checking {entry.friendly}")
        self.services._set_element_visibility(self.mod_update_check_badge, visible=True)

    async def check_all_mod_updates(self) -> None:
        if self._closed:
            return
        if self.checking_all_mod_updates:
            self.page.ui.notify(
                "Mod update checks are already running.", type="warning"
            )
            return
        self.checking_all_mod_updates = True
        self._update_check_task = asyncio.current_task()
        total_mod_count = len(self.update_check_entries)
        notification: Notification | None = None
        try:
            notification = start_operation_notification(
                ui=self.page.ui,
                message=f"Checking {total_mod_count} mod{'s' if total_mod_count != 1 else ''} for updates…",
            )
            batch_result = await self.services._check_all_mod_updates(
                model=self.page.model,
                entries=self.update_check_entries,
                user=self.page.user,
                on_checking=self.set_current_update_check,
            )
            if self._closed:
                dismiss_operation_notification(notification)
                return
            self.available_update_mod_ids.clear()
            self.available_update_mod_ids.update(batch_result.update_mod_ids)
            self._mod_download_rows.refresh(self.current_search_query)
            available_update_count = len(batch_result.update_mod_ids)
            failure_count = len(batch_result.failed_mod_ids)
            message = (
                f"Checked {batch_result.checked_mod_count} mod"
                f"{'s' if batch_result.checked_mod_count != 1 else ''}: "
                f"{available_update_count} update{'s' if available_update_count != 1 else ''} available."
            )
            if failure_count:
                message = (
                    f"{message} {failure_count} mod"
                    f"{'s' if failure_count != 1 else ''} could not be checked."
                )
            finish_operation_notification(
                ui=self.page.ui,
                notification=notification,
                message=message,
                tone="warning" if failure_count else "positive",
            )
        except asyncio.CancelledError:
            dismiss_operation_notification(notification)
            raise
        except Exception as xcp:
            if self._closed:
                dismiss_operation_notification(notification)
                return
            log.warning(
                "Bulk mod update check failed: node=%s app=%s error=%s",
                self.page.model.node_name,
                self.page.model.app_name,
                xcp,
            )
            finish_operation_notification(
                ui=self.page.ui,
                notification=notification,
                message=f"Mod update checks failed: {xcp}",
                tone="negative",
            )
            return
        finally:
            self._update_check_task = None
            self.checking_all_mod_updates = False
            self.set_current_update_check(None)

    def selected_downloadable_mod_ids_in_page_order(self) -> tuple[str, ...]:
        return tuple(
            entry.id
            for entry in self.page.model.mods.mods
            if entry.id in self.selected_mod_ids
            and entry.id in self.downloadable_id_set
        )

    def selected_deletable_mod_ids_in_page_order(self) -> tuple[str, ...]:
        return tuple(
            entry.id
            for entry in self.page.model.mods.mods
            if entry.id in self.selected_mod_ids and entry.id in self.deletable_id_set
        )

    def update_count(self) -> None:
        selected_downloadable_count = sum(
            mod_id in self.downloadable_id_set for mod_id in self.selected_mod_ids
        )
        selected_deletable_count = sum(
            mod_id in self.deletable_id_set for mod_id in self.selected_mod_ids
        )
        for normal_action_button in self.normal_action_buttons:
            normal_action_button.set_visibility(not self.mod_selection_mode)
        self.metadata.set_selection_mode(self.mod_selection_mode)
        if self.select_all_button is not None:
            self.select_all_button.set_visibility(self.mod_selection_mode)
            self.select_all_button.set_enabled(bool(self.selectable_ids))
        if self.clear_selection_button is not None:
            self.clear_selection_button.set_visibility(self.mod_selection_mode)
            self.clear_selection_button.set_enabled(bool(self.selected_mod_ids))
        if self.selection_button is not None:
            self.selection_button.set_visibility(self.mod_selection_mode)
            self.selection_button.set_text("Done")
            self.selection_button.set_enabled(True)
        if self.download_button is not None:
            self.download_button.set_visibility(self.mod_selection_mode)
            self.download_button.set_text(f"Download {selected_downloadable_count}")
            self.download_button.set_enabled(selected_downloadable_count > 0)
        if self.selection_delete_button is not None:
            self.selection_delete_button.set_visibility(self.mod_selection_mode)
            self.selection_delete_button.set_text(
                self.services._delete_selection_label(
                    selected_count=selected_deletable_count
                )
            )
            self.selection_delete_button.set_enabled(selected_deletable_count > 0)
        if self.delete_control is not None:
            self.delete_control.set_enabled(selected_deletable_count > 0)

    def set_selected(self, mod_id: str, selected: bool) -> None:
        if self._updating_selection_controls:
            return
        if selected:
            self.selected_mod_ids.add(mod_id)
        else:
            self.selected_mod_ids.discard(mod_id)
        self.update_count()

    def select_all(self) -> None:
        self.selected_mod_ids.update(self.selectable_ids)
        self._sync_selection_controls()

    def clear_selection(self) -> None:
        self.selected_mod_ids.clear()
        self._sync_selection_controls()

    def _sync_selection_controls(self) -> None:
        self._updating_selection_controls = True
        try:
            for mod_id, checkbox in self.checkboxes.items():
                checkbox.set_value(mod_id in self.selected_mod_ids)
        finally:
            self._updating_selection_controls = False
        if self.virtual_mod_table is not None:
            selected_rows = [
                row
                for row in self.virtual_mod_rows
                if row["id"] in self.selected_mod_ids
            ]
            self.virtual_mod_table.selected = cast(
                list[dict[object, object]], cast(object, selected_rows)
            )
            self.virtual_mod_table.update()
        self.update_count()

    def start_mod_selection(self) -> None:
        self.mod_selection_mode = True
        self.clear_selection()
        self._mod_download_rows.refresh(self.current_search_query)

    def exit_mod_selection(self) -> None:
        self.mod_selection_mode = False
        self.clear_selection()
        self._mod_download_rows.refresh(self.current_search_query)

    async def download_selected_mods(self, mod_ids: tuple[str, ...]) -> None:
        selected_ids = frozenset(mod_ids)
        mod_names = tuple(
            self.downloadable_entries_by_id[mod_id].name for mod_id in mod_ids
        )
        excluded_names = tuple(
            entry.name
            for entry in self.downloadable_entries_by_id.values()
            if entry.id not in selected_ids
        )
        selected_query_length = len(urlencode({"mod_name": mod_names}, doseq=True))
        excluded_query_length = len(urlencode({"mod_name": excluded_names}, doseq=True))
        use_excluded_names = excluded_query_length < selected_query_length
        query: str = urlencode(
            self.services._download_query(
                enabled_only=False,
                selected_only=True,
                excluded_only=use_excluded_names,
                mod_names=excluded_names if use_excluded_names else mod_names,
            ),
            doseq=True,
        )
        await self.services._start_download(
            ui=self.page.ui,
            user=self.page.user,
            model=self.page.model,
            url=f"{self.services._download_base_url(self.page.model)}?{query}",
            message=self.services._download_feedback_message(
                kind=ModDownloadKind.SELECTED,
                app_friendly=self.page.model.app_friendly,
                selected_count=len(mod_ids),
            ),
            filenames=(f"{self.page.model.app_name}-selected-mods.zip",),
        )

    async def download_selected(self) -> None:
        mod_ids = self.selected_downloadable_mod_ids_in_page_order()
        if not mod_ids:
            self.page.ui.notify("Select at least one downloadable mod.", type="warning")
            return
        await self.download_selected_mods(mod_ids)

    async def _delete_selected(self) -> None:
        mod_ids = self.selected_deletable_mod_ids_in_page_order()
        if not mod_ids:
            self.page.ui.notify(
                "Select at least one deletable mod first.", type="warning"
            )
            return
        deleted_count = 0
        try:
            for mod_id in mod_ids:
                await self.services._mutate_mod(
                    model=self.page.model,
                    entry=self.entries_by_id[mod_id],
                    action=NodeModMutationAction.DELETE,
                    user=self.page.user,
                )
                self.selected_mod_ids.discard(mod_id)
                deleted_count += 1
        except Exception as xcp:
            if deleted_count:
                self._sync_selection_controls()
                self.delete_dialog.close()
                self.page.ui.notify(
                    f"Deleted {deleted_count} of {len(mod_ids)} mods. Mod delete failed: {xcp}",
                    type="negative",
                )
                self.services._guarded_reload(ui=self.page.ui)
            else:
                self.page.ui.notify(f"Mod delete failed: {xcp}", type="negative")
            return
        self.delete_dialog.close()
        mod_label: str = "mod" if len(mod_ids) == 1 else "mods"
        self.page.ui.notify(f"Deleted {len(mod_ids)} {mod_label}.", type="positive")
        self.services._guarded_reload(ui=self.page.ui)

    async def delete_selected(self) -> None:
        if self.delete_selected_button is None:
            raise RuntimeError("Delete selected mods button was not rendered.")
        await self.services._run_with_loading_button(
            button=self.delete_selected_button,
            action=self._delete_selected,
        )

    def _render_mod_download_rows(self, search_query: str) -> None:
        self.checkboxes.clear()
        self.virtual_mod_table = None
        self.virtual_mod_rows = []
        if not self.page.model.mods.mods:
            self.update_result_count(0)
            return

        filtered_mods = self.services._filter_mod_entries(
            mods=self.page.model.mods.mods,
            options=self.mod_options,
            search_query=search_query,
        )
        filtered_mods = self.services._sort_mod_entries(
            filtered_mods, self.current_sort_order
        )
        self.update_result_count(len(filtered_mods))
        if not filtered_mods:
            with self.page.ui.card().classes("mod-setting-card locked w-full"):
                self.page.ui.label("No mods match that search.").classes(
                    "mod-subtitle text-sm"
                )
            return

        if len(filtered_mods) >= _VIRTUALIZED_LIST_MIN_ITEMS and callable(
            getattr(self.page.ui, "table", None)
        ):
            mod_by_id: dict[str, NodeModEntry] = {
                entry.id: entry for entry in filtered_mods
            }

            def virtual_row(entry: NodeModEntry) -> _VirtualModRow:
                source_page = self.services._mod_source_page(entry)
                downloadable = (
                    self.page.capabilities.supports_raw_download
                    and self.services._mod_download_url(
                        model=self.page.model, entry=entry
                    )
                    is not None
                    and entry.supports_action(ModAction.DOWNLOAD)
                )
                show_source_page_link = (
                    source_page is not None
                    and not entry.download_is_policy_blocked
                    and not downloadable
                )
                if show_source_page_link:
                    assert source_page is not None
                    source_page_label = source_page.name
                    source_page_url: str | None = source_page.url
                else:
                    source_page_label = ""
                    source_page_url = None
                return {
                    "id": entry.id,
                    "friendly": entry.friendly,
                    "file": entry.name,
                    "source": entry.source.label,
                    "size": entry.size_text,
                    "update_available": entry.id in self.available_update_mod_ids,
                    "placement": entry.placement.label,
                    "policy": (
                        ""
                        if entry.client_pack.policy is ClientPackPolicy.REQUIRED
                        else entry.client_pack.policy.label
                    ),
                    "type": entry.mod_type.label,
                    "type_tone": self.services._mod_type_badge_tone(entry.mod_type),
                    "downloadable": downloadable,
                    "download_block_label": entry.download_block_label
                    or "Not downloadable",
                    "download_status": self.services._mod_download_unavailable_label(
                        entry
                    ),
                    "download_status_blocked": entry.download_is_policy_blocked,
                    "source_page_label": source_page_label,
                    "source_page_url": source_page_url,
                    "show_source": not show_source_page_link,
                    "selection_mode": self.mod_selection_mode,
                    "selectable": self.mod_selection_mode
                    and entry.id in self.selectable_id_set,
                    "show_download_block": entry.download_is_policy_blocked
                    and not (
                        entry.mod_type is ModType.SERVER
                        and entry.download_block_reason
                        == ModDownloadBlockReason.SERVER_ONLY.value
                    ),
                    "show_placement": entry.placement is ModPlacement.CLIENT_ONLY,
                    "show_policy": entry.client_pack.policy
                    is not ClientPackPolicy.REQUIRED,
                    "client_requirement_label": self.services._mod_client_requirement(
                        entry
                    ),
                    "state_class": (
                        "blocked"
                        if entry.download_is_policy_blocked
                        else (
                            "mod-row-disabled"
                            if entry.placement is ModPlacement.SERVER_DISABLED
                            else ""
                        )
                    ),
                }

            rows: list[_VirtualModRow] = [virtual_row(entry) for entry in filtered_mods]
            columns: list[dict[str, object]] = [
                {
                    "name": "friendly",
                    "label": "Mod",
                    "field": "friendly",
                    "align": "left",
                },
            ]

            def sync_virtual_selection(event: "TableSelectionEventArguments") -> None:
                visible_selectable_ids: set[str] = {
                    row["id"] for row in rows if row["selectable"]
                }
                self.selected_mod_ids.difference_update(visible_selectable_ids)
                selection_rows: list[object] = cast(
                    list[object],
                    cast(object, event.selection),
                )
                for raw_row in selection_rows:
                    row: Mapping[str, object] = cast(Mapping[str, object], raw_row)
                    mod_id: str = str(row.get("id", ""))
                    if mod_id in visible_selectable_ids:
                        self.selected_mod_ids.add(mod_id)
                self.update_count()

            opened_dialogs: dict[str, Dialog] = {}

            def open_virtual_mod(mod_id: str) -> None:
                entry: NodeModEntry | None = mod_by_id.get(mod_id)
                if entry is None:
                    return
                dialog = opened_dialogs.get(mod_id)
                if dialog is None:
                    dialog = self.services._render_mod_info_dialog(
                        ui=self.page.ui,
                        entry=entry,
                        model=self.page.model,
                        user=self.page.user,
                    )
                    opened_dialogs[mod_id] = dialog
                dialog.open()

            async def handle_virtual_mod_action(
                event: ModWebEventArgumentsContainer,
            ) -> None:
                raw_args: object = getattr(event, "args", None)
                if not isinstance(raw_args, Mapping):
                    return
                payload: Mapping[str, object] = cast(Mapping[str, object], raw_args)
                action_value: object = payload.get("action")
                if action_value not in ("details", "download"):
                    return
                action: _VirtualModAction = action_value
                mod_id: str = str(payload.get("id", "")).strip()
                if action == "details":
                    open_virtual_mod(mod_id)
                    return
                entry: NodeModEntry | None = mod_by_id.get(mod_id)
                if entry is None:
                    return
                if not entry.supports_action(ModAction.DOWNLOAD):
                    return
                download_url: str | None = self.services._mod_download_url(
                    model=self.page.model, entry=entry
                )
                if download_url is None:
                    return
                await self.services._start_download(
                    ui=self.page.ui,
                    user=self.page.user,
                    model=self.page.model,
                    url=download_url,
                    message=self.services._download_feedback_message(
                        kind=ModDownloadKind.SINGLE,
                        app_friendly=self.page.model.app_friendly,
                        mod_friendly=entry.friendly,
                    ),
                    filenames=(entry.name,),
                )

            self.virtual_mod_table = (
                self.page.ui.table(
                    rows=cast(list[dict[object, object]], cast(object, rows)),
                    columns=columns,
                    row_key="id",
                    selection="multiple" if self.mod_selection_mode else None,
                    pagination=0,
                    on_select=sync_virtual_selection,
                )
                .props(
                    "flat dark hide-header hide-bottom virtual-scroll virtual-scroll-item-size=76 "
                    ':rows-per-page-options="[0]"'
                )
                .classes("mod-virtual-list mod-virtual-mod-table w-full")
            )
            self.virtual_mod_rows = rows
            if self.mod_selection_mode:
                initially_selected_rows = [
                    row for row in rows if str(row["id"]) in self.selected_mod_ids
                ]
                self.virtual_mod_table.selected = cast(
                    list[dict[object, object]],
                    cast(object, initially_selected_rows),
                )
            self.virtual_mod_table.add_slot(
                "body",
                """
                <q-tr :props="props" class="mod-virtual-row">
                  <q-td :colspan="props.cols.length + 1" class="mod-virtual-row-cell">
                    <div :class="['mod-row', 'mod-row-clickable', props.row.state_class]"
                         :data-mod-id="props.row.id">
                      <q-checkbox v-if="props.row.selection_mode && props.row.selectable"
                                  v-model="props.selected" dense @click.stop
                                  class="mod-row-selection-checkbox" />
                      <div class="mod-row-main">
                        <div class="mod-row-title">{{ props.row.friendly }}</div>
                        <div class="mod-row-file">{{ props.row.file }}</div>
                      </div>
                      <div class="mod-row-meta">
                        <span v-if="props.row.client_requirement_label" class="mod-pill size">
                          Client {{ props.row.client_requirement_label.toLowerCase() }}
                        </span>
                        <span v-if="props.row.show_source" class="mod-pill">{{ props.row.source }}</span>
                        <span class="mod-pill size">{{ props.row.size }}</span>
                        <span v-if="props.row.update_available" class="mod-pill size update">Update</span>
                        <span v-if="props.row.show_placement" class="mod-pill">
                          {{ props.row.placement }}
                        </span>
                        <span v-if="props.row.show_policy" class="mod-pill">
                          {{ props.row.policy }}
                        </span>
                        <span v-if="props.row.show_download_block" class="mod-pill blocked">
                          {{ props.row.download_block_label }}
                        </span>
                      </div>
                      <q-btn v-if="props.row.downloadable" flat dense no-caps label="Download"
                             class="mod-row-download" data-mod-download />
                      <a v-else-if="props.row.source_page_url" :href="props.row.source_page_url"
                         target="_blank" rel="noopener noreferrer" @click.stop class="mod-row-download">
                        {{ props.row.source_page_label }}
                      </a>
                      <span v-else :class="['mod-row-download', {
                          'blocked': props.row.download_status_blocked
                        }]">{{ props.row.download_status }}</span>
                      <div class="mod-setting-badge-rail mod-mod-type-badge-rail">
                        <span :class="['mod-badge', props.row.type_tone,
                                       'mod-setting-badge', 'mod-mod-type-badge']">
                          {{ props.row.type }}
                        </span>
                      </div>
                    </div>
                  </q-td>
                </q-tr>
                """,
            )
            self.virtual_mod_table.on(
                "click",
                handle_virtual_mod_action,
                js_handler="""
                (event) => {
                  const target = event.target instanceof Element ? event.target : null;
                  const row = target?.closest('[data-mod-id]');
                  if (!row) return;
                  emit({
                    action: target.closest('[data-mod-download]') ? 'download' : 'details',
                    id: row.dataset.modId,
                  });
                }
                """,
            )
            self.services._restore_virtual_mod_scroll_position(
                ui=self.page.ui,
                node_name=self.page.model.node_name,
                app_name=self.page.model.app_name,
            )
            return

        with self.page.ui.column().classes("w-full mod-list"):

            def _create_mod_selection_handler(
                mod_id: str,
            ) -> Callable[[ModWebValueContainer], None]:
                def _handle_mod_selection_change(event: ModWebValueContainer) -> None:
                    self.set_selected(mod_id, bool(_value_as_object(event)))

                return _handle_mod_selection_change

            for entry in filtered_mods:
                checkbox: Checkbox | None = self.services._render_mod_download_row(
                    ui=self.page.ui,
                    entry=entry,
                    download_url=(
                        self.services._mod_download_url(
                            model=self.page.model, entry=entry
                        )
                        if self.page.capabilities.supports_raw_download
                        else None
                    ),
                    on_change=_create_mod_selection_handler(entry.id),
                    can_select=entry.id in self.selectable_id_set,
                    show_selection=self.mod_selection_mode,
                    app_friendly=self.page.model.app_friendly,
                    model=self.page.model,
                    user=self.page.user,
                    has_update=entry.id in self.available_update_mod_ids,
                )
                if checkbox is not None:
                    self.checkboxes[entry.id] = checkbox
                    checkbox.set_value(entry.id in self.selected_mod_ids)

    def _submit_mod_search(self, search_input: ModWebValueContainer) -> None:
        self.current_search_query = _value_as_text(search_input)
        self.services._replace_browser_search_query(
            ui=self.page.ui, search_query=self.current_search_query
        )
        self._mod_download_rows.refresh(self.current_search_query)

    def _sort_mod_rows(self, event: ModWebValueContainer) -> None:
        self.current_sort_order = ModWebModSortOrder(_value_as_text(event))
        self.services._replace_browser_mod_sort_order(
            ui=self.page.ui, order=self.current_sort_order
        )
        self._mod_download_rows.refresh(self.current_search_query)

    def open_modlist(self) -> None:
        self.modlist_dialog.open()

    def open_delete_dialog(self) -> None:
        self.delete_dialog.open()

    def render_modlist_dialog(self) -> None:
        with self.modlist_dialog:
            with self.page.ui.card().classes(
                "mod-card mod-dialog-card mod-modlist-dialog-card"
            ):
                with self.page.ui.column().classes("mod-modlist-body w-full"):
                    with self.page.ui.column().classes("gap-1 w-full"):
                        self.page.ui.label("Modlist").classes(
                            "text-xl font-black mod-title-small"
                        )
                        self.page.ui.label(
                            "Format and copy the current indexed mod list."
                        ).classes("mod-subtitle text-sm")
                    modlist_format_select = (
                        self.page.ui.select(
                            {
                                output_format.value: output_format.label
                                for output_format in ModWebModlistFormat
                            },
                            value=ModWebModlistFormat.PLAINTEXT.value,
                            label="Format",
                        )
                        .props(
                            "filled square dense hide-bottom-space color=accent options-dark"
                        )
                        .classes("mod-config-select mod-modlist-format w-full")
                    )
                    with self.page.ui.row().classes(
                        "mod-modlist-options w-full flex-wrap"
                    ):
                        modlist_include_version = (
                            self.page.ui.checkbox("Version", value=True)
                            .props("dense color=accent keep-color")
                            .classes("mod-client-pack-checkbox mod-modlist-toggle")
                        )
                        modlist_include_filename = (
                            self.page.ui.checkbox("Filename", value=False)
                            .props("dense color=accent keep-color")
                            .classes("mod-client-pack-checkbox mod-modlist-toggle")
                        )
                    with self.page.ui.row().classes(
                        "mod-modlist-options w-full flex-wrap"
                    ):
                        modlist_include_disabled = (
                            self.page.ui.checkbox("Disabled", value=False)
                            .props("dense color=accent keep-color")
                            .classes("mod-client-pack-checkbox mod-modlist-toggle")
                        )
                        modlist_include_builtin = (
                            self.page.ui.checkbox("Built-in", value=False)
                            .props("dense color=accent keep-color")
                            .classes("mod-client-pack-checkbox mod-modlist-toggle")
                        )
                        modlist_include_client = (
                            self.page.ui.checkbox("Client", value=True)
                            .props("dense color=accent keep-color")
                            .classes("mod-client-pack-checkbox mod-modlist-toggle")
                        )

                    def current_modlist_text() -> str:
                        return self.services._render_modlist(
                            self.page.model.mods.mods,
                            instance_name=self.page.model.app_friendly,
                            pack_version=self.services._supported_client_pack_version(
                                self.page.model
                            ),
                            output_format=ModWebModlistFormat(
                                _value_as_text(modlist_format_select)
                            ),
                            include_version=bool(
                                _value_as_object(modlist_include_version)
                            ),
                            include_filename=bool(
                                _value_as_object(modlist_include_filename)
                            ),
                            include_pack_version=self.services._supports_client_pack(
                                self.page.model
                            ),
                            include_disabled=bool(
                                _value_as_object(modlist_include_disabled)
                            ),
                            include_builtin=bool(
                                _value_as_object(modlist_include_builtin)
                            ),
                            include_client=bool(
                                _value_as_object(modlist_include_client)
                            ),
                        )

                    def copy_modlist() -> None:
                        if copy_text_to_clipboard(
                            ui=self.page.ui,
                            text=current_modlist_text(),
                            empty_message="There are no mods to copy.",
                        ):
                            self.page.ui.notify(
                                "Copied modlist to the clipboard.", type="positive"
                            )

                    with self.page.ui.column().classes(
                        "mod-modlist-preview-section w-full"
                    ):
                        self.page.ui.label("Preview").classes("mod-stat-label")
                        with self.page.ui.element("div").classes(
                            "mod-modlist-preview-frame"
                        ):

                            @self.page.ui.refreshable
                            def render_modlist_preview() -> None:
                                self.page.ui.label(
                                    current_modlist_text()
                                    or "No mods are currently indexed."
                                ).classes("mod-modlist-preview w-full")

                            render_modlist_preview()

                    def refresh_modlist_preview(
                        _event: ModWebEventArgumentsContainer,
                    ) -> None:
                        render_modlist_preview.refresh()

                    modlist_format_select.on(
                        "update:model-value", refresh_modlist_preview
                    )
                    modlist_include_version.on(
                        "update:model-value", refresh_modlist_preview
                    )
                    modlist_include_filename.on(
                        "update:model-value", refresh_modlist_preview
                    )
                    modlist_include_disabled.on(
                        "update:model-value", refresh_modlist_preview
                    )
                    modlist_include_builtin.on(
                        "update:model-value", refresh_modlist_preview
                    )
                    modlist_include_client.on(
                        "update:model-value", refresh_modlist_preview
                    )
                    with self.page.ui.row().classes("w-full justify-end gap-2"):
                        self.page.ui.button("Copy", on_click=copy_modlist).classes(
                            "mod-list-button"
                        )
                        self.page.ui.button(
                            "Close", on_click=self.modlist_dialog.close
                        ).classes("mod-list-button secondary")

    def render_delete_dialog(self) -> None:
        with self.delete_dialog:
            with self.page.ui.card().classes("mod-card mod-dialog-card"):
                with self.page.ui.column().classes("w-full gap-4 p-5"):
                    with self.page.ui.column().classes("gap-0"):
                        self.page.ui.label("Delete Mods").classes(
                            "text-xl font-black mod-title-small"
                        )
                        self.page.ui.label(
                            f"Remove the selected mods from {self.page.model.app_friendly}? This cannot be undone."
                        ).classes("mod-subtitle text-sm")
                    self.page.ui.label(
                        "Built-in mods are excluded automatically."
                    ).classes("mod-subtitle text-sm")
                    with self.page.ui.row().classes("w-full justify-end gap-2"):
                        self.page.ui.button(
                            "Cancel", on_click=self.delete_dialog.close
                        ).classes("mod-list-button secondary")
                        self.delete_selected_button = self.page.ui.button(
                            "Delete",
                            on_click=self.delete_selected,
                        ).classes("mod-list-button danger")

    def render(self) -> None:
        self.uploads.render_dialogs()
        self.render_modlist_dialog()
        self.render_delete_dialog()
        with self.page.ui.card().classes(
            f"{self.services._flat_tab_card_classes()} mod-mod-list-card"
        ) as rendered_metadata_container:
            self.services._register_element_cleanup(
                element=rendered_metadata_container, cleanup=self.close
            )
            self.metadata.attach(rendered_metadata_container)
            with self.page.ui.column().classes(
                self.services._tab_section_body_classes()
            ):
                mods_description: str | None = self.services._mods_card_description(
                    self.page.model.mods.summary
                )
                if mods_description is not None:
                    self.services._render_flat_tab_header(
                        ui=self.page.ui,
                        title="Mods",
                        description=mods_description,
                    )
                if any(
                    status.source is ModSourceKind.SCS_SERVER_PACKAGES
                    for status in self.page.model.mods.source_statuses
                ):
                    self.page.ui.label(
                        "Mods from the server package export. To change this list, export your updated "
                        "game setup via the `export_server_packages` command in the console `~`. The files "
                        "will be dumped into your ETS2 Documents (homedir) folder. "
                        "Upload both `server_packages.sii` and `server_packages.dat` in the Saves tab."
                    ).classes("mod-subtitle text-sm")
                for source_status in self.page.model.mods.source_statuses:
                    if (
                        source_status.source is ModSourceKind.STEAM_WORKSHOP
                        and source_status.gmod_workshop_state is not None
                    ):
                        self.services._render_gmod_workshop_source_panel(
                            ui=self.page.ui,
                            model=self.page.model,
                            user=self.page.user,
                            source_status=source_status,
                        )
                for source_status in self.page.model.mods.source_statuses:
                    if (
                        source_status.healthy
                        or source_status.warning is None
                        or (
                            source_status.source is ModSourceKind.STEAM_WORKSHOP
                            and source_status.gmod_workshop_state is not None
                        )
                    ):
                        continue
                    with self.page.ui.card().classes("mod-setting-card locked w-full"):
                        warning = source_status.warning
                        label_prefix = f"{source_status.label}: "
                        display_warning = (
                            warning
                            if warning.casefold().startswith(
                                source_status.label.casefold()
                            )
                            else f"{label_prefix}{warning}"
                        )
                        self.page.ui.label(display_warning).classes(
                            "mod-subtitle text-sm"
                        )
                upload_picker_action: Callable[[], None] | None = None
                if self.uploads.can_upload_mod:
                    upload_picker_action = self.uploads.open_upload_picker

                toolbar_bindings: _ModWebModToolbarBindings = self.services._render_mod_toolbar(
                    ui=self.page.ui,
                    model=self.page.model,
                    user=self.page.user,
                    selection_mode=self.mod_selection_mode,
                    select_all=self.select_all,
                    clear_selection=self.clear_selection,
                    start_selection=self.start_mod_selection
                    if self.page.capabilities.supports_raw_download
                    else None,
                    cancel_selection=self.exit_mod_selection,
                    download_selected=self.download_selected
                    if self.page.capabilities.supports_raw_download
                    else None,
                    open_client_pack=self.client_pack.open_client_pack_dialog
                    if self.client_pack.supports_client_pack
                    else None,
                    open_modlist=self.open_modlist,
                    open_client_pack_config=(
                        self.client_pack.open_client_pack_configuration
                        if self.client_pack.supports_client_pack
                        and self.services._user_has_level(
                            self.page.user, Power_Level.admin
                        )
                        else None
                    ),
                    find_metadata=(
                        (
                            lambda: self.metadata.start_metadata_operation(
                                kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
                                start=self.metadata.start_bulk_mod_metadata_discovery,
                                on_succeeded=self.metadata.show_bulk_mod_metadata_discovery,
                            )
                        )
                        if self.page.is_minecraft_app
                        and self.services._user_has_level(
                            self.page.user,
                            required_mod_mutation_level(
                                NodeModMutationAction.UPDATE_PROPERTIES
                            ),
                        )
                        else None
                    ),
                    check_all_updates=(
                        self.check_all_mod_updates
                        if self.page.model.app_scope == config.AppScopes.factorio.value
                        and bool(self.update_check_entries)
                        and self.services._user_has_level(
                            self.page.user, Power_Level.user
                        )
                        else None
                    ),
                    cancel_metadata=self.metadata.cancel_metadata_operation,
                    delete_selected=self.open_delete_dialog,
                    upload_mod=upload_picker_action,
                    add_mod_link=self.uploads.open_mod_link_dialog
                    if self.uploads.can_install_factorio_mod_link
                    else None,
                    show_search=self.show_search,
                    search_query=self.current_search_query,
                    on_search=self._submit_mod_search if self.show_search else None,
                    show_sort=self.show_sort,
                    sort_order=self.current_sort_order,
                    on_sort=self._sort_mod_rows if self.show_sort else None,
                )
                self.normal_action_buttons = toolbar_bindings.normal_action_buttons
                self.select_all_button = toolbar_bindings.select_all_button
                self.clear_selection_button = toolbar_bindings.clear_selection_button
                self.selection_button = toolbar_bindings.selection_button
                self.download_button = toolbar_bindings.download_button
                self.selection_delete_button = toolbar_bindings.selection_delete_button
                self.delete_control = toolbar_bindings.delete_control
                self.result_count_label = toolbar_bindings.result_count_label
                self.metadata.metadata_status_button = (
                    toolbar_bindings.metadata_status_button
                )
                self.update_count()
                self.metadata.schedule_metadata_operation_resume()

                self.uploads.render_dropzone(
                    lambda: self._mod_download_rows(self.current_search_query)
                )
