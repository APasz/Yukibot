"""Regional decimal notation shared by the currency and measurement calculators."""

from decimal import Decimal

UNSIGNED_NUMBER = r"[0-9.,]+(?:[ _'’\u00a0\u202f][0-9.,]+)*"
_GROUP_SPACES = str.maketrans({"\u00a0": " ", "\u202f": " ", "’": "'"})


def ambiguous_decimal(integer: str, fraction: str) -> bool:
    """Could a single decimal separator also be a thousands separator?"""
    return len(fraction) == 3 and 1 <= len(integer) <= 3 and integer.isdigit() and int(integer) != 0


def regional_decimal(text: str) -> Decimal:
    """Parse a token matched by UNSIGNED_NUMBER without guessing ambiguous separators."""
    integer = text.translate(_GROUP_SPACES)
    fraction = ""
    position = max(integer.rfind("."), integer.rfind(","))
    if position >= 0 and integer.count(integer[position]) == 1:
        integer, separator, fraction = integer[:position], integer[position], integer[position + 1 :]
        if not fraction.isdigit():
            raise ValueError("Enter digits after the decimal separator.")
        if ambiguous_decimal(integer, fraction):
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
