"""Opt-in Chromium checks for notification rendering, actions, modals, and tab history."""

import os
import re
from base64 import b64encode
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Literal, cast

import pytest
from playwright.sync_api import Route, expect, sync_playwright

from checks.preview_browser_check import browser_server as browser_server
from checks.preview_check import previews as previews
from web_dash.service import ModWebService

pytestmark = pytest.mark.skipif(
    not os.environ.get("YUKIBOT_PREVIEW_BROWSER"), reason="Opt-in Chromium notification check"
)


@pytest.mark.parametrize("width", [320, 1440])
@pytest.mark.parametrize("reduced_motion", ["no-preference", "reduce"])
def test_toast_motion_preserves_geometry_and_respects_reduced_motion(
    browser_server: tuple[str, ModWebService], width: int,
    reduced_motion: Literal["no-preference", "reduce"],
) -> None:
    base_url, _ = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"), timeout=15000,
        )
        try:
            page = browser.new_page(viewport={"width": width, "height": 1000})
            page.emulate_media(reduced_motion=reduced_motion)
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base_url + "/mod-web/dev/notifications")
            page.get_by_role("checkbox", name="Keep until dismissed", exact=True).check()
            problems = cast(list[str], page.get_by_role("button", name="Show message", exact=True).evaluate("""async element => {
                element.click();
                await new Promise(requestAnimationFrame);
                await new Promise(requestAnimationFrame);
                const card = document.querySelector('.notification-stack article');
                const animations = card.getAnimations();
                const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
                const problems = [];
                if (reduced ? animations.length !== 0 : animations.length === 0)
                    problems.push('Entrance does not match the motion preference.');
                for (const animation of animations) {
                    animation.pause();
                    animation.currentTime = Number(animation.effect.getTiming().duration) / 2;
                }
                await new Promise(requestAnimationFrame);
                const bounds = card.getBoundingClientRect();
                for (let parent = card.parentElement; parent; parent = parent.parentElement) {
                    const style = getComputedStyle(parent);
                    const clip = parent.getBoundingClientRect();
                    if (style.overflowY !== 'visible' && (bounds.top < clip.top - 0.5 || bounds.bottom > clip.bottom + 0.5))
                        problems.push('The entrance is vertically clipped.');
                    if (style.overflowX !== 'visible' && (bounds.left < clip.left - 0.5 || bounds.right > clip.right + 0.5))
                        problems.push('The entrance is horizontally clipped.');
                }
                for (const animation of animations) animation.finish();
                return problems;
            }"""))
            assert problems == []

            page.get_by_role("checkbox", name="Indeterminate progress", exact=True).check()
            page.get_by_role("button", name="Start operation", exact=True).click()
            stack = page.get_by_role("region", name="Notifications", exact=True)
            operation = stack.get_by_role("article", name="Sample operation", exact=True)
            progress = operation.get_by_role("progressbar", name="Operation progress", exact=True)
            expect(progress).to_be_visible()
            assert not progress.evaluate("element => element.hasAttribute('aria-valuenow')")
            assert progress.evaluate("element => element.getAnimations({subtree: true}).length") == (0 if reduced_motion == "reduce" else 1)
            page.emulate_media(reduced_motion="reduce")
            page.wait_for_function("document.querySelector('.indeterminate-progress').getAnimations({subtree: true}).length === 0", timeout=5000)
            page.emulate_media(reduced_motion=reduced_motion)

            problems = cast(list[str], page.get_by_role("button", name="Succeed operation", exact=True).evaluate("""async element => {
                element.click();
                await new Promise(requestAnimationFrame);
                await new Promise(requestAnimationFrame);
                const stack = document.querySelector('.notification-stack');
                const animations = stack.getAnimations({subtree: true}).filter(animation => !(animation instanceof CSSAnimation));
                for (const animation of animations) {
                    animation.pause();
                    animation.currentTime = Number(animation.effect.getTiming().duration) / 2;
                }
                await new Promise(requestAnimationFrame);
                const problems = [];
                for (const card of stack.querySelectorAll('article')) {
                    const transform = getComputedStyle(card.parentElement).transform;
                    const matrix = new DOMMatrixReadOnly(transform === 'none' ? undefined : transform);
                    if (Math.abs(matrix.a - 1) > 0.001 || Math.abs(matrix.d - 1) > 0.001)
                        problems.push('Card resizing stretches its contents.');
                }
                for (const animation of animations) animation.finish();
                return problems;
            }"""))
            assert problems == []
            expect(operation).to_have_attribute("data-variant", "status")
            expect(operation.locator(".notification-chrome")).to_have_count(0)

            page.get_by_role("button", name="Start operation", exact=True).click()
            page.reload()
            page.get_by_role("button", name="Open history", exact=True).click()
            history = page.get_by_role("dialog", name="Notification history", exact=True)
            restored = history.get_by_role("article", name="Sample operation", exact=True).filter(has_text="In progress at last update")
            expect(restored.get_by_role("progressbar")).to_be_visible()
            assert restored.evaluate("element => element.getAnimations({subtree: true}).length") == 0
            assert errors == []
        finally:
            browser.close()


@pytest.mark.parametrize("width", [320, 1440])
def test_toast_variants_use_full_width_and_semantic_colours_by_default(
    browser_server: tuple[str, ModWebService], width: int, tmp_path: Path,
) -> None:
    base_url, _ = browser_server
    directory = Path(os.environ.get("YUKIBOT_SCREENSHOT_DIR", str(tmp_path)))
    directory.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"), timeout=15000,
        )
        try:
            page = browser.new_page(
                viewport={"width": width, "height": 1000},
                is_mobile=width == 320, has_touch=width == 320, reduced_motion="reduce",
            )
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base_url + "/mod-web/dev/notifications")
            page.evaluate("""() => {
                document.documentElement.style.setProperty('--mod-accent', '#22c55e');
                document.documentElement.style.setProperty('--mod-negative', '#f97316');
            }""")
            show = page.get_by_role("button", name="Show message", exact=True)
            stack = page.get_by_role("region", name="Notifications", exact=True)
            page.get_by_role("textbox", name="Title", exact=True).fill("Settings saved")
            page.get_by_role("textbox", name="Message", exact=True).fill("Applies on restart")
            show.click()
            status = stack.get_by_role("article", name="Settings saved", exact=True)
            expect(status).to_have_attribute("data-variant", "status")
            expect(status).to_have_attribute("data-color", "semantic")
            expect(status.locator(".timeout")).to_have_css("background-color", "rgb(96, 165, 250)")
            expect(status.get_by_role("button")).to_have_count(0)
            expect(status.locator(".notification-chrome")).to_have_count(0)
            expect(status.locator(".notification-rail")).to_have_css("height", "2px")

            page.get_by_role("checkbox", name="Include actions", exact=True).check()
            page.get_by_role("textbox", name="Title", exact=True).fill("Preview ready")
            page.get_by_role("textbox", name="Message", exact=True).fill("Review changes before applying.")
            show.click()
            timed = stack.get_by_role("article", name="Preview ready", exact=True)
            expect(timed).to_have_attribute("data-variant", "console")
            expect(timed.get_by_role("button", name="Run action", exact=True)).to_be_visible()
            expect(timed.get_by_role("button", name="Dismiss notification", exact=True)).to_have_count(0)
            expect(timed.locator(".notification-rail")).to_have_css("height", "5px")
            action_bounds = timed.get_by_role("button", name="Run action", exact=True).bounding_box()
            class_bounds = timed.locator(".notification-class").bounding_box()
            timed_bounds = timed.bounding_box()
            assert action_bounds is not None and class_bounds is not None and timed_bounds is not None
            if action_bounds["y"] >= class_bounds["y"] + class_bounds["height"]:
                assert abs(action_bounds["x"] - timed_bounds["x"] - 1) <= 1

            page.get_by_role("checkbox", name="Include actions", exact=True).uncheck()
            page.get_by_role("combobox", name="Tone", exact=True).select_option("negative")
            page.get_by_role("textbox", name="Title", exact=True).fill("About information unavailable")
            page.get_by_role("textbox", name="Message", exact=True).fill("Couldn't load build details.")
            show.click()
            persistent = stack.get_by_role("article", name="About information unavailable", exact=True)
            expect(persistent).to_have_attribute("data-variant", "console")
            expect(persistent.get_by_role("img", name="Error", exact=True)).to_be_visible()
            expect(persistent.get_by_role("button", name="Dismiss notification", exact=True)).to_be_visible()
            expect(persistent.locator(".timeout")).to_have_count(0)
            expect(persistent.locator(".persistent-rail")).to_have_css("background-color", "rgb(249, 115, 22)")
            title_offsets: set[float] = set()
            for card in (status, timed, persistent):
                expect(card).to_be_visible()
                bounds = card.bounding_box()
                title = card.locator(".notification-heading strong").bounding_box()
                assert bounds is not None and title is not None
                assert bounds["width"] == min(width, 420)
                assert 0 <= bounds["x"] and bounds["x"] + bounds["width"] <= width
                title_offsets.add(title["x"] - bounds["x"])
                expect(card.locator(".classification")).to_have_count(0)
                assert card.evaluate("element => element.scrollWidth <= element.clientWidth")
            assert len(title_offsets) == 1
            stack.screenshot(path=str(directory / f"toast-family-{width}.png"))
            page.get_by_role("button", name="Dismiss all", exact=True).click()
            expect(stack.get_by_role("article")).to_have_count(0)
            page.get_by_role("combobox", name="Colour", exact=True).select_option("accent")
            show.click()
            expect(persistent).to_have_attribute("data-color", "accent")
            expect(persistent.locator(".persistent-rail")).to_have_css("background-color", "rgb(34, 197, 94)")
            page.get_by_role("button", name="Dismiss all", exact=True).click()
            page.get_by_role("combobox", name="Tone", exact=True).select_option("info")
            page.get_by_role("textbox", name="Message", exact=True).fill("a" * 100)
            page.get_by_role("textbox", name="Details", exact=True).fill("Diagnostic output")
            show.click()
            expect(stack.get_by_role("article")).to_have_attribute("data-variant", "console")
            expect(stack.get_by_text("Details", exact=True)).to_be_visible()
            assert stack.get_by_role("article").evaluate("card => card.scrollWidth <= card.clientWidth")
            page.get_by_role("combobox", name="Toast style", exact=True).select_option("status")
            show.click()
            expect(page.get_by_role("alert")).to_contain_text("expandable details")
            expect(stack.get_by_role("article")).to_have_count(1)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert errors == []
        finally:
            browser.close()


def test_semantic_palette_and_operation_colours(browser_server: tuple[str, ModWebService]) -> None:
    base_url, _ = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"), timeout=15000,
        )
        try:
            page = browser.new_page(reduced_motion="reduce")
            page.goto(base_url + "/mod-web/dev/notifications")
            page.get_by_role("checkbox", name="Keep until dismissed", exact=True).check()
            stack = page.get_by_role("region", name="Notifications", exact=True)
            for tone, colour in (
                ("positive", "rgb(79, 191, 139)"),
                ("warning", "rgb(245, 158, 11)"),
                ("negative", "rgb(248, 113, 113)"),
                ("info", "rgb(96, 165, 250)"),
            ):
                page.get_by_role("combobox", name="Tone", exact=True).select_option(tone)
                page.get_by_role("button", name="Show message", exact=True).click()
                card = stack.get_by_role("article")
                expect(card).to_have_attribute("data-color", "semantic")
                expect(card.locator(".persistent-rail")).to_have_css("background-color", colour)
                page.get_by_role("button", name="Dismiss all", exact=True).click()

            page.evaluate("document.documentElement.style.setProperty('--mod-accent', '#22c55e')")
            for button, tone, colour in (
                ("Succeed operation", "positive", "rgb(79, 191, 139)"),
                ("Fail operation", "negative", "rgb(248, 113, 113)"),
            ):
                page.get_by_role("button", name="Start operation", exact=True).click()
                card = stack.get_by_role("article", name="Sample operation", exact=True)
                expect(card).to_have_attribute("data-tone", "ongoing")
                expect(card.locator(".notification-rail progress")).to_have_css("accent-color", "rgb(34, 197, 94)")
                page.get_by_role("button", name=button, exact=True).click()
                expect(card).to_have_attribute("data-tone", tone)
                expect(card.locator(".notification-rail > span")).to_have_css("background-color", colour)
                page.get_by_role("button", name="Dismiss all", exact=True).click()
        finally:
            browser.close()


def test_toast_scroll_boundary_handles_short_viewports(
    browser_server: tuple[str, ModWebService],
) -> None:
    base_url, _ = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"), timeout=15000,
            ignore_default_args=["--hide-scrollbars"],
        )
        try:
            page = browser.new_page(viewport={"width": 320, "height": 360}, reduced_motion="reduce")
            page.goto(base_url + "/mod-web/dev/notifications")
            page.get_by_role("checkbox", name="Keep until dismissed", exact=True).check()
            page.get_by_role("textbox", name="Message", exact=True).fill("A long notification that needs to remain readable. " * 15)
            page.get_by_role("button", name="Show message", exact=True).evaluate("element => {element.click(); element.click(); element.click();}")
            picker = page.get_by_role("combobox", name="Placement", exact=True)
            positions = cast(list[str], picker.locator("option").evaluate_all("options => options.map(option => option.value)"))
            stack = page.get_by_role("region", name="Notifications", exact=True)
            for position in positions:
                picker.select_option(position, force=True)
                assert stack.evaluate("""element => {
                    const bounds = element.getBoundingClientRect();
                    return bounds.left === 0 && bounds.right === document.body.clientWidth &&
                        bounds.top >= 0 && bounds.bottom <= innerHeight;
                }""")
                scroll = stack.locator(".notification-scroll")
                assert scroll.evaluate("element => element.scrollHeight > element.clientHeight")
                scroll.evaluate("element => element.scrollTop = 0")
                expect(stack.get_by_role("article").first).to_be_in_viewport()
                scroll.evaluate("element => element.scrollTop = element.scrollHeight")
                expect(stack.get_by_role("article").last).to_be_in_viewport()
                assert stack.get_by_role("article").last.evaluate("element => element.getBoundingClientRect().bottom <= innerHeight")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            picker.select_option("bottom-center", force=True)
            scrollbar = cast(int, page.evaluate("innerWidth - document.body.clientWidth"))
            threshold = 420 + 2 * max(4, scrollbar)
            page.set_viewport_size({"width": threshold - 1, "height": 360})
            assert stack.evaluate("el => el.clientWidth === document.body.clientWidth")
            page.set_viewport_size({"width": threshold, "height": 360})
            expect(stack).to_have_css("width", "420px")
            page.set_viewport_size({"width": 800, "height": 360})
            shell = page.locator(".app-shell")
            for overflow in ("auto", "hidden"):
                page.evaluate("value => { document.documentElement.style.overflowY = value; }", overflow)
                for element in (shell, stack):
                    bounds = element.bounding_box()
                    assert bounds is not None
                    assert bounds["x"] + bounds["width"] / 2 == 400
        finally:
            browser.close()


@pytest.mark.parametrize("width", [320, 1440])
def test_notification_placement_actions_and_history(
    browser_server: tuple[str, ModWebService], width: int, tmp_path: Path,
) -> None:
    base_url, _ = browser_server
    directory = Path(os.environ.get("YUKIBOT_SCREENSHOT_DIR", str(tmp_path)))
    directory.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"), timeout=15000,
        )
        try:
            page = browser.new_page(viewport={"width": width, "height": 1000})
            errors: list[str] = []
            requests: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda request: requests.append(request.url))
            page.goto(base_url + "/mod-web/dev/notifications")
            expect(page.get_by_role("heading", name="Notification Previews", exact=True)).to_be_visible()
            page.get_by_role("checkbox", name="Include actions", exact=True).check()
            page.get_by_role("checkbox", name="Enable sample action", exact=True).uncheck()
            page.get_by_role("checkbox", name="Keep until dismissed", exact=True).check()
            page.get_by_role("button", name="Show message", exact=True).click()
            stack = page.get_by_role("region", name="Notifications", exact=True)
            card = stack.get_by_role("article")
            expect(card).to_be_visible()
            expect(page.get_by_role("alert")).to_have_count(0)
            expect(card).to_have_accessible_name("Notification")
            expect(card.get_by_role("img", name="Notice", exact=True)).to_be_visible()
            expect(page.locator('[aria-live="polite"]').filter(has_text="Changes saved")).to_have_count(1)
            expect(page.get_by_role("button", name="Show message", exact=True)).to_be_focused()
            picker = page.get_by_role("combobox", name="Placement", exact=True)
            expect(picker).to_have_value("bottom-center")
            for option in picker.locator("option").all():
                position = option.get_attribute("value")
                assert position is not None
                picker.select_option(position, force=True)
                vertical, horizontal = position.split("-")
                bounds = stack.bounding_box()
                assert bounds is not None
                gap = bounds["y"] if vertical == "top" else 1000 - bounds["y"] - bounds["height"]
                assert gap == pytest.approx(4, abs=1)
                if horizontal == "center":
                    assert bounds["x"] + bounds["width"] / 2 == width / 2
                else:
                    side = bounds["x"] if horizontal == "left" else width - bounds["x"] - bounds["width"]
                    assert side == (0 if width == 320 else 4)
            picker.select_option("bottom-center", force=True)
            action = card.get_by_role("button", name="Run action", exact=True)
            expect(action).to_be_disabled()
            expect(action).to_have_attribute("data-tooltip", "This action is no longer available.")
            page.get_by_role("checkbox", name="Enable sample action", exact=True).check()
            expect(action).to_be_enabled()
            expect(action).not_to_have_attribute("data-tooltip", "This action is no longer available.")
            action.click()
            expect(card.get_by_text("Action complete", exact=True)).to_be_visible()
            expect(page.get_by_text("Sample actions completed: 1", exact=True)).to_be_visible()
            page.screenshot(path=str(directory / f"notifications-{width}.png"))

            page.reload()
            expect(page.get_by_role("region", name="Notifications", exact=True).get_by_role("article")).to_have_count(0)
            page.get_by_role("button", name="Notification history", exact=True).click()
            history = page.get_by_role("dialog", name="Notification history", exact=True)
            expect(history.get_by_text("Action complete", exact=True)).to_be_visible()
            expect(history.get_by_text("restored", exact=True)).to_have_count(0)
            history.get_by_label("History options", exact=True).click()
            history.get_by_role("button", name="Clear past notifications", exact=True).click()
            expect(history.get_by_text("No notifications yet", exact=True)).to_be_visible()
            history.get_by_role("button", name="Close dialog", exact=True).click()
            page.get_by_role("button", name="Queue six", exact=True).click()
            expect(stack.get_by_role("article")).to_have_count(3)
            expect(stack.get_by_role("button", name="Notification history", exact=False)).to_have_count(0)
            page.get_by_role("button", name="Notification history", exact=True).click()
            expect(history.locator(".history-list").get_by_role("article")).to_have_count(6)
            history.get_by_role("button", name="Close dialog", exact=True).click()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert [url for url in requests if "/api/" in url] == []
            assert errors == []
        finally:
            browser.close()


def test_operation_updates_and_notifications_inside_native_modals(
    browser_server: tuple[str, ModWebService],
) -> None:
    base_url, _ = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"), timeout=15000,
        )
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 1000}, reduced_motion="reduce")
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base_url + "/mod-web/dev/notifications")
            page.evaluate("""() => {
                window.notificationModalScans = 0;
                const query = document.querySelectorAll.bind(document);
                document.querySelectorAll = selector => {
                    if (selector === 'dialog:modal') window.notificationModalScans++;
                    return query(selector);
                };
            }""")
            page.get_by_role("button", name="Start operation", exact=True).click()
            stack = page.get_by_role("region", name="Notifications", exact=True)
            expect(stack.get_by_role("article")).to_have_count(1)
            initial_scans = cast(int, page.evaluate("window.notificationModalScans"))
            page.get_by_role("button", name="Advance progress", exact=True).click()
            expect(stack.get_by_role("progressbar", name="Operation progress", exact=True)).to_have_attribute("value", "0.25")
            page.get_by_role("button", name="Fail operation", exact=True).click()
            expect(stack.get_by_role("article")).to_have_count(1)
            expect(stack.get_by_text("Failed", exact=True)).to_be_visible()
            expect(page.locator('[aria-live="assertive"]')).to_contain_text("Sample operation: Failed")
            assert page.evaluate("window.notificationModalScans") == initial_scans
            stack.get_by_role("button", name="Dismiss notification", exact=True).click()

            page.get_by_role("button", name="Open sample dialog", exact=True).click()
            dialog = page.get_by_role("dialog", name="Sample dialog", exact=True)
            expect(dialog).to_be_visible()
            page.mouse.click(2, 400)
            expect(dialog).to_have_count(0)
            page.get_by_role("button", name="Open sample dialog", exact=True).click()
            expect(dialog).to_be_visible()
            dialog.get_by_role("button", name="Notify from dialog", exact=True).click()
            expect(stack.get_by_text("Dialog notification", exact=True)).to_be_visible()
            assert stack.evaluate("element => Boolean(element.closest('dialog:modal'))")
            stack.get_by_role("button", name="Run action", exact=True).click()
            expect(stack.get_by_text("Action complete", exact=True)).to_be_visible()
            dialog.get_by_role("button", name="Close dialog", exact=True).click()
            expect(dialog).to_have_count(0)
            page.get_by_role("button", name="Notification history", exact=True).click()
            history = page.get_by_role("dialog", name="Notification history", exact=True)
            expect(history).to_be_visible()
            expect(page.locator(".notification-stack")).to_be_hidden()
            expect(page.locator(".notification-stack article")).to_have_count(0)
            history.get_by_label("History options", exact=True).click()
            page.get_by_role("button", name="Open sample dialog", exact=True).evaluate("element => element.click()")
            expect(dialog).to_be_visible()
            page.keyboard.press("Escape")
            expect(dialog).to_have_count(0)
            expect(history).to_be_visible()
            expect(history.locator(".history-options")).to_have_attribute("open", "")
            page.keyboard.press("Escape")
            expect(history).to_be_visible()
            history.get_by_role("button", name="Close dialog", exact=True).click()
            expect(history).to_have_count(0)
            stack.get_by_role("button", name="Dismiss notification", exact=True).click()
            expect(stack.get_by_role("article")).to_have_count(0)
            page.get_by_role("button", name="Simulate backend event", exact=True).click()
            expect(stack.get_by_text("Event received", exact=True)).to_be_visible()
            page.wait_for_function("sessionStorage.getItem('yukibot-notification-preview:v1')?.includes('preview-backend')")
            page.evaluate("sessionStorage.setItem('yukibot-notification-preview:v1', '{')")
            page.reload()
            page.get_by_role("button", name="Notification history", exact=True).click()
            history = page.get_by_role("dialog", name="Notification history", exact=True)
            expect(history.get_by_role("alert")).to_contain_text("History could not be saved or restored")
            history.get_by_label("History options", exact=True).click()
            history.get_by_role("button", name="Clear past notifications", exact=True).click()
            expect(history.get_by_role("alert")).to_have_count(0)
            assert errors == []
        finally:
            browser.close()


def test_notification_timers_pause_for_pointer_and_keyboard_without_runtime_compilation(
    browser_server: tuple[str, ModWebService],
) -> None:
    base_url, _ = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"), timeout=15000,
        )
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def restrict_compilation(route: Route) -> None:
                response = route.fetch()
                startup_hashes = " ".join(
                    f"'sha256-{b64encode(sha256(script[1].encode()).digest()).decode()}'"
                    for script in re.finditer(r"<script>(.*?)</script>", response.text(), re.DOTALL)
                )
                assert startup_hashes, "The frontend startup guard is missing."
                route.fulfill(response=response, headers={
                    **response.headers,
                    "Content-Security-Policy": f"script-src 'self' {startup_hashes}; style-src 'self' 'unsafe-inline'",
                })

            page.route("**/mod-web/dev/notifications", restrict_compilation)
            page.clock.install(time=datetime(2026, 12, 17, tzinfo=timezone.utc))
            page.clock.pause_at(datetime(2026, 12, 17, 0, 0, 1, tzinfo=timezone.utc))
            page.goto(base_url + "/mod-web/dev/notifications")
            page.get_by_role("checkbox", name="Include actions", exact=True).check()
            trigger = page.get_by_role("button", name="Show message", exact=True)
            trigger.click()
            card = page.get_by_role("region", name="Notifications", exact=True).get_by_role("article")
            expect(card).to_be_visible()
            page.clock.run_for(2000)
            card.hover()
            page.clock.run_for(10000)
            expect(card).to_be_visible()
            card.get_by_role("link", name="Preview hub", exact=True).focus()
            page.mouse.move(5, 5)
            page.clock.run_for(10000)
            expect(card).to_be_visible()
            trigger.focus()
            page.clock.run_for(2999)
            expect(card).to_be_visible()
            page.clock.run_for(1)
            expect(card).to_have_count(0)
            assert errors == []
        finally:
            browser.close()


def test_removed_focused_controls_do_not_leave_the_toast_paused(
    browser_server: tuple[str, ModWebService],
) -> None:
    base_url, _ = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page()
            page.clock.install()
            page.goto(base_url + "/mod-web/dev/notifications")
            page.get_by_role("button", name="Start operation", exact=True).click()
            card = page.get_by_role("region", name="Notifications", exact=True).get_by_role("article")
            card.get_by_role("button", name="Cancel", exact=True).click()
            expect(card).to_contain_text("Cancelled")
            page.mouse.move(5, 5)
            page.clock.run_for(5000)
            expect(card).to_have_count(0)
            tone = page.get_by_role("combobox", name="Tone", exact=True)
            tone.select_option("negative")
            grouped = page.get_by_role("button", name="Grouped message", exact=True)
            grouped.click()
            dismiss = card.get_by_role("button", name="Dismiss notification", exact=True)
            dismiss.focus()
            tone.evaluate("""element => {
                element.value = 'positive';
                element.dispatchEvent(new Event('change', {bubbles: true}));
            }""")
            grouped.evaluate("element => element.click()")
            expect(card).to_have_attribute("data-tone", "positive")
            expect(dismiss).to_have_count(0)
            page.clock.run_for(4000)
            expect(card).to_have_count(0)
        finally:
            browser.close()


def test_grouped_messages_restart_the_visual_countdown(
    browser_server: tuple[str, ModWebService],
) -> None:
    base_url, _ = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        )
        try:
            page = browser.new_page()
            page.clock.install(time=datetime(2026, 12, 17, tzinfo=timezone.utc))
            page.clock.pause_at(datetime(2026, 12, 17, 0, 0, 1, tzinfo=timezone.utc))
            page.goto(base_url + "/mod-web/dev/notifications")
            page.evaluate("""() => {
                const timestamp = Date.now();
                Date.now = () => timestamp;
            }""")
            grouped = page.get_by_role("button", name="Grouped message", exact=True)
            grouped.click()
            countdown = page.get_by_role("region", name="Notifications", exact=True).locator(".timeout")
            expect(countdown).to_be_visible()
            countdown.evaluate("element => window.originalCountdown = element.getAnimations()[0]")
            page.clock.run_for(1000)
            grouped.click()
            assert countdown.evaluate("element => element.getAnimations()[0] !== window.originalCountdown")
        finally:
            browser.close()


@pytest.mark.parametrize("width", [320, 1440])
def test_history_drawer_reading_actions_and_new_arrivals(
    browser_server: tuple[str, ModWebService], width: int, tmp_path: Path,
) -> None:
    base_url, _ = browser_server
    directory = Path(os.environ.get("YUKIBOT_SCREENSHOT_DIR", str(tmp_path)))
    directory.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"), timeout=15000,
        )
        try:
            page = browser.new_page(viewport={"width": width, "height": 800}, timezone_id="UTC")
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.clock.install(time=datetime(2026, 12, 16, 23, tzinfo=timezone.utc))
            page.goto(base_url + "/mod-web/dev/notifications")
            history = page.get_by_role("dialog", name="Notification history", exact=True)
            open_history = page.get_by_role("button", name="Notification history", exact=True)
            open_history.click()
            expect(history.get_by_text("No notifications yet", exact=True)).to_be_visible()
            expect(history.get_by_label("History options", exact=True)).to_have_count(0)
            bounds = history.bounding_box()
            assert bounds is not None
            assert bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= width
            assert bounds["height"] >= 780
            if width > 600:
                assert 0 <= width - bounds["x"] - bounds["width"] <= 16
                assert bounds["width"] == 480
            page.screenshot(path=str(directory / f"history-empty-{width}.png"))
            history.locator(".dialog-body").click(position={"x": 4, "y": 4})
            expect(history).to_be_visible()
            page.mouse.move(bounds["x"] + 4, 400)
            page.mouse.down()
            page.mouse.move(2, 400)
            page.mouse.up()
            expect(history).to_be_visible()
            page.mouse.click(2, 400)
            expect(history).to_have_count(0)
            expect(open_history).to_be_focused()

            page.get_by_role("button", name="Show message", exact=True).click()
            page.clock.fast_forward(13 * 60 * 60 * 1000)
            page.get_by_role("button", name="Start operation", exact=True).click()
            long_message = "A detailed notification message. " * 20
            page.get_by_label("Message", exact=True).fill(long_message)
            page.get_by_label("Details", exact=True).fill("Additional diagnostic information.")
            page.get_by_role("checkbox", name="Include actions", exact=True).check()
            page.get_by_role("checkbox", name="Enable sample action", exact=True).uncheck()
            page.get_by_role("checkbox", name="Keep until dismissed", exact=True).check()
            trigger = page.get_by_role("button", name="Show message", exact=True)
            trigger.evaluate("element => element.scrollIntoView({block: 'center'})")
            trigger.click()
            page.get_by_role("button", name="Queue six", exact=True).evaluate("element => element.click()")
            open_history.focus()
            page.keyboard.press("Enter")
            rows = history.locator(".history-list article")
            expect(rows).to_have_count(9)
            expect(history.get_by_role("heading", name="Today", exact=True)).to_be_visible()
            expect(history.get_by_role("heading", name="Yesterday", exact=True)).to_be_visible()
            expect(page.locator(".notification-stack")).to_be_hidden()
            expect(page.locator(".notification-stack article")).to_have_count(0)
            expect(history.get_by_role("button", name="Run action", exact=True)).to_have_count(0)
            expect(history.get_by_role("link", name="Preview hub", exact=True)).to_be_visible()
            message_row = rows.filter(has=page.get_by_role("link", name="Preview hub", exact=True))
            expect(message_row.locator(".message").first).to_have_text(long_message[:179].rstrip() + "…")
            expect(message_row.locator("summary time")).to_have_attribute("data-tooltip", re.compile("2026"))
            message_row.locator("summary").click()
            expect(message_row.get_by_text(long_message, exact=True)).to_be_visible()
            expect(message_row.get_by_text("Additional diagnostic information.", exact=True)).to_be_visible()
            message_row.locator("summary").click()
            original_order = cast(list[str], rows.evaluate_all("elements => elements.map(element => element.dataset.notificationId)"))
            body = history.locator(".dialog-body")
            body.evaluate("element => element.scrollTop = element.scrollHeight")
            scroll_top = cast(float, body.evaluate("element => element.scrollTop"))
            assert scroll_top > 0
            header_top = history.locator(".dialog-heading").bounding_box()
            assert header_top is not None

            # Invoke preview producers to simulate updates arriving behind the modal.
            page.get_by_role("button", name="Advance progress", exact=True).evaluate("element => element.click()")
            expect(history.get_by_role("progressbar")).to_have_attribute("value", "0.25")
            assert rows.evaluate_all("elements => elements.map(element => element.dataset.notificationId)") == original_order
            scroll_top = cast(float, body.evaluate("element => element.scrollTop"))
            page.get_by_role("button", name="Simulate backend event", exact=True).evaluate("element => element.click()")
            expect(history.get_by_role("button", name="1 new notification", exact=True)).to_be_visible()
            assert body.evaluate("element => element.scrollTop") == scroll_top
            assert rows.evaluate_all("elements => elements.map(element => element.dataset.notificationId)") == original_order
            assert history.locator(".dialog-heading").bounding_box() == header_top
            history.get_by_role("button", name="1 new notification", exact=True).click()
            expect(rows).to_have_count(10)
            assert body.evaluate("element => element.scrollTop") == 0
            page.screenshot(path=str(directory / f"history-populated-{width}.png"))

            options = history.get_by_label("History options", exact=True)
            options.click()
            page.keyboard.press("Escape")
            expect(history).to_be_visible()
            expect(history.get_by_role("button", name="Clear past notifications", exact=True)).to_be_hidden()
            options.click()
            history.get_by_role("button", name="Clear past notifications", exact=True).click()
            expect(rows).to_have_count(9)
            options.click()
            history.get_by_role("button", name="Dismiss all toasts", exact=True).click()
            expect(rows).to_have_count(9)
            expect(history.get_by_role("button", name="Dismiss notification", exact=True)).to_have_count(0)
            expect(history.get_by_text("In progress at last update", exact=True)).to_be_visible()
            history.get_by_role("button", name="Close dialog", exact=True).click()
            expect(page.get_by_role("button", name="Advance progress", exact=True)).to_be_enabled()
            assert not errors
        finally:
            browser.close()


def test_history_retains_active_operations_beyond_the_recent_history_window(
    browser_server: tuple[str, ModWebService],
) -> None:
    base_url, _ = browser_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"),
        )
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.clock.install()
            page.goto(base_url + "/mod-web/dev/notifications")
            page.get_by_role("button", name="Start operation", exact=True).click()
            operation = page.get_by_role("region", name="Notifications", exact=True).get_by_role("article")
            operation_id = operation.get_attribute("data-notification-id")
            page.get_by_role("button", name="Show message", exact=True).evaluate("button => { for (let index = 0; index < 110; index++) button.click(); }")
            expect(page.get_by_role("button", name="Advance progress", exact=True)).to_be_enabled()
            page.get_by_role("button", name="Notification history", exact=True).focus()
            page.keyboard.press("Enter")
            history = page.get_by_role("dialog", name="Notification history", exact=True)
            row = history.locator(f'[data-notification-id="{operation_id}"]')
            expect(row).to_have_count(1)
            row.get_by_role("button", name="Cancel", exact=True).click()
            expect(row.get_by_text("Cancelled", exact=True)).to_be_visible()
            assert not errors
        finally:
            browser.close()


@pytest.mark.parametrize("width", [320, 1440])
def test_transfer_previews_are_isolated_and_support_parallel_progress(
    browser_server: tuple[str, ModWebService], width: int, tmp_path: Path,
) -> None:
    base_url, _ = browser_server
    directory = Path(os.environ.get("YUKIBOT_SCREENSHOT_DIR", str(tmp_path)))
    directory.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        with playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        ) as browser:
            page = browser.new_page(
                viewport={"width": width, "height": 1000},
                is_mobile=width == 320, has_touch=width == 320, reduced_motion="reduce",
            )
            page.clock.install(time=datetime(2026, 12, 17, tzinfo=timezone.utc))
            page.clock.pause_at(datetime(2026, 12, 17, 0, 0, 1, tzinfo=timezone.utc))
            requests: list[str] = []
            page.on("request", lambda request: requests.append(request.url))
            page.goto(base_url + "/mod-web/dev/notifications")
            stack = page.get_by_role("region", name="Notifications", exact=True)
            page.get_by_role("button", name="Simulate download").click()
            page.clock.run_for(2000)
            page.get_by_role("button", name="Simulate upload").click()
            page.clock.run_for(1600)
            upload = stack.get_by_role("article", name="sample-mod.zip", exact=True)
            download = stack.get_by_role("article", name="sample-world.zip", exact=True)
            expect(upload).to_contain_text("25%")
            expect(download).to_contain_text("56%")
            for card, stage in ((upload, "Uploading"), (download, "Downloading")):
                expect(card.get_by_text(stage, exact=True)).to_be_visible()
                expect(card).not_to_contain_text("In progress")
                expect(card).to_contain_text(" / 64.0 MiB")
                expect(card.get_by_role("progressbar")).to_have_count(1)
                assert card.evaluate("""card => {
                    const progress = card.querySelector('progress');
                    const cancel = card.querySelector('button');
                    return progress.offsetWidth === card.clientWidth && progress.offsetTop === 0
                        && cancel.offsetWidth < 100 && card.scrollWidth <= card.clientWidth
                        && card.offsetHeight < 110;
                }""")
            page.get_by_role("button", name="Start operation", exact=True).evaluate("button => button.click()")
            expect(stack.get_by_text("Preparing", exact=True)).to_be_visible()
            stack.screenshot(path=str(directory / f"operation-toasts-{width}.png"))
            page.get_by_role("button", name="Fail operation", exact=True).evaluate("button => button.click()")
            expect(stack.get_by_text("Failed", exact=True)).to_be_visible()
            stack.screenshot(path=str(directory / f"operation-failure-{width}.png"))
            upload.get_by_role("button", name="Cancel", exact=True).click()
            expect(upload).to_contain_text("Upload cancelled")
            expect(download.get_by_role("progressbar")).to_be_visible()
            page.clock.run_for(3200)
            expect(download).to_contain_text("Transfer sent")
            expect(download.get_by_role("progressbar")).to_have_count(0)
            stack.screenshot(path=str(directory / f"operation-results-{width}.png"))
            page.get_by_role("button", name="Dismiss all", exact=True).click()
            page.get_by_label("Indeterminate progress").check()
            page.get_by_role("button", name="Simulate download").click()
            page.clock.run_for(400)
            expect(download).to_contain_text("MiB")
            expect(download).not_to_contain_text("%")
            assert not any("/api/transfers" in url for url in requests)
