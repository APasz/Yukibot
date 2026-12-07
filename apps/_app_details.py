"""Validated app-property changes shared by management entry points."""

from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, field_validator

import config
from apps._config import (
    AppResourcePointProfile,
    normalise_activity_provider_ids,
    normalise_app_title_font,
    normalise_optional_text,
    validate_required_friendly_name,
)

type AppFriendlyName = Annotated[str, AfterValidator(validate_required_friendly_name)]


class AppDetailsUpdate(BaseModel):
    """A complete property edit; optional capability fields retain current values."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    friendly_name: AppFriendlyName
    notes: str | None = None
    lifecycle_notice_started: bool
    lifecycle_notice_stopped: bool
    lifecycle_notice_crashed: bool
    running_cpu_points: config.ResourcePointValue
    running_ram_points: config.ResourcePointValue
    startup_cpu_points: config.ResourcePointValue | None = None
    startup_ram_points: config.ResourcePointValue | None = None
    relay_notice_player_session: bool | None = None
    relay_notice_player_death: bool | None = None
    relay_notice_progress: bool | None = None
    relay_advancements_enabled: bool | None = None
    factorio_chat_relay_use_shout: bool | None = None
    rcon_requires_online_players: bool | None = None
    disabled_activity_provider_ids: tuple[str, ...] | None = None
    title_font_preset: str | None = None
    steam_update_enabled: bool | None = None
    steam_update_selected_branch: str | None = None

    @field_validator("notes")
    @classmethod
    def _normalise_notes(cls, value: str | None) -> str | None:
        return normalise_optional_text(value)

    @field_validator("title_font_preset")
    @classmethod
    def _normalise_title_font(cls, value: str | None) -> str | None:
        return None if value is None else normalise_app_title_font(value)

    @field_validator("disabled_activity_provider_ids", mode="before")
    @classmethod
    def _normalise_activity_providers(cls, value: object) -> tuple[str, ...] | None:
        return None if value is None else normalise_activity_provider_ids(value)

    def resource_points(self) -> AppResourcePointProfile:
        """Resolve partial startup overrides and omit an identical startup profile."""
        running = config.ResourcePointSet(
            cpu_points=self.running_cpu_points,
            ram_points=self.running_ram_points,
        )
        startup_cpu = self.running_cpu_points if self.startup_cpu_points is None else self.startup_cpu_points
        startup_ram = self.running_ram_points if self.startup_ram_points is None else self.startup_ram_points
        startup = (
            None
            if startup_cpu == self.running_cpu_points and startup_ram == self.running_ram_points
            else config.ResourcePointSet(cpu_points=startup_cpu, ram_points=startup_ram)
        )
        return AppResourcePointProfile(running=running, startup=startup)
