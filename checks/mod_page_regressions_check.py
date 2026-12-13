from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Literal
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from nicegui import ui
from nicegui.events import GenericEventArguments

from _security import Power_Level
from apps._config import ClientPackConfig, ClientPackPolicy, ModType
from apps.factorio.node_api import (
    NodeModDependencyEntry,
    NodeModDependencyResolutionResult,
    NodeModPortalVersionList,
    NodeModUpdateCheckResult,
    NodeModUpdateStatus,
)
from checks.mod_page_helpers import mod_entry, native_ui_client, page_context
from node_api.mod import NodeModMutationAction, NodeModUploadComponent, NodeModUploadPreview
from web_dash.mod_browser import ModBrowser
from web_dash.mod_client_pack import ClientPackPanel
from web_dash.mod_info import ModInfoDialog
from web_dash.mod_upload_controls import ModUploadControls
from web_dash.nicegui_protocols import _cast_mod_web_route_ui
from web_dash.service import ModWebService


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


def test_client_pack_policy_editor_preserves_yukibot_inclusion_and_choice_groups() -> None:
    async def check() -> None:
        with native_ui_client():
            entries = tuple(
                mod_entry(
                    name=mod_type.value, mod_type=mod_type,
                    client_pack=ClientPackConfig(
                        included_in_client=True, policy=ClientPackPolicy.ALTERNATIVE,
                        choice_group="group", default_choice=mod_type is ModType.YUKIBOT,
                    ),
                )
                for mod_type in (ModType.YUKIBOT, ModType.REGULAR)
            )
            service = ModWebService()
            with patch.object(service, "_user_has_level", side_effect=lambda _user, required: Power_Level.admin >= required):
                panel = ClientPackPanel(
                    page=page_context(_cast_mod_web_route_ui(ui), entries), services=service,
                )
                panel.ensure_client_pack_config_dialog()
            assert len(panel.client_pack_configuration_updates()) == 2
            assert all(config.included_in_client for _entry, config in panel.client_pack_configuration_updates())

    asyncio.run(check())


def test_client_pack_default_survives_another_configuration_edit() -> None:
    async def check() -> None:
        with native_ui_client() as client:
            entries = tuple(
                mod_entry(
                    name=name,
                    client_pack=ClientPackConfig(
                        policy=ClientPackPolicy.ALTERNATIVE,
                        choice_group="group",
                        default_choice=index == 0,
                    ),
                )
                for index, name in enumerate(("alpha.jar", "bravo.jar"))
            )
            service = ModWebService()
            with patch.object(service, "_user_has_level", return_value=True):
                panel = ClientPackPanel(
                    page=page_context(_cast_mod_web_route_ui(ui), entries),
                    services=service,
                )
                panel.ensure_client_pack_config_dialog()
            selection = panel.config_default_selects["group"]
            selection.set_value(entries[1].id)
            group_input = panel.config_group_inputs[entries[0].id]
            listener = next(
                listener
                for listener in group_input._event_listeners.values()
                if listener.type == "update:modelValue"
            )
            assert listener.handler is not None
            listener.handler(
                GenericEventArguments(sender=group_input, client=client, args="group")
            )

            async def refreshed() -> None:
                while panel.config_default_selects["group"] is selection:
                    await asyncio.sleep(0)

            await asyncio.wait_for(refreshed(), timeout=1)
            assert panel.config_default_selects["group"].value == entries[1].id
            updates = dict(
                (entry.id, config)
                for entry, config in panel.client_pack_configuration_updates()
            )
            assert updates[entries[1].id].default_choice
            assert not updates[entries[0].id].default_choice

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


def test_removing_the_mod_section_stops_inflight_update_checks() -> None:
    async def check() -> None:
        with native_ui_client() as client:
            service = ModWebService()
            with patch.object(service, "_user_has_level", return_value=False):
                browser = ModBrowser(
                    page=page_context(
                        _cast_mod_web_route_ui(ui), (mod_entry(name="alpha.jar"),)
                    ),
                    services=service,
                )
                browser.render()
            started = asyncio.Event()

            async def pending(**_kwargs: object) -> None:
                started.set()
                await asyncio.Future[None]()

            async def run() -> None:
                with client:
                    await browser.check_all_mod_updates()

            with patch.object(
                service, "_check_all_mod_updates", new=AsyncMock(side_effect=pending)
            ):
                task = asyncio.create_task(run())
                await asyncio.wait_for(started.wait(), timeout=1)
                assert browser.metadata.metadata_ui_container is not None
                browser.metadata.metadata_ui_container.delete()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, timeout=1)
                assert not browser.checking_all_mod_updates

    asyncio.run(check())


@pytest.mark.parametrize("lookup", ["versions", "dependencies"])
@pytest.mark.parametrize("failed", [False, True])
@pytest.mark.parametrize("invalidation", ["url", "version", "reopen", "delete"])
def test_factorio_link_lookup_discards_obsolete_results(
    lookup: Literal["versions", "dependencies"],
    failed: bool,
    invalidation: Literal["url", "version", "reopen", "delete"],
) -> None:
    async def check() -> None:
        with native_ui_client():
            service = ModWebService()
            page = page_context(_cast_mod_web_route_ui(ui), app_scope="factorio")
            with patch.object(service, "_user_has_level", return_value=True):
                controls = ModUploadControls(page=page, services=service)
                controls.render_dialogs()
            assert controls.mod_link_input is not None
            old_url = "https://mods.factorio.com/mod/alpha"
            controls.mod_link_input.set_value(old_url)
            started = asyncio.Event()
            release = asyncio.Event()

            async def response(
                **_kwargs: object,
            ) -> NodeModPortalVersionList | NodeModDependencyResolutionResult:
                started.set()
                await release.wait()
                if failed:
                    raise RuntimeError("Old request failed")
                if lookup == "versions":
                    return NodeModPortalVersionList(
                        app_name=page.model.app_name,
                        app_friendly=page.model.app_friendly,
                        node=page.model.node_name,
                        url=old_url,
                        game_version="2.0",
                        versions=(),
                    )
                return NodeModDependencyResolutionResult(
                    app_name=page.model.app_name,
                    app_friendly=page.model.app_friendly,
                    node=page.model.node_name,
                    url=old_url,
                    root_mod_id="alpha",
                    dependencies=(
                        NodeModDependencyEntry(
                            mod_id="alpha",
                            title="Alpha",
                            page_url=old_url,
                            version="1.0",
                            file_name="alpha.zip",
                            parent_mod_ids=(),
                            dependency_mod_ids=(),
                            selected_by_default=True,
                            installed=False,
                            is_root=True,
                        ),
                    ),
                )

            method_name = (
                "_mod_link_versions" if lookup == "versions" else "_resolve_mod_link"
            )
            with (
                patch.object(service, method_name, new=AsyncMock(side_effect=response)),
                patch.object(ui, "notify") as notify,
            ):
                operation = (
                    controls._load_mod_link_versions
                    if lookup == "versions"
                    else controls._resolve_mod_link_from_dialog
                )
                task = asyncio.create_task(operation())
                await asyncio.wait_for(started.wait(), timeout=1)
                match invalidation:
                    case "url":
                        controls.mod_link_input.set_value(
                            "https://mods.factorio.com/mod/bravo"
                        )
                        controls.reset_mod_link_url_state()
                        controls.mod_link_input.set_value(old_url)
                        controls.reset_mod_link_url_state()
                    case "version":
                        assert controls.mod_link_version_input is not None
                        controls.mod_link_version_input.set_value("2.0")
                        controls.reset_mod_link_resolution()
                    case "reopen":
                        controls.open_mod_link_dialog()
                    case "delete":
                        controls.mod_link_dialog.delete()
                release.set()
                await asyncio.wait_for(task, timeout=1)
                assert controls.mod_link_versions is None
                assert controls.mod_link_resolution is None
                notify.assert_not_called()

    asyncio.run(check())


@pytest.mark.parametrize("failed", [False, True])
def test_mod_update_check_discards_a_result_for_a_different_version(
    failed: bool,
) -> None:
    async def check() -> None:
        with native_ui_client():
            entry = mod_entry(name="alpha.zip")
            service = ModWebService()
            page = page_context(
                _cast_mod_web_route_ui(ui), (entry,), app_scope="factorio"
            )
            with patch.object(service, "_user_has_level", return_value=True):
                dialog = ModInfoDialog(page=page, entry=entry, services=service)
            assert dialog.check_update_version_input is not None
            dialog.check_update_version_input.set_value("1.1")
            dialog.reset_update_check_state()
            started = asyncio.Event()
            release = asyncio.Event()

            async def response(**_kwargs: object) -> NodeModUpdateCheckResult:
                started.set()
                await release.wait()
                if failed:
                    raise RuntimeError("Old request failed")
                return NodeModUpdateCheckResult(
                    app_name=page.model.app_name,
                    app_friendly=page.model.app_friendly,
                    node=page.model.node_name,
                    mod_name=entry.name,
                    mod_friendly=entry.friendly,
                    status=NodeModUpdateStatus.UPDATE_AVAILABLE,
                    current_version="1.0",
                    latest_version="1.1",
                    latest_file_name="alpha-1.1.zip",
                    page_url="https://mods.factorio.com/mod/alpha",
                    message="Old result",
                )

            with (
                patch.object(
                    service, "_check_mod_update", new=AsyncMock(side_effect=response)
                ),
                patch.object(ui, "notify") as notify,
            ):
                task = asyncio.create_task(dialog._run_update_check())
                await asyncio.wait_for(started.wait(), timeout=1)
                dialog.check_update_version_input.set_value("1.2")
                dialog.reset_update_check_state()
                release.set()
                await asyncio.wait_for(task, timeout=1)
                assert dialog.available_update_result is None
                assert dialog.check_update_button is not None
                assert dialog.check_update_button.text == "Check Update"
                notify.assert_not_called()

    asyncio.run(check())


def test_client_pack_save_and_publish_cannot_overlap() -> None:
    async def check() -> None:
        with native_ui_client() as client:
            service = ModWebService()
            with patch.object(service, "_user_has_level", return_value=True):
                panel = ClientPackPanel(
                    page=page_context(_cast_mod_web_route_ui(ui)), services=service
                )
                panel.ensure_client_pack_config_dialog()
            started = asyncio.Event()
            release = asyncio.Event()

            async def persist() -> None:
                started.set()
                await release.wait()

            async def save() -> None:
                with client:
                    await panel.save_client_pack_configuration()

            with (
                patch.object(
                    panel,
                    "persist_client_pack_configuration",
                    new=AsyncMock(side_effect=persist),
                ) as save_configuration,
                patch.object(
                    panel, "_publish_client_pack_configuration", new_callable=AsyncMock
                ) as publish_configuration,
                patch.object(service, "_guarded_reload"),
                patch.object(ui, "notify"),
            ):
                task = asyncio.create_task(save())
                await asyncio.wait_for(started.wait(), timeout=1)
                assert panel.client_pack_publish_button is not None
                assert not panel.client_pack_publish_button.enabled
                await panel.publish_client_pack_configuration()
                publish_configuration.assert_not_awaited()
                release.set()
                await asyncio.wait_for(task, timeout=1)
                save_configuration.assert_awaited_once()
                assert panel.client_pack_publish_button.enabled

    asyncio.run(check())
