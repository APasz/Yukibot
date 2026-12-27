"""YKArt v1. One portable, layered canvas, independent of its display slot or game."""

import hashlib
import json
import re
import stat
import zipfile
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from io import BytesIO
from operator import is_none
from typing import Annotated, Final, Literal, Self, cast
from xml.etree import ElementTree as ET

from PIL import ExifTags, Image
from pydantic import (
    AfterValidator, AnyHttpUrl, BaseModel, ConfigDict, Field, StrictInt, TypeAdapter, ValidationError, model_validator,
)

from archive_safety import ZipArchiveLimits, validate_archive_member_layout, validated_zip_entries

MAX_PACKAGE_BYTES: Final = 16 * 1024**2
MAX_PIXELS: Final = 16_777_216
MAX_SIDE: Final = 8192
_MAX_MANIFEST_BYTES = 64 * 1024
_MAX_LAYERS = 16
_MAX_TOTAL_PIXELS = 2 * MAX_PIXELS
_MANIFEST = "manifest.json"
_LIMITS = ZipArchiveLimits(
    member_count=_MAX_LAYERS + 2, file_count=_MAX_LAYERS + 1,
    file_bytes=MAX_PACKAGE_BYTES, extracted_bytes=32 * 1024**2,
)
_CHANNEL = r"^[a-z][a-z0-9_]{0,47}$"
type Channel = Annotated[str, Field(pattern=_CHANNEL)]
type Fraction = Annotated[float, Field(strict=True, ge=0, le=1, allow_inf_nan=False)]
type Dimension = Annotated[StrictInt, Field(ge=1, le=MAX_SIDE)]
type Label = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[^\x00-\x1f\x7f-\x9f]+$")]
type ModificationNotes = Annotated[str, Field(
    min_length=1, max_length=2048, pattern=r"^[^\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]+$",
)]
_HTTP_URL = TypeAdapter(AnyHttpUrl)


def _attribution_url(value: str) -> str:
    """Check syntax locally and preserve the author's exact spelling for identity."""
    _HTTP_URL.validate_python(value, strict=True)
    return value


type AttributionURL = Annotated[
    str,
    Field(
        max_length=2048,
        # JSON Schema's URI format alone permits other schemes and userinfo.
        pattern=r"^[Hh][Tt][Tt][Pp][Ss]?://[^/?#@\s\\]+(?:[/?#][^\s\\]*)?$",
        json_schema_extra={"format": "uri"},
        description="Absolute HTTP or HTTPS URL without credentials. Attribution only, never fetched.",
    ),
    AfterValidator(_attribution_url),
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class Focus(_Model):
    x: Fraction = 0.5
    y: Fraction = 0.5


class Attribution(_Model):
    """Credits for the complete work or an individual layer."""

    title: Label | None = None
    author: Label | None = None
    licence: Label | None = None
    # Omit absent extensions to preserve the identity of existing v1 canvases.
    source_url: AttributionURL | None = Field(default=None, exclude_if=is_none)
    licence_url: AttributionURL | None = Field(default=None, exclude_if=is_none)
    modification_notes: ModificationNotes | None = Field(default=None, exclude_if=is_none)


class Layer(_Model):
    source: str = Field(pattern=r"^layers/[a-z][a-z0-9_-]{0,47}\.(webp|svg)$")
    opacity: Fraction = 1.0
    channel: Channel | None = None
    attribution: Attribution | None = Field(default=None, exclude_if=is_none)

    @property
    def is_svg(self) -> bool:
        return self.source.endswith(".svg")


def check_resolution(width: int, height: int) -> None:
    """Reject oversized sources before decoding pixels or constructing a canvas."""
    if max(width, height) > MAX_SIDE or width * height > MAX_PIXELS:
        raise ValueError(
            f"Images cannot exceed {MAX_SIDE} px per side or {MAX_PIXELS:,} pixels in total. "
            f"Received {width} × {height} px."
        )


class Manifest(Attribution):
    version: Annotated[StrictInt, Field(ge=1, le=1)]
    width: Dimension
    height: Dimension
    focus: Focus = Focus()
    layers: tuple[Layer, ...] = Field(min_length=1, max_length=_MAX_LAYERS)

    @model_validator(mode="after")
    def validate_canvas(self) -> Self:
        check_resolution(self.width, self.height)
        if self.width * self.height * len(self.layers) > _MAX_TOTAL_PIXELS:
            raise ValueError(f"Artwork cannot exceed {_MAX_TOTAL_PIXELS:,} pixels across all layers.")
        if len({layer.source for layer in self.layers}) != len(self.layers):
            raise ValueError("Each layer needs a unique source.")
        return self


@dataclass(frozen=True, slots=True)
class Canvas:
    manifest: Manifest
    images: tuple[bytes, ...]
    channels: tuple[str, ...]
    identity: str
    digests: tuple[str, ...]
    inline_svg_sources: tuple[str, ...]

    @classmethod
    def _from_layers(
        cls, manifest: Manifest, images: tuple[bytes, ...], channels: tuple[str, ...],
        original_digests: Sequence[bytes], inline_svg_sources: tuple[str, ...],
    ) -> Self:
        """Mappings follow authored bytes. Asset URLs follow the sanitised bytes actually served."""
        digests = tuple(
            hashlib.sha256(image).hexdigest() if layer.is_svg else original.hex()
            for layer, image, original in zip(manifest.layers, images, original_digests, strict=True)
        )
        return cls(manifest, images, channels, _identity(manifest, original_digests), digests, inline_svg_sources)

    @classmethod
    def from_validated_layer(
        cls, extension: Literal["svg", "webp"], size: tuple[int, int], data: bytes, *,
        sanitised: bytes | None = None, channels: tuple[str, ...] = (),
    ) -> Self:
        """Wrap a decoded or freshly encoded layer without reading its ZIP back."""
        width, height = size
        manifest = Manifest(version=1, width=width, height=height, layers=(Layer(source=f"layers/main.{extension}"),))
        image = data if sanitised is None else sanitised
        inline = (manifest.layers[0].source,) if channels else ()
        return cls._from_layers(manifest, (image,), channels, (hashlib.sha256(data).digest(),), inline)


def _identity(manifest: Manifest, image_digests: Sequence[bytes]) -> str:
    """Identify the authored canvas independently of ZIP metadata and JSON formatting."""
    canonical = json.dumps(manifest.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode() + b"".join(image_digests)).hexdigest()


_SVG = "{http://www.w3.org/2000/svg}"
_SHAPES = frozenset("g path rect circle ellipse line polyline polygon".split())
_GRADIENTS = frozenset(("linearGradient", "radialGradient"))
_ALLOWED_ELEMENTS = frozenset(_SVG + name for name in _SHAPES | _GRADIENTS | {"defs", "stop"})
_CHANNEL_ATTRIBUTE = "data-yk-channel"
_PAINT_ATTRIBUTES = frozenset(("fill", "stroke", "stop-color"))
_ATTRIBUTES = frozenset("""
    id transform d points x y width height cx cy r rx ry x1 y1 x2 y2 fx fy
    opacity fill-rule fill-opacity stroke-width stroke-opacity stroke-linecap
    stroke-linejoin stroke-dasharray stroke-dashoffset stroke-miterlimit gradientUnits
    gradientTransform spreadMethod offset stop-opacity
""".split()) | {_CHANNEL_ATTRIBUTE} | _PAINT_ATTRIBUTES
_ID = r"[a-zA-Z_][a-zA-Z0-9_-]{0,63}"
_PAINT = re.compile(r"none|#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?|url\(#(" + _ID + r")\)")
_VIEWBOX = re.compile(r"0 0 ([1-9][0-9]{0,8}) ([1-9][0-9]{0,8})")
_MAX_SVG_BYTES = 2 * 1024**2


def parse_svg(data: bytes) -> tuple[ET.Element, tuple[int, int], set[str]]:
    """Accept self-contained geometry only. Never expose the uploaded XML directly."""
    if len(data) > _MAX_SVG_BYTES:
        raise ValueError("An SVG layer exceeds 2 MiB.")
    try:
        text = data.decode("utf-8-sig")
        if "\0" in text or "<!DOCTYPE" in text or "<?" in re.sub(r"^<\?xml\s", "", text):
            raise ValueError("SVG declarations and processing instructions are unsupported.")
        root = ET.fromstring(text)
    except (UnicodeError, ET.ParseError) as error:
        raise ValueError("Invalid UTF-8 SVG.") from error
    view_box = re.sub(r"\s*,\s*|\s+", " ", root.get("viewBox", "").strip())
    box = _VIEWBOX.fullmatch(view_box)
    if root.tag != _SVG + "svg" or box is None:
        raise ValueError("SVG needs an SVG namespace and a viewBox of 0 0 width height.")
    width, height = int(box[1]), int(box[2])
    check_resolution(width, height)
    if root.get("width", str(width)) != str(width) or root.get("height", str(height)) != str(height):
        raise ValueError("SVG dimensions must match its viewBox.")
    channels: set[str] = set()
    ids: set[str] = set()
    gradients: set[str] = set()
    references: set[str] = set()
    stack = [(root, 1)]
    count = 0
    while stack:
        node, depth = stack.pop()
        count += 1
        if count > 10_000 or depth > 32:
            raise ValueError("SVG exceeds the element or nesting limit.")
        tag = node.tag.removeprefix(_SVG)
        if node is not root and node.tag not in _ALLOWED_ELEMENTS:
            raise ValueError("Unsupported SVG element.")
        if (node.text or "").strip() or (node.tail or "").strip():
            raise ValueError("Convert SVG text to paths.")
        for name, value in node.items():
            if node is root and name == "viewBox":
                continue
            if name not in _ATTRIBUTES:
                raise ValueError("Unsupported SVG attribute.")
            if name in {"opacity", "fill-opacity", "stroke-opacity", "stop-opacity"}:
                if not re.fullmatch(r"(?:0(?:\.[0-9]+)?|\.[0-9]+|1(?:\.0+)?)", value):
                    raise ValueError("SVG opacity must be a decimal between 0 and 1.")
            elif name == _CHANNEL_ATTRIBUTE:
                if tag not in _SHAPES or not re.fullmatch(_CHANNEL, value):
                    raise ValueError("Invalid SVG channel or target.")
                channels.add(value)
            elif name == "id":
                if value in ids or not re.fullmatch(_ID, value):
                    raise ValueError("Invalid or duplicate SVG ID.")
                ids.add(value)
                if tag in _GRADIENTS:
                    gradients.add(value)
            elif name in _PAINT_ATTRIBUTES:
                paint = _PAINT.fullmatch(value)
                if paint is None:
                    raise ValueError("Use hex colours, none or a local SVG gradient.")
                if paint[1]:
                    references.add(paint[1])
        stack.extend((child, depth + 1) for child in node)
    if not references <= gradients:
        raise ValueError("SVG references an undeclared gradient.")
    return root, (width, height), channels


def _svg_bytes(root: ET.Element) -> bytes:
    return cast(bytes, ET.tostring(root, encoding="utf-8"))


def svg_profile() -> dict[str, str | list[str]]:
    """Share the SVG allowlist with the browser before it mounts a layer."""
    return {
        "elements": sorted(tag.removeprefix(_SVG) for tag in _ALLOWED_ELEMENTS),
        "attributes": sorted(_ATTRIBUTES),
        "channel": _CHANNEL_ATTRIBUTE,
        "channelPattern": _CHANNEL,
        "paints": sorted(_PAINT_ATTRIBUTES),
        "paintPattern": _PAINT.pattern,
    }


def _unique_keys(items: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate JSON key in artwork manifest.")
    return result


def _manifest(data: bytes) -> Manifest:
    try:
        return Manifest.model_validate(json.loads(data.decode("utf-8"), object_pairs_hook=_unique_keys))
    except ValidationError as error:
        issue = error.errors(include_input=False, include_context=False)[0]
        field = ".".join(map(str, issue["loc"]))
        raise ValueError(f"Invalid artwork manifest {field}: {issue['msg']}") from None
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError("Invalid artwork manifest JSON.") from None


def check_static_webp(data: bytes) -> None:
    """The VP8X animation flag can be set even when a decoder reports one frame."""
    if (
        len(data) < 21 or data[:4] != b"RIFF" or data[8:12] != b"WEBP"
        or int.from_bytes(data[4:8], "little") + 8 != len(data)
    ):
        raise ValueError("Invalid WebP length.")
    if data[12:16] == b"VP8X" and data[20] & 0x02:
        raise ValueError("Animated WebP is unsupported.")


def _validate_webp(data: bytes, size: tuple[int, int]) -> None:
    check_static_webp(data)
    try:
        with Image.open(BytesIO(data), formats=("WEBP",)) as image:
            if image.size != size or getattr(image, "is_animated", False):
                raise ValueError("Expected a static WebP matching the canvas.")
            if image.getexif().get(ExifTags.Base.Orientation, 1) != 1:
                raise ValueError("Apply WebP orientation before packaging the layer.")
            image.load()
    except (OSError, Image.DecompressionBombError, EOFError) as error:
        raise ValueError("Invalid WebP layer.") from error


def _check_manifest_size(size: int) -> None:
    if size > _MAX_MANIFEST_BYTES:
        raise ValueError("Artwork manifest exceeds 64 KiB.")


def _read_manifest(archive: zipfile.ZipFile) -> Manifest:
    """Accept exactly one manifest and the declared members under canonical names."""
    entries = validated_zip_entries(archive, archive_label="YKArt", limits=_LIMITS)
    if len(entries) != len(archive.infolist()):
        raise ValueError("Invalid artwork member name.")
    validate_archive_member_layout(((p, m.is_dir()) for m, p in entries), archive_label="YKArt")
    for member, path in entries:
        mode = stat.S_IFMT(member.external_attr >> 16)
        if (
            member.orig_filename != path.as_posix() + ("/" if member.is_dir() else "")
            or (member.is_dir() and member.file_size != 0)
            or member.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
            or member.flag_bits & 1
            or mode not in {0, stat.S_IFDIR if member.is_dir() else stat.S_IFREG}
        ):
            raise ValueError("Invalid artwork archive member.")
    names = set(archive.namelist())
    if _MANIFEST not in names:
        raise ValueError("Missing manifest.json.")
    _check_manifest_size(archive.getinfo(_MANIFEST).file_size)
    manifest = _manifest(archive.read(_MANIFEST))
    if names - {"layers/"} != {_MANIFEST, *(layer.source for layer in manifest.layers)}:
        raise ValueError("Artwork files must match the manifest exactly.")
    return manifest


def unpack(data: bytes) -> Canvas:
    """Validate the entire archive in memory without extracting anything to disk."""
    if len(data) > MAX_PACKAGE_BYTES or not data.startswith(b"PK\x03\x04"):
        raise ValueError("Expected a .ykart ZIP of at most 16 MiB.")
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            manifest = _read_manifest(archive)
            images: list[bytes] = []
            image_digests: list[bytes] = []
            channels: set[str] = set()
            inline: list[str] = []
            size = (manifest.width, manifest.height)
            for layer in manifest.layers:
                if layer.is_svg and archive.getinfo(layer.source).file_size > _MAX_SVG_BYTES:
                    raise ValueError("An SVG layer exceeds 2 MiB.")
                raw = archive.read(layer.source)
                image_digests.append(hashlib.sha256(raw).digest())
                if layer.channel:
                    channels.add(layer.channel)
                if layer.is_svg:
                    root, dimensions, parts = parse_svg(raw)
                    if dimensions != size:
                        raise ValueError("SVG viewBox must match the canvas.")
                    if parts:
                        channels.update(parts)
                        inline.append(layer.source)
                    raw = _svg_bytes(root)
                else:
                    _validate_webp(raw, size)
                images.append(raw)
            return Canvas._from_layers(
                manifest, tuple(images), tuple(sorted(channels)), image_digests, tuple(inline),
            )
    except (zipfile.BadZipFile, NotImplementedError, zlib.error, EOFError) as error:
        raise ValueError("Invalid artwork ZIP.") from error


def pack(manifest: Manifest, images: Sequence[bytes]) -> bytes:
    """Write a reproducible package in layer order. Validate with unpack at import."""
    document = manifest.model_dump_json(exclude_defaults=True).encode()
    _check_manifest_size(len(document))
    result = BytesIO()
    with zipfile.ZipFile(result, "w") as archive:
        archive.writestr(zipfile.ZipInfo(_MANIFEST), document)
        for layer, data in zip(manifest.layers, images, strict=True):
            archive.writestr(zipfile.ZipInfo(layer.source), data)
    if result.tell() > MAX_PACKAGE_BYTES:
        raise ValueError("Artwork exceeds the package size limit.")
    return result.getvalue()


def from_svg(data: bytes) -> Canvas:
    """Prepare a standalone SVG in a single parse, preserving its authored identity."""
    root, size, channels = parse_svg(data)
    return Canvas.from_validated_layer(
        "svg", size, data, sanitised=_svg_bytes(root), channels=tuple(sorted(channels)),
    )
