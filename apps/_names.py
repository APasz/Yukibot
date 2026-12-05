"""Name pools shared by mod adapters, the node API, and the dashboard."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, cast

from pydantic import Field

from apps._node_api import optional_string, required_bool, required_string, required_text, string_tuple

_INVALID_TEXT_CHARACTER = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\u2028\u2029]")

type NameRevision = Annotated[str, Field(strict=True, pattern=r"^[0-9a-f]{64}$")]


def name_list_archive_filename(app_name: str) -> str:
    return f"{app_name}-names.zip"


def validate_name(name: str) -> str:
    if not name or name != name.strip():
        raise ValueError("Names must be non-empty and trimmed.")
    if _INVALID_TEXT_CHARACTER.search(name):
        raise ValueError("Names must not contain control characters, line breaks, or unpaired surrogates.")
    return name


@dataclass(frozen=True, slots=True)
class NameGroup:
    group_id: str
    label: str
    names: tuple[str, ...] = ()
    source_path: str = ""
    revision: str = ""
    supports_commas: bool = True
    allow_empty: bool = True
    restart_required: bool = False
    load_error: str | None = None

    def __post_init__(self) -> None:
        for value in (self.group_id, self.label):
            validate_name(value)
        for name in self.names:
            validate_name(name)

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> NameGroup:
        return cls(
            group_id=required_string(payload, "group_id"),
            label=required_string(payload, "label"),
            names=string_tuple(payload, "names"),
            source_path=required_text(payload, "source_path"),
            revision=required_text(payload, "revision"),
            supports_commas=required_bool(payload, "supports_commas"),
            allow_empty=required_bool(payload, "allow_empty"),
            restart_required=required_bool(payload, "restart_required"),
            load_error=optional_string(payload, "load_error"),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "group_id": self.group_id,
            "label": self.label,
            "names": list(self.names),
            "source_path": self.source_path,
            "revision": self.revision,
            "supports_commas": self.supports_commas,
            "allow_empty": self.allow_empty,
            "restart_required": self.restart_required,
            "load_error": self.load_error,
        }


def name_groups_from_mapping(payload: Mapping[str, object]) -> tuple[NameGroup, ...] | None:
    if "groups" not in payload:
        raise ValueError("Name group response is missing groups.")
    raw_groups = payload.get("groups")
    if raw_groups is None:
        return None
    if isinstance(raw_groups, str) or not isinstance(raw_groups, Sequence):
        raise ValueError("Name groups must be a list.")
    groups: list[NameGroup] = []
    for item in cast(Sequence[object], raw_groups):
        if not isinstance(item, Mapping):
            raise ValueError("Name groups must contain objects.")
        groups.append(NameGroup.from_mapping(cast(Mapping[str, object], item)))
    if len({group.group_id for group in groups}) != len(groups):
        raise ValueError("Name group ids must be unique.")
    return tuple(groups)
