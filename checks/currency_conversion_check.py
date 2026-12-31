"""Currency parsing, provider selection, persistent daily cache and conversion policy."""

import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import aiohttp
import pytest
from requests import ConnectionError

import config
import currency_conversion as conversion
import currency_rates as rates
from _authority import AuthorityClient, write_json_object
from country import Country
from currency_amounts import MAX_CURRENCY_EXPRESSION_LENGTH, parse_currency_amount, parse_currency_input
from currency_conversion import convert_currency, reference_rates
from currency_definitions import CURRENCY_MAP, Currency, default_currency
from currency_rates import CurrencyRateProvider, CurrencyRateSnapshot, CurrencyRateStore, ReferenceRates

_MONDAY = datetime(2026, 7, 27, 15, tzinfo=UTC)


def _snapshot(*, now: datetime = _MONDAY, age: int = 0) -> CurrencyRateSnapshot:
    return CurrencyRateSnapshot(
        as_of=now.date() - timedelta(days=age),
        fetched_at=now,
        provider=CurrencyRateProvider.ECB,
        euro_rates={currency: Decimal(2 if currency is Currency.AUD else 1) for currency in Currency},
    )


@pytest.mark.parametrize("text", [
    "1,234.50", "1.234,50", "1 234,50", "1’234.50", "1'234.50", "1_234.50", "1\u00a0234,50", "1\u202f234.50",
])
def test_regional_grouping(text: str) -> None:
    parsed = parse_currency_amount(text)
    assert parsed.amount == Decimal("1234.50")
    assert parsed.expression is None


@pytest.mark.parametrize(("text", "result"), [
    ("1,25", "1.25"), ("1234.567", "1234.567"), ("0.001", "0.001"), (".5", "0.5"),
    ("1,234,567", "1234567"), ("1.234.567", "1234567"), ("10+20%", "12"), ("10 - 3", "7"),
    ("1 000 - 2,5 %", "975"), ("9.50+0,50", "10"), ("100000000000000000000000000000+1", "100000000000000000000000000001"),
])
def test_supported_amounts(text: str, result: str) -> None:
    assert parse_currency_amount(text).amount == Decimal(result)


@pytest.mark.parametrize("text", ["1,234", "1.234", "10 + 1,234%", "1.234-2"])
def test_ambiguous_amounts_suggest_both_interpretations(text: str) -> None:
    with pytest.raises(ValueError, match=r"1234 for thousands or 1[.,]2340"):
        parse_currency_amount(text)


@pytest.mark.parametrize("text", [
    "", "0", "10-10", "-5", "5 - 10", "10 - 200%", "10*2", "10+", "10/2", "1+2+3", "1e3",
    "10%", "50%%", "1..5", "1,2,3", "1 23", "1,,234", "2,34.56", "1,234 567.89", "abc4", "NaN",
    "1" * (MAX_CURRENCY_EXPRESSION_LENGTH + 1),
])
def test_invalid_amounts_are_never_reinterpreted(text: str) -> None:
    with pytest.raises(ValueError):
        parse_currency_amount(text)


def test_aliases_and_saved_country_defaults() -> None:
    for alias, currency in CURRENCY_MAP.items():
        for text in (f"{alias.lower()} 10 - 3", f"10 - 3{alias}"):
            source, amount = parse_currency_input(text)
            assert source is currency
            assert amount.amount == 7 and amount.expression == "10-3"
    assert default_currency(None) is Currency.AUD
    assert default_currency(Country.FINLAND) is Currency.EUR
    assert default_currency(Country.SWITZERLAND) is Currency.CHF


@pytest.mark.parametrize("text", ["1AUD2", "10AUD+20", "kr10", "USD10EUR", "AUD10*2", "10", "uſd10", "10ſek"])
def test_currency_token_must_be_unambiguous_and_at_one_end(text: str) -> None:
    with pytest.raises(ValueError):
        parse_currency_input(text)


@pytest.mark.parametrize("rate", ["0", "-1", "NaN", "Infinity", "1e9999999", "1e-9999999"])
def test_rate_snapshot_rejects_invalid_rates(rate: str) -> None:
    invalid = {**_snapshot().euro_rates, Currency.AUD: Decimal(rate)}
    with pytest.raises(ValueError, match="invalid AUD rate"):
        CurrencyRateSnapshot(_MONDAY.date(), _MONDAY, CurrencyRateProvider.ECB, invalid)


def test_snapshot_rejects_untyped_currency_keys_and_floating_point_rates() -> None:
    sheet = _snapshot().euro_rates
    with pytest.raises(ValueError, match="configured currency keys"):
        CurrencyRateSnapshot(_MONDAY.date(), _MONDAY, CurrencyRateProvider.ECB, {
            currency.value: rate for currency, rate in sheet.items()
        })
    with pytest.raises(ValueError, match="invalid AUD rate"):
        CurrencyRateSnapshot(_MONDAY.date(), _MONDAY, CurrencyRateProvider.ECB, {**sheet, Currency.AUD: 2.0})


def test_snapshot_conversion_and_legacy_cache(tmp_path: Path) -> None:
    snapshot = _snapshot()
    path = tmp_path / "rates.json"
    raw = ReferenceRates(checked_for=None, snapshot=snapshot).model_dump(mode="json")
    write_json_object(path, raw["snapshot"])
    assert rates._read_cache(path) == ReferenceRates(checked_for=_MONDAY.date(), snapshot=snapshot)
    assert snapshot.convert(amount=Decimal(12), source=Currency.AUD, target=Currency.USD) == 6


def test_conversion_preserves_large_amounts_through_cross_rate_arithmetic() -> None:
    snapshot = _snapshot()
    amount = parse_currency_amount("100000000000000000000000000000+1").amount
    assert snapshot.convert(amount=amount, source=Currency.USD, target=Currency.CHF) == amount
    assert snapshot.convert(
        amount=amount, source=Currency.AUD, target=Currency.USD
    ) == Decimal("50000000000000000000000000000.5")


def test_future_cache_cannot_suppress_publications(tmp_path: Path) -> None:
    path = tmp_path / "rates.json"
    future = _snapshot(now=datetime(2099, 7, 27, 15, tzinfo=UTC))
    write_json_object(path, ReferenceRates(checked_for=future.as_of, snapshot=future).model_dump(mode="json"))
    assert rates._read_cache(path).snapshot is None


def test_remote_profile_cannot_overwrite_or_mistake_a_reservation_for_a_completed_refresh(tmp_path: Path) -> None:
    shared = tmp_path / "currency_rates.json"
    pending = ReferenceRates(checked_for=_MONDAY.date(), snapshot=_snapshot(age=3))
    final = ReferenceRates(checked_for=_MONDAY.date(), snapshot=_snapshot())
    write_json_object(shared, pending.model_dump(mode="json"))
    client = Mock(spec=AuthorityClient, timeout=2)
    client.get_json.return_value = {"data": final.model_dump(mode="json")}
    with (
        patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
        patch.object(config, "DATA_AUTHORITY_CACHE_DIR", tmp_path / "remote"),
        patch.object(config, "CURRENCY_RATE_SNAPSHOT", shared),
        patch("authority_service.authority_client", return_value=client),
        patch.object(rates, "datetime") as clock,
    ):
        clock.now.return_value = _MONDAY
        assert asyncio.run(conversion._reference_store().latest()) == final
        assert asyncio.run(conversion._reference_store().latest()) == final
        client.get_json.assert_called_once()
        assert rates._read_cache(shared) == pending


def test_cancelled_first_waiter_cannot_lose_the_days_rates(tmp_path: Path) -> None:
    path = tmp_path / "rates.json"
    store = CurrencyRateStore(path)

    async def exercise() -> None:
        started = asyncio.Event()
        finish = asyncio.Event()

        async def load(now: datetime) -> CurrencyRateSnapshot:
            started.set()
            await finish.wait()
            return _snapshot(now=now)

        with patch.object(rates, "_fetch_snapshot", side_effect=load) as provider:
            first = asyncio.create_task(store.latest())
            await asyncio.wait_for(started.wait(), timeout=3)
            assert store.refresh_required
            first.cancel()
            next_request = asyncio.create_task(store.latest())
            finish.set()
            with pytest.raises(asyncio.CancelledError):
                await first
            assert (await next_request).snapshot == _snapshot()
            assert not store.refresh_required
            assert (await CurrencyRateStore(path).latest()).snapshot == _snapshot()
            provider.assert_awaited_once()

    with patch.object(rates, "datetime") as clock, patch("authority_service.authority_client", return_value=None):
        clock.now.return_value = _MONDAY
        asyncio.run(exercise())


def test_publication_clock_handles_weekends_and_daylight_saving() -> None:
    friday = date(2026, 7, 24)
    for days in (1, 2):
        assert rates.publication_date(_MONDAY - timedelta(days=days)) == friday
    assert rates.publication_date(_MONDAY.replace(hour=14, minute=9)) == friday
    assert rates.publication_date(_MONDAY.replace(hour=14, minute=10)) == _MONDAY.date()
    winter = datetime(2026, 1, 12, 15, 9, tzinfo=UTC)
    assert rates.publication_date(winter) == date(2026, 1, 9)
    assert rates.publication_date(winter.replace(minute=10)) == winter.date()


def test_ecb_xml_parser_builds_a_complete_snapshot() -> None:
    xml = "".join(
        f'<Cube currency="{currency.name}" rate="{rate}" />'
        for currency, rate in _snapshot().euro_rates.items() if currency is not Currency.EUR
    )
    session = MagicMock(spec=aiohttp.ClientSession)
    response = session.get.return_value.__aenter__.return_value
    response.raise_for_status = Mock()
    response.read = AsyncMock(return_value=f'<Envelope><Cube time="2026-07-27">{xml}</Cube></Envelope>'.encode())
    assert asyncio.run(rates._fetch_ecb_snapshot(session, _MONDAY)) == _snapshot()


def test_frankfurter_requires_eur_and_every_configured_currency() -> None:
    session = MagicMock(spec=aiohttp.ClientSession)
    response = session.get.return_value.__aenter__.return_value
    response.raise_for_status = Mock()
    body = {"base": "EUR", "date": "2026-07-27", "rates": {c.name: 2 for c in Currency if c is not Currency.EUR}}
    response.read = AsyncMock(return_value=json.dumps(body).encode())
    snapshot = asyncio.run(rates._fetch_frankfurter_snapshot(session, _MONDAY))
    assert snapshot.provider is CurrencyRateProvider.FRANKFURTER
    assert snapshot.euro_rates[Currency.USD] == 2
    for invalid in ({"base": "USD"}, {"rates": {"AUD": 1}}):
        response.read.return_value = json.dumps({**body, **invalid}).encode()
        with pytest.raises(ValueError):
            asyncio.run(rates._fetch_frankfurter_snapshot(session, _MONDAY))


def test_concurrent_failure_and_restart_do_not_repeat_daily_requests(tmp_path: Path) -> None:
    path = tmp_path / "rates.json"
    store = CurrencyRateStore(path)
    old = _snapshot(now=_MONDAY - timedelta(days=60))
    write_json_object(path, ReferenceRates(checked_for=old.as_of, snapshot=old).model_dump(mode="json"))

    async def simultaneous() -> list[ReferenceRates]:
        return await asyncio.gather(*(store.latest() for _ in range(10)))

    with (
        patch.object(rates, "datetime") as clock,
        patch("authority_service.authority_client", return_value=None),
        patch.object(rates, "_fetch_ecb_snapshot", side_effect=TimeoutError) as ecb,
        patch.object(rates, "_fetch_frankfurter_snapshot", side_effect=aiohttp.ClientError) as backup,
    ):
        clock.now.return_value = _MONDAY
        assert all(item.snapshot == old for item in asyncio.run(simultaneous()))
        assert asyncio.run(CurrencyRateStore(path).latest()).snapshot == old
        ecb.assert_awaited_once()
        backup.assert_awaited_once()
        clock.now.return_value = _MONDAY + timedelta(days=1)
        assert asyncio.run(CurrencyRateStore(path).latest()).snapshot == old
        assert ecb.await_count == backup.await_count == 2


def test_reference_sources_in_order_and_no_weekend_fetch(tmp_path: Path) -> None:
    path = tmp_path / "rates.json"
    store = CurrencyRateStore(path)
    with (
        patch.object(rates, "datetime") as clock,
        patch("authority_service.authority_client", return_value=None),
        patch.object(rates, "_fetch_ecb_snapshot", side_effect=[ValueError("bad sheet"), _snapshot()]) as ecb,
        patch.object(rates, "_fetch_frankfurter_snapshot", return_value=_snapshot()) as other,
    ):
        clock.now.return_value = _MONDAY - timedelta(days=1)
        assert store.refresh_required
        assert asyncio.run(store.latest()).snapshot is None
        assert not store.refresh_required
        ecb.assert_not_awaited()
        clock.now.return_value = _MONDAY
        assert store.refresh_required
        assert asyncio.run(store.latest()).snapshot == _snapshot()
        assert asyncio.run(CurrencyRateStore(path).latest()).snapshot == _snapshot()
        ecb.assert_awaited_once()
        clock.now.return_value = _MONDAY + timedelta(days=1)
        asyncio.run(store.latest())
        assert ecb.await_count == 2
        other.assert_awaited_once()


def test_remote_can_still_collect_friday_rates_on_the_weekend(tmp_path: Path) -> None:
    friday = _MONDAY - timedelta(days=3)
    sheet = ReferenceRates(checked_for=friday.date(), snapshot=_snapshot(now=friday))
    client = Mock(spec=AuthorityClient, timeout=2)
    client.get_json.return_value = {"data": sheet.model_dump(mode="json")}
    store = CurrencyRateStore(tmp_path / "rates.json")
    with (
        patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
        patch("authority_service.authority_client", return_value=client),
        patch.object(rates, "datetime") as clock,
    ):
        clock.now.return_value = _MONDAY - timedelta(days=1)
        assert asyncio.run(store.latest()) == sheet
        assert not store.refresh_required
        client.get_json.assert_called_once()


def test_remote_uses_only_authority_then_its_local_copy_on_outage(tmp_path: Path) -> None:
    client = Mock(spec=AuthorityClient, timeout=2)
    sheet = ReferenceRates(checked_for=_MONDAY.date(), snapshot=_snapshot())
    client.get_json.return_value = {"data": sheet.model_dump(mode="json")}
    path = tmp_path / "rates.json"
    with (
        patch.object(rates, "datetime") as clock,
        patch("authority_service.authority_client", return_value=client),
        patch.object(rates, "_fetch_snapshot") as provider,
    ):
        clock.now.return_value = _MONDAY
        assert asyncio.run(CurrencyRateStore(path).latest()) == sheet
        assert asyncio.run(CurrencyRateStore(path).latest()) == sheet
        client.get_json.assert_called_once()
        clock.now.return_value = _MONDAY + timedelta(days=1)
        client.get_json.side_effect = ConnectionError()
        store = CurrencyRateStore(path)
        assert store.refresh_required
        assert asyncio.run(store.latest()) == asyncio.run(store.latest()) == sheet
        assert not store.refresh_required
        assert client.get_json.call_count == 2
        provider.assert_not_awaited()


def test_batch_and_fresh_single_pair_never_spend_quota() -> None:
    now = datetime.now(UTC)
    sheet = ReferenceRates(checked_for=now.date(), snapshot=_snapshot(now=now))
    with (
        patch.object(reference_rates, "latest", return_value=sheet) as lookup,
        patch("currency_conversion.fallback_rate") as backup,
    ):
        batch = asyncio.run(convert_currency(amount=Decimal(12), src=Currency.AUD))
        lookup.assert_awaited_once()
        assert batch is not None and set(batch.amounts) == set(Currency)
        assert batch.amounts[Currency.AUD] == 12
        assert batch.amounts[Currency.USD] == 6
        pair = asyncio.run(convert_currency(amount=Decimal(12), src=Currency.AUD, dst=Currency.USD, use_backup=True))
        assert pair is not None and pair.amounts == {Currency.USD: Decimal(6)}
        backup.assert_not_awaited()


def test_same_currency_needs_no_reference_or_backup_call() -> None:
    with patch.object(reference_rates, "latest") as lookup, patch("currency_conversion.fallback_rate") as backup:
        result = asyncio.run(convert_currency(amount=Decimal(5), src=Currency.AUD, dst=Currency.AUD))
        assert result is not None and result.amounts == {Currency.AUD: Decimal(5)}
        with pytest.raises(ValueError, match="different target"):
            asyncio.run(convert_currency(amount=Decimal(5), src=Currency.AUD, dst=Currency.AUD, use_backup=True))
        lookup.assert_not_awaited()
        backup.assert_not_awaited()
