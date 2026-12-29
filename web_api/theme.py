"""Shared browser palette and derived CSS variables."""

from dataclasses import dataclass
from typing import Final, Literal

BadgeTone = Literal["black", "purple", "red", "warn", "grey"]

# Keep the order stable. Unlinked authors retain their swatch across rooms and restarts.
CHAT_AUTHOR_COLORS: Final = (
    "#93c5fd", "#f9a8d4", "#6ee7b7", "#fcd34d",
    "#c4b5fd", "#67e8f9", "#fdba74", "#bef264",
    "#fda4af", "#a5b4fc", "#5eead4", "#f0abfc",
)


@dataclass(frozen=True, slots=True)
class ModWebPalette:
    background: str = "#000000"
    card: str = "#08080a"
    card_raised: str = "#101014"
    border: str = "#27272a"
    border_hot: str = "#3f3f46"
    text: str = "#f4f4f5"
    muted: str = "#a1a1aa"
    dim: str = "#71717a"
    accent: str = "#8b5cf6"
    purple_dark: str = "#3b164d"
    positive: str = "#4fbf8b"
    negative: str = "#f87171"
    info: str = "#60a5fa"
    warning: str = "#f59e0b"
    panel: str = "rgba(0, 0, 0, 0.96)"

    def root_variables_css(self) -> str:
        return f"""
                :root {{
                    --mod-bg: {self.background};
                    --mod-card: {self.card};
                    --mod-card-2: {self.card_raised};
                    --mod-border: {self.border};
                    --mod-border-hot: {self.border_hot};
                    --mod-text: {self.text};
                    --mod-muted: {self.muted};
                    --mod-dim: {self.dim};
                    --mod-purple: {self.accent};
                    --mod-purple-dark: {self.purple_dark};
                    --mod-accent: {self.accent};
                    --mod-accent-dark: color-mix(in srgb, var(--mod-accent) 38%, #050507);
                    --mod-accent-surface: color-mix(in srgb, var(--mod-accent) 22%, #050507);
                    --mod-accent-panel: color-mix(in srgb, var(--mod-accent) 16%, #111118);
                    --mod-accent-text: color-mix(in srgb, var(--mod-accent) 36%, #ffffff);
                    --mod-accent-text-strong: color-mix(in srgb, var(--mod-accent) 18%, #ffffff);
                    --mod-accent-border: color-mix(in srgb, var(--mod-accent) 58%, transparent);
                    --mod-accent-border-strong: color-mix(in srgb, var(--mod-accent) 74%, transparent);
                    --mod-accent-glow: color-mix(in srgb, var(--mod-accent) 24%, transparent);
                    --mod-accent-faint: color-mix(in srgb, var(--mod-accent) 12%, transparent);
                    --mod-accent-wash: color-mix(in srgb, var(--mod-accent) 8%, transparent);
                    --mod-info: {self.info};
                    --mod-info-dark: color-mix(in srgb, var(--mod-info) 38%, #050507);
                    --mod-info-surface: color-mix(in srgb, var(--mod-info) 22%, #050507);
                    --mod-info-text: color-mix(in srgb, var(--mod-info) 22%, #ffffff);
                    --mod-info-border: color-mix(in srgb, var(--mod-info) 58%, transparent);
                    --mod-info-border-strong: color-mix(in srgb, var(--mod-info) 74%, transparent);
                    --mod-info-glow: color-mix(in srgb, var(--mod-info) 24%, transparent);
                }}
                :root, [data-power-preview] {{
                    --mod-positive: {self.positive};
                    --mod-positive-dark: color-mix(in srgb, var(--mod-positive) 38%, #050507);
                    --mod-positive-surface: color-mix(in srgb, var(--mod-positive) 22%, #050507);
                    --mod-positive-text: color-mix(in srgb, var(--mod-positive) 22%, #ffffff);
                    --mod-positive-border: color-mix(in srgb, var(--mod-positive) 58%, transparent);
                    --mod-positive-border-strong: color-mix(in srgb, var(--mod-positive) 74%, transparent);
                    --mod-positive-glow: color-mix(in srgb, var(--mod-positive) 24%, transparent);
                    --mod-red: {self.negative};
                    --mod-negative: var(--mod-red);
                    --mod-red-dark: color-mix(in srgb, var(--mod-negative) 42%, #050507);
                    --mod-negative-dark: var(--mod-red-dark);
                    --mod-negative-surface: color-mix(in srgb, var(--mod-negative) 22%, #050507);
                    --mod-negative-text: color-mix(in srgb, var(--mod-negative) 22%, #ffffff);
                    --mod-negative-border: color-mix(in srgb, var(--mod-negative) 58%, transparent);
                    --mod-negative-border-strong: color-mix(in srgb, var(--mod-negative) 74%, transparent);
                    --mod-negative-glow: color-mix(in srgb, var(--mod-negative) 24%, transparent);
                    --mod-warning: {self.warning};
                    --mod-warning-dark: color-mix(in srgb, var(--mod-warning) 30%, #050507);
                    --mod-warning-surface: color-mix(in srgb, var(--mod-warning) 18%, #050507);
                    --mod-warning-text: color-mix(in srgb, var(--mod-warning) 28%, #ffffff);
                    --mod-warning-border: color-mix(in srgb, var(--mod-warning) 58%, transparent);
                    --mod-warning-border-strong: color-mix(in srgb, var(--mod-warning) 74%, transparent);
                    --mod-warning-glow: color-mix(in srgb, var(--mod-warning) 24%, transparent);
                }}
                :root {{
                    --mod-panel: {self.panel};
                    --mod-control-foreground: #ffffff;
                    --mod-scrollbar-thumb: rgba(161, 161, 170, 0.34);
                    --mod-scrollbar-thumb-hover: rgba(161, 161, 170, 0.52);
                    --mod-motion-fast: 120ms;
                    --mod-motion-medium: 260ms;
                    --mod-motion-tab-accent: 320ms;
                    --mod-motion-slow: 420ms;
                    --mod-motion-ease: cubic-bezier(0.22, 1, 0.36, 1);
                }}"""


DEFAULT_PALETTE: Final = ModWebPalette()
