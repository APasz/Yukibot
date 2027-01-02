"""Opt-in Chromium checks against a built frontend with simulated install APIs."""

import json
import os
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

import pytest
from pydantic import JsonValue

from _json_data import decode_json
from apps._config import FactorioUpdateConfig
from apps._install_types import AppInstallProfile, MinecraftLoader
from apps._installation_models import AppFactorioInstallRecipe, AppInstanceInstallDefaults, AppNativeInstallRecipe
from apps._registry import load_app_registration
from apps.factorio import APP_REGISTRATION as FACTORIO_REGISTRATION
from checks.browser_layout import browser as browser
from checks.browser_layout import background_colour, error_toast, mock_preview_api
from checks.browser_layout import page as page
from checks.installer_helpers import RECIPE, STATUS
from node_api.app_install_models import (
    NodeAppInstallBranch,
    NodeAppInstallCatalog,
    NodeAppInstallProfile,
    NodeAppInstallState,
)
from node_api.app_installer import NodeAppInstallerService
from web_api.app_installer_routes import (
    InstallAvailability,
    InstallerConfiguration,
    InstallerNode,
    InstallJob,
)
from web_api.browser import BrowserDeployment, BrowserIdentity

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Page, Route

type InstallPayload = dict[str, JsonValue]


def _install_payload(route: Route) -> InstallPayload:
    """Inspect the submitted JSON before the server applies defaults."""
    body = route.request.post_data
    assert body is not None
    payload = decode_json(body)
    assert isinstance(payload, dict)
    return payload


def _check_secret_visibility(page: Page, label: str, value: str) -> None:
    from playwright.sync_api import expect

    control = page.get_by_label(label, exact=True)
    expect(control).to_have_attribute("type", "password")
    toggle = page.get_by_role("button", name=f"Show {label}", exact=True)
    control_id = control.get_attribute("id")
    assert control_id is not None
    expect(toggle).to_have_attribute("aria-controls", control_id)
    toggle.press("Enter")
    expect(control).to_have_attribute("type", "text")
    expect(control).to_have_value(value)
    page.get_by_role("button", name=f"Hide {label}", exact=True).press("Space")
    expect(control).to_have_attribute("type", "password")
    expect(control).to_have_value(value)


def _configuration(*nodes: str) -> InstallerConfiguration:
    return InstallerConfiguration(
        identity=BrowserIdentity(user_id="42", display_name="Finch", is_admin=True),
        deployment=BrowserDeployment(revision="abcdef1"),
        nodes=tuple(
            InstallerNode(node_name=name, label=name.title()) for name in nodes
        ),
    )


@pytest.mark.skipif(
    not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check"
)
@pytest.mark.parametrize("width", [320, 1280])
def test_app_artwork_loads_and_recovers_after_a_failed_image(
    browser: Browser, width: int, tmp_path: Path
) -> None:
    from playwright.sync_api import expect

    recipes = (
        RECIPE,
        replace(RECIPE, scope="factorio", label="Factorio"),
        replace(RECIPE, scope="minecraft", label="Minecraft"),
        replace(RECIPE, scope="custom_app", label="Custom app"),
    )
    configuration = _configuration("erin").model_copy(
        update={"nodes": (InstallerNode(
            node_name="erin", label="Erin",
            avatar_uri="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' width='36' height='360'/>",
        ),)},
    )

    def route_api(route: Route) -> None:
        path = urlsplit(route.request.url).path
        if path.endswith("/config"):
            route.fulfill(json=configuration.model_dump(mode="json"))
        elif path.endswith("/availability"):
            route.fulfill(json={"node": path.split("/")[-2], "blocked": False, "job_id": None})
        elif path.endswith("/catalog"):
            route.fulfill(
                json=NodeAppInstallCatalog(node="erin", recipes=recipes).to_mapping()
            )
        else:
            recipe = next(
                recipe for recipe in recipes if path.endswith(f"/apps/{recipe.scope}")
            )
            route.fulfill(json=recipe.to_mapping())

    with browser.new_page(viewport={"width": width, "height": 1000}) as page:
        mock_preview_api(page, "**/api/app-installer/**", route_api)
        page.goto(
            os.environ["YUKIBOT_FRONTEND_URL"].rstrip("/") + "/?page=installer"
        )
        node = page.get_by_role("button", name="Erin", exact=True)
        expect(page.locator(".site-header").get_by_role("heading", name="App Installer", level=1, exact=True)).to_be_visible()
        expect(page.locator("main h1")).to_have_count(0)
        avatar = node.locator("img")
        expect(avatar).not_to_have_js_property("naturalWidth", 0)
        node_bounds = node.bounding_box()
        avatar_bounds = avatar.bounding_box()
        assert node_bounds is not None and avatar_bounds is not None
        assert avatar_bounds["height"] == pytest.approx(avatar_bounds["width"])
        assert avatar_bounds["height"] == pytest.approx(node_bounds["height"])
        node.click()
        game = page.get_by_role("button", name="Garry's Mod", exact=True)
        expect(game.locator(".app-icon img")).to_be_visible()
        expect(
            page.get_by_role("button", name="Custom app", exact=True).locator(
                ".app-icon svg"
            )
        ).to_be_visible()
        expect(game.locator("img")).not_to_have_js_property("naturalWidth", 0)
        minecraft = page.get_by_role("button", name="Minecraft", exact=True)
        expect(minecraft.locator("img")).not_to_have_js_property("naturalWidth", 0)
        directory = Path(os.environ.get("YUKIBOT_SCREENSHOT_DIR", str(tmp_path)))
        directory.mkdir(parents=True, exist_ok=True)
        page.screenshot(
            path=str(directory / f"app-icons-choices-{width}.png"), full_page=True
        )
        deferred: list[Route] = []
        page.route("**/apps/gmod", lambda route: deferred.append(route), times=1)
        game.click()
        header_status = page.locator(".wizard-header").get_by_role("status")
        expect(header_status).to_have_text("Loading releases")
        icon = page.locator(".selected-app .app-icon")
        expect(icon.locator("img")).to_be_visible()
        icon.locator("img").dispatch_event("error")
        expect(icon.locator("svg")).to_be_visible()
        assert len(deferred) == 1
        deferred[0].fulfill(json=RECIPE.to_mapping())
        expect(header_status).to_have_text("Releases loaded")
        expect(icon.locator("img")).to_have_count(0)
        expect(icon.locator("svg")).to_be_visible()
        page.get_by_role("button", name="Back", exact=True).click()
        page.get_by_role("button", name="Factorio", exact=True).click()
        expect(icon.locator("img")).to_be_visible()
        expect(icon.locator("img")).not_to_have_js_property("naturalWidth", 0)
        page.get_by_role("button", name="Back", exact=True).click()
        minecraft.click()
        expect(icon.locator("img")).not_to_have_js_property("naturalWidth", 0)
        page.get_by_role("button", name="Back", exact=True).click()
        game.click()
        expect(icon.locator("img")).not_to_have_js_property("naturalWidth", 0)
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )


def _native_preview(page: Page, scope: str, latest: str, *pinned: str) -> list[InstallPayload]:

    template = load_app_registration(scope).template
    assert template.native_releases is not None
    recipe = NodeAppInstallerService._catalog_recipe(
        AppNativeInstallRecipe(
            scope=scope, label=template.label or scope.title(), default_port=template.join_port,
            discover=template.native_releases, inputs=template.install_inputs,
        ),
        defaults=AppInstanceInstallDefaults(instance_key="alpha", subfolder=f"{scope}-alpha"),
    )
    releases = replace(recipe, default_branch_id=latest, branches=(
        NodeAppInstallBranch.native(scope, latest, f"Latest stable ({latest})"),
        *(NodeAppInstallBranch.native(scope, version, version) for version in pinned),
    ))
    replies = {
        "config": _configuration("erin").model_dump(mode="json"),
        "availability": {"node": "erin", "blocked": False, "job_id": None},
        "catalog": NodeAppInstallCatalog(node="erin", recipes=(recipe,)).to_mapping(),
        scope: releases.to_mapping(),
        "beammp-credential-sources": [{"node_name": "nova", "label": "Nova", "sources": [{
            "app_name": "beammp_alpha", "label": "Other server", "credential_kinds": ["beammp_auth_key"],
        }]}],
        "preflight": {"node": "erin", "scope": scope, "message": "Ready."},
        "fabric": {
            "game_version": "1.16.5", "loader": "fabric", "stable": ["0.20.1", "0.12.12"],
            "prereleases": ["0.20.3-beta", "0.20.2"],
        },
        "forge": {"game_version": "1.20.1", "loader": "forge", "stable": ["47.4.10", "47.4.9"], "prereleases": ["47.4.11"]},
        "neoforge": {"game_version": "1.21.1", "loader": "neoforge", "stable": ["21.1.9"], "prereleases": ["21.1.10-beta"]},
    }
    requests: list[InstallPayload] = []

    def respond(route: Route) -> None:
        endpoint = urlsplit(route.request.url).path.split("/")[-1]
        if endpoint == "preflight":
            requests.append(_install_payload(route))
        route.fulfill(json=replies[endpoint])

    mock_preview_api(page, "**/api/app-installer/**", respond)
    return requests


def _open_minecraft(page: Page, *pinned: str) -> list[InstallPayload]:
    requests = _native_preview(page, "minecraft", "26.4.1", *pinned)
    page.goto(os.environ["YUKIBOT_FRONTEND_URL"].rstrip("/") + "/?page=installer")
    page.get_by_role("button", name="Erin", exact=True).click()
    page.get_by_role("button", name="Minecraft", exact=True).click()
    return requests


@pytest.mark.skipif(not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check")
@pytest.mark.parametrize("width", [320, 1280])
def test_minecraft_loader_selection(browser: Browser, width: int) -> None:
    from playwright.sync_api import expect

    with browser.new_page(viewport={"width": width, "height": 900}) as page:
        requests = _open_minecraft(page, "1.21.1", "1.16.5", "1.12.2")
        release = page.get_by_label("Minecraft version", exact=True)
        expect(page.get_by_role("heading", name="Server software")).to_be_visible()
        fabric = page.get_by_role("button", name="Fabric", exact=True)
        selected_icon = page.locator(".wizard-header .selected-app .app-icon img")
        install = page.get_by_role("button", name="Install", exact=True)
        install_icon = install.locator(".app-icon img")
        icons: dict[str, str] = {}
        for name in ("Vanilla", "Fabric", "Forge", "NeoForge"):
            icon = page.get_by_role("button", name=name, exact=True).locator(".app-icon img")
            expect(icon).not_to_have_js_property("naturalWidth", 0)
            source = icon.get_attribute("src")
            assert source
            icons[name] = source
        assert len(set(icons.values())) == len(icons)
        expect(selected_icon).to_have_attribute("src", icons["Vanilla"])
        expect(release).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
            page.screenshot(path=str(Path(directory) / f"software-{width}.png"), full_page=True)
        build = page.get_by_role("combobox", name="Loader version", exact=True)
        toggle = page.get_by_label("Show prereleases")
        next_step = page.get_by_role("button", name="Next", exact=True)
        page.route("**/26.4.1/loaders/fabric", lambda route: route.fulfill(json={
            "game_version": "26.4.1", "loader": "fabric", "stable": [], "prereleases": ["0.21.0-beta"],
        }))
        fabric.click()
        expect(selected_icon).to_have_attribute("src", icons["Fabric"])
        expect(release).to_have_value("26.4.1")
        java = page.get_by_label("Java version", exact=True)
        expect(java.locator("option")).to_have_text(["Java 25 (recommended)"])
        expect(release.locator("option")).to_have_text(["Latest stable (26.4.1)", "1.21.1", "1.16.5"])
        expect(next_step).to_be_disabled()
        expect(page.locator(".wizard-header").get_by_role("status")).to_have_text("Choose a build")
        expect(build).to_be_disabled()
        expect(build).to_have_accessible_description("Turn on “Show prereleases” to choose a build.")
        toggle.check()
        expect(build).to_be_enabled()
        expect(build).to_have_accessible_description("Select a build to continue.")
        build.select_option("0.21.0-beta")
        expect(next_step).to_be_enabled()
        toggle.press("Space")
        expect(build).to_be_disabled()
        expect(build).to_have_value("")
        expect(next_step).to_be_disabled()
        page.route("**/1.21.1/loaders/fabric", lambda route: route.fulfill(json={
            "game_version": "1.21.1", "loader": "fabric", "stable": [], "prereleases": ["0.21.0"],
        }))
        release.select_option("1.21.1")
        expect(next_step).to_be_disabled()
        page.get_by_label("Show other builds").check()
        expect(build.locator("option")).to_have_text(["No recommended build", "0.21.0"])
        build.select_option("0.21.0")
        expect(next_step).to_be_enabled()
        page.route(
            "**/1.16.5/loaders/fabric",
            lambda route: route.fulfill(status=503, json={"detail": "Fabric offline."}), times=1,
        )
        release.select_option("1.16.5")
        expect(page.get_by_text("Fabric offline.", exact=True)).to_be_visible()
        expect(next_step).to_be_disabled()
        page.get_by_role("button", name="Retry loader lookup").click()
        expect(build).to_have_value("0.20.1")
        page.get_by_label("Show newer builds and prereleases").check()
        expect(build.locator("option")).to_have_text([
            "0.20.1", "0.12.12", "0.20.3-beta (prerelease)", "0.20.2 (newer)",
        ])
        build.select_option("0.12.12")
        expect(java).to_have_value("8")
        java.select_option("17")
        expect(page.get_by_text("Mojang recommends Java 8.", exact=False)).to_be_visible()
        next_step.click()
        expect(page.locator(".selected-app")).to_have_text("Minecraft 1.16.5 · Fabric")
        expect(selected_icon).to_have_attribute("src", icons["Fabric"])
        page.get_by_role("checkbox", name="I accept the Minecraft EULA").check()
        review = page.get_by_role("button", name="Review install")
        review.click()
        expect(page.locator("dl")).to_contain_text("Fabric 0.12.12")
        expect(install_icon).to_have_attribute("src", icons["Fabric"])
        expect(page.locator("dl")).to_contain_text("Java 17")
        assert requests[-1]["branch_id"] == "1.16.5"
        assert requests[-1]["minecraft"] == {
            "accept_eula": True, "max_heap_gib": 4, "rcon_port": 25575,
            "java_major": 17, "mod_loader": {"loader": "fabric", "version": "0.12.12"},
        }
        back = page.get_by_role("button", name="Back", exact=True)
        back.click()
        back.click()
        expect(build).to_have_value("0.12.12")
        expect(java).to_have_value("17")
        back.click()
        expect(build).to_have_count(0)
        expect(selected_icon).to_have_attribute("src", icons["Vanilla"])
        page.get_by_role("button", name="NeoForge", exact=True).click()
        expect(release.locator("option")).to_have_text(["1.21.1"])
        expect(java).to_have_value("21")
        expect(build).to_have_value("21.1.9")
        expect(build.locator("option")).to_have_count(1)
        expect(toggle).not_to_be_checked()
        toggle.check()
        build.select_option("21.1.10-beta")
        toggle.uncheck()
        expect(build).to_have_value("21.1.9")
        toggle.check()
        build.select_option("21.1.10-beta")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        next_step.click()
        review.click()
        expect(page.locator("dl")).to_contain_text("NeoForge 21.1.10-beta")
        expect(selected_icon).to_have_attribute("src", icons["NeoForge"])
        expect(install_icon).to_have_attribute("src", icons["NeoForge"])
        expect(install_icon).not_to_have_js_property("naturalWidth", 0)
        assert requests[-1]["branch_id"] == "1.21.1"
        assert requests[-1]["minecraft"] == {
            "accept_eula": True, "max_heap_gib": 4, "rcon_port": 25575,
            "java_major": 21, "mod_loader": {"loader": "neoforge", "version": "21.1.10-beta"},
        }
        status = replace(STATUS, scope="minecraft", minecraft_loader=MinecraftLoader.NEOFORGE)
        job = InstallJob(status=status, running=status.running).model_dump(mode="json")
        starts: list[Route] = []
        page.route("**/jobs", lambda route: starts.append(route))
        page.route(f"**/jobs/{status.job_id}", lambda route: route.fulfill(json=job))
        ready_box = install.bounding_box()
        install.click()
        starting = page.get_by_role("button", name="Starting install", exact=True)
        expect(starting).to_be_disabled()
        expect(starting).to_have_text("Starting…" if width == 320 else "Starting install…", use_inner_text=True)
        expect(starting).to_have_attribute("aria-busy", "true")
        assert starting.bounding_box() == ready_box
        assert len(starts) == 1
        starts[0].fulfill(json=job)
        expect(page.get_by_role("region", name="Install status")).to_be_visible()
        assert parse_qs(urlsplit(page.url).query)["job"] == [status.job_id]
        page.reload()
        expect(page.locator(".selected-app img")).to_have_attribute("src", icons["NeoForge"])


@pytest.mark.skipif(not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check")
@pytest.mark.parametrize("prereleases", [[], [None]], ids=["empty", "malformed"])
def test_minecraft_invalid_builds_and_pending_availability(page: Page, prereleases: list[str | None]) -> None:
    from playwright.sync_api import expect

    _native_preview(page, "minecraft", "1.20.1")
    availability: list[Route] = []
    page.route("**/availability", lambda route: availability.append(route))
    page.route("**/loaders/forge", lambda route: route.fulfill(json={
        "game_version": "1.20.1", "loader": "forge", "stable": [], "prereleases": prereleases,
    }), times=1)
    page.goto(os.environ["YUKIBOT_FRONTEND_URL"].rstrip("/") + "/?page=installer&node=erin")
    page.get_by_role("button", name="Minecraft", exact=True).click()
    page.get_by_role("button", name="Forge", exact=True).click()
    status = page.locator(".wizard-header").get_by_role("status")
    expect(status).to_have_text("Builds unavailable")
    next_step = page.get_by_role("button", name="Next", exact=True)
    expect(next_step).to_be_disabled()
    page.get_by_role("button", name="Retry loader lookup").click()
    next_step.click()
    page.get_by_role("checkbox", name="I accept the Minecraft EULA").check()
    page.get_by_role("button", name="Review install").click()
    expect(status).to_have_text("Checking availability")
    install = page.get_by_role("button", name="Install", exact=True)
    expect(install).to_be_disabled()
    availability[0].fulfill(json={"node": "erin", "blocked": False, "job_id": None})
    expect(status).to_have_text("Ready to install")
    expect(install).to_be_enabled()


@pytest.mark.skipif(not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check")
@pytest.mark.parametrize("width", [320, 720, 880, 1280])
def test_forge_recommended_build(browser: Browser, width: int) -> None:
    from playwright.sync_api import expect

    with browser.new_page(viewport={"width": width, "height": 900}) as page:
        requests = _open_minecraft(page, "1.21.1", "1.20.1", "1.19.2", "1.18.2", "1.16.5", "1.12.2")
        forge = page.get_by_role("button", name="Forge", exact=True)
        expect(forge).to_be_visible()
        releases = ["1.20.1", "1.19.2", "1.18.2", "1.16.5", "1.12.2"]
        versions = " · ".join(releases)
        expect(forge).to_contain_text(versions)
        expect(forge).to_have_accessible_description(f"Supported Minecraft versions {versions}")
        steps = page.get_by_role("list", name="Installation steps")
        step_bounds = steps.bounding_box()
        assert step_bounds
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
            page.screenshot(path=str(Path(directory) / f"forge-{width}.png"), full_page=True)
        forge.click()
        release = page.get_by_label("Minecraft version", exact=True)
        expect(release).to_have_value("1.20.1")
        assert steps.bounding_box() == step_bounds
        expect(release.locator("option")).to_have_text(releases)
        java = page.get_by_label("Java version", exact=True)
        expect(java.locator("option")).to_have_text(["Java 17 (recommended)", "Java 21", "Java 25"])
        java.select_option("21")
        build = page.get_by_label("Loader version")
        expect(build).to_have_value("47.4.10")
        expect(build.locator("option")).to_have_text(["47.4.10 (recommended)", "47.4.9"])
        toggle = page.get_by_label("Show newer builds", exact=True)
        toggle.check()
        build.select_option("47.4.11")
        toggle.uncheck()
        expect(build).to_have_value("47.4.10")
        build.select_option("47.4.9")
        page.route("**/1.12.2/loaders/forge", lambda route: route.fulfill(json={
            "game_version": "1.12.2", "loader": "forge",
            "stable": ["14.23.5.2859", "14.23.5.2854"], "prereleases": ["14.23.5.2860"],
        }))
        release.select_option("1.12.2")
        expect(java).to_have_value("8")
        expect(build).to_have_value("14.23.5.2859")
        expect(build.locator("option")).to_have_count(2)
        toggle.check()
        build.select_option("14.23.5.2860")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.get_by_role("button", name="Next", exact=True).click()
        page.get_by_role("checkbox", name="I accept the Minecraft EULA").check()
        page.get_by_role("button", name="Review install").click()
        expect(page.locator("dl")).to_contain_text("Forge 14.23.5.2860")
        assert requests[-1]["branch_id"] == "1.12.2"
        assert requests[-1]["minecraft"] == {
            "accept_eula": True, "max_heap_gib": 4, "rcon_port": 25575,
            "java_major": 8, "mod_loader": {"loader": "forge", "version": "14.23.5.2860"},
        }


@pytest.mark.skipif(not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check")
@pytest.mark.parametrize("width", [320, 1280])
def test_minecraft_vanilla_setup(browser: Browser, width: int) -> None:
    from playwright.sync_api import expect

    with browser.new_page(viewport={"width": width, "height": 1000}) as page:
        requests = _open_minecraft(page, "1.12.2")
        vanilla = page.get_by_role("button", name="Vanilla", exact=True)
        expect(vanilla).to_be_visible()
        expect(page.get_by_role("button", name="NeoForge", exact=True)).to_have_count(0)
        vanilla.click()
        expect(page.get_by_label("Loader version")).to_have_count(0)
        release = page.get_by_label("Minecraft version", exact=True)
        expect(release).to_have_value("26.4.1")
        release.select_option("1.12.2")
        page.get_by_role("button", name="Next", exact=True).click()
        expect(page.get_by_label("Game port")).to_have_value("25565")
        rcon = page.get_by_label("RCON port")
        heap = page.get_by_label("Maximum Java heap (GiB)")
        slider = page.get_by_role("slider", name="Maximum Java heap")
        expect(rcon).to_have_value("25575")
        expect(heap).to_have_value("4")
        expect(slider).to_have_value("4")
        consent = page.get_by_role("checkbox", name="I accept the Minecraft EULA")
        expect(consent).not_to_be_checked()
        review = page.get_by_role("button", name="Review install")
        review.click()
        assert not requests and not consent.evaluate("element => element.validity.valid")
        consent.check()
        heap.fill("")
        review.click()
        assert not requests and not heap.evaluate("element => element.validity.valid")
        slider.press("ArrowRight")
        expect(heap).to_have_value("1")
        slider.scroll_into_view_if_needed()
        track = slider.bounding_box()
        assert track
        middle = track["y"] + track["height"] / 2
        page.mouse.move(track["x"] + track["width"], middle)
        page.mouse.down()
        expect(heap).to_have_value("16")
        page.mouse.move(track["x"], middle)
        page.mouse.up()
        expect(heap).to_have_value("1")
        heap.fill("5")
        expect(slider).to_have_value("5")
        slider.press("ArrowRight")
        expect(heap).to_have_value("6")
        expect(slider).to_have_attribute("aria-valuetext", "6 GiB")
        rcon.fill("25565")
        review.click()
        expect(page.get_by_text("Game and RCON ports must be different.", exact=True)).to_be_visible()
        assert not requests
        rcon.fill("25675")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
            page.screenshot(path=str(Path(directory) / f"minecraft-{width}.png"), full_page=True)
        review.click()
        expect(page.locator(".wizard-header").get_by_role("status")).to_have_text("Ready to install")
        expect(page.locator("dl")).to_contain_text("6 GiB")
        assert requests[-1]["branch_id"] == "1.12.2"
        assert requests[-1]["minecraft"] == {"accept_eula": True, "max_heap_gib": 6, "rcon_port": 25675, "java_major": 8}


@pytest.mark.skipif(not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check")
def test_custom_heap_and_review_with_large_text(page: Page) -> None:
    from playwright.sync_api import expect

    page.set_viewport_size({"width": 320, "height": 900})
    page.emulate_media(reduced_motion="reduce")
    requests = _open_minecraft(page)
    page.get_by_role("button", name="Vanilla", exact=True).click()
    page.get_by_role("button", name="Next", exact=True).click()
    heap = page.get_by_label("Maximum Java heap (GiB)")
    slider = page.get_by_role("slider", name="Maximum Java heap")
    heap.fill("24")
    slider.focus()
    expect(heap).to_have_value("24")
    expect(slider).to_have_attribute("aria-valuetext", "24 GiB")
    slider.press("ArrowLeft")
    expect(heap).to_have_value("23")
    slider.press("ArrowRight")
    expect(heap).to_have_value("24")
    page.get_by_role("checkbox", name="I accept the Minecraft EULA").check()
    page.get_by_role("button", name="Review install").click()
    expect(page.locator("dl")).to_contain_text("24 GiB")
    options = requests[-1]["minecraft"]
    assert isinstance(options, dict) and options["max_heap_gib"] == 24
    page.evaluate("document.documentElement.style.fontSize = '200%'")
    install = page.get_by_role("button", name="Install", exact=True)
    install.hover()
    assert install.evaluate("element => element.getAnimations({subtree: true}).length === 0")
    title = page.get_by_role("heading", name="Review install", exact=True).bounding_box()
    button = install.bounding_box()
    assert title and button
    assert title["y"] + title["height"] <= button["y"]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("button", name="Back", exact=True).click()
    expect(heap).to_have_value("24")


@pytest.mark.skipif(not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check")
@pytest.mark.parametrize("width", [320, 1280])
def test_beammp_auth_key_and_copy(browser: Browser, width: int) -> None:
    from playwright.sync_api import expect

    with browser.new_page(viewport={"width": width, "height": 1000}) as page:
        requests = _native_preview(page, "beammp", "v3.9.3", "v3.9.2")
        page.goto(os.environ["YUKIBOT_FRONTEND_URL"].rstrip("/") + "/?page=installer")
        page.get_by_role("button", name="Erin", exact=True).click()
        page.route("**/apps/beammp", lambda route: route.fulfill(status=503, json={"detail": "Offline"}), times=1)
        page.get_by_role("button", name="BeamMP", exact=True).click()
        advance = page.get_by_role("button", name="Next", exact=True)
        expect(page.locator(".wizard-header").get_by_role("status")).to_have_text("Releases unavailable")
        expect(advance).to_be_disabled()
        page.get_by_role("button", name="Retry release lookup").click()
        release = page.get_by_label("Release version")
        expect(release).to_have_value("v3.9.3")
        release.select_option("v3.9.2")
        advance.click()
        advance.click()
        expect(error_toast(page, "App Installer")).to_contain_text("AuthKey is required")
        key = page.get_by_label("BeamMP AuthKey", exact=True)
        key.fill("test-key")
        expect(key).to_have_attribute("type", "password")
        expect(page.get_by_role("button", name="Show BeamMP AuthKey")).to_have_count(0)
        expect(page.get_by_role("link", name="Open BeamMP Keymaster")).to_have_attribute("href", "https://keymaster.beammp.com/")
        advance.click()
        page.get_by_role("button", name="Review install").click()
        expect(page.locator(".wizard-header").get_by_role("status")).to_have_text("Ready to install")
        assert requests[-1]["inputs"] == {"beammp_auth_key": "preflight-secret"}
        expect(page.locator("body")).not_to_contain_text("test-key")
        assert "test-key" not in page.evaluate("JSON.stringify(localStorage) + JSON.stringify(sessionStorage)")
        back = page.get_by_role("button", name="Back", exact=True)
        back.click()
        back.click()
        authentication = page.get_by_label("Authentication source")
        deferred: list[Route] = []
        page.route("**/beammp-credential-sources", lambda route: deferred.append(route), times=1)
        authentication.select_option("existing")
        expect(key).to_have_count(0)
        source = page.get_by_label("Existing BeamMP instance")
        expect(source).to_be_disabled()
        authentication.select_option("manual")
        expect(key).to_have_value("")
        authentication.select_option("existing")
        expect(source).to_be_enabled()
        deferred[0].fulfill(status=401, json={"detail": "Expired request"})
        source.select_option(label="Other server")
        expect(page.get_by_text("Source · Nova", exact=True)).to_be_visible()
        expect(page.get_by_text("Only one server", exact=False)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        advance.click()
        expect(page.get_by_label("Game port")).to_have_value("30814")
        page.get_by_role("button", name="Review install").click()
        expect(page.get_by_text("Nova / Other server · AuthKey")).to_be_visible()
        assert requests[-1]["inputs"] == {} and requests[-1]["branch_id"] == "v3.9.2"
        assert requests[-1]["credential_source"] == {
            "node_name": "nova", "app_name": "beammp_alpha", "kind": "beammp_auth_key",
        }


@pytest.mark.skipif(not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check")
@pytest.mark.parametrize("width", [320, 1280])
def test_factorio_public_listing_and_direct_connect(browser: Browser, width: int, tmp_path: Path) -> None:
    from playwright.sync_api import expect

    template = FACTORIO_REGISTRATION.template
    recipe = NodeAppInstallerService._catalog_recipe(
        AppFactorioInstallRecipe(
            scope="factorio", label="Factorio", default_port=template.join_port,
            factorio_update=FactorioUpdateConfig(), inputs=template.install_inputs,
        ),
        defaults=AppInstanceInstallDefaults(instance_key="alpha", subfolder="factorio-alpha"),
    )
    preflights: list[InstallPayload] = []
    submissions: list[InstallPayload] = []
    source_available = True
    sources_failed = False
    deferred_sources: list[Route] = []
    defer_sources = False

    def route_api(route: Route) -> None:
        path = urlsplit(route.request.url).path
        if path.endswith("/config"):
            route.fulfill(json=_configuration("erin").model_dump(mode="json"))
        elif path.endswith("/availability"):
            route.fulfill(json={"node": path.split("/")[-2], "blocked": False, "job_id": None})
        elif path.endswith("/catalog"):
            route.fulfill(json=NodeAppInstallCatalog(node="erin", recipes=(recipe,)).to_mapping())
        elif path.endswith("/apps/factorio"):
            route.fulfill(json=recipe.to_mapping())
        elif path.endswith("/factorio-credential-sources"):
            if sources_failed:
                route.fulfill(status=503, json={"detail": "Authentication sources unavailable"})
                return
            if defer_sources:
                deferred_sources.append(route)
                return
            route.fulfill(json=[
                {"node_name": "nova", "label": "Nova", "sources": [{
                    "app_name": "factorio_alpha", "label": "Existing Factory", "username": "factory",
                    "credential_kinds": ["factorio_token", "factorio_password"],
                }] if source_available else []},
                {"node_name": "offline", "label": "Offline", "sources": [], "unavailable_reason": "Node unavailable"},
                {"node_name": "empty", "label": "Empty", "sources": []},
                {"node_name": "unconfigured", "label": "Unconfigured", "sources": [{
                    "app_name": "factorio_empty", "label": "Unconfigured Factory", "username": None,
                    "credential_kinds": [], "unavailable_reason": "No saved username and token or password.",
                }]},
            ])
        elif path.endswith("/preflight"):
            preflights.append(_install_payload(route))
            route.fulfill(json={"node": "erin", "scope": "factorio", "message": "Ready."})
        elif path.endswith("/jobs"):
            body = _install_payload(route)
            submissions.append(body)
            if body.get("credential_source"):
                route.fulfill(status=403, json={"detail": "Source server settings read access denied."})
            else:
                status = replace(STATUS, scope="factorio", state=NodeAppInstallState.READY, app_name="factorio_alpha")
                route.fulfill(json=InstallJob(status=status, running=False, app_url="/factorio").model_dump(mode="json"))
        else:
            raise AssertionError(path)

    with browser.new_page(viewport={"width": width, "height": 1000}) as page:
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        mock_preview_api(page, "**/api/app-installer/**", route_api)
        page.goto(os.environ["YUKIBOT_FRONTEND_URL"].rstrip("/") + "/?page=installer")
        page.get_by_role("button", name="Erin", exact=True).click()
        page.get_by_role("button", name="Factorio", exact=True).click()
        expect(page.get_by_label("Release branch")).to_have_value("stable")
        page.get_by_role("button", name="Next", exact=True).click()
        expect(page.get_by_label("Server listing")).to_have_value("direct")
        expect(page.get_by_label("Factorio username")).to_have_count(0)
        page.get_by_role("button", name="Next", exact=True).click()
        expect(page.get_by_text("Installation checks a disposable world.", exact=True)).to_be_visible()
        page.get_by_role("button", name="Review install", exact=True).click()
        expect(page.locator(".wizard-header").get_by_role("status")).to_have_text("Ready to install")
        assert preflights[-1]["public_listing"] is False and preflights[-1]["inputs"] == {}
        page.get_by_role("button", name="Back", exact=True).click()
        page.get_by_role("button", name="Back", exact=True).click()
        page.get_by_label("Server listing").select_option("public")
        page.get_by_role("button", name="Next", exact=True).click()
        expect(error_toast(page, "App Installer")).to_contain_text("Factorio username is required")
        page.get_by_label("Factorio username", exact=True).fill("factory")
        page.get_by_label("Factorio token", exact=True).fill("secret-token")
        page.get_by_label("Authentication", exact=True).select_option("factorio_password")
        expect(page.get_by_label("Factorio account password", exact=True)).to_have_value("")
        page.get_by_label("Factorio account password", exact=True).fill(" secret-password ")
        page.get_by_label("Authentication", exact=True).select_option("factorio_token")
        expect(page.get_by_label("Factorio token", exact=True)).to_have_value("")
        page.get_by_label("Factorio token", exact=True).fill("secret-token")
        _check_secret_visibility(page, "Factorio token", "secret-token")
        expect(page.get_by_role("button", name="Show Factorio username", exact=True)).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        screenshot_directory = Path(os.environ.get("YUKIBOT_SCREENSHOT_DIR", str(tmp_path)))
        screenshot_directory.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(screenshot_directory / f"factorio-public-{width}.png"), full_page=True)
        page.get_by_role("button", name="Show Factorio token", exact=True).click()
        page.get_by_role("button", name="Next", exact=True).click()
        page.get_by_role("button", name="Review install", exact=True).click()
        expect(page.locator(".wizard-header").get_by_role("status")).to_have_text("Ready to install")
        assert preflights[-1]["public_listing"] is True
        assert preflights[-1]["inputs"] == {"factorio_username": "factory", "factorio_token": "preflight-secret"}
        expect(page.locator("body")).not_to_contain_text("secret-token")
        assert "secret-token" not in page.evaluate("JSON.stringify(localStorage) + JSON.stringify(sessionStorage)")
        page.get_by_role("button", name="Back", exact=True).click()
        page.get_by_role("button", name="Back", exact=True).click()
        expect(page.get_by_label("Factorio token", exact=True)).to_have_attribute("type", "password")
        page.get_by_label("Authentication source", exact=True).select_option("existing")
        source_select = page.get_by_label("Existing Factorio instance", exact=True)
        expect(source_select).to_be_enabled()
        expect(page.get_by_text("Could not load instances from Offline.")).to_be_visible()
        groups = source_select.locator("optgroup")
        assert groups.evaluate_all("groups => groups.map(group => group.label)") == [
            "Nova", "Unconfigured",
        ]
        expect(source_select.get_by_role("option", name="Unconfigured Factory", exact=False)).to_be_disabled()
        option_background = background_colour(source_select.locator("option").first)
        for group in groups.all():
            assert background_colour(group) == option_background
        expect(page.get_by_label("Factorio username", exact=True)).to_have_count(0)
        expect(page.get_by_label("Factorio token", exact=True)).to_have_count(0)
        page.get_by_role("button", name="Next", exact=True).click()
        expect(error_toast(page, "App Installer")).to_contain_text("Choose a Factorio instance")
        source_select.select_option(json.dumps(["nova", "factorio_alpha"], separators=(",", ":")))
        expect(page.get_by_label("Authentication", exact=True)).to_have_value("factorio_token")
        page.get_by_label("Authentication", exact=True).select_option("factorio_password")
        expect(page.get_by_text("Source · Nova · factory", exact=True)).to_be_visible()
        expect(error_toast(page, "App Installer")).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.screenshot(path=str(screenshot_directory / f"factorio-copy-{width}.png"), full_page=True)
        page.get_by_role("button", name="Next", exact=True).click()
        page.get_by_role("button", name="Review install", exact=True).click()
        expect(page.locator(".wizard-header").get_by_role("status")).to_have_text("Ready to install")
        assert preflights[-1]["inputs"] == {}
        assert preflights[-1]["credential_source"] == {"node_name": "nova", "app_name": "factorio_alpha", "kind": "factorio_password"}
        expect(page.get_by_text("Authentication", exact=True).locator("..").locator("dd")).to_have_text(
            "Nova / Existing Factory · Account password"
        )
        page.get_by_role("button", name="Back", exact=True).click()
        page.get_by_role("button", name="Back", exact=True).click()
        defer_sources = True
        page.get_by_role("button", name="Refresh instances", exact=True).click()
        expect(source_select).to_be_disabled()
        page.get_by_role("button", name="Back", exact=True).click()
        assert len(deferred_sources) == 1
        deferred_sources[0].fulfill(status=401, json={"detail": "Stale authentication error"})
        page.get_by_role("button", name="Next", exact=True).click()
        expect(source_select).to_be_enabled()
        expect(error_toast(page, "App Installer")).to_have_count(0)
        defer_sources = False
        sources_failed = True
        page.get_by_role("button", name="Refresh instances", exact=True).click()
        toast = page.get_by_role("region", name="Notifications").get_by_role("article", name="Authentication sources unavailable")
        expect(toast).to_be_visible()
        expect(error_toast(page, "App Installer")).to_have_count(0)
        sources_failed = False
        next_step = page.get_by_role("button", name="Next", exact=True)
        next_step.evaluate("element => element.scrollIntoView({block: 'center'})")
        next_step.click()
        toast.get_by_role("button", name="Retry", exact=True).click()
        expect(toast).to_have_count(0)
        expect(source_select).to_be_visible()
        source_available = False
        page.get_by_role("button", name="Refresh instances", exact=True).click()
        expect(error_toast(page, "App Installer")).to_contain_text("no longer available")
        expect(source_select).to_have_value("")
        source_available = True
        page.get_by_role("button", name="Refresh instances", exact=True).click()
        expect(source_select).to_be_enabled()
        source_select.select_option(json.dumps(["nova", "factorio_alpha"], separators=(",", ":")))
        page.get_by_role("button", name="Next", exact=True).click()
        page.get_by_role("button", name="Review install", exact=True).click()
        page.get_by_role("button", name="Install", exact=True).click()
        expect(error_toast(page, "App Installer")).to_contain_text("Source server settings read access denied")
        page.get_by_role("button", name="Back", exact=True).click()
        page.get_by_role("button", name="Back", exact=True).click()
        page.get_by_label("Authentication source", exact=True).select_option("manual")
        page.get_by_label("Factorio username", exact=True).fill("factory")
        page.get_by_label("Authentication", exact=True).select_option("factorio_password")
        page.get_by_label("Factorio account password", exact=True).fill("   ")
        page.get_by_role("button", name="Next", exact=True).click()
        page.get_by_role("button", name="Review install", exact=True).click()
        expect(page.get_by_text("Factorio account password", exact=True).locator("..").locator("dd")).to_have_text("ready")
        expect(page.get_by_role("button", name="Install", exact=True)).to_be_enabled()
        page.locator(".wizard-header").get_by_role("button", name="Install", exact=True).click()
        expect(page.get_by_role("region", name="Install status")).to_be_visible()
        assert submissions[-1]["inputs"] == {"factorio_username": "factory", "factorio_password": "   "}
        assert "credential_source" not in submissions[-1]
        assert not errors


@pytest.mark.skipif(
    not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check"
)
@pytest.mark.parametrize("width", [320, 768, 1920])
def test_installer_workflow_reload_and_cancellation(browser: Browser, width: int, tmp_path: Path) -> None:
    from playwright.sync_api import expect

    config = _configuration("erin")
    status = replace(STATUS, log_lines=("Downloading game files",))
    submissions: list[InstallPayload] = []
    status_reads = 0
    status_failure = False
    preflight_requests: list[Route] = []

    def route_api(route: Route) -> None:
        nonlocal status, status_reads
        path = urlsplit(route.request.url).path
        if path.endswith("/config"):
            route.fulfill(json=config.model_dump(mode="json"))
        elif path.endswith("/availability"):
            route.fulfill(
                json={
                    "blocked": bool(submissions) and status.running,
                    "node": "erin", "job_id": status.job_id if submissions else None,
                }
            )
        elif path.endswith("/catalog"):
            route.fulfill(
                json=NodeAppInstallCatalog(node="erin", recipes=(RECIPE,)).to_mapping()
            )
        elif path.endswith("/apps/gmod"):
            route.fulfill(json=RECIPE.to_mapping())
        elif path.endswith("/preflight"):
            assert _install_payload(route)["inputs"] == {
                "steam_game_server_login_token": "preflight-secret"
            }
            preflight_requests.append(route)
        elif path.endswith("/jobs"):
            submissions.append(_install_payload(route))
            route.fulfill(json=job_view())
        elif path.endswith("/cancel"):
            status = replace(
                status,
                state=NodeAppInstallState.CANCEL_REQUESTED,
                summary="Cancellation requested",
            )
            route.fulfill(json=job_view())
        elif path.endswith("/jobs/job-1"):
            status_reads += 1
            if status_failure:
                route.fulfill(
                    status=502, json={"detail": "Node temporarily unavailable"}
                )
            else:
                route.fulfill(json=job_view())
        else:
            raise AssertionError(f"Unexpected installer route: {path}")

    def job_view() -> dict[str, object]:
        return InstallJob(
            status=status,
            running=status.running,
            app_url=None,
        ).model_dump(mode="json")

    with browser.new_page(viewport={"width": width, "height": 1000}) as page:
        errors: list[str] = []
        requests: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda request: requests.append(request.url))
        mock_preview_api(page, "**/api/app-installer/**", route_api)
        page.goto(
            os.environ["YUKIBOT_FRONTEND_URL"].rstrip("/") + "/?page=installer"
        )
        page.get_by_role("button", name="Erin", exact=True).click()
        expect(page.get_by_role("contentinfo", name="Deployment")).to_have_count(0)
        page.get_by_role("button", name="Garry's Mod", exact=True).click()
        expect(page.get_by_label("Release branch")).to_have_value("public")
        page.get_by_role("button", name="Next", exact=True).click()
        page.get_by_role("button", name="Next", exact=True).click()
        expect(error_toast(page, "App Installer")).to_contain_text("GSLT is required")
        page.get_by_label("GSLT", exact=True).fill("write-only-secret")
        _check_secret_visibility(page, "GSLT", "write-only-secret")
        page.get_by_role("button", name="Next", exact=True).click()
        expect(page.get_by_label("Server name")).to_have_value("Garry's Mod")
        page.get_by_label("Server name").fill("")
        page.get_by_role("button", name="Review install", exact=True).click()
        assert not preflight_requests
        assert not page.get_by_label("Server name").evaluate("element => element.validity.valid")
        page.get_by_label("Server name").fill("  Garry's Mod  ")
        page.get_by_label("Game port").fill("00027015")
        server_box = page.get_by_label("Server name").locator("..").bounding_box()
        assert server_box
        page.get_by_role("button", name="Show advanced settings").click()
        expect(page.get_by_label("Instance ID")).to_have_value("alpha")
        page.get_by_label("Instance ID").fill("beta")
        page.get_by_label("Install folder").fill("gmod-beta")
        page.get_by_label("Install folder").press("Enter")
        header_status = page.locator(".wizard-header").get_by_role("status")
        expect(header_status).to_have_text("Checking setup")
        expect(page.get_by_role("button", name="Review install", exact=True)).to_be_disabled()
        expect(page.get_by_role("button", name="Back", exact=True)).to_be_disabled()
        assert len(preflight_requests) == 1
        preflight_requests[0].fulfill(
            json={
                "node": "erin",
                "scope": "gmod",
                "message": "Server setup is ready to install.",
            }
        )
        expect(header_status).to_have_text("Ready to install")
        instructions = page.get_by_text("Check these choices before the installer begins.", exact=True)
        note = instructions.bounding_box()
        ready = header_status.bounding_box()
        assert note and ready
        assert note["x"] + note["width"] <= ready["x"]
        assert note["y"] + note["height"] / 2 == pytest.approx(ready["y"] + ready["height"] / 2, abs=1)
        install = page.get_by_role("button", name="Install", exact=True)
        artwork = install.locator("img")
        expect(artwork).to_have_css("object-fit", "contain")
        icon = artwork.bounding_box()
        button = install.bounding_box()
        assert icon and button
        assert icon["width"] == icon["height"] < button["height"]
        expect(
            page.get_by_text("Server setup is ready to install.", exact=True)
        ).to_have_count(0)
        expect(
            page.get_by_role("heading", name="Review install", exact=True)
        ).to_be_visible()
        review_field = page.locator("dl").get_by_text("Server name", exact=True).locator("..")
        review_box = review_field.bounding_box()
        assert review_box and review_box["height"] == pytest.approx(server_box["height"])
        assert review_field.locator("dd").text_content() == "Garry's Mod"
        expect(page.locator("dl").get_by_text("Game port", exact=True).locator("..").locator("dd")).to_have_text("27015")
        expect(page.locator("body")).not_to_contain_text("write-only-secret")
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        page.screenshot(
            path=str(tmp_path / f"installer-review-{width}.png"), full_page=True
        )
        if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
            page.screenshot(
                path=str(Path(directory) / f"installer-review-{width}.png"),
                full_page=True,
            )
        header_status.hover()
        expect(page.get_by_role("tooltip")).to_have_text("Server setup is ready to install")
        install.click()
        expect(page.get_by_role("region", name="Install status")).to_be_visible()
        expect(
            page.get_by_label("Installer output", exact=True)
        ).not_to_be_visible()
        page.locator("details.install-log > summary").click()
        expect(page.get_by_label("Installer output", exact=True)).to_be_visible()
        assert submissions[0]["inputs"] == {
            "steam_game_server_login_token": "write-only-secret"
        }
        assert submissions[0]["instance_key"] == "beta"
        assert "job=job-1" in page.url
        assert "write-only-secret" not in page.evaluate("JSON.stringify(localStorage) + JSON.stringify(sessionStorage)")
        page.reload()
        expect(page.get_by_role("button", name="Cancel install")).to_be_visible()
        assert status_reads > 0
        status_failure = True
        toast = page.get_by_role('region', name='Notifications', exact=True).get_by_role('article')
        expect(toast).to_contain_text(
            "Node temporarily unavailable", timeout=10000
        )
        status_failure = False
        toast.get_by_role("button", name="Retry", exact=True).click()
        expect(toast).to_have_count(0)
        # The button changes immediately, before the node acknowledges cancellation.
        with page.expect_response("**/jobs/job-1/cancel"):
            page.get_by_role("button", name="Cancel install").click()
        expect(
            page.get_by_role("button", name="Cancellation requested…")
        ).to_be_disabled()
        status = replace(
            status, state=NodeAppInstallState.CANCELLED, summary="Install cancelled"
        )
        page.get_by_role("button", name="Install another app").click(timeout=10000)
        expect(
            page.get_by_role("heading", name="Choose a node", exact=True)
        ).to_be_visible()
        assert "job=" not in page.url
        assert not errors
        assert not any("socket.io" in url or "_nicegui" in url for url in requests)


@pytest.mark.skipif(
    not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check"
)
def test_switching_nodes_ignores_late_catalog_and_availability(browser: Browser) -> None:
    from playwright.sync_api import expect

    deferred: dict[str, Route] = {}

    def route_api(route: Route) -> None:
        path = urlsplit(route.request.url).path
        if path.endswith("/config"):
            route.fulfill(json=_configuration("slow", "fast").model_dump(mode="json"))
        elif "/slow/" in path:
            deferred[path.rsplit("/", 1)[-1]] = route
        elif path.endswith("/availability"):
            route.fulfill(json={"node": "fast", "blocked": False, "job_id": "fast-job"})
        elif "/fast/" in path:
            route.fulfill(json={"node": "fast", "recipes": []})
        else:
            raise AssertionError(path)

    with browser.new_page() as page:
        mock_preview_api(page, "**/api/app-installer/**", route_api)
        page.goto(
            os.environ["YUKIBOT_FRONTEND_URL"].rstrip("/") + "/?page=installer"
        )
        page.get_by_role("button", name="Slow", exact=True).click()
        expect(page.get_by_text("Loading app choices…", exact=True)).to_be_visible()
        page.get_by_role("button", name="Back", exact=True).click()
        page.get_by_role("button", name="Fast", exact=True).click()
        expect(
            page.get_by_text("This node has no installable apps.", exact=True)
        ).to_be_visible()
        last = page.get_by_role("link", name="View last install")
        expect(last).to_be_visible()
        assert set(deferred) == {"catalog", "availability"}
        deferred["availability"].fulfill(json={"node": "slow", "blocked": True, "job_id": "slow-job"})
        deferred["catalog"].fulfill(json={"node": "slow", "recipes": [RECIPE.to_mapping()]})
        expect(
            page.get_by_text("This node has no installable apps.", exact=True)
        ).to_be_visible()
        expect(
            page.get_by_role("button", name="Garry's Mod", exact=True)
        ).to_have_count(0)


@pytest.mark.skipif(
    not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check"
)
@pytest.mark.parametrize("width", [320, 1280])
@pytest.mark.parametrize("scope", ["sevendays", "ets", "ats"])
def test_branch_order_indicators_and_compact_status(browser: Browser, scope: str, width: int) -> None:
    from playwright.sync_api import expect

    beta_id = "latest_experimental" if scope == "sevendays" else "public_beta"
    pinned_id = "v3.5" if scope == "sevendays" else "temporary_1_56"
    standard = NodeAppInstallProfile(
        profile=AppInstallProfile.STANDARD, label="Vanilla"
    )
    profiles = (standard,)
    if scope == "sevendays":
        profiles += (
            NodeAppInstallProfile(
                profile=AppInstallProfile.UNDEAD_LEGACY,
                label="Undead Legacy",
                steam_branch_id="v2.6",
                game_version="2.6",
                overhaul_version="2.7.40",
            ),
        )
    recipe = replace(
        RECIPE,
        scope=scope,
        fields=(),
        profiles=profiles,
        branches=(
            NodeAppInstallBranch(branch_id=pinned_id, label="Pinned version"),
            NodeAppInstallBranch(branch_id="public", label="Stable"),
            NodeAppInstallBranch(branch_id=beta_id, label="Experimental / Public Beta"),
        ),
    )
    deferred: list[Route] = []

    def route_api(route: Route) -> None:
        path = urlsplit(route.request.url).path
        if path.endswith("/config"):
            route.fulfill(json=_configuration("erin").model_dump(mode="json"))
        elif path.endswith("/availability"):
            route.fulfill(json={"node": path.split("/")[-2], "blocked": False, "job_id": None})
        elif path.endswith("/catalog"):
            route.fulfill(
                json=NodeAppInstallCatalog(node="erin", recipes=(recipe,)).to_mapping()
            )
        elif path.endswith(f"/apps/{scope}"):
            deferred.append(route)
        else:
            raise AssertionError(path)

    with browser.new_page(viewport={"width": width, "height": 1000}) as page:
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        mock_preview_api(page, "**/api/app-installer/**", route_api)
        page.goto(
            os.environ["YUKIBOT_FRONTEND_URL"].rstrip("/") + "/?page=installer"
        )
        page.get_by_role("button", name="Erin", exact=True).click()
        page.get_by_role("button", name=recipe.label, exact=True).click()
        header_status = page.locator(".wizard-header").get_by_role("status")
        expect(header_status).to_have_text("Loading releases")
        expect(page.get_by_role("button", name="Next", exact=True)).to_be_disabled()
        expect(
            page.get_by_text("Loading current release options…", exact=True)
        ).to_have_count(0)
        assert len(deferred) == 1
        deferred[0].fulfill(json=recipe.to_mapping())
        expect(header_status).to_have_text("Releases loaded")
        assert header_status.locator(".status-message").evaluate("""element =>
                [...element.children].every(child => {
                    const style = getComputedStyle(child);
                    const parent = getComputedStyle(element);
                    return style.color === parent.color && style.fontSize === parent.fontSize;
                })
            """)
        selector = page.get_by_role(
            "combobox", name="Release branch", exact=True
        )
        expect(selector).to_have_value("public")
        expect(selector).to_have_accessible_description(
            "Stable branch: follows the current stable release."
        )
        assert selector.locator("option").evaluate_all(
            "options => options.map(option => option.value)"
        ) == ["public", beta_id, pinned_id]
        expect(
            page.get_by_role("img", name="Stable branch:", exact=False)
        ).to_be_visible()
        selector.select_option(beta_id)
        expect(
            page.get_by_role("img", name="Experimental branch:", exact=False)
        ).to_be_visible()
        expect(
            page.get_by_text(
                "This selection appears to be an experimental or beta release.",
                exact=True,
            )
        ).to_have_count(0)
        expect(page.get_by_text("Node default:", exact=False)).to_have_count(0)
        if directory := os.environ.get("YUKIBOT_SCREENSHOT_DIR"):
            page.screenshot(
                path=str(
                    Path(directory) / f"installer-branches-{scope}-{width}.png"
                ),
                full_page=True,
            )
        selector.select_option(pinned_id)
        expect(
            page.get_by_role(
                "img", name="Pinned to a specific version branch.", exact=True
            )
        ).to_be_visible()
        if scope == "sevendays":
            artwork = page.locator(".selected-app .app-icon img")
            vanilla = artwork.get_attribute("src")
            assert vanilla
            installation = page.get_by_role("combobox", name="Installation", exact=True)
            installation.select_option("undead_legacy")
            overhaul = artwork.get_attribute("src")
            assert overhaul and overhaul != vanilla
            artwork.dispatch_event("error")
            expect(page.locator(".selected-app .app-icon svg")).to_be_visible()
            installation.select_option("standard")
            expect(artwork).to_have_attribute("src", vanilla)
            installation.select_option("undead_legacy")
            expect(artwork).to_have_attribute("src", overhaul)
            expect(artwork).not_to_have_js_property("naturalWidth", 0)
            expect(page.locator(".selected-app .game-label")).to_have_text("Undead Legacy")
            expect(
                page.get_by_role(
                    "img", name="Pinned to a specific version branch.", exact=True
                )
            ).to_be_visible()
            page.get_by_role("button", name="Next", exact=True).click()
            expect(page.get_by_label("Server name", exact=True)).to_have_value("7D2D Undead Legacy")
            page.get_by_role("button", name="Back", exact=True).click()
            installation.select_option("standard")
            expect(artwork).to_have_attribute("src", vanilla)
            expect(page.locator(".selected-app .game-label")).to_have_text(recipe.label)
            page.get_by_role("button", name="Next", exact=True).click()
            expect(page.get_by_label("Server name", exact=True)).to_have_value(recipe.label)
            page.get_by_role("button", name="Back", exact=True).click()
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        page.get_by_role("button", name="Back", exact=True).click()
        page.get_by_role("button", name="Back", exact=True).click()
        expect(
            page.get_by_role("heading", name="Choose a node", exact=True)
        ).to_be_visible()
        expect(
            page.get_by_role("button", name="Erin", exact=True)
        ).to_have_attribute("aria-pressed", "false")
        expect(page.locator(".wizard-header")).not_to_contain_text(recipe.label)
        page.get_by_role("button", name="Erin", exact=True).click()
        page.get_by_role("button", name=recipe.label, exact=True).click()
        assert len(deferred) == 2
        deferred[-1].fulfill(status=503, json={"detail": "Release options temporarily unavailable"})
        toast = page.get_by_role("region", name="Notifications").get_by_role("article")
        expect(toast).to_contain_text("Using cached choices")
        page.get_by_role("button", name="Next", exact=True).click()
        expect(page.get_by_label("Server name")).to_be_visible()
        toast.get_by_role("button", name="Retry", exact=True).click()
        expect(header_status).to_have_text("Loading releases")
        expect(selector).to_be_visible()
        assert len(deferred) == 3
        deferred[-1].fulfill(json=recipe.to_mapping())
        expect(header_status).to_have_text("Releases loaded")
        expect(toast).to_have_count(0)
        assert not errors


@pytest.mark.skipif(
    not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check"
)
@pytest.mark.parametrize("width", (320, 1280))
@pytest.mark.parametrize(
    "terminal_state",
    (NodeAppInstallState.READY, NodeAppInstallState.FAILED),
)
def test_monitor_preserves_log_disclosure_and_follows_output(
    browser: Browser, width: int, terminal_state: NodeAppInstallState
) -> None:
    from playwright.sync_api import expect

    reads = 0
    state = NodeAppInstallState.INSTALLING

    def route_api(route: Route) -> None:
        nonlocal reads
        path = urlsplit(route.request.url).path
        if path.endswith("/config"):
            route.fulfill(json=_configuration("erin").model_dump(mode="json"))
        elif path.endswith("/jobs/job-1"):
            reads += 1
            status = replace(
                STATUS,
                scope="sevendays",
                profile=AppInstallProfile.UNDEAD_LEGACY,
                summary=f"Status read {reads}",
                state=state,
                progress_percent=100.0,
                log_lines=tuple(f"Output line {index}" for index in range(reads, reads + 100)),
            )
            route.fulfill(json=InstallJob(
                status=status, running=status.running
            ).model_dump(mode="json"))
        else:
            raise AssertionError(path)

    with browser.new_page(viewport={"width": width, "height": 1000}) as page:
        page.clock.install()
        mock_preview_api(page, "**/api/app-installer/**", route_api)
        page.goto(
            os.environ["YUKIBOT_FRONTEND_URL"].rstrip("/")
            + "/?page=installer&node=erin&job=job-1"
        )
        output = page.get_by_label("Installer output", exact=True)
        summary = page.locator("details.install-log > summary")
        expect(summary).to_be_visible()
        expect(page.locator(".selected-app img")).to_have_js_property("naturalWidth", 64)
        expect(output).not_to_be_visible()
        assert page.locator(".progress-row > span").evaluate("""element => {
                const label = element.getBoundingClientRect();
                const bar = element.previousElementSibling.getBoundingClientRect();
                const text = document.createRange();
                text.selectNodeContents(element);
                return text.getClientRects().length === 1 && label.left >= bar.right
                    && Math.abs((label.top + label.bottom - bar.top - bar.bottom) / 2) < 1;
            }""")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        summary.click()
        for read in (1, 2):
            expect(page.get_by_text(f"Status read {read}", exact=True)).to_be_visible()
            expect(output).to_be_visible()
            page.wait_for_function("""() => {
                    const output = document.querySelector('textarea[aria-label="Installer output"]');
                    return output.scrollTop > 0
                        && output.scrollTop + output.clientHeight >= output.scrollHeight - 1;
                }""")
            if read == 1:
                page.clock.run_for(1500)
        summary.click()
        page.clock.run_for(1500)
        expect(page.get_by_text("Status read 3", exact=True)).to_be_visible()
        expect(output).not_to_be_visible()
        summary.click()
        expect(output).to_be_visible()
        if terminal_state is not NodeAppInstallState.READY:
            summary.click()
        state = terminal_state
        page.clock.run_for(1500)
        expect(page.get_by_role("button", name="Install another app")).to_be_visible()
        expect(output).to_be_visible()


@pytest.mark.skipif(
    not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check"
)
@pytest.mark.parametrize("outcome", [200, 401, 403, 404, 502])
def test_monitor_polling_stops_or_backs_off_as_appropriate(browser: Browser, outcome: int) -> None:
    from playwright.sync_api import expect

    reads = 0
    availability_reads = 0
    response_code = 200
    finished = False

    def route_api(route: Route) -> None:
        nonlocal reads, availability_reads
        path = urlsplit(route.request.url).path
        if path.endswith("/config"):
            route.fulfill(json=_configuration("erin").model_dump(mode="json"))
        elif path.endswith("/availability"):
            availability_reads += 1
            route.fulfill(json={"node": path.split("/")[-2], "blocked": False, "job_id": None})
        elif path.endswith("/jobs/job-1"):
            reads += 1
            if response_code != 200:
                route.fulfill(
                    status=response_code,
                    json={"detail": f"Monitor error {response_code} (read {reads})"},
                )
                return
            status = replace(
                STATUS,
                summary=f"Status read {reads}",
                state=NodeAppInstallState.FAILED if finished else STATUS.state,
                log_lines=("Installer failed",) if finished else (),
            )
            route.fulfill(
                json=InstallJob(
                    status=status, running=status.running
                ).model_dump(mode="json")
            )
        else:
            raise AssertionError(path)

    with browser.new_page() as page:
        page.clock.install(time=datetime(2026, 12, 17, tzinfo=timezone.utc))
        # UI and network waits must not advance the exact backoff boundary.
        page.clock.pause_at(datetime(2026, 12, 17, 0, 0, 1, tzinfo=timezone.utc))
        mock_preview_api(page, "**/api/app-installer/**", route_api)
        page.goto(
            os.environ["YUKIBOT_FRONTEND_URL"].rstrip("/")
            + "/?page=installer&node=erin&job=job-1"
        )
        expect(page.get_by_text("Status read 1", exact=True)).to_be_visible()
        page.route('**/auth/signin?*', lambda route: route.fulfill(content_type='text/html', body='<h1>Sign in</h1>'))
        return_path = urlsplit(page.url).path + '?' + urlsplit(page.url).query
        assert availability_reads == 0
        if outcome == 200:
            page.evaluate(
                "Object.defineProperty(document, 'hidden', {configurable: true, value: true}); document.dispatchEvent(new Event('visibilitychange'))"
            )
            page.clock.run_for(10000)
            assert reads == 1
            page.evaluate(
                "Object.defineProperty(document, 'hidden', {configurable: true, value: false}); document.dispatchEvent(new Event('visibilitychange'))"
            )
            expect(page.get_by_text("Status read 2", exact=True)).to_be_visible()
            finished = True
            page.clock.run_for(1500)
            expect(
                page.get_by_role("button", name="Install another app")
            ).to_be_visible()
            assert reads == 3
        else:
            response_code = outcome
            page.clock.run_for(1500)
            if outcome == 401:
                page.wait_for_url('**/auth/signin?*')
                assert parse_qs(urlsplit(page.url).query)['next_path'] == [return_path]
                assert availability_reads == 0
                return
            error_notice = error_toast(page)
            expect(error_notice).to_contain_text(f"Monitor error {outcome}")
            if outcome == 502:
                page.clock.run_for(2999)
                assert reads == 2
                page.clock.run_for(1)
                expect(error_notice).to_contain_text("(read 3)")
                assert reads == 3
                response_code = 200
                page.clock.run_for(6000)
                expect(
                    page.get_by_text("Status read 4", exact=True)
                ).to_be_visible()
                finished = True
                page.clock.run_for(1500)
                expect(
                    page.get_by_role("button", name="Install another app")
                ).to_be_visible()
            elif outcome == 404:
                expect(
                    page.get_by_role("button", name="Back to installer")
                ).to_be_visible()
        if finished:
            expect(
                page.get_by_label("Installer output", exact=True)
            ).to_be_visible()
        stopped_reads = reads
        page.clock.run_for(30000)
        assert reads == stopped_reads
        assert availability_reads == 0


@pytest.mark.skipif(
    not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check"
)
@pytest.mark.parametrize("width", [320, 1280])
def test_busy_installer_hides_setup_and_restores_the_draft(
    browser: Browser, width: int, tmp_path: Path,
) -> None:
    from playwright.sync_api import expect

    configuration = _configuration("erin")
    busy = InstallAvailability(node="erin", blocked=True, job_id="job-1")
    available = InstallAvailability(node="erin", blocked=False)
    availability = busy
    availability_failed = False
    recipe = replace(RECIPE, fields=())

    def route_api(route: Route) -> None:
        path = urlsplit(route.request.url).path
        if path.endswith("/config"):
            route.fulfill(json=configuration.model_dump(mode="json"))
        elif path.endswith("/availability"):
            if availability_failed:
                route.fulfill(status=503, json={"detail": "Availability temporarily unavailable."})
            else:
                route.fulfill(json=availability.model_dump(mode="json"))
        elif path.endswith("/catalog"):
            route.fulfill(json=NodeAppInstallCatalog(node="erin", recipes=(recipe,)).to_mapping())
        elif path.endswith("/apps/gmod"):
            route.fulfill(json=recipe.to_mapping())
        elif path.endswith("/jobs/job-1"):
            route.fulfill(json=InstallJob(
                status=STATUS, running=True,
            ).model_dump(mode="json"))
        else:
            raise AssertionError(f"Unexpected installer request: {route.request.method} {path}")

    with browser.new_page(viewport={"width": width, "height": 900}) as page:
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.clock.install()
        mock_preview_api(page, "**/api/app-installer/**", route_api)
        installer_url = os.environ["YUKIBOT_FRONTEND_URL"].rstrip("/") + "/?page=installer"
        page.goto(installer_url)
        page.get_by_role("button", name="Erin", exact=True).click()
        title = "Another install is active"
        expect(page.get_by_role("status", name=title, exact=True)).to_be_visible()
        expect(page.get_by_role("list", name="Installation steps", exact=True)).to_have_count(0)
        expect(page.locator(".wizard")).to_have_count(0)
        link = page.get_by_role("link", name="View active install", exact=True)
        expect(link).to_have_attribute("href", installer_url + "&node=erin&job=job-1")
        page.get_by_role("button", name="Choose another node").click()
        expect(page.get_by_role("heading", name="Choose a node")).to_be_visible()
        directory = Path(os.environ.get("YUKIBOT_SCREENSHOT_DIR", str(tmp_path)))
        directory.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(directory / f"installer-busy-{width}.png"))
        availability = available
        page.get_by_role("button", name="Erin", exact=True).click()
        page.get_by_role("button", name="Garry's Mod", exact=True).click()
        page.get_by_role("button", name="Next", exact=True).click()
        page.get_by_label("Server name", exact=True).fill("Keep this setup")
        availability = busy
        page.clock.run_for(5000)
        expect(page.locator(".wizard")).to_have_count(0)
        expect(page.get_by_role("list", name="Installation steps", exact=True)).to_have_count(0)
        availability_failed = True
        page.clock.run_for(5000)
        toast = page.get_by_role("region", name="Notifications", exact=True).get_by_role("article")
        expect(toast).to_contain_text("Availability temporarily unavailable.")
        expect(page.locator(".wizard")).to_have_count(0)
        availability_failed = False
        availability = available
        page.clock.run_for(10000)
        expect(page.get_by_label("Server name", exact=True)).to_have_value("Keep this setup")
        expect(toast).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        availability = busy
        page.goto(installer_url + "&node=erin&job=job-1")
        expect(page.get_by_role("region", name="Install status", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Cancel install", exact=True)).to_be_visible()
        expect(page.locator(".wizard")).to_have_count(0)
        page.get_by_role("button", name="Choose another node").click()
        expect(page.get_by_role("heading", name="Choose a node")).to_be_visible()
        assert "job=" not in page.url and "node=" not in page.url
        assert not errors
