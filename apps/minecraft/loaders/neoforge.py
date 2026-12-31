"""NeoForge Maven discovery and argument-file installation."""

import re
import zipfile
from pathlib import Path
from threading import Event
from typing import override

from pydantic import BaseModel, Field

from apps._install_types import LoaderVersionKey, MinecraftLoader, MinecraftLoaderCatalog, require_loader_support
from apps._release_download import release_metadata
from apps.minecraft.files import managed_path
from apps.minecraft.loaders.base import LoaderInstall, build_catalog, verify_library

_NEO_MAVEN = "https://maven.neoforged.net"
_NEO_ARTIFACT = "releases/net/neoforged/neoforge"
_NEO_SERVER_PATH = "{LIBRARY_DIR}/net/minecraft/server/{MINECRAFT_VERSION}/server-{MINECRAFT_VERSION}.jar"


class _NeoVersions(BaseModel):
    versions: tuple[str, ...]


class _NeoProfile(BaseModel):
    minecraft: str
    version: str
    server_jar_path: str = Field(alias="serverJarPath")


def _sha256(data: bytes) -> str:
    if not re.fullmatch(rb"[0-9a-f]{64}", data.strip()):
        raise ValueError("Invalid NeoForge installer checksum.")
    return data.strip().decode("ascii")


class NeoForgeInstall(LoaderInstall):
    __slots__ = ()
    loader = MinecraftLoader.NEOFORGE
    catalog_url = f"{_NEO_MAVEN}/api/maven/versions/{_NEO_ARTIFACT}"

    @classmethod
    @override
    def parse_catalog(cls, data: bytes, game_version: str) -> MinecraftLoaderCatalog:
        support = require_loader_support(game_version, cls.loader)
        versions: dict[str, LoaderVersionKey] = {}
        for version in _NeoVersions.model_validate_json(data).versions:
            key = support.version_key(version)
            if key is not None:
                versions[version] = key
        return build_catalog(game_version, cls.loader, versions)

    @property
    @override
    def server_jar(self) -> Path:
        name = _NEO_SERVER_PATH.format(LIBRARY_DIR="libraries", MINECRAFT_VERSION=self.game_version)
        return managed_path(self.directory, Path(name))

    @override
    async def installer_source(self) -> tuple[str, str]:
        url = f"{_NEO_MAVEN}/{_NEO_ARTIFACT}/{self.version}/neoforge-{self.version}-installer.jar"
        checksum = await release_metadata(_sha256, url=f"{url}.sha256", label="NeoForge checksum")
        return url, checksum

    @override
    def install(self, installer: Path, cancelled: Event) -> tuple[str, ...]:
        with zipfile.ZipFile(installer) as archive:
            profile = _NeoProfile.model_validate_json(archive.read("install_profile.json"))
            expected_args = archive.read("data/unix_args.txt")
        if (
            profile.minecraft != self.game_version or profile.version != f"neoforge-{self.version}"
            or profile.server_jar_path != _NEO_SERVER_PATH
        ):
            raise ValueError("Unexpected NeoForge server installer profile.")
        self._run_installer(installer, ("--installServer",), cancelled)
        libraries = Path("libraries/net/neoforged/neoforge") / self.version
        for kind in ("server", "universal"):
            verify_library(self.directory, libraries / f"neoforge-{self.version}-{kind}.jar")
        args = libraries / "unix_args.txt"
        if (
            not expected_args.strip() or managed_path(self.directory, args).read_bytes() != expected_args
            or not managed_path(self.directory, Path("user_jvm_args.txt")).is_file()
        ):
            raise ValueError("Unexpected NeoForge launch arguments.")
        return "@user_jvm_args.txt", f"@{args.as_posix()}"
