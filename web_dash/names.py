"""Fixed name groups and the shared draft used by both Names editor views."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field, replace
from io import StringIO

from apps._names import NameGroup, validate_name

NAMES_EDITOR_APP_SCOPES: frozenset[str] = frozenset({"minecraft", "sevendays"})
_LINE_BREAKS = "\r\n\u2028\u2029"
_NAME_DELIMITERS = "," + _LINE_BREAKS
_NAME_DELIMITER = re.compile(f"[{_NAME_DELIMITERS}]")


def _quoted_name(text: str, position: int) -> tuple[str, int]:
    parts: list[str] = []
    position += 1
    while True:
        end = text.find('"', position)
        if end == -1:
            raise ValueError("Invalid quoted names: missing closing quote.")
        parts.append(text[position:end])
        position = end + 1
        if position < len(text) and text[position] == '"':
            parts.append('"')
            position += 1
        else:
            break
    name = "".join(parts)
    if any(line_break in name for line_break in _LINE_BREAKS):
        raise ValueError("Names must not contain quoted line breaks.")
    return name.strip(), position


def parse_names(text: str) -> tuple[str, ...]:
    """Read comma/newline-separated names, allowing whitespace around quoted fields."""
    names: list[str] = []
    position = 0
    while position < len(text):
        while position < len(text) and (text[position].isspace() or text[position] == ","):
            position += 1
        if position == len(text):
            break
        if text[position] == '"':
            name, position = _quoted_name(text, position)
            while position < len(text) and text[position].isspace() and text[position] not in _LINE_BREAKS:
                position += 1
            if position < len(text) and text[position] not in _NAME_DELIMITERS:
                raise ValueError("Invalid quoted names: expected a comma or line break after the closing quote.")
        else:
            delimiter = _NAME_DELIMITER.search(text, position)
            end = len(text) if delimiter is None else delimiter.start()
            name = text[position:end].strip()
            position = end
        if name:
            names.append(validate_name(name))
        position += 1
    return tuple(names)


def format_names(names: tuple[str, ...]) -> str:
    text = StringIO(newline="")
    writer = csv.writer(text, lineterminator="\n")
    writer.writerows((name,) for name in names)
    return text.getvalue().removesuffix("\n")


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

    @property
    def save_error(self) -> str | None:
        """Return the validation error that would prevent persisting this draft."""
        if self.validation_error is not None:
            return self.validation_error
        if not self._names and not self.group.allow_empty:
            return "This mod requires at least one name in this group."
        return None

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
        self._raw_text = format_names(names)
        self._names = names
        self._validation_error = None
        self.selected_indices.clear()

    def add_name(self, text: str) -> None:
        name = validate_name(text.strip())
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

    def save(self, group: NameGroup | None = None) -> None:
        """Accept a saved response, or the draft in a standalone editor preview."""
        if group is not None and group.group_id != self.group.group_id:
            raise ValueError("The saved name group does not match this editor.")
        if (error := self.save_error) is not None:
            raise ValueError(error)
        self.group = replace(self.group, names=self.names) if group is None else group
        self._replace_names(self.group.names)

    def revert(self) -> None:
        self._replace_names(self.group.names)
