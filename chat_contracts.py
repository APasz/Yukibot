"""Shared limits and media types for the chat relay."""

from typing import Literal

CHAT_HISTORY_LIMIT = 100
WEB_CHAT_MESSAGE_MAX_LENGTH = 1000
CHAT_HEARTBEAT_SECONDS = 15.0

type ChatMediaPreviewKind = Literal["image", "video", "audio"]
