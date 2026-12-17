"""Opt-in Chromium checks for notification rendering, actions, modals, and tab history."""

import os
from datetime import datetime, timezone
from pathlib import Path

import pytest
from playwright.sync_api import Route, expect, sync_playwright

from checks.preview_browser_check import browser_server as browser_server
from checks.preview_check import previews as previews
from web_dash.service import ModWebService

pytestmark = pytest.mark.skipif(
    not os.environ.get("YUKIBOT_PREVIEW_BROWSER"), reason="Opt-in Chromium notification check"
)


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
            expect(page.locator('[aria-live="polite"]').filter(has_text="Your changes have been saved.")).to_have_count(1)
            expect(page.get_by_role("button", name="Show message", exact=True)).to_be_focused()
            bounds = stack.bounding_box()
            assert bounds is not None
            assert abs(bounds["x"] + bounds["width"] / 2 - width / 2) <= 8
            assert 12 <= 1000 - bounds["y"] - bounds["height"] <= 24
            assert bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= width
            action = card.get_by_role("button", name="Run sample action", exact=True)
            expect(action).to_be_disabled()
            expect(action).to_have_attribute("title", "This action is no longer available.")
            page.get_by_role("checkbox", name="Enable sample action", exact=True).check()
            expect(action).to_be_enabled()
            expect(action).not_to_have_attribute("title", "This action is no longer available.")
            action.click()
            expect(card.get_by_text("The sample action completed.", exact=True)).to_be_visible()
            expect(page.get_by_text("Sample actions completed: 1", exact=True)).to_be_visible()
            page.screenshot(path=str(directory / f"notifications-{width}.png"))

            page.reload()
            expect(page.get_by_role("region", name="Notifications", exact=True).get_by_role("article")).to_have_count(0)
            page.get_by_role("button", name="Notification history", exact=True).click()
            history = page.get_by_role("dialog", name="Notification history", exact=True)
            expect(history.get_by_text("The sample action completed.", exact=True)).to_be_visible()
            expect(history.get_by_text("restored", exact=True)).to_be_visible()
            history.get_by_role("button", name="Clear history", exact=True).click()
            expect(history.get_by_text("No recent notifications.", exact=True)).to_be_visible()
            history.get_by_role("button", name="Close dialog", exact=True).click()
            page.get_by_role("button", name="Queue six", exact=True).click()
            expect(stack.get_by_role("article")).to_have_count(3)
            expect(stack.get_by_role("button", name="3 queued · Notification history", exact=True)).to_be_visible()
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
            initial_scans = page.evaluate("window.notificationModalScans")
            page.get_by_role("button", name="Advance progress", exact=True).click()
            expect(stack.get_by_role("progressbar", name="Operation progress", exact=True)).to_have_attribute("value", "0.25")
            page.get_by_role("button", name="Fail operation", exact=True).click()
            expect(stack.get_by_role("article")).to_have_count(1)
            expect(stack.get_by_text("The sample operation failed.", exact=True)).to_be_visible()
            expect(page.locator('[aria-live="assertive"]')).to_contain_text("The sample operation failed.")
            assert page.evaluate("window.notificationModalScans") == initial_scans
            stack.get_by_role("button", name="Dismiss notification", exact=True).click()

            page.get_by_role("button", name="Open sample dialog", exact=True).click()
            dialog = page.get_by_role("dialog", name="Sample dialog", exact=True)
            dialog.get_by_role("button", name="Notify from dialog", exact=True).click()
            expect(stack.get_by_text("This notification was created inside a dialog.", exact=True)).to_be_visible()
            assert stack.evaluate("element => Boolean(element.closest('dialog:modal'))")
            stack.get_by_role("button", name="Run sample action", exact=True).click()
            expect(stack.get_by_text("The sample action completed.", exact=True)).to_be_visible()
            stack.get_by_role("button", name="Notification history", exact=True).click()
            history = page.get_by_role("dialog", name="Notification history", exact=True)
            expect(history).to_be_visible()
            assert stack.evaluate("element => element.closest('dialog:modal').getAttribute('aria-labelledby')") == history.get_attribute("aria-labelledby")
            history.get_by_role("button", name="Close dialog", exact=True).click()
            expect(dialog).to_be_visible()
            dialog.get_by_role("button", name="Close dialog", exact=True).click()
            expect(dialog).to_have_count(0)
            stack.get_by_role("button", name="Dismiss notification", exact=True).click()
            expect(stack.get_by_role("article")).to_have_count(0)
            page.get_by_role("button", name="Simulate backend event", exact=True).click()
            expect(stack.get_by_text("A validated sample event reached the notification center.", exact=True)).to_be_visible()
            page.wait_for_function("sessionStorage.getItem('yukibot-notification-preview:v1')?.includes('preview-backend')")
            page.evaluate("sessionStorage.setItem('yukibot-notification-preview:v1', '{')")
            page.reload()
            page.get_by_role("button", name="Notification history", exact=True).click()
            history = page.get_by_role("dialog", name="Notification history", exact=True)
            expect(history.get_by_role("alert")).to_contain_text("History could not be saved or restored")
            history.get_by_role("button", name="Clear history", exact=True).click()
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
                route.fulfill(response=response, headers={
                    **response.headers,
                    "Content-Security-Policy": "script-src 'self'; style-src 'self' 'unsafe-inline'",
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
            card.get_by_role("button", name="Cancel sample", exact=True).click()
            expect(card).to_contain_text("The sample operation was cancelled.")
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
            page.clock.install()
            page.goto(base_url + "/mod-web/dev/notifications")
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
