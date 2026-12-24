"""Official Factorio releases shared by provisioning and updating."""

import asyncio
import json
import logging
import lzma
import re
import tarfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from threading import Event
from types import MappingProxyType
from typing import Final, cast

import aiohttp

import config
from _async_utils import wait_with_deferred_cancellation
from apps._config import AppVersion, FactorioUpdateBranch
from apps._platform import AppPlatform, LINUX_ARM64, LINUX_X86_64

_FACTORIO_COMMAND_STOP_TIMEOUT_SECONDS = 10
_FACTORIO_OUTPUT_TAIL_BYTES = 8_000

log = logging.getLogger(__name__)
_FACTORIO_VERSION_RE = re.compile(r"Factorio (?P<version>\d+\.\d+\.\d+)")
_FACTORIO_INFO_JSON_NAME = "info.json"
_FACTORIO_UPDATE_BRANCHES: Final[tuple[FactorioUpdateBranch, ...]] = tuple(FactorioUpdateBranch)


def _json_object(value: object, *, label: str) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be a JSON object.")
    mapping = cast(Mapping[object, object], value)
    result: dict[str, object] = {}
    for key, item in mapping.items():
        if not isinstance(key, str):
            raise ValueError(f"{label} keys must be strings.")
        result[key] = item
    return result


def _load_json_object(raw: str | bytes, *, label: str) -> dict[str, object]:
    return _json_object(cast(object, json.loads(raw)), label=label)


@dataclass(frozen=True, slots=True)
class _FactorioPlatformBuild:
    download_target: str
    binary_path: PurePosixPath


_FACTORIO_PLATFORM_BUILDS: Final[Mapping[AppPlatform, _FactorioPlatformBuild]] = MappingProxyType(
    {
        LINUX_X86_64: _FactorioPlatformBuild("linux64", PurePosixPath("bin/x64/factorio")),
        LINUX_ARM64: _FactorioPlatformBuild("linux-arm64", PurePosixPath("bin/arm64/factorio")),
    }
)


def _factorio_platform_build() -> _FactorioPlatformBuild:
    host = AppPlatform.current()
    try:
        return _FACTORIO_PLATFORM_BUILDS[host]
    except KeyError:
        raise ValueError(f"Factorio does not support {host.display_name}.") from None


def factorio_base_version(directory: Path) -> tuple[int, ...] | None:
    """Read the installed release without trusting a previous run's log."""
    info_path: Path = directory / "data" / "base" / _FACTORIO_INFO_JSON_NAME
    if info_path.exists():
        try:
            payload = _load_json_object(
                info_path.read_text(config.STR_ENCODE),
                label=f"{info_path} metadata",
            )
            raw_version = payload.get("version")
            if isinstance(raw_version, str) and raw_version.strip():
                return _parse_factorio_version_text(raw_version, label="Factorio base version")
        except (OSError, ValueError) as xcp:
            log.warning("Failed to inspect Factorio base metadata %s: %s", info_path, xcp)
    return None


def detect_factorio_version(*, directory: Path) -> AppVersion | None:
    if version := factorio_base_version(directory):
        return AppVersion(main=factorio_version_text(version))
    log_file: Path = directory / "factorio-current.log"
    if not log_file.exists():
        return None
    try:
        with log_file.open(encoding=config.STR_ENCODE, errors="ignore") as lines:
            for line in lines:
                if match := _FACTORIO_VERSION_RE.search(line):
                    return AppVersion(main=match.group("version").strip())
    except OSError as xcp:
        log.warning("Failed to inspect Factorio log %s: %s", log_file, xcp)
    return None


def require_factorio_release(directory: Path, version_text: str) -> AppVersion:
    """Confirm the archive identity before overlaying any live files."""
    version = factorio_base_version(directory)
    if version is None or factorio_version_text(version) != version_text:
        raise RuntimeError(f"Factorio archive does not match requested version {version_text}.")
    return AppVersion(main=version_text)


def factorio_version_text(version: tuple[int, ...]) -> str:
    return ".".join(map(str, version))


def normalise_factorio_download_version(value: str) -> str:
    return factorio_version_text(_parse_factorio_version_text(value, label="Factorio download version"))


def _parse_factorio_version_text(version_text: str, *, label: str) -> tuple[int, ...]:
    text: str = version_text.strip()
    if not text:
        raise ValueError(f"{label} must not be empty.")
    parts: list[str] = text.split(".")
    if not all(part.isdecimal() for part in parts):
        raise ValueError(f"{label} is invalid: {version_text!r}")
    return tuple[int, ...](map(int, parts))


def _factorio_latest_headless_versions(
    payload: Mapping[str, object],
) -> dict[FactorioUpdateBranch, tuple[int, ...]]:
    versions: dict[FactorioUpdateBranch, tuple[int, ...]] = {}
    for branch in _FACTORIO_UPDATE_BRANCHES:
        if branch.value not in payload:
            continue
        branch_payload = _json_object(payload.get(branch.value), label=f"Factorio latest releases.{branch.value}")
        if "headless" not in branch_payload:
            continue
        raw_version: object | None = branch_payload.get("headless")
        if not isinstance(raw_version, str):
            raise ValueError(f"Factorio latest releases {branch.value}.headless version is invalid.")
        versions[branch] = _parse_factorio_version_text(
            raw_version,
            label=f"Factorio latest releases {branch.value}.headless version",
        )
    if not versions:
        raise ValueError("Factorio did not list any headless releases.")
    return versions


def _factorio_download_url(version_text: str) -> str:
    return f"https://factorio.com/get-download/{version_text}/headless/{_factorio_platform_build().download_target}"


def _normalise_factorio_archive_member_path(member_name: str) -> Path:
    pure_path: PurePosixPath = PurePosixPath(member_name)
    if not member_name or pure_path.is_absolute() or ".." in pure_path.parts:
        raise ValueError(f"Factorio archive member path is invalid: {member_name}")
    return Path(*pure_path.parts)


def _factorio_download_archive_path(*, tmp_dir: Path, branch: FactorioUpdateBranch, version_text: str) -> Path:
    return tmp_dir / f"factorio-{branch.value}-{_factorio_platform_build().download_target}-{version_text}.tar.xz"


def _ensure_factorio_binary_executable(binary_path: Path) -> None:
    if not binary_path.is_file():
        raise FileNotFoundError(f"Factorio binary does not exist: {binary_path}")
    current_mode = binary_path.stat().st_mode
    if current_mode & 0o111:
        return
    binary_path.chmod(current_mode | 0o111)
    log.warning("Restored execute permissions for Factorio binary: %s", binary_path)


def extract_factorio_release(archive_path: Path, staging_dir: Path, cancelled: Event | None = None) -> Path:
    with (
        lzma.open(archive_path, "rb") as decompressed,
        tarfile.TarFile(
            fileobj=decompressed,
            mode="r",
            stream=True,
        ) as archive,
    ):
        for member in archive:
            if cancelled is not None and cancelled.is_set():
                raise InterruptedError("Factorio extraction cancelled.")
            relative_path = _normalise_factorio_archive_member_path(member.name)
            target_path = staging_dir / relative_path
            if member.isdir():
                target_path.mkdir(parents=True, exist_ok=True)
                target_path.chmod(member.mode & 0o7777)
                continue
            if member.issym() or member.islnk():
                raise ValueError(f"Factorio archive symlinks are not supported: {member.name}")
            if not member.isfile():
                raise ValueError(f"Unsupported Factorio archive member: {member.name}")
            target_path.parent.mkdir(parents=True, exist_ok=True)
            source = archive.extractfile(member)
            if source is None:
                raise ValueError(f"Factorio archive member could not be read: {member.name}")
            with source, open(target_path, "wb") as target:
                while chunk := source.read(1024 * 1024):
                    if cancelled is not None and cancelled.is_set():
                        raise InterruptedError("Factorio extraction cancelled.")
                    target.write(chunk)
            target_path.chmod(member.mode & 0o7777)
    extracted_root = staging_dir / "factorio"
    if not extracted_root.is_dir():
        raise FileNotFoundError("Factorio archive did not contain the expected root directory.")
    return extracted_root


async def fetch_factorio_releases() -> dict[FactorioUpdateBranch, tuple[int, ...]]:
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get("https://factorio.com/api/latest-releases") as response:
            if response.status != 200:
                raise RuntimeError(f"Failed to fetch Factorio latest versions: HTTP {response.status}.")
            data = _json_object(await response.json(), label="Factorio latest releases")
    return _factorio_latest_headless_versions(data)


async def download_factorio_release(
    archive_path: Path,
    *,
    version_text: str,
    progress: Callable[[int, int | None], None],
) -> None:
    """Stream an official release and retain disk writes through cancellation."""
    version_text = normalise_factorio_download_version(version_text)
    url = _factorio_download_url(version_text)
    timeout = aiohttp.ClientTimeout(total=None, connect=60, sock_read=300)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url) as response:
                if response.status != 200:
                    raise RuntimeError(f"Factorio download failed with HTTP {response.status}.")
                downloaded_bytes = 0
                loop = asyncio.get_running_loop()
                with archive_path.open("wb") as archive_file:
                    async for chunk in response.content.iter_chunked(262_144):
                        # Retain the write before closing or unlinking a cancelled download.
                        write = loop.run_in_executor(None, archive_file.write, chunk)
                        if await wait_with_deferred_cancellation(write):
                            raise asyncio.CancelledError
                        downloaded_bytes += len(chunk)
                        progress(downloaded_bytes, response.content_length)
    except BaseException:
        archive_path.unlink(missing_ok=True)
        raise


async def _stop_factorio_command(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    try:
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=_FACTORIO_COMMAND_STOP_TIMEOUT_SECONDS)
        except TimeoutError:
            process.kill()
            await process.wait()
    except ProcessLookupError:
        await process.wait()


async def _read_factorio_output(process: asyncio.subprocess.Process) -> str:
    tail = bytearray()
    if process.stdout is not None:
        while chunk := await process.stdout.read(65_536):
            tail.extend(chunk)
            del tail[:-_FACTORIO_OUTPUT_TAIL_BYTES]
    await process.wait()
    return tail.decode(config.STR_ENCODE, errors="replace")[-2_000:].strip()


async def run_factorio_command(
    command: list[str],
    *,
    directory: Path,
    timeout: float | None = None,
    failure_label: str = "Factorio command failed",
) -> None:
    """Run Factorio and retain subprocess ownership through cancellation or timeout."""
    creation_task = asyncio.create_task(asyncio.create_subprocess_exec(
        *command,
        cwd=directory,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    ))
    creation_cancelled = await wait_with_deferred_cancellation(creation_task)
    process = creation_task.result()
    output_task = asyncio.create_task(_read_factorio_output(process))
    try:
        if creation_cancelled:
            raise asyncio.CancelledError
        detail = await asyncio.wait_for(asyncio.shield(output_task), timeout=timeout)
        if process.returncode != 0:
            raise RuntimeError(f"{failure_label}: {detail}")
    except BaseException as error:
        await wait_with_deferred_cancellation(asyncio.create_task(_stop_factorio_command(process)))
        await wait_with_deferred_cancellation(output_task)
        if isinstance(error, TimeoutError):
            raise RuntimeError(f"{failure_label}: timed out after {timeout} seconds.") from error
        raise
