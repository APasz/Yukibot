"""Minecraft Forge releases and executable server launchers for Java 8."""

import asyncio
import hashlib
import zipfile
from pathlib import Path
from threading import Event
from typing import Final, override

from pydantic import BaseModel, OnErrorOmit, TypeAdapter

from _async_utils import run_blocking_owned
from apps._install_types import MINECRAFT_LOADERS, MinecraftLoader, MinecraftLoaderCatalog
from apps._release_cache import ReleaseCache
from apps._release_download import release_metadata
from apps.minecraft.files import managed_path, manifest_attributes
from apps.minecraft.loaders.base import CatalogSnapshot, LaunchSpec, build_catalog, classpath_library
from apps.minecraft.loaders.forge_base import ForgeServerInstall

# A malformed entry must only disable its own game release.
_VERSIONS = TypeAdapter(dict[str, OnErrorOmit[tuple[str, ...]]])
_catalogs = ReleaseCache[dict[str, MinecraftLoaderCatalog]]()
_HASH_CHUNK_BYTES = 256 * 1024
_LAUNCH_WRAPPER = "net.minecraftforge.fml.relauncher.ServerLaunchWrapper"
_LEGACY_LAUNCHERS: Final = {
    "1.12.2": _LAUNCH_WRAPPER,
    "1.16.5": "net.minecraftforge.server.ServerMain",
}


class _Promotions(BaseModel):
    promos: dict[str, OnErrorOmit[str]]


class ForgeInstall(ForgeServerInstall):
    __slots__ = ()
    loader = MinecraftLoader.FORGE
    repository = "https://maven.minecraftforge.net"
    artifact = "net/minecraftforge/forge"

    @classmethod
    @override
    def cached_catalog(cls, game_version: str, max_age_seconds: int) -> CatalogSnapshot | None:
        snapshot = _catalogs.cached(max_age_seconds)
        if snapshot is None or game_version not in snapshot.value:
            return None
        return snapshot.map(lambda catalogs: catalogs[game_version])

    @classmethod
    @override
    async def fetch_catalog(cls, game_version: str) -> CatalogSnapshot:
        snapshot = await _catalogs.fetch(cls._fetch_catalogs, name="minecraft-forge")
        if game_version not in snapshot.value:
            raise ValueError(f"Forge has no valid recommended build for Minecraft {game_version}.")
        return snapshot.map(lambda catalogs: catalogs[game_version])

    @classmethod
    async def _fetch_catalogs(cls) -> dict[str, MinecraftLoaderCatalog]:
        files = f"https://files.minecraftforge.net/{cls.artifact}"
        try:
            async with asyncio.TaskGroup() as group:
                releases = group.create_task(release_metadata(
                    _VERSIONS.validate_json, url=f"{files}/maven-metadata.json", label="Forge",
                ))
                promotions = group.create_task(release_metadata(
                    _Promotions.model_validate_json, url=f"{files}/promotions_slim.json", label="Forge",
                ))
        except* ValueError as errors:
            raise ValueError(str(errors.exceptions[0])) from errors
        return await run_blocking_owned(cls._parse_catalogs, releases.result(), promotions.result())

    @classmethod
    def _parse_catalogs(
        cls, releases: dict[str, tuple[str, ...]], promotions: _Promotions,
    ) -> dict[str, MinecraftLoaderCatalog]:
        """Keep valid game releases available if a different recommendation is missing."""
        catalogs: dict[str, MinecraftLoaderCatalog] = {}
        for game, loaders in MINECRAFT_LOADERS.items():
            if cls.loader not in loaders:
                continue
            recommended = promotions.promos.get(f"{game}-recommended")
            if not recommended or "-" in recommended:
                continue
            prefix = f"{game}-"
            versions = cls.supported_builds(game, (
                release.removeprefix(prefix) for release in releases.get(game, ()) if release.startswith(prefix)
            ))
            if recommended in versions:
                catalogs[game] = build_catalog(game, cls.loader, versions, stable_through=versions[recommended])
        return catalogs

    @property
    @override
    def artifact_version(self) -> str:
        return f"{self.game_version}-{self.version}"

    @property
    @override
    def profile_version(self) -> str:
        return f"{self.game_version}-forge-{self.version}"

    @property
    @override
    def server_jar(self) -> Path:
        if self.game_version in _LEGACY_LAUNCHERS:
            return managed_path(self.directory, Path(f"minecraft_server.{self.game_version}.jar"))
        return super().server_jar

    @override
    def install(self, installer: Path, cancelled: Event) -> LaunchSpec:
        main_class = _LEGACY_LAUNCHERS.get(self.game_version)
        if main_class is None:
            return super().install(installer, cancelled)

        name = f"{self._artifact_name}.jar"
        with zipfile.ZipFile(installer) as archive:
            profile = self._read_profile(archive)
            if profile.server_jar_path is not None or profile.path != f"net.minecraftforge:forge:{self.artifact_version}":
                raise ValueError("Unexpected Forge server installer profile.")
            with archive.open(f"maven/{self.artifact}/{self.artifact_version}/{name}") as embedded:
                expected = hashlib.sha256()
                while chunk := embedded.read(_HASH_CHUNK_BYTES):
                    self._check_cancelled(cancelled)
                    expected.update(chunk)

        self._run_installer(installer, ("--installServer",), cancelled)
        launcher = managed_path(self.directory, Path(name))
        with launcher.open("rb") as installed:
            if hashlib.file_digest(installed, "sha256").digest() != expected.digest():
                raise ValueError("The Forge launcher does not match the installer.")
        classpath = self._launcher_classpath(launcher, main_class)
        if main_class == _LAUNCH_WRAPPER:
            libraries = tuple(sorted(classpath))
            for path in libraries:
                self._verify_library(path, cancelled)
        else:
            libraries = self._verify_libraries(profile, classpath, set(), cancelled)
        return LaunchSpec(("-jar", name), (Path(name), *libraries))

    def _launcher_classpath(self, launcher: Path, main_class: str) -> set[Path]:
        with zipfile.ZipFile(launcher) as archive:
            attributes = manifest_attributes(archive)
            entry_point = main_class.replace(".", "/") + ".class"
            if attributes.get("main-class") != main_class or not archive.getinfo(entry_point).file_size:
                raise ValueError("Invalid Forge server entry point.")
        classpath = attributes.get("class-path", "").split()
        if main_class == _LAUNCH_WRAPPER:
            server_name = self.server_jar.name
            if server_name not in classpath:
                raise ValueError("The Forge launcher does not reference the selected Minecraft server.")
            classpath.remove(server_name)
        if not classpath:
            raise ValueError("The Forge launcher has no libraries.")
        return set(map(classpath_library, classpath))
