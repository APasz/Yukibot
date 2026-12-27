"""Yukibot display slots, image import and instance-specific artwork bindings."""

from base64 import b64encode
from collections.abc import Mapping
from enum import StrEnum
from io import BytesIO
from pathlib import Path
from typing import Annotated, Final, Literal, NamedTuple, Self

from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict, Field, model_validator

import ykart

ARTWORK_ROUTE: Final = "/artwork"
ARTWORK_UPLOAD: Final = "/{slot}/upload"
ARTWORK_IMAGE: Final = "/{slot}/image"
ARTWORK_BINDINGS: Final = "/banner/channels"
ARTWORK_IMAGE_POLICY: Final = "default-src 'none'; img-src data:; sandbox"
_BANNER_RATIO = 5
_MIN_BANNER_HEIGHT = 256
_ICON_SIZE = 256
_CENTRE = ykart.Focus()
_MAX_BINDINGS = 128
_WEBP_QUALITY = 92
type Revision = Annotated[str, Field(pattern=r"^(none|[0-9a-f]{64})$")]


class ArtworkSlot(StrEnum):
    BANNER = "banner"
    ICON = "icon"

    def crop_size(self, width: int, height: int) -> tuple[int, int]:
        if self is ArtworkSlot.ICON:
            return _ICON_SIZE, _ICON_SIZE
        height = min(width // _BANNER_RATIO, height)
        self.validate_size(height * _BANNER_RATIO, height)
        return height * _BANNER_RATIO, height

    def validate_size(self, width: int, height: int) -> None:
        if self is ArtworkSlot.ICON:
            if width != _ICON_SIZE or height != _ICON_SIZE:
                raise ValueError(f"Icons must be {_ICON_SIZE} × {_ICON_SIZE}.")
        elif width != height * _BANNER_RATIO or height < _MIN_BANNER_HEIGHT:
            raise ValueError(
                f"Banners must be {_BANNER_RATIO}:1 and at least "
                f"{_MIN_BANNER_HEIGHT * _BANNER_RATIO} × {_MIN_BANNER_HEIGHT}."
            )


class ArtworkSignal(StrEnum):
    RUNNING = "running"
    OCCUPIED = "occupied"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ArtworkBinding(_Model):
    channel: ykart.Channel
    signal: ArtworkSignal
    off: ykart.Fraction = 0.0
    on: ykart.Fraction = 1.0


type Bindings = Annotated[tuple[ArtworkBinding, ...], Field(max_length=_MAX_BINDINGS)]


class ArtworkMapping(_Model):
    revision: Revision
    bindings: Bindings

    @model_validator(mode="after")
    def unique_channels(self) -> Self:
        if len({item.channel for item in self.bindings}) != len(self.bindings):
            raise ValueError("Bind a channel only once.")
        return self


class ArtworkState(ArtworkMapping):
    slot: ArtworkSlot
    manifest: ykart.Manifest | None
    channels: tuple[ykart.Channel, ...]
    problem: Literal["invalid_package", "invalid_mapping"] | None = None


class ArtworkUpload(NamedTuple):
    """Authored bytes for disk and their already validated display representation."""

    package: bytes
    canvas: ykart.Canvas


def validate_artwork(slot: ArtworkSlot, package: bytes) -> ykart.Canvas:
    return _check_slot(slot, ykart.unpack(package))


def _check_slot(slot: ArtworkSlot, canvas: ykart.Canvas) -> ykart.Canvas:
    slot.validate_size(canvas.manifest.width, canvas.manifest.height)
    if slot is ArtworkSlot.ICON and (canvas.channels or len(canvas.images) != 1):
        raise ValueError("Use one static layer for the icon.")
    return canvas


_RASTER_FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP"}


def _raster(slot: ArtworkSlot, data: bytes, image_format: str, focus: ykart.Focus) -> tuple[bytes, tuple[int, int]]:
    if image_format == "WEBP":
        ykart.check_static_webp(data)
    try:
        with Image.open(BytesIO(data), formats=(image_format,)) as source:
            if getattr(source, "is_animated", False):
                raise ValueError("Animated images are unsupported.")
            if max(source.size) > ykart.MAX_SIDE or source.width * source.height > ykart.MAX_PIXELS:
                raise ValueError("Image exceeds the artwork resolution limit.")
            reusable = image_format == "WEBP" and "exif" not in source.info and "xmp" not in source.info
            if not reusable:
                ImageOps.exif_transpose(source, in_place=True)
            size = slot.crop_size(*source.size)
            if reusable and source.size == size:
                return data, size
            # PNG can encode a transparent colour key even in RGB mode.
            image = source
            if source.mode not in {"RGB", "RGBA"} or "transparency" in source.info:
                image = source.convert("RGBA")
            if image.size != size:
                image = ImageOps.fit(image, size, method=Image.Resampling.LANCZOS, centering=(focus.x, focus.y))
            output = BytesIO()
            image.save(output, "WEBP", lossless=slot is ArtworkSlot.ICON, quality=_WEBP_QUALITY)
            return output.getvalue(), size
    except (Image.DecompressionBombError, OSError, EOFError, SyntaxError) as error:
        raise ValueError("Invalid or damaged image.") from error


def prepare_artwork(
    slot: ArtworkSlot, filename: str, data: bytes, *, focus: ykart.Focus = _CENTRE,
) -> ArtworkUpload:
    """Keep authored packages intact and wrap individual images in a v1 package."""
    if len(data) > ykart.MAX_PACKAGE_BYTES:
        raise ValueError("Artwork exceeds the upload limit.")
    suffix = Path(filename).suffix.lower()
    if suffix == ".ykart":
        return ArtworkUpload(data, validate_artwork(slot, data))
    if suffix == ".svg":
        canvas = _check_slot(slot, ykart.from_svg(data, focus))
        return ArtworkUpload(ykart.pack(canvas.manifest, (data,)), canvas)
    if suffix not in _RASTER_FORMATS:
        raise ValueError("Upload a .ykart, SVG, WebP, PNG or JPEG file.")
    image, (width, height) = _raster(slot, data, _RASTER_FORMATS[suffix], focus)
    manifest = ykart.Manifest(
        version=1, width=width, height=height, focus=focus, layers=(ykart.Layer(source="layers/main.webp"),),
    )
    package = ykart.pack(manifest, (image,))
    return ArtworkUpload(package, validate_artwork(slot, package))


def import_artwork(
    slot: ArtworkSlot, filename: str, data: bytes, *, focus: ykart.Focus = _CENTRE,
) -> bytes:
    """Convert an image to a validated package for offline use."""
    return prepare_artwork(slot, filename, data, focus=focus).package


def channel_values(bindings: Bindings, *, running: bool, player_count: int | None) -> dict[str, float]:
    """Unknown player counts leave the original art intact. Zero is a known reading."""
    occupied = None if player_count is None else player_count > 0
    signals = {ArtworkSignal.RUNNING: running, ArtworkSignal.OCCUPIED: running and occupied}
    return {
        item.channel: item.on if active else item.off
        for item in bindings if (active := signals[item.signal]) is not None
    }


def render_artwork(
    canvas: ykart.Canvas, values: Mapping[str, float],
) -> tuple[bytes, Literal["image/webp", "image/svg+xml"]]:
    """Serve a single image directly, or composite isolated layers inside a self-contained SVG."""
    manifest = canvas.manifest
    output = BytesIO()
    output.write(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {manifest.width} {manifest.height}">'.encode())
    for layer, data in zip(manifest.layers, canvas.images, strict=True):
        opacity = values.get(layer.channel, layer.opacity) if layer.channel else layer.opacity
        if not 0 <= opacity <= 1:
            raise ValueError("Invalid layer opacity.")
        if not opacity:
            continue
        if layer.is_svg:
            media = "image/svg+xml"
            data = ykart.svg_image(data, values)
        else:
            media = "image/webp"
        if len(manifest.layers) == 1 and opacity == 1:
            return data, media
        output.write(
            f'<image width="{manifest.width}" height="{manifest.height}" opacity="{opacity}" '
            f'href="data:{media};base64,'.encode()
        )
        output.write(b64encode(data))
        output.write(b'"/>')
    output.write(b"</svg>")
    return output.getvalue(), "image/svg+xml"
