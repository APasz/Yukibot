"""Manage individual 7D2D access rules without touching groups or command permissions."""

from __future__ import annotations

import asyncio
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from _async_utils import run_blocking
from _file import FileStamp, has_linked_component, optional_file_stamp
from _security import Power_Level
from apps._config_files import config_revision, read_config_file
from apps._config_models import MAX_CONFIG_FILE_BYTES
from apps._player_access import (
    MAX_ADMIN_LEVEL, PLAYER_ACCESS_KEY, PLAYER_COMMAND_BUDGET_SECONDS, PlayerAccessEdit, PlayerAccessField,
    PlayerAccessResult, PlayerBan, PlayerDisconnect, PlayerRole, SevenDaysAccessOptions,
    SevenDaysAccessPlayer, SevenDaysChange, command_order,
)
from apps._profile_models import ProfileIdentity
from apps._setting_metadata import ApplyTiming, SettingsConflictError
from apps._settings import SERVER_ACCESS_GROUP_LABEL, SettingsFiles
from apps._structured_settings import SettingShape
from apps.sevendays import SevenDays, _quote_console_argument
from apps.sevendays.map import SEVENDAYS_PLAYER_POLL_INTERVAL_SECONDS
from apps.sevendays.profiles import (
    ADMIN_SECTIONS, admin_document_bytes, parse_admin_document, pending_profile_migrations, read_player_records, xml_identity,
)

_MISSING = "Start the server to create the admin file. Then reload Settings."
_UNAVAILABLE = "Cannot read player access. Check the admin file and reload Settings."
_NAME_ERROR = "Cannot read player names. Check players.xml and reload Settings."
_RECOVERY = "Open Migrate player profiles to recover the files. Then reload Settings."
_CHANGED = "Player access changed. Load the latest settings before saving."
_COMMAND_TIMEOUT = SEVENDAYS_PLAYER_POLL_INTERVAL_SECONDS + 2
_POLL_INTERVAL = 0.1


def _server_time(value: datetime) -> str:
    return value.isoformat(" ", timespec="seconds")


def _expires(entry: ET.Element) -> datetime:
    raw = entry.attrib["unbandate"]
    value = datetime.fromisoformat(raw)
    if value.tzinfo is not None or _server_time(value) != raw:
        raise ValueError(_UNAVAILABLE)
    return value


def _level(entry: ET.Element) -> int:
    raw = entry.attrib["permission_level"]
    if not raw.isascii() or not raw.isdecimal() or (level := int(raw)) > MAX_ADMIN_LEVEL:
        raise ValueError(_UNAVAILABLE)
    return level


def _names(app: SevenDays, save: Path | None) -> dict[str, str]:
    names: dict[str, str] = {}
    snapshot = app.access_snapshot()
    if save:
        pointer = save / "players.xml"
        if has_linked_component(app.directory, pointer):
            raise ValueError(_UNAVAILABLE)
        if pointer.exists():
            root, records = read_player_records(pointer)
            for player in root.iterfind("player"):
                if (name := player.get("playername")) and (native := xml_identity(player, prefix="native")):
                    names[native.combined] = name
            for identity, player in records.items():
                if name := player.get("playername"):
                    names[identity.combined] = name
    if snapshot:
        for online in snapshot.players:
            for identity in online.identities:
                names[identity.combined] = online.name
    return names


@dataclass(slots=True)
class _AdminFile:
    path: Path
    revision: str
    stamp: FileStamp
    document: ET.Element
    sections: dict[PlayerRole, ET.Element]
    entries: dict[PlayerRole, dict[str, ET.Element]]
    other_whitelist_entries: int

    @classmethod
    def read(cls, path: Path) -> _AdminFile:
        data, info = read_config_file(path)
        document = parse_admin_document(data)
        sections: dict[PlayerRole, ET.Element] = {}
        entries: dict[PlayerRole, dict[str, ET.Element]] = {}
        other_whitelist_entries = 0
        for role, (section, tag) in ADMIN_SECTIONS.items():
            parent, = document.findall(f"adminTools/{section}")
            sections[role] = parent
            rows: dict[str, ET.Element] = {}
            for entry in parent:
                identity = xml_identity(entry) if entry.tag == tag else None
                if identity is None:
                    if role == PlayerRole.WHITELIST and entry.tag in {"group", "user"}:
                        other_whitelist_entries += 1
                    continue
                key = identity.combined
                if key in rows:
                    raise ValueError(_UNAVAILABLE)
                if role == PlayerRole.BAN:
                    _expires(entry)
                elif role == PlayerRole.OPERATOR:
                    _level(entry)
                rows[key] = entry
            entries[role] = rows
        access = cls(
            path, config_revision(path, data), FileStamp.from_stat(info), document, sections, entries, other_whitelist_entries,
        )
        access.check()
        return access

    def check(self) -> None:
        if optional_file_stamp(self.path) != self.stamp:
            raise SettingsConflictError(_CHANGED)

    def refresh(self) -> _AdminFile | None:
        if optional_file_stamp(self.path) == self.stamp:
            return None
        return self.read(self.path)

    def active(self, role: PlayerRole, player_id: str, *, now: datetime | None = None) -> ET.Element | None:
        entry = self.entries[role].get(player_id)
        if entry is not None and role == PlayerRole.BAN:
            # The timestamp format is validated once when we index the file.
            if datetime.fromisoformat(entry.attrib["unbandate"]) <= (now or datetime.now()):
                return None
        return entry

    def player_names(self, app: SevenDays, save: Path | None) -> dict[str, str]:
        names = _names(app, save)
        for rows in self.entries.values():
            for key, entry in rows.items():
                if names.get(key, key) == key:
                    names[key] = entry.get("name") or key
        return names

    def players(self, app: SevenDays, names: dict[str, str]) -> tuple[SevenDaysAccessPlayer, ...]:
        if not names:
            return ()
        cache = app.name_cache
        links = {
            f"Steam_{steam_id}": user for user in tuple(cache.by_id)
            if (steam_id := cache.get_platform_id(user, "steam"))
        }
        players: list[SevenDaysAccessPlayer] = []
        now = datetime.now()
        for key, name in names.items():
            operator = self.entries[PlayerRole.OPERATOR].get(key)
            ban = self.active(PlayerRole.BAN, key, now=now)
            user = links.get(key)
            players.append(SevenDaysAccessPlayer(
                player_id=key, name=name,
                discord_name=cache.cached_display_name(user, None) if user is not None else None,
                whitelisted=key in self.entries[PlayerRole.WHITELIST],
                operator_level=_level(operator) if operator is not None else None,
                ban=PlayerBan(reason=ban.get("reason"), expires=ban.get("unbandate")) if ban is not None else None,
            ))
        return tuple(sorted(players, key=lambda player: (player.name.casefold(), player.player_id)))

    def would_change(self, change: SevenDaysChange) -> bool:
        current = self.active(change.role, change.player_id)
        if current is not None and change.level is not None:
            return _level(current) != change.level
        return (current is not None) != change.enabled

    def same_rule(self, change: SevenDaysChange, before: ET.Element | None) -> bool:
        """Compare effective permissions without treating a name or a formatting change as a new rule."""
        current = self.active(change.role, change.player_id)
        if current is before:
            return True
        if current is None or before is None:
            return False
        if change.role == PlayerRole.OPERATOR:
            return _level(current) == _level(before)
        if change.role == PlayerRole.BAN:
            return current.get("unbandate") == before.get("unbandate") and current.get("reason") == before.get("reason")
        return True

    def updated(self, changes: tuple[SevenDaysChange, ...]) -> bytes:
        now = datetime.now()
        for change in changes:
            section = self.sections[change.role]
            entry = self.entries[change.role].get(change.player_id)
            if not change.enabled:
                if entry is None:
                    raise SettingsConflictError(_CHANGED)
                section.remove(entry)
                continue
            if entry is None:
                identity = ProfileIdentity.parse(change.player_id)
                entry = ET.SubElement(
                    section, ADMIN_SECTIONS[change.role][1], platform=identity.backend.value, userid=identity.user_id,
                )
                if change.name != change.player_id:
                    entry.set("name", change.name)
            if change.level is not None:
                entry.set("permission_level", str(change.level))
            elif change.minutes is not None:
                entry.set("unbandate", _server_time(now + timedelta(minutes=change.minutes)))
                entry.set("reason", change.reason.strip())
        for role in {change.role for change in changes}:
            ET.indent(self.sections[role], space="  ", level=1)
        data = admin_document_bytes(self.document)
        if len(data) > MAX_CONFIG_FILE_BYTES:
            raise ValueError("The admin file exceeds the configuration file size limit.")
        return data


_READ_ERRORS = (ValueError, OSError, ET.ParseError, LookupError)


def access_field(app: SevenDays, *, editable: bool, unverified_bans: tuple[str, ...] = ()) -> PlayerAccessField:
    players: tuple[SevenDaysAccessPlayer, ...] = ()
    revision = ""
    others = 0
    read_only = unavailable = None
    try:
        path, save = app.player_access_paths()
        access = _AdminFile.read(path)
        revision = access.revision
        others = access.other_whitelist_entries
        try:
            names = access.player_names(app, save)
        except _READ_ERRORS:
            names = access.player_names(app, None)
            read_only = _NAME_ERROR
        players = access.players(app, names)
        if not app.is_started and any(pending_profile_migrations(app.directory)):
            read_only = _RECOVERY
    except FileNotFoundError:
        read_only = _MISSING
    except _READ_ERRORS:
        unavailable = _UNAVAILABLE
    return PlayerAccessField(
        key=PLAYER_ACCESS_KEY, label="Player Access", group_label=SERVER_ACCESS_GROUP_LABEL,
        description="Manage the whitelist, timed bans and admins for all saves on this server.",
        permission_level=Power_Level.sudo.name, shape=SettingShape(kind="object", applies=ApplyTiming.IMMEDIATE),
        can_edit=editable and not (unavailable or read_only), unavailable=unavailable, read_only_reason=read_only,
        value=PlayerAccessEdit(revision=revision), players=players,
        sevendays=SevenDaysAccessOptions(other_whitelist_entries=others, unverified_bans=unverified_bans),
    )


def _command(change: SevenDaysChange) -> str:
    target = change.player_id
    action = "add" if change.enabled else "remove"
    if change.role == PlayerRole.WHITELIST:
        return f"whitelist {action} {target}"
    if change.role == PlayerRole.OPERATOR:
        suffix = f" {change.level}" if change.level is not None else ""
        return f"admin {action} {target}{suffix}"
    if not change.enabled:
        return f"ban remove {target}"
    reason = f" {_quote_console_argument(change.reason)}" if change.reason.strip() else ""
    return f"ban add {target} {change.minutes} minutes{reason}"


def _disconnects(
    app: SevenDays, changes: tuple[SevenDaysChange, ...], confirmed: frozenset[str],
) -> tuple[PlayerDisconnect, ...]:
    bans = {item.player_id: item for item in changes if item.minutes is not None}
    if not bans or bans.keys() <= confirmed:
        return ()
    snapshot = app.access_snapshot()
    if snapshot is None:
        raise SettingsConflictError("Cannot check connected players. Try again.")
    online = {identity.combined: player.name for player in snapshot.players for identity in player.identities}
    unknown = any(not player.identities for player in snapshot.players)
    risks = tuple(
        PlayerDisconnect(name=online.get(key, change.name), player_id=key, reason="Timed ban")
        for key, change in bans.items() if key in online or unknown
    )
    return risks if any(item.player_id not in confirmed for item in risks) else ()


@dataclass(slots=True)
class SevenDaysAccessPlan:
    changes: tuple[SevenDaysChange, ...]
    admin: _AdminFile
    directory: Path
    live: bool
    confirmed: frozenset[str]
    disconnects: tuple[PlayerDisconnect, ...]

    @classmethod
    def prepare(cls, app: SevenDays, edit: PlayerAccessEdit) -> SevenDaysAccessPlan:
        requested = edit.for_game(SevenDaysChange)
        live = app.is_started
        if live != app.check_running():
            raise SettingsConflictError("Wait for the server to finish starting or stopping.")
        try:
            path, save = app.player_access_paths()
            admin = _AdminFile.read(path)
        except FileNotFoundError:
            raise SettingsConflictError(_MISSING) from None
        except _READ_ERRORS:
            raise SettingsConflictError(_UNAVAILABLE) from None
        if edit.revision != admin.revision or not all(map(admin.would_change, requested)):
            raise SettingsConflictError(_CHANGED)
        try:
            names = admin.player_names(app, save)
        except _READ_ERRORS:
            raise SettingsConflictError(_NAME_ERROR) from None
        # Display names in the draft are hints. Only persist names known to this server.
        ordered = sorted(requested, key=command_order)
        for index, item in enumerate(ordered):
            name = names.get(item.player_id, item.player_id)
            if name != item.name:
                ordered[index] = item.model_copy(update={"name": name})
        changes = tuple(ordered)
        confirmed = frozenset(edit.confirmed)
        risks = _disconnects(app, changes, confirmed) if live else ()
        return cls(changes, admin, app.directory, live, confirmed, risks)

    def player_files(self) -> SettingsFiles:
        # Under the profile storage lock, before either settings or access files are staged.
        if not self.live and any(pending_profile_migrations(self.directory)):
            raise SettingsConflictError(_RECOVERY)
        self.admin.check()
        contents = {} if self.live else {self.admin.path: self.admin.updated(self.changes)}
        return SettingsFiles(contents, self.admin.check)

    async def apply_live(self, app: SevenDays) -> PlayerAccessResult:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + PLAYER_COMMAND_BUDGET_SECONDS
        latest = self.admin
        verified: dict[SevenDaysChange, ET.Element | None] = {}
        for change in self.changes:
            if not app.is_started or loop.time() >= deadline:
                failure = "Player Access stopped before all commands ran."
                break
            try:
                original = self.admin.active(change.role, change.player_id)
                if not latest.same_rule(change, original) or not latest.would_change(change):
                    failure = f"Access changed for {change.name} during the save."
                    break
                if change.minutes is not None and _disconnects(app, (change,), self.confirmed):
                    failure = f"{change.name} joined during the save."
                    break
                async with asyncio.timeout_at(min(deadline, loop.time() + _COMMAND_TIMEOUT)):
                    latest = await self._apply_one(app, change, latest)
                verified[change] = latest.active(change.role, change.player_id)
                # Each command rewrites the complete file. An earlier grant or ban can change too.
                if any(not latest.same_rule(item, rule) for item, rule in verified.items()):
                    failure = "An earlier player access change no longer matches the admin file."
                    break
            except _READ_ERRORS + (RuntimeError,):
                role = "admin" if change.role == PlayerRole.OPERATOR else change.role
                failure = f"Could not verify {role} for {change.name}."
                break
        else:
            return PlayerAccessResult()
        # The saved ban has an expiry, but only this node can verify the requested duration.
        return PlayerAccessResult(
            failure=f"{failure} Review the remaining edits.",
            unverified_bans=tuple(
                item.player_id for item in self.changes
                if item.minutes is not None and (item not in verified or not latest.same_rule(item, verified[item]))
            ),
        )

    @staticmethod
    async def _apply_one(app: SevenDays, change: SevenDaysChange, previous: _AdminFile) -> _AdminFile:
        # Telnet confirms delivery only. Wait for the game to persist this specific identity.
        await run_blocking(previous.check)
        sent = datetime.now()
        await app.send_access_command(_command(change))
        polled = False
        while True:
            await asyncio.sleep(_POLL_INTERVAL)
            try:
                current = await run_blocking(previous.refresh)
            except (ET.ParseError, FileNotFoundError, SettingsConflictError):
                continue
            if current is None:
                # Some builds hold a long Telnet line until the next request. Never replay a mutation.
                if not polled:
                    await app.send_access_command("listplayers")
                    polled = True
                continue
            if current.would_change(change):
                raise SettingsConflictError(_CHANGED)
            if change.minutes is not None:
                entry = current.active(change.role, change.player_id)
                expected = sent + timedelta(minutes=change.minutes)
                if entry is None or abs((_expires(entry) - expected).total_seconds()) > _COMMAND_TIMEOUT:
                    raise SettingsConflictError(_CHANGED)
                if change.reason.strip() and change.reason.strip() != entry.get("reason"):
                    raise SettingsConflictError(_CHANGED)
            return current
