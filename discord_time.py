"""Discord timestamp calculation shared by the bot, web calculator and chat."""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from enum import StrEnum
from typing import Literal
from zoneinfo import ZoneInfo

from dateutil.relativedelta import relativedelta

from _errors import require_type
from timezones import require_timezone, utc_offset_text

MAX_TIME_INPUT_LENGTH = 96
type TimeInputMode = Literal["exact", "relative"]
type TimeInputKind = Literal["wall", "zoned", "epoch", "duration"]


class TimestampStyle(StrEnum):
    SHORT_TIME = "t"
    LONG_TIME = "T"
    SHORT_DATE = "d"
    LONG_DATE = "D"
    DATE_TIME = "f"
    FULL_DATE_TIME = "F"
    SHORT_DATE_TIME = "s"
    SHORT_DATE_MEDIUM_TIME = "S"
    RELATIVE = "R"

    def token(self, epoch: int) -> str:
        return f"<t:{epoch}:{self}>"


@dataclass(frozen=True, slots=True)
class TimestampFormat:
    style: TimestampStyle
    label: str


TIMESTAMP_FORMATS = (
    TimestampFormat(TimestampStyle.SHORT_TIME, "Short time"),
    TimestampFormat(TimestampStyle.LONG_TIME, "Long time"),
    TimestampFormat(TimestampStyle.SHORT_DATE, "Short date"),
    TimestampFormat(TimestampStyle.LONG_DATE, "Long date"),
    TimestampFormat(TimestampStyle.DATE_TIME, "Date & time"),
    TimestampFormat(TimestampStyle.FULL_DATE_TIME, "Full date & time"),
    TimestampFormat(TimestampStyle.SHORT_DATE_TIME, "Short date & time"),
    TimestampFormat(TimestampStyle.SHORT_DATE_MEDIUM_TIME, "Date & seconds"),
    TimestampFormat(TimestampStyle.RELATIVE, "Relative time"),
)
DISCORD_TIMESTAMP_RE = re.compile(rf"<t:(?P<unix>-?\d+)(?::(?P<style>[{''.join(TimestampStyle)}]))?>")


class RoundingUnit(StrEnum):
    YEAR = "Y"
    MONTH = "MO"
    WEEK = "W"
    DAY = "D"
    HOUR = "H"
    MINUTE = "MI"
    SECOND = "S"


ROUNDING_LABELS = {unit: unit.name.title() for unit in RoundingUnit}

_CLOCK = r"(?P<h>\d{1,2}):(?P<mi>\d{2})(?::(?P<s>\d{2}))?(?P<tz>Z|[+-]\d{1,2}:?\d{2})?"
_DMY = re.compile(rf"(?P<d>\d{{1,2}})/(?P<m>\d{{1,2}})/(?P<y>\d{{2}}|\d{{4}})(?:\s+{_CLOCK})?", re.I)
_ZONED = re.compile(rf"(?:(?P<zone>\S+)\s+)?{_CLOCK}\s+(?P<date>\d{{4}}-\d{{2}}-\d{{2}})", re.I)
_ISO = re.compile(
    r"(?P<date>\d{4}(?:-\d{2}-\d{2}|\d{4}|-W\d{2}(?:-\d)?|W\d{2}\d?))"
    r"(?:(?P<clock>[Tt ]\d{2}(?::?\d{2}){0,2}(?:[.,]\d+)?)(?P<tz>[Zz]|[+-]\d{2}(?::?\d{2})?)?)?"
)
_INTEGER = r"(?:\d{1,3}(?:,\d{3})+|\d+(?:_\d+)*)"
_EPOCH = re.compile(rf"[+-]?{_INTEGER}")
_UNIX_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_DURATION_TOKEN = re.compile(rf"({_INTEGER})\s*(mo|[ywdhms])")
_DURATION_SEPARATOR = re.compile(r"\s+|\s*,\s*")
_COLON_DURATION = re.compile(r"\d+(?::\d+){1,4}")
_DURATION_ERROR = "Enter a non-zero duration, such as 2h, 1w2d or 1:30."
_RANGE_ERROR = "Time is outside the supported date range."


def _localise(wall: datetime, zone: tzinfo) -> datetime:
    """Validate a wall clock reading before attaching a regional offset."""
    first = wall.replace(tzinfo=zone, fold=0)
    if isinstance(zone, ZoneInfo):
        second = first.replace(fold=1)
        if first.utcoffset() != second.utcoffset():
            if first.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != wall:
                raise ValueError(f"{wall:%Y-%m-%d %H:%M} does not exist in {zone}. Choose another time.")
            raise ValueError(
                f"{wall:%Y-%m-%d %H:%M} occurs twice in {zone}. "
                f"Specify {utc_offset_text(first)} or {utc_offset_text(second)} explicitly."
            )
    return first


def _integer(text: str) -> int:
    return int(text.replace(",", "").replace("_", ""))


def _absolute(value: str) -> datetime | int:
    """Keep wall times naive until the caller supplies the default timezone."""
    dmy = _DMY.fullmatch(value)
    if match := dmy or _ZONED.fullmatch(value):
        if dmy:
            year = int(dmy["y"]) + (2000 if len(dmy["y"]) == 2 else 0)
            date = datetime(year, int(dmy["m"]), int(dmy["d"]))
        else:
            date = datetime.fromisoformat(match["date"])
            if bool(match["zone"]) == bool(match["tz"]):
                raise ValueError("Specify one timezone for a clock followed by a date.")
        zone = match["tz"] or (None if dmy else match["zone"])
        wall = date.replace(hour=int(match["h"] or 0), minute=int(match["mi"] or 0), second=int(match["s"] or 0))
        return _localise(wall, require_timezone(zone)) if zone else wall

    # fromisoformat accepts any one-character separator, even a digit in an epoch.
    if iso := _ISO.fullmatch(value):
        try:
            wall = datetime.fromisoformat(iso["date"] + (iso["clock"] or ""))
        except ValueError:
            pass  # An eight-digit number may still be an epoch.
        else:
            return _localise(wall, require_timezone(iso["tz"])) if iso["tz"] else wall
    if _EPOCH.fullmatch(value):
        return _integer(value)
    raise ValueError("Enter an exact date and time or Unix epoch.")


def _relative(text: str, sign: int, start: datetime) -> datetime:
    """Apply calendar units in local time, then elapsed units on the UTC timeline."""
    years = months = weeks = days = hours = minutes = seconds = 0
    if _COLON_DURATION.fullmatch(text):
        fields = [int(part) for part in text.split(":")]
        if len(fields) == 2:
            fields.append(0)
        weeks, days, hours, minutes, seconds = [0] * (5 - len(fields)) + fields
    else:
        end = 0
        for token in _DURATION_TOKEN.finditer(text):
            if token.start() != end and (not end or not _DURATION_SEPARATOR.fullmatch(text, end, token.start())):
                raise ValueError(_DURATION_ERROR)
            end = token.end()
            amount = _integer(token[1])
            match token[2]:
                case "y":
                    years += amount
                case "mo":
                    months += amount
                case "w":
                    weeks += amount
                case "d":
                    days += amount
                case "h":
                    hours += amount
                case "m":
                    minutes += amount
                case "s":
                    seconds += amount
                case _:
                    raise ValueError(_DURATION_ERROR)
        if end != len(text):
            raise ValueError(_DURATION_ERROR)

    zone = start.tzinfo
    if zone is None:
        raise ValueError("Expected a timezone-aware reference time.")
    if years or months or weeks or days:
        try:
            wall = start.replace(tzinfo=None) + relativedelta(
                years=sign * years, months=sign * months, days=sign * (weeks * 7 + days),
            )
        except ValueError as error:
            raise ValueError(_RANGE_ERROR) from error
        start = _localise(wall, zone)
    elif not (hours or minutes or seconds):
        raise ValueError(_DURATION_ERROR)
    elapsed = timedelta(hours=hours, minutes=minutes, seconds=seconds)
    return (start.astimezone(UTC) + sign * elapsed).astimezone(zone)


def round_wallclock(value: datetime, unit: RoundingUnit) -> datetime:
    """Round to the nearest local boundary, breaking midpoint ties forward."""
    zone = value.tzinfo
    if zone is None:
        raise ValueError("Expected a timezone-aware time.")
    require_type(unit, RoundingUnit, "Unknown timestamp rounding unit.", error=ValueError)
    if unit is RoundingUnit.SECOND:
        # An already resolved instant can be in either occurrence of a repeated second.
        instant = value.astimezone(UTC)
        if instant.microsecond >= 500_000:
            instant += timedelta(seconds=1)
        return instant.replace(microsecond=0).astimezone(zone)
    wall = value.replace(tzinfo=None)
    midnight = datetime.combine(wall.date(), datetime.min.time())
    match unit:
        case RoundingUnit.MINUTE:
            start = wall.replace(second=0, microsecond=0)
            length = timedelta(minutes=1)
        case RoundingUnit.HOUR:
            start = wall.replace(minute=0, second=0, microsecond=0)
            length = timedelta(hours=1)
        case RoundingUnit.DAY:
            start, length = midnight, timedelta(days=1)
        case RoundingUnit.WEEK:
            start, length = midnight - timedelta(days=wall.weekday()), timedelta(weeks=1)
        case RoundingUnit.MONTH:
            start = midnight.replace(day=1)
            length = timedelta(days=calendar.monthrange(start.year, start.month)[1])
        case RoundingUnit.YEAR:
            start = midnight.replace(day=1, month=1)
            length = timedelta(days=366 if calendar.isleap(start.year) else 365)
    target = start + length if wall - start >= length / 2 else start
    return value if target == wall else _localise(target, zone)


@dataclass(frozen=True, slots=True)
class ResolvedTime:
    target: datetime
    kind: TimeInputKind


class InvalidDefaultTimezone(ValueError):
    """The selected timezone is invalid, as distinct from a zone in the input text."""


def _default_zone(zone: str | tzinfo) -> tzinfo:
    if isinstance(zone, tzinfo):
        return zone
    try:
        return require_timezone(zone)
    except ValueError as error:
        raise InvalidDefaultTimezone(str(error)) from error


def _duration_input(text: str, mode: str) -> str | None:
    """Return the unsigned duration, or None for an absolute time."""
    if mode == "exact":
        return None
    if mode not in ("auto", "relative"):
        raise ValueError("Unknown time input mode.")
    unsigned = text[1:] if text.startswith(("-", "+")) else text
    duration = unsigned.strip().lower()
    if mode == "auto":
        is_duration = _COLON_DURATION.fullmatch(duration) or _DURATION_TOKEN.match(duration)
        if not is_duration or _ISO.fullmatch(text):
            return None
    return duration


def resolve_time(
    value: str, *, mode: TimeInputMode | Literal["auto"], zone: str | tzinfo,
    reference: datetime, rounding: RoundingUnit | None = None,
) -> ResolvedTime:
    """Classify the input once and consult the default zone only when needed."""
    text = value.strip()
    if len(value) > MAX_TIME_INPUT_LENGTH:
        raise ValueError(f"Enter a time of up to {MAX_TIME_INPUT_LENGTH} characters.")
    if reference.utcoffset() is None:
        raise ValueError("Expected a timezone-aware reference time.")
    duration = _duration_input(text, mode)
    kind: TimeInputKind
    try:
        if duration is None:
            parsed = _absolute(text)
            if isinstance(parsed, int):
                kind = "epoch"
                target = (_UNIX_EPOCH + timedelta(seconds=parsed)).astimezone(_default_zone(zone))
            elif parsed.tzinfo is None:
                kind = "wall"
                target = _localise(parsed, _default_zone(zone))
            else:
                kind = "zoned"
                target = parsed
        else:
            kind = "duration"
            sign = -1 if text.startswith("-") else 1
            target = _relative(duration, sign, reference.astimezone(_default_zone(zone)))
        if rounding is not None:
            target = round_wallclock(target, rounding)
        # Validate the UTC instant at the date limits and floor fractional seconds even before 1970.
        instant = target.astimezone(UTC)
        if instant.microsecond:
            target = instant.replace(microsecond=0).astimezone(target.tzinfo)
        return ResolvedTime(target, kind)
    except (OverflowError, OSError) as error:
        raise ValueError(_RANGE_ERROR) from error


def calculate_time(
    value: str, *, mode: TimeInputMode | Literal["auto"], timezone_name: str,
    reference: datetime, rounding: RoundingUnit | None = None,
) -> datetime:
    """Validate the command's timezone option even when the input supplies its own."""
    return resolve_time(
        value, mode=mode, zone=require_timezone(timezone_name), reference=reference, rounding=rounding,
    ).target


def _long_date(target: datetime) -> str:
    return f"{target:%B %d}, {target.year:04d}"


def timestamp_preview(
    target: datetime, style: TimestampStyle, *, use_24_hour_time: bool, now_epoch: int,
) -> str:
    """English chat preview before the browser localises it."""
    if style is TimestampStyle.RELATIVE:
        delta = int(target.timestamp()) - now_epoch
        for size, unit in (
            (31_536_000, "year"), (2_592_000, "month"), (86_400, "day"),
            (3_600, "hour"), (60, "minute"), (1, "second"),
        ):
            if abs(delta) >= size or size == 1:
                # Match Math.round in the browser, including negative midpoint ties.
                count = abs((delta + size // 2) // size)
                text = f"{count} {unit}{'' if count == 1 else 's'}"
                return f"in {text}" if delta >= 0 else f"{text} ago"
    if style is TimestampStyle.SHORT_DATE:
        return f"{target:%d/%m}/{target.year:04d}"
    if style is TimestampStyle.LONG_DATE:
        return _long_date(target)
    seconds = ":%S" if style in (TimestampStyle.LONG_TIME, TimestampStyle.SHORT_DATE_MEDIUM_TIME) else ""
    clock = (
        target.strftime(f"%H:%M{seconds}")
        if use_24_hour_time
        else target.strftime(f"%I:%M{seconds} %p").lstrip("0")
    )
    if style in (TimestampStyle.SHORT_TIME, TimestampStyle.LONG_TIME):
        return clock
    if style in (TimestampStyle.SHORT_DATE_TIME, TimestampStyle.SHORT_DATE_MEDIUM_TIME):
        return f"{target.date()} {clock}"
    if style is TimestampStyle.FULL_DATE_TIME:
        return f"{target:%A}, {_long_date(target)} {clock}"
    if style is TimestampStyle.DATE_TIME:
        return f"{_long_date(target)} {clock}"
    raise ValueError("Unknown timestamp style.")
