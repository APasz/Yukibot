"""Authenticated measurement catalogue, calculations and account settings."""

from unittest.mock import patch

import pytest
from fastapi import FastAPI

from checks.user_settings_frontend_check import SettingsFixture, settings as settings
from unit_amounts import (
    DEFAULT_SIGNIFICANT_FIGURES,
    MAX_SIGNIFICANT_FIGURES,
    MAX_UNIT_EXPONENT,
    MAX_UNIT_EXPRESSION_LENGTH,
)
from unit_definitions import MAX_UNITS_PER_CATEGORY, UnitCategory, units_for_category
from web_api.browser import MAX_BROWSER_JSON_BYTES, UNITS_PREFIX
from web_api.unit_routes import create_unit_router

_CONFIG = f"{UNITS_PREFIX}/config"
_CALCULATE = f"{UNITS_PREFIX}/calculate"
_GUEST = {"x-test-level": "guest"}
_REQUEST = {"category": "length", "source": "m", "amount": "2*(3+2)+20%"}


@pytest.fixture
def calculator(settings: SettingsFixture) -> SettingsFixture:
    client, _, service, _ = settings
    assert isinstance(client.app, FastAPI)
    client.app.include_router(create_unit_router(service))
    return settings


def test_calculator_access_and_limits(calculator: SettingsFixture) -> None:
    client, *_ = calculator
    assert client.get(_CONFIG).status_code == 401
    assert client.post(_CALCULATE, json=_REQUEST).status_code == 401
    foreign = {**_GUEST, "origin": "https://other.test"}
    assert client.post(_CALCULATE, headers=foreign, json=_REQUEST).status_code == 403
    assert client.post(_CALCULATE, headers=_GUEST, content=b" " * (MAX_BROWSER_JSON_BYTES + 1)).status_code == 413


def test_configuration_matches_calculation_order_and_defaults(calculator: SettingsFixture) -> None:
    client, store, *_ = calculator
    response = client.get(_CONFIG, headers=_GUEST)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    config = response.json()
    assert config["profile"]["values"] == store.get(user_id=42).model_dump(mode="json")
    assert config["default_category"] == "length"
    assert config["default_amount"] == "1"
    assert config["default_significant_figures"] == DEFAULT_SIGNIFICANT_FIGURES
    assert config["max_significant_figures"] == MAX_SIGNIFICANT_FIGURES
    assert config["max_expression_length"] == MAX_UNIT_EXPRESSION_LENGTH
    assert config["max_exponent"] == MAX_UNIT_EXPONENT
    assert [item["category"] for item in config["categories"]] == list(UnitCategory)
    for option in config["categories"]:
        category = UnitCategory(option["category"])
        assert option["default_source"] == category.default_source
        assert all(config["systems"][unit["system"]] for unit in option["units"])
        codes = [unit["code"] for unit in option["units"]]
        assert codes == [unit.code for unit in units_for_category(category)]
        payload = {**_REQUEST, "category": category, "source": category.default_source}
        result = client.post(_CALCULATE, headers=_GUEST, json=payload)
        assert result.status_code == 200
        assert [row["code"] for row in result.json()["rows"]] == codes


def test_calculation_is_stateless_and_retains_copy_precision(calculator: SettingsFixture) -> None:
    client, store, *_ = calculator
    with (
        patch.object(store, "get", side_effect=AssertionError("unexpected settings read")),
        patch.object(store, "set", side_effect=AssertionError("unexpected settings write")),
    ):
        response = client.post(_CALCULATE, headers=_GUEST, json={**_REQUEST, "significant_figures": 4})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    result = response.json()
    assert result["total"] == "12"
    rows = {row["code"]: row for row in result["rows"]}
    assert rows["m"]["copy_value"] == "12"
    assert rows["ft"]["amount"] == "39.37"
    assert rows["ft"]["copy_value"].startswith("39.37007874015748")


def test_zero_fuel_consumption_has_infinite_economy(calculator: SettingsFixture) -> None:
    payload = {"category": "fuel_economy", "source": "l_100km", "amount": "0"}
    response = calculator[0].post(_CALCULATE, headers=_GUEST, json=payload)
    assert response.status_code == 200
    rows = {row["code"]: row for row in response.json()["rows"]}
    assert rows["us_mpg"] == {"code": "us_mpg", "amount": "∞", "copy_value": None}
    assert rows["us_gal_100mi"]["copy_value"] == "0"


@pytest.mark.parametrize(
    ("category", "source", "expression", "target", "display", "copy"),
    [
        ("temperature", "f", "32 + 9e-100", "c", "5e-100", "5e-100"),
        ("length", "km", "1e300", "m", "1e+303", "1e+303"),
        ("length", "m", "1e-300", "km", "1e-303", "1e-303"),
        ("length", "km", "1.2340e-10", "m", "1.234e-7", "1.2340e-7"),
    ],
)
def test_small_offsets_and_large_finite_results_remain_copyable(
    calculator: SettingsFixture,
    category: str,
    source: str,
    expression: str,
    target: str,
    display: str,
    copy: str,
) -> None:
    payload = {"category": category, "source": source, "amount": expression}
    response = calculator[0].post(_CALCULATE, headers=_GUEST, json=payload)
    assert response.status_code == 200
    row = next(row for row in response.json()["rows"] if row["code"] == target)
    assert row == {"code": target, "amount": display, "copy_value": copy}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("category", "undefined"),
        ("source", "kg"),
        ("source", ""),
        ("source", 0),
        ("amount", 1),
        ("amount", None),
        ("amount", "1/0"),
        ("amount", "1,234"),
        ("amount", "1e999999"),
        ("amount", f"1.01e{MAX_UNIT_EXPONENT}"),
        ("amount", "1" * (MAX_UNIT_EXPRESSION_LENGTH + 1)),
        ("significant_figures", True),
        ("significant_figures", 0),
        ("significant_figures", MAX_SIGNIFICANT_FIGURES + 1),
        ("user_id", 42),
    ],
)
def test_validation_reports_the_field_without_the_request_body(
    calculator: SettingsFixture,
    field: str,
    value: object,
) -> None:
    response = calculator[0].post(_CALCULATE, headers=_GUEST, json={**_REQUEST, field: value})
    assert response.status_code == 422
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["detail"][0]["loc"][-1] == field
    assert '"input":' not in response.text


def test_preferences_are_revision_checked_and_scoped_to_the_account(calculator: SettingsFixture) -> None:
    client, *_ = calculator
    original = client.get(_CONFIG, headers=_GUEST).json()["profile"]
    preferences = {
        "significant_figures": 11,
        "categories": [
            {"category": "length", "source": "mi", "pinned": ["ft", "m", "mi"]},
            {"category": "volume", "source": "au_cup", "pinned": ["ml"]},
        ],
    }
    values = {**original["values"], "unit_converter": preferences}
    updated = client.put("/api/user-settings", headers=_GUEST, json={**original, "values": values})
    assert updated.status_code == 200
    assert client.get(_CONFIG, headers=_GUEST).json()["profile"]["values"] == values
    assert client.put("/api/user-settings", headers=_GUEST, json=original).status_code == 409
    other = client.get(_CONFIG, headers={**_GUEST, "x-test-user": "7"}).json()["profile"]
    assert other["values"]["unit_converter"] == original["values"]["unit_converter"]


@pytest.mark.parametrize(
    "categories",
    [
        [{"category": "mass", "source": "m"}],
        [{"category": "length", "pinned": ["mi", "mi"]}],
        [{"category": "length", "pinned": ["m"] * (MAX_UNITS_PER_CATEGORY + 1)}],
        [{"category": "mass", "pinned": ["km"]}],
        [{"category": "length"}, {"category": "length"}],
    ],
)
def test_invalid_preferences_cannot_replace_saved_settings(
    calculator: SettingsFixture,
    categories: list[dict[str, object]],
) -> None:
    client, *_ = calculator
    original = client.get(_CONFIG, headers=_GUEST).json()["profile"]
    values = {**original["values"], "unit_converter": {"categories": categories}}
    rejected = client.put("/api/user-settings", headers=_GUEST, json={**original, "values": values})
    assert rejected.status_code == 422
    assert client.get(_CONFIG, headers=_GUEST).json()["profile"] == original
