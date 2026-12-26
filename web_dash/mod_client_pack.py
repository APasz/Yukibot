from __future__ import annotations

from urllib.parse import urlencode

from nicegui.elements.checkbox import Checkbox
from nicegui.elements.dialog import Dialog
from nicegui.elements.label import Label
from nicegui.elements.select import Select
from nicegui.elements.textarea import Textarea

from apps._config import (
    ClientPackMetadataConfig,
    ClientPackPolicy,
)
from apps._mod_catalog import ModSourceKind
from apps.minecraft.pack_export import PackFormat, PackPurpose
from node_api.app_state import ClientPackFilePreview
from node_api.mod import NodeModEntry

from .mod_page_context import VIRTUALIZED_LIST_MIN_ITEMS as _VIRTUALIZED_LIST_MIN_ITEMS
from .mod_page_context import ModPageContext
from .mod_page_services import ClientPackServices
from .nicegui_protocols import (
    _value_as_object,
    _value_as_text,
)
from .types import ModDownloadKind


class ClientPackPanel:
    """Download a published client pack and inspect its release history."""

    def __init__(self, *, page: ModPageContext, services: ClientPackServices) -> None:
        self.page = page
        self.services: ClientPackServices = services
        self.show_client_pack_kubejs_toggle: bool = (
            self.services._show_client_pack_kubejs_toggle(
                self.page.model.app_scope,
                self.page.model.client_pack_kubejs_scripts,
            )
        )
        self.client_pack_metadata: ClientPackMetadataConfig = (
            self.page.model.client_pack_metadata
            or ClientPackMetadataConfig(
                name=self.page.model.app_friendly,
            )
        )
        self.optional_client_entries: tuple[NodeModEntry, ...] = tuple(
            entry
            for entry in self.page.model.mods.mods
            if entry.source is ModSourceKind.LOCAL
            and entry.client_pack_eligible
            and entry.client_pack.policy is ClientPackPolicy.OPTIONAL
        )
        self.client_choice_groups: dict[str, list[NodeModEntry]] = {}
        for entry in self.page.model.mods.mods:
            client_pack = entry.client_pack
            if (
                entry.source is not ModSourceKind.LOCAL
                or not entry.client_pack_eligible
                or client_pack.policy is not ClientPackPolicy.ALTERNATIVE
            ):
                continue
            if client_pack.choice_group is None:
                raise ValueError(
                    f"Alternative client-pack mod {entry.name!r} has no choice group."
                )
            if client_pack.choice_group not in self.client_choice_groups:
                self.client_choice_groups[client_pack.choice_group] = []
            self.client_choice_groups[client_pack.choice_group].append(entry)
        self.supports_client_pack: bool = self.page.capabilities.supports_client_pack
        self.client_choice_defaults: dict[str, str] = {}
        for group_name, choices in self.client_choice_groups.items():
            defaults: tuple[NodeModEntry, ...] = tuple(
                entry for entry in choices if entry.client_pack.default_choice
            )
            if len(choices) < 2 or len(defaults) != 1:
                raise ValueError(
                    f"Client-pack choice group {group_name!r} requires at least two mods and exactly one default."
                )
            self.client_choice_defaults[group_name] = defaults[0].id
        self.optional_client_checkboxes: dict[str, Checkbox] = {}
        self.client_choice_selects: dict[str, Select] = {}
        self.client_pack_format_select: Select | None = None
        self.include_kubejs_scripts_checkbox: Checkbox | None = None
        self.include_servers_dat_checkbox: Checkbox | None = None
        self.include_options_txt_checkbox: Checkbox | None = None
        self.client_pack_file_previews: dict[str, ClientPackFilePreview] = {
            preview.path: preview
            for preview in self.page.model.client_pack_file_previews
        }
        self.client_pack_file_preview_title: Label | None = None
        self.client_pack_file_preview_content: Textarea | None = None
        self.client_pack_file_preview_dialog: Dialog | None = None
        self.client_pack_release_changes: tuple[tuple[str, str], ...] = tuple(
            (release.version, release.changelog)
            for release in self.page.model.client_pack_releases
        )
        if not self.client_pack_release_changes and (
            self.page.model.client_pack_published_version is not None
            and self.page.model.client_pack_published_changelog is not None
        ):
            self.client_pack_release_changes = (
                (
                    self.page.model.client_pack_published_version,
                    self.page.model.client_pack_published_changelog,
                ),
            )

        self.client_pack_changes_dialog = self.page.ui.dialog()
        self.client_pack_changes_rendered = False
        self.client_pack_dialog = self.page.ui.dialog()
        self.client_pack_dialog_rendered = False

    def ensure_client_pack_file_preview_dialog(self) -> None:
        if self.client_pack_file_preview_dialog is not None:
            return
        self.client_pack_file_preview_dialog = self.page.ui.dialog()
        with self.client_pack_file_preview_dialog:
            with self.page.ui.card().classes("mod-card mod-dialog-card"):
                with self.page.ui.column().classes("w-full gap-4 p-5"):
                    self.client_pack_file_preview_title = self.page.ui.label(
                        "View client file"
                    ).classes("text-xl font-black mod-title-small")
                    self.client_pack_file_preview_content = (
                        self.page.ui.textarea(
                            "Content",
                            value="",
                        )
                        .props(
                            "filled square readonly hide-bottom-space color=accent rows=12"
                        )
                        .classes("w-full mod-config-input")
                    )
                    with self.page.ui.row().classes("w-full justify-end gap-2"):
                        self.page.ui.button(
                            "Close", on_click=self.client_pack_file_preview_dialog.close
                        ).classes("mod-list-button secondary")

    def open_client_pack_file_preview(self, preview: ClientPackFilePreview) -> None:
        self.ensure_client_pack_file_preview_dialog()
        if (
            self.client_pack_file_preview_title is None
            or self.client_pack_file_preview_content is None
        ):
            raise RuntimeError("Client pack file preview dialog was not rendered.")
        self.client_pack_file_preview_title.set_text(f"View {preview.display_name}")
        self.client_pack_file_preview_content.set_value(preview.content_text)
        if self.client_pack_file_preview_dialog is None:
            raise RuntimeError("Client pack file preview dialog was not rendered.")
        self.client_pack_file_preview_dialog.open()

    def _normalised_client_pack_node_label(self, node_name: str) -> str:
        text = node_name.strip()
        if not text:
            return "Node"
        if text.casefold() == text:
            return text.title()
        return text

    def _fallback_servers_dat_preview(self) -> ClientPackFilePreview:
        server_address = (
            self.page.model.join_direct_ip_address or self.page.model.join_address
        )
        if server_address is None:
            content_text = "No join address is configured, so overrides/servers.dat will not be generated."
        else:
            node_label = self._normalised_client_pack_node_label(
                self.page.model.node_name
            )
            server_base = (
                "".join(character for character in node_label if character.isalnum())
                or "Node"
            )
            content_text = (
                "Minecraft servers.dat entry\n"
                f"name={server_base}Server\n"
                f"ip={server_address}\n"
            )
        return ClientPackFilePreview(
            path="overrides/servers.dat",
            display_name="servers.dat",
            content_text=content_text,
        )

    def client_pack_file_preview(
        self, path: str, display_name: str
    ) -> ClientPackFilePreview:
        preview = self.client_pack_file_previews.get(path)
        if preview is not None:
            return preview
        if path == "overrides/servers.dat":
            return self._fallback_servers_dat_preview()
        return ClientPackFilePreview(
            path=path,
            display_name=display_name,
            content_text=f"No preview is available for {display_name}.",
        )

    def render_client_pack_file_option(
        self,
        *,
        label: str,
        value: bool,
        preview_path: str,
        preview_display_name: str,
    ) -> Checkbox:
        preview = self.client_pack_file_preview(preview_path, preview_display_name)
        with self.page.ui.row().classes(
            "mod-client-pack-file-option w-full items-center gap-2"
        ):
            checkbox = (
                self.page.ui.checkbox(label, value=value)
                .props("dense color=accent keep-color")
                .classes("mod-client-pack-checkbox grow")
            )
            with (
                self.page.ui.button(
                    icon="visibility",
                    on_click=lambda file_preview=preview: (
                        self.open_client_pack_file_preview(file_preview)
                    ),
                )
                .props(
                    f"flat round dense color=accent aria-label=View {preview_display_name}"
                )
                .classes("mod-client-pack-file-view-button")
            ):
                self.page.ui.tooltip(f"View {preview_display_name}")
            return checkbox

    def selected_client_pack_format(self) -> PackFormat:
        return (
            self.services._default_client_pack_format(self.page.model.app_scope)
            if self.client_pack_format_select is None
            else PackFormat(_value_as_text(self.client_pack_format_select))
        )

    async def start_client_pack_download(
        self,
        *,
        mod_names: tuple[str, ...],
    ) -> None:
        if self.page.model.client_pack_content_dirty:
            self.page.ui.notify(
                "Publish the client-pack configuration before downloading it.",
                type="warning",
            )
            return
        pack_format = self.selected_client_pack_format()
        self.client_pack_dialog.close()
        query: str = urlencode(
            self.services._download_query(
                enabled_only=False,
                selected_only=True,
                mod_names=mod_names,
                pack_purpose=PackPurpose.CLIENT,
                pack_format=pack_format,
                include_kubejs_scripts=(
                    True
                    if self.include_kubejs_scripts_checkbox is None
                    else bool(_value_as_object(self.include_kubejs_scripts_checkbox))
                ),
                include_servers_dat=(
                    True
                    if self.include_servers_dat_checkbox is None
                    else bool(_value_as_object(self.include_servers_dat_checkbox))
                ),
                include_options_txt=(
                    True
                    if self.include_options_txt_checkbox is None
                    else bool(_value_as_object(self.include_options_txt_checkbox))
                ),
            ),
            doseq=True,
        )
        await self.services._start_download(
            ui=self.page.ui,
            user=self.page.user,
            model=self.page.model,
            url=f"{self.services._download_base_url(self.page.model)}?{query}",
            message=self.services._download_feedback_message(
                kind=ModDownloadKind.CLIENT_PACK,
                app_friendly=self.page.model.app_friendly,
            ),
            filenames=(f"{self.page.model.app_name}-client-pack{pack_format.suffix}",),
        )

    async def download_configured_client_pack(self) -> None:
        optional_ids: frozenset[str] = frozenset(
            mod_id
            for mod_id, checkbox in self.optional_client_checkboxes.items()
            if bool(_value_as_object(checkbox))
        )
        choice_ids: dict[str, str] = {}
        for group_name, select in self.client_choice_selects.items():
            selected_id: str = _value_as_text(select)
            choice_ids[group_name] = selected_id
        try:
            mod_names: tuple[str, ...] = self.services._resolve_client_pack_mod_names(
                mods=self.page.model.mods.mods,
                optional_ids=optional_ids,
                choice_ids=choice_ids,
            )
        except ValueError as xcp:
            self.page.ui.notify(str(xcp), type="warning")
            return
        if not mod_names:
            self.page.ui.notify(
                "Select at least one mod for the client pack.", type="warning"
            )
            return
        explicitly_selected_ids = optional_ids.union(choice_ids.values())
        selected_client_pack_mod_names = tuple(
            entry.name
            for entry in self.page.model.mods.mods
            if entry.source is ModSourceKind.LOCAL
            and entry.id in explicitly_selected_ids
        )
        await self.start_client_pack_download(mod_names=selected_client_pack_mod_names)

    def ensure_client_pack_changes_dialog(self) -> None:
        if self.client_pack_changes_rendered:
            return
        if not self.supports_client_pack:
            raise RuntimeError("Client-pack changes are unavailable for this app.")
        self.client_pack_changes_rendered = True
        with self.client_pack_changes_dialog:
            with self.page.ui.card().classes(
                "mod-card mod-dialog-card mod-client-pack-dialog-card"
            ):
                with self.page.ui.column().classes("mod-client-pack-body w-full"):
                    with self.page.ui.column().classes("mod-client-pack-header w-full"):
                        self.page.ui.label("Client Pack Changes").classes(
                            "text-xl font-black mod-title-small"
                        )
                        self.page.ui.label("Published versions, newest first.").classes(
                            "mod-subtitle text-sm"
                        )
                    if self.client_pack_release_changes:
                        for version, changelog in reversed(
                            self.client_pack_release_changes
                        ):
                            with self.page.ui.column().classes(
                                "mod-client-pack-section w-full"
                            ):
                                self.page.ui.label(version).classes("mod-stat-label")
                                self.page.ui.label(changelog).classes(
                                    "mod-client-pack-changelog-content"
                                )
                    else:
                        self.page.ui.label("No changelog is available.").classes(
                            "mod-client-pack-changelog-content"
                        )
                    with self.page.ui.row().classes("mod-client-pack-actions w-full"):
                        self.page.ui.button(
                            "Close", on_click=self.client_pack_changes_dialog.close
                        ).classes("mod-list-button secondary")

    def open_client_pack_changes_dialog(self) -> None:
        self.ensure_client_pack_changes_dialog()
        self.client_pack_changes_dialog.open()

    def open_client_pack_dialog(self) -> None:
        if not self.client_pack_dialog_rendered:
            if not self.supports_client_pack:
                raise RuntimeError("Client packs are unavailable for this app.")
            self.client_pack_dialog_rendered = True
            self.render_client_pack_dialog()
        self.client_pack_dialog.open()

    def render_client_pack_dialog(self) -> None:
        with self.client_pack_dialog:
            with self.page.ui.card().classes(
                "mod-card mod-dialog-card mod-client-pack-dialog-card"
            ):
                with self.page.ui.column().classes("mod-client-pack-body w-full"):
                    with self.page.ui.column().classes("mod-client-pack-header w-full"):
                        self.page.ui.label("Download Client Pack").classes(
                            "text-xl font-black mod-title-small"
                        )
                        self.page.ui.label(
                            "Required mods are always included. Choose which optional mods to add."
                        ).classes("mod-subtitle text-sm")
                    if self.page.capabilities.supports_launcher_formats:
                        with self.page.ui.column().classes(
                            "mod-client-pack-section w-full"
                        ):
                            self.page.ui.label("Pack format").classes("mod-stat-label")
                            self.client_pack_format_select = (
                                self.page.ui.select(
                                    self.services._client_pack_format_options(
                                        self.page.model.app_scope
                                    ),
                                    value=self.services._default_client_pack_format(
                                        self.page.model.app_scope
                                    ).value,
                                )
                                .props(
                                    "filled square dense hide-bottom-space color=accent options-dark"
                                )
                                .classes(
                                    "mod-config-select mod-client-pack-select w-full"
                                )
                            )
                            if self.page.is_minecraft_app:
                                self.page.ui.label(
                                    "If you choose CurseForge and it warns about bundled local files, choose "
                                    "All Files only when you obtained the ZIP from this trusted server."
                                ).classes(
                                    "mod-client-pack-section-hint mod-subtitle text-xs"
                                )
                    if self.show_client_pack_kubejs_toggle:
                        with self.page.ui.column().classes(
                            "mod-client-pack-section w-full"
                        ):
                            self.page.ui.label("KubeJS").classes("mod-stat-label")
                            self.include_kubejs_scripts_checkbox = (
                                self.page.ui.checkbox(
                                    "Include configured KubeJS scripts",
                                    value=True,
                                )
                                .props("dense color=accent keep-color")
                                .classes("mod-client-pack-checkbox w-full")
                            )
                    metadata = self.client_pack_metadata
                    if self.page.is_minecraft_app and (metadata.include_servers_dat or metadata.include_options_txt):
                        with self.page.ui.column().classes("mod-client-pack-section w-full"):
                            self.page.ui.label("Client files").classes("mod-stat-label")
                            if metadata.include_servers_dat:
                                self.include_servers_dat_checkbox = self.render_client_pack_file_option(
                                    label="Include servers.dat", value=True,
                                    preview_path="overrides/servers.dat", preview_display_name="servers.dat",
                                )
                            if metadata.include_options_txt:
                                self.include_options_txt_checkbox = self.render_client_pack_file_option(
                                    label="Include options.txt", value=True,
                                    preview_path="overrides/options.txt", preview_display_name="options.txt",
                                )
                    required_entries: tuple[NodeModEntry, ...] = tuple(
                        entry
                        for entry in self.page.model.mods.mods
                        if entry.source is ModSourceKind.LOCAL
                        and entry.client_pack_eligible
                        and entry.client_pack.policy is ClientPackPolicy.REQUIRED
                    )
                    if self.optional_client_entries:
                        with self.page.ui.column().classes(
                            "mod-client-pack-section w-full"
                        ):
                            self.page.ui.label("Optional mods").classes(
                                "mod-stat-label"
                            )
                            self.page.ui.label(
                                "Checked mods will be included in the pack."
                            ).classes("mod-client-pack-section-hint mod-subtitle")
                            with self.page.ui.column().classes(
                                "mod-client-pack-option-list w-full"
                            ):
                                for entry in self.optional_client_entries:
                                    self.optional_client_checkboxes[entry.id] = (
                                        self.page.ui.checkbox(
                                            entry.friendly,
                                            value=entry.client_pack.default_selected,
                                        )
                                        .props("dense color=accent keep-color")
                                        .classes("mod-client-pack-checkbox w-full")
                                    )
                    if self.client_choice_groups:
                        with self.page.ui.column().classes(
                            "mod-client-pack-section w-full"
                        ):
                            self.page.ui.label("Choose one").classes("mod-stat-label")
                            self.page.ui.label(
                                "Select one mutually exclusive option from each group."
                            ).classes("mod-client-pack-section-hint mod-subtitle")
                            with self.page.ui.column().classes(
                                "mod-client-pack-choice-list w-full"
                            ):
                                for (
                                    group_name,
                                    choices,
                                ) in self.client_choice_groups.items():
                                    group_label: str = (
                                        group_name.replace("_", " ")
                                        .replace("-", " ")
                                        .strip()
                                        .title()
                                    )
                                    with self.page.ui.column().classes(
                                        "mod-client-pack-choice w-full"
                                    ):
                                        self.client_choice_selects[group_name] = (
                                            self.page.ui.select(
                                                {
                                                    entry.id: entry.friendly
                                                    for entry in choices
                                                },
                                                value=self.client_choice_defaults[
                                                    group_name
                                                ],
                                                label=group_label,
                                            )
                                            .props(
                                                "filled square dense hide-bottom-space color=accent options-dark"
                                            )
                                            .classes(
                                                "mod-config-select mod-client-pack-select w-full"
                                            )
                                        )
                    with self.page.ui.row().classes("mod-client-pack-actions w-full"):
                        self.page.ui.button(
                            "Cancel", on_click=self.client_pack_dialog.close
                        ).classes("mod-list-button secondary")
                        self.page.ui.button(
                            "Changes", on_click=self.open_client_pack_changes_dialog
                        ).classes("mod-list-button secondary")
                        client_pack_download_button = self.page.ui.button(
                            "Download",
                            on_click=self.download_configured_client_pack,
                        ).classes("mod-list-button")
                        client_pack_download_button.set_enabled(
                            not self.page.model.client_pack_content_dirty
                        )
                    if self.page.model.client_pack_content_dirty:
                        self.page.ui.label(
                            "This client pack has unpublished changes. Publish them before downloading."
                        ).classes("mod-client-pack-section-hint mod-subtitle text-sm")
                    if required_entries:
                        with self.page.ui.column().classes(
                            "mod-client-pack-section w-full"
                        ):
                            self.page.ui.label("Required").classes("mod-stat-label")
                            self.page.ui.label(
                                "These mods are always included."
                            ).classes("mod-client-pack-section-hint mod-subtitle")
                            if len(required_entries) >= _VIRTUALIZED_LIST_MIN_ITEMS:
                                required_rows: list[dict[object, object]] = [
                                    {
                                        "id": entry.id,
                                        "name": entry.name,
                                        "friendly": entry.friendly,
                                    }
                                    for entry in required_entries
                                ]
                                (
                                    self.page.ui.table(
                                        rows=required_rows,
                                        columns=[
                                            {
                                                "name": "friendly",
                                                "label": "Mod",
                                                "field": "friendly",
                                                "align": "left",
                                            },
                                            {
                                                "name": "name",
                                                "label": "File",
                                                "field": "name",
                                                "align": "left",
                                            },
                                        ],
                                        row_key="id",
                                        pagination=0,
                                    )
                                    .props(
                                        "flat dark virtual-scroll virtual-scroll-item-size=42 "
                                        ':rows-per-page-options="[0]"'
                                    )
                                    .classes(
                                        "mod-virtual-list mod-client-pack-required-table w-full"
                                    )
                                )
                            else:
                                with self.page.ui.column().classes(
                                    "mod-client-pack-option-list w-full"
                                ):
                                    for entry in required_entries:
                                        with self.page.ui.row().classes(
                                            "mod-client-pack-option w-full items-center"
                                        ):
                                            self.page.ui.label(entry.friendly).classes(
                                                "mod-client-pack-option-label"
                                            )
