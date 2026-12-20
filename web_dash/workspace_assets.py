"""Resolve Vite entry points and their static dependencies for the embedded app workspace."""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import NotRequired, TypedDict

from pydantic import TypeAdapter

from web_api.browser import FRONTEND_ROOT


@dataclass(frozen=True, slots=True)
class WorkspaceAssets:
    script: str
    styles: tuple[str, ...]


class _Chunk(TypedDict):
    file: str
    css: NotRequired[list[str]]
    imports: NotRequired[list[str]]


_manifest = TypeAdapter(dict[str, _Chunk])


@lru_cache(maxsize=4)
def _entry_assets(
    manifest_path: Path, entry_name: str, _mtime_ns: int, _size: int
) -> tuple[WorkspaceAssets, tuple[Path, ...]]:
    """Cache the dependency walk until Vite replaces the manifest."""
    manifest = _manifest.validate_json(manifest_path.read_bytes(), strict=True)
    root = manifest_path.parent.parent
    asset_root = (root / "assets").resolve()
    files: dict[str, Path] = {}
    styles: dict[str, None] = {}
    visited: set[str] = set()

    def register(path: str) -> None:
        if path in files:
            return
        asset = root / path
        if not path.startswith("assets/") or ".." in asset.parts or not asset.resolve().is_relative_to(asset_root):
            raise ValueError(f"Invalid frontend asset path: {path}")
        files[path] = asset

    def collect(key: str) -> None:
        if key in visited:
            return
        visited.add(key)
        chunk = manifest.get(key)
        if chunk is None:
            raise ValueError(f"Frontend manifest entry is missing: {key}")
        register(chunk["file"])
        for dependency in chunk.get("imports", []):
            collect(dependency)
        for path in chunk.get("css", []):
            register(path)
            styles[path] = None

    collect(entry_name)
    assets = WorkspaceAssets(
        script=f"/mod-web/frontend/{manifest[entry_name]['file']}",
        styles=tuple(f"/mod-web/frontend/{path}" for path in styles),
    )
    return assets, tuple(files.values())


def workspace_assets(root: Path = FRONTEND_ROOT, *, entry_name: str = "src/workspace.ts") -> WorkspaceAssets:
    manifest = root / ".vite" / "manifest.json"
    stat = manifest.stat()
    assets, files = _entry_assets(manifest, entry_name, stat.st_mtime_ns, stat.st_size)
    # A partial deployment must still fall back even when the manifest is cached.
    for path in files:
        if not path.is_file():
            raise ValueError(f"Frontend asset is missing: {path}")
    return assets
