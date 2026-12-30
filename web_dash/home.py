"""Node avatar and role colour resolution."""

from __future__ import annotations

import hikari
from hikari.impl.gateway_bot import GatewayBot
from hikari.users import OwnUser

import config
from _discord import cached_member_role_color, color_int_to_hex
from _security import Power_Level

from .avatars import _local_avatar_uri, _node_avatar_uri, fallback_avatar_uri
from .service_base import ModWebServiceSupport


class ModWebHomeMixin(ModWebServiceSupport):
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

    def _node_bot_avatar_uri(self, *, node_name: str, allow_local_icon: bool = False) -> str:
        """Keep private role icons out of the public sign-in node list."""
        bot = self._mod_web_bot()
        if bot is not None:
            if node_name.casefold() == config.MOD_WEB_SERVER.node_name.casefold():
                if me := bot.get_me():
                    return _node_avatar_uri(str(me.display_avatar_url))
            elif (user_id := self._node_bot_user_id(node_name=node_name, bot=bot)) is not None:
                user = bot.cache.get_user(user_id) or bot.cache.get_member(config.DISCORD_GUILD, user_id)
                if user is not None:
                    return _node_avatar_uri(str(user.display_avatar_url))
        snapshot = self._known_bot_snapshot_for_node(node_name=node_name)
        if snapshot is not None and snapshot.features.presentation is not None:
            avatar_uri = snapshot.features.presentation.avatar_uri
            if avatar_uri is not None:
                return _node_avatar_uri(avatar_uri)
        if allow_local_icon:
            return _local_avatar_uri(Power_Level.user)
        return fallback_avatar_uri(Power_Level.user)
