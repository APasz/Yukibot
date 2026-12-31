"""Exact, calendar and elapsed time semantics used by all Discord timestamp clients."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from discord_time import (
    MAX_TIME_INPUT_LENGTH,
    TIMESTAMP_FORMATS,
    RoundingUnit,
    TimeInputMode,
    TimestampStyle,
    calculate_time,
    round_wallclock,
    timestamp_preview,
)

_MELBOURNE = ZoneInfo("Australia/Melbourne")
_START = datetime(2026, 10, 3, 9, tzinfo=_MELBOURNE)


def resolve(value: str, mode: TimeInputMode = "exact", *, start: datetime = _START) -> datetime:
    return calculate_time(value, mode=mode, timezone_name="Melbourne", reference=start)


def test_invalid_modes_and_rounding_units_are_rejected() -> None:
    with pytest.raises(ValueError, match="Unknown time input mode"):
        resolve("1 hour", mode="later")
    with pytest.raises(ValueError, match="Unknown timestamp rounding unit"):
        round_wallclock(_START, "invalid")


def test_all_styles_are_named_and_previewed() -> None:
    assert [item.style for item in TIMESTAMP_FORMATS] == list(TimestampStyle)
    assert len(TIMESTAMP_FORMATS) == 9
    for item in TIMESTAMP_FORMATS:
        assert item.style.token(0) == f"<t:0:{item.style}>"
        assert timestamp_preview(_START, item.style, use_24_hour_time=False, now_epoch=0)
    assert timestamp_preview(_START, TimestampStyle.SHORT_DATE_TIME, use_24_hour_time=True, now_epoch=0) == "2026-10-03 09:00"


@pytest.mark.parametrize(("seconds", "expected"), [
    (90, "in 2 minutes"), (-90, "1 minute ago"), (7199, "in 2 hours"), (86400 * 60, "in 2 months"),
])
def test_relative_preview_rounds_like_chat(seconds: int, expected: str) -> None:
    assert timestamp_preview(
        _START, TimestampStyle.RELATIVE, use_24_hour_time=True, now_epoch=int(_START.timestamp()) - seconds,
    ) == expected


@pytest.mark.parametrize("value", [
    "2026-10-03T09:00", "2026-10-02 23:00Z", "20261003T090000+10", "3/10/26 9:00", "03/10/2026 09:00:00+1000",
    "Melbourne 09:00 2026-10-03", "09:00+10:00 2026-10-03", "UTC+05:45 04:45 2026-10-03",
    str(int(_START.timestamp())), f"{int(_START.timestamp()):,}", f"+{int(_START.timestamp()):_}",
])
def test_command_and_exact_inputs_resolve_to_the_same_instant(value: str) -> None:
    assert resolve(value) == _START
    assert calculate_time(value, mode="auto", timezone_name="Melbourne", reference=_START) == _START


def test_command_rejects_an_invalid_zone_option_even_with_an_inline_offset() -> None:
    with pytest.raises(ValueError, match="IANA"):
        calculate_time("2026-10-03T09:00Z", mode="auto", timezone_name="Fake/City", reference=_START)


def test_epoch_zero_negative_and_midnight() -> None:
    assert resolve("0").timestamp() == 0
    assert resolve("-1").timestamp() == -1
    assert resolve("1969-12-31T23:59:59.9Z").timestamp() == -1
    assert resolve("3/10/26") == _START.replace(hour=0)


def test_compact_dates_and_long_numeric_epochs_have_unambiguous_dispatch() -> None:
    assert resolve("20010101011").timestamp() == 20010101011
    assert resolve("20261003") == _START.replace(hour=0)
    assert calculate_time("2026W011", mode="auto", timezone_name="Melbourne", reference=_START) == resolve("2025-12-29")


@pytest.mark.parametrize("value", [
    "_", ",", "+", "-", "0", "0s", "0:00", "2026-01-01", "4x", "1:2:3:4:5:6", "2h3", "1h-2m",
    "1 2h", "1h,,3m", "1__2h", "1h,", "1h2x", "1: 2 3",
    "999999999999h", "9999999999:00", "9" * 90 + "y", "1" * MAX_TIME_INPUT_LENGTH + "s",
])
def test_bad_durations_are_validation_errors(value: str) -> None:
    with pytest.raises(ValueError):
        resolve(value, "relative")


@pytest.mark.parametrize("value", [
    "2h", "1:30", "31/02/26", "UTC 09:00+11:00 2026-10-03", "03/10/26 09:00+14:01",
    "2026-10-03T09:00+15:00", "2026-10-03T09:00-12:01", "2026-10-03T09:00+01:60", "9" * 80,
    "1,2", "1,,2", "1,", "0_", "2026-11-11x12:23", "2025-12-12+11:00", "2026-10-03Z",
])
def test_invalid_exact_input_or_offset(value: str) -> None:
    with pytest.raises(ValueError):
        resolve(value)


@pytest.mark.parametrize(("value", "elapsed"), [
    ("1d", 23), ("24h", 24), ("1w", 167), ("1d 1h", 24), ("1:00:00:00", 23),
    ("1:00:00:00:00", 167), ("+1:30", 1.5), ("-1:30:00", -1.5), ("30M1h30m", 2),
    ("1 h, 30 m", 1.5), ("3,600s", 1),
])
def test_calendar_units_then_elapsed_time_across_spring_forward(value: str, elapsed: float) -> None:
    target = resolve(value, "relative")
    assert target.timestamp() - _START.timestamp() == elapsed * 3600
    assert calculate_time(value, mode="auto", timezone_name="Melbourne", reference=_START) == target


def test_month_and_year_clamp_before_adding_days() -> None:
    start = datetime(2024, 1, 31, 9, tzinfo=_MELBOURNE)
    leap = resolve("1mo", "relative", start=start)
    assert leap == start.replace(month=2, day=29)
    assert resolve("1y", "relative", start=leap) == start.replace(year=2025, month=2, day=28)
    assert resolve("1mo1d", "relative", start=start) == start.replace(month=3, day=1)


def test_gaps_and_folds_require_explicit_resolution() -> None:
    with pytest.raises(ValueError, match="does not exist"):
        resolve("2026-10-04T02:30")
    with pytest.raises(ValueError, match="does not exist"):
        resolve("1d", "relative", start=_START.replace(hour=2))
    with pytest.raises(ValueError, match=r"\+11:00 or \+10:00"):
        resolve("2026-04-05T02:30")
    first = resolve("2026-04-05T02:30+11:00")
    second = resolve("2026-04-05T02:30+10:00")
    assert second - first == timedelta(hours=1)
    for instant in (first, second):
        as_epoch = resolve(str(int(instant.timestamp())))
        assert round_wallclock(as_epoch, RoundingUnit.SECOND).timestamp() == instant.timestamp()
        assert round_wallclock(as_epoch, RoundingUnit.MINUTE).timestamp() == instant.timestamp()
        assert resolve("1h", "relative", start=instant).timestamp() == instant.timestamp() + 3600
    before = datetime(2026, 4, 4, 9, tzinfo=_MELBOURNE)
    assert resolve("1d", "relative", start=before).timestamp() - before.timestamp() == 25 * 3600


@pytest.mark.parametrize(("unit", "midpoint", "length"), [
    (RoundingUnit.SECOND, datetime(2024, 1, 1, microsecond=500000), timedelta(seconds=1)),
    (RoundingUnit.MINUTE, datetime(2024, 1, 1, second=30), timedelta(minutes=1)),
    (RoundingUnit.HOUR, datetime(2024, 1, 1, minute=30), timedelta(hours=1)),
    (RoundingUnit.DAY, datetime(2024, 1, 1, hour=12), timedelta(days=1)),
    (RoundingUnit.WEEK, datetime(2024, 1, 4, hour=12), timedelta(weeks=1)),
    (RoundingUnit.MONTH, datetime(2024, 1, 16, hour=12), timedelta(days=31)),
    (RoundingUnit.YEAR, datetime(2024, 7, 2), timedelta(days=366)),
])
def test_rounding_ties_go_forward_in_local_time(unit: RoundingUnit, midpoint: datetime, length: timedelta) -> None:
    start = datetime(2024, 1, 1, tzinfo=_MELBOURNE)
    local = midpoint.replace(tzinfo=_MELBOURNE)
    assert round_wallclock(local - timedelta(microseconds=1), unit) == start
    assert round_wallclock(local, unit) == start + length


def test_rounding_validates_the_new_local_time_and_requires_aware_clocks() -> None:
    with pytest.raises(ValueError, match="does not exist"):
        round_wallclock(resolve("2026-10-04T01:45"), RoundingUnit.HOUR)
    with pytest.raises(ValueError, match="occurs twice"):
        round_wallclock(resolve("2026-04-05T01:45"), RoundingUnit.HOUR)
    with pytest.raises(ValueError, match="aware"):
        resolve("1d", "relative", start=datetime(2026, 1, 1))
    with pytest.raises(ValueError, match="aware"):
        round_wallclock(datetime(2026, 1, 1), RoundingUnit.DAY)
    with pytest.raises(ValueError):
        RoundingUnit("quarter")
