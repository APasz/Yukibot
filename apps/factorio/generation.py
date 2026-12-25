"""Project and edit Factorio's next-world files without round-tripping mod data through a browser."""

import json
import logging
import math
from dataclasses import dataclass
from io import StringIO
from itertools import chain
from typing import Final, NamedTuple

from pydantic import JsonValue

from apps._config_files import ConfigChangedError, ConfigFiles, config_revision, read_config_bytes
from apps._config_models import MAX_CONFIG_FILE_BYTES, ConfigSelection, ConfigWrite
from apps._config_syntax import settings_json_object
from apps._generation_models import (
    ControlCategory, ControlField, FactorioGenerationRevision, GenerationControl, GenerationControlEdit, GenerationFiles,
    GenerationForm, GenerationNumber, GenerationNumberKind, GenerationRange, GenerationState, GenerationToggle,
    GenerationUpdate, GenerationValue,
)
from apps._setting_metadata import SettingsConflictError
from . import FACTORIO_GENERATION_ACCESS_LEVEL, Factorio, FactorioMapExchangeData, factorio_example_config_path
from .map_exchange import offline_parser_available

log = logging.getLogger(__name__)

_MAP_SETTINGS_ID = "map-settings/map-settings.json"
_MAP_GEN_SETTINGS_ID = "map-gen-settings/map-gen-settings.json"
_TICKS_PER_MINUTE = 3_600
_UINT32_MAX = 2**32 - 1
_MAP_DIMENSION_LIMIT = 2_000_000
_EXPRESSIONS = "property_expression_names"
_CONTROLS = "autoplace_controls"
_PRETTY_JSON = json.JSONEncoder(indent=4, ensure_ascii=False, allow_nan=False)
_ELEVATIONS = {"": "Normal terrain", "elevation_lakes": "Lakes elevation", "elevation_island": "Island"}
_SIZE_NAMES = {
    name: value
    for value, names in (
        (0.0, ("none",)),
        (0.5, ("very-low", "very-small", "very-poor")),
        (1 / math.sqrt(2), ("low", "small", "poor")),
        (1.0, ("normal", "medium", "regular")),
        (math.sqrt(2), ("high", "big", "good")),
        (2.0, ("very-high", "very-big", "very-good")),
    )
    for name in names
}

_CONTROL_STEP = 0.05
_CONTROL_RANGES: Final[dict[ControlField, GenerationRange]] = {
    field: GenerationRange(minimum=_CONTROL_STEP if field == "frequency" else 0, maximum=6, step=_CONTROL_STEP, default=1)
    for field in ("frequency", "size", "richness")
}
_COLUMNS: Final[dict[ControlCategory, dict[ControlField, str]]] = {
    "resources": {"frequency": "Frequency", "size": "Size", "richness": "Richness"},
    "terrain": {"frequency": "Scale", "size": "Coverage"},
    "cliffs": {"frequency": "Frequency", "size": "Continuity"},
    "enemy": {"frequency": "Frequency", "size": "Size"},
}
_PLANETS: Final[dict[str, dict[ControlCategory, dict[str, str]]]] = {
    "Nauvis": {
        "resources": {
            "iron-ore": "Iron ore", "copper-ore": "Copper ore", "stone": "Stone", "coal": "Coal",
            "uranium-ore": "Uranium ore", "crude-oil": "Crude oil",
        },
        "terrain": {
            "water": "Water", "trees": "Trees", "rocks": "Rocks", "starting_area_moisture": "Starting-area moisture",
        },
        "enemy": {"enemy-base": "Enemy bases"},
        "cliffs": {"nauvis_cliff": "Cliffs"},
    },
    "Vulcanus": {
        "resources": {
            "vulcanus_coal": "Coal", "tungsten_ore": "Tungsten ore", "calcite": "Calcite",
            "sulfuric_acid_geyser": "Sulfuric acid geysers",
        },
        "terrain": {"vulcanus_volcanism": "Volcanism"},
    },
    "Gleba": {
        "resources": {"gleba_stone": "Stone"},
        "terrain": {"gleba_plants": "Yumako and jellynut plants", "gleba_water": "Water"},
        "enemy": {"gleba_enemy_base": "Pentapod nests"},
        "cliffs": {"gleba_cliff": "Cliffs"},
    },
    "Fulgora": {
        "resources": {"scrap": "Scrap"},
        "terrain": {"fulgora_islands": "Islands"},
        "cliffs": {"fulgora_cliff": "Cliffs"},
    },
    "Aquilo": {
        "resources": {
            "lithium_brine": "Lithium brine", "fluorine_vent": "Fluorine vents", "aquilo_crude_oil": "Crude oil",
        },
    },
}


class _ControlDetails(NamedTuple):
    planet: str | None
    category: ControlCategory
    label: str


_CONTROL_CATALOGUE = {
    key: _ControlDetails(planet, category, label)
    for planet, groups in _PLANETS.items()
    for category, controls in groups.items()
    for key, label in controls.items()
}


def _number(
    group: str, label: str, maximum: float, step: float = 1, *, default: float | None = None,
    kind: GenerationNumberKind = "number", minimum: float = 0, hint: str | None = None,
) -> GenerationNumber:
    return GenerationNumber(
        group=group, label=label, kind=kind, default=default, minimum=minimum, maximum=maximum, step=step, hint=hint,
    )


# Bare keys and property expressions live in map-gen-settings. Other sections belong to map-settings.
_NUMBERS = {
    "seed": _number("Map", "Seed", _UINT32_MAX, kind="integer", hint="Leave blank for a random seed."),
    "width": _number("Map", "Width", _MAP_DIMENSION_LIMIT, default=0, kind="integer", hint="0 = unlimited"),
    "height": _number("Map", "Height", _MAP_DIMENSION_LIMIT, default=0, kind="integer", hint="0 = unlimited"),
    "starting_area": _number("Enemy", "Starting area size", 6, 0.05, default=1),
    **{
        f"{_EXPRESSIONS}.control:{axis}:{field}": spec
        for axis, label in (("moisture", "Moisture"), ("aux", "Terrain type"))
        for field, spec in (
            ("frequency", _number("Terrain", f"{label} scale", 6, 0.05, default=1, kind="scale", minimum=0.05)),
            ("bias", _number("Terrain", f"{label} bias", 1, 0.01, default=0, kind="bias", minimum=-1)),
        )
    },
    "enemy_expansion.min_expansion_distance": _number("Expansion", "Minimum expansion distance", 32, kind="integer"),
    "enemy_expansion.max_expansion_distance": _number("Expansion", "Maximum expansion distance", 64, kind="integer"),
    "enemy_expansion.evolution_group_size_factor": _number("Expansion", "Evolution group size factor", 32, 0.1),
    "enemy_expansion.min_expansion_cooldown": _number("Expansion", "Minimum cooldown", 96, 1 / 60, kind="minutes"),
    "enemy_expansion.max_expansion_cooldown": _number("Expansion", "Maximum cooldown", 192, 1 / 60, kind="minutes"),
    "enemy_evolution.time_factor": _number("Evolution", "Time factor", 0.0001, 0.000001),
    "enemy_evolution.destroy_factor": _number("Evolution", "Destroy factor", 0.1, 0.0001),
    "enemy_evolution.pollution_factor": _number("Evolution", "Pollution factor", 0.0001, 0.0000001),
    "pollution.ageing": _number("Pollution", "Absorption modifier", 5, 0.01),
    "pollution.enemy_attack_pollution_consumption_modifier": _number("Pollution", "Attack cost modifier", 5, 0.01),
    "pollution.min_pollution_to_damage_trees": _number("Pollution", "Minimum to damage trees", 10_000),
    "pollution.pollution_restored_per_tree_damage": _number("Pollution", "Absorbed per damaged tree", 10_000),
    "pollution.diffusion_ratio": _number("Pollution", "Diffusion ratio", 1, 0.001, hint="0.02 = 2%."),
    "difficulty_settings.technology_price_multiplier": _number("Technology", "Price multiplier", 100, 0.01, minimum=0.001),
    "asteroids.spawning_rate": _number("Asteroids", "Spawning rate", 10, 0.01),
    "difficulty_settings.spoil_time_modifier": _number("Spoiling", "Spoiling rate", 10, 0.01),
}
_TOGGLES = {
    "peaceful_mode": GenerationToggle(group="Enemy", label="Peaceful mode", value=False),
    "no_enemies_mode": GenerationToggle(group="Enemy", label="No enemies", value=False),
    "enemy_expansion.enabled": GenerationToggle(group="Expansion", label="Enemy expansion", value=True),
    "enemy_evolution.enabled": GenerationToggle(group="Evolution", label="Evolution", value=True),
    "pollution.enabled": GenerationToggle(group="Pollution", label="Pollution", value=True),
}


type _Object = dict[str, JsonValue]


@dataclass(frozen=True, slots=True)
class GenerationReplacement:
    revision: FactorioGenerationRevision
    files: GenerationFiles


@dataclass(frozen=True, slots=True)
class _Snapshot:
    files: GenerationFiles
    revision: FactorioGenerationRevision
    example: _Object


def _section(parent: _Object, name: str) -> _Object:
    if name not in parent:
        return {}
    section = parent[name]
    if not isinstance(section, dict):
        raise ValueError("Expected a map settings object.")
    return section


def _is_world_setting(key: str) -> bool:
    return "." in key and not key.startswith(f"{_EXPRESSIONS}.")


def _target(data: FactorioMapExchangeData, key: str) -> tuple[_Object, str, str]:
    section, _, field = key.rpartition(".")
    return (data.map_settings if _is_world_setting(key) else data.map_gen_settings), section, field


def _get(data: FactorioMapExchangeData, key: str) -> JsonValue:
    parent, section, field = _target(data, key)
    return (_section(parent, section) if section else parent).get(field)


def _example_value(example: _Object, key: str) -> JsonValue:
    section, _, field = key.partition(".")
    return _section(example, section).get(field)


def _world_default(example: _Object, key: str) -> int | float | None:
    value = _example_value(example, key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Expected a numeric default in map-settings.example.json.")
    return value


def _missing_settings(world: _Object, example: _Object, *, repair: bool = False, prefix: str = "") -> list[str]:
    """Factorio requires complete map-settings sections, even ones the form does not edit."""
    missing: list[str] = []
    for key, default in example.items():
        if key.startswith("_"):
            continue
        path = prefix + key
        if isinstance(default, dict):
            section = _section(world, key)
            missing.extend(_missing_settings(section, default, repair=repair, prefix=path + "."))
            if repair and section:
                world[key] = section
        elif key not in world:
            if repair:
                world[key] = default
            missing.append(path)
    return missing


def _put(parent: _Object, key: str, value: JsonValue) -> bool:
    """Report real changes so submitting the current value preserves file text and revision."""
    if value is None or (isinstance(value, dict) and not value):
        if key not in parent:
            return False
        del parent[key]
    else:
        current = parent.get(key)
        if type(current) is type(value) and current == value:
            return False
        parent[key] = value
    return True


def _set(data: FactorioMapExchangeData, key: str, value: JsonValue) -> bool:
    parent, section, field = _target(data, key)
    if not section:
        return _put(parent, field, value)
    nested = _section(parent, section)
    if not _put(nested, field, value):
        return False
    _put(parent, section, nested)
    return True


def _size(value: JsonValue) -> float | None:
    if value is None:
        return None
    if isinstance(value, str) and (named := _SIZE_NAMES.get(value.strip().casefold())) is not None:
        return named
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("Expected a numeric map size.")
    try:
        number = float(value)
    except (OverflowError, ValueError):
        raise ValueError("Unknown map size.") from None
    if not math.isfinite(number) or number < 0:
        raise ValueError("Expected a non-negative map size.")
    return number


def _world_number(spec: GenerationNumber, value: JsonValue) -> int | float | None:
    if value is None:
        return None
    if spec.kind in ("integer", "minutes"):
        if type(value) is not int or not 0 <= value <= _UINT32_MAX:
            raise ValueError(f"{spec.label} requires a whole number between 0 and {_UINT32_MAX:,}.")
        return value / _TICKS_PER_MINUTE if spec.kind == "minutes" else value
    if isinstance(value, str):
        raise ValueError(f"{spec.label} requires a number.")
    return _size(value)


def _display_number(key: str, spec: GenerationNumber, value: JsonValue, example: _Object) -> GenerationNumber:
    if _is_world_setting(key):
        return spec.model_copy(update={
            "reset": "installed",
            "default": _world_number(spec, _world_default(example, key)), "value": _world_number(spec, value),
        })
    if value is None:
        return spec
    if spec.kind == "integer":
        if type(value) is not int or not spec.minimum <= value <= spec.maximum:
            raise ValueError(f"{spec.label} requires a whole number between 0 and {int(spec.maximum):,}.")
        display = value
    elif spec.kind in ("scale", "bias"):
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise ValueError("Expected a terrain expression.")
        try:
            parsed = float(value)
        except ValueError:
            # Mods may supply named noise expressions in place of a numeric frequency or bias.
            return spec.model_copy(update={"expression": value})
        except OverflowError:
            raise ValueError("Invalid terrain expression.") from None
        if not math.isfinite(parsed) or (spec.kind == "scale" and parsed <= 0):
            raise ValueError("Invalid terrain expression.")
        display = 1 / parsed if spec.kind == "scale" else parsed
        if not math.isfinite(display):
            raise ValueError("Terrain scale is too large.")
    else:
        display = _size(value)
    return spec.model_copy(update={"value": display})


def _native_number(key: str, value: GenerationValue | None, example: _Object) -> JsonValue:
    spec = _NUMBERS[key]
    if value is None:
        if not _is_world_setting(key):
            return None
        default = _world_default(example, key)
        if default is None:
            raise ValueError(f"No installed default for {spec.label}. Enter a value instead.")
        return default
    if not spec.minimum <= value <= spec.maximum:
        raise ValueError(f"{spec.label} must be between {spec.minimum:g} and {spec.maximum:g}.")
    match spec.kind:
        case "minutes":
            ticks = value * _TICKS_PER_MINUTE
            rounded = round(ticks)
            if not math.isclose(ticks, rounded, rel_tol=0, abs_tol=1e-6):
                raise ValueError(f"{spec.label} must resolve to a whole number of Factorio ticks.")
            return rounded
        case "integer":
            if not isinstance(value, int):
                raise ValueError(f"{spec.label} must be a whole number.")
            return value
        case "scale" | "bias":
            return str(1 / value if spec.kind == "scale" else value)
        case "number":
            return value


def _control_details(key: str, configured: _Object, space_age: bool) -> _ControlDetails | None:
    if details := _CONTROL_CATALOGUE.get(key):
        return details if details.planet == "Nauvis" or space_age or key in configured else None
    if key in configured:
        return _ControlDetails(None, "resources", key.replace("_", " ").replace("-", " ").title())
    return None


def _control_values(raw: _Object, category: ControlCategory) -> dict[ControlField, float | None]:
    return {field: _size(raw.get(field)) for field in _COLUMNS[category]}


def _enabled(values: dict[ControlField, float | None]) -> bool:
    return values["size"] != 0 and values["frequency"] != 0


def _form(data: FactorioMapExchangeData, space_age: bool, example: _Object) -> GenerationForm:
    missing = tuple(_missing_settings(data.map_settings, example))
    numbers = {key: _display_number(key, spec, _get(data, key), example) for key, spec in _NUMBERS.items()}
    toggles: dict[str, GenerationToggle] = {}
    for key, toggle in _TOGGLES.items():
        # A checkbox has no empty state. Show what a repair would install for a missing key.
        value = _example_value(example, key) if _is_world_setting(key) and key in missing else _get(data, key)
        if value is not None and not isinstance(value, bool):
            raise ValueError(f"{toggle.label} requires a boolean.")
        toggles[key] = toggle if value is None else toggle.model_copy(update={"value": value})
    elevation = _section(data.map_gen_settings, _EXPRESSIONS).get("elevation", "")
    if not isinstance(elevation, str):
        raise ValueError("Expected an elevation expression.")
    choices = _ELEVATIONS if elevation in _ELEVATIONS else {**_ELEVATIONS, elevation: f"Custom expression: {elevation}"}
    configured = _section(data.map_gen_settings, _CONTROLS)
    controls: dict[str, GenerationControl] = {}
    for key in chain(_CONTROL_CATALOGUE, sorted(configured.keys() - _CONTROL_CATALOGUE.keys())):
        details = _control_details(key, configured, space_age)
        if details is None:
            continue
        planet, category, label = details
        raw = _section(configured, key)
        values = _control_values(raw, category)
        controls[key] = GenerationControl(
            planet=planet, category=category, label=label, configured=key in configured, enabled=_enabled(values), values=values,
        )
    return GenerationForm(
        missing_world_settings=missing,
        numbers=numbers, toggles=toggles, controls=controls, control_ranges=_CONTROL_RANGES,
        elevation=elevation, elevation_choices=choices, control_labels=_COLUMNS,
    )


def _edit_control(raw: _Object, category: ControlCategory, change: GenerationControlEdit) -> None:
    columns = _COLUMNS[category]
    # Zero frequency can divide by zero in Factorio's noise expressions. Old editors zeroed every field.
    if _size(raw.get("frequency")) == 0:
        raw.pop("frequency")
        if change.enabled is None and "frequency" not in change.values:
            raw["size"] = 0
    if change.enabled is False:
        raw["size"] = 0
        return
    if change.enabled:
        for field in columns:
            if _size(raw.get(field)) == 0:
                raw.pop(field)
    for field, value in change.values.items():
        if field not in columns:
            raise ValueError("This control does not support the selected field.")
        _put(raw, field, value)


def _edit(
    original: _Snapshot, data: FactorioMapExchangeData, update: GenerationUpdate, space_age: bool,
) -> GenerationFiles:
    """Patch a private parse of the reviewed pair and keep untouched files byte-for-byte."""
    changed: set[str] = set()
    for key, value in update.numbers.items():
        if key not in _NUMBERS:
            raise ValueError("Unknown numeric generation setting.")
        if _set(data, key, _native_number(key, value, original.example)):
            changed.add(key)
    for key, enabled in update.toggles.items():
        if key not in _TOGGLES:
            raise ValueError("Unknown generation toggle.")
        if _set(data, key, enabled):
            changed.add(key)
    if update.elevation is not None:
        expressions = _section(data.map_gen_settings, _EXPRESSIONS)
        if update.elevation not in _ELEVATIONS and update.elevation != expressions.get("elevation"):
            raise ValueError("Unknown elevation profile.")
        if _set(data, f"{_EXPRESSIONS}.elevation", update.elevation or None):
            changed.add(_EXPRESSIONS)
    if update.controls:
        configured = _section(data.map_gen_settings, _CONTROLS)
        for key, change in update.controls.items():
            details = _control_details(key, configured, space_age)
            if details is None:
                raise ValueError("Unknown or unavailable autoplace control.")
            raw = _section(configured, key).copy()
            _edit_control(raw, details.category, change)
            if _put(configured, key, raw):
                changed.add(_CONTROLS)
        if _CONTROLS in changed:
            _put(data.map_gen_settings, _CONTROLS, configured)

    generation_changed = any(not _is_world_setting(key) for key in changed)
    return GenerationFiles(
        map_gen_settings=_encode(data.map_gen_settings) if generation_changed else original.files.map_gen_settings,
        map_settings=_encode(data.map_settings) if any(map(_is_world_setting, changed)) else original.files.map_settings,
    )


def _example(files: ConfigFiles) -> tuple[bytes, str | None]:
    path = factorio_example_config_path(files.root("map-settings").path)
    try:
        raw = read_config_bytes(path)
    except FileNotFoundError:
        return b"", None
    return raw, config_revision(path, raw)


def _read(files: ConfigFiles, expected: FactorioGenerationRevision | None = None) -> _Snapshot:
    try:
        generation = files.read(_MAP_GEN_SETTINGS_ID)
        world = files.read(_MAP_SETTINGS_ID)
        raw, example_revision = _example(files)
    except (FileNotFoundError, ValueError):
        if expected is None:
            raise
        raise ConfigChangedError("Map files are no longer available. Reload Generation.") from None
    revision = FactorioGenerationRevision(
        map_gen_settings=generation.revision, map_settings=world.revision, map_settings_example=example_revision,
    )
    if expected is not None and revision != expected:
        raise ConfigChangedError("Map files or installed defaults changed. Reload Generation.")
    return _Snapshot(
        GenerationFiles(map_gen_settings=generation.content, map_settings=world.content),
        revision, settings_json_object(raw.decode("utf-8")) if example_revision is not None else {},
    )


def _parse(pair: GenerationFiles) -> FactorioMapExchangeData:
    return FactorioMapExchangeData(settings_json_object(pair.map_gen_settings), settings_json_object(pair.map_settings))


def _encode(settings: _Object) -> str:
    # Stop indentation from expanding a compact, deeply nested mod document without bound.
    pretty = StringIO()
    for token in _PRETTY_JSON.iterencode(settings):
        if pretty.tell() + len(token) >= MAX_CONFIG_FILE_BYTES:
            break
        pretty.write(token)
    else:
        text = pretty.getvalue() + "\n"
        if len(text.encode("utf-8")) <= MAX_CONFIG_FILE_BYTES:
            return text
    compact = json.dumps(settings, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    if len(compact.encode("utf-8")) <= MAX_CONFIG_FILE_BYTES:
        return compact
    raise ValueError("The generated file exceeds the Configs size limit.")


def _state(
    app: Factorio, space_age: bool, *, revision: FactorioGenerationRevision | None = None,
    form: GenerationForm | None = None, error: str | None = None,
) -> GenerationState:
    running = app.check_running()
    return GenerationState(
        app_name=app.name, revision=revision, form=form, load_error=error, space_age_enabled=space_age,
        offline_parser_available=offline_parser_available(app.directory),
        map_exchange_available=running, running_world_mapgen_available=running and app.running_map_exchange_available,
    )


def generation_state(app: Factorio) -> GenerationState:
    try:
        space_age = app.space_age_enabled
    except (OSError, ValueError, RecursionError):
        return _state(app, False, error="Cannot determine Space Age status. Check mods/mod-list.json.")
    try:
        with app.reserve_config_files(FACTORIO_GENERATION_ACCESS_LEVEL) as files:
            snapshot = _read(files)
        form = _form(_parse(snapshot.files), space_age, snapshot.example)
    except (OSError, ValueError, RuntimeError) as exc:
        log.warning("Factorio generation unavailable: app=%s error=%s", app.name, type(exc).__name__)
        message = (
            str(exc) if isinstance(exc, (SettingsConflictError, RuntimeError)) and not isinstance(exc, RecursionError)
            else "Check both map settings files in Configs."
        )
        return _state(app, space_age, error=message)
    return _state(app, space_age, revision=snapshot.revision, form=form)


def check_generation_revision(app: Factorio, revision: FactorioGenerationRevision) -> None:
    with app.reserve_config_files(FACTORIO_GENERATION_ACCESS_LEVEL) as files:
        _read(files, revision)


def preview_files(
    app: Factorio, revision: FactorioGenerationRevision, exchange: FactorioMapExchangeData | None,
) -> tuple[GenerationFiles, GenerationFiles]:
    """Review a game export or fill only missing world settings from this installation."""
    with app.reserve_config_files(FACTORIO_GENERATION_ACCESS_LEVEL) as files:
        snapshot = _read(files, revision)
    before = snapshot.files
    if exchange is None:
        data = _parse(before)
        if not _missing_settings(data.map_settings, snapshot.example, repair=True):
            raise ValueError("No missing settings with installed defaults to restore.")
        generation = before.map_gen_settings
    else:
        data = exchange
        generation = _encode(data.map_gen_settings)
    _form(data, app.space_age_enabled, snapshot.example)
    return before, GenerationFiles(map_gen_settings=generation, map_settings=_encode(data.map_settings))


def _selection(file_id: str, revision: str, original: str, updated: str) -> ConfigSelection:
    if original == updated:
        return ConfigSelection(id=file_id, revision=revision)
    return ConfigWrite(id=file_id, revision=revision, content=updated)


def save_generation(app: Factorio, change: GenerationUpdate | GenerationReplacement) -> GenerationState:
    """Keep both checks in the commit even if the patch affects only one file."""
    revision = change.revision
    with app.reserve_config_files(FACTORIO_GENERATION_ACCESS_LEVEL) as files:
        snapshot = _read(files, revision)
        space_age = app.space_age_enabled
        if isinstance(change, GenerationUpdate):
            data = _parse(snapshot.files)
            updated = _edit(snapshot, data, change, space_age)
        else:
            updated = change.files
            data = _parse(updated)
        form = _form(data, space_age, snapshot.example)
        state = _state(app, space_age, revision=revision, form=form)

        def check_example() -> None:
            if _example(files)[1] != revision.map_settings_example:
                raise ConfigChangedError("Installed defaults changed. Reload Generation.")

        original = snapshot.files
        saved = files.write_batch((
            _selection(_MAP_SETTINGS_ID, revision.map_settings, original.map_settings, updated.map_settings),
            _selection(_MAP_GEN_SETTINGS_ID, revision.map_gen_settings, original.map_gen_settings, updated.map_gen_settings),
        ), before_replace=check_example)
    current = revision.model_copy(update={
        "map_gen_settings": saved[_MAP_GEN_SETTINGS_ID], "map_settings": saved[_MAP_SETTINGS_ID],
    })
    return state.model_copy(update={"revision": current})
