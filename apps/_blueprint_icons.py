"""Read only the icon fields in Satisfactory's optional .sbpcfg companion file."""

import math
import struct
from io import BytesIO
from typing import Final, cast

from pydantic import BaseModel, ConfigDict, Field, StrictInt

_BASE_LIBRARY: Final = ("/Game/FactoryGame/-Shared/Blueprint/IconLibrary", "IconLibrary")
_ICON: Final = struct.Struct("<i4f")
_INT: Final = struct.Struct("<i")


class BlueprintIcon(BaseModel):
    """A base-game icon and its configured sRGB background colour."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    id: StrictInt = Field(ge=0, le=2**31 - 1)
    colour: str = Field(pattern=r"^#[0-9a-f]{6}$")


def _integer(stream: BytesIO) -> int:
    return cast(int, _INT.unpack(stream.read(_INT.size))[0])


def _string(stream: BytesIO, *, skip: bool = False) -> str:
    """Unreal stores a signed character count including the terminating NUL."""
    count = _integer(stream)
    if not count:
        return ""
    width = 2 if count < 0 else 1
    size = abs(count) * width
    data = stream.read(size)
    if len(data) != size or not data.endswith(bytes(width)):
        raise ValueError("Invalid blueprint string.")
    if skip:
        return ""
    return data[:-width].decode("utf-16-le" if count < 0 else "ascii")


def _srgb(linear: float) -> int:
    value = min(1.0, max(0.0, linear))
    encoded = 12.92 * value if value <= 0.0031308 else 1.055 * value ** (1 / 2.4) - 0.055
    return round(255 * encoded)


def parse_blueprint_icon(header: bytes) -> BlueprintIcon | None:
    """Unknown, modded and damaged configs remain usable as ordinary paired files."""
    stream = BytesIO(header)
    try:
        version = _integer(stream)
        if version not in (2, 3, 4, 6):
            return None
        _string(stream, skip=True)  # Description
        icon_id, red, green, blue, alpha = cast(
            tuple[int, float, float, float, float], _ICON.unpack(stream.read(_ICON.size)),
        )
        if icon_id < 0 or not all(map(math.isfinite, (red, green, blue, alpha))):
            return None
        if version >= 3 and (_string(stream), _string(stream)) not in (_BASE_LIBRARY, ("", "")):
            return None
    except (ValueError, struct.error):
        return None
    colour = "".join(f"{_srgb(channel):02x}" for channel in (red, green, blue))
    return BlueprintIcon(id=icon_id, colour=f"#{colour}")
