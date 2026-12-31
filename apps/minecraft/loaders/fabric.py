"""Fabric Meta discovery and server launcher installation."""

import zipfile
from pathlib import Path
from threading import Event
from typing import override

from pydantic import AliasPath, BaseModel, ConfigDict, Field, TypeAdapter

from apps._install_types import LoaderVersionKey, MinecraftLoader, MinecraftLoaderCatalog, require_loader_support
from apps.minecraft.files import managed_path, manifest_attributes
from apps.minecraft.loaders.base import (
    CatalogSnapshot, LaunchSpec, LoaderInstall, build_catalog, classpath_library, fetch_catalog, verify_library,
)

_FABRIC_META = "https://meta.fabricmc.net/v2/versions/loader"
_FABRIC_INSTALLER = "https://maven.fabricmc.net/net/fabricmc/fabric-installer/2.0.1/fabric-installer-2.0.1.jar"
_FABRIC_INSTALLER_SHA256 = "156f5daf48d3a50157c79259cb5221ccb775a19ce7ccfb2ebc4c4284e2715f71"


class _FabricVersion(BaseModel):
    model_config = ConfigDict(strict=True)
    version: str = Field(validation_alias=AliasPath("loader", "version"))
    stable: bool = Field(validation_alias=AliasPath("loader", "stable"))


_FABRIC_VERSIONS = TypeAdapter(tuple[_FabricVersion, ...])


class FabricInstall(LoaderInstall):
    __slots__ = ()
    loader = MinecraftLoader.FABRIC

    @classmethod
    @override
    async def fetch_catalog(cls, game_version: str) -> CatalogSnapshot:
        return await fetch_catalog(game_version, cls.loader, f"{_FABRIC_META}/{game_version}", cls.parse_catalog)

    @classmethod
    def parse_catalog(cls, data: bytes, game_version: str) -> MinecraftLoaderCatalog:
        support = require_loader_support(game_version, cls.loader)
        recommended: LoaderVersionKey | None = None
        versions: dict[str, LoaderVersionKey] = {}
        # Fabric only flags the recommended release. Keep older finals for pinned packs.
        for entry in _FABRIC_VERSIONS.validate_json(data):
            key = support.version_key(entry.version)
            if key is None:
                continue
            versions[entry.version] = key
            if entry.stable and "-" not in entry.version and (recommended is None or key > recommended):
                recommended = key

        return build_catalog(game_version, cls.loader, versions, stable_through=recommended)

    @property
    @override
    def server_jar(self) -> Path:
        return managed_path(self.directory, Path("server.jar"))

    @override
    async def installer_source(self) -> tuple[str, str]:
        return _FABRIC_INSTALLER, _FABRIC_INSTALLER_SHA256

    @override
    def install(self, installer: Path, cancelled: Event) -> LaunchSpec:
        arguments = ("server", "-dir", ".", "-mcversion", self.game_version, "-loader", self.version)
        self._run_installer(installer, arguments, cancelled)
        launcher = managed_path(self.directory, Path("fabric-server-launch.jar"))
        with zipfile.ZipFile(launcher) as archive:
            attributes = manifest_attributes(archive)
        library = f"libraries/net/fabricmc/fabric-loader/{self.version}/fabric-loader-{self.version}.jar"
        main_class = attributes.get("main-class")
        classpath = attributes.get("class-path", "").split()
        if not main_class or library not in classpath:
            raise ValueError("The Fabric launcher does not use the selected loader.")
        files = [Path(launcher.name)]
        for entry in classpath:
            required_member = None
            if entry == library:
                required_member = main_class.replace(".", "/") + ".class"
            elif entry.startswith("libraries/net/fabricmc/intermediary/"):
                # Older releases ship a mapping resource instead of Java classes.
                required_member = "mappings/mappings.tiny"
            path = classpath_library(entry)
            verify_library(self.directory, path, required_member=required_member)
            files.append(path)
        return LaunchSpec(("-jar", launcher.name), tuple(files))
