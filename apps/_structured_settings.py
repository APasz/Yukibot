"""Versioned structured settings, independent of installed game adapters."""

from __future__ import annotations

from functools import cached_property
from typing import Annotated, Literal, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictBool, StrictStr, model_validator
from pydantic.json_schema import JsonSchemaValue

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


type SettingValue = (
    StrictStr | StrictBool | Annotated[int, Field(strict=True, ge=-_SAFE_INTEGER, le=_SAFE_INTEGER)]
    | Annotated[float, BeforeValidator(_require_float)] | None
    | list[SettingValue] | dict[str, SettingValue]
)


class SetValue(_Contract):
    op: Literal["set"]
    value: SettingValue


class RemoveValue(_Contract):
    op: Literal["remove"]


type SettingChange = Annotated[SetValue | RemoveValue, Field(discriminator="op")]


class StructuredEdits(_Contract):
    version: StructuredVersion
    changes: dict[str, SettingChange] = Field(min_length=1)


class SettingShape(SettingHints):
    """Supported JSON Schema subset. Unsupported branches remain readable but cannot be edited."""

    kind: Literal["bool", "int", "float", "str", "object", "list", "map", "variant", "unknown"]
    optional: bool = False
    nullable: bool = False
    null_label: str | None = None
    fields: dict[str, SettingShape] = Field(default_factory=dict)
    items: SettingShape | None = None
    keys: SettingShape | None = None
    variants: tuple[SettingShape, ...] = ()
    discriminator: str | None = None
    choices: tuple[str, ...] = ()
    pattern: str | None = None
    minimum: str | None = None
    maximum: str | None = None
    min_length: int | None = None
    max_length: int | None = None
    unique: bool = False
    ordered: bool = True
    item_label: str | None = None

    @model_validator(mode="after")
    def check_children(self) -> Self:
        self.check_kind(self.kind)
        if self.minimum is not None or self.maximum is not None:
            _ = self._bounds
        if self.kind == "int" and any(abs(int(raw)) > _SAFE_INTEGER for raw in self.special_values):
            raise ValueError("Structured special values must be safe JavaScript integers.")
        if (self.kind in {"list", "map"}) != (self.items is not None):
            raise ValueError("Only lists and maps require an item schema.")
        if (self.kind == "map") != (self.keys is not None):
            raise ValueError("Only maps require a key schema.")
        if (self.kind == "variant") != bool(self.variants):
            raise ValueError("Only variants require branches.")
        if self.null_label is not None and not self.nullable:
            raise ValueError("Only nullable settings have a null label.")
        if self.kind != "object" and self.fields:
            raise ValueError("Only objects have named fields.")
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
        children = (*self.fields.values(), self.keys, self.items, *self.variants)
        return all(child.supported for child in children if child is not None)

    @cached_property
    def _has_variants(self) -> bool:
        return (
            self.kind == "variant"
            or (self.items is not None and self.items._has_variants)
            or any(child._has_variants for child in self.fields.values())
        )

    @cached_property
    def _has_constraints(self) -> bool:
        return (
            self._has_variants or self.kind in {"int", "float"}
            or (self.items is not None and self.items._has_constraints)
            or any(child._has_constraints for child in self.fields.values())
        )

    def validate_value(
        self, value: SettingValue, key: str, label: str, *, editing: bool, path: SettingPath = (),
    ) -> None:
        """Block unknown variants on read. Check numeric constraints on edits so invalid values can be repaired."""
        if not (self._has_constraints if editing else self._has_variants) or (value is None and self.nullable):
            return
        if self.kind in {"int", "float"}:
            if isinstance(value, bool) or not isinstance(value, int | float) or (self.kind == "int" and isinstance(value, float)):
                raise SettingValidationError.structured(key, f"{label} requires a {self.kind} value.", *path)
            try:
                self.check_number(value, *self._bounds)
            except ValueError as error:
                raise SettingValidationError.structured(key, f"{label} · {error}", *path) from None
        elif self.kind == "variant":
            tag = value.get(self.discriminator) if isinstance(value, dict) and self.discriminator else None
            branch = self.variant_branches.get(tag) if isinstance(tag, str) else None
            if branch is None or not isinstance(value, dict):
                raise SettingValidationError.structured(
                    key, f"{label} requires a known {self.discriminator} variant.", *path, self.discriminator or "",
                )
            if value.keys() - branch.fields.keys():
                raise SettingValidationError.structured(key, f"{label} has fields outside the selected variant.", *path)
            for name, child in branch.fields.items():
                if not child.optional and name not in value:
                    raise SettingValidationError.structured(key, f"{label}.{name} is required.", *path, name)
            branch.validate_value(value, key, label, editing=editing, path=path)
        elif self.kind == "list" and isinstance(value, list) and self.items:
            for index, item in enumerate(value):
                self.items.validate_value(item, key, label, editing=editing, path=(*path, index))
        elif self.kind in {"object", "map"} and isinstance(value, dict):
            for name, item in value.items():
                child = self.fields.get(name, self.items)
                if child is not None:
                    child.validate_value(item, key, label, editing=editing, path=(*path, name))
        else:
            raise SettingValidationError.structured(key, f"{label} must be a {self.kind}.", *path)


def project_setting_schema(schema: JsonSchemaValue) -> SettingShape:
    """Expand local Pydantic definitions without evaluating arbitrary references or validators."""
    definitions = schema.get("$defs", {})

    def project(node: JsonSchemaValue | bool, seen: frozenset[str], *, optional: bool = False) -> SettingShape:
        shape = project_type(node, seen, optional=optional)
        if isinstance(node, dict) and "x-settings" in node:
            hints = SettingHints.model_validate(node["x-settings"])
            extra = hints.model_dump(exclude_unset=True, exclude_none=True)
            if hints.step is not None and shape.step is not None and hints.increment != shape.increment:
                raise ValueError("Step conflicts with multipleOf.")
            return SettingShape.model_validate({**shape.model_dump(), **extra})
        return shape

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
                    "nullable": nullable, "optional": optional, "null_label": node.get("x-null-label"),
                })
            if variants:
                return SettingShape(
                    kind="variant", optional=optional, nullable=nullable, variants=variants,
                    discriminator=node.get("discriminator", {}).get("propertyName"),
                )
        match node.get("type"):
            case "object" if "properties" in node:
                required = node.get("required", ())
                return SettingShape(kind="object", optional=optional, fields={
                    name: project(part, seen, optional=name not in required)
                    for name, part in node["properties"].items()
                })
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
            case "array" if "items" in node and "prefixItems" not in node:
                items = node["items"]
                return SettingShape(
                    kind="list", optional=optional, items=child(items), item_label=node.get("x-item-label"),
                    min_length=node.get("minItems"), max_length=node.get("maxItems"),
                    unique=node.get("uniqueItems", False),
                )
            case "string" | "boolean" | "integer" | "number":
                kinds = {"string": "str", "boolean": "bool", "integer": "int", "number": "float"}
                choices = node.get("enum", (node["const"],) if "const" in node else ())
                return SettingShape.model_validate({
                    "kind": kinds[node["type"]], "optional": optional,
                    "choices": tuple(str(value).lower() if type(value) is bool else str(value) for value in choices),
                    "pattern": node.get("pattern"),
                    "min_length": node.get("minLength"), "max_length": node.get("maxLength"),
                    **{key: str(node[key]) for key in ("minimum", "maximum") if key in node},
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
