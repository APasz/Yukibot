from __future__ import annotations

import logging
from collections.abc import Mapping
from logging import Logger

import hikari
import lightbulb
from hikari_ui import (
    Editor,
    EditorLayout,
    EditorRequest,
    EditorResponse,
    PagedActionCodec,
)
from hikari_ui.layout import EditorContext

import cmd_app_manage_render as manage_render
from _discord import DC_Relay
from _editor_session import startup_editor_prefix
from _manager import App_Manager, ManagedApp, manager_default_chat_channels
from _security import Access_Control
from apps._app import App
from cmd_app_common import (
    APP_MANAGE_ACTION_LEVELS,
    RELAY_TEXT_CHANNEL_TYPES,
    RELAY_VOICE_CHANNEL_TYPES,
    STATE_VALUE_SEPARATOR,
    AppManageActionKind as AppManageActionKind,
    AppManageMode as AppManageMode,
    AppManageState as AppManageState,
    EditorStatus,
    RelayVoiceTargetService,
    app_override_channels,
    cached_guild_channel,
    coerce_status,
)

log: Logger = logging.getLogger(__name__)

_APP_MANAGE_PREFIX = "app-manage:"
_APP_UNAVAILABLE = "This app is no longer available."


def _state_value(state: AppManageState) -> str:
    app_name = state.app_name or ""
    if STATE_VALUE_SEPARATOR in app_name:
        raise ValueError(f"App name must not contain '{STATE_VALUE_SEPARATOR}'")
    return f"{state.mode.value}{STATE_VALUE_SEPARATOR}{app_name}"


def _state_from_value(raw: str | None, page: int) -> AppManageState | None:
    if raw is None:
        return AppManageState(mode=AppManageMode.LANDING, page=page)

    parts = raw.split(STATE_VALUE_SEPARATOR)
    # Legacy buttons can have empty mod and settings slots and a fifth relay-state field.
    if not 2 <= len(parts) <= 5 or any(parts[2:4]):
        return None
    try:
        mode = AppManageMode(parts[0])
    except ValueError:
        return None

    app_name = parts[1] or None
    if mode is AppManageMode.LANDING and app_name is not None:
        return None
    if mode is AppManageMode.HOME and app_name is None:
        return None
    return AppManageState(mode=mode, app_name=app_name, page=page)


class AppManageService:
    def __init__(self) -> None:
        self._action_codec = PagedActionCodec(AppManageActionKind)
        self._editor = Editor(
            prefix=startup_editor_prefix(_APP_MANAGE_PREFIX),
            on_action=self._on_editor_action,
            authoriser=self._authorise_editor_action,
        )
        self._voice_target_service: RelayVoiceTargetService | None = None

    def set_voice_target_service(self, voice_target_service: RelayVoiceTargetService | None) -> None:
        self._voice_target_service = voice_target_service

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
    async def _first_channel_in_guild(
        cls, bot: hikari.GatewayBot, channels: tuple[hikari.Snowflake, ...], guild_id: hikari.Snowflake,
    ) -> hikari.Snowflake | None:
        for channel_id in channels:
            channel = await cls._resolve_channel(bot=bot, channel_id=channel_id)
            if isinstance(channel, hikari.GuildChannel) and channel.guild_id == guild_id:
                return channel_id
        return None

    def _sync_voice_target_to_relay_channel(
        self,
        *,
        guild_id: hikari.Snowflake,
        relay_text_channel_id: hikari.Snowflake,
        voice_channel_id: hikari.Snowflake | None = None,
        previous_relay: hikari.Snowflake | None = None,
    ) -> None:
        service = self._voice_target_service
        if service is None:
            return
        target = service.voice_target(guild_id)
        if previous_relay is not None and (
            target is None or not target.relay_tts_enabled or target.primary_tts_channel != previous_relay
        ):
            return
        enable_relay = voice_channel_id is not None
        if voice_channel_id is None:
            if target is None:
                return
            voice_channel_id = target.voice_channel
            enable_relay = target.relay_tts_enabled

        secondary = target.secondary_tts_channel if target else None
        listen = target.secondary_tts_listen_enabled if target else None
        if secondary == relay_text_channel_id:
            secondary = None
            listen = False
        service.set_voice_target_config(
            guild_id,
            voice_channel=voice_channel_id,
            primary_tts_channel=relay_text_channel_id,
            primary_tts_listen_enabled=target.primary_tts_listen_enabled if target else True,
            secondary_tts_channel=secondary,
            secondary_tts_listen_enabled=listen,
            relay_tts_enabled=enable_relay,
        )

    async def open_editor(
        self,
        *,
        ctx: lightbulb.Context,
        acl: Access_Control,
        manager: App_Manager,
        initial_app: App | None = None,
        status: EditorStatus | str | None = None,
    ) -> None:
        self._editor.prune_expired()
        resolved_status = coerce_status(status)
        if initial_app is None:
            state = AppManageState(mode=AppManageMode.LANDING, page=0)
            if resolved_status is None:
                resolved_status = EditorStatus(text="Choose an app below." if manager.apps else "No apps are loaded.")
        else:
            state = AppManageState(mode=AppManageMode.HOME, app_name=initial_app.name, page=0)
            if resolved_status is None:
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
        await ctx.respond(status_text, embed=embed, components=components, flags=hikari.MessageFlag.EPHEMERAL)

    async def route_component(
        self,
        interaction: hikari.ComponentInteraction,
        *,
        bot: hikari.GatewayBot,
        acl: Access_Control,
        manager: App_Manager,
    ) -> bool:
        return await self._editor.route(interaction, bot=bot, acl=acl, manager=manager)

    async def _authorise_editor_action(self, req: EditorRequest, deps: Mapping[str, object]) -> bool:
        action = self._action_codec.parse(req.action)
        if action is None:
            return False
        return self._require_acl(deps).can(int(req.user_id), APP_MANAGE_ACTION_LEVELS[action.kind])

    async def _on_editor_action(self, req: EditorRequest, deps: Mapping[str, object]) -> EditorResponse:
        action = self._action_codec.parse(req.action)
        if action is None:
            return EditorResponse.ephemeral("Unknown app manager action.")

        state = _state_from_value(action.value, action.page)
        if state is None:
            return EditorResponse.ephemeral("App manager state is invalid.")

        kind = action.kind
        if kind is AppManageActionKind.CLOSE:
            return EditorResponse.close("App manager closed.")

        manager = self._require_manager(deps)
        acl = self._require_acl(deps)
        app = None
        if state.app_name is not None:
            # An old component must never target another app through a reused lookup alias.
            app = manager.apps.get(state.app_name)
            if app is None:
                return EditorResponse.close(_APP_UNAVAILABLE)

        match kind:
            case (
                AppManageActionKind.PAGE
                | AppManageActionKind.REFRESH
                | AppManageActionKind.OPEN_APP
                | AppManageActionKind.BACK_LANDING
            ):
                return self._on_navigation_action(req=req, kind=kind, state=state, manager=manager, acl=acl)
            case (
                AppManageActionKind.OPEN_RELAY
                | AppManageActionKind.SAVE_RELAY_CHANNEL
                | AppManageActionKind.SAVE_RELAY_VOICE_CHANNEL
                | AppManageActionKind.CLEAR_RELAY_CHANNEL
                | AppManageActionKind.TOGGLE_RELAY_ADVANCEMENTS
            ):
                return await self._on_relay_action(
                    app=app,
                    req=req,
                    kind=kind,
                    state=state,
                    manager=manager,
                    acl=acl,
                    bot=self._require_bot(deps),
                )
            case _:
                pass

        if app is None:
            return EditorResponse.ephemeral("Choose an app first.")
        if kind is AppManageActionKind.BACK_HOME:
            return self._action_response(
                req=req,
                acl=acl,
                manager=manager,
                state=AppManageState(mode=AppManageMode.HOME, page=state.page, app_name=app.name),
                status=f"Returned to {app.friendly}.",
            )
        if kind is AppManageActionKind.TOGGLE_APP and state.is_home:
            enabled = not app.cfg.enabled
            manager.toggle(app.name, enabled)
            return self._action_response(
                req=req,
                acl=acl,
                manager=manager,
                state=state,
                status=f"{app.friendly}: {'Enabled' if enabled else 'Disabled'}.",
            )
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
        resolved_status = coerce_status(status)
        embed, components = self._render_editor(
            actor_user_id=int(req.user_id),
            locale=req.locale,
            acl=acl,
            manager=manager,
            state=state,
            status=resolved_status,
            current_guild_id=req.interaction.guild_id,
        )
        return EditorResponse.update(resolved_status.text, components=components, embeds=[embed])

    def _on_navigation_action(
        self,
        *,
        req: EditorRequest,
        kind: AppManageActionKind,
        state: AppManageState,
        manager: App_Manager,
        acl: Access_Control,
    ) -> EditorResponse:
        if kind is AppManageActionKind.PAGE:
            return self._action_response(req=req, acl=acl, manager=manager, state=state, status="Page updated.")

        if kind is AppManageActionKind.REFRESH:
            return self._action_response(
                req=req,
                acl=acl,
                manager=manager,
                state=state,
                status="App manager refreshed.",
            )

        if kind is AppManageActionKind.OPEN_APP:
            if state.mode is not AppManageMode.LANDING:
                return EditorResponse.ephemeral("Choose an app from the app list.")
            if not req.values:
                return EditorResponse.ephemeral("Choose an app first.")
            target_app = manager.apps.get(req.values[0])
            if target_app is None:
                return EditorResponse.ephemeral(_APP_UNAVAILABLE)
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

    async def _on_relay_action(
        self,
        *,
        app: ManagedApp | None,
        req: EditorRequest,
        kind: AppManageActionKind,
        state: AppManageState,
        manager: App_Manager,
        acl: Access_Control,
        bot: hikari.GatewayBot,
    ) -> EditorResponse:
        current_guild_id = req.interaction.guild_id
        if kind is AppManageActionKind.OPEN_RELAY:
            if state.mode not in {AppManageMode.LANDING, AppManageMode.HOME}:
                return EditorResponse.ephemeral("Relay management is not available here.")
        elif state.mode is not AppManageMode.RELAY:
            return EditorResponse.ephemeral("Relay management is not available here.")

        if app is not None and kind is not AppManageActionKind.TOGGLE_RELAY_ADVANCEMENTS and not app.supports_chat_relay:
            return EditorResponse.ephemeral(f"{app.friendly} does not support chat relay.")

        if kind is AppManageActionKind.OPEN_RELAY:
            return self._action_response(
                req=req,
                acl=acl,
                manager=manager,
                state=AppManageState(mode=AppManageMode.RELAY, page=state.page, app_name=state.app_name),
                status="Opened relay manager.",
            )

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

        if current_guild_id is None:
            return EditorResponse.ephemeral("Open this editor in a server to manage relay channels.")

        voice = kind is AppManageActionKind.SAVE_RELAY_VOICE_CHANNEL

        def configured_channels() -> tuple[hikari.Snowflake, ...]:
            if app is None:
                return manager_default_chat_channels(manager)
            return app.chat_channels if voice else app_override_channels(app)

        channels = configured_channels()
        defaults = manager_default_chat_channels(manager) if app is not None and not voice else ()
        selected: hikari.Snowflake | None = None
        if kind is not AppManageActionKind.CLEAR_RELAY_CHANNEL:
            if not req.values:
                return EditorResponse.ephemeral("Choose a voice channel first." if voice else "Choose a relay channel first.")
            if voice and self._voice_target_service is None:
                return EditorResponse.ephemeral("Voice relay editing is unavailable on this node.")
            selected = hikari.Snowflake(req.values[0])
            channel = await self._resolve_channel(bot=bot, channel_id=selected)
            allowed = RELAY_VOICE_CHANNEL_TYPES if voice else RELAY_TEXT_CHANNEL_TYPES
            if (
                not isinstance(channel, hikari.GuildChannel) or channel.guild_id != current_guild_id
                or channel.type not in allowed
            ):
                return EditorResponse.ephemeral(f"Choose a {'voice' if voice else 'text'} channel from this server.")

        retained: list[hikari.Snowflake] = []
        previous: hikari.Snowflake | None = None
        default: hikari.Snowflake | None = None
        if voice:
            previous = await self._first_channel_in_guild(bot, channels, current_guild_id)
        else:
            for channel_id in dict.fromkeys(channels):
                if channel_id == selected:
                    retained.append(channel_id)
                else:
                    channel = await self._resolve_channel(bot=bot, channel_id=channel_id)
                    if not isinstance(channel, hikari.GuildChannel) or channel.guild_id != current_guild_id:
                        retained.append(channel_id)
                        continue
                if previous is None:
                    previous = channel_id
            if selected is None:
                default = await self._first_channel_in_guild(bot, defaults, current_guild_id)
            elif selected in defaults:
                default = selected
            elif selected not in retained:
                retained.append(selected)

        # A REST lookup can outlive the instance or another server's relay edit.
        if app is not None and manager.apps.get(app.name) is not app:
            return EditorResponse.close(_APP_UNAVAILABLE)
        if channels != configured_channels() or (
            app is not None and not voice and defaults != manager_default_chat_channels(manager)
        ):
            return EditorResponse.ephemeral("Relay channels changed. Refresh and try again.")

        if voice:
            assert selected is not None
            if previous is None:
                prefix = "" if app is not None else "default "
                return EditorResponse.ephemeral(f"Choose this server's {prefix}relay text channel first.")
            try:
                self._sync_voice_target_to_relay_channel(
                    guild_id=current_guild_id,
                    relay_text_channel_id=previous,
                    voice_channel_id=selected,
                )
            except (LookupError, ValueError) as error:
                return EditorResponse.ephemeral(str(error))
            label = "Relay" if app is not None else "Default relay"
            return self._action_response(
                req=req, acl=acl, manager=manager, state=state,
                status=f"{label} voice channel for this guild set to <#{int(selected)}>.",
            )

        next_channels = tuple(retained)
        if next_channels != channels:
            if app is None:
                manager.set_default_chat_channels(next_channels)
            else:
                manager.set_app_chat_channels(app, next_channels)
        if app is not None and selected is not None:
            self._sync_voice_target_to_relay_channel(guild_id=current_guild_id, relay_text_channel_id=selected)
        elif previous is not None and (destination := selected or default) is not None:
            self._sync_voice_target_to_relay_channel(
                guild_id=current_guild_id, relay_text_channel_id=destination, previous_relay=previous,
            )

        if selected is not None:
            if app is not None and default is not None:
                status = (
                    f"{app.friendly} already uses the default relay channel for this guild."
                    if previous is None
                    else f"{app.friendly} relay override cleared for this guild. The default relay channel still applies here."
                )
            else:
                label = f"{app.friendly} relay" if app is not None else "Default relay"
                status = f"{label} text channel for this guild set to <#{int(selected)}>."
        elif app is None:
            status = (
                "Default relay has no text channel configured for this guild."
                if previous is None else "Default relay text channel removed for this guild."
            )
        else:
            status = (
                f"{app.friendly} has no relay override configured for this guild."
                if previous is None else f"{app.friendly} relay text channel removed for this guild."
            )
            if default is not None:
                status += " The default relay channel still applies here."
        return self._action_response(req=req, acl=acl, manager=manager, state=state, status=status)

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
    ) -> tuple[hikari.Embed, list[hikari.api.MessageActionRowBuilder]]:
        editor_ctx: EditorContext = self._editor.context(
            scope_id=actor_user_id,
            user_id=actor_user_id,
            locale=locale,
        )
        layout: EditorLayout = EditorLayout(editor_ctx)
        resolved_status = coerce_status(status)
        if state.is_home:
            render = manage_render.render_home
        elif state.is_relay:
            render = manage_render.render_relay
        else:
            render = manage_render.render_landing
        return render(
            self,
            layout=layout,
            actor_user_id=actor_user_id,
            acl=acl,
            manager=manager,
            state=state,
            status=resolved_status,
            current_guild_id=current_guild_id,
        )

    def _build_state_action(self, kind: AppManageActionKind, state: AppManageState) -> str:
        return self._action_codec.build(kind, page=state.page, value=_state_value(state))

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
