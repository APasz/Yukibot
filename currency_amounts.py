"""Parse a currency amount or one adjustment without guessing a user's number format."""

import re
from dataclasses import dataclass
from decimal import Decimal, localcontext

from currency_definitions import CURRENCY_MAP, Currency

MAX_CURRENCY_EXPRESSION_LENGTH = 256
_NUMBER = r"[0-9.,]+(?:[ _'’\u00a0\u202f][0-9.,]+)*"
_EXPRESSION = re.compile(
    rf"(?P<base>{_NUMBER})(?:\s*(?P<op>[+-])\s*(?P<adjustment>{_NUMBER})\s*(?P<percent>%)?)?"
)
# Prefer the longest alias at either end, e.g. "$AUD" before "$".
_TOKEN = "|".join(map(re.escape, sorted(CURRENCY_MAP, key=len, reverse=True)))
_CURRENCY_TOKEN = re.compile(rf"^(?P<prefix>{_TOKEN})|(?:{_TOKEN})$", re.ASCII | re.IGNORECASE)
_GROUP_SPACES = str.maketrans({"\u00a0": " ", "\u202f": " ", "’": "'"})


def validate_amount(amount: Decimal) -> None:
    if not amount.is_finite() or amount <= 0:
        raise ValueError("Enter an amount greater than zero.")


def format_currency_amount(amount: Decimal) -> str:
    return f"{amount:,.3f}"


@dataclass(frozen=True, slots=True)
class CurrencyAmount:
    amount: Decimal
    expression: str | None

    def __post_init__(self) -> None:
        validate_amount(self.amount)


def _decimal(text: str) -> Decimal:
    """Accept either decimal separator and require consistent three-digit groups."""
    integer = text.translate(_GROUP_SPACES)
    fraction = ""
    position = max(integer.rfind("."), integer.rfind(","))
    if position >= 0 and integer.count(integer[position]) == 1:
        integer, separator, fraction = integer[:position], integer[position], integer[position + 1:]
        if not fraction.isdigit():
            raise ValueError("Enter digits after the decimal separator.")
        if len(fraction) == 3 and 1 <= len(integer) <= 3 and integer.isdigit() and int(integer):
            raise ValueError(
                f"Ambiguous amount {text}. Enter {integer}{fraction} for thousands "
                f"or {integer}{separator}{fraction}0 for a decimal."
            )
    if integer and not integer.isdigit():
        separators = {char for char in integer if not char.isdigit()}
        if len(separators) != 1:
            raise ValueError("Use one thousands separator consistently.")
        first, *groups = integer.split(separators.pop())
        if not 1 <= len(first) <= 3 or any(len(group) != 3 for group in groups):
            raise ValueError("Group thousands in sets of three digits.")
        integer = first + "".join(groups)
    return Decimal(f"{integer or '0'}.{fraction}")


def parse_currency_amount(value: str) -> CurrencyAmount:
    """Parse a positive amount with optional addition, subtraction or percentage adjustment."""
    if len(value) > MAX_CURRENCY_EXPRESSION_LENGTH:
        raise ValueError(f"Amounts cannot exceed {MAX_CURRENCY_EXPRESSION_LENGTH} characters.")
    match = _EXPRESSION.fullmatch(value.strip())
    if match is None:
        raise ValueError("Enter an amount, optionally adjusted once, e.g. 10+2 or 10-5%.")
    amount = _decimal(match["base"])
    if not match["op"]:
        return CurrencyAmount(amount, None)
    adjustment = _decimal(match["adjustment"])
    # A percentage can extend the fractional part by two more decimal places.
    with localcontext(prec=MAX_CURRENCY_EXPRESSION_LENGTH + 2):
        if match["percent"]:
            adjustment = amount * adjustment / 100
        amount = amount + adjustment if match["op"] == "+" else amount - adjustment
    expression = f"{match['base']}{match['op']}{match['adjustment']}{match['percent'] or ''}"
    return CurrencyAmount(amount, expression)


def parse_currency_input(value: str) -> tuple[Currency, CurrencyAmount]:
    """Discord accepts a single currency code or alias at either end of the amount."""
    text = value.strip()
    match = _CURRENCY_TOKEN.search(text)
    if match is None:
        raise ValueError("Include a source currency, e.g. 10AUD or EUR 10.")
    currency = CURRENCY_MAP[match[0].upper()]
    amount = text[match.end():] if match["prefix"] else text[:match.start()]
    return currency, parse_currency_amount(amount)
