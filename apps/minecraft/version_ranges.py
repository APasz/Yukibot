"""Evaluate loader version requirements. Unknown syntax must never block a launch."""

import re
from collections.abc import Iterable
from enum import Enum, auto
from functools import lru_cache

from apps._install_types import MinecraftLoader


class Match(Enum):
    YES = auto()
    NO = auto()
    UNKNOWN = auto()


def _any(results: Iterable[Match]) -> Match:
    result = Match.NO
    for match in results:
        if match is Match.YES:
            return match
        if match is Match.UNKNOWN:
            result = match
    return result


_NUMERIC = re.compile(r"[0-9]+(?:\.[0-9]+)*")
_FABRIC = re.compile(r"([0-9]+(?:\.[0-9]+)*)(?:-([0-9A-Za-z.-]*))?(?:\+.*)?")
_TERM = re.compile(r"(>=|<=|>|<|=|~|\^)?([^<>=~^\s]+)")
_WILDCARD = re.compile(r"([0-9]+(?:\.[0-9]+)*)(?:\.[xX*])+")
_INTERVAL = re.compile(r"([\[(])([^()\[\]]*)([\])])")
_MAX_VERSION_LENGTH = 256


def _numbers(value: str) -> tuple[int, ...]:
    return tuple(map(int, value.split(".")))


def _compare(left: tuple[int, ...], right: tuple[int, ...]) -> int:
    width = max(len(left), len(right))
    left += (0,) * (width - len(left))
    right += (0,) * (width - len(right))
    return (left > right) - (left < right)


def _prerelease(value: str | None) -> tuple[tuple[int, int | str], ...]:
    """Numeric identifiers sort before text, and a release sorts after its prereleases."""
    if value is None:
        return ((2, ""),)
    return tuple((0, int(part)) if part.isdecimal() else (1, part) for part in value.split(".")) if value else ()


def _needs_patch(major: int, bound: tuple[int, ...], *, zero_is_decisive: bool) -> bool:
    """All patches of 17 satisfy >=17.0 and fail <17.0. A bound such as 17.0.2 can split them."""
    return len(bound) > 1 and bound[0] == major and (not zero_is_decisive or any(bound[1:]))


def _fabric_term(actual: str, term: str, major_only: bool) -> Match | None:
    """Return None for unsupported syntax. An unknown patch only affects this term."""
    if term == "*":
        return Match.YES
    parsed = _TERM.fullmatch(term)
    if not parsed:
        return None
    operator, expected = parsed.groups()
    version = _FABRIC.fullmatch(actual)
    if wildcard := _WILDCARD.fullmatch(expected):
        if operator or not version:
            return None
        prefix = _numbers(wildcard[1])
        parts = _numbers(version[1])
        if major_only and _needs_patch(parts[0], prefix, zero_is_decisive=False):
            return Match.UNKNOWN
        return Match.NO if _compare(parts[:len(prefix)], prefix) else Match.YES
    target = _FABRIC.fullmatch(expected)
    if not version or not target:
        if major_only or operator not in (None, "=") or "*" in expected or "||" in expected:
            return None
        return Match.YES if actual == expected else Match.NO
    left, right = _numbers(version[1]), _numbers(target[1])
    if major_only and _needs_patch(left[0], right, zero_is_decisive=operator in (">=", "<", "^")):
        return Match.UNKNOWN
    order = _compare(left, right)
    if not order and version[2] != target[2]:
        a, b = _prerelease(version[2]), _prerelease(target[2])
        order = (a > b) - (a < b)
    match operator:
        case ">=":
            valid = order >= 0
        case "<=":
            valid = order <= 0
        case ">":
            valid = order > 0
        case "<":
            valid = order < 0
        case "^" | "~":
            # Fabric keeps the major (^) or minor (~) fixed, including for 0.x.
            width = 1 if operator == "^" else 2
            valid = order >= 0 and _compare(left[:width], right[:width]) == 0
        case _:
            valid = order == 0
    return Match.YES if valid else Match.NO


@lru_cache(maxsize=4096)
def _fabric_range(actual: str, requirement: str, major_only: bool) -> Match:
    if "||" in requirement or "," in requirement or "${" in requirement or not requirement.strip():
        return Match.UNKNOWN
    result = Match.YES
    for term in requirement.split():
        match = _fabric_term(actual, term, major_only)
        if match is None:
            return Match.UNKNOWN
        if result is Match.YES or match is Match.NO:
            result = match
    return result


def _interval(actual: str, interval: re.Match[str], major_only: bool) -> Match:
    opening, bounds, closing = interval.groups()
    low, separator, high = bounds.partition(",")
    low, high = low.strip(), high.strip()
    if not separator:
        if opening != "[" or closing != "]" or not low:
            return Match.UNKNOWN
        if actual == low:
            return Match.YES
        high = low
    if (not low and opening != "(") or (not high and closing != ")"):
        return Match.UNKNOWN
    if not (low or high) or not _NUMERIC.fullmatch(actual):
        return Match.UNKNOWN
    version = _numbers(actual)
    if any(bound and not _NUMERIC.fullmatch(bound) for bound in (low, high)):
        return Match.UNKNOWN
    lower = _numbers(low) if low else ()
    upper = _numbers(high) if high else ()
    if lower and upper:
        order = _compare(lower, upper)
        if order > 0 or (order == 0 and (opening != "[" or closing != "]")):
            return Match.UNKNOWN
    if major_only and (
        _needs_patch(version[0], lower, zero_is_decisive=opening == "[")
        or _needs_patch(version[0], upper, zero_is_decisive=closing == ")")
    ):
        return Match.UNKNOWN
    if lower:
        order = _compare(version, lower)
        if order < 0 or (order == 0 and opening == "("):
            return Match.NO
    if upper:
        order = _compare(version, upper)
        if order > 0 or (order == 0 and closing == ")"):
            return Match.NO
    return Match.YES


@lru_cache(maxsize=4096)
def _maven_range(actual: str, requirement: str, major_only: bool) -> Match:
    if _NUMERIC.fullmatch(requirement):
        # Maven treats unbracketed versions as recommendations.
        return Match.YES
    parts = list(_INTERVAL.finditer(requirement))
    if not parts or ",".join(part[0] for part in parts) != re.sub(r"(?<=[)\]])\s*,\s*", ",", requirement):
        return Match.UNKNOWN
    return _any(_interval(actual, part, major_only) for part in parts)


def match_version(loader: MinecraftLoader, version: str | None, ranges: tuple[str, ...], *, major_only: bool = False) -> Match:
    """Fabric alternatives are ORed. A Forge interval can itself be a union."""
    if not ranges or "*" in ranges:
        return Match.YES
    if not version or len(version) > _MAX_VERSION_LENGTH:
        return Match.UNKNOWN
    evaluate = _fabric_range if loader is MinecraftLoader.FABRIC else _maven_range
    # Cache only bounded comparisons, never an entire mod-supplied list of alternatives.
    if len(ranges) == 1:
        return evaluate(version, ranges[0], major_only) if len(ranges[0]) <= _MAX_VERSION_LENGTH else Match.UNKNOWN
    return _any(
        evaluate(version, requirement, major_only) if len(requirement) <= _MAX_VERSION_LENGTH else Match.UNKNOWN
        for requirement in ranges
    )
