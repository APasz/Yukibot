"""Sandbox snapshots and configured codes have separate lifetimes and permissions."""

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from _manager import App_Manager
from _security import Power_Level
from apps._config import AppVersion
from apps._sandbox_models import SandboxCodeSettings
from apps._setting_models import SettingsEdit
from apps.sevendays.node_api import NodeSevenDaysSandboxOptionsState
from checks.settings_check import _read_sevendays_properties
from checks.storage_helpers import concurrent_edit, workspace
from checks.workspace_shell_check import BASE, NODE, USER, _workspace_acl, workspace_map_app
from mod_web_auth import ModWebAuthService
from node_api.request_auth import NodeRequestContext
from node_api.service import NodeApiService
from node_auth import NodeApiScope
from web_api.workspace_routes import create_workspace_router
from web_api.workspace_shell import WorkspaceSandbox
from web_dash.node_transport import NodeHttpError
from web_dash.service import ModWebService


_NODE = "/api/node/apps/sevendays_alpha/sevendays"
_OPTIONS = f"{_NODE}/sandbox-options"
_CODE = f"{_NODE}/sandbox-code"
_PANEL = f"{BASE}/sandbox"
_EDITOR = f"{_PANEL}/code"
_LEGACY_SNAPSHOT = b'''{"schema_version":1,"generated_at":"2026-06-26T10:17:36",
    "app_version":"3.0:259","sandbox_code":"AACK","options":[{"section":"General","key":"BlockDamage",
    "value_index":10,"value_label":"200%","default_index":7,"default_label":"100%"}]}'''


def test_sandbox_loads_only_the_last_saved_reply_and_enforces_the_current_build(tmp_path: Path) -> None:
    app = workspace_map_app(tmp_path)
    path = app.sandbox_options_path
    with workspace(app) as (client, _, acl, access), patch.object(app, "request_sandbox_options") as send:
        acl.level_of.return_value = Power_Level.visitor
        app.cfg.version = AppVersion(main="3.0", build=259)
        result = client.get(_OPTIONS).raise_for_status()
        assert result.headers["cache-control"] == "no-store"
        assert access.call_args.kwargs["scopes"] == (NodeApiScope.MODS_READ,)
        missing = NodeSevenDaysSandboxOptionsState.model_validate_json(result.content)
        assert not missing.file_exists and missing.payload is None and missing.load_error is None
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(_LEGACY_SNAPSHOT)
        app.cfg.version = AppVersion(main="3.0.1")
        state = NodeSevenDaysSandboxOptionsState.model_validate_json(client.get(_OPTIONS).raise_for_status().content)
        assert state.file_exists and state.data_path == ".yukibot/sandbox_options.json"
        assert state.payload is not None and state.payload.sandbox_code == "AACK"
        assert state.payload.options[0].value_label == "200%"
        assert state.payload.generated_at.isoformat() == "2026-06-26T10:17:36"
        assert NodeSevenDaysSandboxOptionsState.model_validate(state.model_dump(mode="json")) == state

        app.save_sandbox_options_snapshot(state.payload.model_copy(update={"options": (), "sandbox_code": None}))
        empty = NodeSevenDaysSandboxOptionsState.model_validate_json(client.get(_OPTIONS).raise_for_status().content)
        assert empty.file_exists and empty.payload is not None and empty.payload.options == ()
        assert empty.load_error is None
        assert client.get(_CODE).status_code == 403
        acl.level_of.return_value = Power_Level.root
        for version in (AppVersion(main="3.0", build=258), AppVersion(main="2.6"), None):
            app.cfg.version = version
            assert client.get(_OPTIONS).status_code == client.get(_CODE).status_code == 404
            assert client.post(_CODE, json={"code": "NEW", "revision": "a" * 64}).status_code == 404
        send.assert_not_called()


def test_bad_sandbox_snapshots_are_distinct_from_missing_and_never_echo_paths(tmp_path: Path) -> None:
    app = workspace_map_app(tmp_path)
    path = app.sandbox_options_path
    path.parent.mkdir(exist_ok=True)
    with workspace(app) as (client, *_):
        for invalid in (
            b"{", _LEGACY_SNAPSHOT.replace(b'"schema_version":1,', b""),
            _LEGACY_SNAPSHOT.replace(b'":1,', b'":true,'), _LEGACY_SNAPSHOT.replace(b'":1,', b'":2,'),
            _LEGACY_SNAPSHOT.replace(b'":10,', b'":false,'), _LEGACY_SNAPSHOT.replace(b'"General"', b'"  "'),
            _LEGACY_SNAPSHOT.replace(b"2026-06-26T10:17:36", b"12345"),
        ):
            path.write_bytes(invalid)
            result = client.get(_OPTIONS).raise_for_status()
            state = NodeSevenDaysSandboxOptionsState.model_validate_json(result.content)
            assert state.file_exists and state.payload is None and state.load_error
            assert str(tmp_path) not in result.text and "AACK" not in result.text
    with pytest.raises(ValidationError):
        NodeSevenDaysSandboxOptionsState(file_exists=True)
    with pytest.raises(ValidationError):
        NodeSevenDaysSandboxOptionsState(file_exists=False, load_error="Error")


def test_snapshot_paths_cannot_redirect_reads_or_writes(tmp_path: Path) -> None:
    app = workspace_map_app(tmp_path)
    path = app.sandbox_options_path
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(_LEGACY_SNAPSHOT)
    snapshot = app.load_sandbox_options_snapshot()
    target = path.rename(tmp_path / "other.json")
    path.symlink_to(target)
    state = NodeSevenDaysSandboxOptionsState.read(app)
    assert state.load_error and state.payload is None
    with pytest.raises(ValueError):
        app.save_sandbox_options_snapshot(snapshot)
    assert target.read_bytes() == _LEGACY_SNAPSHOT


def test_settings_excludes_the_dedicated_sandbox_editor(tmp_path: Path) -> None:
    game = workspace_map_app(tmp_path)
    actor = USER.discord_id
    node = NodeApiService()
    acl = _workspace_acl(ModWebService())
    acl._roles[actor] = Power_Level.admin
    node.set_acl(acl)
    listing = node.build_setting_list(app=game, actor_user_id=actor)
    assert listing.revision and all(item.key != "SandboxCode" for item in listing.settings)
    with pytest.raises(HTTPException) as hidden:
        node._app_operations.resolve_setting(app=game, setting_key="SandboxCode")
    assert hidden.value.status_code == 404
    edit = SettingsEdit(revision=listing.revision, action="save", values={"SandboxCode": "AACT"})
    with pytest.raises(HTTPException) as rejected:
        asyncio.run(node._app_operations.edit_settings(app=game, actor_user_id=actor, edit=edit))
    assert rejected.value.status_code == 400


def test_sandbox_code_uses_settings_permissions_revisions_and_storage(tmp_path: Path) -> None:
    app = workspace_map_app(tmp_path)
    pointer = tmp_path / "serverconfig.xml"
    app.sandbox_options_path.parent.mkdir(exist_ok=True)
    app.sandbox_options_path.write_bytes(_LEGACY_SNAPSHOT)
    with workspace(app) as (client, _, acl, access), patch.object(app, "request_sandbox_options") as send:
        acl.level_of.return_value = Power_Level.user
        original = SandboxCodeSettings.model_validate_json(client.get(_CODE).raise_for_status().content)
        assert access.call_args.kwargs["scopes"] == (NodeApiScope.SETTINGS_READ,)
        assert not original.can_edit and not original.settings_pending
        edit = {"revision": original.revision, "code": "  AACL  "}
        assert client.post(_CODE, json=edit).status_code == 403
        assert access.call_args.kwargs["scopes"] == (NodeApiScope.SETTINGS_READ, NodeApiScope.SETTINGS_WRITE)
        acl.level_of.return_value = Power_Level.admin
        assert client.post(_CODE, json={**edit, "code": "  "}).status_code == 400
        assert client.post(_CODE, json={**edit, "key": "GameName"}).status_code == 422
        result = client.post(_CODE, json=edit)
        assert result.is_success, result.text
        saved = SandboxCodeSettings.model_validate_json(result.content)
        assert saved.can_edit and saved.code == "AACL" and saved.revision != original.revision
        assert _read_sevendays_properties(pointer)["SandboxCode"] == saved.code
        assert client.post(_CODE, json=edit).status_code == 412
        assert app.sandbox_options_path.read_bytes() == _LEGACY_SNAPSHOT
        send.assert_not_called()

        assert app.settings is not None
        other = app.settings.app.get_setting("EnableMapRendering")
        assert other is not None
        app.settings.update_setting(USER.discord_id, other, "true")
        pending = SandboxCodeSettings.model_validate_json(client.get(_CODE).raise_for_status().content)
        assert pending.settings_pending
        assert client.post(_CODE, json={"revision": pending.revision, "code": "AACP"}).status_code == 409
        assert app.settings.has_pending_value(USER.discord_id, other)
        properties = _read_sevendays_properties(pointer)
        assert properties["SandboxCode"] == saved.code and properties["EnableMapRendering"] == "false"


def test_code_save_only_changes_serverconfig_and_preserves_other_actors_drafts(tmp_path: Path) -> None:
    app = workspace_map_app(tmp_path)
    assert app.settings is not None
    manager = app.settings
    server, mixer = manager.app.scalar_files
    comment = "<!-- Keep these settings -->"
    server.write_text(server.read_text().replace("<ServerSettings>", f"<ServerSettings>{comment}"))
    manager.load()
    mixer_bytes = mixer.read_bytes()
    setting = manager.app.get_setting("SandboxCode")
    assert setting is not None
    other_actor = USER.discord_id + 1
    manager.update_setting(other_actor, setting, "AACK")
    with workspace(app) as (client, *_):
        original = client.get(_CODE).raise_for_status().json()
        assert not original["settings_pending"]
        result = client.post(_CODE, json={"code": "AACL", "revision": original["revision"]})
        saved = SandboxCodeSettings.model_validate_json(result.raise_for_status().content)
        assert saved.code == "AACL" and not saved.settings_pending
        assert saved.revision == manager.snapshot(USER.discord_id).revision
        assert manager.value_for(setting, other_actor) == "AACK"
        assert comment in server.read_text()
        assert set(_read_sevendays_properties(server)) == {"EnableMapRendering", "UserDataFolder", "SandboxCode"}
        assert mixer.read_bytes() == mixer_bytes
        assert not manager.app.files_changed()

        manager.update_setting(USER.discord_id, setting, "AACP")
        pending = SandboxCodeSettings.model_validate_json(client.get(_CODE).raise_for_status().content)
        assert pending.settings_pending and pending.code == saved.code
        assert pending.revision != saved.revision


def test_invalid_code_and_concurrent_xml_edits_cannot_corrupt_config(tmp_path: Path) -> None:
    app = workspace_map_app(tmp_path)
    server = tmp_path / "serverconfig.xml"
    original = server.read_bytes()
    with workspace(app) as (client, *_):
        state = client.get(_CODE).raise_for_status().json()
        for invalid in ("AA\x00CK", "AA\x1fCK", "AA\uffffCK"):
            result = client.post(_CODE, json={"code": invalid, "revision": state["revision"]})
            assert result.status_code == 400
            assert server.read_bytes() == original
        with concurrent_edit(server, original.replace(b"false", b"true")):
            result = client.post(_CODE, json={"code": "AACK", "revision": state["revision"]})
            assert result.status_code == 409
        assert client.get(_CODE).raise_for_status().json() == state


def test_code_response_belongs_to_the_write_that_produced_it(tmp_path: Path) -> None:
    app = workspace_map_app(tmp_path)
    assert app.settings is not None
    manager = app.settings
    setting = manager.app.get_setting("SandboxCode")
    assert setting is not None
    reserve = manager.reserve_storage
    revisions: list[str] = []

    @contextmanager
    def reserve_then_save_again(*, read_only: bool = False) -> Generator[None]:
        with reserve(read_only=read_only):
            yield
        if not read_only and not revisions:
            revisions.append(manager.snapshot(USER.discord_id).revision)
            manager.save(USER.discord_id + 1, edits=[(setting, "AACP")])

    with workspace(app) as (client, *_), patch.object(manager, "reserve_storage", reserve_then_save_again):
        original = client.get(_CODE).raise_for_status().json()
        result = client.post(_CODE, json={"code": "AACL", "revision": original["revision"]})
        saved = SandboxCodeSettings.model_validate_json(result.raise_for_status().content)
        assert saved.code == "AACL" and revisions == [saved.revision]
        latest = SandboxCodeSettings.model_validate_json(client.get(_CODE).raise_for_status().content)
        assert latest.code == "AACP" and latest.revision != saved.revision


def test_sandbox_workspace_separates_visitor_data_refresh_and_code_access() -> None:
    service = ModWebService()
    acl = _workspace_acl(service)
    api = FastAPI()
    api.include_router(create_workspace_router(service))
    read = AsyncMock(return_value={"file_exists": False, "payload": None, "load_error": None})
    edit = {"revision": "a" * 64, "code": "AACK"}
    with (
        TestClient(api) as client,
        patch.object(ModWebAuthService, "enabled", True),
        patch.object(service._auth, "current_user", return_value=None) as user,
        patch.object(service, "_remote_node_link", return_value=NODE),
        patch.object(service, "_remote_json_async", read),
    ):
        assert client.get(_PANEL).status_code == 401
        user.return_value = USER
        assert client.get(_EDITOR).status_code == 403
        assert client.post(_EDITOR, json=edit).status_code == 403
        read.assert_not_awaited()
        state = WorkspaceSandbox.model_validate_json(client.get(_PANEL).raise_for_status().content)
        assert state.snapshot is None and state.load_error is None and state.refresh is None
        read.assert_awaited_once_with(
            node=NODE, app_name="example", user=USER, scopes=(NodeApiScope.MODS_READ,),
            path="/apps/example/sevendays/sandbox-options",
        )
        acl._roles[USER.discord_id] = Power_Level.user
        read.return_value = {"file_exists": True, "load_error": "Invalid JSON at /private/location"}
        result = client.get(_PANEL).raise_for_status()
        state = WorkspaceSandbox.model_validate_json(result.content)
        assert state.load_error and "/private/location" not in result.text
        assert state.refresh and state.refresh.action_key == "getsandboxoptions"
        read.return_value = {"file_exists": True, "payload": {"options": []}}
        assert client.get(_PANEL).status_code == 502
        read.return_value = {"file_exists": True, "payload": {"schema_version": 1, "generated_at": 0, "options": []}}
        assert client.get(_PANEL).status_code == 502
        read.return_value = {**edit, "can_edit": False, "settings_pending": False}
        assert client.get(_EDITOR).raise_for_status().json() == read.return_value
        read.assert_awaited_with(
            node=NODE, app_name="example", user=USER, scopes=(NodeApiScope.SETTINGS_READ,),
            path="/apps/example/sevendays/sandbox-code", method="GET", json_payload=None,
        )
        read.reset_mock()
        assert client.post(_EDITOR, json=edit, headers={"origin": "https://elsewhere.invalid"}).status_code == 403
        assert client.post(_EDITOR, json={**edit, "revision": "bad"}).status_code == 422
        read.assert_not_awaited()
        read.side_effect = NodeHttpError(url="node", status_code=412, detail="Settings changed.")
        assert client.post(_EDITOR, json=edit).status_code == 412
        read.assert_awaited_once_with(
            node=NODE, app_name="example", user=USER, scopes=(NodeApiScope.SETTINGS_READ, NodeApiScope.SETTINGS_WRITE),
            path="/apps/example/sevendays/sandbox-code", method="POST", json_payload=edit,
        )


def test_manual_refresh_uses_console_and_waits_for_a_complete_reply(tmp_path: Path) -> None:
    game = workspace_map_app(tmp_path)
    service = ModWebService()
    acl = _workspace_acl(service)
    acl._roles[USER.discord_id] = Power_Level.user
    manager = Mock(spec=App_Manager, runtime_loop=None, apps={game.name: game})
    manager.get.side_effect = manager.apps.__getitem__
    node = NodeApiService()
    node.set_manager(manager)
    node.set_acl(acl)
    node_api = FastAPI()
    node.register_routes(node_api)
    portal = FastAPI()
    portal.include_router(create_workspace_router(service))
    workspace_path = f"/api/workspace/{NODE.node_name}/{game.name}"

    async def forward(
        *, path: str, method: str = "GET", json_payload: dict[str, object] | None = None, **_: object,
    ) -> dict[str, object]:
        response = upstream.request(method, f"/api/node{path}", json=json_payload)
        return response.raise_for_status().json()

    with (
        TestClient(node_api) as upstream,
        TestClient(portal) as client,
        patch.object(node.request_auth, "require_access", return_value=NodeRequestContext(
            grant=Mock(), actor_user_id=USER.discord_id,
        )) as access,
        patch.object(ModWebAuthService, "enabled", True),
        patch.object(service._auth, "current_user", return_value=USER),
        patch.object(service, "_remote_node_link", return_value=NODE),
        patch.object(service, "_remote_json_async", side_effect=forward),
        patch.object(game, "check_running", return_value=True),
        patch.object(game._relay, "send", return_value=True) as send,
        patch("node_api.console_routes.audit_log"),
    ):
        def read() -> WorkspaceSandbox:
            result = client.get(f"{workspace_path}/sandbox").raise_for_status()
            return WorkspaceSandbox.model_validate_json(result.content)

        initial = read()
        assert initial.refresh and initial.snapshot is None
        send.assert_not_called()
        result = client.post(f"{workspace_path}/console", json=initial.refresh.model_dump())
        assert result.raise_for_status().json()["success"]
        assert access.call_args.kwargs["scopes"] == (NodeApiScope.APP_CONTROL,)
        send.assert_awaited_once_with(("getsandboxoptions", "gettime"))
        match = game._matchers.match_sandbox_options
        with asyncio.Runner() as replies:
            replies.run(match("Sandbox Code: AACK"))
            replies.run(match("Sandbox Options:"))
            assert read().snapshot is None
            replies.run(match("Day 42, 12:00"))
        latest = read().snapshot
        assert latest and latest.sandbox_code == "AACK" and latest.options == ()
        assert latest.generated_at.tzinfo is not None
        send.assert_awaited_once()
