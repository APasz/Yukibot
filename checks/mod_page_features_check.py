from __future__ import annotations

import asyncio
from dataclasses import replace
from functools import partial
from typing import cast
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from nicegui.elements.checkbox import Checkbox

from checks.mod_page_helpers import mod_entry, page_context
from node_api.mod import NodeModMutationAction
from web_dash.mod_browser import ModBrowser
from web_dash.mod_client_pack import ClientPackPanel
from web_dash.service import ModWebService


@pytest.mark.parametrize("manual_changelog", ["", "Adjusted server settings."])
def test_names_changes_can_be_published_without_a_manual_changelog(manual_changelog: str) -> None:
    service = ModWebService()
    notify = Mock()
    ui = MagicMock(notify=notify)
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
    notify.assert_called_once_with("Published client pack.", type="positive")


def test_bulk_selection_batches_checkbox_events_and_preserves_page_order() -> None:
    entries = tuple(mod_entry(name=f"mod-{index}.jar") for index in range(80))
    service = ModWebService()

    def refreshable[T](function: T) -> T:
        return function

    ui = MagicMock(refreshable=refreshable)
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
        checkbox = Mock(spec=Checkbox, set_value=Mock(side_effect=partial(browser.set_selected, entry.id)))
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
