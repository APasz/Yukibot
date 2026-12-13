"""Dashboard-controlled bag durations and their managed server-only mod."""

import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import Annotated

from pydantic import AfterValidator, Field, TypeAdapter

from apps._config import AppVersion
from apps._settings import ChoiceOption, ChoiceSpec, IntSettingSpec, Setting
from apps.sevendays.managed_mods import ManagedModDefinition, has_mod_identity, write_managed_mod_files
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
_RUNTIME_NAME = "Yukibot.BagTimers.dll"
_RUNTIME_SOURCE = Path(__file__).with_name("bag_timer_mod") / _RUNTIME_NAME
BAG_TIMER_MOD = ManagedModDefinition(
    BAG_TIMER_MOD_NAME, "Yukibot_BagTimers", "Bag Timers", "1.1.0", BAG_TIMER_CONFIG_PATH,
    "Managed in Yukibot Settings. Server-side bag timers; restart after changes.",
)
_MOD_RUNTIME_PATH = BAG_TIMER_MOD.relative_directory / _RUNTIME_NAME
_COMMON_TIMER_STOPS = (10, 20, 30, 45, 60, 120, 240)
_BAG_TIMER_STOPS = (*_COMMON_TIMER_STOPS, 360, 720, 1440)
_ITEM_DROP_TIMER_STOPS = (1, 2, 5, *_COMMON_TIMER_STOPS)


def _timer_choices(minutes: tuple[int, ...]) -> ChoiceSpec:
    return ChoiceSpec(
        ChoiceOption(str(USE_GAME_DEFAULT), "Use default"),
        *(
            ChoiceOption(
                str(value),
                f"{value // MINUTES_PER_HOUR}h" if value % MINUTES_PER_HOUR == 0 else f"{value}m",
            )
            for value in minutes
        ),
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
            "EntityLootContainerRegular",
            "EntityLootContainerNurse",
            "EntityLootContainerLab",
            "EntityLootContainerUtility",
            "EntityLootContainerSoldier",
            "EntityLootContainerThug",
            "EntityLootContainerStrong",
            "EntityLootContainerBoss",
            "EntityLootContainerPlague",
        ),
        "Zombie loot bags, including special and plague bags.",
    ),
    BagTimerDefinition(
        BagTimerKey.DROPPED_LOOT,
        "Dropped Loot Timer",
        ("DroppedLootContainer", "DroppedVehicleContainer", "DroppedLootContainerTwitch", "twitch_crate_template"),
        "Spilled container/vehicle storage and Twitch loot crates.",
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
        "Inventory-drop sacks and other items using the shared item-drop timer.",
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
                definition.choices,
                allow_negative=True,
                raw_validator=partial(_valid_timer_input, max_minutes=definition.max_minutes),
                slider=True,
                input_unit="minutes",
            ),
            definition.label,
            definition.key,
            [],
            default=USE_GAME_DEFAULT,
            group=SevenDaysSettingGroup.BAG_TIMERS,
            min_app_version=AppVersion(main="1.4"),
            desc=(
                f"{definition.description} Duration in real-time minutes while the area is loaded. "
                f"Maximum {definition.max_minutes:,} minutes."
            ),
        )
        for definition in BAG_TIMER_DEFINITIONS
    )


def load_bag_timers(directory: Path) -> dict[BagTimerKey, int]:
    contents = BAG_TIMER_MOD.read_configuration(directory)
    return {} if contents is None else _TIMERS.validate_json(contents)


def _require_item_drop_dependencies(directory: Path) -> None:
    harmony = directory / "Mods/0_TFP_Harmony"
    message = "Item Drop Timer requires the game's enabled 0_TFP_Harmony mod. Restore it or choose Use default."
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


def bag_timer_files(directory: Path, timers: Mapping[BagTimerKey, int]) -> dict[Path, bytes]:
    """Validate and return changed files for the settings save transaction."""
    validated = _TIMERS.validate_python(dict(timers))
    if BagTimerKey.ITEM_DROP in validated:
        _require_item_drop_dependencies(directory)
    if not validated and not BAG_TIMER_MOD.has_files(directory):
        return {}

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

    # Retain the runtime after returning to default; it stays inactive without an override.
    runtime = BAG_TIMER_MOD.path(directory, _MOD_RUNTIME_PATH)
    extra_files = {_RUNTIME_NAME: _RUNTIME_SOURCE.read_bytes()} if (
        BagTimerKey.ITEM_DROP in validated or runtime.exists()
    ) else {}
    return BAG_TIMER_MOD.files(
        directory,
        configuration=_TIMERS.dump_json(dict(sorted(validated.items())), indent=2) + b"\n",
        patches={"entityclasses.xml": configs},
        extra_files=extra_files,
    )


def sync_bag_timer_mod(directory: Path) -> None:
    """Regenerate saved overrides before launch, including after game updates."""
    write_managed_mod_files(bag_timer_files(directory, load_bag_timers(directory)))
