"""Account Settings API, persistence, and responsive browser regressions."""

from __future__ import annotations

import os
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

import config
import identity
from _security import Power_Level
from checks.browser_layout import assert_connected, error_toast
from checks.name_cache_check import isolated_name_cache
from mod_web_auth import ModWebUser
from discord_time import RoundingUnit, TimestampStyle
from user_preferences import (
    ModWebTimestampSettings,
    ModWebUserPlateAction,
    ModWebUserSettings,
    UserSettingsAuthorityUpgradeRequiredError,
)
from user_settings_store import ModWebUserSettingsStore
from web_api.browser import MAX_BROWSER_JSON_BYTES, BrowserBodyLimitMiddleware
from web_api.home_routes import create_home_router
from web_api.user_settings_models import UserSettingsConfiguration, UserSettingsProfile
from web_api.user_settings_routes import create_user_settings_router
from web_dash.backend import ModWebDashboardBackend
from web_dash.service import ModWebService

if TYPE_CHECKING:
    from playwright.sync_api import Page


type SettingsFixture = tuple[TestClient, ModWebUserSettingsStore, ModWebService, Path]
AUTH = {"x-test-level": "visitor"}


@pytest.fixture
def settings(tmp_path: Path) -> Iterator[SettingsFixture]:
    store = ModWebUserSettingsStore(tmp_path / "user_settings.json")
    service = ModWebService(backend=ModWebDashboardBackend(user_settings=store))

    def viewer(request: Request, *, required_level: Power_Level) -> ModWebUser:
        level = request.headers.get("x-test-level")
        if level is None:
            raise HTTPException(401, "Sign in required.")
        if Power_Level[level] < required_level:
            raise HTTPException(403, "Insufficient permissions.")
        return ModWebUser(int(request.headers.get("x-test-user", "42")), "Finch", None, None)

    assets = tmp_path / "frontend"
    assets.mkdir()
    (assets / "index.html").write_text('<html><div id="app"></div></html>')
    app = FastAPI()
    app.add_middleware(BrowserBodyLimitMiddleware)
    app.include_router(create_user_settings_router(service, frontend_root=assets))
    app.include_router(create_home_router(service, frontend_root=assets))
    with (
        patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.LOCAL),
        patch.object(config, "mirror_hosting_enabled", return_value=False),
        patch.object(service, "_require_http_user", side_effect=viewer),
        patch.object(
            service,
            "_user_has_level",
            side_effect=lambda _user, level: level <= Power_Level.user,
        ),
        isolated_name_cache(tmp_path) as names,
        patch.object(service, "_user_avatar_uri", return_value=None),
        patch.object(service, "_user_level_label", return_value="Visitor"),
        patch.object(service, "_user_level_tone", return_value="grey"),
        TestClient(app) as client,
    ):
        names.by_id[42] = identity.UserNames(account="Finch", nicknames={"Bird"}, games={"minecraft": ("Miner", None)})
        store.set(
            user_id=42,
            settings=ModWebUserSettings(
                timestamp=ModWebTimestampSettings(style=TimestampStyle.FULL_DATE_TIME, rounding_unit=RoundingUnit.MINUTE),
            ),
        )
        yield client, store, service, assets


def configuration(settings: SettingsFixture) -> UserSettingsConfiguration:
    return UserSettingsConfiguration.model_validate_json(
        settings[0].get("/api/user-settings/config", headers=AUTH).content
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
    assert config_data.identity.pinned_utilities == (settings_link,)
    assert not config_data.identity.pinned_utilities_icon_only
    assert {option.value for option in config_data.actions} == set(ModWebUserPlateAction)
    settings_option = next(option for option in config_data.actions if option.value is ModWebUserPlateAction.SETTINGS)
    assert settings_option.icon == settings_link.icon == "settings"


def test_settings_configuration_accepts_legacy_return_queries(settings: SettingsFixture) -> None:
    client, _, _, _ = settings
    current = client.get("/api/user-settings/config", headers=AUTH)
    legacy = client.get("/api/user-settings/config", headers=AUTH, params={"next_path": "/mod-web?node=erin#apps"})
    assert legacy.status_code == current.status_code == 200
    assert legacy.json() == current.json()


@pytest.mark.skipif(not os.environ.get("YUKIBOT_SETTINGS_BROWSER"), reason="Opt-in Chromium integration check")
@pytest.mark.parametrize("legacy", [False, True])
def test_settings_navigation_preserves_browser_back(settings: SettingsFixture, legacy: bool) -> None:
    from playwright.sync_api import expect, sync_playwright

    with settings_server(settings) as base_url, sync_playwright() as playwright:
        with playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"),
        ) as browser:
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
    payload = profile.model_dump(mode="json")
    payload["values"]["appearance"]["app_settings_page_size"] = "all"
    payload["values"]["appearance"]["primary_color_hex"] = "#22c55e"
    payload["values"]["appearance"]["tooltip_above_on_touch_device"] = False
    payload["values"]["country"] = "AU"
    payload["values"]["timestamp"]["timezone_name"] = "Melbourne"
    payload["values"]["web_chat"]["use_24_hour_time"] = False
    payload["values"]["user_plate"]["visible_actions"] = ["about", "currency"]
    payload["values"]["user_plate"]["icon_only"] = True
    response = client.put("/api/user-settings", headers=AUTH, json=payload)
    assert response.status_code == 200, response.text
    saved = store.get(user_id=42)
    assert saved.appearance.primary_color_hex == "#22C55E"
    assert saved.appearance.app_settings_page_size == "all"
    assert not saved.appearance.tooltip_above_on_touch_device and not saved.web_chat.use_24_hour_time
    assert saved.country is config.Country.AUSTRALIA
    assert saved.user_plate.icon_only
    assert saved.timestamp == ModWebTimestampSettings(
        timezone_name="Australia/Melbourne",
        style=TimestampStyle.FULL_DATE_TIME,
        rounding_unit=RoundingUnit.MINUTE,
    )
    assert response.json()["identity"]["css_variables"]["--mod-accent"] == "#22C55E"
    assert response.json()["identity"]["css_variables"]["--mod-info"] == "#60A5FA"
    assert [link["label"] for link in response.json()["identity"]["pinned_utilities"]] == ["Currency", "About"]
    assert response.json()["identity"]["pinned_utilities_icon_only"]
    assert not response.json()["identity"]["tooltip_above_on_touch_device"]
    profile = UserSettingsProfile.model_validate(response.json()["profile"])
    assert profile.values == saved
    noop = client.put("/api/user-settings", headers=AUTH, json=profile.model_dump(mode="json"))
    assert noop.status_code == 200 and not noop.json()["changed"]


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
    payload = original.model_dump(mode="json")
    payload["values"]["appearance"]["app_settings_page_size"] = 17
    assert client.put("/api/user-settings", headers=AUTH, json=payload).status_code == 422
    assert store.get(user_id=42) == original.values
    payload = original.model_dump(mode="json")
    payload["values"]["user_plate"]["visible_actions"] = ["settings", "settings"]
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
    if width > 600:
        assert_connected(
            grid.get_by_label("Country", exact=True),
            grid.locator(".timezone-control"),
            grid.get_by_label("Time format", exact=True),
            divider=1,
        )
    else:
        assert_connected(*grid.locator(".field-cell").all(), stacked=True, divider=1)

    for label in ("Country", "Time format"):
        assert page.get_by_label(label, exact=True).locator("option").first.evaluate("""element => {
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
            "user_plate": saved.user_plate.model_copy(update={"visible_actions": tuple(ModWebUserPlateAction)}),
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
            account = nav.get_by_role("button", name="Account · Visitor", exact=True)
            expect(account).to_have_text("Visitor")
            history = nav.get_by_role("button", name="Notification history", exact=True)
            menu = nav.get_by_label("Utilities", exact=True)
            history.focus()
            page.keyboard.press("Shift+Tab")
            expect(account).to_be_focused()
            tooltip = nav.get_by_role("tooltip")
            expect(tooltip).to_have_text(f"Discord · Finch\nAlias · {alias}")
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
        expect(page.get_by_role("tooltip")).to_have_text("Finch")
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

    picker.get_by_label("Colour format", exact=True).select_option("rgb")
    red = picker.get_by_label("RGB Red", exact=True)
    red.fill("0")
    red.press("Tab")
    expect(page.get_by_label("Accent colour", exact=True)).to_have_value("#000000")
    picker.get_by_label("Colour format", exact=True).select_option("hsl")
    hue = picker.get_by_label("HSL Hue", exact=True)
    hue.fill("240")
    hue.press("Tab")
    expect(picker.get_by_label("Hue", exact=True)).to_have_value("240")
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


@contextmanager
def settings_server(settings: SettingsFixture) -> Generator[str]:
    """Serve a compiled Svelte shell with temporary account storage."""
    import shutil
    import socket
    import threading
    import time

    import uvicorn
    from fastapi.staticfiles import StaticFiles

    client, _, _, assets = settings
    dist = Path(__file__).resolve().parents[1] / "frontend/dist"
    shutil.copy2(dist / "index.html", assets / "index.html")
    assert isinstance(client.app, FastAPI)
    client.app.mount("/mod-web/frontend/assets", StaticFiles(directory=dist / "assets"))
    server = uvicorn.Server(uvicorn.Config(client.app, host="127.0.0.1", port=0, log_level="error"))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("Browser test server did not start.")
        time.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive()


@pytest.mark.skipif(
    not os.environ.get("YUKIBOT_SETTINGS_BROWSER"),
    reason="Opt-in Chromium integration check",
)
@pytest.mark.parametrize("width", [320, 760, 1440])
def test_browser_settings_preview_save_discard_reset_and_conflicts(settings: SettingsFixture, width: int) -> None:
    from playwright.sync_api import expect, sync_playwright

    _, store, _, _ = settings
    with settings_server(settings) as base_url:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"),
                # Exercise the native scrollbar, which headless Chromium normally hides.
                ignore_default_args=["--hide-scrollbars"],
            )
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
            expect(pinned_actions.locator(".action-choice > svg")).to_have_count(len(ModWebUserPlateAction))
            about_pin = pinned_actions.get_by_role("checkbox", name="About", exact=True)
            about_cell = pinned_actions.locator(".action-choice").filter(
                has=page.get_by_role("checkbox", name="About", exact=True)
            )
            expect(about_cell).to_have_css("font-weight", "500")
            expect(about_cell.locator(".selection-check")).not_to_be_visible()
            original_bounds = about_cell.bounding_box()
            assert original_bounds is not None
            pinned_actions.get_by_text("About", exact=True).click()
            expect(about_pin).to_be_checked()
            expect(about_cell).to_have_css("font-weight", "700")
            expect(about_cell.locator(".selection-check")).to_be_visible()
            checked_bounds = about_cell.bounding_box()
            assert checked_bounds is not None
            assert (checked_bounds["width"], checked_bounds["height"]) == pytest.approx(
                (original_bounds["width"], original_bounds["height"]), abs=0.1
            )
            about_pin.press("Space")
            expect(about_pin).not_to_be_checked()
            expect(about_cell).to_have_css("font-weight", "500")
            expect(about_cell.locator(".selection-check")).not_to_be_visible()
            expect(about_pin).to_be_focused()
            pin_display = page.get_by_role("button", name="Icon only for pinned actions", exact=True)
            expect(pin_display).to_have_attribute("aria-pressed", "false")
            pin_display.click()
            expect(pin_display).to_have_attribute("aria-pressed", "true")
            expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_enabled()
            page.get_by_role("button", name="Reset pinned actions", exact=True).click()
            expect(pin_display).to_have_attribute("aria-pressed", "false")
            expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_disabled()
            pin_display.click()
            page.get_by_role("button", name="Discard changes", exact=True).click()
            expect(pin_display).to_have_attribute("aria-pressed", "false")
            tooltip_preference = page.get_by_role("checkbox", name="Touch tooltips above controls", exact=True)
            header_mode = page.get_by_label("App header", exact=True)
            expect(header_mode).to_have_value("auto")
            page_size = page.get_by_label("App settings page size", exact=True)
            expect(page_size).to_have_value("32")
            page_size.select_option("all")
            expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_enabled()
            page.get_by_role("button", name="Reset appearance", exact=True).click()
            expect(page_size).to_have_value("32")
            expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_disabled()
            page.get_by_text("Touch tooltips above controls", exact=True).click()
            expect(tooltip_preference).not_to_be_checked()
            tooltip_preference.press("Space")
            expect(tooltip_preference).to_be_checked()
            expect(tooltip_preference).to_be_focused()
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
            page.get_by_text("Touch tooltips above controls", exact=True).click()
            page.get_by_label("Timezone", exact=True).fill("Melbourne")
            page.get_by_label("Time format", exact=True).select_option(label="12-hour · 2:30 PM")
            page.get_by_label("Country", exact=True).select_option("AU")
            pinned_actions.get_by_text("Settings", exact=True).click()
            pinned_actions.get_by_text("About", exact=True).click()
            pin_display.click()
            page.get_by_role("button", name="Save changes", exact=True).click()
            expect(page.get_by_label("Timezone", exact=True)).to_have_value("Australia/Melbourne")
            expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_disabled()
            assert store.get(user_id=42).country is config.Country.AUSTRALIA
            assert store.get(user_id=42).user_plate.icon_only
            assert store.get(user_id=42).appearance.workspace_mode == "compact"
            assert store.get(user_id=42).appearance.app_settings_page_size == 16
            assert not store.get(user_id=42).appearance.tooltip_above_on_touch_device
            assert page.evaluate("document.documentElement.style.getPropertyValue('--mod-accent')") == "#22C55E"
            assert page.evaluate("document.documentElement.style.getPropertyValue('--mod-info')") == "#60A5FA"
            assert store.get(user_id=42).timestamp.style == "F"
            about_link = page.get_by_label("Pinned actions").get_by_role(
                "link", name="About", exact=True, include_hidden=True,
            )
            expect(about_link).to_be_attached()
            expect(about_link).to_have_text("")
            expect(about_link).to_have_attribute("data-tooltip", "About")
            page.get_by_role("button", name="Reset pinned actions", exact=True).click()
            expect(pin_display).to_have_attribute("aria-pressed", "false")
            page.get_by_role("button", name="Save changes", exact=True).click()
            expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_disabled()
            expect(settings_link).to_have_text("Settings")
            assert not store.get(user_id=42).user_plate.icon_only
            page.get_by_role("button", name="Reset regional", exact=True).click()
            expect(page.get_by_label("Timezone", exact=True)).to_have_value("UTC")
            assert store.get(user_id=42).timestamp.timezone_name == "Australia/Melbourne"
            page.get_by_role("button", name="Discard changes", exact=True).click()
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
            browser.close()
