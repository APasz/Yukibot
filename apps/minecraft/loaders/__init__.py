"""Select server software and cache each node's published build lists."""

from pathlib import Path
from typing import Final

from apps._install_types import (
    InstallableLoader, MinecraftLoaderBuild, MinecraftLoaderCatalog, require_loader_support,
)
from apps._release_cache import ReleaseCache
from apps.minecraft.loaders.base import LoaderInstall, java_environment as java_environment
from apps.minecraft.loaders.fabric import FabricInstall
from apps.minecraft.loaders.neoforge import NeoForgeInstall
from apps.minecraft.loaders.vanilla import VanillaInstall

_PROVIDERS: Final[dict[InstallableLoader, type[LoaderInstall]]] = {
    provider.loader: provider for provider in (FabricInstall, NeoForgeInstall)
}
_cache: dict[tuple[str, InstallableLoader], ReleaseCache[MinecraftLoaderCatalog]] = {}


def server_install(
    build: MinecraftLoaderBuild | None, game_version: str, directory: Path, java: Path,
) -> VanillaInstall | LoaderInstall:
    if build is None:
        return VanillaInstall(game_version, directory)
    return _PROVIDERS[build.loader](build.version, game_version, directory, java)


async def loader_catalog(game_version: str, loader: InstallableLoader) -> MinecraftLoaderCatalog:
    require_loader_support(game_version, loader)
    key = game_version, loader
    if key not in _cache:
        _cache[key] = ReleaseCache()
    return await _cache[key].for_install(
        lambda: _PROVIDERS[loader].discover(game_version), name=f"minecraft-{game_version}-{loader}",
    )


async def validate_build(game_version: str, build: MinecraftLoaderBuild) -> None:
    catalog = await loader_catalog(game_version, build.loader)
    if build.version not in catalog.stable and build.version not in catalog.prereleases:
        raise ValueError(f"{build.loader.display_name} {build.version} is unavailable for Minecraft {game_version}.")
