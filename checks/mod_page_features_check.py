from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import cast
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from nicegui.elements.card import Card
from nicegui.elements.checkbox import Checkbox

from checks.mod_page_helpers import mod_entry, page_context
from node_api.mod import NodeModMutationAction
from node_api.operation_service import NodeOperationView
from node_api.operations import (
    NodeOperationKind,
    NodeOperationRecord,
    NodeOperationState,
)
from node_auth import NodeApiScope
from web_dash.mod_browser import ModBrowser
from web_dash.mod_client_pack import ClientPackPanel
from web_dash.mod_metadata import ModMetadataPanel
from web_dash.service import ModWebService


@pytest.mark.parametrize("manual_changelog", ["", "Adjusted server settings."])
def test_names_changes_can_be_published_without_a_manual_changelog(manual_changelog: str) -> None:
    service = ModWebService()
    ui = MagicMock()
    page = page_context(ui)
    automated_changelog = "Updated names lists:\n- Eko’s Familiar Foes · Zombies and animals"
    page = replace(page, model=replace(
        page.model,
        client_pack_changelog=manual_changelog,
        client_pack_automated_changelog=automated_changelog,
    ))
    panel = ClientPackPanel(page=page, services=service)
    remote_json = AsyncMock(return_value={"message": "Published client pack."})
    with (
        patch.object(panel, "persist_client_pack_configuration", new_callable=AsyncMock),
        patch.object(service, "_remote_node_link", return_value=Mock()),
        patch.object(service, "_remote_json_async", new=remote_json),
        patch.object(service._backend, "clear_client_pack_changelog_draft"),
        patch.object(service, "_guarded_reload"),
    ):
        asyncio.run(panel._publish_client_pack_configuration())
    remote_json.assert_awaited_once()
    assert remote_json.call_args.kwargs["json_payload"] == {
        "changelog": f"{manual_changelog}\n\n{automated_changelog}" if manual_changelog else automated_changelog,
    }
    ui.notify.assert_called_once_with("Published client pack.", type="positive")


def running_operation() -> NodeOperationView:
    return NodeOperationView(
        record=NodeOperationRecord(
            operation_id="metadata-operation",
            kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
            node_name="test-node",
            app_name="minecraft_alpha",
            subject="Mods",
            state=NodeOperationState.RUNNING,
            summary="Checking mods",
            requested_by_user_id=42,
            created_at_unix_ms=1,
        ),
        kind_label="Metadata discovery",
        cancellable=True,
        cancellation_scope=NodeApiScope.MODS_WRITE,
        cancellation_app_name="minecraft_alpha",
    )


def test_bulk_selection_batches_checkbox_events_and_preserves_page_order() -> None:
    entries = tuple(mod_entry(name=f"mod-{index}.jar") for index in range(80))
    service = ModWebService()
    ui = MagicMock()
    ui.refreshable.side_effect = lambda function: function
    with (
        patch.object(service, "_user_has_level", return_value=True),
        patch.object(
            service,
            "_available_mod_actions",
            return_value=(NodeModMutationAction.DELETE,),
        ),
    ):
        browser = ModBrowser(page=page_context(ui, entries), services=service)
    for entry in entries[::2]:
        checkbox = Mock(spec=Checkbox)
        checkbox.set_value.side_effect = lambda selected, mod_id=entry.id: (
            browser.set_selected(mod_id, selected)
        )
        browser.checkboxes[entry.id] = cast(Checkbox, checkbox)

    with patch.object(browser, "update_count") as update_count:
        browser.select_all()
        update_count.assert_called_once_with()
        assert browser.selected_downloadable_mod_ids_in_page_order() == tuple(
            entry.id for entry in entries
        )
        assert browser.selected_deletable_mod_ids_in_page_order() == tuple(
            entry.id for entry in entries
        )
        browser.clear_selection()
        assert update_count.call_count == 2
    assert not browser.selected_mod_ids
    for checkbox in browser.checkboxes.values():
        cast(Mock, checkbox.set_value).assert_any_call(True)
        cast(Mock, checkbox.set_value).assert_any_call(False)


def test_metadata_status_stays_hidden_during_selection() -> None:
    service = ModWebService()
    panel = ModMetadataPanel(page=page_context(MagicMock()), services=service)
    button = MagicMock()
    panel.metadata_status_button = button
    panel.set_selection_mode(True)
    panel.set_metadata_status("Checking mods", running=True)
    button.set_visibility.assert_called_with(False)
    panel.set_selection_mode(False)
    button.set_visibility.assert_called_with(True)
    panel.close()


def test_page_cleanup_stops_observation_without_cancelling_the_node_operation() -> None:
    async def check() -> None:
        service = ModWebService()
        ui = MagicMock()
        polling = asyncio.Event()
        stopped = asyncio.Event()

        async def poll(**_kwargs: object) -> NodeOperationView:
            polling.set()
            try:
                await asyncio.Future[None]()
            finally:
                stopped.set()
            raise AssertionError("The pending poll must be cancelled.")

        on_succeeded = AsyncMock()
        with (
            patch.object(service, "_register_client_cleanup") as register_cleanup,
            patch.object(
                service, "_node_operation", side_effect=poll
            ) as node_operation,
            patch.object(
                service, "_cancel_node_operation", new_callable=AsyncMock
            ) as cancel_operation,
            patch("web_dash.mod_metadata._BULK_METADATA_OPERATION_POLL_SECONDS", 0.0),
        ):
            panel = ModMetadataPanel(page=page_context(ui), services=service)
            panel.metadata_ui_container = cast(Card, MagicMock())
            panel.run_metadata_operation(
                kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
                start=None,
                initial_operation=running_operation(),
                on_succeeded=on_succeeded,
            )
            task = panel.metadata_operation_task
            assert task is not None
            await asyncio.wait_for(polling.wait(), timeout=1)
            register_cleanup.call_args.kwargs["cleanup"]()
            panel.close()
            await asyncio.wait_for(task, timeout=1)
            assert stopped.is_set()
            assert panel.metadata_operation_task is None
            node_operation.assert_awaited_once()
            cancel_operation.assert_not_awaited()
            on_succeeded.assert_not_awaited()

    asyncio.run(check())


def test_closed_metadata_page_cannot_start_an_operation() -> None:
    async def check() -> None:
        panel = ModMetadataPanel(
            page=page_context(MagicMock()), services=ModWebService()
        )
        panel.close()
        starter = AsyncMock(return_value=running_operation())
        with pytest.raises(RuntimeError, match="closed"):
            panel.start_metadata_operation(
                kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
                start=starter,
                on_succeeded=AsyncMock(),
            )
        starter.assert_not_awaited()

    asyncio.run(check())


def test_metadata_cleanup_before_observation_starts_clears_operation_state() -> None:
    async def check() -> None:
        panel = ModMetadataPanel(
            page=page_context(MagicMock()), services=ModWebService()
        )
        panel.metadata_ui_container = cast(Card, MagicMock())
        panel.run_metadata_operation(
            kind=NodeOperationKind.MOD_METADATA_DISCOVERY,
            start=None,
            initial_operation=running_operation(),
            on_succeeded=AsyncMock(),
        )
        task = panel.metadata_operation_task
        assert task is not None
        panel.close()
        await asyncio.gather(task, return_exceptions=True)
        assert panel.metadata_operation_task is None
        assert panel.metadata_operation_id is None
        assert panel.metadata_operation_kind is None

    asyncio.run(check())


def test_late_cancellation_failure_does_not_reset_a_new_operation() -> None:
    async def check() -> None:
        service = ModWebService()
        panel = ModMetadataPanel(page=page_context(MagicMock()), services=service)
        panel.metadata_ui_container = cast(Card, MagicMock())
        first = running_operation()
        second = replace(first, record=replace(first.record, operation_id="second"))
        finish_first = asyncio.Event()
        cancel_started = asyncio.Event()
        fail_first_cancel = asyncio.Event()

        async def poll(*, operation_id: str, **_kwargs: object) -> NodeOperationView:
            if operation_id == first.record.operation_id:
                await finish_first.wait()
                return replace(
                    first,
                    record=replace(
                        first.record,
                        state=NodeOperationState.SUCCEEDED,
                        finished_at_unix_ms=2,
                    ),
                )
            await asyncio.Future[None]()
            raise AssertionError("The new observer must be cancelled during cleanup.")

        async def cancel(*, operation_id: str, **_kwargs: object) -> None:
            if operation_id == first.record.operation_id:
                cancel_started.set()
                await fail_first_cancel.wait()
                raise RuntimeError("Old cancellation failed")
            await asyncio.Future[None]()

        with (
            patch.object(service, "_node_operation", new=AsyncMock(side_effect=poll)),
            patch.object(
                service, "_cancel_node_operation", new=AsyncMock(side_effect=cancel)
            ),
            patch("web_dash.mod_metadata._BULK_METADATA_OPERATION_POLL_SECONDS", 0.0),
        ):
            try:
                panel.run_metadata_operation(
                    kind=first.record.kind,
                    start=None,
                    initial_operation=first,
                    on_succeeded=AsyncMock(),
                )
                first_task = panel.metadata_operation_task
                assert first_task is not None
                await asyncio.sleep(0)
                panel.cancel_metadata_operation()
                await asyncio.wait_for(cancel_started.wait(), timeout=1)
                cancel_task = next(
                    task for task in panel._tasks if task is not first_task
                )
                finish_first.set()
                await asyncio.wait_for(first_task, timeout=1)
                panel.run_metadata_operation(
                    kind=second.record.kind,
                    start=None,
                    initial_operation=second,
                    on_succeeded=AsyncMock(),
                )
                await asyncio.sleep(0)
                panel.cancel_metadata_operation()
                assert panel.metadata_cancel_requested
                fail_first_cancel.set()
                await asyncio.wait_for(cancel_task, timeout=1)
                assert panel.metadata_cancel_requested
                assert panel.metadata_active_status == "Cancelling…"
                cast(MagicMock, panel.page.ui.notify).assert_not_called()
            finally:
                tasks = tuple(panel._tasks)
                panel.close()
                await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(check())
