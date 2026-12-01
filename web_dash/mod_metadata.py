from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from typing import TypedDict, cast

from nicegui.elements.button import Button
from nicegui.elements.card import Card
from nicegui.elements.table import Table
from nicegui.events import TableSelectionEventArguments

from apps._config import BulkLauncherMetadataStatus, ModType, launcher_provider_label
from node_api.mod import NodeModMutationAction, required_mod_mutation_level
from node_api.operation_service import NodeOperationView
from node_api.operations import NodeOperationKind, NodeOperationState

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
    """Observe durable metadata operations and present their review results."""

    def __init__(self, *, page: ModPageContext, services: ModMetadataServices) -> None:
        self.page = page
        self.services: ModMetadataServices = services
        self.metadata_status_button: Button | None = None
        self.metadata_ui_container: Card | None = None
        self.metadata_operation_task: asyncio.Task[None] | None = None
        self.metadata_operation_id: str | None = None
        self.metadata_operation_kind: NodeOperationKind | None = None
        self.metadata_cancel_requested = False
        self.metadata_active_status = ""
        self.mod_selection_mode = False
        self._closed = False
        self._tasks: set[asyncio.Task[None]] = set()
        services._register_client_cleanup(ui=page.ui, cleanup=self.close)

    def close(self) -> None:
        """Stop page observers while durable node operations continue independently."""
        self._closed = True
        for task in tuple(self._tasks):
            task.cancel()
        self.metadata_operation_task = None
        self.metadata_operation_id = None
        self.metadata_operation_kind = None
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
        kind: NodeOperationKind,
        start: Callable[[], Awaitable[NodeOperationView]] | None,
        initial_operation: NodeOperationView | None,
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
            operation_id: str | None = None
            with container:
                try:
                    if start is None:
                        operation = initial_operation
                        if operation is None:
                            raise RuntimeError("Metadata operation is unavailable.")
                    else:
                        self.set_metadata_status("Starting…", running=True)
                        operation = await start()
                    if self._closed:
                        return
                    if operation.record.kind is not kind:
                        raise RuntimeError(
                            "Metadata operation returned an unexpected type."
                        )
                    operation_id = operation.record.operation_id
                    self.metadata_operation_id = operation_id
                    self.metadata_operation_kind = kind
                    self.metadata_cancel_requested = (
                        self.metadata_cancel_requested
                        or operation.record.state is NodeOperationState.CANCEL_REQUESTED
                    )
                    while operation.record.state.active:
                        self.set_metadata_status(
                            operation.record.summary,
                            running=not self.metadata_cancel_requested,
                        )
                        await asyncio.sleep(_BULK_METADATA_OPERATION_POLL_SECONDS)
                        if self._closed:
                            return
                        operation = await self.services._node_operation(
                            model=self.page.model,
                            operation_id=operation_id,
                            kind=kind,
                            user=self.page.user,
                        )
                        if self._closed:
                            return
                        self.metadata_cancel_requested = (
                            self.metadata_cancel_requested
                            or operation.record.state
                            is NodeOperationState.CANCEL_REQUESTED
                        )
                    if operation.record.state is NodeOperationState.SUCCEEDED:
                        await on_succeeded(operation_id)
                    elif operation.record.state is NodeOperationState.CANCELLED:
                        self.set_metadata_status("Cancelled", running=False)
                        self.page.ui.notify(
                            "Metadata operation cancelled.", type="warning"
                        )
                    elif operation.record.state is NodeOperationState.INTERRUPTED:
                        self.set_metadata_status("Interrupted", running=False)
                        self.page.ui.notify(
                            "Metadata operation was interrupted by a node restart.",
                            type="warning",
                        )
                    else:
                        self.set_metadata_status("Failed", running=False)
                        self.page.ui.notify(
                            operation.record.detail or operation.record.summary,
                            type="negative",
                        )
                except asyncio.CancelledError:
                    log.info(
                        "Stopped observing bulk mod metadata operation: node=%s app=%s operation=%s",
                        self.page.model.node_name,
                        self.page.model.app_name,
                        operation_id,
                    )
                except Exception as xcp:
                    if self._closed:
                        return
                    log.exception(
                        "Bulk mod metadata background task failed: node=%s app=%s "
                        "operation=%s",
                        self.page.model.node_name,
                        self.page.model.app_name,
                        operation_id,
                    )
                    self.set_metadata_status("Failed", running=False)
                    self.page.ui.notify(
                        f"Metadata operation failed: {xcp}", type="negative"
                    )
                finally:
                    if (
                        operation_id is not None
                        and self.metadata_operation_id == operation_id
                    ):
                        self.metadata_operation_task = None
                        self.metadata_operation_id = None
                        self.metadata_operation_kind = None
                        self.metadata_cancel_requested = False
                    elif operation_id is None:
                        self.metadata_operation_task = None
                        self.metadata_operation_kind = None
                        self.metadata_cancel_requested = False

        self.metadata_operation_task = self._start_task(run())

    def start_metadata_operation(
        self,
        *,
        kind: NodeOperationKind,
        start: Callable[[], Awaitable[NodeOperationView]],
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
        operation_id = self.metadata_operation_id
        operation_kind = self.metadata_operation_kind
        if (
            operation_task is None
            or operation_task.done()
            or operation_id is None
            or operation_kind is None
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
            operation_id,
        )

        async def cancel() -> None:
            container = self.metadata_ui_container
            if container is None:
                raise RuntimeError("Metadata UI container was not rendered.")
            with container:
                try:
                    await self.services._cancel_node_operation(
                        model=self.page.model,
                        operation_id=operation_id,
                        kind=operation_kind,
                        user=self.page.user,
                    )
                except Exception as xcp:
                    log.warning(
                        "Bulk mod metadata cancellation failed: node=%s app=%s operation=%s error=%s",
                        self.page.model.node_name,
                        self.page.model.app_name,
                        operation_id,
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

    async def start_bulk_mod_metadata_discovery(self) -> NodeOperationView:
        operation = await self.services._start_bulk_mod_metadata_discovery(
            model=self.page.model,
            user=self.page.user,
        )
        log.info(
            "Bulk mod metadata discovery started from dashboard: node=%s app=%s operation=%s",
            self.page.model.node_name,
            self.page.model.app_name,
            operation.record.operation_id,
        )
        return operation

    async def show_bulk_mod_metadata_apply_result(self, operation_id: str) -> None:
        result = await self.services._bulk_mod_metadata_apply_result(
            model=self.page.model,
            operation_id=operation_id,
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
            operation_id,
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

    async def show_bulk_mod_metadata_discovery(self, operation_id: str) -> None:
        discovery = await self.services._bulk_mod_metadata_discovery_result(
            model=self.page.model,
            operation_id=operation_id,
            user=self.page.user,
        )
        if self._closed:
            return

        entry_by_name = {entry.mod_name: entry for entry in discovery.entries}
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
        exact_rows = [
            row
            for row in rows
            if entry_by_name[row["name"]].status is BulkLauncherMetadataStatus.EXACT
        ]
        self.set_metadata_status(
            f"{len(exact_rows)} exact" if exact_rows else "No exact matches",
            running=False,
        )
        log.info(
            "Bulk mod metadata discovery ready for review: node=%s app=%s operation=%s "
            "exact=%s unmatched=%s provider_errors=%s",
            self.page.model.node_name,
            self.page.model.app_name,
            operation_id,
            len(exact_rows),
            len(rows) - len(exact_rows),
            len(discovery.provider_errors),
        )
        review_dialog = self.page.ui.dialog()
        apply_button: Button | None = None
        result_table: Table | None = None
        apply_suggested_type_mod_names: set[str] = set()

        def update_type_selection(event: ModWebEventArgumentsContainer) -> None:
            raw_args = event.args
            if not isinstance(raw_args, Mapping):
                raise ValueError(
                    "Bulk metadata type selection event must contain a mapping."
                )
            args = cast(Mapping[str, object], raw_args)
            mod_name = args.get("name")
            selected = args.get("selected")
            if not isinstance(mod_name, str) or not mod_name:
                raise ValueError("Bulk metadata type selection requires a mod name.")
            if not isinstance(selected, bool):
                raise ValueError(
                    "Bulk metadata type selection requires a boolean state."
                )
            entry = entry_by_name.get(mod_name)
            if (
                entry is None
                or entry.status is not BulkLauncherMetadataStatus.EXACT
                or entry.suggested_mod_type is None
                or entry.suggested_mod_type is ModType.REGULAR
            ):
                raise ValueError(
                    "Only non-Regular type suggestions for exact matches can be selected."
                )
            row = next(
                (candidate for candidate in rows if candidate["name"] == mod_name), None
            )
            if row is None:
                raise RuntimeError("Bulk metadata type selection row was not rendered.")
            row["apply_suggested_type"] = selected
            if selected:
                apply_suggested_type_mod_names.add(mod_name)
            else:
                apply_suggested_type_mod_names.discard(mod_name)
            log.info(
                "Bulk mod metadata type selection changed: node=%s app=%s "
                "discovery_operation=%s mod=%s selected=%s suggested_type=%s",
                self.page.model.node_name,
                self.page.model.app_name,
                operation_id,
                mod_name,
                selected,
                entry.suggested_mod_type.value,
            )

        def enforce_exact_metadata_selection(
            event: "TableSelectionEventArguments",
        ) -> None:
            if result_table is None:
                return
            raw_selection = cast(list[object], cast(object, event.selection))
            exact_selection: list[_BulkMetadataRow] = []
            for raw_row in raw_selection:
                row = cast(Mapping[str, object], raw_row)
                mod_name = str(row.get("name", ""))
                entry = entry_by_name.get(mod_name)
                if (
                    entry is None
                    or entry.status is not BulkLauncherMetadataStatus.EXACT
                ):
                    continue
                exact_selection.append(cast(_BulkMetadataRow, raw_row))
            result_table.selected = cast(
                list[dict[object, object]],
                cast(object, exact_selection),
            )
            result_table.update()
            if apply_button is not None:
                apply_button.set_text(f"Apply {len(exact_selection)} Exact Matches")
                apply_button.set_enabled(bool(exact_selection))

        def apply_selected_metadata() -> None:
            if result_table is None or apply_button is None:
                raise RuntimeError("Bulk metadata review controls were not rendered.")
            selected_names = tuple(
                str(row["name"])
                for row in result_table.selected
                if entry_by_name[str(row["name"])].status
                is BulkLauncherMetadataStatus.EXACT
            )
            selected_name_set = frozenset(selected_names)
            selected_type_names = tuple(
                row["name"]
                for row in rows
                if row["name"] in selected_name_set
                and row["name"] in apply_suggested_type_mod_names
            )

            async def start_apply() -> NodeOperationView:
                operation = await self.services._start_bulk_mod_metadata_apply(
                    model=self.page.model,
                    discovery_operation_id=operation_id,
                    mod_names=selected_names,
                    apply_suggested_type_mod_names=selected_type_names,
                    user=self.page.user,
                )
                log.info(
                    "Bulk mod metadata apply started from dashboard: node=%s app=%s "
                    "operation=%s selected=%s type_selections=%s",
                    self.page.model.node_name,
                    self.page.model.app_name,
                    operation.record.operation_id,
                    len(selected_names),
                    len(selected_type_names),
                )
                return operation

            async def show_apply_result(apply_operation_id: str) -> None:
                review_dialog.close()
                await self.show_bulk_mod_metadata_apply_result(apply_operation_id)

            self.start_metadata_operation(
                kind=NodeOperationKind.MOD_METADATA_APPLY,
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
                            row_key="id",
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
                    result_table.selected = cast(
                        list[dict[object, object]],
                        cast(object, exact_rows),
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
                            f"Apply {len(exact_rows)} Exact Matches",
                            on_click=apply_selected_metadata,
                        ).classes("mod-list-button")
                        apply_button.set_enabled(bool(exact_rows))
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
            discovery_operations, apply_operations = await asyncio.gather(
                self.services._node_operations(
                    model=self.page.model,
                    kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
                    user=self.page.user,
                ),
                self.services._node_operations(
                    model=self.page.model,
                    kind=NodeOperationKind.MOD_METADATA_APPLY,
                    user=self.page.user,
                ),
            )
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
        active_operations = tuple(
            operation
            for operation in (*discovery_operations, *apply_operations)
            if operation.record.state.active
        )
        if self._closed or not active_operations:
            return
        if (
            self.metadata_operation_task is not None
            and not self.metadata_operation_task.done()
        ):
            return
        operation = max(
            active_operations,
            key=lambda candidate: (
                candidate.record.created_at_unix_ms,
                candidate.record.operation_id,
            ),
        )
        if len(active_operations) > 1:
            log.warning(
                "Multiple active bulk metadata operations found; observing the newest: "
                "node=%s app=%s operation=%s",
                self.page.model.node_name,
                self.page.model.app_name,
                operation.record.operation_id,
            )
        if operation.record.kind is NodeOperationKind.MOD_METADATA_DISCOVERY:
            on_succeeded = self.show_bulk_mod_metadata_discovery
        elif operation.record.kind is NodeOperationKind.MOD_METADATA_APPLY:
            on_succeeded = self.show_bulk_mod_metadata_apply_result
        else:
            log.warning(
                "Unexpected bulk metadata operation type while resuming: node=%s app=%s "
                "operation=%s kind=%s",
                self.page.model.node_name,
                self.page.model.app_name,
                operation.record.operation_id,
                operation.record.kind.value,
            )
            return
        self.run_metadata_operation(
            kind=operation.record.kind,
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
