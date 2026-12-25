"""Shared name pool definitions and contracts for the node and Portal."""

import re
from typing import Annotated, Final

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, FailFast, Field, StrictBool, StrictStr

from apps._node_api import node_sequence

NAMES_ROUTE: Final = "/names"
NAMES_DOWNLOAD_SUFFIX: Final = "/download"
NAMES_DOWNLOAD_ROUTE: Final = NAMES_ROUTE + NAMES_DOWNLOAD_SUFFIX
_INVALID_TEXT_CHARACTER = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\u2028\u2029]")

type NameRevision = Annotated[str, Field(strict=True, pattern=r"^[0-9a-f]{64}$")]
type NameGroupId = Annotated[str, Field(strict=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9_:-]*$")]


def name_list_archive_filename(app_name: str) -> str:
    return f"{app_name}-names.zip"


def validate_name(name: str) -> str:
    if not name or name != name.strip():
        raise ValueError("Names must be non-empty and trimmed.")
    if _INVALID_TEXT_CHARACTER.search(name):
        raise ValueError("Names must not contain control characters, line breaks, or unpaired surrogates.")
    return name


type NameText = Annotated[StrictStr, AfterValidator(validate_name)]
type NameList = Annotated[tuple[NameText, ...], FailFast(), BeforeValidator(node_sequence)]


class _NameModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class NameGroupSpec(_NameModel):
    """Provider rules shared by native file handling and editor clients."""

    group_id: NameGroupId
    label: NameText
    supports_commas: StrictBool
    allow_empty: StrictBool
    restart_required: StrictBool
    comment_prefix: NameText | None = None
    forbidden_characters: StrictStr = ""

    def count_error(self, names: tuple[str, ...]) -> str | None:
        return None if names or self.allow_empty else "This mod requires at least one name in this group."

    def normalize(self, names: tuple[str, ...]) -> tuple[str, ...]:
        """Validate native constraints and copy the list only if a name changes."""
        if error := self.count_error(names):
            raise ValueError(error)
        normalized: list[str] | None = None
        for index, name in enumerate(names):
            validate_name(name)
            if not self.supports_commas and "," in name:
                if normalized is None:
                    normalized = list(names)
                # Splitting keeps long runs of whitespace linear even when no comma follows them.
                name = validate_name(" ".join(part.strip() for part in name.split(",")).strip())
                normalized[index] = name
            if self.comment_prefix and name.startswith(self.comment_prefix):
                raise ValueError(f"Names starting with {self.comment_prefix} are treated as comments.")
            if self.forbidden_characters and any(char in name for char in self.forbidden_characters):
                raise ValueError("This name contains a character forbidden by the XML file.")
        return names if normalized is None else tuple(normalized)


class NameGroup(NameGroupSpec):
    """One loaded pool. Repeated names and their order are significant."""

    source_path: NameText
    names: NameList
    revision: NameRevision
    warning: NameText | None = None


class NameGroupError(_NameModel):
    group_id: NameGroupId
    label: NameText
    source_path: NameText
    load_error: StrictStr = Field(min_length=1)


type NameGroupEntry = NameGroup | NameGroupError


def unique_name_groups(groups: tuple[NameGroupEntry, ...]) -> tuple[NameGroupEntry, ...]:
    if len({group.group_id for group in groups}) != len(groups):
        raise ValueError("Name group ids must be unique.")
    return groups


type NameGroups = Annotated[
    tuple[NameGroupEntry, ...], FailFast(), BeforeValidator(node_sequence), AfterValidator(unique_name_groups),
]


class NodeNameGroups(_NameModel):
    groups: NameGroups | None


class NodeNameGroupUpdate(_NameModel):
    names: NameList
    expected_revision: NameRevision
