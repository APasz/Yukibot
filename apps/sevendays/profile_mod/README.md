# Profile ownership migration

This server-only Harmony mod preserves saved world-object ownership after a
reviewed EOS/Steam player migration in Yukibot Properties. It remaps identities
returned by the game's binary identity and authored-text readers inside stored
tile entities, vehicles, drones, turrets and waypoints. Authentication and general network
identity readers are not patched. Normal game saves persist the converted IDs;
unvisited chunks remain readable through the retained mapping.

`.yukibot-profile-identities.json` in each save is the authoritative identity
history. Yukibot derives the managed mod's `Profiles.xml` and its generated
instance catalog from those histories before launch. Save identifiers use the
world/save names, so restoring a save or changing its storage path does not tie
ownership to a machine-specific directory. Keep the mapping and managed mod
while old world data can still contain the previous identity. Custom mod data
that bypasses the supported game readers may require separate handling.

Migration itself changes ordinary profile files and XML records while stopped.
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
authorization, maintenance exclusion and the NiceGUI review flow:

```sh
BOT_PROFILE=yuki .venv/bin/pytest checks/sevendays_profiles_check.py \
  checks/sevendays_profile_api_check.py checks/profile_migration_ui_check.py -q
```

The C# harness uses real Harmony in the supplied game's Unity Mono, with small
game stubs at the ownership-reader boundary. It checks forward/reverse mapping,
unselected saves, sign/waypoint authorship, unrelated identities, authentication isolation, clients and
invalid configuration without starting a game server:

```sh
dotnet build checks/sevendays_profile_runtime/RuntimeChecks.csproj \
  -p:GameDirectory=/absolute/path/to/server -c Release
.venv/bin/python checks/sevendays_bag_timer_runtime/run.py /absolute/path/to/server \
  --executable checks/sevendays_profile_runtime/bin/Release/net48/RuntimeChecks.exe \
  --argument steam
```

Repeat with `eos`, `unselected`, `client` and `invalid` arguments. The existing
Mono runner accepts another harness executable to keep runtime setup shared.
