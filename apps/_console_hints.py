"""Shared presentation and submission defaults for game console actions."""

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ConsoleHints(BaseModel):
    model_config = ConfigDict(
        frozen=True, strict=True, extra="forbid", json_schema_serialization_defaults_required=True
    )

    category: Literal["Server", "World", "Players", "Messages", "Advanced"]
    icon: Literal[
        "server",
        "save",
        "chat",
        "players",
        "shield-check",
        "power",
        "terminal",
        "schedule",
        "settings",
        "info",
    ]
    pinned: bool = False
    confirm: bool = False
    save_history: bool = True
    # A composite argument may need a separator after the player name.
    player_suffix: str | None = None


# Older nodes do not describe the safety or sensitivity of their actions.
UNSPECIFIED = ConsoleHints(category="Server", icon="terminal", confirm=True, save_history=False)
SAVE = ConsoleHints(category="Server", icon="save", pinned=True)
SHUTDOWN = ConsoleHints(category="Server", icon="power", confirm=True)
INSPECT = ConsoleHints(category="Server", icon="info")
REPAIR = ConsoleHints(category="Server", icon="settings", confirm=True)
BROADCAST = ConsoleHints(category="Messages", icon="chat", pinned=True)
WORLD = ConsoleHints(category="World", icon="settings")
TIME = ConsoleHints(category="World", icon="schedule", pinned=True)
COMMAND = ConsoleHints(category="Advanced", icon="terminal", confirm=True, save_history=False)
PLAYER = ConsoleHints(category="Players", icon="players", confirm=True, player_suffix="")
ACCESS = ConsoleHints(category="Players", icon="shield-check", confirm=True, player_suffix="")
