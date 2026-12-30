"""Official BeamMP Linux builds shared by the installer and updater."""

import hashlib
import platform
import re
import stat
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Final

import aiohttp
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from _async_utils import run_blocking_owned
from _file import FileStamp
from apps._config import AppVersion
from apps._installation_models import AppInstanceCreateRequest, NativeInstallProgress
from apps._install_types import AppInstallInput
from apps._platform import AppPlatform, LINUX_ARM64, LINUX_X86_64
from apps._release_cache import ReleaseCache, ReleaseSnapshot
from apps._release_download import download_release
from apps._update_models import (
    AppUpdateBranchState, AppUpdateInfo, AppUpdateOperationKind, AppUpdateProviderKind, AppUpdateTarget, UpdateBranchConflict,
)
from apps._updater import AppUpdateOperationResult, ReleaseListing, Update_Manager
from apps.beammp.configuration import create_server_config

BINARY: Final = "BeamMP-Server"
SUPPORTED_PLATFORMS: Final = frozenset({LINUX_X86_64, LINUX_ARM64})
_REPOSITORY = "BeamMP/BeamMP-Server"
_INSTALL_CACHE_SECONDS = 15 * 60
_DOWNLOAD_PERCENT = 90
_PROBE_PERCENT = 95
_PROBE_TIMEOUT_SECONDS = 10
_VERSION = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
_DISTRO_VERSION = r"[0-9]+(?:\.[0-9]+)?"
_BUILD = re.compile(rf"{re.escape(BINARY)}\.(debian|ubuntu)\.({_DISTRO_VERSION})\.([a-z0-9_]+)")
_DIGEST = re.compile(r"sha256:([a-f0-9]{64})")


class _Asset(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)
    name: str
    size: int
    digest: str | None = None

    @property
    def sha256(self) -> str:
        if not (match := _DIGEST.fullmatch(self.digest or "")):
            raise ValueError("The BeamMP build has no published SHA-256 checksum.")
        return match[1]


class _Release(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)
    tag_name: str
    draft: bool
    prerelease: bool
    assets: tuple[_Asset, ...]


_RELEASES = TypeAdapter(tuple[_Release, ...])


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.split(".")))


def _host_distribution() -> tuple[str, str]:
    try:
        info = platform.freedesktop_os_release()
    except OSError:
        return "", ""
    return info["ID"], info.get("VERSION_ID", "")


def _compatible_assets(
    assets: Sequence[_Asset], host: AppPlatform, distribution: tuple[str, str],
) -> tuple[_Asset, ...]:
    """Prefer the native distribution, retaining other builds to recognise existing installs."""
    distro, version = distribution
    candidates: dict[tuple[str, tuple[int, ...]], _Asset] = {}
    for asset in assets:
        match = _BUILD.fullmatch(asset.name)
        if not match or match[3] != host.architecture.value:
            continue
        if asset.size > 0 and _DIGEST.fullmatch(asset.digest or ""):
            candidates[match[1], _numbers(match[2])] = asset
    if not candidates:
        return ()
    # For other distributions, try the oldest Debian build before Ubuntu.
    ordered = sorted(candidates)
    preferred = ordered[0]
    if re.fullmatch(_DISTRO_VERSION, version):
        current = _numbers(version)
        for family, build in ordered:
            if family == distro and build <= current:
                preferred = family, build
    return (candidates[preferred], *(candidates[key] for key in ordered if key != preferred))


def _probe_binary(binary: Path, tag: str) -> None:
    """Run only the checksum-verified staged executable, without server credentials."""
    binary.chmod(0o755)
    try:
        result = subprocess.run(
            [str(binary.absolute()), "--version"], cwd=binary.parent, env={}, timeout=_PROBE_TIMEOUT_SECONDS,
            capture_output=True, text=True, errors="replace", check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError("Cannot run BeamMP. Check the CPU architecture and required libraries.") from error
    if result.returncode:
        detail = result.stderr.strip().removeprefix(f"{binary.absolute()}: ")[:500]
        reason = detail or f"Exit code {result.returncode}."
        raise RuntimeError(f"BeamMP dependency check failed. {reason}")
    if result.stdout.strip() != f"{BINARY} {tag}":
        raise ValueError(f"BeamMP binary does not report the requested release {tag}.")


class BeamMPRelease(AppUpdateBranchState):
    """An immutable release with a publisher-verified download target."""

    assets: tuple[_Asset, ...] = Field(min_length=1)

    @property
    def asset(self) -> _Asset:
        return self.assets[0]

    async def stage(self, directory: Path, report: NativeInstallProgress) -> Path:
        binary = directory / BINARY
        asset = self.asset
        report(f"Downloading {asset.name} ({self.branch_id}).", 0)
        last_percent = 0

        def progress(downloaded: int, _total: int | None) -> None:
            nonlocal last_percent
            percent = downloaded * 100 // asset.size
            if percent != last_percent:
                last_percent = percent
                report(f"Downloading BeamMP {self.branch_id} ({percent}%).", percent * _DOWNLOAD_PERCENT / 100)

        await download_release(
            binary, label="BeamMP", progress=progress,
            url=f"https://github.com/{_REPOSITORY}/releases/download/{self.branch_id}/{asset.name}",
            expected_size=asset.size, expected_sha256=asset.sha256,
        )
        report("Checking BeamMP version and dependencies.", _PROBE_PERCENT)
        await run_blocking_owned(_probe_binary, binary, self.branch_id)
        return binary

    async def prepare_install(
        self, directory: Path, request: AppInstanceCreateRequest,
        inputs: Mapping[AppInstallInput, str], report: NativeInstallProgress,
    ) -> AppVersion:
        await self.stage(directory, report)
        await run_blocking_owned(
            create_server_config, directory, name=request.friendly_name, port=request.port,
            auth_key=inputs[AppInstallInput.BEAMMP_AUTH_KEY],
        )
        return AppVersion(main=self.version)


def _parse_releases(raw: bytes, host: AppPlatform, distribution: tuple[str, str]) -> tuple[BeamMPRelease, ...]:
    if host not in SUPPORTED_PLATFORMS:
        raise ValueError(f"BeamMP does not support {host.display_name}.")
    available: dict[str, tuple[_Asset, ...]] = {}
    for release in _RELEASES.validate_json(raw):
        if release.draft or release.prerelease or not _VERSION.fullmatch(release.tag_name):
            continue
        if assets := _compatible_assets(release.assets, host, distribution):
            available[release.tag_name] = assets
    if not available:
        raise ValueError(f"No verified stable BeamMP builds are available for {host.display_name}.")
    tags = sorted(available, key=lambda tag: _numbers(tag[1:]), reverse=True)
    return tuple(
        BeamMPRelease(
            branch_id=tag, label=f"Latest stable ({tag})" if tag == tags[0] else tag,
            version=tag[1:], assets=available[tag],
        )
        for tag in tags
    )


async def _fetch_releases() -> tuple[BeamMPRelease, ...]:
    url = f"https://api.github.com/repos/{_REPOSITORY}/releases"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
            async with session.get(url, params={"per_page": 100}) as response:
                if response.status != 200:
                    raise ValueError(f"BeamMP release lookup failed (GitHub HTTP {response.status}).")
                raw = await response.read()
        return await run_blocking_owned(_parse_releases, raw, AppPlatform.current(), _host_distribution())
    except (aiohttp.ClientError, TimeoutError, ValidationError) as error:
        raise ValueError("Could not read BeamMP releases from GitHub. Try refreshing.") from error


_cache = ReleaseCache[tuple[BeamMPRelease, ...]]()


async def _refresh_releases() -> ReleaseSnapshot[tuple[BeamMPRelease, ...]]:
    return await _cache.fetch(_fetch_releases, name="beammp-releases")


async def install_releases() -> tuple[BeamMPRelease, ...]:
    return (_cache.cached(_INSTALL_CACHE_SECONDS) or await _refresh_releases()).value


@lru_cache(maxsize=64)
def _binary_digest(path: Path, stamp: FileStamp) -> str:
    """Hash an existing installation once per file change without executing it."""
    with path.open("rb") as binary:
        return "sha256:" + hashlib.file_digest(binary, "sha256").hexdigest()


def _binary_stamp(binary: Path, *, for_replacement: bool = False) -> FileStamp | None:
    try:
        metadata = binary.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISREG(metadata.st_mode):
        return FileStamp.from_stat(metadata)
    if for_replacement:
        raise ValueError(f"Cannot replace {BINARY}. The path must be a regular file.")
    return None


class BeamMPUpdater(Update_Manager):
    def _cached_releases(self, max_age_seconds: int) -> ReleaseListing | None:
        cached = _cache.cached(max_age_seconds)
        return cached.map(tuple) if cached else None

    async def _discover(self) -> ReleaseListing:
        return (await _refresh_releases()).map(tuple)

    def _installed_build(self) -> tuple[str | None, _Asset | None]:
        binary = self.app.directory / BINARY
        if (stamp := _binary_stamp(binary)) is not None:
            for branch in self._branches:
                if isinstance(branch, BeamMPRelease):
                    for asset in branch.assets:
                        if asset.size == stamp.size and asset.digest == _binary_digest(binary, stamp):
                            return branch.version, asset
        # A missing or damaged executable can still be repaired at its last recorded version.
        saved = self.app.cfg.version
        version = saved.main if saved else None
        return (version.removeprefix("v") if version else None), None

    def info(self) -> AppUpdateInfo:
        version, build = self._installed_build()
        installed = f"v{version}" if version else None
        current = _numbers(version) if version and installed and _VERSION.fullmatch(installed) else None
        branches: list[BeamMPRelease] = []
        for branch, reason in self._review_branches(installed):
            if not isinstance(branch, BeamMPRelease):
                raise TypeError("Expected a BeamMP release.")
            # Keep only the reviewed download in the revision. Other builds identify manual installs.
            asset = build if build and branch.branch_id == installed else branch.asset
            branches.append(branch.model_copy(update={
                "verify_blocked": reason,
                "confirm_downgrade": current is not None and _numbers(branch.branch_id[1:]) < current,
                "assets": (asset,),
            }))
        return AppUpdateInfo(
            provider_kind=AppUpdateProviderKind.BEAMMP, provider_label="BeamMP Server",
            selected_branch_id=installed or (branches[0].branch_id if branches else ""),
            installed_branch_id=installed, installed_version=version, branches=tuple(branches),
            recovery_required=self.app.update_guard.required,
        )

    async def _execute(
        self, kind: AppUpdateOperationKind, branch: AppUpdateBranchState, target: AppUpdateTarget,
    ) -> AppUpdateOperationResult:
        if not isinstance(branch, BeamMPRelease):
            raise TypeError("Expected a BeamMP release.")
        binary = self.app.directory / BINARY
        original = _binary_stamp(binary, for_replacement=True)

        def report(message: str, percent: float) -> None:
            self._update_running_status(summary=message, detail=None, progress_percent=percent)
            if percent in (0, _PROBE_PERCENT):
                self._append_log(message)

        with tempfile.TemporaryDirectory(dir=self.app.directory, prefix=".beammp-update-") as staging:
            staged = await branch.stage(Path(staging), report)
            if original != _binary_stamp(binary, for_replacement=True):
                raise UpdateBranchConflict("The BeamMP executable changed during the download. Review the update again.")
            with self.app.update_guard.protect_change(unchanged_on=OSError):
                staged.replace(binary)
            self._commit_installation(kind, AppVersion(main=branch.version))
        verb = "Verified" if kind is AppUpdateOperationKind.VERIFY else "Updated"
        return AppUpdateOperationResult(kind, f"{verb} {self.app.friendly} on BeamMP {branch.branch_id}.", branch.version)
