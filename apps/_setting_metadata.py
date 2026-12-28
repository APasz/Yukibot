"""Adapter metadata and safe validation locations shared by both settings APIs."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from functools import cached_property
from operator import is_none
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, TypeAdapter, model_validator


class ApplyTiming(StrEnum):
    IMMEDIATE = "immediate"
    RESTART = "restart"
    NEW_WORLD = "new-world"


_NAME_PATTERN = r"^[a-z][a-z0-9-]*$"
type SettingPath = tuple[str | int, ...]
type EditorName = Annotated[str, Field(pattern=_NAME_PATTERN)]
type SettingSourceLabel = Annotated[str, Field(pattern=r"\S")]
type ReferenceSourceName = Annotated[str, Field(pattern=_NAME_PATTERN, max_length=64)]
type ReferenceOptions = Mapping[str, str]
type ReferenceResolver = Callable[[str], ReferenceOptions]

SETTING_SOURCE_LABEL = TypeAdapter(SettingSourceLabel)


def validate_input_unit(value: object) -> None:
    if value is not None and (not isinstance(value, str) or not value.strip()):
        raise ValueError("Setting input unit must not be blank.")


class SettingReference(BaseModel):
    """A named instance catalogue. Stored identifiers are always strings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: ReferenceSourceName
    strict: StrictBool = True

    def check_value(self, value: str, resolve: ReferenceResolver | None) -> None:
        if not self.strict:
            return
        if resolve is None:
            raise ValueError("Checking a strict reference requires its instance catalogue.")
        if value not in resolve(self.source):
            raise ValueError("Choose an available reference.")


class SettingIssue(BaseModel):
    """Only public diagnostics cross the node boundary. Never include submitted input or context."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    loc: tuple[StrictStr | StrictInt, ...] = Field(min_length=2)
    msg: str = Field(min_length=1)


type SettingIssues = Annotated[tuple[SettingIssue, ...], Field(min_length=1)]
SETTING_ISSUES = TypeAdapter(SettingIssues)


class SettingsBadRequest(BaseModel):
    detail: str | SettingIssues


class SettingsConflictError(ValueError):
    """The draft conflicts with the selected configuration or its current contents."""


class SettingValidationError(ValueError):
    def __init__(self, first: SettingIssue, *others: SettingIssue) -> None:
        self.issues = (first, *others)
        super().__init__(first.msg)

    @classmethod
    def scalar(cls, key: str, message: str, *related: str) -> Self:
        return cls(
            SettingIssue(loc=("values", key), msg=message),
            *(SettingIssue(loc=("values", other), msg=message) for other in related),
        )

    @classmethod
    def structured(cls, key: str, message: str, *path: str | int) -> Self:
        return cls(SettingIssue(loc=("structured", "changes", key, "value", *path), msg=message))


def parse_setting_float(raw: str | Decimal) -> float:
    """Reject overflow and non-zero amounts that would silently become zero."""
    value = float(raw)
    if math.isfinite(value) and value:
        return value
    if value == 0:
        try:
            if Decimal(raw).is_zero():
                return value
        except InvalidOperation:
            pass
    raise ValueError("Expected a finite number within the supported range.")


def _decimal(text: str) -> Decimal:
    if not re.fullmatch(r"-?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", text):
        raise ValueError("Expected a decimal number.")
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError("Expected a decimal number.") from None
    parse_setting_float(value)
    return value


type NumericBounds = tuple[int | float | None, int | float | None]


def numeric_bounds(kind: str, lower: str | None, upper: str | None) -> NumericBounds:
    """Decode the same lossless bounds on scalar entries and nested shapes."""
    if lower is None and upper is None:
        return None, None
    if kind not in {"int", "float"}:
        raise ValueError("Numeric limits require a numeric setting.")
    parse = int if kind == "int" else parse_setting_float
    minimum = parse(lower) if lower is not None else None
    maximum = parse(upper) if upper is not None else None
    if minimum is not None and maximum is not None and minimum > maximum:
        raise ValueError("Minimum setting value exceeds maximum.")
    return minimum, maximum


class SettingHints(BaseModel):
    """Optional editor suggestions and exact numeric constraints. Step follows JSON Schema multipleOf."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    applies: ApplyTiming | None = None
    editor: EditorName | None = None
    reference: SettingReference | None = Field(default=None, exclude_if=is_none)
    random_extra_key: str | None = Field(default=None, min_length=1, exclude_if=is_none)
    max_value_key: str | None = Field(default=None, min_length=1, exclude_if=is_none)
    step: str | None = None
    precision: StrictInt | None = Field(default=None, ge=0)
    special_values: dict[str, str] = Field(default_factory=dict)

    @classmethod
    def for_reference(cls, source: str, *, strict: bool = True) -> Self:
        return cls(reference=SettingReference(source=source, strict=strict))

    def submitted_text(self, value: str) -> str:
        """Trimming an exact identifier could silently select a different entry."""
        return value if self.reference is not None else value.strip()

    @cached_property
    def increment(self) -> Decimal | None:
        return _decimal(self.step) if self.step is not None else None

    @cached_property
    def _step_ratio(self) -> tuple[int, int] | None:
        return self.increment.as_integer_ratio() if self.increment is not None else None

    @cached_property
    def _special(self) -> frozenset[Decimal]:
        return frozenset(_decimal(raw) for raw in self.special_values)

    @model_validator(mode="after")
    def check_constraints(self) -> Self:
        if self.step is not None and (self.increment is None or self.increment <= 0):
            raise ValueError("Step must be positive.")
        if self.special_values and (
            len(self._special) != len(self.special_values)
            or len(set(self.special_values.values())) != len(self.special_values)
            or any(not label.strip() or label.strip() != label for label in self.special_values.values())
        ):
            raise ValueError("Special values require distinct numbers and distinct, trimmed labels.")
        return self

    def check_kind(self, kind: str) -> None:
        if self.reference is not None and kind != "str":
            raise ValueError("References require string identifiers.")
        if self.random_extra_key is not None and kind != "int":
            raise ValueError("A random extra requires an integer base setting.")
        if self.max_value_key is not None and kind != "int":
            raise ValueError("A linked maximum requires an integer setting.")
        if kind not in {"int", "float"}:
            if self.step is not None or self.precision is not None or self.special_values:
                raise ValueError("Numeric constraints require a numeric setting.")
        elif kind == "int":
            if (
                self.precision not in (None, 0)
                or any(not raw.removeprefix("-").isdigit() for raw in self.special_values)
                or (self.increment is not None and self.increment != self.increment.to_integral_value())
            ):
                raise ValueError("Integer settings require whole steps and special values.")
        elif self.special_values and any(Decimal(str(float(value))) != value for value in self._special):
            raise ValueError("Special values must round-trip as floating-point numbers.")

    def check_number(
        self, value: int | float, minimum: int | float | None, maximum: int | float | None, *,
        exclusive_minimum: bool = False, exclusive_maximum: bool = False,
    ) -> None:
        if self.special_values and Decimal(str(value)) in self._special:
            return
        if exclusive_minimum and minimum is not None and value <= minimum:
            raise ValueError(f"{value} must be greater than {minimum}")
        if exclusive_maximum and maximum is not None and value >= maximum:
            raise ValueError(f"{value} must be less than {maximum}")
        if minimum is not None and value < minimum:
            raise ValueError(f"{value} must be at least {minimum}")
        if maximum is not None and value > maximum:
            raise ValueError(f"{value} must be at most {maximum}")
        if self.precision is None and self.step is None:
            return
        number = Decimal(str(value))
        if (
            self.precision is not None
            and number != number.to_integral_value()
            and int(number.as_tuple().exponent) < -self.precision
        ):
            raise ValueError(f"Use at most {self.precision} decimal places.")
        if self._step_ratio is not None:
            numerator, denominator = number.as_integer_ratio()
            step, scale = self._step_ratio
            if (numerator * scale) % (step * denominator):
                raise ValueError(f"Use multiples of {self.step}.")


DEFAULT_HINTS = SettingHints()
RESTART_HINTS = SettingHints(applies=ApplyTiming.RESTART)
NEW_WORLD_HINTS = SettingHints(applies=ApplyTiming.NEW_WORLD)
ZERO_DISABLED = SettingHints(special_values={"0": "Disabled"})
