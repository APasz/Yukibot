"""Shared types and limits for the chat relay."""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

CHAT_HISTORY_LIMIT = 100
CHAT_COLOR_PATTERN = r"^#[0-9a-fA-F]{6}$"
MAX_CHAT_TIMESTAMP = 253_402_300_799  # Last whole Unix second in year 9999.
WEB_CHAT_MESSAGE_MAX_LENGTH = 1000
CHAT_HEARTBEAT_SECONDS = 15.0
CHAT_DISCORD_CHANNEL_LIMIT = 2

type ChatMediaPreviewKind = Literal["image", "video", "audio"]


class ChatReplyUnavailable(ValueError):
    """The referenced message is no longer in the room's history."""


@dataclass(slots=True)
class DiscordChannelSelection:
    """Apply the same ordered, one-channel-per-server policy to delivery and room summaries."""

    source_guild_id: int | None = None
    _channels: set[int] = field(default_factory=set, init=False)
    _guilds: set[int] = field(default_factory=set, init=False)

    @property
    def full(self) -> bool:
        return len(self._channels) + int(self.source_guild_id is not None) >= CHAT_DISCORD_CHANNEL_LIMIT

    def add(self, channel_id: int, guild_id: int | None) -> bool:
        if self.full or channel_id in self._channels:
            return False
        if guild_id is not None:
            if guild_id == self.source_guild_id or guild_id in self._guilds:
                return False
            self._guilds.add(guild_id)
        self._channels.add(channel_id)
        return True


class ChatEndpointKind(StrEnum):
    APP = "app"
    DISCORD_CHANNEL = "discord_channel"
    DISCORD_TTS = "discord_tts"
    WEB_SESSION = "web_session"
    SYSTEM = "system"


class ChatAuthorKind(StrEnum):
    DISCORD_USER = "discord_user"
    GAME_PLAYER = "game_player"
    WEB_USER = "web_user"
    SYSTEM = "system"


class ChatReferenceKind(StrEnum):
    NONE = "none"
    REPLY = "reply"
    FORWARD = "forward"
