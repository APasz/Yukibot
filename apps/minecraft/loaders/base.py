"""Shared catalog ordering, installer lifecycle and file checks."""

import hashlib
import os
import re
import subprocess
import tempfile
import time
import zipfile
from abc import ABC, abstractmethod
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import ClassVar, Literal

from _async_utils import run_blocking_cancellable
from apps._install_types import InstallableLoader, LoaderVersionKey, MinecraftLoaderCatalog
from apps._process import signal_app_process
from apps._release_cache import INSTALL_CACHE_SECONDS, ReleaseCache, ReleaseSnapshot
from apps._release_download import download_release, release_metadata
from apps.minecraft.files import managed_path

_MAX_INSTALLER_BYTES = 32 * 1024 * 1024
_INSTALL_TIMEOUT_SECONDS = 600
_CANCEL_POLL_SECONDS = 0.2
_cache: dict[tuple[str, InstallableLoader], ReleaseCache[MinecraftLoaderCatalog]] = {}


type CatalogSnapshot = ReleaseSnapshot[MinecraftLoaderCatalog]


async def fetch_catalog(
    game_version: str, loader: InstallableLoader, url: str, parse: Callable[[bytes, str], MinecraftLoaderCatalog],
) -> CatalogSnapshot:
    """Cache a publisher's build list for a single Minecraft release."""
    key = game_version, loader
    if key not in _cache:
        _cache[key] = ReleaseCache()
    return await _cache[key].fetch(
        lambda: release_metadata(lambda data: parse(data, game_version), url=url, label=loader.display_name),
        name=f"minecraft-{game_version}-{loader}",
    )


type BuildOrder = tuple[LoaderVersionKey, bool, tuple[tuple[str, int], ...]]


def build_order(version: str, key: LoaderVersionKey) -> BuildOrder:
    """Sort beta.10 after beta.2, including when the publisher omits the dot."""
    suffix = version.partition("-")[2]
    if not suffix:
        return key, True, ()
    return key, False, tuple(
        (match[1].casefold(), 0) if match[1] else ("", int(match[2]))
        for match in re.finditer(r"([A-Za-z]+)|([0-9]+)", suffix)
    )


def build_catalog(
    game_version: str, loader: InstallableLoader, versions: dict[str, LoaderVersionKey],
    *, stable_through: LoaderVersionKey | Literal["all"] | None = "all",
) -> MinecraftLoaderCatalog:
    """Keep older finals selectable. A missing recommendation requires explicit opt-in."""
    stable: list[str] = []
    prereleases: list[str] = []
    for version, number in versions.items():
        if "-" in version or stable_through is None or (stable_through != "all" and number > stable_through):
            prereleases.append(version)
        else:
            stable.append(version)
    stable.sort(key=versions.__getitem__, reverse=True)
    prereleases.sort(key=lambda v: build_order(v, versions[v]), reverse=True)
    return MinecraftLoaderCatalog(
        loader=loader, game_version=game_version, stable=tuple(stable), prereleases=tuple(prereleases),
    )


def java_environment(directory: Path) -> dict[str, str]:
    return {"PATH": os.defpath, "HOME": str(directory), "LANG": "C.UTF-8"}


def classpath_library(entry: str) -> Path:
    """Accept only local library JARs in a launcher's Class-Path."""
    if not re.fullmatch(r"libraries/[\w./+-]+\.jar", entry, re.ASCII) or ".." in entry.split("/"):
        raise ValueError("Invalid Minecraft launcher class path.")
    return Path(entry)


@dataclass(frozen=True, slots=True)
class LaunchSpec:
    """Relative JVM arguments and the verified files they require."""

    arguments: tuple[str, ...] = ()
    files: tuple[Path, ...] = ()


@dataclass(frozen=True, slots=True)
class LoaderInstall(ABC):
    """Stage a loader and return launch arguments that survive the instance rename."""

    loader: ClassVar[InstallableLoader]
    version: str
    game_version: str
    directory: Path
    java: Path

    @classmethod
    async def discover(cls, game_version: str) -> MinecraftLoaderCatalog:
        cached = cls.cached_catalog(game_version, INSTALL_CACHE_SECONDS)
        return (cached or await cls.fetch_catalog(game_version)).value

    @classmethod
    def cached_catalog(cls, game_version: str, max_age_seconds: int) -> CatalogSnapshot | None:
        cache = _cache.get((game_version, cls.loader))
        return cache.cached(max_age_seconds) if cache else None

    @classmethod
    @abstractmethod
    async def fetch_catalog(cls, game_version: str) -> CatalogSnapshot: ...

    @property
    @abstractmethod
    def server_jar(self) -> Path: ...

    @abstractmethod
    async def installer_source(self) -> tuple[str, str]:
        """Return the installer URL and its expected SHA-256 digest."""
        ...

    @abstractmethod
    def install(self, installer: Path, cancelled: Event) -> LaunchSpec:
        """Run the installer, check its output and return relative launch arguments."""
        ...

    async def prepare(self, server_sha1: str) -> LaunchSpec:
        url, checksum = await self.installer_source()
        label = self.loader.display_name
        with tempfile.TemporaryDirectory(dir=self.directory.absolute()) as staging:
            installer = Path(staging) / "installer.jar"
            await download_release(
                installer, url=url, label=f"{label} installer", expected_sha256=checksum, max_bytes=_MAX_INSTALLER_BYTES,
            )
            cancelled = Event()

            def run() -> LaunchSpec:
                try:
                    launch = self.install(installer, cancelled)
                    self._check_cancelled(cancelled)
                    with self.server_jar.open("rb") as server:
                        if hashlib.file_digest(server, "sha1").hexdigest() != server_sha1:
                            raise ValueError(f"{label} server failed SHA-1 verification.")
                except (KeyError, FileNotFoundError, zipfile.BadZipFile) as error:
                    raise ValueError(f"The {label} installer or its output is incomplete.") from error
                return launch

            return await run_blocking_cancellable(cancelled, run)

    def _check_cancelled(self, cancelled: Event) -> None:
        if cancelled.is_set():
            raise InterruptedError(f"{self.loader.display_name} installation cancelled.")

    @staticmethod
    def _reject_shadowed_class(archive: zipfile.ZipFile, entry_point: str) -> None:
        try:
            archive.getinfo(entry_point)
        except KeyError:
            return
        raise ValueError(f"{entry_point} overrides the selected loader.")

    def _verify_library(
        self, relative: Path, cancelled: Event, *, required_member: str | None = None,
        exclude_class: str | None = None, allow_resources: bool = False,
    ) -> None:
        """Reject empty or corrupt loader JARs even when an installer exits successfully."""
        self._check_cancelled(cancelled)
        path = managed_path(self.directory, relative)
        with zipfile.ZipFile(path) as archive:
            if exclude_class is not None:
                self._reject_shadowed_class(archive, exclude_class)
            if required_member is not None:
                if not archive.getinfo(required_member).file_size:
                    raise ValueError(f"Empty {required_member} in Minecraft library: {path.name}")
            elif not any(
                item.file_size and (allow_resources or item.filename.endswith(".class")) for item in archive.infolist()
            ):
                missing = "No content" if allow_resources else "No classes"
                raise ValueError(f"{missing} in Minecraft library: {path.name}")
            if archive.testzip() is not None:
                raise ValueError(f"Invalid Minecraft library: {path.name}")

    def _run_installer(self, installer: Path, arguments: tuple[str, ...], cancelled: Event) -> None:
        label = self.loader.display_name
        self._check_cancelled(cancelled)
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
                    self._check_cancelled(cancelled)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(f"{label} server installation timed out.")
                    cancelled.wait(min(remaining, _CANCEL_POLL_SECONDS))
                if process.returncode:
                    raise ValueError(f"{label} installer exited with status {process.returncode}.")
            finally:
                if process.returncode != 0:
                    with suppress(ProcessLookupError):
                        signal_app_process(process, group=True, force=True)
