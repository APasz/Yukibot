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
    fallback: AppearanceColorKey | None = None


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
        fallback="primary_color_hex",
    ),
)


def default_appearance_colors() -> dict[AppearanceColorKey, str]:
    palette = DEFAULT_MOD_WEB_THEME.palette
    return {
        "primary_color_hex": palette.purple.upper(),
        "positive_color_hex": palette.nicegui.positive.upper(),
        "warning_color_hex": palette.warning.upper(),
        "negative_color_hex": palette.red.upper(),
        "info_color_hex": palette.purple.upper(),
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
    return {
        spec.key: overrides[spec.key]
        or (overrides[spec.fallback] if spec.fallback is not None else None)
        or defaults[spec.key]
        for spec in APPEARANCE_COLOR_SPECS
    }


def _appearance_color_rgb(color_hex: str) -> tuple[int, int, int]:
    return (
        int(color_hex[1:3], 16),
        int(color_hex[3:5], 16),
        int(color_hex[5:7], 16),
    )


def _appearance_color_mix(color_hex: str, *, color_weight: float, other_hex: str) -> str:
    red, green, blue = _appearance_color_rgb(color_hex)
    other_red, other_green, other_blue = _appearance_color_rgb(other_hex)
    mixed = (
        round((red * color_weight) + (other_red * (1.0 - color_weight))),
        round((green * color_weight) + (other_green * (1.0 - color_weight))),
        round((blue * color_weight) + (other_blue * (1.0 - color_weight))),
    )
    return f"#{mixed[0]:02X}{mixed[1]:02X}{mixed[2]:02X}"


def _appearance_color_alpha(color_hex: str, alpha: float) -> str:
    red, green, blue = _appearance_color_rgb(color_hex)
    return f"rgba({red}, {green}, {blue}, {alpha:.2f})"


def _user_appearance_derived_css_variables(
    *,
    prefix: str,
    color_hex: str,
    dark_weight: float,
    surface_weight: float,
    surface_base_hex: str = "#050507",
    text_weight: float = 0.22,
) -> dict[str, str]:
    return {
        f"--mod-{prefix}-dark": _appearance_color_mix(color_hex, color_weight=dark_weight, other_hex="#050507"),
        f"--mod-{prefix}-surface": _appearance_color_mix(
            color_hex, color_weight=surface_weight, other_hex=surface_base_hex
        ),
        f"--mod-{prefix}-text": _appearance_color_mix(color_hex, color_weight=text_weight, other_hex="#FFFFFF"),
        f"--mod-{prefix}-border": _appearance_color_alpha(color_hex, 0.58),
        f"--mod-{prefix}-border-strong": _appearance_color_alpha(color_hex, 0.74),
        f"--mod-{prefix}-glow": _appearance_color_alpha(color_hex, 0.24),
    }


def appearance_css_variables(appearance: ModWebAppearanceSettings) -> dict[str, str]:
    colors_by_key = resolved_appearance_colors(appearance)
    variables: dict[str, str] = {}
    for spec in APPEARANCE_COLOR_SPECS:
        for variable_name in spec.css_variables:
            variables[variable_name] = colors_by_key[spec.key]
    accent_color_hex = colors_by_key["primary_color_hex"]
    variables.update(
        _user_appearance_derived_css_variables(
            prefix="accent",
            color_hex=accent_color_hex,
            dark_weight=0.38,
            surface_weight=0.22,
            text_weight=0.36,
        )
    )
    variables["--mod-accent-panel"] = _appearance_color_mix(accent_color_hex, color_weight=0.16, other_hex="#111118")
    variables["--mod-accent-text-strong"] = _appearance_color_mix(
        accent_color_hex, color_weight=0.18, other_hex="#FFFFFF"
    )
    variables["--mod-accent-faint"] = _appearance_color_alpha(accent_color_hex, 0.12)
    variables["--mod-accent-wash"] = _appearance_color_alpha(accent_color_hex, 0.08)
    for prefix, color_hex, dark_weight, surface_weight, text_weight in (
        ("info", colors_by_key["info_color_hex"], 0.38, 0.22, 0.22),
        ("positive", colors_by_key["positive_color_hex"], 0.38, 0.22, 0.22),
        ("negative", colors_by_key["negative_color_hex"], 0.42, 0.22, 0.22),
        ("warning", colors_by_key["warning_color_hex"], 0.30, 0.18, 0.28),
    ):
        variables.update(
            _user_appearance_derived_css_variables(
                prefix=prefix,
                color_hex=color_hex,
                dark_weight=dark_weight,
                surface_weight=surface_weight,
                text_weight=text_weight,
            )
        )
    variables["--mod-red-dark"] = variables["--mod-negative-dark"]
    return variables
