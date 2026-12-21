from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from logging import Logger

import hikari
import lightbulb
from hikari_ui import (
    Editor,
    EditorButton,
    EditorFileUpload,
    EditorLayout,
    EditorRequest,
    EditorResponse,
    ModalKit,
    ModalRequest,
    ModalSchema,
    ModalTextField,
    PagedActionCodec,
)
from hikari_ui.layout import EditorContext

import _errors
import cmd_app_manage_actions as manage_actions
import cmd_app_manage_render as manage_render
from _discord import DC_Relay
from _editor_session import startup_editor_prefix
from _manager import App_Manager, AppInstanceCreateRequest, ManagedApp
from _mod_ops import (
    refresh_mod_index,
    remove_mods,
    require_app_stopped_for_mod_mutation,
    toggle_coremod,
    toggle_downloadable,
    toggle_mod,
)
from _security import Access_Control
from _utils import Utilities
from apps._app import App
from apps._mod import Mod
from apps._settings import Setting, Settings_Manager
from cmd_app_common import (
    APP_MANAGE_ACTION_LEVELS,
    PAGE_SIZE,
    STATE_VALUE_SEPARATOR,
    AppManageActionKind as AppManageActionKind,
    AppManageLockActionKind,
    AppManagementLock,
    AppManageMode as AppManageMode,
    AppManageState as AppManageState,
    CreateView,
    EditorStatus,
    LandingView,
    ModsView,
    ModUploadRequestMeta,
    RelayVoiceTargetService,
    SettingChoicesView,
    SettingsView,
    allows_modal_entry,
    app_override_channels,
    cached_guild_channel,
    coerce_status,
    encode_state_value,
    error_status,
    manager_default_chat_channels,
    page_for_item_index,
    parse_optional_index,
    recent_value_at as _setting_recent_value_at,
    setting_can_edit as _setting_can_edit,
    setting_display_value as _setting_display_value,
    setting_requires_choice_browser,
)

log: Logger = logging.getLogger(__name__)

_APP_MANAGE_PREFIX = "app-manage:"
_APP_MANAGE_LOCK_PREFIX = "app-manage-lock:"
_APP_SETTING_MODAL_PREFIX = "app-setting:"
_APP_CREATE_MODAL_PREFIX = "app-create:"
_APP_CREATE_SATISFACTORY_MODAL_PREFIX = "app-create-satisfactory:"
_APP_SETTING_VALUE_FIELD_ID = "value"
_APP_CREATE_INSTANCE_KEY_FIELD_ID = "instance_key"
_APP_CREATE_FRIENDLY_NAME_FIELD_ID = "friendly_name"
_APP_CREATE_SUBFOLDER_FIELD_ID = "subfolder"
_APP_CREATE_PORT_FIELD_ID = "port"
_APP_CREATE_SERVER_LOG_FILE_FIELD_ID = "server_log_file"
_APP_CREATE_ADMIN_PASSWORD_FIELD_ID = "admin_password"
_MOD_UPLOAD_TTL: timedelta = timedelta(minutes=10)
_INTERACTION_RESPONSE_TTL: timedelta = timedelta(minutes=15)
def _build_create_modal_schema(
    *,
    require_admin_password: bool,
    include_server_log_file: bool,
) -> ModalSchema:
    fields: list[ModalTextField] = [
        ModalTextField(
            id=_APP_CREATE_INSTANCE_KEY_FIELD_ID,
            label="Instance Key",
            style=hikari.TextInputStyle.SHORT,
            required=True,
            max_length=80,
        ),
        ModalTextField(
            id=_APP_CREATE_FRIENDLY_NAME_FIELD_ID,
            label="Friendly Name",
            style=hikari.TextInputStyle.SHORT,
            required=True,
            max_length=100,
        ),
        ModalTextField(
            id=_APP_CREATE_SUBFOLDER_FIELD_ID,
            label="DIR_APP Subfolder",
            style=hikari.TextInputStyle.SHORT,
            required=True,
            max_length=200,
        ),
        ModalTextField(
            id=_APP_CREATE_PORT_FIELD_ID,
            label="Port",
            style=hikari.TextInputStyle.SHORT,
            required=False,
            max_length=20,
        ),
    ]
    if include_server_log_file:
        fields.append(
            ModalTextField(
                id=_APP_CREATE_SERVER_LOG_FILE_FIELD_ID,
                label="Server Log File",
                style=hikari.TextInputStyle.SHORT,
                required=False,
                max_length=200,
            )
        )
    if require_admin_password:
        fields.append(
            ModalTextField(
                id=_APP_CREATE_ADMIN_PASSWORD_FIELD_ID,
                label="Admin Password",
                style=hikari.TextInputStyle.SHORT,
                required=True,
                max_length=200,
            )
        )
    return ModalSchema(fields)


def _parse_optional_port(raw: str) -> int | None:
    value: str = raw.strip()
    if not value:
        return None
    if not value.isdecimal():
        raise ValueError("Port must be a whole number.")
    port: int = int(value)
    if port <= 0 or port > 65535:
        raise ValueError("Port must be between 1 and 65535.")
    return port


def _state_value(state: AppManageState) -> str:
    return encode_state_value(state.mode.value, state.app_name, state.selected_page_slot, state.selected_setting_index)


def _state_from_value(raw: str | None, page: int) -> AppManageState | None:
    if raw is None:
        return AppManageState(mode=AppManageMode.LANDING, page=page)

    parts = raw.split(STATE_VALUE_SEPARATOR)
    # Legacy buttons can omit selection fields or carry a fifth relay-state field.
    if not 2 <= len(parts) <= 5:
        return None
    try:
        mode = AppManageMode(parts[0])
        selected_page_slot = parse_optional_index(parts[2]) if len(parts) > 2 else None
        selected_setting_index = parse_optional_index(parts[3]) if len(parts) > 3 else None
    except ValueError:
        return None

    state = AppManageState(
        mode=mode,
        app_name=parts[1] or None,
        page=page,
        selected_page_slot=selected_page_slot,
        selected_setting_index=selected_setting_index,
    )
    if (
        state.mode
        in {
            AppManageMode.HOME,
            AppManageMode.MODS,
            AppManageMode.SETTINGS,
            AppManageMode.SETTING_CHOICES,
        }
        and state.app_name is None
    ):
        return None
    if state.mode is AppManageMode.SETTING_CHOICES and state.selected_setting_index is None:
        return None
    return state


async def _send_public_action_notice(
    bot: hikari.GatewayBot,
    interaction: hikari.ComponentInteraction | hikari.ModalInteraction,
    message: str,
) -> None:
    await bot.rest.create_message(interaction.channel_id, message)


def _public_setting_update_text(
    *,
    actor_user_id: int,
    app: App,
    setting: Setting,
) -> str:
    if app.settings is None:
        raise _errors.UnsupportedSettings(f"{app.friendly} does not support settings")
    if setting.redact_value:
        return f"<@{actor_user_id}> updated {app.friendly} `{setting.label}`."
    return (
        f"<@{actor_user_id}> set {app.friendly} `{setting.label}` to "
        f"`{_setting_display_value(setting, settings_manager=app.settings, actor_user_id=actor_user_id)}`."
    )


def _setting_current_input_value(
    setting: Setting,
    *,
    acl: Access_Control,
    settings_manager: Settings_Manager,
    actor_user_id: int,
) -> str:
    if setting.do_hide is not None and not acl.can(actor_user_id, setting.do_hide):
        return ""
    return settings_manager.current_input_value(setting, actor_user_id)


def _page_for_setting_key(settings: Sequence[Setting], setting_key: str | None) -> int:
    if setting_key is None:
        return 0
    for index, setting in enumerate(settings):
        if setting.key == setting_key:
            return page_for_item_index(index)
    return 0


def _page_for_setting_choice(
    setting: Setting,
    *,
    settings_manager: Settings_Manager,
    actor_user_id: int,
) -> int:
    if setting.redact_value:
        return 0
    choice_label = setting.spec.choice_label_for_value(settings_manager.value_for(setting, actor_user_id))
    if choice_label is None:
        return 0
    for index, (label, _) in enumerate(setting.choice_items()):
        if label == choice_label:
            return page_for_item_index(index)
    return 0


class AppManageService:
    def __init__(self) -> None:
        self._action_codec = PagedActionCodec(AppManageActionKind)
        self._lock_action_codec = PagedActionCodec(AppManageLockActionKind)
        self._editor = Editor(
            prefix=startup_editor_prefix(_APP_MANAGE_PREFIX),
            on_action=self._on_editor_action,
            authoriser=self._authorise_editor_action,
        )
        self._lock_editor = Editor(
            prefix=startup_editor_prefix(_APP_MANAGE_LOCK_PREFIX),
            on_action=self._on_lock_action,
            authoriser=self._authorise_lock_action,
        )
        self._setting_modal = ModalKit(
            prefix=startup_editor_prefix(_APP_SETTING_MODAL_PREFIX),
            schema=ModalSchema(
                [
                    ModalTextField(
                        id=_APP_SETTING_VALUE_FIELD_ID,
                        label="Value",
                        style=hikari.TextInputStyle.PARAGRAPH,
                        required=True,
                        max_length=2000,
                    )
                ]
            ),
        )
        self._create_modal = ModalKit(
            prefix=startup_editor_prefix(_APP_CREATE_MODAL_PREFIX),
            schema=_build_create_modal_schema(
                require_admin_password=False,
                include_server_log_file=True,
            ),
        )
        self._create_satisfactory_modal = ModalKit(
            prefix=startup_editor_prefix(_APP_CREATE_SATISFACTORY_MODAL_PREFIX),
            schema=_build_create_modal_schema(
                require_admin_password=True,
                include_server_log_file=False,
            ),
        )
        self._app_locks: dict[hikari.Snowflake, AppManagementLock] = {}
        self._voice_target_service: RelayVoiceTargetService | None = None

    def set_voice_target_service(self, voice_target_service: RelayVoiceTargetService | None) -> None:
        self._voice_target_service = voice_target_service

    @staticmethod
    def _interaction_message_id(interaction: hikari.ComponentInteraction) -> hikari.Snowflake | None:
        return AppManageService._response_message_id(interaction.message)

    @staticmethod
    def _response_message_id(response: object) -> hikari.Snowflake | None:
        if isinstance(response, hikari.Message):
            return response.id
        candidate = getattr(response, "id", None)
        if candidate is None:
            candidate = response
        if not isinstance(candidate, (int, str, hikari.Snowflake)):
            return None
        try:
            return hikari.Snowflake(candidate)
        except TypeError, ValueError:
            return None

    @staticmethod
    def _ensure_aware_datetime(value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value

    @staticmethod
    async def _resolve_channel(
        *,
        bot: hikari.GatewayBot,
        channel_id: hikari.Snowflakeish,
    ) -> hikari.PartialChannel | None:
        channel_snowflake = hikari.Snowflake(channel_id)
        channel = cached_guild_channel(bot, channel_snowflake)
        if channel is None:
            try:
                channel = await bot.rest.fetch_channel(channel_snowflake)
            except hikari.NotFoundError:
                return None
            except Exception:
                log.exception("Failed to resolve relay editor channel %s", int(channel_snowflake))
                return None
        if isinstance(channel, hikari.TextableChannel):
            DC_Relay._channel_objects[channel_snowflake] = channel
        return channel

    @classmethod
    async def _resolve_channel_guild_id(
        cls,
        *,
        bot: hikari.GatewayBot,
        channel_id: hikari.Snowflakeish,
    ) -> hikari.Snowflake | None:
        channel = await cls._resolve_channel(bot=bot, channel_id=channel_id)
        return channel.guild_id if isinstance(channel, hikari.GuildChannel) else None

    @classmethod
    async def _configured_relay_channel_for_guild(
        cls,
        *,
        bot: hikari.GatewayBot,
        channel_ids: Sequence[hikari.Snowflakeish],
        guild_id: hikari.Snowflakeish,
    ) -> hikari.Snowflake | None:
        target_guild_id = hikari.Snowflake(guild_id)
        for channel_id in channel_ids:
            channel_guild_id = await cls._resolve_channel_guild_id(bot=bot, channel_id=channel_id)
            if channel_guild_id == target_guild_id:
                return hikari.Snowflake(channel_id)
        return None

    @classmethod
    async def _configured_app_relay_channel_for_guild(
        cls,
        *,
        bot: hikari.GatewayBot,
        app: App,
        guild_id: hikari.Snowflakeish,
    ) -> hikari.Snowflake | None:
        return await cls._configured_relay_channel_for_guild(
            bot=bot,
            channel_ids=app.chat_channels,
            guild_id=guild_id,
        )

    @classmethod
    async def _configured_app_relay_override_channel_for_guild(
        cls,
        *,
        bot: hikari.GatewayBot,
        app: App,
        guild_id: hikari.Snowflakeish,
    ) -> hikari.Snowflake | None:
        return await cls._configured_relay_channel_for_guild(
            bot=bot,
            channel_ids=app_override_channels(app),
            guild_id=guild_id,
        )

    @classmethod
    async def _configured_default_relay_channel_for_guild(
        cls,
        *,
        bot: hikari.GatewayBot,
        manager: App_Manager,
        guild_id: hikari.Snowflakeish,
    ) -> hikari.Snowflake | None:
        return await cls._configured_relay_channel_for_guild(
            bot=bot,
            channel_ids=manager_default_chat_channels(manager),
            guild_id=guild_id,
        )

    @classmethod
    async def _next_relay_channels_for_guild(
        cls,
        *,
        bot: hikari.GatewayBot,
        channel_ids: Sequence[hikari.Snowflakeish],
        guild_id: hikari.Snowflakeish,
        selected_channel_id: hikari.Snowflakeish | None,
    ) -> tuple[hikari.Snowflake, ...]:
        target_guild_id = hikari.Snowflake(guild_id)
        next_channels: list[hikari.Snowflake] = []
        seen_channels: set[int] = set()

        for channel_id in channel_ids:
            existing_channel_id = hikari.Snowflake(channel_id)
            channel_guild_id = await cls._resolve_channel_guild_id(bot=bot, channel_id=existing_channel_id)
            if channel_guild_id == target_guild_id:
                continue
            channel_key = int(existing_channel_id)
            if channel_key in seen_channels:
                continue
            next_channels.append(existing_channel_id)
            seen_channels.add(channel_key)

        if selected_channel_id is not None:
            resolved_channel_id = hikari.Snowflake(selected_channel_id)
            channel_key = int(resolved_channel_id)
            if channel_key not in seen_channels:
                next_channels.append(resolved_channel_id)

        return tuple(next_channels)

    @classmethod
    async def _next_app_relay_channels_for_guild(
        cls,
        *,
        bot: hikari.GatewayBot,
        app: App,
        guild_id: hikari.Snowflakeish,
        selected_channel_id: hikari.Snowflakeish | None,
    ) -> tuple[hikari.Snowflake, ...]:
        return await cls._next_relay_channels_for_guild(
            bot=bot,
            channel_ids=app_override_channels(app),
            guild_id=guild_id,
            selected_channel_id=selected_channel_id,
        )

    @classmethod
    async def _next_default_relay_channels_for_guild(
        cls,
        *,
        bot: hikari.GatewayBot,
        manager: App_Manager,
        guild_id: hikari.Snowflakeish,
        selected_channel_id: hikari.Snowflakeish | None,
    ) -> tuple[hikari.Snowflake, ...]:
        return await cls._next_relay_channels_for_guild(
            bot=bot,
            channel_ids=manager_default_chat_channels(manager),
            guild_id=guild_id,
            selected_channel_id=selected_channel_id,
        )

    def _sync_voice_target_to_relay_channel(
        self,
        *,
        guild_id: hikari.Snowflakeish,
        relay_text_channel_id: hikari.Snowflakeish,
        voice_channel_id: hikari.Snowflakeish | None = None,
        expected_primary_tts_channel: hikari.Snowflakeish | None = None,
        require_existing_relay_tts: bool = False,
    ) -> None:
        voice_target_service = self._voice_target_service
        if voice_target_service is None:
            return

        current_target = voice_target_service.voice_target(guild_id)
        if current_target is None and voice_channel_id is None:
            return

        existing_target = current_target
        if existing_target is not None:
            if expected_primary_tts_channel is not None and existing_target.primary_tts_channel != hikari.Snowflake(
                expected_primary_tts_channel
            ):
                return
            if require_existing_relay_tts and not existing_target.relay_tts_enabled:
                return
        if voice_channel_id is not None:
            resolved_voice_channel_id = hikari.Snowflake(voice_channel_id)
        else:
            if existing_target is None:
                return
            resolved_voice_channel_id = existing_target.voice_channel
        secondary_tts_channel = existing_target.secondary_tts_channel if existing_target is not None else None
        secondary_tts_listen_enabled = (
            existing_target.secondary_tts_listen_enabled if existing_target is not None else None
        )
        relay_text_channel = hikari.Snowflake(relay_text_channel_id)
        if secondary_tts_channel == relay_text_channel:
            secondary_tts_channel = None
            secondary_tts_listen_enabled = False

        voice_target_service.set_voice_target_config(
            guild_id,
            voice_channel=resolved_voice_channel_id,
            primary_tts_channel=relay_text_channel,
            primary_tts_listen_enabled=existing_target.primary_tts_listen_enabled
            if existing_target is not None
            else True,
            secondary_tts_channel=secondary_tts_channel,
            secondary_tts_listen_enabled=secondary_tts_listen_enabled,
            relay_tts_enabled=(
                True
                if voice_channel_id is not None
                else existing_target.relay_tts_enabled
                if existing_target is not None
                else False
            ),
        )

    async def _open_create_modal(
        self,
        *,
        interaction: hikari.ComponentInteraction,
        actor_user_id: int,
        state: AppManageState,
    ) -> None:
        if state.app_name is None:
            raise ValueError("Create modal requires a selected app scope.")
        modal = self._create_satisfactory_modal if state.app_name == "satisfactory" else self._create_modal
        values = {
            _APP_CREATE_INSTANCE_KEY_FIELD_ID: "",
            _APP_CREATE_FRIENDLY_NAME_FIELD_ID: "",
            _APP_CREATE_SUBFOLDER_FIELD_ID: "",
            _APP_CREATE_PORT_FIELD_ID: "",
            _APP_CREATE_SERVER_LOG_FILE_FIELD_ID: "",
        }
        if state.app_name == "satisfactory":
            values[_APP_CREATE_ADMIN_PASSWORD_FIELD_ID] = ""
        await interaction.create_modal_response(
            title=f"Create {state.app_name} Instance",
            custom_id=modal.build_id(
                self._build_state_action(AppManageActionKind.CREATE_INSTANCE, state),
                scope_id=actor_user_id,
                user_id=actor_user_id,
            ),
            components=modal.rows(values),
        )

    def _now(self) -> datetime:
        return self._ensure_aware_datetime(self._editor.clock())

    def _lock_deadline(self, now: datetime) -> datetime:
        timeout = self._editor.timeout
        if timeout is None:
            return now + timedelta(days=3650)
        return now + timeout

    def _prune_app_locks(self, *, now: datetime | None = None) -> None:
        current_time = self._now() if now is None else now
        stale_message_ids = [
            message_id
            for message_id in self._app_locks
            if self._editor.session_store.get_session_deadline(message_id, now=current_time) is None
        ]
        for message_id in stale_message_ids:
            self._app_locks.pop(message_id, None)

    def _touch_app_lock(
        self,
        *,
        message_id: hikari.Snowflake,
        user_id: hikari.Snowflakeish,
        app_name: str,
        channel_id: hikari.Snowflakeish | None = None,
        guild_id: hikari.Snowflakeish | None = None,
        application_id: hikari.Snowflakeish | None = None,
        interaction_token: str | None = None,
        response_expires_at: datetime | None = None,
        now: datetime | None = None,
    ) -> None:
        current_time = self._now() if now is None else now
        existing_lock = self._app_locks.get(message_id)
        self._editor.session_store.set_session_deadline(message_id, self._lock_deadline(current_time))
        self._app_locks[message_id] = AppManagementLock(
            message_id=message_id,
            user_id=hikari.Snowflake(user_id),
            app_name=app_name,
            channel_id=(
                hikari.Snowflake(channel_id)
                if channel_id is not None
                else existing_lock.channel_id
                if existing_lock is not None
                else None
            ),
            guild_id=(
                hikari.Snowflake(guild_id)
                if guild_id is not None
                else existing_lock.guild_id
                if existing_lock is not None
                else None
            ),
            application_id=(
                hikari.Snowflake(application_id)
                if application_id is not None
                else existing_lock.application_id
                if existing_lock is not None
                else None
            ),
            interaction_token=(
                interaction_token
                if interaction_token is not None
                else existing_lock.interaction_token
                if existing_lock is not None
                else None
            ),
            response_expires_at=(
                self._ensure_aware_datetime(response_expires_at)
                if response_expires_at is not None
                else existing_lock.response_expires_at
                if existing_lock is not None
                else None
            ),
        )

    def _release_app_lock(self, *, message_id: hikari.Snowflakeish) -> None:
        lock_message_id = hikari.Snowflake(message_id)
        self._app_locks.pop(lock_message_id, None)
        self._editor.session_store.clear_session_deadline(lock_message_id)

    def _find_app_lock(
        self,
        *,
        app_name: str,
        exclude_message_id: hikari.Snowflake | None = None,
        now: datetime | None = None,
    ) -> AppManagementLock | None:
        current_time = self._now() if now is None else now
        self._prune_app_locks(now=current_time)
        for lock in self._app_locks.values():
            if lock.app_name != app_name:
                continue
            if exclude_message_id is not None and lock.message_id == exclude_message_id:
                continue
            return lock
        return None

    def start_lock_reason(self, app: App) -> str | None:
        """An open editor does not block starts. Admission is handled by the manager."""
        del app
        return None

    def start_lock(self, app: App) -> AppManagementLock | None:
        return self._find_app_lock(app_name=app.name)

    def build_start_lock_response(
        self,
        *,
        actor_user_id: int,
        locale: hikari.Locale,
        app: App,
        lock: AppManagementLock,
    ) -> tuple[str, list[hikari.api.MessageActionRowBuilder], bool]:
        can_force_close = lock.can_force_close(now=self._now())
        lines = [
            f"{app.friendly} is currently being managed and cannot be started.",
            f"Manager: <@{int(lock.user_id)}>",
            f"Location: {lock.location_text()}",
        ]
        editor_ctx = self._lock_editor.context(
            scope_id=actor_user_id,
            user_id=actor_user_id,
            locale=locale,
        )
        layout = EditorLayout(editor_ctx)
        layout.add_buttons(
            EditorButton(
                self._build_lock_action(
                    AppManageLockActionKind.FORCE_INVALIDATE,
                    lock.message_id,
                ),
                "Force Invalidate",
                style=hikari.ButtonStyle.DANGER,
            )
        )
        return "\n".join(lines), layout.build(), can_force_close

    def manage_lock_reason(
        self,
        app: App,
        *,
        message_id: hikari.Snowflake | None = None,
    ) -> str | None:
        """Editor sessions track ownership without excluding other operators."""
        del app, message_id
        return None

    async def open_editor(
        self,
        *,
        ctx: lightbulb.Context,
        acl: Access_Control,
        manager: App_Manager,
        initial_app: App | None = None,
        initial_mode: AppManageMode = AppManageMode.HOME,
        status: EditorStatus | str | None = None,
    ) -> None:
        resolved_status = coerce_status(status)
        if initial_app is None:
            state = AppManageState(mode=AppManageMode.LANDING, page=0)
            if resolved_status is None:
                resolved_status = EditorStatus(text="Choose an app below.")
        else:
            state = AppManageState(mode=initial_mode, app_name=initial_app.name, page=0)
            if resolved_status is None:
                if initial_mode is AppManageMode.MODS:
                    resolved_status = EditorStatus(text=f"Opened mods for {initial_app.friendly}.")
                elif initial_mode is AppManageMode.SETTINGS:
                    resolved_status = EditorStatus(text=f"Opened settings for {initial_app.friendly}.")
                else:
                    resolved_status = EditorStatus(text=f"Opened {initial_app.friendly}.")
        status_text = resolved_status.text
        locale = self._editor.resolve_locale(ctx.interaction)
        embed, components = self._render_editor(
            actor_user_id=int(ctx.user.id),
            locale=locale,
            acl=acl,
            manager=manager,
            state=state,
            status=resolved_status,
            current_guild_id=ctx.interaction.guild_id,
        )
        if embed is None:
            response = await ctx.respond(
                status_text,
                components=components,
                flags=hikari.MessageFlag.EPHEMERAL,
            )
        else:
            response = await ctx.respond(
                status_text,
                embed=embed,
                components=components,
                flags=hikari.MessageFlag.EPHEMERAL,
            )
        if initial_app is None:
            return
        message_id = self._response_message_id(response)
        if message_id is None:
            try:
                message_id = hikari.Snowflake((await ctx.interaction.fetch_initial_response()).id)
            except Exception:
                log.exception("App.Manage.OpenLock")
                return
        self._touch_app_lock(
            message_id=message_id,
            user_id=ctx.user.id,
            app_name=initial_app.name,
            channel_id=ctx.interaction.channel_id,
            guild_id=ctx.interaction.guild_id,
            application_id=ctx.interaction.application_id,
            interaction_token=ctx.interaction.token,
            response_expires_at=self._now() + _INTERACTION_RESPONSE_TTL,
        )

    async def route_component(
        self,
        interaction: hikari.ComponentInteraction,
        *,
        bot: hikari.GatewayBot,
        acl: Access_Control,
        manager: App_Manager,
    ) -> bool:
        self._prune_app_locks()
        return await self._lock_editor.route(
            interaction, bot=bot, acl=acl, manager=manager
        ) or await self._editor.route(interaction, bot=bot, acl=acl, manager=manager)

    async def route_modal(
        self,
        interaction: hikari.ModalInteraction,
        *,
        bot: hikari.GatewayBot,
        acl: Access_Control,
        manager: App_Manager,
    ) -> bool:
        self._prune_app_locks()
        if await self._setting_modal.route(
            interaction,
            on_submit=self._on_modal_submit,
            authoriser=self._authorise_setting_modal_submit,
            unauthorised_message="You are not authorised to use this app settings editor.",
            invalid_message="App setting input is invalid.",
            bot=bot,
            acl=acl,
            manager=manager,
        ):
            return True
        return await self._create_modal.route(
            interaction,
            on_submit=self._on_modal_submit,
            authoriser=self._authorise_create_modal_submit,
            unauthorised_message="Sudo access is required to create app instances.",
            invalid_message="App instance input is invalid.",
            bot=bot,
            acl=acl,
            manager=manager,
        ) or await self._create_satisfactory_modal.route(
            interaction,
            on_submit=self._on_modal_submit,
            authoriser=self._authorise_create_modal_submit,
            unauthorised_message="Sudo access is required to create app instances.",
            invalid_message="App instance input is invalid.",
            bot=bot,
            acl=acl,
            manager=manager,
        )

    async def route_message(
        self,
        message: hikari.Message,
        *,
        bot: hikari.GatewayBot,
        acl: Access_Control,
        manager: App_Manager,
    ) -> bool:
        self._prune_app_locks()
        upload = self._editor.consume_file_upload(message)
        if upload is None:
            return False
        await self._consume_mod_upload(upload=upload, bot=bot, acl=acl, manager=manager)
        return True

    def _clear_pending_upload_request(
        self,
        *,
        channel_id: hikari.Snowflakeish | None,
        user_id: hikari.Snowflakeish,
    ) -> None:
        if channel_id is None:
            return
        self._editor.cancel_file_request(channel_id=channel_id, user_id=user_id)

    async def _authorise_editor_action(self, req: EditorRequest, deps: Mapping[str, object]) -> bool:
        acl = self._require_acl(deps)
        manager = self._require_manager(deps)
        action = self._action_codec.parse(req.action)
        if action is None:
            return False

        required_level = APP_MANAGE_ACTION_LEVELS.get(action.kind)
        if required_level is None:
            return False
        if action.kind is AppManageActionKind.SAVE_SETTINGS:
            state = _state_from_value(action.value, action.page)
            if state is None or state.app_name is None:
                return False
            try:
                app = manager.get(state.app_name)
            except ValueError:
                return False
            required_level = app.settings_save_level(int(req.user_id))
        return acl.can(int(req.user_id), required_level)

    async def _authorise_setting_modal_submit(self, req: ModalRequest, deps: Mapping[str, object]) -> bool:
        acl = self._require_acl(deps)
        return acl.can(int(req.user_id), Access_Control.LvL.user)

    async def _authorise_lock_action(self, req: EditorRequest, deps: Mapping[str, object]) -> bool:
        acl = self._require_acl(deps)
        action = self._lock_action_codec.parse(req.action)
        return (
            action is not None
            and action.kind is AppManageLockActionKind.FORCE_INVALIDATE
            and acl.can(int(req.user_id), Access_Control.LvL.sudo)
        )

    async def _authorise_create_modal_submit(self, req: ModalRequest, deps: Mapping[str, object]) -> bool:
        acl = self._require_acl(deps)
        return acl.can(int(req.user_id), APP_MANAGE_ACTION_LEVELS[AppManageActionKind.CREATE_INSTANCE])

    async def _on_lock_action(self, req: EditorRequest, deps: Mapping[str, object]) -> EditorResponse:
        bot = self._require_bot(deps)
        action = self._lock_action_codec.parse(req.action)
        if action is None or action.kind is not AppManageLockActionKind.FORCE_INVALIDATE:
            return EditorResponse.ephemeral("Unknown app manager lock action.")
        if action.value is None or not action.value.isdecimal():
            return EditorResponse.ephemeral("App manager lock is invalid.")
        lock_message_id = hikari.Snowflake(action.value)
        lock = self._app_locks.get(lock_message_id)
        if lock is None:
            return EditorResponse.update("That app manager lock is no longer active.", components=[])

        closed = await self._force_invalidate_lock(
            bot=bot,
            lock=lock,
            actor_user_id=int(req.user_id),
        )
        status = (
            f"Force-invalidated the manager for `{lock.app_name}`. The old manager message was closed."
            if closed
            else f"Force-invalidated the manager for `{lock.app_name}`. The old manager message could not be closed."
        )
        return EditorResponse.update(status, components=[])

    async def _on_editor_action(self, req: EditorRequest, deps: Mapping[str, object]) -> EditorResponse | None:
        manager = self._require_manager(deps)
        acl = self._require_acl(deps)
        bot = self._require_bot(deps)
        action = self._action_codec.parse(req.action)
        if action is None:
            return EditorResponse.ephemeral("Unknown app manager action.")

        state = _state_from_value(action.value, action.page)
        if state is None:
            return EditorResponse.ephemeral("App manager state is invalid.")

        kind = action.kind
        match kind:
            case (
                AppManageActionKind.CLOSE
                | AppManageActionKind.PAGE
                | AppManageActionKind.REFRESH
                | AppManageActionKind.OPEN_APP
                | AppManageActionKind.BACK_LANDING
            ):
                return await self._on_navigation_action(req=req, kind=kind, state=state, manager=manager, acl=acl)
            case (
                AppManageActionKind.OPEN_CREATE
                | AppManageActionKind.SELECT_CREATE_SCOPE
                | AppManageActionKind.OPEN_CREATE_MODAL
            ):
                return await self._on_create_action(req=req, kind=kind, state=state, manager=manager, acl=acl)
            case (
                AppManageActionKind.OPEN_RELAY
                | AppManageActionKind.SAVE_RELAY_CHANNEL
                | AppManageActionKind.SAVE_RELAY_VOICE_CHANNEL
                | AppManageActionKind.CLEAR_RELAY_CHANNEL
                | AppManageActionKind.TOGGLE_RELAY_ADVANCEMENTS
            ):
                return await self._on_relay_action(
                    req=req,
                    kind=kind,
                    state=state,
                    manager=manager,
                    acl=acl,
                    bot=bot,
                )
            case _:
                pass

        if state.app_name is None:
            return EditorResponse.ephemeral("Choose an app first.")

        try:
            app = manager.get(state.app_name)
        except ValueError as xcp:
            return EditorResponse.ephemeral(str(xcp))
        message_id = self._interaction_message_id(req.interaction)
        if message_id is not None:
            self._touch_app_lock(message_id=message_id, user_id=req.user_id, app_name=app.name)

        match kind:
            case (
                AppManageActionKind.BACK_HOME
                | AppManageActionKind.BACK_SETTINGS
                | AppManageActionKind.OPEN_MODS
                | AppManageActionKind.OPEN_SETTINGS
            ):
                return await self._on_app_navigation_action(
                    req=req, kind=kind, state=state, manager=manager, acl=acl, app=app
                )
            case _:
                pass

        if state.is_home:
            return await self._on_home_action(req=req, kind=kind, state=state, manager=manager, acl=acl, app=app)
        if state.is_settings or state.is_setting_choices:
            return await self._on_settings_action(
                req=req,
                kind=kind,
                state=state,
                manager=manager,
                acl=acl,
                bot=bot,
                app=app,
            )
        if state.is_mods:
            return await self._on_mods_action(req=req, kind=kind, state=state, manager=manager, acl=acl, app=app)
        return EditorResponse.ephemeral("Unsupported app manager state.")

    def _action_response(
        self,
        *,
        req: EditorRequest,
        acl: Access_Control,
        manager: App_Manager,
        state: AppManageState,
        status: EditorStatus | str,
    ) -> EditorResponse:
        return self._build_editor_response(
            actor_user_id=int(req.user_id),
            locale=req.locale,
            acl=acl,
            manager=manager,
            state=state,
            status=status,
            current_guild_id=req.interaction.guild_id,
        )

    async def _on_navigation_action(
        self,
        *,
        req: EditorRequest,
        kind: AppManageActionKind,
        state: AppManageState,
        manager: App_Manager,
        acl: Access_Control,
    ) -> EditorResponse | None:
        actor_user_id = int(req.user_id)
        message_id = self._interaction_message_id(req.interaction)

        if kind is AppManageActionKind.CLOSE:
            self._clear_pending_upload_request(
                channel_id=req.interaction.channel_id,
                user_id=req.user_id,
            )
            if message_id is not None:
                self._release_app_lock(message_id=message_id)
            return EditorResponse.close("App manager closed.")

        if kind is AppManageActionKind.PAGE:
            return self._action_response(req=req, acl=acl, manager=manager, state=state, status="Page updated.")

        if kind is AppManageActionKind.REFRESH:
            if state.is_mods and state.app_name is not None:
                try:
                    app = manager.get(state.app_name)
                except ValueError as xcp:
                    return EditorResponse.ephemeral(str(xcp))
                if message_id is not None:
                    self._touch_app_lock(message_id=message_id, user_id=req.user_id, app_name=app.name)
                reason = self.manage_lock_reason(app, message_id=message_id)
                if reason is not None:
                    return self._action_response(
                        req=req,
                        acl=acl,
                        manager=manager,
                        state=AppManageState(mode=AppManageMode.MODS, page=state.page, app_name=app.name),
                        status=error_status(f"Error: {reason}"),
                    )
                if app.mods is None:
                    return EditorResponse.ephemeral(f"{app.friendly} does not support mods.")
                try:
                    await refresh_mod_index(app.has_mod_manager)
                except Exception as xcp:
                    return self._action_response(
                        req=req,
                        acl=acl,
                        manager=manager,
                        state=AppManageState(mode=AppManageMode.MODS, page=state.page, app_name=app.name),
                        status=error_status(f"Error: mod refresh failed for `{app.friendly}`: {xcp}"),
                    )
                return self._action_response(
                    req=req,
                    acl=acl,
                    manager=manager,
                    state=AppManageState(mode=AppManageMode.MODS, page=state.page, app_name=app.name),
                    status=f"{app.friendly} mod index refreshed.",
                )
            if (state.is_settings or state.is_setting_choices) and state.app_name is not None:
                try:
                    app = manager.get(state.app_name)
                except ValueError as xcp:
                    return EditorResponse.ephemeral(str(xcp))
                if app.settings is None:
                    return EditorResponse.ephemeral(f"{app.friendly} does not support settings.")
                try:
                    app.settings.load(actor_user_id)
                except Exception as xcp:
                    return self._action_response(
                        req=req,
                        acl=acl,
                        manager=manager,
                        state=state,
                        status=error_status(f"Error: settings reload failed for `{app.friendly}`: {xcp}"),
                    )

                next_state = state
                if state.is_setting_choices:
                    selected_setting = self._selected_setting(app=app, state=state)
                    if selected_setting is None:
                        next_state = AppManageState(mode=AppManageMode.SETTINGS, page=0, app_name=app.name)
                    else:
                        next_state = self._state_for_setting(
                            app=app,
                            setting=selected_setting,
                            mode=AppManageMode.SETTING_CHOICES,
                            page=state.page,
                        )
                return self._action_response(
                    req=req,
                    acl=acl,
                    manager=manager,
                    state=next_state,
                    status=f"{app.friendly} settings reloaded from disk.",
                )
            return self._action_response(
                req=req,
                acl=acl,
                manager=manager,
                state=state,
                status="App manager refreshed.",
            )

        if kind is AppManageActionKind.OPEN_APP:
            if state.mode is not AppManageMode.LANDING:
                return EditorResponse.ephemeral("This editor is already locked to an app.")
            if not req.values:
                return EditorResponse.ephemeral("Choose an app first.")
            try:
                target_app = manager.get(req.values[0])
            except ValueError as xcp:
                return EditorResponse.ephemeral(str(xcp))
            reason = self.manage_lock_reason(target_app, message_id=message_id)
            if reason is not None:
                return EditorResponse.ephemeral(reason)
            if message_id is None:
                return EditorResponse.ephemeral("App manager message is unavailable.")
            self._touch_app_lock(message_id=message_id, user_id=req.user_id, app_name=target_app.name)
            return self._action_response(
                req=req,
                acl=acl,
                manager=manager,
                state=AppManageState(mode=AppManageMode.HOME, app_name=target_app.name, page=state.page),
                status=f"Opened {target_app.friendly}.",
            )

        if kind is AppManageActionKind.BACK_LANDING:
            return self._action_response(
                req=req,
                acl=acl,
                manager=manager,
                state=AppManageState(mode=AppManageMode.LANDING, page=state.page),
                status="Returned to app list.",
            )

        return EditorResponse.ephemeral("Unsupported app manager action.")

    async def _on_create_action(
        self,
        *,
        req: EditorRequest,
        kind: AppManageActionKind,
        state: AppManageState,
        manager: App_Manager,
        acl: Access_Control,
    ) -> EditorResponse | None:
        actor_user_id = int(req.user_id)

        if kind is AppManageActionKind.OPEN_CREATE:
            if state.mode is not AppManageMode.LANDING:
                return EditorResponse.ephemeral("App creation is only available from the landing page.")
            return self._action_response(
                req=req,
                acl=acl,
                manager=manager,
                state=AppManageState(mode=AppManageMode.CREATE, page=0),
                status="Opened app instance creator.",
            )

        if kind is AppManageActionKind.SELECT_CREATE_SCOPE:
            if not state.is_create:
                return EditorResponse.ephemeral("App creation is not available here.")
            if not req.values:
                return EditorResponse.ephemeral("Choose an app scope first.")
            selected_scope = req.values[0]
            available_scopes = manager.list_create_scopes()
            if selected_scope not in available_scopes:
                return EditorResponse.ephemeral("Unknown app scope.")
            await self._open_create_modal(
                interaction=req.interaction,
                actor_user_id=actor_user_id,
                state=AppManageState(mode=AppManageMode.CREATE, page=0, app_name=selected_scope),
            )
            return None

        if kind is AppManageActionKind.OPEN_CREATE_MODAL:
            if not state.is_create:
                return EditorResponse.ephemeral("App creation is not available here.")
            if state.app_name is None:
                return EditorResponse.ephemeral("Choose an app scope first.")
            await self._open_create_modal(
                interaction=req.interaction,
                actor_user_id=actor_user_id,
                state=state,
            )
            return None

        return EditorResponse.ephemeral("Unsupported app manager action.")

    async def _on_relay_action(
        self,
        *,
        req: EditorRequest,
        kind: AppManageActionKind,
        state: AppManageState,
        manager: App_Manager,
        acl: Access_Control,
        bot: hikari.GatewayBot,
    ) -> EditorResponse | None:
        current_guild_id = req.interaction.guild_id
        if kind is AppManageActionKind.OPEN_RELAY:
            if state.mode not in {AppManageMode.LANDING, AppManageMode.HOME}:
                return EditorResponse.ephemeral("Relay management is not available here.")
        elif state.mode is not AppManageMode.RELAY:
            return EditorResponse.ephemeral("Relay management is not available here.")

        app = None
        if state.app_name is not None:
            try:
                app = manager.get(state.app_name)
            except ValueError as xcp:
                return EditorResponse.ephemeral(str(xcp))
            if kind is not AppManageActionKind.TOGGLE_RELAY_ADVANCEMENTS and not app.supports_chat_relay:
                return EditorResponse.ephemeral(f"{app.friendly} does not support chat relay.")

        if kind is AppManageActionKind.OPEN_RELAY:
            return self._action_response(
                req=req,
                acl=acl,
                manager=manager,
                state=AppManageState(mode=AppManageMode.RELAY, page=state.page, app_name=state.app_name),
                status="Opened relay manager.",
            )

        if kind is AppManageActionKind.SAVE_RELAY_CHANNEL:
            if not req.values:
                return EditorResponse.ephemeral("Choose a relay channel first.")
            if app is None:
                channel_id = hikari.Snowflake(req.values[0])
                if current_guild_id is None:
                    return EditorResponse.ephemeral("Open this editor in a server to manage relay channels.")
                channel_guild_id = await self._resolve_channel_guild_id(bot=bot, channel_id=channel_id)
                if channel_guild_id != current_guild_id:
                    return EditorResponse.ephemeral("Choose a text channel from this server.")
                previous_channel_id = await self._configured_default_relay_channel_for_guild(
                    bot=bot,
                    manager=manager,
                    guild_id=current_guild_id,
                )
                channel_ids = await self._next_default_relay_channels_for_guild(
                    bot=bot,
                    manager=manager,
                    guild_id=current_guild_id,
                    selected_channel_id=channel_id,
                )
                manager.set_default_chat_channels(channel_ids)
                if previous_channel_id is not None:
                    self._sync_voice_target_to_relay_channel(
                        guild_id=current_guild_id,
                        relay_text_channel_id=channel_id,
                        expected_primary_tts_channel=previous_channel_id,
                        require_existing_relay_tts=True,
                    )
                return self._action_response(
                    req=req,
                    acl=acl,
                    manager=manager,
                    state=state,
                    status=f"Default relay text channel for this guild set to <#{int(channel_id)}>.",
                )
            if current_guild_id is None:
                return EditorResponse.ephemeral("Open this editor in a server to manage relay channels.")
            channel_id = hikari.Snowflake(req.values[0])
            channel_guild_id = await self._resolve_channel_guild_id(bot=bot, channel_id=channel_id)
            if channel_guild_id != current_guild_id:
                return EditorResponse.ephemeral("Choose a text channel from this server.")
            previous_override_channel_id = await self._configured_app_relay_override_channel_for_guild(
                bot=bot,
                app=app,
                guild_id=current_guild_id,
            )
            default_channel_id = await self._configured_default_relay_channel_for_guild(
                bot=bot,
                manager=manager,
                guild_id=current_guild_id,
            )
            selected_override_channel_id = None if channel_id == default_channel_id else channel_id
            channel_ids = await self._next_app_relay_channels_for_guild(
                bot=bot,
                app=app,
                guild_id=current_guild_id,
                selected_channel_id=selected_override_channel_id,
            )
            manager.set_app_chat_channels(app, channel_ids)
            self._sync_voice_target_to_relay_channel(
                guild_id=current_guild_id,
                relay_text_channel_id=channel_id,
            )
            status_text = f"{app.friendly} relay text channel for this guild set to <#{int(channel_id)}>."
            if selected_override_channel_id is None:
                status_text = (
                    f"{app.friendly} already uses the default relay channel for this guild."
                    if previous_override_channel_id is None
                    else f"{app.friendly} relay override cleared for this guild. "
                    "The default relay channel still applies here."
                )
            return self._action_response(req=req, acl=acl, manager=manager, state=state, status=status_text)

        if kind is AppManageActionKind.SAVE_RELAY_VOICE_CHANNEL:
            if app is None:
                if current_guild_id is None:
                    return EditorResponse.ephemeral("Open this editor in a server to manage relay channels.")
                if not req.values:
                    return EditorResponse.ephemeral("Choose a voice channel first.")
                if self._voice_target_service is None:
                    return EditorResponse.ephemeral("Voice relay editing is unavailable on this node.")
                voice_channel_id = hikari.Snowflake(req.values[0])
                voice_channel_guild_id = await self._resolve_channel_guild_id(bot=bot, channel_id=voice_channel_id)
                if voice_channel_guild_id != current_guild_id:
                    return EditorResponse.ephemeral("Choose a voice channel from this server.")
                relay_text_channel_id = await self._configured_default_relay_channel_for_guild(
                    bot=bot,
                    manager=manager,
                    guild_id=current_guild_id,
                )
                if relay_text_channel_id is None:
                    return EditorResponse.ephemeral("Choose this server's default relay text channel first.")
                try:
                    self._sync_voice_target_to_relay_channel(
                        guild_id=current_guild_id,
                        relay_text_channel_id=relay_text_channel_id,
                        voice_channel_id=voice_channel_id,
                    )
                except (LookupError, ValueError) as xcp:
                    return EditorResponse.ephemeral(str(xcp))
                return self._action_response(
                    req=req,
                    acl=acl,
                    manager=manager,
                    state=state,
                    status=f"Default relay voice channel for this guild set to <#{int(voice_channel_id)}>.",
                )
            if current_guild_id is None:
                return EditorResponse.ephemeral("Open this editor in a server to manage relay channels.")
            if not req.values:
                return EditorResponse.ephemeral("Choose a voice channel first.")
            if self._voice_target_service is None:
                return EditorResponse.ephemeral("Voice relay editing is unavailable on this node.")
            voice_channel_id = hikari.Snowflake(req.values[0])
            voice_channel_guild_id = await self._resolve_channel_guild_id(bot=bot, channel_id=voice_channel_id)
            if voice_channel_guild_id != current_guild_id:
                return EditorResponse.ephemeral("Choose a voice channel from this server.")
            relay_text_channel_id = await self._configured_app_relay_channel_for_guild(
                bot=bot,
                app=app,
                guild_id=current_guild_id,
            )
            if relay_text_channel_id is None:
                return EditorResponse.ephemeral("Choose this server's relay text channel first.")
            try:
                self._sync_voice_target_to_relay_channel(
                    guild_id=current_guild_id,
                    relay_text_channel_id=relay_text_channel_id,
                    voice_channel_id=voice_channel_id,
                )
            except (LookupError, ValueError) as xcp:
                return EditorResponse.ephemeral(str(xcp))
            return self._action_response(
                req=req,
                acl=acl,
                manager=manager,
                state=state,
                status=f"Relay voice channel for this guild set to <#{int(voice_channel_id)}>.",
            )

        if kind is AppManageActionKind.CLEAR_RELAY_CHANNEL:
            if app is None:
                if current_guild_id is None:
                    return EditorResponse.ephemeral("Open this editor in a server to manage relay channels.")
                removed_channel_id = await self._configured_default_relay_channel_for_guild(
                    bot=bot,
                    manager=manager,
                    guild_id=current_guild_id,
                )
                channel_ids = await self._next_default_relay_channels_for_guild(
                    bot=bot,
                    manager=manager,
                    guild_id=current_guild_id,
                    selected_channel_id=None,
                )
                manager.set_default_chat_channels(channel_ids)
                status_text = "Default relay text channel removed for this guild."
                if removed_channel_id is None:
                    status_text = "Default relay has no text channel configured for this guild."
                return self._action_response(req=req, acl=acl, manager=manager, state=state, status=status_text)
            if current_guild_id is None:
                return EditorResponse.ephemeral("Open this editor in a server to manage relay channels.")
            removed_channel_id = await self._configured_app_relay_override_channel_for_guild(
                bot=bot,
                app=app,
                guild_id=current_guild_id,
            )
            channel_ids = await self._next_app_relay_channels_for_guild(
                bot=bot,
                app=app,
                guild_id=current_guild_id,
                selected_channel_id=None,
            )
            manager.set_app_chat_channels(app, channel_ids)
            status_text = f"{app.friendly} relay text channel removed for this guild."
            default_channel_id = await self._configured_default_relay_channel_for_guild(
                bot=bot,
                manager=manager,
                guild_id=current_guild_id,
            )
            if removed_channel_id is None:
                status_text = (
                    f"{app.friendly} has no relay override configured for this guild. "
                    "The default relay channel still applies here."
                    if default_channel_id is not None
                    else f"{app.friendly} has no relay text channel configured for this guild."
                )
            elif not channel_ids and default_channel_id is not None:
                status_text = (
                    f"{app.friendly} relay override cleared for this guild. "
                    "The default relay channel still applies here."
                )
            return self._action_response(req=req, acl=acl, manager=manager, state=state, status=status_text)

        if kind is AppManageActionKind.TOGGLE_RELAY_ADVANCEMENTS:
            if app is None:
                return EditorResponse.ephemeral("Relay management is not available here.")
            if not app.supports_relay_advancements:
                return EditorResponse.ephemeral(
                    f"{app.friendly} does not support {app.relay_advancement_term.lower()} relay."
                )
            next_enabled = not bool(app.relay_advancements_enabled)
            manager.set_app_relay_advancements_enabled(app, next_enabled)
            status_text = (
                f"{app.friendly} {app.relay_advancement_term.lower()} relay enabled."
                if next_enabled
                else f"{app.friendly} {app.relay_advancement_term.lower()} relay disabled."
            )
            return self._action_response(req=req, acl=acl, manager=manager, state=state, status=status_text)

        return EditorResponse.ephemeral("Unsupported app manager action.")

    async def _on_app_navigation_action(
        self,
        *,
        req: EditorRequest,
        kind: AppManageActionKind,
        state: AppManageState,
        manager: App_Manager,
        acl: Access_Control,
        app: App,
    ) -> EditorResponse | None:
        if kind is AppManageActionKind.BACK_HOME:
            self._clear_pending_upload_request(
                channel_id=req.interaction.channel_id,
                user_id=req.user_id,
            )
            return self._action_response(
                req=req,
                acl=acl,
                manager=manager,
                state=AppManageState(mode=AppManageMode.HOME, page=state.page, app_name=app.name),
                status=f"Returned to {app.friendly}.",
            )

        if kind is AppManageActionKind.BACK_SETTINGS:
            if app.settings is None:
                return EditorResponse.ephemeral(f"{app.friendly} does not support settings.")
            selected_setting = self._selected_setting(app=app, state=state)
            next_state = (
                self._state_for_setting(app=app, setting=selected_setting)
                if selected_setting is not None
                else AppManageState(mode=AppManageMode.SETTINGS, page=0, app_name=app.name)
            )
            return self._action_response(
                req=req,
                acl=acl,
                manager=manager,
                state=next_state,
                status=f"Returned to settings for {app.friendly}.",
            )

        if kind is AppManageActionKind.OPEN_MODS:
            if app.mods is None:
                return EditorResponse.ephemeral(f"{app.friendly} does not support mods.")
            return self._action_response(
                req=req,
                acl=acl,
                manager=manager,
                state=AppManageState(mode=AppManageMode.MODS, page=0, app_name=app.name),
                status=f"Opened mods for {app.friendly}.",
            )

        if kind is AppManageActionKind.OPEN_SETTINGS:
            if app.settings is None:
                return EditorResponse.ephemeral(f"{app.friendly} does not support settings.")
            return self._action_response(
                req=req,
                acl=acl,
                manager=manager,
                state=AppManageState(mode=AppManageMode.SETTINGS, page=0, app_name=app.name),
                status=f"Opened settings for {app.friendly}.",
            )

        return EditorResponse.ephemeral("Unsupported app manager action.")

    async def _on_home_action(
        self,
        *,
        req: EditorRequest,
        kind: AppManageActionKind,
        state: AppManageState,
        manager: App_Manager,
        acl: Access_Control,
        app: ManagedApp,
    ) -> EditorResponse | None:
        message_id = self._interaction_message_id(req.interaction)

        if kind is AppManageActionKind.TOGGLE_APP:
            reason = self.manage_lock_reason(app, message_id=message_id)
            if reason is not None:
                return self._action_response(
                    req=req,
                    acl=acl,
                    manager=manager,
                    state=state,
                    status=error_status(f"Error: {reason}"),
                )
            next_state = not app.cfg.enabled
            manager.toggle(app.name, next_state)
            return self._action_response(
                req=req,
                acl=acl,
                manager=manager,
                state=state,
                status=f"{app.friendly}: {('Enabled' if next_state else 'Disabled')}.",
            )
        if kind is AppManageActionKind.DOWNLOAD_APP:
            await self._handle_app_download_action(req=req, acl=acl, manager=manager, state=state, app=app)
            return None
        if kind is AppManageActionKind.UPDATE_APP:
            await self._handle_app_update_action(req=req, acl=acl, manager=manager, state=state, app=app)
            return None
        return EditorResponse.ephemeral("Unsupported app manager action.")

    async def _on_settings_action(
        self,
        *,
        req: EditorRequest,
        kind: AppManageActionKind,
        state: AppManageState,
        manager: App_Manager,
        acl: Access_Control,
        bot: hikari.GatewayBot,
        app: App,
    ) -> EditorResponse | None:
        actor_user_id = int(req.user_id)

        if app.settings is None:
            return EditorResponse.ephemeral(f"{app.friendly} does not support settings.")
        settings_view = self._build_settings_view(app=app, state=state, acl=acl, actor_user_id=actor_user_id)
        selected_setting = settings_view.selected_setting
        if selected_setting is None:
            selected_setting = self._selected_setting(app=app, state=state)
        selected_state = (
            self._state_for_setting(app=app, setting=selected_setting)
            if selected_setting is not None
            else AppManageState(
                mode=AppManageMode.SETTINGS,
                page=settings_view.settings.page_state.page,
                app_name=app.name,
            )
        )

        if kind is AppManageActionKind.SELECT_SETTING:
            if not req.values:
                return EditorResponse.ephemeral("Choose a setting first.")
            selected_setting = next(
                (setting for setting in settings_view.settings.visible if setting.key == req.values[0]),
                None,
            )
            if selected_setting is None:
                return EditorResponse.ephemeral("Choose a setting from the current page.")
            return self._action_response(
                req=req,
                acl=acl,
                manager=manager,
                state=self._state_for_setting(
                    app=app,
                    setting=selected_setting,
                    page=settings_view.settings.page_state.page,
                ),
                status=f"Selected {selected_setting.label}.",
            )

        if kind is AppManageActionKind.SAVE_SETTINGS:
            required_level = app.settings_save_level(actor_user_id)
            status: EditorStatus | str
            if not acl.can(actor_user_id, required_level):
                status = f"Error: saving settings for `{app.friendly}` requires {required_level.name.title()} access."
            else:
                try:
                    app.settings.save(actor_user_id)
                except Exception as xcp:
                    status = error_status(f"Error: settings save failed for `{app.friendly}`: {xcp}")
                else:
                    status = f"Saved settings for {app.friendly}."
            next_state = (
                self._state_for_setting(
                    app=app,
                    setting=selected_setting,
                    mode=AppManageMode.SETTING_CHOICES if state.is_setting_choices else AppManageMode.SETTINGS,
                    page=state.page if state.is_setting_choices else None,
                )
                if selected_setting is not None
                else selected_state
            )
            return self._action_response(req=req, acl=acl, manager=manager, state=next_state, status=status)

        if kind not in {
            AppManageActionKind.UPDATE_SETTING,
            AppManageActionKind.REUSE_SETTING,
            AppManageActionKind.OPEN_SETTING_CHOICES,
            AppManageActionKind.WRITE_SETTING,
        }:
            return EditorResponse.ephemeral("Unsupported app manager action.")
        if selected_setting is None:
            return EditorResponse.ephemeral("Choose a setting first.")
        if not _setting_can_edit(selected_setting, acl=acl, actor_user_id=actor_user_id):
            return EditorResponse.ephemeral(
                f"Editing `{selected_setting.label}` requires {selected_setting.power_level.name.title()} access."
            )

        if kind in {AppManageActionKind.UPDATE_SETTING, AppManageActionKind.REUSE_SETTING}:
            reuse_recent = kind is AppManageActionKind.REUSE_SETTING
            if not req.values:
                return EditorResponse.ephemeral(
                    "Choose a recent value first." if reuse_recent else "Choose a value first."
                )
            value = (
                _setting_recent_value_at(selected_setting, req.values[0], actor_user_id=actor_user_id)
                if reuse_recent else req.values[0]
            )
            if value is None:
                return EditorResponse.ephemeral("Choose a recent value from the current list.")
            try:
                app.settings.update_setting(actor_user_id, selected_setting, value, remember_input=True)
            except Exception as xcp:
                failure_state = (
                    selected_state
                    if reuse_recent
                    else self._state_for_setting(
                        app=app,
                        setting=selected_setting,
                        mode=AppManageMode.SETTING_CHOICES if state.is_setting_choices else AppManageMode.SETTINGS,
                        page=state.page if state.is_setting_choices else selected_state.page,
                    )
                )
                return self._action_response(
                    req=req,
                    acl=acl,
                    manager=manager,
                    state=failure_state,
                    status=error_status(f"Error: setting update failed for `{selected_setting.label}`: {xcp}"),
                )
            next_state = (
                selected_state
                if reuse_recent
                else self._state_for_setting(
                    app=app,
                    setting=selected_setting,
                    mode=AppManageMode.SETTING_CHOICES if state.is_setting_choices else AppManageMode.SETTINGS,
                    page=state.page if state.is_setting_choices else None,
                )
            )
            response = self._action_response(
                req=req,
                acl=acl,
                manager=manager,
                state=next_state,
                status=selected_setting.update_message(
                    app.friendly, app.settings.value_for(selected_setting, actor_user_id),
                ),
            )
            if reuse_recent:
                await _send_public_action_notice(
                    bot,
                    req.interaction,
                    _public_setting_update_text(actor_user_id=actor_user_id, app=app, setting=selected_setting),
                )
            return response

        if kind is AppManageActionKind.OPEN_SETTING_CHOICES:
            if not setting_requires_choice_browser(selected_setting):
                return EditorResponse.ephemeral("This setting does not need a dedicated choice browser.")
            return self._action_response(
                req=req,
                acl=acl,
                manager=manager,
                state=self._state_for_setting(
                    app=app,
                    setting=selected_setting,
                    mode=AppManageMode.SETTING_CHOICES,
                    actor_user_id=actor_user_id,
                ),
                status=f"Browsing values for {selected_setting.label}.",
            )

        if not allows_modal_entry(selected_setting):
            return EditorResponse.ephemeral("This setting must be changed using its available choices.")
        await req.interaction.create_modal_response(
            f"Set {selected_setting.label}",
            self._setting_modal.build_id(
                self._build_state_action(AppManageActionKind.UPDATE_SETTING, selected_state),
                scope_id=actor_user_id,
                user_id=actor_user_id,
            ),
            components=self._setting_modal.rows(
                {
                    _APP_SETTING_VALUE_FIELD_ID: _setting_current_input_value(
                        selected_setting,
                        acl=acl,
                        settings_manager=app.settings,
                        actor_user_id=actor_user_id,
                    ),
                }
            ),
        )
        return None

    async def _on_mods_action(
        self,
        *,
        req: EditorRequest,
        kind: AppManageActionKind,
        state: AppManageState,
        manager: App_Manager,
        acl: Access_Control,
        app: App,
    ) -> EditorResponse | None:
        actor_user_id = int(req.user_id)
        message_id = self._interaction_message_id(req.interaction)

        if app.mods is None:
            return EditorResponse.ephemeral(f"{app.friendly} does not support mods.")

        mods_view = self._build_mods_view(app=app, state=state)
        if kind is AppManageActionKind.SELECT_MOD:
            if not req.values:
                return EditorResponse.ephemeral("Choose a mod first.")
            selected_mod_slot = next(
                (index for index, mod in enumerate(mods_view.mods.visible) if mod.name == req.values[0]),
                None,
            )
            if selected_mod_slot is None:
                return EditorResponse.ephemeral("Choose a mod from the current page.")
            selected_mod = mods_view.mods.visible[selected_mod_slot]
            return self._action_response(
                req=req,
                acl=acl,
                manager=manager,
                state=AppManageState(
                    mode=AppManageMode.MODS,
                    page=mods_view.mods.page_state.page,
                    app_name=app.name,
                    selected_page_slot=selected_mod_slot,
                ),
                status=f"Selected {selected_mod.friendly}.",
            )
        if kind is AppManageActionKind.DOWNLOAD_MOD:
            await self._handle_mod_download_action(
                req=req,
                acl=acl,
                manager=manager,
                state=state,
                app=app,
                selected_mod=mods_view.selected_mod,
            )
            return None
        if kind is AppManageActionKind.OPEN_MOD_WEB:
            await self._handle_mod_web_action(
                req=req,
                acl=acl,
                manager=manager,
                state=state,
                app=app,
            )
            return None
        if kind is AppManageActionKind.REQUEST_MOD_UPLOAD:
            return self._handle_mod_upload_request_action(
                req=req,
                acl=acl,
                manager=manager,
                state=state,
                app=app,
            )
        if kind not in {
            AppManageActionKind.TOGGLE_MOD,
            AppManageActionKind.TOGGLE_COREMOD,
            AppManageActionKind.TOGGLE_DOWNLOADABLE,
            AppManageActionKind.REMOVE_MOD,
        }:
            return EditorResponse.ephemeral("Unsupported app manager action.")
        selected_mod = mods_view.selected_mod
        if selected_mod is None:
            return EditorResponse.ephemeral("Choose a mod first.")
        next_state = (
            AppManageState(mode=AppManageMode.MODS, page=state.page, app_name=app.name)
            if kind is AppManageActionKind.REMOVE_MOD
            else state
        )
        reason = self.manage_lock_reason(app, message_id=message_id)
        if reason is not None:
            return self._action_response(
                req=req, acl=acl, manager=manager, state=next_state, status=error_status(f"Error: {reason}")
            )

        match kind:
            case AppManageActionKind.TOGGLE_MOD:
                operation = toggle_mod
                failure_label = "mod toggle"
            case AppManageActionKind.TOGGLE_COREMOD:
                operation = toggle_coremod
                failure_label = "coremod update"
            case AppManageActionKind.TOGGLE_DOWNLOADABLE:
                operation = toggle_downloadable
                failure_label = "downloadability update"
            case AppManageActionKind.REMOVE_MOD:
                try:
                    require_app_stopped_for_mod_mutation(app)
                    result = await remove_mods(
                        app.has_mod_manager, (selected_mod.name,), acl=acl, actor_user_id=actor_user_id
                    )
                except Exception as xcp:
                    status = error_status(f"Error: remove failed for `{selected_mod.friendly}`: {xcp}")
                else:
                    if result.errors:
                        status = error_status(
                            f"Error: remove failed for `{selected_mod.friendly}`: {result.errors[0]}"
                        )
                    else:
                        removed_mod = result.successful[0]
                        status = EditorStatus(f"Removed `{removed_mod.friendly}` from {app.friendly}.")
                return self._action_response(req=req, acl=acl, manager=manager, state=next_state, status=status)
            case _:
                raise ValueError(f"Unsupported mod mutation: {kind}")
        try:
            if kind is AppManageActionKind.TOGGLE_MOD:
                require_app_stopped_for_mod_mutation(app)
            mod = await operation(app.has_mod_manager, selected_mod.name, acl=acl, actor_user_id=actor_user_id)
        except Exception as xcp:
            return self._action_response(
                req=req,
                acl=acl,
                manager=manager,
                state=state,
                status=error_status(f"Error: {failure_label} failed for `{selected_mod.friendly}`: {xcp}"),
            )
        if kind is AppManageActionKind.TOGGLE_MOD:
            status_text = f"{app.friendly} mod `{mod.friendly}`: {'Enabled' if mod.cfg.enabled else 'Disabled'}."
        elif kind is AppManageActionKind.TOGGLE_COREMOD:
            status_text = (
                f"{app.friendly} mod `{mod.friendly}` coremod: {'Enabled' if mod.is_coremod_type else 'Disabled'}."
            )
        else:
            status_value = (
                "Allowed" if mod.downloadable else f"Blocked ({mod.download_block_label or 'not downloadable'})"
            )
            status_text = f"{app.friendly} mod `{mod.friendly}` downloads: {status_value}."
        return self._action_response(req=req, acl=acl, manager=manager, state=state, status=status_text)

    async def _on_modal_submit(self, req: ModalRequest, deps: Mapping[str, object]) -> EditorResponse | None:
        manager = self._require_manager(deps)
        acl = self._require_acl(deps)
        bot = self._require_bot(deps)
        action = self._action_codec.parse(req.action)
        if action is None:
            return EditorResponse.ephemeral("Unknown app manager modal action.")

        if action.kind is AppManageActionKind.CREATE_INSTANCE:
            state = _state_from_value(action.value, action.page)
            if state is None or not state.is_create:
                return EditorResponse.ephemeral("App manager state is invalid.")
            if state.app_name is None:
                return EditorResponse.ephemeral("App scope is missing.")
            locale = self._editor.resolve_locale(req.interaction)
            try:
                instance_name = manager.create_instance(
                    AppInstanceCreateRequest(
                        scope=state.app_name,
                        instance_key=req.values.get(_APP_CREATE_INSTANCE_KEY_FIELD_ID, ""),
                        friendly_name=req.values.get(_APP_CREATE_FRIENDLY_NAME_FIELD_ID, ""),
                        subfolder=req.values.get(_APP_CREATE_SUBFOLDER_FIELD_ID, ""),
                        port=_parse_optional_port(req.values.get(_APP_CREATE_PORT_FIELD_ID, "")),
                        server_log_file=req.values.get(_APP_CREATE_SERVER_LOG_FILE_FIELD_ID),
                        admin_password=req.values.get(_APP_CREATE_ADMIN_PASSWORD_FIELD_ID),
                    )
                )
            except Exception as xcp:
                return self._build_editor_response(
                    actor_user_id=int(req.user_id),
                    locale=locale,
                    acl=acl,
                    manager=manager,
                    state=state,
                    status=error_status(f"Error: app instance creation failed: {xcp}"),
                )
            return EditorResponse.close(
                f"Created `{instance_name}`. Restart the bot after provisioning the app files to load it."
            )
        if action.kind is not AppManageActionKind.UPDATE_SETTING:
            return EditorResponse.ephemeral("Unsupported app manager modal action.")

        state = _state_from_value(action.value, action.page)
        if state is None or not state.is_settings or state.app_name is None:
            return EditorResponse.ephemeral("App manager state is invalid.")

        actor_user_id = int(req.user_id)
        try:
            app = manager.get(state.app_name)
        except ValueError as xcp:
            return EditorResponse.ephemeral(str(xcp))
        if app.settings is None:
            return EditorResponse.ephemeral(f"{app.friendly} does not support settings.")

        settings_view = self._build_settings_view(app=app, state=state, acl=acl, actor_user_id=actor_user_id)
        selected_setting = settings_view.selected_setting
        selected_state = (
            self._state_for_setting(app=app, setting=selected_setting, page=settings_view.settings.page_state.page)
            if selected_setting is not None
            else AppManageState(
                mode=AppManageMode.SETTINGS, page=settings_view.settings.page_state.page, app_name=app.name
            )
        )
        if selected_setting is None:
            return EditorResponse.ephemeral("Choose a setting first.")
        if not _setting_can_edit(selected_setting, acl=acl, actor_user_id=actor_user_id):
            return EditorResponse.ephemeral(
                f"Editing `{selected_setting.label}` requires {selected_setting.power_level.name.title()} access."
            )
        if not allows_modal_entry(selected_setting):
            return EditorResponse.ephemeral("This setting must be changed using its available choices.")

        value = req.values.get(_APP_SETTING_VALUE_FIELD_ID, "").strip()
        if not value:
            return EditorResponse.ephemeral("Value must not be empty.")

        try:
            app.settings.update_setting(actor_user_id, selected_setting, value, remember_input=True)
        except Exception as xcp:
            return self._build_editor_response(
                actor_user_id=actor_user_id,
                locale=self._editor.resolve_locale(req.interaction),
                acl=acl,
                manager=manager,
                state=selected_state,
                status=error_status(f"Error: setting update failed for `{selected_setting.label}`: {xcp}"),
            )

        response = self._build_editor_response(
            actor_user_id=actor_user_id,
            locale=self._editor.resolve_locale(req.interaction),
            acl=acl,
            manager=manager,
            state=selected_state,
            status=selected_setting.update_message(
                app.friendly, app.settings.value_for(selected_setting, actor_user_id),
            ),
        )
        await _send_public_action_notice(
            bot,
            req.interaction,
            _public_setting_update_text(
                actor_user_id=actor_user_id,
                app=app,
                setting=selected_setting,
            ),
        )
        return response

    async def _handle_app_download_action(
        self,
        *,
        req: EditorRequest,
        acl: Access_Control,
        manager: App_Manager,
        state: AppManageState,
        app: App,
    ) -> None:
        await manage_actions.handle_app_download_action(
            self,
            req=req,
            acl=acl,
            manager=manager,
            state=state,
            app=app,
        )

    async def _handle_mod_download_action(
        self,
        *,
        req: EditorRequest,
        acl: Access_Control,
        manager: App_Manager,
        state: AppManageState,
        app: App,
        selected_mod: Mod | None,
    ) -> None:
        await manage_actions.handle_mod_download_action(
            self,
            req=req,
            acl=acl,
            manager=manager,
            state=state,
            app=app,
            selected_mod=selected_mod,
        )

    async def _handle_mod_web_action(
        self,
        *,
        req: EditorRequest,
        acl: Access_Control,
        manager: App_Manager,
        state: AppManageState,
        app: App,
    ) -> None:
        await manage_actions.handle_mod_web_action(
            self,
            req=req,
            acl=acl,
            manager=manager,
            state=state,
            app=app,
        )

    def _handle_mod_upload_request_action(
        self,
        *,
        req: EditorRequest,
        acl: Access_Control,
        manager: App_Manager,
        state: AppManageState,
        app: App,
    ) -> EditorResponse:
        message_id = self._interaction_message_id(req.interaction)
        if message_id is None:
            return EditorResponse.ephemeral("App manager message is unavailable.")
        reason = self.manage_lock_reason(app, message_id=message_id)
        if reason is not None:
            return self._build_editor_response(
                actor_user_id=int(req.user_id),
                locale=req.locale,
                acl=acl,
                manager=manager,
                state=state,
                status=error_status(f"Error: {reason}"),
            )
        ttl_display = Utilities.format_rdelta(Utilities.create_rdelta(int(_MOD_UPLOAD_TTL.total_seconds())))
        meta = ModUploadRequestMeta(
            app_name=app.name,
            page=state.page,
            selected_mod_slot=state.selected_page_slot,
            application_id=hikari.Snowflake(req.interaction.application_id),
            interaction_token=req.interaction.token,
            locale=req.locale,
        )
        self._editor.request_file(
            scope_id=message_id,
            channel_id=req.interaction.channel_id,
            user_id=req.user_id,
            ttl=_MOD_UPLOAD_TTL,
            meta=meta.to_mapping(),
        )
        return self._build_editor_response(
            actor_user_id=int(req.user_id),
            locale=req.locale,
            acl=acl,
            manager=manager,
            state=state,
            status=(
                f"Upload armed for `{app.friendly}`. "
                f"Send one attachment in this channel within {ttl_display}; the first attachment will be installed."
            ),
        )

    async def _handle_app_update_action(
        self,
        *,
        req: EditorRequest,
        acl: Access_Control,
        manager: App_Manager,
        state: AppManageState,
        app: App,
    ) -> None:
        await manage_actions.handle_app_update_action(
            self,
            req=req,
            acl=acl,
            manager=manager,
            state=state,
            app=app,
        )

    async def _consume_mod_upload(
        self,
        *,
        upload: EditorFileUpload,
        bot: hikari.GatewayBot,
        acl: Access_Control,
        manager: App_Manager,
    ) -> None:
        await manage_actions.consume_mod_upload(
            self,
            upload=upload,
            bot=bot,
            acl=acl,
            manager=manager,
        )

    async def _install_uploaded_mod(
        self,
        *,
        app: App,
        attachment: hikari.Attachment,
    ) -> Mod:
        return await manage_actions.install_uploaded_mod(app=app, attachment=attachment)

    async def _edit_upload_response(
        self,
        *,
        bot: hikari.GatewayBot,
        acl: Access_Control,
        manager: App_Manager,
        meta: ModUploadRequestMeta,
        channel_id: hikari.Snowflakeish,
        status: EditorStatus | str,
        editor_message_id: hikari.Snowflake | None = None,
        actor_user_id: hikari.Snowflakeish | None = None,
        app: App | None = None,
        state: AppManageState | None = None,
    ) -> None:
        await manage_actions.edit_upload_response(
            self,
            bot=bot,
            acl=acl,
            manager=manager,
            meta=meta,
            channel_id=channel_id,
            status=status,
            editor_message_id=editor_message_id,
            actor_user_id=actor_user_id,
            app=app,
            state=state,
        )

    async def _force_invalidate_lock(
        self,
        *,
        bot: hikari.GatewayBot,
        lock: AppManagementLock,
        actor_user_id: int,
    ) -> bool:
        return await manage_actions.force_invalidate_lock(
            self,
            bot=bot,
            lock=lock,
            actor_user_id=actor_user_id,
        )

    def _extend_editor_session(self, message_id: hikari.Snowflake) -> None:
        if self._editor.timeout is None:
            return
        self._editor.session_store.set_session_deadline(message_id, self._now() + self._editor.timeout)

    def _build_lock_action(self, kind: AppManageLockActionKind, message_id: hikari.Snowflake) -> str:
        return self._lock_action_codec.build(kind, page=0, value=str(int(message_id)))

    def _state_for_mod(
        self,
        *,
        app: App,
        mod_name: str,
        fallback: AppManageState,
    ) -> AppManageState:
        mods = app.has_mod_manager.list_mods()
        for index, mod in enumerate(mods):
            if mod.name != mod_name:
                continue
            page = page_for_item_index(index)
            slot = index % PAGE_SIZE
            return AppManageState(mode=AppManageMode.MODS, page=page, app_name=app.name, selected_page_slot=slot)
        return fallback

    def _selected_setting(
        self,
        *,
        app: App,
        state: AppManageState,
    ) -> Setting | None:
        if app.settings is None or state.selected_setting_index is None:
            return None
        options = tuple(app.settings.app.settings_page_options)
        if state.selected_setting_index >= len(options):
            return None
        return options[state.selected_setting_index]

    def _state_for_setting(
        self,
        *,
        app: App,
        setting: Setting,
        mode: AppManageMode = AppManageMode.SETTINGS,
        page: int | None = None,
        actor_user_id: int | None = None,
    ) -> AppManageState:
        if app.settings is None:
            raise _errors.UnsupportedSettings(f"{app.friendly} does not support settings")

        resolved_page = page
        if resolved_page is None:
            if mode is AppManageMode.SETTING_CHOICES:
                if actor_user_id is None:
                    resolved_page = 0
                else:
                    resolved_page = _page_for_setting_choice(
                        setting,
                        settings_manager=app.settings,
                        actor_user_id=actor_user_id,
                    )
            else:
                resolved_page = _page_for_setting_key(app.settings.app.settings_page_options, setting.key)
        selected_setting_index = next(
            (
                index
                for index, candidate in enumerate(app.settings.app.settings_page_options)
                if candidate.key == setting.key
            ),
            None,
        )
        if selected_setting_index is None:
            raise ValueError(f"Unknown setting key for {app.name}: {setting.key}")
        return AppManageState(
            mode=mode,
            page=resolved_page,
            app_name=app.name,
            selected_setting_index=selected_setting_index,
        )

    async def _edit_editor_message(
        self,
        *,
        interaction: hikari.ComponentInteraction,
        actor_user_id: int,
        locale: hikari.Locale,
        acl: Access_Control,
        manager: App_Manager,
        state: AppManageState,
        status: EditorStatus | str,
    ) -> None:
        resolved_status = coerce_status(status)
        status_text = resolved_status.text
        embed, components = self._render_editor(
            actor_user_id=actor_user_id,
            locale=locale,
            acl=acl,
            manager=manager,
            state=state,
            status=resolved_status,
            current_guild_id=interaction.guild_id,
        )
        await interaction.edit_initial_response(
            content=status_text,
            components=components,
            embeds=[] if embed is None else [embed],
        )

    def _build_editor_response(
        self,
        *,
        actor_user_id: int,
        locale: hikari.Locale,
        acl: Access_Control,
        manager: App_Manager,
        state: AppManageState,
        status: EditorStatus | str,
        current_guild_id: hikari.Snowflakeish | None = None,
    ) -> EditorResponse:
        resolved_status = coerce_status(status)
        status_text = resolved_status.text
        embed, components = self._render_editor(
            actor_user_id=actor_user_id,
            locale=locale,
            acl=acl,
            manager=manager,
            state=state,
            status=resolved_status,
            current_guild_id=current_guild_id,
        )
        if embed is None:
            return EditorResponse.update(status_text, components=components, embeds=[])
        return EditorResponse.update(status_text, components=components, embeds=[embed])

    def _render_editor(
        self,
        *,
        actor_user_id: int,
        locale: hikari.Locale,
        acl: Access_Control,
        manager: App_Manager,
        state: AppManageState,
        status: EditorStatus | str | None,
        current_guild_id: hikari.Snowflakeish | None = None,
    ) -> tuple[hikari.Embed | None, list[hikari.api.MessageActionRowBuilder]]:
        editor_ctx: EditorContext = self._editor.context(
            scope_id=actor_user_id,
            user_id=actor_user_id,
            locale=locale,
        )
        layout: EditorLayout = EditorLayout(editor_ctx)
        resolved_status = coerce_status(status)
        if state.is_mods and state.app_name is not None:
            return self._render_mods(
                layout=layout,
                actor_user_id=actor_user_id,
                acl=acl,
                manager=manager,
                state=state,
                status=resolved_status,
            )
        if state.is_setting_choices and state.app_name is not None:
            return self._render_setting_choices(
                layout=layout,
                actor_user_id=actor_user_id,
                acl=acl,
                manager=manager,
                state=state,
                status=resolved_status,
            )
        if state.is_settings and state.app_name is not None:
            return self._render_settings(
                layout=layout,
                actor_user_id=actor_user_id,
                acl=acl,
                manager=manager,
                state=state,
                status=resolved_status,
            )
        if state.is_relay:
            return self._render_relay(
                layout=layout,
                actor_user_id=actor_user_id,
                acl=acl,
                manager=manager,
                state=state,
                status=resolved_status,
                current_guild_id=current_guild_id,
            )
        if state.is_create:
            return self._render_create(
                layout=layout,
                actor_user_id=actor_user_id,
                acl=acl,
                manager=manager,
                state=state,
                status=resolved_status,
            )
        if state.is_home and state.app_name is not None:
            return self._render_home(
                layout=layout,
                actor_user_id=actor_user_id,
                acl=acl,
                manager=manager,
                state=state,
                status=resolved_status,
                current_guild_id=current_guild_id,
            )
        return self._render_landing(
            layout=layout,
            actor_user_id=actor_user_id,
            acl=acl,
            manager=manager,
            state=state,
            status=resolved_status,
            current_guild_id=current_guild_id,
        )

    def _render_landing(
        self,
        *,
        layout: EditorLayout,
        actor_user_id: int,
        acl: Access_Control,
        manager: App_Manager,
        state: AppManageState,
        status: EditorStatus | None,
        current_guild_id: hikari.Snowflakeish | None = None,
    ) -> tuple[hikari.Embed, list[hikari.api.MessageActionRowBuilder]]:
        return manage_render.render_landing(
            self,
            layout=layout,
            actor_user_id=actor_user_id,
            acl=acl,
            manager=manager,
            state=state,
            status=status,
            current_guild_id=current_guild_id,
        )

    def _render_create(
        self,
        *,
        layout: EditorLayout,
        actor_user_id: int,
        acl: Access_Control,
        manager: App_Manager,
        state: AppManageState,
        status: EditorStatus | None,
    ) -> tuple[hikari.Embed, list[hikari.api.MessageActionRowBuilder]]:
        return manage_render.render_create(
            self,
            layout=layout,
            actor_user_id=actor_user_id,
            acl=acl,
            manager=manager,
            state=state,
            status=status,
        )

    def _render_home(
        self,
        *,
        layout: EditorLayout,
        actor_user_id: int,
        acl: Access_Control,
        manager: App_Manager,
        state: AppManageState,
        status: EditorStatus | None,
        current_guild_id: hikari.Snowflakeish | None = None,
    ) -> tuple[hikari.Embed, list[hikari.api.MessageActionRowBuilder]]:
        return manage_render.render_home(
            self,
            layout=layout,
            actor_user_id=actor_user_id,
            acl=acl,
            manager=manager,
            state=state,
            status=status,
            current_guild_id=current_guild_id,
        )

    def _render_relay(
        self,
        *,
        layout: EditorLayout,
        actor_user_id: int,
        acl: Access_Control,
        manager: App_Manager,
        state: AppManageState,
        status: EditorStatus | None,
        current_guild_id: hikari.Snowflakeish | None = None,
    ) -> tuple[hikari.Embed, list[hikari.api.MessageActionRowBuilder]]:
        return manage_render.render_relay(
            self,
            layout=layout,
            actor_user_id=actor_user_id,
            acl=acl,
            manager=manager,
            state=state,
            status=status,
            current_guild_id=current_guild_id,
        )

    def _render_mods(
        self,
        *,
        layout: EditorLayout,
        actor_user_id: int,
        acl: Access_Control,
        manager: App_Manager,
        state: AppManageState,
        status: EditorStatus | None,
    ) -> tuple[hikari.Embed, list[hikari.api.MessageActionRowBuilder]]:
        return manage_render.render_mods(
            self,
            layout=layout,
            actor_user_id=actor_user_id,
            acl=acl,
            manager=manager,
            state=state,
            status=status,
        )

    def _render_settings(
        self,
        *,
        layout: EditorLayout,
        actor_user_id: int,
        acl: Access_Control,
        manager: App_Manager,
        state: AppManageState,
        status: EditorStatus | None,
    ) -> tuple[hikari.Embed, list[hikari.api.MessageActionRowBuilder]]:
        return manage_render.render_settings(
            self,
            layout=layout,
            actor_user_id=actor_user_id,
            acl=acl,
            manager=manager,
            state=state,
            status=status,
        )

    def _render_setting_choices(
        self,
        *,
        layout: EditorLayout,
        actor_user_id: int,
        acl: Access_Control,
        manager: App_Manager,
        state: AppManageState,
        status: EditorStatus | None,
    ) -> tuple[hikari.Embed, list[hikari.api.MessageActionRowBuilder]]:
        return manage_render.render_setting_choices(
            self,
            layout=layout,
            actor_user_id=actor_user_id,
            acl=acl,
            manager=manager,
            state=state,
            status=status,
        )

    def _build_landing_view(self, *, manager: App_Manager, state: AppManageState) -> LandingView:
        return manage_render.build_landing_view(manager=manager, state=state)

    def _build_create_view(self, *, manager: App_Manager) -> CreateView:
        return manage_render.build_create_view(manager=manager)

    def _build_mods_view(self, *, app: App, state: AppManageState) -> ModsView:
        return manage_render.build_mods_view(app=app, state=state)

    def _build_settings_view(
        self,
        *,
        app: App,
        state: AppManageState,
        acl: Access_Control,
        actor_user_id: int,
    ) -> SettingsView:
        return manage_render.build_settings_view(
            app=app,
            state=state,
            acl=acl,
            actor_user_id=actor_user_id,
        )

    def _build_setting_choices_view(
        self,
        *,
        setting: Setting,
        page: int,
    ) -> SettingChoicesView:
        return manage_render.build_setting_choices_view(setting=setting, page=page)

    def _build_state_action(self, kind: AppManageActionKind, state: AppManageState | None) -> str:
        return self._action_codec.build(
            kind,
            page=0 if state is None else state.page,
            value=None if state is None else _state_value(state),
        )

    @staticmethod
    def _require_acl(deps: Mapping[str, object]) -> Access_Control:
        value: object | None = deps.get("acl")
        if not isinstance(value, Access_Control):
            raise TypeError("App manager requires Access_Control")
        return value

    @staticmethod
    def _require_manager(deps: Mapping[str, object]) -> App_Manager:
        value: object | None = deps.get("manager")
        if not isinstance(value, App_Manager):
            raise TypeError("App manager requires App_Manager")
        return value

    @staticmethod
    def _require_bot(deps: Mapping[str, object]) -> hikari.GatewayBot:
        value: object | None = deps.get("bot")
        if not isinstance(value, hikari.GatewayBot):
            raise TypeError("App manager requires hikari.GatewayBot")
        return value
