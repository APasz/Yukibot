from __future__ import annotations

from dataclasses import dataclass

from apps._name_files import NAMES_EDITOR_APP_SCOPES
from .runtime_imports import replace
from .service_base import ModWebServiceSupport
from .types import (
    ModWebAppSectionKind,
    ModWebAppTabContext,
    ModWebAppTabDefinition,
    ModWebBasePageModel,
    ModWebPageModel,
)
from .utils import _resolve_app_scope


@dataclass(frozen=True, slots=True)
class _BuiltinTabPresentation:
    page_order: int
    icon: str


_BUILTIN_TAB_PRESENTATIONS: dict[ModWebAppSectionKind, _BuiltinTabPresentation] = {
    ModWebAppSectionKind.MODS: _BuiltinTabPresentation(100, "extension"),
    ModWebAppSectionKind.CONFIGS: _BuiltinTabPresentation(200, "description"),
    ModWebAppSectionKind.SETTINGS: _BuiltinTabPresentation(300, "tune"),
    ModWebAppSectionKind.SAVES: _BuiltinTabPresentation(400, "save"),
    ModWebAppSectionKind.CONSOLE: _BuiltinTabPresentation(500, "terminal"),
    ModWebAppSectionKind.CHAT: _BuiltinTabPresentation(600, "forum"),
}


class ModWebTabsMixin(ModWebServiceSupport):
    def _page_tabs(self, model: ModWebBasePageModel) -> tuple[ModWebAppTabDefinition, ...]:
        if model.tabs:
            return self._sorted_page_tabs(model.tabs)
        return self._resolved_page_tabs(model)

    def _page_model_with_tabs(self, model: ModWebBasePageModel) -> ModWebBasePageModel:
        return replace(model, tabs=self._resolved_page_tabs(model))

    def _resolved_page_tabs(self, model: ModWebBasePageModel) -> tuple[ModWebAppTabDefinition, ...]:
        context: ModWebAppTabContext = self._page_tab_context(model)
        definitions: tuple[ModWebAppTabDefinition, ...] = (
            self._built_in_page_tab_definitions(model)
            + self._additional_app_tab_definitions(
                context=context,
                is_detail_page=isinstance(model, ModWebPageModel),
            )
        )
        return self._sorted_page_tabs(definitions)

    def _additional_app_tab_definitions(
        self,
        *,
        context: ModWebAppTabContext,
        is_detail_page: bool,
    ) -> tuple[ModWebAppTabDefinition, ...]:
        definitions: list[ModWebAppTabDefinition] = []
        if context.supports_blueprints:
            definitions.append(
                ModWebAppTabDefinition.custom(
                    tab_id="blueprints",
                    label="Blueprints",
                    page_order=450,
                    icon="account_tree",
                    render_handler_name="_render_blueprints_section",
                    badge_handler_name="_blueprint_tab_badges",
                )
            )
        if is_detail_page and self._names_tab_available(context):
            definitions.append(
                ModWebAppTabDefinition.custom(
                    tab_id="names",
                    label="Names",
                    page_order=430,
                    icon="badge",
                    render_handler_name="_render_names_section",
                )
            )
        return tuple(definitions)

    @staticmethod
    def _page_tab_context(model: ModWebBasePageModel) -> ModWebAppTabContext:
        return ModWebAppTabContext(
            app_name=model.app_name,
            app_scope=model.app_scope,
            supports_blueprints=model.blueprints is not None,
            supports_names=model.name_groups is not None,
        )

    @classmethod
    def _names_tab_available(cls, context: ModWebAppTabContext) -> bool:
        return context.supports_names and cls._resolved_context_scope(context) in NAMES_EDITOR_APP_SCOPES

    @staticmethod
    def _resolved_context_scope(context: ModWebAppTabContext) -> str:
        return _resolve_app_scope(app_name=context.app_name, app_scope=context.app_scope)

    def _built_in_page_tab_definitions(self, model: ModWebBasePageModel) -> tuple[ModWebAppTabDefinition, ...]:
        definitions: list[ModWebAppTabDefinition] = []
        if isinstance(model, ModWebPageModel):
            definitions.append(self._builtin_tab_definition(ModWebAppSectionKind.MODS))
        if model.supports_configs:
            definitions.append(self._builtin_tab_definition(ModWebAppSectionKind.CONFIGS))
        if model.settings is not None:
            definitions.append(self._builtin_tab_definition(ModWebAppSectionKind.SETTINGS))
        if model.saves is not None:
            definitions.append(self._builtin_tab_definition(ModWebAppSectionKind.SAVES))
        if model.console_actions is not None:
            definitions.append(self._builtin_tab_definition(ModWebAppSectionKind.CONSOLE))
        if model.supports_chat:
            definitions.append(self._builtin_tab_definition(ModWebAppSectionKind.CHAT))
        return tuple(definitions)

    @staticmethod
    def _builtin_tab_definition(section_kind: ModWebAppSectionKind) -> ModWebAppTabDefinition:
        presentation: _BuiltinTabPresentation = _BUILTIN_TAB_PRESENTATIONS[section_kind]
        return ModWebAppTabDefinition.builtin(
            builtin_kind=section_kind,
            page_order=presentation.page_order,
            icon=presentation.icon,
        )

    @staticmethod
    def _validate_unique_tab_ids(definitions: tuple[ModWebAppTabDefinition, ...]) -> None:
        seen_tab_ids: set[str] = set()
        for definition in definitions:
            tab_key: str = definition.tab_id.casefold()
            if tab_key in seen_tab_ids:
                raise ValueError(f"Duplicate app tab id: {definition.tab_id}")
            seen_tab_ids.add(tab_key)

    @staticmethod
    def _sorted_page_tabs(definitions: tuple[ModWebAppTabDefinition, ...]) -> tuple[ModWebAppTabDefinition, ...]:
        ModWebTabsMixin._validate_unique_tab_ids(definitions)
        return tuple(
            sorted(
                definitions,
                key=lambda definition: (
                    definition.page_order,
                    definition.label.casefold(),
                    definition.tab_id.casefold(),
                ),
            )
        )
