"""Curated Java Edition releases and first-start configuration."""

import re
import shlex
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, NamedTuple

from pydantic import AliasPath, BaseModel, ConfigDict, Field, field_validator

from _async_utils import run_blocking_owned
from _file import atomic_write_bytes
from apps._config import AppVersion
from apps._install_types import (
    DEFAULT_MINECRAFT_SERVER_PORT, MINECRAFT_LOADERS, MINECRAFT_RELEASE_PATTERN, PINNED_MINECRAFT_RELEASES,
    AppInstallInput, MinecraftInstallOptions, MinecraftJava, MinecraftLoader, MinecraftLoaderBuild, minecraft_java,
    require_minecraft_options,
)
from apps._installation_models import AppInstanceCreateRequest, NativeInstallProgress
from apps._java_properties import replace_properties
from apps._rcon import rcon_password
from apps._release_cache import ReleaseCache
from apps._release_download import download_progress, download_release, release_metadata
from apps.minecraft.files import managed_path
from apps.minecraft.java import JAVA_READY_PERCENT, ensure_java, managed_java_major
from apps.minecraft.loaders import server_install
from apps.minecraft.loaders.base import LaunchSpec

_MANIFEST = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
_MIN_VERSION = AppVersion(main="1.12")
_SERVER_READY_PERCENT = 95
LAUNCH_SCRIPT = Path("run.sh")
_MAX_SCRIPT_BYTES = 16 * 1024
LEGACY_LOG_CONFIG = "log4j2_112-116.xml"
_LEGACY_LOG_SHA1 = "02937d122c86ce73319ef9975b58896fc1b491d1"
_LEGACY_LOG_BYTES = 1131
type _Sha1 = Annotated[str, Field(pattern=r"^[a-f0-9]{40}$")]
type _ReleaseId = Annotated[str, Field(pattern=MINECRAFT_RELEASE_PATTERN)]


class _PublisherData(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True)


class _Server(_PublisherData):
    sha1: _Sha1
    size: int = Field(gt=0)
    url: str


class _Version(_PublisherData):
    id: str
    server: _Server = Field(validation_alias=AliasPath("downloads", "server"))
    java_major: int = Field(validation_alias=AliasPath("javaVersion", "majorVersion"), gt=0)


class _Entry(_PublisherData):
    id: str
    type: str
    sha1: _Sha1


class _Manifest(_PublisherData):
    latest: _ReleaseId = Field(validation_alias=AliasPath("latest", "release"))
    versions: tuple[_Entry, ...]


def validate_install_request(request: AppInstanceCreateRequest) -> None:
    if request.minecraft is not None:
        rcon_password()


def _configure_forge_logging(path: Path) -> None:
    """Remove the GUI appender that legacy Forge cannot load. Keep Mojang's no-lookup layouts."""
    root = ET.parse(path).getroot()
    for parent, child in (
        ("Appenders", "Queue[@name='ServerGuiConsole']"),
        ("Loggers/Root", "AppenderRef[@ref='ServerGuiConsole']"),
    ):
        container = root.find(parent)
        element = container.find(child) if container is not None else None
        if container is None or element is None:
            raise ValueError("Unexpected Minecraft logging configuration.")
        container.remove(element)
    atomic_write_bytes(path, ET.tostring(root, encoding="unicode").encode("utf-8"))


async def _prepare_logging(version: AppVersion, directory: Path) -> LaunchSpec:
    """Apply Mojang's dedicated-server Log4j mitigations before the first JVM launch."""
    if version.is_at_least(AppVersion(main="1.18.1")):
        return LaunchSpec()
    if version.is_at_least(AppVersion(main="1.17")):
        return LaunchSpec(("-Dlog4j2.formatMsgNoLookups=true",))
    path = managed_path(directory, Path(LEGACY_LOG_CONFIG))
    await download_release(
        path,
        url=f"https://launcher.mojang.com/v1/objects/{_LEGACY_LOG_SHA1}/{LEGACY_LOG_CONFIG}",
        label="Minecraft logging configuration", expected_sha1=_LEGACY_LOG_SHA1, expected_size=_LEGACY_LOG_BYTES,
    )
    if version.loader == MinecraftLoader.FORGE:
        await run_blocking_owned(_configure_forge_logging, path)
    return LaunchSpec((f"-Dlog4j.configurationFile={LEGACY_LOG_CONFIG}",), (Path(LEGACY_LOG_CONFIG),))


class LaunchSettings(NamedTuple):
    java_major: MinecraftJava | None = None
    heap_gib: int | None = None


def launch_settings(directory: Path) -> LaunchSettings:
    """Read older managed wrappers without running them. Recover each setting independently."""
    try:
        script = managed_path(directory, LAUNCH_SCRIPT)
        with script.open("rb") as stream:
            data = stream.read(_MAX_SCRIPT_BYTES + 1)
        if len(data) > _MAX_SCRIPT_BYTES:
            return LaunchSettings()
        command = shlex.split(data.decode(), comments=True)
    except (OSError, ValueError):
        return LaunchSettings()
    if len(command) < 2 or command[0] != "exec":
        return LaunchSettings()
    major = managed_java_major(Path(command[1]))
    if len(command) > 2 and (heap := re.fullmatch(r"-Xmx([1-9][0-9]*)G", command[2])):
        try:
            return LaunchSettings(major, int(heap[1]))
        except ValueError:
            pass
    return LaunchSettings(major)


def _write_launch_script(directory: Path, command: list[str]) -> None:
    script = managed_path(directory, LAUNCH_SCRIPT)
    atomic_write_bytes(script, f"#!/bin/bash\nexec {shlex.join(command)}\n".encode())
    script.chmod(0o755)


def _configure_server(directory: Path, request: AppInstanceCreateRequest, options: MinecraftInstallOptions) -> None:
    properties = replace_properties("", {
        "motd": request.friendly_name,
        "server-port": str(request.port or DEFAULT_MINECRAFT_SERVER_PORT),
        "enable-rcon": "true",
        "rcon.port": str(options.rcon_port),
        "rcon.password": rcon_password(),
    })
    atomic_write_bytes(directory / "server.properties", properties.encode(), private=True)
    atomic_write_bytes(directory / "eula.txt", b"eula=true\n")
    (directory / "mods").mkdir(exist_ok=True)
    (directory / "client-overrides").mkdir()


@dataclass(frozen=True, slots=True)
class PreparedRuntime:
    """Verified game and loader files relative to the staging directory."""

    version: AppVersion
    java_major: MinecraftJava
    files: tuple[Path, ...]


class MinecraftRelease(_PublisherData):
    branch_id: _ReleaseId
    label: str
    metadata_sha1: _Sha1

    @field_validator("branch_id")
    @classmethod
    def supported_version(cls, value: str) -> str:
        if not AppVersion(main=value).is_at_least(_MIN_VERSION):
            raise ValueError(f"Minecraft {value} is below the minimum version {_MIN_VERSION.main}.")
        return value

    async def _resolve(self) -> _Version:
        version = await release_metadata(
            _Version.model_validate_json, label="Minecraft", expected_sha1=self.metadata_sha1,
            url=f"https://piston-meta.mojang.com/v1/packages/{self.metadata_sha1}/{self.branch_id}.json",
        )
        server = version.server
        if version.id != self.branch_id or server.url != f"https://piston-data.mojang.com/v1/objects/{server.sha1}/server.jar":
            raise ValueError("Mojang returned an unexpected server download.")
        return version

    async def prepare_install(
        self, directory: Path, request: AppInstanceCreateRequest,
        inputs: Mapping[AppInstallInput, str], report: NativeInstallProgress,
    ) -> AppVersion:
        del inputs
        options = require_minecraft_options(request.minecraft, request.port, self.branch_id)
        runtime = await self.prepare_runtime(
            directory, options.mod_loader, options.max_heap_gib, report, java_major=options.java_major,
        )
        await run_blocking_owned(_configure_server, directory, request, options)
        return runtime.version

    async def prepare_runtime(
        self, directory: Path, build: MinecraftLoaderBuild | None, heap_gib: int, report: NativeInstallProgress,
        *, java_major: MinecraftJava | None,
    ) -> PreparedRuntime:
        """Stage verified runtime files independently of first-start settings and credentials."""
        version = await self._resolve()
        major = minecraft_java(self.branch_id, java_major, required=version.java_major)
        java = await ensure_java(major, heap_gib, report)
        install = server_install(build, self.branch_id, directory, java)
        runtime = AppVersion(main=self.branch_id, loader=install.loader.value, framework=install.version)
        jar = install.server_jar
        jar.parent.mkdir(parents=True, exist_ok=True)
        server = version.server
        label = f"Minecraft {self.branch_id}"
        report(f"Downloading {label}.", JAVA_READY_PERCENT)
        await download_release(
            jar, url=server.url, label=label, expected_size=server.size, expected_sha1=server.sha1,
            progress=download_progress(report, label, start=JAVA_READY_PERCENT, end=_SERVER_READY_PERCENT),
        )
        report(f"Preparing the {install.loader.display_name} server.", _SERVER_READY_PERCENT)
        launch = await install.prepare(server.sha1)
        logging = await _prepare_logging(runtime, directory)
        command = [str(java), f"-Xmx{heap_gib}G", *logging.arguments, *launch.arguments, "nogui"]
        await run_blocking_owned(_write_launch_script, directory, command)
        files = (jar.relative_to(directory), *launch.files, *logging.files, LAUNCH_SCRIPT)
        return PreparedRuntime(runtime, major, tuple(dict.fromkeys(files)))


def _select_releases(manifest: _Manifest) -> tuple[MinecraftRelease, ...]:
    latest = manifest.latest
    available = {entry.id: entry for entry in manifest.versions if entry.type == "release"}
    if latest not in available:
        raise ValueError("Mojang did not list the latest Minecraft release.")
    return tuple(
        MinecraftRelease(
            branch_id=version, label=f"Latest stable ({version})" if version == latest else version,
            metadata_sha1=available[version].sha1,
        )
        for version in dict.fromkeys((latest, *PINNED_MINECRAFT_RELEASES, *MINECRAFT_LOADERS)) if version in available
    )


async def _fetch_releases() -> tuple[MinecraftRelease, ...]:
    return await release_metadata(
        lambda data: _select_releases(_Manifest.model_validate_json(data)), url=_MANIFEST, label="Mojang",
    )


_cache = ReleaseCache[tuple[MinecraftRelease, ...]]()


async def _releases() -> tuple[MinecraftRelease, ...]:
    return await _cache.for_install(_fetch_releases, name="minecraft-releases")


async def install_releases() -> tuple[MinecraftRelease, ...]:
    return tuple(
        release for index, release in enumerate(await _releases())
        if index == 0 or release.branch_id in PINNED_MINECRAFT_RELEASES
    )


async def runtime_release(game_version: str) -> MinecraftRelease:
    """Keep a supported installation repairable after Mojang changes its latest release."""
    for release in await _releases():
        if release.branch_id == game_version:
            return release
    raise ValueError(f"Minecraft {game_version} is unavailable.")
