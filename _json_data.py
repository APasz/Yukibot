"""Decode JSON and narrow unvalidated containers without copying them."""

import json
from collections.abc import Mapping, Sequence
from typing import Final, TypeGuard, cast

from pydantic import JsonValue

MAX_SAFE_INTEGER: Final = (1 << 53) - 1


def decode_json(data: str | bytes | bytearray) -> JsonValue:
    """Decode without custom hooks, so object keys are always strings."""
    return cast(JsonValue, json.loads(data))


def is_integer(value: object) -> TypeGuard[int]:
    """Exclude booleans from numeric IDs and counts."""
    return isinstance(value, int) and not isinstance(value, bool)


def parse_unsigned_int(value: object) -> int | None:
    """Accept nonnegative integers and decimal strings, excluding flags and signs."""
    if is_integer(value):
        return value if value >= 0 else None
    if isinstance(value, str) and value.isdecimal():
        try:
            return int(value)
        except ValueError:
            # The decimal string exceeds Python's integer conversion limit.
            return None
    return None


def is_mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(value, Mapping)


def is_dict(value: object) -> TypeGuard[Mapping[object, object]]:
    """Expose a read-only view without assuming keys in Python inputs are strings."""
    return isinstance(value, dict)


def is_list(value: object) -> TypeGuard[Sequence[object]]:
    return isinstance(value, list)
