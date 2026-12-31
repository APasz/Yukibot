import inspect
import logging
import math
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import overload
from urllib.parse import quote

from dateutil.relativedelta import relativedelta

import config
from _errors import is_nonempty_text, require_type
from _file import File_Utils

log = logging.getLogger(__name__)
_UNLIMITED_PLAYER_CAPACITY_SENTINEL: int = -1
_UNLIMITED_PLAYER_CAPACITY_TEXT: str = "∞"


class File_Cleaner(metaclass=config.Singleton):
    def __init__(self):
        self.folders_to_clear: dict[Path, timedelta] = {
            config.DIR_UPLOAD: config.UPLOAD_CLEAR_TIME,
            config.DIR_ZIPS: config.UPLOAD_CLEAR_TIME * 1.2,
            config.DIR_TMP: config.UPLOAD_CLEAR_TIME * 1.2,
        }
        self.files_to_clear: dict[Path, timedelta] = {}
        self.symfiles_to_clear: dict[Path, timedelta] = {}

    @staticmethod
    def clear(paths: Path | set[Path], threshold: timedelta | None = None) -> set[Path]:
        threshold = threshold or timedelta(seconds=1)
        removed: set[Path] = set()
        now = datetime.now()

        if isinstance(paths, Path):
            if not paths.is_dir():
                raise SystemError(f"Single Path object must be directory: {paths}")
            if File_Utils.remove(paths, silent=True, resolve=False):
                removed.add(paths)
            return removed

        invalid = {p for p in paths if not File_Cleaner._is_clearable_path(p)}
        if invalid:
            raise SystemError(f"All paths must be files, directories, or symlinks: {invalid}")

        for path in paths:
            if not path.exists():
                removed.add(path)
                continue
            mtime = datetime.fromtimestamp(path.stat().st_mtime)
            if now - mtime > threshold:
                log.warning(f"File removed: {path}")
                if File_Utils.remove(path, silent=True, resolve=False):
                    removed.add(path)

        return paths - removed

    @staticmethod
    def _is_clearable_path(path: Path) -> bool:
        return not path.exists() or path.is_file() or path.is_dir() or path.is_symlink()


def format_player_capacity(player_capacity: int | None) -> str | None:
    if player_capacity is None:
        return None
    if player_capacity == _UNLIMITED_PLAYER_CAPACITY_SENTINEL:
        return _UNLIMITED_PLAYER_CAPACITY_TEXT
    return str(player_capacity)


class Utilities:
    "Collection of various functions that do little things"

    MAGNITUDES = "BKMGTPEZY"

    @staticmethod
    def bytes_magnitude(byte_num: int, use_iec: bool, magnitude: str, precision: int = 3) -> float:
        """Scale a byte or bit count by a single SI or IEC prefix."""
        unit = 1024 if use_iec else 1000
        if not is_nonempty_text(magnitude) or len(magnitude) != 1:
            raise ValueError(f"Invalid magnitude: {magnitude}")
        exponent = Utilities.MAGNITUDES.find(magnitude.upper())
        if exponent < 0:
            raise ValueError(f"Invalid magnitude: {magnitude}")
        return round(byte_num / math.pow(unit, exponent), precision)

    @staticmethod
    def find_magnitude(byte_num: int, use_iec: bool = True) -> str:
        """Finds appropriate magnitude based on byte_num

        Args;
            byte_num: Number of bytes or bits
            use_iec: Whether to use powers of 1024 (IEC) or 1000 (SI)

        Returns;
            str: Notation corresponding to the magnitude of byte_num
        """
        unit = 1024 if use_iec else 1000
        for i, magnitude in enumerate(Utilities.MAGNITUDES):
            if byte_num < (unit ** (i + 1)):
                return magnitude
        return "Y"

    @staticmethod
    def humanise_bytes(
        byte_num: int | float | str,
        /,
        is_bit: bool = False,
        convert: bool = False,
        use_iec: bool = True,
        magnitude: str | None = None,
        precision: int = 2,
        separator: str = "",
    ) -> str:
        """Format a count in bits or bytes. Set convert to switch between them."""
        if isinstance(byte_num, float):
            byte_num = round(byte_num)
        elif isinstance(byte_num, str):
            byte_num = int(byte_num)
        else:
            require_type(byte_num, int, "Expected a number or an integer string.", error=ValueError)
        if convert:
            if is_bit:
                byte_num = round(byte_num / 8)
                is_bit = False
            else:
                byte_num *= 8
                is_bit = True

        if magnitude is None:
            magnitude = Utilities.find_magnitude(byte_num, use_iec)

        size = Utilities.bytes_magnitude(byte_num, use_iec, magnitude, precision)
        if precision == 0:
            size = int(size)
        magnitude = magnitude.upper().removeprefix("B")
        power = "i" if use_iec and magnitude else ""
        unit = "b" if is_bit else "B"

        return f"{size}{separator}{magnitude}{power}{unit}"

    @staticmethod
    def format_rdelta(delta: relativedelta) -> str:
        parts: list[str] = []
        if delta.years:
            parts.append(f"{delta.years}y")
        if delta.months:
            parts.append(f"{delta.months}mo")
        if delta.days:
            parts.append(f"{delta.days}d")
        if delta.hours:
            parts.append(f"{delta.hours}h")
        if delta.minutes:
            parts.append(f"{delta.minutes}m")
        if delta.seconds:
            parts.append(f"{delta.seconds}s")
        return " ".join(parts) or "0s"

    @overload
    @staticmethod
    def create_rdelta(start: datetime, end: datetime) -> relativedelta: ...

    @overload
    @staticmethod
    def create_rdelta(total_seconds: float | int, /) -> relativedelta: ...

    @staticmethod
    def create_rdelta(start: object, end: datetime | None = None) -> relativedelta:
        if isinstance(start, (float, int)):
            return relativedelta(seconds=int(start))
        if isinstance(start, datetime) and isinstance(end, datetime):
            return relativedelta(end, start)
        raise ValueError(f"Unsupported types: {start=}:{type(start)} | {end=}:{type(end)}")

    @staticmethod
    def chunket(text: str, length: int, separator: str | None = None) -> list[str]:
        """Splits a string into chunks of at most `length` characters,
        optionally preferring to split at the last occurrence of `separator`.

        Args;
            text: The string to split.
            length: Maximum length of each chunk.
            separator: Optional character to prefer as a split point.

        Returns;
            List of string chunks.
        """
        chunks: list[str] = []
        i = 0
        while i < len(text):
            end = i + length
            chunk = text[i:end]
            if separator and separator in chunk and end < len(text):
                sep_pos = chunk.rfind(separator)
                if sep_pos > 0:
                    end = i + sep_pos + 1  # include separator
                    chunk = text[i:end]
            chunks.append(chunk)
            i = end
        return chunks

    @staticmethod
    def linkify(target: Path) -> tuple[str, Path]:
        up_target = config.DIR_UPLOAD / target.name
        up_target = File_Utils.link(target, up_target, overwrite=None)
        return (config.PUBLIC_UPLOADS_BASE_URL + quote(target.name), up_target)

    @staticmethod
    def is_awaitable(func: Callable[[], object]) -> bool:
        try:
            result = func()
        except Exception:
            return False
        return inspect.isawaitable(result)


# AiviA APasz
