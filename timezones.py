"""IANA names, fixed offsets and the timezone catalogue shared by account settings and calculators."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from functools import cache, lru_cache
from pathlib import Path
from zoneinfo import TZPATH, ZoneInfo, ZoneInfoNotFoundError, available_timezones

MAX_TIMEZONE_LENGTH = 128
FIXED_TIMEZONE_MINUTES = range(-12 * 60, 14 * 60 + 1, 15)
_TZ_OFFSET_RE = re.compile(r"^(?:(?:UTC|GMT)\s*)?(?P<sign>[+-])(?P<h>\d{1,2})(?::?(?P<m>\d{2}))?$", re.IGNORECASE)
POPULAR_TIMEZONES = ("Australia/Melbourne", "Europe/Helsinki", "Europe/London", "Europe/Zurich")


@dataclass(frozen=True, slots=True)
class TimezoneSelectionOption:
    """One timezone choice rendered by the timestamp picker."""

    value: str
    timezone_code: str
    offset_text: str
    location_text: str | None


@dataclass(frozen=True, slots=True)
class _TimezoneSelectionCatalogueEntry:
    """Static timezone metadata used to build a current picker option."""

    zone: ZoneInfo
    location_text: str
    location_search_text: str
    country_codes: frozenset[str]


@cache
def _iana_names() -> dict[str, str]:
    return {name.casefold(): name for name in available_timezones()}


@cache
def _city_names() -> dict[str, str | None]:
    """Only accept a bare city when it identifies one zone unambiguously."""
    cities: dict[str, str | None] = {}
    for key, name in _iana_names().items():
        city = key.rsplit("/", 1)[-1]
        cities[city] = None if city in cities else name
    return cities


def parse_timezone(value: str) -> tzinfo | None:
    raw = value.strip()
    if not raw or len(raw) > MAX_TIMEZONE_LENGTH:
        return None
    up = raw.upper()

    if up in {"UTC", "Z", "GMT"}:
        return timezone.utc

    m = _TZ_OFFSET_RE.fullmatch(up)
    if m:
        sign = -1 if m.group("sign") == "-" else 1
        hours = int(m.group("h"))
        minutes = int(m.group("m") or "0")

        total = sign * (hours * 60 + minutes)
        if minutes >= 60 or not FIXED_TIMEZONE_MINUTES.start <= total < FIXED_TIMEZONE_MINUTES.stop:
            return None
        return timezone(timedelta(minutes=total))

    name = _iana_names().get(raw.casefold())
    if name is None and "/" not in raw:
        city = re.sub(r"[\s-]+", "_", raw).casefold()
        name = _city_names().get(city)
    if name is None:
        return None
    try:
        return ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError):
        return None


def require_timezone(value: str) -> tzinfo:
    zone = parse_timezone(value)
    if zone is None:
        raise ValueError("Choose a supported IANA timezone or UTC offset.")
    return zone


def timezone_name(zone: tzinfo | None) -> str:
    """Preserve regional rules even when the current offset matches a fixed zone."""
    if isinstance(zone, ZoneInfo) and zone.key:
        return zone.key
    offset = zone.utcoffset(None) if zone is not None else None
    if offset is None:
        raise ValueError("Expected a named timezone or fixed offset.")
    return timezone_offset_label(int(offset.total_seconds() // 60)) if offset else "UTC"


def timezone_offset_label(total_minutes: int) -> str:
    sign = "+" if total_minutes >= 0 else "-"
    hours, minutes = divmod(abs(total_minutes), 60)
    return f"UTC{sign}{hours:02d}:{minutes:02d}"


def utc_offset_text(local_time: datetime) -> str:
    offset = local_time.utcoffset()
    if offset is None:
        raise ValueError("Expected a timezone-aware datetime.")
    return timezone_offset_label(int(offset.total_seconds() // 60)).removeprefix("UTC")


@cache
def _timezone_selection_catalog() -> tuple[_TimezoneSelectionCatalogueEntry, ...]:
    names = _iana_names()
    zone_records: dict[str, tuple[frozenset[str], str]] = {}
    for timezone_path in TZPATH:
        zone_tab_path = Path(timezone_path) / "zone.tab"
        if not zone_tab_path.is_file():
            continue
        for raw_line in zone_tab_path.read_text(encoding="utf-8").splitlines():
            if not raw_line or raw_line.startswith("#"):
                continue
            fields = raw_line.split("\t", maxsplit=3)
            if len(fields) < 3:
                continue
            zone_name = fields[2]
            if zone_name.casefold() not in names:
                continue
            country_codes = frozenset(fields[0].split(","))
            location_description = fields[3] if len(fields) == 4 else ""
            zone_records.setdefault(zone_name, (country_codes, location_description))
        break
    if not zone_records:
        zone_records = {zone_name: (frozenset(), "") for zone_name in names.values()}

    entries: list[_TimezoneSelectionCatalogueEntry] = []
    for name, (codes, description) in sorted(zone_records.items()):
        if name == "UTC":
            continue
        location = f"{name} · {description}" if description else name
        entries.append(_TimezoneSelectionCatalogueEntry(
            zone=ZoneInfo(name),
            location_text=location,
            location_search_text=location.replace("_", " ").casefold(),
            country_codes=codes,
        ))
    return tuple(entries)


def _supported_timezone_country_codes() -> frozenset[str]:
    import config

    return frozenset(country.value for country in config.supported_conversion_countries())


def _fixed_option(value: str) -> TimezoneSelectionOption:
    return TimezoneSelectionOption(value, value, "Universal" if value == "UTC" else "Fixed offset", None)


_UTC_OPTION = _fixed_option("UTC")
_FIXED_OPTIONS = (_UTC_OPTION, *(_fixed_option(timezone_offset_label(m)) for m in FIXED_TIMEZONE_MINUTES if m))


@lru_cache(maxsize=1)
def _regional_options(utc_minute: datetime) -> tuple[TimezoneSelectionOption, ...]:
    """Share current offsets across searches without retaining queries or stale DST labels."""
    options: list[TimezoneSelectionOption] = []
    for entry in _timezone_selection_catalog():
        local = utc_minute.astimezone(entry.zone)
        name = str(entry.zone)
        options.append(TimezoneSelectionOption(name, local.tzname() or name, utc_offset_text(local), entry.location_text))
    return tuple(options)


def timezone_selection_options(query: str | None = None) -> tuple[TimezoneSelectionOption, ...]:
    """Group short code suggestions, keeping individual locations for more specific searches."""
    text = (query or "").strip().casefold().replace("_", " ")
    if text in {"utc", "gmt"}:
        return _FIXED_OPTIONS
    if text == "z" or _TZ_OFFSET_RE.fullmatch(text):
        zone = parse_timezone(text)
        return (_fixed_option(timezone_name(zone)),) if zone is not None else ()
    if text.startswith(("+", "-", "utc+", "utc-", "gmt+", "gmt-")):
        prefix = text.removeprefix("utc").removeprefix("gmt")
        return tuple(option for option in _FIXED_OPTIONS if option.value.startswith(f"UTC{prefix}"))

    options = _regional_options(datetime.now(UTC).replace(second=0, microsecond=0))
    entries = zip(_timezone_selection_catalog(), options, strict=True)
    if not text:
        codes = _supported_timezone_country_codes()
        matches = [_UTC_OPTION]
        matches.extend(option for entry, option in entries if not entry.country_codes.isdisjoint(codes))
    elif text.isalpha() and len(text) < 3:
        matches = [option for option in (_UTC_OPTION, *options) if option.timezone_code.casefold().startswith(text)]
    else:
        return tuple(
            option for entry, option in entries
            if text in option.timezone_code.casefold() or text in entry.location_search_text
        )

    deduplicated: dict[tuple[str, str], TimezoneSelectionOption] = {}
    for option in matches:
        key = (option.timezone_code, option.offset_text)
        existing = deduplicated.get(key)
        if existing is None or (option.value in POPULAR_TIMEZONES and existing.value not in POPULAR_TIMEZONES):
            deduplicated[key] = TimezoneSelectionOption(option.value, option.timezone_code, option.offset_text, None)
    return tuple(deduplicated.values())
