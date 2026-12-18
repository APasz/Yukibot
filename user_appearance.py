"""Shared palette resolution for NiceGUI and standalone browser pages."""

from dataclasses import dataclass
from typing import Literal

from mod_web_theme import DEFAULT_MOD_WEB_THEME
from user_preferences import ModWebAppearanceSettings

AppearanceColorKey = Literal[
    "primary_color_hex",
    "positive_color_hex",
    "warning_color_hex",
    "negative_color_hex",
    "info_color_hex",
]


@dataclass(frozen=True, slots=True)
class AppearanceColorSpec:
    key: AppearanceColorKey
    label: str
    css_variables: tuple[str, ...]


APPEARANCE_COLOR_SPECS: tuple[AppearanceColorSpec, ...] = (
    AppearanceColorSpec(
        key="primary_color_hex",
        label="Accent colour",
        css_variables=("--mod-accent", "--q-primary", "--q-accent"),
    ),
    AppearanceColorSpec(
        key="positive_color_hex",
        label="Positive colour",
        css_variables=("--mod-positive", "--q-positive"),
    ),
    AppearanceColorSpec(
        key="warning_color_hex",
        label="Warning colour",
        css_variables=("--mod-warning", "--q-warning"),
    ),
    AppearanceColorSpec(
        key="negative_color_hex",
        label="Error colour",
        css_variables=("--mod-red", "--mod-negative", "--q-negative"),
    ),
    AppearanceColorSpec(
        key="info_color_hex",
        label="Info colour",
        css_variables=("--mod-info", "--q-info"),
    ),
)


def default_appearance_colors() -> dict[AppearanceColorKey, str]:
    palette = DEFAULT_MOD_WEB_THEME.palette
    return {
        "primary_color_hex": palette.purple.upper(),
        "positive_color_hex": palette.nicegui.positive.upper(),
        "warning_color_hex": palette.warning.upper(),
        "negative_color_hex": palette.red.upper(),
        "info_color_hex": palette.nicegui.info.upper(),
    }


def resolved_appearance_colors(
    appearance: ModWebAppearanceSettings,
) -> dict[AppearanceColorKey, str]:
    defaults = default_appearance_colors()
    overrides: dict[AppearanceColorKey, str | None] = {
        "primary_color_hex": appearance.primary_color_hex,
        "positive_color_hex": appearance.positive_color_hex,
        "warning_color_hex": appearance.warning_color_hex,
        "negative_color_hex": appearance.negative_color_hex,
        "info_color_hex": appearance.info_color_hex,
    }
    return {spec.key: overrides[spec.key] or defaults[spec.key] for spec in APPEARANCE_COLOR_SPECS}


def appearance_css_variables(appearance: ModWebAppearanceSettings) -> dict[str, str]:
    """Override base roles; the shared stylesheet derives their tints and borders."""
    colors_by_key = resolved_appearance_colors(appearance)
    return {
        variable_name: colors_by_key[spec.key]
        for spec in APPEARANCE_COLOR_SPECS
        for variable_name in spec.css_variables
    }
