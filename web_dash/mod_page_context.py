from __future__ import annotations

from dataclasses import dataclass

from apps._config import AppModCapabilities, mod_capabilities_for_scope
from mod_web_auth import ModWebUser

from .nicegui_protocols import ModWebUi
from .types import ModWebPageModel

VIRTUALIZED_LIST_MIN_ITEMS = 50


@dataclass(frozen=True, slots=True)
class ModPageContext:
    """Immutable page identity shared by independently owned mods features."""

    ui: ModWebUi
    model: ModWebPageModel
    user: ModWebUser
    capabilities: AppModCapabilities

    @classmethod
    def create(
        cls, *, ui: ModWebUi, model: ModWebPageModel, user: ModWebUser
    ) -> ModPageContext:
        return cls(
            ui=ui,
            model=model,
            user=user,
            capabilities=mod_capabilities_for_scope(model.app_scope),
        )

    @property
    def is_minecraft_app(self) -> bool:
        return (
            self.model.app_scope is not None
            and self.model.app_scope.casefold() == "minecraft"
        )


@dataclass(frozen=True, slots=True)
class ModDependencySelectionSummary:
    dependency_count: int
    selected_count: int
    installed_count: int
