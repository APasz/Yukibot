"""Lossless UL 2.7 player-data sections, verified against the pinned 2.7.40 DLL."""

from dataclasses import dataclass
import struct
from typing import Literal


@dataclass(frozen=True, slots=True)
class UndeadLegacyPlayerSection:
    version: Literal[1, 2]
    records: dict[str, bytes]

    def to_bytes(self) -> bytes:
        output = bytearray(struct.pack("<Bi", self.version, len(self.records)))
        for key, payload in self.records.items():
            encoded = key.encode("utf-8")
            length = len(encoded)
            while length >= 0x80:
                output.append((length & 0x7f) | 0x80)
                length >>= 7
            output.append(length)
            output.extend(encoded)
            output.extend(payload)
        return bytes(output)


type UndeadLegacyPlayerData = tuple[UndeadLegacyPlayerSection, UndeadLegacyPlayerSection]


class _PlayerDataReader:
    def __init__(self, content: bytes) -> None:
        self.content = content
        self.position = 0

    def take(self, length: int) -> bytes:
        end = self.position + length
        if length < 0 or end > len(self.content):
            raise ValueError("Truncated Undead Legacy player data.")
        value = self.content[self.position:end]
        self.position = end
        return value

    def count(self) -> int:
        value = int.from_bytes(self.take(4), "little", signed=True)
        if value < 0 or value > len(self.content) - self.position:
            raise ValueError("Invalid Undead Legacy player-data count.")
        return value

    def text(self) -> str:
        length = 0
        for shift in range(0, 35, 7):
            byte = self.take(1)[0]
            if shift == 28 and byte > 7:
                raise ValueError("Invalid Undead Legacy string length.")
            length |= (byte & 0x7f) << shift
            if byte < 0x80:
                try:
                    return self.take(length).decode("utf-8")
                except UnicodeDecodeError as error:
                    raise ValueError("Invalid UTF-8 in Undead Legacy player data.") from error
        raise ValueError("Invalid Undead Legacy string length.")

    def section(self, *, journal: bool) -> UndeadLegacyPlayerSection:
        version: Literal[1, 2]
        match self.take(1):
            case b"\x01":
                version = 1
            case b"\x02":
                version = 2
            case _:
                raise ValueError("Unsupported Undead Legacy player-data version.")
        records: dict[str, bytes] = {}
        for _ in range(self.count()):
            key = self.text()
            if key in records:
                raise ValueError(f"Duplicate Undead Legacy player-data key: {key!r}.")
            start = self.position
            for _ in range(self.count()):
                self.text()
                if journal:
                    if self.take(1) not in (b"\x00", b"\x01"):
                        raise ValueError("Invalid Undead Legacy journal read flag.")
                    self.take(8)  # UInt64 world timestamp.
            records[key] = self.content[start:self.position]
        return UndeadLegacyPlayerSection(version=version, records=records)


def read_undead_legacy_player_data(content: bytes) -> UndeadLegacyPlayerData:
    """Keep skill/journal payloads intact while exposing their account keys."""
    reader = _PlayerDataReader(content)
    sections = (reader.section(journal=False), reader.section(journal=True))
    if reader.position != len(content):
        raise ValueError("Unexpected trailing Undead Legacy player data.")
    return sections
