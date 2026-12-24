"""Bounded arithmetic and decimal presentation for measured quantities."""

import re
from decimal import Context, Decimal
from fractions import Fraction

from decimal_amounts import UNSIGNED_NUMBER, ambiguous_decimal, regional_decimal

type UnitAmount = Decimal | Fraction | float | int

DEFAULT_UNIT_AMOUNT = "1"
MAX_UNIT_EXPRESSION_LENGTH = 256
MAX_UNIT_EXPONENT = 300
DEFAULT_SIGNIFICANT_FIGURES = 8
MAX_SIGNIFICANT_FIGURES = 20
COPY_SIGNIFICANT_FIGURES = 34

_TOKEN = re.compile(rf"(?P<number>{UNSIGNED_NUMBER})(?:[eE](?P<exponent>[+-]?[0-9]+))?|\S")
_OPERATORS = str.maketrans({"−": "-", "×": "*", "x": "*", "X": "*", "÷": "/"})
_MAX_MAGNITUDE = 10**MAX_UNIT_EXPONENT
_MIN_MAGNITUDE = Fraction(1, _MAX_MAGNITUDE)
_RANGE_ERROR = f"Use zero or a magnitude from 1e-{MAX_UNIT_EXPONENT} to 1e{MAX_UNIT_EXPONENT}."
_MIN_FIXED_EXPONENT = -6
_ONE = Fraction(1)


def _bounded(value: Fraction) -> Fraction:
    if value and not _MIN_MAGNITUDE <= abs(value) <= _MAX_MAGNITUDE:
        raise ValueError(_RANGE_ERROR)
    return value


def _literal(token: re.Match[str]) -> Fraction:
    number = Fraction(regional_decimal(token["number"]))
    if token["exponent"]:
        exponent = int(token["exponent"])
        if abs(exponent) > MAX_UNIT_EXPONENT:
            raise ValueError(_RANGE_ERROR)
        number *= Fraction(10) ** exponent
    return _bounded(number)


class _UnitExpression:
    """One-token lookahead for signed factors, products and percentage adjustments."""

    __slots__ = ("_token", "_tokens")

    def __init__(self, text: str) -> None:
        self._tokens = _TOKEN.finditer(text.translate(_OPERATORS))
        self._token = next(self._tokens, None)
        if self._token is None:
            raise ValueError("Enter an amount.")

    def parse(self) -> Fraction:
        amount = self._expression()
        if self._token is not None:
            raise ValueError("Use +, −, × or ÷ between amounts.")
        return amount

    def _take(self, *operators: str) -> str | None:
        if self._token is None or self._token[0] not in operators:
            return None
        operator = self._token[0]
        self._token = next(self._tokens, None)
        return operator

    def _factor(self, percent_base: Fraction = _ONE) -> Fraction:
        sign = self._take("+", "-")
        if self._take("("):
            result = self._expression()
            if not self._take(")"):
                raise ValueError("Close the parenthesis.")
        elif self._token is not None and self._token["number"]:
            result = _literal(self._token)
            self._token = next(self._tokens, None)
        else:
            raise ValueError("Enter a finite number or a parenthesised expression.")
        if self._take("%"):
            result = _bounded(result * percent_base / 100)
        return -result if sign == "-" else result

    def _product(self, percent_base: Fraction = _ONE) -> Fraction:
        result = self._factor(percent_base)
        while operator := self._take("*", "/"):
            operand = self._factor()
            if operator == "/" and not operand:
                raise ValueError("Cannot divide by zero.")
            result = _bounded(result * operand if operator == "*" else result / operand)
        return result

    def _expression(self) -> Fraction:
        result = self._product()
        while operator := self._take("+", "-"):
            # A percentage immediately after + or - is relative to the running total.
            operand = self._product(result)
            result = _bounded(result + operand if operator == "+" else result - operand)
        return result


def parse_unit_amount(value: object) -> Fraction:
    """Keep expressions exact through conversion, particularly when offsets cancel."""
    if not isinstance(value, str):
        raise ValueError("Amount must be text.")
    if len(value) > MAX_UNIT_EXPRESSION_LENGTH:
        raise ValueError(f"Amounts cannot exceed {MAX_UNIT_EXPRESSION_LENGTH} characters.")
    return _UnitExpression(value).parse()


def _finite_decimal(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, float, int)):
        raise TypeError("Amount must be a number.")
    amount = Decimal(str(value)) if isinstance(value, float) else Decimal(value)
    if not amount.is_finite():
        raise ValueError("Amount must be finite.")
    return amount


def checked_unit_amount(value: UnitAmount) -> Fraction:
    """Check magnitude before constructing a potentially enormous integer ratio."""
    if isinstance(value, Fraction):
        return _bounded(value)
    amount = _finite_decimal(value)
    if not amount:
        return Fraction()
    if amount.adjusted() < -MAX_UNIT_EXPONENT or amount.copy_abs() > _MAX_MAGNITUDE:
        raise ValueError(_RANGE_ERROR)
    return Fraction(amount)


def _render(value: UnitAmount, digits: int, *, grouped: bool) -> str:
    """Round once at the requested precision, independently of the caller's decimal context."""
    context = Context(prec=digits)
    if isinstance(value, Fraction):
        decimal = context.divide(value.numerator, value.denominator)
    else:
        decimal = _finite_decimal(value)
    rounded = context.normalize(decimal)
    if not rounded:
        return "0"
    if _MIN_FIXED_EXPONENT <= rounded.adjusted() < digits:
        return format(rounded, ",f" if grouped else "f")
    return format(rounded, "e")


def format_unit_amount(value: UnitAmount, *, significant_figures: int = DEFAULT_SIGNIFICANT_FIGURES) -> str:
    """Round for display without padding the result with insignificant zeroes."""
    if isinstance(significant_figures, bool) or not 1 <= significant_figures <= MAX_SIGNIFICANT_FIGURES:
        raise ValueError(f"Use between 1 and {MAX_SIGNIFICANT_FIGURES} significant figures.")
    return _render(value, significant_figures, grouped=True)


def unit_copy_value(amount: UnitAmount) -> str:
    """Keep finite results copyable even when they exceed the expression input range."""
    text = _render(amount, COPY_SIGNIFICANT_FIGURES, grouped=False)
    mantissa, marker, exponent = text.partition("e")
    integer, _, fraction = mantissa.lstrip("-").partition(".")
    if ambiguous_decimal(integer, fraction):
        mantissa += "0"
    return mantissa + marker + exponent
