"""Instance metadata persistence shared by orchestration and game settings."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Literal, cast, overload

import config
from _errors import require_type
from _file import atomic_write_files
from _json_data import is_dict, is_mapping
from apps._setting_metadata import SettingsConflictError

type JsonObject = dict[str, object]
type JsonMapping = Mapping[str, object]

# Each app has its own publication lock, but siblings share the same instances.json.
_INSTANCE_UPDATE_LOCK = Lock()


def as_json_mapping(value: object) -> JsonMapping | None:
    if not is_mapping(value) or not all(isinstance(key, str) for key in value):
        return None
    return cast(JsonMapping, value)


def as_json_object(value: object) -> JsonObject | None:
    if not is_dict(value) or as_json_mapping(value) is None:
        return None
    return cast(JsonObject, value)


def require_instance_payload(
    value: object, *, instances_path: Path, instance_key: str
) -> JsonMapping:
    payload = as_json_mapping(value)
    if payload is None:
        raise ValueError(f"{instances_path} is missing instance {instance_key!r}")
    return payload


def read_json_object(path: Path) -> JsonObject:
    try:
        raw = path.read_text(config.STR_ENCODE)
    except FileNotFoundError:
        return {}
    if not raw.strip():
        return {}
    payload = as_json_object(cast(object, json.loads(raw)))
    if payload is None:
        raise ValueError(f"{path} must contain a JSON object")
    return payload


def encode_json_object(payload: JsonMapping) -> bytes:
    if as_json_mapping(payload) is None:
        raise ValueError("Instance metadata must be a JSON object with string keys.")
    serialisable = payload if isinstance(payload, dict) else dict(payload)
    return (json.dumps(serialisable, indent=4, allow_nan=False) + "\n").encode(
        config.STR_ENCODE
    )


def write_json_object(path: Path, payload: JsonMapping) -> None:
    contents = encode_json_object(payload)
    path.parent.mkdir(exist_ok=True, parents=True)
    atomic_write_files({path: contents})


def set_instance_enabled(
    *,
    instances_path: Path,
    instance_key: str,
    enabled: bool,
    raw: JsonObject | None = None,
) -> None:
    require_type(enabled, bool, "Instance enabled state must be a boolean.")
    payload = read_json_object(instances_path)
    instance = require_instance_payload(
        payload.get(instance_key),
        instances_path=instances_path,
        instance_key=instance_key,
    )
    next_instance = {**instance, "enabled": enabled}
    payload[instance_key] = next_instance
    if instance.get("enabled") is not enabled:
        write_json_object(instances_path, payload)
    if raw is not None:
        raw[instance_key] = next_instance


@dataclass(frozen=True, slots=True)
class AppInstanceStore:
    """Update one instance while preserving other entries and unknown fields."""

    path: Path

    def read(self) -> JsonObject:
        return read_json_object(self.path)

    def instance(
        self, instance_key: str, *, payload: JsonMapping | None = None
    ) -> JsonMapping:
        raw = self.read() if payload is None else payload
        return require_instance_payload(
            raw.get(instance_key), instances_path=self.path, instance_key=instance_key
        )

    def write(self, payload: JsonMapping) -> None:
        write_json_object(self.path, payload)

    def prepare_update(
        self, instance_key: str, updates: JsonMapping, *, expected: JsonMapping | None = None,
    ) -> bytes:
        """Encode changes for an atomic batch with related game settings files."""

        raw = self.read()
        current = self.instance(instance_key, payload=raw)
        # Absent keys inherit their values from the app's configuration.
        if expected is not None and any(
            key in current and current[key] != expected[key] and current[key] != value
            for key, value in updates.items()
        ):
            raise SettingsConflictError("Instance settings changed on disk. Reload the instance configuration before saving.")
        raw[instance_key] = {**current, **updates}
        return encode_json_object(raw)

    def update(
        self, instance_key: str, updates: JsonMapping, *, remove: tuple[str, ...] = ()
    ) -> bool:
        with _INSTANCE_UPDATE_LOCK:
            raw = self.read()
            current = self.instance(instance_key, payload=raw)
            next_payload = dict(current)
            for key in remove:
                next_payload.pop(key, None)
            next_payload.update(updates)
            if next_payload == current:
                return False
            raw[instance_key] = next_payload
            self.write(raw)
            return True

    def replace(self, instance_key: str, payload: JsonMapping) -> None:
        raw = self.read()
        self.instance(instance_key, payload=raw)
        raw[instance_key] = dict(payload)
        self.write(raw)

    def require_available_key(
        self, instance_key: str, *, payload: JsonMapping | None = None
    ) -> None:
        raw = self.read() if payload is None else payload
        key = instance_key.casefold()
        if any(existing.casefold() == key for existing in raw):
            raise ValueError(
                f"Instance key `{instance_key}` already exists for scope `{self.path.parent.name}`."
            )

    def add(self, instance_key: str, payload: JsonMapping) -> None:
        raw = self.read()
        self.require_available_key(instance_key, payload=raw)
        raw[instance_key] = dict(payload)
        self.write(raw)

    @overload
    def remove(
        self, instance_key: str, *, missing_ok: Literal[False] = False
    ) -> JsonMapping: ...

    @overload
    def remove(
        self, instance_key: str, *, missing_ok: Literal[True]
    ) -> JsonMapping | None: ...

    def remove(
        self, instance_key: str, *, missing_ok: bool = False
    ) -> JsonMapping | None:
        raw = self.read()
        if missing_ok and instance_key not in raw:
            return None
        removed = self.instance(instance_key, payload=raw)
        del raw[instance_key]
        self.write(raw)
        return removed
