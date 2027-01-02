"""Opt-in checks for the calculator on a compiled Svelte page with a guest session."""

import os
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from playwright.sync_api import Locator, Page, expect

from checks.browser_layout import swipe, touch_at
from checks.user_settings_helpers import SettingsFixture
from checks.user_settings_helpers import settings as settings
from checks.utility_browser import check_expression_limit, guest_page
from country import Country
from standard_drinks import MAX_DRINK_EXPRESSION_LENGTH
from user_preferences import ModWebUserPlateAction, ModWebUserPlateSettings, ModWebUserSettings, PinnedAction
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
            user_plate=ModWebUserPlateSettings(pins=(PinnedAction(action=ModWebUserPlateAction.STANDARD_DRINKS),)),
        ),
    )
    with guest_page(settings, width, mobile) as page:
        yield page


def entry_method(row: Locator) -> tuple[Locator, Locator, Locator]:
    group = row.get_by_role("radiogroup", name="Entry method")
    return group, group.get_by_role("radio", name="Standard drinks"), group.get_by_role("radio", name="Volume & ABV")


def check_country_table_scrollbar(dialog: Locator, width: int) -> None:
    page = dialog.page
    display = dialog.get_by_label("Display total in")
    scroller = dialog.locator(".dialog-body")
    assert scroller.evaluate("node => node.scrollHeight <= node.clientHeight")
    toggle = dialog.locator(".panel-actions button")
    table = dialog.get_by_role("table", name="Standard drinks by country")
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
    display = dialog.get_by_label("Display total in")
    total = dialog.get_by_role("region", name="Drink totals")
    expect(total).to_contain_text("0 CH drinks")
    expect(dialog.get_by_role("group")).to_have_count(1)
    expect(first.get_by_role("textbox", name="Count", exact=True)).to_have_value("0")
    expect(first.get_by_label("Country")).to_have_value("CH")
    first.get_by_role("radio", name="Volume & ABV").press("Space")
    expect(first.get_by_label("Volume (mL)", exact=True)).to_have_value("0")
    expect(first.get_by_label("ABV (%)")).to_have_value("0")
    expect(display).to_have_value("CH")
    expect(display.locator('option[value="BE"]')).to_have_count(0)
    first.get_by_label("Volume (mL)", exact=True).fill("2×100")
    first.get_by_label("ABV (%)").fill("5")
    expect(total).to_contain_text("7.89 g")
    dialog.get_by_role("button", name="Add drink").click()
    second = dialog.get_by_role("group", name="Drink 2", exact=True)
    _, standard, beverage = entry_method(second)
    expect(second.get_by_label("Volume (mL)", exact=True)).to_be_focused()
    standard.check()
    definition = second.get_by_label("Country")
    expect(definition).to_have_value("CH")
    assert definition.evaluate("""select => {
        const context = document.createElement('canvas').getContext('2d');
        const style = getComputedStyle(select);
        context.font = style.font;
        const label = context.measureText(select.selectedOptions[0].label).width;
        return label + parseFloat(style.paddingLeft) + parseFloat(style.paddingRight) + 16 <= select.clientWidth;
    }""")
    amount = second.get_by_role("textbox", name="Count", exact=True)
    expect(amount).to_have_value("0")
    check_expression_limit(amount, MAX_DRINK_EXPRESSION_LENGTH)
    expect(second.get_by_role("alert")).to_contain_text(f"{MAX_DRINK_EXPRESSION_LENGTH} characters")
    expect(total).not_to_contain_text("7.89 g")
    amount.fill("1 + 1")
    expect(total).to_contain_text("2.66–2.79 CH drinks")
    expect(total).to_contain_text("27.89–31.89 g")
    expect(second.locator(".alcohol")).to_contain_text("20–24 g")
    assert dialog.locator(".dialog-body").evaluate("node => node.scrollWidth <= node.clientWidth")
    if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
        Path(directory).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(directory) / f"standard-drinks-{width}.png"))

    beverage.check()
    second.get_by_label("Volume (mL)", exact=True).fill("150")
    row_height = cast(int, second.evaluate("row => row.offsetHeight"))
    second.get_by_label("ABV (%)").fill("101")
    expect(second.get_by_role("alert")).to_contain_text("ABV cannot exceed 100%")
    expect(second.get_by_label("ABV (%)")).to_have_attribute("aria-invalid", "true")
    assert second.evaluate("row => row.offsetHeight") == row_height
    expect(total).not_to_contain_text("27.89")
    standard.check()
    expect(amount).to_have_value("1 + 1")
    display.select_option("AU")
    expect(total).to_contain_text("2.79–3.19 AU drinks")
    beverage.check()
    expect(second.get_by_label("Volume (mL)", exact=True)).to_have_value("150")
    expect(second.get_by_label("ABV (%)")).to_have_value("101")
    second.get_by_label("ABV (%)").fill("12")
    expect(total).to_contain_text("22.09 g")
    expect(total).to_contain_text("8%")
    final_volume = dialog.get_by_label("Final volume (mL)")
    expect(final_volume).to_have_value("350")
    check_expression_limit(final_volume, MAX_DRINK_EXPRESSION_LENGTH)
    expect(total).not_to_contain_text("8%")
    final_volume.fill("350")
    expect(total).to_contain_text("8%")
    dialog.get_by_role("button", name="Clear final volume").click()
    expect(final_volume).to_have_value("350")
    if directory:
        page.screenshot(path=str(Path(directory) / f"standard-drinks-exact-{width}.png"))

    check_country_table_scrollbar(dialog, width)
    dialog.get_by_role("button", name="Switzerland source").click()
    expect(dialog.get_by_role("link", name="WHO Global Health Observatory")).to_have_attribute("target", "_blank")
    dialog.get_by_role("button", name="Remove drink 1").click()
    expect(first.get_by_label("Volume (mL)", exact=True)).to_have_value("150")
    expect(total).to_contain_text("14.2 g")
    dialog.get_by_role("button", name="Reset").click()
    expect(total).to_contain_text("0 CH drinks")
    expect(dialog.locator("tbody tr")).to_have_count(4)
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
    expect(dialog.get_by_role("article", name="Standard drinks")).to_have_count(0)
    page.route("**/standard-drinks/calculate", lambda route: route.fulfill(status=401), times=1)
    dialog.get_by_role("textbox", name="Count", exact=True).fill("2")
    expect(dialog.get_by_role("link", name="Sign in")).to_have_attribute("target", "_blank")
    dialog.get_by_role("button", name="Retry").click()
    expect(dialog.get_by_role("textbox", name="Count", exact=True)).to_have_value("2")
    expect(dialog.locator(".total")).to_contain_text("2 CH drinks")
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
    expect(dialog.get_by_role("textbox", name="Count", exact=True)).not_to_be_in_viewport()
    dialog.get_by_role("button", name="Reset").click()
    expect(dialog.get_by_role("textbox", name="Count", exact=True)).to_be_in_viewport(ratio=1, timeout=1500)
    expect(dialog.locator(".dialog-body")).to_have_js_property("scrollTop", 0)


@pytest.mark.parametrize(("width", "mobile"), [(390, True), (760, False)])
def test_final_volume_and_local_memory(calculator_page: Page) -> None:
    page = calculator_page
    page.goto("/mod-web/settings?utility=standard_drinks")
    dialog = page.get_by_role("dialog", name="Standard drinks")
    count = dialog.get_by_role("textbox", name="Count", exact=True)
    volume = dialog.get_by_label("Final volume (mL)")
    display = dialog.get_by_label("Display total in")
    remember = dialog.get_by_role("checkbox", name="Remember drinks")
    method = dialog.get_by_role("radio", name="Volume & ABV")
    pinned = page.locator(".account-shortcuts").get_by_role("link", name="Standard drinks")

    expect(remember).not_to_be_checked()
    count.fill("2")
    volume.fill("10")
    expect(volume).to_have_attribute("aria-invalid", "true")
    expect(dialog.get_by_role("alert")).to_contain_text("ABV cannot exceed 100%")
    volume.fill("330 + 170")
    expect(dialog).to_contain_text("5.07–6.08%")
    remember.check()
    method.check()
    dialog.get_by_label("Volume (mL)", exact=True).fill("375")
    dialog.get_by_label("ABV (%)").fill("4.8")
    expect(dialog).to_contain_text("3.6%")
    display.select_option("AU")
    page.reload()
    pinned.click()
    expect(method).to_be_checked()
    expect(volume).to_have_value("330 + 170")
    expect(display).to_have_value("AU")
    expect(dialog).to_contain_text("3.6%")
    dialog.get_by_role("button", name="Clear final volume").click()
    expect(volume).to_be_focused()
    expect(dialog).to_contain_text("4.8%")
    page.keyboard.type("500")
    expect(volume).to_have_value("500")
    volume.fill("   ")
    expect(volume).to_have_value("375")
    expect(dialog.get_by_role("button", name="Clear final volume")).to_have_count(0)
    method.press("ArrowLeft")
    expect(count).to_have_value("2")
    remember.uncheck()
    expect(count).to_have_value("2")
    method.check()
    page.keyboard.press("Escape")
    pinned.click()
    expect(remember).not_to_be_checked()
    expect(method).to_be_checked()
    expect(display).to_have_value("AU")
    expect(dialog.get_by_label("Volume (mL)", exact=True)).to_have_value("0")
    dialog.get_by_role("radio", name="Standard drinks").check()
    expect(count).to_have_value("0")


@pytest.mark.parametrize(("width", "mobile"), [(760, False)])
@pytest.mark.parametrize("remembered", [False, True])
def test_failed_storage_write_keeps_the_actual_memory_setting(calculator_page: Page, remembered: bool) -> None:
    page = calculator_page
    page.goto("/mod-web/settings?utility=standard_drinks")
    dialog = page.get_by_role("dialog")
    remember = dialog.get_by_role("checkbox", name="Remember drinks")
    remember.set_checked(remembered)
    page.evaluate("() => { Storage.prototype.setItem = () => { throw new DOMException('Storage blocked'); }; }")
    remember.click()
    expect(dialog.get_by_role("alert")).to_contain_text("Cannot update saved drinks")
    expect(remember).to_be_checked(checked=remembered)
    dialog.get_by_role("textbox", name="Count", exact=True).fill("2")
    expect(dialog.locator(".total")).to_contain_text("2 CH drinks")


@pytest.mark.parametrize(("width", "mobile"), [(760, False)])
def test_disabling_memory_stops_other_tabs_saving_drinks(calculator_page: Page) -> None:
    page = calculator_page
    page.goto("/mod-web/settings?utility=standard_drinks")
    remember = page.get_by_role("checkbox", name="Remember drinks")
    count = page.get_by_role("textbox", name="Count", exact=True)
    count.fill("2")
    remember.check()
    with page.expect_popup() as opened:
        page.evaluate("() => { window.open(location.href + '?utility=standard_drinks'); }")
    with opened.value as other:
        other_count = other.get_by_role("textbox", name="Count", exact=True)
        expect(other_count).to_have_value("2")
        other_count.fill("3")
        remember.uncheck()
        expect(other.get_by_role("checkbox", name="Remember drinks")).not_to_be_checked()
        expect(other_count).to_have_value("3")
        other_count.fill("4")
        other.keyboard.press("Escape")
        expect(other.get_by_role("dialog")).to_have_count(0)
    page.keyboard.press("Escape")
    page.locator(".account-shortcuts").get_by_role("link", name="Standard drinks").click()
    expect(remember).not_to_be_checked()
    expect(count).to_have_value("0")


@pytest.mark.parametrize(("width", "mobile"), [(760, False)])
def test_new_rows_use_the_last_edited_method(calculator_page: Page) -> None:
    page = calculator_page
    page.goto("/mod-web/settings?utility=standard_drinks")
    dialog = page.get_by_role("dialog")
    add = dialog.get_by_role("button", name="Add drink")
    add.click()
    dialog.get_by_role("group", name="Drink 2").get_by_role("radio", name="Volume & ABV").check()
    dialog.get_by_role("textbox", name="Count", exact=True).fill("1")
    add.click()
    third = dialog.get_by_role("group", name="Drink 3")
    expect(third.get_by_role("textbox", name="Count", exact=True)).to_be_focused()


@pytest.mark.parametrize(("width", "mobile"), [(320, True), (760, False)])
def test_entry_method_toggles_anywhere(calculator_page: Page, mobile: bool) -> None:
    page = calculator_page
    page.goto("/mod-web/settings?utility=standard_drinks")
    row = page.get_by_role("group", name="Drink 1", exact=True)
    latch, standard, beverage = entry_method(row)
    expect(latch.locator(".toggle-rail.choice")).to_be_visible()
    expect(latch.locator(".mark")).to_have_count(0)
    expect(latch.get_by_text("Standard drinks", exact=True)).to_be_visible()
    expect(latch.get_by_text("Volume & ABV", exact=True)).to_be_visible()
    expect(standard).to_be_checked()
    box = latch.bounding_box()
    assert box
    press = latch.tap if mobile else latch.click
    width, height = box["width"], box["height"]
    # A native radio's rounded hit area would leave the corners unreachable.
    for x, y in (
        (2, 2),
        (width / 2, 6),
        (width - 2, 2),
        (width / 4, height / 2),
        (width * 3 / 4, height / 2),
        (2, height - 2),
        (width - 2, height - 2),
    ):
        for method in (beverage, standard):
            press(position={"x": x, "y": y})
            expect(method).to_be_checked()
            expect(method).to_be_focused()

    # Cancellation must leave the arrow keys operating from the selected option.
    x, y = box["x"] + width / 4, box["y"] + height / 2
    if mobile:
        with touch_at(page.context.new_cdp_session(page), x, y, cancel=True) as move:
            move(width / 2, 0)
    else:
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x, y + height)
        page.mouse.up()
    expect(standard).to_be_checked()
    expect(standard).to_be_focused()
    page.keyboard.press("ArrowRight")
    expect(beverage).to_be_checked()


@pytest.mark.parametrize(("width", "mobile"), [(320, True), (760, False)])
def test_shandy_and_entry_method_drag(calculator_page: Page, width: int, mobile: bool) -> None:
    page = calculator_page
    page.goto("/mod-web/settings?utility=standard_drinks")
    dialog = page.get_by_role("dialog", name="Standard drinks")
    row = dialog.get_by_role("group", name="Drink 1", exact=True)
    method, standard, beverage = entry_method(row)
    expect(standard).to_be_checked()
    row.get_by_label("Country").select_option("UK")
    count = row.get_by_role("textbox", name="Count")
    count.fill("2")
    dialog.get_by_label("Final volume (mL)").fill("330 + 170")
    expect(dialog.get_by_role("region", name="Drink totals")).to_contain_text("4.06%")
    if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
        dialog.get_by_role("heading", name="Standard drinks", exact=True).click()
        dialog.screenshot(path=str(Path(directory) / f"standard-drinks-shandy-{width}.png"))
    box = method.bounding_box()
    assert box
    session = page.context.new_cdp_session(page) if mobile else None
    midpoint = box["width"] / 2
    y = box["height"] / 2

    def drag(start: float, end: float, expected: Locator) -> None:
        if session:
            swipe(session, x=box["x"] + start, y=box["y"] + y, dx=end - start, dy=0)
        else:
            method.drag_to(method, source_position={"x": start, "y": y}, target_position={"x": end, "y": y})
        expect(expected).to_be_checked()
        expect(expected).to_be_focused()

    # A drag selects the side it ends on, even if it never crossed the divider.
    drag(8, midpoint - 8, standard)
    drag(12, 22, standard)
    drag(midpoint + 12, midpoint + 22, beverage)
    drag(12, 22, standard)
    drag(midpoint - 12, midpoint + 12, beverage)
    assert method.bounding_box() == pytest.approx(box, abs=0.5)
    expect(method.locator(".toggle-rail")).to_have_css("--rail-position", "1")
    expect(row.get_by_label("ABV (%)")).to_be_visible()
    page.keyboard.press("ArrowLeft")
    expect(standard).to_be_checked()
    expect(standard).to_be_focused()
    expect(method.locator(".toggle-rail")).to_have_css("--rail-position", "0")
    expect(count).to_have_value("2")
    expect(row.get_by_label("Country")).to_have_value("UK")


@pytest.mark.parametrize(("width", "mobile"), [(760, False)])
def test_country_pins_with_open_source_and_unsaved_settings(calculator_page: Page, settings: SettingsFixture) -> None:
    page = calculator_page
    page.goto("/mod-web/settings")
    country = page.get_by_label("Country", exact=True)
    country.select_option("JP")
    pinned = page.locator(".account-shortcuts").get_by_role("link", name="Standard drinks")
    pinned.click()
    dialog = page.get_by_role("dialog", name="Standard drinks")
    codes = dialog.locator("tr.pinned .code")
    expect(codes).to_have_text(["AU", "UK", "FI", "CH"])
    dialog.get_by_role("textbox", name="Count", exact=True).fill("2")
    expect(dialog.locator(".total")).to_contain_text("2 CH drinks")
    calculations: list[str] = []
    page.on("request", lambda request: calculations.append(request.url) if request.url.endswith("/calculate") else None)
    dialog.get_by_label("Display total in").select_option("US")
    expect(dialog.locator(".total")).to_contain_text("1.43–1.71 US drinks")
    expect(dialog.locator("tbody .code")).to_have_text(["AU", "UK", "FI", "CH", "US"])
    dialog.get_by_role("button", name="Australia source").click()
    dialog.locator(".grip").last.drag_to(dialog.locator("tr[data-row-detail]"))
    expect(codes).to_have_text(["CH", "AU", "UK", "FI"])
    dialog.get_by_role("button", name="Unpin FI").press("Alt+ArrowUp")
    expect(codes).to_have_text(["CH", "AU", "FI", "UK"])
    dialog.get_by_role("button", name="Unpin AU").click()
    expect(codes).to_have_text(["CH", "FI", "UK"])
    expect(dialog.get_by_role("button", name="Unpin FI")).to_be_focused()
    dialog.get_by_role("button", name="Show all").click()
    dialog.get_by_role("button", name="Pin JP", exact=True).click()
    expect(codes).to_have_text(["JP", "CH", "FI", "UK"])
    assert not calculations
    dialog.get_by_role("button", name="Reset").click()
    page.keyboard.press("Escape")
    expect(country).to_have_value("JP")
    page.get_by_role("button", name="Save changes").click()
    expect(page.locator(".save-status")).to_have_text("Saved")
    saved = settings[1].get(user_id=42)
    assert saved.pinned_drink_units == ("JP", "CH", "FI", "UK")
    assert saved.country == Country.JAPAN
