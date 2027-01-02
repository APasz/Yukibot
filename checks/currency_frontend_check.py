"""Browser comparisons, account pins and explicitly requested backup quotes."""

import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from playwright.sync_api import expect

import currency_conversion as conversion
from checks.browser_layout import touch_at
from checks.user_settings_helpers import SettingsFixture
from checks.user_settings_helpers import settings as settings
from checks.utility_browser import check_expression_limit, guest_page
from country import Country
from currency_amounts import MAX_CURRENCY_EXPRESSION_LENGTH
from currency_definitions import Currency
from currency_fallback import DAILY_CALL_LIMIT, QUOTE_HOURS, CurrencyPair, FallbackFailure, FallbackRate
from currency_rates import STALE_AFTER, CurrencyRateProvider, CurrencyRateSnapshot, ReferenceRates, publication_date
from user_preferences import (
    DateFormat,
    ModWebChatSettings,
    ModWebUserPlateAction,
    ModWebUserPlateSettings,
    ModWebUserSettings,
    PinnedAction,
)
from web_api.browser import MAX_BROWSER_JSON_BYTES
from web_api.currency_routes import create_currency_router

_REQUEST = {"source": "AUD", "amount": "125 - 20%"}
_CONFIG = "/api/currency/config"
_CALCULATE = "/api/currency/calculate"
_QUOTE = "/api/currency/quote"
_GUEST = {"x-test-level": "guest"}


def _stale_snapshot() -> CurrencyRateSnapshot:
    snapshot = conversion.reference_rates.cached
    assert snapshot
    return replace(snapshot, as_of=snapshot.as_of - STALE_AFTER)


@pytest.fixture
def calculator(settings: SettingsFixture) -> Iterator[SettingsFixture]:
    client, store, service, _ = settings
    assert isinstance(client.app, FastAPI)
    client.app.include_router(create_currency_router(service))
    store.set(
        user_id=42,
        settings=ModWebUserSettings(
            country=Country.AUSTRALIA,
            web_chat=ModWebChatSettings(date_format=DateFormat.YEAR_MONTH_DAY),
            user_plate=ModWebUserPlateSettings(pins=(PinnedAction(action=ModWebUserPlateAction.CURRENCY),)),
        ),
    )
    now = datetime.now(UTC)
    rates = dict.fromkeys(Currency, Decimal(1))
    rates.update({Currency.AUD: Decimal("1.6412"), Currency.USD: Decimal("1.0695"), Currency.JPY: Decimal("173.21")})
    snapshot = CurrencyRateSnapshot(now.date(), now, CurrencyRateProvider.ECB, rates)
    current = ReferenceRates(snapshot=snapshot, checked_for=publication_date(now))
    with (
        patch.object(conversion.reference_rates, "_rates", current),
        patch.object(conversion.reference_rates, "latest", return_value=current),
        patch.object(conversion, "fallback_rate", side_effect=AssertionError("Unexpected backup request")),
    ):
        yield settings


def test_currency_configuration_and_comparison(calculator: SettingsFixture) -> None:
    client, *_ = calculator
    assert client.get(_CONFIG).status_code == 401
    response = client.get(_CONFIG, headers=_GUEST)
    assert response.headers["cache-control"] == "no-store"
    config = response.json()
    assert config["profile"]["values"]["pinned_currencies"] == []
    assert config["default_source"] == "AUD"
    assert config["daily_call_limit"] == DAILY_CALL_LIMIT and config["quote_hours"] == QUOTE_HOURS
    assert config["max_expression_length"] == MAX_CURRENCY_EXPRESSION_LENGTH
    assert [option["code"] for option in config["currencies"]] == list(Currency)
    assert not config["refresh_required"] and config["cached"]["total"] == "1.000"
    response = client.post(_CALCULATE, headers=_GUEST, json=_REQUEST)
    assert response.headers["cache-control"] == "no-store"
    result = response.json()
    assert result["total"] == "100.000" and result["adjusted"] and not result["needs_backup"]
    rows = {row["code"]: row for row in result["rows"]}
    assert rows.keys() == set(Currency) - {Currency.AUD}
    assert rows["USD"] == {"code": "USD", "amount": "65.166", "per_unit": "0.651657"}
    assert rows["JPY"]["amount"] == "10,553.863"


def test_configuration_distinguishes_cold_cache_and_completed_outage(calculator: SettingsFixture) -> None:
    client, *_ = calculator
    unavailable = ReferenceRates(snapshot=None, checked_for=publication_date(datetime.now(UTC)))
    with patch.object(conversion.reference_rates, "_rates", None):
        cold = client.get(_CONFIG, headers=_GUEST).json()
        assert cold["refresh_required"] and cold["cached"] is None
    with patch.object(conversion.reference_rates, "_rates", unavailable):
        checked = client.get(_CONFIG, headers=_GUEST).json()
        assert not checked["refresh_required"] and checked["cached"]["needs_backup"]


@pytest.mark.parametrize("path", [_CALCULATE, _QUOTE])
def test_currency_rejects_invalid_or_unauthorised_requests(calculator: SettingsFixture, path: str) -> None:
    client, *_ = calculator
    body = {**_REQUEST, **({"target": "USD"} if path == _QUOTE else {})}
    assert client.post(path, json=body).status_code == 401
    assert client.post(path, headers={**_GUEST, "origin": "https://other.invalid"}, json=body).status_code == 403
    assert client.post(path, headers=_GUEST, content=b" " * (MAX_BROWSER_JSON_BYTES + 1)).status_code == 413
    for invalid in ({"amount": True}, {"amount": "1,234"}, {"source": "kr"}, {"target": "AUD"}, {"use_backup": True}):
        response = client.post(path, headers=_GUEST, json={**body, **invalid})
        assert response.status_code == 422 and response.headers["cache-control"] == "no-store"
        if invalid.get("amount") == "1,234":
            assert "1234 for thousands" in response.json()["detail"][0]["msg"]


@pytest.mark.parametrize("missing", [True, False])
def test_backup_requires_an_explicit_pair(calculator: SettingsFixture, missing: bool) -> None:
    client, *_ = calculator
    rates = ReferenceRates(snapshot=None if missing else _stale_snapshot(), checked_for=None)
    with (
        patch.object(conversion.reference_rates, "latest", AsyncMock(return_value=rates)),
        patch.object(conversion, "fallback_rate", return_value=FallbackFailure.EXHAUSTED) as backup,
    ):
        result = client.post(_CALCULATE, headers=_GUEST, json=_REQUEST).json()
        assert result["total"] == "100.000" and result["needs_backup"]
        assert bool(result["rows"]) is not missing
        backup.assert_not_called()
        response = client.post(_QUOTE, headers=_GUEST, json={**_REQUEST, "target": "USD"})
        assert response.status_code == 503 and "midnight UTC" in response.json()["detail"]
        backup.assert_awaited_once()


@pytest.mark.parametrize("pins", [["USD", "USD"], ["ZZZ"]])
def test_pin_validation(calculator: SettingsFixture, pins: list[str]) -> None:
    client, store, *_ = calculator
    profile = client.get(_CONFIG, headers=_GUEST).json()["profile"]
    profile["values"]["pinned_currencies"] = pins
    response = client.put("/api/user-settings", headers=_GUEST, json=profile)
    assert response.status_code == 422 and response.headers["cache-control"] == "no-store"
    assert all("input" not in error for error in response.json()["detail"])
    assert not store.get(user_id=42).pinned_currencies


browser_check = pytest.mark.skipif(not os.environ.get("YUKIBOT_SETTINGS_BROWSER"), reason="Opt-in Chromium integration check")


@browser_check
@pytest.mark.parametrize(("width", "mobile"), [(320, True), (760, False), (1440, False)])
def test_currency_dialog(calculator: SettingsFixture, width: int, mobile: bool) -> None:
    _, store, *_ = calculator
    with guest_page(calculator, width, mobile) as page:
        calculations: list[str] = []
        page.on("request", lambda request: calculations.append(request.url) if request.url.endswith(_CALCULATE) else None)
        page.goto("/mod-web?utility=currency&foo=bar#test")
        dialog = page.get_by_role("dialog", name="Currency")
        amount = dialog.get_by_label("Amount", exact=True)
        source = dialog.get_by_role("combobox", name="From", exact=True)
        rows = dialog.locator("tbody tr")
        expect(amount).to_have_value("1")
        expect(source).to_have_value("AUD")
        snapshot = conversion.reference_rates.cached
        assert snapshot
        expect(dialog.locator(".stamp")).to_have_text(f"ECB · {snapshot.as_of}")
        expect(rows).to_have_count(len(Currency) - 1)
        expect(dialog.locator(".subtotal")).to_contain_text("1.000 AUD")
        assert not calculations
        expect(dialog.locator(".pinned")).to_have_count(0)
        assert page.url.endswith("/mod-web/settings?foo=bar#test")
        check_expression_limit(amount, MAX_CURRENCY_EXPRESSION_LENGTH)
        expect(dialog.get_by_role("alert")).to_contain_text(f"{MAX_CURRENCY_EXPRESSION_LENGTH} characters")
        expect(dialog.locator(".subtotal")).to_contain_text("—")
        amount.fill("1,234")
        expect(dialog.get_by_role("alert")).to_contain_text("Ambiguous amount")
        amount.fill(_REQUEST["amount"])
        expect(dialog.locator(".subtotal")).to_contain_text("100.000 AUD")
        for code in ("JPY", "USD"):
            dialog.get_by_role("button", name="Pin " + code, exact=True).press("Enter")
            expect(rows.first).to_contain_text(code)
            expect(dialog.get_by_role("button", name="Unpin " + code)).to_be_focused()
        assert len(calculations) == 2
        expect(rows.first).to_contain_text("65.166")
        assert dialog.locator(".dialog-body").evaluate("el => el.scrollWidth <= el.clientWidth")
        assert dialog.locator(".dialog-heading").evaluate("el => el.clientHeight < 60")
        assert dialog.locator(".stamp").evaluate("el => el.scrollWidth <= el.clientWidth")
        if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
            page.screenshot(path=str(Path(directory) / f"currency-{width}.png"))
        source.select_option("USD")
        expect(rows.first).to_contain_text("JPY")
        expect(dialog.locator(".subtotal")).to_contain_text("100.000 USD")
        if mobile:
            amount.fill("9" * 60)
            expect(dialog.locator(".subtotal")).to_contain_text("999")
            assert dialog.locator(".subtotal .field-label").evaluate(
                "el => el.clientHeight <= parseFloat(getComputedStyle(el).lineHeight)"
            )
        dialog.get_by_role("button", name="Reset").click()
        expect(amount).to_have_value("1")
        expect(source).to_have_value("AUD")
        expect(rows.first).to_contain_text("USD")
        page.keyboard.press("Escape")
        page.reload()
        page.get_by_label("Country", exact=True).select_option("JP")
        page.get_by_label("Utilities", exact=True).click()
        page.locator(".utility-menu").get_by_role("link", name="Currency").click()
        expect(source).to_have_value("AUD")
        expect(rows.first).to_contain_text("USD")
        dialog.get_by_role("button", name="Unpin USD").click()
        expect(rows.first).to_contain_text("JPY")
        dialog.get_by_role("button", name="Close dialog").click()
        page.get_by_role("button", name="Save changes").click()
        expect(page.locator(".save-status")).to_have_text("Saved")
        saved = store.get(user_id=42)
        assert saved.country == Country.JAPAN and saved.pinned_currencies == (Currency.JPY,)


@browser_check
def test_reorder_visible_currency_pins(calculator: SettingsFixture) -> None:
    _, store, *_ = calculator
    pins = (Currency.USD, Currency.AUD, Currency.JPY, Currency.GBP)
    store.set(user_id=42, settings=ModWebUserSettings(country=Country.AUSTRALIA, pinned_currencies=pins))
    with guest_page(calculator, 760, False) as page:
        writes: list[str] = []
        page.on("request", lambda request: writes.append(request.url) if request.method == "PUT" else None)
        url = "/mod-web/settings?utility=currency"
        page.goto(url)
        dialog = page.get_by_role("dialog", name="Currency")
        rows = dialog.locator("tr.pinned")
        unpinned = dialog.locator("tbody tr:not(.pinned)").first
        pinned = rows.locator("strong")
        expect(pinned).to_have_text(["USD", "JPY", "GBP"])
        grip = rows.first.locator(".identity svg")
        rows.first.locator("td.converted span").dblclick()
        assert page.evaluate("!!window.getSelection()?.toString()")
        for cancel in ("escape", "blur"):
            grip.hover()
            page.mouse.down()
            rows.last.hover(force=True)
            expect(rows.last).to_contain_class("drop-after")
            if cancel == "escape":
                if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
                    dialog.screenshot(path=str(Path(directory) / "currency-drag.png"))
                page.keyboard.press("Escape")
            else:
                page.evaluate("window.dispatchEvent(new Event('blur'))")
            expect(rows.last).not_to_contain_class("drop-after")
            page.mouse.up()
        rows.first.drag_to(unpinned)
        unpinned.drag_to(rows.first)
        rows.first.drag_to(rows.first)
        usd = dialog.get_by_role("button", name="Unpin USD")
        usd.press("Control+Alt+ArrowDown")
        expect(pinned).to_have_text(["USD", "JPY", "GBP"])
        assert not writes
        grip.drag_to(rows.last)
        expect(pinned).to_have_text(["JPY", "GBP", "USD"])
        expect(usd).to_be_focused()
        assert len(writes) == 1
        assert store.get(user_id=42).pinned_currencies == (Currency.JPY, Currency.AUD, Currency.GBP, Currency.USD)
        page.goto(url)
        expect(pinned).to_have_text(["JPY", "GBP", "USD"])
        button = dialog.get_by_role("button", name="Unpin GBP")
        button.press("Alt+ArrowUp")
        expect(pinned).to_have_text(["GBP", "JPY", "USD"])
        expect(button).to_be_focused()
        button.press("Alt+ArrowUp")
        button.press("Alt+ArrowDown")
        expect(pinned).to_have_text(["JPY", "GBP", "USD"])
        assert len(writes) == 3


@browser_check
def test_touch_drag_scrolls_to_offscreen_currency_pins(calculator: SettingsFixture) -> None:
    _, store, *_ = calculator
    pins = tuple(code for code in Currency if code not in (Currency.AUD, Currency.USD))
    store.set(user_id=42, settings=ModWebUserSettings(country=Country.AUSTRALIA, pinned_currencies=pins))
    with guest_page(calculator, 320, True) as page:
        page.set_viewport_size({"width": 320, "height": 350})
        page.goto("/mod-web/settings?utility=currency")
        dialog = page.get_by_role("dialog", name="Currency")
        rows = dialog.locator("tr.pinned")
        start = rows.nth(1).locator(".identity svg").bounding_box()
        body = dialog.locator(".dialog-body").bounding_box()
        assert start and body
        x, y = start["x"] + start["width"] / 2, start["y"] + start["height"] / 2
        with touch_at(page.context.new_cdp_session(page), x, y) as move:
            move(0, body["y"] + body["height"] - 8 - y)
            expect(rows.last).to_contain_class("drop-after")
            move(0, body["y"] + 8 - y)
            expect(rows.first).to_contain_class("drop-before")
            assert store.get(user_id=42).pinned_currencies == pins
        expected = (pins[1], pins[0], *pins[2:])
        expect(rows.locator("strong")).to_have_text(list(expected))
        assert store.get(user_id=42).pinned_currencies == expected


@browser_check
def test_warm_comparison_survives_refresh_failure_and_retry(calculator: SettingsFixture) -> None:
    old = ReferenceRates(snapshot=_stale_snapshot(), checked_for=None)
    with (
        patch.object(conversion.reference_rates, "_rates", old),
        patch.object(conversion.reference_rates._lock, "locked", return_value=True),
        guest_page(calculator, 760, False) as page,
    ):
        page.route("**" + _CALCULATE, lambda route: route.fulfill(status=503), times=1)
        page.goto("/mod-web/settings?utility=currency")
        dialog = page.get_by_role("dialog", name="Currency")
        expect(dialog.get_by_role("article", name="Currency")).to_contain_text("503")
        expect(dialog.locator(".subtotal")).to_contain_text("1.000 AUD")
        expect(dialog.locator(".stamp")).to_contain_text("days old")
        expect(dialog.get_by_label("Backup currency")).to_be_visible()
        dialog.get_by_role("button", name="Retry").click()
        expect(dialog.locator(".stamp")).not_to_contain_text("days old")
        expect(dialog.get_by_label("Backup currency")).to_have_count(0)


@browser_check
def test_quotes_do_not_replace_reference_amounts_or_run_on_edit(calculator: SettingsFixture) -> None:
    now = datetime.now(UTC)
    quote = FallbackRate(
        pair=CurrencyPair(source=Currency.AUD, target=Currency.JPY),
        value=Decimal("110"),
        as_of=now.date(),
        fetched_at=now,
    )
    unavailable = ReferenceRates(snapshot=None, checked_for=now.date())
    with (
        patch.object(conversion.reference_rates, "_rates", None),
        patch.object(conversion.reference_rates, "latest", AsyncMock(return_value=unavailable)),
        patch.object(conversion, "fallback_rate", return_value=quote) as backup,
        guest_page(calculator, 320, True) as page,
    ):
        page.goto("/mod-web/settings")
        pinned = page.locator(".account-shortcuts").get_by_role("link", name="Currency")
        pinned.click()
        dialog = page.get_by_role("dialog", name="Currency")
        target = dialog.get_by_label("Backup currency")
        target.select_option("JPY")
        source = dialog.get_by_role("combobox", name="From", exact=True)
        source.select_option("GBP")
        expect(target).to_have_value("JPY")
        source.select_option("JPY")
        expect(target).to_have_value("GBP")
        source.select_option("AUD")
        target.select_option("JPY")
        amount = dialog.get_by_label("Amount", exact=True)
        amount.fill("")
        expect(dialog.get_by_role("alert")).to_contain_text("Enter an amount")
        amount.fill("20+10%")
        expect(dialog.locator(".subtotal")).to_contain_text("22.000 AUD")
        expect(target).to_have_value("JPY")
        backup.assert_not_called()
        dialog.get_by_role("button", name="Fetch quote").click()
        expect(dialog.get_by_role("status")).to_contain_text("2,420.000 JPY")
        expect(dialog.get_by_role("status")).to_contain_text(f"rates as of {now.date()}")
        expect(dialog.locator("tbody td.converted").first).to_have_text("—")
        amount.fill("10")
        expect(dialog.locator(".subtotal")).to_contain_text("10.000 AUD")
        expect(dialog.get_by_role("status")).to_have_count(0)
        dialog.get_by_role("button", name="Reset").click()
        expect(target).to_have_value("USD")
        backup.assert_awaited_once_with(quote.pair)
        assert dialog.locator(".dialog-body").evaluate("el => el.scrollWidth <= el.clientWidth")
        dialog.get_by_role("button", name="Close dialog").click()
        expect(pinned).to_be_focused()


@browser_check
@pytest.mark.parametrize("reorder", [False, True], ids=["pin", "reorder"])
def test_conflicting_pin_save_preserves_newer_preferences_and_amount(calculator: SettingsFixture, reorder: bool) -> None:
    _, store, *_ = calculator
    if reorder:
        store.set(user_id=42, settings=ModWebUserSettings(pinned_currencies=(Currency.USD, Currency.JPY)))
    with guest_page(calculator, 760, False) as page:
        page.goto("/mod-web/settings?utility=currency")
        dialog = page.get_by_role("dialog", name="Currency")
        amount = dialog.get_by_label("Amount", exact=True)
        amount.fill("42")
        newer = ModWebUserSettings(country=Country.JAPAN, pinned_currencies=(Currency.GBP,))
        store.set(user_id=42, settings=newer)
        pin = dialog.get_by_role("button", name="Pin USD", exact=True)
        if reorder:
            rows = dialog.locator("tr.pinned")
            rows.first.locator("button").focus()
            rows.first.drag_to(rows.last)
            expect(rows.locator("strong")).to_have_text(["USD", "JPY"])
        else:
            pin.click()
        reload_pins = dialog.get_by_role("button", name="Reload pins")
        expect(reload_pins).to_be_focused()
        reload_pins.press("Enter")
        expect(dialog.locator("tbody tr").first).to_contain_text("GBP")
        expect(amount).to_have_value("42")
        assert store.get(user_id=42) == newer
        pin.click()
        expect(dialog.locator("tbody tr").first).to_contain_text("USD")
        saved = store.get(user_id=42)
        assert saved.country == newer.country
        assert saved.pinned_currencies == (Currency.USD, Currency.GBP)
        dialog.get_by_role("button", name="Reset").click()
        expect(dialog.get_by_role("combobox", name="From", exact=True)).to_have_value("JPY")
