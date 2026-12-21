"""Shared state and selection rules for the app manager, console and their Discord views."""

from __future__ import annotations

import enum
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, TypeGuard, overload

import hikari
from hikari_ui import EditorPageState

import config
from _manager import App_Manager
from _security import Access_Control
from apps._app import App
from apps._config import RelayChannelSource
from apps._console import ConsoleActionParameter
from apps._mod import Mod
from apps._settings import Setting, Settings_Manager

PAGE_SIZE = 25
STATE_VALUE_SEPARATOR = "~"
EMBED_SPACER = "᲼"
EMBED_SUBTEXT = "-# "


@dataclass(frozen=True, slots=True)
class EditorStatus:
    text: str
    is_error: bool = False


class RelayVoiceTargetService(Protocol):
    def voice_target(self, guild_id: hikari.Snowflakeish) -> config.VoiceTargetConfig | None: ...

    def voice_targets(self) -> Mapping[hikari.Snowflake, config.VoiceTargetConfig]: ...

    def set_voice_target_config(
        self,
        guild_id: hikari.Snowflakeish,
        *,
        voice_channel: hikari.Snowflakeish,
        primary_tts_channel: hikari.Snowflakeish,
        primary_tts_listen_enabled: bool | None = None,
        secondary_tts_channel: hikari.Snowflakeish | None = None,
        secondary_tts_listen_enabled: bool | None = None,
        relay_tts_enabled: bool | None = None,
    ) -> config.VoiceTargetConfig: ...


class AppManageActionKind(enum.StrEnum):
    BACK_LANDING = "bl"
    BACK_HOME = "bh"
    BACK_SETTINGS = "bs"
    CLEAR_RELAY_CHANNEL = "cr"
    CLOSE = "cl"
    CREATE_INSTANCE = "ci"
    DOWNLOAD_APP = "da"
    DOWNLOAD_MOD = "dm"
    OPEN_MOD_WEB = "mw"
    OPEN_CREATE = "ca"
    OPEN_CREATE_MODAL = "cm"
    OPEN_APP = "oa"
    OPEN_RELAY = "or"
    OPEN_MODS = "om"
    SELECT_CREATE_SCOPE = "cs"
    OPEN_SETTING_CHOICES = "oc"
    OPEN_SETTINGS = "os"
    PAGE = "pg"
    REFRESH = "rf"
    REUSE_SETTING = "rv"
    REMOVE_MOD = "rm"
    REQUEST_MOD_UPLOAD = "ru"
    SAVE_RELAY_VOICE_CHANNEL = "sv"
    SAVE_RELAY_CHANNEL = "sr"
    SAVE_SETTINGS = "sa"
    SELECT_MOD = "sm"
    SELECT_SETTING = "ss"
    TOGGLE_APP = "ta"
    TOGGLE_RELAY_ADVANCEMENTS = "ra"
    TOGGLE_COREMOD = "tc"
    TOGGLE_DOWNLOADABLE = "td"
    TOGGLE_MOD = "tm"
    UPDATE_APP = "ua"
    UPDATE_SETTING = "us"
    WRITE_SETTING = "ws"


class AppManageLockActionKind(enum.StrEnum):
    FORCE_INVALIDATE = "fi"


class AppManageMode(enum.StrEnum):
    CREATE = "ct"
    HOME = "hm"
    LANDING = "ld"
    MODS = "md"
    RELAY = "rl"
    SETTING_CHOICES = "sc"
    SETTINGS = "st"


class AppManageCapability(enum.StrEnum):
    CHAT = "Chat"
    DOWNLOAD = "Download"
    TOGGLE = "Toggle"
    UPDATE = "Update"


APP_MANAGE_CAPABILITY_PERMISSIONS: dict[AppManageCapability, Access_Control.LvL] = {
    AppManageCapability.CHAT: Access_Control.LvL.sudo,
    AppManageCapability.DOWNLOAD: Access_Control.LvL.user,
    AppManageCapability.TOGGLE: Access_Control.LvL.sudo,
    AppManageCapability.UPDATE: Access_Control.LvL.sudo,
}


APP_MANAGE_ACTION_LEVELS: dict[AppManageActionKind, Access_Control.LvL] = {
    AppManageActionKind.BACK_LANDING: Access_Control.LvL.user,
    AppManageActionKind.BACK_HOME: Access_Control.LvL.user,
    AppManageActionKind.BACK_SETTINGS: Access_Control.LvL.user,
    AppManageActionKind.CLEAR_RELAY_CHANNEL: Access_Control.LvL.sudo,
    AppManageActionKind.CLOSE: Access_Control.LvL.user,
    AppManageActionKind.CREATE_INSTANCE: Access_Control.LvL.sudo,
    AppManageActionKind.DOWNLOAD_APP: Access_Control.LvL.user,
    AppManageActionKind.DOWNLOAD_MOD: Access_Control.LvL.user,
    AppManageActionKind.OPEN_MOD_WEB: Access_Control.LvL.user,
    AppManageActionKind.OPEN_CREATE: Access_Control.LvL.sudo,
    AppManageActionKind.OPEN_CREATE_MODAL: Access_Control.LvL.sudo,
    AppManageActionKind.OPEN_APP: Access_Control.LvL.user,
    AppManageActionKind.OPEN_RELAY: Access_Control.LvL.sudo,
    AppManageActionKind.OPEN_MODS: Access_Control.LvL.user,
    AppManageActionKind.SELECT_CREATE_SCOPE: Access_Control.LvL.sudo,
    AppManageActionKind.OPEN_SETTING_CHOICES: Access_Control.LvL.user,
    AppManageActionKind.OPEN_SETTINGS: Access_Control.LvL.user,
    AppManageActionKind.PAGE: Access_Control.LvL.user,
    AppManageActionKind.REFRESH: Access_Control.LvL.user,
    AppManageActionKind.REUSE_SETTING: Access_Control.LvL.user,
    AppManageActionKind.REMOVE_MOD: Access_Control.LvL.user,
    AppManageActionKind.REQUEST_MOD_UPLOAD: Access_Control.LvL.user,
    AppManageActionKind.SAVE_RELAY_VOICE_CHANNEL: Access_Control.LvL.sudo,
    AppManageActionKind.SAVE_RELAY_CHANNEL: Access_Control.LvL.sudo,
    AppManageActionKind.SAVE_SETTINGS: Access_Control.LvL.user,
    AppManageActionKind.SELECT_MOD: Access_Control.LvL.user,
    AppManageActionKind.SELECT_SETTING: Access_Control.LvL.user,
    AppManageActionKind.TOGGLE_APP: Access_Control.LvL.sudo,
    AppManageActionKind.TOGGLE_RELAY_ADVANCEMENTS: Access_Control.LvL.sudo,
    AppManageActionKind.TOGGLE_COREMOD: Access_Control.LvL.sudo,
    AppManageActionKind.TOGGLE_DOWNLOADABLE: Access_Control.LvL.sudo,
    AppManageActionKind.TOGGLE_MOD: Access_Control.LvL.user,
    AppManageActionKind.UPDATE_APP: Access_Control.LvL.sudo,
    AppManageActionKind.UPDATE_SETTING: Access_Control.LvL.user,
    AppManageActionKind.WRITE_SETTING: Access_Control.LvL.user,
}


@dataclass(frozen=True, slots=True)
class AppManageState:
    mode: AppManageMode
    page: int
    app_name: str | None = None
    selected_page_slot: int | None = None
    selected_setting_index: int | None = None

    @property
    def is_home(self) -> bool:
        return self.mode is AppManageMode.HOME

    @property
    def is_create(self) -> bool:
        return self.mode is AppManageMode.CREATE

    @property
    def is_mods(self) -> bool:
        return self.mode is AppManageMode.MODS

    @property
    def is_relay(self) -> bool:
        return self.mode is AppManageMode.RELAY

    @property
    def is_settings(self) -> bool:
        return self.mode is AppManageMode.SETTINGS

    @property
    def is_setting_choices(self) -> bool:
        return self.mode is AppManageMode.SETTING_CHOICES


@dataclass(frozen=True, slots=True)
class PagedItems[ValueT]:
    visible: tuple[ValueT, ...]
    total_count: int
    page_state: EditorPageState


@dataclass(frozen=True, slots=True)
class LandingView:
    apps: PagedItems[App]


@dataclass(frozen=True, slots=True)
class CreateView:
    scopes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ModsView:
    mods: PagedItems[Mod]
    enabled_count: int
    disabled_count: int
    coremod_count: int
    downloadable_count: int
    selected_mod_slot: int | None
    selected_mod: Mod | None


@dataclass(frozen=True, slots=True)
class SettingsView:
    settings: PagedItems[Setting]
    editable_count: int
    restricted_count: int
    selected_setting_slot: int | None
    selected_setting: Setting | None


@dataclass(frozen=True, slots=True)
class SettingChoiceEntry:
    label: str
    raw_value: str


@dataclass(frozen=True, slots=True)
class SettingChoicesView:
    setting: Setting
    choices: PagedItems[SettingChoiceEntry]


@dataclass(frozen=True, slots=True)
class AppManagementLock:
    message_id: hikari.Snowflake
    user_id: hikari.Snowflake
    app_name: str
    channel_id: hikari.Snowflake | None = None
    guild_id: hikari.Snowflake | None = None
    application_id: hikari.Snowflake | None = None
    interaction_token: str | None = None
    response_expires_at: datetime | None = None

    def location_text(self) -> str:
        if self.channel_id is not None:
            return f"<#{int(self.channel_id)}>"
        if self.guild_id is not None:
            return f"guild `{int(self.guild_id)}`"
        return "unknown"

    def can_force_close(self, *, now: datetime) -> bool:
        return (
            self.application_id is not None
            and self.interaction_token is not None
            and self.response_expires_at is not None
            and self.response_expires_at > now
        )


def _is_non_negative_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


@dataclass(frozen=True, slots=True)
class ModUploadRequestMeta:
    app_name: str
    page: int
    selected_mod_slot: int | None
    application_id: hikari.Snowflake
    interaction_token: str
    locale: hikari.Locale

    def to_mapping(self) -> dict[str, object]:
        return {
            "app_name": self.app_name,
            "page": self.page,
            "selected_mod_slot": self.selected_mod_slot,
            "application_id": int(self.application_id),
            "interaction_token": self.interaction_token,
            "locale": self.locale.value,
        }

    @classmethod
    def from_mapping(cls, raw: Mapping[str, object]) -> ModUploadRequestMeta | None:
        app_name = raw.get("app_name")
        page = raw.get("page")
        selected_mod_slot = raw.get("selected_mod_slot")
        application_id = raw.get("application_id")
        interaction_token = raw.get("interaction_token")
        raw_locale = raw.get("locale")
        if not isinstance(app_name, str) or not app_name:
            return None
        if not _is_non_negative_int(page):
            return None
        if selected_mod_slot is not None and not _is_non_negative_int(selected_mod_slot):
            return None
        if not _is_non_negative_int(application_id) or application_id > hikari.Snowflake.max():
            return None
        if not isinstance(interaction_token, str) or not interaction_token:
            return None
        if not isinstance(raw_locale, str):
            return None
        # Hikari preserves unknown enum values as plain strings.
        locale = hikari.Locale(raw_locale) if raw_locale in hikari.Locale else hikari.Locale.EN_GB
        return cls(
            app_name=app_name,
            page=page,
            selected_mod_slot=selected_mod_slot,
            application_id=hikari.Snowflake(application_id),
            interaction_token=interaction_token,
            locale=locale,
        )


def encode_state_value(*parts: str | int | None) -> str:
    values: list[str] = []
    for part in parts:
        value = "" if part is None else str(part)
        if STATE_VALUE_SEPARATOR in value:
            raise ValueError(f"state value must not contain '{STATE_VALUE_SEPARATOR}'")
        values.append(value)
    return STATE_VALUE_SEPARATOR.join(values)


def parse_optional_index(raw: str) -> int | None:
    if not raw:
        return None
    value = int(raw)
    if value < 0:
        raise ValueError("Editor indices must be non-negative")
    return value


def paginate[T](values: Sequence[T], page: int) -> PagedItems[T]:
    count = len(values)
    pages = max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(page, 0), pages - 1)
    start = page * PAGE_SIZE
    return PagedItems(
        visible=tuple(values[start : start + PAGE_SIZE]),
        total_count=count,
        page_state=EditorPageState(page=page, total_pages=pages),
    )


def page_for_item_index(index: int) -> int:
    if index < 0:
        raise ValueError("index must not be negative")
    return index // PAGE_SIZE


def setting_can_edit(setting: Setting, *, acl: Access_Control, actor_user_id: int) -> bool:
    return acl.can(actor_user_id, setting.power_level)


type EditorInput = Setting | ConsoleActionParameter[object]


def recent_items(field: EditorInput | None, *, actor_user_id: int | None = None) -> tuple[str, ...]:
    if isinstance(field, Setting):
        return field.recent_inputs_for(actor_user_id)
    if field is None or not field.supports_recent_inputs:
        return ()
    return field.recent_inputs


def recent_value_at(field: EditorInput | None, raw_index: str, *, actor_user_id: int | None = None) -> str | None:
    if not raw_index.isdecimal():
        return None
    values = recent_items(field, actor_user_id=actor_user_id)
    index = int(raw_index)
    return values[index] if index < len(values) else None


def setting_requires_choice_browser(setting: Setting) -> bool:
    return len(setting.choice_items()) > PAGE_SIZE


def allows_modal_entry(field: EditorInput | None) -> bool:
    return field is not None and not field.strict_choice


def setting_display_value(
    setting: Setting,
    *,
    settings_manager: Settings_Manager,
    actor_user_id: int,
) -> str:
    if setting.redact_value:
        return "Hidden"
    return settings_manager.display_value(setting, actor_user_id)


def manager_default_chat_channels(manager: App_Manager) -> tuple[hikari.Snowflake, ...]:
    if channels := manager.default_chat_channels:
        return channels
    channel = manager.default_chat_channel
    return (channel,) if channel is not None else ()


def app_override_channels(app: App) -> tuple[hikari.Snowflake, ...]:
    if app.chat_channel_overrides:
        return app.chat_channel_overrides
    return app.chat_channels if app.chat_channel_source is RelayChannelSource.INSTANCE else ()


def cached_guild_channel(bot: hikari.GatewayBot, channel_id: hikari.Snowflake) -> hikari.GuildChannel | None:
    return bot.cache.get_guild_channel(channel_id) or bot.cache.get_thread(channel_id)


def error_status(text: str) -> EditorStatus:
    return EditorStatus(text=text, is_error=True)


@overload
def coerce_status(status: None) -> None: ...


@overload
def coerce_status(status: EditorStatus | str) -> EditorStatus: ...


def coerce_status(status: EditorStatus | str | None) -> EditorStatus | None:
    if status is None or isinstance(status, EditorStatus):
        return status
    return EditorStatus(text=status, is_error=status.casefold().startswith("error:"))
