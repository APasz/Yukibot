"""Discover and stage supported Minecraft server loaders on the owning node."""

import hashlib
import os
import re
import subprocess
import tempfile
import time
import zipfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Final, assert_never

from pydantic import AliasPath, BaseModel, ConfigDict, Field, TypeAdapter

from _async_utils import run_blocking_cancellable
from apps._install_types import (
    LOADER_VERSION_PATTERN, MINECRAFT_MOD_RELEASE, InstallableLoader, MinecraftLoader, MinecraftLoaderBuild,
    MinecraftLoaderCatalog,
)
from apps._process import signal_app_process
from apps._release_cache import ReleaseCache
from apps._release_download import download_release, release_metadata
from apps.minecraft.files import managed_path, manifest_attributes

_FABRIC_META = "https://meta.fabricmc.net/v2/versions/loader"
_FABRIC_INSTALLER = "https://maven.fabricmc.net/net/fabricmc/fabric-installer/2.0.1/fabric-installer-2.0.1.jar"
_FABRIC_INSTALLER_SHA256 = "156f5daf48d3a50157c79259cb5221ccb775a19ce7ccfb2ebc4c4284e2715f71"
# Fabric Meta also returns historical loaders predating the 1.21 release.
_FABRIC_MINIMUM: Final = (0, 15, 11)
_SUPPORTED_VERSION = re.compile(LOADER_VERSION_PATTERN)
_NEO_MAVEN = "https://maven.neoforged.net"
_NEO_ARTIFACT = "releases/net/neoforged/neoforge"
_NEO_SERVER_PATH = "{LIBRARY_DIR}/net/minecraft/server/{MINECRAFT_VERSION}/server-{MINECRAFT_VERSION}.jar"
_MAX_INSTALLER_BYTES = 32 * 1024 * 1024
_INSTALL_TIMEOUT_SECONDS = 600
_CANCEL_POLL_SECONDS = 0.2
_cache: dict[tuple[str, InstallableLoader], ReleaseCache[MinecraftLoaderCatalog]] = {}


class _FabricVersion(BaseModel):
    model_config = ConfigDict(strict=True)
    version: str = Field(validation_alias=AliasPath("loader", "version"))
    stable: bool = Field(validation_alias=AliasPath("loader", "stable"))


_FABRIC_VERSIONS = TypeAdapter(tuple[_FabricVersion, ...])


class _NeoVersions(BaseModel):
    versions: tuple[str, ...]


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.partition("-")[0].split(".")))


def _suffix_key(version: str) -> tuple[tuple[str, int], ...]:
    """Sort beta.10 after beta.2, including when the publisher omits the dot."""
    suffix = version.partition("-")[2]
    return tuple(
        (match[1].casefold(), int(match[2] or 0))
        for match in re.finditer(r"([^0-9]*)([0-9]+|$)", suffix)
    )


def _parse_catalog(data: bytes, game_version: str, loader: InstallableLoader) -> MinecraftLoaderCatalog:
    # Only offer coordinates that the install request can represent. Fabric also
    # lists historical four-part versions and old +build identifiers.
    recommended: tuple[int, ...] | None = None
    if loader is MinecraftLoader.FABRIC:
        entries = _FABRIC_VERSIONS.validate_json(data)
        versions = {
            entry.version: _version_key(entry.version) for entry in entries
            if _SUPPORTED_VERSION.fullmatch(entry.version)
        }
        # Fabric only flags the recommended release. Keep older finals for pinned packs.
        recommended = max(
            (versions[entry.version] for entry in entries if entry.stable and entry.version in versions),
            default=None,
        )
        versions = {name: key for name, key in versions.items() if key >= _FABRIC_MINIMUM}
    elif loader is MinecraftLoader.NEOFORGE:
        prefix = game_version.removeprefix("1.") + "."
        versions = {
            version: _version_key(version) for version in _NeoVersions.model_validate_json(data).versions
            if version.startswith(prefix) and _SUPPORTED_VERSION.fullmatch(version)
        }
    else:
        assert_never(loader)
    stable: list[str] = []
    prereleases: list[str] = []
    for version, number in versions.items():
        if "-" in version or (loader is MinecraftLoader.FABRIC and (recommended is None or number > recommended)):
            prereleases.append(version)
        else:
            stable.append(version)
    stable.sort(key=versions.__getitem__, reverse=True)
    prereleases.sort(key=lambda v: (versions[v], _suffix_key(v)), reverse=True)
    return MinecraftLoaderCatalog(
        loader=loader, game_version=game_version, stable=tuple(stable), prereleases=tuple(prereleases),
    )


async def _discover(game_version: str, loader: InstallableLoader) -> MinecraftLoaderCatalog:
    url = (
        f"{_FABRIC_META}/{game_version}" if loader is MinecraftLoader.FABRIC
        else f"{_NEO_MAVEN}/api/maven/versions/{_NEO_ARTIFACT}"
    )
    return await release_metadata(
        lambda data: _parse_catalog(data, game_version, loader), url=url, label=loader.display_name,
    )


async def loader_catalog(game_version: str, loader: InstallableLoader) -> MinecraftLoaderCatalog:
    if game_version != MINECRAFT_MOD_RELEASE:
        raise ValueError(f"Mod loaders require Minecraft {MINECRAFT_MOD_RELEASE}.")
    key = game_version, loader
    if key not in _cache:
        _cache[key] = ReleaseCache()
    return await _cache[key].for_install(
        lambda: _discover(game_version, loader), name=f"minecraft-{game_version}-{loader}",
    )


async def validate_build(game_version: str, build: MinecraftLoaderBuild) -> None:
    catalog = await loader_catalog(game_version, build.loader)
    if build.version not in catalog.stable and build.version not in catalog.prereleases:
        raise ValueError(f"{build.loader.display_name} {build.version} is unavailable for Minecraft {game_version}.")


def _sha256(data: bytes) -> str:
    if not re.fullmatch(rb"[0-9a-f]{64}", data.strip()):
        raise ValueError("Invalid NeoForge installer checksum.")
    return data.strip().decode("ascii")


def java_environment(directory: Path) -> dict[str, str]:
    return {"PATH": os.defpath, "HOME": str(directory), "LANG": "C.UTF-8"}


class _NeoProfile(BaseModel):
    minecraft: str
    version: str
    server_jar_path: str = Field(alias="serverJarPath")


def _verify_library(directory: Path, relative: Path, *, main_class: str | None = None) -> None:
    """Reject empty or corrupt loader JARs even when an installer exits successfully."""
    path = managed_path(directory, relative)
    with zipfile.ZipFile(path) as archive:
        if main_class is not None:
            archive.getinfo(main_class.replace(".", "/") + ".class")
        elif not any(item.filename.endswith(".class") for item in archive.infolist()):
            raise ValueError(f"No classes in Minecraft library: {path.name}")
        if archive.testzip() is not None:
            raise ValueError(f"Invalid Minecraft library: {path.name}")


@dataclass(frozen=True, slots=True)
class LoaderInstall:
    """Stage a loader and return launch arguments that survive the instance rename."""

    build: MinecraftLoaderBuild
    game_version: str
    directory: Path
    java: Path

    @property
    def server_jar(self) -> Path:
        match self.build.loader:
            case MinecraftLoader.FABRIC:
                name = "server.jar"
            case MinecraftLoader.NEOFORGE:
                name = _NEO_SERVER_PATH.format(LIBRARY_DIR="libraries", MINECRAFT_VERSION=self.game_version)
        return managed_path(self.directory, Path(name))

    async def prepare(self, server_sha1: str) -> tuple[str, ...]:
        """Return the JVM arguments only after the installer and its output pass verification."""
        match self.build.loader:
            case MinecraftLoader.FABRIC:
                url, checksum = _FABRIC_INSTALLER, _FABRIC_INSTALLER_SHA256
                install = self._fabric
            case MinecraftLoader.NEOFORGE:
                version = self.build.version
                url = f"{_NEO_MAVEN}/{_NEO_ARTIFACT}/{version}/neoforge-{version}-installer.jar"
                checksum = await release_metadata(_sha256, url=f"{url}.sha256", label="NeoForge checksum")
                install = self._neoforge

        label = self.build.loader.display_name
        with tempfile.TemporaryDirectory(dir=self.directory.absolute()) as staging:
            installer = Path(staging) / "installer.jar"
            await download_release(
                installer, url=url, label=f"{label} installer", expected_sha256=checksum, max_bytes=_MAX_INSTALLER_BYTES,
            )
            cancelled = Event()

            def run() -> tuple[str, ...]:
                try:
                    launch = install(installer, cancelled)
                    with self.server_jar.open("rb") as server:
                        if hashlib.file_digest(server, "sha1").hexdigest() != server_sha1:
                            raise ValueError(f"{label} server failed SHA-1 verification.")
                except (KeyError, FileNotFoundError, zipfile.BadZipFile) as error:
                    raise ValueError(f"The {label} installer or its output is incomplete.") from error
                return launch

            return await run_blocking_cancellable(cancelled, run)

    def _run_installer(self, installer: Path, arguments: tuple[str, ...], cancelled: Event) -> None:
        label = self.build.loader.display_name
        if cancelled.is_set():
            raise InterruptedError(f"{label} installation cancelled.")
        # Installers may fork Java processors. Own the group until staging can be removed.
        deadline = time.monotonic() + _INSTALL_TIMEOUT_SECONDS
        with subprocess.Popen(
            [str(self.java), "-jar", str(installer), *arguments], cwd=self.directory,
            env=java_environment(self.directory),
            start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
            text=True,
        ) as process:
            try:
                while process.poll() is None:
                    if cancelled.wait(_CANCEL_POLL_SECONDS):
                        raise InterruptedError(f"{label} installation cancelled.")
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"{label} server installation timed out.")
                if process.returncode:
                    raise ValueError(f"{label} installer exited with status {process.returncode}.")
            finally:
                if process.returncode != 0:
                    with suppress(ProcessLookupError):
                        signal_app_process(process, group=True, force=True)

    def _fabric(self, installer: Path, cancelled: Event) -> tuple[str, ...]:
        arguments = ("server", "-dir", ".", "-mcversion", self.game_version, "-loader", self.build.version)
        self._run_installer(installer, arguments, cancelled)
        launcher = managed_path(self.directory, Path("fabric-server-launch.jar"))
        with zipfile.ZipFile(launcher) as archive:
            attributes = manifest_attributes(archive)
        library = f"libraries/net/fabricmc/fabric-loader/{self.build.version}/fabric-loader-{self.build.version}.jar"
        main_class = attributes.get("main-class")
        if not main_class or library not in attributes.get("class-path", "").split():
            raise ValueError("The Fabric launcher does not use the selected loader.")
        _verify_library(self.directory, Path(library), main_class=main_class)
        return "-jar", launcher.name

    def _neoforge(self, installer: Path, cancelled: Event) -> tuple[str, ...]:
        with zipfile.ZipFile(installer) as archive:
            profile = _NeoProfile.model_validate_json(archive.read("install_profile.json"))
            expected_args = archive.read("data/unix_args.txt")
        if (
            profile.minecraft != self.game_version or profile.version != f"neoforge-{self.build.version}"
            or profile.server_jar_path != _NEO_SERVER_PATH
        ):
            raise ValueError("Unexpected NeoForge server installer profile.")
        self._run_installer(installer, ("--installServer",), cancelled)
        libraries = Path("libraries/net/neoforged/neoforge") / self.build.version
        for kind in ("server", "universal"):
            _verify_library(self.directory, libraries / f"neoforge-{self.build.version}-{kind}.jar")
        args = libraries / "unix_args.txt"
        if (
            not expected_args.strip() or managed_path(self.directory, args).read_bytes() != expected_args
            or not managed_path(self.directory, Path("user_jvm_args.txt")).is_file()
        ):
            raise ValueError("Unexpected NeoForge launch arguments.")
        return "@user_jvm_args.txt", f"@{args.as_posix()}"
