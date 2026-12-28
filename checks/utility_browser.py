"""Compiled Svelte utility checks with a guest session and temporary settings."""

from collections.abc import Generator
from contextlib import contextmanager

from playwright.sync_api import Locator, Page, expect

from checks.browser_layout import chromium_session
from checks.user_settings_helpers import SettingsFixture, settings_server


def check_expression_limit(field: Locator, limit: int) -> None:
    """Truncation at the limit would silently drop the last digit from +90."""
    expect(field).to_have_attribute("maxlength", str(limit))
    original = field.input_value()
    field.select_text()
    field.page.keyboard.insert_text("2".ljust(limit - 2) + "+90")
    expect(field).to_have_value(original)
    expect(field).to_have_attribute("aria-invalid", "true")


@contextmanager
def guest_page(settings: SettingsFixture, width: int, mobile: bool) -> Generator[Page]:
    with (
        settings_server(settings) as base_url,
        chromium_session(native_scrollbars=True) as browser,
        browser.new_page(
            base_url=base_url,
            extra_http_headers={"x-test-level": "guest"},
            viewport={"width": width, "height": 940},
            is_mobile=mobile,
            has_touch=mobile,
        ) as page,
    ):
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_default_timeout(5000)
        yield page
        assert not errors
