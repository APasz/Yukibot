"""Guest access, deterministic calculation and compatibility with Settings and chat."""

import os
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from playwright.sync_api import Request, expect

from checks.user_settings_frontend_check import SettingsFixture
from checks.user_settings_frontend_check import settings as settings
from checks.utility_browser import guest_page
from discord_time import MAX_TIME_INPUT_LENGTH, ROUNDING_LABELS, TimeInputKind, TimestampStyle
from web_api.browser import DISCORD_TIME_PREFIX, MAX_BROWSER_JSON_BYTES
from web_api.discord_time_routes import DiscordTimeRequest, create_discord_time_router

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
        assert result["timezone_code"] == "AEDT"
        assert result["input_kind"] == "duration"
        assert result["reference_date"] == "2026-10-03"
        assert result["next_midnight"] == datetime.fromisoformat("2026-10-04T00:00+10:00").timestamp()
        assert result["epoch"] == datetime.fromisoformat(result["local_time"]).timestamp()
        assert result["tokens"] == {style: style.token(result["epoch"]) for style in TimestampStyle}
        for style, token in result["tokens"].items():
            assert f'data-mod-chat-time-style="{style}"' in service._chat_markup_html(token)
        payload = {**_REQUEST, "mode": "exact", "value": "2026-10-04T09:00+11:00"}
        exact = client.post(_CALCULATE, json=payload, headers=_GUEST).json()
        assert exact["timezone_name"] == "UTC+11:00"
        assert exact["input_kind"] == "zoned"
        assert exact["tokens"] == result["tokens"]
    assert store.get(user_id=42, refresh=True) == before


def test_reference_can_be_reused_for_rounding_without_drift(calculator: SettingsFixture) -> None:
    client, *_ = calculator
    result = client.post(_CALCULATE, json=_REQUEST, headers=_GUEST).json()
    replay = {**_REQUEST, "reference": result["reference"]}
    assert result == client.post(_CALCULATE, json=replay, headers=_GUEST).json()


@pytest.mark.parametrize(("value", "zone", "kind", "day"), [
    ("UTC 10:00 2026-01-01", "UTC", "zoned", "2026-01-01"),
    ("2026-01-01T10:00-05:00", "UTC-05:00", "zoned", "2026-01-01"),
    ("Melbourne 10:00 2026-01-01", "Australia/Melbourne", "zoned", "2026-01-02"),
    ("01/01/26 10:00", "Australia/Melbourne", "wall", "2026-01-02"),
    ("20260101", "Australia/Melbourne", "wall", "2026-01-02"),
    ("+20260101", "Australia/Melbourne", "epoch", "2026-01-02"),
    ("0", "Australia/Melbourne", "epoch", "2026-01-02"),
])
def test_explicit_zone_controls_calendar_date(
    calculator: SettingsFixture, value: str, zone: str, kind: TimeInputKind, day: str,
) -> None:
    payload = {**_REQUEST, "mode": "exact", "value": value, "reference": "2026-01-01T20:00Z"}
    result = calculator[0].post(_CALCULATE, json=payload, headers=_GUEST).json()
    assert result["timezone_name"] == zone
    assert result["input_kind"] == kind
    assert result["reference_date"] == day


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


@pytest.mark.parametrize("zone", ["", "Fake/City"])
def test_invalid_timezone_can_be_replaced_by_an_inline_offset(calculator: SettingsFixture, zone: str) -> None:
    client, *_ = calculator
    for mode, value in (("relative", "1d"), ("exact", "0"), ("exact", "1970-01-01")):
        response = client.post(_CALCULATE, json={"mode": mode, "value": value, "timezone_name": zone}, headers=_GUEST)
        assert response.status_code == 422
        assert response.json()["detail"][0]["loc"][-1] == "timezone_name"
    payload = {"mode": "exact", "value": "1970-01-01T05:45+05:45", "timezone_name": zone}
    result = client.post(_CALCULATE, json=payload, headers=_GUEST).json()
    assert result["epoch"] == 0
    assert result["timezone_name"] == "UTC+05:45"


@pytest.mark.parametrize(("mode", "hint"), [("exact", "Unix epoch"), ("relative", "non-zero duration")])
def test_empty_time_explains_expected_input(calculator: SettingsFixture, mode: str, hint: str) -> None:
    payload = {**_REQUEST, "mode": mode, "value": ""}
    response = calculator[0].post(_CALCULATE, json=payload, headers=_GUEST)
    assert response.status_code == 422
    assert hint in response.json()["detail"]


def test_historical_local_time_and_epoch_represent_the_same_instant(calculator: SettingsFixture) -> None:
    client, *_ = calculator
    payload = {**_REQUEST, "mode": "exact", "value": "1800-01-01"}
    result = client.post(_CALCULATE, json=payload, headers=_GUEST).json()
    assert datetime.fromisoformat(result["local_time"]).timestamp() == result["epoch"]


browser_check = pytest.mark.skipif(not os.environ.get("YUKIBOT_SETTINGS_BROWSER"), reason="Opt-in Chromium integration check")


def _calculation(request: Request) -> DiscordTimeRequest:
    body = request.post_data
    assert body is not None
    return DiscordTimeRequest.model_validate_json(body)


@browser_check
@pytest.mark.parametrize(("width", "mobile"), [(320, True), (600, False), (760, False)])
def test_discord_time_dialog(calculator: SettingsFixture, width: int, mobile: bool) -> None:
    _, store, *_ = calculator
    before = store.get(user_id=42)
    with guest_page(calculator, width, mobile) as page:
        page.add_init_script("""Object.defineProperty(navigator, 'clipboard', {
            value: {writeText: async code => { window.copied = code; }}
        })""")
        page.goto("/mod-web?utility=discord_time&foo=bar#test")
        dialog = page.get_by_role("dialog", name="Discord Time")
        exact = dialog.get_by_label("Date & time", exact=True)
        zone = dialog.get_by_role("combobox", name="Timezone", exact=True)
        copy = dialog.get_by_role("button", name="Copy Full date & time")
        expect(copy).to_be_enabled()
        expect(dialog.locator(".copy")).to_have_count(len(TimestampStyle))
        assert page.url.endswith("/mod-web/settings?foo=bar#test")
        zone.fill("Melbourne")
        dialog.get_by_role("option", name="Australia/Melbourne").click()
        exact.fill("26/12/2026 18:30")
        token = "<t:1798270200:F>"
        relative = "<t:1798270200:R>"
        expect(copy).to_have_attribute("data-tooltip", token)
        exact.blur()
        assert dialog.locator(".dialog-body").evaluate("el => el.scrollWidth <= el.clientWidth")
        assert dialog.locator(".dialog-heading").evaluate("el => el.clientHeight < 60")
        if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
            page.screenshot(path=str(Path(directory) / f"discord-time-{width}.png"))
        copy.click()
        assert page.evaluate("window.copied") == token
        dialog.get_by_role("button", name="Copy Relative time").click()
        assert page.evaluate("window.copied") == relative
        dialog.get_by_role("button", name="Choose a date").click()
        calendar = dialog.get_by_role("group", name="Calendar")
        expect(calendar.locator("button[aria-pressed=true]")).to_have_text("26")
        expect(calendar.locator("button[aria-pressed=true]")).to_be_focused()
        expect(calendar.get_by_role("button")).to_have_count(46)
        assert dialog.locator(".dialog-body").evaluate("el => el.scrollWidth <= el.clientWidth")
        if directory:
            page.screenshot(path=str(Path(directory) / f"discord-calendar-{width}.png"))
        calendar.locator("button[aria-pressed=true]").press("ArrowRight")
        page.keyboard.press("Enter")
        expect(calendar.locator("button[aria-pressed=true]")).to_have_text("27")
        dialog.get_by_role("button", name="+15 m").click()
        expect(dialog.get_by_label("Time", exact=True)).to_have_value("18:45")
        dialog.get_by_role("button", name="Done").click()
        expect(exact).to_have_value("27/12/2026 18:45")
        exact.fill("05/04/2026 02:30")
        expect(dialog.get_by_role("alert")).to_contain_text("+11:00 or +10:00")
        expect(copy).to_be_disabled()
        exact.fill("05/04/2026 02:30+10:00")
        expect(copy).to_be_enabled()
        expect(zone).to_have_value("Australia/Melbourne")
        exact.blur()
        expect(exact).to_have_value("05/04/2026 02:30")
        expect(zone).to_have_value("UTC+10:00")
        assert store.get(user_id=42) == before
        dialog.get_by_role("button", name="Save timezone as default").click()
        expect(dialog.locator(".save")).to_have_text("Default")
        assert store.get(user_id=42).timestamp.timezone_name == "UTC+10:00"
        preferred = dialog.get_by_role("button", name="Star Long date")
        preferred.press("Enter")
        expect(preferred).to_have_attribute("aria-pressed", "true")
        expect(preferred).to_be_focused()
        dialog.get_by_role("tab", name="Duration").click()
        duration = dialog.get_by_label("From now")
        expect(copy).to_be_enabled()
        before_error = dialog.locator(".formats").bounding_box()
        duration.fill("invalid")
        expect(dialog.get_by_role("alert")).to_contain_text("non-zero duration")
        expect(duration).to_have_attribute("aria-invalid", "true")
        expect(duration).to_have_css("animation-name", "shake")
        expect(copy).to_be_disabled()
        assert dialog.locator(".formats").bounding_box() == before_error
        if directory:
            page.evaluate("Promise.all(document.getAnimations().map(animation => animation.finished))")
            page.screenshot(path=str(Path(directory) / f"discord-error-{width}.png"))
        page.emulate_media(reduced_motion="reduce")
        expect(duration).to_have_css("animation-name", "none")
        for hours in (8, 12):
            with page.expect_request("**" + _CALCULATE) as change:
                dialog.get_by_role("button", name=f"{hours} hours").click()
            assert _calculation(change.value).value == f"{hours}h"
            expect(copy).to_be_enabled()
        assert dialog.locator(".dialog-body").evaluate("el => el.scrollWidth <= el.clientWidth")
        with page.expect_request("**" + _CALCULATE) as preset:
            dialog.get_by_role("button", name="3 hours").click()
        expect(copy).to_be_enabled()
        expect(dialog.get_by_role("alert")).to_have_count(0)
        rounding = dialog.get_by_label("Round to nearest")
        rounding.focus()
        with page.expect_request("**" + _CALCULATE) as rounded:
            rounding.select_option("H")
        reference = _calculation(preset.value).reference
        assert reference is not None and reference == _calculation(rounded.value).reference
        expect(dialog).to_have_attribute("aria-busy", "false")
        expect(rounding).to_be_focused()
        expect(copy).to_be_enabled()
        dialog.get_by_role("button", name="Reset").click()
        expect(exact).to_be_visible()
        expect(zone).to_have_value("UTC+10:00")
        dialog.get_by_role("button", name="Close dialog").click()
        expect(page.locator("#settings-timezone")).to_have_value("UTC+10:00")
        expect(page.get_by_role("button", name="Save changes")).to_be_disabled()
        saved = store.get(user_id=42).timestamp
        assert saved.default_style == "D" and saved.style == before.timestamp.style and saved.rounding_unit == "H"


@browser_check
def test_star_order_survives_reopen_and_restores_the_command_default(calculator: SettingsFixture) -> None:
    _, store, *_ = calculator
    original = store.get(user_id=42).timestamp
    with guest_page(calculator, 760, False) as page:
        url = "/mod-web/settings?utility=discord_time"
        page.goto(url)
        dialog = page.get_by_role("dialog", name="Discord Time")
        order = dialog.locator(".formats .row strong")
        styles = [style.value for style in TimestampStyle]
        expect(order).to_have_text(styles)
        expect(dialog.locator(".preference[aria-pressed=true]")).to_have_count(0)
        relative = dialog.get_by_role("button", name="Star Relative time")
        date = dialog.get_by_role("button", name="Star Long date")
        relative.click()
        expect(relative).to_have_attribute("aria-pressed", "true")
        date.click()
        starred = ["R", "D", *(style for style in styles if style not in ("R", "D"))]
        expect(order).to_have_text(starred)
        assert store.get(user_id=42).timestamp.default_style == "R"
        page.goto(url)
        expect(order).to_have_text(starred)
        relative.click()
        expect(relative).to_have_attribute("aria-pressed", "false")
        expect(order.first).to_have_text("D")
        assert store.get(user_id=42).timestamp.default_style == "D"
        date.click()
        expect(order).to_have_text(styles)
        assert store.get(user_id=42).timestamp == original


@browser_check
def test_saving_timezone_preserves_settings_draft(calculator: SettingsFixture) -> None:
    _, store, *_ = calculator
    with guest_page(calculator, 760, False) as page:
        page.goto("/mod-web/settings")
        draft = page.locator("#settings-timezone")
        draft.fill("Europe/London")
        draft.press("Tab")
        page.get_by_label("Utilities", exact=True).click()
        page.locator(".utility-menu").get_by_role("link", name="Discord Time").click()
        dialog = page.get_by_role("dialog", name="Discord Time")
        zone = dialog.get_by_role("combobox", name="Timezone", exact=True)
        zone.fill("Invalid/Zone")
        expect(zone).to_have_attribute("aria-invalid", "true")
        expect(dialog.get_by_role("alert")).to_contain_text("IANA")
        zone.fill("Asia/Tokyo")
        zone.press("Escape")
        dialog.get_by_role("button", name="Save timezone as default").click()
        expect(dialog.locator(".save")).to_have_text("Default")
        dialog.get_by_role("button", name="Close dialog").click()
        expect(draft).to_have_value("Europe/London")
        assert store.get(user_id=42).timestamp.timezone_name == "Asia/Tokyo"
        page.get_by_role("button", name="Save changes").click()
        expect(page.locator(".save-status")).to_have_text("Saved")
        assert store.get(user_id=42).timestamp.timezone_name == "Europe/London"


@browser_check
def test_discord_time_recovers_from_denied_clipboard_and_conflicting_defaults(calculator: SettingsFixture) -> None:
    _, store, *_ = calculator
    with guest_page(calculator, 760, False) as page:
        page.add_init_script("Object.defineProperty(navigator, 'clipboard', {value: undefined})")
        page.goto("/mod-web/settings?utility=discord_time")
        dialog = page.get_by_role("dialog", name="Discord Time")
        exact = dialog.get_by_label("Date & time", exact=True)
        exact.fill("0")
        copy = dialog.get_by_role("button", name="Copy Short time", exact=True)
        expect(copy).to_have_attribute("data-tooltip", "<t:0:t>")
        copy.click()
        manual = dialog.get_by_label("Clipboard unavailable", exact=False)
        expect(manual).to_have_value("<t:0:t>")
        expect(manual).to_be_focused()
        exact.fill("25/12/2026 12:30")
        expect(manual).not_to_be_attached()
        original = store.get(user_id=42)
        newer = original.model_copy(update={"timestamp": original.timestamp.model_copy(update={"timezone_name": "UTC+04:00"})})
        store.set(user_id=42, settings=newer)
        prefer = dialog.get_by_role("button", name="Star Long date")
        prefer.click()
        reload_defaults = dialog.get_by_role("button", name="Reload defaults")
        expect(reload_defaults).to_be_visible()
        expect(prefer).to_be_disabled()
        reload_defaults.click()
        expect(exact).to_have_value("25/12/2026 12:30")
        expect(dialog.get_by_role("combobox", name="Timezone", exact=True)).to_have_value("UTC+04:00")
        expect(prefer).to_be_enabled()
        assert store.get(user_id=42) == newer
        prefer.click()
        expect(dialog.locator(".preference[aria-pressed=true]")).to_contain_text("Long date")
        dialog.get_by_role("button", name="Reset").click()
        expect(dialog.get_by_role("combobox", name="Timezone", exact=True)).to_have_value("UTC+04:00")
        assert store.get(user_id=42).timestamp.timezone_name == "UTC+04:00"
        dialog.get_by_role("button", name="Close dialog").click()
        expect(page.locator("#settings-timezone")).to_have_value("UTC+04:00")
        expect(page.get_by_role("button", name="Save changes")).to_be_disabled()


@browser_check
def test_inline_timezone_edits_and_pinned_instants(calculator: SettingsFixture) -> None:
    _, store, *_ = calculator
    before = store.get(user_id=42)
    with guest_page(calculator, 760, False) as page:
        page.goto("/mod-web/settings?utility=discord_time")
        dialog = page.get_by_role("dialog", name="Discord Time")
        exact = dialog.get_by_label("Date & time", exact=True)
        zone = dialog.get_by_role("combobox", name="Timezone", exact=True)
        copy = dialog.get_by_role("button", name="Copy Short time", exact=True)
        expect(copy).to_be_enabled()
        calculations: list[str] = []

        def record(request: Request) -> None:
            if request.url.endswith(_CALCULATE):
                calculations.append(_calculation(request).value)

        page.on("request", record)
        exact.focus()
        exact.evaluate("""input => {
            input.value = 'Melbourne 09:00 2026-10-03';
            input.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertFromPaste' }));
        }""")
        expect(exact).to_have_value("03/10/2026 09:00")
        expect(zone).to_have_value("Australia/Melbourne")
        dialog.get_by_role("button", name="+1 day").click()
        expect(copy).to_have_attribute("data-tooltip", TimestampStyle.SHORT_TIME.token(
            int(datetime.fromisoformat("2026-10-04T09:00+11:00").timestamp()),
        ))
        assert calculations == ["Melbourne 09:00 2026-10-03", "04/10/2026 09:00"]
        exact.fill("1970-01-01T05:45+05:45")
        exact.press("Enter")
        expect(exact).to_have_value("01/01/1970 05:45")
        expect(zone).to_have_value("UTC+05:45")
        expect(copy).to_have_attribute("data-tooltip", "<t:0:t>")
        zone.fill("UTC")
        zone.press("Tab")
        expect(exact).to_have_value("01/01/1970 05:45")
        expect(copy).to_have_attribute("data-tooltip", "<t:20700:t>")
        exact.fill("0")
        expect(copy).to_have_attribute("data-tooltip", "<t:0:t>")
        dialog.get_by_role("button", name="Choose a date").click()
        zone.fill("UTC-05:00")
        zone.press("Tab")
        expect(dialog.get_by_label("Time", exact=True)).to_have_value("19:00")
        expect(dialog.locator(".days [aria-pressed=true]")).to_have_text("31")
        expect(copy).to_have_attribute("data-tooltip", "<t:0:t>")
        dialog.get_by_role("button", name="Done").click()
        with page.expect_request("**" + _CALCULATE) as now:
            dialog.get_by_role("button", name="Now").click()
        instant = TimestampStyle.SHORT_TIME.token(int(_calculation(now.value).value))
        expect(copy).to_have_attribute("data-tooltip", instant)
        zone.fill("Asia/Tokyo")
        zone.press("Tab")
        expect(copy).to_have_attribute("data-tooltip", instant)
        exact.fill("1970-01-01T01:00Z")
        zone.fill("UTC+01:00")
        zone.press("Tab")
        expect(exact).to_have_value("01/01/1970 01:00")
        expect(zone).to_have_value("UTC+01:00")
        expect(copy).to_have_attribute("data-tooltip", "<t:0:t>")
        assert store.get(user_id=42) == before


@browser_check
def test_adjustments_preserve_the_original_timezone_behaviour(calculator: SettingsFixture) -> None:
    with guest_page(calculator, 760, False) as page:
        page.goto("/mod-web/settings?utility=discord_time")
        dialog = page.get_by_role("dialog", name="Discord Time")
        exact = dialog.get_by_label("Date & time", exact=True)
        zone = dialog.get_by_role("combobox", name="Timezone", exact=True)
        copy = dialog.get_by_role("button", name="Copy Short time", exact=True)

        def expect_instant(iso: str) -> None:
            epoch = int(datetime.fromisoformat(iso).timestamp())
            expect(copy).to_have_attribute("data-tooltip", TimestampStyle.SHORT_TIME.token(epoch))

        zone.fill("Australia/Melbourne")
        exact.fill("04/10/2026 01:45")
        expect_instant("2026-10-04T01:45+10:00")
        dialog.get_by_role("button", name="+1 hour").click()
        expect(exact).to_have_value("04/10/2026 03:45")
        zone.fill("UTC")
        zone.press("Tab")
        expect_instant("2026-10-04T03:45Z")
        dialog.get_by_role("button", name="Choose a date").click()
        dialog.get_by_role("button", name="+15 m").click()
        zone.fill("UTC-05:00")
        zone.press("Tab")
        expect(dialog.get_by_label("Time", exact=True)).to_have_value("04:00")
        expect_instant("2026-10-04T04:00-05:00")
        dialog.get_by_role("button", name="Done").click()
        exact.fill("0")
        expect_instant("1970-01-01T00:00Z")
        dialog.get_by_role("button", name="+1 hour").click()
        zone.fill("Australia/Melbourne")
        zone.press("Tab")
        expect_instant("1970-01-01T01:00Z")
        dialog.get_by_role("button", name="+1 day").click()
        expect_instant("1970-01-02T01:00Z")
        zone.fill("UTC")
        zone.press("Tab")
        expect_instant("1970-01-02T01:00Z")
        expect(exact).to_have_value("02/01/1970 01:00")

        exact.fill("Melbourne 01:30 2026-04-05")
        exact.press("Enter")
        expect_instant("2026-04-05T01:30+11:00")
        step = dialog.get_by_role("button", name="+1 hour")
        step.click()
        expect_instant("2026-04-05T02:30+11:00")
        step.click()
        expect_instant("2026-04-05T02:30+10:00")
        dialog.get_by_role("tab", name="Duration").click()
        dialog.get_by_role("tab", name="Exact time").click()
        expect_instant("2026-04-05T02:30+10:00")
        zone.fill("UTC")
        zone.press("Tab")
        expect_instant("2026-04-05T02:30Z")


@browser_check
def test_committed_zone_survives_an_immediate_tab_switch(calculator: SettingsFixture) -> None:
    with guest_page(calculator, 760, False) as page:
        page.goto("/mod-web/settings?utility=discord_time")
        dialog = page.get_by_role("dialog", name="Discord Time")
        zone = dialog.get_by_role("combobox", name="Timezone", exact=True)
        zone.fill("invalid")
        expect(zone).to_have_attribute("aria-invalid", "true")
        exact = dialog.get_by_label("Date & time", exact=True)
        exact.fill("1970-01-01T05:45+05:45")
        dialog.get_by_role("tab", name="Duration").click()
        expect(zone).to_have_value("UTC+05:45")
        expect(dialog.get_by_role("button", name="Copy Short time", exact=True)).to_be_enabled()
        dialog.get_by_role("tab", name="Exact time").click()
        expect(exact).to_have_value("01/01/1970 05:45")
        expect(dialog.get_by_role("button", name="Copy Short time", exact=True)).to_be_enabled()
        exact.clear()
        expect(dialog.get_by_role("alert")).to_contain_text("Unix epoch")
        dialog.get_by_role("button", name="Choose a date").click()
        clock = dialog.get_by_label("Time", exact=True)
        expect(clock).to_have_value("05:45")
        clock.clear()
        done = dialog.get_by_role("button", name="Done")
        expect(done).to_be_disabled()
        clock.fill("07:30")
        done.click()
        expect(exact).to_have_value("01/01/1970 07:30")


@browser_check
def test_calendar_midnight_refresh_does_not_move_the_selected_time(calculator: SettingsFixture) -> None:
    with guest_page(calculator, 760, False) as page, patch("web_api.discord_time_routes.datetime", wraps=datetime) as clock:
        clock.now.return_value = datetime.fromisoformat("2026-12-31T23:59:55Z")
        page.clock.install()
        page.goto("/mod-web/settings?utility=discord_time")
        dialog = page.get_by_role("dialog", name="Discord Time")
        exact = dialog.get_by_label("Date & time", exact=True)
        exact.fill("2026-12-29T13:00Z")
        exact.press("Enter")
        expect(exact).to_have_value("29/12/2026 13:00")
        dialog.get_by_role("button", name="Choose a date").click()
        today = dialog.locator('.days [aria-current="date"]')
        expect(today).to_have_text("31")
        clock.now.return_value = datetime.fromisoformat("2027-01-01T00:00:01Z")
        page.clock.fast_forward(6000)
        expect(today).to_have_text("1")
        expect(dialog.locator(".days [aria-pressed=true]")).to_have_text("29")
        dialog.get_by_role("button", name="Done").click()
        dialog.get_by_role("button", name="Tomorrow 09:00").click()
        expect(exact).to_have_value("02/01/2027 09:00")
