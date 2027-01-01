"""File checks shared by Minecraft provisioning, mod metadata and recipes."""

import zipfile
import zlib
from pathlib import Path

from _file import has_linked_component

_MAX_METADATA_BYTES = 1_048_576


def managed_path(directory: Path, relative: Path) -> Path:
    path = directory / relative
    if has_linked_component(directory, path):
        raise ValueError(f"Managed Minecraft files cannot use links: {relative.as_posix()}")
    if path.exists() and not path.is_file():
        raise ValueError(f"Expected a regular Minecraft file: {relative.as_posix()}")
    return path


def jar_text(archive: zipfile.ZipFile, member_name: str) -> str | None:
    try:
        member = archive.getinfo(member_name)
    except KeyError:
        return None
    if member.is_dir() or member.file_size > _MAX_METADATA_BYTES:
        return None
    try:
        return archive.read(member).decode("utf-8-sig")
    except (EOFError, OSError, RuntimeError, UnicodeDecodeError, zipfile.BadZipFile, zlib.error):
        return None


def manifest_attributes(archive: zipfile.ZipFile) -> dict[str, str]:
    """Read main attributes only. A named section cannot override the launcher or JAR version."""
    manifest = jar_text(archive, "META-INF/MANIFEST.MF")
    if manifest is None:
        return {}
    attributes: dict[str, str] = {}
    # Unfold before stripping whitespace. A class path can wrap at a space.
    for line in manifest.replace("\r\n", "\n").replace("\r", "\n").replace("\n ", "").splitlines():
        if not line:
            break
        name, separator, value = line.partition(":")
        if separator:
            attributes[name.strip().casefold()] = value.strip()
    return attributes
