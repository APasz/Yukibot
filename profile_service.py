"""Route profile operations to the single writable authority."""

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Callable
from sqlite3 import Error as DatabaseError
from time import monotonic

from pydantic import BaseModel, StrictBool, TypeAdapter
from requests import HTTPError

import authority_service
import config
from _async_utils import run_blocking
from _security import Access_Control, Power_Level
from identity import Name_Cache, name_cache_lock
from profile_models import (
    DirectoryQuery,
    GameAccount,
    GameProvider,
    HistoryQuery,
    LevelUpdate,
    LinkPendingError,
    LinkQuery,
    Observation,
    ProfileAction,
    ProfileConflictError,
    ProfileEdit,
    ProfileHistory,
    UserDirectory,
)
from profile_store import ProfileStore

log = logging.getLogger(__name__)
PROFILE_PATH = "/authority/profiles/"
_acl: Access_Control | None = None
_recent: OrderedDict[GameAccount | int, float] = OrderedDict()
_OBSERVATION_INTERVAL = 60
_tasks: set[asyncio.Task[None]] = set()
_history = TypeAdapter(list[ProfileHistory])
_boolean = TypeAdapter(StrictBool)


def start() -> None:
    if config.DATA_AUTHORITY_MODE is config.DataAuthorityMode.LOCAL:
        db = ProfileStore(
            config.USER_SETTINGS.parent / ".yukibot" / "users.db",
            development_level=Access_Control.dev_bypass_level if config.INDEV else None,
        )
        with authority_service.user_settings_transaction(config.USER_SETTINGS):
            db.initialise(
                roles=config.FILE_USERS,
                names=config.DISCORD_NAMES,
                settings=config.USER_SETTINGS,
                read_settings=authority_service.settings_for_import,
            )
        authority_service.profile_store = db
    authority_service.check_link = check_link
    authority_service.update_levels = _update_levels


def bind(acl: Access_Control) -> None:
    global _acl
    _acl = acl


def store() -> ProfileStore | None:
    return authority_service.profile_store


def active() -> bool:
    return authority_service.check_link is not None


def _remote[T](operation: str, payload: BaseModel, validate: Callable[[object], T]) -> T:
    client = authority_service.authority_client()
    if client is None:
        raise RuntimeError("Profile authority is unavailable.")
    try:
        result = client.post_json(PROFILE_PATH + operation, payload.model_dump(mode="json"))
    except HTTPError as error:
        if error.response is None:
            raise
        status = error.response.status_code
        if status == 403:
            raise PermissionError("You cannot perform this action.") from error
        if status == 412:
            raise ProfileConflictError from error
        if status in (400, 409):
            raise ValueError(error.response.text) from error
        raise
    try:
        return validate(result["data"])
    except (KeyError, TypeError, ValueError) as exc:
        raise OSError("Invalid response from Yuki.") from exc


def edit_profile(edit: ProfileEdit) -> bool:
    cache = Name_Cache()
    db = store()
    if db is None:
        cache.flush_pending_mutations()
        if authority_service.authority_pending_names_path().exists():
            raise ValueError("Earlier changes are pending. Try again after sync.")
        changed = _remote("edit", edit, _boolean.validate_python)
        if not cache.refresh_from_authority():
            raise ValueError("Yuki saved the profile. Reload to refresh the local copy.")
        return changed
    values = edit.values
    return cache.save_alias_profile(
        edit.discord_id,
        display_name=values.display_name,
        general_aliases=values.general_aliases,
        app_aliases=values.app_aliases,
        steam_id=values.steam_id,
        minecraft_uuid=values.minecraft_uuid,
        create_manual=edit.expected_revision is None,
        manual_display_name=edit.manual_display_name,
        edit=edit,
    )


def directory(query: DirectoryQuery) -> UserDirectory:
    action = query.change.action if query.change else None
    names_changed = action in (ProfileAction.APPROVE, ProfileAction.DELETE, ProfileAction.BLOCK, ProfileAction.UNBLOCK)
    permissions_changed = action in (
        ProfileAction.LEVEL,
        ProfileAction.DISABLE,
        ProfileAction.ENABLE,
        ProfileAction.DELETE,
        ProfileAction.BLOCK,
        ProfileAction.UNBLOCK,
    )
    if db := store():
        if not (names_changed or permissions_changed):
            return db.directory(query)
        # Keep the cache and access checks in step with lifecycle changes.
        with name_cache_lock:
            result = db.directory(query)
            if permissions_changed and _acl:
                _acl.reload()
            if names_changed:
                Name_Cache().reload_profiles()
            return result

    result = _remote("directory", query, UserDirectory.model_validate)
    if permissions_changed and _acl:
        _acl.reload()
    if names_changed:
        Name_Cache().refresh_from_authority()
    return result


def history(query: HistoryQuery) -> list[ProfileHistory]:
    return db.history(query) if (db := store()) else _remote("history", query, _history.validate_python)


def _update_levels(actor: int, targets: dict[int, Power_Level], expected: dict[int, Power_Level]) -> None:
    access = authority_service.access
    generations = {uid: value for uid in targets if (value := access.generation(uid))}
    update = LevelUpdate(actor=actor, targets=targets, expected=expected, generations=generations)
    if db := store():
        db.change_levels(update)
    else:
        _remote("levels", update, lambda _: None)


def change_levels(update: LevelUpdate) -> None:
    db = store()
    if db is None:
        raise RuntimeError("Only Yuki can commit permission changes.")
    db.change_levels(update)
    if _acl:
        _acl.reload()


def check_link(query: LinkQuery, edit: ProfileEdit | None) -> None:
    if db := store():
        pending = db.request_link(query, edit=edit)
    elif edit is None:
        pending = _remote("link", query, _boolean.validate_python)
    else:
        raise RuntimeError("Profile edits require the authority.")
    if pending:
        raise LinkPendingError


def observe(event: Observation) -> None:
    if db := store():
        db.observe(event)
    else:
        _remote("observe", event, lambda _: None)


async def _record(event: Observation) -> None:
    try:
        await run_blocking(observe, event)
    except OSError, ValueError, RuntimeError, DatabaseError:
        log.warning("Could not record profile activity.", exc_info=True)


def track(event: Observation) -> None:
    """Coalesce player polls and Discord events without delaying the relay."""
    if not active():
        return
    key = event.account or event.discord_id
    if key is None:
        raise ValueError("Missing activity subject.")
    access = authority_service.access
    if event.discord_id is not None:
        if event.discord_id in access.denied:
            return
        if generation := access.generation(event.discord_id):
            event = event.model_copy(update={"generation": generation})
    if event.source != "login":
        now = monotonic()
        if _recent.get(key, 0) > now:
            return
        # Deadlines are ordered because every observation has the same lifetime.
        while _recent and next(iter(_recent.values())) <= now:
            _recent.popitem(last=False)
        _recent[key] = now + _OBSERVATION_INTERVAL
    task = asyncio.create_task(_record(event))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def track_player(provider: GameProvider, identifier: str, name: str) -> None:
    if not active():
        return
    try:
        account = GameAccount(provider=provider, identifier=identifier)
        event = Observation(source="game", account=account, name=name)
    except ValueError:
        log.warning("Ignored invalid %s player identity.", provider)
        return
    track(event)
