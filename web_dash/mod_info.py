from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, assert_never

from modmux.models import Provider
from nicegui.elements.button import Button
from nicegui.elements.column import Column
from nicegui.elements.dialog import Dialog
from nicegui.elements.input import Input
from nicegui.elements.label import Label
from nicegui.elements.select import Select
from nicegui.elements.textarea import Textarea

import config
from _security import Power_Level
from apps._config import (
    ClientPackConfig,
    ClientPackPolicy,
    CurseForgeFileReference,
    KnownModPageProvider,
    LauncherMetadataDiscovery,
    LauncherMetadataResolution,
    LauncherProviderUrls,
    ModDownloadBlockReason,
    ModMetadataOverrides,
    ModPageDiscovery,
    ModPageLink,
    ModPlacement,
    ModType,
    known_mod_page_provider_for_url,
    launcher_provider_label,
    mod_pages_in_display_order,
    normalise_mod_page_url,
)
from apps._launcher_metadata import has_curseforge_api_key, launcher_project_page_url
from apps._mod_catalog import ModAction, ModSourceKind
from apps.factorio.node_api import (
    NodeModPortalVersionEntry,
    NodeModPortalVersionList,
    NodeModUpdateCheckResult,
    NodeModUpdateDependencyAction,
    NodeModUpdateStatus,
)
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
    """Own one mod's detail controls, metadata review, and mutation callbacks."""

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
        self.launcher_metadata_providers = page.capabilities.launcher_metadata_providers
        self.launcher_url_inputs: dict[Provider, Input] = {}
        self.curseforge_project_id_input: Input | None = None
        self.curseforge_file_id_input: Input | None = None
        self.metadata_suggestion_label: Label | None = None
        self.detect_metadata_status_label: Label | None = None
        self.find_mod_pages_button: Button | None = None
        self.resolve_launcher_metadata_button: Button | None = None
        self.fetch_launcher_metadata_button: Button | None = None
        self.detect_metadata_button: Button | None = None
        self.metadata_detection_save_button: Button | None = None
        self.save_properties_button: Button | None = None
        self.save_notes_button: Button | None = None
        self.notes_input: Textarea | None = None
        self.check_update_button: Button | None = None
        self.check_update_version_input: Input | None = None
        self.check_update_version_select: Select | None = None
        self.check_update_versions_button: Button | None = None
        self.check_update_versions_status_label: Label | None = None
        self.check_update_status_label: Label | None = None
        self.mod_page_rows: list[_ModPageEditorRow] = []
        self.mod_pages_container: Column | None = None
        self.mod_page_resolution_dialog: Dialog
        self.mod_page_resolution_selects: dict[Provider, Select] = {}
        self.mod_page_resolution_single_urls: dict[Provider, str] = {}
        self.mod_page_resolution_pages: dict[str, ModPageLink] = {}
        self.mod_page_resolution_on_confirm: Callable[[], Awaitable[None]] | None = None
        self.launcher_resolution_dialog: Dialog
        self.launcher_resolution_selects: dict[Provider, Select] = {}
        self.launcher_resolution_single_urls: dict[Provider, str] = {}
        self.launcher_resolution_on_confirm: Callable[[], Awaitable[None]] | None = None
        self.metadata_detection_review_dialog: Dialog
        curseforge_metadata = self.entry.platforms.curseforge
        self.use_curseforge_reference_inputs = (
            Provider.CURSEFORGE in self.launcher_metadata_providers
            and (
                not has_curseforge_api_key()
                or (
                    curseforge_metadata is not None
                    and curseforge_metadata.page_url is None
                )
            )
        )
        launcher_metadata_description = (
            "Paste the exact provider file page, or enter the numeric CurseForge project and file IDs. "
            "Leave fields blank to bundle the local file."
            if self.use_curseforge_reference_inputs
            else "Paste the exact provider file page. Leave it blank to bundle the local file."
        )
        can_check_update: bool = (
            self.entry.source is ModSourceKind.LOCAL
            and self.page.model.app_scope == config.AppScopes.factorio.value
            and self.entry.placement is ModPlacement.SERVER_ENABLED
            and self.services._user_has_level(self.page.user, Power_Level.user)
        )
        cached_update_result = (
            self.services._cached_mod_update_result(
                model=self.page.model, entry=self.entry
            )
            if can_check_update
            else None
        )
        self.available_update_result: NodeModUpdateCheckResult | None = (
            self.services._actionable_mod_update_result(cached_update_result)
        )
        self.check_update_versions: NodeModPortalVersionList | None = None
        self._update_check_revision = 0
        self.active_metadata_panel: Literal["overrides", "launcher"] | None = None
        self.mod_page_resolution_dialog = self.page.ui.dialog()
        self.launcher_resolution_dialog = self.page.ui.dialog()
        self.metadata_detection_review_dialog = self.page.ui.dialog()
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
                    if can_check_update:
                        with self.page.ui.column().classes(
                            "mod-detail-item gap-2 mod-mod-details-update-check"
                        ):
                            self.page.ui.label("Updates").classes("mod-stat-label")
                            with self.page.ui.row().classes(
                                "w-full gap-2 items-center mod-mod-details-update-version-row"
                            ):

                                @self.page.ui.refreshable
                                def check_update_version_control() -> None:
                                    self.check_update_version_input = None
                                    self.check_update_version_select = None
                                    if self.check_update_versions is None:
                                        self.check_update_version_input = (
                                            self.page.ui.input(
                                                "Version",
                                                placeholder="Latest compatible",
                                            )
                                            .props(
                                                "filled square dense clearable stack-label "
                                                "hide-bottom-space color=accent"
                                            )
                                            .classes("grow mod-config-input")
                                        )
                                        self.check_update_version_input.on(
                                            "update:model-value",
                                            self.reset_update_check_state,
                                        )
                                        self.check_update_version_input.on(
                                            "keydown.enter", self.check_update
                                        )
                                        return
                                    loaded_versions = self.check_update_versions
                                    version_options = {
                                        "": "Latest compatible",
                                        **{
                                            version.version: self.mod_portal_version_option_label(
                                                version
                                            )
                                            for version in loaded_versions.versions
                                        },
                                    }
                                    self.check_update_version_select = (
                                        self.page.ui.select(
                                            version_options, value="", label="Version"
                                        )
                                        .props(
                                            "filled square dense stack-label hide-bottom-space "
                                            "color=accent options-dark"
                                        )
                                        .classes("grow mod-config-input")
                                    )
                                    self.check_update_version_select.on(
                                        "update:model-value",
                                        self.reset_update_check_state,
                                    )

                                self.check_update_version_control = (
                                    check_update_version_control
                                )

                                self.check_update_version_control()
                                self.check_update_versions_button = self.page.ui.button(
                                    "Load Versions",
                                    on_click=self.load_update_versions,
                                ).classes("mod-list-button secondary shrink-0")
                            with self.page.ui.row().classes(
                                "w-full gap-2 items-center flex-wrap"
                            ):
                                self.check_update_versions_status_label = (
                                    self.page.ui.label("").classes(
                                        "mod-subtitle text-xs grow"
                                    )
                                )
                            with self.page.ui.row().classes(
                                "w-full gap-2 items-center flex-wrap"
                            ):
                                self.check_update_button = self.page.ui.button(
                                    (
                                        self.update_check_button_text(
                                            cached_update_result
                                        )
                                        if self.available_update_result is not None
                                        and cached_update_result is not None
                                        else "Check Update"
                                    ),
                                    on_click=self.check_update,
                                ).classes("mod-list-button secondary")
                                self.check_update_status_label = self.page.ui.label(
                                    self.update_check_status_text(cached_update_result)
                                    if cached_update_result is not None
                                    else "Not checked"
                                ).classes("mod-subtitle text-sm grow")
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
                            self.page.ui.label("Metadata").classes(
                                "mod-stat-label mod-mod-details-metadata-label"
                            )
                            with self.page.ui.row().classes(
                                "w-full gap-2 items-center flex-wrap"
                            ) as metadata_detection_controls:
                                self.detect_metadata_button = self.page.ui.button(
                                    "Detect Metadata",
                                    on_click=lambda: self.detect_metadata(),
                                ).classes(
                                    "mod-list-button mod-mod-details-discovery-button"
                                )
                                self.add_provider_context_menu(
                                    button=self.detect_metadata_button,
                                    action=self.detect_metadata,
                                )
                                self.detect_metadata_status_label = self.page.ui.label(
                                    "Detect project pages, launcher files, and a classification suggestion in one workflow."
                                ).classes("mod-subtitle text-xs grow")
                            metadata_detection_controls.set_visibility(
                                bool(self.launcher_metadata_providers)
                            )
                            with self.page.ui.row().classes(
                                "w-full gap-2 mod-details-tab-row mod-mod-details-metadata-tabs"
                            ):
                                self.overrides_button = self.page.ui.button(
                                    "Overrides",
                                    on_click=lambda: self.toggle_metadata_panel(
                                        "overrides"
                                    ),
                                ).classes(
                                    "mod-list-button secondary mod-details-tab-button"
                                )
                                self.launcher_metadata_button = self.page.ui.button(
                                    "Launcher Metadata",
                                    on_click=lambda: self.toggle_metadata_panel(
                                        "launcher"
                                    ),
                                ).classes(
                                    "mod-list-button secondary mod-details-tab-button"
                                )
                                self.launcher_metadata_button.set_visibility(
                                    bool(self.launcher_metadata_providers)
                                )
                            with self.page.ui.column().classes(
                                "w-full gap-2 mod-mod-details-metadata-panel"
                            ) as self.overrides_section:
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
                            self.overrides_section.set_visibility(False)
                            with self.page.ui.column().classes(
                                "w-full gap-2 mod-mod-details-metadata-panel"
                            ) as self.launcher_metadata_section:
                                self.page.ui.label("Launcher Metadata").classes(
                                    "mod-stat-label"
                                )
                                self.page.ui.label(
                                    launcher_metadata_description
                                ).classes("mod-subtitle text-xs")
                                with self.page.ui.row().classes(
                                    "w-full gap-2 flex-wrap"
                                ):
                                    self.find_mod_pages_button = self.page.ui.button(
                                        "Find Mod Pages",
                                        on_click=lambda: (
                                            self.find_mod_pages_from_local_data()
                                        ),
                                    ).classes("mod-list-button secondary")
                                    self.add_provider_context_menu(
                                        button=self.find_mod_pages_button,
                                        action=self.find_mod_pages_from_local_data,
                                    )
                                    self.resolve_launcher_metadata_button = self.page.ui.button(
                                        "Resolve from Mod Pages",
                                        on_click=lambda: (
                                            self.resolve_launcher_metadata_from_mod_pages()
                                        ),
                                    ).classes("mod-list-button")
                                    self.add_provider_context_menu(
                                        button=self.resolve_launcher_metadata_button,
                                        action=self.resolve_launcher_metadata_from_mod_pages,
                                    )
                                    self.fetch_launcher_metadata_button = (
                                        self.page.ui.button(
                                            "Fetch Metadata",
                                            on_click=lambda: (
                                                self.fetch_launcher_metadata()
                                            ),
                                        ).classes("mod-list-button secondary")
                                    )
                                    self.add_provider_context_menu(
                                        button=self.fetch_launcher_metadata_button,
                                        action=self.fetch_launcher_metadata,
                                    )
                                with self.page.ui.column().classes("w-full gap-2"):
                                    for provider in self.launcher_metadata_providers:
                                        if (
                                            provider is Provider.CURSEFORGE
                                            and self.use_curseforge_reference_inputs
                                        ):
                                            self.curseforge_project_id_input = (
                                                self.page.ui.input(
                                                    "CurseForge project ID",
                                                    value=(
                                                        ""
                                                        if curseforge_metadata is None
                                                        else str(
                                                            curseforge_metadata.project_id
                                                        )
                                                    ),
                                                )
                                                .props(
                                                    "filled square dense clearable hide-bottom-space color=accent "
                                                    "type=number min=1 step=1"
                                                )
                                                .classes(
                                                    "w-full mod-app-details-field mod-mod-launcher-field"
                                                )
                                            )
                                            self.curseforge_file_id_input = (
                                                self.page.ui.input(
                                                    "CurseForge file ID",
                                                    value=(
                                                        ""
                                                        if curseforge_metadata is None
                                                        else str(
                                                            curseforge_metadata.file_id
                                                        )
                                                    ),
                                                )
                                                .props(
                                                    "filled square dense clearable hide-bottom-space color=accent "
                                                    "type=number min=1 step=1"
                                                )
                                                .classes(
                                                    "w-full mod-app-details-field mod-mod-launcher-field"
                                                )
                                            )
                                            continue
                                        self.launcher_url_inputs[provider] = (
                                            self.page.ui.input(
                                                f"{launcher_provider_label(provider)} file page",
                                                value=self.entry.platforms.page_url_for(
                                                    provider
                                                )
                                                or "",
                                                placeholder="https://…",
                                            )
                                            .props(
                                                "filled square dense clearable hide-bottom-space color=accent"
                                            )
                                            .classes(
                                                "w-full mod-app-details-field mod-mod-launcher-field"
                                            )
                                        )
                                        self.launcher_url_inputs[
                                            provider
                                        ].on_value_change(
                                            lambda _: (
                                                self.ensure_launcher_mod_page_rows(
                                                    self.launcher_urls_from_inputs()
                                                )
                                            )
                                        )
                                self.ensure_launcher_mod_page_rows(
                                    self.launcher_urls_from_inputs()
                                )
                                self.metadata_suggestion_label = self.page.ui.label(
                                    "Suggested type: fetch metadata to check provider support."
                                ).classes("mod-subtitle text-xs")
                                self.page.ui.label(
                                    "Resolve from Mod Pages searches saved and currently edited project links "
                                    "for providers whose file page is blank."
                                ).classes("mod-subtitle text-xs")
                            self.launcher_metadata_section.set_visibility(False)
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

    def toggle_metadata_panel(self, panel: Literal["overrides", "launcher"]) -> None:
        self.active_metadata_panel = (
            None if self.active_metadata_panel == panel else panel
        )
        self.overrides_section.set_visibility(self.active_metadata_panel == "overrides")
        self.launcher_metadata_section.set_visibility(
            self.active_metadata_panel == "launcher"
        )
        if self.active_metadata_panel == "overrides":
            self.overrides_button.classes(add="mod-details-tab-active")
        else:
            self.overrides_button.classes(remove="mod-details-tab-active")
        if self.active_metadata_panel == "launcher":
            self.launcher_metadata_button.classes(add="mod-details-tab-active")
        else:
            self.launcher_metadata_button.classes(remove="mod-details-tab-active")

    def launcher_urls_from_inputs(self) -> LauncherProviderUrls:
        curseforge_reference: CurseForgeFileReference | None = None
        if self.use_curseforge_reference_inputs:
            if (
                self.curseforge_project_id_input is None
                or self.curseforge_file_id_input is None
            ):
                raise RuntimeError("CurseForge identifier inputs were not rendered.")
            project_id = _value_as_text(self.curseforge_project_id_input).strip()
            file_id = _value_as_text(self.curseforge_file_id_input).strip()
            if project_id or file_id:
                curseforge_reference = CurseForgeFileReference.model_validate(
                    {"project_id": project_id, "file_id": file_id}
                )
        return LauncherProviderUrls(
            modrinth=(
                _value_as_text(self.launcher_url_inputs[Provider.MODRINTH]).strip()
                if Provider.MODRINTH in self.launcher_url_inputs
                else None
            ),
            curseforge=(
                _value_as_text(self.launcher_url_inputs[Provider.CURSEFORGE]).strip()
                if Provider.CURSEFORGE in self.launcher_url_inputs
                else None
            ),
            curseforge_reference=curseforge_reference,
        )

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

    def add_mod_page_row_if_missing(self, page: ModPageLink) -> None:
        for editor_row in self.mod_page_rows:
            try:
                existing_url = normalise_mod_page_url(
                    _value_as_text(editor_row.url_input)
                )
            except TypeError, ValueError:
                continue
            if existing_url == page.url:
                return
        self.add_mod_page_row(page)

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

    async def confirm_mod_page_resolution(self) -> None:
        selected_urls = dict(self.mod_page_resolution_single_urls)
        for provider, selection in self.mod_page_resolution_selects.items():
            selected_url = _value_as_text(selection).strip()
            if not selected_url:
                self.page.ui.notify(
                    f"Select a {launcher_provider_label(provider)} project page.",
                    type="negative",
                )
                return
            selected_urls[provider] = selected_url
        for selected_url in selected_urls.values():
            page = self.mod_page_resolution_pages.get(selected_url)
            if page is None:
                raise RuntimeError("Selected mod page candidate is unavailable.")
            self.add_mod_page_row_if_missing(page)
        self.mod_page_resolution_dialog.close()
        if self.mod_page_resolution_on_confirm is not None:
            await self.mod_page_resolution_on_confirm()
            return
        self.page.ui.notify(
            "Mod pages added. Save the mod properties to persist them.", type="positive"
        )

    def present_mod_page_resolution(
        self,
        discovery: ModPageDiscovery,
        *,
        on_confirm: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.mod_page_resolution_on_confirm = on_confirm
        self.mod_page_resolution_dialog.clear()
        self.mod_page_resolution_selects.clear()
        self.mod_page_resolution_single_urls.clear()
        self.mod_page_resolution_pages.clear()
        with self.mod_page_resolution_dialog:
            with self.page.ui.card().classes(
                "mod-card mod-dialog-card mod-app-details-card"
            ):
                self.page.ui.label("Find mod pages").classes("mod-card-title")
                self.page.ui.label(
                    "Confirm the provider project pages found from the local mod. "
                    "They will remain unsaved until you save the mod properties."
                ).classes("mod-subtitle text-xs")
                with self.page.ui.column().classes("w-full gap-3"):
                    for provider_result in discovery.providers:
                        provider_label = launcher_provider_label(
                            provider_result.provider
                        )
                        with self.page.ui.column().classes(
                            "w-full mod-metadata-review-provider"
                        ):
                            self.page.ui.label(provider_label).classes(
                                "mod-metadata-review-provider-title"
                            )
                            if provider_result.error is not None:
                                self.page.ui.label(provider_result.error).classes(
                                    "mod-subtitle text-xs text-negative"
                                )
                                continue
                            if not provider_result.candidates:
                                self.page.ui.label(
                                    "No matching projects found."
                                ).classes("mod-subtitle text-xs")
                                continue
                            options = {
                                candidate.page.url: candidate.selection_label
                                for candidate in provider_result.candidates
                            }
                            for candidate in provider_result.candidates:
                                self.mod_page_resolution_pages[candidate.page.url] = (
                                    candidate.page
                                )
                            first_url = provider_result.candidates[0].page.url
                            if len(provider_result.candidates) == 1:
                                self.mod_page_resolution_single_urls[
                                    provider_result.provider
                                ] = first_url
                                self.page.ui.label(
                                    provider_result.candidates[0].selection_label
                                ).classes("mod-subtitle text-xs")
                                continue
                            self.mod_page_resolution_selects[
                                provider_result.provider
                            ] = (
                                self.page.ui.select(
                                    options,
                                    value=first_url,
                                    label="Project page",
                                )
                                .props(
                                    "filled square dense hide-bottom-space color=accent options-dark"
                                )
                                .classes("w-full mod-app-details-field")
                            )
                with self.page.ui.row().classes("w-full justify-end gap-2"):
                    self.page.ui.button(
                        "Cancel", on_click=self.mod_page_resolution_dialog.close
                    ).classes("mod-list-button secondary")
                    self.page.ui.button(
                        "Confirm", on_click=self.confirm_mod_page_resolution
                    ).classes("mod-list-button")
        self.mod_page_resolution_dialog.open()

    async def _find_mod_pages_from_local_data(
        self,
        providers: tuple[Provider, ...] | None = None,
    ) -> None:
        try:
            discovery = await self.services._find_mod_pages(
                model=self.page.model,
                entry=self.entry,
                mod_pages=self.mod_pages_from_inputs(),
                providers=providers,
                user=self.page.user,
            )
        except Exception as xcp:
            log.warning(
                "Mod page discovery failed: node=%s app=%s mod=%s error=%s",
                self.page.model.node_name,
                self.page.model.app_name,
                self.entry.name,
                xcp,
            )
            self.page.ui.notify(f"Mod page discovery failed: {xcp}", type="negative")
            return
        if not discovery.candidates:
            details = "; ".join(
                (
                    f"{launcher_provider_label(result.provider)}: {result.error}"
                    if result.error is not None
                    else f"{launcher_provider_label(result.provider)}: no matching projects"
                )
                for result in discovery.providers
            )
            self.page.ui.notify(
                f"No matching mod pages found. {details}",
                type="warning",
                multi_line=True,
            )
            return
        self.present_mod_page_resolution(discovery)

    async def find_mod_pages_from_local_data(
        self,
        providers: tuple[Provider, ...] | None = None,
    ) -> None:
        if self.find_mod_pages_button is None:
            raise RuntimeError("Find Mod Pages button was not rendered.")
        await self.services._run_with_loading_button(
            button=self.find_mod_pages_button,
            action=lambda: self._find_mod_pages_from_local_data(providers),
        )

    def ensure_launcher_mod_page_rows(
        self, launcher_urls: LauncherProviderUrls
    ) -> None:
        existing_providers = {
            provider
            for editor_row in self.mod_page_rows
            if (
                provider := known_mod_page_provider_for_url(
                    _value_as_text(editor_row.url_input).strip()
                )
            )
            is not None
        }
        provider_mapping = (
            (Provider.MODRINTH, KnownModPageProvider.MODRINTH),
            (Provider.CURSEFORGE, KnownModPageProvider.CURSEFORGE),
        )
        for launcher_provider, page_provider in provider_mapping:
            page_url = launcher_urls.for_provider(launcher_provider)
            if page_url is None or page_provider in existing_providers:
                continue
            try:
                project_page_url = launcher_project_page_url(
                    page_url, launcher_provider
                )
            except ValueError:
                continue
            self.add_mod_page_row_if_missing(
                ModPageLink(
                    name=page_provider.value,
                    url=project_page_url,
                )
            )
            existing_providers.add(page_provider)

    def apply_launcher_metadata_resolution(
        self, resolution: LauncherMetadataResolution
    ) -> None:
        if self.metadata_suggestion_label is None:
            raise RuntimeError("Metadata suggestion label was not rendered.")
        if resolution.suggested_mod_type is None:
            self.metadata_suggestion_label.set_text(
                "Suggested type: unavailable from the supplied provider metadata."
            )
        else:
            assert resolution.suggestion_provider is not None
            self.metadata_suggestion_label.set_text(
                f"Suggested type: {resolution.suggested_mod_type.label} "
                f"({launcher_provider_label(resolution.suggestion_provider)})"
            )

    def launcher_metadata_error_summary(
        self, resolution: LauncherMetadataResolution
    ) -> str:
        return "; ".join(
            f"{launcher_provider_label(error.provider)}: {error.message}"
            for error in resolution.provider_errors
        )

    async def _fetch_launcher_metadata(
        self,
        providers: tuple[Provider, ...] | None = None,
    ) -> None:
        try:
            launcher_urls = self.launcher_urls_from_inputs()
            self.ensure_launcher_mod_page_rows(launcher_urls)
            resolution = await self.services._fetch_mod_launcher_metadata(
                model=self.page.model,
                entry=self.entry,
                launcher_urls=launcher_urls,
                providers=providers,
                user=self.page.user,
            )
        except Exception as xcp:
            log.warning(
                "Mod launcher metadata fetch failed: node=%s app=%s mod=%s error=%s",
                self.page.model.node_name,
                self.page.model.app_name,
                self.entry.name,
                xcp,
            )
            self.page.ui.notify(f"Metadata fetch failed: {xcp}", type="negative")
            return
        self.apply_launcher_metadata_resolution(resolution)
        if resolution.provider_errors:
            self.page.ui.notify(
                "Metadata fetched from available providers. "
                f"Unavailable providers: {self.launcher_metadata_error_summary(resolution)}",
                type="warning",
                multi_line=True,
            )
        else:
            self.page.ui.notify("Launcher metadata fetched.", type="positive")

    async def fetch_launcher_metadata(
        self,
        providers: tuple[Provider, ...] | None = None,
    ) -> None:
        if self.fetch_launcher_metadata_button is None:
            raise RuntimeError("Fetch Metadata button was not rendered.")
        await self.services._run_with_loading_button(
            button=self.fetch_launcher_metadata_button,
            action=lambda: self._fetch_launcher_metadata(providers),
        )

    async def confirm_launcher_resolution(self) -> None:
        selected_urls = dict(self.launcher_resolution_single_urls)
        for provider, selection in self.launcher_resolution_selects.items():
            selected_url = _value_as_text(selection).strip()
            if not selected_url:
                self.page.ui.notify(
                    f"Select a {launcher_provider_label(provider)} file page.",
                    type="negative",
                )
                return
            selected_urls[provider] = selected_url

        for provider, selected_url in selected_urls.items():
            launcher_input = self.launcher_url_inputs.get(provider)
            if launcher_input is None:
                raise RuntimeError(
                    f"{launcher_provider_label(provider)} file-page input was not rendered."
                )
            launcher_input.set_value(selected_url)
        self.launcher_resolution_dialog.close()
        if self.launcher_resolution_on_confirm is not None:
            await self.launcher_resolution_on_confirm()
            return
        await self.fetch_launcher_metadata()

    def present_launcher_resolution(
        self,
        discovery: LauncherMetadataDiscovery,
        *,
        on_confirm: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.launcher_resolution_on_confirm = on_confirm
        self.launcher_resolution_dialog.clear()
        self.launcher_resolution_selects.clear()
        self.launcher_resolution_single_urls.clear()
        with self.launcher_resolution_dialog:
            with self.page.ui.card().classes(
                "mod-card mod-dialog-card mod-app-details-card"
            ):
                self.page.ui.label("Resolve launcher metadata").classes(
                    "mod-card-title"
                )
                self.page.ui.label(
                    "Confirm the provider file pages found for the local mod. "
                    "They will remain unsaved until you save the mod properties."
                ).classes("mod-subtitle text-xs")
                with self.page.ui.column().classes("w-full gap-3"):
                    for provider_result in discovery.providers:
                        provider_label = launcher_provider_label(
                            provider_result.provider
                        )
                        with self.page.ui.column().classes(
                            "w-full mod-metadata-review-provider"
                        ):
                            self.page.ui.label(provider_label).classes(
                                "mod-metadata-review-provider-title"
                            )
                            if provider_result.error is not None:
                                self.page.ui.label(provider_result.error).classes(
                                    "mod-subtitle text-xs text-negative"
                                )
                                continue
                            if not provider_result.candidates:
                                self.page.ui.label("No matching files found.").classes(
                                    "mod-subtitle text-xs"
                                )
                                continue
                            options = {
                                candidate.file_page_url: candidate.selection_label
                                for candidate in provider_result.candidates
                            }
                            first_url = provider_result.candidates[0].file_page_url
                            if len(provider_result.candidates) == 1:
                                self.launcher_resolution_single_urls[
                                    provider_result.provider
                                ] = first_url
                                self.page.ui.label(
                                    provider_result.candidates[0].selection_label
                                ).classes("mod-subtitle text-xs")
                                continue
                            self.launcher_resolution_selects[
                                provider_result.provider
                            ] = (
                                self.page.ui.select(
                                    options,
                                    value=first_url,
                                    label="File page",
                                )
                                .props(
                                    "filled square dense hide-bottom-space color=accent options-dark"
                                )
                                .classes("w-full mod-app-details-field")
                            )
                with self.page.ui.row().classes("w-full justify-end gap-2"):
                    self.page.ui.button(
                        "Cancel", on_click=self.launcher_resolution_dialog.close
                    ).classes("mod-list-button secondary")
                    self.page.ui.button(
                        "Confirm", on_click=self.confirm_launcher_resolution
                    ).classes("mod-list-button")
        self.launcher_resolution_dialog.open()

    async def _resolve_launcher_metadata_from_mod_pages(
        self,
        providers: tuple[Provider, ...] | None = None,
    ) -> None:
        try:
            discovery = await self.services._resolve_mod_launcher_metadata(
                model=self.page.model,
                entry=self.entry,
                mod_pages=self.mod_pages_from_inputs(),
                existing_launcher_urls=self.launcher_urls_from_inputs(),
                providers=providers,
                user=self.page.user,
            )
        except Exception as xcp:
            log.warning(
                "Mod launcher metadata resolution failed: node=%s app=%s mod=%s error=%s",
                self.page.model.node_name,
                self.page.model.app_name,
                self.entry.name,
                xcp,
            )
            self.page.ui.notify(f"Metadata resolution failed: {xcp}", type="negative")
            return
        if not discovery.candidates:
            details = "; ".join(
                (
                    f"{launcher_provider_label(result.provider)}: {result.error}"
                    if result.error is not None
                    else f"{launcher_provider_label(result.provider)}: no matching files"
                )
                for result in discovery.providers
            )
            self.page.ui.notify(
                f"No launcher metadata matches found. {details}",
                type="warning",
                multi_line=True,
            )
            return
        selected_urls = self.services._automatic_launcher_urls(discovery)
        if selected_urls:
            self.apply_launcher_urls(selected_urls)
            provider_errors = tuple(
                result for result in discovery.providers if result.error is not None
            )
            if provider_errors:
                details = "; ".join(
                    f"{launcher_provider_label(result.provider)}: {result.error}"
                    for result in provider_errors
                )
                self.page.ui.notify(
                    f"Resolved available provider metadata. Unavailable providers: {details}",
                    type="warning",
                    multi_line=True,
                )
            await self._fetch_launcher_metadata(providers)
            return
        self.present_launcher_resolution(
            discovery,
            on_confirm=lambda: self._fetch_launcher_metadata(providers),
        )

    async def resolve_launcher_metadata_from_mod_pages(
        self,
        providers: tuple[Provider, ...] | None = None,
    ) -> None:
        if self.resolve_launcher_metadata_button is None:
            raise RuntimeError("Resolve from Mod Pages button was not rendered.")
        await self.services._run_with_loading_button(
            button=self.resolve_launcher_metadata_button,
            action=lambda: self._resolve_launcher_metadata_from_mod_pages(providers),
        )

    def set_detection_status(self, message: str) -> None:
        if self.detect_metadata_status_label is None:
            raise RuntimeError("Metadata detection status was not rendered.")
        self.detect_metadata_status_label.set_text(message)

    def apply_launcher_urls(self, selected_urls: dict[Provider, str]) -> None:
        for provider, selected_url in selected_urls.items():
            launcher_input = self.launcher_url_inputs.get(provider)
            if launcher_input is None:
                raise RuntimeError(
                    f"{launcher_provider_label(provider)} file-page input was not rendered."
                )
            launcher_input.set_value(selected_url)

    def present_metadata_detection_review(
        self, resolution: LauncherMetadataResolution
    ) -> None:
        self.metadata_detection_review_dialog.clear()
        pages = self.mod_pages_from_inputs()
        launcher_urls = self.launcher_urls_from_inputs()
        known_provider_by_launcher = {
            Provider.MODRINTH: KnownModPageProvider.MODRINTH,
            Provider.CURSEFORGE: KnownModPageProvider.CURSEFORGE,
        }
        provider_errors = {
            error.provider: error.message for error in resolution.provider_errors
        }
        with self.metadata_detection_review_dialog:
            with self.page.ui.card().classes(
                "mod-card mod-dialog-card mod-app-details-card mod-metadata-review-card"
            ):
                self.page.ui.label("Metadata detected").classes("mod-card-title")
                self.page.ui.label(
                    "Review the detected values below. Nothing is persisted until you save the mod properties."
                ).classes("mod-subtitle text-xs")
                with self.page.ui.column().classes(
                    "w-full mod-metadata-review-summary"
                ):
                    self.page.ui.label("Suggested type").classes(
                        "mod-metadata-review-field-label"
                    )
                    suggestion = (
                        "Unavailable"
                        if resolution.suggested_mod_type is None
                        else resolution.suggested_mod_type.label
                    )
                    self.page.ui.label(suggestion).classes(
                        "mod-metadata-review-suggestion"
                    )
                with self.page.ui.column().classes(
                    "w-full mod-metadata-review-providers"
                ):
                    for provider in self.launcher_metadata_providers:
                        known_provider = known_provider_by_launcher[provider]
                        project_page = next(
                            (
                                page
                                for page in pages
                                if known_mod_page_provider_for_url(page.url)
                                is known_provider
                            ),
                            None,
                        )
                        file_page_url = launcher_urls.for_provider(provider)
                        reference = (
                            launcher_urls.curseforge_reference
                            if provider is Provider.CURSEFORGE
                            else None
                        )
                        if (
                            project_page is None
                            and file_page_url is None
                            and reference is None
                        ):
                            continue
                        with self.page.ui.column().classes(
                            "w-full mod-metadata-review-provider"
                        ):
                            self.page.ui.label(
                                launcher_provider_label(provider)
                            ).classes("mod-metadata-review-provider-title")
                            if error_message := provider_errors.get(provider):
                                self.page.ui.label(error_message).classes(
                                    "mod-subtitle text-xs text-negative"
                                )
                            if project_page is not None:
                                self.page.ui.label("Project page").classes(
                                    "mod-metadata-review-field-label"
                                )
                                self.page.ui.link(
                                    project_page.url,
                                    project_page.url,
                                    new_tab=True,
                                ).props('rel="noopener noreferrer"').classes(
                                    "mod-metadata-review-link"
                                )
                            if file_page_url is not None:
                                self.page.ui.label("File page").classes(
                                    "mod-metadata-review-field-label"
                                )
                                self.page.ui.link(
                                    file_page_url,
                                    file_page_url,
                                    new_tab=True,
                                ).props('rel="noopener noreferrer"').classes(
                                    "mod-metadata-review-link"
                                )
                            if reference is not None:
                                self.page.ui.label("File reference").classes(
                                    "mod-metadata-review-field-label"
                                )
                                self.page.ui.label(
                                    f"Project {reference.project_id} · File {reference.file_id}"
                                ).classes("mod-metadata-review-reference")
                with self.page.ui.row().classes(
                    "w-full justify-end gap-2 mod-metadata-review-actions"
                ):
                    self.page.ui.button(
                        "Continue Editing",
                        on_click=self.metadata_detection_review_dialog.close,
                    ).classes("mod-list-button secondary")
                    self.metadata_detection_save_button = self.page.ui.button(
                        "Save Changes",
                        on_click=self.save_detected_metadata,
                    ).classes("mod-list-button")
        self.metadata_detection_review_dialog.open()

    async def finish_metadata_detection(
        self,
        providers: tuple[Provider, ...] | None = None,
    ) -> None:
        self.set_detection_status("Fetching provider metadata…")
        launcher_urls = self.launcher_urls_from_inputs()
        self.ensure_launcher_mod_page_rows(launcher_urls)
        resolution = await self.services._fetch_mod_launcher_metadata(
            model=self.page.model,
            entry=self.entry,
            launcher_urls=launcher_urls,
            providers=providers,
            user=self.page.user,
        )
        self.apply_launcher_metadata_resolution(resolution)
        if resolution.provider_errors:
            self.set_detection_status(
                "Detection complete with unavailable provider metadata. Review the details."
            )
        else:
            self.set_detection_status("Detection complete. Review the detected values.")
        self.present_metadata_detection_review(resolution)

    async def resolve_launcher_metadata_for_detection(
        self,
        providers: tuple[Provider, ...] | None = None,
    ) -> None:
        self.set_detection_status("Resolving matching launcher files…")
        discovery = await self.services._resolve_mod_launcher_metadata(
            model=self.page.model,
            entry=self.entry,
            mod_pages=self.mod_pages_from_inputs(),
            existing_launcher_urls=self.launcher_urls_from_inputs(),
            providers=providers,
            user=self.page.user,
        )
        if not discovery.candidates:
            if any(
                self.launcher_urls_from_inputs().has_provider(provider)
                for provider in self.launcher_metadata_providers
            ):
                await self.finish_metadata_detection(providers)
                return
            raise ValueError(
                "No matching launcher files were found for the detected mod pages."
            )
        selected_urls = self.services._automatic_launcher_urls(discovery)
        if selected_urls is None:
            self.set_detection_status("Choose the matching launcher files to continue.")
            self.present_launcher_resolution(
                discovery,
                on_confirm=lambda: self.resume_detection_after_launcher_selection(
                    providers
                ),
            )
            return
        self.apply_launcher_urls(selected_urls)
        await self.finish_metadata_detection(providers)

    async def discover_mod_pages_for_detection(
        self,
        providers: tuple[Provider, ...] | None = None,
    ) -> None:
        self.set_detection_status("Finding matching project pages…")
        discovery = await self.services._find_mod_pages(
            model=self.page.model,
            entry=self.entry,
            mod_pages=self.mod_pages_from_inputs(),
            providers=providers,
            user=self.page.user,
        )
        if not discovery.candidates:
            if any(
                self.launcher_urls_from_inputs().has_provider(provider)
                for provider in self.launcher_metadata_providers
            ):
                await self.finish_metadata_detection(providers)
                return
            raise ValueError("No matching project pages were found for the local mod.")
        selected_pages = self.services._automatic_mod_pages(discovery)
        if selected_pages is None:
            self.set_detection_status("Choose the matching project pages to continue.")
            self.present_mod_page_resolution(
                discovery,
                on_confirm=lambda: self.resume_detection_after_mod_page_selection(
                    providers
                ),
            )
            return
        for page in selected_pages:
            self.add_mod_page_row_if_missing(page)
        await self.resolve_launcher_metadata_for_detection(providers)

    async def run_metadata_detection_action(
        self,
        action: Callable[[], Awaitable[None]],
    ) -> None:
        if self.detect_metadata_button is None:
            raise RuntimeError("Detect Metadata button was not rendered.")

        async def guarded_action() -> None:
            try:
                await action()
            except Exception as xcp:
                log.warning(
                    "Automatic mod metadata detection failed: node=%s app=%s mod=%s error=%s",
                    self.page.model.node_name,
                    self.page.model.app_name,
                    self.entry.name,
                    xcp,
                )
                self.set_detection_status(
                    "Detection failed. Use Advanced Actions for manual recovery."
                )
                self.page.ui.notify(
                    f"Metadata detection failed: {xcp}", type="negative"
                )

        await self.services._run_with_loading_button(
            button=self.detect_metadata_button,
            action=guarded_action,
        )

    async def detect_metadata(
        self,
        providers: tuple[Provider, ...] | None = None,
    ) -> None:
        async def start_detection() -> None:
            launcher_urls = self.launcher_urls_from_inputs()
            mod_pages = self.mod_pages_from_inputs()
            providers_missing_pages = (
                self.services._launcher_providers_missing_mod_pages(
                    providers=(
                        self.launcher_metadata_providers
                        if providers is None
                        else providers
                    ),
                    launcher_urls=launcher_urls,
                    mod_pages=mod_pages,
                )
            )
            if providers_missing_pages:
                await self.discover_mod_pages_for_detection(providers)
                return
            if any(
                not launcher_urls.has_provider(provider)
                for provider in (
                    self.launcher_metadata_providers if providers is None else providers
                )
            ):
                await self.resolve_launcher_metadata_for_detection(providers)
                return
            await self.finish_metadata_detection(providers)

        await self.run_metadata_detection_action(start_detection)

    async def resume_detection_after_mod_page_selection(
        self,
        providers: tuple[Provider, ...] | None = None,
    ) -> None:
        await self.run_metadata_detection_action(
            lambda: self.resolve_launcher_metadata_for_detection(providers)
        )

    async def resume_detection_after_launcher_selection(
        self,
        providers: tuple[Provider, ...] | None = None,
    ) -> None:
        await self.run_metadata_detection_action(
            lambda: self.finish_metadata_detection(providers)
        )

    def add_provider_context_menu(
        self,
        *,
        button: Button,
        action: Callable[[tuple[Provider, ...] | None], Awaitable[None]],
    ) -> None:
        context_menu_factory = getattr(self.page.ui, "context_menu", None)
        menu_item_factory = getattr(self.page.ui, "menu_item", None)
        if not callable(context_menu_factory) or not callable(menu_item_factory):
            return

        def provider_action(provider: Provider) -> Callable[[], Awaitable[None]]:
            async def run() -> None:
                await action((provider,))

            return run

        with button:
            with self.page.ui.context_menu().classes("mod-chat-entry-menu"):
                for provider in self.launcher_metadata_providers:
                    self.page.ui.menu_item(
                        launcher_provider_label(provider),
                        on_click=provider_action(provider),
                    ).classes("mod-chat-entry-menu-item")

    async def save_detected_metadata(self) -> None:
        if self.metadata_detection_save_button is None:
            raise RuntimeError(
                "Metadata detection Save Changes button was not rendered."
            )
        await self.services._run_with_loading_button(
            button=self.metadata_detection_save_button,
            action=self._save_properties,
        )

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
            launcher_urls = self.launcher_urls_from_inputs()
            self.ensure_launcher_mod_page_rows(launcher_urls)
            result = await self.services._update_mod_properties(
                model=self.page.model,
                entry=self.entry,
                mod_type=selected_mod_type,
                download_block_reason=selected_block_reason,
                metadata_overrides=metadata_overrides,
                mod_pages=self.mod_pages_from_inputs(),
                client_pack=client_pack,
                launcher_urls=launcher_urls,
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

    def update_check_status_text(self, result: NodeModUpdateCheckResult) -> str:
        blocked_dependencies = tuple(
            dependency
            for dependency in result.dependencies
            if dependency.action is NodeModUpdateDependencyAction.BLOCKED
        )
        if blocked_dependencies:
            details = ", ".join(
                f"{dependency.title} ({dependency.block_reason or 'blocked'})"
                for dependency in blocked_dependencies
            )
            return f"Blocked dependencies: {details}"
        pending_dependency_count = sum(
            1
            for dependency in result.dependencies
            if dependency.action
            in {
                NodeModUpdateDependencyAction.INSTALL,
                NodeModUpdateDependencyAction.UPDATE,
            }
        )
        dependency_suffix = (
            ""
            if pending_dependency_count == 0
            else f"; includes {pending_dependency_count} required dependenc{'ies' if pending_dependency_count != 1 else 'y'}"
        )
        if result.status is NodeModUpdateStatus.CURRENT:
            return f"Current: {result.latest_version}{dependency_suffix}"
        if result.status is NodeModUpdateStatus.UNKNOWN_CURRENT:
            return f"Latest: {result.latest_version}; local version unknown{dependency_suffix}"
        if result.status is NodeModUpdateStatus.UPDATE_AVAILABLE:
            return f"Update available{dependency_suffix}."
        assert_never(result.status)

    def update_check_button_text(self, result: NodeModUpdateCheckResult) -> str:
        return f"{result.current_version or 'unknown'} -> {result.latest_version}"

    def mod_portal_version_option_label(
        self, version: NodeModPortalVersionEntry
    ) -> str:
        return version.version

    def selected_update_version(self) -> str | None:
        if self.check_update_version_select is not None:
            selected_version = _value_as_text(self.check_update_version_select).strip()
            return selected_version or None
        if self.check_update_version_input is None:
            return None
        version = _value_as_text(self.check_update_version_input).strip()
        return version or None

    def reset_update_check_state(self, _event: object | None = None) -> None:
        self._update_check_revision += 1
        self.available_update_result = None
        if self.check_update_button is not None:
            self.check_update_button.set_text("Check Update")
        if self.check_update_status_label is not None:
            self.check_update_status_label.set_text("Not checked")

    async def _load_update_versions(self) -> None:
        if self.check_update_versions_status_label is None:
            raise RuntimeError("Mod update versions status label was not rendered.")
        self.reset_update_check_state()
        revision = self._update_check_revision
        try:
            loaded_versions = await self.services._mod_versions(
                model=self.page.model,
                entry=self.entry,
                user=self.page.user,
            )
        except Exception as xcp:
            if revision != self._update_check_revision or self.dialog.is_deleted:
                return
            self.check_update_versions = None
            self.check_update_versions_status_label.set_text("Version lookup failed.")
            self.page.ui.notify(
                f"Mod version lookup failed: {xcp}", type="negative", multi_line=True
            )
            self.check_update_version_control.refresh()
            return
        if revision != self._update_check_revision or self.dialog.is_deleted:
            return
        self.check_update_versions = loaded_versions
        self.reset_update_check_state()
        self.check_update_versions_status_label.set_text(
            f"{len(loaded_versions.versions)} compatible version"
            f"{'s' if len(loaded_versions.versions) != 1 else ''}."
        )
        self.check_update_version_control.refresh()

    async def load_update_versions(self) -> None:
        if self.check_update_versions_button is None:
            raise RuntimeError("Mod update versions button was not rendered.")
        await self.services._run_with_loading_button(
            button=self.check_update_versions_button,
            action=self._load_update_versions,
        )

    async def _run_update_check(self) -> None:
        if self.check_update_status_label is None:
            raise RuntimeError("Update status label was not rendered.")
        if self.check_update_button is None:
            raise RuntimeError("Check Update button was not rendered.")
        self._update_check_revision += 1
        revision = self._update_check_revision
        try:
            result = await self.services._check_mod_update(
                model=self.page.model,
                entry=self.entry,
                user=self.page.user,
                version=self.selected_update_version(),
            )
        except Exception as xcp:
            if revision != self._update_check_revision or self.dialog.is_deleted:
                return
            log.warning(
                "Mod update check failed: node=%s app=%s mod=%s error=%s",
                self.page.model.node_name,
                self.page.model.app_name,
                self.entry.name,
                xcp,
            )
            self.available_update_result = None
            self.check_update_button.set_text("Check Update")
            self.check_update_status_label.set_text("Update check failed.")
            self.page.ui.notify(f"Mod update check failed: {xcp}", type="negative")
            return
        if revision != self._update_check_revision or self.dialog.is_deleted:
            return
        self.available_update_result = self.services._actionable_mod_update_result(
            result
        )
        self.check_update_button.set_text(
            self.update_check_button_text(result)
            if self.available_update_result is not None
            else "Check Update"
        )
        self.check_update_status_label.set_text(self.update_check_status_text(result))
        has_dependency_work = any(
            dependency.action
            in {
                NodeModUpdateDependencyAction.BLOCKED,
                NodeModUpdateDependencyAction.INSTALL,
                NodeModUpdateDependencyAction.UPDATE,
            }
            for dependency in result.dependencies
        )
        notify_type: Literal["positive", "warning"] = (
            "warning"
            if result.status is NodeModUpdateStatus.UPDATE_AVAILABLE
            or has_dependency_work
            else "positive"
        )
        self.page.ui.notify(result.message, type=notify_type)

    async def _run_mod_update(self) -> None:
        try:
            result = await self.services._update_mod(
                model=self.page.model,
                entry=self.entry,
                user=self.page.user,
                version=self.selected_update_version(),
            )
        except Exception as xcp:
            log.warning(
                "Mod update failed: node=%s app=%s mod=%s error=%s",
                self.page.model.node_name,
                self.page.model.app_name,
                self.entry.name,
                xcp,
            )
            self.page.ui.notify(f"Mod update failed: {xcp}", type="negative")
            return
        self.available_update_result = None
        self.dialog.close()
        self.page.ui.notify(result.message, type="positive")
        self.services._guarded_reload(ui=self.page.ui)

    async def check_update(self) -> None:
        if self.check_update_button is None:
            raise RuntimeError("Check Update button was not rendered.")
        await self.services._run_with_loading_button(
            button=self.check_update_button,
            action=self._run_mod_update
            if self.available_update_result is not None
            else self._run_update_check,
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
