"""Read the game and optional Undead Legacy XML into a game-independent catalogue."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from functools import lru_cache
import math
from pathlib import Path
import re
import struct
from typing import NamedTuple, cast
import xml.etree.ElementTree as ET

from .models import SpawnBiome, valid_game_name

SpawnWeights = dict[str, Decimal]
_GROUP_SELECTOR = re.compile(r"/entitygroups/entitygroup\[@name='([^']+)'\]")
_BIOME_SELECTOR = re.compile(r"/spawning/biome\[@name='([a-z_]+)'\]")
_GAME_FLOAT = struct.Struct("<f")
_WEIGHT_TEXT = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


class Daytime(StrEnum):
    ANY = "Any"
    DAY = "Day"
    NIGHT = "Night"


@dataclass(frozen=True, slots=True)
class Spawner:
    biome: SpawnBiome
    group: str
    id: str
    time: Daytime

    @property
    def standard_group(self) -> str:
        return "ZombiesNight" if self.time == Daytime.NIGHT else "ZombiesAll"


@dataclass(frozen=True, slots=True)
class Catalogue:
    spawners: tuple[Spawner, ...]
    groups: dict[str, SpawnWeights]
    compact: bool
    excluded_groups: frozenset[str] = frozenset()


class SourceFiles(NamedTuple):
    groups: Path
    spawning: Path
    classes: Path


def source_files(directory: Path, *, undead_legacy: bool) -> tuple[SourceFiles] | tuple[SourceFiles, SourceFiles]:
    """List the exact inputs in load order for both parsing and change detection."""
    def files(folder: Path) -> SourceFiles:
        return SourceFiles(folder / "entitygroups.xml", folder / "spawning.xml", folder / "entityclasses.xml")

    vanilla = files(directory / "Data/Config")
    return (vanilla, files(directory / "Mods/UndeadLegacy/Config")) if undead_legacy else (vanilla,)


def _named_groups(root: ET.Element) -> dict[str, ET.Element]:
    groups: dict[str, ET.Element] = {}
    for group in root:
        name = group.get("name")
        if group.tag != "entitygroup" or name is None or name in groups:
            raise ValueError("Entity groups must have unique, named entitygroup elements.")
        groups[name] = group
    return groups


def _stock_groups(vanilla: SourceFiles, overlay: SourceFiles | None = None) -> dict[str, ET.Element]:
    """Apply the supported Undead Legacy additions and replacements over vanilla groups."""
    root = ET.parse(vanilla.groups).getroot()
    if root.tag != "entitygroups":
        raise ValueError("Spawn abundance requires an entitygroups root.")
    groups = _named_groups(root)
    if overlay is None:
        return groups
    patches = ET.parse(overlay.groups).getroot()
    for operation in patches:
        selector = operation.get("xpath", "")
        if operation.tag == "append" and selector == "/entitygroups":
            additions = _named_groups(operation)
            if groups.keys() & additions.keys():
                raise ValueError("UL appends duplicate entity groups.")
            groups.update(additions)
        elif operation.tag == "set" and (match := _GROUP_SELECTOR.fullmatch(selector)):
            name = match[1]
            if not valid_game_name(name) or name not in groups:
                raise ValueError(f"UL replaces a missing entity group: {name}")
            groups[name] = operation
        else:
            raise ValueError(f"Unsupported UL entity group patch: {operation.tag} {selector}")
    return groups


def require_game_weight(weight: Decimal, label: str) -> None:
    """Reject values that overflow or lose positive weight in the game's float format."""
    if not weight.is_finite() or weight < 0:
        raise ValueError(f"Invalid spawn weight for {label}: {weight}")
    try:
        native = cast(tuple[float], _GAME_FLOAT.unpack(_GAME_FLOAT.pack(float(weight))))[0]
    except OverflowError as error:
        raise ValueError(f"Spawn weight exceeds the game's float range for {label}: {weight}") from error
    if not math.isfinite(native) or (weight > 0 and native == 0):
        raise ValueError(f"Spawn weight is outside the game's float range for {label}: {weight}")


@lru_cache(maxsize=1024)
def _entry(name: str, raw: str) -> tuple[str, Decimal]:
    """Stock groups repeat the same names and weights thousands of times."""
    if not valid_game_name(name):
        raise ValueError(f"Invalid spawn entity name: {name!r}")
    if not _WEIGHT_TEXT.fullmatch(raw):
        raise ValueError(f"Invalid spawn weight for {name}: {raw}")
    try:
        weight = Decimal(raw)
    except InvalidOperation as error:
        raise ValueError(f"Invalid spawn weight for {name}: {raw}") from error
    require_game_weight(weight, name)
    return name, weight


def parse_weights(group: ET.Element, *, compact: bool = False) -> SpawnWeights:
    weights: SpawnWeights = {}

    def add(name: str, raw: str) -> None:
        name, weight = _entry(name, raw.strip())
        weights[name] = weights[name] + weight if name in weights else weight

    def text_entries(text: str | None) -> None:
        if not text:
            return
        for line in text.splitlines():
            if entry := line.strip():
                name, separator, raw = entry.partition(",")
                add(name.strip(), raw if separator else "1")

    tag, key, probability = ("e", "n", "p") if compact else ("entity", "name", "prob")
    allowed = {key, probability}
    text_entries(group.text)
    for element in group:
        if (
            element.tag != tag or not element.get(key) or not allowed.issuperset(element.attrib)
            or len(element) or (element.text or "").strip()
        ):
            raise ValueError(f"Unsupported spawn entry. Expected {tag}/{key}/{probability} syntax.")
        add(element.attrib[key], element.get(probability, "1"))
        text_entries(element.tail)
    total = sum(weights.values(), start=Decimal(0))
    if total <= 0:
        raise ValueError("Spawn pools must have a positive total weight.")
    require_game_weight(total, "pool total")
    return weights


def _spawners(vanilla: SourceFiles, overlay: SourceFiles | None = None) -> tuple[Spawner, ...]:
    base = ET.parse(vanilla.spawning).getroot()
    if base.tag != "spawning":
        raise ValueError("Spawn abundance requires a spawning root.")
    biomes: dict[SpawnBiome, ET.Element] = {}
    for element in base.findall("biome"):
        biome = SpawnBiome(element.get("name"))
        if biome in biomes:
            raise ValueError(f"Duplicate biome {biome}.")
        biomes[biome] = element
    if overlay is not None:
        patches = ET.parse(overlay.spawning).getroot()
        replaced: set[SpawnBiome] = set()
        for operation in patches:
            match = _BIOME_SELECTOR.fullmatch(operation.get("xpath", ""))
            if operation.tag != "set" or match is None:
                raise ValueError("Unsupported UL biome spawning patch.")
            biome = SpawnBiome(match[1])
            if biome not in biomes or biome in replaced:
                raise ValueError(f"Missing or duplicate UL biome {biome}.")
            replaced.add(biome)
            biomes[biome] = operation
        if not replaced:
            raise ValueError("Missing UL biome spawning patches.")

    result: list[Spawner] = []
    for biome, element in biomes.items():
        ids: set[str] = set()
        for spawn in element:
            if spawn.tag != "spawn":
                raise ValueError(f"Unsupported outdoor spawner in {biome}: {spawn.tag}")
            group = spawn.get("entitygroup", "")
            identifier = spawn.get("id", "")
            if not valid_game_name(group) or not valid_game_name(identifier) or identifier in ids:
                raise ValueError(f"Invalid or duplicate outdoor spawner {biome}/{identifier} ({group}).")
            ids.add(identifier)
            result.append(Spawner(biome, group, identifier, Daytime(spawn.get("time", Daytime.ANY))))
    if not result:
        raise ValueError("No supported outdoor pools were found.")
    return tuple(result)


def read_catalogue(directory: Path, *, undead_legacy: bool) -> Catalogue:
    """Validate outdoor groups and offer only readable, populated groups as donors."""
    sources = source_files(directory, undead_legacy=undead_legacy)
    groups = _stock_groups(*sources)
    spawners = _spawners(*sources)
    outdoor = {spawn.group for spawn in spawners}
    if missing := outdoor - groups.keys():
        raise ValueError(f"Missing outdoor groups: {', '.join(sorted(missing))}")
    classes = {
        entity.attrib["name"]
        for source in sources
        for entity in ET.parse(source.classes).getroot().iter("entity_class")
        if "name" in entity.attrib
    }
    classes.add("none")
    compact = not undead_legacy and any(groups[name].find("e") is not None for name in outdoor)
    valid: dict[str, SpawnWeights] = {}
    for name, element in groups.items():
        if not valid_game_name(name):
            continue
        try:
            weights = parse_weights(element, compact=compact)
            if not classes.issuperset(weights):
                unknown = weights.keys() - classes
                raise ValueError(f"Unknown spawn entities: {', '.join(sorted(unknown))}")
            if not any(weight > 0 and enemy != "none" for enemy, weight in weights.items()):
                raise ValueError("No enabled entities.")
            if name in outdoor and next(iter(weights)) == "none":
                raise ValueError("An outdoor pool must start with an entity for native classification.")
        except ValueError as error:
            if name in outdoor:
                raise ValueError(f"{name}: {error}") from error
            continue
        valid[name] = weights
    return Catalogue(spawners, valid, compact, frozenset(groups.keys() - valid.keys()))
