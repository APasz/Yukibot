"""User utility-menu UI helpers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

from nicegui.element import Element

from mod_web_auth import ModWebUser
from user_preferences import ModWebUserPlateAction

from .nicegui_protocols import ModWebUi
from .service_base import ModWebServiceSupport
from .ui_helpers import ModWebUiHelpersMixin
from .user_plate import available_user_plate_actions


_USER_HEADER_ICON_BUTTON_CLASSES = (
    "mod-list-button secondary mod-user-header-icon-button px-3 py-2"
)

type _UtilityAction = Callable[[], None]


@dataclass(frozen=True, slots=True)
class _UtilityActionSpec:
    """A user action shared by the header plate and its utilities menu."""

    label: str
    icon: str | None
    action: _UtilityAction
    plate_action: ModWebUserPlateAction | None = None


class ModWebStatusUtilityLauncherMixin(ModWebServiceSupport):
    def _render_user_utility_launcher(
        self,
        *,
        ui: ModWebUi,
        user: ModWebUser,
        include_mirrors: bool = False,
    ) -> None:
        def _link_action(href: str) -> _UtilityAction:
            def _open() -> None:
                ui.navigate.to(href)

            return _open

        action_specs: list[_UtilityActionSpec] = []
        for spec in available_user_plate_actions(
            has_level=lambda level: self._user_has_level(user, level), include_mirrors=include_mirrors
        ):
            action_specs.append(
                _UtilityActionSpec(
                    label=spec.label, icon=spec.icon, action=_link_action(spec.href), plate_action=spec.action
                )
            )

        def _action_handler(action: _UtilityAction, close: Callable[[], object] | None = None) -> Callable[[object], None]:
            def _on_click(_: object) -> None:
                if close is not None:
                    close()
                action()

            return _on_click

        selected_plate_actions = self._backend.user_settings_for(user_id=user.discord_id).user_plate.visible_actions
        for action_spec in action_specs:
            if action_spec.plate_action not in selected_plate_actions:
                continue
            if action_spec.icon is None:
                continue
            plate_button = ui.button("", on_click=_action_handler(action_spec.action)).props(
                f'icon={action_spec.icon} flat aria-label="{action_spec.label}"'
            ).classes(f"{_USER_HEADER_ICON_BUTTON_CLASSES} mod-user-plate-button")
            ModWebUiHelpersMixin._attach_badge_tooltip(
                ui=ui,
                target=plate_button,
                text=action_spec.label,
            )

        menu_factory = getattr(ui, "menu", None)
        if callable(menu_factory):
            create_menu = cast(Callable[[], Element], menu_factory)

            utility_button = (
                ui.button("")
                .props("icon=menu flat aria-label=Utilities")
                .classes(f"{_USER_HEADER_ICON_BUTTON_CLASSES} mod-user-menu-button")
            )
            ModWebUiHelpersMixin._attach_badge_tooltip(ui=ui, target=utility_button, text="Utilities")
            with utility_button:
                with create_menu().classes("mod-chat-entry-menu min-w-[13rem]"):
                    for action_spec in action_specs:
                        item_classes = "mod-chat-entry-menu-item"
                        if action_spec.icon is not None:
                            item_classes += " mod-user-utility-menu-item"
                        menu_item = ui.menu_item(
                            action_spec.label,
                            on_click=_action_handler(action_spec.action),
                        ).classes(item_classes)
                        if action_spec.icon is not None:
                            with menu_item:
                                with ui.item_section().props("avatar"):
                                    ui.icon(action_spec.icon).classes("text-base")
            return

        with ui.dialog() as utility_dialog:
            with ui.card().classes("mod-card mod-dialog-card"):
                with ui.column().classes("w-full gap-2 p-4"):
                    ui.label("Tray Tools").classes("text-lg font-black mod-title-small")
                    for action_spec in action_specs:
                        button = ui.button(
                            action_spec.label,
                            on_click=_action_handler(action_spec.action, utility_dialog.close),
                        ).classes(
                            "mod-list-button secondary w-full"
                        )
                        if action_spec.icon is not None:
                            button.props(f"icon={action_spec.icon}")

        utility_button = ui.button("", on_click=utility_dialog.open).props("icon=menu flat aria-label=Utilities").classes(
            f"{_USER_HEADER_ICON_BUTTON_CLASSES} mod-user-menu-button"
        )
        ModWebUiHelpersMixin._attach_badge_tooltip(ui=ui, target=utility_button, text="Utilities")
