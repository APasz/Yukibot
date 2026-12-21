# Outdoor enemy abundance

Supported baseline: managed UL 2.7.40 on game 2.6. Both sliders default to 100%. A lower value retains that percentage of the enemy family's original pool share, including its variants in their original proportions. Removed weight goes to the stock `ZombiesAll` or `ZombiesNight` mix. Roughly 8–10% produces GNS-like dilution, depending on the pool.

Settings saves write `.yukibot/spawn-abundance.json` and generate `Mods/zzzz_Yukibot_SpawnAbundance/`. The configuration is the source of truth. Generated XML is refreshed before launch; unchanged files are not rewritten. Saving game settings and both managed mods is atomic. No DLL or additional client installation is required.

Only matching biome spawners are redirected to dedicated groups. Original groups and non-biome spawners remain available to their existing consumers. With no explicit pool rules, returning both sliders to 100% removes the generated redirects after restart. Already spawned entities are unaffected. Zero-weight entries retain the first entity the game uses to classify a pool; its spawn selector skips those entries.

The generated groups use stock game definitions plus UL's own replacements and additions. They do not inherit other add-ons' changes to shared groups. Unsupported UL patch structures, missing sources, invalid weights, foreign managed folders, and unsafe output paths raise errors before deployment.

## Explicit pool rules

In the workspace, expand **Outdoor pools** under **Outdoor Enemy Abundance**. Choose an installed biome and outdoor group. Switching either keeps edits in the previous pool. Admins can edit individual enemies and save every pool together with both family sliders.

**Inherit** follows the family slider or stock value. **0%** suppresses that enemy. **100%** pins its stock share even if its family slider changes later. Percentages apply independently. Returning the last enemy to **Inherit** removes the pool rule.

The first override starts with the family's usual replacement where available. Choose **No spawn** to leave removed weight unfilled. The replacement applies to the entire pool, including inherited reductions. A saved rule for a snow animal looks like this.

```json
{
  "abundance": {
    "ChuckAbundance": 25,
    "RancherAbundance": 10
  },
  "pools": [
    {
      "biome": "snow",
      "group": "EnemyAnimalsSnow",
      "enemies": {
        "ulmAnimalScorpionFrostbite": 50
      }
    }
  ]
}
```

Percentages must be whole numbers from 0 to 100. Omitted sliders mean 100%. Biomes are `pine_forest`, `burnt_forest`, `desert`, `snow`, and `wasteland`. Enemy names must occur in the selected pool. An explicit pool rule takes precedence over a slider for the named enemies; other slider targets remain effective. Settings saves preserve and validate explicit rules, including rules at 100% that reserve an enemy's original share for future slider changes.

Without `replacement_group`, removed weight becomes `none`, preserving other animals' shares. Set `replacement_group` to a stock pool name to redistribute the reduction through its positive entries, excluding `none` and the rule's controlled enemies. This prevents a removed enemy from being reintroduced. Empty replacement mixes are rejected.

The editor flags saved rules that reference missing pools, enemies or replacements. Review them before saving. If the installed catalogue cannot be read, the saved rules remain visible and editing is disabled. Changes to the underlying XML while editing require loading the latest settings.

Run integration checks with:

```sh
BOT_PROFILE=yuki .venv/bin/pytest checks/sevendays_spawn_abundance_check.py checks/sevendays_bag_timers_check.py checks/settings_check.py -q
```
