"""Node avatar and role colour resolution."""

from __future__ import annotations

import hikari
from hikari.impl.gateway_bot import GatewayBot
from hikari.users import OwnUser

import config
from _discord import cached_member_role_color, color_int_to_hex
from _security import Power_Level

from .avatars import _user_avatar_data_uri
from .service_base import ModWebServiceSupport


class ModWebHomeMixin(ModWebServiceSupport):
    @staticmethod
    def _bot_avatar_uri_fallback() -> str:
        return _user_avatar_data_uri(Power_Level.user)

    @staticmethod
    def _avatar_url_text(candidate: object | None) -> str | None:
        if candidate is None:
            return None
        for method_name in ("make_guild_avatar_url", "make_avatar_url"):
            avatar_factory = getattr(candidate, method_name, None)
            if not callable(avatar_factory):
                continue
            avatar_url = avatar_factory()
            if avatar_url is not None:
                return str(avatar_url)
        display_avatar_url = getattr(candidate, "display_avatar_url", None)
        if display_avatar_url is None:
            return None
        return str(display_avatar_url)

    def _node_role_color_hex(self, *, node_name: str) -> str | None:
        bot: GatewayBot | None = self._mod_web_bot()
        if bot is not None:
            target_user_id: int | None = self._node_bot_user_id(node_name=node_name, bot=bot)
            if target_user_id is not None:
                live_color = color_int_to_hex(
                    cached_member_role_color(bot, guild_id=config.DISCORD_GUILD, user_id=target_user_id)
                )
                if live_color is not None:
                    return live_color
        snapshot = self._known_bot_snapshot_for_node(node_name=node_name)
        if snapshot is None or snapshot.features.presentation is None:
            return None
        return snapshot.features.presentation.accent_color_hex

    def _node_bot_user_id(self, *, node_name: str, bot: GatewayBot) -> int | None:
        if node_name.casefold() == config.MOD_WEB_SERVER.node_name.casefold():
            me: OwnUser | None = bot.get_me()
            return int(me.id) if me is not None else None
        snapshot = self._known_bot_snapshot_for_node(node_name=node_name)
        if snapshot is not None:
            return int(hikari.Snowflake(snapshot.profile.id))
        return None

    def _node_bot_avatar_uri(self, *, node_name: str) -> str:
        bot = self._mod_web_bot()
        if bot is not None:
            target_user_id: int | None = self._node_bot_user_id(node_name=node_name, bot=bot)
            if target_user_id is not None:
                if node_name.casefold() == config.MOD_WEB_SERVER.node_name.casefold():
                    avatar_uri = self._avatar_url_text(bot.get_me())
                    if avatar_uri is not None:
                        return avatar_uri
                cached_user = bot.cache.get_user(target_user_id)
                avatar_uri = self._avatar_url_text(cached_user)
                if avatar_uri is not None:
                    return avatar_uri
                cached_member = bot.cache.get_member(config.DISCORD_GUILD, target_user_id)
                avatar_uri = self._avatar_url_text(cached_member)
                if avatar_uri is not None:
                    return avatar_uri
        snapshot = self._known_bot_snapshot_for_node(node_name=node_name)
        if snapshot is not None and snapshot.features.presentation is not None:
            avatar_uri = snapshot.features.presentation.avatar_uri
            if avatar_uri is not None:
                return avatar_uri
        return self._bot_avatar_uri_fallback()
