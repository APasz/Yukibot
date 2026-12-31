"""Stream native releases and publish only complete downloads."""

import re
import tempfile
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from hashlib import sha1, sha256
from pathlib import Path
from urllib.parse import quote

import aiohttp
from pydantic import BaseModel, ConfigDict, ValidationError

from _async_utils import run_blocking_owned

_CHUNK_BYTES = 256 * 1024
_MAX_METADATA_BYTES = 16 * 1024 * 1024
_PROGRESS_STEP = 5
_GITHUB_DIGEST = re.compile(r"sha256:[a-f0-9]{64}")


class GitHubAsset(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)
    name: str
    size: int
    digest: str | None = None

    @property
    def has_checksum(self) -> bool:
        return self.size > 0 and _GITHUB_DIGEST.fullmatch(self.digest or "") is not None

    @property
    def sha256(self) -> str:
        if not self.digest or not self.has_checksum:
            raise ValueError("The release has no valid size or SHA-256 checksum.")
        return self.digest.removeprefix("sha256:")

    def url(self, repository: str, tag: str) -> str:
        return f"https://github.com/{repository}/releases/download/{quote(tag, safe='')}/{quote(self.name, safe='')}"


class GitHubRelease(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)
    tag_name: str
    draft: bool
    prerelease: bool
    assets: tuple[GitHubAsset, ...]


@asynccontextmanager
async def _release_response(url: str, label: str, *, metadata: bool = False) -> AsyncGenerator[aiohttp.ClientResponse]:
    """Only binary downloads may redirect to a publisher's storage service."""
    timeout = aiohttp.ClientTimeout(total=20) if metadata else aiohttp.ClientTimeout(total=None, connect=60, sock_read=300)
    try:
        async with (
            aiohttp.ClientSession(timeout=timeout) as session,
            session.get(url, allow_redirects=not metadata) as response,
        ):
            if response.status != 200:
                raise ValueError(f"{label} download failed with HTTP {response.status}.")
            yield response
    except (aiohttp.ClientError, TimeoutError) as error:
        raise ValueError(f"Cannot reach {label}. Try again.") from error


async def release_metadata[T](
    parse: Callable[[bytes], T], *, url: str, label: str, expected_sha1: str | None = None,
) -> T:
    """Validate publisher metadata before using its download coordinates."""
    data = bytearray()
    async with _release_response(url, label, metadata=True) as response:
        async for chunk in response.content.iter_chunked(_CHUNK_BYTES):
            if len(data) + len(chunk) > _MAX_METADATA_BYTES:
                raise ValueError(f"{label} release data exceeds the size limit.")
            data.extend(chunk)

    def validate() -> T:
        if expected_sha1 is not None and sha1(data).hexdigest() != expected_sha1:
            raise ValueError(f"{label} metadata failed SHA-1 verification.")
        return parse(bytes(data))

    try:
        return await run_blocking_owned(validate)
    except ValidationError as error:
        raise ValueError(f"{label} returned invalid release data.") from error


def download_progress(
    report: Callable[[str, float], None], label: str, *, start: int, end: int,
) -> Callable[[int, int | None], None]:
    """Keep each download within the installer's bounded progress log."""
    last = 0

    def progress(downloaded: int, total: int | None) -> None:
        nonlocal last
        percent = downloaded * 100 // total if total else 0
        if percent >= last + _PROGRESS_STEP or percent == 100:
            last = percent
            report(f"Downloading {label} ({percent}%).", start + (end - start) * percent / 100)

    return progress


async def download_release(
    destination: Path, *, url: str, label: str, progress: Callable[[int, int | None], None] | None = None,
    expected_size: int | None = None, expected_sha256: str | None = None, expected_sha1: str | None = None,
    max_bytes: int | None = None,
) -> None:
    if expected_sha256 is not None and expected_sha1 is not None:
        raise ValueError("Specify one release checksum.")
    digest = None
    if expected_sha256 is not None:
        digest = sha256()
    elif expected_sha1 is not None:
        digest = sha1()
    downloaded = 0
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".release-") as staging:
        partial = Path(staging) / destination.name
        async with _release_response(url, label) as response:
            total = expected_size if expected_size is not None else response.content_length
            with partial.open("xb") as output:
                def write(data: bytes) -> None:
                    output.write(data)
                    if digest is not None:
                        digest.update(data)

                async for chunk in response.content.iter_chunked(_CHUNK_BYTES):
                    downloaded += len(chunk)
                    if max_bytes is not None and downloaded > max_bytes:
                        raise ValueError(f"{label} download exceeds the size limit.")
                    if expected_size is not None and downloaded > expected_size:
                        raise ValueError(f"{label} download exceeds the published size.")
                    # A cancelled request must finish its last write before closing the file.
                    await run_blocking_owned(write, chunk)
                    if progress is not None:
                        progress(downloaded, total)
        if expected_size is not None and downloaded != expected_size:
            raise ValueError(f"{label} download size does not match the release.")
        if digest is not None and digest.hexdigest() != (expected_sha256 or expected_sha1):
            algorithm = "SHA-256" if expected_sha256 is not None else "SHA-1"
            raise ValueError(f"{label} download failed {algorithm} verification.")
        partial.replace(destination)
