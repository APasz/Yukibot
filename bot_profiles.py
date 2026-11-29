from enum import StrEnum, auto


class BotProfileName(StrEnum):
    YUKI = auto()
    ERIN = auto()
    REINA = auto()
    PORTAL = auto()

    @property
    def has_discord_bot(self) -> bool:
        return self is not BotProfileName.PORTAL

    @property
    def token_environment_variables(self) -> tuple[str, ...]:
        """Launcher token names, with the preferred name before legacy fallbacks."""
        if not self.has_discord_bot:
            return ()
        name = self.value.upper()
        fallback = "BOT_TOKEN" if self is BotProfileName.YUKI else f"BOT_TOKEN_{name}"
        return f"{name}_BOT_TOKEN", fallback

    @property
    def started_channel_environment_variables(self) -> tuple[str, ...]:
        if not self.has_discord_bot:
            return ()
        return f"{self.value.upper()}_STARTED_CHANNEL", "STARTED_CHANNEL"
