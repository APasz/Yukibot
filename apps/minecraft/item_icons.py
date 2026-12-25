"""Resolve loose and archived Minecraft textures in pack order, without keeping JARs open."""

import threading
import zipfile
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple
from zlib import crc32

from _file import FileStamp, atomic_write_bytes, file_stamp, has_linked_component, optional_file_stamp
from apps._recipe_models import resource_id
from .recipes import DATA_PATH, REGISTRY_PATH, existing_path

_TEXTURE_FOLDERS = ("item", "items", "block", "blocks")


class _Texture(NamedTuple):
    order: int
    archive: Path
    stamp: FileStamp
    asset: str
    crc: int


def _index(archives: tuple[Path, ...]) -> dict[str, _Texture]:
    textures: dict[str, _Texture] = {}
    for order, path in enumerate(archives):
        if path.is_symlink():
            continue
        try:
            stamp = file_stamp(path)
            with zipfile.ZipFile(path) as archive:
                for info in archive.infolist():
                    name = info.filename
                    if not (name.startswith("assets/") and name.endswith(".png")):
                        continue
                    parts = name.split("/", 4)
                    if len(parts) == 5 and parts[2] == "textures" and parts[3] in _TEXTURE_FOLDERS:
                        textures.setdefault(name, _Texture(order, path, stamp, name, info.CRC))
        except (OSError, zipfile.BadZipFile):
            continue
    return textures


class ItemIcons:
    """Share one lazy texture index across an instance's concurrent browser requests."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self._lock = threading.Lock()
        self._archives: tuple[Path, ...] = ()
        self._roots: tuple[Path, ...] = ()
        self._stamps: tuple[FileStamp | None, ...] = ()
        self._textures: dict[str, _Texture] = {}

    def _find(self, assets: tuple[str, ...], archives: tuple[Path, ...]) -> _Texture | None:
        def lookup() -> _Texture | None:
            # An earlier pack's block texture wins over a later pack's item texture.
            matches = (self._textures[name] for name in assets if name in self._textures)
            return min(matches, key=lambda texture: texture.order, default=None)

        with self._lock:
            # Check directories for replacements and the registry for game reloads. A page of missing
            # icons should not need one stat per installed JAR per icon.
            if self._archives != archives:
                self._stamps = ()
                self._archives = archives
                self._roots = tuple(dict.fromkeys(path.parent for path in archives))
            stamps = tuple(optional_file_stamp(root) for root in self._roots) + (
                optional_file_stamp(self.directory / REGISTRY_PATH),
            )
            if self._stamps == stamps:
                found = lookup()
                if found is None or optional_file_stamp(found.archive) == found.stamp:
                    return found
            self._textures = _index(archives)
            self._stamps = stamps
            return lookup()

    def read(self, item_id: str, enabled_mods: Iterable[Path]) -> bytes | None:
        namespace, name = resource_id(item_id).split(":")
        assets = tuple(f"assets/{namespace}/textures/{folder}/{name}.png" for folder in _TEXTURE_FOLDERS)
        relative = DATA_PATH / "assets/item_icons" / namespace / f"{name}.png"
        target = self.directory / relative
        cached = existing_path(self.directory, relative)
        packs_dir = self.directory / "resourcepacks"
        packs: list[Path] = []
        if packs_dir.is_dir() and not has_linked_component(self.directory, packs_dir):
            packs = sorted(packs_dir.iterdir())

        for root in (self.directory / "kubejs", *(pack for pack in packs if pack.is_dir())):
            for asset in assets:
                source = root / asset
                if source.is_file() and not has_linked_component(self.directory, source):
                    content = source.read_bytes()
                    if cached.is_file() and cached.read_bytes() == content:
                        return content
                    return _store(target, content)

        archives = tuple(dict.fromkeys((
            *(path for path in enabled_mods if path.suffix.casefold() == ".jar"),
            *(path for path in packs if path.suffix.casefold() == ".zip"),
            *sorted(self.directory.glob("*.jar")),
        )))
        texture = self._find(assets, archives)
        if texture is None:
            return None
        if cached.is_file():
            content = cached.read_bytes()
            if crc32(content) == texture.crc:
                return content
        try:
            with zipfile.ZipFile(texture.archive) as jar:
                content = jar.read(texture.asset)
        except (OSError, KeyError, zipfile.BadZipFile):
            return None
        return _store(target, content)


def _store(target: Path, content: bytes) -> bytes:
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(target, content)
    return content
