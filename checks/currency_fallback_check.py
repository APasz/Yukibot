"""Shared backup quotes, UTC accounting and the authenticated currency authority."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import aiohttp
import pytest
import requests

import config
import currency_fallback as fallback
import currency_rates as rates
from _authority import AuthorityClient
from _authority_server import AuthorityServer
from currency_conversion import convert_currency, reference_rates
from currency_definitions import Currency
from currency_fallback import CurrencyPair, FallbackFailure, FallbackRate, fallback_rate
from currency_rates import CurrencyRateProvider, CurrencyRateSnapshot, ReferenceRates
from identity import Name_Cache

_PAIR = CurrencyPair(source=Currency.AUD, target=Currency.USD)
_SECOND = CurrencyPair(source=Currency.CHF, target=Currency.GBP)
_THIRD = CurrencyPair(source=Currency.EUR, target=Currency.SEK)


@pytest.fixture
def budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "currency" / "fallback.json"
    monkeypatch.setattr(config, "CURRENCY_FALLBACK_STATE", path)
    monkeypatch.setattr(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.LOCAL)
    monkeypatch.setattr(config, "EXR_TOK", "test-secret")
    return path


def _quote(pair: CurrencyPair, token: str, now: datetime) -> FallbackRate:
    assert token == "test-secret"
    return FallbackRate(pair=pair, value=Decimal("0.625"), as_of=now.date(), fetched_at=now)


def test_concurrent_calls_reserve_once_per_quote_and_respect_the_shared_budget(budget: Path) -> None:
    async def exercise() -> None:
        results = await asyncio.gather(*(fallback_rate(_PAIR) for _ in range(6)))
        assert isinstance(results[0], FallbackRate)
        assert len(set(results)) == 1
        assert isinstance(await fallback_rate(_SECOND), FallbackRate)
        assert await fallback_rate(_THIRD) is FallbackFailure.EXHAUSTED
        assert await fallback_rate(_PAIR) == results[0]
        reverse = await fallback_rate(CurrencyPair(source=_PAIR.target, target=_PAIR.source))
        assert isinstance(reverse, FallbackRate)
        assert reverse.value == Decimal("1.6")

    with patch.object(fallback, "_fetch_rate", side_effect=_quote) as provider:
        asyncio.run(exercise())
        assert provider.call_count == 2
        assert "test-secret" not in budget.read_text()


def test_utc_reset_does_not_expire_cached_quotes_early(budget: Path) -> None:
    now = datetime(2026, 7, 27, 23, 59, tzinfo=UTC)
    with (
        patch.object(fallback, "datetime") as clock,
        patch.object(fallback, "_fetch_rate", side_effect=_quote) as provider,
    ):
        clock.now.return_value = now
        first = asyncio.run(fallback_rate(_PAIR))
        assert isinstance(first, FallbackRate)
        assert isinstance(asyncio.run(fallback_rate(_SECOND)), FallbackRate)
        clock.now.return_value = now + timedelta(minutes=1)
        assert asyncio.run(fallback_rate(_PAIR)) == first
        assert isinstance(asyncio.run(fallback_rate(_THIRD)), FallbackRate)
        assert provider.call_count == 3
        clock.now.return_value = now + timedelta(days=1)
        assert asyncio.run(fallback_rate(_PAIR)) != first
        assert provider.call_count == 4


def test_missing_key_or_corrupt_quota_never_contacts_provider(budget: Path) -> None:
    with patch.object(fallback, "_fetch_rate") as provider:
        with patch.object(config, "EXR_TOK", None):
            assert asyncio.run(fallback_rate(_PAIR)) is FallbackFailure.DISABLED
        assert not budget.exists()
        budget.write_text("invalid")
        assert asyncio.run(fallback_rate(_PAIR)) is FallbackFailure.UNAVAILABLE
        assert budget.read_text() == "invalid"
        provider.assert_not_called()


def test_failed_requests_still_spend_quota_without_logging_provider_secrets(
    budget: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    with patch.object(fallback, "_fetch_rate", side_effect=requests.Timeout("url?access_key=test-secret")):
        for pair in (_PAIR, _SECOND):
            assert asyncio.run(fallback_rate(pair)) is FallbackFailure.UNAVAILABLE
        assert asyncio.run(fallback_rate(_THIRD)) is FallbackFailure.EXHAUSTED
        assert "test-secret" not in caplog.text


def test_simultaneous_failed_quotes_consume_only_one_attempt(budget: Path) -> None:
    async def exercise() -> None:
        reverse = CurrencyPair(source=_PAIR.target, target=_PAIR.source)
        results = await asyncio.gather(fallback_rate(_PAIR), fallback_rate(reverse), fallback_rate(_PAIR))
        assert results == [FallbackFailure.UNAVAILABLE] * 3

    with patch.object(fallback, "_fetch_rate", side_effect=requests.Timeout) as provider:
        asyncio.run(exercise())
        provider.assert_called_once()
    assert fallback._Budget.model_validate_json(budget.read_bytes()).calls == 1


@pytest.mark.parametrize("value", [0, -1, "Infinity", "NaN", "1e9999999", True, None])
def test_invalid_provider_results_are_not_cached(budget: Path, value: object) -> None:
    response = MagicMock()
    response.__enter__.return_value.json.return_value = {"success": True, "result": value}
    with patch("currency_fallback.requests.get", return_value=response) as request:
        assert asyncio.run(fallback_rate(_PAIR)) is FallbackFailure.UNAVAILABLE
        assert request.call_args.kwargs["params"]["amount"] == "1"
        assert fallback._Budget.model_validate_json(budget.read_bytes()).quotes == ()


@pytest.mark.parametrize("metadata", [
    {"query": {"from": "CHF", "to": "USD", "amount": 1}},
    {"query": {"from": "AUD", "to": "USD", "amount": 2}},
    {"date": "2099-12-25"},
])
def test_provider_reply_must_match_the_requested_unit_quote(budget: Path, metadata: dict[str, object]) -> None:
    response = MagicMock()
    response.__enter__.return_value.json.return_value = {"success": True, "result": "0.625", **metadata}
    with patch("currency_fallback.requests.get", return_value=response):
        assert asyncio.run(fallback_rate(_PAIR)) is FallbackFailure.UNAVAILABLE
    assert fallback._Budget.model_validate_json(budget.read_bytes()).quotes == ()


def test_expired_authority_quote_is_not_used_or_retried_locally(budget: Path) -> None:
    client = Mock(spec=AuthorityClient, timeout=2)
    quote = _quote(_PAIR, "test-secret", datetime.now(UTC) - timedelta(days=1))
    client.post_json.return_value = {"data": quote.model_dump(mode="json")}
    with patch("authority_service.authority_client", return_value=client):
        assert asyncio.run(fallback_rate(_PAIR)) is FallbackFailure.UNAVAILABLE
        assert not budget.exists()


def test_disconnected_remote_cannot_use_a_private_quota(budget: Path) -> None:
    client = Mock(spec=AuthorityClient, timeout=2)
    client.post_json.side_effect = requests.ConnectionError()
    with (
        patch("authority_service.authority_client", return_value=client),
        patch.object(fallback, "_fetch_rate") as provider,
    ):
        assert asyncio.run(fallback_rate(_PAIR)) is FallbackFailure.UNAVAILABLE
        client.post_json.assert_called_once()
        provider.assert_not_called()
        assert not budget.exists()


def test_stale_sheet_requires_explicit_pair_opt_in_and_reuses_unit_rate(budget: Path) -> None:
    now = datetime.now(UTC)
    snapshot = CurrencyRateSnapshot(
        now.date() - timedelta(days=7), now, CurrencyRateProvider.ECB, {currency: Decimal(1) for currency in Currency}
    )
    sheet = ReferenceRates(checked_for=now.date(), snapshot=snapshot)
    with (
        patch.object(reference_rates, "latest", return_value=sheet),
        patch.object(fallback, "_fetch_rate", side_effect=_quote) as provider,
    ):
        for amount, backup in ((5, False), (10, True), (20, True)):
            result = asyncio.run(convert_currency(
                amount=Decimal(amount), src=_PAIR.source, dst=_PAIR.target, use_backup=backup,
            ))
            assert result is not None
            assert result.is_stale is not backup
            assert result.amounts[_PAIR.target] == amount * (Decimal("0.625") if backup else Decimal(1))
        provider.assert_called_once()


def test_authority_serves_one_budget_to_local_and_remote_clients(budget: Path) -> None:
    async def exercise() -> None:
        server = AuthorityServer(Mock(spec=Name_Cache))
        try:
            assert await server.start()
            assert server._runner is not None
            url = f"http://127.0.0.1:{server._runner.addresses[0][1]}"
            client = AuthorityClient(url, "currency-test", timeout=2)
            async with aiohttp.ClientSession() as session:
                async with session.get(url + rates.REFERENCE_RATES_PATH) as response:
                    assert response.status == 401
                async with session.post(url + fallback.CURRENCY_RATE_PATH) as response:
                    assert response.status == 401
                now = datetime.now(UTC)
                fresh = CurrencyRateSnapshot(
                    now.date(), now, CurrencyRateProvider.ECB, {currency: Decimal(1) for currency in Currency}
                )
                with patch.object(reference_rates, "latest", return_value=ReferenceRates(
                    checked_for=now.date(), snapshot=fresh
                )):
                    async with session.post(
                        url + fallback.CURRENCY_RATE_PATH, json=_PAIR.model_dump(mode="json"),
                        headers={"Authorization": "Bearer currency-test"},
                    ) as response:
                        assert response.status == 409
                    assert not budget.exists()
                for body in ({"source": "AUD", "target": "AUD"}, {"source": "BAD", "target": "GBP"}, {}):
                    async with session.post(
                        url + fallback.CURRENCY_RATE_PATH, json=body, headers={"Authorization": "Bearer currency-test"}
                    ) as response:
                        assert response.status == 400
            assert await asyncio.to_thread(rates._remote_rates, client) == empty
            local = await fallback_rate(_PAIR)
            assert isinstance(local, FallbackRate)
            assert await asyncio.to_thread(fallback._remote_rate, client, _PAIR) == local
            assert isinstance(await asyncio.to_thread(fallback._remote_rate, client, _SECOND), FallbackRate)
            assert await asyncio.to_thread(fallback._remote_rate, client, _THIRD) is FallbackFailure.EXHAUSTED
        finally:
            await server.stop()

    empty = ReferenceRates(checked_for=None, snapshot=None)
    with (
        patch.dict(vars(config), {
            "DATA_AUTHORITY_SERVER_ENABLED": True,
            "DATA_AUTHORITY_ENDPOINT": config.AuthorityEndpoint(scheme="http", host="127.0.0.1", port=80),
            "DATA_AUTHORITY_SERVER_BINDING": config.AuthorityServerBinding(host="127.0.0.1", port=0),
            "DATA_AUTHORITY_TOKEN": "currency-test",
        }),
        patch.object(reference_rates, "latest", return_value=empty),
        patch.object(fallback, "_fetch_rate", side_effect=_quote) as provider,
    ):
        asyncio.run(exercise())
        assert provider.call_count == 2
