"""Decimal currency calculations and fallback policy shared by Discord and the dashboard."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import config
from currency_amounts import validate_amount
from currency_definitions import Currency
from currency_fallback import CurrencyPair, FallbackFailure, fallback_rate
from currency_rates import STALE_AFTER, CurrencyRateProvider, CurrencyRateSnapshot, CurrencyRateStore, exchange_amount


def _reference_store() -> CurrencyRateStore:
    path = config.CURRENCY_RATE_SNAPSHOT
    if config.DATA_AUTHORITY_MODE is config.DataAuthorityMode.LOCAL:
        return CurrencyRateStore(path)
    # Profiles can run from the same working directory. Only Yuki writes the publication reservation.
    cache = config.DATA_AUTHORITY_CACHE_DIR / config.ACTIVE_BOT_PROFILE.name.value / path.name
    return CurrencyRateStore(cache, seed_path=path)


reference_rates = _reference_store()


@dataclass(frozen=True, slots=True)
class CurrencyConversionBatch:
    """One or all targets calculated from the same exchange rate source."""

    amounts: Mapping[Currency, Decimal]
    provider: CurrencyRateProvider | None
    as_of: date | None
    age: timedelta | None

    @property
    def summary(self) -> str:
        if self.provider is None:
            return "No exchange required."
        if self.as_of is None:
            return self.provider.value
        detail = f" {self.as_of.year} · {self.age.days} days old" if self.is_stale and self.age is not None else ""
        return f"{self.provider.value} rates as of {self.as_of.day} {self.as_of:%b}{detail}"

    @property
    def is_stale(self) -> bool:
        return self.age is not None and self.age >= STALE_AFTER


def _convert_snapshot(
    snapshot: CurrencyRateSnapshot, amount: Decimal, src: Currency, dst: Currency | None,
) -> CurrencyConversionBatch:
    targets = Currency if dst is None else (dst,)
    return CurrencyConversionBatch(
        amounts={target: snapshot.convert(amount=amount, source=src, target=target) for target in targets},
        provider=snapshot.provider,
        as_of=snapshot.as_of,
        age=snapshot.age(now=datetime.now(UTC)),
    )


def cached_conversion_batch(*, amount: Decimal, src: Currency) -> CurrencyConversionBatch | None:
    """Render a warm reference sheet immediately without waiting for a refresh."""
    validate_amount(amount)
    snapshot = reference_rates.cached
    return None if snapshot is None else _convert_snapshot(snapshot, amount, src, None)


async def convert_currency(
    *, amount: Decimal, src: Currency, dst: Currency | None = None, use_backup: bool = False,
) -> CurrencyConversionBatch | None:
    """Use daily rates unless an explicit pair request needs the shared backup service."""
    validate_amount(amount)
    if use_backup and (dst is None or dst is src):
        raise ValueError("Choose a different target currency to request a backup quote.")
    if dst is src:
        return CurrencyConversionBatch({src: amount}, provider=None, as_of=None, age=None)
    rates = await reference_rates.latest()
    if not use_backup or dst is None or not rates.needs_backup:
        return None if rates.snapshot is None else _convert_snapshot(rates.snapshot, amount, src, dst)

    rate = await fallback_rate(CurrencyPair(source=src, target=dst))
    if isinstance(rate, FallbackFailure):
        match rate:
            case FallbackFailure.DISABLED:
                raise RuntimeError("The backup currency service is not configured.")
            case FallbackFailure.EXHAUSTED:
                raise RuntimeError("The shared backup limit has been reached. It resets at midnight UTC.")
            case FallbackFailure.UNAVAILABLE:
                raise RuntimeError("The backup currency service is unavailable.")
    return CurrencyConversionBatch(
        amounts={dst: exchange_amount(amount, rate.value)},
        provider=CurrencyRateProvider.EXCHANGE_RATE_HOST,
        as_of=rate.as_of,
        age=None if rate.as_of is None else max(datetime.now(UTC).date() - rate.as_of, timedelta()),
    )
