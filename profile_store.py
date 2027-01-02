"""Transactional profile storage. Only Yuki opens this database."""

import sqlite3
import time
from collections import defaultdict
from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Literal, NamedTuple, cast

from _authority import read_json_object, write_json_object
from _json_data import decode_json
from profile_models import (
    ACTION_LEVEL,
    ADMIN_NOTE_LIMIT,
    AccountState,
    AliasValues,
    DirectoryEntry,
    DirectoryQuery,
    GameAccount,
    GameProvider,
    HistoryQuery,
    LevelUpdate,
    LinkedID,
    LinkQuery,
    LinkRequest,
    NameCodec,
    Observation,
    Power_Level,
    ProfileAction,
    ProfileChange,
    ProfileConflictError,
    ProfileEdit,
    ProfileHistory,
    RoleCodec,
    UserDirectory,
    UserNames,
)
from user_preferences import (
    DEFAULT_USER_SETTINGS,
    ModWebUserSettings,
    UserSettingsConflictError,
    parse_user_settings_payload,
    serialize_user_settings_payload,
    user_settings_revision,
    validate_user_settings_user_id,
)

# Keep each validated name record intact. Indexed projections enforce one owner
# without introducing a second writable copy of the linked account IDs.
_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    discord TEXT UNIQUE,
    names TEXT NOT NULL DEFAULT '{}',
    steam TEXT GENERATED ALWAYS AS (json_extract(names, '$.platform_ids.steam')),
    minecraft TEXT GENERATED ALWAYS AS (json_extract(names, '$.games.minecraft[1]')),
    settings TEXT,
    level INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'active',
    note TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 0,
    first_seen INTEGER, last_seen INTEGER, last_login INTEGER, last_game INTEGER,
    CHECK(discord IS NOT NULL OR level=0),
    UNIQUE(steam), UNIQUE(minecraft)
);
CREATE TABLE requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source INTEGER NOT NULL REFERENCES profiles ON DELETE CASCADE,
    destination INTEGER NOT NULL REFERENCES profiles ON DELETE CASCADE,
    UNIQUE(source,destination)
);
CREATE TABLE history (
    id INTEGER PRIMARY KEY, profile INTEGER NOT NULL, time INTEGER NOT NULL,
    actor TEXT, description TEXT NOT NULL
);
CREATE INDEX history_by_profile ON history(profile,id);
CREATE TABLE event_barriers (discord TEXT PRIMARY KEY, cutoff_ns INTEGER NOT NULL);
"""

_SESSION_SCHEMA = """
ALTER TABLE event_barriers ADD COLUMN session_generation INTEGER NOT NULL DEFAULT 0;
PRAGMA user_version=2;
"""


_VISIBLE_NAMES = "discord IS NOT NULL AND state!='blocked'"


def _documents(db: sqlite3.Connection, column: Literal["settings", "names"]) -> Iterable[tuple[str, str]]:
    condition = "discord IS NOT NULL AND settings IS NOT NULL" if column == "settings" else _VISIBLE_NAMES
    return cast(
        Iterable[tuple[str, str]],
        db.execute(f"SELECT discord,{column} FROM profiles WHERE {condition}"),
    )


def _names_json(names: UserNames) -> str:
    return names.model_dump_json(exclude={"names"})


def _accounts(names: UserNames) -> list[GameAccount]:
    result: list[GameAccount] = []
    if steam := names.platform_ids.get("steam"):
        result.append(GameAccount(provider="steam", identifier=steam))
    if uuid := names.games.get("minecraft", (None, None))[1]:
        result.append(GameAccount(provider="minecraft", identifier=uuid))
    return result


def _linked_ids(discord: str | None, names: UserNames) -> list[LinkedID]:
    ids = [LinkedID(kind="discord", provider="discord", identifier=discord)] if discord else []
    ids.extend(LinkedID(kind="platform", provider=key, identifier=value) for key, value in names.platform_ids.items())
    ids.extend(
        LinkedID(kind="game", provider=key, identifier=value) for key, (_, value) in names.games.items() if value
    )
    return ids


def _check_extra_links(db: sqlite3.Connection, added: set[LinkedID]) -> None:
    """The unique SQLite projections cover Steam and Minecraft, including blocked rows."""
    if all((item.kind, item.provider) in {("platform", "steam"), ("game", "minecraft")} for item in added):
        return
    rows = db.execute("SELECT names FROM profiles WHERE state='blocked'")
    for (raw,) in cast(Iterable[tuple[str]], rows):
        if not added.isdisjoint(_linked_ids(None, UserNames.model_validate_json(raw))):
            raise ValueError("This account is unavailable.")


def _labels(names: UserNames) -> list[str]:
    values = [
        names.display_overrides.value,
        names.global_name,
        names.account,
        *names.guild_names.values(),
        *sorted(names.nicknames),
        *(alias for alias, _ in names.games.values()),
    ]
    return list(dict.fromkeys(value for value in values if value))


def _audit(db: sqlite3.Connection, profile: int, actor: int | None, description: str) -> None:
    db.execute(
        "INSERT INTO history(profile,time,actor,description) VALUES(?,unixepoch(),?,?)",
        (profile, str(actor) if actor is not None else None, description),
    )


class _ProfileRow(NamedTuple):
    id: int
    discord: str | None
    names: str
    level: int
    state: str
    note: str
    revision: int
    first_seen: int | None
    last_seen: int | None
    last_login: int | None
    last_game: int | None
    settings: str | None
    steam: str | None
    minecraft: str | None

    def linked(self, provider: GameProvider) -> str | None:
        return self.steam if provider == "steam" else self.minecraft


# Generate the projection from the record so schema column order never matters.
_PROFILE_COLUMNS = ", ".join(_ProfileRow._fields)
_DIRECTORY_COLUMNS = ", ".join(
    "NULL" if key in {"settings", "steam", "minecraft"} else key for key in _ProfileRow._fields
)


def _profile(cursor: sqlite3.Cursor) -> _ProfileRow | None:
    row = cast(tuple[object, ...] | None, cursor.fetchone())
    return _ProfileRow._make(row) if row is not None else None


def _find(
    db: sqlite3.Connection, column: Literal["discord", "id"] | GameProvider, key: str | int
) -> _ProfileRow | None:
    return _profile(db.execute(f"SELECT {_PROFILE_COLUMNS} FROM profiles WHERE {column}=?", (key,)))


def _discord_profile(db: sqlite3.Connection, discord_id: int, *, edit: ProfileEdit | None = None) -> _ProfileRow:
    key = str(validate_user_settings_user_id(discord_id))
    row = _find(db, "discord", key)
    if edit is not None and (edit.expected_revision is None) != (row is None):
        raise ProfileConflictError
    if row is not None:
        return row
    created = _profile(db.execute(f"INSERT INTO profiles(discord) VALUES(?) RETURNING {_PROFILE_COLUMNS}", (key,)))
    if created is None:
        raise RuntimeError("SQLite did not return the new profile.")
    return created


def _generation(db: sqlite3.Connection, discord: str) -> int:
    row = cast(
        tuple[int] | None,
        db.execute("SELECT session_generation FROM event_barriers WHERE discord=?", (discord,)).fetchone(),
    )
    return row[0] if row else 0


def _invalidate_events(db: sqlite3.Connection, discord: str, *, revoke_sessions: bool) -> None:
    db.execute(
        """INSERT INTO event_barriers(discord,cutoff_ns,session_generation) VALUES(?,?,?)
           ON CONFLICT(discord) DO UPDATE SET cutoff_ns=excluded.cutoff_ns,
               session_generation=session_generation + excluded.session_generation""",
        (discord, time.time_ns(), revoke_sessions),
    )


def _owner(db: sqlite3.Connection, account: GameAccount) -> _ProfileRow | None:
    return _find(db, account.provider, account.identifier)


def _actions(row: _ProfileRow, level: Power_Level) -> list[ProfileAction]:
    if level <= row.level:
        return []
    state = AccountState(row.state)
    available: set[ProfileAction] = set()
    if state == AccountState.BLOCKED:
        available.add(ProfileAction.UNBLOCK)
    else:
        available.update((ProfileAction.BLOCK, ProfileAction.DELETE, ProfileAction.NOTE))
        available.add(ProfileAction.ENABLE if state == AccountState.DISABLED else ProfileAction.DISABLE)
        if row.discord:
            available.update((ProfileAction.LEVEL, ProfileAction.RESET))
            if state == AccountState.ACTIVE:
                available.update((ProfileAction.APPROVE, ProfileAction.REJECT))
    return [action for action, required in ACTION_LEVEL.items() if action in available and level >= required]


class ProfileStore:
    def __init__(self, path: Path, *, development_level: Callable[[int], Power_Level | None] | None = None) -> None:
        self.path = path
        self._development_level = development_level
        self._preferences: dict[int, ModWebUserSettings] = {}

    def _actor(self, db: sqlite3.Connection, actor: int) -> Power_Level:
        if self._development_level:
            access = self._development_level(actor)
            if access is not None and access >= Power_Level.admin:
                return access
        row = cast(
            tuple[int] | None,
            db.execute("SELECT level FROM profiles WHERE discord=? AND state='active'", (str(actor),)).fetchone(),
        )
        level = Power_Level(row[0]) if row else Power_Level.guest
        if level < Power_Level.admin:
            raise PermissionError("Admin access is required.")
        return level

    @contextmanager
    def transaction(self, *, write: bool = False) -> Generator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def initialise(
        self,
        *,
        roles: Path,
        names: Path,
        settings: Path,
        read_settings: Callable[[Mapping[str, object]], dict[int, ModWebUserSettings]] = parse_user_settings_payload,
    ) -> None:
        """Import the union of all three sources once. Preserve the originals for rollback."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db, db:
            version = cast(tuple[int], db.execute("PRAGMA user_version").fetchone())[0]
            if version == 2:
                return
            if version == 1:
                db.executescript("BEGIN IMMEDIATE;" + _SESSION_SCHEMA)
                return
            if version != 0:
                raise ValueError(f"Unsupported user database version {version}.")
            sources = {path: read_json_object(path) if path.exists() else {} for path in (roles, names, settings)}
            levels, problems = RoleCodec._parse_roles(sources[roles])
            if problems:
                raise ValueError("Invalid permissions. " + " ".join(problems))
            entries = NameCodec._entries_from_serialized(sources[names])
            preferences = read_settings(sources[settings])
            for path, data in sources.items():
                if path.exists():
                    write_json_object(self.path.parent / "before-users-db" / path.name, data)
            db.executescript(_SCHEMA + _SESSION_SCHEMA)
            for uid in sorted(levels.keys() | entries.keys() | preferences.keys()):
                validate_user_settings_user_id(uid)
                entry = entries.get(uid) or UserNames()
                alias, uuid = entry.games.get("minecraft", (None, None))
                if uuid:
                    entry.games["minecraft"] = alias, NameCodec._normalised_game_uuid("minecraft", uuid)
                _accounts(entry)
                db.execute(
                    "INSERT INTO profiles(discord,names,settings,level) VALUES(?,?,?,?)",
                    (
                        str(uid),
                        _names_json(entry),
                        preferences[uid].model_dump_json() if uid in preferences else None,
                        levels.get(uid, Power_Level.guest),
                    ),
                )
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("User database failed its integrity check.")

    def permissions(self) -> dict[str, list[int] | dict[str, int]]:
        with self.transaction() as db:
            rows = cast(
                list[tuple[str, int, str]],
                db.execute("SELECT discord,level,state FROM profiles WHERE discord IS NOT NULL").fetchall(),
            )
            generations = dict(
                cast(
                    Iterable[tuple[str, int]],
                    db.execute("SELECT discord,session_generation FROM event_barriers WHERE session_generation > 0"),
                )
            )
        result: dict[str, list[int] | dict[str, int]] = dict(
            RoleCodec._serializable_roles({int(uid): Power_Level(level) for uid, level, _ in rows})
        )
        result["session_generations"] = generations
        result["denied"] = [int(uid) for uid, _, state in rows if state != AccountState.ACTIVE]
        return result

    def change_levels(self, update: LevelUpdate) -> None:
        with self.transaction(write=True) as db:
            level = self._actor(db, update.actor)
            for target, new_level in update.targets.items():
                row = _discord_profile(db, target)
                if update.expected.get(target) != row.level or update.generations.get(target, 0) != _generation(
                    db, str(target)
                ):
                    raise ValueError("Permissions changed. Reload the directory.")
                self._change(
                    db,
                    row,
                    level,
                    update.actor,
                    ProfileChange(
                        action=ProfileAction.LEVEL, profile_id=row.id, revision=row.revision, level=new_level
                    ),
                )

    def discord_ids(self) -> set[int]:
        with self.transaction() as db:
            rows = cast(Iterable[tuple[str]], db.execute(f"SELECT discord FROM profiles WHERE {_VISIBLE_NAMES}"))
            return {int(uid) for (uid,) in rows}

    def name_snapshot(self) -> dict[str, object]:
        """Include accounts created by grants or logins before a Discord cache refresh."""
        with self.transaction() as db:
            return {uid: decode_json(data) for uid, data in _documents(db, "names")}

    def names(self) -> dict[int, UserNames]:
        with self.transaction() as db:
            return {int(uid): UserNames.model_validate_json(data) for uid, data in _documents(db, "names")}

    def save_names(self, entries: Iterable[tuple[int, UserNames]], edit: ProfileEdit | None = None) -> None:
        with self.transaction(write=True) as db:
            actor = edit.actor if edit else None
            for uid, entry in entries:
                row = _discord_profile(db, uid, edit=edit)
                old = UserNames.model_validate_json(row.names)
                if edit:
                    self._check_edit(db, row, edit, old)
                    # Preserve Discord fields that changed while the editor was open.
                    if edit.expected_revision is not None:
                        entry = old.model_copy(
                            update=dict(
                                display_overrides=entry.display_overrides,
                                nicknames=entry.nicknames,
                                games=entry.games,
                                platform_ids=entry.platform_ids,
                            )
                        )
                if row.state == AccountState.BLOCKED:
                    raise PermissionError("This profile is unavailable.")
                data = _names_json(entry)
                if data == row.names:
                    continue
                before = ", ".join(_labels(old)) or "—"
                after = ", ".join(_labels(entry)) or "—"
                if before != after:
                    _audit(db, row.id, actor, f"Names changed from {before} to {after}.")
                if old.platform_ids != entry.platform_ids or old.games != entry.games:
                    old_ids = set(_linked_ids(None, old))
                    new_ids = set(_linked_ids(None, entry))
                    if old_ids != new_ids:
                        _check_extra_links(db, new_ids - old_ids)
                        _audit(db, row.id, actor, "Linked accounts changed.")
                try:
                    db.execute("UPDATE profiles SET names=?, revision=revision+1 WHERE id=?", (data, row.id))
                except sqlite3.IntegrityError as exc:
                    if exc.sqlite_errorcode != sqlite3.SQLITE_CONSTRAINT_UNIQUE:
                        raise
                    raise ValueError("This account is already linked. Reload the profile.") from exc

    def _check_edit(self, db: sqlite3.Connection, row: _ProfileRow, edit: ProfileEdit, old: UserNames) -> None:
        if row.discord != str(edit.discord_id) or row.state == AccountState.BLOCKED:
            raise PermissionError("This profile is unavailable.")
        if edit.actor != edit.discord_id or edit.expected_revision is None:
            level = self._actor(db, edit.actor)
            if level < Power_Level.sudo or level <= row.level:
                raise PermissionError("You cannot edit this profile.")
        elif row.state != AccountState.ACTIVE or row.level < Power_Level.visitor:
            raise PermissionError("Visitor access is required.")
        if edit.expected_revision is not None:
            values = AliasValues.from_names(old, edit.values.app_aliases)
            if values.revision(generation=_generation(db, str(edit.discord_id))) != edit.expected_revision:
                raise ProfileConflictError

    def invalidate_preferences(self) -> None:
        # Replace the cache so a read started before commit cannot repopulate it with old values.
        self._preferences = {}

    def user_preferences(self, uid: int, *, refresh: bool = False) -> ModWebUserSettings:
        cache = self._preferences
        if not refresh and uid in cache:
            return cache[uid]
        with self.transaction() as db:
            row = cast(
                tuple[str | None] | None,
                db.execute("SELECT settings FROM profiles WHERE discord=?", (str(uid),)).fetchone(),
            )
        if row is None:
            return DEFAULT_USER_SETTINGS
        settings = ModWebUserSettings.model_validate_json(row[0]) if row[0] is not None else DEFAULT_USER_SETTINGS
        cache[uid] = settings
        return settings

    @staticmethod
    def _read_preferences(db: sqlite3.Connection) -> dict[int, ModWebUserSettings]:
        return {int(uid): ModWebUserSettings.model_validate_json(raw) for uid, raw in _documents(db, "settings")}

    def preferences(self) -> dict[str, object]:
        with self.transaction() as db:
            values = self._read_preferences(db)
        return serialize_user_settings_payload(values)

    def save_preferences(
        self, uid: int, settings: ModWebUserSettings, revision: str | None, *, generation: int = 0
    ) -> bool:
        with self._preference_update(uid, settings, revision, generation) as (_, changed):
            return changed

    def save_preferences_snapshot(
        self, uid: int, settings: ModWebUserSettings, revision: str | None, *, generation: int
    ) -> dict[str, object]:
        """Return a receipt from the same transaction, even when the defaults need no write."""
        with self._preference_update(uid, settings, revision, generation) as (db, _):
            values = self._read_preferences(db)
            values.setdefault(uid, settings)
        return serialize_user_settings_payload(values)

    @contextmanager
    def _preference_update(
        self, uid: int, settings: ModWebUserSettings, revision: str | None, generation: int
    ) -> Generator[tuple[sqlite3.Connection, bool]]:
        with self.transaction(write=True) as db:
            key = str(validate_user_settings_user_id(uid))
            row = _find(db, "discord", key)
            if row is None:
                if db.execute("SELECT 1 FROM event_barriers WHERE discord=?", (key,)).fetchone():
                    raise UserSettingsConflictError
                row = _discord_profile(db, uid)
            if row.state != AccountState.ACTIVE:
                raise PermissionError("Account is inactive.")
            current = ModWebUserSettings.model_validate_json(row.settings) if row.settings else DEFAULT_USER_SETTINGS
            current_generation = _generation(db, key)
            if revision is None:
                if generation != current_generation:
                    raise UserSettingsConflictError
            elif revision != user_settings_revision(uid, current, generation=current_generation):
                raise UserSettingsConflictError
            changed = current != settings
            if changed:
                db.execute(
                    "UPDATE profiles SET settings=?,revision=revision+1 WHERE id=?",
                    (settings.model_dump_json(), row.id),
                )
            yield db, changed
        if changed:
            self.invalidate_preferences()

    def observe(self, event: Observation) -> None:
        with self.transaction(write=True) as db:
            if event.account:
                account = event.account
                row = _owner(db, account)
                if row is None:
                    names = UserNames(global_name=event.name)
                    self._attach(names, account)
                    db.execute(
                        """INSERT INTO profiles(names,first_seen,last_seen,last_game)
                                  VALUES(?,unixepoch(),unixepoch(),unixepoch())""",
                        (_names_json(names),),
                    )
                    return
            elif event.discord_id:
                if event.generation != _generation(db, str(event.discord_id)):
                    return
                row = _discord_profile(db, event.discord_id)
            else:
                raise ValueError("No account for observation.")
            if row.state != AccountState.ACTIVE:
                return
            if event.account and event.name and row.discord is None:
                names = UserNames.model_validate_json(row.names)
                if names.global_name != event.name:
                    _audit(db, row.id, None, f"Player name changed from {names.global_name or '—'} to {event.name}.")
                    names.global_name = event.name
                    db.execute(
                        "UPDATE profiles SET names=?,revision=revision+1 WHERE id=?", (_names_json(names), row.id)
                    )
                    # The player name is part of the confirmation shown on each destination.
                    db.execute(
                        """UPDATE profiles SET revision=revision+1
                           WHERE id IN (SELECT destination FROM requests WHERE source=?)""",
                        (row.id,),
                    )
            db.execute(
                """UPDATE profiles SET first_seen=coalesce(first_seen,unixepoch()), last_seen=unixepoch(),
                          last_game=CASE WHEN ? THEN unixepoch() ELSE last_game END,
                          last_login=CASE WHEN ? THEN unixepoch() ELSE last_login END WHERE id=?""",
                (event.source == "game", event.source == "login", row.id),
            )

    def request_link(self, query: LinkQuery, *, edit: ProfileEdit | None = None) -> bool:
        """Return True when approval is needed. Never expose the other profile to the requester."""
        with self.transaction(write=True) as db:
            source = _owner(db, query.account)
            if source is None or source.discord == str(query.discord_id):
                return False
            if source.discord or source.state != AccountState.ACTIVE:
                raise ValueError("This account is unavailable.")
            target = _find(db, "discord", str(query.discord_id))
            if target is None:
                raise ValueError("Save the Discord profile before you request a link.")
            if edit is not None:
                if edit.expected_revision is None:
                    raise ProfileConflictError
                self._check_edit(db, target, edit, UserNames.model_validate_json(target.names))
            if target.state != AccountState.ACTIVE or target.linked(query.account.provider):
                raise ValueError("Clear the existing link before you request another.")
            added = db.execute(
                "INSERT INTO requests(source,destination) VALUES(?,?) ON CONFLICT DO NOTHING",
                (source.id, target.id),
            )
            if added.rowcount:
                db.execute("UPDATE profiles SET revision=revision+1 WHERE id=?", (target.id,))
            return True

    @staticmethod
    def _attach(entry: UserNames, account: GameAccount) -> None:
        if account.provider == "steam":
            entry.platform_ids["steam"] = account.identifier
        else:
            entry.games["minecraft"] = entry.games.get("minecraft", (None, None))[0], account.identifier

    def directory(self, query: DirectoryQuery) -> UserDirectory:
        with self.transaction(write=query.change is not None) as db:
            level = self._actor(db, query.actor)
            if change := query.change:
                target = _find(db, "id", change.profile_id)
                if not target:
                    raise ValueError("Profile no longer exists.")
                self._change(db, target, level, query.actor, change)
            pending: dict[int, list[LinkRequest]] = defaultdict(list)
            requests = db.execute("""SELECT r.id,r.destination,r.source,p.names FROM requests r
                                         JOIN profiles p ON p.id=r.source""")
            for request_id, destination, source, data in cast(Iterable[tuple[int, int, int, str]], requests):
                names = UserNames.model_validate_json(data)
                pending[destination].append(
                    LinkRequest(
                        request_id=request_id,
                        source_id=source,
                        player=names.global_name or "Unknown player",
                        account=_accounts(names)[0],
                    )
                )
            users: list[DirectoryEntry] = []
            rows = db.execute(f"SELECT {_DIRECTORY_COLUMNS} FROM profiles ORDER BY id")
            for row in map(_ProfileRow._make, rows):
                names = UserNames.model_validate_json(row.names)
                labels = _labels(names)
                users.append(
                    DirectoryEntry(
                        profile_id=row.id,
                        revision=row.revision,
                        discord_id=row.discord,
                        avatar_hash=names.avatar_hash,
                        label=next(iter(labels), row.discord or f"Player {row.id}"),
                        aliases=labels,
                        accounts=_linked_ids(row.discord, names),
                        level=Power_Level(row.level),
                        state=AccountState(row.state),
                        manual=names.is_manual,
                        unresolved=bool(row.discord and not names.account),
                        first_seen=row.first_seen,
                        last_seen=row.last_seen,
                        last_login=row.last_login,
                        last_game=row.last_game,
                        note=row.note,
                        requests=pending[row.id],
                        actions=_actions(row, level),
                    )
                )
            directory = UserDirectory(
                actor_level=level,
                users=users,
                levels={v.name.title(): v for v in Power_Level},
                sections=list(ModWebUserSettings.model_fields),
            )

        if change and change.affects_settings:
            self.invalidate_preferences()
        return directory

    def history(self, query: HistoryQuery) -> list[ProfileHistory]:
        with self.transaction() as db:
            self._actor(db, query.actor)
            rows = db.execute(
                "SELECT time,actor,description FROM history WHERE profile=? ORDER BY id DESC LIMIT 100",
                (query.profile_id,),
            )
            return [
                ProfileHistory(time=stamp, actor=actor, description=description)
                for stamp, actor, description in cast(Iterable[tuple[int, str | None, str]], rows)
            ]

    def _change(
        self, db: sqlite3.Connection, row: _ProfileRow, level: Power_Level, actor: int, change: ProfileChange
    ) -> None:
        target = change.profile_id
        action = change.action
        if row.discord == str(actor) or action not in _actions(row, level):
            raise PermissionError("You cannot perform this action on this profile.")
        if row.revision != change.revision:
            raise ValueError("Profile changed. Refresh the directory.")
        match action:
            case ProfileAction.LEVEL:
                if change.level is None or change.level >= level:
                    raise PermissionError("Select a level below your own.")
                db.execute("UPDATE profiles SET level=? WHERE id=?", (change.level, target))
                description = f"Access changed from {Power_Level(row.level).name} to {change.level.name}."
            case ProfileAction.NOTE:
                db.execute("UPDATE profiles SET note=? WHERE id=?", (change.note, target))
                description = "Updated the admin note."
            case ProfileAction.RESET:
                if change.section is None:
                    data = None
                else:
                    if change.section not in ModWebUserSettings.model_fields:
                        raise ValueError("Unknown settings section.")
                    saved = (
                        ModWebUserSettings.model_validate_json(row.settings) if row.settings else DEFAULT_USER_SETTINGS
                    )
                    data = ModWebUserSettings.model_validate(
                        saved.model_dump(exclude={change.section})
                    ).model_dump_json()
                db.execute("UPDATE profiles SET settings=? WHERE id=?", (data, target))
                description = f"Reset {change.section or 'all'} settings."
            case ProfileAction.DISABLE | ProfileAction.ENABLE:
                state = AccountState.DISABLED if action == ProfileAction.DISABLE else AccountState.ACTIVE
                db.execute("UPDATE profiles SET state=? WHERE id=?", (state, target))
                if state == AccountState.DISABLED and row.discord:
                    _invalidate_events(db, row.discord, revoke_sessions=True)
                description = f"Account is {state}."
            case ProfileAction.BLOCK | ProfileAction.DELETE | ProfileAction.UNBLOCK:
                if row.discord:
                    _invalidate_events(db, row.discord, revoke_sessions=True)
                db.execute("DELETE FROM history WHERE profile=?", (target,))
                db.execute("DELETE FROM requests WHERE source=? OR destination=?", (target, target))
                if action == ProfileAction.BLOCK:
                    old = UserNames.model_validate_json(row.names)
                    linked = set(_linked_ids(row.discord, old))
                    keep = linked.difference(change.exclude)
                    if not keep or not linked.issuperset(change.exclude):
                        raise ValueError("Select at least one current account ID.")
                    ids = UserNames(
                        platform_ids={i.provider: i.identifier for i in keep if i.kind == "platform"},
                        games={i.provider: (None, i.identifier) for i in keep if i.kind == "game"},
                    )
                    discord = next((i.identifier for i in keep if i.kind == "discord"), None)
                    db.execute(
                        """UPDATE profiles SET names=?,discord=?,settings=NULL,level=0,note='',state='blocked',
                                  first_seen=NULL,last_seen=NULL,last_game=NULL,last_login=NULL WHERE id=?""",
                        (_names_json(ids), discord, target),
                    )
                    description = "Blocked the selected IDs and erased profile data."
                else:
                    db.execute("DELETE FROM profiles WHERE id=?", (target,))
                    description = "Removed the block." if action == ProfileAction.UNBLOCK else "Deleted the profile."
            case ProfileAction.APPROVE | ProfileAction.REJECT:
                description = self._review(db, row, change)
        db.execute("UPDATE profiles SET revision=revision+1 WHERE id=?", (target,))
        _audit(db, target, actor, description)

    def _review(self, db: sqlite3.Connection, target: _ProfileRow, change: ProfileChange) -> str:
        source = _profile(
            db.execute(
                f"""SELECT {_PROFILE_COLUMNS} FROM profiles WHERE discord IS NULL AND
                       id=(SELECT source FROM requests WHERE id=? AND destination=?)""",
                (change.request_id, target.id),
            )
        )
        if source is None:
            raise ValueError("This request is no longer available.")
        if change.action == ProfileAction.REJECT:
            db.execute("DELETE FROM requests WHERE id=?", (change.request_id,))
            return "Rejected the link request."
        (account,) = _accounts(UserNames.model_validate_json(source.names))
        if source.state != AccountState.ACTIVE or target.linked(account.provider):
            raise ValueError("Check the player status and existing links.")
        if target.discord is None or source.first_seen is None or source.last_seen is None or source.last_game is None:
            raise ValueError("Cannot merge an incomplete player profile.")
        names = UserNames.model_validate_json(target.names)
        self._attach(names, account)
        note = "\n".join(filter(None, [target.note, source.note]))
        if len(note) > ADMIN_NOTE_LIMIT:
            raise ValueError(f"Shorten the combined admin notes to {ADMIN_NOTE_LIMIT} characters before merging.")
        _invalidate_events(db, target.discord, revoke_sessions=False)
        db.execute("UPDATE history SET profile=? WHERE profile=?", (target.id, source.id))
        db.execute("DELETE FROM profiles WHERE id=?", (source.id,))
        db.execute(
            """UPDATE profiles SET names=?,note=?,first_seen=?,last_seen=?,last_game=? WHERE id=?""",
            (
                _names_json(names),
                note,
                min(target.first_seen or source.first_seen, source.first_seen),
                max(target.last_seen or 0, source.last_seen),
                max(target.last_game or 0, source.last_game),
                target.id,
            ),
        )
        return f"Linked {account.provider} profile {source.id}."

    def accepts_event(self, uid: int, timestamp: int, generation: int = 0) -> bool:
        with self.transaction() as db:
            row = cast(
                tuple[int, int, int],
                db.execute(
                    """SELECT coalesce(cutoff_ns,0),coalesce(session_generation,0),
                          coalesce(state='active',1)
                   FROM (SELECT ? AS discord)
                   LEFT JOIN event_barriers USING(discord) LEFT JOIN profiles USING(discord)""",
                    (str(uid),),
                ).fetchone(),
            )
            cutoff, current, active = row
            return bool(active) and generation == current and (not cutoff or timestamp > cutoff)
