"""Shared node presentation and app runtime helpers."""

from __future__ import annotations

from . import avatars as mod_web_avatars
from .runtime_imports import (
    BadgeTone,
    Label,
    ModWebUser,
    NodeAppRuntimeSummary,
    Power_Level,
    asyncio,
    config,
    mod_web_badge_class,
    replace,
)
from .service_base import ModWebServiceSupport
from .types import (
    ModWebBasePageModel,
    ModWebNodeLink,
    _ModWebBadgeSpec,
)
from .utils import _format_player_capacity


class ModWebHomeMixin(ModWebServiceSupport):
    @staticmethod
    def _bot_avatar_uri_fallback() -> str:
        return mod_web_avatars._user_avatar_data_uri(Power_Level.user)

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

    @staticmethod
    def _player_count_snapshot_text(*, player_count: int | None, player_capacity: int | None) -> str | None:
        if player_count is None or player_capacity is None:
            return None
        player_capacity_text: str | None = _format_player_capacity(player_capacity)
        if player_capacity_text is None:
            return None
        return f"{player_count} / {player_capacity_text}"

    @classmethod
    def _chat_player_count_badge(cls, app_stats: NodeAppRuntimeSummary | None) -> _ModWebBadgeSpec | None:
        if app_stats is None:
            return None
        player_snapshot_text: str | None = cls._player_count_snapshot_text(
            player_count=app_stats.player_count,
            player_capacity=app_stats.player_capacity,
        )
        if player_snapshot_text is None:
            return None
        if app_stats.player_count is None:
            raise RuntimeError("Player count unexpectedly missing for chat player badge.")
        return _ModWebBadgeSpec(
            text=player_snapshot_text,
            tone="purple" if app_stats.player_count > 0 else "grey",
        )

    @staticmethod
    def _set_badge_state(label: Label, text: str, tone: BadgeTone, *, extra_classes: str = "") -> None:
        label.set_text(text)
        label.classes(replace=f"{mod_web_badge_class(tone)} {extra_classes}".strip())
        label.style(remove="display: none;")

    @classmethod
    def _set_optional_badge_state(
        cls,
        label: Label,
        badge: _ModWebBadgeSpec | None,
        *,
        extra_classes: str = "",
    ) -> None:
        if badge is None:
            label.style(add="display: none;")
            return
        cls._set_badge_state(label, badge.text, badge.tone, extra_classes=extra_classes)

    def _model_with_runtime_state(
        self,
        model: ModWebBasePageModel,
        *,
        app_stats: NodeAppRuntimeSummary | None,
        app_start_blocked: bool,
    ) -> ModWebBasePageModel:
        return self._page_model_with_tabs(
            replace(
                model,
                app_stats=app_stats,
                activity_providers=app_stats.activity_providers
                if app_stats and app_stats.activity_providers
                else model.activity_providers,
                app_start_blocked=app_start_blocked,
            )
        )

    async def _refresh_runtime_model(self, *, model: ModWebBasePageModel, user: ModWebUser) -> ModWebBasePageModel:
        node: ModWebNodeLink = self._remote_node_link(model.node_name)
        app_stats, system_summary = await asyncio.gather(
            self._remote_app_runtime_summary_async(node, model.app_name, user),
            self._remote_node_system_summary_or_none_async(
                node,
                user,
                error_context="Remote mod web runtime model system summary failed",
            ),
        )
        return self._model_with_runtime_state(
            model,
            app_stats=app_stats,
            app_start_blocked=self._app_start_blocked_remote(
                app_name=model.app_name,
                app_stats=app_stats,
                start_blocked_app_ids=() if system_summary is None else system_summary.start_blocked_app_ids,
            ),
        )
