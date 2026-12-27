"""Shared defaults and user overrides for browser colours."""

from dataclasses import dataclass
from typing import Literal

from user_preferences import ModWebAppearanceSettings
from web_api.theme import DEFAULT_PALETTE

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
    default: str
    css_variables: tuple[str, ...]

    def resolve(self, appearance: ModWebAppearanceSettings) -> str:
        override: str | None = getattr(appearance, self.key)
        return override or self.default


APPEARANCE_COLOR_SPECS: tuple[AppearanceColorSpec, ...] = (
    AppearanceColorSpec(
        key="primary_color_hex",
        default=DEFAULT_PALETTE.accent.upper(),
        label="Accent colour",
        css_variables=("--mod-accent", "--q-primary", "--q-accent"),
    ),
    AppearanceColorSpec(
        key="positive_color_hex",
        default=DEFAULT_PALETTE.positive.upper(),
        label="Positive colour",
        css_variables=("--mod-positive", "--q-positive"),
    ),
    AppearanceColorSpec(
        key="warning_color_hex",
        default=DEFAULT_PALETTE.warning.upper(),
        label="Warning colour",
        css_variables=("--mod-warning", "--q-warning"),
    ),
    AppearanceColorSpec(
        key="negative_color_hex",
        default=DEFAULT_PALETTE.negative.upper(),
        label="Error colour",
        css_variables=("--mod-red", "--mod-negative", "--q-negative"),
    ),
    AppearanceColorSpec(
        key="info_color_hex",
        default=DEFAULT_PALETTE.info.upper(),
        label="Info colour",
        css_variables=("--mod-info", "--q-info"),
    ),
)


def default_appearance_colors() -> dict[AppearanceColorKey, str]:
    return {spec.key: spec.default for spec in APPEARANCE_COLOR_SPECS}


def resolved_appearance_colors(appearance: ModWebAppearanceSettings) -> dict[AppearanceColorKey, str]:
    return {spec.key: spec.resolve(appearance) for spec in APPEARANCE_COLOR_SPECS}


def appearance_css_variables(appearance: ModWebAppearanceSettings) -> dict[str, str]:
    """Override base roles; the shared stylesheet derives their tints and borders."""
    colors_by_key = resolved_appearance_colors(appearance)
    return {
        variable_name: colors_by_key[spec.key]
        for spec in APPEARANCE_COLOR_SPECS
        for variable_name in spec.css_variables
    }
