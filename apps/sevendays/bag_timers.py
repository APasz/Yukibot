"""Dashboard-controlled bag durations and their managed server-only mod."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import Annotated
import xml.etree.ElementTree as ET

from pydantic import AfterValidator, Field, TypeAdapter

from _file import atomic_write_files
from apps._config import AppVersion
from apps._settings import ChoiceOption, ChoiceSpec, IntSettingSpec, Setting
from apps.sevendays.installation import _managed_path
from apps.sevendays.overhaul_settings import SevenDaysSettingGroup


USE_GAME_DEFAULT = -1
SECONDS_PER_MINUTE = 60
MINUTES_PER_HOUR = 60
# The game converts XML seconds to a signed 32-bit count of 20 Hz ticks.
# Leave a whole minute below the limit to allow for its float conversion.
MAX_TIMER_MINUTES = (2**31 - 1) // (20 * SECONDS_PER_MINUTE) - 1
# Above 2**20 seconds, subtracting the native 0.05f tick stops changing the float.
MAX_ITEM_DROP_TIMER_MINUTES = (2**20 - 1) // SECONDS_PER_MINUTE
BAG_TIMER_MOD_NAME = "zzzz_Yukibot_BagTimers"
BAG_TIMER_CONFIG_PATH = Path(".yukibot/bag-timers.json")
_MOD_INFO_PATH = Path("Mods") / BAG_TIMER_MOD_NAME / "ModInfo.xml"
_MOD_PATCH_PATH = _MOD_INFO_PATH.parent / "Config/entityclasses.xml"
_RUNTIME_NAME = "Yukibot.BagTimers.dll"
_MOD_RUNTIME_PATH = _MOD_INFO_PATH.parent / _RUNTIME_NAME
_RUNTIME_SOURCE = Path(__file__).with_name("bag_timer_mod") / _RUNTIME_NAME
_MOD_ID = "Yukibot_BagTimers"
_COMMON_TIMER_STOPS = (10, 20, 30, 45, 60, 120, 240)
_BAG_TIMER_STOPS = (*_COMMON_TIMER_STOPS, 360, 720, 1440)
_ITEM_DROP_TIMER_STOPS = (1, 2, 5, *_COMMON_TIMER_STOPS)


def _timer_choices(minutes: tuple[int, ...]) -> ChoiceSpec:
    return ChoiceSpec(
        ChoiceOption(str(USE_GAME_DEFAULT), "Use game/mod default"),
        *(ChoiceOption(
            str(value), f"{value // MINUTES_PER_HOUR}h" if value % MINUTES_PER_HOUR == 0 else f"{value}m",
        ) for value in minutes),
        strict=False,
    )


_BAG_TIMER_CHOICES = _timer_choices(_BAG_TIMER_STOPS)
_ITEM_DROP_TIMER_CHOICES = _timer_choices(_ITEM_DROP_TIMER_STOPS)


class BagTimerKey(StrEnum):
    ZOMBIE_LOOT = "ZombieLootbagTimer"
    DROPPED_LOOT = "DroppedLootTimer"
    PLAYER_BAG = "PlayerBagTimer"
    ITEM_DROP = "ItemDropTimer"


TimerMinutes = Annotated[int, Field(strict=True, ge=1, le=MAX_TIMER_MINUTES)]


@dataclass(frozen=True, slots=True)
class BagTimerDefinition:
    key: BagTimerKey
    label: str
    entity_names: tuple[str, ...]
    description: str
    max_minutes: int = MAX_TIMER_MINUTES
    choices: ChoiceSpec = _BAG_TIMER_CHOICES

    @property
    def xpath(self) -> str:
        if not self.entity_names:
            raise ValueError(f"{self.label} has no XML timer targets.")
        names = " or ".join(f"@name='{name}'" for name in self.entity_names)
        return f"/entity_classes/entity_class[{names}]/property[@name='TimeStayAfterDeath']/@value"


BAG_TIMER_DEFINITIONS = (
    BagTimerDefinition(
        BagTimerKey.ZOMBIE_LOOT,
        "Zombie Lootbag Timer",
        (
            "EntityLootContainerRegular", "EntityLootContainerNurse", "EntityLootContainerLab",
            "EntityLootContainerUtility", "EntityLootContainerSoldier", "EntityLootContainerThug",
            "EntityLootContainerStrong", "EntityLootContainerBoss", "EntityLootContainerPlague",
        ),
        "Zombie loot bags, including special and plague bags.",
    ),
    BagTimerDefinition(
        BagTimerKey.DROPPED_LOOT,
        "Dropped Loot Timer",
        ("DroppedLootContainer", "DroppedVehicleContainer", "DroppedLootContainerTwitch", "twitch_crate_template"),
        "Spilled container/vehicle storage and Twitch loot crates. Brown inventory-drop sacks use a separate timer.",
    ),
    BagTimerDefinition(
        BagTimerKey.PLAYER_BAG,
        "Player Bag Timer",
        ("Backpack",),
        "The backpack left behind when a player dies.",
    ),
    BagTimerDefinition(
        BagTimerKey.ITEM_DROP,
        "Item Drop Timer",
        (),
        "New brown inventory-drop sacks and other items using the shared item-drop timer. "
        "Existing saved drops keep their remaining time. Per-chunk drop limits still apply.",
        max_minutes=MAX_ITEM_DROP_TIMER_MINUTES,
        choices=_ITEM_DROP_TIMER_CHOICES,
    ),
)
BAG_TIMER_KEYS = frozenset(definition.key for definition in BAG_TIMER_DEFINITIONS)
_DEFINITIONS_BY_KEY = {definition.key: definition for definition in BAG_TIMER_DEFINITIONS}


def _validate_timers(timers: dict[BagTimerKey, int]) -> dict[BagTimerKey, int]:
    for key, minutes in timers.items():
        definition = _DEFINITIONS_BY_KEY[key]
        if minutes > definition.max_minutes:
            raise ValueError(f"{definition.label} cannot exceed {definition.max_minutes:,} minutes.")
    return timers


_TIMERS = TypeAdapter(Annotated[dict[BagTimerKey, TimerMinutes], AfterValidator(_validate_timers)])


def _valid_timer_input(raw: str, *, max_minutes: int) -> bool:
    value = int(raw)
    if value == USE_GAME_DEFAULT:
        return True
    return 1 <= value <= max_minutes


def bag_timer_settings() -> tuple[Setting[int], ...]:
    return tuple(
        Setting[int](
            IntSettingSpec(
                definition.choices, allow_negative=True,
                raw_validator=partial(_valid_timer_input, max_minutes=definition.max_minutes),
                slider=True, input_unit="minutes",
            ),
            definition.label,
            definition.key,
            [],
            default=USE_GAME_DEFAULT,
            group=SevenDaysSettingGroup.BAG_TIMERS,
            min_app_version=AppVersion(main="1.4"),
            desc=(
                f"{definition.description} Duration in real-time minutes while the area is loaded. "
                "Use game/mod default preserves each bag's own duration. Requires a server restart. "
                f"Maximum {definition.max_minutes:,} minutes."
            ),
        )
        for definition in BAG_TIMER_DEFINITIONS
    )


def _path(directory: Path, relative: Path) -> Path:
    root = directory.resolve()
    pointer = _managed_path(root, relative, allow_symlink=False)
    if any((root / parent).is_symlink() for parent in relative.parents if parent != Path(".")):
        raise ValueError(f"Bag timer paths must not contain symbolic links: {relative}")
    return pointer


def load_bag_timers(directory: Path) -> dict[BagTimerKey, int]:
    pointer = _path(directory, BAG_TIMER_CONFIG_PATH)
    if not pointer.exists():
        return {}
    if not pointer.is_file():
        raise ValueError("Bag timer configuration must be a regular file.")
    if pointer.stat().st_size > 4096:
        raise ValueError("Bag timer configuration exceeds the 4 KiB size limit.")
    return _TIMERS.validate_json(pointer.read_bytes())


def _has_mod_identity(pointer: Path, name: str) -> bool:
    metadata = ET.parse(pointer).getroot()
    names = metadata.findall("Name")
    return metadata.tag == "xml" and len(names) == 1 and names[0].get("value") == name


def _require_item_drop_dependencies(directory: Path) -> None:
    harmony = directory / "Mods/0_TFP_Harmony"
    message = "Item Drop Timer requires the game's enabled 0_TFP_Harmony mod. Restore it or choose Use game/mod default."
    if not all((harmony / name).is_file() for name in ("ModInfo.xml", "0Harmony.dll", "TfpHarmony.dll")):
        raise ValueError(message)
    if any((harmony / name).exists() for name in ("ModInfo.xml.disabled", "ModInfo.xml.client")):
        raise ValueError(message)
    try:
        valid_identity = _has_mod_identity(harmony / "ModInfo.xml", "TFP_Harmony")
    except ET.ParseError as error:
        raise ValueError(message) from error
    if not valid_identity:
        raise ValueError(message)


def bag_timer_files(directory: Path, timers: Mapping[BagTimerKey, int]) -> dict[Path, bytes]:
    """Validate and return changed files for the settings save transaction."""
    validated = _TIMERS.validate_python(dict(timers))
    if BagTimerKey.ITEM_DROP in validated:
        _require_item_drop_dependencies(directory)
    configuration = _path(directory, BAG_TIMER_CONFIG_PATH)
    mod_directory = directory / _MOD_INFO_PATH.parent
    if not validated and not configuration.exists() and not mod_directory.exists():
        return {}
    info = _path(directory, _MOD_INFO_PATH)
    patch = _path(directory, _MOD_PATCH_PATH)
    if info.exists():
        if not info.is_file() or info.stat().st_size > 4096:
            raise ValueError(f"Cannot use the bag timer mod folder: {info.parent}")
        if not _has_mod_identity(info, _MOD_ID):
            raise ValueError("The bag timer mod folder belongs to another mod.")
    elif info.parent.exists() and any(path.is_file() or path.is_symlink() for path in info.parent.rglob("*")):
        raise ValueError(f"The bag timer mod folder contains unrecognised files: {info.parent}")
    if any((info.parent / filename).exists() for filename in ("ModInfo.xml.disabled", "ModInfo.xml.client")):
        raise ValueError("The managed bag timer mod must remain server-enabled. Change its timers in Settings.")

    configs = ET.Element("configs")
    xml_timers = {key: minutes for key, minutes in validated.items() if _DEFINITIONS_BY_KEY[key].entity_names}
    if xml_timers:
        entities = ET.parse(directory / "Data/Config/entityclasses.xml").getroot()
        if entities.tag != "entity_classes":
            raise ValueError("Bag timers require an entity_classes root in entityclasses.xml.")
        entity_classes = entities.findall("entity_class")
        for definition in BAG_TIMER_DEFINITIONS:
            minutes = xml_timers.get(definition.key)
            if minutes is None:
                continue
            matches = [entity for entity in entity_classes if entity.get("name") in definition.entity_names]
            properties = [entity.find("property[@name='TimeStayAfterDeath']") for entity in matches]
            if not matches or any(prop is None or "value" not in prop.attrib for prop in properties):
                raise ValueError(f"{definition.label} is unsupported by this installation's entityclasses.xml.")
            ET.SubElement(configs, "set", xpath=definition.xpath).text = str(minutes * SECONDS_PER_MINUTE)

    metadata = ET.Element("xml")
    for name, value in (
        ("Name", _MOD_ID),
        ("DisplayName", "Yukibot Bag Timers"),
        ("Description", "Managed in Yukibot Settings. Server-side bag timers; restart after changes."),
        ("Author", "Yukibot"),
        ("Version", "1.1.0"),
    ):
        ET.SubElement(metadata, name, value=value)
    files = {
        configuration: _TIMERS.dump_json(dict(sorted(validated.items())), indent=2) + b"\n",
        patch: ET.tostring(configs, encoding="utf-8", xml_declaration=True),
        info: ET.tostring(metadata, encoding="utf-8", xml_declaration=True),
    }
    # Keep a previously installed runtime current even after returning to default;
    # it remains inert when ItemDropTimer is absent from the source configuration.
    runtime = _path(directory, _MOD_RUNTIME_PATH)
    if BagTimerKey.ITEM_DROP in validated or runtime.exists():
        files[runtime] = _RUNTIME_SOURCE.read_bytes()
    changed: dict[Path, bytes] = {}
    for pointer, contents in files.items():
        if pointer.exists():
            if not pointer.is_file():
                raise ValueError(f"Bag timer output must be a regular file: {pointer}")
            if pointer.stat().st_size == len(contents) and pointer.read_bytes() == contents:
                continue
        changed[pointer] = contents
    return changed


def sync_bag_timer_mod(directory: Path) -> None:
    """Regenerate saved overrides before launch, including after game updates."""
    files = bag_timer_files(directory, load_bag_timers(directory))
    for path in files:
        path.parent.mkdir(parents=True, exist_ok=True)
    if files:
        atomic_write_files(files)
