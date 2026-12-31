"""Exercise 7D2D access through Settings, including the Telnet and XML boundary."""

import asyncio
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from _manager import App_Manager
from _security import Access_Control
from apps._player_access import (
    PLAYER_ACCESS_KEY, PlayerAccessEdit, PlayerAccessField, PlayerRole, SevenDaysChange,
)
from apps._setting_models import SettingsEdit
from apps.sevendays import SevenDays, player_access
from apps.sevendays.profiles import PROFILE_BACKUP_PATH
from checks.settings_helpers import _sevendays_startup_app, _write_sevendays_xml_files, undead_legacy_settings
from node_api.service import NodeApiService
from node_api.settings import NodeSettingList

STEAM = "Steam_76561198000000003"
EOS = "EOS_123456789012345678901234567890ab"
SUDO, ADMIN, USER = 101, 102, 103
ADMIN_XML = """<?xml version="1.0" encoding="UTF-8"?>
<!--Instructions-->
<adminTools>
  <users><user platform="Steam" userid="76561198000000003" name="Player One" permission_level="0" extra="keep" /></users>
  <whitelist><!--example--><group steamID="123"/><user platform="XBL" userid="123"/></whitelist>
  <blacklist/>
  <commands><permission cmd="help" permission_level="1000" /></commands>
  <apitokens><token name="private" token="secret" /></apitokens>
</adminTools>"""


@dataclass
class Server:
    app: SevenDays
    node: NodeApiService
    path: Path

    def listing(self, actor: int = SUDO) -> NodeSettingList:
        return self.node.build_setting_list(app=self.app, actor_user_id=actor)

    def save(
        self, *changes: SevenDaysChange, before: NodeSettingList | None = None, actor: int = SUDO,
        confirmed: tuple[str, ...] = (), values: dict[str, str] | None = None,
    ) -> PlayerAccessField:
        listing = before or self.listing(actor)
        update = PlayerAccessEdit(revision=field(listing).value.revision, changes=changes, confirmed=confirmed)
        edit = SettingsEdit.model_validate({
            "action": "save", "revision": listing.revision, "values": values or {},
            "structured": {"version": 1, "changes": {PLAYER_ACCESS_KEY: {"op": "set", "value": update.model_dump(mode="json")}}},
        })
        result = asyncio.run(self.node._app_operations.edit_settings(app=self.app, actor_user_id=actor, edit=edit))
        return field(NodeSettingList.from_mapping(result.to_mapping()))


def field(listing: NodeSettingList) -> PlayerAccessField:
    assert listing.structured
    return next(item for item in listing.structured.fields if isinstance(item, PlayerAccessField))


def change(
    role: PlayerRole, enabled: bool = True, *, level: int | None = None, minutes: int | None = None,
    reason: str = "", player_id: str = STEAM,
) -> SevenDaysChange:
    return SevenDaysChange(
        player_id=player_id, name="Player One", role=role, enabled=enabled, level=level, minutes=minutes, reason=reason,
    )


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Server:
    _write_sevendays_xml_files(tmp_path, server_properties={
        "GameWorld": "Navezgane", "GameName": "Test", "AdminFileName": "custom.xml", "ServerMaxPlayerCount": "8",
    })
    app = _sevendays_startup_app(tmp_path, "3.5")
    monkeypatch.setattr(app, "check_running", lambda: False)
    manager = object.__new__(App_Manager)
    App_Manager.__init__(manager)
    manager.apps[app.name] = app
    node = NodeApiService()
    node.set_manager(manager)
    users = tmp_path / "users.json"
    users.write_text(f'{{"user":[{USER}],"admin":[{ADMIN}],"sudo":[{SUDO}]}}')
    node.set_acl(Access_Control(users))
    path = tmp_path / "userdata/Saves/custom.xml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(ADMIN_XML)
    return Server(app, node, path)


def test_access_permissions_and_separate_platforms(server: Server) -> None:
    players = server.path.parent / "Navezgane/Test/players.xml"
    players.parent.mkdir(parents=True, exist_ok=True)
    players.write_text(
        f'<persistentplayerdata><player platform="EOS" userid="{EOS[4:]}" nativeplatform="Steam" '
        f'nativeuserid="{STEAM[6:]}" playername="Zoë the Builder"/></persistentplayerdata>'
    )
    assert "Player Access" not in str(server.listing(USER).to_mapping())
    listing = server.listing(ADMIN)
    assert "secret" not in str(listing.to_mapping())
    data = field(listing)
    assert not data.can_edit
    assert data.sevendays and data.sevendays.other_whitelist_entries == 2
    assert {item.player_id: item.name for item in data.players} == {EOS: "Zoë the Builder", STEAM: "Zoë the Builder"}
    with pytest.raises(HTTPException, match="403"):
        server.save(change(PlayerRole.WHITELIST), actor=ADMIN)
    data = server.save(change(PlayerRole.WHITELIST, player_id=EOS))
    assert [p.player_id for p in data.players if p.whitelisted] == [EOS]
    entry = ET.parse(server.path).find("whitelist/user[@platform='EOS']")
    assert entry is not None and entry.get("name") == "Zoë the Builder"


def test_invalid_player_names_leave_native_lists_read_only(server: Server) -> None:
    players = server.path.parent / "Navezgane/Test/players.xml"
    players.parent.mkdir(parents=True, exist_ok=True)
    players.write_text("<invalid/>")
    access = field(server.listing())
    assert access.read_only_reason and not access.can_edit
    assert access.players[0].name == "Player One"
    with pytest.raises(HTTPException, match="409"):
        server.save(change(PlayerRole.WHITELIST))
    assert server.path.read_text() == ADMIN_XML


def test_stopped_mixed_save_preserves_admin_xml(server: Server) -> None:
    start = datetime.now()
    result = server.save(
        change(PlayerRole.OPERATOR, level=42), change(PlayerRole.WHITELIST),
        change(PlayerRole.BAN, minutes=60, reason="Test & check"), values={"ServerMaxPlayerCount": "10"},
    )
    player, = result.players
    assert player.operator_level == 42 and player.whitelisted and player.ban and player.ban.expires
    assert player.ban.reason == "Test & check"
    expiry = datetime.fromisoformat(player.ban.expires)
    assert abs((expiry - start - timedelta(hours=1)).total_seconds()) < 3
    assert 'name="ServerMaxPlayerCount" value="10"' in (server.app.directory / "serverconfig.xml").read_text()
    raw = server.path.read_text()
    for text in ("Instructions", "example", 'extra="keep"', 'steamID="123"', 'platform="XBL"', 'cmd="help"', 'token="secret"'):
        assert text in raw
    server.save(*(change(role, False) for role in PlayerRole))
    assert 'platform="Steam"' not in server.path.read_text()


def test_missing_invalid_and_linked_files_are_never_replaced(server: Server) -> None:
    server.path.unlink()
    missing = field(server.listing())
    assert not missing.can_edit and missing.read_only_reason
    with pytest.raises(HTTPException, match="409"):
        server.save(change(PlayerRole.WHITELIST))
    assert not server.path.exists()
    for invalid in (
        "broken", "<adminTools/>",
        ADMIN_XML.replace("<adminTools>", "<!DOCTYPE adminTools><adminTools>"),
        ADMIN_XML.replace("<blacklist/>", "<blacklist/><blacklist/>"),
        ADMIN_XML.replace('permission_level="0"', 'permission_level="1_0"'),
        ADMIN_XML.replace("</users>", f'<user platform="Steam" userid="{STEAM[6:]}" permission_level="2"/></users>'),
        ADMIN_XML.replace(
            "<blacklist/>",
            f'<blacklist><blacklisted platform="EOS" userid="{EOS[4:]}" unbandate="2030-01-01T00:00:00Z"/></blacklist>',
        ),
    ):
        server.path.write_text(invalid)
        assert field(server.listing()).unavailable
        with pytest.raises(HTTPException, match="409"):
            server.save(change(PlayerRole.WHITELIST))
        assert server.path.read_text() == invalid
    server.path.unlink()
    server.path.symlink_to(server.app.directory / "serverconfig.xml")
    assert field(server.listing()).unavailable


def test_undead_legacy_uses_its_own_admin_file(tmp_path: Path) -> None:
    undead_legacy_settings(tmp_path, UserDataFolder="userdata")
    app = _sevendays_startup_app(tmp_path, "2.6")
    vanilla = tmp_path / "userdata/Saves/serveradmin.xml"
    vanilla.parent.mkdir(parents=True, exist_ok=True)
    vanilla.write_text("unrelated")
    path = tmp_path / "userdata/UndeadLegacy/Saves/serveradmin.xml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(ADMIN_XML)
    data = player_access.access_field(app, editable=True)
    assert data.can_edit and data.players[0].player_id == STEAM


def test_admin_file_selection_follows_running_server(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    app = server.app
    monkeypatch.setattr(app, "_access_config_at_start", app._load_serverconfig_snapshot())
    config = app.directory / "serverconfig.xml"
    config.write_text(config.read_text().replace("custom.xml", "../other.xml"))
    assert player_access.access_field(app, editable=True).unavailable
    monkeypatch.setattr(app, "_running", True)
    assert player_access.access_field(app, editable=True).can_edit


def test_expired_bans_are_inactive_and_replaced_in_place(server: Server) -> None:
    expired = (
        f'<blacklist><blacklisted platform="Steam" userid="{STEAM[6:]}" '
        'unbandate="2000-01-01 00:00:00" extra="keep" reason="Old"/></blacklist>'
    )
    server.path.write_text(ADMIN_XML.replace("<blacklist/>", expired))
    assert field(server.listing()).players[0].ban is None
    result = server.save(change(PlayerRole.BAN, minutes=5))
    assert result.players[0].ban and not result.players[0].ban.reason
    entry, = ET.parse(server.path).findall("blacklist/blacklisted")
    assert entry.get("extra") == "keep"


def test_conflicting_access_or_scalar_blocks_entire_save(server: Server) -> None:
    before = server.listing()
    server.path.write_text(ADMIN_XML + "\n")
    with pytest.raises(HTTPException, match="409"):
        server.save(change(PlayerRole.WHITELIST), before=before, values={"ServerMaxPlayerCount": "10"})
    with pytest.raises(HTTPException, match="400"):
        server.save(change(PlayerRole.WHITELIST), values={"ServerMaxPlayerCount": "bad"})
    assert server.path.read_text() == ADMIN_XML + "\n"


def test_pending_profile_recovery_blocks_edits_to_the_admin_file(server: Server) -> None:
    before = server.listing()
    backup = server.app.directory / PROFILE_BACKUP_PATH / "interrupted"
    backup.mkdir(parents=True)
    (backup / "pending").touch()
    with pytest.raises(HTTPException, match="409"):
        server.save(change(PlayerRole.WHITELIST), before=before, values={"ServerMaxPlayerCount": "10"})
    assert server.path.read_text() == ADMIN_XML
    assert server.listing().revision == before.revision
    access = field(server.listing())
    assert not access.can_edit and access.read_only_reason
    assert access.players[0].player_id == STEAM


def test_validation() -> None:
    for role, options in (
        (PlayerRole.OPERATOR, {"level": -1}), (PlayerRole.OPERATOR, {"level": 1001}),
        (PlayerRole.WHITELIST, {"player_id": STEAM + " 0"}), (PlayerRole.BAN, {}),
        (PlayerRole.BAN, {"minutes": 0}), (PlayerRole.BAN, {"minutes": 1, "reason": 'a"b'}),
        (PlayerRole.BAN, {"minutes": 1, "reason": "test\nshutdown"}),
    ):
        with pytest.raises(ValidationError):
            SevenDaysChange.model_validate({"name": "A", "player_id": STEAM, "role": role, "enabled": True, **options})


@pytest.fixture
def live(server: Server, monkeypatch: pytest.MonkeyPatch) -> Server:
    app = server.app
    monkeypatch.setattr(app, "_running", True)
    monkeypatch.setattr(app, "check_running", lambda: True)
    monkeypatch.setattr(app._players, "_running", True)
    asyncio.run(app._players.match_players(
        f"0. id=42, Player One, pos=(0, 1, 2), remote=True, pltfmid={STEAM}, crossid={EOS}, ping=25",
    ))
    asyncio.run(app._players.match_players("Total of 1 in the game"))
    monkeypatch.setattr(player_access, "_POLL_INTERVAL", 0.001)
    return server


def test_live_confirm_and_partial_save(live: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[str] = []

    async def send(command: str) -> None:
        commands.append(command)
        if command.startswith("ban add"):
            document = ET.parse(live.path)
            parent = document.find("blacklist")
            assert parent is not None
            ET.SubElement(
                parent, "blacklisted", platform="Steam", userid=command.split()[2][6:], reason="Griefing",
                unbandate=(datetime.now() + timedelta(minutes=20)).strftime("%Y-%m-%d %H:%M:%S"),
            )
            document.write(live.path)
        else:
            raise RuntimeError("Telnet failed")

    monkeypatch.setattr(live.app, "send_access_command", send)
    offline = "Steam_76561198000000004"
    changes = (
        change(PlayerRole.WHITELIST), change(PlayerRole.OPERATOR, level=123),
        change(PlayerRole.BAN, minutes=20, reason="Griefing"),
        change(PlayerRole.BAN, minutes=20, reason="Griefing", player_id=offline),
    )
    warning = live.save(*changes)
    assert [risk.player_id for risk in warning.disconnects] == [STEAM] and not commands
    result = live.save(*changes, confirmed=(STEAM,))
    steam, = (p for p in result.players if p.player_id == STEAM)
    assert result.failure and steam.ban and not steam.whitelisted
    assert result.sevendays and not result.sevendays.unverified_bans
    assert commands == [
        f'ban add {STEAM} 20 minutes "Griefing"', f'ban add {offline} 20 minutes "Griefing"', f"whitelist add {STEAM}",
    ]


def test_live_verifies_duration_without_replaying_ban(live: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[str] = []

    async def delayed(command: str) -> None:
        commands.append(command)
        if command == "listplayers":
            document = ET.parse(live.path)
            parent = document.find("blacklist")
            assert parent is not None
            ET.SubElement(
                parent, "blacklisted", platform="EOS", userid=EOS[4:],
                unbandate=(datetime.now() + timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S"),
            )
            document.write(live.path)

    monkeypatch.setattr(live.app, "send_access_command", delayed)
    result = live.save(change(PlayerRole.BAN, player_id=EOS, minutes=20), confirmed=(EOS,))
    assert commands == [f"ban add {EOS} 20 minutes", "listplayers"]
    assert result.failure and result.sevendays and result.sevendays.unverified_bans == (EOS,)


def test_live_save_does_not_overwrite_concurrent_admin_change(live: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[str] = []

    async def send(command: str) -> None:
        commands.append(command)
        document = ET.parse(live.path)
        whitelist = document.find("whitelist")
        admin = document.find("users/user")
        assert whitelist is not None and admin is not None
        ET.SubElement(whitelist, "user", platform="Steam", userid=STEAM[6:])
        admin.set("permission_level", "50")
        document.write(live.path)

    monkeypatch.setattr(live.app, "send_access_command", send)
    result = live.save(change(PlayerRole.WHITELIST), change(PlayerRole.OPERATOR, level=10))
    assert result.failure and commands == [f"whitelist add {STEAM}"]
    steam = next(player for player in result.players if player.player_id == STEAM)
    assert steam.whitelisted and steam.operator_level == 50


def test_live_save_stops_if_a_later_command_invalidates_an_earlier_ban(
    live: Server, monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[str] = []

    async def send(command: str) -> None:
        commands.append(command)
        document = ET.parse(live.path)
        if command.startswith("ban add"):
            expiry = datetime.now() + timedelta(minutes=20)
            parent = document.find("blacklist")
            assert parent is not None
            ET.SubElement(
                parent, "blacklisted", platform="Steam", userid=STEAM[6:],
                unbandate=expiry.strftime("%Y-%m-%d %H:%M:%S"),
            )
        elif command.startswith("whitelist add"):
            parent = document.find("whitelist")
            assert parent is not None
            ET.SubElement(parent, "user", platform="Steam", userid=STEAM[6:])
            ban = document.find("blacklist/blacklisted")
            assert ban is not None
            ban.set("unbandate", "2099-01-01 00:00:00")
        else:
            raise RuntimeError("Unexpected admin grant")
        document.write(live.path)

    monkeypatch.setattr(live.app, "send_access_command", send)
    result = live.save(
        change(PlayerRole.BAN, minutes=20), change(PlayerRole.WHITELIST), change(PlayerRole.OPERATOR, level=10),
        confirmed=(STEAM,),
    )
    assert commands == [f"ban add {STEAM} 20 minutes", f"whitelist add {STEAM}"]
    assert result.failure and result.sevendays and result.sevendays.unverified_bans == (STEAM,)
