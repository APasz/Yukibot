"""Authenticated measurement catalogue, calculations and account settings."""

import os
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from playwright.sync_api import expect

from checks.browser_layout import assert_flush_toggle
from checks.user_settings_helpers import SettingsFixture
from checks.user_settings_helpers import settings as settings
from checks.utility_browser import check_expression_limit, guest_page
from country import Country
from unit_amounts import (
    DEFAULT_SIGNIFICANT_FIGURES,
    MAX_SIGNIFICANT_FIGURES,
    MAX_UNIT_EXPONENT,
    MAX_UNIT_EXPRESSION_LENGTH,
)
from unit_definitions import MAX_UNITS_PER_CATEGORY, UnitCategory, units_for_category
from user_preferences import ModWebUserSettings, UnitCategorySettings, UnitConverterSettings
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


browser_check = pytest.mark.skipif(not os.environ.get("YUKIBOT_SETTINGS_BROWSER"), reason="Opt-in Chromium integration check")


@browser_check
@pytest.mark.parametrize(("width", "mobile"), [(320, True), (390, True), (1280, False)])
def test_unit_dialog_expression_and_validation(calculator: SettingsFixture, width: int, mobile: bool) -> None:
    with guest_page(calculator, width, mobile) as page:
        page.goto("/mod-web?utility=unit_converter")
        dialog = page.get_by_role("dialog", name="Unit converter")
        source = dialog.get_by_role("combobox", name="From", exact=True)
        amount = dialog.get_by_label("Amount", exact=True)
        total = dialog.locator(".subtotal .value")
        kilometre = dialog.get_by_role("button", name="Copy Kilometre", exact=True)
        expect(total).to_have_text("1 m")
        amount.fill(_REQUEST["amount"])
        expect(total).to_have_text("12 m")
        expect(kilometre).to_have_text("0.012 km")
        toolbar = dialog.locator(".tools")
        position = toolbar.bounding_box()
        amount.fill("1,234")
        hint = dialog.locator(".field-error:popover-open")
        expect(hint).to_contain_text("Ambiguous amount")
        expect(amount).to_have_accessible_description(hint.inner_text())
        expect(amount).to_have_css("outline-width", "2px")
        expect(dialog.locator(".notice.error, .copy:enabled")).to_have_count(0)
        expect(total).to_have_text("—")
        assert toolbar.bounding_box() == position
        amount.press("Tab")
        expect(hint).to_have_count(0)
        amount.focus()
        expect(hint).to_be_visible()
        amount.fill(_REQUEST["amount"])
        expect(kilometre).to_be_enabled()
        expect(amount).to_have_attribute("aria-invalid", "false")
        dialog.get_by_role("button", name="Use Kilometre as source").press("Enter")
        expect(source).to_have_value("km")
        expect(amount).to_be_focused()
        expect(amount).to_have_value(_REQUEST["amount"])
        expect(total).to_have_text("12 km")
        expect(kilometre).to_have_count(0)
        dialog.get_by_role("button", name="Use Mile as source").click()
        expect(total).to_have_text("12 mi")
        expect(amount).to_have_value(_REQUEST["amount"])
        expect(source).to_be_enabled()
        assert dialog.locator(".dialog-body").evaluate("e => e.scrollWidth <= e.clientWidth")
        assert dialog.locator(".dialog-heading").evaluate("e => e.scrollWidth <= e.clientWidth")


@browser_check
def test_unit_dialog_rejects_overlong_edits_without_truncation(calculator: SettingsFixture) -> None:
    with guest_page(calculator, 760, False) as page:
        page.goto("/mod-web/settings?utility=unit_converter")
        dialog = page.get_by_role("dialog", name="Unit converter")
        amount = dialog.get_by_label("Amount", exact=True)
        total = dialog.locator(".subtotal .value")
        expect(total).to_have_text("1 m")
        check_expression_limit(amount, MAX_UNIT_EXPRESSION_LENGTH)
        expect(dialog.locator(".field-error:popover-open")).to_contain_text(f"{MAX_UNIT_EXPRESSION_LENGTH} characters")
        expect(total).to_have_text("—")
        expect(dialog.locator(".copy:enabled")).to_have_count(0)
        expression = "2".ljust(MAX_UNIT_EXPRESSION_LENGTH - 2) + "+9"
        page.keyboard.insert_text(expression)
        expect(total).to_have_text("11 m")
        expect(amount).to_have_attribute("aria-invalid", "false")
        amount.press("End")
        amount.press("0")
        expect(amount).to_have_value(expression)
        expect(total).to_have_text("—")
        dialog.get_by_role("button", name="Reset").click()
        expect(total).to_have_text("1 m")


@browser_check
def test_unit_dialog_reveals_failures_and_filtered_rows(calculator: SettingsFixture) -> None:
    with guest_page(calculator, 760, False) as page:
        page.set_viewport_size({"width": 760, "height": 620})
        page.goto("/mod-web/settings?utility=unit_converter")
        dialog = page.get_by_role("dialog", name="Unit converter")
        dialog.get_by_role("combobox", name="Category").select_option("volume")
        total = dialog.locator(".subtotal .value")
        expect(total).to_have_text("1 L")
        body = dialog.locator(".dialog-body")
        body.evaluate("e => e.scrollTop = e.scrollHeight")
        page.route(f"**{_CALCULATE}", lambda route: route.fulfill(status=503, json={"detail": "Unavailable"}), times=1)
        amount = dialog.get_by_label("Amount", exact=True)
        amount.fill("12")
        retry = dialog.get_by_role("button", name="Retry")
        expect(retry).to_be_in_viewport()
        expect(amount).to_be_focused()
        retry.click()
        expect(total).to_have_text("12 L")
        body.evaluate("e => e.scrollTop = e.scrollHeight")
        dialog.get_by_role("searchbox").fill("u")
        assert body.evaluate("e => e.scrollTop === 0")


@browser_check
@pytest.mark.parametrize(("width", "mobile"), [(320, True), (1280, False)])
def test_unit_dialog_group_contrast_and_full_precision(calculator: SettingsFixture, width: int, mobile: bool) -> None:
    with guest_page(calculator, width, mobile) as page:
        page.goto("/mod-web/settings?utility=unit_converter")
        dialog = page.get_by_role("dialog", name="Unit converter")
        category = dialog.get_by_role("combobox", name="Category")
        category.select_option("data_rate")
        source = dialog.get_by_role("combobox", name="From", exact=True)
        groups = source.locator("optgroup")
        expect(groups).to_have_count(2)
        assert groups.evaluate_all("""groups => groups.every(group => {
            const label = getComputedStyle(group);
            const option = getComputedStyle(group.querySelector('option'));
            return label.backgroundColor === option.backgroundColor && label.color === option.color
                && label.backgroundColor !== 'rgba(0, 0, 0, 0)' && label.color !== label.backgroundColor;
        })""")
        category.select_option("volume")
        dialog.get_by_label("Significant figures").select_option(label="20 sig. figs.")
        quart = dialog.get_by_role("button", name="Copy US quart").locator(".value")
        expect(quart).to_have_text("1.0566882094325936615 qt")
        assert quart.evaluate("""value => {
            const text = document.createRange();
            text.selectNodeContents(value);
            return text.getBoundingClientRect().height <= parseFloat(getComputedStyle(value).lineHeight);
        }""")


@browser_check
def test_icon_only_filter_keeps_its_hint_and_cancels_a_press_released_outside(calculator: SettingsFixture) -> None:
    with guest_page(calculator, 390, False) as page:
        page.goto("/mod-web/settings?utility=unit_converter")
        name = "Only show pinned units"
        toggle = page.get_by_role("button", name=name)
        hint = page.get_by_role("tooltip")
        toggle.hover()
        expect(hint).to_have_text(name)
        page.mouse.down()
        page.mouse.up()
        expect(toggle).to_have_attribute("aria-pressed", "true")
        assert_flush_toggle(toggle, checked=True)
        expect(hint).to_have_text(name)
        assert toggle.locator(".mark").evaluate(
            "mark => getComputedStyle(mark.querySelector('svg')).color === getComputedStyle(mark).color"
        )

        bounds = toggle.bounding_box()
        assert bounds
        page.mouse.down()
        page.mouse.move(bounds["x"] + bounds["width"] / 2, bounds["y"] - 10, steps=4)
        page.mouse.up()
        expect(toggle).to_have_attribute("aria-pressed", "true")
        expect(hint).to_be_hidden()
        toggle.press("Space")
        expect(toggle).to_have_attribute("aria-pressed", "false")
        expect(hint).to_have_text(name)


@browser_check
def test_unit_dialog_preferences_filters_and_copy(calculator: SettingsFixture) -> None:
    _, store, *_ = calculator
    with guest_page(calculator, 760, False) as page:
        page.add_init_script("Object.defineProperty(navigator, 'clipboard', {value:{writeText:async t=>{window.copied=t}}})")
        calculations: list[str] = []
        page.on("request", lambda request: calculations.append(request.url) if request.url.endswith(_CALCULATE) else None)
        page.goto("/mod-web/settings")
        page.get_by_label("Country", exact=True).select_option("JP")

        def open_converter() -> None:
            page.get_by_label("Utilities", exact=True).click()
            page.locator(".utility-menu").get_by_role("link", name="Unit converter").click()

        open_converter()
        dialog = page.get_by_role("dialog", name="Unit converter")
        category = dialog.get_by_role("combobox", name="Category")
        source = dialog.get_by_role("combobox", name="From", exact=True)
        digits = dialog.get_by_label("Significant figures")
        rows = dialog.locator(".results .row")
        category.select_option("volume")
        source.select_option("ml")
        dialog.get_by_label("Amount", exact=True).fill("750 + 20%")
        digits.select_option(label="4 sig. figs.")
        copy = dialog.get_by_role("button", name="Copy US cup")
        expect(copy).to_have_text("3.804 cup")
        copy.click()
        assert page.evaluate("window.copied").startswith("3.804077")
        count = len(calculations)
        for name in ("US cup", "Australian cup"):
            dialog.get_by_role("button", name="Pin " + name).press("Enter")
            expect(rows.first).to_contain_text(name)
            expect(dialog.get_by_role("button", name="Unpin " + name)).to_be_focused()
        dialog.get_by_role("searchbox").fill("cup")
        dialog.get_by_label("Only show pinned units").click()
        expect(rows).to_have_count(2)
        dialog.get_by_label("Filter by system").select_option("australian")
        expect(rows).to_have_count(1)
        dialog.get_by_role("searchbox").fill("spoon")
        dialog.get_by_role("button", name="Clear filters").click()
        expect(dialog.get_by_role("searchbox")).to_be_focused()
        assert len(calculations) == count
        dialog.get_by_role("button", name="Use Australian cup as source").click()
        expect(rows.first).to_contain_text("US cup")
        dialog.get_by_role("button", name="Reset").click()
        expect(category).to_have_value("length")
        expect(dialog.get_by_label("Amount", exact=True)).to_have_value("1")
        dialog.get_by_label("Close dialog").click()
        open_converter()
        category.select_option("volume")
        expect(source).to_have_value("au_cup")
        expect(digits).to_have_value("4")
        source.select_option("ml")
        expect(rows.first).to_contain_text("Australian cup")
        dialog.get_by_label("Close dialog").click()
        page.get_by_role("button", name="Save changes").click()
        expect(page.locator(".save-status")).to_have_text("Saved")
        saved = store.get(user_id=42)
        assert saved.country == Country.JAPAN
        assert saved.unit_converter.categories[0].pinned == ("au_cup", "us_cup")
        assert saved.unit_converter.categories[0].source == "ml"
        assert saved.unit_converter.significant_figures == 4


@browser_check
def test_unit_dialog_infinity_and_manual_copy(calculator: SettingsFixture) -> None:
    with guest_page(calculator, 390, True) as page:
        page.add_init_script("Object.defineProperty(navigator, 'clipboard', {value:undefined})")
        page.goto("/mod-web/settings?utility=unit_converter")
        dialog = page.get_by_role("dialog", name="Unit converter")
        amount = dialog.get_by_label("Amount", exact=True)
        dialog.get_by_role("combobox", name="From", exact=True).select_option("km")
        amount.fill("1e300")
        metres = dialog.get_by_role("button", name="Copy Metre", exact=True)
        expect(metres).to_contain_text("1e+303")
        metres.click()
        expect(dialog.get_by_label("Clipboard unavailable")).to_have_value("1e+303")
        dialog.get_by_role("combobox", name="Category").select_option("fuel_economy")
        amount.fill("0")
        mpg = dialog.get_by_role("button", name="Copy Miles per US gallon")
        expect(mpg).to_contain_text("∞")
        expect(mpg).to_be_disabled()
        expect(dialog.get_by_label("Clipboard unavailable")).to_have_count(0)
        dialog.get_by_role("button", name="Use Miles per US gallon as source").click()
        expect(amount).to_have_value("0")
        expect(dialog.locator(".subtotal .value")).to_have_text("0 mpg (US)")


@browser_check
def test_unit_dialog_preserves_keyboard_focus_during_copy_and_unpin(calculator: SettingsFixture) -> None:
    with guest_page(calculator, 760, False) as page:
        page.add_init_script("""Object.defineProperty(navigator, 'clipboard', {
            value: {writeText: () => new Promise((resolve, reject) => {window.denyCopy = reject})}
        })""")
        page.goto("/mod-web/settings?utility=unit_converter")
        dialog = page.get_by_role("dialog", name="Unit converter")
        search = dialog.get_by_role("searchbox")
        dialog.get_by_role("button", name="Copy Foot", exact=True).click()
        search.fill("ft")
        page.evaluate("window.denyCopy()")
        expect(dialog.get_by_label("Clipboard unavailable")).to_be_visible()
        expect(search).to_be_focused()
        dialog.get_by_role("button", name="Pin Foot", exact=True).press("Enter")
        unpin = dialog.get_by_role("button", name="Unpin Foot", exact=True)
        expect(unpin).to_be_enabled()
        dialog.get_by_label("Only show pinned units").click()
        unpin.press("Enter")
        expect(dialog.get_by_role("button", name="Clear filters")).to_be_visible()
        expect(search).to_be_focused()


@browser_check
def test_unit_save_error_toast_keeps_reload_available_after_dismissal(calculator: SettingsFixture) -> None:
    with guest_page(calculator, 320, True) as page:
        page.goto("/mod-web/settings?utility=unit_converter")
        dialog = page.get_by_role("dialog", name="Unit converter")
        amount = dialog.get_by_label("Amount", exact=True)
        amount.fill("2 + 3")
        pin = dialog.get_by_role("button", name="Pin Foot", exact=True)
        page.route("**/api/user-settings", lambda route: route.fulfill(status=500), times=1)
        pin.click()
        toast = dialog.get_by_role("article", name="Unit converter")
        expect(toast).to_contain_text("HTTP 500")
        expect(dialog.locator(".dialog-body")).not_to_contain_text("HTTP 500")
        expect(pin).to_be_disabled()
        reload = toast.get_by_role("button", name="Reload preferences")
        expect(reload).to_be_in_viewport(ratio=1)
        page.route(f"**{_CONFIG}", lambda route: route.fulfill(status=503), times=2)
        reload.click()
        expect(toast).to_contain_text("HTTP 503")
        toast.get_by_role("button", name="Dismiss notification").click()
        expect(toast).to_have_count(0)
        dialog.get_by_role("button", name="Reload preferences").click()
        expect(toast).to_contain_text("HTTP 503")
        reload.click()
        expect(pin).to_be_enabled()
        expect(amount).to_have_value("2 + 3")
        expect(dialog.get_by_role("button", name="Reload preferences")).to_have_count(0)


@browser_check
def test_unit_conflict_reloads_preferences_without_losing_expression(calculator: SettingsFixture) -> None:
    _, store, *_ = calculator
    with guest_page(calculator, 760, False) as page:
        page.goto("/mod-web/settings?utility=unit_converter")
        dialog = page.get_by_role("dialog", name="Unit converter")
        amount = dialog.get_by_label("Amount", exact=True)
        amount.fill("2 + 3")
        newer = ModWebUserSettings(
            country=Country.JAPAN,
            unit_converter=UnitConverterSettings(
                categories=(UnitCategorySettings(category=UnitCategory.LENGTH, source="mi", pinned=("ft",)),),
            ),
        )
        store.set(user_id=42, settings=newer)
        pin = dialog.get_by_role("button", name="Pin Kilometre", exact=True)
        pin.click()
        toast = dialog.get_by_role("article", name="Unit converter")
        reload = toast.get_by_role("button", name="Reload preferences")
        expect(reload).to_be_visible()
        expect(pin).to_be_disabled()
        expect(dialog.locator(".row.pinned")).to_have_count(0)
        reload.click()
        expect(dialog.locator(".subtotal .value")).to_have_text("5 mi")
        expect(toast).to_have_count(0)
        expect(amount).to_have_value("2 + 3")
        expect(dialog.locator(".results .row").first).to_contain_text("Foot")
        assert store.get(user_id=42) == newer
        pin.click()
        expect(dialog.get_by_role("button", name="Unpin Kilometre", exact=True)).to_be_enabled()
        saved = store.get(user_id=42)
        assert saved.country == newer.country
        assert saved.unit_converter.categories[0].pinned == ("km", "ft")
