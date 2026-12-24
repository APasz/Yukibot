"""Compiled Svelte utility checks with a guest session and temporary settings."""

import os
from collections.abc import Generator
from contextlib import contextmanager

from playwright.sync_api import Page, sync_playwright

from checks.user_settings_frontend_check import SettingsFixture, settings_server


@contextmanager
def guest_page(settings: SettingsFixture, width: int, mobile: bool) -> Generator[Page]:
    with settings_server(settings) as base_url, sync_playwright() as playwright:
        with playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"),
            ignore_default_args=["--hide-scrollbars"],
        ) as browser:
            page = browser.new_page(
                base_url=base_url,
                extra_http_headers={"x-test-level": "guest"},
                viewport={"width": width, "height": 940},
                is_mobile=mobile,
                has_touch=mobile,
            )
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.set_default_timeout(5000)
            yield page
            assert not errors
