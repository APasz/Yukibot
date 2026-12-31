"""On-demand daily reference rates shared through Yuki's data authority."""

from __future__ import annotations

import asyncio
import json
import logging
import xml.etree.ElementTree as element_tree
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation, localcontext
from enum import StrEnum
from pathlib import Path
from typing import cast
from zoneinfo import ZoneInfo

import aiohttp
from pydantic import BaseModel, TypeAdapter

import authority_service
import config
from _async_utils import create_deferred_task, run_blocking, run_blocking_owned, wait_with_deferred_cancellation
from _authority import AuthorityClient, read_json_object, response_data, write_json_object
from _errors import require_type
from _json_data import is_dict
from currency_definitions import Currency

log = logging.getLogger(__name__)
REFERENCE_RATES_PATH = "/authority/currency/reference"
_ECB_DAILY_RATES_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
_FRANKFURTER_LATEST_RATES_URL = "https://api.frankfurter.dev/v1/latest"
_FRANKFURTER_SYMBOLS = ",".join(currency.name for currency in Currency if currency is not Currency.EUR)
_ECB_TIME_ZONE = ZoneInfo("Europe/Brussels")
_ECB_PUBLICATION_TIME = time(hour=16, minute=10)
PROVIDER_TIMEOUT_SECONDS = 8
_AUTHORITY_RETRY_INTERVAL = timedelta(hours=1)
STALE_AFTER = timedelta(days=7)
_RATE_DIGITS = 32
_ONE = Decimal(1)


class CurrencyRateProvider(StrEnum):
    ECB = "ECB"
    FRANKFURTER = "Frankfurter"
    EXCHANGE_RATE_HOST = "exchangerate.host"


def validate_rate(value: Decimal) -> None:
    """Bound the precision and scale of provider data before arithmetic or fixed-point formatting."""
    require_type(value, Decimal, "Exchange rates must be Decimal values.", error=ValueError)
    if (
        not value.is_finite()
        or value <= 0
        or abs(value.adjusted()) > _RATE_DIGITS
        or len(value.as_tuple().digits) > _RATE_DIGITS
    ):
        raise ValueError("Expected a finite, positive exchange rate within the supported precision.")


def exchange_amount(amount: Decimal, numerator: Decimal, denominator: Decimal = _ONE) -> Decimal:
    if numerator == denominator:
        return amount
    # Preserve the product exactly and leave the usual Decimal precision for fractional digits.
    product_digits = len(amount.as_tuple().digits) + len(numerator.as_tuple().digits)
    integer_digits = amount.adjusted() + numerator.adjusted() - denominator.adjusted() + 2
    with localcontext() as context:
        context.prec = max(product_digits, context.prec + max(0, integer_digits))
        return amount * numerator / denominator


def publication_date(now: datetime) -> date:
    """Return the latest weekday publication expected in Brussels."""
    local = now.astimezone(_ECB_TIME_ZONE)
    expected = local.date()
    if local.time() < _ECB_PUBLICATION_TIME:
        expected -= timedelta(days=1)
    while expected.weekday() >= 5:
        expected -= timedelta(days=1)
    return expected


@dataclass(frozen=True, slots=True)
class CurrencyRateSnapshot:
    """One complete set of EUR-relative rates from a daily reference-rate source."""

    as_of: date
    fetched_at: datetime
    provider: CurrencyRateProvider
    euro_rates: Mapping[Currency, Decimal]

    def __post_init__(self) -> None:
        if self.provider is CurrencyRateProvider.EXCHANGE_RATE_HOST:
            raise ValueError("A backup pair is not a daily reference sheet.")
        if self.fetched_at.utcoffset() is None:
            raise ValueError("Currency rate snapshot fetch times must include a time zone.")
        if self.as_of > self.fetched_at.astimezone(_ECB_TIME_ZONE).date():
            raise ValueError("Currency reference date cannot be after the fetch date.")
        missing = set(Currency).difference(self.euro_rates)
        if missing:
            raise ValueError(f"Currency rate snapshot is missing: {', '.join(sorted(missing))}")
        for currency, rate in self.euro_rates.items():
            require_type(currency, Currency, "Currency rate snapshots must use configured currency keys.", error=ValueError)
            try:
                validate_rate(rate)
            except ValueError as error:
                raise ValueError(f"Currency rate snapshot has an invalid {currency.name} rate.") from error
        if self.euro_rates[Currency.EUR] != _ONE:
            raise ValueError("Currency rate snapshots must define EUR as exactly 1.")

    def convert(self, *, amount: Decimal, source: Currency, target: Currency) -> Decimal:
        return exchange_amount(amount, self.euro_rates[target], self.euro_rates[source])

    def age(self, *, now: datetime) -> timedelta:
        return max(now.date() - self.as_of, timedelta())


class ReferenceRates(BaseModel, extra="forbid", frozen=True):
    """Record attempts independently of success so an outage cannot cause a retry storm."""

    checked_for: date | None
    snapshot: CurrencyRateSnapshot | None

    @property
    def needs_backup(self) -> bool:
        return self.snapshot is None or self.snapshot.age(now=datetime.now(UTC)) >= STALE_AFTER

    def current_for(self, expected: date) -> bool:
        return self.checked_for == expected or (self.snapshot is not None and self.snapshot.as_of >= expected)

    def validate_dates(self, now: datetime) -> ReferenceRates:
        today = now.astimezone(_ECB_TIME_ZONE).date()
        if self.checked_for is not None and self.checked_for > today:
            raise ValueError("Currency refresh is dated in the future.")
        if self.snapshot and self.snapshot.fetched_at.astimezone(_ECB_TIME_ZONE).date() > today:
            raise ValueError("Currency snapshot is dated in the future.")
        return self


def _read_cache(path: Path, seed_path: Path | None = None) -> ReferenceRates:
    try:
        try:
            data = read_json_object(path)
        except FileNotFoundError:
            if seed_path is None:
                raise
            data = read_json_object(seed_path)
            # A neighbouring authority may have reserved today's refresh but not finished it.
            if "checked_for" in data:
                data["checked_for"] = None
        if "as_of" in data:
            snapshot = TypeAdapter(CurrencyRateSnapshot).validate_python(data)
            rates = ReferenceRates(checked_for=publication_date(snapshot.fetched_at), snapshot=snapshot)
        else:
            rates = ReferenceRates.model_validate(data)
        return rates.validate_dates(datetime.now(UTC))
    except FileNotFoundError:
        pass
    except (ValueError, TypeError, OSError, OverflowError) as error:
        log.warning("Cannot load reference rates from %s: %s", path, error)
    return ReferenceRates(checked_for=None, snapshot=None)


async def _fetch_ecb_snapshot(session: aiohttp.ClientSession, now: datetime) -> CurrencyRateSnapshot:
    async with session.get(_ECB_DAILY_RATES_URL) as response:
        response.raise_for_status()
        content = await response.read()
    as_of: date | None = None
    rates = {Currency.EUR: _ONE}
    for element in element_tree.fromstring(content).iter():
        if raw_date := element.get("time"):
            as_of = date.fromisoformat(raw_date)
        currency = Currency.__members__.get(element.get("currency", ""))
        if currency is not None:
            rates[currency] = Decimal(element.get("rate", ""))
    if as_of is None:
        raise ValueError("ECB rate feed did not include a reference date.")
    return CurrencyRateSnapshot(as_of, now, CurrencyRateProvider.ECB, rates)


async def _fetch_frankfurter_snapshot(session: aiohttp.ClientSession, now: datetime) -> CurrencyRateSnapshot:
    async with session.get(_FRANKFURTER_LATEST_RATES_URL, params={"symbols": _FRANKFURTER_SYMBOLS}) as response:
        response.raise_for_status()
        data = cast(object, json.loads(await response.read(), parse_float=Decimal))
    if not is_dict(data) or data.get("base") != "EUR":
        raise ValueError("Expected EUR-relative Frankfurter rates.")
    raw_date = data.get("date")
    raw_rates = data.get("rates")
    if not isinstance(raw_date, str) or not is_dict(raw_rates):
        raise ValueError("Frankfurter rate feed has invalid data.")
    rates = {Currency.EUR: _ONE}
    for currency in Currency:
        if currency.name in raw_rates:
            rates[currency] = Decimal(str(raw_rates[currency.name]))
    return CurrencyRateSnapshot(date.fromisoformat(raw_date), now, CurrencyRateProvider.FRANKFURTER, rates)


async def _fetch_snapshot(now: datetime) -> CurrencyRateSnapshot | None:
    timeout = aiohttp.ClientTimeout(total=PROVIDER_TIMEOUT_SECONDS)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for provider, loader in (
            (CurrencyRateProvider.ECB, _fetch_ecb_snapshot),
            (CurrencyRateProvider.FRANKFURTER, _fetch_frankfurter_snapshot),
        ):
            try:
                return await loader(session, now)
            except (aiohttp.ClientError, TimeoutError, InvalidOperation, ValueError, element_tree.ParseError) as error:
                log.warning("Currency rate provider %s failed: %s", provider.value, error)
    return None


def _remote_rates(client: AuthorityClient) -> ReferenceRates:
    payload = client.get_json(REFERENCE_RATES_PATH, timeout=client.timeout + 2 * PROVIDER_TIMEOUT_SECONDS)
    return ReferenceRates.model_validate(response_data(payload)).validate_dates(datetime.now(UTC))


class CurrencyRateStore:
    """Keep a local copy on each instance. Only the authority contacts external providers."""

    def __init__(self, path: Path, *, seed_path: Path | None = None) -> None:
        self._path = path
        self._seed_path = seed_path
        self._rates: ReferenceRates | None = None
        self._retry_at: datetime | None = None
        self._lock = asyncio.Lock()

    @property
    def cached(self) -> CurrencyRateSnapshot | None:
        return self._rates.snapshot if self._rates else None

    def _due_publication(self, now: datetime) -> date | None:
        expected = publication_date(now)
        if self._rates is None:
            return expected
        if self._rates.current_for(expected):
            return None
        if self._retry_at is not None and now < self._retry_at:
            return None
        # A remote profile can still pick up Friday's sheet from the authority.
        if config.DATA_AUTHORITY_MODE is config.DataAuthorityMode.LOCAL and now.astimezone(_ECB_TIME_ZONE).weekday() >= 5:
            return None
        return expected

    @property
    def refresh_required(self) -> bool:
        """A reserved publication is not final until the active refresh finishes."""
        return self._lock.locked() or self._due_publication(datetime.now(UTC)) is not None

    async def _persist(self, rates: ReferenceRates) -> None:
        await run_blocking_owned(write_json_object, self._path, rates.model_dump(mode="json"))

    async def _refresh(self, now: datetime, expected: date) -> ReferenceRates | None:
        client = authority_service.authority_client()
        if client is not None:
            return await run_blocking(_remote_rates, client)
        # A cancelled request or a restart must not retry either provider for this publication.
        reservation = ReferenceRates(checked_for=expected, snapshot=self.cached)
        await self._persist(reservation)
        self._rates = reservation
        snapshot = await _fetch_snapshot(now)
        return None if snapshot is None else ReferenceRates(checked_for=expected, snapshot=snapshot)

    async def _update(self, now: datetime, expected: date) -> None:
        try:
            rates = await self._refresh(now, expected)
            if rates is None:
                return
            previous = self.cached
            if previous and (rates.snapshot is None or rates.snapshot.as_of < previous.as_of):
                rates = ReferenceRates(checked_for=rates.checked_for, snapshot=previous)
            if self._rates != rates:
                # A failed disk write must not discard a usable response from memory.
                self._rates = rates
                await self._persist(rates)
            self._retry_at = None if rates.current_for(expected) else now + _AUTHORITY_RETRY_INTERVAL
        except (OSError, TypeError, ValueError, OverflowError) as error:
            self._retry_at = now + _AUTHORITY_RETRY_INTERVAL
            log.warning("Could not refresh currency reference rates: %s", error)

    async def latest(self) -> ReferenceRates:
        async with self._lock:
            if self._rates is None:
                self._rates = await run_blocking(_read_cache, self._path, self._seed_path)
            now = datetime.now(UTC)
            expected = self._due_publication(now)
            if expected is None:
                return self._rates
            # Once reserved, finish the shared daily refresh even if its first caller disconnects.
            task = create_deferred_task(self._update(now, expected), name="currency-reference-refresh")
            if await wait_with_deferred_cancellation(task):
                raise asyncio.CancelledError
            return self._rates
