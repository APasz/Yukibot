"""Composed status and account UI helpers for the mod-web dashboard."""

from __future__ import annotations

from dataclasses import replace
from typing import NoReturn

from fastapi import Request
from starlette.exceptions import HTTPException as StarletteHTTPException

import config
from _security import Power_Level
from mod_web_auth import ModWebUser
from web_api.browser import sign_in_url
from web_api.status_models import StatusPageError

from .nicegui_protocols import ModWebUi
from .status_appearance import ModWebUserAppearanceMixin
from .status_pages import ModWebStatusPagesMixin
from .status_utility_launcher import (
    _USER_HEADER_ICON_BUTTON_CLASSES,
    ModWebStatusUtilityLauncherMixin,
)
from .ui_helpers import ModWebUiHelpersMixin

_USER_HEADER_SURFACE_MIN_HEIGHT_REM = 4.9


class ModWebStatusMixin(
    ModWebStatusPagesMixin,
    ModWebStatusUtilityLauncherMixin,
    ModWebUserAppearanceMixin,
):
    def _render_error_page(
        self, *, ui: ModWebUi, title: str, detail: str, app_name: str | None = None,
        exception: Exception | None = None, node_name: str | None = None,
    ) -> NoReturn:
        if isinstance(exception, StarletteHTTPException):
            raise exception
        transient = exception is not None and self._remote_node_error_is_transient(exception)
        page = self._error_page_config(title=title, detail=detail, app_name=app_name)
        if transient:
            page = replace(
                page,
                support_text="The connection was interrupted. We will reopen this page when the node is ready.",
                badge_text="Reconnecting", badge_tone="warn",
            )
        raise StatusPageError(
            page, status_code=503 if transient else 500,
            recovery_node=node_name if transient else None,
            recovery_app=app_name if transient and node_name is not None else None,
        ) from exception

    def _render_remote_node_unavailable_page(
        self, *, ui: ModWebUi, node_name: str, exception: Exception, retry_url: str | None = None
    ) -> NoReturn:
        if isinstance(exception, StarletteHTTPException):
            raise exception
        transient = self._remote_node_error_is_transient(exception)
        page = self._remote_node_error_config(node_name=node_name, exception=exception, retry_url=retry_url)
        page = replace(page, detail_text=self._exception_detail_text(exception), detail_label="Exception")
        raise StatusPageError(page, status_code=503, recovery_node=node_name if transient else None) from exception

    def _render_node_unavailable_card(self, *, ui: ModWebUi, message: str) -> None:
        with ui.card().classes("mod-card mod-card-empty w-full"):
            with ui.row().classes("w-full items-start gap-4 p-5 flex-wrap"):
                ui.html(self._remote_node_unavailable_icon_markup()).classes("shrink-0")
                with ui.column().classes("min-w-0 gap-1"):
                    ui.label("Node unavailable").classes("text-base font-bold mod-title-small")
                    ui.label(message).classes("text-sm mod-subtitle break-words")
                    ui.label("Will keep trying in the background.").classes(
                        "text-xs uppercase tracking-[0.18em] mod-subtitle"
                    )

    async def _authorised_page_user(
        self, *, ui: ModWebUi, request: Request, required_level: Power_Level
    ) -> ModWebUser | None:
        user = self._auth.current_user(request) if self._auth.enabled else None
        if user is None:
            ui.navigate.to(sign_in_url(self._request_path(request)))
            return None
        if self._acl is None:
            self._render_error_page(
                ui=ui,
                title="Permissions unavailable",
                detail="The mod web UI started without Access_Control attached.",
            )
            return None
        if not self._acl.can(user.discord_id, required_level):
            self._render_forbidden_page(ui=ui, user=user, required_level=required_level)
            return None
        return user

    def _render_forbidden_page(self, *, ui: ModWebUi, user: ModWebUser, required_level: Power_Level) -> NoReturn:
        current_level = self._acl.level_of(user.discord_id) if self._acl is not None else Power_Level.guest
        raise StatusPageError(
            self._forbidden_page_config(current_level=current_level, required_level=required_level), status_code=403
        )

    @staticmethod
    def _user_header_surface_style() -> str:
        return (
            f"min-height: {_USER_HEADER_SURFACE_MIN_HEIGHT_REM:.2f}rem;"
            "width: 100%;"
            "display: flex; flex-direction: column; justify-content: space-between;"
            "padding: 0.5rem 0.75rem;"
            "box-sizing: border-box;"
            "border: 1px solid rgba(255,255,255,0.08);"
            "background: rgba(0,0,0,0.28);"
            "overflow: hidden;"
        )

    def _render_user_header(self, *, ui: ModWebUi, user: ModWebUser) -> None:
        display_name: str = self._web_display_name(user)
        avatar_uri: str = self._user_avatar_uri(user)
        with ui.element("div").classes("w-full mod-user-header-surface").style(self._user_header_surface_style()):
            with ui.column().classes("w-full h-full justify-between gap-2"):
                with ui.row().classes("items-center gap-2 no-wrap min-w-0"):
                    ui.html(self._user_avatar_markup(avatar_uri=avatar_uri, display_name=display_name))
                    with ui.column().classes("gap-1 min-w-0"):
                        ui.label(f"{display_name}").classes("text-sm text-white break-all leading-none")
                        self._badge(ui=ui, text=self._user_level_label(user), tone=self._user_level_tone(user))
                with ui.row().classes("w-full mod-user-plate-actions"):
                    self._render_user_home_button(ui=ui)
                    self._render_user_utility_launcher(
                        ui=ui,
                        user=user,
                        include_mirrors=(
                            self._user_has_level(user, Power_Level.user) and config.mirror_hosting_enabled()
                        ),
                    )

    def _render_user_home_button(self, *, ui: ModWebUi) -> None:
        def _handle_home_click(_: object | None = None) -> None:
            ui.navigate.to(self.index_path())

        home_button = ui.button("", on_click=_handle_home_click).props(
            "icon=home flat aria-label=Home"
        ).classes(
            f"{_USER_HEADER_ICON_BUTTON_CLASSES} mod-user-home-button"
        )
        ModWebUiHelpersMixin._attach_badge_tooltip(ui=ui, target=home_button, text="Home")
