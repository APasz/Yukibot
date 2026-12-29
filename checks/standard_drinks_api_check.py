"""Browser contract and guest access for the standard-drink calculator."""

from collections.abc import Iterator
from decimal import Decimal
from threading import get_ident
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from _security import Power_Level
from country import Country
from mod_web_auth import ModWebUser
from standard_drinks import MAX_DRINK_EXPRESSION_LENGTH, MAX_DRINK_ROWS, standard_drink_units
from user_preferences import ModWebUserSettings
from web_api.browser import MAX_BROWSER_JSON_BYTES, BrowserBodyLimitMiddleware
from web_api.standard_drinks_routes import create_standard_drinks_router
from web_dash.service import ModWebService

_CONFIG = "/api/standard-drinks/config"
_CALCULATE = "/api/standard-drinks/calculate"
_COUNT = {"kind": "standard_drinks", "from_unit": "CH", "amount": "1+1"}
_CALCULATION = {"display_unit": "CH", "rows": [_COUNT]}
_DRINK = {"kind": "beverage", "volume_millilitres": "330", "alcohol_by_volume_percent": "5.5"}


@pytest.fixture
def calculator() -> Iterator[TestClient]:
    service = ModWebService()

    def viewer(*, request: Request, required_level: Power_Level) -> ModWebUser:
        assert get_ident() != loop_thread, "A cold session may require a disk read"
        assert required_level is Power_Level.guest
        if "x-test-guest" not in request.headers:
            raise HTTPException(401, "Sign in required.")
        return ModWebUser(42, "Finch", None, None)

    def settings(*, user_id: int, refresh: bool) -> ModWebUserSettings:
        assert get_ident() != loop_thread
        assert user_id == 42 and refresh
        return ModWebUserSettings(country=Country.SWITZERLAND)

    app = FastAPI()
    app.add_middleware(BrowserBodyLimitMiddleware)
    app.include_router(create_standard_drinks_router(service))
    with (
        patch.object(service, "_require_http_user", side_effect=viewer),
        patch.object(service._backend, "user_settings_for", side_effect=settings) as preferences,
        TestClient(app, headers={"x-test-guest": "1"}) as client,
    ):
        assert client.portal is not None
        loop_thread = client.portal.call(get_ident)
        yield client
        assert preferences.call_count <= 1


def test_config_exposes_local_unit_and_definition_metadata(calculator: TestClient) -> None:
    response = calculator.get(_CONFIG)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["default_unit"] == "CH"
    assert data["profile"]["values"]["pinned_drink_units"] == ["AU", "UK", "FI", "CH"]
    assert data["max_rows"] == MAX_DRINK_ROWS
    assert data["max_expression_length"] == MAX_DRINK_EXPRESSION_LENGTH
    definitions = {item["unit"]: item for item in data["definitions"]}
    assert tuple(definitions) == standard_drink_units()
    assert definitions["UK"]["country"] == "GB"
    assert definitions["CH"]["is_convertible"] and definitions["CH"]["kind"] == "range"
    assert definitions["CH"]["country_name"] == "Switzerland"
    assert definitions["JP"]["kind"] == "estimate" and definitions["JP"]["source_url"].startswith("https://")
    assert not definitions["BE"]["is_convertible"] and definitions["BE"]["minimum_grams"] is None


def test_calculation_returns_unrounded_strings_without_resending_definitions(calculator: TestClient) -> None:
    response = calculator.post(_CALCULATE, json=_CALCULATION)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    result = response.json()
    assert result["final_volume_millilitres"] is None
    assert result["mix_abv_percent"] is None
    assert result["pure_alcohol_grams"] == {"minimum": "20", "maximum": "24"}
    assert result["rows"] == [{"pure_alcohol_grams": result["pure_alcohol_grams"], "amount": {"minimum": "2", "maximum": "2"}}]
    assert all(set(item) == {"unit", "amount"} for item in result["equivalents"])
    amounts = {item["unit"]: item["amount"] for item in result["equivalents"]}
    assert amounts["CH"] == {"minimum": "2", "maximum": "2"}
    assert amounts["US"]["minimum"] == str(Decimal(20) / 14)
    assert amounts["BE"] is None


def test_mixed_calculation_returns_the_breakdown_in_display_units(calculator: TestClient) -> None:
    response = calculator.post(_CALCULATE, json={"display_unit": "AU", "rows": [_COUNT, _DRINK]})
    assert response.status_code == 200
    result = response.json()
    assert result["rows"][0]["amount"] == {"minimum": "2", "maximum": "2.4"}
    assert Decimal(result["rows"][1]["amount"]["minimum"]) == Decimal("1.432035")
    total = result["pure_alcohol_grams"]
    assert Decimal(total["minimum"]) == Decimal("34.32035")
    assert Decimal(total["maximum"]) == Decimal("38.32035")
    assert result["final_volume_millilitres"] is None


def test_auto_volume_includes_zero_abv_mixers_and_accepts_an_override(calculator: TestClient) -> None:
    lemonade = {**_DRINK, "volume_millilitres": "170", "alcohol_by_volume_percent": "0"}
    payload = {"display_unit": "FI", "rows": [_DRINK, lemonade]}
    result = calculator.post(_CALCULATE, json=payload).json()
    assert result["final_volume_millilitres"] == "500"
    assert Decimal(result["mix_abv_percent"]["minimum"]) == Decimal("3.63")
    diluted = calculator.post(_CALCULATE, json={**payload, "final_volume_millilitres": "2x500"}).json()
    assert Decimal(diluted["mix_abv_percent"]["maximum"]) == Decimal("1.815")
    assert result["equivalents"] == diluted["equivalents"]
    empty = calculator.post(_CALCULATE, json={**payload, "rows": [{**_DRINK, "volume_millilitres": "0"}]}).json()
    assert empty["mix_abv_percent"] is None


@pytest.mark.parametrize("volume", ["0.0000001", "330.0000000000000000000000002"])
def test_auto_volume_is_editable_and_preserves_abv(calculator: TestClient, volume: str) -> None:
    drink = {**_DRINK, "volume_millilitres": volume, "alcohol_by_volume_percent": "5.125"}
    result = calculator.post(_CALCULATE, json={"display_unit": "AU", "rows": [drink]}).json()
    assert result["final_volume_millilitres"] == volume
    assert result["mix_abv_percent"] == {"minimum": "5.125", "maximum": "5.125"}


def test_mix_abv_uses_both_unrounded_bounds(calculator: TestClient) -> None:
    result = calculator.post(_CALCULATE, json={**_CALCULATION, "final_volume_millilitres": "330+170"}).json()
    assert result["mix_abv_percent"] == {
        "minimum": str(Decimal(2000) / Decimal("394.5")),
        "maximum": str(Decimal(2400) / Decimal("394.5")),
    }


@pytest.mark.parametrize("volume", ["0", "-1", "10", "30", "500+", "1" * (MAX_DRINK_EXPRESSION_LENGTH + 1)])
def test_final_volume_errors_identify_the_field(calculator: TestClient, volume: str) -> None:
    response = calculator.post(_CALCULATE, json={**_CALCULATION, "final_volume_millilitres": volume})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "final_volume_millilitres"]


def test_rejects_cross_origin_oversized_and_anonymous_requests(calculator: TestClient) -> None:
    assert calculator.post(_CALCULATE, headers={"origin": "https://other.test"}, json=_CALCULATION).status_code == 403
    assert calculator.post(_CALCULATE, content=b" " * (MAX_BROWSER_JSON_BYTES + 1)).status_code == 413
    del calculator.headers["x-test-guest"]
    assert calculator.get(_CONFIG).status_code == 401
    assert calculator.post(_CALCULATE, json=_CALCULATION).status_code == 401


def test_checks_access_before_validating_expressions(calculator: TestClient) -> None:
    invalid = {**_CALCULATION, "rows": [{**_COUNT, "amount": "1+"}]}
    assert calculator.post(_CALCULATE, headers={"origin": "https://other.test"}, json=invalid).status_code == 403
    del calculator.headers["x-test-guest"]
    assert calculator.post(_CALCULATE, json=invalid).status_code == 401


def test_limits_rows_before_individual_validation(calculator: TestClient) -> None:
    response = calculator.post(_CALCULATE, json={**_CALCULATION, "rows": [{}] * (MAX_DRINK_ROWS + 1)})
    assert response.status_code == 422
    issues = response.json()["detail"]
    assert len(issues) == 1 and issues[0]["loc"] == ["body", "rows"]
    assert str(MAX_DRINK_ROWS) in issues[0]["msg"]
    accepted = calculator.post(_CALCULATE, json={**_CALCULATION, "rows": [_COUNT] * MAX_DRINK_ROWS})
    assert accepted.status_code == 200
    assert len(accepted.json()["rows"]) == MAX_DRINK_ROWS


@pytest.mark.parametrize("payload", [
    {**_CALCULATION, "display_unit": "BE"},
    {**_CALCULATION, "display_unit": "ZZ"},
    {**_CALCULATION, "display_unit": "U\u017f"},  # Unicode long s uppercases to ASCII S.
    {**_CALCULATION, "extra": 0},
    {**_CALCULATION, "rows": []},
    {**_CALCULATION, "rows": [_DRINK] * (MAX_DRINK_ROWS + 1)},
    *({**_CALCULATION, "rows": [row]} for row in (
        {**_COUNT, "kind": "invalid"},
        {**_COUNT, "from_unit": "BE"},
        {**_COUNT, "from_unit": "ZZ"},
        {**_COUNT, "amount": True},
        {**_COUNT, "amount": "1 / 2"},
        {**_COUNT, "amount": "1" * (MAX_DRINK_EXPRESSION_LENGTH + 1)},
        {**_COUNT, "volume_millilitres": "330"},
        {**_DRINK, "volume_millilitres": 330},
        {**_DRINK, "amount": "1"},
    )),
])
def test_invalid_requests_are_bounded_and_report_validation_errors(
    calculator: TestClient, payload: dict[str, object],
) -> None:
    response = calculator.post(_CALCULATE, json=payload)
    assert response.status_code == 422
    assert response.headers["cache-control"] == "no-store"
    for issue in response.json()["detail"]:
        assert set(issue) == {"loc", "msg", "type"}


@pytest.mark.parametrize("abv", ["101", "100.00000000000000000000000001", "100 + 0." + "0" * 50 + "1"])
def test_invalid_beverage_identifies_row_and_field(calculator: TestClient, abv: str) -> None:
    response = calculator.post(_CALCULATE, json={
        "display_unit": "CH",
        "rows": [_COUNT, {**_DRINK, "alcohol_by_volume_percent": abv}],
    })
    assert response.status_code == 422
    issue = response.json()["detail"][0]
    assert issue["loc"] == ["body", "rows", 1, "beverage", "alcohol_by_volume_percent"]
    assert issue["msg"].endswith("ABV cannot exceed 100%.")
