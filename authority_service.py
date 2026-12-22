from __future__ import annotations

import logging
import threading
from _thread import RLock
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path

from requests import HTTPError

import config
from file_locking import exclusive_file_lock
from user_preferences import (
    DEFAULT_USER_SETTINGS,
    ModWebUserSettings,
    UserSettingsAuthorityUpgradeRequiredError,
    UserSettingsConflictError,
    parse_user_settings_payload,
    validate_user_settings_user_id,
)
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

log = logging.getLogger("system")
USER_SETTINGS_LOCK: RLock = threading.RLock()


@contextmanager
def user_settings_transaction(path: Path) -> Generator[None]:
    with USER_SETTINGS_LOCK, exclusive_file_lock(path.with_name(f".{path.name}.lock")):
        yield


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
    if resource is AuthorityResource.NAMES:
        filename = "discord_names.json"
    elif resource is AuthorityResource.USERS:
        filename = "users.json"
    elif resource is AuthorityResource.USER_SETTINGS:
        filename = "user_settings.json"
    elif resource is AuthorityResource.BOTS:
        filename = "bot_registry.json"
    else:
        raise ValueError(f"Unsupported authority resource: {resource!r}")
    return config.DATA_AUTHORITY_CACHE_DIR / filename


def authority_pending_names_path() -> Path:
    return config.DATA_AUTHORITY_CACHE_DIR / "discord_names.pending.jsonl"


def fetch_remote_resource(resource: AuthorityResource) -> dict[str, object]:
    client = authority_client()
    if client is None:
        raise RuntimeError("Remote authority client is not configured")
    payload = response_data(client.get_json(f"/authority/{resource.value}"))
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

    cache_path = authority_cache_path(resource)
    try:
        return fetch_remote_resource(resource)
    except Exception as xcp:
        if cache_path.exists():
            log.warning(
                f"Authority {resource.value} refresh failed; using cache {cache_path}: {xcp}"
            )
            return read_json_object(cache_path)
        if local_path.exists():
            log.warning(
                f"Authority {resource.value} refresh failed and no cache was found; "
                f"using local snapshot {local_path}: {xcp}"
            )
            return read_json_object(local_path)
        raise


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
    try:
        response = client.post_json(path, payload)
    except HTTPError as error:
        if expected_revision is not None and error.response is not None:
            if error.response.status_code == 409:
                raise UserSettingsConflictError from error
            if error.response.status_code == 404:
                raise UserSettingsAuthorityUpgradeRequiredError from error
        raise
    data = response_data(response)
    saved = parse_user_settings_payload(data)
    if saved.get(user_id, DEFAULT_USER_SETTINGS) != settings:
        raise RuntimeError("Saved user settings did not match the requested values.")
    try:
        write_json_object(authority_cache_path(AuthorityResource.USER_SETTINGS), data)
    except OSError:
        log.warning("Settings were saved to the authority, but updating the local cache failed.", exc_info=True)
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
