from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

from nicegui.elements.button import Button
from nicegui.elements.column import Column
from nicegui.elements.input import Input
from nicegui.elements.textarea import Textarea

from _security import Power_Level
from apps._config import (
    ClientPackConfig,
    ClientPackPolicy,
    ModDownloadBlockReason,
    ModMetadataOverrides,
    ModPageLink,
    ModType,
    known_mod_page_provider_for_url,
    mod_pages_in_display_order,
    normalise_mod_page_url,
)
from apps._mod_catalog import ModAction
from node_api.mod import (
    NodeModEntry,
    NodeModMutationAction,
    NodeModMutationResult,
    required_mod_mutation_level,
)

from .constants import log
from .mod_page_context import ModPageContext
from .mod_page_services import ModInfoServices
from .nicegui_protocols import _value_as_object, _value_as_text


@dataclass(slots=True)
class _ModPageEditorRow:
    container: Column
    name_input: Input
    url_input: Input
    automatic_name: str | None = None


class ModInfoDialog:
    """Own one mod's detail controls and mutation callbacks."""

    def __init__(
        self, *, page: ModPageContext, entry: NodeModEntry, services: ModInfoServices
    ) -> None:
        self.page = page
        self.entry = entry
        self.services = services
        version_text: str = self.entry.version or "Unknown"
        download_text = self.services._mod_download_summary(self.entry)
        client_pack_text = self.services._mod_client_pack_summary(self.entry)
        available_actions = self.services._available_mod_actions(
            user=self.page.user, entry=self.entry
        )
        can_update_client_required = self.services._user_can_mutate_mod(
            user=self.page.user,
            entry=self.entry,
            action=NodeModMutationAction.UPDATE_CLIENT_REQUIRED,
        )
        can_edit_properties: bool = (
            self.services._supports_legacy_local_action(
                self.entry, ModAction.UPDATE_PROPERTIES
            )
            and not self.services._is_builtin_mod(self.entry)
            and self.services._user_has_level(
                self.page.user,
                required_mod_mutation_level(NodeModMutationAction.UPDATE_PROPERTIES),
            )
        )
        can_edit_notes: bool = self.services._supports_legacy_local_action(
            self.entry,
            ModAction.UPDATE_NOTES,
        ) and self.services._user_has_level(self.page.user, Power_Level.admin)
        self.supports_client_pack: bool = page.capabilities.supports_client_pack
        self.save_properties_button: Button | None = None
        self.save_notes_button: Button | None = None
        self.notes_input: Textarea | None = None
        self.mod_page_rows: list[_ModPageEditorRow] = []
        self.mod_pages_container: Column | None = None
        self.delete_confirm_button: Button | None = None
        delete_description = (
            f"{self.entry.friendly} will be removed from Workshop client content."
            if self.services._is_gmod_workshop_client_content_delete(
                entry=self.entry,
                action=NodeModMutationAction.DELETE,
            )
            else f"{self.entry.friendly} will be removed from the server."
        )
        with self.page.ui.dialog() as self.delete_confirm_dialog:
            with self.page.ui.card().classes("mod-card mod-dialog-card"):
                with self.page.ui.column().classes("w-full gap-4 p-5"):
                    self.page.ui.label("Delete mod?").classes(
                        "text-xl font-black mod-title-small"
                    )
                    self.page.ui.label(delete_description).classes(
                        "mod-subtitle text-sm"
                    )
                    with self.page.ui.row().classes("w-full justify-end gap-2"):
                        self.page.ui.button(
                            "Cancel", on_click=self.delete_confirm_dialog.close
                        ).classes("mod-list-button secondary")
                        self.delete_confirm_button = self.page.ui.button(
                            "Delete",
                            on_click=self.confirm_delete,
                        ).classes("mod-list-button danger")
        with self.page.ui.dialog() as self.dialog:
            with self.page.ui.card().classes(
                "mod-card mod-dialog-card mod-app-details-dialog-card mod-mod-details-dialog-card"
            ):
                with self.page.ui.column().classes("w-full mod-mod-details-shell"):
                    with self.page.ui.column().classes(
                        "w-full gap-0 mod-mod-details-header"
                    ):
                        self.page.ui.label(self.entry.friendly).classes(
                            "text-xl font-black mod-title-small"
                        )
                        self.page.ui.label(self.entry.name).classes(
                            "mod-subtitle text-sm break-all"
                        )
                        self.page.ui.label(self.entry.source.label).classes(
                            "mod-pill self-start"
                        )
                    with self.page.ui.grid(columns=2).classes(
                        "mod-detail-grid mod-mod-details-summary"
                    ):
                        self.services._render_mod_detail_item(
                            ui=self.page.ui,
                            label="Source",
                            value=self.entry.source.label,
                        )
                        self.services._render_mod_detail_item(
                            ui=self.page.ui,
                            label="Placement",
                            value=self.entry.placement.label,
                        )
                        self.services._render_mod_detail_item(
                            ui=self.page.ui,
                            label="Type",
                            value=self.entry.mod_type.label,
                        )
                        self.services._render_mod_detail_item(
                            ui=self.page.ui, label="Version", value=version_text
                        )
                        self.services._render_mod_detail_item(
                            ui=self.page.ui, label="Size", value=self.entry.size_text
                        )
                        self.services._render_mod_detail_item(
                            ui=self.page.ui, label="Origin", value=self.entry.origin
                        )
                        self.services._render_mod_detail_item(
                            ui=self.page.ui, label="Added", value=self.entry.added
                        )
                        self.services._render_mod_detail_item(
                            ui=self.page.ui, label="File download", value=download_text
                        )
                        client_requirement = self.services._mod_client_requirement(
                            self.entry
                        )
                        if client_requirement is not None or can_update_client_required:
                            self.services._render_mod_detail_item(
                                ui=self.page.ui,
                                label="Client content",
                                value=client_requirement or "Optional",
                            )
                        if self.supports_client_pack:
                            self.services._render_mod_detail_item(
                                ui=self.page.ui,
                                label="Client pack",
                                value=client_pack_text,
                            )
                    if self.entry.mod_pages:
                        with self.page.ui.column().classes(
                            "mod-detail-item mod-mod-page-links mod-mod-details-links gap-1"
                        ):
                            self.page.ui.label("Mod pages").classes("mod-stat-label")
                            with self.page.ui.row().classes("w-full gap-3 flex-wrap"):
                                for mod_page in mod_pages_in_display_order(
                                    self.entry.mod_pages
                                ):
                                    self.page.ui.link(
                                        mod_page.name,
                                        mod_page.url,
                                        new_tab=True,
                                    ).props('rel="noopener noreferrer"').classes(
                                        "mod-mod-page-link"
                                    )
                    if self.entry.description is not None:
                        with self.page.ui.column().classes(
                            "mod-detail-item gap-1 mod-mod-details-description"
                        ):
                            self.page.ui.label("Description").classes("mod-stat-label")
                            self.page.ui.label(self.entry.description).classes(
                                "mod-stat-value break-words"
                            )
                    if can_update_client_required:
                        with self.page.ui.column().classes(
                            "mod-detail-item gap-2 mod-mod-details-client-content"
                        ):
                            self.page.ui.label("Client content").classes(
                                "mod-stat-label"
                            )
                            self.page.ui.label(
                                (
                                    "Players must download this Workshop item before joining."
                                    if self.entry.client_required
                                    else "Players do not need to download this Workshop item before joining."
                                )
                            ).classes("mod-subtitle text-xs")
                            self.page.ui.button(
                                self.services._mod_action_label(
                                    NodeModMutationAction.UPDATE_CLIENT_REQUIRED,
                                    self.entry,
                                ),
                                on_click=self._create_mod_action_handler(
                                    NodeModMutationAction.UPDATE_CLIENT_REQUIRED
                                ),
                            ).classes(
                                self.services._mod_action_button_classes(
                                    NodeModMutationAction.UPDATE_CLIENT_REQUIRED,
                                    self.entry,
                                )
                            )
                    notes = self.entry.notes
                    if can_edit_notes or notes is not None:
                        with self.page.ui.column().classes(
                            "mod-detail-item gap-1 mod-mod-details-notes"
                        ):
                            self.page.ui.label("Notes").classes("mod-stat-label")
                            if can_edit_notes:
                                self.notes_input = (
                                    self.page.ui.textarea(
                                        value=notes or "",
                                        placeholder="Add notes for this mod",
                                    )
                                    .props(
                                        "filled square dense clearable hide-bottom-space color=accent"
                                    )
                                    .classes("w-full mod-app-details-field")
                                )
                                with self.page.ui.row().classes("w-full justify-end"):
                                    self.save_notes_button = self.page.ui.button(
                                        "Save Notes", on_click=self.save_notes
                                    ).classes("mod-list-button")
                            else:
                                self.page.ui.label(notes or "").classes(
                                    "mod-stat-value break-words whitespace-pre-wrap"
                                )
                    if can_edit_properties:
                        with self.page.ui.column().classes(
                            "mod-detail-item gap-2 mod-mod-details-classification-section"
                        ):
                            self.page.ui.label("Classification").classes(
                                "mod-stat-label"
                            )
                            with self.page.ui.row().classes(
                                "w-full gap-2 flex-wrap mod-mod-details-classification"
                            ):
                                self.mod_type_select = (
                                    self.page.ui.select(
                                        {
                                            mod_type.value: mod_type.label
                                            for mod_type in ModType
                                            if not mod_type.classification_locked
                                            or mod_type is self.entry.mod_type
                                        },
                                        value=self.entry.mod_type.value,
                                        label="Type",
                                    )
                                    .props(
                                        "filled square dense hide-bottom-space color=accent options-dark"
                                    )
                                    .classes(
                                        "mod-app-details-field mod-mod-details-select"
                                    )
                                )
                                self.mod_type_select.set_enabled(
                                    not self.entry.mod_type.classification_locked
                                )
                                self.download_block_reason_select = (
                                    self.page.ui.select(
                                        {
                                            "": "None",
                                            **{
                                                reason.value: reason.label
                                                for reason in ModDownloadBlockReason
                                                if reason
                                                not in {
                                                    ModDownloadBlockReason.BUILTIN,
                                                    ModDownloadBlockReason.SERVER_ONLY,
                                                }
                                            },
                                        },
                                        value=self.entry.download_block_reason or "",
                                        label="Download block reason",
                                    )
                                    .props(
                                        "filled square dense hide-bottom-space color=accent options-dark"
                                    )
                                    .classes(
                                        "mod-app-details-field mod-mod-details-select"
                                    )
                                )
                        with self.page.ui.column().classes(
                            "w-full gap-3 mod-app-details-section mod-mod-details-editor"
                        ):
                            with self.page.ui.column().classes(
                                "w-full gap-2 mod-mod-details-subsection"
                            ):
                                self.page.ui.label("Mod pages").classes(
                                    "mod-stat-label"
                                )
                                self.page.ui.label(
                                    "Add links to this mod's project or information pages. "
                                    "Recognized providers are named automatically."
                                ).classes("mod-subtitle text-xs")
                                with self.page.ui.column().classes(
                                    "w-full gap-2"
                                ) as self.mod_pages_container:
                                    pass
                                for mod_page in self.entry.mod_pages:
                                    self.add_mod_page_row(mod_page)
                                with self.page.ui.row().classes(
                                    "w-full gap-2 flex-wrap mod-mod-details-inline-actions"
                                ):
                                    self.page.ui.button(
                                        "Add mod page",
                                        on_click=lambda: self.add_mod_page_row(),
                                    ).classes("mod-list-button secondary")
                            if self.supports_client_pack:
                                with self.page.ui.column().classes(
                                    "w-full gap-2 mod-mod-details-subsection"
                                ):
                                    self.page.ui.label("Client pack").classes(
                                        "mod-stat-label"
                                    )
                                    self.page.ui.label(
                                        "Choose whether this mod is included in client packs and, when included, "
                                        "whether it is required, optional, or one of several alternatives."
                                    ).classes("mod-subtitle text-xs")
                                    self.client_pack_included_checkbox = (
                                        self.page.ui.checkbox(
                                            "Included in Client",
                                            value=self.entry.client_pack.included_in_client,
                                        )
                                        .props("dense color=accent keep-color")
                                        .classes("mod-client-pack-checkbox w-full")
                                    )
                                    self.client_pack_policy_select = (
                                        self.page.ui.select(
                                            {
                                                policy.value: policy.label
                                                for policy in ClientPackPolicy
                                            },
                                            value=self.entry.client_pack.policy.value,
                                            label="Policy",
                                        )
                                        .props(
                                            "filled square dense hide-bottom-space color=accent options-dark"
                                        )
                                        .classes(
                                            "mod-app-details-field mod-mod-details-select mod-client-pack-select"
                                        )
                                    )
                                    with self.page.ui.column().classes(
                                        "w-full gap-1"
                                    ) as optional_client_pack_controls:
                                        self.client_pack_default_selected_checkbox = (
                                            self.page.ui.checkbox(
                                                "Included by default",
                                                value=self.entry.client_pack.default_selected,
                                            )
                                            .props("dense color=accent keep-color")
                                            .classes("mod-client-pack-checkbox w-full")
                                        )
                                    with self.page.ui.column().classes(
                                        "w-full gap-2"
                                    ) as alternative_client_pack_controls:
                                        self.client_pack_choice_group_input = (
                                            self.page.ui.input(
                                                "Choice group",
                                                value=self.entry.client_pack.choice_group
                                                or "",
                                                placeholder="e.g. minimap",
                                            )
                                            .props(
                                                "filled square dense clearable hide-bottom-space color=accent"
                                            )
                                            .classes("mod-app-details-field")
                                        )
                                    previous_client_pack_policy = (
                                        self.entry.client_pack.policy
                                    )

                                    def refresh_client_pack_policy_controls(
                                        *,
                                        apply_transition_default: bool = False,
                                    ) -> None:
                                        nonlocal previous_client_pack_policy
                                        selected_policy = ClientPackPolicy(
                                            _value_as_text(
                                                self.client_pack_policy_select
                                            )
                                        )
                                        if apply_transition_default:
                                            self.client_pack_default_selected_checkbox.set_value(
                                                self.services._client_pack_default_selected_after_policy_change(
                                                    previous_policy=previous_client_pack_policy,
                                                    selected_policy=selected_policy,
                                                    current_value=bool(
                                                        _value_as_object(
                                                            self.client_pack_default_selected_checkbox
                                                        )
                                                    ),
                                                )
                                            )
                                        optional_client_pack_controls.set_visibility(
                                            selected_policy is ClientPackPolicy.OPTIONAL
                                        )
                                        alternative_client_pack_controls.set_visibility(
                                            selected_policy
                                            is ClientPackPolicy.ALTERNATIVE
                                        )
                                        previous_client_pack_policy = selected_policy

                                    self.client_pack_policy_select.on(
                                        "update:model-value",
                                        lambda _: refresh_client_pack_policy_controls(
                                            apply_transition_default=True
                                        ),
                                    )
                                    refresh_client_pack_policy_controls()
                            with self.page.ui.column().classes(
                                "w-full gap-2 mod-mod-details-metadata-panel"
                            ):
                                self.page.ui.label("Overrides").classes(
                                    "mod-stat-label"
                                )
                                self.page.ui.label(
                                    "Blank values continue using metadata detected from the mod file."
                                ).classes("mod-subtitle text-xs")
                                self.friendly_name_override_input = (
                                    self.page.ui.input(
                                        "Display name",
                                        value=self.entry.metadata_overrides.friendly_name
                                        or "",
                                        placeholder=self.entry.friendly,
                                    )
                                    .props(
                                        "filled square dense clearable hide-bottom-space color=accent maxlength=80"
                                    )
                                    .classes(
                                        "mod-app-details-field mod-mod-override-field"
                                    )
                                )
                                self.version_override_input = (
                                    self.page.ui.input(
                                        "Version",
                                        value=self.entry.metadata_overrides.version
                                        or "",
                                        placeholder=self.entry.version or "Unknown",
                                    )
                                    .props(
                                        "filled square dense clearable hide-bottom-space color=accent"
                                    )
                                    .classes(
                                        "mod-app-details-field mod-mod-override-field"
                                    )
                                )
                                self.origin_override_input = (
                                    self.page.ui.input(
                                        "Origin",
                                        value=self.entry.metadata_overrides.origin
                                        or "",
                                        placeholder=self.entry.origin,
                                    )
                                    .props(
                                        "filled square dense clearable hide-bottom-space color=accent"
                                    )
                                    .classes(
                                        "mod-app-details-field mod-mod-override-field"
                                    )
                                )
                                self.added_override_input = (
                                    self.page.ui.input(
                                        "Added",
                                        value=(
                                            ""
                                            if self.entry.metadata_overrides.added
                                            is None
                                            else self.entry.metadata_overrides.added.isoformat(
                                                timespec="minutes"
                                            )
                                        ),
                                        placeholder=self.entry.added,
                                    )
                                    .props(
                                        "filled square dense clearable hide-bottom-space color=accent "
                                        "type=datetime-local"
                                    )
                                    .classes(
                                        "mod-app-details-field mod-mod-override-field mod-mod-override-datetime"
                                    )
                                )
                    if available_actions:
                        with self.page.ui.column().classes(
                            "gap-2 mod-mod-details-danger-zone"
                        ):
                            self.page.ui.label("Privileged Actions").classes(
                                "mod-stat-label"
                            )
                            with self.page.ui.row().classes("w-full gap-2 flex-wrap"):
                                for action in available_actions:
                                    on_click = (
                                        self.delete_confirm_dialog.open
                                        if action is NodeModMutationAction.DELETE
                                        else self._create_mod_action_handler(action)
                                    )
                                    self.page.ui.button(
                                        self.services._mod_action_label(
                                            action, self.entry
                                        ),
                                        on_click=on_click,
                                    ).classes(
                                        self.services._mod_action_button_classes(
                                            action, self.entry
                                        )
                                    )
                    with self.page.ui.row().classes(
                        "w-full justify-end gap-2 mod-mod-details-footer"
                    ):
                        self.page.ui.button(
                            "Close", on_click=self.dialog.close
                        ).classes("mod-list-button secondary")
                        if can_edit_properties:
                            self.save_properties_button = self.page.ui.button(
                                "Save",
                                on_click=self.save_properties,
                            ).classes("mod-list-button")

    async def save_notes(self) -> None:
        if self.save_notes_button is None or self.notes_input is None:
            raise RuntimeError("Save Notes button was not rendered.")
        try:
            notes = str(self.notes_input.value or "").strip() or None
            result = await self.services._update_mod_notes(
                model=self.page.model,
                entry=self.entry,
                notes=notes,
                user=self.page.user,
            )
        except Exception as xcp:
            log.warning(
                "Mod notes update failed: node=%s app=%s mod=%s error=%s",
                self.page.model.node_name,
                self.page.model.app_name,
                self.entry.name,
                xcp,
            )
            self.page.ui.notify(f"Mod notes update failed: {xcp}", type="negative")
            return
        self.dialog.close()
        self.page.ui.notify(result.message, type="positive")
        self.services._guarded_reload(ui=self.page.ui)

    def remove_mod_page_row(self, editor_row: _ModPageEditorRow) -> None:
        self.mod_page_rows.remove(editor_row)
        editor_row.container.delete()

    def mod_page_url_validation(self, raw_url: str) -> str | None:
        if not raw_url.strip():
            return None
        try:
            normalise_mod_page_url(raw_url)
        except TypeError, ValueError:
            return "Enter an absolute HTTPS URL."
        return None

    def refresh_mod_page_row(
        self,
        editor_row: _ModPageEditorRow,
        *,
        raw_url: str | None = None,
    ) -> None:
        resolved_url = (
            _value_as_text(editor_row.url_input).strip()
            if raw_url is None
            else raw_url.strip()
        )
        validation_error = self.mod_page_url_validation(resolved_url)
        if validation_error is None:
            editor_row.url_input.props('label="URL"')
            editor_row.url_input.classes(remove="mod-page-url-invalid")
        else:
            editor_row.url_input.props(f'label="URL — {validation_error}"')
            editor_row.url_input.classes(add="mod-page-url-invalid")
        try:
            normalise_mod_page_url(resolved_url)
        except TypeError, ValueError:
            valid_url = False
        else:
            valid_url = True

        provider = known_mod_page_provider_for_url(resolved_url)
        if provider is not None:
            canonical_name = provider.value
            editor_row.name_input.set_value(canonical_name)
            editor_row.automatic_name = canonical_name
            editor_row.name_input.set_enabled(False)
            return

        current_name = _value_as_text(editor_row.name_input)
        if (
            editor_row.automatic_name is not None
            and current_name == editor_row.automatic_name
        ):
            editor_row.name_input.set_value("")
        editor_row.automatic_name = None
        editor_row.name_input.set_enabled(valid_url)

    def add_mod_page_row(self, page: ModPageLink | None = None) -> None:
        if self.mod_pages_container is None:
            raise RuntimeError("Mod page editor was not rendered.")
        with self.mod_pages_container:
            with self.page.ui.column().classes("w-full gap-2") as row_container:
                url_input = (
                    self.page.ui.input(
                        "URL",
                        value="" if page is None else page.url,
                        placeholder="https://…",
                    )
                    .props(
                        "filled square dense clearable hide-bottom-space color=accent"
                    )
                    .classes("w-full mod-app-details-field")
                )
                with self.page.ui.row().classes(
                    "w-full gap-2 items-end mod-page-editor-controls"
                ):
                    name_input = (
                        self.page.ui.input(
                            "Name",
                            value="" if page is None else page.name,
                            placeholder="Provider or page name",
                        )
                        .props(
                            "filled square dense clearable hide-bottom-space color=accent maxlength=80"
                        )
                        .classes("mod-app-details-field grow")
                    )
                    remove_button = self.page.ui.button("Remove").classes(
                        "mod-list-button secondary"
                    )
        editor_row = _ModPageEditorRow(
            container=row_container,
            name_input=name_input,
            url_input=url_input,
        )
        self.mod_page_rows.append(editor_row)
        remove_button.on_click(lambda: self.remove_mod_page_row(editor_row))
        url_input.on_value_change(
            lambda event: self.refresh_mod_page_row(
                editor_row,
                raw_url=str(event.value or ""),
            )
        )
        url_input.on("keydown.enter", lambda: self.refresh_mod_page_row(editor_row))
        self.refresh_mod_page_row(editor_row)

    def mod_pages_from_inputs(self) -> tuple[ModPageLink, ...]:
        pages: list[ModPageLink] = []
        for row_number, editor_row in enumerate(self.mod_page_rows, start=1):
            name = _value_as_text(editor_row.name_input).strip()
            url = _value_as_text(editor_row.url_input).strip()
            if not name and not url:
                continue
            if not name or not url:
                raise ValueError(
                    f"Mod page row {row_number} requires both a name and URL."
                )
            pages.append(ModPageLink(name=name, url=url))
        return tuple(pages)

    async def _save_properties(self) -> None:
        try:
            selected_mod_type = ModType(str(self.mod_type_select.value))
            selected_block_reason_text = str(
                self.download_block_reason_select.value or ""
            ).strip()
            selected_block_reason = (
                None
                if not selected_block_reason_text
                else ModDownloadBlockReason(selected_block_reason_text)
            )
            metadata_overrides = ModMetadataOverrides(
                friendly_name=str(self.friendly_name_override_input.value or ""),
                version=str(self.version_override_input.value or ""),
                origin=str(self.origin_override_input.value or ""),
                added=(
                    None
                    if not str(self.added_override_input.value or "").strip()
                    else datetime.fromisoformat(str(self.added_override_input.value))
                ),
            )
            client_pack = self.entry.client_pack
            if self.supports_client_pack:
                selected_client_pack_policy = ClientPackPolicy(
                    _value_as_text(self.client_pack_policy_select)
                )
                client_pack = ClientPackConfig(
                    included_in_client=bool(
                        _value_as_object(self.client_pack_included_checkbox)
                    ),
                    policy=selected_client_pack_policy,
                    choice_group=(
                        _value_as_text(self.client_pack_choice_group_input).strip()
                        if selected_client_pack_policy is ClientPackPolicy.ALTERNATIVE
                        else None
                    ),
                    default_choice=(
                        self.entry.client_pack.default_choice
                        if selected_client_pack_policy is ClientPackPolicy.ALTERNATIVE
                        else False
                    ),
                    default_selected=(
                        bool(
                            _value_as_object(self.client_pack_default_selected_checkbox)
                        )
                        if selected_client_pack_policy is ClientPackPolicy.OPTIONAL
                        else False
                    ),
                )
            result = await self.services._update_mod_properties(
                model=self.page.model,
                entry=self.entry,
                mod_type=selected_mod_type,
                download_block_reason=selected_block_reason,
                metadata_overrides=metadata_overrides,
                mod_pages=self.mod_pages_from_inputs(),
                client_pack=client_pack,
                user=self.page.user,
            )
        except Exception as xcp:
            log.warning(
                "Mod properties update failed: node=%s app=%s mod=%s error=%s",
                self.page.model.node_name,
                self.page.model.app_name,
                self.entry.name,
                xcp,
            )
            self.page.ui.notify(f"Mod properties update failed: {xcp}", type="negative")
            return
        self.dialog.close()
        self.page.ui.notify(result.message, type="positive")
        self.services._guarded_reload(ui=self.page.ui)

    async def save_properties(self) -> None:
        if self.save_properties_button is None:
            raise RuntimeError("Save button was not rendered.")
        await self.services._run_with_loading_button(
            button=self.save_properties_button,
            action=self._save_properties,
        )

    async def run_mod_action(self, action: NodeModMutationAction) -> None:
        try:
            result: NodeModMutationResult = await self.services._mutate_mod(
                model=self.page.model,
                entry=self.entry,
                action=action,
                user=self.page.user,
            )
        except Exception as xcp:
            log.warning(
                "Mod mutation failed: node=%s app=%s mod=%s action=%s error=%s",
                self.page.model.node_name,
                self.page.model.app_name,
                self.entry.name,
                action.value,
                xcp,
            )
            self.page.ui.notify(f"Mod action failed: {xcp}", type="negative")
            return
        self.dialog.close()
        self.page.ui.notify(result.message, type="positive")
        self.services._guarded_reload(ui=self.page.ui)

    async def _confirm_delete(self) -> None:
        await self.run_mod_action(NodeModMutationAction.DELETE)
        self.delete_confirm_dialog.close()

    async def confirm_delete(self) -> None:
        if self.delete_confirm_button is None:
            raise RuntimeError("Delete button was not rendered.")
        await self.services._run_with_loading_button(
            button=self.delete_confirm_button,
            action=self._confirm_delete,
        )

    def _create_mod_action_handler(
        self,
        action: NodeModMutationAction,
    ) -> Callable[[object | None], Awaitable[None]]:
        async def _handle_mod_action(_: object | None = None) -> None:
            await self.run_mod_action(action)

        return _handle_mod_action
