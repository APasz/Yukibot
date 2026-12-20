# Profile ownership migration

This server-only Harmony mod preserves saved world-object ownership after a
reviewed EOS/Steam player migration in Yukibot Properties. It remaps identities
returned by the game's binary identity and authored-text readers inside stored
tile entities, vehicles, drones, turrets and waypoints. Authentication and general
network identity readers are not patched. Normal game saves persist the converted IDs;
unvisited chunks remain readable through the retained mapping.

`.yukibot-profile-identities.json` in each save is the authoritative identity
history. Yukibot derives the managed mod's `Profiles.xml` and its generated
instance catalog from those histories before launch. Save identifiers use the
world/save names, so restoring a save or changing its storage path does not tie
ownership to a machine-specific directory. Keep the mapping and managed mod
while old world data can still contain the previous identity. Custom mod data
that bypasses the supported game readers may require separate handling.

Migration itself changes ordinary profile files and XML records while stopped.
For Undead Legacy, it also migrates account keys in both `ulmPlayer.dat` and
`ulmPlayer.dat.bak`, preserving skills, journals, read flags and timestamps.
Current and legacy account/character-name keys are supported. Destination UL
records require the same explicit replacement consent as character files;
replacement keeps the source character's progression rather than merging it.
Malformed or unsupported UL data blocks migration before any writes.
The format is verified against the pinned UL 2.7.40 serializer.

Previously migrated characters with retained per-save identity histories also
appear in the dialog when UL still has records for their old account. These
rows are labelled as UL repairs and lock the destination to that history.
Repair leaves character files, maps and XML records intact. Only UL sections
containing the old identity are repaired; current destination sections without
an old source remain intact. Conflicting destination progression still needs
explicit replacement. The same checked backup and recovery transaction applies.

The runtime also patches UL's stored trap/power-trigger readers and its Harmony
replacement for the composite-container reader. UL's `ulmWorld.dat` stores
quest-prefab, block-ticker and plant state without Steam/EOS account keys, so it
does not need account migration.

Ownership mappings refresh when the configured world or save changes. Reads in
unselected saves retain their original identities.

It does not rewrite compressed chunks or require players to reconnect first.
Conflicting admin/ban/whitelist rules must be reconciled explicitly rather than
choosing a permission rule automatically. Backups retain checksummed originals;
a durable pending marker permits recovery if the node process stops mid-commit.

## Build

Build against an installed dedicated server (validated with 1.4, 2.6 and 3.5):

```sh
dotnet build apps/sevendays/profile_mod/Yukibot.Profiles.csproj \
  -p:GameDirectory=/absolute/path/to/server -c Release
cp apps/sevendays/profile_mod/bin/Release/net48/Yukibot.Profiles.dll \
  apps/sevendays/profile_mod/Yukibot.Profiles.dll
```

The DLL is bundled so production nodes do not need a compiler. The game's
enabled `0_TFP_Harmony` mod is required. Startup refuses to launch when it is
missing or when the managed mod has been disabled or replaced by another mod.
Runtime initialization errors are surfaced as failed server readiness.

## Validate

The Python checks cover file transactions, recovery, account matching,
authorisation and maintenance exclusion. The Chromium check exercises review and conflict consent in the Svelte drawer.

```sh
BOT_PROFILE=yuki .venv/bin/pytest checks/sevendays_profiles_check.py \
  checks/sevendays_profile_api_check.py checks/app_properties_ui_check.py -q
pnpm --dir frontend build
BOT_PROFILE=yuki YUKIBOT_BROWSER_CHECKS=1 .venv/bin/pytest checks/workspace_browser_check.py -k profile_migration -q
```

The C# harness uses real Harmony in the supplied game's Unity Mono, with small
game stubs at the ownership-reader boundary. It checks forward/reverse mapping,
unselected saves, save changes, sign/waypoint authorship, unrelated identities,
authentication isolation, clients and invalid configuration without starting a
game server:

```sh
dotnet build checks/sevendays_profile_runtime/RuntimeChecks.csproj \
  -p:GameDirectory=/absolute/path/to/server -c Release
.venv/bin/python checks/sevendays_bag_timer_runtime/run.py /absolute/path/to/server \
  --executable checks/sevendays_profile_runtime/bin/Release/net48/RuntimeChecks.exe \
  --argument steam
```

Repeat with `eos`, `unselected`, `client` and `invalid` arguments. The existing
Mono runner accepts another harness executable to keep runtime setup shared.

Build the separate UL reader fixture and repeat with `ul-steam`, `ul-eos` and
`ul-unselected` to check readers in another assembly, including a real Harmony
prefix that skips the original container reader and an unpatched UL login reader:

```sh
dotnet build checks/sevendays_profile_runtime/ul_fixture/UndeadLegacy.csproj \
  -p:GameDirectory=/absolute/path/to/server -c Release
```
