"""Build-time dependencies and HTTP representations of the compiled dashboard."""

import logging
import re
import stat
from collections.abc import Callable, Mapping
from functools import lru_cache
from mimetypes import guess_file_type
from os import stat_result
from pathlib import Path
from typing import Annotated, Literal, NamedTuple, cast
from urllib.parse import quote

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

_FRONTEND_PREFIX = "/mod-web/frontend/"
ASSET_PREFIX = _FRONTEND_PREFIX + "assets/"
IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"
ASSET_MANIFEST = "asset-manifest.json"
type Entry = Literal[
    "About", "Aliases", "App", "AppInstaller", "Chat", "Home", "Mirrors", "Monitor", "Settings", "Signin", "Users", "Workspace",
]
type Asset = Annotated[str, Field(pattern=r"^assets/[A-Za-z0-9_.-]+\.(js|css)$")]


class PageAssets(NamedTuple):
    """A page's entry chunk and initial GET. A query returning None suppresses that GET hint."""

    entry: Entry
    config: str
    query: Callable[[Request], str | None] | None = None

    def configuration_url(self, request: Request) -> str | None:
        query = self.query(request) if self.query else ""
        if query is None:
            return None
        params = cast(Mapping[str, str], request.path_params)
        path = self.config.format_map({key: quote(value, safe="") for key, value in params.items()})
        return f"{path}?{query}" if query else path


class AssetManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    configuration: bool
    pages: dict[str, tuple[Asset, ...]]
    encoded: frozenset[str]


@lru_cache(maxsize=4)
def _read_manifest(path: Path, _changed_ns: int, _inode: int) -> AssetManifest | None:
    try:
        return AssetManifest.model_validate_json(path.read_bytes())
    except ValidationError:
        # The regular HTML and assets remain usable during an interrupted deployment.
        logging.getLogger(__name__).exception("Invalid frontend asset manifest at %s", path)
        return None


def _manifest(root: Path) -> AssetManifest | None:
    path = root / ASSET_MANIFEST
    try:
        info = path.stat()
        return _read_manifest(path, info.st_ctime_ns, info.st_ino)
    except FileNotFoundError:
        return None


@lru_cache(maxsize=64)
def _asset_links(assets: tuple[Asset, ...]) -> str:
    links: list[str] = []
    for asset in assets:
        relation = "modulepreload" if asset.endswith(".js") else "preload; as=style"
        links.append(f"<{_FRONTEND_PREFIX}{asset}>; rel={relation}; crossorigin")
    return ", ".join(links)


def preload_links(root: Path, page: PageAssets, request: Request) -> str:
    manifest = _manifest(root)
    if manifest is None:
        return ""
    links = _asset_links(manifest.pages.get(page.entry, ()))
    if not manifest.configuration or not (config := page.configuration_url(request)):
        return links
    hint = f"<{config}>; rel=preload; as=fetch; crossorigin"
    return f"{links}, {hint}" if links else hint


_ENCODINGS = {"br": "br", "gzip": "gz"}
_WEIGHT = re.compile(r"q\s*=\s*(0(?:\.\d{0,3})?|1(?:\.0{0,3})?)")


@lru_cache(maxsize=64)
def _accepted_encodings(header: str) -> tuple[str, ...]:
    """Respect quality weights and explicit exclusions before applying a wildcard."""
    weights: dict[str, float] = {}
    for part in header.lower().split(","):
        name, separator, params = part.partition(";")
        weight = 1.0
        if separator:
            match = _WEIGHT.fullmatch(params.strip())
            weight = float(match[1]) if match else 0.0
        weights[name.strip()] = weight
    choices = {name: weights.get(name, weights.get("*", 0.0)) for name in _ENCODINGS}
    if "identity" in weights:
        choices["identity"] = weights["identity"]
    ordered = sorted(choices, key=choices.__getitem__, reverse=True)
    accepted = [name for name in ordered if choices[name]]
    if "identity" not in weights and weights.get("*") != 0:
        accepted.append("identity")
    return tuple(accepted)


def _asset_file(directory: Path, name: str) -> tuple[Path, stat_result] | None:
    """Resolve inside the asset directory and reuse the same stat for FileResponse."""
    try:
        directory = directory.resolve()
        path = (directory / name).resolve()
        if not path.is_relative_to(directory):
            return None
        info = path.stat()
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return None
    return (path, info) if stat.S_ISREG(info.st_mode) else None


def frontend_asset(request: Request, root: Path, asset_path: str) -> FileResponse:
    original = _asset_file(root / "assets", asset_path)
    if original is None:
        raise HTTPException(404, "Frontend asset not found.")
    source, info = original
    headers = {"Cache-Control": IMMUTABLE_CACHE_CONTROL}
    if source.suffix in {".js", ".css"}:
        headers["Vary"] = "Accept-Encoding"
        manifest = _manifest(root)
        for encoding in _accepted_encodings(",".join(request.headers.getlist("accept-encoding"))):
            if encoding == "identity":
                break
            name = f"{asset_path}.{_ENCODINGS[encoding]}"
            if manifest is None or name not in manifest.encoded:
                continue
            variant = _asset_file(root / "encoded" / "assets", name)
            if variant is None:
                continue
            path, info = variant
            headers["Content-Encoding"] = encoding
            return FileResponse(path, stat_result=info, media_type=guess_file_type(source)[0], headers=headers)
        else:
            raise HTTPException(406, "No acceptable asset encoding.", headers={"Vary": "Accept-Encoding"})
    return FileResponse(source, stat_result=info, headers=headers)
