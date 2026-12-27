from __future__ import annotations

from functools import partial
from typing import cast
from unittest.mock import MagicMock, Mock, patch

from nicegui.elements.checkbox import Checkbox

from checks.mod_page_helpers import mod_entry, page_context
from node_api.mod import NodeModMutationAction
from web_dash.mod_browser import ModBrowser
from checks.legacy_dashboard import LegacyDashboard as ModWebService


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
