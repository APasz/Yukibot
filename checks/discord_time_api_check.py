"""Guest access, deterministic calculation and compatibility with Settings and chat."""

from datetime import datetime
from unittest.mock import patch

import pytest
from fastapi import FastAPI

from checks.user_settings_frontend_check import SettingsFixture
from checks.user_settings_frontend_check import settings as settings
from discord_time import MAX_TIME_INPUT_LENGTH, ROUNDING_LABELS, TimestampStyle
from web_api.browser import DISCORD_TIME_PREFIX, MAX_BROWSER_JSON_BYTES
from web_api.discord_time_routes import create_discord_time_router

_CONFIG = f"{DISCORD_TIME_PREFIX}/config"
_CALCULATE = f"{DISCORD_TIME_PREFIX}/calculate"
_GUEST = {"x-test-level": "guest"}
_REQUEST = {"mode": "relative", "value": "1d", "timezone_name": "Australia/Melbourne"}


@pytest.fixture
def calculator(settings: SettingsFixture) -> SettingsFixture:
    client, _, service, _ = settings
    assert isinstance(client.app, FastAPI)
    client.app.include_router(create_discord_time_router(service))
    return settings


def test_calculator_access_and_limits(calculator: SettingsFixture) -> None:
    client, *_ = calculator
    assert client.get(_CONFIG).status_code == 401
    assert client.post(_CALCULATE, json=_REQUEST).status_code == 401
    foreign = {**_GUEST, "origin": "https://other.test"}
    assert client.post(_CALCULATE, headers=foreign, json=_REQUEST).status_code == 403
    assert client.post(_CALCULATE, headers=_GUEST, content=b" " * (MAX_BROWSER_JSON_BYTES + 1)).status_code == 413


def test_config_and_both_modes_use_the_same_settings_and_chat_styles(calculator: SettingsFixture) -> None:
    client, store, service, _ = calculator
    before = store.get(user_id=42)
    response = client.get(_CONFIG, headers=_GUEST)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    config = response.json()
    assert config["profile"]["values"] == before.model_dump(mode="json")
    assert config["profile"]["revision"]
    assert config["max_input_length"] == MAX_TIME_INPUT_LENGTH
    assert config["rounding_units"] == ROUNDING_LABELS
    assert [item["style"] for item in config["formats"]] == list(TimestampStyle)
    with (
        patch.object(store, "get", side_effect=AssertionError("unexpected settings read")),
        patch.object(store, "set", side_effect=AssertionError("unexpected settings write")),
    ):
        payload = {**_REQUEST, "reference": "2026-10-03T09:00:00+10:00", "rounding_unit": "H"}
        response = client.post(_CALCULATE, json=payload, headers=_GUEST)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        result = response.json()
        assert result["local_time"] == "2026-10-04T09:00:00+11:00"
        assert result["timezone_name"] == "Australia/Melbourne"
        assert result["epoch"] == datetime.fromisoformat(result["local_time"]).timestamp()
        assert result["tokens"] == {style: style.token(result["epoch"]) for style in TimestampStyle}
        for style, token in result["tokens"].items():
            assert f'data-mod-chat-time-style="{style}"' in service._chat_markup_html(token)
        payload = {**_REQUEST, "mode": "exact", "value": "2026-10-04T09:00+11:00"}
        exact = client.post(_CALCULATE, json=payload, headers=_GUEST).json()
        assert exact["timezone_name"] == "UTC+11:00"
        assert exact["tokens"] == result["tokens"]
    assert store.get(user_id=42, refresh=True) == before


def test_reference_can_be_reused_for_rounding_without_drift(calculator: SettingsFixture) -> None:
    client, *_ = calculator
    result = client.post(_CALCULATE, json=_REQUEST, headers=_GUEST).json()
    replay = {**_REQUEST, "reference": result["reference"]}
    assert result == client.post(_CALCULATE, json=replay, headers=_GUEST).json()


@pytest.mark.parametrize("changes", [
    {"value": "_"}, {"value": "999999999999h"}, {"value": "0"}, {"value": "1" * (MAX_TIME_INPUT_LENGTH + 1)},
    {"mode": "auto"}, {"mode": "exact", "value": "2h"}, {"timezone_name": "Fake/City"},
    {"rounding_unit": "quarter"}, {"reference": "2026-03-02T01:00"}, {"reference": 0}, {"reference": "1234"},
    {"user_id": 42},
])
def test_invalid_calculation_returns_a_private_validation_error(
    calculator: SettingsFixture, changes: dict[str, object],
) -> None:
    client, *_ = calculator
    response = client.post(_CALCULATE, json={**_REQUEST, **changes}, headers=_GUEST)
    assert response.status_code == 422
    assert response.headers["cache-control"] == "no-store"
    assert '"input":' not in response.text


def test_ambiguous_time_shows_both_choices(calculator: SettingsFixture) -> None:
    client, *_ = calculator
    payload = {**_REQUEST, "mode": "exact", "value": "2026-04-05T02:30"}
    response = client.post(_CALCULATE, json=payload, headers=_GUEST)
    assert response.status_code == 422
    assert "+11:00 or +10:00" in response.json()["detail"]


def test_historical_local_time_and_epoch_represent_the_same_instant(calculator: SettingsFixture) -> None:
    client, *_ = calculator
    payload = {**_REQUEST, "mode": "exact", "value": "1800-01-01"}
    result = client.post(_CALCULATE, json=payload, headers=_GUEST).json()
    assert datetime.fromisoformat(result["local_time"]).timestamp() == result["epoch"]
