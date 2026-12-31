"""Shared Forge and NeoForge verification and modern argument-file launch."""

import re
import shlex
import zipfile
from abc import ABC, abstractmethod
from collections.abc import Iterable
from pathlib import Path
from threading import Event
from typing import ClassVar, override

from pydantic import BaseModel, Field, ValidationError

from apps._install_types import LoaderVersionKey, require_loader_support
from apps._release_download import release_metadata
from apps.minecraft.files import managed_path
from apps.minecraft.loaders.base import LoaderInstall, classpath_library, verify_library

_SERVER_PATH = "{LIBRARY_DIR}/net/minecraft/server/{MINECRAFT_VERSION}/server-{MINECRAFT_VERSION}.jar"


class _InstallerProfile(BaseModel):
    minecraft: str
    version: str
    server_jar_path: str | None = Field(default=None, alias="serverJarPath")
    path: str | None = None


def _sha256(data: bytes) -> str:
    digest = data.strip()
    if not re.fullmatch(rb"[0-9a-f]{64}", digest):
        raise ValueError("Invalid installer checksum.")
    return digest.decode("ascii")


def _launch_libraries(arguments: bytes) -> tuple[set[Path], set[Path]]:
    """Read the Java module path and Forge class path from the verified installer."""
    modules: set[Path] = set()
    libraries: set[Path] = set()
    tokens = iter(shlex.split(arguments.decode("utf-8"), comments=True))
    for token in tokens:
        if token in ("-p", "--module-path"):
            modules.update(map(classpath_library, next(tokens, "").split(":")))
        elif token.startswith("-DlegacyClassPath="):
            libraries.update(map(classpath_library, token.partition("=")[2].split(":")))
    if not modules or not libraries:
        raise ValueError("Missing Minecraft module path or class path.")
    return modules, libraries - modules


class ForgeServerInstall(LoaderInstall, ABC):
    __slots__ = ()
    repository: ClassVar[str]
    artifact: ClassVar[str]

    @classmethod
    def supported_builds(cls, game_version: str, releases: Iterable[str]) -> dict[str, LoaderVersionKey]:
        support = require_loader_support(game_version, cls.loader)
        return {version: key for version in releases if (key := support.version_key(version)) is not None}

    @property
    @abstractmethod
    def artifact_version(self) -> str: ...

    @property
    @abstractmethod
    def profile_version(self) -> str: ...

    @property
    @override
    def server_jar(self) -> Path:
        name = _SERVER_PATH.format(LIBRARY_DIR="libraries", MINECRAFT_VERSION=self.game_version)
        return managed_path(self.directory, Path(name))

    @property
    def _artifact_name(self) -> str:
        return f"{self.loader.value}-{self.artifact_version}"

    @property
    def _libraries(self) -> Path:
        return Path("libraries") / self.artifact / self.artifact_version

    def _verify_libraries(self) -> None:
        for kind in ("server", "universal"):
            verify_library(self.directory, self._libraries / f"{self._artifact_name}-{kind}.jar")

    def _read_profile(self, archive: zipfile.ZipFile) -> _InstallerProfile:
        try:
            profile = _InstallerProfile.model_validate_json(archive.read("install_profile.json"))
        except ValidationError as error:
            raise ValueError(f"Invalid {self.loader.display_name} server installer profile.") from error
        if profile.minecraft != self.game_version or profile.version != self.profile_version:
            raise ValueError(f"Unexpected {self.loader.display_name} server installer profile.")
        return profile

    @override
    async def installer_source(self) -> tuple[str, str]:
        url = f"{self.repository}/{self.artifact}/{self.artifact_version}/{self._artifact_name}-installer.jar"
        checksum = await release_metadata(_sha256, url=f"{url}.sha256", label=f"{self.loader.display_name} checksum")
        return url, checksum

    @override
    def install(self, installer: Path, cancelled: Event) -> tuple[str, ...]:
        with zipfile.ZipFile(installer) as archive:
            profile = self._read_profile(archive)
            expected_args = archive.read("data/unix_args.txt")
        if profile.server_jar_path != _SERVER_PATH:
            raise ValueError(f"Unexpected {self.loader.display_name} server installer profile.")
        modules, libraries = _launch_libraries(expected_args)
        self._run_installer(installer, ("--installServer",), cancelled)
        args = self._libraries / "unix_args.txt"
        if (
            managed_path(self.directory, args).read_bytes() != expected_args
            or not managed_path(self.directory, Path("user_jvm_args.txt")).is_file()
        ):
            raise ValueError(f"Unexpected {self.loader.display_name} launch arguments.")
        self._verify_libraries()
        for module in modules:
            verify_library(self.directory, module)
        for library in libraries:
            # Native transports and Minecraft's extra resources ship without Java classes.
            verify_library(self.directory, library, allow_resources=True)
        return "@user_jvm_args.txt", f"@{args.as_posix()}"
