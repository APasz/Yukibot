from __future__ import annotations

import logging
import threading
from _thread import RLock
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from pathlib import Path

from requests import HTTPError

import config
from _authority import (
    AuthorityClient,
    AuthorityResource,
    append_pending,
    pending_file_lock,
    read_json_object,
    read_pending,
    response_data,
    write_json_object,
    write_pending,
)
from _errors import require_type
from file_locking import exclusive_file_lock
from profile_models import AccessSnapshot, LinkQuery, Power_Level, ProfileEdit
from profile_store import ProfileStore
from user_preferences import (
    DEFAULT_USER_SETTINGS,
    USER_SETTINGS_SCHEMA_VERSION,
    ModWebTimestampSettings,
    ModWebUserSettings,
    UserSettingsAuthorityUpgradeRequiredError,
    UserSettingsConflictError,
    parse_user_settings_payload,
    serialize_user_settings_payload,
    user_settings_revision,
    validate_user_settings_user_id,
)

log = logging.getLogger("system")
USER_SETTINGS_LOCK: RLock = threading.RLock()

# Bound at process startup. Standalone file tools can still open explicit legacy files.
profile_store: ProfileStore | None = None
access = AccessSnapshot()
check_link: Callable[[LinkQuery, ProfileEdit | None], None] | None = None
update_levels: Callable[[int, dict[int, Power_Level], dict[int, Power_Level]], None] | None = None


@contextmanager
def user_settings_transaction(path: Path) -> Generator[None]:
    with USER_SETTINGS_LOCK, exclusive_file_lock(path.with_name(f".{path.name}.lock")):
        yield


# Used only to upgrade the old /misc time defaults on the settings authority.
_LEGACY_TIMEZONES = {
    375547210760454145: "Australia/Melbourne",
    1286408555615883275: "Europe/London",
    365865021215080448: "Europe/Zurich",
    1238890673709781017: "Europe/Helsinki",
    966684377985732618: "Europe/London",
    1340971786942025781: "Australia/Melbourne",
    792857784508219404: "Australia/Melbourne",
    1449629470615928872: "Australia/Melbourne",
}


def settings_for_import(payload: Mapping[str, object]) -> dict[int, ModWebUserSettings]:
    """Convert preferences without changing the files needed for rollback."""
    users = parse_user_settings_payload(payload)
    if not payload or payload["version"] == 1:
        for user_id, zone in _LEGACY_TIMEZONES.items():
            settings = users.get(user_id, DEFAULT_USER_SETTINGS)
            current = settings.timestamp
            if "timezone_name" not in current.model_fields_set:
                seeded = ModWebTimestampSettings.model_validate({**current.model_dump(), "timezone_name": zone})
                users[user_id] = settings.model_copy(update={"timestamp": seeded})
    return users


def upgrade_user_settings() -> None:
    """Upgrade the authority once, preserving every explicitly stored timezone."""
    if config.DATA_AUTHORITY_MODE is not config.DataAuthorityMode.LOCAL:
        return
    path = config.USER_SETTINGS
    with user_settings_transaction(path):
        payload = read_json_object(path) if path.exists() else {}
        users = settings_for_import(payload)
        if payload.get("version") == USER_SETTINGS_SCHEMA_VERSION:
            return
        if payload:
            # A rollback to the old authority cannot read the upgraded document.
            backup = path.parent / ".yukibot" / f"{path.stem}.v{payload['version']}.json"
            write_json_object(path=backup, payload=payload)
        write_json_object(path=path, payload=serialize_user_settings_payload(users))


def authority_client() -> AuthorityClient | None:
    if config.DATA_AUTHORITY_MODE is not config.DataAuthorityMode.REMOTE:
        return None
    if config.DATA_AUTHORITY_ENDPOINT is None or not config.DATA_AUTHORITY_TOKEN:
        raise ValueError(
            "Remote authority mode requires DATA_AUTHORITY_TOKEN and either DATA_AUTHORITY_HOST "
            "or an explicit PUBLIC_BASE_URL"
        )
    return AuthorityClient(
        config.DATA_AUTHORITY_ENDPOINT.base_url,
        config.DATA_AUTHORITY_TOKEN,
        config.DATA_AUTHORITY_TIMEOUT_SECONDS,
    )


def authority_cache_path(resource: AuthorityResource) -> Path:
    require_type(resource, AuthorityResource, "Invalid authority resource.", error=ValueError)
    match resource:
        case AuthorityResource.NAMES:
            filename = "discord_names.json"
        case AuthorityResource.USERS:
            filename = "users.json"
        case AuthorityResource.USER_SETTINGS:
            filename = "user_settings.json"
        case AuthorityResource.BOTS:
            filename = "bot_registry.json"
    return config.DATA_AUTHORITY_CACHE_DIR / filename


def authority_pending_names_path() -> Path:
    return config.DATA_AUTHORITY_CACHE_DIR / "discord_names.pending.jsonl"


def fetch_remote_payload(resource: AuthorityResource) -> dict[str, object]:
    client = authority_client()
    if client is None:
        raise RuntimeError("Remote authority client is not configured")
    return response_data(client.get_json(f"/authority/{resource.value}"))


def load_remote_access(*, allow_cached: bool) -> AccessSnapshot:
    """Use a validated disk snapshot only on cold start. Never roll back live permissions."""
    resource = AuthorityResource.USERS
    path = authority_cache_path(resource)
    try:
        payload = fetch_remote_payload(resource)
    except HTTPError:
        raise
    except OSError:
        if not allow_cached or not path.exists():
            raise
        log.warning("Using cached permissions while Yuki is unavailable.")
        return AccessSnapshot.parse(read_json_object(path))
    snapshot = AccessSnapshot.parse(payload)
    try:
        write_json_object(path, payload)
    except OSError:
        log.warning("Could not cache permissions. Using the current response.", exc_info=True)
    return snapshot


def fetch_remote_resource(resource: AuthorityResource) -> dict[str, object]:
    payload = fetch_remote_payload(resource)
    write_json_object(authority_cache_path(resource), payload)
    return payload


def fetch_remote_bot_registry() -> dict[str, config.BotMetadataSnapshot]:
    payload = fetch_remote_resource(AuthorityResource.BOTS)
    return {
        bot_id: config.BotMetadataSnapshot.model_validate(snapshot)
        for bot_id, snapshot in payload.items()
    }


def sync_remote_bot_metadata(
    snapshot: config.BotMetadataSnapshot,
) -> config.BotMetadataSnapshot:
    client = authority_client()
    if client is None:
        raise RuntimeError("Remote authority client is not configured")
    response = client.post_json(
        "/authority/bots/sync",
        {"data": snapshot.model_dump(mode="json")},
    )
    return config.BotMetadataSnapshot.model_validate(response_data(response))


def load_authority_json(
    resource: AuthorityResource, local_path: Path
) -> dict[str, object]:
    if config.DATA_AUTHORITY_MODE is config.DataAuthorityMode.LOCAL:
        return read_json_object(local_path)

    try:
        return fetch_remote_resource(resource)
    except Exception as xcp:
        return _fallback_snapshot(resource, local_path, xcp)


def _fallback_snapshot(resource: AuthorityResource, local_path: Path, error: Exception) -> dict[str, object]:
    for path in (authority_cache_path(resource), local_path):
        if path.exists():
            log.warning("Authority %s refresh failed. Using snapshot %s: %s", resource.value, path, error)
            return read_json_object(path)
    raise error


def _cache_user_settings(data: Mapping[str, object]) -> None:
    try:
        write_json_object(authority_cache_path(AuthorityResource.USER_SETTINGS), data)
    except OSError:
        log.warning("Could not update the local user settings cache.", exc_info=True)


def load_remote_user_settings(local_path: Path) -> dict[int, ModWebUserSettings]:
    """Validate fresh settings before replacing the last usable offline snapshot."""
    resource = AuthorityResource.USER_SETTINGS
    try:
        data = fetch_remote_payload(resource)
    except OSError as error:
        return parse_user_settings_payload(_fallback_snapshot(resource, local_path, error))
    settings = parse_user_settings_payload(data)
    _cache_user_settings(data)
    return settings


def save_authority_json(
    resource: AuthorityResource,
    local_path: Path,
    payload: Mapping[str, object],
) -> dict[str, object]:
    serializable_payload = dict(payload)
    if config.DATA_AUTHORITY_MODE is config.DataAuthorityMode.LOCAL:
        write_json_object(local_path, serializable_payload)
        return serializable_payload

    client = authority_client()
    if client is None:
        raise RuntimeError("Remote authority client is not configured")

    response = client.post_json(
        f"/authority/{resource.value}/replace", {"data": serializable_payload}
    )
    data = response_data(response)
    write_json_object(authority_cache_path(resource), data)
    return data


def settings_revision(user_id: int, settings: ModWebUserSettings) -> str:
    return user_settings_revision(user_id, settings, generation=access.generation(user_id))


def mutate_remote_user_settings(
    *,
    user_id: int,
    settings: ModWebUserSettings,
    expected_revision: str | None = None,
) -> dict[int, ModWebUserSettings]:
    """Atomically update one user's mod-web settings through the remote authority."""
    if config.DATA_AUTHORITY_MODE is not config.DataAuthorityMode.REMOTE:
        raise RuntimeError("Remote user settings mutation requires remote authority mode")
    user_id = validate_user_settings_user_id(user_id)

    client = authority_client()
    if client is None:
        raise RuntimeError("Remote authority client is not configured")
    payload: dict[str, object] = {"user_id": user_id, "settings": settings.model_dump(mode="json")}
    path = "/authority/user-settings/mutate"
    if expected_revision is not None:
        payload["expected_revision"] = expected_revision
        # A separate endpoint prevents older authorities from ignoring a concurrency token.
        path += "-checked"
    elif generation := access.generation(user_id):
        payload["generation"] = generation
    try:
        response = client.post_json(path, payload)
    except HTTPError as error:
        if error.response is not None:
            if error.response.status_code == 403:
                raise PermissionError("Account is inactive.") from error
            if error.response.status_code == 409:
                raise UserSettingsConflictError from error
            if expected_revision is not None and error.response.status_code == 404:
                raise UserSettingsAuthorityUpgradeRequiredError from error
        raise
    data = response_data(response)
    saved = parse_user_settings_payload(data)
    unchanged_default = settings == DEFAULT_USER_SETTINGS and expected_revision == settings_revision(user_id, settings)
    if saved.get(user_id) != settings and not (unchanged_default and user_id not in saved):
        raise RuntimeError("Saved user settings did not match the requested values.")
    _cache_user_settings(data)
    return saved


def flush_remote_name_mutations() -> int:
    if config.DATA_AUTHORITY_MODE is not config.DataAuthorityMode.REMOTE:
        return 0

    client = authority_client()
    if client is None:
        return 0

    pending_path = authority_pending_names_path()
    # Only one process may deliver the snapshot, while appends remain available
    # during network requests and are merged back before the queue is replaced.
    with pending_file_lock(pending_path, operation="flush"):
        with pending_file_lock(pending_path, operation="queue"):
            pending = read_pending(pending_path)
        if not pending:
            return 0
        for event in pending:
            _require_name_mutation_kind(event)
        sent = 0
        failed_at: int | None = None
        for index, event in enumerate(pending):
            try:
                client.post_json("/authority/names/mutate", {"event": event})
                sent += 1
            except Exception as xcp:
                log.warning("Pending name authority merge failed: %s", xcp)
                failed_at = index
                break
        # A failed event and its successors must remain ordered for the next attempt.
        remaining = pending[failed_at:] if failed_at is not None else []

        with pending_file_lock(pending_path, operation="queue"):
            current = read_pending(pending_path)
            if current[:len(pending)] != pending:
                raise RuntimeError("Pending name mutations changed while being delivered")
            write_pending(pending_path, [*remaining, *current[len(pending):]])
        return sent


def _require_name_mutation_kind(event: Mapping[str, object]) -> None:
    kind = event.get("kind")
    if not isinstance(kind, str) or not kind.strip():
        raise ValueError("Pending name mutation must have a non-empty kind")


def queue_remote_name_mutation(event: dict[str, object]) -> None:
    if config.DATA_AUTHORITY_MODE is not config.DataAuthorityMode.REMOTE:
        return

    _require_name_mutation_kind(event)
    path = authority_pending_names_path()
    with pending_file_lock(path, operation="queue"):
        append_pending(path, event)


def load_known_bot_snapshots() -> tuple[config.BotMetadataSnapshot, ...]:
    snapshots: list[config.BotMetadataSnapshot] = []
    try:
        snapshots.extend(config.load_bot_configuration(config.BOT_CONFIGURATION_PATH).known_bots.values())
    except Exception as xcp:
        log.warning("Failed to load local bot registry: %s", xcp)

    cache_path = authority_cache_path(AuthorityResource.BOTS)
    if cache_path.exists():
        try:
            raw_cache = read_json_object(cache_path)
            snapshots.extend(
                config.BotMetadataSnapshot.model_validate(snapshot)
                for snapshot in raw_cache.values()
                if isinstance(snapshot, dict)
            )
        except Exception as xcp:
            log.warning("Failed to load cached bot registry: %s", xcp)

    unique: dict[str, config.BotMetadataSnapshot] = {}
    for snapshot in snapshots:
        unique[snapshot.profile.id] = snapshot
    return tuple(unique.values())
