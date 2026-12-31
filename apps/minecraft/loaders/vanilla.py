"""Launch the verified Mojang server directly."""

from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from apps._install_types import MinecraftLoader
from apps.minecraft.files import managed_path
from apps.minecraft.loaders.base import LaunchSpec


@dataclass(frozen=True, slots=True)
class VanillaInstall:
    game_version: str
    directory: Path
    loader: ClassVar = MinecraftLoader.VANILLA
    version: ClassVar[None] = None

    @property
    def server_jar(self) -> Path:
        return managed_path(self.directory, Path(f"server-{self.game_version}.jar"))

    async def prepare(self, _server_sha1: str) -> LaunchSpec:
        return LaunchSpec(("-jar", self.server_jar.name))
