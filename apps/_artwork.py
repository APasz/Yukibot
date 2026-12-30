"""Yukibot display slots, image import and instance-specific artwork bindings."""

from enum import StrEnum
from io import BytesIO
from pathlib import Path
from typing import Annotated, Final, Literal, NamedTuple, Self, cast

from PIL import ExifTags, Image, ImageOps
from pydantic import BaseModel, ConfigDict, Field, model_validator

import ykart

ARTWORK_ROUTE: Final = "/artwork"
ARTWORK_UPLOAD: Final = "/{slot}/upload"
ARTWORK_LAYER: Final = "/{slot}/layers/{digest}"
ARTWORK_BINDINGS: Final = "/banner/channels"
ARTWORK_IMAGE_POLICY: Final = "default-src 'none'; sandbox"
_BANNER_RATIO = 5
_MIN_BANNER_HEIGHT = 256
_ICON_SIZE = 256
MAX_BINDINGS = 128
_WEBP_QUALITY = 92
_MAX_GREY_16 = 0xFFFF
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
    identity: ImageVersion | None
    digests: tuple[ImageVersion, ...]
    inline_svg_sources: tuple[str, ...]
    manifest: ykart.Manifest | None
    channels: tuple[ykart.Channel, ...]
    problem: Literal["invalid_package", "invalid_mapping"] | None = None

    @model_validator(mode="after")
    def check_assets(self) -> Self:
        if (self.manifest is None) != (self.identity is None):
            raise ValueError("Only installed artwork has a canvas identity.")
        layers = self.manifest.layers if self.manifest else ()
        if len(self.digests) != len(layers):
            raise ValueError("Each layer requires a content digest.")
        if self.inline_svg_sources:
            available = {layer.source for layer in layers if layer.is_svg}
            for source in self.inline_svg_sources:
                if source not in available:
                    raise ValueError("Each inline source must name a distinct installed SVG layer.")
                available.remove(source)
        return self


class IconImage(_Model):
    """One static layer, ready to display without a separate manifest request."""

    revision: ImageVersion
    digest: ImageVersion
    opacity: ykart.Fraction


class BannerImage(_Model):
    """A canvas change replaces assets. Edits and live values can change independently."""

    identity: ImageVersion
    revision: ImageVersion
    values: Annotated[dict[ykart.Channel, ykart.Fraction], Field(max_length=MAX_BINDINGS)]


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
RASTER_FORMATS: Final[dict[str, RasterFormat]] = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP"}
ARTWORK_EXTENSIONS: Final = (".ykart", ".svg", *RASTER_FORMATS)


def webp_pixels(source: Image.Image) -> Image.Image:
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
    if source.mode in ("RGB", "L", "P") and source.has_transparency_data:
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
                webp_pixels(source).save(output, "WEBP", lossless=slot is ArtworkSlot.ICON, quality=_WEBP_QUALITY)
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
    elif image_format := RASTER_FORMATS.get(suffix):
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
