"""Discord activity constants shared by the bot and browser contracts."""

import enum

ACTIVITY_TEXT_LIMIT = 127


class DiscordActivityField(enum.StrEnum):
    RAM = "ram"
    CPU = "cpu"
    PLAYERS = "players"
    APP = "app"
    DISK_ALERT = "disk_alert"

    @property
    def label(self) -> str:
        if self in (DiscordActivityField.RAM, DiscordActivityField.CPU):
            return self.name
        return self.value.replace("_", " ").title()
