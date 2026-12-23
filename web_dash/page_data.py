"""Transport-independent data loaded for an app page."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from apps.factorio.node_api import NodeFactorioGenerationState
from apps.satisfactory.node_api import NodeBlueprintList
from node_api.app_state import NodeAppEntry, NodeAppRuntimeSummary
from node_api.console import NodeConsoleActionList
from apps._config_models import ConfigCatalogue, NodeFactorioModSettings
from node_api.files import NodeSaveList
from node_api.mod import NodeModList
from node_api.settings import NodeSettingList

from apps._names import NameGroup
from .types import (
    ModWebBasePageModel,
    ModWebMinecraftItemRegistrySummary,
    ModWebMinecraftRecipeBookSummary,
    ModWebNodeLink,
    ModWebPageLoadWarning,
    ModWebSevenDaysSandboxOptionsSummary,
)


@dataclass(frozen=True, slots=True)
class AppPageData:
    app_entry: NodeAppEntry
    configs: ConfigCatalogue
    saves: NodeSaveList | None
    blueprints: NodeBlueprintList | None
    settings: NodeSettingList | None
    console_actions: NodeConsoleActionList | None
    app_start_blocked: bool
    mods: NodeModList | None
    runtime_summary: NodeAppRuntimeSummary | None = None
    minecraft_recipes: ModWebMinecraftRecipeBookSummary | None = None
    minecraft_item_registry: ModWebMinecraftItemRegistrySummary | None = None
    sevendays_sandbox_options: ModWebSevenDaysSandboxOptionsSummary | None = None
    name_groups: tuple[NameGroup, ...] | None = None
    factorio_generation: NodeFactorioGenerationState | None = None
    factorio_mod_settings: NodeFactorioModSettings | None = None
    load_warnings: tuple[ModWebPageLoadWarning, ...] = ()

    @property
    def app_stats(self) -> NodeAppRuntimeSummary | None:
        return self.runtime_summary if self.mods is None else self.mods.app_stats


class AppPageModelBuilder[PageModel: ModWebBasePageModel](Protocol):
    def __call__(
        self,
        *,
        node: ModWebNodeLink,
        page_data: AppPageData,
        can_write_map_annotations: bool,
        chat_url: str | None,
    ) -> PageModel: ...
