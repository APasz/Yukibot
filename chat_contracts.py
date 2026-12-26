"""Shared types and limits for the chat relay."""

from enum import StrEnum
from typing import Literal

CHAT_HISTORY_LIMIT = 100
WEB_CHAT_MESSAGE_MAX_LENGTH = 1000
CHAT_HEARTBEAT_SECONDS = 15.0

type ChatMediaPreviewKind = Literal["image", "video", "audio"]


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
