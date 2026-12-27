from __future__ import annotations

import logging
import re
from logging import Logger
from re import Pattern

import config
from node_api.route_contracts import (
    PORTAL_NODE_LATENCY_REFRESH_INTERVAL_SECONDS as _HOME_NODE_LATENCY_REFRESH_INTERVAL_SECONDS,
)
from web_api.browser_contracts import NODE_PROXY_BASE as _SAME_ORIGIN_NODE_PROXY_BASE

log: Logger = logging.getLogger(__name__)
traffic_log: Logger = logging.getLogger(config.LOGGER_TRAFFIC)

CONSOLE_MAX_LINES = 200
_MOD_WEB_REPOSITORY_URL = "https://github.com/APasz/Yukibot"
_MOD_WEB_STARTUP_TIMEOUT_SECONDS: float = 10.0
_REMOTE_NODE_TOKEN_TTL_SECONDS = 5 * 60
_REMOTE_NODE_REQUEST_TIMEOUT_SECONDS: float = 15.0
_REMOTE_NODE_LONG_MUTATION_TIMEOUT_SECONDS: float = 10 * 60
# Downloads may need to build a large archive before sending response headers.
_REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT: tuple[float, float] = (_REMOTE_NODE_REQUEST_TIMEOUT_SECONDS, 10 * 60)
_REMOTE_NODE_GET_MAX_ATTEMPTS: int = 2
_REMOTE_NODE_GET_RETRY_DELAY_SECONDS: float = 0.2
_REMOTE_NODE_CIRCUIT_BREAK_SECONDS: float = 15.0
_REMOTE_NODE_STREAM_CHUNK_SIZE_BYTES: int = 64 * 1024
_KNOWN_BOT_SNAPSHOT_CACHE_TTL_SECONDS: float = 5.0
_REMOTE_NODE_PRESENCE_CONNECT_TIMEOUT_SECONDS: float = 2.0
_REMOTE_NODE_PRESENCE_READ_TIMEOUT_SECONDS: float = 4.0
_REMOTE_NODE_PRESENCE_REQUEST_TIMEOUT: tuple[float, float] = (
    _REMOTE_NODE_PRESENCE_CONNECT_TIMEOUT_SECONDS,
    _REMOTE_NODE_PRESENCE_READ_TIMEOUT_SECONDS,
)
_HOME_NODE_LATENCY_TIMEOUT_SECONDS: float = 4.0
_REMOTE_CHAT_STREAM_RECONNECT_DELAY_SECONDS: float = 2.0
_REMOTE_CHAT_STREAM_HEARTBEAT_SECONDS: float = 30.0
_PORTAL_HEALTH_PATH: str = "/mod-web/health"
_PORTAL_NODE_LATENCIES_PATH: str = "/mod-web/portal-node-latencies"
_APP_RUNTIME_REFRESH_INTERVAL_SECONDS: float = 2.0
_CHAT_HISTORY_REFRESH_INTERVAL_SECONDS: float = 2.0
_CHAT_GROUP_WINDOW_SECONDS: float = 120.0
_APP_LIST_API_QUERY_PARAM = "dev_api"
_APP_SECTION_QUERY_PARAM = "tab"
_CHAT_MEDIA_IMAGE_EXTENSIONS: set[str] = {".apng", ".avif", ".gif", ".jpg", ".jpeg", ".png", ".svg", ".webp"}
_CHAT_MEDIA_VIDEO_EXTENSIONS: set[str] = {".m4v", ".mov", ".mp4", ".ogg", ".ogv", ".webm"}
_CHAT_MEDIA_AUDIO_EXTENSIONS: set[str] = {".aac", ".flac", ".m4a", ".mp3", ".oga", ".ogg", ".opus", ".wav", ".weba"}
_CHAT_MARKUP_LITERAL_RE: Pattern[str] = re.compile(
    r"```(?:[^\n`]*\n)?(?P<block>.*?)```"
    r"|`(?P<inline>[^`\n]+)`"
    r"|\\(?P<escaped>[\\`*_{}\[\]()#+\-.!>|~])",
    re.DOTALL,
)
_CHAT_MARKUP_LINK_RE: Pattern[str] = re.compile(
    r"(?<!!)\[(?P<label>[^\]\n]+)\]\((?P<url>(?:[^()\s]|\([^()\s]*\))+)\)"
)
_CHAT_MARKUP_RAW_URL_RE: Pattern[str] = re.compile(r'(?P<url>https?://[^\s<>"\x00]+)')
_CHAT_MARKUP_BOLD_RE: Pattern[str] = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_CHAT_MARKUP_UNDERLINE_RE: Pattern[str] = re.compile(r"__(?=\S)(.+?)(?<=\S)__")
_CHAT_MARKUP_STRIKETHROUGH_RE: Pattern[str] = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")
_CHAT_MARKUP_ITALIC_STAR_RE: Pattern[str] = re.compile(r"(?<!\*)\*(?=\S)(.+?)(?<=\S)\*(?!\*)")
_CHAT_MARKUP_ITALIC_UNDERSCORE_RE: Pattern[str] = re.compile(r"(?<!_)_(?=\S)(.+?)(?<=\S)_(?!_)")
_CHAT_MARKUP_SPOILER_RE: Pattern[str] = re.compile(r"\|\|(.+?)\|\|")
_CHAT_MARKUP_DISCORD_MENTION_RE: Pattern[str] = re.compile(
    r"<@!?(?P<discord_user_id>\d+)>|(?<![\w</])@(?P<raw_discord_user_id>\d+)\b"
)
_CHAT_MARKUP_DISCORD_CHANNEL_RE: Pattern[str] = re.compile(r"<#(?P<channel_id>\d+)>")
_CHAT_MARKUP_DISCORD_ROLE_RE: Pattern[str] = re.compile(r"<@&(?P<role_id>\d+)>")
_CHAT_MARKUP_FRAGMENT_RE: Pattern[str] = re.compile(r"\x00[0-9]+\x00")
_CHAT_MARKUP_HEADER_RE: Pattern[str] = re.compile(r"^(?P<level>#{1,3}) (?P<content>.+)$")
_CHAT_MARKUP_ORDERED_LIST_RE: Pattern[str] = re.compile(r"^(?P<indent> *)(?P<number>\d+)\. (?P<content>.+)$")
_CHAT_MARKUP_SUBTEXT_RE: Pattern[str] = re.compile(r"^-# (?P<content>.+)$")
_CHAT_MARKUP_UNORDERED_LIST_RE: Pattern[str] = re.compile(r"^(?P<indent> *)(?P<marker>[-*]) (?P<content>.+)$")


__all__: tuple[str, ...] = (
    "log",
    "traffic_log",
    "_APP_LIST_API_QUERY_PARAM",
    "_APP_RUNTIME_REFRESH_INTERVAL_SECONDS",
    "_APP_SECTION_QUERY_PARAM",
    "_CHAT_GROUP_WINDOW_SECONDS",
    "_CHAT_HISTORY_REFRESH_INTERVAL_SECONDS",
    "_CHAT_MARKUP_BOLD_RE",
    "_CHAT_MARKUP_DISCORD_MENTION_RE",
    "_CHAT_MARKUP_DISCORD_CHANNEL_RE",
    "_CHAT_MARKUP_DISCORD_ROLE_RE",
    "_CHAT_MARKUP_FRAGMENT_RE",
    "_CHAT_MARKUP_HEADER_RE",
    "_CHAT_MARKUP_LINK_RE",
    "_CHAT_MARKUP_LITERAL_RE",
    "_CHAT_MARKUP_ORDERED_LIST_RE",
    "_CHAT_MARKUP_RAW_URL_RE",
    "_CHAT_MARKUP_SUBTEXT_RE",
    "_CHAT_MARKUP_UNORDERED_LIST_RE",
    "_CHAT_MARKUP_ITALIC_STAR_RE",
    "_CHAT_MARKUP_ITALIC_UNDERSCORE_RE",
    "_CHAT_MARKUP_SPOILER_RE",
    "_CHAT_MARKUP_STRIKETHROUGH_RE",
    "_CHAT_MARKUP_UNDERLINE_RE",
    "_CHAT_MEDIA_AUDIO_EXTENSIONS",
    "_CHAT_MEDIA_IMAGE_EXTENSIONS",
    "_CHAT_MEDIA_VIDEO_EXTENSIONS",
    "_HOME_NODE_LATENCY_REFRESH_INTERVAL_SECONDS",
    "_HOME_NODE_LATENCY_TIMEOUT_SECONDS",
    "_PORTAL_HEALTH_PATH",
    "_PORTAL_NODE_LATENCIES_PATH",
    "CONSOLE_MAX_LINES",
    "_MOD_WEB_REPOSITORY_URL",
    "_MOD_WEB_STARTUP_TIMEOUT_SECONDS",
    "_REMOTE_CHAT_STREAM_HEARTBEAT_SECONDS",
    "_REMOTE_CHAT_STREAM_RECONNECT_DELAY_SECONDS",
    "_REMOTE_NODE_PRESENCE_CONNECT_TIMEOUT_SECONDS",
    "_REMOTE_NODE_PRESENCE_READ_TIMEOUT_SECONDS",
    "_REMOTE_NODE_PRESENCE_REQUEST_TIMEOUT",
    "_REMOTE_NODE_GET_MAX_ATTEMPTS",
    "_REMOTE_NODE_GET_RETRY_DELAY_SECONDS",
    "_REMOTE_NODE_STREAM_CHUNK_SIZE_BYTES",
    "_REMOTE_NODE_DOWNLOAD_REQUEST_TIMEOUT",
    "_REMOTE_NODE_LONG_MUTATION_TIMEOUT_SECONDS",
    "_REMOTE_NODE_REQUEST_TIMEOUT_SECONDS",
    "_REMOTE_NODE_CIRCUIT_BREAK_SECONDS",
    "_REMOTE_NODE_TOKEN_TTL_SECONDS",
    "_KNOWN_BOT_SNAPSHOT_CACHE_TTL_SECONDS",
    "_SAME_ORIGIN_NODE_PROXY_BASE",
)
