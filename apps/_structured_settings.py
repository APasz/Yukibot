"""Versioned structured settings, independent of installed game adapters."""

from __future__ import annotations

from collections.abc import Hashable
from functools import cached_property
from math import ceil, floor
from typing import Annotated, Literal, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictBool, StrictStr, ValidationError, model_validator
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import SchemaError, SchemaValidator, core_schema

from apps._setting_metadata import NumericBounds, SettingHints, SettingPath, SettingValidationError, numeric_bounds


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


type SettingValue = (
    StrictStr | StrictBool | Annotated[int, Field(strict=True, ge=-_SAFE_INTEGER, le=_SAFE_INTEGER)]
    | Annotated[float, BeforeValidator(_require_float)] | None
    | list[SettingValue] | dict[str, SettingValue]
)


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


class SettingShape(SettingHints):
    """Supported JSON Schema subset. Unsupported branches remain readable but cannot be edited."""

    kind: Literal["bool", "int", "float", "str", "object", "list", "tuple", "map", "variant", "unknown"]
    optional: bool = False
    keep_on_omit: bool = Field(default_factory=bool, exclude_if=lambda value: not value)
    nullable: bool = False
    null_label: str | None = None
    fields: dict[str, SettingShape] = Field(default_factory=dict)
    # Round-trip metadata such as a row's original position is validated but has no editor control.
    preserved_fields: dict[str, SettingShape] = Field(default_factory=dict, exclude_if=lambda fields: not fields, repr=False)
    items: SettingShape | None = None
    positions: tuple[TuplePosition, ...] | None = Field(default=None, exclude_if=lambda value: value is None)
    is_range: StrictBool = Field(default_factory=bool, exclude_if=lambda value: not value)
    input_unit: str | None = Field(default=None, min_length=1, exclude_if=lambda unit: unit is None)
    keys: SettingShape | None = None
    variants: tuple[SettingShape, ...] = ()
    discriminator: str | None = None
    choices: tuple[str, ...] = ()
    pattern: str | None = None
    minimum: str | None = None
    maximum: str | None = None
    exclusive_minimum: bool = Field(default_factory=bool, exclude_if=lambda value: not value)
    exclusive_maximum: bool = Field(default_factory=bool, exclude_if=lambda value: not value)
    min_length: int | None = None
    max_length: int | None = None
    unique: bool = False
    ordered: bool = True
    item_label: str | None = None

    @model_validator(mode="after")
    def check_children(self) -> Self:
        self.check_kind(self.kind)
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
                tag is None or tag.kind != "str" or tag.optional or tag.nullable
                or len(tag.choices) != 1 or not tag.choices[0] or tag.choices[0] in branches
            ):
                return {}
            branches[tag.choices[0]] = branch
        return branches

    @cached_property
    def supported(self) -> bool:
        if self.kind == "unknown" or self.kind == "variant" and not self.variant_branches:
            return False
        if self.kind == "str" and self.pattern is not None and self._text is None:
            return False
        children = (*self._members.values(), self.keys, self.items, *self.variants)
        return all(child.supported for child in children if child is not None) and all(
            position.shape.supported for position in self.positions or ()
        )

    @cached_property
    def _requires_layout_check(self) -> bool:
        return (
            self.kind in {"tuple", "variant"}
            or (self.items is not None and self.items._requires_layout_check)
            or any(child._requires_layout_check for child in self._members.values())
        )

    @cached_property
    def _members(self) -> dict[str, SettingShape]:
        return self.fields | self.preserved_fields if self.preserved_fields else self.fields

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
            branch._validate_container(value, key, label, editing=editing, path=path)
        elif self.kind in {"list", "tuple", "map", "object"}:
            self._validate_container(value, key, label, editing=editing, path=path)
        else:
            try:
                self._validate_scalar(value)
            except ValueError as error:
                raise SettingValidationError.structured(key, f"{label} · {error}", *path) from None

    def _validate_container(
        self, value: SettingValue, key: str, label: str, *, editing: bool, path: SettingPath,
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
                child.validate_value(item, key, label, editing=editing, path=location)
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
                self.keys.validate_value(name, key, label, editing=editing, path=location)
                self.items.validate_value(item, key, label, editing=editing, path=location)
        else:
            members = self._members
            for name, child in members.items():
                if name in value:
                    child.validate_value(value[name], key, label, editing=editing, path=(*path, name))
                elif not child.optional:
                    raise SettingValidationError.structured(key, f"{label}.{name} is required.", *path, name)
            for name in value:
                if name not in members:
                    raise SettingValidationError.structured(key, f"{label} has an unknown field.", *path, name)


def _project_bound(node: JsonSchemaValue, name: Literal["minimum", "maximum"]) -> tuple[str | None, bool]:
    """Use the tighter bound. Convert strict integer limits to the nearest allowed integer."""
    lower = name == "minimum"
    inclusive: int | float | None = node.get(name)
    exclusive: int | float | None = node.get("exclusiveMinimum" if lower else "exclusiveMaximum")
    if exclusive is not None and (inclusive is None or (exclusive >= inclusive if lower else exclusive <= inclusive)):
        if node["type"] == "integer":
            return str(floor(exclusive) + 1 if lower else ceil(exclusive) - 1), False
        return str(exclusive), True
    if inclusive is None:
        return None, False
    if node["type"] == "integer":
        return str(ceil(inclusive) if lower else floor(inclusive)), False
    return str(inclusive), False


_SHAPE_EXTENSIONS = {
    "x-item-label": "item_label",
    "x-keep-on-omit": "keep_on_omit",
    "x-null-label": "null_label",
    "x-range": "is_range",
    "x-unit": "input_unit",
}


def project_setting_schema(schema: JsonSchemaValue) -> SettingShape:
    """Expand local Pydantic definitions without evaluating arbitrary references or validators."""
    definitions = schema.get("$defs", {})

    def project(node: JsonSchemaValue | bool, seen: frozenset[str], *, optional: bool = False) -> SettingShape:
        shape = project_type(node, seen, optional=optional)
        if not isinstance(node, dict):
            return shape
        # Pydantic can put presentation metadata on the reference, its target or a nullable wrapper.
        updates = {attr: node[key] for key, attr in _SHAPE_EXTENSIONS.items() if key in node}
        if "x-settings" in node:
            hints = SettingHints.model_validate(node["x-settings"])
            if hints.step is not None and shape.step is not None and hints.increment != shape.increment:
                raise ValueError("Step conflicts with multipleOf.")
            updates.update(hints.model_dump(exclude_unset=True, exclude_none=True))
        if not updates:
            return shape
        attributes = {name: getattr(shape, name) for name in SettingShape.model_fields}
        return SettingShape.model_validate(attributes | updates)

    def project_type(node: JsonSchemaValue | bool, seen: frozenset[str], *, optional: bool) -> SettingShape:
        def child(spec: JsonSchemaValue | bool) -> SettingShape:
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
                return SettingShape(
                    kind="variant", optional=optional, nullable=nullable, variants=variants,
                    discriminator=node.get("discriminator", {}).get("propertyName"),
                )
        match node.get("type"):
            case "object" if "properties" in node:
                required = node.get("required", ())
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
                keys = {"type": "string", **node.get("propertyNames", {})}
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
                maximum = node.get("maxItems")
                if node.get("items") is False:
                    maximum = min(size, node.get("maxItems", size))
                if node.get("minItems", 0) == size == maximum:
                    return SettingShape(
                        kind="tuple", optional=optional, unique=node.get("uniqueItems", False),
                        positions=tuple(TuplePosition(
                            label=part.get("title") if isinstance(part, dict) else None, shape=child(part),
                        ) for part in parts),
                    )
            case "array" if "items" in node:
                items = node["items"]
                return SettingShape(
                    kind="list", optional=optional, items=child(items),
                    min_length=node.get("minItems"), max_length=node.get("maxItems"),
                    unique=node.get("uniqueItems", False),
                )
            case "string" | "boolean" | "integer" | "number":
                kinds = {"string": "str", "boolean": "bool", "integer": "int", "number": "float"}
                choices = node.get("enum", (node["const"],) if "const" in node else ())
                minimum, exclusive_minimum = _project_bound(node, "minimum")
                maximum, exclusive_maximum = _project_bound(node, "maximum")
                return SettingShape.model_validate({
                    "kind": kinds[node["type"]], "optional": optional,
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

    return project(schema, frozenset())


class StructuredFieldBase(_Contract):
    key: str = Field(min_length=1)
    label: str
    description: str
    group_label: str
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
