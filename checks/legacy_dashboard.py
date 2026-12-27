"""Compose the retired widget mixins only for their remaining regression tests."""

from __future__ import annotations

from html import escape

from nicegui.elements.dialog import Dialog

from mod_web_auth import ModWebUser
from node_api.mod import NodeModEntry
from web_dash.app_page import ModWebAppPageMixin
from web_dash.editors import ModWebEditorsMixin
from web_dash.mod_browser import ModBrowser
from web_dash.mod_info import ModInfoDialog
from web_dash.mod_page_context import ModPageContext
from web_dash.nicegui_protocols import ModWebUi
from web_dash.page_handlers import ModWebPageHandlersMixin
from web_dash.service import ModWebService
from web_dash.status import ModWebStatusMixin
from web_dash.types import ModWebPageModel
from web_dash.ui_helpers import ModWebUiHelpersMixin


class LegacyDashboard(
    ModWebService,
    ModWebPageHandlersMixin,
    ModWebStatusMixin,
    ModWebAppPageMixin,
    ModWebEditorsMixin,
    ModWebUiHelpersMixin,
):
    def _render_mods_section(
        self,
        *,
        ui: ModWebUi,
        model: ModWebPageModel,
        user: ModWebUser,
    ) -> None:
        ModBrowser(
            page=ModPageContext.create(ui=ui, model=model, user=user),
            services=self,
        ).render()

    def _render_mod_info_dialog(
        self,
        *,
        ui: ModWebUi,
        entry: NodeModEntry,
        model: ModWebPageModel,
        user: ModWebUser,
    ) -> Dialog:
        return ModInfoDialog(
            page=ModPageContext.create(ui=ui, model=model, user=user),
            entry=entry,
            services=self,
        ).dialog

    @staticmethod
    def _user_avatar_markup(*, avatar_uri: str, display_name: str) -> str:
        avatar_alt = escape(f"{display_name} avatar", quote=True)
        return (
            "<img"
            f' class="mod-user-avatar" src="{escape(avatar_uri, quote=True)}"'
            f' alt="{avatar_alt}" loading="lazy" referrerpolicy="no-referrer">'
        )
