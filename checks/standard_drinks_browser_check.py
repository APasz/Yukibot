"""Opt-in checks for the calculator on a compiled Svelte page with a guest session."""

import os
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from playwright.sync_api import Locator, Page, expect, sync_playwright

from checks.user_settings_frontend_check import SettingsFixture, settings_server
from checks.user_settings_frontend_check import settings as settings
from country import Country
from user_preferences import ModWebUserPlateAction, ModWebUserPlateSettings, ModWebUserSettings
from web_api.standard_drinks_routes import create_standard_drinks_router

pytestmark = pytest.mark.skipif(
    not os.environ.get("YUKIBOT_SETTINGS_BROWSER"), reason="Opt-in Chromium integration check",
)


@pytest.fixture
def calculator_page(settings: SettingsFixture, width: int, mobile: bool) -> Iterator[Page]:
    client, store, service, _ = settings
    assert isinstance(client.app, FastAPI)
    client.app.include_router(create_standard_drinks_router(service))
    store.set(
        user_id=42,
        settings=ModWebUserSettings(
            country=Country.SWITZERLAND,
            user_plate=ModWebUserPlateSettings(visible_actions=(ModWebUserPlateAction.STANDARD_DRINKS,)),
        ),
    )
    with settings_server(settings) as base_url, sync_playwright() as playwright:
        with playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"),
            ignore_default_args=["--hide-scrollbars"],
        ) as browser:
            page = browser.new_page(
                base_url=base_url,
                extra_http_headers={"x-test-level": "guest"},
                viewport={"width": width, "height": 940},
                is_mobile=mobile,
                has_touch=mobile,
            )
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.set_default_timeout(5000)
            yield page
            assert not errors


def check_country_table_scrollbar(dialog: Locator, width: int) -> None:
    page = dialog.page
    display = dialog.get_by_label("Standard drinks in")
    scroller = dialog.locator(".dialog-body")
    assert scroller.evaluate("node => node.scrollHeight <= node.clientHeight")
    toggle = dialog.locator(".panel-actions button")
    table = dialog.get_by_role("table", name="Country comparison")
    controls = (display, toggle, table.locator("thead"))
    positions = [element.bounding_box() for element in controls]
    dialog.get_by_role("button", name="Show all").click()
    expect(dialog.get_by_role("button", name="Belgium source")).to_be_visible()
    assert scroller.evaluate("node => node.scrollHeight > node.clientHeight && node.scrollWidth <= node.clientWidth")
    assert [element.bounding_box() for element in controls] == positions
    assert scroller.evaluate("node => node.getBoundingClientRect().right <= innerWidth")
    if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(directory) / f"standard-drinks-expanded-{width}.png"))
    rail = cast(int, scroller.evaluate("node => node.offsetWidth - node.clientWidth"))
    if rail:
        bounds = scroller.bounding_box()
        frame = dialog.bounding_box()
        assert bounds and frame
        right = bounds["x"] + bounds["width"]
        assert right - rail >= frame["x"] + frame["width"]
        page.mouse.click(right - rail / 2, bounds["y"] + bounds["height"] - 4)
        expect(scroller).not_to_have_js_property("scrollTop", 0)
        expect(dialog).to_be_visible()
        scroller.evaluate("node => node.scrollTop = 0")
    dialog.get_by_role("button", name="Show fewer").click()
    expect(scroller).to_have_js_property("scrollTop", 0)
    assert [element.bounding_box() for element in controls] == positions
    dialog.get_by_role("button", name="Show all").click()


@pytest.mark.parametrize(("width", "mobile"), [(320, True), (390, False), (760, False)])
def test_mixed_rows_drafts_ranges_and_sources(calculator_page: Page, width: int) -> None:
    page = calculator_page
    page.goto("/mod-web/settings")
    country = page.get_by_label("Country", exact=True)
    country.select_option("JP")
    menu = page.get_by_label("Utilities", exact=True)
    menu.click()
    page.locator(".utility-menu").get_by_role("link", name="Standard drinks").click()
    dialog = page.get_by_role("dialog", name="Standard drinks")
    first = dialog.get_by_role("group", name="Drink 1", exact=True)
    display = dialog.get_by_label("Standard drinks in")
    total = dialog.locator(".total")
    expect(total).to_contain_text("0 CH drinks")
    expect(dialog.get_by_role("group")).to_have_count(1)
    expect(first.get_by_label("Volume (mL)")).to_have_value("0")
    expect(first.get_by_label("ABV (%)")).to_have_value("0")
    expect(display).to_have_value("CH")
    expect(display.locator('option[value="BE"]')).to_have_count(0)
    first.get_by_label("Volume (mL)").fill("2×100")
    first.get_by_label("ABV (%)").fill("5")
    expect(total).to_contain_text("7.89 g pure alcohol")
    dialog.get_by_role("button", name="Add drink").click()
    second = dialog.get_by_role("group", name="Drink 2", exact=True)
    kind = second.get_by_label("Drink 2 type")
    expect(kind).to_be_focused()
    kind.select_option("standard_drinks")
    definition = second.get_by_label("Definition")
    expect(definition).to_have_value("CH")
    assert definition.evaluate("""select => {
        const context = document.createElement('canvas').getContext('2d');
        const style = getComputedStyle(select);
        context.font = style.font;
        const label = context.measureText(select.selectedOptions[0].label).width;
        return label + parseFloat(style.paddingLeft) + parseFloat(style.paddingRight) + 16 <= select.clientWidth;
    }""")
    amount = second.get_by_label("Amount")
    expect(amount).to_have_value("0")
    amount.fill("1 + 1")
    expect(total).to_contain_text("2.66–2.79 CH drinks")
    expect(total).to_contain_text("27.89–31.89 g pure alcohol")
    expect(dialog.locator("li").last).to_contain_text("20–24 g")
    assert dialog.locator(".dialog-body").evaluate("node => node.scrollWidth <= node.clientWidth")
    if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
        Path(directory).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(directory) / f"standard-drinks-{width}.png"))

    kind.select_option("beverage")
    second.get_by_label("Volume (mL)").fill("150")
    second.get_by_label("ABV (%)").fill("101")
    expect(second.get_by_role("alert")).to_contain_text("ABV cannot exceed 100%")
    expect(total).not_to_contain_text("27.89")
    kind.select_option("standard_drinks")
    expect(amount).to_have_value("1 + 1")
    display.select_option("AU")
    expect(total).to_contain_text("2.79–3.19 AU drinks")
    kind.select_option("beverage")
    expect(second.get_by_label("Volume (mL)")).to_have_value("150")
    expect(second.get_by_label("ABV (%)")).to_have_value("101")
    second.get_by_label("ABV (%)").fill("12")
    expect(total).to_contain_text("22.09 g pure alcohol")
    expect(dialog.locator(".bar span")).to_have_count(2)
    if directory:
        page.screenshot(path=str(Path(directory) / f"standard-drinks-exact-{width}.png"))

    check_country_table_scrollbar(dialog, width)
    dialog.get_by_role("button", name="Switzerland source").click()
    expect(dialog.get_by_role("link", name="WHO Global Health Observatory")).to_have_attribute("target", "_blank")
    dialog.get_by_role("button", name="Remove drink 1").click()
    expect(first.get_by_label("Volume (mL)")).to_have_value("150")
    expect(total).to_contain_text("14.2 g pure alcohol")
    dialog.get_by_role("button", name="Reset").click()
    expect(total).to_contain_text("0 CH drinks")
    expect(dialog.locator("tbody tr")).to_have_count(5)
    expect(first.get_by_role("button", name="Remove drink 1")).to_be_disabled()
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(menu).to_be_focused()
    expect(country).to_have_value("JP")


@pytest.mark.parametrize(("width", "mobile"), [(1280, False)])
def test_pinned_link_retries_and_legacy_url(calculator_page: Page) -> None:
    page = calculator_page
    page.goto("/mod-web/settings")
    pinned = page.locator(".account-shortcuts").get_by_role("link", name="Standard drinks")
    page.route("**/standard-drinks/config", lambda route: route.fulfill(status=503), times=1)
    pinned.click()
    dialog = page.get_by_role("dialog", name="Standard drinks")
    dialog.get_by_role("button", name="Retry").click()
    expect(dialog.locator(".total")).to_contain_text("0 CH drinks")
    page.route("**/standard-drinks/calculate", lambda route: route.fulfill(status=401), times=1)
    dialog.get_by_label("Volume (mL)").fill("330")
    expect(dialog.get_by_role("link", name="Sign in")).to_have_attribute("target", "_blank")
    dialog.get_by_role("button", name="Retry").click()
    expect(dialog.get_by_label("Volume (mL)")).to_have_value("330")
    expect(dialog.locator(".total")).to_contain_text("0 CH drinks")
    dialog.get_by_role("button", name="Close dialog").click()
    expect(pinned).to_be_focused()
    origin = page.url
    page.goto("/mod-web?utility=currency&utility=standard_drinks&foo=bar#test")
    expect(dialog.locator(".total")).to_contain_text("0 CH drinks")
    assert page.url.endswith("/mod-web/settings?foo=bar#test")
    page.reload()
    expect(pinned).to_be_visible()
    expect(dialog).to_have_count(0)
    page.go_back()
    expect(page).to_have_url(origin)


@pytest.mark.parametrize(("width", "mobile"), [(320, True)])
def test_short_screen_reset_returns_to_the_editor(calculator_page: Page, width: int) -> None:
    page = calculator_page
    page.set_viewport_size({"width": width, "height": 480})
    page.goto("/mod-web/settings?utility=standard_drinks")
    dialog = page.get_by_role("dialog", name="Standard drinks")
    dialog.get_by_role("button", name="Show all").click()
    dialog.get_by_role("button", name="Sweden source").scroll_into_view_if_needed()
    expect(dialog.get_by_label("Volume (mL)")).not_to_be_in_viewport()
    dialog.get_by_role("button", name="Reset").click()
    expect(dialog.get_by_label("Volume (mL)")).to_be_in_viewport(ratio=1, timeout=1500)
    expect(dialog.locator(".dialog-body")).to_have_js_property("scrollTop", 0)
