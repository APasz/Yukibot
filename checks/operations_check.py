from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import unittest
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import FastAPI, HTTPException, Request, WebSocket
from httpx import ASGITransport, AsyncClient, Response

from _security import Power_Level
from node_api.operation_service import (
    NodeOperationApiService,
    NodeOperationKindPolicy,
    NodeOperationStreamEvent,
    NodeOperationStreamEventKind,
    NodeOperationTargetScope,
    NodeOperationView,
)
from node_api.operations import (
    NodeOperationChange,
    NodeOperationChangeKind,
    NodeOperationKind,
    NodeOperationProgress,
    NodeOperationRecord,
    NodeOperationResourceConflict,
    NodeOperationSchemaVersionError,
    NodeOperationService,
    NodeOperationState,
)
from node_api.operations_routes import register_operation_routes
from node_api.request_auth import NodeRequestContext
from node_auth import NodeApiScope


@contextmanager
def _connect_database(path: Path) -> Iterator[sqlite3.Connection]:
    # The connection's own context manager ends the transaction but leaves the file open.
    with closing(sqlite3.connect(path)) as database, database:
        yield database


class _RouteAuth:
    node_name = "node-a"

    def __init__(self) -> None:
        self.access_requests: list[tuple[str | None, tuple[NodeApiScope, ...]]] = []
        self.level_requests: list[Power_Level] = []

    def require_access(
        self,
        request: Request,
        access_token: str | None,
        *,
        app_name: str | None,
        scopes: tuple[NodeApiScope, ...],
    ) -> NodeRequestContext:
        del request, access_token
        self.access_requests.append((app_name, scopes))
        return NodeRequestContext(grant=None, actor_user_id=42)

    def require_websocket_token_access(
        self,
        *,
        websocket: WebSocket,
        access_token: str | None,
        app_name: str | None,
        scopes: tuple[NodeApiScope, ...],
    ) -> NodeRequestContext:
        del websocket, access_token
        self.access_requests.append((app_name, scopes))
        return NodeRequestContext(grant=None, actor_user_id=42)

    @staticmethod
    def require_actor(context: NodeRequestContext) -> NodeRequestContext:
        return context

    async def require_actor_level(
        self,
        context: NodeRequestContext,
        required_level: Power_Level,
    ) -> NodeRequestContext:
        self.level_requests.append(required_level)
        return context


class NodeOperationsCheck(unittest.TestCase):
    def test_operation_record_round_trips_through_api_mapping(self) -> None:
        record = NodeOperationRecord(
            operation_id="operation-1",
            kind=NodeOperationKind.APP_INSTALL,
            node_name="node-a",
            subject="demo",
            state=NodeOperationState.SUCCEEDED,
            summary="Installed.",
            requested_by_user_id=42,
            app_name="demo-alpha",
            result_reference="demo_alpha",
            detail="Loaded successfully.",
            progress_percent=100.0,
            log_lines=("stdout: Installed.",),
            created_at_unix_ms=100,
            started_at_unix_ms=110,
            finished_at_unix_ms=120,
        )

        self.assertEqual(NodeOperationRecord.from_mapping(record.to_mapping()), record)
        summary_mapping = record.to_mapping(include_log_lines=False)
        self.assertNotIn("log_lines", summary_mapping)
        self.assertEqual(
            NodeOperationRecord.from_mapping(summary_mapping),
            record.without_log_lines(),
        )

    def test_persisted_operation_retains_sanitised_progress_and_history(self) -> None:
        with TemporaryDirectory() as temp_dir, ExitStack() as stack:
            database_path = Path(temp_dir) / "operations.sqlite3"
            operations = NodeOperationService(database_path=database_path)
            stack.callback(operations.close)
            operation = operations.create(
                kind=NodeOperationKind.APP_INSTALL,
                node_name="node-a",
                subject="demo",
                requested_by_user_id=42,
                progress=NodeOperationProgress(summary="Queued."),
                resource_keys=("app-install-directory:/apps/demo",),
            )
            operations.begin(
                operation_id=operation.operation_id,
                progress=NodeOperationProgress(
                    summary="Installing.",
                    phase="installing",
                    progress_percent=12.5,
                ),
            )
            operations.update_active(
                operation_id=operation.operation_id,
                progress=NodeOperationProgress(
                    summary="Downloading.",
                    phase="installing",
                    detail="Downloading content.",
                    progress_percent=50.0,
                ),
                log_line="stdout: Downloading content.",
            )
            operations.finish(
                operation_id=operation.operation_id,
                state=NodeOperationState.SUCCEEDED,
                summary="Installed.",
                result_reference="demo_alpha",
                progress_percent=100.0,
            )

            reopened = NodeOperationService(database_path=database_path)
            stack.callback(reopened.close)
            record = reopened.get(operation.operation_id)

        self.assertEqual(record.state, NodeOperationState.SUCCEEDED)
        self.assertEqual(record.result_reference, "demo_alpha")
        self.assertEqual(record.log_lines, ("stdout: Downloading content.",))
        self.assertEqual(record.progress_percent, 100.0)

    def test_list_records_can_omit_log_lines_for_operation_summaries(self) -> None:
        with (
            TemporaryDirectory() as temp_dir,
            closing(NodeOperationService(database_path=Path(temp_dir) / "operations.sqlite3")) as operations,
        ):
            operation = operations.create(
                kind=NodeOperationKind.APP_INSTALL,
                node_name="node-a",
                subject="demo",
                requested_by_user_id=42,
                progress=NodeOperationProgress(summary="Queued."),
            )
            operations.begin(
                operation_id=operation.operation_id,
                progress=NodeOperationProgress(summary="Installing."),
            )
            operations.update_active(
                operation_id=operation.operation_id,
                progress=NodeOperationProgress(summary="Downloading."),
                log_line="stdout: Downloading content.",
            )

            summary = operations.list_records(include_log_lines=False)
            detail = operations.get(operation.operation_id)

        self.assertEqual(summary[0].log_lines, ())
        self.assertEqual(detail.log_lines, ("stdout: Downloading content.",))

    def test_detail_revision_advances_for_retained_detail_and_log_changes(self) -> None:
        operations = NodeOperationService()
        operation = operations.create(
            kind=NodeOperationKind.APP_INSTALL,
            node_name="node-a",
            subject="demo",
            requested_by_user_id=42,
            progress=NodeOperationProgress(summary="Queued."),
        )

        started = operations.begin(
            operation_id=operation.operation_id,
            progress=NodeOperationProgress(
                summary="Preparing.",
                detail="Preparing installation.",
            ),
        )
        logged = operations.append_log(
            operation_id=operation.operation_id,
            log_line="stdout: Preparing installation.",
        )
        updated = operations.update_active(
            operation_id=operation.operation_id,
            progress=NodeOperationProgress(
                summary="Downloading.",
                detail="Downloading content.",
            ),
            log_line="stdout: Downloading content.",
        )
        finished = operations.finish(
            operation_id=operation.operation_id,
            state=NodeOperationState.SUCCEEDED,
            summary="Installed.",
        )

        self.assertEqual(operation.detail_revision, 0)
        self.assertEqual(started.detail_revision, 1)
        self.assertEqual(logged.detail_revision, 2)
        self.assertEqual(updated.detail_revision, 3)
        self.assertEqual(finished.detail_revision, 4)
        self.assertEqual(
            operations.get(operation.operation_id, include_log_lines=False).detail_revision,
            4,
        )

    def test_persisted_result_artifact_retains_its_app_target_and_expires(self) -> None:
        now_unix_ms = [1_000]
        with TemporaryDirectory() as temp_dir, ExitStack() as stack:
            database_path = Path(temp_dir) / "operations.sqlite3"
            operations = NodeOperationService(
                database_path=database_path,
                now_unix_ms=lambda: now_unix_ms[0],
            )
            stack.callback(operations.close)
            operation = operations.create(
                kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
                node_name="node-a",
                subject="Minecraft Alpha",
                requested_by_user_id=42,
                app_name="minecraft_alpha",
                progress=NodeOperationProgress(summary="Queued."),
            )
            operations.begin(
                operation_id=operation.operation_id,
                progress=NodeOperationProgress(summary="Scanning metadata."),
            )
            operations.finish(
                operation_id=operation.operation_id,
                state=NodeOperationState.SUCCEEDED,
                summary="Metadata discovery is ready.",
                result_payload_json='{"entries":[]}',
                result_ttl_seconds=1,
            )

            reopened = NodeOperationService(
                database_path=database_path,
                now_unix_ms=lambda: now_unix_ms[0],
            )
            stack.callback(reopened.close)
            record = reopened.get(operation.operation_id)
            records_for_app = reopened.list_records(
                kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
                app_name="MINECRAFT_ALPHA",
            )
            result = reopened.get_result(operation_id=operation.operation_id)
            now_unix_ms[0] = 2_000
            with self.assertRaises(LookupError):
                reopened.get_result(operation_id=operation.operation_id)

        self.assertEqual(record.app_name, "minecraft_alpha")
        self.assertEqual(records_for_app, (record,))
        self.assertEqual(result.payload_json, '{"entries":[]}')
        self.assertEqual(result.expires_at_unix_ms, 2_000)

    def test_app_scoped_operation_api_requires_the_matching_app_target(self) -> None:
        operations = NodeOperationService()
        operation = operations.create(
            kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
            node_name="node-a",
            subject="Minecraft Alpha",
            requested_by_user_id=42,
            app_name="minecraft_alpha",
            progress=NodeOperationProgress(summary="Queued."),
        )
        operation_api = NodeOperationApiService(
            operations=operations,
            policies=(
                NodeOperationKindPolicy(
                    kind=NodeOperationKind.APP_INSTALL,
                    kind_label="App install",
                    read_scope=NodeApiScope.APP_MANAGE,
                    cancel_scope=NodeApiScope.APP_MANAGE,
                    required_level=Power_Level.sudo,
                ),
                NodeOperationKindPolicy(
                    kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
                    kind_label="Mod metadata discovery",
                    read_scope=NodeApiScope.MODS_WRITE,
                    cancel_scope=NodeApiScope.MODS_WRITE,
                    required_level=Power_Level.sudo,
                    target_scope=NodeOperationTargetScope.APP,
                ),
            ),
        )

        view = operation_api.get_operation(
            operation_id=operation.operation_id,
            kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
            app_name="minecraft_alpha",
        )

        self.assertEqual(view.record, operation)
        self.assertEqual(
            operation_api.list_operations(
                kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
                app_name="MINECRAFT_ALPHA",
            ),
            (view,),
        )
        with self.assertRaises(LookupError):
            operation_api.get_operation(
                operation_id=operation.operation_id,
                kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
                app_name="factorio_alpha",
            )
        with self.assertRaisesRegex(ValueError, "require an app name"):
            operation_api.get_operation(
                operation_id=operation.operation_id,
                kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
            )
        self.assertEqual(operation_api.list_operations(), (view,))

    def test_single_policy_only_returns_its_registered_operation_kind(self) -> None:
        clock = [1]
        operations = NodeOperationService(now_unix_ms=lambda: clock[0])
        install = operations.create(
            kind=NodeOperationKind.APP_INSTALL,
            node_name="node-a",
            subject="demo",
            requested_by_user_id=42,
            progress=NodeOperationProgress(summary="Queued."),
        )
        clock[0] = 2
        metadata = operations.create(
            kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
            node_name="node-a",
            subject="Minecraft Alpha",
            requested_by_user_id=42,
            app_name="minecraft_alpha",
            progress=NodeOperationProgress(summary="Queued."),
        )
        operation_api = NodeOperationApiService(
            operations=operations,
            policies=(
                NodeOperationKindPolicy(
                    kind=NodeOperationKind.APP_INSTALL,
                    kind_label="App install",
                    read_scope=NodeApiScope.APP_MANAGE,
                    cancel_scope=NodeApiScope.APP_MANAGE,
                    required_level=Power_Level.sudo,
                ),
            ),
        )

        listed = operation_api.list_operations()

        self.assertEqual(tuple(view.record.operation_id for view in listed), (install.operation_id,))
        self.assertEqual(operation_api.list_operations(limit=1), listed)
        with self.assertRaises(LookupError):
            operation_api.get_operation(operation_id=metadata.operation_id)

    def test_operation_stream_projects_complete_lifecycle_records_and_fresh_snapshots(self) -> None:
        clock = [100]
        operations = NodeOperationService(
            completed_history_limit=1,
            now_unix_ms=lambda: clock[0],
        )
        first = operations.create(
            kind=NodeOperationKind.APP_INSTALL,
            node_name="node-a",
            subject="Demo",
            requested_by_user_id=42,
            progress=NodeOperationProgress(summary="Queued."),
        )
        operation_api = NodeOperationApiService(
            operations=operations,
            policies=(
                NodeOperationKindPolicy(
                    kind=NodeOperationKind.APP_INSTALL,
                    kind_label="App install",
                    read_scope=NodeApiScope.APP_MANAGE,
                    cancel_scope=NodeApiScope.APP_MANAGE,
                    required_level=Power_Level.sudo,
                ),
            ),
        )
        updates: list[NodeOperationStreamEvent] = []
        snapshot, unsubscribe = operation_api.subscribe_stream_with_snapshot(
            node_name="node-a",
            callback=updates.append,
        )

        self.assertEqual(snapshot.kind, NodeOperationStreamEventKind.SNAPSHOT)
        self.assertEqual(
            tuple(view.record.operation_id for view in snapshot.operations),
            (first.operation_id,),
        )
        self.assertEqual(
            operation_api.stream_read_scopes(),
            (NodeApiScope.OPERATIONS_READ,),
        )

        clock[0] = 200
        operations.begin(
            operation_id=first.operation_id,
            progress=NodeOperationProgress(summary="Installing."),
        )
        operations.update_active(
            operation_id=first.operation_id,
            progress=NodeOperationProgress(
                summary="Downloading.",
                phase="download",
                detail="Fetching release archive.",
                progress_percent=50,
            ),
            log_line="stdout: Downloading.",
        )
        clock[0] = 300
        operations.finish(
            operation_id=first.operation_id,
            state=NodeOperationState.SUCCEEDED,
            summary="Installed.",
            progress_percent=100,
        )

        self.assertEqual(
            tuple(update.kind for update in updates),
            (
                NodeOperationStreamEventKind.UPDATED,
                NodeOperationStreamEventKind.UPDATED,
                NodeOperationStreamEventKind.FINISHED,
            ),
        )
        self.assertTrue(updates[0].immediate)
        self.assertFalse(updates[1].immediate)
        self.assertEqual(
            updates[1].operation.record.log_lines if updates[1].operation is not None else (),
            (),
        )
        update_mapping = updates[1].to_mapping()
        update_operation = update_mapping["operation"]
        self.assertIsInstance(update_operation, dict)
        assert isinstance(update_operation, dict)
        self.assertNotIn("log_lines", update_operation)
        self.assertEqual(update_operation["detail_revision"], 1)
        self.assertEqual(
            operation_api.get_operation(
                operation_id=first.operation_id,
                kind=NodeOperationKind.APP_INSTALL,
            ).record.log_lines,
            ("stdout: Downloading.",),
        )
        self.assertEqual(
            updates[2].operation.record.state if updates[2].operation is not None else None,
            NodeOperationState.SUCCEEDED,
        )

        clock[0] = 400
        second = operations.create(
            kind=NodeOperationKind.APP_INSTALL,
            node_name="node-a",
            subject="Demo two",
            requested_by_user_id=42,
            progress=NodeOperationProgress(summary="Queued."),
        )
        clock[0] = 500
        operations.finish(
            operation_id=second.operation_id,
            state=NodeOperationState.FAILED,
            summary="Install failed.",
        )
        unsubscribe()

        self.assertEqual(
            tuple(update.kind for update in updates[-3:]),
            (
                NodeOperationStreamEventKind.CREATED,
                NodeOperationStreamEventKind.FINISHED,
                NodeOperationStreamEventKind.REMOVED,
            ),
        )
        removed = updates[-1].operation
        self.assertIsNotNone(removed)
        self.assertEqual(removed.record.operation_id if removed is not None else None, first.operation_id)
        self.assertEqual(removed.record.state if removed is not None else None, NodeOperationState.SUCCEEDED)

        reconnected_snapshot, reconnected_unsubscribe = operation_api.subscribe_stream_with_snapshot(
            node_name="node-a",
            callback=lambda _: None,
        )
        reconnected_unsubscribe()
        self.assertEqual(reconnected_snapshot.kind, NodeOperationStreamEventKind.SNAPSHOT)
        self.assertEqual(
            tuple(view.record.operation_id for view in reconnected_snapshot.operations),
            (second.operation_id,),
        )

    def test_operation_change_notifications_preserve_reentrant_lifecycle_order(
        self,
    ) -> None:
        operations = NodeOperationService()
        changes: list[NodeOperationChange] = []

        def begin_created_operation(change: NodeOperationChange) -> None:
            if change.kind is not NodeOperationChangeKind.CREATED:
                return
            operations.begin(
                operation_id=change.record.operation_id,
                progress=NodeOperationProgress(summary="Installing."),
            )

        operations.subscribe_changes(begin_created_operation)
        operations.subscribe_changes(changes.append)
        operation = operations.create(
            kind=NodeOperationKind.APP_INSTALL,
            node_name="node-a",
            subject="demo",
            requested_by_user_id=42,
            progress=NodeOperationProgress(summary="Queued."),
        )

        self.assertEqual(
            tuple(change.kind for change in changes),
            (NodeOperationChangeKind.CREATED, NodeOperationChangeKind.UPDATED),
        )
        self.assertEqual(
            tuple(change.record.state for change in changes),
            (NodeOperationState.QUEUED, NodeOperationState.RUNNING),
        )
        self.assertEqual(changes[-1].record.operation_id, operation.operation_id)

    def test_snapshot_subscription_excludes_changes_that_precede_it(self) -> None:
        operations = NodeOperationService()
        original_dispatch = operations._dispatch_changes
        dispatch_started = threading.Event()
        allow_dispatch = threading.Event()
        created: list[NodeOperationRecord] = []
        subscriber_changes: list[NodeOperationChange] = []

        def delayed_dispatch() -> None:
            dispatch_started.set()
            if not allow_dispatch.wait(timeout=1):
                raise TimeoutError("Timed out waiting to release operation dispatch.")
            original_dispatch()

        with patch.object(operations, "_dispatch_changes", delayed_dispatch):
            creator = threading.Thread(
                target=lambda: created.append(
                    operations.create(
                        kind=NodeOperationKind.APP_INSTALL,
                        node_name="node-a",
                        subject="demo",
                        requested_by_user_id=42,
                        progress=NodeOperationProgress(summary="Queued."),
                    )
                )
            )
            creator.start()
            self.assertTrue(dispatch_started.wait(timeout=1))
            snapshot, unsubscribe = operations.subscribe_changes_with_snapshot(
                subscriber_changes.append
            )
            allow_dispatch.set()
            creator.join(timeout=1)
            self.assertFalse(creator.is_alive())
        unsubscribe()

        self.assertEqual(tuple(record.operation_id for record in snapshot), (created[0].operation_id,))
        self.assertEqual(subscriber_changes, [])

    def test_operation_routes_expose_registered_records_and_safe_cancellation(self) -> None:
        operations = NodeOperationService()
        operation = operations.create(
            kind=NodeOperationKind.APP_INSTALL,
            node_name="node-a",
            subject="demo",
            requested_by_user_id=42,
            progress=NodeOperationProgress(summary="Queued."),
        )
        operations.begin(
            operation_id=operation.operation_id,
            progress=NodeOperationProgress(summary="Installing."),
        )
        operations.update_active(
            operation_id=operation.operation_id,
            progress=NodeOperationProgress(summary="Downloading."),
            log_line="stdout: Downloading content.",
        )
        cancel_requests: list[tuple[str, int]] = []

        async def _cancel(operation_id: str, actor_user_id: int) -> None:
            cancel_requests.append((operation_id, actor_user_id))
            operations.request_cancellation(operation_id=operation_id)

        operation_api = NodeOperationApiService(
            operations=operations,
            policies=(
                NodeOperationKindPolicy(
                    kind=NodeOperationKind.APP_INSTALL,
                    kind_label="App install",
                    read_scope=NodeApiScope.APP_MANAGE,
                    cancel_scope=NodeApiScope.APP_MANAGE,
                    required_level=Power_Level.sudo,
                    cancellation_handler=_cancel,
                ),
            ),
        )
        app = FastAPI()
        auth = _RouteAuth()
        register_operation_routes(
            app,
            auth=auth,
            operation_api=operation_api,
            api_prefix="/api",
            http_exception=lambda status_code, detail: HTTPException(
                status_code=status_code,
                detail=detail,
            ),
            traffic_log=logging.getLogger(__name__),
        )

        async def _request_routes() -> tuple[Response, Response, Response, Response, Response]:
            transport = ASGITransport(app=app)
            async with AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                list_response = await client.get("/api/operations")
                detail_response = await client.get(
                    f"/api/operations/{operation.operation_id}"
                )
                cancel_response = await client.post(
                    f"/api/operations/{operation.operation_id}/cancel",
                    json={},
                )
                repeated_cancel_response = await client.post(
                    f"/api/operations/{operation.operation_id}/cancel",
                    json={},
                )
                operations.finish(
                    operation_id=operation.operation_id,
                    state=NodeOperationState.CANCELLED,
                    summary="Install stopped.",
                )
                finished_cancel_response = await client.post(
                    f"/api/operations/{operation.operation_id}/cancel",
                    json={},
                )
                return (
                    list_response,
                    detail_response,
                    cancel_response,
                    repeated_cancel_response,
                    finished_cancel_response,
                )

        with patch("node_api.operations_routes.audit_log") as audit:
            (
                list_response,
                detail_response,
                cancel_response,
                repeated_cancel_response,
                finished_cancel_response,
            ) = asyncio.run(_request_routes())

        self.assertEqual(list_response.status_code, 200)
        self.assertEqual(detail_response.status_code, 200)
        self.assertEqual(cancel_response.status_code, 200)
        self.assertEqual(repeated_cancel_response.status_code, 409)
        self.assertEqual(finished_cancel_response.status_code, 409)
        self.assertEqual(
            repeated_cancel_response.json(),
            {"detail": "Cancellation has already been requested."},
        )
        self.assertEqual(
            finished_cancel_response.json(),
            {"detail": "Operation has already finished."},
        )
        list_view = NodeOperationView.from_mapping(list_response.json()["operations"][0])
        detail_view = NodeOperationView.from_mapping(detail_response.json())
        cancelled_view = NodeOperationView.from_mapping(cancel_response.json())
        self.assertNotIn("log_lines", list_response.json()["operations"][0])
        self.assertNotIn("log_lines", cancel_response.json())
        self.assertIn("log_lines", detail_response.json())
        self.assertEqual(list_view.record.log_lines, ())
        self.assertEqual(
            detail_view.record.log_lines,
            ("stdout: Downloading content.",),
        )
        self.assertTrue(list_view.cancellable)
        self.assertEqual(
            list_view.cancellation_scope,
            NodeApiScope.APP_MANAGE,
        )
        self.assertIsNone(list_view.cancellation_app_name)
        self.assertFalse(cancelled_view.cancellable)
        self.assertEqual(cancelled_view.record.state, NodeOperationState.CANCEL_REQUESTED)
        self.assertEqual(cancel_requests, [(operation.operation_id, 42)])
        self.assertEqual(
            auth.access_requests,
            [
                (None, (NodeApiScope.OPERATIONS_READ,)),
                (None, (NodeApiScope.OPERATIONS_READ,)),
                (None, (NodeApiScope.APP_MANAGE,)),
                (None, (NodeApiScope.APP_MANAGE,)),
                (None, (NodeApiScope.APP_MANAGE,)),
            ],
        )
        self.assertEqual(auth.level_requests, [Power_Level.sudo] * 3)
        audit.assert_called_once_with(
            "operation.cancel_requested",
            actor_user_id=42,
            node_name="node-a",
            operation_id=operation.operation_id,
            operation_kind=NodeOperationKind.APP_INSTALL.value,
            required_level=Power_Level.sudo.name,
        )

    def test_app_scoped_operation_routes_authorize_and_enforce_the_app_target(self) -> None:
        operations = NodeOperationService()
        operation = operations.create(
            kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
            node_name="node-a",
            subject="Minecraft Alpha",
            requested_by_user_id=42,
            app_name="minecraft_alpha",
            progress=NodeOperationProgress(summary="Queued."),
        )
        cancellation_requests: list[tuple[str, int]] = []

        async def _cancel(operation_id: str, actor_user_id: int) -> None:
            cancellation_requests.append((operation_id, actor_user_id))
            operations.request_cancellation(operation_id=operation_id)

        operation_api = NodeOperationApiService(
            operations=operations,
            policies=(
                NodeOperationKindPolicy(
                    kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
                    kind_label="Mod metadata discovery",
                    read_scope=NodeApiScope.MODS_WRITE,
                    cancel_scope=NodeApiScope.MODS_WRITE,
                    required_level=Power_Level.sudo,
                    target_scope=NodeOperationTargetScope.APP,
                    cancellation_handler=_cancel,
                ),
            ),
        )
        app = FastAPI()
        auth = _RouteAuth()
        register_operation_routes(
            app,
            auth=auth,
            operation_api=operation_api,
            api_prefix="/api",
            http_exception=lambda status_code, detail: HTTPException(
                status_code=status_code,
                detail=detail,
            ),
            traffic_log=logging.getLogger(__name__),
        )

        async def _request_routes() -> tuple[Response, Response, Response, Response]:
            transport = ASGITransport(app=app)
            async with AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                query = "kind=mod_metadata_discovery&app_name=minecraft_alpha"
                list_response = await client.get(f"/api/operations?{query}")
                detail_response = await client.get(
                    f"/api/operations/{operation.operation_id}?{query}"
                )
                wrong_target_response = await client.get(
                    f"/api/operations/{operation.operation_id}?"
                    "kind=mod_metadata_discovery&app_name=factorio_alpha"
                )
                cancel_response = await client.post(
                    f"/api/operations/{operation.operation_id}/cancel?{query}",
                    json={},
                )
                return (
                    list_response,
                    detail_response,
                    wrong_target_response,
                    cancel_response,
                )

        with patch("node_api.operations_routes.audit_log"):
            (
                list_response,
                detail_response,
                wrong_target_response,
                cancel_response,
            ) = asyncio.run(_request_routes())

        self.assertEqual(list_response.status_code, 200)
        self.assertEqual(detail_response.status_code, 200)
        self.assertEqual(wrong_target_response.status_code, 404)
        self.assertEqual(cancel_response.status_code, 200)
        list_payload = list_response.json()["operations"]
        self.assertIsInstance(list_payload, list)
        assert isinstance(list_payload, list)
        self.assertTrue(list_payload)
        list_view = NodeOperationView.from_mapping(list_payload[0])
        self.assertEqual(list_view.cancellation_scope, NodeApiScope.MODS_WRITE)
        self.assertEqual(list_view.cancellation_app_name, "minecraft_alpha")
        self.assertEqual(cancellation_requests, [(operation.operation_id, 42)])
        self.assertEqual(
            auth.access_requests,
            [
                ("minecraft_alpha", (NodeApiScope.MODS_WRITE,)),
                ("minecraft_alpha", (NodeApiScope.MODS_WRITE,)),
                ("factorio_alpha", (NodeApiScope.MODS_WRITE,)),
                ("minecraft_alpha", (NodeApiScope.MODS_WRITE,)),
            ],
        )
        self.assertEqual(auth.level_requests, [Power_Level.sudo])

    def test_unfiltered_operation_routes_support_multiple_policies_with_one_read_scope(
        self,
    ) -> None:
        operations = NodeOperationService()

        async def _cancel(_: str, __: int) -> None:
            return None

        install = operations.create(
            kind=NodeOperationKind.APP_INSTALL,
            node_name="node-a",
            subject="Demo",
            requested_by_user_id=42,
            progress=NodeOperationProgress(summary="Queued."),
        )
        metadata = operations.create(
            kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
            node_name="node-a",
            subject="Minecraft Alpha",
            requested_by_user_id=42,
            app_name="minecraft_alpha",
            progress=NodeOperationProgress(summary="Queued."),
        )
        operation_api = NodeOperationApiService(
            operations=operations,
            policies=(
                NodeOperationKindPolicy(
                    kind=NodeOperationKind.APP_INSTALL,
                    kind_label="App install",
                    read_scope=NodeApiScope.APP_MANAGE,
                    cancel_scope=NodeApiScope.APP_MANAGE,
                    required_level=Power_Level.sudo,
                    cancellation_handler=_cancel,
                ),
                NodeOperationKindPolicy(
                    kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
                    kind_label="Mod metadata discovery",
                    read_scope=NodeApiScope.MODS_WRITE,
                    cancel_scope=NodeApiScope.MODS_WRITE,
                    required_level=Power_Level.sudo,
                    target_scope=NodeOperationTargetScope.APP,
                    cancellation_handler=_cancel,
                ),
            ),
        )
        app = FastAPI()
        auth = _RouteAuth()
        register_operation_routes(
            app,
            auth=auth,
            operation_api=operation_api,
            api_prefix="/api",
            http_exception=lambda status_code, detail: HTTPException(
                status_code=status_code,
                detail=detail,
            ),
            traffic_log=logging.getLogger(__name__),
        )

        async def _request_routes() -> tuple[Response, Response]:
            transport = ASGITransport(app=app)
            async with AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                return (
                    await client.get("/api/operations"),
                    await client.get(f"/api/operations/{metadata.operation_id}"),
                )

        list_response, detail_response = asyncio.run(_request_routes())

        self.assertEqual(list_response.status_code, 200)
        self.assertEqual(detail_response.status_code, 200)
        operations_payload = list_response.json()["operations"]
        self.assertIsInstance(operations_payload, list)
        assert isinstance(operations_payload, list)
        self.assertEqual(
            {payload["operation_id"] for payload in operations_payload},
            {install.operation_id, metadata.operation_id},
        )
        views_by_operation_id = {
            view.record.operation_id: view
            for view in (
                NodeOperationView.from_mapping(payload)
                for payload in operations_payload
            )
        }
        self.assertEqual(
            views_by_operation_id[install.operation_id].cancellation_scope,
            NodeApiScope.APP_MANAGE,
        )
        self.assertIsNone(
            views_by_operation_id[install.operation_id].cancellation_app_name
        )
        self.assertEqual(
            views_by_operation_id[metadata.operation_id].cancellation_scope,
            NodeApiScope.MODS_WRITE,
        )
        self.assertEqual(
            views_by_operation_id[metadata.operation_id].cancellation_app_name,
            "minecraft_alpha",
        )
        detail_view = NodeOperationView.from_mapping(detail_response.json())
        self.assertEqual(detail_view.record.operation_id, metadata.operation_id)
        self.assertEqual(detail_view.cancellation_scope, NodeApiScope.MODS_WRITE)
        self.assertEqual(detail_view.cancellation_app_name, "minecraft_alpha")
        self.assertEqual(
            auth.access_requests,
            [(None, (NodeApiScope.OPERATIONS_READ,))] * 2,
        )

    def test_reopening_marks_active_operations_interrupted_and_releases_resources(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir, ExitStack() as stack:
            database_path = Path(temp_dir) / "operations.sqlite3"
            first = NodeOperationService(database_path=database_path)
            stack.callback(first.close)
            operation = first.create(
                kind=NodeOperationKind.APP_INSTALL,
                node_name="node-a",
                subject="demo",
                requested_by_user_id=42,
                progress=NodeOperationProgress(summary="Queued."),
                resource_keys=("app-install-directory:/apps/demo",),
            )
            first.begin(
                operation_id=operation.operation_id,
                progress=NodeOperationProgress(
                    summary="Installing.", phase="installing"
                ),
            )

            reopened = NodeOperationService(database_path=database_path)
            stack.callback(reopened.close)
            recovered = reopened.get(operation.operation_id)
            successor = reopened.create(
                kind=NodeOperationKind.APP_INSTALL,
                node_name="node-a",
                subject="demo",
                requested_by_user_id=42,
                progress=NodeOperationProgress(summary="Queued."),
                resource_keys=("app-install-directory:/apps/demo",),
            )

        self.assertEqual(recovered.state, NodeOperationState.INTERRUPTED)
        self.assertFalse(recovered.active)
        self.assertNotEqual(successor.operation_id, operation.operation_id)

    def test_active_resource_conflicts_until_terminal_completion(self) -> None:
        operations = NodeOperationService()
        operation = operations.create(
            kind=NodeOperationKind.APP_INSTALL,
            node_name="node-a",
            subject="demo",
            requested_by_user_id=42,
            progress=NodeOperationProgress(summary="Queued."),
            resource_keys=("app-install-directory:/apps/demo",),
        )

        with self.assertRaises(NodeOperationResourceConflict):
            operations.create(
                kind=NodeOperationKind.APP_INSTALL,
                node_name="node-a",
                subject="demo",
                requested_by_user_id=42,
                progress=NodeOperationProgress(summary="Queued."),
                resource_keys=("app-install-directory:/apps/demo",),
            )

        operations.finish(
            operation_id=operation.operation_id,
            state=NodeOperationState.CANCELLED,
            summary="Install stopped.",
        )
        successor = operations.create(
            kind=NodeOperationKind.APP_INSTALL,
            node_name="node-a",
            subject="demo",
            requested_by_user_id=42,
            progress=NodeOperationProgress(summary="Queued."),
            resource_keys=("app-install-directory:/apps/demo",),
        )

        self.assertNotEqual(successor.operation_id, operation.operation_id)

    def test_database_history_pruning_keeps_recent_records_when_times_tie(self) -> None:
        with TemporaryDirectory() as temp_dir, ExitStack() as stack:
            operations = NodeOperationService(
                database_path=Path(temp_dir) / "operations.sqlite3",
                completed_history_limit=2,
                now_unix_ms=lambda: 1,
            )
            stack.callback(operations.close)
            operation_ids: list[str] = []
            for index in range(3):
                operation = operations.create(
                    kind=NodeOperationKind.APP_INSTALL,
                    node_name="node-a",
                    subject="demo",
                    requested_by_user_id=42,
                    progress=NodeOperationProgress(summary="Queued."),
                    resource_keys=(f"app-install-directory:/apps/demo-{index}",),
                )
                operation_ids.append(operation.operation_id)
                operations.finish(
                    operation_id=operation.operation_id,
                    state=NodeOperationState.SUCCEEDED,
                    summary="Installed.",
                )

            with self.assertRaises(LookupError):
                operations.get(operation_ids[0])
            self.assertEqual(
                {record.operation_id for record in operations.list_records()},
                set(operation_ids[1:]),
            )

    def test_request_cancellation_is_cooperative_and_retains_resources(self) -> None:
        async def _run() -> None:
            operations = NodeOperationService()
            operation = operations.create(
                kind=NodeOperationKind.APP_INSTALL,
                node_name="node-a",
                subject="demo",
                requested_by_user_id=42,
                progress=NodeOperationProgress(summary="Queued."),
                resource_keys=("app-install-directory:/apps/demo",),
            )
            executor_started = asyncio.Event()
            allow_executor_to_finish = asyncio.Event()

            async def _execute() -> None:
                operations.begin(
                    operation_id=operation.operation_id,
                    progress=NodeOperationProgress(summary="Installing."),
                )
                executor_started.set()
                await allow_executor_to_finish.wait()
                if operations.cancellation_requested(operation_id=operation.operation_id):
                    operations.finish(
                        operation_id=operation.operation_id,
                        state=NodeOperationState.CANCELLED,
                        summary="Install stopped.",
                    )
                    return
                operations.finish(
                    operation_id=operation.operation_id,
                    state=NodeOperationState.SUCCEEDED,
                    summary="Installed.",
                )

            task = asyncio.create_task(_execute())
            operations.track_task(operation_id=operation.operation_id, task=task)
            await executor_started.wait()
            operations.request_cancellation(operation_id=operation.operation_id)
            self.assertFalse(task.done())
            self.assertTrue(
                operations.cancellation_requested(operation_id=operation.operation_id)
            )
            with self.assertRaises(NodeOperationResourceConflict):
                operations.create(
                    kind=NodeOperationKind.APP_INSTALL,
                    node_name="node-a",
                    subject="demo",
                    requested_by_user_id=42,
                    progress=NodeOperationProgress(summary="Queued."),
                    resource_keys=("app-install-directory:/apps/demo",),
                )

            allow_executor_to_finish.set()
            await task
            self.assertEqual(
                operations.get(operation.operation_id).state,
                NodeOperationState.CANCELLED,
            )
            successor = operations.create(
                kind=NodeOperationKind.APP_INSTALL,
                node_name="node-a",
                subject="demo",
                requested_by_user_id=42,
                progress=NodeOperationProgress(summary="Queued."),
                resource_keys=("app-install-directory:/apps/demo",),
            )
            self.assertNotEqual(successor.operation_id, operation.operation_id)

        asyncio.run(_run())

    def test_hard_cancellation_interrupts_a_tracked_task_once(self) -> None:
        async def _run() -> None:
            operations = NodeOperationService()
            operation = operations.create(
                kind=NodeOperationKind.APP_INSTALL,
                node_name="node-a",
                subject="demo",
                requested_by_user_id=42,
                progress=NodeOperationProgress(summary="Queued."),
                resource_keys=("app-install-directory:/apps/demo",),
            )
            executor_started = asyncio.Event()
            executor_cleaned_up = asyncio.Event()

            async def _execute() -> None:
                operations.begin(
                    operation_id=operation.operation_id,
                    progress=NodeOperationProgress(summary="Installing."),
                )
                executor_started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    executor_cleaned_up.set()

            task = asyncio.create_task(_execute())
            operations.track_task(operation_id=operation.operation_id, task=task)
            await executor_started.wait()
            requested = operations.hard_cancel(operation_id=operation.operation_id)
            self.assertEqual(requested.state, NodeOperationState.CANCEL_REQUESTED)
            with self.assertRaises(NodeOperationResourceConflict):
                operations.create(
                    kind=NodeOperationKind.APP_INSTALL,
                    node_name="node-a",
                    subject="demo",
                    requested_by_user_id=42,
                    progress=NodeOperationProgress(summary="Queued."),
                    resource_keys=("app-install-directory:/apps/demo",),
                )

            with suppress(asyncio.CancelledError):
                await task
            await asyncio.sleep(0)
            self.assertTrue(executor_cleaned_up.is_set())
            self.assertEqual(
                operations.get(operation.operation_id).state,
                NodeOperationState.CANCELLED,
            )
            successor = operations.create(
                kind=NodeOperationKind.APP_INSTALL,
                node_name="node-a",
                subject="demo",
                requested_by_user_id=42,
                progress=NodeOperationProgress(summary="Queued."),
                resource_keys=("app-install-directory:/apps/demo",),
            )
            self.assertNotEqual(successor.operation_id, operation.operation_id)

        asyncio.run(_run())

    def test_terminal_completion_wins_a_hard_cancellation_race(self) -> None:
        async def _run() -> NodeOperationState:
            operations = NodeOperationService()
            operation = operations.create(
                kind=NodeOperationKind.APP_INSTALL,
                node_name="node-a",
                subject="demo",
                requested_by_user_id=42,
                progress=NodeOperationProgress(summary="Queued."),
            )
            executor_started = asyncio.Event()
            allow_executor_to_finish = asyncio.Event()

            async def _execute() -> None:
                operations.begin(
                    operation_id=operation.operation_id,
                    progress=NodeOperationProgress(summary="Installing."),
                )
                executor_started.set()
                await allow_executor_to_finish.wait()

            task = asyncio.create_task(_execute())
            operations.track_task(operation_id=operation.operation_id, task=task)
            await executor_started.wait()
            operations.hard_cancel(operation_id=operation.operation_id)
            operations.finish(
                operation_id=operation.operation_id,
                state=NodeOperationState.SUCCEEDED,
                summary="Installed.",
            )
            await asyncio.sleep(0)
            self.assertFalse(task.done())

            allow_executor_to_finish.set()
            await task
            return operations.get(operation.operation_id).state

        self.assertEqual(asyncio.run(_run()), NodeOperationState.SUCCEEDED)

    def test_cancellation_before_executor_start_is_finished_cooperatively(self) -> None:
        async def _run() -> NodeOperationState:
            operations = NodeOperationService()
            operation = operations.create(
                kind=NodeOperationKind.APP_INSTALL,
                node_name="node-a",
                subject="demo",
                requested_by_user_id=42,
                progress=NodeOperationProgress(summary="Queued."),
            )

            async def _execute() -> None:
                operations.begin(
                    operation_id=operation.operation_id,
                    progress=NodeOperationProgress(summary="Installing."),
                )
                if operations.cancellation_requested(operation_id=operation.operation_id):
                    operations.finish(
                        operation_id=operation.operation_id,
                        state=NodeOperationState.CANCELLED,
                        summary="Install stopped.",
                    )

            task = asyncio.create_task(_execute())
            operations.track_task(operation_id=operation.operation_id, task=task)
            operations.request_cancellation(operation_id=operation.operation_id)
            await task
            return operations.get(operation.operation_id).state

        self.assertEqual(asyncio.run(_run()), NodeOperationState.CANCELLED)

    def test_close_releases_the_database_and_allows_lazy_reopening(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "operations.sqlite3"
            with closing(NodeOperationService(database_path=path)) as operations:
                self.assertEqual(operations.list_records(), ())
                operations.close()
                operations.close()
                path.rename(path.with_suffix(".old"))
                operations.cancel_pending()
                operations.hard_cancel_pending()
                self.assertFalse(path.exists())
                self.assertEqual(operations.list_records(), ())
                self.assertTrue(path.is_file())

    def test_fresh_database_creation_uses_current_schema_version(self) -> None:
        with TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "operations.sqlite3"
            with closing(NodeOperationService(database_path=database_path)) as operations:
                self.assertEqual(operations.list_records(), ())

            with _connect_database(database_path) as database:
                version = database.execute("PRAGMA user_version").fetchone()
                table_rows = database.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()

        self.assertEqual(version, (3,))
        self.assertEqual(
            {row[0] for row in table_rows},
            {
                "node_operations",
                "node_operation_logs",
                "node_operation_resources",
                "node_operation_results",
            },
        )

    def test_reopening_current_schema_preserves_its_version(self) -> None:
        with TemporaryDirectory() as temp_dir, ExitStack() as stack:
            database_path = Path(temp_dir) / "operations.sqlite3"
            first = NodeOperationService(database_path=database_path)
            stack.callback(first.close)
            operation = first.create(
                kind=NodeOperationKind.APP_INSTALL,
                node_name="node-a",
                subject="demo",
                requested_by_user_id=42,
                progress=NodeOperationProgress(summary="Queued."),
            )
            first.finish(
                operation_id=operation.operation_id,
                state=NodeOperationState.SUCCEEDED,
                summary="Installed.",
            )

            reopened = NodeOperationService(database_path=database_path)
            stack.callback(reopened.close)
            self.assertEqual(
                reopened.get(operation.operation_id).state,
                NodeOperationState.SUCCEEDED,
            )
            with _connect_database(database_path) as database:
                version = database.execute("PRAGMA user_version").fetchone()

        self.assertEqual(version, (3,))

    def test_version_zero_database_is_upgraded_to_current_schema_version(self) -> None:
        with TemporaryDirectory() as temp_dir, ExitStack() as stack:
            database_path = Path(temp_dir) / "operations.sqlite3"
            with _connect_database(database_path) as database:
                database.execute("CREATE TABLE legacy_marker (value TEXT NOT NULL)")
                database.execute("INSERT INTO legacy_marker (value) VALUES ('kept')")
                database.execute("PRAGMA user_version = 0")

            operations = NodeOperationService(database_path=database_path)
            stack.callback(operations.close)
            operation = operations.create(
                kind=NodeOperationKind.APP_INSTALL,
                node_name="node-a",
                subject="demo",
                requested_by_user_id=42,
                progress=NodeOperationProgress(summary="Queued."),
            )
            self.assertEqual(operations.get(operation.operation_id).state, NodeOperationState.QUEUED)
            with _connect_database(database_path) as database:
                version = database.execute("PRAGMA user_version").fetchone()
                marker = database.execute("SELECT value FROM legacy_marker").fetchone()
                table_rows = database.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()

        self.assertEqual(version, (3,))
        self.assertEqual(marker, ("kept",))
        self.assertTrue(
            {
                "node_operations",
                "node_operation_logs",
                "node_operation_resources",
                "node_operation_results",
            }
            <= {row[0] for row in table_rows}
        )

    def test_version_one_database_upgrades_existing_records_to_current_version(self) -> None:
        with TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "operations.sqlite3"
            with _connect_database(database_path) as database:
                database.execute(
                    """
                    CREATE TABLE node_operations (
                        operation_id TEXT PRIMARY KEY,
                        kind TEXT NOT NULL,
                        node_name TEXT NOT NULL,
                        subject TEXT NOT NULL,
                        requested_by_user_id INTEGER,
                        state TEXT NOT NULL,
                        summary TEXT NOT NULL,
                        phase TEXT,
                        result_reference TEXT,
                        detail TEXT,
                        progress_percent REAL,
                        created_at_unix_ms INTEGER NOT NULL,
                        started_at_unix_ms INTEGER,
                        finished_at_unix_ms INTEGER
                    )
                    """
                )
                database.execute(
                    """
                    CREATE TABLE node_operation_logs (
                        operation_id TEXT NOT NULL REFERENCES node_operations(operation_id) ON DELETE CASCADE,
                        sequence INTEGER NOT NULL,
                        line TEXT NOT NULL,
                        PRIMARY KEY (operation_id, sequence)
                    )
                    """
                )
                database.execute(
                    """
                    CREATE TABLE node_operation_resources (
                        resource_key TEXT PRIMARY KEY,
                        operation_id TEXT NOT NULL REFERENCES node_operations(operation_id) ON DELETE CASCADE
                    )
                    """
                )
                database.execute(
                    """
                    INSERT INTO node_operations (
                        operation_id, kind, node_name, subject, requested_by_user_id,
                        state, summary, phase, result_reference, detail, progress_percent,
                        created_at_unix_ms, started_at_unix_ms, finished_at_unix_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "legacy-operation",
                        NodeOperationKind.APP_INSTALL.value,
                        "node-a",
                        "demo",
                        42,
                        NodeOperationState.SUCCEEDED.value,
                        "Installed.",
                        None,
                        "demo_alpha",
                        None,
                        100.0,
                        1,
                        1,
                        2,
                    ),
                )
                database.execute("PRAGMA user_version = 1")

            with closing(NodeOperationService(database_path=database_path)) as operations:
                record = operations.get("legacy-operation")
            with _connect_database(database_path) as database:
                version = database.execute("PRAGMA user_version").fetchone()
                columns = tuple(
                    row[1]
                    for row in database.execute("PRAGMA table_info(node_operations)")
                )

        self.assertEqual(record.app_name, None)
        self.assertEqual(version, (3,))
        self.assertIn("app_name", columns)
        self.assertIn("detail_revision", columns)
        self.assertEqual(record.detail_revision, 0)

    def test_failed_database_migration_rolls_back(self) -> None:
        with TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "operations.sqlite3"
            with _connect_database(database_path) as database:
                database.execute(
                    "CREATE TABLE node_operations (operation_id TEXT PRIMARY KEY)"
                )
                database.execute("PRAGMA user_version = 0")

            with self.assertRaises(sqlite3.OperationalError):
                NodeOperationService(database_path=database_path).list_records()

            with _connect_database(database_path) as database:
                version = database.execute("PRAGMA user_version").fetchone()
                table_rows = database.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()

        self.assertEqual(version, (0,))
        self.assertEqual(table_rows, [("node_operations",)])

    def test_newer_database_schema_version_is_rejected_without_changes(self) -> None:
        with TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "operations.sqlite3"
            with _connect_database(database_path) as database:
                database.execute("CREATE TABLE future_marker (value TEXT NOT NULL)")
                database.execute("PRAGMA user_version = 4")

            with self.assertRaises(NodeOperationSchemaVersionError) as raised:
                NodeOperationService(database_path=database_path).list_records()

            with _connect_database(database_path) as database:
                version = database.execute("PRAGMA user_version").fetchone()
                table_rows = database.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()

        self.assertEqual(raised.exception.database_version, 4)
        self.assertEqual(raised.exception.supported_version, 3)
        self.assertEqual(version, (4,))
        self.assertEqual(table_rows, [("future_marker",)])


if __name__ == "__main__":
    unittest.main()
