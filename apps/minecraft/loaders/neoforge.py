"""NeoForge Maven discovery and server coordinates."""

from typing import override

from pydantic import BaseModel

from apps._install_types import MinecraftLoader, MinecraftLoaderCatalog
from apps.minecraft.loaders.base import CatalogSnapshot, build_catalog, fetch_catalog
from apps.minecraft.loaders.forge_base import ForgeServerInstall

_NEO_MAVEN = "https://maven.neoforged.net"


class _NeoVersions(BaseModel):
    versions: tuple[str, ...]


class NeoForgeInstall(ForgeServerInstall):
    __slots__ = ()
    loader = MinecraftLoader.NEOFORGE
    repository = f"{_NEO_MAVEN}/releases"
    artifact = "net/neoforged/neoforge"

    @classmethod
    @override
    async def fetch_catalog(cls, game_version: str) -> CatalogSnapshot:
        url = f"{_NEO_MAVEN}/api/maven/versions/releases/{cls.artifact}"
        return await fetch_catalog(game_version, cls.loader, url, cls.parse_catalog)

    @classmethod
    def parse_catalog(cls, data: bytes, game_version: str) -> MinecraftLoaderCatalog:
        releases = _NeoVersions.model_validate_json(data).versions
        return build_catalog(game_version, cls.loader, cls.supported_builds(game_version, releases))

    @property
    @override
    def artifact_version(self) -> str:
        return self.version

    @property
    @override
    def profile_version(self) -> str:
        return self._artifact_name
