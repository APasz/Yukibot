# Yukibot Bag Timers runtime

`Yukibot.BagTimers.dll` is the bundled AnyCPU .NET Framework 4.8 runtime for **Item Drop Timer**. Normal Yukibot installations need no compiler. No game assemblies are redistributed.

The DLL implements `IModApi`, reads the installation's `.yukibot/bag-timers.json` once, and installs one late Harmony prefix on the eight-argument `GameManager.ItemDropServer` overload. The shorter overload and network item drops forward to this method in 1.4, 2.6, and 3.5. The prefix changes only the incoming lifetime. It never touches saved entities, the native countdown, or per-chunk cleanup. Yukibot rejects active overrides before save or launch when the stock TFP Harmony mod is missing, disabled, or has invalid metadata. An absent Item Drop Timer override installs no patch and does not load Harmony, so returning to default remains possible with Harmony removed. Dedicated servers load code mods with EAC enabled; the runtime stays inactive on clients.

Rebuild with a .NET SDK (8+), using an absolute path to the **1.4 dedicated server** as the oldest supported API reference:

```sh
dotnet build apps/sevendays/bag_timer_mod/Yukibot.BagTimers.csproj -c Release -p:GameDirectory=/absolute/path/to/server
cp apps/sevendays/bag_timer_mod/bin/Release/net48/Yukibot.BagTimers.dll apps/sevendays/bag_timer_mod/Yukibot.BagTimers.dll
```

The project references the server's own framework, Unity, Newtonsoft.Json, game API, logging, and `Mods/0_TFP_Harmony/0Harmony.dll`; these references are never copied into the mod. Keep the bundled DLL in sync with its source. Building against newer server installations is also useful for checking API compatibility, but publish the binary built against 1.4.

The standalone runtime checks require a .NET SDK (8+) and an installed Linux x86_64 server. The launcher uses the server's bundled Unity Mono and real Harmony with a simulated game creation boundary, without starting a server. Checks cover defaults, validation, caching/restart, both drop entry points, unchanged existing drops, client inactivity, and native countdown boundaries:

```sh
dotnet build checks/sevendays_bag_timer_runtime/RuntimeChecks.csproj -c Release -p:GameDirectory=/absolute/path/to/server
python3 checks/sevendays_bag_timer_runtime/run.py /absolute/path/to/server
python3 checks/sevendays_bag_timer_runtime/run.py /absolute/path/to/server --without-harmony
```

Python integration checks cover dashboard settings, atomic deployment/rollback, regeneration, ownership, and XML scope:

```sh
BOT_PROFILE=yuki .venv/bin/pytest checks/sevendays_bag_timers_check.py -q
```

Future game releases still require compatibility checks; 4.0 is not yet verified.
