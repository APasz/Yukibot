"""Opt-in Chromium checks against a built frontend with simulated install APIs."""

import os
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from checks.app_installer_frontend_check import RECIPE, STATUS
from apps._install_types import AppInstallProfile
from node_api.app_install_models import (
    NodeAppInstallBranch,
    NodeAppInstallCatalog,
    NodeAppInstallProfile,
    NodeAppInstallState,
)
from web_api.app_installer_routes import (
    InstallerConfiguration,
    InstallerNode,
    InstallAvailability,
    InstallJob,
)
from web_api.browser import BrowserDeployment, BrowserIdentity


def _configuration(*nodes: str) -> InstallerConfiguration:
    return InstallerConfiguration(
        identity=BrowserIdentity(user_id="42", display_name="Finch", is_admin=True),
        deployment=BrowserDeployment(revision="abcdef1"),
        nodes=tuple(
            InstallerNode(node_name=name, label=name.title()) for name in nodes
        ),
        availability=InstallAvailability(blocked=False, recovering=False),
    )


@pytest.mark.skipif(
    not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check"
)
@pytest.mark.parametrize("width", [320, 768, 1920])
def test_installer_workflow_reload_and_cancellation(width: int, tmp_path: Path) -> None:
    from playwright.sync_api import Route, expect, sync_playwright

    config = _configuration("erin")
    status = replace(STATUS, log_lines=("Downloading game files",))
    submissions: list[dict[str, object]] = []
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
                    "recovering": False,
                }
            )
        elif path.endswith("/catalog"):
            route.fulfill(
                json=NodeAppInstallCatalog(node="erin", recipes=(RECIPE,)).to_mapping()
            )
        elif path.endswith("/apps/gmod"):
            route.fulfill(json=RECIPE.to_mapping())
        elif path.endswith("/preflight"):
            payload = route.request.post_data_json
            assert payload["inputs"] == {
                "steam_game_server_login_token": "preflight-secret"
            }
            preflight_requests.append(route)
        elif path.endswith("/jobs"):
            submissions.append(route.request.post_data_json)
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
            operation_url="/operation/job-1",
            app_url=None,
        ).model_dump(mode="json")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page(viewport={"width": width, "height": 1000})
            errors: list[str] = []
            requests: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda request: requests.append(request.url))
            page.route("**/api/app-installer/**", route_api)
            page.goto(
                os.environ["YUKIBOT_FRONTEND_URL"].rstrip("/") + "/?page=installer"
            )
            page.get_by_role("button", name="Erin", exact=True).click()
            expect(page.get_by_role("contentinfo", name="Deployment")).to_have_count(0)
            page.get_by_role("button", name="Garry's Mod", exact=True).click()
            expect(page.get_by_label("Release / Steam branch")).to_have_value("public")
            page.get_by_role("button", name="Next", exact=True).click()
            page.get_by_role("button", name="Next", exact=True).click()
            expect(page.get_by_role("alert")).to_contain_text("GSLT is required")
            page.get_by_label("GSLT", exact=True).fill("write-only-secret")
            page.get_by_role("button", name="Next", exact=True).click()
            expect(page.get_by_label("Server name")).to_have_value("Garry's Mod Server")
            page.get_by_role("button", name="Show advanced settings").click()
            expect(page.get_by_label("Instance ID")).to_have_value("alpha")
            page.get_by_label("Instance ID").fill("beta")
            page.get_by_label("Install folder").fill("gmod-beta")
            page.get_by_role("button", name="Review install").click()
            header_status = page.locator(".wizard-header").get_by_role("status")
            expect(header_status).to_have_text("Checking setup")
            assert len(preflight_requests) == 1
            preflight_requests[0].fulfill(
                json={
                    "node": "erin",
                    "scope": "gmod",
                    "message": "Server setup is ready to install.",
                }
            )
            expect(header_status).to_have_text("Ready to install")
            expect(
                page.get_by_text("Server setup is ready to install.", exact=True)
            ).to_have_count(0)
            expect(
                page.get_by_role("heading", name="Review install", exact=True)
            ).to_be_visible()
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
            page.get_by_role("button", name="Install", exact=True).click()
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
            assert (
                page.evaluate(
                    "JSON.stringify(localStorage) + JSON.stringify(sessionStorage)"
                ).find("write-only-secret")
                == -1
            )
            page.reload()
            expect(page.get_by_role("button", name="Cancel install")).to_be_visible()
            assert status_reads > 0
            status_failure = True
            expect(page.get_by_role("alert")).to_contain_text(
                "Node temporarily unavailable", timeout=10000
            )
            status_failure = False
            page.get_by_role("button", name="Retry status").click()
            expect(page.get_by_role("alert")).to_have_count(0)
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
        finally:
            browser.close()


@pytest.mark.skipif(
    not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check"
)
def test_switching_nodes_ignores_a_late_catalog() -> None:
    from playwright.sync_api import Route, expect, sync_playwright

    deferred: list[Route] = []

    def route_api(route: Route) -> None:
        path = urlsplit(route.request.url).path
        if path.endswith("/config"):
            route.fulfill(json=_configuration("slow", "fast").model_dump(mode="json"))
        elif path.endswith("/availability"):
            route.fulfill(json={"blocked": False, "recovering": False})
        elif "/slow/" in path:
            deferred.append(route)
        elif "/fast/" in path:
            route.fulfill(json={"node": "fast", "recipes": []})
        else:
            raise AssertionError(path)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page()
            page.route("**/api/app-installer/**", route_api)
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
            assert len(deferred) == 1
            deferred[0].fulfill(json={"node": "slow", "recipes": [RECIPE.to_mapping()]})
            expect(
                page.get_by_text("This node has no installable apps.", exact=True)
            ).to_be_visible()
            expect(
                page.get_by_role("button", name="Garry's Mod", exact=True)
            ).to_have_count(0)
        finally:
            browser.close()


@pytest.mark.skipif(
    not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check"
)
@pytest.mark.parametrize("width", [320, 1280])
@pytest.mark.parametrize("scope", ["sevendays", "ets", "ats"])
def test_branch_order_indicators_and_compact_status(scope: str, width: int) -> None:
    from playwright.sync_api import Route, expect, sync_playwright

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
            route.fulfill(json={"blocked": False, "recovering": False})
        elif path.endswith("/catalog"):
            route.fulfill(
                json=NodeAppInstallCatalog(node="erin", recipes=(recipe,)).to_mapping()
            )
        elif path.endswith(f"/apps/{scope}"):
            deferred.append(route)
        else:
            raise AssertionError(path)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page(viewport={"width": width, "height": 1000})
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/api/app-installer/**", route_api)
            page.goto(
                os.environ["YUKIBOT_FRONTEND_URL"].rstrip("/") + "/?page=installer"
            )
            page.get_by_role("button", name="Erin", exact=True).click()
            page.get_by_role("button", name=recipe.label, exact=True).click()
            header_status = page.locator(".wizard-header").get_by_role("status")
            expect(header_status).to_have_text("Loading branches")
            expect(page.get_by_role("button", name="Next", exact=True)).to_be_disabled()
            expect(
                page.get_by_text("Loading current release options…", exact=True)
            ).to_have_count(0)
            assert len(deferred) == 1
            deferred[0].fulfill(json=recipe.to_mapping())
            expect(header_status).to_have_text("Branches loaded")
            selector = page.get_by_role(
                "combobox", name="Release / Steam branch", exact=True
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
                page.get_by_role(
                    "combobox", name="Installation", exact=True
                ).select_option("undead_legacy")
                expect(
                    page.get_by_role(
                        "img", name="Pinned to a specific version branch.", exact=True
                    )
                ).to_be_visible()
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
            assert not errors
        finally:
            browser.close()


@pytest.mark.skipif(
    not os.environ.get("YUKIBOT_FRONTEND_URL"), reason="Opt-in local Chromium check"
)
@pytest.mark.parametrize("outcome", [200, 401, 403, 404, 502])
def test_monitor_polling_stops_or_backs_off_as_appropriate(outcome: int) -> None:
    from playwright.sync_api import Route, expect, sync_playwright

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
            route.fulfill(json={"blocked": False, "recovering": False})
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
                    status=status, running=status.running, operation_url="/job-1"
                ).model_dump(mode="json")
            )
        else:
            raise AssertionError(path)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page()
            page.clock.install()
            page.route("**/api/app-installer/**", route_api)
            page.goto(
                os.environ["YUKIBOT_FRONTEND_URL"].rstrip("/")
                + "/?page=installer&node=erin&job=job-1"
            )
            expect(page.get_by_text("Status read 1", exact=True)).to_be_visible()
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
                expect(page.get_by_role("alert")).to_contain_text(
                    f"Monitor error {outcome}"
                )
                if outcome == 502:
                    page.clock.run_for(2999)
                    assert reads == 2
                    page.clock.run_for(1)
                    expect(page.get_by_role("alert")).to_contain_text("(read 3)")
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
                elif outcome == 401:
                    expect(
                        page.get_by_role("link", name="Sign in again")
                    ).to_be_visible()
            if finished:
                expect(
                    page.get_by_label("Installer output", exact=True)
                ).to_be_visible()
            stopped_reads = reads
            page.clock.run_for(30000)
            assert reads == stopped_reads
            assert availability_reads == 0
        finally:
            browser.close()
