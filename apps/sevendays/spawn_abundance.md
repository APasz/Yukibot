# Spawn Abundance

Spawn Abundance adjusts outdoor zombies, hostile animals and wildlife in vanilla 7 Days to Die and managed Undead Legacy. The generator reads the installed definitions, creates dedicated entity groups and redirects only the matching biome spawners. It leaves shared groups, POIs, quests, hordes, population limits and respawn timers alone.

Yukibot reads `.yukibot/spawn-abundance.json` in the instance directory. Saving settings or launching the server regenerates the protected XML modlet in `Mods/zzzz_Yukibot_SpawnAbundance/`. Restart to apply changes to new spawns. No client files or runtime DLL are required.

## Start with one rule

This example doubles the weight of bears in every outdoor pool where they already appear.

```json
{
  "version": 2,
  "entities": { "animalBear": 200 }
}
```

A percentage scales the original **weight**. Use whole numbers. Zero suppresses an entity, 100 pins its stock weight, and 200 doubles its weight. The game normalises the pool. Doubling a weight of 1 in a pool with 3 other units changes its share from 25% to 40%. Actual encounters also depend on the game's spawner selection and repeat avoidance.

A reduction sends the unused weight to eligible members of the same pool in their original proportions. Existing `none` weight stays unchanged. Chuck and Rancher default to the standard zombie mix. Increases add weight, so other entities' relative shares can fall even when their weights stay fixed.

## Families and exceptions

The following example works with the installed 2.6 vanilla and Undead Legacy data. It reduces Chuck, keeps Feral Chuck at stock in the snow night group, increases Rancher and cuts two predators' weights in half. The wolf exception only changes how the removed weight is used.

```json
{
  "version": 2,
  "custom_families": {
    "predators": ["animalWolf", "animalBear"]
  },
  "families": {
    "chuck": 10,
    "rancher": 150,
    "predators": 50
  },
  "entities": {
    "animalWolf": { "replacement": "none" }
  },
  "biomes": {
    "snow": {
      "groups": {
        "ZombiesSnowNight": {
          "entities": { "zombieChuckFeral": 100 }
        }
      }
    }
  }
}
```

- Built-in names are `chuck`, `rancher` and `scorpions`. Use only families present in the selected installation. Scorpions use UL's `ulmAnimalScorpion` classes.
- A base class such as `zombieBiker` in `families` or a custom member list includes its existing Feral, Radiated, Infernal and Charged variants. Use `entities` for exact class names.
- Custom families contain class names. Unknown members, name conflicts and overlapping active family rules at the same scope are errors.
- Selectors apply in order from global to biome to group to spawner. Within each scope, an exact entity overrides its family. Each property inherits independently. A narrower percentage replaces the broader percentage without multiplying it.
- Set `replacement` on a scope for its default, or on a family or entity alongside an optional `percent`. An integer is shorthand for a percentage with inherited replacement. Remove the override to resume inheritance.

For a single spawner, use its `id` from the biome's `spawning.xml`. This example changes only one of the pine forest spawners using `ZombiesAll`. Other spawners sharing that group keep their own settings.

```json
{
  "version": 2,
  "biomes": {
    "pine_forest": {
      "spawners": {
        "dz02": {
          "entities": { "zombieMoe": { "percent": 25, "replacement": "redistribute" } }
        }
      }
    }
  }
}
```

## Replacement policies

| Value | Destination of removed weight |
|---|---|
| Omitted or `"inherit"` | Nearest applicable policy, then the entity default |
| `"redistribute"` | Other eligible members of the original pool |
| `"standard"` | `ZombiesNight` for Night spawners, `ZombiesAll` for Day and Any |
| `"none"` | No spawn. This can reduce local population for that cycle |
| `{"group": "ZombiesAll"}` | A specific installed group, independent of time |

The generator excludes `none`, zero weights and every entity with a percentage in the receiving pool, including explicit 100% pins. Named donors incorporate global, biome and matching donor-group percentages once. Spawner-specific exceptions remain local to that spawner. Replacements never chain recursively.

A reduction with no eligible replacements fails validation. Choose another group or explicitly select `"none"` to leave the weight unfilled. This matters for single-species pools and for rules controlling every member of a pool.

## Compatibility and saves

The [generator](../../spawn_abundance/) has no Yukibot imports. Its input catalogue supports vanilla text and compact XML entries, plus the supported UL 2.7.40 patches on 2.6. Other add-ons' edits to shared groups are outside this catalogue. Changed XML formats and missing referenced entities or groups can prevent generation. Keep the first entry even at zero weight because the game uses it to classify the pool.

Open **Settings → Spawning → Spawn Abundance**. Choose **All biomes**, a biome, a group or a spawner. Select **Entities** for one class or **Families** for a set such as Chuck or Rancher. Define custom family members in the JSON file. The editor uses these definitions and keeps them when you save.

In **List**, move a slider or type a whole percentage to override the inherited weight. Type an exact value to exceed 200%. **Override** pins the displayed value, including 100%. **Inherit** clears only the percentage. Select the row name to change the replacement policy. Use **Default replacement** to set the policy for the scope.

In **Rule matrix**, select a spawner. Each column shows the weight at one scope. Select a cell to edit that rule below the matrix. The two views share one draft.

Unversioned Yukibot settings migrate on the next successful save or launch. Old pool rules with an omitted replacement retain their previous no-spawn behaviour as an explicit `"none"`. New v2 rules inherit by default. The managed file limit is 256 KiB. Use `{"version": 2}` to clear overrides. Generated XML is disposable.

## Read-only verification

Run from the repository root. Supply the game directory and a v2 file. Add `--undead-legacy` for UL sources. The commands print to standard output and do not write game files.

```sh
.venv/bin/python -m spawn_abundance --schema
.venv/bin/python -m spawn_abundance /path/to/game settings.json
.venv/bin/python -m spawn_abundance /path/to/game settings.json --undead-legacy --xml entitygroups
.venv/bin/python -m spawn_abundance /path/to/game settings.json --xml spawning
BOT_PROFILE=yuki .venv/bin/pytest checks/spawn_generator_check.py checks/sevendays_spawn_abundance_check.py -q
```
