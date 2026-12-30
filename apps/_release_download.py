"""Stream native releases and publish only complete downloads."""

import tempfile
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path

import aiohttp

from _async_utils import run_blocking_owned

_CHUNK_BYTES = 256 * 1024


async def download_release(
    destination: Path, *, url: str, label: str, progress: Callable[[int, int | None], None],
    expected_size: int | None = None, expected_sha256: str | None = None,
) -> None:
    timeout = aiohttp.ClientTimeout(total=None, connect=60, sock_read=300)
    digest = sha256() if expected_sha256 is not None else None
    downloaded = 0
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".release-") as staging:
        partial = Path(staging) / destination.name
        async with aiohttp.ClientSession(timeout=timeout) as session, session.get(url) as response:
            if response.status != 200:
                raise RuntimeError(f"{label} download failed with HTTP {response.status}.")
            total = expected_size if expected_size is not None else response.content_length
            with partial.open("xb") as output:
                def write(data: bytes) -> None:
                    output.write(data)
                    if digest is not None:
                        digest.update(data)

                async for chunk in response.content.iter_chunked(_CHUNK_BYTES):
                    downloaded += len(chunk)
                    if expected_size is not None and downloaded > expected_size:
                        raise ValueError(f"{label} download exceeds the published size.")
                    # A cancelled request must finish its last write before closing the file.
                    await run_blocking_owned(write, chunk)
                    progress(downloaded, total)
        if expected_size is not None and downloaded != expected_size:
            raise ValueError(f"{label} download size does not match the release.")
        if digest is not None and digest.hexdigest() != expected_sha256:
            raise ValueError(f"{label} download failed SHA-256 verification.")
        partial.replace(destination)
