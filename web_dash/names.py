"""Fixed name groups and the shared draft used by both Names editor views."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

_NAME_SEPARATOR = re.compile(r"[,\r\n\u2028\u2029]+")
_INVALID_TEXT_CHARACTER = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\u2028\u2029]")
NAMES_EDITOR_APP_SCOPES: frozenset[str] = frozenset({"minecraft", "sevendays"})


def _validate_name(name: str) -> str:
    if not name or name != name.strip() or _NAME_SEPARATOR.search(name):
        raise ValueError("Names must be non-empty, trimmed, and contain no commas or line breaks.")
    if _INVALID_TEXT_CHARACTER.search(name):
        raise ValueError("Names must not contain control characters or unpaired surrogates.")
    return name


def parse_names(text: str) -> tuple[str, ...]:
    """Split comma/newline input, keeping order and intentional duplicates."""
    return tuple(_validate_name(name) for part in _NAME_SEPARATOR.split(text) if (name := part.strip()))


@dataclass(frozen=True, slots=True)
class NameGroup:
    group_id: str
    label: str
    names: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if any(
            not value or value != value.strip() or _INVALID_TEXT_CHARACTER.search(value)
            for value in (self.group_id, self.label)
        ):
            raise ValueError("Name groups require a non-empty, trimmed id and label without control characters.")
        for name in self.names:
            _validate_name(name)


@dataclass(slots=True)
class NameGroupEditorState:
    """Parse at edit time so selection and UI refreshes reuse validated names."""

    group: NameGroup
    _raw_text: str = field(init=False)
    _names: tuple[str, ...] = field(init=False)
    _validation_error: str | None = field(default=None, init=False)
    selected_indices: set[int] = field(default_factory=set, init=False)

    def __post_init__(self) -> None:
        self.revert()

    @property
    def raw_text(self) -> str:
        return self._raw_text

    @property
    def validation_error(self) -> str | None:
        return self._validation_error

    @property
    def names(self) -> tuple[str, ...]:
        if self.validation_error is not None:
            raise ValueError(self.validation_error)
        return self._names

    @property
    def dirty(self) -> bool:
        return self.validation_error is not None or self._names != self.group.names

    def set_raw_text(self, text: str) -> None:
        if text != self.raw_text:
            self._raw_text = text
            try:
                self._names = parse_names(text)
                self._validation_error = None
            except ValueError as xcp:
                self._names = ()
                self._validation_error = str(xcp)
            self.selected_indices.clear()

    def _replace_names(self, names: tuple[str, ...]) -> None:
        self._raw_text = "\n".join(names)
        self._names = names
        self._validation_error = None
        self.selected_indices.clear()

    def add_name(self, text: str) -> None:
        name = _validate_name(text.strip())
        self._replace_names((*self.names, name))

    def select(self, indices: set[int]) -> None:
        if not indices:
            self.selected_indices.clear()
            return
        name_count = len(self.names)
        if any(type(index) is not int or index < 0 or index >= name_count for index in indices):
            raise ValueError("Selected name is no longer in this group.")
        self.selected_indices = indices.copy()

    def delete_selected(self) -> None:
        self.select(self.selected_indices)
        self._replace_names(tuple(name for index, name in enumerate(self.names) if index not in self.selected_indices))

    def save(self) -> None:
        """Accept this group's draft for the current page session."""
        self.group = replace(self.group, names=self.names)
        self._replace_names(self.group.names)

    def revert(self) -> None:
        self._replace_names(self.group.names)
