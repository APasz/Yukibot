"""Versioned structured settings, independent of installed game adapters."""

from __future__ import annotations

from collections.abc import Hashable, Iterator, Mapping, Sequence
from functools import cached_property
from math import ceil, floor
from operator import is_none, not_
from typing import Annotated, Literal, Self, TypedDict, cast

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictBool, StrictStr, ValidationError, model_validator
from pydantic_core import SchemaError, SchemaValidator, core_schema

from apps._setting_metadata import (
    NumericBounds, ReferenceResolver, SettingHints, SettingPath, SettingSourceLabel, SettingsConflictError,
    SettingValidationError, numeric_bounds, validate_input_unit,
)


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


# Integer identifiers beyond JavaScript's exact range must travel as decimal strings.
_SAFE_INTEGER = (1 << 53) - 1


def _require_float(value: object) -> float:
    """Prevent the float branch from accepting and rounding an out-of-range integer."""
    if not isinstance(value, float):
        raise ValueError("Expected a floating-point number.")
    return value


def _require_version(value: object) -> int:
    if type(value) is not int:
        raise ValueError("Structured settings require an integer version.")
    return value


StructuredVersion = Annotated[Literal[1], BeforeValidator(_require_version)]


type MinMax[T: (int, float)] = Annotated[tuple[T, T], Field(json_schema_extra={"x-range": True})]


type SettingScalar = (
    StrictStr | StrictBool | Annotated[int, Field(strict=True, ge=-_SAFE_INTEGER, le=_SAFE_INTEGER)]
    | Annotated[float, BeforeValidator(_require_float)] | None
)
type SettingValue = SettingScalar | list[SettingValue] | dict[str, SettingValue]


def _unique_key(value: SettingValue) -> Hashable:
    """Compare JSON numbers by value and objects independently of member order."""
    if isinstance(value, list):
        return tuple(_unique_key(item) for item in value)
    if isinstance(value, dict):
        return frozenset((name, _unique_key(item)) for name, item in value.items())
    if isinstance(value, bool):
        return bool, value
    return value


class SetValue(_Contract):
    op: Literal["set"]
    value: SettingValue


class RemoveValue(_Contract):
    op: Literal["remove"]


type SettingChange = Annotated[SetValue | RemoveValue, Field(discriminator="op")]


class StructuredEdits(_Contract):
    version: StructuredVersion
    changes: dict[str, SettingChange] = Field(min_length=1)


class TuplePosition(_Contract):
    """Position is the identity. Labels may repeat or be omitted."""

    label: str | None = Field(default=None, min_length=1)
    shape: SettingShape


class SiblingCondition(_Contract):
    """An omitted selector never matches, even when null is an allowed value."""

    source: str = Field(min_length=1)
    values: tuple[SettingScalar, ...] = Field(min_length=1)

    @cached_property
    def accepted(self) -> frozenset[Hashable]:
        return frozenset(map(_unique_key, self.values))

    def matches(self, members: dict[str, SettingValue]) -> bool:
        if self.source not in members:
            return False
        value = members[self.source]
        return not isinstance(value, list | dict) and _unique_key(value) in self.accepted


class SettingShape(SettingHints):
    """Supported JSON Schema subset. Unsupported branches remain readable but cannot be edited."""

    kind: Literal["bool", "int", "float", "str", "object", "list", "tuple", "map", "variant", "unknown"]
    optional: bool = False
    keep_on_omit: bool = Field(default_factory=bool, exclude_if=not_)
    nullable: bool = False
    null_label: str | None = None
    fields: dict[str, SettingShape] = Field(default_factory=dict)
    conditions: dict[str, SiblingCondition] = Field(default_factory=dict, exclude_if=not_)
    # Round-trip metadata such as a row's original position is validated but has no editor control.
    preserved_fields: dict[str, SettingShape] = Field(default_factory=dict, exclude_if=not_, repr=False)
    items: SettingShape | None = None
    positions: tuple[TuplePosition, ...] | None = Field(default=None, exclude_if=is_none)
    is_range: StrictBool = Field(default_factory=bool, exclude_if=not_)
    input_unit: str | None = Field(default=None, min_length=1, exclude_if=is_none)
    keys: SettingShape | None = None
    variants: tuple[SettingShape, ...] = ()
    discriminator: str | None = None
    choices: tuple[str, ...] = ()
    pattern: str | None = None
    minimum: str | None = None
    maximum: str | None = None
    exclusive_minimum: bool = Field(default_factory=bool, exclude_if=not_)
    exclusive_maximum: bool = Field(default_factory=bool, exclude_if=not_)
    min_length: int | None = None
    max_length: int | None = None
    unique: bool = False
    ordered: bool = True
    item_label: str | None = None

    @model_validator(mode="after")
    def check_children(self) -> Self:
        self.check_kind(self.kind)
        validate_input_unit(self.input_unit)
        if self.reference is not None and self.choices:
            raise ValueError("A reference cannot also declare a fixed enumeration.")
        if (self.exclusive_minimum and self.minimum is None) or (self.exclusive_maximum and self.maximum is None):
            raise ValueError("Exclusive limits require the corresponding numeric bound.")
        if self.minimum is not None or self.maximum is not None:
            lower, upper = self._bounds
            if lower == upper and (self.exclusive_minimum or self.exclusive_maximum):
                raise ValueError("Exclusive limits leave no valid values.")
        if self.kind == "int" and any(abs(int(raw)) > _SAFE_INTEGER for raw in self.special_values):
            raise ValueError("Structured special values must be safe JavaScript integers.")
        if (self.kind in {"list", "map"}) != (self.items is not None):
            raise ValueError("Only lists and maps require an item schema.")
        if (self.kind == "tuple") != (self.positions is not None):
            raise ValueError("Only tuples require position schemas.")
        if self.positions is not None:
            if not self.ordered or self.min_length is not None or self.max_length is not None:
                raise ValueError("Tuple positions determine their order and length.")
            if any(position.shape.optional for position in self.positions):
                raise ValueError("Tuple positions cannot be optional.")
        if self.random_extra_key is not None:
            raise ValueError("Only scalar settings can refer to a random extra key.")
        if self.max_value_key is not None:
            raise ValueError("Only scalar settings can refer to a maximum key.")
        if self.is_range:
            if not self.positions or len(self.positions) != 2 or self.unique:
                raise ValueError("Ranges require two fixed positions and must allow equal endpoints.")
            lower, upper = self.positions
            if lower.shape.kind != upper.shape.kind or any(
                item.shape.kind not in {"int", "float"} or item.shape.nullable
                or item.shape.special_values or item.shape.choices
                for item in self.positions
            ):
                raise ValueError("Range endpoints require matching numeric types without nulls, choices or special values.")
        if (self.kind == "map") != (self.keys is not None):
            raise ValueError("Only maps require a key schema.")
        if (self.kind == "variant") != bool(self.variants):
            raise ValueError("Only variants require branches.")
        if self.keep_on_omit and not (self.optional and self.nullable):
            raise ValueError("Keeping an omitted value requires an optional, nullable field.")
        if self.null_label is not None and not self.nullable:
            raise ValueError("Only nullable settings have a null label.")
        if self.kind != "object" and (self.fields or self.preserved_fields):
            raise ValueError("Only objects have named fields.")
        if self.preserved_fields and not self.fields.keys().isdisjoint(self.preserved_fields):
            raise ValueError("A field cannot be both editable and preserved.")
        for name, rule in self.conditions.items():
            target = self.fields.get(name)
            source = self.fields.get(rule.source)
            if target is None or target.keep_on_omit:
                raise ValueError(f"Conditional member {name!r} must be editable and removable.")
            if source is None or source.kind not in {"bool", "int", "float", "str"} or rule.source in self.conditions:
                raise ValueError(f"Expected an independent scalar sibling for {name!r}.")
            if len(rule.accepted) != len(rule.values):
                raise ValueError(f"Duplicate condition values for {name!r}.")
            for value in rule.values:
                source._validate_scalar(value)
        return self

    @cached_property
    def _bounds(self) -> NumericBounds:
        return numeric_bounds(self.kind, self.minimum, self.maximum)

    @cached_property
    def variant_branches(self) -> dict[str, SettingShape]:
        """Only unambiguous objects with a required literal string tag can switch layouts."""
        if self.kind != "variant" or not self.discriminator:
            return {}
        branches: dict[str, SettingShape] = {}
        for branch in self.variants:
            tag = branch.fields.get(self.discriminator)
            if (
                tag is None or tag.kind != "str" or tag.optional or tag.nullable or self.discriminator in branch.conditions
                or len(tag.choices) != 1 or not tag.choices[0] or tag.choices[0] in branches
            ):
                return {}
            branches[tag.choices[0]] = branch
        return branches

    def _editable_children(self) -> Iterator[SettingShape]:
        yield from self.fields.values()
        if self.keys is not None:
            yield self.keys
        if self.items is not None:
            yield self.items
        yield from self.variants
        for position in self.positions or ():
            yield position.shape

    @cached_property
    def reference_sources(self) -> frozenset[str]:
        """Preserved metadata is never an entry point for browsing a catalogue."""
        if self.reference is not None:
            return frozenset((self.reference.source,))
        return frozenset(source for child in self._editable_children() for source in child.reference_sources)

    @cached_property
    def supported(self) -> bool:
        if self.kind == "unknown" or self.kind == "variant" and not self.variant_branches:
            return False
        if self.kind == "str" and self.pattern is not None and self._text is None:
            return False
        return all(child.supported for child in self._editable_children()) and all(
            child.supported for child in self.preserved_fields.values()
        )

    @cached_property
    def _requires_layout_check(self) -> bool:
        return (
            self.kind in {"tuple", "variant"} or bool(self.conditions)
            or (self.items is not None and self.items._requires_layout_check)
            or any(child._requires_layout_check for child in self._members.values())
        )

    @cached_property
    def _selectors(self) -> frozenset[str]:
        return frozenset(rule.source for rule in self.conditions.values())

    @cached_property
    def _members(self) -> dict[str, SettingShape]:
        members = self.fields | self.preserved_fields if self.preserved_fields else self.fields
        if not self.conditions:
            return members
        # Diagnose invalid selectors before interpreting their dependent members.
        return {name: members[name] for name in members if name in self._selectors} | members

    @cached_property
    def _text(self) -> SchemaValidator | None:
        try:
            return SchemaValidator(core_schema.str_schema(
                min_length=self.min_length, max_length=self.max_length, pattern=self.pattern,
            ))
        except SchemaError:
            # Python patterns can contain constructs unsupported by the node's regular expression engine.
            return None

    @cached_property
    def _choice_values(self) -> frozenset[str | int | float]:
        if self.kind == "int":
            return frozenset(map(int, self.choices))
        if self.kind == "float":
            return frozenset(map(float, self.choices))
        return frozenset(self.choices)

    def _validate_scalar(self, value: SettingValue) -> None:
        if value is None and self.nullable:
            return
        if self.kind == "str" and isinstance(value, str):
            if self.pattern is not None or self.min_length is not None or self.max_length is not None:
                if self._text is None:
                    raise ValueError("Unsupported text constraints.")
                try:
                    self._text.validate_python(value)
                except ValidationError as error:
                    raise ValueError(error.errors(include_input=False, include_url=False)[0]["msg"]) from None
        elif self.kind == "bool" and isinstance(value, bool):
            value = "true" if value else "false"
        elif self.kind in {"int", "float"} and isinstance(value, int | float) and not isinstance(value, bool):
            if self.kind == "int" and isinstance(value, float):
                raise ValueError("Enter a whole number.")
            self.check_number(
                value, *self._bounds, exclusive_minimum=self.exclusive_minimum, exclusive_maximum=self.exclusive_maximum,
            )
        else:
            raise ValueError(f"Expected a value of type {self.kind}.")
        if self.choices and value not in self._choice_values:
            raise ValueError("Choose one of the listed values.")

    def validate_value(
        self, value: SettingValue, key: str, label: str, *, editing: bool, path: SettingPath = (),
        previous: SettingValue = None, resolve: ReferenceResolver | None = None,
    ) -> None:
        """Check fixed layouts on read. Validate projected constraints before adapter writes."""
        if not editing and not self._requires_layout_check:
            return
        if value is None:
            if self.nullable:
                return
            raise SettingValidationError.structured(key, f"{label} cannot be null.", *path)
        if self.kind == "variant":
            tag = value.get(self.discriminator) if isinstance(value, dict) and self.discriminator else None
            branch = self.variant_branches.get(tag) if isinstance(tag, str) else None
            if branch is None:
                raise SettingValidationError.structured(
                    key, f"{label} requires a known {self.discriminator} variant.", *path, self.discriminator or "",
                )
            if not isinstance(previous, dict) or not self.discriminator or previous.get(self.discriminator) != tag:
                previous = None
            branch._validate_container(value, key, label, editing=editing, path=path, previous=previous, resolve=resolve)
        elif self.kind in {"list", "tuple", "map", "object"}:
            self._validate_container(value, key, label, editing=editing, path=path, previous=previous, resolve=resolve)
        else:
            try:
                self._validate_scalar(value)
                if self.reference is not None and isinstance(value, str) and value != previous:
                    self.reference.check_value(value, resolve)
            except SettingsConflictError:
                raise
            except ValueError as error:
                raise SettingValidationError.structured(key, f"{label} · {error}", *path) from None

    def _validate_container(
        self, value: SettingValue, key: str, label: str, *, editing: bool, path: SettingPath,
        previous: SettingValue, resolve: ReferenceResolver | None,
    ) -> None:
        if not isinstance(value, list | dict) or (self.kind in {"list", "tuple"}) != isinstance(value, list):
            raise SettingValidationError.structured(key, f"{label} requires a value of type {self.kind}.", *path)
        if self.positions is not None and len(value) != len(self.positions):
            raise SettingValidationError.structured(key, f"{label} requires exactly {len(self.positions)} entries.", *path)
        if editing:
            if self.min_length is not None and len(value) < self.min_length:
                raise SettingValidationError.structured(key, f"{label} requires at least {self.min_length} entries.", *path)
            if self.max_length is not None and len(value) > self.max_length:
                raise SettingValidationError.structured(key, f"{label} allows at most {self.max_length} entries.", *path)

        if isinstance(value, list):
            seen: set[Hashable] | None = set() if editing and self.unique else None
            for index, item in enumerate(value):
                location = (*path, index)
                child = self.positions[index].shape if self.positions is not None else self.items
                assert child is not None
                old = previous[index] if isinstance(previous, list) and index < len(previous) else None
                child.validate_value(item, key, label, editing=editing, path=location, previous=old, resolve=resolve)
                if seen is not None:
                    identity = _unique_key(item)
                    if identity in seen:
                        raise SettingValidationError.structured(key, f"{label} requires unique entries.", *location)
                    seen.add(identity)
            if editing and self.is_range:
                lower, upper = value
                assert isinstance(lower, int | float) and isinstance(upper, int | float)
                if lower > upper:
                    raise SettingValidationError.structured(key, f"{label} maximum must be at least its minimum.", *path, 1)
        elif self.kind == "map":
            assert self.keys is not None and self.items is not None
            for name, item in value.items():
                location = (*path, name)
                old_key = name if isinstance(previous, dict) and name in previous else None
                old = previous.get(name) if isinstance(previous, dict) else None
                self.keys.validate_value(name, key, label, editing=editing, path=location, previous=old_key, resolve=resolve)
                self.items.validate_value(item, key, label, editing=editing, path=location, previous=old, resolve=resolve)
        else:
            members = self._members
            for name, child in members.items():
                if (rule := self.conditions.get(name)) and not rule.matches(value):
                    if name in value:
                        raise SettingValidationError.structured(
                            key, f"{label}.{name} is unavailable for the selected {rule.source}.", *path, name,
                        )
                    continue
                if name in value:
                    if not editing and self.conditions and name in self._selectors:
                        # A selector defines the stored layout. Never resolve a catalogue on read.
                        child._validate_scalar(value[name])
                        continue
                    old = previous.get(name) if isinstance(previous, dict) else None
                    child.validate_value(
                        value[name], key, label, editing=editing, path=(*path, name), previous=old,
                        resolve=None if name in self.preserved_fields else resolve,
                    )
                elif not child.optional:
                    raise SettingValidationError.structured(key, f"{label}.{name} is required.", *path, name)
            for name in value:
                if name not in members:
                    raise SettingValidationError.structured(key, f"{label} has an unknown field.", *path, name)


type _SchemaPart = _SchemaNode | bool


class _Discriminator(TypedDict):
    propertyName: str


# Pydantic exposes JSON Schema as dict[str, Any]. Only describe keywords read by this projector.
_SchemaNode = TypedDict("_SchemaNode", {
    "$defs": Mapping[str, _SchemaPart],
    "$ref": str,
    "type": str,
    "title": str,
    "anyOf": Sequence[_SchemaPart],
    "oneOf": Sequence[_SchemaPart],
    "discriminator": _Discriminator,
    "properties": Mapping[str, _SchemaPart],
    "required": Sequence[str],
    "minProperties": int,
    "maxProperties": int,
    "additionalProperties": _SchemaPart,
    "propertyNames": "_SchemaNode",
    "patternProperties": Mapping[str, _SchemaPart],
    "pattern": str,
    "minLength": int,
    "maxLength": int,
    "items": _SchemaPart,
    "prefixItems": Sequence[_SchemaPart],
    "minItems": int,
    "maxItems": int,
    "uniqueItems": bool,
    "enum": Sequence[object],
    "const": object,
    "multipleOf": int | float,
    "minimum": int | float,
    "maximum": int | float,
    "exclusiveMinimum": int | float,
    "exclusiveMaximum": int | float,
    "x-preserve": bool,
    "x-settings": object,
}, total=False)


def _project_bound(node: _SchemaNode, name: Literal["minimum", "maximum"]) -> tuple[str | None, bool]:
    """Use the tighter bound. Convert strict integer limits to the nearest allowed integer."""
    lower = name == "minimum"
    inclusive: int | float | None = node.get(name)
    exclusive: int | float | None = node.get("exclusiveMinimum" if lower else "exclusiveMaximum")
    if exclusive is not None and (inclusive is None or (exclusive >= inclusive if lower else exclusive <= inclusive)):
        if node.get("type") == "integer":
            return str(floor(exclusive) + 1 if lower else ceil(exclusive) - 1), False
        return str(exclusive), True
    if inclusive is None:
        return None, False
    if node.get("type") == "integer":
        return str(ceil(inclusive) if lower else floor(inclusive)), False
    return str(inclusive), False


_SHAPE_EXTENSIONS = {
    "x-conditions": "conditions",
    "x-item-label": "item_label",
    "x-keep-on-omit": "keep_on_omit",
    "x-null-label": "null_label",
    "x-range": "is_range",
    "x-unit": "input_unit",
}


def project_setting_schema(schema: Mapping[str, object]) -> SettingShape:
    """Expand local Pydantic definitions without evaluating arbitrary references or validators."""
    root = cast(_SchemaNode, schema)
    definitions = root.get("$defs", {})

    def project(node: _SchemaPart, seen: frozenset[str], *, optional: bool = False) -> SettingShape:
        shape = project_type(node, seen, optional=optional)
        if isinstance(node, bool):
            return shape
        # Pydantic can put presentation metadata on the reference, its target or a nullable wrapper.
        updates = {attr: node.get(key) for key, attr in _SHAPE_EXTENSIONS.items() if key in node}
        if "x-settings" in node:
            hints = SettingHints.model_validate(node["x-settings"])
            if hints.step is not None and shape.step is not None and hints.increment != shape.increment:
                raise ValueError("Step conflicts with multipleOf.")
            updates.update(hints.model_dump(exclude_unset=True, exclude_none=True))
        if not updates:
            return shape
        attributes = {name: getattr(shape, name) for name in SettingShape.model_fields}
        return SettingShape.model_validate(attributes | updates)

    def project_type(node: _SchemaPart, seen: frozenset[str], *, optional: bool) -> SettingShape:
        def child(spec: _SchemaPart) -> SettingShape:
            return project(spec, seen)

        if isinstance(node, bool):
            return SettingShape(kind="unknown", optional=optional)
        if ref := node.get("$ref"):
            name = ref.removeprefix("#/$defs/")
            if name in seen or name not in definitions or name == ref:
                return SettingShape(kind="unknown", optional=optional)
            return project(definitions[name], seen | {name}, optional=optional)
        if branches := node.get("anyOf") or node.get("oneOf"):
            variants = tuple(child(part) for part in branches if isinstance(part, bool) or part.get("type") != "null")
            nullable = len(variants) != len(branches)
            if len(variants) == 1:
                return variants[0].model_copy(update={
                    "nullable": nullable or variants[0].nullable, "optional": optional,
                })
            if variants:
                discriminator = node.get("discriminator")
                return SettingShape(
                    kind="variant", optional=optional, nullable=nullable, variants=variants,
                    discriminator=discriminator.get("propertyName") if discriminator is not None else None,
                )
        kind = node.get("type")
        match kind:
            case "object" if "properties" in node:
                required = frozenset(node.get("required", ()))
                fields: dict[str, SettingShape] = {}
                preserved: dict[str, SettingShape] = {}
                for name, part in node["properties"].items():
                    target = preserved if isinstance(part, dict) and part.get("x-preserve") else fields
                    target[name] = project(part, seen, optional=name not in required)
                return SettingShape(
                    kind="object", optional=optional, fields=fields, preserved_fields=preserved,
                    min_length=node.get("minProperties"), max_length=node.get("maxProperties"),
                )
            case "object":
                values = node.get("additionalProperties")
                keys: _SchemaNode = {"type": "string"}
                if names := node.get("propertyNames"):
                    keys.update(names)
                patterns = node.get("patternProperties", {})
                if len(patterns) == 1:
                    keys["pattern"], values = next(iter(patterns.items()))
                if isinstance(values, dict) and len(patterns) <= 1:
                    return SettingShape(
                        kind="map", optional=optional, keys=child(keys), items=child(values),
                        min_length=node.get("minProperties"), max_length=node.get("maxProperties"),
                    )
            case "array" if "prefixItems" in node or node.get("maxItems") == 0:
                parts = node.get("prefixItems", ())
                size = len(parts)
                # A prefix alone permits both missing positions and an arbitrary tail.
                max_items = node.get("maxItems")
                if node.get("items") is False:
                    max_items = min(size, node.get("maxItems", size))
                if node.get("minItems", 0) == size == max_items:
                    return SettingShape(
                        kind="tuple", optional=optional, unique=node.get("uniqueItems", False),
                        positions=tuple(TuplePosition(
                            label=part.get("title") if isinstance(part, dict) else None, shape=child(part),
                        ) for part in parts),
                    )
            case "array" if "items" in node:
                return SettingShape(
                    kind="list", optional=optional, items=child(node["items"]),
                    min_length=node.get("minItems"), max_length=node.get("maxItems"),
                    unique=node.get("uniqueItems", False),
                )
            case "string" | "boolean" | "integer" | "number":
                kinds = {"string": "str", "boolean": "bool", "integer": "int", "number": "float"}
                choices = node.get("enum", (node["const"],) if "const" in node else ())
                minimum, exclusive_minimum = _project_bound(node, "minimum")
                maximum, exclusive_maximum = _project_bound(node, "maximum")
                return SettingShape.model_validate({
                    "kind": kinds[kind], "optional": optional,
                    "choices": tuple(str(value).lower() if type(value) is bool else str(value) for value in choices),
                    "pattern": node.get("pattern"),
                    "min_length": node.get("minLength"), "max_length": node.get("maxLength"),
                    "minimum": minimum, "exclusive_minimum": exclusive_minimum,
                    "maximum": maximum, "exclusive_maximum": exclusive_maximum,
                    "step": str(node["multipleOf"]) if "multipleOf" in node else None,
                })
            case _:
                pass
        return SettingShape(kind="unknown", optional=optional)

    return project(root, frozenset())


class StructuredFieldBase(_Contract):
    key: str = Field(min_length=1)
    label: str
    description: str
    group_label: str
    source_label: SettingSourceLabel | None = Field(default=None, exclude_if=is_none)
    permission_level: str
    shape: SettingShape
    can_edit: bool = False
    unavailable: str | None = None
    # When supplied, this must cover all editable values and their external dependencies.
    source_revision: str = Field(default="", exclude=True, repr=False)


class StructuredField(StructuredFieldBase):
    renderer: Literal["generic"] = "generic"
    value: SettingValue
    present: bool = True
    empty_warning: str | None = None
