"""Decimal standard-drink calculations shared by Discord and the dashboard."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from typing import Annotated, Literal, cast

from pydantic import AfterValidator, BaseModel, BeforeValidator, Field, PlainSerializer, field_validator

from country import Country
from standard_drink_definitions import (
    STANDARD_DRINK_DEFINITIONS,
    STANDARD_DRINK_DEFINITIONS_BY_UNIT,
    StandardDrinkDefinition,
)


ETHANOL_DENSITY_GRAMS_PER_MILLILITRE = Decimal("0.789")
MAX_DRINK_EXPRESSION_LENGTH = 256
MAX_DRINK_ROWS = 64
# A sum can contain a full-length integer and products with two full-length
# fractional parts. Leave one more field of headroom for units, density and carries.
_GRAM_PRECISION = 4 * MAX_DRINK_EXPRESSION_LENGTH
_NUMBER = re.compile(r"\d+(?:\.\d*)?|\.\d+")
_OPERATOR = re.compile(r"\s*([+*x×])\s*")


@dataclass(frozen=True, slots=True)
class AlcoholAmountRange:
    """An inclusive alcohol amount interval, expressed in grams or drinks."""

    minimum: Decimal
    maximum: Decimal

    def __post_init__(self) -> None:
        if not self.minimum.is_finite() or not self.maximum.is_finite():
            raise ValueError("Alcohol amount bounds must be finite.")
        if self.minimum < 0 or self.maximum < self.minimum:
            raise ValueError("Alcohol amount bounds must be non-negative and ordered.")

    @classmethod
    def exact(cls, amount: Decimal) -> AlcoholAmountRange:
        return cls(minimum=amount, maximum=amount)

    @property
    def is_exact(self) -> bool:
        return self.minimum == self.maximum

    @property
    def exact_value(self) -> Decimal:
        if not self.is_exact:
            raise ValueError("This standard-drink definition has a range, not one exact value.")
        return self.minimum


@dataclass(frozen=True, slots=True)
class StandardDrinkConversion:
    amount: Decimal
    from_unit: str
    to_unit: str
    pure_alcohol_grams: AlcoholAmountRange
    converted_amount: AlcoholAmountRange


@dataclass(frozen=True, slots=True)
class BeverageStandardDrinkEstimate:
    volume_millilitres: Decimal
    alcohol_by_volume_percent: Decimal
    pure_alcohol_grams: Decimal


@dataclass(frozen=True, slots=True)
class StandardDrinkEquivalent:
    unit: str
    amount: AlcoholAmountRange | None

    @property
    def definition(self) -> StandardDrinkDefinition:
        return STANDARD_DRINK_DEFINITIONS_BY_UNIT[self.unit]


@dataclass(frozen=True, slots=True)
class DrinkBreakdown:
    pure_alcohol_grams: AlcoholAmountRange
    amount: AlcoholAmountRange


def _editable_volume(value: Decimal) -> str:
    """The expression editor accepts decimal notation only."""
    return format(value, "f")


@dataclass(frozen=True, slots=True)
class StandardDrinkCalculation:
    pure_alcohol_grams: AlcoholAmountRange
    equivalents: tuple[StandardDrinkEquivalent, ...]
    rows: tuple[DrinkBreakdown, ...]
    final_volume_millilitres: Annotated[Decimal, PlainSerializer(_editable_volume, when_used="json")] | None
    mix_abv_percent: AlcoholAmountRange | None


class InvalidFinalVolume(ValueError):
    """The supplied volume cannot contain the calculated alcohol."""


def default_standard_drink_unit(country: Country | None) -> str:
    return next(
        (item.unit for item in STANDARD_DRINK_DEFINITIONS if item.country is country and item.is_convertible),
        "AU",
    )


def standard_drink_units(*, include_unavailable: bool = True, exact_only: bool = False) -> tuple[str, ...]:
    """Return configured national definitions in display order."""
    return tuple(
        definition.unit
        for definition in STANDARD_DRINK_DEFINITIONS
        if include_unavailable or definition.is_convertible
        if not exact_only or definition.has_exact_grams
    )


def standard_drink_definition(unit: str) -> StandardDrinkDefinition:
    definition = STANDARD_DRINK_DEFINITIONS_BY_UNIT.get(unit.upper()) if unit.isascii() else None
    if definition is None:
        supported_units = ", ".join(standard_drink_units())
        raise ValueError(f"Unknown standard-drink unit {unit!r}. Supported units: {supported_units}.")
    return definition


def standard_drink_conversion(
    *, amount: Decimal | float | int, from_unit: str, to_unit: str
) -> StandardDrinkConversion:
    decimal_amount = _require_non_negative_decimal(amount, field="Standard-drink amount")
    source = _convertible_definition(from_unit)
    destination = _convertible_definition(to_unit)
    grams = _grams_for_drinks(decimal_amount, source)
    return StandardDrinkConversion(
        amount=decimal_amount,
        from_unit=source.unit,
        to_unit=destination.unit,
        pure_alcohol_grams=grams,
        converted_amount=_converted_amount(decimal_amount, source.unit, grams, destination),
    )


def _expression(field: str) -> BeforeValidator:
    def parse(value: object) -> Decimal:
        return parse_standard_drink_expression(value, field=field)

    return BeforeValidator(parse, json_schema_input_type=Annotated[str, Field(max_length=MAX_DRINK_EXPRESSION_LENGTH)])


def _validate_abv(abv: Decimal) -> Decimal:
    if abv > 100:
        raise ValueError("ABV cannot exceed 100%.")
    return abv


def _validated_unit(unit: str) -> str:
    return _convertible_definition(unit).unit


DrinkUnit = Annotated[
    str,
    Field(min_length=1, max_length=max(len(item.unit) for item in STANDARD_DRINK_DEFINITIONS)),
    AfterValidator(_validated_unit),
]


class BeverageInput(BaseModel, extra="forbid", frozen=True, strict=True):
    kind: Literal["beverage"]
    volume_millilitres: Annotated[Decimal, _expression("Volume")]
    alcohol_by_volume_percent: Annotated[Decimal, _expression("ABV"), AfterValidator(_validate_abv)]


class StandardDrinkInput(BaseModel, extra="forbid", frozen=True, strict=True):
    kind: Literal["standard_drinks"]
    from_unit: DrinkUnit
    amount: Annotated[Decimal, _expression("Amount")]


DrinkInput = Annotated[BeverageInput | StandardDrinkInput, Field(discriminator="kind")]


class StandardDrinkRequest(BaseModel, extra="forbid", frozen=True, strict=True):
    display_unit: DrinkUnit
    rows: tuple[DrinkInput, ...] = Field(json_schema_extra={"minItems": 1, "maxItems": MAX_DRINK_ROWS})
    final_volume_millilitres: Annotated[Decimal, _expression("Final volume")] | None = None

    @field_validator("final_volume_millilitres")
    @classmethod
    def _positive_final_volume(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and value <= 0:
            raise ValueError("Enter a final volume above 0 mL.")
        return value

    @field_validator("rows", mode="before")
    @classmethod
    def _bounded_rows(cls, value: object) -> tuple[object, ...]:
        # A collection length constraint alone counts successfully validated rows only.
        if not isinstance(value, (list, tuple)):
            raise ValueError("Drinks must be an array.")
        rows = cast(list[object] | tuple[object, ...], value)
        if not 1 <= len(rows) <= MAX_DRINK_ROWS:
            raise ValueError(f"Provide between 1 and {MAX_DRINK_ROWS} drinks.")
        return tuple(rows)


def calculate_standard_drinks(request: StandardDrinkRequest) -> StandardDrinkCalculation:
    """Convert each row for display, but convert the unrounded total only once per country."""
    display = STANDARD_DRINK_DEFINITIONS_BY_UNIT[request.display_unit]
    grams: list[AlcoholAmountRange] = []
    counts: defaultdict[str, Decimal] = defaultdict(Decimal)
    minimum = maximum = Decimal()
    volume: Decimal | None = Decimal()
    with localcontext(prec=_GRAM_PRECISION):
        for row in request.rows:
            if isinstance(row, StandardDrinkInput):
                volume = None
                source = STANDARD_DRINK_DEFINITIONS_BY_UNIT[row.from_unit]
                contribution = _grams_for_drinks(row.amount, source)
                counts[source.unit] += row.amount
            else:
                if volume is not None:
                    volume += row.volume_millilitres
                contribution = AlcoholAmountRange.exact(
                    _beverage_grams(row.volume_millilitres, row.alcohol_by_volume_percent)
                )
            minimum += contribution.minimum
            maximum += contribution.maximum
            grams.append(contribution)
        if request.final_volume_millilitres is not None:
            volume = request.final_volume_millilitres
        # Scale the divisor at full precision so only the final division rounds.
        grams_per_percent = _beverage_grams(volume, Decimal(1)) if volume else None
        if grams_per_percent is not None and maximum > grams_per_percent * 100:
            raise InvalidFinalVolume("Increase the final volume. ABV cannot exceed 100%.")

    total = AlcoholAmountRange(minimum, maximum)
    abv = AlcoholAmountRange(minimum / grams_per_percent, maximum / grams_per_percent) if grams_per_percent else None

    def equivalent(target: StandardDrinkDefinition) -> AlcoholAmountRange:
        count = counts.get(target.unit)
        if not count:
            return _drinks_for_grams(total, target)
        # The target's own counts stay exact, even for a range. Remove their
        # contribution before division, without rescanning the input rows.
        with localcontext(prec=_GRAM_PRECISION):
            known = _grams_for_drinks(count, target)
            if known == total:
                return AlcoholAmountRange.exact(count)
            remaining = AlcoholAmountRange(minimum - known.minimum, maximum - known.maximum)
        other = _drinks_for_grams(remaining, target)
        return AlcoholAmountRange(count + other.minimum, count + other.maximum)

    rows = tuple(
        DrinkBreakdown(
            contribution,
            _converted_amount(row.amount, row.from_unit, contribution, display)
            if isinstance(row, StandardDrinkInput)
            else _drinks_for_grams(contribution, display),
        )
        for row, contribution in zip(request.rows, grams, strict=True)
    )
    return StandardDrinkCalculation(total, _equivalents(equivalent), rows, volume, abv)


def _beverage_grams(volume: Decimal, abv: Decimal) -> Decimal:
    return volume * (abv / 100) * ETHANOL_DENSITY_GRAMS_PER_MILLILITRE


def beverage_standard_drink_estimate(
    *, volume_millilitres: Decimal | float | int, alcohol_by_volume_percent: Decimal | float | int
) -> BeverageStandardDrinkEstimate:
    volume = _require_non_negative_decimal(volume_millilitres, field="Volume")
    abv = _validate_abv(_require_non_negative_decimal(alcohol_by_volume_percent, field="ABV"))
    return BeverageStandardDrinkEstimate(
        volume_millilitres=volume,
        alcohol_by_volume_percent=abv,
        pure_alcohol_grams=_beverage_grams(volume, abv),
    )


def standard_drink_equivalents(
    *, pure_alcohol_grams: AlcoholAmountRange | Decimal | float | int
) -> tuple[StandardDrinkEquivalent, ...]:
    grams = (
        pure_alcohol_grams if isinstance(pure_alcohol_grams, AlcoholAmountRange)
        else AlcoholAmountRange.exact(_require_non_negative_decimal(pure_alcohol_grams, field="Pure alcohol"))
    )
    return _equivalents(lambda target: _drinks_for_grams(grams, target))


def _equivalents(
    amount_for: Callable[[StandardDrinkDefinition], AlcoholAmountRange],
) -> tuple[StandardDrinkEquivalent, ...]:
    return tuple(
        StandardDrinkEquivalent(unit=target.unit, amount=amount_for(target) if target.is_convertible else None)
        for target in STANDARD_DRINK_DEFINITIONS
    )


def _grams_for_drinks(amount: Decimal, source: StandardDrinkDefinition) -> AlcoholAmountRange:
    minimum, maximum = _definition_gram_bounds(source)
    return AlcoholAmountRange(minimum=amount * minimum, maximum=amount * maximum)


def _converted_amount(
    amount: Decimal, from_unit: str, grams: AlcoholAmountRange, target: StandardDrinkDefinition
) -> AlcoholAmountRange:
    # A range is correlated with itself. Dividing the endpoints independently would widen an identity conversion.
    return AlcoholAmountRange.exact(amount) if from_unit == target.unit else _drinks_for_grams(grams, target)


def _drinks_for_grams(grams: AlcoholAmountRange, target: StandardDrinkDefinition) -> AlcoholAmountRange:
    minimum, maximum = _definition_gram_bounds(target)
    return AlcoholAmountRange(minimum=grams.minimum / maximum, maximum=grams.maximum / minimum)


def format_standard_drink_number(value: Decimal | float | int) -> str:
    """Format a display label only. Editable values must retain ungrouped decimal precision."""
    decimal_value = _require_non_negative_decimal(value, field="Number")
    return f"{decimal_value:,.2f}".rstrip("0").rstrip(".")


def format_standard_drink_range(amount: AlcoholAmountRange | None) -> str:
    if amount is None:
        return "Not nationally defined"
    if amount.is_exact:
        return format_standard_drink_number(amount.minimum)
    return f"{format_standard_drink_number(amount.minimum)}–{format_standard_drink_number(amount.maximum)}"


def format_standard_drink_definition(definition: StandardDrinkDefinition) -> str:
    if not definition.is_convertible:
        return "Not nationally defined"
    minimum, maximum = _definition_gram_bounds(definition)
    return format_standard_drink_range(AlcoholAmountRange(minimum=minimum, maximum=maximum)) + " g"


def parse_standard_drink_expression(value: object, *, field: str) -> Decimal:
    """Parse a non-negative decimal expression containing only addition and multiplication."""
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text.")
    if len(value) > MAX_DRINK_EXPRESSION_LENGTH:
        raise ValueError(f"{field} cannot exceed {MAX_DRINK_EXPRESSION_LENGTH} characters.")
    value = value.strip()
    if not value:
        raise ValueError(f"{field} requires a number.")
    number = _NUMBER.match(value)
    if number is None:
        raise ValueError(f"{field} must start with a number.")
    product = Decimal(number[0])
    position = number.end()
    if position == len(value):
        return product

    # These expressions contain no division. The input length bounds the number
    # of significant digits, so ABV validation sees the exact result.
    with localcontext(prec=MAX_DRINK_EXPRESSION_LENGTH):
        total = Decimal()
        while position < len(value):
            operator = _OPERATOR.match(value, position)
            if operator is None:
                raise ValueError(f"{field} may only use numbers with +, *, x or ×.")
            number = _NUMBER.match(value, operator.end())
            if number is None:
                raise ValueError(f"{field} requires a number after each operator.")
            operand = Decimal(number[0])
            if operator[1] == "+":
                total += product
                product = operand
            else:
                product *= operand
            position = number.end()
        return total + product


def _convertible_definition(unit: str) -> StandardDrinkDefinition:
    definition = standard_drink_definition(unit)
    if not definition.is_convertible:
        raise ValueError(f"{definition.country.display_name} does not have a nationally defined standard drink.")
    return definition


def _definition_gram_bounds(definition: StandardDrinkDefinition) -> tuple[Decimal, Decimal]:
    if definition.minimum_grams is None or definition.maximum_grams is None:
        raise ValueError(f"{definition.country.display_name} does not have a standard-drink gram value.")
    return definition.minimum_grams, definition.maximum_grams


def _require_non_negative_decimal(value: object, *, field: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, float, int)):
        raise TypeError(f"{field} must be a number.")
    try:
        decimal_value = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation as xcp:
        raise ValueError(f"{field} must be finite.") from xcp
    if not decimal_value.is_finite():
        raise ValueError(f"{field} must be finite.")
    if decimal_value < 0:
        raise ValueError(f"{field} cannot be negative.")
    return decimal_value
