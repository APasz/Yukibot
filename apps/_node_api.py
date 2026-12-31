from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, Self, TypeAlias, cast

from _json_data import is_integer

if TYPE_CHECKING:
    from _security import Power_Level

JsonScalar: TypeAlias = None | bool | int | float | str
JsonValue: TypeAlias = JsonScalar | Sequence["JsonValue"] | Mapping[str, "JsonValue"]


@dataclass(frozen=True, slots=True)
class NodeModUploadSource:
    source_path: Path
    upload_name: str


def matches_etag(validator: str | None, etag: str) -> bool:
    """Apply weak comparison to the simple tags used by authenticated image and map requests."""
    if validator is None:
        return False
    expected = etag.removeprefix("W/")
    return any(item.strip().removeprefix("W/") in ("*", expected) for item in validator.split(","))


def node_sequence(value: object, *, error: str = "Value must be a list or tuple.") -> list[object] | tuple[object, ...]:
    if not isinstance(value, list | tuple):
        raise ValueError(error)
    return cast(list[object] | tuple[object, ...], value)


class MappingContract(Protocol):
    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> Self: ...

    def to_mapping(self) -> Mapping[str, object]: ...


def mapping_object(value: object, *, error: str = "Value must be an object.") -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(error)
    return cast(Mapping[str, object], value)


def optional_record[T: MappingContract](model: type[T], value: object, *, error: str) -> T | None:
    if value is None:
        return None
    return model.from_mapping(mapping_object(value, error=error))


def parse_record_sequence[T: MappingContract](
    model: type[T], value: object, *, error: str, item_error: str | None = None,
) -> tuple[T, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray, memoryview)):
        raise ValueError(error)
    entry_error = item_error or error
    return tuple(model.from_mapping(mapping_object(item, error=entry_error)) for item in value)


def required_string(payload: Mapping[str, object], key: str) -> str:
    value: object | None = payload.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{key} is invalid.")
    return value


def required_text(payload: Mapping[str, object], key: str) -> str:
    value = optional_text(payload, key)
    if value is None:
        raise ValueError(f"{key} is invalid.")
    return value


def optional_text(payload: Mapping[str, object], key: str) -> str | None:
    """An empty string is an explicit value, unlike an omitted or null field."""
    value = payload.get(key)
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{key} is invalid.")
    return value


def optional_string(payload: Mapping[str, object], key: str) -> str | None:
    value: object | None = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ValueError(f"{key} is invalid.")
    return value


def string_tuple(payload: Mapping[str, object], key: str) -> tuple[str, ...]:
    value: object = payload.get(key, ())
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise ValueError(f"{key} is invalid.")
    items: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{key} is invalid.")
        items.append(item)
    return tuple[str, ...](items)


def power_level(payload: Mapping[str, object], key: str, *, default: Power_Level) -> Power_Level:
    from _security import Access_Control

    parsed = Access_Control.parse_level(payload.get(key, default))
    if parsed is None:
        raise ValueError(f"{key} is invalid.")
    return parsed


def required_bool(payload: Mapping[str, object], key: str) -> bool:
    value: object | None = payload.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"{key} is invalid.")
    return value


def required_int(payload: Mapping[str, object], key: str) -> int:
    value: object | None = payload.get(key)
    if not is_integer(value):
        raise ValueError(f"{key} is invalid.")
    return value


def optional_int(payload: Mapping[str, object], key: str) -> int | None:
    value: object | None = payload.get(key)
    if value is None:
        return None
    if not is_integer(value):
        raise ValueError(f"{key} is invalid.")
    return value
