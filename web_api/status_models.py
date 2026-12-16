"""Status-page content shared by the NiceGUI and Svelte renderers."""

from dataclasses import dataclass, field

from mod_web_theme import BadgeTone


@dataclass(frozen=True, slots=True)
class StatusPageLink:
    label: str
    url: str
    new_tab: bool = field(default=False, kw_only=True)


@dataclass(frozen=True, slots=True)
class StatusPageConfiguration:
    title: str
    support_text: str
    badge_text: str
    badge_tone: BadgeTone
    accent_color_hex: str
    icon_markup: str | None = None
    detail_figure_markup: str | None = None
    detail_text: str | None = None
    detail_label: str | None = None
    context_label: str | None = None
    actions: tuple[StatusPageLink, ...] = ()
