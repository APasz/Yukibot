from __future__ import annotations

import atexit
import json
import logging
import os
import tempfile
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal, TypeAlias, cast

from pydantic import BaseModel, ConfigDict

from http_sessions import ThreadLocalHttpSessions

_http_sessions = ThreadLocalHttpSessions()
atexit.register(_http_sessions.close)

log = logging.getLogger(__name__)
JsonScalar: TypeAlias = None | bool | int | float | str
JsonValue: TypeAlias = JsonScalar | Sequence["JsonValue"] | Mapping[str, "JsonValue"]
AUTHORITY_HEALTH_PATH = "/authority/health"


class AuthorityHealth(BaseModel):
    """Readiness and API support advertised by a running authority."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    ready: bool
    user_settings_revision_checks: bool


def _json_object(value: object, *, label: str) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{label} must be a JSON object")
    mapping = cast(Mapping[object, object], value)
    result: dict[str, object] = {}
    for key, item in mapping.items():
        if not isinstance(key, str):
            raise TypeError(f"{label} keys must be strings")
        result[key] = item
    return result


class AuthorityResource(StrEnum):
    BOTS = "bots"
    USERS = "users"
    NAMES = "names"
    USER_SETTINGS = "user-settings"


class NameMutationKind(StrEnum):
    ADD_NAME = "add_name"
    CLEAN_NAMES = "clean_names"
    REMOVE_GAME_ALIAS = "remove_game_alias"
    REMOVE_NAME = "remove_name"
    SET_DISPLAY_OVERRIDE = "set_display_override"
    SET_GAME_ALIAS = "set_game_alias"
    SET_GAME_UUID = "set_game_uuid"
    SET_NAMES = "set_names"
    SET_PLATFORM_ID = "set_platform_id"
    UPSERT_MANUAL_USER = "upsert_manual_user"


@dataclass(frozen=True, slots=True)
class AuthorityClient:
    base_url: str
    token: str
    timeout: float

    def _url(self, path: str) -> str:
        return f"{self.base_url.rstrip('/')}/{path.lstrip('/')}"

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def get_json(self, path: str, *, timeout: float | None = None) -> dict[str, object]:
        with _http_sessions.session().get(
            self._url(path), headers=self._headers, timeout=self.timeout if timeout is None else timeout
        ) as response:
            response.raise_for_status()
            return _json_object(cast(object, response.json()), label="Authority response")

    def post_json(self, path: str, payload: Mapping[str, object]) -> dict[str, object]:
        with _http_sessions.session().post(
            self._url(path),
            json=cast(Mapping[str, JsonValue], dict(payload)),
            headers=self._headers,
            timeout=self.timeout,
        ) as response:
            response.raise_for_status()
            return _json_object(cast(object, response.json()), label="Authority response")


def read_json_object(path: Path) -> dict[str, object]:
    return _json_object(cast(object, json.loads(path.read_text("utf-8"))), label=str(path))


def _atomic_write_text(path: Path, text: str, *, encoding: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding=encoding,
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temp_path = Path(handle.name)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        temp_path.replace(path)
    except Exception:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise


def write_json_object(path: Path, payload: Mapping[str, object]) -> None:
    _atomic_write_text(path, json.dumps(payload, sort_keys=True, indent=4), encoding="utf-8")


def response_data(payload: Mapping[str, object]) -> dict[str, object]:
    data = payload.get("data", dict(payload))
    return _json_object(data, label="Authority payload data")


def append_pending(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(payload, sort_keys=True))
        file.write("\n")


def read_pending(path: Path) -> list[dict[str, object]]:
    if not path.exists():
        return []

    pending: list[dict[str, object]] = []
    for line_number, line in enumerate(path.read_text("utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            payload = cast(object, json.loads(line))
            pending.append(_json_object(payload, label=f"pending authority payload in {path}:{line_number}"))
        except (json.JSONDecodeError, TypeError) as exc:
            raise ValueError(f"Invalid pending authority payload in {path}:{line_number}") from exc

    return pending


@contextmanager
def exclusive_file_lock(path: Path) -> Generator[None]:
    """Lock a stable sidecar file across processes, including atomic data-file replacements."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock_file:
        if os.name == "posix":
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        elif os.name == "nt":
            import msvcrt

            if path.stat().st_size == 0:
                lock_file.write(b"\0")
                lock_file.flush()
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            raise NotImplementedError(f"File locking is not supported on {os.name}.")


@contextmanager
def pending_file_lock(path: Path, *, operation: Literal["queue", "flush"]) -> Generator[None]:
    """Coordinate queue operations across the local processes sharing an authority cache."""
    if os.name != "posix":
        raise NotImplementedError("Authority queue locking requires POSIX file locks")
    with exclusive_file_lock(path.with_name(f".{path.name}.{operation}.lock")):
        yield


def write_pending(path: Path, pending: Sequence[Mapping[str, object]]) -> None:
    """Replace the queued events atomically, or remove an empty queue."""
    if pending:
        text = "".join(json.dumps(event, sort_keys=True) + "\n" for event in pending)
        _atomic_write_text(path, text, encoding="utf-8")
    else:
        path.unlink(missing_ok=True)
