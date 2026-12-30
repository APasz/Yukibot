from __future__ import annotations

import base64
from functools import cache, lru_cache
from hashlib import sha256
from html import escape
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from PIL import Image, ImageOps

from _security import Power_Level
from apps._artwork import RASTER_FORMATS, RasterFormat, webp_pixels

FALLBACK_AVATAR_PATH = "/mod-web/assets/avatars/{level}/{revision}.svg"
_AVATAR_SIZE_PIXELS = 128

_USER_AVATAR_ICON_DIRECTORY: Path = Path(__file__).resolve().parent.parent / "resources" / "icon"
_USER_AVATAR_SVG_TEMPLATE_PATH: Path = (
    Path(__file__).resolve().parent.parent / "resources" / "artwork" / "avatars" / "user_avatar_fallback.svg"
)
_USER_AVATAR_ICON_PATH_BY_LEVEL: dict[Power_Level, Path] = {
    Power_Level.guest: _USER_AVATAR_ICON_DIRECTORY / "guest.jpg",
    Power_Level.visitor: _USER_AVATAR_ICON_DIRECTORY / "visitor.webp",
    Power_Level.user: _USER_AVATAR_ICON_DIRECTORY / "user.jpg",
    Power_Level.admin: _USER_AVATAR_ICON_DIRECTORY / "admin.jpg",
    Power_Level.sudo: _USER_AVATAR_ICON_DIRECTORY / "sudo.png",
    Power_Level.root: _USER_AVATAR_ICON_DIRECTORY / "root.jpg",
}
_USER_AVATAR_SVG_ACCENT_BY_LEVEL: dict[Power_Level, str] = {
    Power_Level.guest: "#71717a",
    Power_Level.visitor: "#a1a1aa",
    Power_Level.user: "#d4d4d8",
    Power_Level.admin: "#8b5cf6",
    Power_Level.sudo: "#dc2626",
    Power_Level.root: "#f59e0b",
}


def _discord_avatar_uri(*, user_id: int, avatar_hash: str | None) -> str | None:
    if avatar_hash is None:
        return None
    normalised_avatar_hash = avatar_hash.strip()
    if not normalised_avatar_hash:
        return None
    safe_avatar_hash = quote(normalised_avatar_hash, safe="")
    return (
        f"https://cdn.discordapp.com/avatars/{user_id}/{safe_avatar_hash}.png"
        f"?size={_AVATAR_SIZE_PIXELS}"
    )


@lru_cache(maxsize=128)
def _node_avatar_uri(uri: str) -> str:
    """Limit Discord's full-size display avatars from both live users and node metadata."""
    url = urlsplit(uri)
    if url.netloc != "cdn.discordapp.com" or "/avatars/" not in url.path or url.path.startswith("/embed/"):
        return uri
    options = dict(parse_qsl(url.query, keep_blank_values=True))
    options["size"] = str(_AVATAR_SIZE_PIXELS)
    return url._replace(query=urlencode(options)).geturl()


def _avatar_thumbnail(data: bytes, image_format: RasterFormat) -> bytes | None:
    """Use a static WebP thumbnail only when it saves bandwidth."""
    with Image.open(BytesIO(data), formats=(image_format,)) as source:
        if max(source.size) <= _AVATAR_SIZE_PIXELS or getattr(source, "is_animated", False):
            return None
        # Resolve PNG colour keys before resampling blends the keyed pixels.
        image = webp_pixels(source)
        image.thumbnail((_AVATAR_SIZE_PIXELS, _AVATAR_SIZE_PIXELS), Image.Resampling.LANCZOS)
        ImageOps.exif_transpose(image, in_place=True)
        output = BytesIO()
        image.save(output, "WEBP")
        return output.getvalue() if output.tell() < len(data) else None


@cache
def _user_avatar_icon_data_uri(level: Power_Level) -> str | None:
    """Cache a display-sized fallback, which can occur once per node in a snapshot."""
    icon_path: Path = _USER_AVATAR_ICON_PATH_BY_LEVEL[level]
    suffix = icon_path.suffix.casefold()
    image_format = RASTER_FORMATS.get(suffix)
    if image_format is None and suffix != ".svg":
        return None
    try:
        icon_bytes = icon_path.read_bytes()
        if image_format and (thumbnail := _avatar_thumbnail(icon_bytes, image_format)):
            icon_bytes = thumbnail
            image_format = "WEBP"
    except (Image.DecompressionBombError, OSError, EOFError, SyntaxError, ValueError):
        return None
    subtype = image_format.lower() if image_format else "svg+xml"
    return f"data:image/{subtype};base64,{base64.b64encode(icon_bytes).decode('ascii')}"


@cache
def _user_avatar_fallback_svg_template() -> str:
    return _USER_AVATAR_SVG_TEMPLATE_PATH.read_text(encoding="utf-8").strip()


@cache
def fallback_avatar_svg(level: Power_Level) -> bytes:
    """Render only bundled artwork for the public asset route."""
    return _user_avatar_fallback_svg_template().format(
        aria_label=escape(f"{level.name.title()} avatar fallback", quote=True),
        accent_color_hex=_USER_AVATAR_SVG_ACCENT_BY_LEVEL[level],
    ).encode("utf-8")


@cache
def fallback_avatar_revision(level: Power_Level) -> str:
    return sha256(fallback_avatar_svg(level)).hexdigest()


@cache
def fallback_avatar_uri(level: Power_Level) -> str:
    return FALLBACK_AVATAR_PATH.format(level=level.name, revision=fallback_avatar_revision(level))


def _local_avatar_uri(level: Power_Level) -> str:
    return _user_avatar_icon_data_uri(level) or fallback_avatar_uri(level)


__all__: tuple[str, ...] = (
    "FALLBACK_AVATAR_PATH",
    "fallback_avatar_revision",
    "fallback_avatar_svg",
    "fallback_avatar_uri",
    "_discord_avatar_uri",
    "_local_avatar_uri",
    "_node_avatar_uri",
)
