"""Round-trip the current world's ComputerCraft settings without rebuilding unmanaged TOML."""

import tomllib
from collections.abc import Mapping, MutableMapping
from functools import cached_property
from hashlib import blake2b
from pathlib import Path
from typing import Annotated, Literal, cast

import tomlkit
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator
from tomlkit.exceptions import TOMLKitError
from tomlkit.items import AoT, Array, InlineTable, String, Table
from tomlkit.toml_document import TOMLDocument

from _security import Power_Level
from apps._setting_metadata import SettingValidationError
from apps._structured_settings import SettingChange, StructuredField, project_setting_schema

type Scalar = bool | int | str
type _Table = MutableMapping[str, object]
type _RuleTable = Table | InlineTable

ACCESS = Power_Level.sudo
RULES_KEY = "computercraft.http.rules"
_EMPTY_MARKER = "# Yukibot: empty HTTP rule list"
_DENY_ALL = {"host": "*", "action": "deny"}


class _Rule(BaseModel):
    """The source index moves with the row and is never a user-editable setting."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    host: str = Field(min_length=1, pattern=r"^\S+$")
    action: Literal["deny", "allow"] | None = Field(json_schema_extra={"x-null-label": "Inherit"})
    port: int | None = Field(
        default=None, ge=1, le=65535, json_schema_extra={"x-null-label": "Any", "x-keep-on-omit": True},
    )
    source_index: int | None = Field(default=None, ge=0, json_schema_extra={"x-preserve": True})

    @field_validator("action", mode="before")
    @classmethod
    def normalise_action(cls, action: object) -> object:
        return action.lower() if isinstance(action, str) else action


_RULES = TypeAdapter(Annotated[list[_Rule], Field(json_schema_extra={"x-item-label": "Rule"})])
_SHAPE = project_setting_schema(_RULES.json_schema())


def _validate_rules(value: object, *, editing: bool = False) -> list[_Rule]:
    try:
        return _RULES.validate_python(value)
    except ValidationError as error:
        issue = error.errors(include_input=False, include_url=False)[0]
        location = issue["loc"]
        if editing:
            raise SettingValidationError.structured(RULES_KEY, issue["msg"], *location) from None
        name = "HTTP rules"
        if location and isinstance(location[0], int):
            name = f"HTTP rule {location[0] + 1}"
            if len(location) > 1:
                name += f" · {location[1]}"
        raise ValueError(f"{name} · {issue['msg']}") from None


def _marked_action(row: _RuleTable) -> String | None:
    action = row.get("action")
    return action if isinstance(action, String) and action.trivia.comment == _EMPTY_MARKER else None


def _is_placeholder(rows: AoT | Array) -> bool:
    return len(rows) == 1 and rows[0] == _DENY_ALL and _marked_action(rows[0]) is not None


class ComputerCraftConfig:
    """A short-lived TOML document for one read or one atomic save."""

    def __init__(self, path: Path) -> None:
        self.source = path.read_bytes()
        self._terminated = self.source.endswith(b"\n")

    @cached_property
    def revision(self) -> str:
        return blake2b(self.source, digest_size=32).hexdigest()

    @cached_property
    def _document(self) -> TOMLDocument:
        # A final table without a trailing newline may move before another header.
        try:
            return tomlkit.parse(self.source if self._terminated else self.source + b"\n")
        except (TOMLKitError, UnicodeError):
            raise ValueError("Invalid ComputerCraft TOML. Check the world configuration.") from None

    def _table(self, path: str) -> _Table:
        current: object = self._document
        for part in path.split("."):
            if not isinstance(current, MutableMapping) or part not in current:
                raise ValueError(f"ComputerCraft TOML table {path!r} is missing.")
            current = current[part]
        if not isinstance(current, MutableMapping):
            raise ValueError(f"ComputerCraft TOML table {path!r} is invalid.")
        return cast(_Table, current)

    def _scalar_target(self, key: str) -> tuple[_Table, str]:
        path, _, name = key.removeprefix("computercraft.").rpartition(".")
        table = self._table(path)
        if name not in table:
            raise ValueError(f"ComputerCraft TOML setting {key!r} is missing.")
        return table, name

    def scalar_input(self, key: str) -> str:
        table, name = self._scalar_target(key)
        value = table[name]
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (int, str)):
            return str(value)
        raise ValueError(f"ComputerCraft TOML setting {key!r} must be a string, integer or boolean.")

    def _rows(self) -> AoT | Array:
        rows = self._table("http").get("rules")
        if not isinstance(rows, (AoT, Array)) or not all(isinstance(row, (Table, InlineTable)) for row in rows):
            raise ValueError("ComputerCraft http.rules must be an array of tables.")
        return rows

    def rules_field(self, group: str, previous: StructuredField | None = None) -> StructuredField:
        if previous is not None and previous.source_revision == self.revision:
            return previous
        unavailable = None
        try:
            rows = self._rows()
            rules = [] if _is_placeholder(rows) else _validate_rules([
                {"host": row.get("host"), "action": row.get("action"), "port": row.get("port"), "source_index": i}
                for i, row in enumerate(rows)
            ])
        except ValueError as error:
            rules = []
            unavailable = str(error)
        return StructuredField(
            key=RULES_KEY, label="HTTP rules", group_label=group, permission_level=ACCESS.name,
            description=(
                "Earlier matches take priority. Use a host, wildcard or CIDR range. "
                "Inherit leaves the action to later matches. Other options move with each rule."
            ),
            empty_warning="No rules · All destinations denied. Saving an empty list writes a marked * deny rule.",
            shape=_SHAPE, value=[rule.model_dump() for rule in rules],
            source_revision=self.revision, unavailable=unavailable,
        )

    def _set_rules(self, change: SettingChange) -> None:
        if change.op != "set":
            raise ValueError("Set HTTP rules to an ordered list.")
        rules = _validate_rules(change.value, editing=True)
        rows = self._rows()
        if not rules:
            http = self._table("http")
            http["rules"] = [_DENY_ALL]
            self._rows()[0]["action"].comment(_EMPTY_MARKER)
            return

        originals: dict[int, _RuleTable] = {} if _is_placeholder(rows) else dict(enumerate(rows))
        updated: list[_RuleTable] = []
        for position, rule in enumerate(rules, 1):
            if rule.source_index is None:
                row = tomlkit.table() if isinstance(rows, AoT) else tomlkit.inline_table()
            else:
                row = originals.pop(rule.source_index, None)
                if row is None:
                    raise SettingValidationError.structured(
                        RULES_KEY, f"HTTP rule {position} has a duplicate or unknown source.", position - 1, "source_index",
                    )
            for key, value in rule.model_dump(exclude={"source_index"}, exclude_unset=True).items():
                current = row.get(key)
                if key == "action":
                    current = _Rule.normalise_action(current)
                if value is None:
                    if key in row:
                        del row[key]
                elif current != value:
                    row[key] = value
            # A formerly generated placeholder may have acquired a port or siblings on disk.
            if (action := _marked_action(row)) is not None:
                action.trivia.comment = action.trivia.comment_ws = ""
            updated.append(row)

        if isinstance(rows, AoT):
            rows[:] = updated
        else:
            # TOMLKit preserves inline array formatting with individual assignments.
            del rows[len(updated):]
            for index, entry in enumerate(updated):
                if index < len(rows):
                    rows[index] = entry
                else:
                    rows.append(entry)

    def render(self, values: Mapping[str, Scalar], rules: SettingChange | None) -> bytes:
        for key, value in values.items():
            table, name = self._scalar_target(key)
            table[name] = value
        if rules is not None:
            self._set_rules(rules)
        text = self._document.as_string()
        if not self._terminated:
            text = text.removesuffix("\n")
        if tomllib.loads(text) != self._document.unwrap():
            raise ValueError("ComputerCraft settings failed TOML round-trip validation.")
        return text.encode("utf-8")
