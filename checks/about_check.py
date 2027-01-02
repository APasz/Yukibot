"""Public About API, optional account navigation, and compiled-page regressions."""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

import config
from _authority import write_json_object
from _security import Access_Control, Power_Level
from checks.browser_layout import assert_connected, chromium_session, mock_preview_api, touch_at
from checks.browser_server import PORTAL_AUTH, portal_service, stub_frontend
from checks.identity_helpers import isolated_name_cache
from deployment_metadata import DeploymentMetadata
from mod_web_auth import ModWebUser
from web_api.about_routes import create_about_router
from web_dash.service import ModWebService

type AboutFixture = tuple[TestClient, ModWebService]


@pytest.fixture
def about(tmp_path: Path) -> Iterator[AboutFixture]:
    with portal_service(tmp_path, auth=replace(PORTAL_AUTH, bypass_enabled=True)) as service:
        auth = service._auth
        users = tmp_path / "users.json"
        write_json_object(users, {
            level.name: [Access_Control.dev_bypass_user_id(level)] for level in Power_Level if level != Power_Level.guest
        })
        service.set_acl(Access_Control(users))
        assets = tmp_path / "frontend"
        stub_frontend(assets)
        application = FastAPI()
        application.include_router(create_about_router(service.about_configuration, frontend_root=assets))

        def current_user(request: Request) -> ModWebUser | None:
            level = request.headers.get("x-test-level")
            return auth.dev_bypass_user(Power_Level[level]) if level is not None else None

        with (
            patch.object(auth, "current_user", side_effect=current_user),
            isolated_name_cache(tmp_path),
            patch.object(config, "MOD_WEB_DEPLOYMENT_METADATA", None),
            patch.object(config, "MOD_WEB_BUILD_SHA", None),
            patch.object(config, "INDEV", False),
            TestClient(application) as client,
        ):
            yield client, service


@pytest.mark.parametrize("indev", [False, True])
def test_dummy_build_is_only_available_in_development(about: AboutFixture, indev: bool) -> None:
    client, _ = about
    with patch.object(config, "INDEV", indev):
        deployment = client.get("/api/about/config").json()["deployment"]
    if indev:
        assert deployment["revision"] == "deadbeef" * 5
        assert deployment["version"] == "INDEV preview (dummy)"
        assert datetime.fromisoformat(deployment["deployed_at"]) == datetime(2000, 1, 1, tzinfo=timezone.utc)
    else:
        assert deployment is None


def test_about_is_public_read_only_and_not_cached(about: AboutFixture) -> None:
    client, _ = about
    page = client.get("/auth/about", follow_redirects=False)
    assert page.status_code == 200
    assert 'id="app"' in page.text
    assert "_nicegui" not in page.text and "socket.io" not in page.text
    assert page.headers["cache-control"] == "no-store"
    response = client.get("/api/about/config")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["identity"] is None and body["deployment"] is None
    apps = body["supported_apps"]
    assert [(app["scope"], app["label"]) for app in apps if app["install_profile"] == "standard"] == [
        (scope.value, scope.display_name) for scope in config.AppScopes
    ]
    assert [app for app in apps if app["install_profile"] != "standard"] == [
        {"scope": "sevendays", "label": "Undead Legacy", "install_profile": "undead_legacy"}
    ]
    assert body["repository_url"] == "https://github.com/APasz/Yukibot"
    assert client.post("/api/about/config", json={}).status_code == 405


@pytest.mark.parametrize("level", [Power_Level.guest, Power_Level.visitor, Power_Level.sudo])
def test_about_keeps_authorized_account_navigation(about: AboutFixture, level: Power_Level) -> None:
    client, _ = about
    response = client.get("/api/about/config", headers={"x-test-level": level.name})
    assert response.status_code == 200
    account = response.json()["identity"]
    assert account["user_id"] == str(Access_Control.dev_bypass_user_id(level))
    assert account["discord_name"] == f'{account["display_name"]} [Dev {level.name.title()}]'
    assert account["level_label"] == level.name.title()
    utilities = {link["label"]: link for link in account["utilities"]}
    assert utilities["About"]["href"] == "/auth/about"
    assert utilities["Log out"]["href"] == "/auth/logout"
    assert utilities["Discord Time"]["dialog"] == "discord_time"
    assert utilities["Unit converter"]["dialog"] == "unit_converter"
    assert ("Install App" in utilities) == (level >= Power_Level.sudo)
    assert ("Profile" in utilities) == (level >= Power_Level.visitor)
    assert account["avatar_link"] == utilities.get("Profile")
    assert ("Network" in utilities) == (level >= Power_Level.visitor)


def test_showing_a_guest_account_does_not_grant_private_page_access(about: AboutFixture) -> None:
    _, service = about
    request = Request({"type": "http", "headers": [(b"x-test-level", b"guest")]})
    with pytest.raises(HTTPException) as error:
        service.browser_identity(request)
    assert error.value.status_code == 403


@pytest.mark.parametrize("unavailable", ["oauth", "acl"])
def test_public_data_is_available_without_auth_services(
    about: AboutFixture, unavailable: Literal["oauth", "acl"]
) -> None:
    client, service = about
    if unavailable == "oauth":
        service._auth._config = replace(service._auth._config, bypass_enabled=False)
    else:
        service._acl = None
    with patch.object(service, "browser_identity_for", side_effect=AssertionError("Account lookup is unavailable.")):
        response = client.get("/api/about/config")
    assert response.status_code == 200
    assert response.json()["identity"] is None


def test_about_does_not_hide_unexpected_identity_failures(about: AboutFixture) -> None:
    client, service = about
    with patch.object(service, "browser_identity_for", side_effect=HTTPException(503, "Unavailable.")):
        assert client.get("/api/about/config", headers={"x-test-level": "visitor"}).status_code == 503


def test_about_reports_missing_frontend_build(tmp_path: Path) -> None:
    application = FastAPI()
    application.include_router(create_about_router(frontend_root=tmp_path))
    with TestClient(application) as client:
        response = client.get("/auth/about", follow_redirects=False)
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert "frontend has not been built" in response.text


@pytest.mark.skipif(not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check")
@pytest.mark.parametrize("width", [320, 390, 768, 1440])
@pytest.mark.parametrize("signed_in", [False, True])
def test_about_browser_layout_and_navigation(about: AboutFixture, width: int, signed_in: bool) -> None:
    from playwright.sync_api import expect

    client, _ = about
    headers = {"x-test-level": "sudo"} if signed_in else {}
    revision = "abcdef1234567890abcdef1234567890abcdef12"
    metadata = DeploymentMetadata(
        revision=revision,
        deployed_at=datetime(2026, 7, 31, 4, 30, tzinfo=timezone.utc),
        target_name="portal",
        version="v2026.07.31.1",
    )
    with patch.object(config, "MOD_WEB_DEPLOYMENT_METADATA", metadata):
        configuration = client.get("/api/about/config", headers=headers).json()
    with chromium_session() as browser:
        with browser.new_page(
                viewport={"width": width, "height": 1000},
                locale="en-GB",
                timezone_id="Australia/Melbourne",
                has_touch=width < 768,
            ) as page:
            errors: list[str] = []
            requests: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda request: requests.append(request.url))
            mock_preview_api(page, "**/api/about/config", lambda route: route.fulfill(json=configuration))

            def screenshot(state: str) -> None:
                if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
                    Path(directory).mkdir(parents=True, exist_ok=True)
                    page.screenshot(
                        path=str(Path(directory) / f"about-{width}-{'account' if signed_in else 'public'}-{state}.png"),
                        full_page=True,
                    )

            page.goto(os.environ["YUKIBOT_FRONTEND_URL"].rstrip("/") + "/?page=about")
            expect(page).to_have_title("About · Yukibot")
            expect(page.locator(".site-header").get_by_role("heading", name="About", level=1, exact=True)).to_be_visible()
            expect(page.locator("main h1")).to_have_count(0)
            assert_connected(page.locator(".site-header"), page.get_by_role("region", name="What Yukibot does"), stacked=True)
            project = page.get_by_role("region", name="Project", exact=True)
            expect(project).to_contain_text("Started by NaiTechie (AiviA)")
            expect(project).to_contain_text("Completed by APasz")
            avatar = project.locator(".about-credits img")
            expect(avatar).to_be_visible()
            expect(avatar).to_have_js_property("naturalWidth", 256)
            expect(avatar).to_have_js_property("naturalHeight", 256)
            build_chip = page.get_by_role("button", name="Build abcdef1", exact=True)
            tooltip = page.get_by_role("tooltip")
            expect(build_chip).to_be_visible()
            expect(build_chip).to_have_text("abcdef1")
            build_chip.hover()
            expect(tooltip).to_contain_text(revision)
            expect(tooltip).to_contain_text("31 Jul 2026")
            expect(tooltip).to_contain_text("14:30:00")
            expect(tooltip).to_contain_text("v2026.07.31.1")
            tooltip.hover()
            expect(tooltip).to_be_visible()
            screenshot("build-tooltip")
            page.keyboard.press("Escape")
            expect(tooltip).not_to_be_visible()
            build_chip.focus()
            expect(tooltip).to_be_visible()
            page.mouse.move(0, 0)
            expect(tooltip).to_be_visible()
            page.keyboard.press("Escape")
            expect(tooltip).not_to_be_visible()
            expect(build_chip).to_be_focused()
            apps = configuration["supported_apps"]
            expect(page.locator(".about-apps > li")).to_have_count(len(apps))
            for app in apps:
                app_chip = page.locator(".about-apps > li").filter(has_text=app["label"])
                expect(app_chip).to_be_visible()
                icon = app_chip.locator(".app-icon img")
                expect(icon).to_be_visible()
                expect(icon).to_have_js_property("complete", True)
                assert icon.evaluate("image => image.naturalWidth > 0")
                if app["install_profile"] == "undead_legacy":
                    assert "undead_legacy" in (icon.get_attribute("src") or "")
            for font_size in ("100%", "200%"):
                page.evaluate("size => document.documentElement.style.fontSize = size", font_size)
                assert avatar.evaluate("""image => {
                    const panel = image.closest('section');
                    const avatar = image.getBoundingClientRect();
                    const credits = image.nextElementSibling.getBoundingClientRect();
                    const bottom = panel.getBoundingClientRect().bottom - parseFloat(getComputedStyle(panel).borderBottomWidth);
                    return avatar.right < credits.left && Math.abs(avatar.bottom - bottom) < 0.5;
                }"""), f"Avatar must sit beside the credits against the panel bottom at {font_size} text size"
                assert page.locator(".about-apps > li").evaluate_all("""chips => chips.every(chip => {
                    const icon = chip.querySelector('.app-icon').getBoundingClientRect();
                    const bounds = chip.getBoundingClientRect();
                    const style = getComputedStyle(chip);
                    return Math.abs(icon.left - bounds.left - parseFloat(style.borderLeftWidth)) < 0.5
                        && Math.abs(icon.top - bounds.top - parseFloat(style.borderTopWidth)) < 0.5
                        && Math.abs(bounds.bottom - icon.bottom - parseFloat(style.borderBottomWidth)) < 0.5;
                })"""), f"App icons must fill their chips at {font_size} text size"
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                assert page.locator(".header-location").evaluate("""location => {
                    const bounds = location.getBoundingClientRect();
                    return Array.from(document.querySelectorAll('.account-nav > *')).every(control => {
                        const rect = control.getBoundingClientRect();
                        return rect.width === 0 || rect.height === 0
                            || rect.left >= bounds.right - 0.5 || rect.right <= bounds.left + 0.5
                            || rect.top >= bounds.bottom - 0.5 || rect.bottom <= bounds.top + 0.5;
                    });
                }"""), f"Header controls must not overlap the page title at {font_size} text size"
                if signed_in:
                    assert page.locator(".site-header").evaluate("""header => {
                        const bounds = selector => header.querySelector(selector).getBoundingClientRect();
                        const logo = bounds('.brand-symbol');
                        const location = bounds('.header-location');
                        const avatar = bounds('.account-avatar');
                        const badge = bounds('.level-badge');
                        const account = bounds('.account-identity');
                        return logo.top === location.top && logo.bottom === location.bottom &&
                            logo.left === location.left && avatar.top === account.top &&
                            avatar.height >= badge.height && avatar.bottom === badge.top && badge.bottom === account.bottom &&
                            [avatar, badge].every(box => box.left === account.left && box.right === account.right);
                    }"""), f"Logo and stacked account must fill their header edges at {font_size} text size"
            page.evaluate("document.documentElement.style.removeProperty('font-size')")
            expect(page.get_by_role("link", name="GitHub", exact=True)).to_have_attribute(
                "href", configuration["repository_url"]
            )
            expect(page.get_by_role("link", name="Yukibot", exact=True)).to_have_attribute("href", "/mod-web")
            expect(page.get_by_role("link", name="Home", exact=True)).to_have_count(0)
            if signed_in:
                account = page.locator(".account-identity")
                expect(account).to_have_text("Sudo")
                expect(account).to_have_attribute("href", "/profile")
                if width < 768:
                    account.scroll_into_view_if_needed()
                    bounds = account.bounding_box()
                    assert bounds
                    x = bounds["x"] + bounds["width"] / 2
                    y = bounds["y"] + bounds["height"] / 2
                    with touch_at(page.context.new_cdp_session(page), x, y):
                        expect(tooltip).to_be_visible()
                else:
                    account.hover()
                expect(tooltip).to_have_text(f'{configuration["identity"]["discord_name"]}\n→ Profile')
                expect(tooltip).to_be_in_viewport(ratio=1)
                screenshot("tooltip")
                page.keyboard.press("Escape")
                expect(tooltip).not_to_be_visible()
                page.get_by_label("Utilities", exact=True).click()
                expect(page.get_by_role("link", name="About", exact=True)).to_have_attribute("aria-current", "page")
                expect(page.get_by_role("link", name="Log out", exact=True)).to_have_attribute("href", "/auth/logout")
                for utility in configuration["identity"]["utilities"]:
                    icon = page.locator(".utility-menu-items").get_by_role(
                        "link", name=utility["label"], exact=True
                    ).locator("svg")
                    expect(icon).to_have_count(1)
                    expect(icon).to_have_attribute("aria-hidden", "true")
                screenshot("utilities")
                page.keyboard.press("Escape")
                expect(page.get_by_role("link", name="Log out", exact=True)).not_to_be_visible()
                expect(page.get_by_role("link", name="Sign in", exact=True)).to_have_count(0)
            else:
                expect(page.get_by_label("Utilities", exact=True)).to_have_count(0)
                expect(page.get_by_role("link", name="Sign in", exact=True)).to_have_attribute(
                    "href", "/auth/signin?next_path=%2Fauth%2Fabout"
                )
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert page.locator(".build-footer").evaluate(
                "footer => footer.getBoundingClientRect().top >= document.querySelector('main').getBoundingClientRect().bottom"
            )
            screenshot("page")

            if signed_in:
                account = page.locator(".account-identity")
                account.locator("img").dispatch_event("error")
                expect(account.locator("svg")).to_be_visible()
                expect(account).to_have_text("Sudo")

            minecraft_chip = page.locator(".about-apps > li").filter(has_text="Minecraft")
            minecraft_chip.locator("img").dispatch_event("error")
            expect(minecraft_chip.locator("svg")).to_be_visible()
            expect(minecraft_chip.get_by_text("Minecraft", exact=True)).to_be_visible()

            configuration["supported_apps"].append({"scope": "custom-app", "label": "Custom app"})
            configuration["deployment"]["deployed_at"] = "2026-12-14T04:30:00Z"
            page.reload()
            custom_chip = page.locator(".about-apps > li").filter(has_text="Custom app")
            expect(custom_chip.locator("svg")).to_be_visible()
            expect(custom_chip.get_by_text("Custom app", exact=True)).to_be_visible()
            if width < 768:
                build_chip.tap()
            else:
                build_chip.click()
            expect(tooltip).to_contain_text("15:30:00")
            page.get_by_role("heading", name="About", level=1, exact=True).click()
            expect(tooltip).not_to_be_visible()

            configuration["deployment"]["deployed_at"] = None
            page.reload()
            build_chip.click()
            expect(tooltip).to_contain_text(revision)
            expect(tooltip.locator("time")).to_have_count(0)

            configuration["deployment"] = None
            page.reload()
            expect(page.get_by_text("Minecraft", exact=True)).to_be_visible()
            expect(build_chip).to_have_count(0)
            page.route("**/api/about/config", lambda route: route.fulfill(status=503), times=1)
            page.reload()
            toast = page.get_by_role("region", name="Notifications", exact=True).get_by_role("article")
            expect(toast).to_contain_text("HTTP 503")
            toast.get_by_role("button", name="Retry", exact=True).click()
            expect(toast).to_have_count(0)
            expect(page.get_by_text("Minecraft", exact=True)).to_be_visible()
            assert not errors
            assert not any("_nicegui" in url or "socket.io" in url for url in requests)
            assert not any("/api/network/" in url or "/api/aliases/" in url for url in requests)
