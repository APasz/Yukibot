"""Parse a currency amount or one adjustment without guessing a user's number format."""

import re
from dataclasses import dataclass
from decimal import Decimal, localcontext

from currency_definitions import CURRENCY_MAP, Currency
from decimal_amounts import UNSIGNED_NUMBER, regional_decimal

MAX_CURRENCY_EXPRESSION_LENGTH = 256
_EXPRESSION = re.compile(
    rf"(?P<base>{UNSIGNED_NUMBER})(?:\s*(?P<op>[+-])\s*(?P<adjustment>{UNSIGNED_NUMBER})\s*(?P<percent>%)?)?"
)
# Prefer the longest alias at either end, e.g. "$AUD" before "$".
_TOKEN = "|".join(map(re.escape, sorted(CURRENCY_MAP, key=len, reverse=True)))
_CURRENCY_TOKEN = re.compile(rf"^(?P<prefix>{_TOKEN})|(?:{_TOKEN})$", re.ASCII | re.IGNORECASE)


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


def parse_currency_amount(value: str) -> CurrencyAmount:
    """Parse a positive amount with optional addition, subtraction or percentage adjustment."""
    if len(value) > MAX_CURRENCY_EXPRESSION_LENGTH:
        raise ValueError(f"Amounts cannot exceed {MAX_CURRENCY_EXPRESSION_LENGTH} characters.")
    match = _EXPRESSION.fullmatch(value.strip())
    if match is None:
        raise ValueError("Enter an amount, optionally adjusted once, e.g. 10+2 or 10-5%.")
    amount = regional_decimal(match["base"])
    if not match["op"]:
        return CurrencyAmount(amount, None)
    adjustment = regional_decimal(match["adjustment"])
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
