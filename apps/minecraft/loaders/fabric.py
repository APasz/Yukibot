"""Fabric Meta discovery and server launcher installation."""

import zipfile
from pathlib import Path
from threading import Event
from typing import override

from pydantic import AliasPath, BaseModel, ConfigDict, Field, TypeAdapter

from apps._install_types import LoaderVersionKey, MinecraftLoader, MinecraftLoaderCatalog, require_loader_support
from apps.minecraft.files import managed_path, manifest_attributes
from apps.minecraft.loaders.base import (
    CatalogSnapshot, LaunchSpec, LoaderInstall, build_catalog, classpath_library, fetch_catalog,
)

_FABRIC_META = "https://meta.fabricmc.net/v2/versions/loader"
_FABRIC_INSTALLER = "https://maven.fabricmc.net/net/fabricmc/fabric-installer/2.0.1/fabric-installer-2.0.1.jar"
_FABRIC_INSTALLER_SHA256 = "156f5daf48d3a50157c79259cb5221ccb775a19ce7ccfb2ebc4c4284e2715f71"
_FABRIC_LIBRARIES = Path("libraries/net/fabricmc")
_LOADER = _FABRIC_LIBRARIES / "fabric-loader"
_INTERMEDIARY = _FABRIC_LIBRARIES / "intermediary"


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
            main_class = attributes.get("main-class")
            if not main_class:
                raise ValueError("The Fabric launcher has no main class.")
            entry_point = main_class.replace(".", "/") + ".class"
            self._reject_shadowed_class(archive, entry_point)
        library = _LOADER / self.version / f"fabric-loader-{self.version}.jar"
        classpath = dict.fromkeys(map(classpath_library, attributes.get("class-path", "").split()))
        if [path for path in classpath if path.is_relative_to(_LOADER)] != [library]:
            raise ValueError("The Fabric launcher does not use the selected loader.")
        # Java loads the first matching class in manifest order.
        before_loader = True
        for path in classpath:
            required_member = None
            if path == library:
                before_loader = False
                required_member = entry_point
            elif path.is_relative_to(_INTERMEDIARY):
                # Older releases ship a mapping resource instead of Java classes.
                required_member = "mappings/mappings.tiny"
            self._verify_library(
                path, cancelled, required_member=required_member, exclude_class=entry_point if before_loader else None,
            )
        return LaunchSpec(("-jar", launcher.name), (Path(launcher.name), *classpath))
