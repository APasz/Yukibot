"""Provision reusable Eclipse Temurin runtimes for Minecraft game nodes."""

import asyncio
import errno
import re
import subprocess
import tarfile
import tempfile
from collections import defaultdict
from pathlib import Path
from threading import Event
from weakref import WeakValueDictionary

import config
from _async_utils import run_blocking_cancellable, run_blocking_owned
from apps._install_types import MANAGED_JAVA, MinecraftJava
from apps._installation_models import NativeInstallProgress
from apps._platform import AppPlatform, LINUX_X86_64
from apps._release_cache import ReleaseCache
from apps._release_download import GitHubAsset, GitHubRelease, download_progress, download_release, release_metadata
from cache_safety import prepare_private_cache_directory

_JAVA = Path("bin/java")
_VERSION = re.compile(r'version "(?:1\.)?(\d+)[."]')
_PROBE_TIMEOUT_SECONDS = 15
JAVA_READY_PERCENT = 45
_releases = defaultdict[MinecraftJava, ReleaseCache[tuple[str, GitHubAsset]]](ReleaseCache)
_install_locks = WeakValueDictionary[tuple[asyncio.AbstractEventLoop, Path], asyncio.Lock]()


def _runtime_cache() -> Path:
    return config.DIR_OPT.absolute() / "minecraft-java"


def managed_java_major(binary: Path) -> MinecraftJava | None:
    """Recognise an older managed launcher without running or trusting its executable."""
    if binary.parts[-2:] != _JAVA.parts:
        return None
    home = binary.parent.parent
    if home.parent != _runtime_cache():
        return None
    match = re.fullmatch(r"temurin-([0-9]+)-[a-f0-9]{64}", home.name)
    if not match:
        return None
    return next((major for major in MANAGED_JAVA if str(major) == match[1]), None)


def _runtime_asset(release: GitHubRelease, major: MinecraftJava) -> GitHubAsset:
    if AppPlatform.current() != LINUX_X86_64:
        raise ValueError("Minecraft requires a Linux x86-64 node.")
    if release.draft or release.prerelease:
        raise ValueError(f"Expected a stable Temurin Java {major} release.")
    name = re.compile(rf"OpenJDK{major}U-jre_x64_linux_hotspot_[\w.]+\.tar\.gz")
    for asset in release.assets:
        if name.fullmatch(asset.name) and asset.has_checksum:
            return asset
    raise ValueError(f"No verified Linux x86-64 runtime is available for Java {major}.")


def _check_java(home: Path, major: MinecraftJava, heap_gib: int) -> None:
    binary = home / _JAVA
    if home.is_symlink() or binary.parent.is_symlink() or binary.is_symlink() or not binary.is_file():
        raise ValueError(f"Invalid Java {major} runtime at {home}.")
    try:
        result = subprocess.run(
            [str(binary), f"-Xmx{heap_gib}G", "-version"], cwd=home, env={},
            timeout=_PROBE_TIMEOUT_SECONDS, capture_output=True, text=True, errors="replace",
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(f"Cannot start Java {major}. Check the node libraries.") from error
    if result.returncode:
        raise ValueError(f"Java {major} failed its startup check. Check the heap size and node memory.")
    match = _VERSION.search(result.stderr)
    if not match or int(match[1]) != major:
        raise ValueError(f"The runtime did not report Java {major}.")


def _publish_runtime(
    archive: Path, home: Path, major: MinecraftJava, heap_gib: int, cancelled: Event,
) -> None:
    """Only publish a complete, tested runtime. Its path must survive instance promotion."""
    def checked_member(member: tarfile.TarInfo, destination: str) -> tarfile.TarInfo:
        if cancelled.is_set():
            raise InterruptedError("Java extraction cancelled.")
        return tarfile.data_filter(member, destination)

    # Keep recursive cleanup on the worker, including after cancellation or a failed probe.
    with tempfile.TemporaryDirectory(dir=archive.parent) as extracted:
        with tarfile.open(archive, "r:gz") as source:
            source.extractall(extracted, filter=checked_member)
        roots = tuple(Path(extracted).iterdir())
        if len(roots) != 1:
            raise ValueError("Unexpected Temurin archive layout.")
        if cancelled.is_set():
            return
        _check_java(roots[0], major, heap_gib)
        if cancelled.is_set():
            return
        try:
            roots[0].rename(home)
        except OSError as error:
            if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                raise
            # A different process can publish the same build while we extract it.
            _check_java(home, major, heap_gib)


async def ensure_java(major: MinecraftJava, heap_gib: int, report: NativeInstallProgress) -> Path:
    """Use one immutable directory per published JRE build across instances."""
    repository = f"adoptium/temurin{major}-binaries"
    label = f"Temurin Java {major}"
    report(f"Checking {label}.", 0)

    def select(data: bytes) -> tuple[str, GitHubAsset]:
        release = GitHubRelease.model_validate_json(data)
        asset = _runtime_asset(release, major)
        return asset.url(repository, release.tag_name), asset

    async def fetch() -> tuple[str, GitHubAsset]:
        return await release_metadata(
            select, url=f"https://api.github.com/repos/{repository}/releases/latest", label=label,
        )

    url, asset = await _releases[major].for_install(fetch, name=f"temurin-{major}")
    digest = asset.sha256
    cache = _runtime_cache()
    await run_blocking_owned(prepare_private_cache_directory, cache)
    home = cache / f"temurin-{major}-{digest}"

    async def install() -> None:
        with tempfile.TemporaryDirectory(dir=cache) as temporary:
            archive = Path(temporary) / asset.name
            report(f"Downloading {label}.", 0)
            await download_release(
                archive, url=url, label=label,
                expected_size=asset.size, expected_sha256=digest,
                progress=download_progress(report, label, start=0, end=JAVA_READY_PERCENT),
            )
            report(f"Installing {label}.", JAVA_READY_PERCENT)
            cancelled = Event()
            await run_blocking_cancellable(cancelled, _publish_runtime, archive, home, major, heap_gib, cancelled)

    # Only publication needs exclusive access. Each server checks its own heap size.
    if not home.exists():
        key = asyncio.get_running_loop(), home
        async with _install_locks.setdefault(key, asyncio.Lock()):
            if not home.exists():
                await install()
                return home / _JAVA
    report(f"Checking cached Java {major}.", JAVA_READY_PERCENT)
    await run_blocking_owned(_check_java, home, major, heap_gib)
    return home / _JAVA
