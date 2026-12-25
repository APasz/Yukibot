"""Read and update the native name lists of supported naming mods."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from enum import StrEnum
from io import BytesIO, StringIO
from pathlib import Path, PurePosixPath
from threading import RLock
from xml.parsers import expat
from xml.sax.saxutils import quoteattr
from zipfile import ZIP_DEFLATED, ZipFile

from _file import atomic_create_bytes, atomic_write_bytes
from archive_safety import validate_archive_member_layout
from apps._app import App
from apps._config import mod_capabilities_for_scope
from apps._config_models import MAX_CONFIG_FILE_BYTES
from apps._names import NameGroup, validate_name
from apps._mod import Mod

_NAME_FILE_LOCK = RLock()
_NAMES_CHANGED = "This name group changed on disk. Reload the Names tab before saving."
_XML_TAG = re.compile(rb"<[^>\"']*(?:(?:\"[^\"]*\"|'[^']*')[^>\"']*)*>", re.DOTALL)
_XML_ATTRIBUTE = re.compile(rb"([^\s=/>]+)\s*=\s*(\"[^\"]*\"|'[^']*')", re.DOTALL)
_COMMA_SPACING = re.compile(r"\s*,\s*")
_REBIRTH_GROUP_LABELS = ("Zombies", "Feral", "Radiated", "Bosses")


class _NameFormat(StrEnum):
    VILLAGER_NAMES = "villagernames"
    EKO = "eko"
    REBIRTH = "rebirth"


_MOD_NAME_FORMATS = {
    "minecraft": {"villagernames": _NameFormat.VILLAGER_NAMES},
    "sevendays": {"ekozombienames_ul": _NameFormat.EKO, "zzz_rebirthmodslight": _NameFormat.REBIRTH},
}


@dataclass(frozen=True, slots=True)
class _NameFile:
    format: _NameFormat
    path: Path
    source_path: str

    @property
    def groups(self) -> tuple[NameGroup, ...]:
        if self.format is _NameFormat.REBIRTH:
            return tuple(
                NameGroup(
                    group_id=f"rebirth:RandomNamesGroup{index}",
                    label=f"Rebirth Light · {label}",
                    source_path=self.source_path,
                    supports_commas=False,
                    allow_empty=False,
                    restart_required=True,
                )
                for index, label in enumerate(_REBIRTH_GROUP_LABELS, start=1)
            )
        return (
            NameGroup(
                group_id=f"{self.format.value}:custom",
                label="Villager Names · Custom names"
                if self.format is _NameFormat.VILLAGER_NAMES
                else "Eko’s Familiar Foes · Zombies and animals",
                source_path=self.source_path,
                supports_commas=self.format is _NameFormat.EKO,
                restart_required=self.format is not _NameFormat.EKO,
            ),
        )


@dataclass(frozen=True, slots=True)
class _NameProperty:
    value: str
    start: int
    end: int


def _safe_path(root: Path, relative: str) -> Path:
    path = root / relative
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("A naming file points outside its configured directory.")
    return path


def _enabled_name_mods(app: App, *, sort_by_added: bool) -> Iterator[tuple[Mod, _NameFormat]]:
    formats = _MOD_NAME_FORMATS.get(app.scope)
    if formats is None or app.mods is None:
        return
    for mod in app.mods.list_mods(True, sort_by_added=sort_by_added):
        name_format = formats.get((mod.native_metadata_id() or "").casefold())
        if name_format is not None:
            yield mod, name_format


def _name_files(app: App) -> tuple[_NameFile, ...]:
    files: list[_NameFile] = []
    for mod, format in _enabled_name_mods(app, sort_by_added=True):
        if format is _NameFormat.VILLAGER_NAMES:
            candidates = tuple(
                _safe_path(app.directory, f"config/{prefix}villagernames/customnames.txt")
                for prefix in ("", "serilum/")
            )
            existing = [path for path in candidates if path.exists()]
            if len(existing) > 1:
                raise ValueError("Multiple Villager Names custom lists exist; remove the obsolete list first.")
            path = existing[0] if existing else candidates[0]
            files.append(_NameFile(_NameFormat.VILLAGER_NAMES, path, path.relative_to(app.directory).as_posix()))
        else:
            relative = "Config/SupporterNames.txt" if format is _NameFormat.EKO else "Config/blocks.xml"
            path = _safe_path(mod.path, relative)
            files.append(_NameFile(format, path, f"{mod.name}/{relative}"))
    if len({file.format for file in files}) != len(files):
        raise ValueError("Multiple enabled copies of the same naming mod were found.")
    return tuple(files)


def supports_name_groups(app: App) -> bool:
    return next(_enabled_name_mods(app, sort_by_added=False), None) is not None


def _read_bytes(path: Path) -> bytes | None:
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_CONFIG_FILE_BYTES + 1)
    except FileNotFoundError:
        return None
    if len(data) > MAX_CONFIG_FILE_BYTES:
        raise ValueError(f"Name file exceeds {MAX_CONFIG_FILE_BYTES} bytes.")
    return data


def _rebirth_properties(data: bytes) -> dict[str, _NameProperty]:
    data.decode("utf-8-sig")
    parser = expat.ParserCreate()
    stack: list[tuple[str, dict[str, str]]] = []
    properties: dict[str, _NameProperty] = {}

    def start_element(tag: str, attributes: dict[str, str]) -> None:
        key = attributes.get("name", "")
        in_block = any(name == "block" and attrs.get("name") == "RebirthFeatures" for name, attrs in stack)
        in_features = any(name == "property" and attrs.get("class") == "AdvancedFeatures" for name, attrs in stack)
        if tag == "property" and in_block and in_features and key.startswith("RandomNamesGroup"):
            if key in properties or "value" not in attributes:
                raise ValueError(f"Rebirth name property {key} must have one unambiguous value.")
            offset = parser.CurrentByteIndex
            match = _XML_TAG.match(data, offset)
            value_match = None if match is None else next(
                (attribute for attribute in _XML_ATTRIBUTE.finditer(match.group()) if attribute[1] == b"value"), None
            )
            if value_match is None:
                raise ValueError(f"Rebirth name property {key} is invalid.")
            properties[key] = _NameProperty(
                attributes["value"], offset + value_match.start(2), offset + value_match.end(2)
            )
        stack.append((tag, attributes))

    def reject_doctype(*_args: object) -> None:
        raise ValueError("Name files must not declare XML document types.")

    def validate_encoding(_version: str, encoding: str | None, _standalone: int) -> None:
        if encoding is not None and encoding.casefold() not in {"utf-8", "utf8"}:
            raise ValueError("Rebirth names XML must use UTF-8 encoding.")

    def end_element(_tag: str) -> None:
        stack.pop()

    parser.StartElementHandler = start_element
    parser.EndElementHandler = end_element
    parser.StartDoctypeDeclHandler = reject_doctype
    parser.XmlDeclHandler = validate_encoding
    try:
        parser.Parse(data, True)
    except expat.ExpatError as xcp:
        raise ValueError(f"Invalid Rebirth names XML: {xcp}") from xcp
    return properties


def _revision(names: tuple[str, ...]) -> str:
    return hashlib.sha256(json.dumps(names, ensure_ascii=False).encode("utf-8")).hexdigest()


def _load_groups(file: _NameFile, data: bytes | None) -> tuple[NameGroup, ...]:
    if file.format is _NameFormat.REBIRTH:
        if data is None:
            raise FileNotFoundError("Rebirth’s blocks.xml name configuration is missing.")
        properties = _rebirth_properties(data)
        groups: list[NameGroup] = []
        for group in file.groups:
            key = group.group_id.partition(":")[2]
            if key not in properties:
                groups.append(replace(group, load_error=f"Rebirth name property {key} is missing."))
                continue
            names = tuple(name for part in properties[key].value.split(",") if (name := part.strip()))
            groups.append(replace(group, names=names, revision=_revision(names)))
        return tuple(groups)
    text = "" if data is None else data.decode("utf-8-sig")
    if file.format is _NameFormat.EKO:
        names = tuple(name for line in StringIO(text, newline="") if (name := line.strip()) and not name.startswith("#"))
    else:
        names = tuple(name for part in text.split(",") if (name := part.strip()))
    return (replace(file.groups[0], names=names, revision=_revision(names)),)


def load_name_groups(app: App) -> tuple[NameGroup, ...] | None:
    files = _name_files(app)
    if not files:
        return None
    groups: list[NameGroup] = []
    for file in files:
        try:
            groups.extend(_load_groups(file, _read_bytes(file.path)))
        except (OSError, ValueError) as xcp:
            groups.extend(replace(group, load_error=str(xcp) or type(xcp).__name__) for group in file.groups)
    return tuple(groups)


def build_name_list_archive(app: App) -> bytes:
    """Snapshot saved naming files for extraction directly into the client's Mods directory."""
    if not mod_capabilities_for_scope(app.scope).requires_client_name_files:
        raise FileNotFoundError("This app does not require client name files.")
    with _NAME_FILE_LOCK:
        files = _name_files(app)
        if not files:
            raise FileNotFoundError("No enabled naming mods provide client name files.")
        validate_archive_member_layout(
            ((PurePosixPath(file.source_path), False) for file in files), archive_label="Name lists",
        )
        snapshots: list[tuple[_NameFile, bytes]] = []
        for file in files:
            data = _read_bytes(file.path)
            if data is None:
                raise FileNotFoundError(f"Name file is missing: {file.source_path}")
            snapshots.append((file, data))
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for file, data in snapshots:
            for group in _load_groups(file, data):
                if group.load_error is not None:
                    raise ValueError(group.load_error)
            archive.writestr(file.source_path, data)
    return output.getvalue()


def _serialize_names(file: _NameFile, group_id: str, names: tuple[str, ...], data: bytes | None) -> bytes:
    if file.format is _NameFormat.REBIRTH:
        if data is None:
            raise FileNotFoundError("Rebirth’s blocks.xml name configuration is missing.")
        property = _rebirth_properties(data)[group_id.partition(":")[2]]
        value = ",".join(names)
        if "\ufffe" in value or "\uffff" in value:
            raise ValueError("Rebirth names cannot contain characters forbidden by XML.")
        return data[: property.start] + quoteattr(value).encode("utf-8") + data[property.end :]
    newline = "\r\n" if data is not None and b"\r\n" in data else "\n"
    if file.format is _NameFormat.EKO:
        remaining = iter(names)
        lines: list[str] = []
        for line in StringIO("" if data is None else data.decode("utf-8-sig"), newline=""):
            if not line.strip() or line.lstrip().startswith("#"):
                lines.append(line)
            elif (name := next(remaining, None)) is not None:
                lines.append(name + newline)
        if lines and not lines[-1].endswith(("\r", "\n")):
            lines[-1] += newline
        lines.extend(name + newline for name in remaining)
        text = "".join(lines)
    else:
        text = ", ".join(names) + (newline if names else "")
    bom = b"\xef\xbb\xbf" if data is not None and data.startswith(b"\xef\xbb\xbf") else b""
    return bom + text.encode("utf-8")


def save_name_group(app: App, group_id: str, names: tuple[str, ...], *, expected_revision: str) -> NameGroup:
    """Replace one pool, retaining sibling pools and rejecting stale editor drafts."""
    with _NAME_FILE_LOCK:
        for file in _name_files(app):
            if not any(group.group_id == group_id for group in file.groups):
                continue
            data = _read_bytes(file.path)
            current = next(group for group in _load_groups(file, data) if group.group_id == group_id)
            if current.load_error is not None:
                raise ValueError(current.load_error)
            if expected_revision != current.revision:
                raise RuntimeError(_NAMES_CHANGED)
            normalized_names: list[str] = []
            for name in names:
                name = validate_name(name)
                if not current.supports_commas and "," in name:
                    name = validate_name(_COMMA_SPACING.sub(" ", name).strip())
                normalized_names.append(name)
            normalized = tuple(normalized_names)
            if not normalized and not current.allow_empty:
                raise ValueError("Rebirth Light requires at least one name in each pool.")
            if file.format is _NameFormat.EKO and any(name.startswith("#") for name in normalized):
                raise ValueError("Eko names cannot start with # because the mod treats those lines as comments.")
            if normalized == current.names:
                return current
            updated = _serialize_names(file, group_id, normalized, data)
            if len(updated) > MAX_CONFIG_FILE_BYTES:
                raise ValueError(f"Name file exceeds {MAX_CONFIG_FILE_BYTES} bytes.")
            file.path.parent.mkdir(parents=True, exist_ok=True)
            destination = file.path.resolve()
            if data is None:
                try:
                    atomic_create_bytes(destination, updated)
                except FileExistsError:
                    raise RuntimeError(_NAMES_CHANGED) from None
            else:
                def check_source() -> None:
                    if _read_bytes(destination) != data:
                        raise RuntimeError(_NAMES_CHANGED)

                atomic_write_bytes(destination, updated, before_replace=check_source)
            return replace(current, names=normalized, revision=_revision(normalized))
    raise FileNotFoundError("This name group is no longer supplied by an enabled naming mod.")
