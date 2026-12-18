"""Checks for shared semantic defaults and account colour overrides."""

import os
from pathlib import Path
from typing import Literal, cast

import pytest

from mod_web_theme import DEFAULT_MOD_WEB_THEME
from user_appearance import appearance_css_variables, resolved_appearance_colors
from user_preferences import ModWebAppearanceSettings


def test_default_palette_has_distinct_semantic_roles() -> None:
    assert resolved_appearance_colors(ModWebAppearanceSettings()) == {
        "primary_color_hex": "#8B5CF6",
        "positive_color_hex": "#4FBF8B",
        "warning_color_hex": "#F59E0B",
        "negative_color_hex": "#F87171",
        "info_color_hex": "#60A5FA",
    }


def test_accent_override_leaves_semantic_colours_unchanged() -> None:
    appearance = ModWebAppearanceSettings(primary_color_hex="#22c55e")
    defaults = resolved_appearance_colors(ModWebAppearanceSettings())
    assert resolved_appearance_colors(appearance) == {**defaults, "primary_color_hex": "#22C55E"}
    variables = appearance_css_variables(appearance)
    assert variables["--mod-accent"] == variables["--q-primary"] == "#22C55E"
    assert variables["--mod-info"] == variables["--q-info"] == "#60A5FA"
    assert appearance.info_color_hex is None


def test_explicit_semantic_overrides_drive_shared_base_variables() -> None:
    appearance = ModWebAppearanceSettings(
        positive_color_hex="#16a34a",
        warning_color_hex="#facc15",
        negative_color_hex="#ef4444",
        info_color_hex="#0ea5e9",
    )
    variables = appearance_css_variables(appearance)
    assert variables["--mod-positive"] == variables["--q-positive"] == "#16A34A"
    assert variables["--mod-warning"] == variables["--q-warning"] == "#FACC15"
    assert variables["--mod-red"] == variables["--mod-negative"] == variables["--q-negative"] == "#EF4444"
    assert variables["--mod-info"] == variables["--q-info"] == "#0EA5E9"


@pytest.mark.skipif(not os.environ.get("YUKIBOT_SETTINGS_BROWSER"), reason="Opt-in Chromium palette check")
@pytest.mark.parametrize("frontend", ["svelte", "nicegui"])
def test_derived_colours_follow_base_overrides(frontend: Literal["svelte", "nicegui"]) -> None:
    from playwright.sync_api import sync_playwright

    from web_dash.status_appearance import ModWebUserAppearanceMixin

    appearance = ModWebAppearanceSettings(
        primary_color_hex="#22c55e", info_color_hex="#0ea5e9", negative_color_hex="#ef4444",
    )
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"), timeout=15000,
        )
        try:
            page = browser.new_page()
            probe = '<span id="probe" style="color: var(--mod-info-text)">Info</span>'
            if frontend == "nicegui":
                page.set_content(
                    f"<html><head>{DEFAULT_MOD_WEB_THEME.css()}</head><body>"
                    f"{ModWebUserAppearanceMixin._user_appearance_style_html(appearance)}{probe}</body></html>"
                )
            else:
                page.set_content(probe)
                stylesheet = Path(__file__).resolve().parents[1] / "frontend/src/generated/theme.css"
                page.add_style_tag(content=stylesheet.read_text(encoding="utf-8"))
                page.evaluate("""variables => {
                    for (const [name, value] of Object.entries(variables)) {
                        document.documentElement.style.setProperty(name, value);
                    }
                }""", appearance_css_variables(appearance))

            def text_colour() -> list[int]:
                return cast(list[int], page.locator("#probe").evaluate("""element => {
                    const canvas = document.createElement('canvas');
                    canvas.width = canvas.height = 1;
                    const context = canvas.getContext('2d');
                    context.fillStyle = getComputedStyle(element).color;
                    context.fillRect(0, 0, 1, 1);
                    return [...context.getImageData(0, 0, 1, 1).data];
                }"""))

            assert text_colour() == [202, 235, 250, 255]
            page.evaluate("""() => {
                for (const target of [document.documentElement, document.body]) {
                    target.style.setProperty('--mod-info', '#000000');
                }
            }""")
            assert text_colour() == [199, 199, 199, 255]
        finally:
            browser.close()
