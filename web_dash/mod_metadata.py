from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine, Iterable
from typing import TypedDict, cast

from nicegui.elements.button import Button
from nicegui.elements.card import Card
from nicegui.elements.table import Table
from nicegui.events import TableSelectionEventArguments

from _json_data import is_mapping
from apps._config import BulkLauncherMetadataStatus, ModType, launcher_provider_label
from node_api.mod import NodeModMutationAction, required_mod_mutation_level
from node_api.mod import MetadataJobStatus, MetadataKind, MetadataState

from .constants import _BULK_METADATA_OPERATION_POLL_SECONDS, log
from .mod_page_context import ModPageContext
from .mod_page_services import ModMetadataServices
from .nicegui_protocols import ModWebEventArgumentsContainer


class _BulkMetadataRow(TypedDict):
    name: str
    friendly: str
    status: str
    providers: str
    suggested_type: str
    suggested_type_selectable: bool
    apply_suggested_type: bool


class ModMetadataPanel:
    """Observe metadata jobs and present their review results."""

    def __init__(self, *, page: ModPageContext, services: ModMetadataServices) -> None:
        self.page = page
        self.services: ModMetadataServices = services
        self.metadata_status_button: Button | None = None
        self.metadata_ui_container: Card | None = None
        self.metadata_operation_task: asyncio.Task[None] | None = None
        self.metadata_job_id: str | None = None
        self.metadata_cancel_requested = False
        self.metadata_active_status = ""
        self.mod_selection_mode = False
        self._closed = False
        self._tasks: set[asyncio.Task[None]] = set()
        services._register_client_cleanup(ui=page.ui, cleanup=self.close)

    def close(self) -> None:
        """Stop page observers while node jobs continue independently."""
        self._closed = True
        for task in tuple(self._tasks):
            task.cancel()
        self.metadata_operation_task = None
        self.metadata_job_id = None
        self.metadata_cancel_requested = False

    def attach(self, container: Card) -> None:
        """Bind observation lifetime to the rendered section as well as its client."""
        self.metadata_ui_container = container
        self.services._register_element_cleanup(element=container, cleanup=self.close)

    def _start_task(self, operation: Coroutine[None, None, None]) -> asyncio.Task[None]:
        if self._closed:
            operation.close()
            raise RuntimeError("The metadata page has been closed.")
        task = asyncio.create_task(operation)
        self._tasks.add(task)
        task.add_done_callback(self._task_finished)
        return task

    def _task_finished(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            log.error(
                "Bulk mod metadata page task failed: node=%s app=%s",
                self.page.model.node_name,
                self.page.model.app_name,
                exc_info=(type(error), error, error.__traceback__),
            )

    def set_selection_mode(self, active: bool) -> None:
        self.mod_selection_mode = active
        if self.metadata_status_button is not None:
            self.metadata_status_button.set_visibility(
                not active and bool(self.metadata_active_status)
            )

    def set_metadata_status(self, text: str, *, running: bool) -> None:
        if self._closed:
            return
        self.metadata_active_status = text
        if self.metadata_status_button is not None:
            self.metadata_status_button.set_text(f"Metadata: {text}")
            self.metadata_status_button.set_visibility(not self.mod_selection_mode)
            self.metadata_status_button.set_enabled(running)

    def run_metadata_operation(
        self,
        *,
        kind: MetadataKind,
        start: Callable[[], Awaitable[MetadataJobStatus]] | None,
        initial_operation: MetadataJobStatus | None,
        on_succeeded: Callable[[str], Awaitable[None]],
    ) -> None:
        if self._closed:
            raise RuntimeError("The metadata page has been closed.")
        if (start is None) is (initial_operation is None):
            raise ValueError(
                "Metadata operation observation requires either a starter or an operation."
            )
        if (
            self.metadata_operation_task is not None
            and not self.metadata_operation_task.done()
        ):
            self.page.ui.notify(
                "A metadata operation is already running.", type="warning"
            )
            return
        self.metadata_cancel_requested = False
        container = self.metadata_ui_container
        if container is None:
            raise RuntimeError("Metadata UI container was not rendered.")

        async def run() -> None:
            job_id: str | None = None
            with container:
                try:
                    if start is None:
                        operation = initial_operation
                        if operation is None:
                            raise RuntimeError("Metadata operation is unavailable.")
                    else:
                        self.set_metadata_status("Starting…", running=False)
                        operation = await start()
                    if self._closed:
                        return
                    if operation.kind is not kind:
                        raise RuntimeError(
                            "Metadata operation returned an unexpected type."
                        )
                    job_id = operation.job_id
                    self.metadata_job_id = job_id
                    self.metadata_cancel_requested = (
                        self.metadata_cancel_requested
                        or operation.state is MetadataState.CANCEL_REQUESTED
                    )
                    while operation.state.active:
                        self.set_metadata_status(
                            operation.summary,
                            running=not self.metadata_cancel_requested,
                        )
                        await asyncio.sleep(_BULK_METADATA_OPERATION_POLL_SECONDS)
                        if self._closed:
                            return
                        operation = await self.services._metadata_job(
                            model=self.page.model, user=self.page.user, job_id=job_id,
                        )
                        if operation is None or operation.job_id != job_id or operation.kind is not kind:
                            raise RuntimeError("The metadata job is no longer available.")
                        if self._closed:
                            return
                        self.metadata_cancel_requested = (
                            self.metadata_cancel_requested
                            or operation.state
                            is MetadataState.CANCEL_REQUESTED
                        )
                    if operation.state is MetadataState.SUCCEEDED:
                        await on_succeeded(job_id)
                    elif operation.state is MetadataState.CANCELLED:
                        self.set_metadata_status("Cancelled", running=False)
                        self.page.ui.notify(
                            "Metadata operation cancelled.", type="warning"
                        )
                    else:
                        self.set_metadata_status("Failed", running=False)
                        self.page.ui.notify(
                            operation.detail or operation.summary,
                            type="negative",
                        )
                except asyncio.CancelledError:
                    log.info(
                        "Stopped observing bulk mod metadata operation: node=%s app=%s operation=%s",
                        self.page.model.node_name,
                        self.page.model.app_name,
                        job_id,
                    )
                except Exception as xcp:
                    if self._closed:
                        return
                    log.exception(
                        "Bulk mod metadata background task failed: node=%s app=%s "
                        "operation=%s",
                        self.page.model.node_name,
                        self.page.model.app_name,
                        job_id,
                    )
                    self.set_metadata_status("Failed", running=False)
                    self.page.ui.notify(
                        f"Metadata operation failed: {xcp}", type="negative"
                    )
                finally:
                    if self.metadata_operation_task is asyncio.current_task():
                        self.metadata_operation_task = None
                        self.metadata_job_id = None
                        self.metadata_cancel_requested = False

        self.metadata_operation_task = self._start_task(run())

    def start_metadata_operation(
        self,
        *,
        kind: MetadataKind,
        start: Callable[[], Awaitable[MetadataJobStatus]],
        on_succeeded: Callable[[str], Awaitable[None]],
    ) -> None:
        self.run_metadata_operation(
            kind=kind,
            start=start,
            initial_operation=None,
            on_succeeded=on_succeeded,
        )

    def cancel_metadata_operation(self) -> None:
        if self._closed:
            return
        operation_task = self.metadata_operation_task
        job_id = self.metadata_job_id
        if (
            operation_task is None
            or operation_task.done()
            or job_id is None
        ):
            return
        if self.metadata_cancel_requested:
            return
        self.metadata_cancel_requested = True
        previous_status = self.metadata_active_status
        self.set_metadata_status("Cancelling…", running=False)
        log.info(
            "Bulk mod metadata cancellation requested from dashboard: node=%s app=%s operation=%s",
            self.page.model.node_name,
            self.page.model.app_name,
            job_id,
        )

        async def cancel() -> None:
            container = self.metadata_ui_container
            if container is None:
                raise RuntimeError("Metadata UI container was not rendered.")
            with container:
                try:
                    await self.services._cancel_metadata_job(
                        model=self.page.model,
                        job_id=job_id,
                        user=self.page.user,
                    )
                except Exception as xcp:
                    log.warning(
                        "Bulk mod metadata cancellation failed: node=%s app=%s operation=%s error=%s",
                        self.page.model.node_name,
                        self.page.model.app_name,
                        job_id,
                        xcp,
                    )
                    if (
                        self._closed
                        or self.metadata_operation_task is not operation_task
                    ):
                        return
                    self.metadata_cancel_requested = False
                    if not operation_task.done():
                        self.set_metadata_status(previous_status, running=True)
                    self.page.ui.notify(
                        f"Metadata cancellation failed: {xcp}", type="negative"
                    )
                    return

        self._start_task(cancel())

    async def start_bulk_mod_metadata_discovery(self) -> MetadataJobStatus:
        operation = await self.services._start_bulk_mod_metadata_discovery(
            model=self.page.model,
            user=self.page.user,
        )
        log.info(
            "Bulk mod metadata discovery started from dashboard: node=%s app=%s operation=%s",
            self.page.model.node_name,
            self.page.model.app_name,
            operation.job_id,
        )
        return operation

    async def show_bulk_mod_metadata_apply_result(self, job_id: str) -> None:
        result = await self.services._bulk_mod_metadata_apply_result(
            model=self.page.model,
            job_id=job_id,
            user=self.page.user,
        )
        if self._closed:
            return
        applied_count = len(result.applied_mod_names)
        applied_type_count = len(result.applied_type_mod_names)
        self.set_metadata_status(
            f"Applied {applied_count} / {applied_type_count} types",
            running=False,
        )
        log.info(
            "Bulk mod metadata apply completed in dashboard: node=%s app=%s "
            "operation=%s applied=%s types_updated=%s",
            self.page.model.node_name,
            self.page.model.app_name,
            job_id,
            applied_count,
            applied_type_count,
        )
        self.page.ui.notify(
            f"Applied exact metadata to {applied_count} mod"
            f"{'s' if applied_count != 1 else ''}; updated "
            f"{applied_type_count} type"
            f"{'s' if applied_type_count != 1 else ''}.",
            type="positive",
        )
        self.services._guarded_reload(ui=self.page.ui)

    async def show_bulk_mod_metadata_discovery(self, job_id: str) -> None:
        discovery = await self.services._bulk_mod_metadata_discovery_result(
            model=self.page.model,
            job_id=job_id,
            user=self.page.user,
        )
        if self._closed:
            return

        rows: list[_BulkMetadataRow] = [
            {
                "name": entry.mod_name,
                "friendly": entry.friendly_name,
                "status": entry.status.label,
                "providers": ", ".join(
                    launcher_provider_label(provider)
                    for provider in entry.matched_providers
                )
                or "—",
                "suggested_type": (
                    "—"
                    if entry.suggested_mod_type is None
                    else entry.suggested_mod_type.label
                ),
                "suggested_type_selectable": (
                    entry.status is BulkLauncherMetadataStatus.EXACT
                    and entry.suggested_mod_type is not None
                    and entry.suggested_mod_type is not ModType.REGULAR
                ),
                "apply_suggested_type": False,
            }
            for entry in discovery.entries
        ]
        exact_rows = {
            row["name"]: row
            for row, entry in zip(rows, discovery.entries, strict=True)
            if entry.status is BulkLauncherMetadataStatus.EXACT
        }
        self.set_metadata_status(
            f"{len(exact_rows)} exact" if exact_rows else "No exact matches",
            running=False,
        )
        log.info(
            "Bulk mod metadata discovery ready for review: node=%s app=%s operation=%s "
            "exact=%s unmatched=%s provider_errors=%s",
            self.page.model.node_name,
            self.page.model.app_name,
            job_id,
            len(exact_rows),
            len(rows) - len(exact_rows),
            len(discovery.provider_errors),
        )
        review_dialog = self.page.ui.dialog()
        apply_button: Button | None = None
        result_table: Table | None = None
        selection: tuple[str, ...] = ()

        def update_type_selection(event: ModWebEventArgumentsContainer) -> None:
            args = event.args
            if not is_mapping(args):
                raise ValueError(
                    "Bulk metadata type selection event must contain a mapping."
                )
            mod_name = args.get("name")
            selected = args.get("selected")
            if not isinstance(mod_name, str) or not mod_name:
                raise ValueError("Bulk metadata type selection requires a mod name.")
            if not isinstance(selected, bool):
                raise ValueError(
                    "Bulk metadata type selection requires a boolean state."
                )
            row = exact_rows.get(mod_name)
            if row is None or not row["suggested_type_selectable"]:
                raise ValueError(
                    "Only non-Regular type suggestions for exact matches can be selected."
                )
            row["apply_suggested_type"] = selected
            log.info(
                "Bulk mod metadata type selection changed: node=%s app=%s "
                "discovery_operation=%s mod=%s selected=%s suggested_type=%s",
                self.page.model.node_name,
                self.page.model.app_name,
                job_id,
                mod_name,
                selected,
                row["suggested_type"],
            )

        def selected_matches(selected_rows: Iterable[object]) -> dict[str, _BulkMetadataRow]:
            selected: dict[str, _BulkMetadataRow] = {}
            for raw_row in selected_rows:
                if not is_mapping(raw_row):
                    continue
                name = raw_row.get("name")
                if isinstance(name, str) and name in exact_rows:
                    selected[name] = exact_rows[name]
            return selected

        def set_selection(selected: dict[str, _BulkMetadataRow]) -> None:
            nonlocal selection
            if result_table is None or apply_button is None:
                raise RuntimeError("Bulk metadata review controls were not rendered.")
            selection = tuple(selected)
            result_table.selected = cast(list[dict[object, object]], list(selected.values()))
            result_table.update()
            apply_button.set_text(f"Apply {len(selection)} Exact Matches")
            apply_button.set_enabled(bool(selection))

        def enforce_exact_metadata_selection(event: TableSelectionEventArguments) -> None:
            set_selection(selected_matches(event.selection))

        def apply_selected_metadata() -> None:
            selected_names = selection
            selected_type_names = tuple(
                name for name in selected_names if exact_rows[name]["apply_suggested_type"]
            )

            async def start_apply() -> MetadataJobStatus:
                operation = await self.services._start_bulk_mod_metadata_apply(
                    model=self.page.model,
                    discovery_id=job_id,
                    mod_names=selected_names,
                    apply_suggested_type_mod_names=selected_type_names,
                    user=self.page.user,
                )
                log.info(
                    "Bulk mod metadata apply started from dashboard: node=%s app=%s "
                    "operation=%s selected=%s type_selections=%s",
                    self.page.model.node_name,
                    self.page.model.app_name,
                    operation.job_id,
                    len(selected_names),
                    len(selected_type_names),
                )
                return operation

            async def show_apply_result(apply_job_id: str) -> None:
                review_dialog.close()
                await self.show_bulk_mod_metadata_apply_result(apply_job_id)

            self.start_metadata_operation(
                kind=MetadataKind.APPLY,
                start=start_apply,
                on_succeeded=show_apply_result,
            )

        with review_dialog:
            with self.page.ui.card().classes(
                "mod-card mod-dialog-card mod-bulk-metadata-dialog-card"
            ):
                with self.page.ui.column().classes("w-full gap-4"):
                    with self.page.ui.column().classes("gap-1 w-full"):
                        self.page.ui.label("Bulk Metadata Review").classes(
                            "text-xl font-black mod-title-small"
                        )
                        self.page.ui.label(
                            f"{len(exact_rows)} exact matches; "
                            f"{len(rows) - len(exact_rows)} unmatched. "
                            "Only exact file identities are selectable. Type changes are optional "
                            "and unchecked by default."
                        ).classes("mod-subtitle text-sm")
                    for provider_error in discovery.provider_errors:
                        self.page.ui.label(
                            f"{launcher_provider_label(provider_error.provider)}: "
                            f"{provider_error.message}"
                        ).classes("mod-subtitle text-sm text-warning")
                    result_table = (
                        self.page.ui.table(
                            rows=rows,
                            columns=[
                                {
                                    "name": "friendly",
                                    "label": "Mod",
                                    "field": "friendly",
                                    "align": "left",
                                },
                                {
                                    "name": "status",
                                    "label": "Match",
                                    "field": "status",
                                    "align": "left",
                                },
                                {
                                    "name": "providers",
                                    "label": "Providers",
                                    "field": "providers",
                                    "align": "left",
                                },
                                {
                                    "name": "suggested_type",
                                    "label": "Type suggestion",
                                    "field": "suggested_type",
                                    "align": "left",
                                },
                            ],
                            row_key="name",
                            selection="multiple",
                            pagination=0,
                            on_select=enforce_exact_metadata_selection,
                        )
                        .props(
                            "flat dark virtual-scroll virtual-scroll-item-size=48 "
                            ':rows-per-page-options="[0]"'
                        )
                        .classes("mod-bulk-metadata-table w-full")
                    )
                    result_table.add_slot(
                        "header-selection",
                        """
                        <q-checkbox v-model="props.selected"
                                    class="mod-bulk-metadata-selection-checkbox" />
                        """,
                    )
                    result_table.add_slot(
                        "body-selection",
                        """
                        <q-checkbox v-model="props.selected" @click.stop
                                    class="mod-bulk-metadata-selection-checkbox" />
                        """,
                    )
                    result_table.add_slot(
                        "body-cell-suggested_type",
                        """
                        <q-td :props="props">
                          <div class="mod-bulk-metadata-type-suggestion">
                            <q-checkbox v-if="props.row.suggested_type_selectable"
                                        v-model="props.row.apply_suggested_type"
                                        @click.stop
                                        @update:model-value="$parent.$emit('bulk-type-selection', {name: props.row.name, selected: $event})"
                                        class="mod-bulk-metadata-type-checkbox" />
                            <span>{{ props.row.suggested_type }}</span>
                          </div>
                        </q-td>
                        """,
                    )
                    result_table.on("bulk-type-selection", update_type_selection)
                    with self.page.ui.row().classes("w-full justify-end gap-2"):
                        self.page.ui.button(
                            "Cancel", on_click=review_dialog.close
                        ).classes("mod-list-button secondary")
                        apply_button = self.page.ui.button(
                            on_click=apply_selected_metadata,
                        ).classes("mod-list-button")
                        set_selection(exact_rows)
        review_dialog.open()

    async def resume_metadata_operation(self) -> None:
        """Reattach this page to a server-side metadata operation after navigation."""

        if self._closed:
            return
        if (
            self.metadata_operation_task is not None
            and not self.metadata_operation_task.done()
        ):
            return
        try:
            operation = await self.services._metadata_job(model=self.page.model, user=self.page.user)
        except asyncio.CancelledError:
            raise
        except Exception as xcp:
            log.warning(
                "Could not resume bulk mod metadata operation: node=%s app=%s error=%s",
                self.page.model.node_name,
                self.page.model.app_name,
                xcp,
            )
            return
        if self._closed or operation is None or not operation.state.active:
            return
        if (
            self.metadata_operation_task is not None
            and not self.metadata_operation_task.done()
        ):
            return
        on_succeeded = (
            self.show_bulk_mod_metadata_discovery
            if operation.kind is MetadataKind.DISCOVERY
            else self.show_bulk_mod_metadata_apply_result
        )
        self.run_metadata_operation(
            kind=operation.kind,
            start=None,
            initial_operation=operation,
            on_succeeded=on_succeeded,
        )

    def schedule_metadata_operation_resume(self) -> None:
        if self._closed:
            return
        if not (
            self.page.is_minecraft_app
            and self.services._user_has_level(
                self.page.user,
                required_mod_mutation_level(NodeModMutationAction.UPDATE_PROPERTIES),
            )
        ):
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self._start_task(self.resume_metadata_operation())
