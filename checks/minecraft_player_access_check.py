"""Exercise Minecraft player lists through the real Settings service without a server."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

import config
from _manager import App_Manager
from _minecraft_profiles import MinecraftLookupCandidate
from _security import Access_Control, Power_Level
from apps._player_access import (
    PLAYER_ACCESS_KEY, PlayerAccessEdit, PlayerAccessField, PlayerChange, PlayerLookup, PlayerRole,
)
from apps._setting_models import SettingsEdit
from apps.minecraft import Minecraft, Minecraft_Config, player_access
from checks.workspace_helpers import BASE, NODE, USER as workspace_user
from node_api.service import NodeApiService
from node_api.settings import NodeSettingList
from node_auth import NodeApiScope
from web_api.workspace_routes import create_workspace_router
from web_dash.service import ModWebService

ALICE = UUID("123e4567-e89b-12d3-a456-426614174000")
BOB = UUID("123e4567-e89b-12d3-a456-426614174001")
USER, ADMIN, SUDO = 101, 102, 103
type Server = tuple[NodeApiService, Minecraft]


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Server:
    monkeypatch.setattr(config, "DIR_LOG", tmp_path / "logs")
    (tmp_path / "server.properties").write_text("motd=Test\nwhite-list=false\nop-permission-level=2\n")
    cfg = Minecraft_Config(
        name="minecraft_probe", instance_key="probe", scope="minecraft", apps_dir=tmp_path, directory=tmp_path,
    )
    monkeypatch.setattr("apps._app.Mod_Manager", Mock())
    app = Minecraft(Mock(), Mock(), cfg)
    manager = object.__new__(App_Manager)
    App_Manager.__init__(manager)
    manager.apps[app.name] = app
    node = NodeApiService()
    node.set_manager(manager)
    users = tmp_path / "users.json"
    users.write_text(json.dumps({"user": [USER], "admin": [ADMIN], "sudo": [SUDO]}))
    node.set_acl(Access_Control(users))
    monkeypatch.setattr(player_access, "lookup_minecraft_profiles", AsyncMock(return_value=(
        MinecraftLookupCandidate("Alice", str(ALICE)),
    )))
    return node, app


def listing(server: Server, actor: int = SUDO) -> NodeSettingList:
    node, app = server
    return node.build_setting_list(app=app, actor_user_id=actor)


def access(settings: NodeSettingList) -> PlayerAccessField:
    assert settings.structured
    return next(item for item in settings.structured.fields if isinstance(item, PlayerAccessField))


def change(role: PlayerRole, enabled: bool = True, reason: str = "") -> PlayerChange:
    return PlayerChange(uuid=ALICE, name="Alice", role=role, enabled=enabled, reason=reason)


def save(
    server: Server, *changes: PlayerChange, actor: int = SUDO, before: NodeSettingList | None = None,
    values: dict[str, str] | None = None, confirmed: tuple[str, ...] = (),
) -> PlayerAccessField:
    node, app = server
    settings = before or listing(server, actor)
    update = PlayerAccessEdit(revision=access(settings).value.revision, changes=changes, confirmed=confirmed)
    edit = SettingsEdit.model_validate({
        "action": "save", "revision": settings.revision, "values": values or {},
        "structured": {"version": 1, "changes": {PLAYER_ACCESS_KEY: {"op": "set", "value": update.model_dump(mode="json")}}},
    })
    result = asyncio.run(node._app_operations.edit_settings(app=app, actor_user_id=actor, edit=edit))
    return access(NodeSettingList.from_mapping(result.to_mapping()))


def test_permissions_and_identity(server: Server, tmp_path: Path) -> None:
    node, app = server
    (tmp_path / "usercache.json").write_text(json.dumps([{"uuid": str(ALICE), "name": "Alice"}]))
    public = listing(server, USER)
    assert public.structured is None and "Alice" not in str(public.to_mapping())
    admin = listing(server, ADMIN)
    assert not access(admin).can_edit and access(admin).players[0].player_id == str(ALICE)
    flags = [row for row in admin.settings if row.key in {"white-list", "enforce-whitelist"}]
    assert len(flags) == 2 and not any(row.can_edit for row in flags)
    assert admin.revision
    for flag in flags:
        edit = SettingsEdit(action="save", revision=admin.revision, values={flag.key: "true"})
        with pytest.raises(HTTPException, match="403"):
            asyncio.run(node._app_operations.edit_settings(app=app, actor_user_id=ADMIN, edit=edit))
    with pytest.raises(HTTPException, match="403"):
        save(server, change(PlayerRole.OPERATOR), actor=ADMIN)
    with pytest.raises(HTTPException, match="403"):
        asyncio.run(node._app_operations.lookup_access_player(app=app, actor_user_id=ADMIN, query=PlayerLookup(name="Alice")))
    profile = asyncio.run(node._app_operations.lookup_access_player(
        app=app, actor_user_id=SUDO, query=PlayerLookup(name="alice"),
    ))
    assert profile.uuid == ALICE and profile.name == "Alice"


def test_first_start_combined_save_and_independent_removal(server: Server, tmp_path: Path) -> None:
    result = save(
        server, change(PlayerRole.WHITELIST), change(PlayerRole.OPERATOR), change(PlayerRole.BAN, reason="Griefing"),
        values={"white-list": "true"},
    )
    assert "white-list=true" in (tmp_path / "server.properties").read_text()
    player, = result.players
    assert player.whitelisted and player.operator_level == 2
    assert player.ban and player.ban.reason == "Griefing" and player.ban.expires == "forever"
    ops = tmp_path / "ops.json"
    assert json.loads(ops.read_bytes())[0]["bypassesPlayerLimit"] is False
    original = ops.read_bytes()
    player, = save(server, change(PlayerRole.BAN, False)).players
    assert player.ban is None and player.whitelisted and ops.read_bytes() == original


def test_list_only_save_preserves_settings_revision_and_uses_verified_name(server: Server) -> None:
    before = listing(server, ADMIN)
    result = save(server, change(PlayerRole.WHITELIST).model_copy(update={"name": "alice"}))
    assert result.players[0].name == "Alice"
    after = listing(server, ADMIN)
    assert before.revision == after.revision
    assert access(before).value.revision != access(after).value.revision


def test_preserve_existing_temporary_bans(server: Server, tmp_path: Path) -> None:
    ban = {"uuid": str(BOB), "name": "Bob", "expires": "2099-12-30 12:00:00 +1000", "mod": {"id": 123}}
    bans = tmp_path / "banned-players.json"
    bans.write_text(json.dumps([ban]))
    save(server, change(PlayerRole.BAN))
    assert json.loads(bans.read_bytes())[0] == ban


def test_stale_list_and_invalid_scalar_block_entire_save(server: Server, tmp_path: Path) -> None:
    before = listing(server)
    whitelist = tmp_path / "whitelist.json"
    whitelist.write_text(json.dumps([{"uuid": str(BOB), "name": "Bob"}]))
    with pytest.raises(HTTPException, match="409"):
        save(server, change(PlayerRole.WHITELIST), values={"white-list": "true"}, before=before)
    assert "white-list=false" in (tmp_path / "server.properties").read_text()
    with pytest.raises(HTTPException, match="400"):
        save(server, change(PlayerRole.WHITELIST), values={"white-list": "bad"})
    assert len(json.loads(whitelist.read_bytes())) == 1


def test_offline_authentication_and_invalid_files_are_read_only(server: Server, tmp_path: Path) -> None:
    properties = tmp_path / "server.properties"
    properties.write_text(properties.read_text() + "online-mode=false\n")
    whitelist = tmp_path / "whitelist.json"
    whitelist.write_text(json.dumps([{"uuid": str(BOB), "name": "Bob"}]))
    field = access(listing(server))
    assert not field.can_edit and field.read_only_reason and field.players[0].whitelisted
    with pytest.raises(HTTPException, match="read-only"):
        save(server, change(PlayerRole.BAN))
    whitelist.write_text("broken")
    assert access(listing(server)).unavailable
    whitelist.unlink()
    whitelist.symlink_to(properties)
    assert access(listing(server)).unavailable


def test_reject_unverified_or_unsafe_targets(server: Server) -> None:
    with pytest.raises(ValidationError):
        PlayerLookup(name="@a")
    for reason in ("@a", "ok\ndeop Alice", "x" * 161):
        with pytest.raises(ValidationError):
            change(PlayerRole.BAN, reason=reason)
    with pytest.raises(HTTPException, match="different UUID"):
        save(server, change(PlayerRole.OPERATOR).model_copy(update={"uuid": BOB}))
    with pytest.raises(ValidationError, match="one username"):
        save(server, change(PlayerRole.OPERATOR), change(PlayerRole.BAN).model_copy(update={"name": "Bob"}))


def test_ambiguous_lookup_cannot_grant_access(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    candidates = tuple(MinecraftLookupCandidate("Alice", str(uuid)) for uuid in (ALICE, BOB))
    monkeypatch.setattr(player_access, "lookup_minecraft_profiles", AsyncMock(return_value=candidates))
    with pytest.raises(HTTPException, match="Cannot verify"):
        save(server, change(PlayerRole.OPERATOR))


def test_invalid_history_keeps_native_lists_visible(server: Server, tmp_path: Path) -> None:
    save(server, change(PlayerRole.OPERATOR))
    (tmp_path / "usercache.json").write_text("broken")
    field = access(listing(server))
    assert field.read_only_reason and not field.can_edit
    assert field.players[0].operator_level == 2
    with pytest.raises(HTTPException, match="usercache"):
        save(server, change(PlayerRole.OPERATOR, False))


@pytest.fixture
def live(server: Server, monkeypatch: pytest.MonkeyPatch) -> Minecraft:
    _, app = server
    monkeypatch.setattr(app, "_running", True)
    monkeypatch.setattr(app, "check_running", lambda: True)
    monkeypatch.setattr(app, "current_player_names", AsyncMock(return_value=frozenset()))
    return app


def test_live_confirmation_then_partial_save(
    server: Server, live: Minecraft, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(live, "current_player_names", AsyncMock(return_value=frozenset({"Alice"})))
    commands: list[str] = []

    async def send(command: str) -> None:
        commands.append(command)
        if command == "ban Alice Griefing":
            ban = {"uuid": str(ALICE), "name": "Alice", "reason": "Griefing", "expires": "forever"}
            (tmp_path / "banned-players.json").write_text(json.dumps([ban]))

    monkeypatch.setattr(live, "send_access_command", send)
    changes = (change(PlayerRole.WHITELIST), change(PlayerRole.BAN, reason="Griefing"), change(PlayerRole.OPERATOR))
    warning = save(server, *changes, values={"white-list": "true"})
    assert warning.disconnects[0].name == "Alice" and not commands
    assert "white-list=false" in (tmp_path / "server.properties").read_text()
    result = save(server, *changes, confirmed=("Alice",))
    assert commands == ["ban Alice Griefing", "whitelist add Alice"]
    player, = result.players
    assert result.failure and player.ban and not player.whitelisted and player.operator_level is None


def test_failed_revocation_blocks_pardon(
    server: Server, live: Minecraft, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for path in ("ops.json", "banned-players.json"):
        (tmp_path / path).write_text(json.dumps([{"uuid": str(ALICE), "name": "Alice"}]))
    send = AsyncMock()
    monkeypatch.setattr(live, "send_access_command", send)
    result = save(server, change(PlayerRole.BAN, False), change(PlayerRole.OPERATOR, False))
    assert result.failure and result.players[0].ban
    send.assert_awaited_once_with("deop Alice")


def test_newly_connected_player_requires_confirmation(
    server: Server, live: Minecraft, monkeypatch: pytest.MonkeyPatch,
) -> None:
    send = AsyncMock()
    monkeypatch.setattr(live, "connected_player_names", lambda: ("Alice",))
    monkeypatch.setattr(live, "send_access_command", send)
    result = save(server, change(PlayerRole.BAN))
    assert result.failure and "joined" in result.failure
    send.assert_not_awaited()


@pytest.mark.parametrize("filename", ["usercache.json", "whitelist.json"])
def test_live_recycled_name_never_targets_a_different_player(
    server: Server, live: Minecraft, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, filename: str,
) -> None:
    send = AsyncMock()
    monkeypatch.setattr(live, "send_access_command", send)
    (tmp_path / filename).write_text(json.dumps([{"uuid": str(BOB), "name": "Alice"}]))
    with pytest.raises(HTTPException, match="different UUID"):
        save(server, change(PlayerRole.OPERATOR))
    send.assert_not_awaited()


def test_offline_removal_uses_uuid_when_a_player_changed_names(
    server: Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookup = AsyncMock()
    monkeypatch.setattr(player_access, "lookup_minecraft_profiles", lookup)
    (tmp_path / "whitelist.json").write_text(json.dumps([{"uuid": str(ALICE), "name": "Original"}]))
    (tmp_path / "usercache.json").write_text(json.dumps([{"uuid": str(ALICE), "name": "Alice"}]))
    player, = access(listing(server)).players
    assert player.whitelisted and player.name == "Alice"
    player, = save(server, change(PlayerRole.WHITELIST, False)).players
    assert not player.whitelisted
    lookup.assert_not_awaited()


def test_external_change_during_verification_aborts_mixed_save(
    server: Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def verify(name: str) -> tuple[MinecraftLookupCandidate, ...]:
        (tmp_path / "ops.json").write_text(json.dumps([{"uuid": str(BOB), "name": "Bob", "level": 3}]))
        return (MinecraftLookupCandidate(name, str(ALICE)),)

    monkeypatch.setattr(player_access, "lookup_minecraft_profiles", AsyncMock(side_effect=verify))
    with pytest.raises(HTTPException, match="409"):
        save(server, change(PlayerRole.OPERATOR), values={"white-list": "true"})
    assert "white-list=false" in (tmp_path / "server.properties").read_text()
    operator, = access(listing(server)).players
    assert operator.player_id == str(BOB) and operator.operator_level == 3


def test_lookup_failure_keeps_all_files_unchanged(
    server: Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(player_access, "lookup_minecraft_profiles", AsyncMock(side_effect=TimeoutError))
    with pytest.raises(HTTPException, match="Cannot verify"):
        save(server, change(PlayerRole.WHITELIST), values={"white-list": "true"})
    assert not (tmp_path / "whitelist.json").exists()
    assert "white-list=false" in (tmp_path / "server.properties").read_text()


def test_portal_enforces_its_own_player_permissions(server: Server) -> None:
    save(server, change(PlayerRole.OPERATOR))
    settings = listing(server)
    service = ModWebService()
    with (
        patch.object(service, "workspace_access", AsyncMock(return_value=(workspace_user, NODE))),
        patch.object(service, "_remote_setting_list_async", AsyncMock(return_value=settings)),
        patch.object(service, "_user_level", return_value=Power_Level.user) as level,
    ):
        def view() -> NodeSettingList:
            return asyncio.run(service._workspace_setting_list(Mock(), NODE.node_name, settings.app_name))[1]

        assert view().structured is None
        level.return_value = Power_Level.admin
        assert not access(view()).can_edit
        level.return_value = Power_Level.sudo
        assert access(view()).can_edit


def test_player_lookup_requires_same_origin_and_sudo(server: Server) -> None:
    node, app = server
    profile = asyncio.run(node._app_operations.lookup_access_player(
        app=app, actor_user_id=SUDO, query=PlayerLookup(name="Alice"),
    ))
    service = ModWebService()
    portal = FastAPI()
    portal.include_router(create_workspace_router(service))
    url = BASE + "/settings/player"
    with (
        TestClient(portal) as client,
        patch.object(service, "_require_http_user", return_value=workspace_user) as auth,
        patch.object(service, "_remote_node_link", return_value=NODE),
        patch.object(service, "_remote_json_async", AsyncMock(return_value=profile.model_dump(mode="json"))) as remote,
    ):
        query = {"name": "Alice"}
        assert client.post(url, json=query, headers={"Origin": "https://foreign.test"}).status_code == 403
        assert client.post(url, json={"name": "@a"}).status_code == 422
        remote.assert_not_awaited()
        response = client.post(url, json=query)
        assert response.status_code == 200 and response.json()["uuid"] == str(ALICE)
        assert auth.call_args.kwargs["required_level"] == Power_Level.sudo
        assert remote.call_args.kwargs["scopes"] == (NodeApiScope.SETTINGS_READ,)
        assert remote.call_args.kwargs["json_payload"] == query
        assert client.post(url, json={"name": "Bob"}).status_code == 502
