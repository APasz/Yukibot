"""Resolve outdoor abundance settings against a catalogue and emit XML redirects."""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from itertools import groupby
import xml.etree.ElementTree as ET

from .catalogue import Catalogue, SpawnWeights, Spawner, require_game_weight
from .models import DEFAULT_ABUNDANCE, Adjustment, FromGroup, Policy, Replacement, Scope, SpawnBiome, SpawnConfig, valid_game_name

_VARIANTS = ("", "Feral", "Radiated", "Infernal", "Charged")
STANDARD_FAMILIES = {"chuck": "zombieChuck", "rancher": "zombieRancher"}


class ReplacementError(ValueError):
    """A replacement policy cannot supply the removed weight for this pool."""

    def __init__(self, spawn: Spawner, group: str, path: tuple[str, ...], *, missing: bool = False) -> None:
        self.spawn = spawn
        self.path = (*path, "replacement")
        reason = (
            f"Missing replacement group {group}." if missing
            else f"No eligible replacements for {spawn.biome}/{spawn.group} in {group}."
        )
        super().__init__(f"{reason} Choose a different pool or No spawn.")


def family_members(base: str, names: set[str]) -> set[str]:
    return names.intersection(base + suffix for suffix in _VARIANTS)


def _named_families(config: SpawnConfig, names: set[str]) -> dict[str, set[str]]:
    families = {key: family_members(base, names) for key, base in STANDARD_FAMILIES.items()}
    families["scorpions"] = {name for name in names if name.startswith("ulmAnimalScorpion")}
    for family, members in config.custom_families.items():
        if family in families or family_members(family, names):
            raise ValueError(f"Custom family {family} conflicts with an existing family or entity.")
        targets: set[str] = set()
        for member in members:
            variants = family_members(member, names)
            if not variants:
                raise ValueError(f"Unknown outdoor member of {family}: {member}")
            if overlap := variants & targets:
                raise ValueError(f"Duplicate variants in {family}: {', '.join(sorted(overlap))}")
            targets.update(variants)
        families[family] = targets
    return families


def available_families(config: SpawnConfig, names: set[str]) -> dict[str, tuple[str, ...]]:
    """Expose installed families and variant sets using the generator's matching rules."""
    families = _named_families(config, names)
    bases = {name.removesuffix(suffix) for name in names for suffix in _VARIANTS if suffix and name.endswith(suffix)}
    bases.difference_update(STANDARD_FAMILIES.values())
    bases.update(key for scope in config.scopes() for key in scope.families)
    for base in sorted(bases):
        if base not in families and valid_game_name(base):
            families[base] = family_members(base, names)
    return {family: tuple(sorted(members)) for family, members in families.items() if members}


@dataclass(frozen=True, slots=True)
class _Layer:
    """Compile each scope once. Weights and replacement policies inherit independently."""

    default: tuple[Policy, tuple[str, ...]] | None
    percentages: dict[str, int]
    policies: dict[str, tuple[Policy, tuple[str, ...]]]


@dataclass(frozen=True, slots=True)
class _Selection:
    percent: int
    replacement: Policy
    policy_path: tuple[str, ...] | None


def _layer(
    scope: Scope, path: tuple[str, ...], names: set[str], families: dict[str, set[str]], catalogue: Catalogue,
) -> _Layer:
    label = "/".join(path[1::2]) or "global"

    def validate_policy(policy: Policy) -> None:
        if isinstance(policy, FromGroup) and policy.group not in catalogue.groups:
            raise ValueError(f"{label}: unknown replacement group {policy.group}.")

    validate_policy(scope.replacement)
    if missing := scope.entities.keys() - names:
        raise ValueError(f"Enemies are absent from {label}: {', '.join(sorted(missing))}")
    default = None if scope.replacement == Replacement.INHERIT else (scope.replacement, path)
    layer = _Layer(default, {}, {})

    def apply(targets: set[str] | tuple[str], rule: Adjustment, selector: tuple[str, ...]) -> None:
        percent = rule if isinstance(rule, int) else rule.percent
        policy = None
        if not isinstance(rule, int) and rule.replacement != Replacement.INHERIT:
            validate_policy(rule.replacement)
            policy = (rule.replacement, selector)
        for name in targets:
            if percent is not None:
                layer.percentages[name] = percent
            if policy is not None:
                layer.policies[name] = policy

    members: set[str] = set()
    for family, rule in scope.families.items():
        targets = families[family] & names if family in families else family_members(family, names)
        if not targets:
            raise ValueError(f"{label}: family {family} matches no outdoor entities.")
        if overlap := targets & members:
            raise ValueError(f"{label}: overlapping family rules for {', '.join(sorted(overlap))}.")
        members.update(targets)
        apply(targets, rule, (*path, "families", family))
    for name, rule in scope.entities.items():
        apply((name,), rule, (*path, "entities", name))
    return layer


def _resolve(names: SpawnWeights, layers: list[_Layer], standard: set[str]) -> dict[str, _Selection]:
    selected: dict[str, _Selection] = {}
    for name in names:
        percent: int | None = None
        policy: Policy = Replacement.STANDARD if name in standard else Replacement.REDISTRIBUTE
        policy_path: tuple[str, ...] | None = None
        for layer in layers:
            if name in layer.percentages:
                percent = layer.percentages[name]
            if override := layer.policies.get(name, layer.default):
                policy, policy_path = override
        if percent is not None:
            selected[name] = _Selection(percent, policy, policy_path)
    return selected


def _scaled(weight: Decimal, percent: int) -> Decimal:
    return weight * percent / DEFAULT_ABUNDANCE


def _apply(
    spawn: Spawner, catalogue: Catalogue, selected: dict[str, _Selection],
    donor_layers: dict[str, list[_Layer]], inherited: list[_Layer], standard: set[str],
) -> SpawnWeights:
    original = catalogue.groups[spawn.group]
    result = original.copy()
    removed: dict[str | None, Decimal] = defaultdict(Decimal)
    origins: dict[str, tuple[str, ...]] = {}
    for name, selection in selected.items():
        result[name] = _scaled(original[name], selection.percent)
        if result[name] >= original[name]:
            continue
        match selection.replacement:
            case Replacement.NONE:
                source = None
            case Replacement.REDISTRIBUTE:
                source = spawn.group
            case Replacement.STANDARD:
                source = spawn.standard_group
            case FromGroup(group=source):
                pass
            case Replacement.INHERIT:
                raise ValueError("Unresolved replacement policy.")
        removed[source] += original[name] - result[name]
        if source is not None and selection.policy_path is not None:
            origins.setdefault(source, selection.policy_path)

    for source, weight in removed.items():
        if source is None:
            result["none"] = result.get("none", Decimal(0)) + weight
            continue
        path = origins.get(source, ("biomes", spawn.biome.value, "groups", spawn.group))
        mix = catalogue.groups.get(source)
        if mix is None:
            raise ReplacementError(spawn, source, path, missing=True)
        # Apply donor restrictions once. Never recursively refill donors or feed a
        # controlled target back into its own pool, even through a different group.
        restrictions = {} if source == spawn.group else _resolve(mix, donor_layers.get(source, inherited), standard)
        donors: SpawnWeights = {}
        for name, value in mix.items():
            if name == "none" or name in selected or not value:
                continue
            if name in restrictions:
                value = _scaled(value, restrictions[name].percent)
            if value:
                donors[name] = value
        total = sum(donors.values(), start=Decimal(0))
        if total <= 0:
            raise ReplacementError(spawn, source, path)
        for name, value in donors.items():
            result[name] = result.get(name, Decimal(0)) + weight * value / total
    for name, value in result.items():
        require_game_weight(value, name)
    require_game_weight(sum(result.values(), start=Decimal(0)), "generated pool total")
    return result


def resolve_weights(catalogue: Catalogue, config: SpawnConfig) -> dict[Spawner, SpawnWeights]:
    """Validate every selector, then resolve each spawner against the unmodified source."""
    by_biome: dict[SpawnBiome, dict[str, Spawner]] = defaultdict(dict)
    for spawn in catalogue.spawners:
        by_biome[spawn.biome][spawn.id] = spawn
    if missing := config.biomes.keys() - by_biome.keys():
        raise ValueError(f"Missing outdoor biomes: {', '.join(sorted(missing))}")

    def entities(groups: set[str]) -> set[str]:
        return {name for group in groups for name in catalogue.groups[group] if name != "none"}

    names = entities({spawn.group for spawn in catalogue.spawners})
    families = _named_families(config, names)
    standard = {member for family in STANDARD_FAMILIES for member in families[family]}
    global_layer = _layer(config, (), names, families, catalogue)
    weights: dict[Spawner, SpawnWeights] = {}
    for biome, spawners in by_biome.items():
        groups = {spawn.group for spawn in spawners.values()}
        layers = [global_layer]
        group_layers: dict[str, list[_Layer]] = {}
        overrides: dict[str, _Layer] = {}
        if local := config.biomes.get(biome):
            path = ("biomes", biome.value)
            layers.append(_layer(local, path, entities(groups), families, catalogue))
            for group, scope in local.groups.items():
                if group not in groups:
                    raise ValueError(f"No outdoor spawner uses {group} in {biome}.")
                layer = _layer(scope, (*path, "groups", group), entities({group}), families, catalogue)
                group_layers[group] = [*layers, layer]
            for identifier, scope in local.spawners.items():
                if identifier not in spawners:
                    raise ValueError(f"Unknown outdoor spawner {biome}/{identifier}.")
                overrides[identifier] = _layer(
                    scope, (*path, "spawners", identifier), entities({spawners[identifier].group}), families, catalogue,
                )
        for spawn in spawners.values():
            active = group_layers.get(spawn.group, layers)
            if spawn.id in overrides:
                active = [*active, overrides[spawn.id]]
            original = catalogue.groups[spawn.group]
            selected = _resolve(original, active, standard)
            if any(rule.percent != DEFAULT_ABUNDANCE and original[name] for name, rule in selected.items()):
                weights[spawn] = _apply(spawn, catalogue, selected, group_layers, layers, standard)
    return weights


def _append_group(append: ET.Element, name: str, weights: SpawnWeights, *, compact: bool) -> None:
    # Keep the first entity even at zero weight. The game uses it for pool classification.
    group = ET.SubElement(append, "entitygroup", name=name)
    if compact:
        for entity, weight in weights.items():
            ET.SubElement(group, "e", n=entity, p=f"{weight:.12g}")
    else:
        group.text = "\n" + "\n".join(f"{entity}, {weight:.12g}" for entity, weight in weights.items()) + "\n"


def build_patches(catalogue: Catalogue, config: SpawnConfig) -> dict[str, ET.Element]:
    """Coalesce identical redirects, splitting shared groups only where settings differ."""
    changed = resolve_weights(catalogue, config)
    group_patch, spawn_patch = ET.Element("configs"), ET.Element("configs")
    append = ET.SubElement(group_patch, "append", xpath="/entitygroups")
    generated: set[str] = set()

    def key(spawn: Spawner) -> tuple[SpawnBiome, str]:
        return spawn.biome, spawn.group

    for (biome, group), matches in groupby(sorted(catalogue.spawners, key=key), key):
        spawns = list(matches)
        first = changed.get(spawns[0])
        shared = first is not None and all(changed.get(spawn) == first for spawn in spawns)
        for spawn in spawns:
            if spawn not in changed:
                continue
            name = f"Yukibot_{biome}_{group}"
            selector = f"/spawning/biome[@name='{biome}']/spawn[@entitygroup='{group}']"
            if not shared:
                name += f"_{spawn.id}"
                selector += f"[@id='{spawn.id}']"
            if name in generated or name in catalogue.groups or name in catalogue.excluded_groups:
                raise ValueError(f"Duplicate generated group {name}.")
            generated.add(name)
            _append_group(append, name, changed[spawn], compact=catalogue.compact)
            ET.SubElement(spawn_patch, "set", xpath=f"{selector}/@entitygroup").text = name
            if shared:
                break
    if not len(append):
        group_patch.remove(append)
    return {"entitygroups.xml": group_patch, "spawning.xml": spawn_patch}
