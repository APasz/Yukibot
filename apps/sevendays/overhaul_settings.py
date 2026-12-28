"""7D2D setting groups and Undead Legacy server preferences."""

from apps._setting_metadata import ZERO_DISABLED, SettingHints
from apps._settings import (
    BoolSettingSpec,
    ChoiceOption,
    ChoiceSpec,
    IntSettingSpec,
    Setting,
    Setting_Group,
)

MIN_WANDERING_HORDE_ENEMIES = 2
MAX_WANDERING_HORDE_ENEMIES = 64
HORDE_TIME_EXTRA = "WanderingHordeRange"
HORDE_ENEMY_EXTRA = "WanderingHordeEnemyRange"
NEGATIVE_ONE_DISABLED = SettingHints(special_values={"-1": "Disabled"})


class SevenDaysSettingGroup(Setting_Group):
    UNDEAD_LEGACY = "Undead Legacy"
    BAG_TIMERS = "Bag Timers"
    SPAWN_ABUNDANCE = "Outdoor Enemy Abundance"


def undead_legacy_settings() -> tuple[Setting[int] | Setting[bool], ...]:
    """Return preferences using the pinned UL release's native defaults."""

    percentage = IntSettingSpec.with_slider(range(0, 101, 5), min_value=0, max_value=100, input_unit="%")
    horde_hours = (1, 2, 3, 4, 5, *range(6, 25, 2))
    max_enemy_range = MAX_WANDERING_HORDE_ENEMIES - MIN_WANDERING_HORDE_ENEMIES
    settings: tuple[Setting[int] | Setting[bool], ...] = (
        Setting[int](
            IntSettingSpec(
                ChoiceSpec(
                    ChoiceOption("0", "All recipes"),
                    ChoiceOption("1", "Unknown recipes at the current workstation"),
                    ChoiceOption("2", "Known recipes at the current workstation"),
                )
            ),
            "Recipe Filter",
            "RecipeFilter",
            [],
            default=0,
            desc="Which recipes players can see.",
        ),
        Setting[int](
            IntSettingSpec.with_slider(
                horde_hours, min_value=1, input_unit="h",
                hints=SettingHints(random_extra_key=HORDE_TIME_EXTRA),
            ),
            "Wandering Horde Frequency",
            "WanderingHordeFrequency",
            [],
            default=16,
            desc="In-game hours between wandering hordes, before random delay and spawn conditions.",
        ),
        Setting[int](
            IntSettingSpec.with_slider((0, *horde_hours, 28, 32, 48), min_value=0, input_unit="h"),
            "Wandering Horde Time Range",
            HORDE_TIME_EXTRA,
            [],
            default=8,
            desc="Additional random in-game hours added to the wandering horde interval.",
        ),
        Setting[int](
            IntSettingSpec.with_slider(
                (MIN_WANDERING_HORDE_ENEMIES, 3, 4, 5, 10, 15, 20, 25, 30),
                hints=SettingHints(random_extra_key=HORDE_ENEMY_EXTRA),
                min_value=MIN_WANDERING_HORDE_ENEMIES,
                max_value=MAX_WANDERING_HORDE_ENEMIES,
            ),
            "Wandering Horde Enemies",
            "WanderingHordeEnemyCount",
            [],
            default=5,
            desc="Base wandering horde size. Base plus random range must not exceed 64 zombies.",
        ),
        Setting[int](
            IntSettingSpec.with_slider(
                (*range(16), *range(20, 51, 5)),
                min_value=0,
                max_value=max_enemy_range,
            ),
            "Wandering Horde Enemy Range",
            HORDE_ENEMY_EXTRA,
            [],
            default=10,
            desc="Additional random zombies. Base plus random range must not exceed 64 zombies.",
        ),
        Setting[int](
            IntSettingSpec(
                ChoiceSpec(
                    ChoiceOption("0", "No stat penalty"),
                    ChoiceOption("1", "Near-death trauma"),
                    ChoiceOption("2", "Trauma and random action-skill loss"),
                    ChoiceOption("3", "Trauma, action-skill loss and partial vitals"),
                )
            ),
            "UL Death Stat Penalty",
            "DeathPenalty2",
            [],
            default=3,
            desc="Undead Legacy's additional death consequences, separate from the base game's Death Penalty.",
        ),
        Setting[int](
            percentage,
            "POI Tier Loot Scaling",
            "POITierLootScale",
            [],
            default=0,
            desc="POI tier influence on loot stage: 0 disables it; 100 uses vanilla scaling.",
        ),
        Setting[bool](
            BoolSettingSpec(),
            "Basic Survival Challenges",
            "BasicSurvivalChallenges",
            [],
            default=True,
            desc="Give new players the tutorial challenges on their first spawn.",
        ),
        Setting[int](
            IntSettingSpec.with_slider(range(4, 13), min_value=0, max_value=23, input_unit="h"),
            "Dawn Hour",
            "DawnTime",
            [],
            default=7,
            desc="In-game hour when daylight begins (0–23).",
        ),
        Setting[int](
            IntSettingSpec.with_slider(range(13, 25), min_value=0, max_value=24, input_unit="h"),
            "Dusk Hour",
            "DuskTime",
            [],
            default=20,
            desc="In-game hour when night begins (0–24); 24 is midnight.",
        ),
        Setting[int](
            percentage,
            "Ambient Light Level",
            "AmbientLightLevel",
            [],
            default=40,
            desc="Undead Legacy ambient light level, as a percentage.",
        ),
        Setting[int](
            IntSettingSpec.with_slider(
                range(0, 101, 10), min_value=-1, allow_negative=True, input_unit="%",
                hints=NEGATIVE_ONE_DISABLED,
            ),
            "Brightness Override",
            "OverrideBrightness",
            [],
            default=-1,
            desc="Server brightness override. -1 leaves the client brightness setting in control.",
        ),
        Setting[int](
            IntSettingSpec.with_slider(range(25, 301, 25), min_value=0, input_unit="%"),
            "Action Skill XP Multiplier",
            "ActionSkillXPMultiplier",
            [],
            default=100,
            desc="Action-skill experience percentage. Independent of the base game's XP Multiplier.",
        ),
        Setting[int](
            IntSettingSpec.with_slider(
                (5, 7, 10, 14, 15, 20, 21, 25, 28, 30, 35, 40, 50, 60, 70, 80, 90, 120, 150, 180, 210, 250, 300, 365),
                min_value=0, hints=ZERO_DISABLED, input_unit="days",
            ),
            "Trader Mission Cooldown",
            "TraderMissionCooldown",
            [],
            default=30,
            desc="In-game days before a completed mission's POI can be offered again by traders.",
        ),
        Setting[int](
            IntSettingSpec.with_slider(range(5, 101, 5), min_value=0, max_value=100, input_unit="%", hints=ZERO_DISABLED),
            "Zombie Rage Chance",
            "AIZombieRageChance",
            [],
            default=25,
            desc="Chance for zombie rage, as a percentage.",
        ),
        Setting[bool](
            BoolSettingSpec(),
            "Heat Map Screamers",
            "AIHeatMapScoutsEnabled",
            [],
            default=True,
            desc="Allow heat map buildup to spawn screamer scouts.",
        ),
        Setting[int](
            IntSettingSpec(
                ChoiceSpec(
                    ChoiceOption("0", "Disabled"),
                    ChoiceOption("1", "Blood moons only"),
                    ChoiceOption("2", "Any time"),
                )
            ),
            "Zombie Digging",
            "AIZombieDiggingEnabled",
            [],
            default=2,
            desc="When zombies can dig through terrain.",
        ),
        Setting[int](
            IntSettingSpec.with_slider(range(10, 101, 10), min_value=0, input_unit="%", hints=ZERO_DISABLED),
            "Zombie Group Damage Boost",
            "AIGroupDamageBoost",
            [],
            default=20,
            desc="Additional group damage boost, as a percentage.",
        ),
    )
    for setting in settings:
        setting.group = SevenDaysSettingGroup.UNDEAD_LEGACY
        setting.source_label = SevenDaysSettingGroup.UNDEAD_LEGACY.value
    return settings
