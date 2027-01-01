"""Read embedded mod declarations once per inventory scan, independent of launcher metadata."""

import logging
import tomllib
import zipfile
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path

from _json_data import decode_json, is_dict, is_list
from apps._install_types import MinecraftLoader
from apps._mod_models import ModSide
from apps.minecraft.files import jar_text, manifest_attributes

log = logging.getLogger(__name__)


class DependencyKind(StrEnum):
    REQUIRED = "required"
    OPTIONAL = "optional"
    RECOMMENDED = "recommended"
    SUGGESTED = "suggested"
    INCOMPATIBLE = "incompatible"
    DISCOURAGED = "discouraged"


_FABRIC_DEPENDENCIES = {
    "depends": DependencyKind.REQUIRED,
    "recommends": DependencyKind.RECOMMENDED,
    "suggests": DependencyKind.SUGGESTED,
    "breaks": DependencyKind.INCOMPATIBLE,
    "conflicts": DependencyKind.DISCOURAGED,
}


@dataclass(frozen=True, slots=True)
class ModDependency:
    """Preserve the loader's range syntax. Multiple Fabric ranges are alternatives."""

    mod_id: str
    kind: DependencyKind
    version_ranges: tuple[str, ...]
    side: ModSide = ModSide.BOTH


@dataclass(frozen=True, slots=True)
class MinecraftModMetadata:
    loader: MinecraftLoader
    mod_id: str | None
    version: str | None
    display_name: str | None
    homepage: str | None
    description: str | None
    dependencies: tuple[ModDependency, ...] = ()
    provides: tuple[str, ...] = ()
    side: ModSide | None = None


def _text(value: object) -> str | None:
    return (value.strip() or None) if isinstance(value, str) else None


def _version(value: object) -> str | None:
    version = _text(value)
    if version and version.startswith("${") and version.endswith("}"):
        return None
    return version


def _forge_dependency(raw: object, loader: MinecraftLoader) -> ModDependency:
    if not is_dict(raw) or not (mod_id := _text(raw.get("modId"))):
        raise ValueError("Missing dependency modId")
    if loader is MinecraftLoader.NEOFORGE:
        kind = DependencyKind(raw.get("type", DependencyKind.REQUIRED))
        if kind in (DependencyKind.SUGGESTED, DependencyKind.RECOMMENDED):
            raise ValueError(f"Invalid NeoForge dependency type for {mod_id}: {kind}")
    else:
        mandatory = raw.get("mandatory")
        if not isinstance(mandatory, bool):
            raise ValueError(f"Expected a boolean mandatory flag for {mod_id}")
        kind = DependencyKind.REQUIRED if mandatory else DependencyKind.OPTIONAL
    side = raw.get("side", ModSide.BOTH)
    if not isinstance(side, str):
        raise ValueError(f"Invalid dependency side for {mod_id}")
    if "versionRange" in raw and not isinstance(raw["versionRange"], str):
        raise ValueError(f"Invalid version range for {mod_id}")
    version_range = _text(raw.get("versionRange"))
    return ModDependency(mod_id, kind, (version_range,) if version_range else (), ModSide(side.casefold()))


def _forge_dependencies(rows: object, mod_id: str, loader: MinecraftLoader) -> Iterator[ModDependency]:
    if not is_list(rows):
        log.warning("Invalid dependency table for %s", mod_id)
        return
    for row in rows:
        try:
            yield _forge_dependency(row, loader)
        except ValueError as error:
            log.warning("Invalid dependency for %s: %s", mod_id, error)


def _forge_mods(source: str, loader: MinecraftLoader) -> Iterator[MinecraftModMetadata]:
    document: Mapping[str, object] = tomllib.loads(source)
    mods = document.get("mods")
    if not is_list(mods):
        return
    tables = document.get("dependencies")
    dependencies: dict[str, tuple[ModDependency, ...]] = {}
    for mod in mods:
        if not is_dict(mod):
            continue
        mod_id = _text(mod.get("modId"))
        if mod_id and mod_id not in dependencies and is_dict(tables) and mod_id in tables:
            dependencies[mod_id] = tuple(_forge_dependencies(tables[mod_id], mod_id, loader))
        yield MinecraftModMetadata(
            loader=loader, mod_id=mod_id,
            version=_version(mod.get("version")),
            display_name=_text(mod.get("displayName")),
            homepage=_text(mod.get("displayURL")),
            description=_text(mod.get("description")),
            dependencies=dependencies.get(mod_id, ()) if mod_id else (),
        )


def _fabric_dependencies(document: Mapping[str, object]) -> Iterator[ModDependency]:
    for key, kind in _FABRIC_DEPENDENCIES.items():
        table = document.get(key)
        if not is_dict(table):
            continue
        for name, value in table.items():
            mod_id = _text(name)
            alternatives = value if is_list(value) else (value,)
            ranges = tuple(text for item in alternatives if (text := _text(item)))
            if not mod_id or not ranges or len(ranges) != len(alternatives):
                log.warning("Invalid %s entry for %s in fabric.mod.json", key, name)
                continue
            yield ModDependency(mod_id, kind, ranges)


def _json_mod(source: str, loader: MinecraftLoader) -> Iterator[MinecraftModMetadata]:
    document = decode_json(source)
    if not isinstance(document, dict):
        return
    if loader is MinecraftLoader.QUILT:
        identity = document.get("quilt_loader")
        if not isinstance(identity, dict):
            return
        metadata = identity.get("metadata")
        details = metadata if isinstance(metadata, dict) else {}
    else:
        identity = details = document
    contact = details.get("contact")
    provides = identity.get("provides")
    side = None
    if loader is MinecraftLoader.FABRIC:
        environment = identity.get("environment", "*")
        if environment == "*":
            side = ModSide.BOTH
        elif environment in (ModSide.CLIENT, ModSide.SERVER):
            side = ModSide(environment)
    yield MinecraftModMetadata(
        loader=loader, mod_id=_text(identity.get("id")),
        version=_version(identity.get("version")),
        display_name=_text(details.get("name")),
        homepage=_text(contact.get("homepage")) if isinstance(contact, dict) else None,
        description=_text(details.get("description")),
        dependencies=tuple(_fabric_dependencies(document)) if loader is MinecraftLoader.FABRIC else (),
        provides=tuple(text for item in provides if (text := _text(item))) if isinstance(provides, list) else (),
        side=side,
    )


# Preserve catalogue precedence for JARs with multiple loader descriptors.
_DESCRIPTORS = (
    (MinecraftLoader.NEOFORGE, "META-INF/neoforge.mods.toml", _forge_mods),
    (MinecraftLoader.FORGE, "META-INF/mods.toml", _forge_mods),
    (MinecraftLoader.FABRIC, "fabric.mod.json", _json_mod),
    (MinecraftLoader.QUILT, "quilt.mod.json", _json_mod),
)


def read_mod_metadata(pointer: Path) -> tuple[MinecraftModMetadata, ...]:
    """Keep usable declarations from a multi-loader JAR if another descriptor is malformed."""
    if not pointer.is_file():
        return ()
    mods: list[MinecraftModMetadata] = []
    try:
        with zipfile.ZipFile(pointer) as archive:
            for loader, member, parse in _DESCRIPTORS:
                source = jar_text(archive, member)
                if source is None:
                    continue
                try:
                    mods.extend(parse(source, loader))
                except (ValueError, RecursionError) as error:
                    log.warning("Cannot parse %s in %s: %s", member, pointer.name, error)
            if any(mod.version is None for mod in mods):
                version = _version(manifest_attributes(archive).get("implementation-version"))
                if version:
                    return tuple(mod if mod.version else replace(mod, version=version) for mod in mods)
    except (OSError, zipfile.BadZipFile):
        return ()
    return tuple(mods)
