"""Instance-scoped setting lookups and strict validation across node and Portal."""

import asyncio
import json
import logging
import zipfile
from collections.abc import Iterator
from pathlib import Path
from threading import get_ident
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

import config
from _security import Access_Control, Power_Level
from apps._mod_catalog import ModReference
from apps._setting_metadata import SETTING_ISSUES, SettingHints, SettingReference, SettingsConflictError, SettingValidationError
from apps._setting_models import SettingCondition, SettingReferencePage, SettingReferenceQuery, SettingsEdit
from apps._settings import (
    ChoiceOption, ChoiceSpec, ForcedSettingState, IntSettingSpec, Setting, SettingStateForceRule, StringSettingSpec,
)
from apps._structured_settings import StructuredField, project_setting_schema
from apps.beammp import BeamMP_Settings
from apps.gmod import Gmod_Settings, ensure_gmod_managed_files, gmod_settings_path
from apps.minecraft import Minecraft, Minecraft_Config, recipes
from apps.sevendays import SevenDays_Settings
from checks.app_settings_check import _submit_structured, settings_fixture
from checks.node_api_check import _DummySettingsApp, _attach_settings
from checks.settings_check import _factorio_settings_with_instance_config, _write_sevendays_xml_files
from checks.workspace_shell_check import BASE, NODE, USER
from node_api.app_state import NodeAppEntry
from node_api.settings import NodeSettingList
from node_api.settings_routes import register_settings_routes
from node_auth import NodeApiScope
from web_api.workspace_routes import create_workspace_router
from web_dash.service import ModWebService


def _reference(key: str, *, strict: bool = True, level: Power_Level = Power_Level.user) -> Setting[str]:
    return Setting(
        StringSettingSpec(hints=SettingHints.for_reference("items", strict=strict)), key, key, [],
        value="retired", default="retired", power_level=level,
    )


def test_search_preserves_raw_ids_and_stops_after_one_lookahead() -> None:
    def options() -> Iterator[tuple[str, str]]:
        yield "skip", "Unrelated"
        yield "Straße", "Same label"
        yield "18446744073709551615", "Straße"
        yield "strasse", "Another"
        raise AssertionError("search scanned past this page")

    query = SettingReferenceQuery(key="loot", source="items", search=" STRASSE ", offset=1, limit=1)
    page = SettingReferencePage.search(query, options())
    assert page.has_more and page.choices[0].raw_value == "18446744073709551615"
    for bad in ({"offset": -1}, {"limit": 101}, {"limit": True}, {"source": "../items"}, {"search": "x" * 257}):
        with pytest.raises(ValidationError):
            SettingReferenceQuery.model_validate(query.model_dump() | bad)


def test_reference_bindings_reject_ambiguous_or_confidential_shapes() -> None:
    hints = SettingHints.for_reference("items")
    with pytest.raises(ValueError, match="string"):
        IntSettingSpec(hints=hints)
    with pytest.raises(ValueError, match="Confidential"):
        StringSettingSpec(hints=hints, is_sensitive=True)
    choices = ChoiceSpec(ChoiceOption("one"), strict=False)
    with pytest.raises(ValueError, match="reference policy"):
        StringSettingSpec(choices, hints=hints)
    with pytest.raises(ValueError, match="reference policy"):
        StringSettingSpec(discover_choices=lambda: choices, hints=hints).read_choices()
    with pytest.raises(ValueError, match="without fixed choices"):
        StringSettingSpec(choices, hints=SettingHints.for_reference("items", strict=False), discover_choices=lambda: choices)
    with pytest.raises(ValueError, match="enumeration"):
        project_setting_schema({"type": "string", "const": "x", "x-settings": {"reference": {"source": "items"}}})
    settings = _DummySettingsApp(Path(__file__), [])
    settings.register_reference_source("items", dict)
    with pytest.raises(ValueError, match="Duplicate"):
        settings.register_reference_source("items", dict)


def test_duplicate_field_keys_cannot_bind_different_permissions() -> None:
    _, app = settings_fixture()
    assert app.settings
    field = StructuredField(
        key="rules", label="Rules", description="", permission_level="root", group_label="Game",
        shape=project_setting_schema({"type": "string"}), value="",
    )
    for fields in (
        (field, field.model_copy(update={"permission_level": "user"})),
        (field.model_copy(update={"key": "xp"}),),
    ):
        with patch.object(app.settings.app, "structured_fields", return_value=fields), pytest.raises(
            ValueError, match="Duplicate structured setting key",
        ):
            app.settings.snapshot(USER.discord_id)


def test_permissions_and_provider_lookups_skip_inline_discovery() -> None:
    node, app = settings_fixture()
    item = _reference("item")
    settings = _DummySettingsApp(Path(__file__), [item])
    settings.register_reference_source("items", lambda: {"one": "First"})
    _attach_settings(app, settings)
    assert app.settings
    app.settings.update_setting(USER.discord_id, item, "one")
    query = SettingReferenceQuery(key=item.key, source="items")
    with patch.object(settings, "refresh_choices", side_effect=AssertionError("unrelated catalogue scan")):
        assert app.highest_setting_power_level is Power_Level.user
        assert app.settings.required_save_level(USER.discord_id) is Power_Level.user
        assert app.settings.pending_change_count(USER.discord_id) == 1
        assert app.settings.value_for(item, USER.discord_id) == "one"
        assert node._app_operations.resolve_setting(app=app, setting_key=item.key) is item
        page = asyncio.run(node._app_operations.setting_references(app=app, actor_user_id=USER.discord_id, query=query))
        assert page.choices[0].raw_value == "one"


def test_reference_lookup_respects_read_only_fields_and_changes_during_authorisation() -> None:
    node, app = settings_fixture()
    item = _reference("item")
    settings = _DummySettingsApp(Path(__file__), [item])
    provider = Mock(return_value={"one": "First"})
    settings.register_reference_source("items", provider)
    _attach_settings(app, settings)
    manager = app.settings
    assert manager

    def read() -> None:
        asyncio.run(node._app_operations.setting_references(
            app=app, actor_user_id=USER.discord_id, query=SettingReferenceQuery(key=item.key, source="items"),
        ))

    with patch.object(item, "edit_block_reason", "Read only"), pytest.raises(HTTPException) as blocked:
        read()
    assert blocked.value.status_code == 404
    with patch.object(node._app_operations, "_require_access", side_effect=lambda *_: manager.load()), pytest.raises(
        HTTPException,
    ) as changed:
        read()
    assert changed.value.status_code == 409
    provider.assert_not_called()


def test_inline_lookup_discovers_only_the_bound_field_off_loop() -> None:
    node, app = settings_fixture()
    loop_thread = get_ident()
    current = ChoiceSpec(ChoiceOption("a", "First"))
    latest = ChoiceSpec(ChoiceOption("b", "Second"))
    spec = StringSettingSpec(
        hints=SettingHints.for_reference("maps"),
        discover_choices=lambda: current if get_ident() == loop_thread else latest,
    )
    item = Setting(spec, "Map", "map", [], value="a", default="a", power_level=Power_Level.user)
    settings = _DummySettingsApp(Path(__file__), [item])
    settings.register_reference_source("maps", Mock(side_effect=AssertionError("broader catalogue")))
    _attach_settings(app, settings)
    query = SettingReferenceQuery(key="map", source="maps")
    page = asyncio.run(node._app_operations.setting_references(app=app, actor_user_id=USER.discord_id, query=query))
    assert [choice.raw_value for choice in page.choices] == ["b"]
    assert item.choices is current


@pytest.mark.parametrize("game", ["factorio", "sevendays"])
def test_save_search_keeps_editor_choices_and_conditions_together(tmp_path: Path, game: str) -> None:
    node, app = settings_fixture()
    node.set_acl(Mock(spec=Access_Control))
    if game == "factorio":
        settings, _, _ = _factorio_settings_with_instance_config(tmp_path)
        key, expected = "factorio_save_selection", "save:New.zip"
    else:
        pointer, _ = _write_sevendays_xml_files(tmp_path, server_properties={
            "GameWorld": "Navezgane", "GameName": "Test", "UserDataFolder": "userdata",
        })
        settings = SevenDays_Settings(pointer)
        key, expected = "GameWorld", "world:New"
    _attach_settings(app, settings)
    selector = settings.get_setting(key)
    assert selector and selector.choices
    original, conditions = selector.choices, settings.conditions
    if game == "factorio":
        (tmp_path / "saves").mkdir()
        (tmp_path / "saves/New.zip").touch()
    else:
        (tmp_path / "userdata/GeneratedWorlds/New").mkdir(parents=True)
    query = SettingReferenceQuery(key=key, source="saves", search="New")
    page = asyncio.run(node._app_operations.setting_references(app=app, actor_user_id=USER.discord_id, query=query))
    assert expected in {choice.raw_value for choice in page.choices}
    assert selector.choices is original and settings.conditions is conditions
    assert expected not in original.raw_values()
    settings.refresh_choices()
    assert expected in selector.choices.raw_values()
    if game == "sevendays":
        assert expected in settings.conditions[0].values


def test_strict_ids_are_checked_once_per_edit_and_again_before_saving_drafts() -> None:
    node, app = settings_fixture()
    strict, other, free = _reference("loot"), _reference("cost"), _reference("hint", strict=False)
    settings = _DummySettingsApp(Path(__file__), [strict, other, free])
    _attach_settings(app, settings)
    manager = app.settings
    assert manager
    actor = USER.discord_id
    items = Mock(return_value={"game:key": "Display name"})
    settings.register_reference_source("items", items)
    listing = node.build_setting_list(app=app, actor_user_id=actor)
    restored = NodeSettingList.from_mapping(listing.to_mapping())
    assert {item.key: item.hints.reference for item in restored.settings} == {
        item.key: item.spec.hints.reference for item in (strict, other, free)
    }
    manager.save(actor, edits=[(free, "custom")])
    assert strict.value == "retired" and free.value == "custom"
    items.assert_not_called()
    with pytest.raises(SettingValidationError) as error:
        manager.save(actor, edits=[(other, "game:key"), (strict, "Display name")])
    assert error.value.issues[0].loc == ("values", "loot")
    assert other.value == "retired" and not manager.has_pending_changes(actor)
    items.assert_called_once()
    manager.update_setting(actor, strict, "game:key")
    before = manager.revision(actor)
    items.return_value = {}
    assert manager.revision(actor) == before
    with pytest.raises(SettingValidationError):
        manager.save(actor)
    assert manager.has_pending_value(actor, strict) and strict.value == "retired"
    items.return_value = {"game:key": "Renamed"}
    manager.save(actor)
    assert strict.value == "game:key"


def test_reference_validation_uses_final_selectors_and_never_probes_inactive_sources() -> None:
    node, app = settings_fixture()
    selector = Setting(StringSettingSpec(), "Mode", "mode", [], default="off", value="off")
    target = _reference("item")
    settings = _DummySettingsApp(Path(__file__), [target, selector])
    _attach_settings(app, settings)
    manager = app.settings
    assert manager
    actor = USER.discord_id
    provider = Mock(return_value={"stone": "Stone"})
    settings.register_reference_source("items", provider)
    settings.conditions = (SettingCondition(source="mode", values=("on",), targets=("item",), reason="Disabled"),)
    with pytest.raises(SettingValidationError, match="Disabled"):
        manager.save(actor, edits=[(target, "stone")])
    with pytest.raises(SettingValidationError, match="Disabled"):
        manager.update_setting(actor, target, "unknown")
    provider.assert_not_called()
    manager.save(actor, edits=[(target, "stone"), (selector, "on")])
    provider.assert_called_once()
    provider.side_effect = OSError("/private")
    with pytest.raises(HTTPException) as error:
        asyncio.run(node._app_operations.update_setting(
            app=app, setting_key="item", value="other", actor_user_id=actor,
        ))
    assert error.value.status_code == 409 and "/private" not in str(error.value.detail)


def test_stored_reference_ids_are_not_display_labels() -> None:
    spec = StringSettingSpec(
        ChoiceSpec.discovered(ChoiceOption("new", "retired")), hints=SettingHints.for_reference("maps"),
    )
    assert spec.parse_loaded_input("retired") == "retired"
    assert spec.parse_input("retired") == "new"
    setting = Setting(spec, "Map", "map", [], default="new", value="retired", power_level=Power_Level.user)
    assert setting.value == "retired" and setting.parse_input("retired") == "retired"
    assert spec.input_text("new") == "retired"
    node, app = settings_fixture()
    _attach_settings(app, _DummySettingsApp(Path(__file__), [setting]))
    entry, = node.build_setting_list(app=app, actor_user_id=USER.discord_id).settings
    assert entry.current_input_value == "retired"
    assert [(choice.raw_value, choice.label) for choice in entry.choices] == [("new", "retired")]


def test_dependency_rules_do_not_retarget_retired_reference_ids_to_a_matching_label() -> None:
    node, app = settings_fixture()
    spec = StringSettingSpec(
        ChoiceSpec.discovered(ChoiceOption("new", "retired")), hints=SettingHints.for_reference("maps"),
    )
    selector = Setting(
        spec, "Map", "map", [], default="new", value="new", power_level=Power_Level.user,
        forced_state_rules=(
            SettingStateForceRule("retired", ForcedSettingState("mode", "old")),
            SettingStateForceRule("removed", ForcedSettingState("mode", "legacy")),
        ),
    )
    mode = Setting(StringSettingSpec(), "Mode", "mode", [], default="auto", value="auto", power_level=Power_Level.user)
    _attach_settings(app, _DummySettingsApp(Path(__file__), [selector, mode]))
    listing = node.build_setting_list(app=app, actor_user_id=USER.discord_id)
    entry = next(item for item in listing.settings if item.key == "map")
    assert [rule.when_value for rule in entry.forced_states] == ["retired", "removed"]
    assert not listing.has_pending_changes
    selector.load_value("retired")
    assert app.settings and app.settings.value_for(mode, USER.discord_id) == "old"


def test_node_never_retargets_a_missing_id_to_a_matching_label() -> None:
    node, app = settings_fixture()
    actor = USER.discord_id
    choices = ChoiceSpec.discovered(ChoiceOption("current"), ChoiceOption("new", "retired"))
    item = Setting(
        StringSettingSpec(choices, hints=SettingHints.for_reference("maps")),
        "Map", "map", [], default="current", value="current", power_level=Power_Level.user,
    )
    settings = _DummySettingsApp(Path(__file__), [item])
    _attach_settings(app, settings)
    manager = app.settings
    assert manager
    operations = node._app_operations
    with pytest.raises(HTTPException) as single:
        asyncio.run(operations.update_setting(app=app, actor_user_id=actor, setting_key=item.key, value="retired"))
    assert single.value.status_code == 400 and not manager.has_pending_changes(actor)
    edit = SettingsEdit(revision=manager.revision(actor), action="save", values={item.key: "retired"})
    with pytest.raises(HTTPException) as batch:
        asyncio.run(operations.edit_settings(app=app, actor_user_id=actor, edit=edit))
    assert batch.value.status_code == 400 and not settings.saved
    issue, = SETTING_ISSUES.validate_python(batch.value.detail)
    assert issue.loc == ("values", item.key)
    manager.update_setting(actor, item, "retired")
    assert manager.value_for(item, actor) == "new"


def test_reference_writes_preserve_exact_ids_across_drafts_and_batches() -> None:
    node, app = settings_fixture()
    item = _reference("item")
    settings = _DummySettingsApp(Path(__file__), [item])
    settings.register_reference_source("items", lambda: {"id": "Plain", " id": "Leading", "id ": "Trailing"})
    _attach_settings(app, settings)
    assert app.settings
    actor = USER.discord_id
    operations = node._app_operations
    asyncio.run(operations.update_setting(app=app, setting_key=item.key, value=" id", actor_user_id=actor))
    assert app.settings.value_for(item, actor) == " id"
    edit = SettingsEdit(revision=app.settings.revision(actor), action="save", values={item.key: "id "})
    result = asyncio.run(operations.edit_settings(app=app, actor_user_id=actor, edit=edit))
    assert item.value == "id " and result.settings[0].current_input_value == "id "


def test_read_only_world_rules_never_enumerate_other_installed_worlds(tmp_path: Path) -> None:
    pointer, _ = _write_sevendays_xml_files(tmp_path, server_properties={
        "GameWorld": "Navezgane", "GameName": "Test", "UserDataFolder": "userdata",
    })
    (tmp_path / "userdata/GeneratedWorlds/PrivateName").mkdir(parents=True)
    node, app = settings_fixture()
    settings = SevenDays_Settings(pointer)
    _attach_settings(app, settings)
    assert len(settings.conditions[0].values) == 2
    listing = node.build_setting_list(app=app, actor_user_id=USER.discord_id)
    restored = NodeSettingList.from_mapping(listing.to_mapping())
    assert all(not rule.values for rule in restored.conditions)
    assert len(settings.conditions[0].values) == 2


def test_nested_references_validate_only_changed_ids_at_exact_paths() -> None:
    node, app = settings_fixture()
    assert app.settings
    item = {"type": "string", "x-settings": {"reference": {"source": "items"}}}
    shape = project_setting_schema({
        "type": "object", "properties": {
            "weights": {"type": "object", "propertyNames": item, "additionalProperties": {"type": "integer"}},
            "pairs": {"type": "array", "items": {
                "type": "array", "prefixItems": [item, {"anyOf": [item, {"type": "null"}]}],
                "minItems": 2, "maxItems": 2,
            }},
            "internal": {"type": "string", "x-preserve": True, "x-settings": {"reference": {"source": "private"}}},
        },
    })
    field = StructuredField(
        key="game.rules", label="Loot", permission_level="user", description="", group_label="Game", shape=shape,
        value={"weights": {"gone": 1}, "pairs": [["gone", None]]},
    )
    assert shape.reference_sources == {"items"}
    items = Mock(return_value={"stone": "Stone", "wood": "Wood"})
    app.settings.app.register_reference_source("items", items)
    app.settings.app.register_reference_source("private", Mock(side_effect=AssertionError("private lookup")))
    with (
        patch.object(app.settings.app, "structured_fields", return_value=(field,)) as fields,
        patch.object(app.settings.app, "save_structured") as write,
    ):
        _submit_structured(node, app, field, {"weights": {"gone": 2}, "pairs": [["gone", None]]})
        items.assert_not_called()
        _submit_structured(node, app, field, {"weights": {"stone": 3}, "pairs": [["wood", "stone"]]})
        items.assert_called_once()
        for value, location in (
            ({"weights": {"bad": 1}}, ["weights", "bad"]),
            ({"pairs": [["wood", "bad"]]}, ["pairs", 0, 1]),
            ({"internal": "forged"}, ["internal"]),
        ):
            with pytest.raises(HTTPException) as rejected:
                _submit_structured(node, app, field, value)
            issue, = SETTING_ISSUES.validate_python(rejected.value.detail)
            assert issue.loc == ("structured", "changes", field.key, "value", *location)
        assert write.call_count == 2
        query = SettingReferenceQuery(key=field.key, source="items")
        lookup = node._app_operations.setting_references
        results = asyncio.run(lookup(app=app, actor_user_id=USER.discord_id, query=query))
        assert tuple(choice.raw_value for choice in results.choices) == ("stone", "wood")
        items.reset_mock()
        for source, changes, status in (
            ("private", {}, 404), ("items", {"unavailable": "Missing"}, 404), ("items", {"permission_level": "root"}, 403),
        ):
            fields.return_value = (field.model_copy(update=changes),)
            with pytest.raises(HTTPException) as blocked:
                asyncio.run(lookup(app=app, actor_user_id=USER.discord_id, query=query.model_copy(update={"source": source})))
            assert blocked.value.status_code == status
        items.assert_not_called()


def test_node_requires_an_editable_binding_and_sanitises_provider_errors() -> None:
    node, app = settings_fixture()
    hidden = _reference("hidden")
    hidden.show_in_settings = False
    maps = Setting(
        StringSettingSpec(
            ChoiceSpec.discovered(ChoiceOption("a", "Active"), ChoiceOption("b", "Other")),
            hints=SettingHints.for_reference("maps"),
        ),
        "Map", "map", [], default="a", value="a", power_level=Power_Level.root,
        forced_state_rules=(
            SettingStateForceRule("a", ForcedSettingState("cost", "retired")),
            SettingStateForceRule("b", ForcedSettingState("cost", "private")),
        ),
    )
    settings = _DummySettingsApp(Path(__file__), [
        _reference("cost"), _reference("admin", level=Power_Level.root), hidden, maps,
    ])
    _attach_settings(app, settings)
    listing = node.build_setting_list(app=app, actor_user_id=USER.discord_id)
    entry = next(item for item in listing.settings if item.key == "map")
    assert not entry.can_edit and [choice.raw_value for choice in entry.choices] == ["a"]
    assert [rule.when_value for rule in entry.forced_states] == ["a"]
    assert entry.current_input_value == "a" and entry.value_text == "Active"
    items = Mock(return_value={"one": "Alpha", "two": "Beta", "three": "Beta"})
    settings.register_reference_source("items", items)
    settings.register_reference_source("unused", Mock(side_effect=AssertionError))
    server = FastAPI()
    auth = Mock()
    auth.require_actor.return_value.require_actor_user_id.return_value = USER.discord_id
    register_settings_routes(
        server, auth=auth, resolve_app=lambda _: app, operations=node._app_operations,
        api_prefix="/api", traffic_log=logging.getLogger(__name__),
    )
    url = "/api/apps/example/settings/references"
    query = {"key": "cost", "source": "items", "search": "beta", "limit": 1}
    with TestClient(server) as client:
        for override, status in (({"key": "hidden"}, 404), ({"key": "admin"}, 403), ({"source": "unused"}, 404)):
            assert client.post(url, json=query | override).status_code == status
        disabled = SettingCondition(source="admin", values=("active",), targets=("cost",), reason="Disabled")
        with patch.object(settings, "conditions", (disabled,)):
            assert client.post(url, json=query).status_code == 404
        items.assert_not_called()
        first = client.post(url, json=query)
        assert first.json() == {"choices": [{"raw_value": "two", "label": "Beta"}], "has_more": True}
        assert "no-store" in first.headers["cache-control"]
        assert auth.require_access.call_args.kwargs["scopes"] == (NodeApiScope.SETTINGS_READ,)
        second = client.post(url, json=query | {"offset": 1})
        assert second.json() == {"choices": [{"raw_value": "three", "label": "Beta"}], "has_more": False}
        items.side_effect = ValueError("/private/instance/config")
        error = client.post(url, json=query)
        assert error.status_code == 409 and "/private" not in error.text


def test_portal_forwards_only_read_scope_and_validated_query() -> None:
    service = ModWebService()
    server = FastAPI()
    server.include_router(create_workspace_router(service))
    entry = NodeAppEntry(name="example", friendly="Example", node="erin", running=False, enabled=True,
                         supports_mods=False, supports_configs=False, supports_settings=True)
    url = BASE + "/settings/references"
    query = {"key": "game.rules", "source": "items", "search": "dirt"}
    page = {"choices": [{"raw_value": "minecraft:dirt", "label": "Dirt"}], "has_more": False}
    with (
        TestClient(server) as client,
        patch.object(service, "_workspace_entry", AsyncMock(return_value=(USER, NODE, entry))),
        patch.object(service, "_remote_json_async", AsyncMock(return_value=page)) as remote,
    ):
        assert client.post(url, json=query, headers={"Origin": "https://other.test"}).status_code == 403
        assert client.post(url, json=query | {"limit": 0}).status_code == 422
        remote.assert_not_called()
        response = client.post(url, json=query)
        assert response.json() == page and "no-store" in response.headers["cache-control"]
        assert remote.call_args.kwargs["path"] == "/apps/example/settings/references"
        assert remote.call_args.kwargs["scopes"] == (NodeApiScope.SETTINGS_READ,)
        assert remote.call_args.kwargs["json_payload"] == query


def test_beammp_map_lookup_tracks_added_replaced_and_removed_archives(tmp_path: Path) -> None:
    pointer = tmp_path / "ServerConfig.toml"
    pointer.write_text('[General]\nMap = "/levels/retired/info.json"\n')
    archive = tmp_path / "Resources/Client/levels.zip"
    archive.parent.mkdir(parents=True)
    node, app = settings_fixture()
    settings = BeamMP_Settings(pointer)
    _attach_settings(app, settings)

    def levels() -> list[str]:
        query = SettingReferenceQuery(key="Map", source="maps", search="coastal")
        page = asyncio.run(node._app_operations.setting_references(app=app, actor_user_id=USER.discord_id, query=query))
        return [choice.raw_value for choice in page.choices]

    assert levels() == []
    for name in ("coastal_run", "pack/coastal_usa"):
        with zipfile.ZipFile(archive, "w") as package:
            package.writestr(f"levels/{name}/info.json", "{}")
            package.writestr("levels/../coastal_unsafe/info.json", "{}")
        assert levels() == [f"/levels/{name}/info.json"]
        with patch("apps.beammp.zipfile.ZipFile", side_effect=AssertionError("archive reopened")):
            assert levels() == [f"/levels/{name}/info.json"]
    archive.unlink()
    assert levels() == []
    with patch.object(settings, "refresh_choices", side_effect=AssertionError("second scan during write")):
        general = settings.save()["General"]
    assert isinstance(general, dict) and general["Map"] == "/levels/retired/info.json"


def test_minecraft_uses_live_players_managed_mod_ids_and_cached_registry(tmp_path: Path) -> None:
    (tmp_path / "server.properties").write_text("level-name=world\n")
    (tmp_path / "world").mkdir()
    (tmp_path / "world/level.dat").touch()
    mods = tmp_path / "mods"
    mods.mkdir()
    cfg = Minecraft_Config(
        name="minecraft_test", instance_key="test", scope="minecraft", apps_dir=tmp_path, directory=tmp_path, mods_dir=mods,
    )
    with patch.object(config, "DIR_LOG", tmp_path / "logs"):
        app = Minecraft(Mock(), Mock(), cfg)
    assert app.settings and app.mod_catalog
    settings = app.settings.app
    assert settings.reference_options("worlds") == {"world": "world"}
    with patch.object(app, "connected_player_names", side_effect=[("Bee", "Ada"), ()]):
        assert list(settings.reference_options("players")) == ["Ada", "Bee"]
        assert not settings.reference_options("players")
    mod = Mock(reference=ModReference.local("sample.jar"), friendly="Sample")
    mod.name = "sample.jar"
    with patch.object(app.mod_catalog, "list_entries", return_value=(mod,)):
        assert settings.reference_options("mods") == {mod.reference.id: "Sample (sample.jar)"}
    path = app.directory / recipes.REGISTRY_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema_version": 1, "item_ids": ["mod:gold"]}))
    with patch.object(recipes, "read_registry", wraps=recipes.read_registry) as read:
        assert settings.reference_options("items") == {"mod:gold": "mod:gold"}
        assert settings.reference_options("items") == {"mod:gold": "mod:gold"}
        read.assert_called_once()
        path.write_text(json.dumps({"schema_version": 1, "item_ids": ["mod:iron"]}))
        assert settings.reference_options("items") == {"mod:iron": "mod:iron"}
        path.unlink()
        with pytest.raises(SettingsConflictError):
            settings.reference_options("items")


def test_game_catalogues_use_installed_definitions_and_keep_manual_map_input(tmp_path: Path) -> None:
    pointer, mixer = _write_sevendays_xml_files(tmp_path, server_properties={"GameName": "Test"})
    seven = SevenDays_Settings(pointer)
    (mixer.parent / "npc.xml").write_text('<npc><factions><faction name="duke"/></factions></npc>')
    items = mixer.parent / "items.xml"
    items.write_text('<items><item name="axe"><item name="nested"/></item></items>')
    assert seven.reference_options("factions") == {"duke": "duke"}
    assert seven.reference_options("items") == {"axe": "axe"}
    for malformed in ("<items>", "<items><item/></items>", "<other/>"):
        items.write_text(malformed)
        with pytest.raises(SettingsConflictError):
            seven.reference_options("items")
    ensure_gmod_managed_files(tmp_path)
    gmod = Gmod_Settings(gmod_settings_path(tmp_path))
    maps = tmp_path / "garrysmod/maps"
    maps.mkdir(exist_ok=True)
    (maps / "gm_test.bsp").touch()
    (maps / "invalid map.bsp").touch()
    assert gmod.reference_options("maps") == {"gm_test": "gm_test"}
    startup = gmod.get_setting("startup_map")
    assert startup and startup.spec.hints.reference == SettingReference(source="maps", strict=False)
    assert startup.parse_input("gm_workshop") == "gm_workshop"
