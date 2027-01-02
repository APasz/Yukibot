"""Account Settings API, persistence, and responsive browser regressions."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, cast
from unittest.mock import patch

import pytest
from fastapi import FastAPI, Request

import config
import identity
from _security import Power_Level
from checks.browser_layout import (
    assert_connected,
    background_colour,
    chromium_session,
    error_toast,
    foreground_rgba,
)
from checks.user_settings_helpers import SettingsFixture, settings_server
from checks.user_settings_helpers import settings as settings
from discord_time import RoundingUnit, TimestampStyle
from user_preferences import (
    DateFormat,
    HiddenValueStyle,
    ModWebTimestampSettings,
    ModWebUserPlateAction,
    ModWebUserPlateSettings,
    ModWebUserSettings,
    PinnedAction,
    PowerButtonSettings,
    PowerButtonStyle,
    UserSettingsAuthorityUpgradeRequiredError,
)
from web_api.browser import MAX_BROWSER_JSON_BYTES
from web_api.unit_routes import create_unit_router
from web_api.user_settings_models import UserSettingsConfiguration, UserSettingsProfile, UserSettingsSaveResult

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page


AUTH = {"x-test-level": "visitor"}


def configuration(settings: SettingsFixture, *, level: Power_Level = Power_Level.visitor) -> UserSettingsConfiguration:
    return UserSettingsConfiguration.model_validate_json(
        settings[0].get("/api/user-settings/config", headers={"x-test-level": level.name}).content
    )


def test_settings_page_authentication_and_utility_links(
    settings: SettingsFixture,
) -> None:
    client, _, _, _ = settings
    response = client.get("/mod-web/settings", follow_redirects=False)
    assert response.status_code == 303
    assert "next_path=" in response.headers["location"] and "settings" in response.headers["location"]
    response = client.get("/mod-web/settings", headers=AUTH)
    assert response.status_code == 200 and "_nicegui" not in response.text and "socket.io" not in response.text
    assert response.headers["cache-control"] == "no-store"
    assert client.get("/api/user-settings/config").status_code == 401
    assert client.get("/api/user-settings/config", headers={"x-test-level": "guest"}).status_code == 200
    config_data = configuration(settings)
    assert config_data.identity.discord_name == "Finch"
    assert config_data.identity.display_alias is None
    assert {option.key: option.default for option in config_data.colors} == {
        "primary_color_hex": "#8B5CF6",
        "positive_color_hex": "#4FBF8B",
        "warning_color_hex": "#F59E0B",
        "negative_color_hex": "#F87171",
        "info_color_hex": "#60A5FA",
    }
    settings_link = next(link for link in config_data.identity.utilities if link.label == "Settings")
    assert settings_link.href == "/mod-web/settings" and not settings_link.new_tab
    pin, = config_data.identity.pinned_utilities
    assert pin.model_dump(exclude={"icon_only"}) == settings_link.model_dump()
    assert not pin.icon_only
    assert {option.value for option in config_data.actions} == set(ModWebUserPlateAction)
    settings_option = next(option for option in config_data.actions if option.value is ModWebUserPlateAction.SETTINGS)
    assert settings_option.icon == settings_link.icon == "settings"


def test_avatar_actions_follow_utility_access_and_preserve_unavailable_choices(settings: SettingsFixture) -> None:
    client, store, _, _ = settings
    config_data = configuration(settings)
    assert [action.label for action in config_data.avatar_actions] == [
        "Home", *(link.label for link in config_data.identity.utilities),
    ]
    assert config_data.identity.avatar_link == next(
        link for link in config_data.identity.utilities if link.label == "Profile"
    )
    payload = config_data.profile.model_dump(mode="json")
    plate = cast(dict[str, object], payload["values"]["user_plate"])
    assert plate.pop("avatar_action") == "aliases"
    assert UserSettingsProfile.model_validate(payload) == config_data.profile
    plate["avatar_action"] = "https://example.org/"
    assert client.put("/api/user-settings", headers=AUTH, json=payload).status_code == 422
    assert store.get(user_id=42) == config_data.profile.values

    guest = configuration(settings, level=Power_Level.guest)
    assert guest.identity.avatar_link is None
    assert {action.label for action in guest.avatar_actions} == {link.label for link in guest.identity.utilities}

    with patch.object(config, "INDEV", True):
        privileged = configuration(settings, level=Power_Level.root)
        assert "dev_previews" in {action.value for action in privileged.avatar_actions}
        plate["avatar_action"] = "dev_previews"
        saved = client.put("/api/user-settings", headers={"x-test-level": "root"}, json=payload)
        assert saved.status_code == 200
        assert saved.json()["identity"]["avatar_link"]["href"] == "/mod-web/dev/previews"
    restricted = configuration(settings)
    assert restricted.identity.avatar_link is None
    assert restricted.profile.values.user_plate.avatar_action == "dev_previews"
    assert "dev_previews" not in {action.value for action in restricted.avatar_actions}


@pytest.mark.parametrize(("action", "href"), [("home", "/mod-web"), ("log_out", "/auth/logout"), (None, None)])
def test_avatar_action_does_not_require_a_pin(settings: SettingsFixture, action: str | None, href: str | None) -> None:
    client, _, _, _ = settings
    payload = configuration(settings).profile.model_dump(mode="json")
    payload["values"]["user_plate"]["avatar_action"] = action
    response = client.put("/api/user-settings", headers=AUTH, json=payload)
    assert response.status_code == 200
    saved = configuration(settings)
    assert saved.profile.values.user_plate.avatar_action == action
    assert (saved.identity.avatar_link.href if saved.identity.avatar_link else None) == href
    assert [link.label for link in saved.identity.pinned_utilities] == ["Settings"]


@pytest.mark.skipif(not os.environ.get("YUKIBOT_SETTINGS_BROWSER"), reason="Opt-in Chromium integration check")
def test_avatar_options_refresh_when_access_changes_during_edit(settings: SettingsFixture) -> None:
    from playwright.sync_api import expect

    _, store, _, _ = settings
    with settings_server(settings) as base_url, chromium_session() as browser:
        page = browser.new_page(base_url=base_url, extra_http_headers=AUTH)
        page.goto("/mod-web/settings")
        action = page.get_by_role("combobox", name="Avatar action")
        aliases = action.get_by_role("option", name="Profile", exact=True)
        avatar = page.locator(".account-identity")
        save = page.get_by_role("button", name="Save changes")
        country = page.get_by_label("Country", exact=True)
        expect(aliases).to_be_enabled()
        page.set_extra_http_headers({"x-test-level": "guest"})
        country.select_option("AU")
        save.click()
        expect(avatar).to_have_accessible_name("Account · Guest")
        expect(aliases).to_have_count(0)
        expect(action.locator("option:checked")).to_be_disabled()
        assert store.get(user_id=42).user_plate.avatar_action is ModWebUserPlateAction.ALIASES
        page.set_extra_http_headers(AUTH)
        country.select_option("JP")
        save.click()
        expect(avatar).to_have_attribute("href", "/profile")
        expect(aliases).to_be_enabled()
        expect(action).to_have_value("aliases")


@pytest.mark.skipif(not os.environ.get("YUKIBOT_SETTINGS_BROWSER"), reason="Opt-in Chromium integration check")
def test_avatar_navigation_and_dialog_follow_saved_action(settings: SettingsFixture) -> None:
    from playwright.sync_api import expect

    client, _, service, _ = settings
    assert isinstance(client.app, FastAPI)
    client.app.include_router(create_unit_router(service))
    with settings_server(settings) as base_url, chromium_session() as browser:
        page = browser.new_page(base_url=base_url, extra_http_headers=AUTH)
        page.goto("/mod-web/settings?test=avatar")
        action = page.get_by_role("combobox", name="Avatar action")
        avatar = page.locator(".account-identity")
        save = page.get_by_role("button", name="Save changes")
        expect(action).to_have_value("aliases")
        expect(avatar).to_have_attribute("href", "/profile")
        action.select_option("home")
        expect(avatar).to_have_attribute("href", "/profile")
        page.get_by_role("button", name="Discard changes").click()
        expect(action).to_have_value("aliases")
        action.select_option("unit_converter")
        save.click()
        expect(avatar).to_have_attribute("aria-haspopup", "dialog")
        expect(avatar).to_have_attribute("href", "/mod-web/settings?utility=unit_converter")
        page.reload()
        expect(action).to_have_value("unit_converter")
        action.select_option("home")
        avatar.press("Enter")
        dialog = page.get_by_role("dialog", name="Unit converter")
        expect(dialog).to_be_visible()
        expect(page).to_have_url(f"{base_url}/mod-web/settings?test=avatar")
        with page.expect_response("**/api/user-settings") as response:
            dialog.get_by_label("Significant figures").select_option(label="4 sig. figs.")
        assert response.value.ok
        page.keyboard.press("Escape")
        expect(avatar).to_be_focused()
        expect(action).to_have_value("home")
        expect(avatar).to_have_accessible_name("Account · Visitor · Unit converter")
        expect(avatar).to_have_accessible_description("Finch")
        action.select_option(label="Tooltip only")
        save.click()
        expect(page.get_by_role("button", name="Account · Visitor", exact=True)).to_be_visible()
        avatar.click()
        expect(page.get_by_role("tooltip")).to_have_text("Finch")
        page.get_by_role("button", name="Reset pinned actions").click()
        expect(action).to_have_value("aliases")
        action.select_option("settings")
        save.click()
        expect(avatar).to_have_attribute("href", "/mod-web/settings")
        avatar.click()
        expect(page).to_have_url(f"{base_url}/mod-web/settings")


def test_settings_configuration_accepts_legacy_return_queries(settings: SettingsFixture) -> None:
    client, _, _, _ = settings
    current = client.get("/api/user-settings/config", headers=AUTH)
    legacy = client.get("/api/user-settings/config", headers=AUTH, params={"next_path": "/mod-web?node=erin#apps"})
    assert legacy.status_code == current.status_code == 200
    assert legacy.json() == current.json()


@pytest.mark.skipif(not os.environ.get("YUKIBOT_SETTINGS_BROWSER"), reason="Opt-in Chromium integration check")
@pytest.mark.parametrize("legacy", [False, True])
def test_settings_navigation_preserves_browser_back(settings: SettingsFixture, legacy: bool) -> None:
    from playwright.sync_api import expect

    with settings_server(settings) as base_url:
        with chromium_session() as browser:
            page = browser.new_page(base_url=base_url, extra_http_headers=AUTH)
            origin = f"{base_url}/mod-web/settings?node=erin#apps"
            page.goto(origin)
            if legacy:
                page.goto("/mod-web?utility=settings")
                expect(page).to_have_url(f"{base_url}/mod-web/settings?utility=settings")
            else:
                page.get_by_label("Utilities", exact=True).click()
                page.locator(".utility-menu").get_by_role("link", name="Settings", exact=True).click()
                expect(page).to_have_url(f"{base_url}/mod-web/settings")
            page.go_back()
            expect(page).to_have_url(origin)


def test_save_round_trips_existing_controls_without_losing_timestamp_defaults(
    settings: SettingsFixture,
) -> None:
    client, store, _, _ = settings
    profile = configuration(settings).profile
    assert profile.values.appearance.app_settings_page_size == 32
    assert profile.values.appearance.hidden_value_style is HiddenValueStyle.SEGMENTS
    payload = profile.model_dump(mode="json")
    del payload["values"]["appearance"]["hidden_value_style"]
    del payload["values"]["web_chat"]["date_format"]
    assert UserSettingsProfile.model_validate(payload) == profile
    payload["values"]["web_chat"]["date_format"] = "unknown"
    assert client.put("/api/user-settings", headers=AUTH, json=payload).status_code == 422
    payload["values"]["web_chat"]["date_format"] = "day_month_year"
    payload["values"]["appearance"]["app_settings_page_size"] = "all"
    payload["values"]["appearance"]["hidden_value_style"] = "spliced_type"
    payload["values"]["appearance"]["primary_color_hex"] = "#22c55e"
    payload["values"]["appearance"]["tooltip_above_on_touch_device"] = False
    payload["values"]["country"] = "AU"
    payload["values"]["timestamp"]["timezone_name"] = "Melbourne"
    payload["values"]["web_chat"]["use_24_hour_time"] = False
    payload["values"]["user_plate"]["pins"] = [
        {"action": "about", "icon_only": True}, {"action": "currency", "icon_only": False},
        {"action": "install_app", "icon_only": True},
    ]
    response = client.put("/api/user-settings", headers=AUTH, json=payload)
    assert response.status_code == 200, response.text
    saved = store.get(user_id=42)
    assert saved.appearance.primary_color_hex == "#22C55E"
    assert saved.appearance.app_settings_page_size == "all"
    assert saved.appearance.hidden_value_style is HiddenValueStyle.SPLICED_TYPE
    assert store.get(user_id=7).appearance.hidden_value_style is HiddenValueStyle.SEGMENTS
    assert not saved.appearance.tooltip_above_on_touch_device and not saved.web_chat.use_24_hour_time
    assert saved.web_chat.date_format is DateFormat.DAY_MONTH_YEAR
    assert store.get(user_id=7).web_chat.date_format is DateFormat.BROWSER
    assert saved.country is config.Country.AUSTRALIA
    assert len(saved.user_plate.pins) == 3
    assert saved.timestamp == ModWebTimestampSettings(
        timezone_name="Australia/Melbourne",
        style=TimestampStyle.FULL_DATE_TIME,
        rounding_unit=RoundingUnit.MINUTE,
    )
    result = UserSettingsSaveResult.model_validate_json(response.content)
    assert result.identity.css_variables["--mod-accent"] == "#22C55E"
    assert result.identity.css_variables["--mod-info"] == "#60A5FA"
    assert [(link.label, link.icon_only) for link in result.identity.pinned_utilities] == [
        ("Currency", False), ("About", True),
    ]
    assert not result.identity.tooltip_above_on_touch_device
    assert result.identity.date_time == saved.web_chat
    assert result.profile.values == saved
    reordered = result.profile.model_dump(mode="json")
    reordered["values"]["user_plate"]["pins"].reverse()
    noop = client.put("/api/user-settings", headers=AUTH, json=reordered)
    assert noop.status_code == 200
    unchanged = UserSettingsSaveResult.model_validate_json(noop.content)
    assert not unchanged.changed and unchanged.profile == result.profile


def test_power_button_preferences_are_optional_and_account_specific(settings: SettingsFixture) -> None:
    client, store, _, _ = settings
    config_data = configuration(settings)
    assert config_data.identity.power_buttons == config_data.defaults.appearance.power_buttons == PowerButtonSettings()
    payload = config_data.profile.model_dump(mode="json")
    appearance = cast(dict[str, object], payload["values"]["appearance"])
    del appearance["power_buttons"]
    assert UserSettingsProfile.model_validate(payload) == config_data.profile
    for key, value in (("app_kill", "unknown"), ("home_stop_error", "yes"), ("home_stop_error", 1)):
        appearance["power_buttons"] = {key: value}
        assert client.put("/api/user-settings", headers=AUTH, json=payload).status_code == 422
        assert store.get(user_id=42) == config_data.profile.values

    buttons = PowerButtonSettings(
        home_start_stop=PowerButtonStyle.PLAYBACK,
        app_start_stop=PowerButtonStyle.NEON,
        app_kill=PowerButtonStyle.LIGHT_BAR,
        home_stop_error=True,
    )
    appearance["power_buttons"] = buttons.model_dump(mode="json")
    response = client.put("/api/user-settings", headers=AUTH, json=payload)
    assert response.status_code == 200
    assert response.json()["identity"]["power_buttons"] == appearance["power_buttons"]
    assert store.get(user_id=42).appearance.power_buttons == configuration(settings).identity.power_buttons == buttons
    assert store.get(user_id=7).appearance.power_buttons == PowerButtonSettings()


def test_recipe_grid_is_optional_per_account_and_rejects_invalid_dimensions(settings: SettingsFixture) -> None:
    client, store, _, _ = settings
    profile = configuration(settings).profile
    payload = profile.model_dump(mode="json")
    automatic = {"columns": None, "rows": None, "slot_size": None}
    assert payload["values"].pop("recipe_grid") == automatic
    assert UserSettingsProfile.model_validate(payload) == profile
    for key, value in (("columns", 25), ("rows", 0), ("slot_size", 27), ("slot_size", "40")):
        payload["values"]["recipe_grid"] = {key: value}
        assert client.put("/api/user-settings", headers=AUTH, json=payload).status_code == 422
        assert store.get(user_id=42) == profile.values
    grid = {"columns": 9, "rows": None, "slot_size": 42}
    payload["values"]["recipe_grid"] = grid
    saved = client.put("/api/user-settings", headers=AUTH, json=payload)
    assert saved.status_code == 200
    assert configuration(settings).profile.values.recipe_grid.model_dump() == grid
    assert store.get(user_id=43).recipe_grid.model_dump() == automatic


def test_stale_save_and_invalid_forms_do_not_write_partial_settings(
    settings: SettingsFixture,
) -> None:
    client, store, _, _ = settings
    original = configuration(settings).profile
    for field, value in [
        ("timezone_name", "Not/A/Timezone"),
        ("style", "invalid"),
    ]:
        payload = original.model_dump(mode="json")
        payload["values"]["timestamp"][field] = value
        payload["values"]["appearance"]["primary_color_hex"] = "#123456"
        response = client.put("/api/user-settings", headers=AUTH, json=payload)
        assert response.status_code == 422
        assert store.get(user_id=42) == original.values
    for field, value in [("app_settings_page_size", 17), ("hidden_value_style", "unknown")]:
        payload = original.model_dump(mode="json")
        payload["values"]["appearance"][field] = value
        assert client.put("/api/user-settings", headers=AUTH, json=payload).status_code == 422
        assert store.get(user_id=42) == original.values
    payload = original.model_dump(mode="json")
    payload["values"]["user_plate"]["pins"] = [
        {"action": "settings", "icon_only": False}, {"action": "settings", "icon_only": True},
    ]
    assert client.put("/api/user-settings", headers=AUTH, json=payload).status_code == 422
    updated = original.values.model_copy(update={"country": config.Country.JAPAN})
    store.set(user_id=42, settings=updated)
    assert client.put("/api/user-settings", headers=AUTH, json=original.model_dump(mode="json")).status_code == 409
    assert store.get(user_id=42) == updated


def test_draft_cannot_follow_a_session_to_another_account(settings: SettingsFixture) -> None:
    client, store, _, _ = settings
    profile = configuration(settings).profile
    store.set(user_id=7, settings=profile.values)
    payload = profile.model_dump(mode="json")
    payload["values"]["country"] = "AU"
    response = client.put("/api/user-settings", headers={**AUTH, "x-test-user": "7"}, json=payload)
    assert response.status_code == 409
    assert store.get(user_id=7) == profile.values


def test_guests_can_still_edit_their_own_preferences(settings: SettingsFixture) -> None:
    client, store, _, _ = settings
    headers = {"x-test-level": "guest"}
    assert client.get("/mod-web/settings", headers=headers).status_code == 200
    payload = client.get("/api/user-settings/config", headers=headers).json()["profile"]
    payload["values"]["country"] = "AU"
    assert client.put("/api/user-settings", headers=headers, json=payload).status_code == 200
    assert store.get(user_id=42).country is config.Country.AUSTRALIA


def test_write_checks_revision_even_if_another_writer_runs_after_request_validation(settings: SettingsFixture) -> None:
    client, store, service, _ = settings
    profile = configuration(settings).profile
    original_save = service._backend.save_user_settings
    newer = profile.values.model_copy(update={"country": config.Country.JAPAN})

    def competing_save(*, user_id: int, settings: ModWebUserSettings, expected_revision: str | None = None) -> bool:
        store.set(user_id=user_id, settings=newer)
        return original_save(user_id=user_id, settings=settings, expected_revision=expected_revision)

    with patch.object(service._backend, "save_user_settings", side_effect=competing_save):
        response = client.put("/api/user-settings", headers=AUTH, json=profile.model_dump(mode="json"))
    assert response.status_code == 409
    assert store.get(user_id=42) == newer


def test_account_metadata_failure_cannot_turn_a_committed_save_into_an_error(settings: SettingsFixture) -> None:
    client, store, service, _ = settings
    profile = configuration(settings).profile
    payload = profile.model_dump(mode="json")
    payload["values"]["country"] = "AU"
    with patch.object(service, "_user_avatar_uri", side_effect=RuntimeError("Avatar unavailable")):
        with pytest.raises(RuntimeError, match="Avatar unavailable"):
            client.put("/api/user-settings", headers=AUTH, json=payload)
    assert store.get(user_id=42) == profile.values


def test_old_authority_returns_an_actionable_error_without_changing_settings(settings: SettingsFixture) -> None:
    client, store, service, _ = settings
    profile = configuration(settings).profile
    with patch.object(service._backend, "save_user_settings", side_effect=UserSettingsAuthorityUpgradeRequiredError):
        response = client.put("/api/user-settings", headers=AUTH, json=profile.model_dump(mode="json"))
    assert response.status_code == 503
    assert "Update the authority" in response.json()["detail"]
    assert store.get(user_id=42) == profile.values


def test_disconnected_save_finishes_its_owned_write(settings: SettingsFixture) -> None:
    import asyncio
    from threading import Event

    _, store, service, _ = settings
    profile = configuration(settings).profile
    requested = profile.values.model_copy(update={"country": config.Country.AUSTRALIA})
    payload = UserSettingsProfile(values=requested, revision=profile.revision)
    started, release = Event(), Event()
    original_save = service._backend.save_user_settings

    def delayed_save(*, user_id: int, settings: ModWebUserSettings, expected_revision: str | None = None) -> bool:
        started.set()
        if not release.wait(timeout=5):
            raise TimeoutError("Test did not release the settings writer")
        return original_save(user_id=user_id, settings=settings, expected_revision=expected_revision)

    async def exercise() -> None:
        request = Request({"type": "http", "headers": [(b"x-test-level", b"visitor")]})
        task = asyncio.create_task(service.save_browser_user_settings(request, payload))
        try:
            async with asyncio.timeout(5):
                while not started.is_set():
                    await asyncio.sleep(0.005)
            task.cancel()
            await asyncio.sleep(0.02)
            assert not task.done()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    with patch.object(service._backend, "save_user_settings", side_effect=delayed_save):
        asyncio.run(exercise())
    assert store.get(user_id=42) == requested


def test_settings_writes_enforce_session_origin_and_body_limit(
    settings: SettingsFixture,
) -> None:
    client, _, _, _ = settings
    payload = configuration(settings).profile.model_dump(mode="json")
    assert client.put("/api/user-settings", json=payload).status_code == 401
    assert (
        client.put(
            "/api/user-settings",
            headers={**AUTH, "origin": "https://example.com"},
            json=payload,
        ).status_code
        == 403
    )
    assert client.put("/api/user-settings", headers=AUTH, json={**payload, "user_id": 7}).status_code == 422
    assert (
        client.put(
            "/api/user-settings",
            headers=AUTH,
            content=b" " * (MAX_BROWSER_JSON_BYTES + 1),
        ).status_code
        == 413
    )


def test_timezone_suggestions_reuse_the_supported_catalogue(
    settings: SettingsFixture,
) -> None:
    client, _, _, _ = settings
    assert client.get("/api/user-settings/timezones", params={"query": "Melbourne"}).status_code == 401
    response = client.get("/api/user-settings/timezones", headers=AUTH, params={"query": "Melbourne"})
    assert response.status_code == 200
    assert "Australia/Melbourne" in {option["value"] for option in response.json()}
    assert client.get("/api/user-settings/timezones", headers=AUTH, params={"query": "x" * 129}).status_code == 422


def check_regional_controls(page: Page, width: int) -> None:
    from playwright.sync_api import Route, expect

    grid = page.locator(".regional-grid")
    controls = grid.locator(":scope > *").all()
    if 600 < width <= 960:
        country, zone, date, time = controls
        assert_connected(country, zone, divider=1)
        assert_connected(date, time, divider=1)
        assert_connected(country, date, stacked=True, divider=1)
        assert_connected(zone, time, stacked=True, divider=1)
    else:
        assert_connected(*controls, stacked=width <= 600, divider=1)
    if width > 600:
        assert_connected(grid.get_by_label("Country", exact=True), grid.locator(".timezone-control"), divider=1)

    assert grid.get_by_label("Country", exact=True).locator("option").first.evaluate("""element => {
        const style = getComputedStyle(element);
        return style.backgroundColor !== 'rgba(0, 0, 0, 0)' && style.color !== style.backgroundColor;
    }""")

    timezone = page.get_by_role("combobox", name="Timezone", exact=True)
    popup = page.get_by_role("listbox", name="Timezone suggestions", exact=True)
    timezone.fill("Melbourne")
    timezone.press("ArrowDown")
    melbourne = popup.get_by_role("option").filter(has_text="Australia/Melbourne")
    expect(melbourne).to_be_visible()
    expect(timezone).to_have_value("Melbourne")
    expect(melbourne).to_have_attribute("aria-selected", "true")
    expect(timezone).to_be_focused()
    timezone.press("Enter")
    expect(timezone).to_have_value("Australia/Melbourne")
    expect(timezone).to_have_attribute("aria-expanded", "false")

    timezone.fill("UTC")
    expect(popup.get_by_role("option").nth(10)).to_be_attached()
    expect(popup).to_be_in_viewport(ratio=1)
    assert popup.evaluate("element => element.clientHeight <= 320 && element.scrollHeight > element.clientHeight")
    timezone.press("ArrowUp")
    last = popup.get_by_role("option").last
    expect(last).to_have_attribute("aria-selected", "true")
    expect(last).to_be_in_viewport(ratio=1)
    expect(timezone).to_be_focused()
    timezone.press("Escape")
    expect(popup).not_to_be_visible()
    expect(timezone).to_have_value("UTC")

    timezone.fill("Melbourne")
    melbourne.click()
    expect(timezone).to_have_value("Australia/Melbourne")
    expect(timezone).to_be_focused()
    expect(popup).not_to_be_visible()
    timezone.click()
    expect(popup).to_be_visible()
    page.get_by_role("heading", name="Regional", exact=True).click()
    expect(popup).not_to_be_visible()

    timezone.fill("Argentina")
    expect(popup.get_by_role("option").first).to_contain_text("America/Argentina/")
    assert popup.evaluate("element => element.scrollWidth <= element.clientWidth")
    assert popup.get_by_role("option").evaluate_all("""options => options.every(option =>
        Array.from(option.children).every(label => label.scrollWidth <= label.clientWidth)
    )""")

    def unavailable(route: Route) -> None:
        route.fulfill(status=503, json={"detail": "Suggestions unavailable."})

    page.route("**/api/user-settings/timezones?**", unavailable)
    try:
        timezone.fill("Custom timezone")
        expect(popup.get_by_role("status")).to_contain_text("Suggestions unavailable")
        expect(timezone).to_have_value("Custom timezone")
        timezone.press("Tab")
        expect(popup).not_to_be_visible()
    finally:
        page.unroute("**/api/user-settings/timezones?**", unavailable)

    page.set_viewport_size({"width": width, "height": 480})
    timezone.fill("UTC")
    expect(popup.get_by_role("option").nth(10)).to_be_attached()
    expect(popup).to_be_in_viewport(ratio=1)
    bounds = popup.bounding_box()
    control_bounds = timezone.locator("..").bounding_box()
    assert bounds is not None and control_bounds is not None
    assert bounds["x"] == pytest.approx(control_bounds["x"], abs=1)
    assert bounds["width"] == pytest.approx(control_bounds["width"], abs=1)
    if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(directory) / f"timezone-suggestions-{width}.png"))
    timezone.press("Escape")
    page.set_viewport_size({"width": width, "height": 1000})
    timezone.fill("Melbourne")
    page.get_by_role("button", name="Discard changes", exact=True).click()
    expect(timezone).to_have_value("UTC")
    expect(popup).not_to_be_visible()


def check_account_toolbar(page: Page, width: int, settings: SettingsFixture) -> None:
    from playwright.sync_api import expect

    _, store, service, _ = settings
    saved = store.get(user_id=42)
    store.set(
        user_id=42,
        settings=saved.model_copy(update={
            "user_plate": ModWebUserPlateSettings(
                pins=tuple(PinnedAction(action=action) for action in ModWebUserPlateAction),
                avatar_action=saved.user_plate.avatar_action,
            ),
        }),
    )
    try:
        alias = "Finch with a long account display name"
        with (
            patch.object(identity.Name_Cache().by_id[42].display_overrides, "value", alias),
            patch.object(
                service,
                "_user_avatar_uri",
                return_value="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' width='36' height='36'/>",
            ),
        ):
            page.reload()
            nav = page.get_by_role("navigation", name="Account and utilities", exact=True)
            account = nav.get_by_role("link", name="Account · Visitor · Profile", exact=True)
            expect(account).to_have_text("Visitor")
            history = nav.get_by_role("button", name="Notification history", exact=True)
            menu = nav.get_by_label("Utilities", exact=True)
            history.focus()
            page.keyboard.press("Shift+Tab")
            expect(account).to_be_focused()
            tooltip = nav.get_by_role("tooltip")
            expect(tooltip).to_have_text(f"Discord · Finch\nAlias · {alias}\n→ Profile")
            expect(tooltip).to_be_in_viewport(ratio=1)
            page.keyboard.press("Escape")
            expect(tooltip).not_to_be_visible()
            settings_pin = nav.locator(".account-shortcuts").get_by_role("link", name="Settings", exact=True)
            if width == 320:
                page.set_viewport_size({"width": 340, "height": 640})
                expect(settings_pin).to_have_text("", use_inner_text=True)
                history.focus()
                page.keyboard.press("Tab")
                expect(settings_pin).to_be_focused()
                expect(page.get_by_role("tooltip")).to_have_text("Settings")
                page.set_viewport_size({"width": 600, "height": 640})
                expect(settings_pin).to_have_text("Settings", use_inner_text=True)
                expect(settings_pin).to_be_focused()
                expect(page.get_by_role("tooltip")).not_to_be_visible()

                page.set_viewport_size({"width": width, "height": 320})
                page.evaluate("document.documentElement.style.fontSize = '200%'")
                menu.press("Enter")
                expect(nav.locator(".utility-menu-items")).to_be_in_viewport(ratio=1)
                page.keyboard.press("Escape")
                page.evaluate("document.documentElement.style.removeProperty('font-size')")

            for viewport_width in dict.fromkeys((width, 1440, 600, 720, 320)):
                page.set_viewport_size({"width": viewport_width, "height": 1000})
                expect(menu).to_be_in_viewport(ratio=1)
                expect(page.locator(".header-page-title")).to_be_in_viewport(ratio=1)
                if viewport_width == 320:
                    expect(nav.locator(".account-shortcuts a[hidden]").first).to_be_attached()
                else:
                    expect(settings_pin).to_have_text("Settings", use_inner_text=True)
                page.wait_for_function("""() => {
                    const nav = document.querySelector('.account-nav');
                    const history = nav.querySelector('button.header-control');
                    const menu = nav.querySelector('summary');
                    const pins = [...nav.querySelectorAll('.account-shortcuts a:not([hidden])')];
                    const items = [history, ...pins, menu].map(item => item.getBoundingClientRect());
                    const bounds = nav.getBoundingClientRect();
                    const title = document.querySelector('.header-location').getBoundingClientRect();
                    return items.every(item => Math.abs(item.top - items[0].top) < 1 &&
                        item.height === items[0].height && item.right <= bounds.right + 1) &&
                        title.top === bounds.top && title.right <= bounds.left &&
                        document.documentElement.scrollWidth <= innerWidth;
                }""")
                history.focus()
                for pin in nav.locator(".account-shortcuts a:not([hidden])").all():
                    page.keyboard.press("Tab")
                    expect(pin).to_be_focused()
                page.keyboard.press("Tab")
                expect(menu).to_be_focused()
                menu.press("Enter")
                for pin in nav.locator(".account-shortcuts a").all():
                    if pin.get_attribute("hidden") is None:
                        continue
                    link = nav.locator(".utility-menu-items").get_by_role("link", name=pin.inner_text(), exact=True)
                    expect(link).to_be_visible()
                    href = pin.get_attribute("href")
                    assert href is not None
                    expect(link).to_have_attribute("href", href)
                page.keyboard.press("Escape")
                expect(menu).to_be_focused()
                expect(nav.locator(".utility-menu")).to_have_js_property("open", False)
                if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
                    Path(directory).mkdir(parents=True, exist_ok=True)
                    nav.screenshot(path=str(Path(directory) / f"account-toolbar-{viewport_width}.png"))

            page.set_viewport_size({"width": 1440, "height": 1000})
            overflow_pin = nav.locator(".account-shortcuts").get_by_role("link", name="Network", exact=True)
            expect(overflow_pin).to_be_visible()
            overflow_pin.focus()
            page.set_viewport_size({"width": 320, "height": 1000})
            expect(menu).to_be_focused()
            history.click()
            expect(page.get_by_role("dialog", name="Notification history", exact=True)).to_be_visible()
            page.keyboard.press("Escape")
            expect(history).to_be_focused()
    finally:
        store.set(user_id=42, settings=saved)
        page.set_viewport_size({"width": width, "height": 1000})
        page.reload()
        expect(page.locator(".account-identity")).to_have_accessible_description("Finch")


def check_colour_picker(page: Page, width: int) -> None:
    from playwright.sync_api import expect

    trigger = page.get_by_role("button", name="Edit Accent colour", exact=True)
    trigger.click()
    picker = page.get_by_role("dialog", name="Accent colour picker", exact=True)

    def assert_minimal_vertical_movement(previous_top: float) -> float:
        page.wait_for_function("""async previousTop => {
            for (let frame = 0; frame < 3; frame++) {
                await new Promise(requestAnimationFrame);
                const picker = document.querySelector('.color-popover:popover-open');
                if (!picker) return false;
                const bounds = picker.getBoundingClientRect();
                const viewport = window.visualViewport;
                const top = viewport?.offsetTop ?? 0;
                const height = viewport?.height ?? innerHeight;
                const expected = Math.max(top + 12, Math.min(previousTop, top + height - bounds.height - 12));
                if (Math.abs(bounds.top - expected) > 1) return false;
            }
            return true;
        }""", arg=previous_top)
        return picker.evaluate("element => element.getBoundingClientRect().top")

    expect(picker).to_be_visible()
    expect(picker).to_be_in_viewport(ratio=1)
    if width == 1440:
        page.locator(".account-identity").hover()
        expect(page.get_by_role("tooltip")).to_have_text("Finch\n→ Profile")
        expect(picker).to_be_visible()
        picker.hover()
        expect(page.get_by_role("tooltip")).not_to_be_visible()
    expect(picker.locator("summary .contrast-score")).to_be_visible()
    top = picker.evaluate("""async element => {
        await new Promise(requestAnimationFrame);
        await new Promise(requestAnimationFrame);
        return element.getBoundingClientRect().top;
    }""")
    picker.locator("summary").click()
    top = assert_minimal_vertical_movement(top)
    picker.locator("summary").click()
    assert_minimal_vertical_movement(top)
    if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
        picker.screenshot(path=str(Path(directory) / f"colour-picker-open-{width}.png"))
    expect(picker.get_by_label("Opacity", exact=True)).to_have_count(0)
    code = picker.get_by_role("textbox", name="HEX colour code", exact=True)
    code.fill("#12345680")
    expect(code).to_have_attribute("aria-invalid", "true")
    expect(picker).to_contain_text("must be opaque")
    expect(page.get_by_label("Accent colour", exact=True)).to_have_value("#8B5CF6")
    code.fill("#00ff00")
    expect(page.get_by_label("Accent colour", exact=True)).to_have_value("#00FF00")
    code.fill("not a colour")
    expect(code).to_have_attribute("aria-invalid", "true")
    expect(page.get_by_label("Accent colour", exact=True)).to_have_value("#00FF00")
    code.fill("rgb(1e308 0 0)")
    expect(code).to_have_attribute("aria-invalid", "true")
    expect(page.get_by_label("Accent colour", exact=True)).to_have_value("#00FF00")
    code.fill("#FF0000")
    code.press("Enter")
    expect(picker).to_be_visible()

    hue_slider = picker.get_by_role("slider", name="Hue", exact=True)
    spectrum = hue_slider.locator("..")
    if width == 320:
        spectrum.tap()
    else:
        spectrum.click()
    assert float(hue_slider.input_value()) == pytest.approx(180, abs=2)
    hue_slider.press("Home")
    hue_slider.press("ArrowRight")
    expect(hue_slider).to_have_attribute("aria-valuetext", "0.1°")
    hue_slider.press("End")
    expect(hue_slider).to_have_value("360")
    expect(page.get_by_label("Accent colour", exact=True)).to_have_value("#FF0000")

    picker.get_by_label("Colour format", exact=True).select_option("rgb")
    red = picker.get_by_label("RGB Red", exact=True)
    red.fill("0")
    red.press("Tab")
    expect(page.get_by_label("Accent colour", exact=True)).to_have_value("#000000")
    picker.get_by_label("Colour format", exact=True).select_option("hsl")
    hue = picker.get_by_label("HSL Hue", exact=True)
    hue.fill("240")
    hue.press("Tab")
    expect(hue_slider).to_have_value("240")
    # Even on black, the window and glow must show the chosen hue.
    assert spectrum.evaluate("""track => {
        const glow = getComputedStyle(track, '::before').backgroundImage;
        const hue = getComputedStyle(track.querySelector('.grip'), '::before').backgroundColor;
        return hue === 'rgb(0, 0, 255)' && glow.startsWith('radial-gradient(') && glow.includes(hue);
    }""")
    picker.get_by_role("button", name="Saturation 0%, brightness 0%", exact=True).press("Shift+ArrowRight")
    picker.get_by_role("button", name="Saturation 10%, brightness 0%", exact=True).press("Shift+ArrowUp")
    expect(page.get_by_label("Accent colour", exact=True)).to_have_value("#17171A")
    picker.get_by_role("textbox", name="HSL colour code", exact=True).fill("hsl(240 100% 50%)")
    expect(page.get_by_label("Accent colour", exact=True)).to_have_value("#0000FF")
    picker.get_by_label("Colour format", exact=True).select_option("oklch")
    chroma = picker.get_by_label("OKLCH Chroma", exact=True)
    chroma.fill("1e308")
    chroma.press("Tab")
    assert not chroma.evaluate("element => element.validity.valid")
    picker.get_by_label("Colour format", exact=True).select_option("hsl")
    assert picker.get_by_label("HSL Saturation", exact=True).evaluate("element => element.validity.valid")
    picker.get_by_label("Colour format", exact=True).select_option("oklch")
    chroma.fill("1e308")
    chroma.press("Tab")
    assert not chroma.evaluate("element => element.validity.valid")
    code = picker.get_by_role("textbox", name="OKLCH colour code", exact=True)
    code.fill("#0000FF")
    assert chroma.evaluate("element => element.validity.valid")
    code.fill("oklch(70% 0.4 150)")
    expect(picker).to_contain_text("Outside sRGB; adjusted for this setting")
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    picker.get_by_role("button", name="Copy OKLCH colour code", exact=True).click()
    expect(picker.get_by_role("status").filter(has_text="Copied.")).to_be_visible()
    assert page.evaluate("navigator.clipboard.readText()") == code.input_value()

    page.evaluate("""() => {
        window.colourCopyProbe = { original: navigator.clipboard.writeText };
        navigator.clipboard.writeText = () => new Promise((resolve, reject) => {
            Object.assign(window.colourCopyProbe, { resolve, reject });
        });
    }""")
    try:
        for succeeded, next_colour in [(True, "#123456"), (False, "#654321")]:
            picker.get_by_role("button", name="Copy OKLCH colour code", exact=True).click()
            code.fill(next_colour)
            picker.get_by_label("Hue", exact=True).focus()
            page.evaluate("""async succeeded => {
                if (succeeded) window.colourCopyProbe.resolve();
                else window.colourCopyProbe.reject(new Error('Clipboard unavailable'));
                await new Promise(requestAnimationFrame);
            }""", succeeded)
            expect(picker.get_by_role("status").filter(has_text="Copied.")).to_have_count(0)
            expect(picker.get_by_label("Hue", exact=True)).to_be_focused()
        picker.get_by_role("button", name="Copy OKLCH colour code", exact=True).click()
        page.evaluate("""async () => {
            window.colourCopyProbe.reject(new Error('Clipboard unavailable'));
            await new Promise(requestAnimationFrame);
        }""")
        expect(picker.get_by_role("status").filter(has_text="Code selected.")).to_have_text(
            "Code selected. Copy it with your usual copy command."
        )
        expect(code).to_be_focused()
        assert code.evaluate("element => element.selectionStart === 0 && element.selectionEnd === element.value.length")
        code.fill("#8B5CF6")
        picker.get_by_role("button", name="Copy OKLCH colour code", exact=True).click()
        page.keyboard.press("Escape")
        expect(picker).not_to_be_visible()
        page.evaluate("""async () => {
            window.colourCopyProbe.reject(new Error('Clipboard unavailable'));
            await new Promise(requestAnimationFrame);
        }""")
        expect(trigger).to_be_focused()
    finally:
        page.evaluate("""() => {
            navigator.clipboard.writeText = window.colourCopyProbe.original;
            delete window.colourCopyProbe;
        }""")

    trigger.click()
    picker.get_by_label("Colour format", exact=True).select_option("hex")
    code = picker.get_by_role("textbox", name="HEX colour code", exact=True)
    code.fill("#000000")
    picker.get_by_label("Hue", exact=True).press("End")
    plane = picker.get_by_role("button", name="Saturation 0%, brightness 0%", exact=True)
    plane.press("Shift+ArrowRight")
    picker.get_by_role("button", name="Saturation 10%, brightness 0%", exact=True).press("Shift+ArrowUp")
    expect(page.get_by_label("Accent colour", exact=True)).to_have_value("#1A1717")
    plane = picker.locator(".color-plane")
    # Let the reopened popover settle before dragging with screen coordinates.
    plane.hover()
    bounds = plane.bounding_box()
    assert bounds is not None
    page.mouse.move(bounds["x"] + bounds["width"] * 0.25, bounds["y"] + bounds["height"] * 0.5)
    page.mouse.down()
    page.mouse.move(bounds["x"] + bounds["width"] * 0.75, bounds["y"] + bounds["height"] * 0.25, steps=5)
    page.mouse.up()
    expect(plane).to_have_attribute("aria-label", "Saturation 75%, brightness 75%")

    picker.locator("summary").click()
    picker.get_by_role("button", name="White", exact=True).click()
    code.fill("#FFFFFF")
    expect(picker.locator(".contrast-score")).to_contain_text("1.00:1")
    expect(picker.locator(".contrast-checks [data-passes='false']")).to_have_count(3)
    picker.get_by_role("button", name="Black", exact=True).click()
    expect(picker.locator(".contrast-score")).to_contain_text("21.00:1")
    expect(picker.locator(".contrast-checks [data-passes='true']")).to_have_count(3)
    comparison = picker.get_by_role("textbox", name="Comparison background", exact=True)
    comparison.fill("invalid")
    picker.get_by_role("button", name="Black", exact=True).click()
    expect(comparison).to_have_value("#000000")
    expect(comparison).to_have_attribute("aria-invalid", "false")
    assert picker.evaluate("element => element.scrollWidth <= element.clientWidth")
    if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
        Path(directory).mkdir(parents=True, exist_ok=True)
        picker.screenshot(path=str(Path(directory) / f"colour-picker-{width}.png"))
    picker.get_by_role("button", name="Restore original colour", exact=True).click()
    expect(page.get_by_label("Accent colour", exact=True)).to_have_value("#8B5CF6")
    code.fill("invalid")
    picker.get_by_role("button", name="Restore original colour", exact=True).click()
    expect(code).to_have_value("#8B5CF6")
    expect(code).to_have_attribute("aria-invalid", "false")
    page.keyboard.press("Escape")
    expect(picker).not_to_be_visible()
    expect(trigger).to_be_focused()
    trigger.click()
    picker.get_by_role("button", name="Done", exact=True).click()
    expect(trigger).to_be_focused()
    accent = page.get_by_label("Accent colour", exact=True)
    accent.fill("#123456")
    accent.fill("invalid")
    trigger.click()
    picker.get_by_role("button", name="Restore original colour", exact=True).click()
    expect(accent).to_have_value("#123456")
    expect(accent).to_have_attribute("aria-invalid", "false")
    picker.get_by_role("button", name="Done", exact=True).click()
    page.get_by_role("button", name="Discard changes", exact=True).click()
    trigger.click()
    page.get_by_role("heading", name="Settings", exact=True).click()
    expect(picker).not_to_be_visible()
    expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_disabled()
    page.set_viewport_size({"width": width, "height": 480})
    trigger.click()
    expect(picker).to_be_in_viewport(ratio=1)
    plane = picker.locator(".color-plane")
    plane_width = plane.evaluate("element => element.getBoundingClientRect().width")
    if width == 320:
        bounds = plane.bounding_box()
        assert bounds is not None
        page.touchscreen.tap(bounds["x"] + bounds["width"] / 2, bounds["y"] + bounds["height"] / 2)
        expect(plane).to_have_attribute("aria-label", "Saturation 50%, brightness 50%")
        picker.get_by_role("button", name="Restore original colour", exact=True).click()
    top = picker.evaluate("element => element.getBoundingClientRect().top")
    picker.locator("summary").click()
    assert_minimal_vertical_movement(top)
    assert plane.evaluate("element => element.getBoundingClientRect().width") == plane_width
    scroller = picker.locator(".editor-scroll")
    assert scroller.evaluate("element => element.scrollHeight > element.clientHeight")
    scroller.evaluate("element => element.scrollTop = 0")
    scroll_bounds = scroller.bounding_box()
    assert scroll_bounds is not None
    assert picker.evaluate("""picker => {
        const scroll = picker.querySelector('.editor-scroll').getBoundingClientRect();
        const frame = picker.querySelector('.editor').getBoundingClientRect();
        return Math.abs(scroll.top - frame.top) <= 1 && Math.abs(scroll.height - frame.height) <= 1;
    }""")
    scrollbar_width = scroller.evaluate("element => element.offsetWidth - element.clientWidth")
    if scrollbar_width > 0:
        assert picker.evaluate("""picker => {
            const scroller = picker.querySelector('.editor-scroll');
            const scroll = scroller.getBoundingClientRect();
            const header = picker.querySelector('header').getBoundingClientRect();
            const rail = scroller.offsetWidth - scroller.clientWidth;
            return scroll.right - rail / 2 > header.right;
        }""")
        scroller.click(
            position={"x": scroll_bounds["width"] - scrollbar_width / 2, "y": scroll_bounds["height"] - 4}
        )
        expect(scroller).not_to_have_js_property("scrollTop", 0)
        expect(picker).to_be_visible()
    scroller.evaluate("element => element.scrollTop = 0")
    header_bounds = picker.locator("header").bounding_box()
    footer_bounds = picker.locator("footer").bounding_box()
    assert header_bounds is not None and footer_bounds is not None
    picker.locator(".contrast-checks").scroll_into_view_if_needed()
    assert picker.locator("header").bounding_box() == pytest.approx(header_bounds, abs=1)
    assert picker.locator("footer").bounding_box() == pytest.approx(footer_bounds, abs=1)
    expect(picker.get_by_role("button", name="Close colour picker", exact=True)).to_be_in_viewport(ratio=1)
    expect(picker.get_by_role("button", name="Done", exact=True)).to_be_in_viewport(ratio=1)
    if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
        picker.screenshot(path=str(Path(directory) / f"colour-picker-short-{width}.png"))
    picker.get_by_role("button", name="Done", exact=True).click()
    page.set_viewport_size({"width": width, "height": 1000})


@pytest.mark.skipif(not os.environ.get("YUKIBOT_SETTINGS_BROWSER"), reason="Opt-in Chromium integration check")
def test_power_button_previews_play_independently_without_sending_commands(settings: SettingsFixture) -> None:
    from playwright.sync_api import expect

    with settings_server(settings) as base_url, chromium_session() as browser:
        page = browser.new_page(base_url=base_url, extra_http_headers=AUTH, has_touch=True)
        page.goto("/mod-web/settings")
        save = page.get_by_role("button", name="Save changes")
        expect(save).to_be_disabled()
        writes: list[str] = []
        page.on("request", lambda request: writes.append(request.url) if request.method != "GET" else None)

        samples = page.locator(".power-samples button")
        playing = page.locator(".power-samples button[data-previewing]")
        start = page.get_by_role("button", name="Preview Home Start animation")
        fill = background_colour(start)
        start.click()
        expect(playing).to_have_count(1)
        expect(start).to_have_css("background-color", fill)
        assert start.evaluate("""async button => {
            const sweeps = button.getAnimations({subtree: true}).filter(a => a instanceof CSSAnimation);
            if (sweeps.length !== 2) return false;
            for (const phase of [0.5, 1]) {
                for (const sweep of sweeps) {
                    if (phase === 1) sweep.finish();
                    else sweep.currentTime = sweep.effect.getTiming().duration * phase;
                }
                button.click();
                if (sweeps.some(sweep => sweep.currentTime !== 0)) return false;
            }
            // Give the previous finish event a chance to cancel the replay.
            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
            return sweeps.every(sweep => sweep.playState === 'running');
        }""")
        page.get_by_role("button", name="Preview Home Stop animation").press("Enter")
        page.get_by_role("button", name="Preview App Start animation").press("Space")
        page.get_by_role("button", name="Preview App Stop animation").click()
        page.get_by_role("button", name="Preview App Kill animation").tap()
        assert samples.evaluate_all("""buttons => buttons.map(button => button.getAnimations({subtree: true})
            .filter(a => a instanceof CSSAnimation && a.effect.getTiming().iterations === 1)
            .map(a => a.effect.getTiming().direction))""") == [
            [direction, direction] for direction in ("normal", "reverse", "normal", "reverse", "reverse")
        ]
        expect(playing).to_have_count(0)
        start.click()
        expect(playing).to_have_count(1)
        page.emulate_media(reduced_motion="reduce")
        expect(playing).to_have_count(0)
        start.click()
        expect(playing).to_have_count(0)
        expect(save).to_be_disabled()
        expect(page.get_by_role("dialog")).to_have_count(0)
        assert not writes


@pytest.mark.skipif(not os.environ.get("YUKIBOT_SETTINGS_BROWSER"), reason="Opt-in Chromium integration check")
def test_hidden_value_style_previews_and_saves_per_account(settings: SettingsFixture) -> None:
    from playwright.sync_api import expect

    with settings_server(settings) as base_url, chromium_session() as browser:
        page = browser.new_page(base_url=base_url, extra_http_headers=AUTH)
        page.goto("/mod-web/settings")
        style = page.get_by_label("Hidden value style", exact=True)
        preview = page.get_by_role("button", name="Preview hidden value style")
        current = preview.locator(".current")
        save = page.get_by_role("button", name="Save changes")
        expect(style).to_have_value("segments")
        expect(style.locator("option")).to_have_text(["Single Stroke", "Spliced Type", "Segments"])
        expect(current.locator("path")).to_have_count(8)
        preview.click()
        expect(preview.locator(".beam")).to_be_attached()
        expect(preview.locator(".next path")).to_have_count(2)
        expect(save).to_be_disabled()
        page.set_viewport_size({"width": 1280, "height": 420})
        page.get_by_role("heading", name="Regional").scroll_into_view_if_needed()
        expect(preview).not_to_be_in_viewport()
        expect(preview.locator(".beam")).to_have_count(0, timeout=1500)
        preview.click()
        expect(preview.locator(".beam")).to_be_attached()
        page.emulate_media(reduced_motion="reduce")
        expect(preview.locator(".beam")).to_have_count(0)
        style.select_option(label="Single Stroke")
        expect(current.locator("text")).to_have_count(8)
        previous = current.text_content()
        preview.click()
        assert current.text_content() != previous
        expect(preview.locator(".beam")).to_have_count(0)
        page.get_by_role("button", name="Discard changes").click()
        expect(style).to_have_value("segments")
        style.select_option(label="Spliced Type")
        expect(current.locator("text.top")).to_have_count(8)
        expect(current.locator("text.bottom")).to_have_count(8)
        save.click()
        expect(save).to_be_disabled()
        page.reload()
        expect(style).to_have_value("spliced_type")
        page.get_by_role("button", name="Reset appearance").click()
        expect(style).to_have_value("segments")
        expect(current.locator("path")).to_have_count(8)
        expect(save).to_be_enabled()


@pytest.mark.skipif(not os.environ.get("YUKIBOT_SETTINGS_BROWSER"), reason="Opt-in Chromium integration check")
def test_pin_preview_keeps_tiles_still_and_reveals_the_edited_pin(settings: SettingsFixture) -> None:
    from playwright.sync_api import expect

    with settings_server(settings) as base_url, chromium_session() as browser:
        page = browser.new_page(base_url=base_url, extra_http_headers=AUTH, viewport={"width": 320, "height": 1000})
        page.goto("/mod-web/settings")
        grid = page.get_by_role("group", name="Pinned actions", exact=True)
        preview = grid.get_by_role("group", name="Header preview")
        first = grid.get_by_role("radiogroup", name="Settings", exact=True)
        first.click()
        grid.get_by_role("radiogroup", name="Install App").click()
        expect(preview).to_contain_text("No pinned actions")
        first.click()
        icon = preview.get_by_role("img", name="Settings")
        icon.hover()
        expect(page.get_by_role("tooltip")).to_have_text("Settings")
        bounds = preview.bounding_box()
        assert bounds
        for name in ("Network", "Standard drinks", "Currency", "Discord Time", "Unit converter"):
            tile = grid.get_by_role("radiogroup", name=name, exact=True)
            tile.dblclick()
            expect(tile.get_by_role("radio", name="Pinned", exact=True)).to_be_checked()
            expect(preview.get_by_text(name, exact=True)).to_be_in_viewport(ratio=0.99)
            expect(preview).to_have_css("height", f"{bounds['height']:g}px")
        first.click()
        expect(preview.get_by_text("Settings", exact=True)).to_be_in_viewport(ratio=0.99)
        expect(page.locator(".account-shortcuts a")).to_have_text(["Settings"])


@pytest.mark.skipif(not os.environ.get("YUKIBOT_SETTINGS_BROWSER"), reason="Opt-in Chromium integration check")
def test_toggle_cat_preserves_state_markers(settings: SettingsFixture) -> None:
    from playwright.sync_api import expect

    with settings_server(settings) as base_url, chromium_session() as browser:
        page = browser.new_page(base_url=base_url, extra_http_headers=AUTH, reduced_motion="reduce")
        page.goto("/mod-web/settings")
        icon = page.get_by_role("radiogroup", name="About", exact=True)
        colour = page.get_by_role("radiogroup", name="Home Stop colour")
        mode = page.get_by_role("radiogroup", name="Touch tooltip position")

        def click_with_roll(control: Locator, roll: float) -> None:
            control.evaluate("""(element, roll) => {
                const random = Math.random;
                try {
                    Math.random = () => roll;
                    element.click();
                } finally {
                    Math.random = random;
                }
            }""", roll)

        expect(icon.locator(".cat")).to_have_count(0)
        click_with_roll(icon.get_by_role("radio", name="Icon only"), 0.0149)
        expect(icon.locator(".cat")).to_be_visible()
        expect(icon.locator(".mark svg")).to_be_visible()
        click_with_roll(icon.get_by_role("radio", name="Pinned", exact=True), 0.015)
        expect(icon.locator(".cat")).to_have_count(0)
        click_with_roll(icon.get_by_role("radio", name="Icon only"), 0)
        for group in (colour, mode):
            click_with_roll(group.get_by_role("radio", checked=False), 0)
            expect(group.locator(".cat")).to_be_visible()
        expect(colour.locator(".stone")).to_be_visible()
        expect(mode.locator(".stone")).to_have_count(0)
        page.get_by_role("button", name="Discard changes").click()
        for control in (icon, colour, mode):
            expect(control.locator(".cat")).to_have_count(0)
        expect(mode.locator(".stone")).to_be_visible()

        click_with_roll(icon.get_by_role("radio", name="Icon only"), 0)
        save = page.get_by_role("button", name="Save changes")
        save.click()
        expect(save).to_be_disabled()
        page.get_by_role("button", name="Reset pinned actions").click()
        expect(icon.locator(".cat")).to_have_count(0)
        page.get_by_role("button", name="Discard changes").click()
        expect(icon.get_by_role("radio", name="Icon only")).to_be_checked()
        expect(icon.locator(".cat")).to_have_count(0)


@pytest.mark.skipif(not os.environ.get("YUKIBOT_SETTINGS_BROWSER"), reason="Opt-in Chromium integration check")
def test_power_button_style_previews_follow_the_draft(settings: SettingsFixture) -> None:
    from playwright.sync_api import expect

    with settings_server(settings) as base_url, chromium_session() as browser:
        page = browser.new_page(base_url=base_url, extra_http_headers=AUTH)
        page.goto("/mod-web/settings")
        home = page.get_by_label("Home Start/Stop style", exact=True)
        app = page.get_by_label("App Start/Stop style", exact=True)
        kill = page.get_by_label("App Kill style", exact=True)
        stop_colour = page.get_by_role("radiogroup", name="Home Stop colour")
        warning = stop_colour.get_by_role("radio", name="Warning")
        error = stop_colour.get_by_role("radio", name="Error")
        stops = page.locator(".power-samples [data-action=stop]")
        for control in (home, app, kill):
            expect(control).to_have_value("classic")
            styles = cast(list[str], control.evaluate("select => Array.from(select.options, option => option.value)"))
            assert styles == list(PowerButtonStyle)
        stone = stop_colour.locator(".stone")
        expect(stone).to_be_visible()

        expect(warning).to_be_checked()
        warning.press("Space")
        expect(page.get_by_role("button", name="Save changes")).to_be_disabled()
        home.select_option(label="Solid")
        expect(stops.first).to_have_css("background-color", "rgb(245, 158, 11)")
        assert background_colour(stone, "::before") == background_colour(stops.first)
        stop_colour.scroll_into_view_if_needed()
        box = stop_colour.bounding_box()
        assert box
        y = box["y"] + box["height"] / 2
        page.mouse.move(box["x"] + box["width"] / 4, y)
        page.mouse.down()
        page.mouse.move(box["x"] + box["width"] / 2, y, steps=2)
        # The keystone must stay above the cut as the thumb crosses the divider.
        assert stone.evaluate("""el => {
            const box = el.getBoundingClientRect();
            const rail = el.closest('.toggle-rail');
            const style = rail.style;
            style.pointerEvents = 'auto';
            try {
                const hits = document.elementsFromPoint(box.x + box.width / 2, box.bottom - 5);
                return hits.includes(el) && hits.indexOf(el) < hits.indexOf(rail.querySelector('.divider'));
            } finally {
                style.removeProperty('pointer-events');
            }
        }""")
        page.mouse.move(box["x"] + box["width"] * 0.75, y, steps=2)
        expect(warning).to_be_checked()
        expect(stop_colour.locator("label.active")).to_have_text("Error")
        assert background_colour(stone, "::before") == "rgb(248, 113, 113)"
        page.evaluate("window.dispatchEvent(new Event('blur'))")
        page.mouse.up()
        expect(warning).to_be_checked()
        expect(stop_colour.locator("label.active")).to_have_text("Warning")
        assert background_colour(stone, "::before") == background_colour(stops.first)
        warning.press("ArrowRight")
        expect(error).to_be_focused()
        expect(error).to_be_checked()
        error.press("Enter")
        expect(page.get_by_role("button", name="Save changes")).to_be_enabled()
        expect(stops.first).to_have_css("background-color", "rgb(248, 113, 113)")
        assert background_colour(stone, "::before") == background_colour(stops.first)
        expect(stops.last).to_have_attribute("data-power-tone", "warning")
        colour = page.get_by_label("Error colour", exact=True)
        colour.fill("#AA3399")
        expect(stops.first).to_have_css("background-color", "rgb(170, 51, 153)")
        assert background_colour(stone, "::before") == background_colour(stops.first)
        colour.fill("#050505")
        icon = stops.first.locator(".icon")
        assert foreground_rgba(icon) == [255, 255, 255, 255]
        home.select_option(label="Bare icon")
        assert min(foreground_rgba(icon)[:3]) > 120
        home.select_option(label="Muted fill")
        colour.fill("#FFFFFF")
        assert foreground_rgba(icon) == [0, 0, 0, 255]
        app.select_option(label="Neon")
        page.emulate_media(forced_colors="active")
        assert stops.evaluate_all("""buttons => buttons.every(button => {
            const icon = getComputedStyle(button.querySelector('.icon'));
            return icon.color === getComputedStyle(button).color && icon.filter === 'none';
        })""")
        page.emulate_media(forced_colors="none")
        page.get_by_role("button", name="Discard changes").click()
        expect(home).to_have_value("classic")
        expect(error).not_to_be_checked()
        home.select_option(label="Muted fill")
        app.select_option(label="Playback")
        kill.select_option(label="Light bar")
        error.check()
        stops.first.hover()
        expect(page.get_by_role("tooltip")).to_have_text("Preview Home Stop animation")
        expect(stops.first).to_have_css("background-color", "rgb(248, 113, 113)")
        page.get_by_role("heading", name="Appearance").hover()
        expect(page.get_by_role("tooltip")).not_to_be_visible()
        if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
            Path(directory).mkdir(parents=True, exist_ok=True)
            page.locator("#appearance").screenshot(path=str(Path(directory) / "power-appearance.png"))
        save = page.get_by_role("button", name="Save changes")
        save.click()
        expect(save).to_be_disabled()
        page.reload()
        expect(home).to_have_value("muted_fill")
        expect(app).to_have_value("playback")
        expect(kill).to_have_value("light_bar")
        expect(error).to_be_checked()
        page.get_by_role("button", name="Reset appearance").click()
        for control in (home, app, kill):
            expect(control).to_have_value("classic")
        expect(error).not_to_be_checked()
        expect(save).to_be_enabled()


@pytest.mark.skipif(
    not os.environ.get("YUKIBOT_SETTINGS_BROWSER"),
    reason="Opt-in Chromium integration check",
)
@pytest.mark.parametrize("width", [320, 760, 1440])
def test_browser_settings_preview_save_discard_reset_and_conflicts(settings: SettingsFixture, width: int) -> None:
    from playwright.sync_api import expect

    _, store, _, _ = settings
    with settings_server(settings) as base_url:
        with chromium_session(native_scrollbars=True) as browser:
            page = browser.new_page(viewport={"width": width, "height": 1000}, has_touch=width == 320, extra_http_headers=AUTH)
            page.set_default_timeout(8000)

            def set_accent(value: str) -> None:
                page.get_by_label("Accent colour", exact=True).evaluate(
                    "(element, value) => { element.value = value; element.dispatchEvent(new Event('input', { bubbles: true })); }",
                    value,
                )

            errors: list[str] = []
            writes: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on(
                "request",
                lambda request: writes.append(request.url) if request.method == "PUT" else None,
            )
            page.route("**/api/user-settings/config", lambda route: route.abort(), times=1)
            page.goto(f"{base_url}/mod-web/settings?next_path=%2Fmod-web%3Fnode%3Derin%23apps")
            notice = page.locator(".notification-stack article")
            expect(notice).to_contain_text("Settings")
            notice.get_by_role("button", name="Retry").click()
            expect(notice).to_have_count(0)
            expect(page.locator(".site-header").get_by_role("heading", name="Settings", level=1, exact=True)).to_be_visible()
            expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_disabled()
            expect(page.get_by_role("link", name="Back", exact=True)).to_have_count(0)
            settings_link = page.get_by_label("Pinned actions").get_by_role(
                "link", name="Settings", exact=True, include_hidden=True,
            )
            expect(settings_link).to_have_attribute("href", "/mod-web/settings")
            expect(settings_link.locator("svg")).to_have_count(1)
            check_account_toolbar(page, width, settings)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            pinned_actions = page.get_by_role("group", name="Pinned actions", exact=True)
            expect(pinned_actions.get_by_role("radiogroup")).to_have_count(len(ModWebUserPlateAction))
            preview = pinned_actions.get_by_role("group", name="Header preview")
            expect(preview.locator(".shortcut")).to_have_text(["Settings"])
            about = pinned_actions.get_by_role("radiogroup", name="About", exact=True)
            unpinned = about.get_by_role("radio", name="Not pinned")
            icon_only = about.get_by_role("radio", name="Icon only")
            labelled = about.get_by_role("radio", name="Pinned", exact=True)
            expect(unpinned).to_be_checked()
            expect(about.locator(".divider")).to_have_count(2)
            expect(about.locator(".stone")).to_have_count(0)
            marker = about.locator(".mark path")
            cross = marker.get_attribute("d")
            assert cross
            bounds = about.bounding_box()
            assert bounds
            press = about.tap if width == 320 else about.click
            press(position={"x": 3, "y": 3})
            expect(icon_only).to_be_checked()
            expect(icon_only).to_be_focused()
            icon = marker.get_attribute("d")
            assert icon and icon != cross
            expect(preview.locator('[data-tooltip="About"]')).to_be_visible()
            expect(page.locator(".account-shortcuts a")).to_have_count(1)
            press(position={"x": 3, "y": 3})
            expect(labelled).to_be_checked()
            assert marker.get_attribute("d") not in (cross, icon)
            expect(preview.get_by_text("About", exact=True)).to_be_visible()
            expect(preview.locator('[data-tooltip="About"]')).to_have_count(0)
            assert about.evaluate("el => el.offsetHeight") == pytest.approx(bounds["height"], abs=0.5)
            labelled.press("ArrowRight")
            expect(unpinned).to_be_checked()
            expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_disabled()
            about.drag_to(
                about,
                source_position={"x": 5, "y": bounds["height"] / 2},
                target_position={"x": bounds["width"] - 5, "y": bounds["height"] / 2},
            )
            expect(labelled).to_be_checked()
            page.get_by_role("button", name="Reset pinned actions", exact=True).click()
            expect(unpinned).to_be_checked()
            expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_disabled()
            about.click()
            page.get_by_role("button", name="Discard changes", exact=True).click()
            expect(unpinned).to_be_checked()
            position = page.get_by_role("radiogroup", name="Touch tooltip position")
            below = position.get_by_role("radio", name="Below")
            above = position.get_by_role("radio", name="Above")
            header_mode = page.get_by_label("App header", exact=True)
            expect(header_mode).to_have_value("auto")
            page_size = page.get_by_label("App settings page size", exact=True)
            expect(page_size).to_have_value("32")
            page_size.select_option("all")
            expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_enabled()
            page.get_by_role("button", name="Reset appearance", exact=True).click()
            expect(page_size).to_have_value("32")
            expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_disabled()
            expect(above).to_be_checked()
            below.click()
            expect(below).to_be_checked()
            below.press("ArrowRight")
            expect(above).to_be_checked()
            expect(above).to_be_focused()
            if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
                Path(directory).mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(Path(directory) / f"settings-initial-{width}.png"), full_page=True)
            before = store.get(user_id=42)
            check_colour_picker(page, width)
            check_regional_controls(page, width)
            assert store.get(user_id=42) == before and writes == []
            set_accent("#22c55e")
            expect(page.get_by_label("Accent colour", exact=True)).to_have_value("#22c55e")
            expect(page.get_by_label("Info colour", exact=True)).to_have_value("#60A5FA")
            assert store.get(user_id=42) == before and writes == []
            page.get_by_role("button", name="Use default Accent colour", exact=True).click()
            expect(page.get_by_label("Accent colour", exact=True)).to_have_value("#8B5CF6")
            set_accent("#22c55e")
            page.get_by_role("button", name="Discard changes", exact=True).click()
            expect(page.get_by_label("Accent colour", exact=True)).to_have_value("#8B5CF6")
            set_accent("#22c55e")
            header_mode.select_option("compact")
            page_size.select_option("16")
            below.check()
            page.get_by_label("Timezone", exact=True).fill("Melbourne")
            date_format = page.get_by_role("combobox", name="Date format")
            expect(date_format.locator("option")).to_have_text(
                ["Browser default", "3 Jan 2027", "03/01/2027", "01/03/2027", "2027-01-03"]
            )
            date_format.select_option(label="2027-01-03")
            page.get_by_role("radiogroup", name="Time format").get_by_role("radio", name="12-hour").check()
            page.get_by_label("Country", exact=True).select_option("AU")
            about.click()
            expect(icon_only).to_be_checked()
            page.get_by_role("button", name="Save changes", exact=True).click()
            expect(page.get_by_label("Timezone", exact=True)).to_have_value("Australia/Melbourne")
            expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_disabled()
            assert store.get(user_id=42).country is config.Country.AUSTRALIA
            assert store.get(user_id=42).user_plate.pins == (
                PinnedAction(action=ModWebUserPlateAction.ABOUT, icon_only=True),
                PinnedAction(action=ModWebUserPlateAction.SETTINGS),
            )
            expect(settings_link).to_have_text("Settings")
            assert store.get(user_id=42).appearance.workspace_mode == "compact"
            assert store.get(user_id=42).appearance.app_settings_page_size == 16
            assert not store.get(user_id=42).appearance.tooltip_above_on_touch_device
            assert not store.get(user_id=42).web_chat.use_24_hour_time
            assert store.get(user_id=42).web_chat.date_format is DateFormat.YEAR_MONTH_DAY
            assert page.evaluate("document.documentElement.style.getPropertyValue('--mod-accent')") == "#22C55E"
            assert page.evaluate("document.documentElement.style.getPropertyValue('--mod-info')") == "#60A5FA"
            assert store.get(user_id=42).timestamp.style == "F"
            about_link = page.get_by_label("Pinned actions").get_by_role(
                "link", name="About", exact=True, include_hidden=True,
            )
            expect(about_link).to_be_attached()
            expect(about_link).to_have_text("")
            expect(about_link).to_have_attribute("data-tooltip", "About")
            page.reload()
            expect(date_format).to_have_value("year_month_day")
            expect(icon_only).to_be_checked()
            expect(settings_link).to_have_text("Settings")
            expect(about_link).to_have_attribute("data-tooltip", "About")
            page.get_by_role("button", name="Reset pinned actions", exact=True).click()
            expect(unpinned).to_be_checked()
            page.get_by_role("button", name="Save changes", exact=True).click()
            expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_disabled()
            expect(settings_link).to_have_text("Settings")
            assert store.get(user_id=42).user_plate == ModWebUserSettings().user_plate
            page.get_by_role("button", name="Reset regional", exact=True).click()
            expect(date_format).to_have_value("browser")
            expect(page.get_by_label("Timezone", exact=True)).to_have_value("UTC")
            assert store.get(user_id=42).timestamp.timezone_name == "Australia/Melbourne"
            page.get_by_role("button", name="Discard changes", exact=True).click()
            expect(date_format).to_have_value("year_month_day")
            expect(page.get_by_label("Timezone", exact=True)).to_have_value("Australia/Melbourne")
            page.get_by_label("Timezone", exact=True).fill("Not/A/Timezone")
            page.get_by_role("button", name="Save changes", exact=True).click()
            expect(error_toast(page)).to_contain_text("timezone")
            expect(page.get_by_label("Timezone", exact=True)).to_have_value("Not/A/Timezone")
            page.get_by_role("button", name="Discard changes", exact=True).click()
            page.get_by_label("Country", exact=True).select_option("JP")
            page.route("**/api/user-settings", lambda route: route.fulfill(status=503), times=1)
            page.get_by_role("button", name="Save changes", exact=True).click()
            expect(error_toast(page)).to_contain_text("503")
            expect(page.get_by_label("Country", exact=True)).to_have_value("JP")
            store.set(
                user_id=42,
                settings=store.get(user_id=42).model_copy(update={"country": config.Country.FRANCE}),
            )
            page.get_by_role("button", name="Save changes", exact=True).click()
            expect(error_toast(page)).to_contain_text("changed elsewhere")
            expect(page.get_by_label("Country", exact=True)).to_have_value("JP")
            page.get_by_role("button", name="Reset appearance", exact=True).click()
            expect(page_size).to_have_value("32")
            expect(error_toast(page)).to_contain_text("changed elsewhere")
            expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_disabled()
            page.get_by_label("Accent colour", exact=True).fill("#22C55E")
            page.get_by_label("Accent colour", exact=True).fill("invalid")
            page.get_by_role("button", name="Reload saved settings").click()
            expect(page_size).to_have_value("16")
            expect(page.get_by_label("Country", exact=True)).to_have_value("FR")
            expect(page.get_by_label("Accent colour", exact=True)).to_have_value("#22C55E")
            expect(page.get_by_label("Accent colour", exact=True)).to_have_attribute("aria-invalid", "false")
            page.get_by_label("Country", exact=True).select_option("JP")
            page.route("**/api/user-settings", lambda route: route.fulfill(status=401), times=1)
            page.get_by_role("button", name="Save changes", exact=True).click()
            expect(error_toast(page)).to_contain_text("Your draft is kept")
            expect(page.get_by_label("Country", exact=True)).to_have_value("JP")
            page.get_by_role("button", name="Reset regional", exact=True).click()
            expect(error_toast(page)).to_contain_text("Your draft is kept")
            expect(page.get_by_role("link", name="Sign in", exact=True)).to_have_attribute("target", "_blank")
            page.get_by_role("button", name="Discard changes", exact=True).click()
            if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
                Path(directory).mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(Path(directory) / f"settings-{width}.png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert errors == []
