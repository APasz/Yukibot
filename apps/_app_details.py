"""Validated app-property changes shared by management entry points."""

from __future__ import annotations

from pydantic import field_validator

import config
from apps._config import AppResourcePointProfile, normalise_activity_provider_ids, normalise_app_title_font
from apps._property_models import AppFriendlyName as AppFriendlyName, AppPropertyValues, StartupResource


class AppDetailsUpdate(AppPropertyValues):
    """Apply the node's capability and resource rules to a property edit."""

    steam_update_enabled: bool | None = None
    steam_update_selected_branch: str | None = None

    @field_validator("title_font_preset")
    @classmethod
    def _normalise_title_font(cls, value: str | None) -> str | None:
        return None if value is None else normalise_app_title_font(value)

    @field_validator("disabled_activity_provider_ids", mode="before")
    @classmethod
    def _normalise_activity_providers(cls, value: object) -> tuple[str, ...] | None:
        return None if value is None else normalise_activity_provider_ids(value)

    def resource_points(self) -> AppResourcePointProfile:
        """Resolve linked values while retaining explicit zero allocations."""
        running = config.ResourcePointSet(
            cpu_points=self.running_cpu_points,
            ram_points=self.running_ram_points,
        )
        startup_cpu = self.running_cpu_points if self.startup_cpu_points is None else self.startup_cpu_points
        startup_ram = self.running_ram_points if self.startup_ram_points is None else self.startup_ram_points
        pins: set[StartupResource] = set()
        if self.startup_cpu_points == self.running_cpu_points == 0:
            pins.add("cpu")
        if self.startup_ram_points == self.running_ram_points == 0:
            pins.add("ram")
        startup = (
            None
            if not pins and startup_cpu == self.running_cpu_points and startup_ram == self.running_ram_points
            else config.ResourcePointSet(cpu_points=startup_cpu, ram_points=startup_ram)
        )
        return AppResourcePointProfile(running=running, startup=startup, startup_pins=frozenset(pins))
