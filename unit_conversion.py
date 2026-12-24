"""Local measurement conversions shared by the dashboard and browser API."""

from collections.abc import Iterator
from dataclasses import dataclass
from fractions import Fraction

from unit_amounts import (
    DEFAULT_SIGNIFICANT_FIGURES,
    UnitAmount,
    checked_unit_amount,
    format_unit_amount,
    unit_copy_value,
)
from unit_definitions import UnitDefinition, units_for_category


@dataclass(frozen=True, slots=True)
class UnitConversion:
    """A missing finite amount denotes the reciprocal of zero."""

    amount: Fraction
    source: UnitDefinition
    target: UnitDefinition
    converted_amount: Fraction | None

    def __post_init__(self) -> None:
        if self.source.category is not self.target.category:
            raise ValueError("Units must belong to the same category.")
        reciprocal_zero = not self.amount and self.source.reciprocal != self.target.reciprocal
        if (self.converted_amount is None) != reciprocal_zero:
            raise ValueError("Only a reciprocal of zero has no finite result.")

    def display_amount(self, significant_figures: int = DEFAULT_SIGNIFICANT_FIGURES) -> str:
        if self.converted_amount is None:
            return "∞"
        return format_unit_amount(self.converted_amount, significant_figures=significant_figures)

    def copy_value(self) -> str | None:
        return unit_copy_value(self.converted_amount) if self.converted_amount is not None else None


def _convert(
    amount: UnitAmount,
    source: UnitDefinition,
    targets: tuple[UnitDefinition, ...],
) -> Iterator[UnitConversion]:
    value = checked_unit_amount(amount)
    base = value * source.scale
    if source.offset:
        base += source.offset
    inverse: Fraction | None = None
    for target in targets:
        if source is target:
            result = value
        elif target.reciprocal != source.reciprocal:
            if base and inverse is None:
                inverse = 1 / base
            result = inverse / target.scale if inverse is not None else None
        else:
            result = (base - target.offset if target.offset else base) / target.scale
        yield UnitConversion(value, source, target, result)


def convert_unit_amount(*, amount: UnitAmount, source: UnitDefinition, target: UnitDefinition) -> UnitConversion:
    """Convert a finite measurement between two units in the same category."""
    return next(_convert(amount, source, (target,)))


def convert_unit_category(*, amount: UnitAmount, source: UnitDefinition) -> tuple[UnitConversion, ...]:
    """Convert a measurement to all compatible units in display order."""
    return tuple(_convert(amount, source, units_for_category(source.category)))
