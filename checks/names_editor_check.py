from __future__ import annotations

import asyncio
import shutil
import subprocess
from dataclasses import replace
from typing import cast
from unittest.mock import AsyncMock, Mock, patch

import pytest
from nicegui import ui
from nicegui.elements.button import Button
from nicegui.elements.input import Input
from nicegui.elements.label import Label
from nicegui.elements.select import Select
from nicegui.elements.tabs import Tabs
from nicegui.elements.textarea import Textarea
from starlette.requests import Request

from _security import Power_Level
from checks.mod_page_helpers import mod_entry, native_ui_client, page_context
from mod_web_auth import ModWebUser
from node_api.app_state import NodeAppEntry
from web_dash.app_page_names import render_names_editor
from apps._names import NameGroup
from checks.storage_helpers import name_group
from web_dash.names import NameGroupEditorState, parse_names
from web_dash.nicegui_protocols import _cast_mod_web_route_ui
from web_dash.page_data import AppPageData
from web_dash.service import ModWebService
from web_dash.types import ModWebNodeLink, ModWebPageModel


def _click(button: Button) -> None:
    handler = next(listener.handler for listener in button._event_listeners.values() if listener.type == "click")
    assert handler is not None
    handler(None)


def test_parse_names_accepts_mixed_separators_and_preserves_duplicates() -> None:
    assert parse_names(" Alice, Bob\r\n\nAlice, , 雪 ,\rCharlie\n") == ("Alice", "Bob", "Alice", "雪", "Charlie")
    assert parse_names(" , \n\r\n") == ()
    with pytest.raises(ValueError, match="control characters"):
        parse_names("Alice,Bo\x00b")


def test_unicode_names_round_trip_without_rejecting_formatting_characters() -> None:
    names = ("👩‍🚀", "Mary\u00a0Jane", "雪")
    group = name_group("general", "General", names)
    state = NameGroupEditorState(group)
    state.set_raw_text("👩‍🚀,Mary\u00a0Jane\u2028雪\u2029")
    assert state.names == names
    state.save()
    assert state.group.names == names
    with pytest.raises(ValueError, match="surrogates"):
        parse_names("Alice,Bo\ud800b")


@pytest.mark.parametrize("names", [("",), (" Bob",), ("Alice\nBob",)])
def test_group_rejects_invalid_names(names: tuple[str, ...]) -> None:
    with pytest.raises(ValueError):
        name_group("tier-1", "Tier 1", names)


def test_deletion_targets_selected_occurrences_and_raw_changes_clear_selection() -> None:
    state = NameGroupEditorState(name_group("tier-1", "Tier 1", ("Alice", "Bob", "Alice")))
    state.select({2})
    state.delete_selected()
    assert state.names == ("Alice", "Bob")
    assert state.selected_indices == set()
    state.select({0})
    state.set_raw_text("Alice,Bob,Charlie")
    assert state.selected_indices == set()
    state.delete_selected()
    assert state.raw_text == "Alice,Bob,Charlie"
    assert state.names == ("Alice", "Bob", "Charlie")
    with pytest.raises(ValueError, match="no longer"):
        state.select({3})


def test_each_group_saves_and_reverts_independently() -> None:
    first = NameGroupEditorState(name_group("tier-1", "Tier 1", ("Alice",)))
    second = NameGroupEditorState(name_group("tier-2", "Tier 2", ("Bob",)))
    first.add_name(" Charlie ")
    second.set_raw_text("Bob,Dave")
    first.save()
    assert first.group.names == ("Alice", "Charlie")
    assert not first.dirty
    assert second.group.names == ("Bob",)
    assert second.dirty
    second.revert()
    assert second.names == ("Bob",)
    first.set_raw_text("")
    first.save()
    assert first.group.names == ()
    assert not first.dirty


def test_invalid_draft_cannot_replace_saved_names() -> None:
    state = NameGroupEditorState(name_group("tier-1", "Tier 1", ("Alice",)))
    with pytest.raises(ValueError, match="line breaks"):
        state.add_name("Bob\nCharlie")
    state.set_raw_text("Bo\x00b")
    assert state.dirty
    state.delete_selected()
    assert state.raw_text == "Bo\x00b"
    state.select(set())
    with pytest.raises(ValueError, match="control characters"):
        state.save()
    assert state.group.names == ("Alice",)
    state.revert()
    assert state.names == ("Alice",)


def test_required_group_rejects_an_empty_draft() -> None:
    state = NameGroupEditorState(name_group("required", "Required", ("Alice",), allow_empty=False))
    state.set_raw_text("")
    with pytest.raises(ValueError, match="requires at least one name"):
        state.save()
    assert state.group.names == ("Alice",)


@pytest.mark.parametrize("text", ["Alice", "", '"unterminated'])
@pytest.mark.parametrize("persisted", [False, True])
def test_stale_save_click_rechecks_the_current_draft(text: str, persisted: bool) -> None:
    async def check() -> None:
        with native_ui_client() as client:
            save = AsyncMock()
            render_names_editor(
                ui=_cast_mod_web_route_ui(ui),
                groups=(name_group("required", "Required", ("Alice",), allow_empty=False),),
                can_write=True,
                on_save=save if persisted else None,
            )
            raw = next(e for e in client.elements.values() if isinstance(e, Textarea))
            button = next(e for e in client.elements.values() if isinstance(e, Button) and e.text == "Save group")
            raw.set_value("Changed")
            assert button.enabled
            if persisted:
                _click(button)
            raw.set_value(text)
            assert not button.enabled
            with patch.object(ui, "notify") as notify:
                _click(button)
                await asyncio.sleep(0)
            save.assert_not_awaited()
            notify.assert_not_called()
            assert raw.value == text

    asyncio.run(check())


def test_bulk_selection_parses_the_draft_once_and_preserves_unselected_names() -> None:
    state = NameGroupEditorState(name_group("many", "Many"))
    names = tuple(f"Name {index}" for index in range(2000))
    with patch("web_dash.names.parse_names", wraps=parse_names) as parser:
        state.set_raw_text(",".join(names))
        state.select(set(range(0, len(names), 2)))
        state.delete_selected()
        assert state.names == names[1::2]
        assert state.dirty
        assert parser.call_count == 1
    with pytest.raises(ValueError, match="no longer"):
        state.select({True})


@pytest.mark.parametrize("scope,available", [("minecraft", True), ("sevendays", True), ("factorio", False)])
def test_names_tab_and_direct_link_are_available_for_initial_game_scopes(scope: str, available: bool) -> None:
    service = ModWebService()
    model = replace(
        page_context(ui=_cast_mod_web_route_ui(ui)).model, app_name=f"{scope}_test", app_scope=scope, name_groups=()
    )
    tabs = service._resolved_page_tabs(model)
    names_tabs = [tab for tab in tabs if tab.tab_id == "names"]
    assert bool(names_tabs) is available
    if names_tabs:
        assert names_tabs[0].render_handler_name == "_render_names_section"
    request = Request({"type": "http", "query_string": b"tab=names"})
    entry = NodeAppEntry(
        name=model.app_name,
        friendly=model.app_friendly,
        scope=scope,
        node="test-node",
        running=False,
        enabled=True,
        supports_configs=False,
        supports_mods=True,
    )
    requested = service._requested_app_tab_id(request=request, app_entry=entry, can_manage_app=True)
    assert (requested == "names") is available


@pytest.mark.parametrize("groups", [None, (), (name_group("general", "General"),)])
def test_names_tab_requires_a_provider_and_handles_unsupported_direct_links(
    groups: tuple[NameGroup, ...] | None,
) -> None:
    service = ModWebService()
    model = replace(page_context(ui=_cast_mod_web_route_ui(ui)).model, name_groups=groups)
    tabs = service._resolved_page_tabs(model)
    assert any(tab.tab_id == "names" for tab in tabs) is (groups is not None)
    assert service._initial_page_tab_id(current_url="/app?tab=names", tabs=tabs) == (
        "mods" if groups is None else "names"
    )


@pytest.mark.parametrize(
    "app_name,app_scope",
    [("Minecraft", None), ("SEVENDAYS_alpha", None), ("custom_server", " MineCraft ")],
)
def test_names_direct_link_and_tab_use_the_same_scope_resolution(app_name: str, app_scope: str | None) -> None:
    service = ModWebService()
    model = replace(
        page_context(ui=_cast_mod_web_route_ui(ui)).model, app_name=app_name, app_scope=app_scope, name_groups=()
    )
    assert any(tab.tab_id == "names" for tab in service._resolved_page_tabs(model))
    entry = NodeAppEntry(
        name=app_name,
        friendly="Test app",
        node="test-node",
        scope=app_scope,
        running=False,
        enabled=True,
        supports_configs=False,
        supports_mods=True,
    )
    request = Request({"type": "http", "query_string": b"tab=names"})
    assert service._requested_app_tab_id(request=request, app_entry=entry, can_manage_app=True) == "names"


@pytest.mark.parametrize("is_current", [True, False])
def test_page_data_preserves_name_groups_and_lazy_tab_loading_refreshes_names(is_current: bool) -> None:
    service = ModWebService()
    context = page_context(ui=_cast_mod_web_route_ui(ui))
    groups = (name_group("general", "General", ("Alice",)),)
    node = ModWebNodeLink(
        node_name="test-node",
        label="Test node",
        url="/mod-web/nodes/test-node",
        api_base_url="/api/node" if is_current else "https://node.example/api/node",
        api_url="/api/node/apps",
        is_current=is_current,
    )
    entry = NodeAppEntry(
        name=context.model.app_name,
        friendly=context.model.app_friendly,
        node=node.node_name,
        running=False,
        enabled=True,
        supports_mods=True,
        supports_configs=False,
        scope="minecraft",
    )
    data = AppPageData(
        app_entry=entry,
        configs=context.model.configs,
        saves=None,
        blueprints=None,
        settings=None,
        console_actions=None,
        app_start_blocked=False,
        mods=context.model.mods,
        name_groups=groups,
    )
    model = service._mods_page_model(node=node, page_data=data, chat_url=None)
    assert model.name_groups is groups
    assert any(tab.tab_id == "names" for tab in model.tabs)
    with (
        patch.object(
            service,
            "_remote_json_async",
            new=AsyncMock(return_value={"groups": [group.model_dump(mode="json") for group in groups]}),
        ) as remote_io,
        patch.object(service, "_user_has_level", return_value=True),
    ):
        loaded = asyncio.run(
            service._load_remote_app_tab(
                tab_id="names",
                model=model,
                node=node,
                app_entry=entry,
                app_name=entry.name,
                user=context.user,
            )
        )
    assert loaded.name_groups == groups
    remote_io.assert_awaited_once()
    assert remote_io.call_args.kwargs["path"] == f"/apps/{entry.name}/names"


@pytest.mark.parametrize("saved_revision", ["a" * 64, "b" * 64])
def test_successful_names_saves_invalidate_the_mods_tab_only_when_the_revision_changes(saved_revision: str) -> None:
    service = ModWebService()
    context = page_context(ui=_cast_mod_web_route_ui(ui))
    group = name_group("eko:custom", "Eko names", ("Alice",), revision="a" * 64)
    model = replace(context.model, name_groups=(group,))
    tab = next(tab for tab in service._page_tabs(model) if tab.tab_id == "names")
    saved = group.model_copy(update={"revision": saved_revision})
    on_saved = Mock()
    with (
        patch.object(service, "_user_has_level", return_value=True),
        patch.object(service, "_remote_node_link"),
        patch("web_dash.app_page_names.write_name_group", new=AsyncMock(return_value=saved)),
        patch("web_dash.app_page_names.render_names_editor") as render,
    ):
        service._render_page_section(
            ui=_cast_mod_web_route_ui(ui), model=model, user=context.user, tab=tab,
            on_names_saved=on_saved,
        )
        result = asyncio.run(render.call_args.kwargs["on_save"](group, group.names))
    assert result is saved
    assert on_saved.call_count == int(saved_revision != group.revision)


@pytest.mark.parametrize("is_current", [False, True])
def test_loading_mods_after_names_refreshes_the_client_pack_state(is_current: bool) -> None:
    service = ModWebService()
    context = page_context(ui=_cast_mod_web_route_ui(ui))
    groups = (name_group("eko:custom", "Eko names", ("Alice",)),)
    model = replace(context.model, name_groups=groups)
    model = replace(model, tabs=service._page_tabs(model))
    node = ModWebNodeLink(
        node_name=model.node_name, label="Test", url="/mod-web/nodes/test-node",
        api_base_url="/api/node" if is_current else "https://node.example/api/node",
        api_url="/api/node/apps", is_current=is_current,
    )
    entry = NodeAppEntry(
        name=model.app_name, friendly=model.app_friendly, node=node.node_name,
        running=False, enabled=True, supports_mods=True, supports_configs=True, scope="minecraft",
    )
    current_entry = replace(
        entry, client_pack_content_dirty=True, client_pack_published_version="2026-07-03",
        client_pack_next_version="2026-07-04", client_pack_automated_changelog="Updated names lists:\n- Eko names",
    )
    with (
        patch.object(service, "_remote_mod_list_async", new=AsyncMock(return_value=model.mods)) as load_mods,
        patch.object(service, "_remote_app_entry_async", new=AsyncMock(return_value=current_entry)) as load_entry,
    ):
        loaded = asyncio.run(service._load_remote_app_tab(
            tab_id="mods", model=model, node=node, app_entry=entry, app_name=model.app_name,
            user=context.user,
        ))
    assert loaded.client_pack_content_dirty
    assert loaded.client_pack_automated_changelog == current_entry.client_pack_automated_changelog
    assert loaded.client_pack_next_version == current_entry.client_pack_next_version
    assert loaded.name_groups is groups
    load_mods.assert_awaited_once_with(node, model.app_name, context.user)
    load_entry.assert_awaited_once_with(node, model.app_name, context.user)


@pytest.mark.parametrize("supports_names", [False, True])
def test_names_deep_link_loads_groups_or_falls_back_to_loaded_mods(supports_names: bool) -> None:
    service = ModWebService()
    context = page_context(ui=_cast_mod_web_route_ui(ui), mods=(mod_entry(name="OrdinaryMod"),), app_scope="sevendays")
    node = ModWebNodeLink(
        node_name="test-node",
        label="Test node",
        url="/mod-web/nodes/test-node",
        api_base_url="https://node.example/api/node",
        api_url="/api/node/apps",
        is_current=False,
    )
    entry = NodeAppEntry(
        name="sevendays_test",
        friendly="7D2D Test",
        node=node.node_name,
        scope="sevendays",
        running=False,
        enabled=True,
        supports_mods=True,
        supports_configs=False,
        supports_names=supports_names,
    )
    groups = (name_group("eko:custom", "Eko names", ("Alice",)),)
    mods = replace(context.model.mods, app_name=entry.name, app_friendly=entry.friendly)
    remote_mods = AsyncMock(return_value=mods)
    render_page = Mock()
    current_url = f"/mod-web/nodes/{node.node_name}/mods/{entry.name}?tab=names"
    with (
        patch.object(service, "_authorised_page_user", new=AsyncMock(return_value=context.user)),
        patch.object(service, "_remote_node_link", return_value=node),
        patch.object(service, "_remote_app_entry_async", new=AsyncMock(return_value=entry)),
        patch.object(service, "_remote_mod_list_async", new=remote_mods),
        patch.object(service, "_remote_app_runtime_summary_async", new=AsyncMock(return_value=None)),
        patch.object(service, "_remote_node_system_summary_or_none_async", new=AsyncMock(return_value=None)),
        patch.object(service, "_render_app_workspace", new=render_page),
        patch.object(service, "_request_path", return_value=current_url),
        patch.object(service, "_user_has_level", return_value=True),
        patch.object(
            service,
            "_remote_json_async",
            new=AsyncMock(return_value={"groups": [group.model_dump(mode="json") for group in groups]}),
        ) as names_io,
    ):
        asyncio.run(
            service._render_node_mods_page(
                ui=_cast_mod_web_route_ui(ui),
                node_name=node.node_name,
                app_name=entry.name,
                request=Request({"type": "http", "query_string": b"tab=names"}),
            )
        )
    remote_mods.assert_awaited_once_with(node, entry.name, context.user)
    model = cast(ModWebPageModel, render_page.call_args.kwargs["model"])
    assert model.mods.mods == mods.mods
    assert model.name_groups == (groups if supports_names else None)
    assert service._initial_page_tab_id(current_url=current_url, tabs=model.tabs) == (
        "names" if supports_names else "mods"
    )
    assert names_io.await_count == int(supports_names)


def test_real_controls_share_the_raw_draft_and_save_only_their_group() -> None:
    async def check() -> None:
        with native_ui_client() as client:
            render_names_editor(
                ui=_cast_mod_web_route_ui(ui),
                groups=(name_group("tier-1", "Tier 1", ("Alice",)), name_group("tier-2", "Tier 2", ("Bob",))),
                can_write=True,
            )
            raw_editors = [element for element in client.elements.values() if isinstance(element, Textarea)]
            buttons = [element for element in client.elements.values() if isinstance(element, Button)]
            saves = [button for button in buttons if button.text == "Save group"]
            reverts = [button for button in buttons if button.text == "Revert changes"]
            raw_editors[0].set_value("Alice,Charlie\n雪")
            raw_editors[1].set_value("Bob,Dave")
            assert all(
                any(isinstance(e, Button) and e.text == name for e in client.elements.values())
                for name in ("Alice", "Charlie", "雪")
            )
            assert saves[0].enabled and saves[1].enabled
            with patch.object(ui, "notify"):
                _click(saves[0])
            assert not saves[0].enabled
            assert saves[1].enabled
            _click(reverts[1])
            assert raw_editors[1].value == "Bob"
            assert raw_editors[0].value == "Alice\nCharlie\n雪"
            raw_editors[0].set_value("Bo\x00b")
            assert not saves[0].enabled
            assert any(
                isinstance(element, Label) and "control characters" in element.text
                for element in client.elements.values()
            )
            _click(reverts[0])
            assert raw_editors[0].value == "Alice\nCharlie\n雪"

    asyncio.run(check())


def test_enter_submission_waits_for_composition_and_ignores_key_repeat() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is needed for name input keyboard checks.")

    async def key_handler() -> str:
        with native_ui_client() as client:
            render_names_editor(
                ui=_cast_mod_web_route_ui(ui), groups=(name_group("general", "General"),), can_write=True
            )
            name_input = next(
                element
                for element in client.elements.values()
                if isinstance(element, Input) and not isinstance(element, Textarea)
            )
            listener = next(
                listener for listener in name_input._event_listeners.values() if listener.type == "keydown.enter"
            )
            return listener.js_handler or "(event) => emit(event)"

    result = subprocess.run(
        [
            node,
            "-e",
            """
            let submissions = 0;
            const source = require('node:fs').readFileSync(0, 'utf8');
            const handler = new Function('emit', `return (${source});`)(() => submissions++);
            const events = [
                {isComposing: true, keyCode: 13, repeat: false},
                {isComposing: false, keyCode: 229, repeat: false},
                {isComposing: false, keyCode: 13, repeat: true},
                {isComposing: false, keyCode: 13, repeat: false},
            ];
            console.log(JSON.stringify(events.map(event => { handler(event); return submissions; })));
            """,
        ],
        input=asyncio.run(key_handler()),
        text=True,
        capture_output=True,
        timeout=15,
        check=True,
    )
    assert result.stdout.strip() == "[0,0,0,1]"


def test_raw_edits_defer_chip_updates_until_the_list_is_visible() -> None:
    async def check() -> None:
        with native_ui_client() as client:
            render_names_editor(
                ui=_cast_mod_web_route_ui(ui), groups=(name_group("general", "General", ("Alice",)),), can_write=True
            )
            tabs = next(element for element in client.elements.values() if isinstance(element, Tabs))
            raw = next(element for element in client.elements.values() if isinstance(element, Textarea))
            tabs.set_value("raw")
            raw.set_value("Bob,Charlie,Dave")
            assert any(isinstance(e, Button) and e.text == "Alice" for e in client.elements.values())
            tabs.set_value("list")
            assert all(
                any(isinstance(e, Button) and e.text == name for e in client.elements.values())
                for name in ("Bob", "Charlie", "Dave")
            )
            assert not any(isinstance(e, Button) and e.text == "Alice" for e in client.elements.values())

    asyncio.run(check())


def test_switching_views_does_not_push_stale_raw_text() -> None:
    async def check() -> None:
        with native_ui_client() as client:
            render_names_editor(
                ui=_cast_mod_web_route_ui(ui), groups=(name_group("general", "General", ("Alice",)),), can_write=True
            )
            raw = next(e for e in client.elements.values() if isinstance(e, Textarea))
            tabs = next(e for e in client.elements.values() if isinstance(e, Tabs))
            with patch.object(raw, "update", wraps=raw.update) as update:
                tabs.set_value("raw")
                update.assert_not_called()

    asyncio.run(check())


def test_stale_chip_cannot_select_a_different_duplicate_after_list_changes() -> None:
    async def check() -> None:
        with native_ui_client() as client:
            render_names_editor(
                ui=_cast_mod_web_route_ui(ui),
                groups=(name_group("general", "General", ("Alice", "Alice", "Bob")),),
                can_write=True,
            )
            stale = [e for e in client.elements.values() if isinstance(e, Button) and e.text == "Alice"][1]
            stale_handler = next(
                listener.handler for listener in stale._event_listeners.values() if listener.type == "click"
            )
            assert stale_handler is not None
            raw = next(e for e in client.elements.values() if isinstance(e, Textarea))
            delete = next(e for e in client.elements.values() if isinstance(e, Button) and e.text == "Delete selected")
            raw.set_value("Bob,Alice")
            stale_handler(None)
            assert not delete.enabled
            current = next(e for e in client.elements.values() if isinstance(e, Button) and e.text == "Bob")
            _click(current)
            assert delete.enabled
            _click(delete)
            assert raw.value == "Alice"

    asyncio.run(check())


def test_filter_preserves_selection_and_targets_duplicate_occurrences() -> None:
    async def check() -> None:
        with native_ui_client() as client:
            render_names_editor(
                ui=_cast_mod_web_route_ui(ui),
                groups=(name_group("general", "General", ("Alice", "Bob", "Alice")),),
                can_write=True,
            )
            filter_input = next(
                e for e in client.elements.values() if isinstance(e, Input) and e._props.get("label") == "Filter names"
            )
            alice = [e for e in client.elements.values() if isinstance(e, Button) and e.text == "Alice"]
            assert any(isinstance(e, Label) and e.text == "3 names · 2 unique" for e in client.elements.values())
            _click(alice[1])
            filter_input.set_value("bOB")
            assert all(not e.visible for e in alice)
            assert any(
                isinstance(e, Label) and e.text == "1 selected hidden by filter" and e.visible
                for e in client.elements.values()
            )
            delete = next(
                e for e in client.elements.values() if isinstance(e, Button) and e.text == "Delete selected (1)"
            )
            assert delete.enabled
            filter_input.set_value("alice")
            assert all(e.visible for e in alice)
            assert [e._props.get("aria-pressed") for e in alice] == ["false", "true"]
            _click(delete)
            raw = next(e for e in client.elements.values() if isinstance(e, Textarea))
            assert raw.value == "Alice\nBob"
            assert any(isinstance(e, Label) and e.text == "2 names · 2 unique" for e in client.elements.values())
            filter_input.set_value("missing")
            assert any(isinstance(e, Label) and e.text == "No matching names." for e in client.elements.values())

    asyncio.run(check())


def test_sort_changes_only_display_order_and_keeps_selection() -> None:
    async def check() -> None:
        with native_ui_client() as client:
            render_names_editor(
                ui=_cast_mod_web_route_ui(ui),
                groups=(name_group("general", "General", ("Bob", "Alice", "Charlie", "Alice")),),
                can_write=True,
            )
            sort = next(
                e for e in client.elements.values() if isinstance(e, Select) and e._props.get("label") == "Sort"
            )

            def names() -> list[Button]:
                return [
                    e
                    for e in client.elements.values()
                    if isinstance(e, Button) and e.text in {"Bob", "Alice", "Charlie"}
                ]

            _click(names()[3])
            sort.set_value("ascending")
            assert [e.text for e in names()] == ["Alice", "Alice", "Bob", "Charlie"]
            assert [e._props.get("aria-pressed") for e in names()] == ["false", "true", "false", "false"]
            sort.set_value("descending")
            assert [e.text for e in names()] == ["Charlie", "Bob", "Alice", "Alice"]
            sort.set_value("original")
            assert [e.text for e in names()] == ["Bob", "Alice", "Charlie", "Alice"]
            delete = next(
                e for e in client.elements.values() if isinstance(e, Button) and e.text == "Delete selected (1)"
            )
            _click(delete)
            raw = next(e for e in client.elements.values() if isinstance(e, Textarea))
            assert raw.value == "Bob\nAlice\nCharlie"

    asyncio.run(check())


@pytest.mark.parametrize("can_write", [True, False])
def test_duplicates_sort_preserves_occurrences_and_combines_with_search(can_write: bool) -> None:
    async def check() -> None:
        with native_ui_client() as client:
            group = name_group(
                "general", "General", ("Charlie", "Alice", "Bob", "Charlie", "Alice", "alice", "雪", "雪")
            )
            render_names_editor(ui=_cast_mod_web_route_ui(ui), groups=(group,), can_write=can_write)
            sort = next(
                e for e in client.elements.values() if isinstance(e, Select) and e._props.get("label") == "Sort"
            )
            filter_input = next(
                e for e in client.elements.values() if isinstance(e, Input) and e._props.get("label") == "Filter names"
            )
            raw = next(e for e in client.elements.values() if isinstance(e, Textarea))
            original_text = raw.value

            def visible_names() -> list[str]:
                return [
                    e.text
                    for e in client.elements.values()
                    if isinstance(e, (Button, Label)) and e.text in group.names and e.visible
                ]

            assert isinstance(sort.options, dict)
            assert sort.options["duplicates"] == "Duplicates"
            sort.set_value("duplicates")
            assert visible_names() == ["Charlie", "Alice", "Charlie", "Alice", "雪", "雪"]
            filter_input.set_value("aLiCe")
            assert visible_names() == ["Alice", "Alice"]
            filter_input.set_value("missing")
            assert visible_names() == []
            assert any(
                isinstance(e, Label) and e.text == "No matching names." and e.visible for e in client.elements.values()
            )
            filter_input.set_value("")
            sort.set_value("original")
            assert visible_names() == list(group.names)
            assert raw.value == original_text
            assert not next(
                e for e in client.elements.values() if isinstance(e, Button) and e.text == "Save group"
            ).enabled

    asyncio.run(check())


def test_duplicates_sort_tracks_edits_and_hidden_selection() -> None:
    async def check() -> None:
        with native_ui_client() as client:
            render_names_editor(
                ui=_cast_mod_web_route_ui(ui),
                groups=(name_group("general", "General", ("Bob", "Alice", "Charlie", "Alice")),),
                can_write=True,
            )
            sort = next(
                e for e in client.elements.values() if isinstance(e, Select) and e._props.get("label") == "Sort"
            )
            _click(next(e for e in client.elements.values() if isinstance(e, Button) and e.text == "Bob"))
            _click([e for e in client.elements.values() if isinstance(e, Button) and e.text == "Alice"][1])
            sort.set_value("duplicates")
            alice = [e for e in client.elements.values() if isinstance(e, Button) and e.text == "Alice"]
            assert [e._props.get("aria-pressed") for e in alice] == ["false", "true"]
            assert any(
                isinstance(e, Label) and e.text == "1 selected hidden by filter" and e.visible
                for e in client.elements.values()
            )
            _click(
                next(e for e in client.elements.values() if isinstance(e, Button) and e.text == "Delete selected (2)")
            )
            raw = next(e for e in client.elements.values() if isinstance(e, Textarea))
            assert raw.value == "Alice\nCharlie"
            assert not any(isinstance(e, Button) and e.text in {"Alice", "Charlie"} for e in client.elements.values())
            assert any(
                isinstance(e, Label) and e.text == "No duplicate names." and e.visible for e in client.elements.values()
            )
            tabs = next(e for e in client.elements.values() if isinstance(e, Tabs))
            tabs.set_value("raw")
            raw.set_value("Charlie,Alice,Charlie")
            tabs.set_value("list")
            assert [
                e.text for e in client.elements.values() if isinstance(e, Button) and e.text in {"Alice", "Charlie"}
            ] == ["Charlie", "Charlie"]

    asyncio.run(check())


def test_read_only_editor_controls_and_missing_group_validation() -> None:
    async def check() -> None:
        with native_ui_client() as client:
            render_names_editor(
                ui=_cast_mod_web_route_ui(ui), groups=(name_group("general", "General", ("Alice",)),), can_write=False
            )
            assert all(not element.enabled for element in client.elements.values() if isinstance(element, Button))
            assert all(
                not element.enabled or element._props.get("readonly")
                for element in client.elements.values()
                if isinstance(element, Input) and element._props.get("label") != "Filter names"
            )
            assert any(isinstance(element, Label) and element.text == "Alice" for element in client.elements.values())
        with native_ui_client(), pytest.raises(ValueError, match="at least one supported name group"):
            render_names_editor(ui=_cast_mod_web_route_ui(ui), groups=(), can_write=True)

    asyncio.run(check())


def test_names_section_checks_read_access() -> None:
    service = ModWebService()
    model = replace(
        page_context(ui=_cast_mod_web_route_ui(ui)).model, config_read_level=Power_Level.sudo, name_groups=()
    )
    user = ModWebUser(discord_id=42, username="tester", global_name=None, avatar_hash=None)

    async def check() -> None:
        with native_ui_client() as client, patch.object(service, "_user_has_level", return_value=False):
            tab = next(tab for tab in service._resolved_page_tabs(model) if tab.tab_id == "names")
            service._render_names_section(ui=_cast_mod_web_route_ui(ui), model=model, user=user, tab=tab)
            assert any(
                isinstance(element, Label) and "required to use the Names editor" in element.text
                for element in client.elements.values()
            )

    asyncio.run(check())


@pytest.mark.parametrize(
    "groups,description",
    [(None, "Names are not available for this app."), ((), "No name groups available yet.")],
)
def test_names_uses_the_shared_empty_state(groups: tuple[NameGroup, ...] | None, description: str) -> None:
    service = ModWebService()
    context = page_context(ui=_cast_mod_web_route_ui(ui))
    model = replace(context.model, name_groups=groups)
    tab = next(tab for tab in service._resolved_page_tabs(replace(model, name_groups=())) if tab.tab_id == "names")

    async def check() -> None:
        with (
            native_ui_client() as client,
            patch.object(service, "_user_has_level", return_value=True),
            patch.object(
                service, "_render_flat_tab_empty_state", wraps=service._render_flat_tab_empty_state
            ) as empty_state,
        ):
            service._render_names_section(ui=_cast_mod_web_route_ui(ui), model=model, user=context.user, tab=tab)
            assert empty_state.call_args.kwargs["description"] == description
            assert any(
                isinstance(element, Label) and element.text == description for element in client.elements.values()
            )
            assert not any(isinstance(element, Button) for element in client.elements.values())

    asyncio.run(check())


def test_names_section_uses_config_permissions_for_read_only_access() -> None:
    service = ModWebService()
    context = page_context(ui=_cast_mod_web_route_ui(ui))
    model = replace(context.model, name_groups=(name_group("general", "General", ("Alice",)),))
    tab = next(tab for tab in service._resolved_page_tabs(model) if tab.tab_id == "names")

    async def check() -> None:
        with (
            native_ui_client() as client,
            patch.object(
                service, "_user_has_level", side_effect=lambda user, level: level == model.config_read_level
            ) as permission,
        ):
            service._render_names_section(ui=_cast_mod_web_route_ui(ui), model=model, user=context.user, tab=tab)
            assert [call.args[1] for call in permission.call_args_list] == [
                model.config_read_level,
                model.config_write_level,
            ]
            assert all(not element.enabled for element in client.elements.values() if isinstance(element, Button))
            assert any(
                isinstance(element, Label) and element.text == "You have read-only access to these name groups."
                for element in client.elements.values()
            )

    asyncio.run(check())


@pytest.mark.parametrize("scope", ["sevendays", "minecraft", None])
@pytest.mark.parametrize("can_read", [False, True])
def test_names_download_uses_app_capability_and_works_without_config_access(scope: str | None, can_read: bool) -> None:
    service = ModWebService()
    context = page_context(ui=_cast_mod_web_route_ui(ui))
    app_name = "sevendays_alpha" if scope is None else "game alpha"
    model = replace(
        context.model, node_name="test node", app_name=app_name, app_scope=scope,
        name_groups=(name_group("eko:custom", "Eko", ("Saved",)),) if can_read else (),
    )
    tab = next(tab for tab in service._resolved_page_tabs(model) if tab.tab_id == "names")

    async def check() -> None:
        with (
            native_ui_client() as client,
            patch.object(service, "_user_has_level", side_effect=lambda user, level: can_read and level == model.config_read_level),
            patch.object(service, "_start_download", new=AsyncMock()) as download,
        ):
            service._render_names_section(ui=_cast_mod_web_route_ui(ui), model=model, user=context.user, tab=tab)
            buttons = [e for e in client.elements.values() if isinstance(e, Button) and e.text == "Download names"]
            assert bool(buttons) is (scope != "minecraft")
            if buttons:
                assert buttons[0].enabled
                if can_read:
                    raw = next(e for e in client.elements.values() if isinstance(e, Textarea))
                    assert raw.value == "Saved"
                _click(buttons[0])
                await asyncio.sleep(0)
                download.assert_awaited_once()
                app_path = "sevendays_alpha" if scope is None else "game%20alpha"
                assert download.call_args.kwargs["url"] == f"/api/node-proxy/test%20node/apps/{app_path}/names/download"
                assert download.call_args.kwargs["filenames"] == (f"{app_name}-names.zip",)
            else:
                download.assert_not_awaited()

    asyncio.run(check())


@pytest.mark.parametrize("restart_required", [False, True])
def test_client_names_instructions_apply_to_both_editor_and_save_feedback(restart_required: bool) -> None:
    async def check() -> None:
        with native_ui_client() as client, patch.object(ui, "notify") as notify:
            group = name_group("eko:custom", "Eko", ("Saved",), restart_required=restart_required)
            render_names_editor(
                ui=_cast_mod_web_route_ui(ui), groups=(group,), can_write=True,
                on_save=AsyncMock(return_value=group.model_copy(update={"names": ("Changed",)})),
                client_installation_required=True,
            )
            instructions = next(
                e.text for e in client.elements.values() if isinstance(e, Label) and e.text.startswith("Each player")
            )
            assert ("restart their game" in instructions) is restart_required
            raw = next(e for e in client.elements.values() if isinstance(e, Textarea))
            raw.set_value("Changed")
            _click(next(e for e in client.elements.values() if isinstance(e, Button) and e.text == "Save group"))
            await asyncio.sleep(0)
            assert notify.call_args.args == (f"Eko saved. {instructions}",)

    asyncio.run(check())
