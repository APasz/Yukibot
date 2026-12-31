"""Read and update the native name lists of supported naming mods."""

from __future__ import annotations

import hashlib
import json
import re
import stat
from codecs import BOM_UTF8
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from enum import Enum, auto
from io import BytesIO, StringIO
from pathlib import Path, PurePosixPath
from threading import Lock
from typing import Literal
from xml.parsers import expat
from xml.sax.saxutils import quoteattr
from zipfile import ZIP_DEFLATED, ZipFile

from pydantic import ValidationError

from _file import atomic_create_bytes, atomic_write_bytes
from archive_safety import validate_archive_member_layout
from apps._app import App
from apps._config_models import MAX_CONFIG_FILE_BYTES
from apps._mod import Mod
from apps._mod_models import mod_capabilities_for_scope
from apps._names import NameGroup, NameGroupEntry, NameGroupError, NameGroupSpec, validate_name

_NAME_FILE_LOCK = Lock()
_NAMES_CHANGED = "This name group changed on disk. Reload the Names tab before saving."
_XML_TAG = re.compile(rb"<[^>\"']*(?:(?:\"[^\"]*\"|'[^']*')[^>\"']*)*>", re.DOTALL)
_XML_ATTRIBUTE = re.compile(rb"([^\s=/>]+)\s*=\s*(\"[^\"]*\"|'[^']*')", re.DOTALL)


class _Format(Enum):
    COMMA_LIST = auto()
    LINES = auto()
    REBIRTH_XML = auto()


@dataclass(frozen=True, slots=True)
class _Provider:
    format: _Format
    groups: tuple[NameGroupSpec, ...]
    mod_path: str | None = None
    app_paths: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (self.mod_path is not None) == bool(self.app_paths):
            raise ValueError("Specify one mod path or a set of alternative app paths.")
        if not self.groups or len({group.group_id for group in self.groups}) != len(self.groups):
            raise ValueError("A naming provider needs distinct groups.")
        if self.format is not _Format.REBIRTH_XML and len(self.groups) != 1:
            raise ValueError("Plain-text naming files support one group.")

    def supplies(self, group_id: str) -> bool:
        return any(spec.group_id == group_id for spec in self.groups)


_PROVIDERS = {
    "minecraft": {
        "villagernames": _Provider(
            _Format.COMMA_LIST,
            (NameGroupSpec(
                group_id="villagernames:custom", label="Villager Names · Custom names",
                supports_commas=False, allow_empty=True, restart_required=True,
            ),),
            app_paths=("config/villagernames/customnames.txt", "config/serilum/villagernames/customnames.txt"),
        ),
    },
    "sevendays": {
        "ekozombienames_ul": _Provider(
            _Format.LINES,
            (NameGroupSpec(
                group_id="eko:custom", label="Eko’s Familiar Foes · Zombies and animals",
                supports_commas=True, allow_empty=True, restart_required=False, comment_prefix="#",
            ),),
            mod_path="Config/SupporterNames.txt",
        ),
        "zzz_rebirthmodslight": _Provider(
            _Format.REBIRTH_XML,
            tuple(
                NameGroupSpec(
                    group_id=f"rebirth:RandomNamesGroup{index}", label=f"Rebirth Light · {label}",
                    supports_commas=False, allow_empty=False, restart_required=True,
                    forbidden_characters="\ufffe\uffff",
                )
                for index, label in enumerate(("Zombies", "Feral", "Radiated", "Bosses"), start=1)
            ),
            mod_path="Config/blocks.xml",
        ),
    },
}
NAMES_EDITOR_APP_SCOPES = frozenset(_PROVIDERS)


@dataclass(frozen=True, slots=True)
class _NameFile:
    provider: _Provider
    path: Path
    destination: Path
    source_path: str

    @classmethod
    def resolve(cls, provider: _Provider, root: Path, relative: str, *, folder: str | None = None) -> _NameFile:
        path = root / relative
        destination = path.resolve()
        if not destination.is_relative_to(root.resolve()):
            raise ValueError("A naming file points outside its configured directory.")
        source_path = relative if folder is None else f"{folder}/{relative}"
        return cls(provider, path, destination, source_path)

    def publish(self, original: bytes | None, updated: bytes) -> None:
        def check_source() -> None:
            if self.path.resolve() != self.destination:
                raise RuntimeError(_NAMES_CHANGED)
            if original is not None and _read_bytes(self.destination) != original:
                raise RuntimeError(_NAMES_CHANGED)

        _check_size(len(updated))
        if original is not None:
            atomic_write_bytes(self.destination, updated, before_replace=check_source)
            return
        self.destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            atomic_create_bytes(self.destination, updated, before_create=check_source)
        except FileExistsError:
            raise RuntimeError(_NAMES_CHANGED) from None

    def error(self, spec: NameGroupSpec, message: str) -> NameGroupError:
        return NameGroupError(
            group_id=spec.group_id, label=spec.label, source_path=self.source_path, load_error=message,
        )


@dataclass(frozen=True, slots=True)
class _NamePool:
    """One decoded pool and the original XML byte range, when applicable."""

    spec: NameGroupSpec
    text: str
    value_span: tuple[int, int] | None = None

    def names(self, file_format: _Format) -> Iterator[str]:
        if file_format is _Format.LINES:
            for line in StringIO(self.text, newline=""):
                if _line_is_name(name := line.strip(), self.spec):
                    yield name
        else:
            for part in self.text.split(","):
                if name := part.strip():
                    yield name

    def group(self, file: _NameFile) -> NameGroupEntry:
        names = tuple(self.names(file.provider.format))
        try:
            return NameGroup.model_validate(
                dict(self.spec, source_path=file.source_path, names=names, revision=_revision(names))
            )
        except ValidationError as error:
            issue = error.errors(include_input=False, include_url=False)[0]
            return file.error(self.spec, issue["msg"])


def _enabled_name_mods(app: App, *, sort_by_added: bool) -> Iterator[tuple[Mod, _Provider]]:
    providers = _PROVIDERS.get(app.scope)
    if providers is None or app.mods is None:
        return
    for mod in app.mods.list_mods(True, sort_by_added=sort_by_added):
        provider = providers.get((mod.native_metadata_id() or "").casefold())
        if provider is not None:
            yield mod, provider


def _name_files(app: App) -> tuple[_NameFile, ...]:
    files: list[_NameFile] = []
    for mod, provider in _enabled_name_mods(app, sort_by_added=True):
        if provider.mod_path is not None:
            files.append(_NameFile.resolve(provider, mod.path, provider.mod_path, folder=mod.name))
            continue
        candidates = tuple(_NameFile.resolve(provider, app.directory, relative) for relative in provider.app_paths)
        existing = [file for file in candidates if file.destination.exists()]
        if len(existing) > 1:
            raise ValueError(f"Multiple {provider.groups[0].label} lists exist. Remove the obsolete list first.")
        files.append(existing[0] if existing else candidates[0])
    if len({file.provider for file in files}) != len(files):
        raise ValueError("Multiple enabled copies of the same naming mod were found.")
    return tuple(files)


def supports_name_groups(app: App) -> bool:
    return next(_enabled_name_mods(app, sort_by_added=False), None) is not None


def _check_size(size: int) -> None:
    if size > MAX_CONFIG_FILE_BYTES:
        raise ValueError(f"Name file exceeds {MAX_CONFIG_FILE_BYTES} bytes.")


def _read_bytes(path: Path) -> bytes | None:
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("The naming path must point to a regular file.")
        _check_size(info.st_size)
        with path.open("rb") as handle:
            data = handle.read(MAX_CONFIG_FILE_BYTES + 1)
    except FileNotFoundError:
        return None
    _check_size(len(data))
    return data


def _rebirth_properties(data: bytes, keys: Mapping[str, NameGroupSpec]) -> dict[str, _NamePool | None]:
    parser = expat.ParserCreate(encoding="UTF-8")
    scopes: list[Literal["other", "rebirth", "advanced"]] = ["other"]
    properties: dict[str, _NamePool | None] = {}

    def start_element(tag: str, attributes: dict[str, str]) -> None:
        scope = scopes[-1]
        key = attributes.get("name", "")
        if tag == "block":
            scope = "rebirth" if key == "RebirthFeatures" else "other"
        elif tag == "property" and scope != "other" and "class" in attributes:
            scope = "advanced" if attributes["class"] == "AdvancedFeatures" else "other"
        scopes.append(scope)
        if tag != "property" or "class" in attributes or scope != "advanced" or (spec := keys.get(key)) is None:
            return
        if key in properties or "value" not in attributes:
            properties[key] = None
            return
        offset = parser.CurrentByteIndex
        match = _XML_TAG.match(data, offset)
        value_match = None if match is None else next(
            (attribute for attribute in _XML_ATTRIBUTE.finditer(match.group()) if attribute[1] == b"value"), None
        )
        if value_match is None:
            raise ValueError(f"Rebirth name property {key} is invalid.")
        start, end = value_match.span(2)
        properties[key] = _NamePool(spec, attributes["value"], (offset + start, offset + end))

    def reject_doctype(*_args: object) -> None:
        raise ValueError("Name files must not declare XML document types.")

    def validate_encoding(_version: str, encoding: str | None, _standalone: int) -> None:
        if encoding is not None and encoding.casefold() not in {"utf-8", "utf8"}:
            raise ValueError("Rebirth names XML must use UTF-8 encoding.")

    def end_element(_tag: str) -> None:
        scopes.pop()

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


def _line_is_name(line: str, spec: NameGroupSpec) -> bool:
    return bool(line) and (spec.comment_prefix is None or not line.startswith(spec.comment_prefix))


def _pools(file: _NameFile, data: bytes | None) -> dict[str, _NamePool | NameGroupError]:
    provider = file.provider
    if provider.format is not _Format.REBIRTH_XML:
        spec, = provider.groups
        return {spec.group_id: _NamePool(spec, "" if data is None else data.decode("utf-8-sig"))}
    if data is None:
        raise FileNotFoundError("Rebirth’s blocks.xml name configuration is missing.")
    keys = {spec.group_id.partition(":")[2]: spec for spec in provider.groups}
    properties = _rebirth_properties(data, keys)
    return {
        spec.group_id: properties.get(key) or file.error(spec, f"Rebirth name property {key} is missing or ambiguous.")
        for key, spec in keys.items()
    }


def load_name_groups(app: App) -> tuple[NameGroupEntry, ...] | None:
    files = _name_files(app)
    if not files:
        return None
    groups: list[NameGroupEntry] = []
    for file in files:
        try:
            for pool in _pools(file, _read_bytes(file.destination)).values():
                groups.append(pool if isinstance(pool, NameGroupError) else pool.group(file))
        except (OSError, ValueError) as error:
            # Filesystem exceptions may include the absolute server path.
            message = "Name file is missing or unreadable." if isinstance(error, OSError) else str(error)
            groups.extend(file.error(spec, message) for spec in file.provider.groups)
    return tuple(groups)


def build_name_list_archive(app: App) -> bytes:
    """Snapshot saved naming files for extraction directly into the client's Mods directory."""
    if not mod_capabilities_for_scope(app.scope).requires_client_name_files:
        raise FileNotFoundError("This app does not require client name files.")
    files = _name_files(app)
    if not files:
        raise FileNotFoundError("No enabled naming mods provide client name files.")
    validate_archive_member_layout(
        ((PurePosixPath(file.source_path), False) for file in files), archive_label="Name lists",
    )
    snapshots: list[tuple[_NameFile, bytes]] = []
    with _NAME_FILE_LOCK:
        for file in files:
            data = _read_bytes(file.destination)
            if data is None:
                raise FileNotFoundError(f"Name file is missing: {file.source_path}")
            snapshots.append((file, data))
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for file, data in snapshots:
            for pool in _pools(file, data).values():
                if isinstance(pool, NameGroupError):
                    raise ValueError(pool.load_error)
                for name in pool.names(file.provider.format):
                    validate_name(name)
            archive.writestr(file.source_path, data)
    return output.getvalue()


def _serialize_names(
    provider: _Provider, names: tuple[str, ...], data: bytes | None, pool: _NamePool,
) -> bytes:
    if provider.format is _Format.REBIRTH_XML:
        if data is None or pool.value_span is None:
            raise ValueError("Cannot update a missing XML attribute.")
        value = quoteattr(",".join(names)).encode("utf-8")
        start, end = pool.value_span
        view = memoryview(data)
        return b"".join((view[:start], value, view[end:]))
    newline = "\r\n" if data is not None and b"\r\n" in data else "\n"
    if provider.format is _Format.LINES:
        remaining = iter(names)
        lines: list[str] = []
        for line in StringIO(pool.text, newline=""):
            if not _line_is_name(line.strip(), pool.spec):
                lines.append(line)
            elif (name := next(remaining, None)) is not None:
                lines.append(name + newline)
        if lines and not lines[-1].endswith(("\r", "\n")):
            lines[-1] += newline
        lines.extend(name + newline for name in remaining)
        text = "".join(lines)
    else:
        text = ", ".join(names) + (newline if names else "")
    # Distinguish a leading U+FEFF in a name from the file's encoding marker on the next read.
    if text.startswith("\ufeff") or (data is not None and data.startswith(BOM_UTF8)):
        return text.encode("utf-8-sig")
    return text.encode("utf-8")


def save_name_group(app: App, group_id: str, names: tuple[str, ...], *, expected_revision: str) -> NameGroup:
    """Replace one pool, retaining sibling pools and rejecting stale editor drafts."""
    file = next((file for file in _name_files(app) if file.provider.supplies(group_id)), None)
    if file is None:
        raise FileNotFoundError("This name group is no longer supplied by an enabled naming mod.")
    with _NAME_FILE_LOCK:
        data = _read_bytes(file.destination)
        pool = _pools(file, data)[group_id]
        if isinstance(pool, NameGroupError):
            raise ValueError(pool.load_error)
        current = pool.group(file)
        if isinstance(current, NameGroupError):
            raise ValueError(current.load_error)
        if expected_revision != current.revision:
            raise RuntimeError(_NAMES_CHANGED)
        normalized = current.normalize(names)
        if normalized == current.names:
            return current
        updated = _serialize_names(file.provider, normalized, data, pool)
        file.publish(data, updated)
        return current.model_copy(update={"names": normalized, "revision": _revision(normalized)})
