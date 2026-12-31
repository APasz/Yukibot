"""Ownership, safe paths, and transactional files for Settings-managed mods."""

import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from _file import atomic_write_files
from apps.sevendays.installation import _managed_path


def has_mod_identity(pointer: Path, name: str) -> bool:
    metadata = ET.parse(pointer).getroot()
    names = metadata.findall("Name")
    return metadata.tag == "xml" and len(names) == 1 and names[0].get("value") == name


def require_harmony(directory: Path, *, feature: str) -> None:
    """Require the game's enabled, correctly identified Harmony loader."""
    harmony = directory / "Mods/0_TFP_Harmony"
    message = f"{feature} requires the game's enabled 0_TFP_Harmony mod. Restore it before continuing."
    if not all((harmony / name).is_file() for name in ("ModInfo.xml", "0Harmony.dll", "TfpHarmony.dll")):
        raise ValueError(message)
    if any((harmony / name).exists() for name in ("ModInfo.xml.disabled", "ModInfo.xml.client")):
        raise ValueError(message)
    try:
        valid_identity = has_mod_identity(harmony / "ModInfo.xml", "TFP_Harmony")
    except ET.ParseError as error:
        raise ValueError(message) from error
    if not valid_identity:
        raise ValueError(message)


@dataclass(frozen=True, slots=True)
class ManagedModDefinition:
    directory_name: str
    name: str
    label: str
    version: str
    configuration_path: Path
    description: str
    max_configuration_bytes: int = 4 * 1024

    @property
    def relative_directory(self) -> Path:
        return Path("Mods") / self.directory_name

    def path(self, directory: Path, relative: Path) -> Path:
        root = directory.resolve()
        pointer = _managed_path(root, relative, allow_symlink=False)
        if any((root / parent).is_symlink() for parent in relative.parents if parent != Path(".")):
            raise ValueError(f"{self.label} paths must not contain symbolic links: {relative}")
        return pointer

    def read_configuration(self, directory: Path) -> bytes | None:
        pointer = self.path(directory, self.configuration_path)
        if not pointer.exists():
            return None
        if not pointer.is_file():
            raise ValueError(f"{self.label} configuration must be a regular file.")
        with pointer.open("rb") as source:
            contents = source.read(self.max_configuration_bytes + 1)
        self._require_configuration_size(len(contents))
        return contents

    def _require_configuration_size(self, size: int) -> None:
        if size > self.max_configuration_bytes:
            raise ValueError(f"{self.label} configuration exceeds the {self.max_configuration_bytes:,}-byte size limit.")

    def has_files(self, directory: Path) -> bool:
        configuration = self.path(directory, self.configuration_path)
        mod_directory = directory / self.relative_directory
        return configuration.exists() or mod_directory.exists() or mod_directory.is_symlink()

    def files(
        self,
        directory: Path,
        *,
        configuration: bytes,
        patches: Mapping[str, ET.Element],
        extra_files: Mapping[str, bytes] | None = None,
    ) -> dict[Path, bytes]:
        """Validate ownership and collect changed outputs without writing anything."""
        self._require_configuration_size(len(configuration))
        info = self.path(directory, self.relative_directory / "ModInfo.xml")
        if info.parent.exists() and not info.parent.is_dir():
            raise ValueError(f"{self.label} mod folder must be a directory: {info.parent}")
        if info.exists():
            if not info.is_file() or info.stat().st_size > 4096:
                raise ValueError(f"Cannot use the managed mod folder: {info.parent}")
            try:
                valid_identity = has_mod_identity(info, self.name)
            except ET.ParseError as error:
                raise ValueError(f"Invalid {self.label} mod metadata: {info}") from error
            if not valid_identity:
                raise ValueError(f"The {self.label} folder belongs to another mod.")
        elif info.parent.exists() and any(path.is_file() or path.is_symlink() for path in info.parent.rglob("*")):
            raise ValueError(f"The managed mod folder contains unrecognised files: {info.parent}")
        if any((info.parent / filename).exists() for filename in ("ModInfo.xml.disabled", "ModInfo.xml.client")):
            raise ValueError(f"{self.label} must remain server-enabled.")

        metadata = ET.Element("xml")
        for name, value in (
            ("Name", self.name), ("DisplayName", f"Yukibot {self.label}"),
            ("Description", self.description), ("Author", "Yukibot"), ("Version", self.version),
        ):
            ET.SubElement(metadata, name, value=value)
        outputs = {
            self.configuration_path: configuration,
            self.relative_directory / "ModInfo.xml": ET.tostring(metadata, encoding="utf-8", xml_declaration=True),
            **{
                self.relative_directory / "Config" / filename: ET.tostring(root, encoding="utf-8", xml_declaration=True)
                for filename, root in patches.items()
            },
            **{self.relative_directory / filename: data for filename, data in (extra_files or {}).items()},
        }
        changed: dict[Path, bytes] = {}
        for relative, contents in outputs.items():
            pointer = self.path(directory, relative)
            if pointer.exists():
                if not pointer.is_file():
                    raise ValueError(f"{self.label} output must be a regular file: {pointer}")
                if pointer.stat().st_size == len(contents) and pointer.read_bytes() == contents:
                    continue
            changed[pointer] = contents
        return changed


def write_managed_mod_files(
    files: Mapping[Path, bytes], *, before_replace: Callable[[], None] | None = None,
) -> None:
    for pointer in files:
        pointer.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_files(files, before_replace=before_replace)
