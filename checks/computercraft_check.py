"""Ordered ComputerCraft policy edits against isolated world configuration files."""

import asyncio
import tomllib
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from fastapi import HTTPException

from _security import Access_Control
from apps._setting_metadata import SETTING_ISSUES
from apps._setting_models import SettingsEdit
from apps._structured_settings import SetValue, StructuredField
from apps.minecraft import Minecraft, Minecraft_Settings
from apps.minecraft.computercraft import RULES_KEY, ComputerCraftConfig
from checks.node_api_check import _DummyApp, _attach_settings, _build_app
from checks.settings_check import _write_computercraft_config
from node_api.service import NodeApiService


def minecraft_fixture(root: Path, sudo: int) -> tuple[NodeApiService, _DummyApp, Path]:
    properties = root / "server.properties"
    properties.write_text("level-name=world\n")
    path = _write_computercraft_config(root)
    app = _build_app(Mock())
    _attach_settings(app, Minecraft_Settings(properties))
    users = root / "users.json"
    users.write_text(f'{{"sudo": [{sudo}], "admin": [124]}}')
    node = NodeApiService()
    node.set_acl(Access_Control(users))
    return node, app, path


def _rules(path: Path) -> list[dict[str, object]]:
    return tomllib.loads(path.read_text())["http"]["rules"]


def test_rules_cache_respects_group_changes(tmp_path: Path) -> None:
    document = ComputerCraftConfig(_write_computercraft_config(tmp_path))
    previous = document.rules_field("ComputerCraft")
    current = document.rules_field("HTTP & Proxy", previous)
    assert current.group_label == "HTTP & Proxy"
    assert current.value == previous.value
    assert document.rules_field(current.group_label, current) is current


def test_rules_reorder_duplicate_hosts_keep_comments_and_extra_options(tmp_path: Path) -> None:
    node, app, path = minecraft_fixture(tmp_path, 123)
    path.write_text(path.read_text().replace(
        'host = "*"', 'host = "*" # catch-all\nmax_download = 1_024\nuse_proxy = true',
    ).replace("[peripheral]", '[[http.rules]] # port filter\nhost = "*"\nport = 443\ntimeout = 42\n\n[peripheral]'))
    listing = node.build_setting_list(app=app, actor_user_id=123)
    assert listing.structured and listing.revision and app.settings
    assert not any(item.key.startswith(RULES_KEY) for item in app.settings.app.settings_page_options)
    assert app.settings.app.get_setting(RULES_KEY + ".0.host") is None
    field, = listing.structured.fields
    assert isinstance(field, StructuredField) and field.can_edit and field.permission_level == "sudo"
    assert field.shape.ordered and field.shape.items and field.shape.item_label == "Rule"
    assert set(field.shape.items.fields) == {"host", "action", "port"}
    assert field.shape.items.fields["port"].keep_on_omit
    assert isinstance(field.value, list)
    private, catch_all, filtered = field.value
    assert filtered == {"source_index": 2, "host": "*", "port": 443, "action": None}
    assert isinstance(catch_all, dict) and isinstance(filtered, dict)
    # Older clients leave port out of the edit to preserve the original filter.
    without_port = {key: value for key, value in filtered.items() if key != "port"}
    edit = SettingsEdit.model_validate({
        "action": "save", "revision": listing.revision, "values": {"computercraft.http.enabled": "false"},
        "structured": {"version": 1, "changes": {RULES_KEY: {"op": "set", "value": [
            without_port, private, {"host": "example.test", "action": "allow"}, {**catch_all, "host": "*.test"},
        ]}}},
    })
    saved = asyncio.run(node._app_operations.edit_settings(app=app, actor_user_id=123, edit=edit))
    assert saved.structured and saved.revision != listing.revision
    assert _rules(path) == [
        {"host": "*", "port": 443, "timeout": 42},
        {"host": "$private", "action": "deny"},
        {"host": "example.test", "action": "allow"},
        {"host": "*.test", "action": "allow", "max_download": 1024, "use_proxy": True},
    ]
    text = path.read_text()
    assert text.index("# port filter") < text.index("$private") < text.index("# catch-all")
    assert "max_download = 1_024" in text and "# Proxy hostname" in text
    assert tomllib.loads(text)["http"]["enabled"] is False


def test_empty_rules_hide_only_the_exact_generated_deny(tmp_path: Path) -> None:
    _, app, path = minecraft_fixture(tmp_path, 123)
    assert app.settings
    manager = app.settings
    original = path.read_text()
    manager.save(123, structured={RULES_KEY: SetValue(op="set", value=[])})
    generated = path.read_text()
    assert _rules(path) == [{"host": "*", "action": "deny"}]
    assert "# Yukibot" in generated and tomllib.loads(generated)["http"]["enabled"] is True
    manager.load(123)
    field, = manager.snapshot(123).structured
    assert isinstance(field, StructuredField) and field.value == [] and field.empty_warning
    for modified in (
        generated.replace("# Yukibot", "# Mine"),
        generated.replace('host = "*"', 'host = "*"\nport = 443'),
        generated.replace('action = "deny"', 'action = "allow"'),
        generated.replace("[peripheral]", '[[http.rules]]\nhost="example.test"\naction="allow"\n[peripheral]'),
    ):
        path.write_text(modified)
        assert manager.snapshot(123).structured[0].value
    path.write_text(generated)
    manager.save(123, structured={RULES_KEY: SetValue(op="set", value=[{"host": "one.test", "action": "allow"}])})
    assert _rules(path) == [{"host": "one.test", "action": "allow"}]
    assert "# Yukibot" not in path.read_text()
    assert path.read_text().split("[peripheral]")[1] == original.split("[peripheral]")[1]


def test_explicit_deny_does_not_reactivate_a_stale_empty_marker(tmp_path: Path) -> None:
    _, app, path = minecraft_fixture(tmp_path, 123)
    manager = app.settings
    assert manager
    manager.save(123, structured={RULES_KEY: SetValue(op="set", value=[])})
    path.write_text(path.read_text().replace('host = "*"', 'host = "*"\nport = 443 # HTTPS'))
    field, = manager.snapshot(123).structured
    assert field.value == [{"host": "*", "action": "deny", "port": 443, "source_index": 0}]
    manager.save(123, structured={RULES_KEY: SetValue(op="set", value=[
        {"host": "*", "action": "deny", "port": None, "source_index": 0},
    ])})
    assert _rules(path) == [{"host": "*", "action": "deny"}]
    assert "# Yukibot" not in path.read_text()
    assert manager.snapshot(123).structured[0].value


def test_inline_rules_and_unrelated_scalars(tmp_path: Path) -> None:
    _, app, path = minecraft_fixture(tmp_path, 123)
    assert app.settings
    text = path.read_text()
    text = text[:text.index("[[http.rules]]")] + text[text.index("[peripheral]"):]
    path.write_text(text.replace("[http.proxy]", 'rules = [{host="a",action="DENY",limit=4}] # custom\n[http.proxy]'))
    field, = app.settings.app.structured_fields()
    assert isinstance(field.value, list)
    app.settings.save(123, structured={RULES_KEY: SetValue(op="set", value=[
        {"host": "new", "action": "allow"}, *field.value,
    ])})
    assert _rules(path) == [{"host": "new", "action": "allow"}, {"host": "a", "action": "DENY", "limit": 4}]
    assert "# custom" in path.read_text()
    path.write_text(path.read_text().replace('action="DENY"', 'action="unknown"'))
    field, = app.settings.app.structured_fields()
    assert field.unavailable
    before = path.read_bytes()
    app.settings.save(123)
    assert path.read_bytes() == before


def test_malformed_world_toml_does_not_echo_input_or_disable_unrelated_fields(tmp_path: Path) -> None:
    node, app, path = minecraft_fixture(tmp_path, 123)
    path.write_text('[http]\nprivate-data = "value"\nprivate-data = "duplicate"\n')
    listing = node.build_setting_list(app=app, actor_user_id=123)
    assert listing.settings and listing.structured
    field, = listing.structured.fields
    assert not field.can_edit and field.unavailable
    assert "Invalid ComputerCraft TOML" in field.unavailable and "private-data" not in field.unavailable


def test_missing_world_config_invalidates_editor_and_protects_pending_edits(tmp_path: Path) -> None:
    node, app, path = minecraft_fixture(tmp_path, 123)
    manager = app.settings
    assert manager
    enabled = manager.app.get_setting("computercraft.http.enabled")
    assert enabled
    manager.update_setting(123, enabled, "false")
    revision = manager.revision(123)
    path.unlink()
    listing = node.build_setting_list(app=app, actor_user_id=123)
    assert listing.revision and listing.revision != revision
    assert listing.structured and listing.conditions
    rules, = listing.structured.fields
    assert rules.unavailable and not rules.can_edit
    edit = SettingsEdit(action="save", revision=listing.revision, values={})
    with pytest.raises(HTTPException, match="configuration is missing") as conflict:
        asyncio.run(node._app_operations.edit_settings(app=app, actor_user_id=123, edit=edit))
    assert conflict.value.status_code == 409
    assert manager.value_for(enabled, 123) is False and not path.exists()
    manager.load(123)
    reloaded = node.build_setting_list(app=app, actor_user_id=123)
    assert not reloaded.conditions and not reloaded.structured


def test_reloading_another_world_never_transfers_pending_settings(tmp_path: Path) -> None:
    _, app, first = minecraft_fixture(tmp_path, 123)
    other = _write_computercraft_config(tmp_path, level_name="other")
    original = first.read_bytes()
    manager = app.settings
    assert manager
    enabled = manager.app.get_setting("computercraft.http.enabled")
    maximum = manager.app.get_setting("max-players")
    assert enabled and maximum
    manager.update_setting(123, enabled, "false")
    manager.update_setting(123, maximum, "30")
    manager.load(456)
    assert manager.value_for(enabled, 123) is False
    manager.app.pointer.write_text("level-name=other\n")
    manager.load(456)
    assert manager.snapshot(123).pending_keys == {maximum.key}
    manager.save(123)
    assert "max-players=30" in manager.app.pointer.read_text()
    assert first.read_bytes() == other.read_bytes() == original


def test_save_requires_reload_after_external_server_property_changes(tmp_path: Path) -> None:
    node, app, path = minecraft_fixture(tmp_path, 123)
    manager = app.settings
    assert manager
    original = path.read_bytes()
    revision = manager.revision(123)
    properties = manager.app.pointer
    properties.write_text("level-name=world\nmax-players=42\n")
    edit = SettingsEdit(revision=revision, action="save", values={"max-players": "25"})
    with pytest.raises(HTTPException) as conflict:
        asyncio.run(node._app_operations.edit_settings(app=app, actor_user_id=123, edit=edit))
    assert conflict.value.status_code == 409
    assert "max-players=42" in properties.read_text()
    assert path.read_bytes() == original
    reload = SettingsEdit(revision=revision, action="reload", values={})
    asyncio.run(node._app_operations.edit_settings(app=app, actor_user_id=123, edit=reload))
    assert manager.snapshot(123).values["max-players"] == 42
    manager.save(123)
    assert "max-players=42" in properties.read_text()


def test_changed_rule_sources_abort_the_entire_write(tmp_path: Path) -> None:
    node, app, path = minecraft_fixture(tmp_path, 123)
    manager = app.settings
    assert manager
    properties = manager.app.pointer.read_bytes()
    changed = path.read_text().replace("$private", "changed.example")
    edit = SettingsEdit.model_validate({
        "action": "save", "revision": manager.revision(123), "values": {"max-players": "31"},
        "structured": {"version": 1, "changes": {RULES_KEY: {"op": "set", "value": []}}},
    })
    with (
        patch.object(manager.app, "check_files_current", side_effect=lambda: path.write_text(changed)),
        pytest.raises(HTTPException, match="rules changed") as conflict,
    ):
        asyncio.run(node._app_operations.edit_settings(app=app, actor_user_id=123, edit=edit))
    assert conflict.value.status_code == 409
    assert path.read_text() == changed
    assert manager.app.pointer.read_bytes() == properties and manager.snapshot(123).values["max-players"] == 20


def test_live_rules_cannot_overwrite_externally_changed_scalars(tmp_path: Path) -> None:
    _, app, path = minecraft_fixture(tmp_path, 123)
    manager = app.settings
    assert manager
    item = manager.app.get_setting("computercraft.peripheral.modem_range")
    assert item
    manager.update_setting(123, item, "42")
    changed = path.read_text().replace("modem_range = 64", "modem_range = 90")
    assert "modem_range = 90" in changed
    path.write_text(changed)
    manager.snapshot(123)
    with pytest.raises(ValueError, match="changed on disk"):
        manager.save(123)
    assert path.read_text() == changed
    assert manager.value_for(item, 123) == 42


def test_invalid_rules_stale_config_world_switch_and_permissions(tmp_path: Path) -> None:
    node, app, path = minecraft_fixture(tmp_path, 123)
    other = _write_computercraft_config(tmp_path, level_name="other")
    assert app.settings
    manager = app.settings
    properties = manager.app.pointer
    original = path.read_bytes()
    actor = 123
    enabled = manager.app.get_setting("computercraft.http.enabled")
    assert enabled
    manager.update_setting(actor, enabled, "false")
    revision = manager.revision(actor)

    def submit(value: object, user: int = actor, /, **values: str) -> None:
        edit = SettingsEdit.model_validate({
            "action": "save", "revision": revision if user == actor else manager.revision(user), "values": values,
            "structured": {"version": 1, "changes": {RULES_KEY: {"op": "set", "value": value}}},
        })
        asyncio.run(node._app_operations.edit_settings(app=app, actor_user_id=user, edit=edit))

    restricted = node.build_setting_list(app=app, actor_user_id=124)
    assert restricted.structured and not restricted.structured.fields[0].can_edit
    with pytest.raises(HTTPException) as denied:
        submit([], 124)
    assert denied.value.status_code == 403
    valid = {"host": "api.test", "action": "deny", "source_index": 1}
    for value, index, key in (
        ([valid, valid], 1, "source_index"), ([dict(valid, source_index=2)], 0, "source_index"),
        ([dict(valid, source_index=False)], 0, "source_index"), ([dict(valid, host=" ")], 0, "host"),
        ([dict(valid, action="oops")], 0, "action"), ([dict(valid, port=65536)], 0, "port"),
        ([dict(valid, unmanaged=True)], 0, "unmanaged"), ([dict(valid, host=3)], 0, "host"),
    ):
        with pytest.raises(HTTPException) as problem:
            submit(value)
        assert problem.value.status_code == 400
        issue, = SETTING_ISSUES.validate_python(problem.value.detail)
        assert issue.loc == ("structured", "changes", RULES_KEY, "value", index, key)
    with pytest.raises(HTTPException, match="reload settings before editing ComputerCraft"):
        submit([], **{"level-name": "other"})
    assert path.read_bytes() == other.read_bytes() == original
    assert properties.read_text() == "level-name=world\n"
    assert manager.revision(actor) == revision and manager.value_for(enabled, actor) is False
    path.write_bytes(original + b"\n# external change\n")
    with pytest.raises(HTTPException) as stale:
        submit([])
    assert stale.value.status_code == 412
    assert path.read_text().endswith("# external change\n")


@pytest.mark.parametrize("name", [".", "..", "../other", "nested/../other", "/other", r"C:\world", r"..\other"])
def test_level_name_requires_an_instance_subfolder(tmp_path: Path, name: str) -> None:
    _, app, _ = minecraft_fixture(tmp_path, 123)
    manager = app.settings
    assert manager
    level = manager.app.get_setting("level-name")
    assert level
    before = manager.app.pointer.read_bytes()
    with pytest.raises(ValueError, match="Level Name"):
        manager.save(123, edits=[(level, name)])
    assert manager.app.pointer.read_bytes() == before


def test_nested_world_and_save_roots_use_the_exact_level(tmp_path: Path) -> None:
    _, app, _ = minecraft_fixture(tmp_path, 123)
    manager = app.settings
    assert manager
    level = manager.app.get_setting("level-name")
    assert level
    target = _write_computercraft_config(tmp_path, level_name="worlds/second  ")
    manager.save(123, edits=[(level, "worlds/second  ")])
    manager.load(123)
    game = object.__new__(Minecraft)
    game.directory = tmp_path
    game._file_settings = manager.app.pointer
    game.settings = manager
    (target.parent.parent / "level.dat").touch()
    level_id = "worlds/second  "
    assert game.resolve_save_file(f"world/{level_id}") == target.parent.parent
    assert game.settings.app.reference_options("worlds")[level_id] == level_id
    roots = {root.id: root for root in game.config_file_roots}
    assert roots["server-config"].path == target.parent
    validate = roots["server"].content_validator
    assert validate
    validate(manager.app.pointer.read_text())
    with pytest.raises(ValueError, match="Level Name"):
        validate(r"level-name=\u002e\u002e/other")
    with pytest.raises(ValueError, match="Duplicate"):
        validate("level-name=first\nlevel-name=other")
    with pytest.raises(ValueError, match="folder"):
        validate("level-name=server.properties")
    enabled = manager.app.get_setting("computercraft.http.enabled")
    assert enabled
    manager.save(123, edits=[(enabled, "false")])
    assert not tomllib.loads(target.read_text())["http"]["enabled"]


def test_unused_default_world_is_never_resolved(tmp_path: Path) -> None:
    root = tmp_path / "instance"
    _write_computercraft_config(root, level_name="worlds/play")
    (root / "world").symlink_to(tmp_path, target_is_directory=True)
    properties = root / "server.properties"
    properties.write_text("level-name=worlds/play\n")
    settings = Minecraft_Settings(properties)
    assert settings.structured_fields()
    properties.write_text("level-name=world\n")
    with pytest.raises(ValueError, match="inside the instance"):
        settings.load()


def test_retargeted_config_cannot_leave_the_instance(tmp_path: Path) -> None:
    instance = tmp_path / "instance"
    instance.mkdir()
    _, app, config = minecraft_fixture(instance, 123)
    manager = app.settings
    assert manager
    other = _write_computercraft_config(tmp_path / "other")
    before = other.read_bytes()
    config.unlink()
    config.symlink_to(other)
    field, = manager.snapshot(123).structured
    assert field.unavailable
    enabled = manager.app.get_setting("computercraft.http.enabled")
    assert enabled
    with pytest.raises(ValueError, match="inside the instance"):
        manager.save(123, edits=[(enabled, "false")])
    assert other.read_bytes() == before
    with pytest.raises(ValueError, match="inside the instance"):
        manager.load(123)
