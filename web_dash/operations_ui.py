"""Shared live Operations surfaces for node and Portal system pages."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlencode

from node_api.app_install_models import NodeAppInstallStatus
from node_api.operation_service import NodeOperationView
from node_api.operations import NodeOperationKind
from node_auth import NodeApiScope
from web_api.home_models import HomeAvailability as RemoteNodeAvailability

from .links import mod_web_node_system_path
from .nicegui_protocols import ModWebUi
from .operation_stream import ModWebNodeOperationSnapshot
from .runtime_imports import (
    AbstractEventLoop,
    ModWebUser,
    Power_Level,
    asyncio,
    quote,
)
from .service_base import ModWebServiceSupport
from .types import ModWebNodeLink
from .utils import _app_display_name


@dataclass(frozen=True, slots=True)
class ModWebOperationRow:
    """One non-persistent operation rendered by the shared dashboard component."""

    node: ModWebNodeLink
    operation: NodeOperationView
    availability: RemoteNodeAvailability

    @property
    def stale(self) -> bool:
        return self.availability is not RemoteNodeAvailability.ONLINE

    @property
    def subject_label(self) -> str:
        record = self.operation.record
        if record.kind is NodeOperationKind.APP_INSTALL:
            try:
                return _app_display_name(
                    *NodeAppInstallStatus.parse_operation_subject(record.subject)
                )
            except ValueError:
                # Keep operations from nodes with newer profiles visible and cancellable.
                return record.subject
        return record.subject


def operation_detail_path(*, node_name: str, operation_id: str) -> str:
    """Build a direct Operations-tab link for an operation on its authoritative node."""

    return f"{mod_web_node_system_path(node_name)}?{urlencode({'tab': 'operations', 'operation_id': operation_id})}"


class ModWebOperationsMixin(ModWebServiceSupport):
    """Renders and subscribes to operation records without owning their history."""

    @staticmethod
    def _operation_source_nodes(
        *,
        node: ModWebNodeLink,
        all_nodes: tuple[ModWebNodeLink, ...],
        portal: bool,
    ) -> tuple[ModWebNodeLink, ...]:
        """Choose authoritative live operation sources for this view."""

        if not portal:
            return (node,)
        return all_nodes

    @staticmethod
    def _operation_rows(
        *,
        nodes: tuple[ModWebNodeLink, ...],
        snapshots_by_node: dict[str, ModWebNodeOperationSnapshot],
        availability_by_node: dict[str, RemoteNodeAvailability],
    ) -> tuple[ModWebOperationRow, ...]:
        """Merge only current in-memory node snapshots, retaining stale rows for visibility."""

        rows: list[ModWebOperationRow] = []
        for node in nodes:
            node_key = node.node_name.casefold()
            snapshot = snapshots_by_node.get(node_key)
            if snapshot is None:
                continue
            availability = availability_by_node.get(
                node_key, RemoteNodeAvailability.CONNECTING
            )
            rows.extend(
                ModWebOperationRow(
                    node=node, operation=operation, availability=availability
                )
                for operation in snapshot.operations
            )
        return tuple(
            sorted(
                rows,
                key=lambda row: (
                    0 if row.operation.record.state.active else 1,
                    -(
                        row.operation.record.created_at_unix_ms
                        if row.operation.record.state.active
                        else (
                            row.operation.record.finished_at_unix_ms
                            or row.operation.record.created_at_unix_ms
                        )
                    ),
                    row.node.node_name.casefold(),
                    row.operation.record.operation_id,
                ),
            )
        )

    async def _operation_detail_from_operations_ui(
        self,
        *,
        node: ModWebNodeLink,
        operation_id: str,
        user: ModWebUser,
    ) -> NodeOperationView:
        """Load one operation's retained detail from its authoritative node route."""

        payload = await self._remote_json_async(
            node=node,
            app_name=None,
            path=f"/operations/{quote(operation_id, safe='')}",
            scopes=(NodeApiScope.OPERATIONS_READ,),
            user=user,
        )
        detail = NodeOperationView.from_mapping(payload)
        if (
            detail.record.operation_id != operation_id
            or detail.record.node_name.casefold() != node.node_name.casefold()
        ):
            raise ValueError(
                "Operation detail response has an unexpected operation ID."
            )
        return detail

    async def _cancel_operation_from_operations_ui(
        self,
        *,
        node: ModWebNodeLink,
        operation: NodeOperationView,
        user: ModWebUser,
    ) -> NodeOperationView:
        """Use the operation's policy-derived cancellation authorisation metadata."""

        record = operation.record
        cancellation_scope = operation.cancellation_scope
        if cancellation_scope is None:
            raise ValueError("Operation does not expose cancellation authorisation.")
        query: list[tuple[str, str]] = [("kind", record.kind.value)]
        cancellation_app_name = operation.cancellation_app_name
        if cancellation_app_name is not None:
            query.append(("app_name", cancellation_app_name))
        payload = await self._remote_json_async(
            node=node,
            app_name=cancellation_app_name,
            path=(
                f"/operations/{quote(record.operation_id, safe='')}/cancel?"
                f"{urlencode(query)}"
            ),
            scopes=(cancellation_scope,),
            user=user,
            method="POST",
            json_payload={},
        )
        return NodeOperationView.from_mapping(payload)

    def _render_app_active_operation_summary(
        self,
        *,
        ui: ModWebUi,
        user: ModWebUser,
        node_name: str,
        app_name: str,
    ) -> None:
        """Show contextual app work from the same shared node operation websocket."""

        if not self._user_has_level(user, Power_Level.sudo):
            return
        node = self._remote_node_link(node_name)
        current_snapshot: ModWebNodeOperationSnapshot | None = None
        page_closed = False
        loop: AbstractEventLoop = asyncio.get_running_loop()

        @ui.refreshable
        def _render_summary() -> None:
            if current_snapshot is None:
                return
            active_operations = tuple(
                operation
                for operation in current_snapshot.operations
                if operation.record.state.active
                and operation.record.app_name is not None
                and operation.record.app_name.casefold() == app_name.casefold()
            )
            if not active_operations:
                return
            with ui.card().classes("mod-card w-full mod-active-operation-summary"):
                with ui.column().classes("w-full gap-2 p-3"):
                    with ui.row().classes("items-center gap-2 flex-wrap"):
                        ui.icon("sync").classes("text-purple")
                        ui.label(
                            f"{len(active_operations)} active operation"
                            + ("" if len(active_operations) == 1 else "s")
                        ).classes("font-bold text-sm")
                    for operation in active_operations:
                        with ui.row().classes(
                            "w-full items-center justify-between gap-3 flex-wrap"
                        ):
                            with ui.row().classes("items-center gap-2 flex-wrap"):
                                ui.label(operation.kind_label).classes(
                                    self._badge_class_name(tone="grey")
                                )
                                ui.label(operation.record.summary).classes(
                                    "mod-subtitle text-xs"
                                )
                            ui.link(
                                "View operation",
                                operation_detail_path(
                                    node_name=node.node_name,
                                    operation_id=operation.record.operation_id,
                                ),
                            ).classes("mod-list-button secondary text-sm")

        def _apply(snapshot: ModWebNodeOperationSnapshot) -> None:
            nonlocal current_snapshot
            if page_closed:
                return
            current_snapshot = snapshot
            _render_summary.refresh()

        def _handle(snapshot: ModWebNodeOperationSnapshot) -> None:
            loop.call_soon_threadsafe(lambda: _apply(snapshot))

        _render_summary()
        unsubscribe = self._create_remote_operation_subscription(
            node=node,
            user=user,
            on_update=_handle,
        )

        def _cleanup() -> None:
            nonlocal page_closed
            page_closed = True
            unsubscribe()

        self._register_client_cleanup(ui=ui, cleanup=_cleanup)


__all__: tuple[str, ...] = (
    "ModWebOperationRow",
    "ModWebOperationsMixin",
    "operation_detail_path",
)
