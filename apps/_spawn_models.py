"""Wire types shared by the outdoor pool editor and the Undead Legacy adapter."""

import re
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from apps._structured_settings import StructuredFieldBase

DEFAULT_ABUNDANCE = 100
Percentage = Annotated[int, Field(strict=True, ge=0, le=DEFAULT_ABUNDANCE)]
GAME_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
GameName = Annotated[str, Field(strict=True, pattern=GAME_NAME.pattern, max_length=128)]


class SpawnAbundanceKey(StrEnum):
    CHUCK = "ChuckAbundance"
    RANCHER = "RancherAbundance"


class SpawnBiome(StrEnum):
    FOREST = "pine_forest"
    BURNT_FOREST = "burnt_forest"
    DESERT = "desert"
    SNOW = "snow"
    WASTELAND = "wasteland"


class SpawnPoolRule(BaseModel):
    """Retained enemy shares in one biome pool; omitted replacement means no spawn."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    biome: SpawnBiome
    group: GameName
    replacement_group: GameName | None = None
    enemies: Annotated[dict[GameName, Percentage], Field(min_length=1)]

    @field_validator("enemies")
    @classmethod
    def validate_enemies(cls, enemies: dict[str, int]) -> dict[str, int]:
        if "none" in enemies:
            raise ValueError("The no-spawn entry is not an enemy.")
        return dict(sorted(enemies.items()))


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
