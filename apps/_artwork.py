"""Yukibot display slots, image import and instance-specific artwork bindings."""

from base64 import b64encode
from collections.abc import Mapping
from enum import StrEnum
from io import BytesIO
from pathlib import Path
from typing import Annotated, Final, Literal, NamedTuple, Self, cast

from PIL import ExifTags, Image, ImageOps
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
MAX_BINDINGS = 128
_WEBP_QUALITY = 92
_MAX_GREY_16 = 0xFFFF
type RenderedArtwork = tuple[bytes, Literal["image/webp", "image/svg+xml"]]
type ImageVersion = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
type Revision = Literal["none"] | ImageVersion


class ArtworkSlot(StrEnum):
    BANNER = "banner"
    ICON = "icon"

    @property
    def requirement(self) -> str:
        if self is ArtworkSlot.ICON:
            return f"Icons must be exactly {_ICON_SIZE} × {_ICON_SIZE} px."
        return (
            f"Banners must be exactly {_BANNER_RATIO}:1 and at least "
            f"{_MIN_BANNER_HEIGHT * _BANNER_RATIO} × {_MIN_BANNER_HEIGHT} px."
        )

    def validate_size(self, width: int, height: int) -> None:
        valid = (
            width == height == _ICON_SIZE if self is ArtworkSlot.ICON
            else width == height * _BANNER_RATIO and height >= _MIN_BANNER_HEIGHT
        )
        if not valid:
            raise ValueError(f"{self.requirement} Received {width} × {height} px.")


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


type Bindings = Annotated[tuple[ArtworkBinding, ...], Field(max_length=MAX_BINDINGS)]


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


class BannerImage(_Model):
    """An edit changes the revision. A live signal can change only the rendered version."""

    revision: ImageVersion
    version: ImageVersion
    focus: ykart.Focus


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


type RasterFormat = Literal["JPEG", "PNG", "WEBP"]
_RASTER_FORMATS: Final[dict[str, RasterFormat]] = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP"}
ARTWORK_EXTENSIONS: Final = (".ykart", ".svg", *_RASTER_FORMATS)


def _webp_pixels(source: Image.Image) -> Image.Image:
    """Preserve PNG transparency and map 16-bit greyscale to WebP's 8-bit range."""
    if source.mode == "I;16":
        # A direct RGB conversion clips every sample above 255 to white.
        grey = source.point(lambda pixel: pixel * (255 / _MAX_GREY_16) + 0.5).convert("L")
        key = cast(object, grey.info.pop("transparency", None))
        if key is not None:
            # Match the colour key before quantisation merges neighbouring samples.
            if not isinstance(key, int) or not 0 <= key <= _MAX_GREY_16:
                raise ValueError("Invalid greyscale transparency key.")
            alpha = [255] * (_MAX_GREY_16 + 1)
            alpha[key] = 0
            grey.putalpha(source.convert("I").point(alpha, "L"))
        return grey
    if source.mode == "RGB" and "transparency" in source.info:
        return source.convert("RGBA")
    return source


def _raster(slot: ArtworkSlot, data: bytes, image_format: RasterFormat) -> ykart.Canvas:
    if image_format == "WEBP":
        ykart.check_static_webp(data)
    try:
        with Image.open(BytesIO(data), formats=(image_format,)) as source:
            if getattr(source, "is_animated", False):
                raise ValueError("Animated images are unsupported.")
            ykart.check_resolution(*source.size)
            # exif_transpose decodes the entire image even when no transform is needed.
            if source.getexif().get(ExifTags.Base.Orientation, 1) != 1:
                ImageOps.exif_transpose(source, in_place=True)
            slot.validate_size(*source.size)
            if image_format == "WEBP" and "exif" not in source.info and "xmp" not in source.info:
                source.load()
            else:
                output = BytesIO()
                _webp_pixels(source).save(output, "WEBP", lossless=slot is ArtworkSlot.ICON, quality=_WEBP_QUALITY)
                data = output.getvalue()
            return ykart.Canvas.from_validated_layer("webp", source.size, data)
    except (Image.DecompressionBombError, OSError, EOFError, SyntaxError) as error:
        raise ValueError("Invalid or damaged image.") from error


def prepare_artwork(slot: ArtworkSlot, filename: str, data: bytes) -> ArtworkUpload:
    """Keep authored packages intact and wrap slot-sized images without reframing."""
    if len(data) > ykart.MAX_PACKAGE_BYTES:
        raise ValueError("Artwork exceeds the upload limit.")
    suffix = Path(filename).suffix.lower()
    if suffix == ".ykart":
        return ArtworkUpload(data, validate_artwork(slot, data))
    if suffix == ".svg":
        canvas = _check_slot(slot, ykart.from_svg(data))
        layer = data
    elif image_format := _RASTER_FORMATS.get(suffix):
        canvas = _raster(slot, data, image_format)
        layer, = canvas.images
    else:
        raise ValueError("Upload a .ykart, SVG, WebP, PNG or JPEG file.")
    return ArtworkUpload(ykart.pack(canvas.manifest, (layer,)), canvas)


def import_artwork(slot: ArtworkSlot, filename: str, data: bytes) -> bytes:
    """Convert an image to a validated package for offline use."""
    return prepare_artwork(slot, filename, data).package


def channel_values(bindings: Bindings, *, running: bool, player_count: int | None) -> dict[str, float]:
    """Unknown player counts leave the original art intact. Zero is a known reading."""
    occupied = None if player_count is None else player_count > 0
    signals = {ArtworkSignal.RUNNING: running, ArtworkSignal.OCCUPIED: running and occupied}
    return {
        item.channel: item.on if active else item.off
        for item in bindings if (active := signals[item.signal]) is not None
    }


def render_artwork(canvas: ykart.Canvas, values: Mapping[str, float]) -> RenderedArtwork:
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
