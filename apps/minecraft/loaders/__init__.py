"""Select server software and validate builds against the node's catalog."""

from pathlib import Path
from typing import Final

from apps._install_types import (
    InstallableLoader, MinecraftLoaderBuild, MinecraftLoaderCatalog, require_loader_support,
)
from apps.minecraft.loaders.base import LoaderInstall, java_environment as java_environment
from apps.minecraft.loaders.fabric import FabricInstall
from apps.minecraft.loaders.forge import ForgeInstall
from apps.minecraft.loaders.neoforge import NeoForgeInstall
from apps.minecraft.loaders.vanilla import VanillaInstall

_PROVIDERS: Final[dict[InstallableLoader, type[LoaderInstall]]] = {
    provider.loader: provider for provider in (FabricInstall, ForgeInstall, NeoForgeInstall)
}


def server_install(
    build: MinecraftLoaderBuild | None, game_version: str, directory: Path, java: Path,
) -> VanillaInstall | LoaderInstall:
    if build is None:
        return VanillaInstall(game_version, directory)
    return _PROVIDERS[build.loader](build.version, game_version, directory, java)


def provider(game_version: str, loader: InstallableLoader) -> type[LoaderInstall]:
    require_loader_support(game_version, loader)
    return _PROVIDERS[loader]


async def loader_catalog(game_version: str, loader: InstallableLoader) -> MinecraftLoaderCatalog:
    return await provider(game_version, loader).discover(game_version)


async def validate_build(game_version: str, build: MinecraftLoaderBuild) -> None:
    catalog = await loader_catalog(game_version, build.loader)
    if build.version not in catalog.stable and build.version not in catalog.prereleases:
        raise ValueError(f"{build.loader.display_name} {build.version} is unavailable for Minecraft {game_version}.")
