from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from nicegui import ui
from nicegui.events import GenericEventArguments

from _security import Power_Level
from apps._config import ModType
from checks.mod_page_helpers import mod_entry, native_ui_client, page_context
from node_api.mod import NodeModMutationAction, NodeModUploadComponent, NodeModUploadPreview
from web_dash.mod_browser import ModBrowser
from web_dash.mod_info import ModInfoDialog
from web_dash.mod_upload_controls import ModUploadControls
from web_dash.nicegui_protocols import _cast_mod_web_route_ui
from checks.legacy_dashboard import LegacyDashboard as ModWebService


def test_upload_selection_explicitly_authorises_only_selected_replacements() -> None:
    async def check() -> None:
        with native_ui_client() as client:
            service = ModWebService()
            page = page_context(_cast_mod_web_route_ui(ui), app_scope="sevendays")
            with patch.object(service, "_user_has_level", return_value=True):
                controls = ModUploadControls(page=page, services=service)
            preview = NodeModUploadPreview(
                upload_id="a" * 32, expires_at=datetime.now(timezone.utc) + timedelta(minutes=30),
                components=(
                    NodeModUploadComponent(name="New", size_bytes=1, status="new"),
                    NodeModUploadComponent(name="Changed", size_bytes=1, status="update", installed_version="1", version="2"),
                    NodeModUploadComponent(name="Installed", size_bytes=1, status="existing"),
                    NodeModUploadComponent(name="Skipped", size_bytes=1, status="existing"),
                    NodeModUploadComponent(name="Protected", size_bytes=1, status="protected"),
                ),
            )
            with (
                patch("web_dash.mod_upload_controls.show_mod_upload_preview", new_callable=AsyncMock) as show,
                patch.object(service, "_remote_node_link"),
                patch.object(service, "_remote_json_async", new=AsyncMock(return_value={"message": "Installed selected mods."})) as remote,
                patch.object(service, "_guarded_reload"),
                patch.object(ui, "notify"),
            ):
                await controls.direct_upload_inspected(GenericEventArguments(
                    sender=ui.element(), client=client, args=preview.model_dump_json(),
                ))
                apply = show.call_args.kwargs["apply"]
                await apply(("New", "Changed", "Installed"))
                remote.assert_awaited_once()
                assert remote.call_args.kwargs["json_payload"] == {
                    "names": ["New", "Changed", "Installed"],
                    "replace_names": ["Changed", "Installed"],
                }

    asyncio.run(check())


@pytest.mark.parametrize("level", [Power_Level.admin, Power_Level.sudo])
def test_yukibot_mod_details_restrict_inclusion_to_sudo(level: Power_Level) -> None:
    async def check() -> None:
        with native_ui_client():
            entry = mod_entry(name="zzzz_Yukibot_BagTimers", mod_type=ModType.YUKIBOT)
            service = ModWebService()
            page = page_context(_cast_mod_web_route_ui(ui), (entry,), app_scope="sevendays")
            with patch.object(service, "_user_has_level", side_effect=lambda _user, required: level >= required):
                dialog = ModInfoDialog(page=page, entry=entry, services=service)
            if level is Power_Level.sudo:
                assert dialog.mod_type_select.value == ModType.YUKIBOT.value
                assert not dialog.mod_type_select.enabled
                assert not dialog.client_pack_included_checkbox.value
                dialog.client_pack_included_checkbox.set_value(True)
                with (
                    patch.object(service, "_update_mod_properties", new_callable=AsyncMock) as save,
                    patch.object(service, "_guarded_reload"),
                ):
                    await dialog._save_properties()
                assert save.call_args.kwargs["client_pack"].included_in_client
                assert save.call_args.kwargs["mod_type"] is ModType.YUKIBOT
            else:
                assert not hasattr(dialog, "client_pack_included_checkbox")

    asyncio.run(check())


def test_download_uses_the_requested_selection_snapshot() -> None:
    async def check() -> None:
        with native_ui_client():
            entries = tuple(mod_entry(name=f"mod-{index}.jar") for index in range(3))
            service = ModWebService()
            browser = ModBrowser(
                page=page_context(_cast_mod_web_route_ui(ui), entries), services=service
            )
            browser.selected_mod_ids.update(entry.id for entry in entries)
            with patch.object(
                service, "_start_download", new_callable=AsyncMock
            ) as download:
                await browser.download_selected_mods(
                    tuple(entry.id for entry in entries[:2])
                )
            query = parse_qs(urlsplit(download.call_args.kwargs["url"]).query)
            assert query["excluded_only"] == ["true"]
            assert query["mod_name"] == [entries[2].name]

    asyncio.run(check())


def test_partial_mod_deletion_refreshes_and_keeps_only_unfinished_selection() -> None:
    async def check() -> None:
        with native_ui_client():
            entries = tuple(mod_entry(name=f"mod-{index}.jar") for index in range(3))
            service = ModWebService()
            with patch.object(
                service,
                "_available_mod_actions",
                return_value=(NodeModMutationAction.DELETE,),
            ):
                browser = ModBrowser(
                    page=page_context(_cast_mod_web_route_ui(ui), entries),
                    services=service,
                )
            browser.selected_mod_ids.update(entry.id for entry in entries)
            with (
                patch.object(
                    service,
                    "_mutate_mod",
                    new=AsyncMock(side_effect=[None, RuntimeError("Unavailable")]),
                ) as mutate,
                patch.object(service, "_guarded_reload") as reload_page,
                patch.object(ui, "notify") as notify,
            ):
                await browser._delete_selected()
            assert mutate.await_count == 2
            assert browser.selected_mod_ids == {entry.id for entry in entries[1:]}
            reload_page.assert_called_once_with(ui=ui)
            assert "Deleted 1 of 3 mods" in notify.call_args.args[0]

    asyncio.run(check())
