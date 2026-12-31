"""Wire types shared by the outdoor pool editor and the 7D2D adapter."""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from _json_data import MAX_SAFE_INTEGER
from apps._structured_settings import StructuredFieldBase
from spawn_abundance.models import GameName, Percentage, SpawnBiome as SpawnBiome, require_entities

_EditorPercentage = Annotated[Percentage, Field(le=MAX_SAFE_INTEGER)]


class SpawnAbundanceKey(StrEnum):
    CHUCK = "ChuckAbundance"
    RANCHER = "RancherAbundance"


class SpawnPoolRule(BaseModel):
    """Simple group overrides. A missing replacement inherits the default policy."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    biome: SpawnBiome
    group: GameName
    replacement_group: GameName | None = None
    enemies: Annotated[dict[GameName, _EditorPercentage], Field(min_length=1)]

    @field_validator("enemies")
    @classmethod
    def validate_enemies(cls, enemies: dict[str, int]) -> dict[str, int]:
        return dict(sorted(require_entities(enemies).items()))


class OutdoorPool(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    biome: SpawnBiome
    group: GameName
    enemies: tuple[GameName, ...]
    family: SpawnAbundanceKey | None = None
    family_enemies: tuple[GameName, ...] = ()
    replacement: GameName | None = None


class SpawnPoolsField(StructuredFieldBase):
    renderer: Literal["spawn-pools"] = "spawn-pools"
    value: tuple[SpawnPoolRule, ...]
    pools: tuple[OutdoorPool, ...]
    replacements: tuple[GameName, ...]
