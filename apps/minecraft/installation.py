"""Curated Java Edition releases and first-start configuration."""

import shlex
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated

from pydantic import AliasPath, BaseModel, ConfigDict, Field, field_validator

from _async_utils import run_blocking_owned
from _file import atomic_write_bytes
from apps._config import AppVersion
from apps._install_types import (
    DEFAULT_MINECRAFT_SERVER_PORT, PINNED_MINECRAFT_RELEASES, AppInstallInput, MinecraftInstallOptions, MinecraftLoader,
    require_minecraft_options,
)
from apps._installation_models import AppInstanceCreateRequest, NativeInstallProgress
from apps._java_properties import replace_properties
from apps._rcon import rcon_password
from apps._release_cache import ReleaseCache
from apps._release_download import download_progress, download_release, release_metadata
from apps.minecraft.files import managed_path
from apps.minecraft.java import JAVA_READY_PERCENT, ensure_java
from apps.minecraft.loaders import server_install

_MANIFEST = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
_MIN_VERSION = AppVersion(main="1.12")
_SERVER_READY_PERCENT = 95
_LEGACY_LOG_CONFIG = "log4j2_112-116.xml"
_LEGACY_LOG_SHA1 = "02937d122c86ce73319ef9975b58896fc1b491d1"
_LEGACY_LOG_BYTES = 1131
type _Sha1 = Annotated[str, Field(pattern=r"^[a-f0-9]{40}$")]
type _ReleaseId = Annotated[str, Field(pattern=r"^[0-9]+\.[0-9]+(?:\.[0-9]+)?$")]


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


async def _logging_arguments(version: AppVersion, directory: Path) -> tuple[str, ...]:
    """Apply Mojang's dedicated-server Log4j mitigations before the first JVM launch."""
    if version.is_at_least(AppVersion(main="1.18.1")):
        return ()
    if version.is_at_least(AppVersion(main="1.17")):
        return ("-Dlog4j2.formatMsgNoLookups=true",)
    path = managed_path(directory, Path(_LEGACY_LOG_CONFIG))
    await download_release(
        path,
        url=f"https://launcher.mojang.com/v1/objects/{_LEGACY_LOG_SHA1}/{_LEGACY_LOG_CONFIG}",
        label="Minecraft logging configuration", expected_sha1=_LEGACY_LOG_SHA1, expected_size=_LEGACY_LOG_BYTES,
    )
    if version.loader == MinecraftLoader.FORGE:
        await run_blocking_owned(_configure_forge_logging, path)
    return (f"-Dlog4j.configurationFile={_LEGACY_LOG_CONFIG}",)


def _write_launch_script(directory: Path, command: list[str]) -> None:
    script = managed_path(directory, Path("run.sh"))
    atomic_write_bytes(script, f"#!/bin/bash\nexec {shlex.join(command)}\n".encode())
    script.chmod(0o755)


def _configure_server(
    directory: Path, request: AppInstanceCreateRequest, options: MinecraftInstallOptions, command: list[str],
) -> None:
    properties = replace_properties("", {
        "motd": request.friendly_name,
        "server-port": str(request.port or DEFAULT_MINECRAFT_SERVER_PORT),
        "enable-rcon": "true",
        "rcon.port": str(options.rcon_port),
        "rcon.password": rcon_password(),
    })
    atomic_write_bytes(directory / "server.properties", properties.encode(), private=True)
    atomic_write_bytes(directory / "eula.txt", b"eula=true\n")
    _write_launch_script(directory, command)
    (directory / "mods").mkdir(exist_ok=True)
    (directory / "client-overrides").mkdir()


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
        version = await self._resolve()
        java = await ensure_java(version.java_major, options.max_heap_gib, report)
        install = server_install(options.mod_loader, self.branch_id, directory, java)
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
        logging_args = await _logging_arguments(runtime, directory)
        command = [str(java), f"-Xmx{options.max_heap_gib}G", *logging_args, *launch, "nogui"]
        await run_blocking_owned(_configure_server, directory, request, options, command)
        return runtime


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
        for version in dict.fromkeys((latest, *PINNED_MINECRAFT_RELEASES)) if version in available
    )


async def _fetch_releases() -> tuple[MinecraftRelease, ...]:
    return await release_metadata(
        lambda data: _select_releases(_Manifest.model_validate_json(data)), url=_MANIFEST, label="Mojang",
    )


_cache = ReleaseCache[tuple[MinecraftRelease, ...]]()


async def install_releases() -> tuple[MinecraftRelease, ...]:
    return await _cache.for_install(_fetch_releases, name="minecraft-releases")
