"""Exercise Configs against real app storage, actor permissions and Settings."""

import asyncio
import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.testclient import TestClient

from _security import Power_Level
from apps._config import App_Config
from apps._config_files import AppConfigFileRoot, ConfigChangedError, ConfigFiles
from apps._config_models import MAX_CONFIG_FILE_BYTES, AppConfigFileKind, ConfigCatalogue, ConfigDocument
from apps._config_syntax import ConfigSyntax, config_syntax
from apps._settings import SettingsConflictError, Settings_Manager
from apps.ets import ETS, ETS_Settings
from apps.factorio import Factorio, FactorioMapExchangeData
from apps._generation_models import GenerationState
from apps.factorio.generation import generation_state
from apps.minecraft import Minecraft, Minecraft_Settings
from apps.sevendays import SevenDays, SevenDays_Settings
from checks.settings_check import _factorio_settings_with_instance_config, _write_computercraft_config, _write_sevendays_xml_files
from checks.storage_helpers import concurrent_edit, game, minecraft_config, workspace
from checks.workspace_shell_check import BASE, NODE, USER
from node_api.service import NodeApiService
from node_auth import NodeApiScope
from web_api.config_routes import create_config_router
from web_dash.service import ModWebService

CONFIGS = "/api/node/apps/example/configs"
SERVER = "server/server.properties"


def minecraft(path: Path) -> Minecraft:
    app = game(Minecraft, path)
    app.cfg = minecraft_config(path)
    app._file_settings = path / "server.properties"
    app._file_settings.write_text("level-name=alpha\nmotd=original\n")
    app.settings = Settings_Manager(app.cfg, Minecraft_Settings(app._file_settings))
    app.invalidate_client_pack_content = Mock()
    return app


def read(client: TestClient, file_id: str = SERVER) -> ConfigDocument:
    response = client.get(f"{CONFIGS}/file", params={"file_id": file_id})
    assert response.is_success, response.text
    return ConfigDocument.model_validate(response.json())


def edit(document: ConfigDocument, content: str) -> dict[str, str]:
    return {"id": document.file.id, "revision": document.revision, "content": content}


def test_minecraft_listing_does_not_read_the_world_or_scan_mods(tmp_path: Path) -> None:
    app = minecraft(tmp_path)
    with (
        patch.object(app, "_world_directory_path", side_effect=AssertionError("world discovery")),
        patch.object(app, "mods_with_kubejs", side_effect=AssertionError("mod discovery")),
    ):
        assert app.supports_config_files
        minimum = app.lowest_config_file_read_level
        overview = app.config_files(Power_Level.root, discover=False)
    assert minimum == overview.lowest_read_level == app.config_files(Power_Level.root).lowest_read_level


def test_revalidate_access_and_revision_on_every_mutation(tmp_path: Path) -> None:
    app = minecraft(tmp_path)
    enabled = Mock(return_value=[SimpleNamespace(name="kubejs-forge-1.0.0.jar")])
    app.mods = Mock(list_mods=enabled)
    app.check_running = Mock(return_value=True)
    mod = tmp_path / "config" / "test.json"
    mod.parent.mkdir()
    mod.write_text("{}")
    script = {"root_id": "kubejs-server-scripts", "relative_path": "custom/hello.js", "content": "hello"}
    with workspace(app) as (client, _, acl, access):
        acl.level_of.return_value = Power_Level.visitor
        catalogue = ConfigCatalogue.model_validate(client.get(f"{CONFIGS}/catalogue").json())
        enabled.assert_called_once()
        assert [entry.id for entry in catalogue.configs] == ["mod-configs/test.json"]
        assert not catalogue.configs[0].can_write
        assert client.get(f"{CONFIGS}/file", params={"file_id": SERVER}).status_code == 403
        assert client.get(f"{CONFIGS}/download", params={"root_id": "server"}).status_code == 403
        assert client.post(f"{CONFIGS}/create", json=script).status_code == 403
        acl.level_of.return_value = Power_Level.root
        document = read(client, "mod-configs/test.json")
        assert document.file.can_write
        assert access.call_args.kwargs["scopes"] == (NodeApiScope.CONFIGS_READ,)
        acl.level_of.return_value = Power_Level.visitor
        assert client.post(f"{CONFIGS}/write", json=edit(document, "[]")).status_code == 403
        acl.level_of.return_value = Power_Level.root
        response = client.post(f"{CONFIGS}/write", json={"id": SERVER, "content": "private-data"})
        assert response.status_code == 422 and "private-data" not in response.text
        with app.reserve_save_settings():
            assert client.post(f"{CONFIGS}/write", json=edit(document, "[]")).status_code == 409
        mod.write_text("[42]")
        assert client.post(f"{CONFIGS}/write", json=edit(document, "[]")).status_code == 412
        assert mod.read_text() == "[42]"
        app.invalidate_client_pack_content.assert_not_called()
        created = ConfigDocument.model_validate(client.post(f"{CONFIGS}/create", json=script).json())
        assert access.call_args.kwargs["scopes"] == (NodeApiScope.CONFIGS_WRITE,)
        assert created.file.can_delete
        assert client.post(f"{CONFIGS}/create", json=script).status_code == 409
        updated = ConfigDocument.model_validate(client.post(f"{CONFIGS}/write", json=edit(created, "updated")).json())
        assert read(client, updated.file.id) == updated
        selection = {"id": updated.file.id, "revision": created.revision}
        assert client.post(f"{CONFIGS}/delete", json=selection).status_code == 412
        selection["revision"] = updated.revision
        assert client.post(f"{CONFIGS}/delete", json=selection).is_success
        assert client.post(f"{CONFIGS}/delete", json=selection).status_code == 412
        assert app.invalidate_client_pack_content.call_count == 3


@pytest.mark.parametrize("structured", [False, True])
def test_edit_during_staging_keeps_the_game_version(tmp_path: Path, structured: bool) -> None:
    app = minecraft(tmp_path)
    files = app.config_files(Power_Level.root)
    original = files.read(SERVER)
    with concurrent_edit(app._file_settings, b"motd=game changed this while saving\n"):
        if structured:
            assert app.settings
            motd = app.settings.app.get_setting("motd")
            assert motd
            with pytest.raises(SettingsConflictError):
                app.settings.save(USER.discord_id, edits=[(motd, "stale")])
            assert motd.value == "original"
        else:
            with pytest.raises(ConfigChangedError):
                files.write(SERVER, "motd=stale", revision=original.revision)


def test_computercraft_edit_during_staging_cancels_both_writes(tmp_path: Path) -> None:
    pointer = _write_computercraft_config(tmp_path, level_name="alpha")
    app = minecraft(tmp_path)
    assert app.settings
    enabled = app.settings.app.get_setting("computercraft.http.enabled")
    motd = app.settings.app.get_setting("motd")
    assert enabled and motd
    original = app._file_settings.read_bytes()
    with concurrent_edit(pointer, pointer.read_bytes() + b"# game edit\n"), pytest.raises(SettingsConflictError):
        app.settings.save(USER.discord_id, edits=[(motd, "new"), (enabled, "false")])
    assert app._file_settings.read_bytes() == original
    assert enabled.value is True and motd.value == "original"


def test_concurrent_instance_edit_keeps_other_instances_and_cancels_save(tmp_path: Path) -> None:
    settings, cfg, instances = _factorio_settings_with_instance_config(tmp_path)
    manager = Settings_Manager(cfg, settings)
    selection = settings.get_setting("factorio_save_selection")
    assert selection
    original = settings.pointer.read_bytes()
    edited = b'{"alpha":{"enabled":true},"other":{"enabled":true}}'
    with concurrent_edit(instances, edited), pytest.raises(SettingsConflictError):
        manager.save(USER.discord_id, edits=[(selection, "fresh")])
    assert settings.pointer.read_bytes() == original
    assert not cfg.factorio_create_fresh_world


def test_create_publishes_complete_files_and_never_replaces_another_creator(tmp_path: Path) -> None:
    root = AppConfigFileRoot("mods", "Mods", tmp_path, AppConfigFileKind.MOD, allow_file_creation=True)
    files = ConfigFiles((root,), Power_Level.user, Power_Level.user, Power_Level.user)
    target = tmp_path / "settings.json"

    def competing_create(destination: Path, staged: Path) -> None:
        assert not destination.exists()
        assert staged.read_bytes() == b'{"new":true}'
        destination.write_text("{}")
        raise FileExistsError

    with patch.object(Path, "hardlink_to", competing_create), pytest.raises(FileExistsError):
        files.create("mods", target.name, '{"new":true}')
    assert target.read_text() == "{}"
    assert list(tmp_path.iterdir()) == [target]


def test_world_switch_invalidates_identical_files_and_settings_snapshots(tmp_path: Path) -> None:
    app = minecraft(tmp_path)
    assert app.settings
    paths = [tmp_path / level / "serverconfig" / "test.toml" for level in ("alpha", "beta")]
    for path in paths:
        path.parent.mkdir(parents=True)
        path.write_text("value=1\r\n")
    actor = USER.discord_id
    previous = app.settings.snapshot(actor)
    with workspace(app) as (client, _, acl, _):
        acl.level_of.return_value = Power_Level.root
        world = read(client, "server-config/test.toml")
        assert world.content == "value=1\r\n"
        server = read(client)
        assert client.post(f"{CONFIGS}/write", json=edit(server, "level-name=beta\n")).is_success
        assert app._world_directory_path() == tmp_path / "beta"
        assert client.post(f"{CONFIGS}/write", json=edit(world, "value=2")).status_code == 412
        beta = read(client, world.file.id)
        assert beta.revision != world.revision
        app._file_settings.write_bytes(server.content.encode())
        assert client.post(f"{CONFIGS}/write", json=edit(beta, "value=2")).status_code == 412
        assert all(path.read_text() == "value=1\n" for path in paths)
    with pytest.raises(SettingsConflictError, match="Configuration changed"):
        app.settings.save(actor, snapshot=previous)


def test_settings_incompatible_raw_value_survives_restart_and_is_repairable(tmp_path: Path) -> None:
    app = minecraft(tmp_path)
    actor = USER.discord_id
    unsupported = "level-name=beta\nmax-players=unlimited\n"
    with workspace(app) as (client, _, acl, _):
        acl.level_of.return_value = Power_Level.root
        response = client.post(f"{CONFIGS}/write", json=edit(read(client), unsupported))
        assert response.is_success
        result = ConfigDocument.model_validate(response.json())
        assert result.settings_warning and "unlimited" not in result.settings_warning
        assert app._file_settings.read_text() == unsupported
        assert app._world_directory_path() == tmp_path / "beta"
        assert app.listening_port_claims[0].port == 25565
        assert app.settings and app.settings.app.config_warning
        app.settings = Settings_Manager(app.cfg, Minecraft_Settings(app._file_settings, allow_incompatible=True))
        assert client.get(f"{CONFIGS}/catalogue").json()["settings_warning"] == result.settings_warning
        assert read(client).content == unsupported
        with pytest.raises(HTTPException) as error:
            node = NodeApiService()
            node.set_acl(Mock())
            node.build_setting_list(app=app, actor_user_id=actor)
        assert error.value.status_code == 409
        with pytest.raises(SettingsConflictError):
            app.settings.save(actor)
        fixed = edit(result, unsupported.replace("unlimited", "128"))
        assert client.post(f"{CONFIGS}/write", json=fixed).json()["settings_warning"] is None
        assert app.settings.snapshot(actor)
        players = app.settings.app.get_setting("max-players")
        assert players and players.value == 128


@pytest.mark.parametrize("override", [None, 25578])
def test_minecraft_launch_follows_current_rcon_settings(tmp_path: Path, override: int | None) -> None:
    app = minecraft(tmp_path)
    app.cfg.api_port = override
    app._server_properties = None
    app._rcon_host, app._rcon_port = app._rcon_endpoint()
    previous = app._relay = Mock(teardown=AsyncMock())
    source = "enable-rcon=true\nrcon.port=25579\nmax-players=unlimited\n"
    app.write_config_file(SERVER, source)
    assert app._relay is previous
    assert any(claim.port == 25579 for claim in app.listening_port_claims)
    with patch("apps.minecraft.RconClient") as client:
        asyncio.run(app._refresh_rcon())
        asyncio.run(app._refresh_rcon())
        if override is None:
            previous.teardown.assert_awaited_once()
            client.assert_called_once_with(app.check_running, 25579, host="localhost", label="minecraft:example")
        else:
            previous.teardown.assert_not_awaited()
            client.assert_not_called()
        assert app._rcon_port == (override or 25579)
    assert app._file_settings.read_text() == source
    app._file_settings.write_text("enable-rcon=true\nrcon.port=unknown\n")
    with pytest.raises(ValueError, match="rcon.port"):
        _ = app.listening_port_claims


def test_saved_config_reports_refresh_failure_and_can_reload(tmp_path: Path) -> None:
    app = minecraft(tmp_path)
    assert app.settings
    with (
        workspace(app) as (client, _, acl, _),
        patch.object(app.settings.app, "_load", side_effect=OSError("private")),
        patch.object(app, "invalidate_client_pack_content", side_effect=ValueError("private")),
    ):
        acl.level_of.return_value = Power_Level.root
        result = client.post(f"{CONFIGS}/write", json=edit(read(client), "motd=updated\n"))
        assert result.is_success and "private" not in result.text
        saved = ConfigDocument.model_validate(result.json())
        assert saved.warning and "client pack" in saved.warning
        assert saved.settings_warning and saved.content == app._file_settings.read_text()
        assert read(client).revision == saved.revision
        with pytest.raises(SettingsConflictError):
            app.settings.save(USER.discord_id)

    node = NodeApiService()
    node.set_acl(Mock(perm_check=AsyncMock()))
    asyncio.run(node.reload_settings(app=app, actor_user_id=USER.discord_id))
    assert app.settings.snapshot(USER.discord_id).values["motd"] == "updated"


def test_expanded_game_limit_is_never_clamped_by_settings(tmp_path: Path) -> None:
    app = game(ETS, tmp_path)
    app.cfg = App_Config(name="ets_alpha", instance_key="alpha", directory=tmp_path, apps_dir=tmp_path, scope="ets")
    pointer = app.config_file_roots[0].path
    pointer.parent.mkdir(parents=True)
    pointer.write_text("max_players: 8\n")
    app.settings = Settings_Manager(app.cfg, ETS_Settings(pointer))
    raw = app.write_config_file("server/server_config.sii", "max_players: 16\n")
    assert raw.settings_warning
    with pytest.raises(SettingsConflictError):
        app.settings.save(USER.discord_id)
    assert pointer.read_text() == "max_players: 16\n"
    app.cfg.enabled = True
    app.start = AsyncMock()
    with (
        workspace(app) as (_, manager, *_),
        patch.object(manager, "start_blocker", return_value=None) as check,
        patch.object(manager, "_claim_listening_ports") as claim,
        patch.object(manager, "_notify_app_lifecycle"),
        patch.object(app, "verify_published_client_pack"),
        patch.object(app.settings.app, "save") as rewrite,
    ):
        asyncio.run(manager._launch(app))
        rewrite.assert_not_called()
        assert check.call_count == 2
        claim.assert_called_once_with(app)
        app.start.assert_awaited_once()
    assert pointer.read_bytes() == raw.content.encode()
    repaired = app.write_config_file(raw.file.id, "max_players: 7\n")
    assert repaired.settings_warning is None
    assert app.settings.snapshot(USER.discord_id).values["max_players"] == 7


@pytest.mark.parametrize("value", [{"format": "future"}, ["one", "two"], None, 17, True])
def test_extended_json_fields_are_never_stringified_by_settings(tmp_path: Path, value: object) -> None:
    app = game(Factorio, tmp_path)
    settings, app.cfg, _ = _factorio_settings_with_instance_config(tmp_path)
    app.settings = Settings_Manager(app.cfg, settings)
    raw = json.dumps({"name": value, "description": "future"})
    saved = app.write_config_file("server/server-settings.json", raw)
    assert saved.settings_warning and "future" not in saved.settings_warning
    with pytest.raises(SettingsConflictError):
        app.settings.save(USER.discord_id)
    app.settings.refresh_from_disk()
    assert settings.pointer.read_text() == raw


@pytest.mark.parametrize("raw", [
    '{"future":{"key":1,"key":2}}',
    '{"future":1e999}',
    '{"future":1e-999}',
    r'{"name":"\ud800"}',
])
def test_factorio_keeps_valid_json_that_structured_editors_cannot_rewrite(tmp_path: Path, raw: str) -> None:
    app = game(Factorio, tmp_path)
    settings, app.cfg, _ = _factorio_settings_with_instance_config(tmp_path)
    app.settings = Settings_Manager(app.cfg, settings)
    saved = app.write_config_file("server/server-settings.json", raw)
    assert saved.settings_warning
    with pytest.raises(SettingsConflictError):
        app.settings.save(USER.discord_id)
    assert settings.pointer.read_text() == raw
    for name in ("map-settings", "map-gen-settings"):
        (settings.pointer.parent / f"{name}.json").write_text("{}")
    app.write_config_file("map-settings/map-settings.json", raw)
    state = generation_state(app)
    assert state.load_error and state.revision is None
    assert app.read_config_file("map-settings/map-settings.json").content == raw


def test_minecraft_settings_require_complete_unicode_escapes(tmp_path: Path) -> None:
    app = minecraft(tmp_path)
    assert app.settings
    raw = r"motd=\ud83d"
    assert app.write_config_file(SERVER, raw).settings_warning
    with pytest.raises(SettingsConflictError):
        app.settings.save(USER.discord_id)
    assert app._file_settings.read_text() == raw
    assert not app.write_config_file(SERVER, raw + r"\ude00").settings_warning
    assert app.settings.snapshot(USER.discord_id).values["motd"] == "\U0001f600"


def test_compatible_launch_preserves_format_and_reloads_external_changes(tmp_path: Path) -> None:
    app = minecraft(tmp_path)
    assert app.settings
    original = b"# first\r\nmotd  :  changed\r\nmax-players=034\r\n"
    app._file_settings.write_bytes(original)
    with patch.object(app.settings.app, "save") as save:
        app.settings.refresh_from_disk()
        app.settings.refresh_from_disk()
        save.assert_not_called()
    assert app._file_settings.read_bytes() == original
    assert app.settings.snapshot(USER.discord_id).values["motd"] == "changed"


def test_sevendays_launch_syncs_only_managed_values_and_tracks_the_change(tmp_path: Path) -> None:
    pointer, mixer = _write_sevendays_xml_files(
        tmp_path, server_properties={"ServerPort": "27000", "GameName": "Test"},
    )
    config = App_Config(
        name="sevendays_alpha", instance_key="alpha", directory=tmp_path, apps_dir=tmp_path,
        scope="sevendays", join_port=26900,
    )
    app = game(SevenDays, tmp_path)
    app.cfg = config
    app._maintenance_lock = asyncio.Lock()
    manager = app.settings = Settings_Manager(config, SevenDays_Settings(pointer, maintenance_lock=app._maintenance_lock))
    pointer.write_text(pointer.read_text().replace("<ServerSettings>", "<ServerSettings><!-- keep -->"))
    original = mixer.read_bytes()
    app._prepare_serverconfig(pointer)
    assert "<!-- keep -->" in pointer.read_text() and 'value="26900"' in pointer.read_text()
    assert mixer.read_bytes() == original
    manager.app.check_files_current()
    with patch("apps.sevendays.atomic_write_files") as write:
        app._prepare_serverconfig(pointer)
        write.assert_not_called()
    config.join_port = 26903
    with concurrent_edit(pointer, pointer.read_bytes() + b"<!-- game edit -->"), pytest.raises(SettingsConflictError):
        app._prepare_serverconfig(pointer)


def test_steam_token_update_uses_config_reservation_and_refreshes_settings(tmp_path: Path) -> None:
    app = game(ETS, tmp_path)
    app.cfg = App_Config(name="ets_alpha", instance_key="alpha", directory=tmp_path, apps_dir=tmp_path, scope="ets")
    pointer = app.config_file_roots[0].path
    pointer.parent.mkdir(parents=True)
    pointer.write_bytes(b'max_players: 8\r\nserver_logon_token: ""\r\n')
    app.settings = Settings_Manager(app.cfg, ETS_Settings(pointer))
    token = "A0B1C2D3E4F5G6H7I8J9K0L1M2"
    with app.reserve_config_files(Power_Level.root) as files:
        previous = files.read("server/server_config.sii")
        with pytest.raises(SettingsConflictError):
            app.set_steam_game_server_login_token(token)
    app.set_steam_game_server_login_token(token)
    assert pointer.read_bytes() == f"max_players: 8\r\nserver_logon_token: {token}\r\n".encode()
    app.settings.app.check_files_current()
    with app.reserve_config_files(Power_Level.root) as files, pytest.raises(ConfigChangedError):
        files.write(previous.file.id, previous.content, revision=previous.revision)
    with concurrent_edit(pointer, pointer.read_bytes() + b"# game edit\n"), pytest.raises(SettingsConflictError):
        app.set_steam_game_server_login_token(None)


@pytest.mark.parametrize("draft_only", [True, False])
def test_in_flight_settings_operations_cannot_overwrite_newer_edits(tmp_path: Path, draft_only: bool) -> None:
    manager = minecraft(tmp_path).settings
    assert manager
    actor = USER.discord_id
    motd = manager.app.get_setting("motd")
    assert motd
    snapshot = manager.snapshot(actor)
    if draft_only:
        manager.update_setting(actor, motd, "newer")
    else:
        manager.save(actor + 1, edits=[(motd, "newer")])
    with pytest.raises(SettingsConflictError, match="Configuration changed"):
        manager.save(actor, edits=[(motd, "stale")], snapshot=snapshot)
    with pytest.raises(SettingsConflictError, match="Configuration changed"):
        manager.load(actor, snapshot=snapshot)
    assert manager.value_for(motd, actor) == "newer"


@pytest.mark.parametrize("action", ["update", "save", "reload"])
def test_draft_actions_recheck_changes_during_authorisation(tmp_path: Path, action: str) -> None:
    app = minecraft(tmp_path)
    manager = app.settings
    assert manager
    actor = USER.discord_id
    motd = manager.app.get_setting("motd")
    assert motd
    node = NodeApiService()

    async def change_draft(*_: object) -> None:
        manager.update_setting(actor, motd, "later")

    node.set_acl(Mock(perm_check=change_draft))
    with pytest.raises(HTTPException) as error:
        if action == "update":
            asyncio.run(node.update_setting(app=app, actor_user_id=actor, setting_key=motd.key, value="earlier"))
        else:
            operation = node.save_settings if action == "save" else node.reload_settings
            asyncio.run(operation(app=app, actor_user_id=actor))
    assert error.value.status_code == 409
    assert manager.value_for(motd, actor) == "later"
    assert manager.has_pending_changes(actor)
    assert "motd=original" in app._file_settings.read_text()


def test_draft_cannot_follow_a_world_switch_during_authorisation(tmp_path: Path) -> None:
    for name in ("alpha", "beta"):
        _write_computercraft_config(tmp_path, level_name=name)
    app = minecraft(tmp_path)
    actor = USER.discord_id
    node = NodeApiService()

    async def switch_world(*_: object) -> None:
        app.write_config_file(SERVER, "level-name=beta\n")

    node.set_acl(Mock(perm_check=switch_world))
    key = "computercraft.http.enabled"
    with pytest.raises(HTTPException) as error:
        asyncio.run(node.update_setting(app=app, actor_user_id=actor, setting_key=key, value="false"))
    assert error.value.status_code == 409
    assert app.settings and not app.settings.has_pending_changes(actor)
    assert app.settings.snapshot(actor).values[key] is True


def test_another_settings_save_marks_only_overlapping_drafts_for_review(tmp_path: Path) -> None:
    app = minecraft(tmp_path)
    manager = app.settings
    assert manager
    actor = USER.discord_id
    motd = manager.app.get_setting("motd")
    players = manager.app.get_setting("max-players")
    assert motd and players
    manager.update_setting(actor, motd, "pending")
    manager.update_setting(actor + 1, players, "42")
    manager.save(actor + 2, edits=[(motd, "newer")])
    manager.save(actor + 1)
    with pytest.raises(SettingsConflictError, match="pending setting"):
        manager.save(actor)
    assert manager.value_for(motd, actor) == "pending"
    assert "motd=newer" in app._file_settings.read_text()
    manager.update_setting(actor, motd, "pending")
    manager.save(actor)
    assert "motd=pending" in app._file_settings.read_text()
    assert "max-players=42" in app._file_settings.read_text()


def test_save_recovery_respects_raw_configs_and_reconciles_drafts(tmp_path: Path) -> None:
    app = minecraft(tmp_path)
    app.settings = Settings_Manager(app.cfg, Minecraft_Settings(app._file_settings, allow_incompatible=True))
    manager = app.settings
    motd = manager.app.get_setting("motd")
    assert motd
    manager.update_setting(USER.discord_id, motd, "pending")
    source = "motd=restored\nmax-players=unlimited\n"
    app._file_settings.write_text(source)
    asyncio.run(app.recover_saves())
    assert manager.app.config_warning
    assert app._file_settings.read_text() == source
    app._file_settings.write_text("motd=restored\n")
    asyncio.run(app.recover_saves())
    assert manager.app.config_warning is None
    with pytest.raises(SettingsConflictError, match="pending setting"):
        manager.save(USER.discord_id)


def test_drafts_survive_refresh_and_conflicting_edits_need_review(tmp_path: Path) -> None:
    app = minecraft(tmp_path)
    manager = app.settings
    assert manager
    actor = USER.discord_id
    motd = manager.app.get_setting("motd")
    assert motd
    manager.update_setting(actor, motd, "pending")
    app.write_config_file(SERVER, "motd=original\nmax-players=42\n")
    assert manager.value_for(motd, actor) == "pending"
    assert manager.value_for(motd, actor + 1) == "original"
    app.write_config_file(SERVER, "motd=raw\nmax-players=42\n")
    assert manager.value_for(motd, actor + 1) == "raw"
    with pytest.raises(SettingsConflictError, match="pending setting"):
        manager.save(actor)
    raw = app.read_config_file(SERVER)
    manager.update_setting(actor, motd, "reviewed")
    manager.save(actor)
    assert "motd=reviewed" in app._file_settings.read_text()
    with app.reserve_config_files(Power_Level.root) as files, pytest.raises(ConfigChangedError):
        files.write(SERVER, raw.content, revision=raw.revision)


@pytest.mark.parametrize(("extension", "valid", "invalid"), [
    ("json", "{}", '{"private": NaN}'),
    ("TOML", "a=true", "a=private"),
    ("xml", "<settings/>", "<private>"),
    ("yml", "key: !tag value", "private: ["),
    ("yaml", "key: foo\n---\nkey: !custom value", "key: foo\n---\nprivate: ["),
    ("ini", "key=value", "[private"),
    ("properties", r"key=\u0041", r"private=\uBAD"),
])
def test_syntax_validation_on_creation_and_write(tmp_path: Path, extension: str, valid: str, invalid: str) -> None:
    root = AppConfigFileRoot("test", "Test", tmp_path, AppConfigFileKind.MOD, suffixes=frozenset(), allow_file_creation=True)
    files = ConfigFiles((root,), Power_Level.user, Power_Level.sudo, Power_Level.sudo)
    name = f"config.{extension}"
    with pytest.raises(ValueError, match="Invalid") as error:
        files.create(root.id, name, invalid)
    assert "private" not in str(error.value)
    document = files.create(root.id, name, valid)
    with pytest.raises(ValueError, match="Invalid"):
        files.write(document.file.id, invalid, revision=document.revision)
    assert files.read(document.file.id) == document


def test_syntax_override_can_be_per_file_and_keeps_game_validator(tmp_path: Path) -> None:
    validator = Mock()
    root = AppConfigFileRoot(
        "mods", "Mods", tmp_path, AppConfigFileKind.MOD, allow_file_creation=True,
        syntax=lambda path: ConfigSyntax.TEXT if path.name == "special.json" else config_syntax(path),
        content_validator=validator,
    )
    files = ConfigFiles((root,), Power_Level.user, Power_Level.sudo, Power_Level.sudo)
    files.create(root.id, "special.json", "extended syntax")
    with pytest.raises(ValueError, match="Invalid JSON"):
        files.create(root.id, "normal.json", "extended syntax")
    validator.assert_called_once_with("extended syntax")


def test_config_roots_reject_linked_parents(tmp_path: Path) -> None:
    app = game(Factorio, tmp_path / "instance")
    app.scope = "factorio"
    app.directory.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "server-settings.json").write_text("{}")
    target = outside / "mod-settings.dat"
    target.write_bytes(b"original")
    for name in ("data", "mods"):
        (app.directory / name).symlink_to(outside, target_is_directory=True)
    files = app.config_files(Power_Level.root)
    assert files.catalogue() == ((), ())
    with pytest.raises(ValueError, match="links"):
        files.read("server/server-settings.json")
    with pytest.raises(HTTPException, match="links"):
        NodeApiService().delete_factorio_mod_settings(app=app)
    assert target.read_bytes() == b"original"


def test_factorio_upload_publishes_only_completed_files(tmp_path: Path) -> None:
    app = game(Factorio, tmp_path)
    app.scope = "factorio"
    target = tmp_path / "mods" / "mod-settings.dat"
    target.parent.mkdir()
    target.write_bytes(b"original")
    node = NodeApiService()

    def upload() -> None:
        stream = UploadFile(BytesIO(b"replacement"), filename=target.name)
        asyncio.run(node.upload_factorio_mod_settings(
            app=app, upload=stream, upload_name=target.name, actor_user_id=USER.discord_id,
        ))
        assert stream.file.closed

    with patch.object(Path, "replace", side_effect=OSError("failed")), pytest.raises(OSError, match="failed"):
        upload()
    with app.reserve_save_settings(), pytest.raises(HTTPException) as busy:
        upload()
    assert busy.value.status_code == 409
    assert target.read_bytes() == b"original"
    assert list(target.parent.iterdir()) == [target]
    upload()
    assert target.read_bytes() == b"replacement"
    assert list(target.parent.iterdir()) == [target]


@pytest.mark.parametrize("changed", ["map-settings", "map-gen-settings"])
def test_factorio_generation_guards_both_files_across_all_writers(tmp_path: Path, changed: str) -> None:
    app = game(Factorio, tmp_path)
    app.invalidate_client_pack_content = Mock()
    app.running_map_exchange_string = AsyncMock(return_value=">>>eA==<<<")
    app.import_map_exchange_string = AsyncMock(return_value=FactorioMapExchangeData({"seed": 3}, {"world": 4}))
    directory = tmp_path / "data"
    directory.mkdir()
    world = directory / "map-settings.json"
    generation = directory / "map-gen-settings.json"
    world.write_text("{}")
    generation.write_text("{}")
    path = "/api/node/apps/example/factorio/generation"
    with workspace(app) as (client, _, acl, _):
        acl.level_of.return_value = Power_Level.sudo
        initial = GenerationState.model_validate(client.get(path).json())
        assert initial.revision
        request = {"numbers": {"seed": 2, "pollution.ageing": 1}}
        missing = client.post(path, json={**request, "elevation": "sensitive"})
        assert missing.status_code == 422 and "sensitive" not in missing.text
        raw = read(client, f"{changed}/{changed}.json")
        assert client.post(f"{CONFIGS}/write", json=edit(raw, '{"updated":true}')).is_success
        expected = world.read_bytes(), generation.read_bytes()
        for suffix, body in (
            ("", request), ("/map-exchange-string", {"map_exchange_string": ">>>eA==<<<"}), ("/running-world", {}),
        ):
            response = client.post(path + suffix, json={**body, "revision": initial.revision.model_dump()})
            assert response.status_code == 412, response.text
            assert (world.read_bytes(), generation.read_bytes()) == expected

        current = client.get(path).json()["revision"]
        result = client.post(path, json={**request, "revision": current})
        assert result.is_success and result.json()["revision"] != current
        saved_world: dict[str, object] = {"pollution": {"ageing": 1}}
        saved_generation: dict[str, object] = {"seed": 2}
        if changed == "map-settings":
            saved_world["updated"] = True
        else:
            saved_generation["updated"] = True
        assert json.loads(world.read_bytes()) == saved_world
        assert json.loads(generation.read_bytes()) == saved_generation
        generation.write_bytes(b" " * (MAX_CONFIG_FILE_BYTES + 1))
        with patch("apps._config_files.atomic_write_files", side_effect=AssertionError("oversized backup")):
            assert client.post(path, json={**request, "revision": result.json()["revision"]}).status_code == 412
        generation.unlink()
        assert client.post(path, json={**request, "revision": result.json()["revision"]}).status_code == 412
        assert not generation.exists() and json.loads(world.read_bytes()) == saved_world


def test_portal_requires_same_origin_and_forwards_revision_and_scope(tmp_path: Path) -> None:
    service = ModWebService()
    api = FastAPI()
    api.include_router(create_config_router(service))
    document = minecraft(tmp_path).read_config_file(SERVER)
    payload = edit(document, "level-name=new")
    path = f"{BASE}/configs"
    with (
        TestClient(api) as client,
        patch.object(service, "workspace_access", AsyncMock(return_value=(USER, NODE))),
        patch.object(service, "_remote_json_async", AsyncMock(return_value=document.model_dump(mode="json"))) as send,
    ):
        assert client.post(f"{path}/write", json=payload, headers={"origin": "https://evil.invalid"}).status_code == 403
        send.assert_not_awaited()
        assert client.post(f"{path}/write", json=payload).is_success
        assert send.await_args and send.await_args.kwargs["scopes"] == (NodeApiScope.CONFIGS_WRITE,)
        assert send.await_args.kwargs["json_payload"] == payload
        assert client.get(f"{path}/file", params={"file_id": "mods/a+b & ?.json"}).is_success
        assert send.await_args.kwargs["scopes"] == (NodeApiScope.CONFIGS_READ,)
        assert send.await_args.kwargs["path"].endswith("configs/file?file_id=mods%2Fa%2Bb+%26+%3F.json")
