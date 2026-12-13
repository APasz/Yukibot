from __future__ import annotations

from collections.abc import Callable
from urllib.parse import quote

from nicegui.elements.button import Button
from nicegui.elements.checkbox import Checkbox
from nicegui.elements.input import Input
from nicegui.elements.label import Label
from nicegui.elements.select import Select
from nicegui.elements.timer import Timer
from nicegui.elements.upload import Upload

import config
from _security import Power_Level
from _utils import Utilities
from apps._config import ModPlacement
from apps._mod_catalog import ModSourceKind
from apps.factorio.node_api import (
    NodeModDependencyResolutionResult,
    NodeModPortalVersionEntry,
    NodeModPortalVersionList,
)
from node_api.mod import NodeModUploadPreview
from node_auth import NodeApiScope

from .constants import (
    _DIRECT_UPLOAD_TOKEN_REFRESH_SECONDS,
    _REMOTE_NODE_LONG_MUTATION_TIMEOUT_SECONDS,
)
from .mod_page_context import ModPageContext
from .mod_page_services import ModUploadServices
from .mod_uploads import mod_upload_error_detail, show_mod_upload_preview
from .nicegui_protocols import (
    ModWebEventArgumentsContainer,
    _event_args_as_text,
    _value_as_text,
)
from .types import ModWebDirectUploadTarget
from .upload_progress import bind_direct_upload_progress


class ModUploadControls:
    """Manage direct uploads and Factorio link installation for one app page."""

    def __init__(self, *, page: ModPageContext, services: ModUploadServices) -> None:
        self.page = page
        self.services: ModUploadServices = services
        self.has_legacy_local_source: bool = (
            (not self.page.model.mods.source_statuses and not self.page.model.mods.mods)
            or any(
                status.source is ModSourceKind.LOCAL
                for status in self.page.model.mods.source_statuses
            )
            or any(
                entry.source is ModSourceKind.LOCAL
                for entry in self.page.model.mods.mods
            )
        )
        self.can_upload_mod: bool = (
            self.services._user_has_level(self.page.user, Power_Level.user)
            and self.has_legacy_local_source
        )
        self.can_install_factorio_mod_link: bool = (
            self.can_upload_mod and self.page.model.app_scope == "factorio"
        )
        self.inline_upload_control: Upload | None = None
        self.direct_upload_transfer_id: int | None = None
        self.upload_placement = ModPlacement.SERVER_ENABLED
        self.preview_mod_upload = (
            self.page.model.app_scope == config.AppScopes.sevendays.value
            and self.page.model.mods.upload_limits is not None
        )
        self.mod_link_input: Input | None = None
        self.mod_link_version_input: Input | None = None
        self.mod_link_version_select: Select | None = None
        self.mod_link_versions_button: Button | None = None
        self.mod_link_versions_status_label: Label | None = None
        self.mod_link_versions: NodeModPortalVersionList | None = None
        self.mod_link_install_button: Button | None = None
        self.mod_link_resolution: NodeModDependencyResolutionResult | None = None
        self._mod_link_revision = 0
        self.mod_link_dependency_checkboxes: dict[str, Checkbox] = {}
        self.upload_placement_dialog = page.ui.dialog()
        self.mod_link_dialog = page.ui.dialog()
        self.mod_link_version_control = page.ui.refreshable(
            self._render_mod_link_version_control
        )
        self.mod_link_dialog_body = page.ui.refreshable(
            self._render_mod_link_dialog_body
        )

    def ensure_direct_upload_transfer(self) -> int | None:
        if self.direct_upload_transfer_id is not None:
            return self.direct_upload_transfer_id
        try:
            self.direct_upload_transfer_id = self.services._start_direct_upload_transfer(
                model=self.page.model,
                user=self.page.user,
                label="Mod upload",
                detail_text=f"Sending mods directly to {self.page.model.app_friendly}.",
            )
        except RuntimeError as xcp:
            self.page.ui.notify(
                f"Upload started, but tray tracking is unavailable: {xcp}",
                type="warning",
            )
        return self.direct_upload_transfer_id

    def finish_direct_upload_transfer(self, *, error: str | None) -> None:
        transfer_id: int | None = self.direct_upload_transfer_id
        self.direct_upload_transfer_id = None
        if transfer_id is None:
            return
        if error is None:
            self.services._backend.complete_transfer(
                transfer_id=transfer_id,
                detail_text=f"Installed mods for {self.page.model.app_friendly}.",
            )
        else:
            self.services._backend.fail_transfer(
                transfer_id=transfer_id, detail_text=error
            )

    def interrupt_direct_upload_transfer(self) -> None:
        if self.direct_upload_transfer_id is None:
            return
        self.finish_direct_upload_transfer(
            error="Mod upload was interrupted because the app page was closed."
        )

    def update_direct_upload_status(
        self, detail_text: str, *, blink: bool = True
    ) -> None:
        if self.direct_upload_transfer_id is not None:
            self.services._backend.update_transfer_progress(
                transfer_id=self.direct_upload_transfer_id,
                progress_percent=None,
                detail_text=detail_text,
                blink=blink,
            )

    def mod_portal_version_option_label(
        self, version: NodeModPortalVersionEntry
    ) -> str:
        return version.version

    def open_upload_picker(self) -> None:
        if self.inline_upload_control is None:
            raise RuntimeError("Inline mod upload control is not available.")
        self.upload_placement_dialog.open()

    def choose_upload_placement(self, placement: ModPlacement) -> None:
        if self.inline_upload_control is None:
            raise RuntimeError("Inline mod upload control is not available.")
        self.upload_placement = placement
        self.upload_placement_dialog.close()
        self.refresh_direct_upload_target()
        self.inline_upload_control.run_method("pickFiles")

    def refresh_direct_upload_target(self) -> None:
        if self.inline_upload_control is None:
            raise RuntimeError("Inline mod upload control is not available.")
        target: ModWebDirectUploadTarget = self.services._direct_mod_upload_target(
            model=self.page.model,
            user=self.page.user,
            placement=self.upload_placement,
        )
        self.inline_upload_control.props["url"] = target.url
        if self.preview_mod_upload:
            base_url, separator, query = target.url.partition("?")
            self.inline_upload_control.props["url"] = f"{base_url}/inspect" + (
                f"?{query}" if separator else ""
            )
        self.inline_upload_control.props["headers"] = [
            {"name": "Authorization", "value": target.authorization_header},
        ]

    def direct_upload_started(self) -> None:
        self.page.ui.notify(
            f"Upload acknowledged. Sending mods directly to {self.page.model.app_friendly}.",
            type="info",
        )
        self.ensure_direct_upload_transfer()

    def direct_upload_succeeded(self) -> None:
        self.finish_direct_upload_transfer(error=None)
        self.page.ui.notify(
            f"Uploaded mods for {self.page.model.app_friendly}.", type="positive"
        )
        self.services._guarded_reload(ui=self.page.ui)

    async def direct_upload_inspected(
        self, event: ModWebEventArgumentsContainer
    ) -> None:
        try:
            preview = NodeModUploadPreview.model_validate_json(
                _event_args_as_text(event)
            )
        except ValueError as xcp:
            self.finish_direct_upload_transfer(error=f"Invalid upload preview: {xcp}")
            self.page.ui.notify(
                "The node returned an invalid upload preview.", type="negative"
            )
            return
        if self.inline_upload_control is not None:
            self.inline_upload_control.disable()
        self.update_direct_upload_status("Select mods to install.", blink=False)

        async def apply(names: tuple[str, ...]) -> None:
            selected_names = frozenset(names)
            self.update_direct_upload_status(
                f"Installing mods for {self.page.model.app_friendly}…"
            )
            try:
                node = self.services._remote_node_link(self.page.model.node_name)
                payload = await self.services._remote_json_async(
                    node=node,
                    app_name=self.page.model.app_name,
                    path=f"/apps/{quote(self.page.model.app_name, safe='')}/mods/upload/{preview.upload_id}/apply",
                    scopes=(NodeApiScope.MODS_WRITE,),
                    user=self.page.user,
                    method="POST",
                    json_payload={
                        "names": list(names),
                        "replace_names": [
                            component.name for component in preview.components
                            if component.name in selected_names and component.status in {"update", "existing"}
                        ],
                    },
                    timeout=_REMOTE_NODE_LONG_MUTATION_TIMEOUT_SECONDS,
                )
            except Exception:
                self.update_direct_upload_status(
                    "Select mods to retry installation.", blink=False
                )
                raise
            self.finish_direct_upload_transfer(error=None)
            self.page.ui.notify(
                str(payload.get("message", "Installed selected mods.")), type="positive"
            )
            self.services._guarded_reload(ui=self.page.ui)

        async def discard() -> None:
            node = self.services._remote_node_link(self.page.model.node_name)
            try:
                await self.services._remote_json_async(
                    node=node,
                    app_name=self.page.model.app_name,
                    path=f"/apps/{quote(self.page.model.app_name, safe='')}/mods/upload/{preview.upload_id}/discard",
                    scopes=(NodeApiScope.MODS_WRITE,),
                    user=self.page.user,
                    method="POST",
                )
            finally:
                self.finish_direct_upload_transfer(error="Mod upload cancelled.")
                if self.inline_upload_control is not None:
                    self.inline_upload_control.run_method("reset")
                    self.inline_upload_control.enable()

        await show_mod_upload_preview(
            ui=self.page.ui, preview=preview, apply=apply, discard=discard
        )

    def direct_upload_failed(
        self, event: ModWebEventArgumentsContainer | None = None
    ) -> None:
        error = f"Mod upload failed before {self.page.model.app_friendly} accepted it."
        if event is not None and (
            detail := mod_upload_error_detail(_event_args_as_text(event))
        ):
            error = f"Mod upload failed: {detail}"
        self.ensure_direct_upload_transfer()
        self.finish_direct_upload_transfer(error=error)
        self.page.ui.notify(
            f"{error} "
            "The node may be unavailable, out of temporary space, or may have rejected the files.",
            type="negative",
            multi_line=True,
        )

    def direct_upload_rejected(self) -> None:
        error = "The selected mod files were rejected before upload."
        self.ensure_direct_upload_transfer()
        self.finish_direct_upload_transfer(error=error)
        self.page.ui.notify(
            f"{error} Check file and batch limits.",
            type="warning",
        )

    def open_mod_link_dialog(self) -> None:
        self._mod_link_revision += 1
        self.mod_link_resolution = None
        self.mod_link_versions = None
        self.mod_link_dependency_checkboxes.clear()
        if self.mod_link_input is not None:
            self.mod_link_input.set_value("")
        if self.mod_link_version_input is not None:
            self.mod_link_version_input.set_value("")
        if self.mod_link_versions_status_label is not None:
            self.mod_link_versions_status_label.set_text("")
        self.mod_link_version_control.refresh()
        self.mod_link_dialog_body.refresh()
        self.mod_link_dialog.open()

    def selected_mod_link_version(self) -> str | None:
        if self.mod_link_version_select is not None:
            selected_version = _value_as_text(self.mod_link_version_select).strip()
            return selected_version or None
        if self.mod_link_version_input is None:
            raise RuntimeError("Mod link version input was not rendered.")
        version = _value_as_text(self.mod_link_version_input).strip()
        return version or None

    async def _load_mod_link_versions(self) -> None:
        if self.mod_link_input is None:
            raise RuntimeError("Mod link input was not rendered.")
        if self.mod_link_versions_status_label is None:
            raise RuntimeError("Mod link versions status label was not rendered.")
        self.reset_mod_link_resolution()
        revision = self._mod_link_revision
        try:
            loaded_versions = await self.services._mod_link_versions(
                model=self.page.model,
                url_to_install=_value_as_text(self.mod_link_input),
                user=self.page.user,
            )
        except Exception as xcp:
            if revision != self._mod_link_revision or self.mod_link_dialog.is_deleted:
                return
            self.mod_link_versions = None
            self.mod_link_versions_status_label.set_text("Version lookup failed.")
            self.page.ui.notify(
                f"Mod version lookup failed: {xcp}", type="negative", multi_line=True
            )
            self.mod_link_version_control.refresh()
            return
        if revision != self._mod_link_revision or self.mod_link_dialog.is_deleted:
            return
        self.mod_link_versions = loaded_versions
        self.mod_link_resolution = None
        self.mod_link_dependency_checkboxes.clear()
        self.mod_link_versions_status_label.set_text(
            f"{len(loaded_versions.versions)} compatible version"
            f"{'s' if len(loaded_versions.versions) != 1 else ''}."
        )
        self.mod_link_version_control.refresh()
        self.mod_link_dialog_body.refresh()

    async def load_mod_link_versions(self) -> None:
        if self.mod_link_versions_button is None:
            raise RuntimeError("Mod link versions button was not rendered.")
        await self.services._run_with_loading_button(
            button=self.mod_link_versions_button,
            action=self._load_mod_link_versions,
        )

    async def _install_mod_link_from_dialog(self) -> None:
        if self.mod_link_input is None:
            raise RuntimeError("Mod link input was not rendered.")
        raw_url = _value_as_text(self.mod_link_input)
        if self.mod_link_resolution is None:
            raise RuntimeError("Mod link dependencies were not resolved.")
        try:
            result = await self.services._install_mod_link(
                model=self.page.model,
                url_to_install=raw_url,
                user=self.page.user,
                selected_mod_ids=self.services._mod_dependency_selected_ids(
                    resolution=self.mod_link_resolution,
                    dependency_checkboxes=self.mod_link_dependency_checkboxes,
                ),
                version=self.selected_mod_link_version(),
            )
        except Exception as xcp:
            self.page.ui.notify(
                f"Mod link install failed: {xcp}", type="negative", multi_line=True
            )
            return
        self.mod_link_dialog.close()
        self.page.ui.notify(result.message, type="positive")
        self.services._guarded_reload(ui=self.page.ui)

    async def _resolve_mod_link_from_dialog(self) -> None:
        if self.mod_link_input is None:
            raise RuntimeError("Mod link input was not rendered.")
        raw_url = _value_as_text(self.mod_link_input)
        self._mod_link_revision += 1
        revision = self._mod_link_revision
        try:
            resolution = await self.services._resolve_mod_link(
                model=self.page.model,
                url_to_install=raw_url,
                user=self.page.user,
                version=self.selected_mod_link_version(),
            )
        except Exception as xcp:
            if revision != self._mod_link_revision or self.mod_link_dialog.is_deleted:
                return
            self.page.ui.notify(
                f"Mod link resolve failed: {xcp}", type="negative", multi_line=True
            )
            return
        if revision != self._mod_link_revision or self.mod_link_dialog.is_deleted:
            return
        self.mod_link_resolution = resolution
        self.mod_link_dependency_checkboxes.clear()
        self.mod_link_dialog_body.refresh()

    async def install_mod_link_from_dialog(self) -> None:
        if self.mod_link_install_button is None:
            raise RuntimeError("Mod link install button was not rendered.")
        await self.services._run_with_loading_button(
            button=self.mod_link_install_button,
            action=(
                self._resolve_mod_link_from_dialog
                if self.mod_link_resolution is None
                else self._install_mod_link_from_dialog
            ),
        )

    def reset_mod_link_resolution(self, _event: object | None = None) -> None:
        self._mod_link_revision += 1
        self.mod_link_resolution = None
        self.mod_link_dependency_checkboxes.clear()
        self.mod_link_dialog_body.refresh()

    def reset_mod_link_url_state(self, _event: object | None = None) -> None:
        self.mod_link_versions = None
        if self.mod_link_versions_status_label is not None:
            self.mod_link_versions_status_label.set_text("")
        self.reset_mod_link_resolution()
        self.mod_link_version_control.refresh()

    def _render_mod_link_version_control(self) -> None:
        self.mod_link_version_input = None
        self.mod_link_version_select = None
        if self.mod_link_versions is None:
            self.mod_link_version_input = (
                self.page.ui.input("Version", placeholder="Latest compatible")
                .props(
                    "filled square dense clearable stack-label hide-bottom-space color=accent"
                )
                .classes("grow mod-config-input")
            )
            self.mod_link_version_input.on(
                "update:model-value", self.reset_mod_link_resolution
            )
            self.mod_link_version_input.on(
                "keydown.enter", self.install_mod_link_from_dialog
            )
            return
        loaded_versions = self.mod_link_versions
        version_options = {
            "": "Latest compatible",
            **{
                version.version: self.mod_portal_version_option_label(version)
                for version in loaded_versions.versions
            },
        }
        self.mod_link_version_select = (
            self.page.ui.select(version_options, value="", label="Version")
            .props(
                "filled square dense stack-label hide-bottom-space color=accent options-dark"
            )
            .classes("grow mod-config-input")
        )
        self.mod_link_version_select.on(
            "update:model-value", self.reset_mod_link_resolution
        )

    def _render_mod_link_dialog_body(self) -> None:
        if self.mod_link_resolution is None:
            self.page.ui.label(
                "Paste a mod page URL to inspect the dependency graph before installing."
            ).classes("mod-subtitle text-sm")
            if self.mod_link_install_button is not None:
                self.mod_link_install_button.set_text("Check Dependencies")
            return

        entries_by_id = self.services._mod_dependency_entries_by_id(
            self.mod_link_resolution
        )
        root_entry = entries_by_id.get(self.mod_link_resolution.root_mod_id)
        if root_entry is None:
            raise ValueError("Resolved mod dependency graph is missing the root mod.")
        summary = self.services._mod_dependency_selection_summary(
            resolution=self.mod_link_resolution,
            dependency_checkboxes=self.mod_link_dependency_checkboxes,
        )

        def render_dependency_tree(mod_id: str, rendered_mod_ids: set[str]) -> None:
            entry = entries_by_id.get(mod_id)
            if entry is None:
                return
            repeated = mod_id in rendered_mod_ids and not entry.is_root
            if not repeated:
                rendered_mod_ids.add(mod_id)
            child_ids = tuple(
                child_id
                for child_id in entry.dependency_mod_ids
                if child_id in entries_by_id
            )
            with self.page.ui.row().classes(
                "w-full items-start gap-3 mod-tab-toolbar-surface"
            ):
                if entry.is_root:
                    root_icon = self.page.ui.icon("link").classes(
                        "text-lg text-white/80 mt-1"
                    )
                    with root_icon:
                        self.page.ui.tooltip(
                            "Requested mod from the link. This is always included."
                        )
                elif repeated:
                    repeated_icon = self.page.ui.icon("share").classes(
                        "text-lg text-white/60 mt-1"
                    )
                    with repeated_icon:
                        self.page.ui.tooltip(
                            "Shared dependency already shown elsewhere in the tree."
                        )
                else:
                    checkbox = self.page.ui.checkbox(
                        value=entry.selected_by_default and not entry.installed
                    )
                    checkbox.props("dense color=accent")
                    if entry.installed:
                        checkbox.disable()
                        with checkbox:
                            self.page.ui.tooltip(
                                "Already installed. Left deselected to avoid re-downloading."
                            )
                    else:
                        with checkbox:
                            self.page.ui.tooltip("Download this dependency.")
                    self.mod_link_dependency_checkboxes[entry.mod_id] = checkbox
                with self.page.ui.column().classes("gap-1 flex-1 min-w-0"):
                    with self.page.ui.row().classes(
                        "w-full items-start justify-between gap-3"
                    ):
                        with self.page.ui.row().classes("items-center gap-2 min-w-0"):
                            self.page.ui.label(entry.title).classes(
                                "mod-setting-name break-all"
                            )
                            if len(entry.parent_mod_ids) > 1:
                                with self.page.ui.row().classes(
                                    "items-center gap-1 rounded px-2 py-0.5 text-[0.65rem] "
                                    "uppercase tracking-[0.18em] bg-white/5 text-white/55"
                                ):
                                    parent_icon = self.page.ui.icon("hub").classes(
                                        "text-xs"
                                    )
                                    with parent_icon:
                                        self.page.ui.tooltip(
                                            f"Required by {len(entry.parent_mod_ids)} parent mods."
                                        )
                                    self.page.ui.label(str(len(entry.parent_mod_ids)))
                        self.page.ui.label(entry.version).classes(
                            "mod-subtitle text-xs shrink-0 text-white/60"
                        )
                    with self.page.ui.row().classes(
                        "items-center gap-2 text-white/55 min-w-0 flex-wrap"
                    ):
                        self.page.ui.label(entry.mod_id).classes(
                            "mod-subtitle text-xs break-all"
                        )
                        if entry.installed:
                            installed_icon = self.page.ui.icon("check_circle").classes(
                                "text-sm"
                            )
                            with installed_icon:
                                self.page.ui.tooltip("Already installed on the server.")
                        elif repeated:
                            repeated_child_icon = self.page.ui.icon(
                                "subdirectory_arrow_right"
                            ).classes("text-sm")
                            with repeated_child_icon:
                                self.page.ui.tooltip(
                                    "Shown under another parent above."
                                )
                        if child_ids and not repeated:
                            with self.page.ui.row().classes(
                                "items-center gap-1 rounded px-2 py-0.5 text-[0.65rem] "
                                "uppercase tracking-[0.18em] bg-white/5 text-white/55"
                            ):
                                child_icon = self.page.ui.icon("account_tree").classes(
                                    "text-xs"
                                )
                                with child_icon:
                                    self.page.ui.tooltip(
                                        f"Has {len(child_ids)} direct dependencies."
                                    )
                                self.page.ui.label(str(len(child_ids)))
            if repeated or not child_ids:
                return
            with self.page.ui.column().classes(
                "w-full gap-2 pl-5 ml-3 border-l border-white/10"
            ):
                for child_id in child_ids:
                    render_dependency_tree(child_id, rendered_mod_ids)

        with self.page.ui.row().classes("w-full items-center gap-2 flex-wrap"):
            for icon_name, count, tooltip_text in (
                (
                    "account_tree",
                    summary.dependency_count,
                    "Extra dependency mods in this graph.",
                ),
                (
                    "download",
                    summary.selected_count,
                    "Dependency mods selected for download.",
                ),
                (
                    "download_done",
                    summary.installed_count,
                    "Dependency mods already installed.",
                ),
            ):
                with self.page.ui.row().classes(
                    "items-center gap-2 rounded-md px-3 py-2 bg-white/5 text-white/75"
                ):
                    summary_icon = self.page.ui.icon(icon_name).classes("text-base")
                    with summary_icon:
                        self.page.ui.tooltip(tooltip_text)
                    self.page.ui.label(str(count)).classes("text-sm font-medium")
        with self.page.ui.column().classes("w-full gap-2"):
            render_dependency_tree(self.mod_link_resolution.root_mod_id, set())
        if self.mod_link_install_button is not None:
            self.mod_link_install_button.set_text("Install")

    def render_dialogs(self) -> None:
        with self.upload_placement_dialog:
            with self.page.ui.card().classes("mod-card mod-dialog-card"):
                with self.page.ui.column().classes("w-full gap-4 p-5"):
                    self.page.ui.label("Upload mod files").classes(
                        "text-xl font-black mod-title-small"
                    )
                    self.page.ui.label(
                        "Choose where the uploaded files belong."
                    ).classes("mod-subtitle text-sm")
                    with self.page.ui.row().classes("w-full gap-2 flex-wrap"):
                        self.page.ui.button(
                            "Server enabled",
                            on_click=lambda: self.choose_upload_placement(
                                ModPlacement.SERVER_ENABLED
                            ),
                        ).classes("mod-list-button")
                        if self.page.capabilities.supports_client_only:
                            self.page.ui.button(
                                "Client only",
                                on_click=lambda: self.choose_upload_placement(
                                    ModPlacement.CLIENT_ONLY
                                ),
                            ).classes("mod-list-button secondary")
                    with self.page.ui.row().classes("w-full justify-end"):
                        self.page.ui.button(
                            "Cancel", on_click=self.upload_placement_dialog.close
                        ).classes("mod-list-button secondary")

        with self.mod_link_dialog:
            with self.page.ui.card().classes("mod-card mod-dialog-card"):
                with self.page.ui.column().classes("w-full gap-4 p-5"):
                    self.page.ui.label("Add Mod Link").classes(
                        "text-xl font-black mod-title-small"
                    )

                    self.mod_link_input = (
                        self.page.ui.input(
                            placeholder="https://mods.factorio.com/mod/example"
                        )
                        .props(
                            "filled square dense clearable hide-bottom-space color=accent"
                        )
                        .classes("w-full mod-config-input")
                    )
                    self.mod_link_input.on(
                        "update:model-value", self.reset_mod_link_url_state
                    )
                    self.mod_link_input.on(
                        "keydown.enter", self.install_mod_link_from_dialog
                    )
                    with self.page.ui.row().classes("w-full gap-2 items-center"):
                        self.mod_link_version_control()
                        self.mod_link_versions_button = self.page.ui.button(
                            "Load Versions",
                            on_click=self.load_mod_link_versions,
                        ).classes("mod-list-button secondary shrink-0")
                    self.mod_link_versions_status_label = self.page.ui.label(
                        ""
                    ).classes("mod-subtitle text-xs")

                    self.mod_link_dialog_body()
                    with self.page.ui.row().classes("w-full justify-end gap-2"):
                        self.page.ui.button(
                            "Cancel", on_click=self.mod_link_dialog.close
                        ).classes("mod-list-button secondary")
                        self.mod_link_install_button = self.page.ui.button(
                            "Check Dependencies",
                            on_click=self.install_mod_link_from_dialog,
                        ).classes("mod-list-button")

    def render_dropzone(self, render_rows: Callable[[], None]) -> None:
        if self.can_upload_mod:
            self.services._ensure_mod_list_dropzone_style(ui=self.page.ui)
            upload_limits = self.page.model.mods.upload_limits
            if upload_limits is not None:
                detail = f"Up to {Utilities.humanise_bytes(upload_limits.max_bytes, separator=' ')} per batch."
                if self.preview_mod_upload:
                    detail += (
                        f" Archives may expand to {Utilities.humanise_bytes(upload_limits.max_extracted_bytes, separator=' ')}"
                        f", up to {Utilities.humanise_bytes(upload_limits.max_file_bytes, separator=' ')} per file."
                    )
                self.page.ui.label(detail).classes("mod-subtitle text-sm")
            self.inline_upload_control = self.page.ui.upload(
                label="",
                auto_upload=True,
                multiple=True,
                max_file_size=upload_limits.max_bytes
                if upload_limits is not None
                else None,
                max_total_size=upload_limits.max_bytes
                if upload_limits is not None
                else None,
            ).classes("mod-file-upload-zone mod-mod-list-dropzone w-full")
            self.inline_upload_control.props["batch"] = True
            self.inline_upload_control.props["field-name"] = "upload"
            self.inline_upload_control.on("start", self.direct_upload_started, args=[])
            bind_direct_upload_progress(
                ui=self.page.ui,
                upload=self.inline_upload_control,
                backend=self.services._backend,
                transfer_id=lambda: self.direct_upload_transfer_id,
                processing_text=f"Preparing mods for {self.page.model.app_friendly}…",
            )
            if self.preview_mod_upload:
                self.inline_upload_control.on(
                    "uploaded",
                    self.direct_upload_inspected,
                    js_handler="(event) => emit(event.xhr.responseText)",
                )
            else:
                self.inline_upload_control.on(
                    "uploaded", self.direct_upload_succeeded, args=[]
                )
            if self.preview_mod_upload:
                self.inline_upload_control.on(
                    "failed",
                    self.direct_upload_failed,
                    js_handler="(event) => emit(event.xhr?.responseText ?? '')",
                )
            else:
                self.inline_upload_control.on(
                    "failed", self.direct_upload_failed, args=[]
                )
            self.inline_upload_control.on(
                "rejected", self.direct_upload_rejected, args=[]
            )
            self.refresh_direct_upload_target()
            direct_upload_token_timer: Timer = self.page.ui.timer(
                _DIRECT_UPLOAD_TOKEN_REFRESH_SECONDS,
                self.refresh_direct_upload_target,
            )
            self.services._register_timer_cleanup(
                ui=self.page.ui, timer=direct_upload_token_timer
            )
            self.services._register_client_cleanup(
                ui=self.page.ui, cleanup=self.interrupt_direct_upload_transfer
            )
            with self.inline_upload_control.add_slot("list"):
                with self.page.ui.element("div").classes(
                    "mod-mod-list-drop-shell w-full"
                ):
                    render_rows()
                    with self.page.ui.element("div").classes(
                        "mod-mod-list-drop-overlay"
                    ):
                        self.page.ui.label("Drop mod files to upload").classes(
                            "text-sm"
                        )
        else:
            render_rows()
