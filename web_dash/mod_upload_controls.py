from __future__ import annotations

from collections.abc import Callable
from urllib.parse import quote

from nicegui.elements.timer import Timer
from nicegui.elements.upload import Upload

import config
from _security import Power_Level
from _utils import Utilities
from apps._config import ModPlacement
from apps._mod_catalog import ModSourceKind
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
)
from .types import ModWebDirectUploadTarget
from .upload_progress import bind_direct_upload_progress


class ModUploadControls:
    """Manage direct uploads for one app page."""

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
        self.inline_upload_control: Upload | None = None
        self.direct_upload_transfer_id: int | None = None
        self.upload_placement = ModPlacement.SERVER_ENABLED
        self.preview_mod_upload = (
            self.page.model.app_scope == config.AppScopes.sevendays.value
            and self.page.model.mods.upload_limits is not None
        )
        self.upload_placement_dialog = page.ui.dialog()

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
