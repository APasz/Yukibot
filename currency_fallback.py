"""Authority-owned emergency currency quotes and their shared daily budget."""

import asyncio
import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from typing import Self, cast

import requests
from pydantic import AwareDatetime, BaseModel, Field, TypeAdapter, model_validator

import authority_service
import config
from _async_utils import create_deferred_task, run_blocking_owned
from _authority import AuthorityClient, write_json_object
from _json_data import is_dict
from currency_definitions import Currency
from currency_rates import PROVIDER_TIMEOUT_SECONDS, validate_rate
from file_locking import exclusive_file_lock

log = logging.getLogger(__name__)
CURRENCY_RATE_PATH = "/authority/currency/rate"
DAILY_CALL_LIMIT = 2
QUOTE_HOURS = 24
_QUOTE_LIFETIME = timedelta(hours=QUOTE_HOURS)


class CurrencyPair(BaseModel, extra="forbid", frozen=True):
    source: Currency
    target: Currency

    @model_validator(mode="after")
    def distinct_currencies(self) -> Self:
        if self.source is self.target:
            raise ValueError("Choose two different currencies for a backup quote.")
        return self


class FallbackRate(BaseModel, extra="forbid", frozen=True):
    pair: CurrencyPair
    value: Decimal
    as_of: date | None
    fetched_at: AwareDatetime

    @model_validator(mode="after")
    def check_quote(self) -> Self:
        validate_rate(self.value)
        if self.as_of is not None and self.as_of > self.fetched_at.astimezone(UTC).date():
            raise ValueError("Backup reference date cannot be after the fetch date.")
        return self

    def usable_at(self, now: datetime) -> bool:
        return timedelta() <= now - self.fetched_at < _QUOTE_LIFETIME

    def for_pair(self, pair: CurrencyPair) -> Self | None:
        if self.pair == pair:
            return self
        if self.pair.source is pair.target and self.pair.target is pair.source:
            return self.model_copy(update={"pair": pair, "value": 1 / self.value})
        return None


class FallbackFailure(StrEnum):
    DISABLED = "disabled"
    EXHAUSTED = "exhausted"
    UNAVAILABLE = "unavailable"


type FallbackResult = FallbackRate | FallbackFailure
FALLBACK_RESULT = TypeAdapter(FallbackResult)
_pending: dict[tuple[asyncio.AbstractEventLoop, frozenset[Currency]], asyncio.Task[FallbackResult]] = {}


class _Budget(BaseModel, extra="forbid", frozen=True, strict=True):
    day: date
    calls: int = Field(ge=0)
    quotes: tuple[FallbackRate, ...] = ()

    @classmethod
    def load(cls, path: Path, now: datetime) -> Self:
        try:
            saved = cls.model_validate_json(path.read_bytes())
        except FileNotFoundError:
            return cls(day=now.date(), calls=0)
        if saved.day > now.date():
            raise ValueError("Currency quota is dated in the future.")
        return cls(
            day=now.date(),
            calls=saved.calls if saved.day == now.date() else 0,
            quotes=tuple(quote for quote in saved.quotes if quote.usable_at(now)),
        )

    def save(self, path: Path) -> None:
        write_json_object(path, self.model_dump(mode="json"))


def _fetch_rate(pair: CurrencyPair, token: str, now: datetime) -> FallbackRate:
    # Request one unit so a quote can serve every amount without transmitting user input.
    params = {"from": pair.source.name, "to": pair.target.name, "amount": "1", "access_key": token}
    with requests.get(
        config.EXCHANGE_RATE_ADDR, params=params, timeout=PROVIDER_TIMEOUT_SECONDS, allow_redirects=False
    ) as response:
        response.raise_for_status()
        data = cast(object, response.json(parse_float=Decimal))
    if not is_dict(data) or data.get("success") is not True:
        raise ValueError("Backup quote was unsuccessful.")
    if "query" in data:
        query = data["query"]
        if (
            not is_dict(query)
            or query.get("from") != pair.source.name
            or query.get("to") != pair.target.name
            or Decimal(str(query.get("amount"))) != 1
        ):
            raise ValueError("Backup provider returned a different conversion.")
    value = data.get("result")
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ValueError("Invalid backup quote.")
    raw_date = data.get("date")
    if raw_date is not None and not isinstance(raw_date, str):
        raise ValueError("Invalid backup reference date.")
    return FallbackRate(
        pair=pair,
        value=Decimal(value),
        as_of=date.fromisoformat(raw_date) if raw_date is not None else None,
        fetched_at=now,
    )


def _local_rate(pair: CurrencyPair) -> FallbackResult:
    path = config.CURRENCY_FALLBACK_STATE
    # Keep this rare request inside the transaction so queued callers see the completed quote.
    with exclusive_file_lock(path.with_suffix(".lock")):
        now = datetime.now(UTC)
        budget = _Budget.load(path, now)
        for quote in budget.quotes:
            if (cached := quote.for_pair(pair)) is not None:
                return cached
        if not config.EXR_TOK:
            return FallbackFailure.DISABLED
        if budget.calls >= DAILY_CALL_LIMIT:
            return FallbackFailure.EXHAUSTED

        # An interrupted or failed request may still be billable.
        reserved = budget.model_copy(update={"calls": budget.calls + 1})
        reserved.save(path)
        rate = _fetch_rate(pair, config.EXR_TOK, now)
        try:
            reserved.model_copy(update={"quotes": (*reserved.quotes, rate)}).save(path)
        except OSError:
            log.exception("Could not cache the backup currency quote.")
        return rate


def _remote_rate(client: AuthorityClient, pair: CurrencyPair) -> FallbackResult:
    payload = client.post_json(
        CURRENCY_RATE_PATH,
        pair.model_dump(mode="json"),
        timeout=client.timeout + DAILY_CALL_LIMIT * PROVIDER_TIMEOUT_SECONDS,
    )
    result = FALLBACK_RESULT.validate_python(payload["data"])
    if isinstance(result, FallbackRate) and (result.pair != pair or not result.usable_at(datetime.now(UTC))):
        raise ValueError("Currency authority returned a mismatched or expired quote.")
    return result


async def _lookup_rate(pair: CurrencyPair) -> FallbackResult:
    try:
        client = authority_service.authority_client()
        if client is None:
            return await run_blocking_owned(_local_rate, pair)
        return await run_blocking_owned(_remote_rate, client, pair)
    except (OSError, ValueError, TypeError, KeyError, InvalidOperation, OverflowError) as error:
        # HTTP errors can contain the provider access key in the URL.
        log.warning("Backup currency quote failed (%s).", type(error).__name__)
        return FallbackFailure.UNAVAILABLE


async def fallback_rate(pair: CurrencyPair) -> FallbackResult:
    """Concurrent callers share a single attempt, even on failure or for the inverse pair."""
    key = (asyncio.get_running_loop(), frozenset((pair.source, pair.target)))
    task = _pending.get(key)
    if task is None:
        task = create_deferred_task(_lookup_rate(pair), name="currency-backup-quote")
        _pending[key] = task
        task.add_done_callback(lambda _: _pending.pop(key))
    result = await asyncio.shield(task)
    if isinstance(result, FallbackFailure):
        return result
    return result.for_pair(pair) or FallbackFailure.UNAVAILABLE
