# App shell design notes

## Current behaviour

[Workspace](src/Workspace.svelte) loads as a standalone page in the shared Svelte shell. The [Portal routes](../web_api/workspace_routes.py) redirect legacy app addresses to the node-scoped URL and preserve the query string. The workspace loads the app’s settings and capabilities once per connection. Runtime changes, node availability and authorised active operations arrive over a shared event stream. The Portal rechecks the session and access level before sending updates.

Choose **App header** under **Settings → Appearance**. The preference applies to the whole account and does not require permission to edit an instance.

| Mode           | At the top         | While scrolling                                                                                    |
| -------------- | ------------------ | -------------------------------------------------------------------------------------------------- |
| Auto (default) | Library            | Collapses smoothly into the pinned compact header. Reduced motion switches directly between sizes. |
| Library        | Full illustration  | The banner scrolls away. Tabs stay pinned.                                                         |
| Compact        | Short illustration | Identity, live activity and tabs stay pinned.                                                      |

All modes scroll the information strip and controls away. Auto crops a fixed-height banner so scrolling cannot change the height of the document. The icon follows the installation profile, and the instance retains its own title font and colour.

**Node**, **Version**, **Resources** and **Relay** open detailed popovers. Version takes the remaining width after sizing the node, resource and relay cells within their limits. Long values truncate in the strip and remain available in the popovers. The strip uses a 32 px minimum height on desktop and 44 px for touch or small screens. Its left edge mixes 7% of the node colour into the surface, using the same role colour and cached fallback as Home. Without a node colour it stays neutral. CPU and RAM show startup costs in parentheses when they differ from running costs. Unknown data, unsupported capabilities and measured zeroes have distinct displays.

The power control takes the remaining space beside fixed-width Properties and Kill buttons. Permissions come from the server. Kill requires confirmation in Svelte. Old `?tab=properties` links open the drawer over the default tab.

## Sections

[Home and the workspace](../web_dash/workspace.py) share the ordered list of supported tabs. Console comes first for every game at User level or higher. Chat is available from Visitor level on games that support it. Missing or unavailable `?tab=` values select the first available section. Apps without sections still show their header and authorised controls. The other editors and Fake Chat are deferred.

Switch sections with the tabs, arrow keys or browser history. The [shell](src/WorkspaceShell.svelte) keeps panel drafts in memory. Only the visible panel subscribes to its live feed. Returning to a panel refreshes its data. Leaving the page clears drafts.

If the app cannot open, the [workspace](src/Workspace.svelte) shows the shared [error page](src/lib/StatusPage.svelte) with the node and app name. Once a snapshot is available, reconnecting leaves the workspace and drafts in place. Losing access clears the workspace.

Live connections retry automatically. One dismissible [notification](src/lib/notifications/README.md#recovery) covers the workspace, active tab and open dialogs. **Retry** reconnects interrupted streams and retries failed loads without replacing drafts. **Details** shows the underlying errors. Closing a dialog or switching tabs removes its pending retry. Commands, chat messages, saves and **Discard & reload** always require a separate action.

To migrate another section, add its ID to `WorkspaceSection`, register its availability in `workspace_tabs` and render its panel in `WorkspaceShell.svelte`. Use [livePanel](src/lib/live-panel.svelte.ts) for panel streams. Run `pnpm build` in `frontend` to regenerate the API types and check the build.

## Selection rows

Use a native checkbox and [SelectionLabel](src/lib/SelectionLabel.svelte) together inside `<label class="selection-row">` for selectable rows. The shared styles handle focus, disabled and checked states, and hide the native box when the checkmark is present. Pass the main label as `text` and optional details as children. Keep independent actions outside the label, as in [Server logs](src/lib/workspace/LogsDrawer.svelte).

## Console

[Console](src/lib/workspace/Console.svelte) fills the remaining viewport. Drag the lower corner to resize it. **Output options** restores the automatic height. Fullscreen and **Pop out** leave the game connection under the same Portal session and access checks.

Every game streams output. When a game has no console actions, the toolbar keeps text filtering and hides the source selector. The command bar, shortcuts and history appear only when the game supplies actions.

**All actions** searches the current game’s action catalogue. Pin shortcuts or reset the game defaults. A pinned action with no arguments runs immediately unless it requires confirmation. Actions with inputs open the command bar. Player suggestions come from the current runtime snapshot. Each action has its own draft. Use ↑ and ↓ for history, Enter for one line and Ctrl or Command with Enter for multiline input. Raw commands, Lua, shutdown, repairs, kicks and access changes require confirmation.

The [feed](src/lib/workspace/ConsoleFeed.svelte) merges local submissions and responses with server output in arrival order. **All**, **Output** and **Actions** select the source. Filtering and copying use visible text. **Download visible lines** includes visible command arguments and replies. The viewer highlights recognised log prefixes and renders the original text. A game may also echo a command into its own log.

**Pause** freezes the view while the bounded buffer continues to update. **Resume** jumps to the latest retained entries. Scroll up to stop following or choose **Latest** to follow again. Scrollback starts with the node’s current tail of up to 200 lines and 256 KiB and grows locally up to the selected limit while connected. **Clear local feed** leaves server logs and saved history intact. After a long disconnection only the current server tail can be recovered. Use **Logs** for complete files.

**History** searches previously submitted values. Selecting one restores it for review. The [preferences](src/lib/workspace/console-preferences.svelte.ts) store pins, scrollback and up to 100 inputs including 25 favourites per user, node and app in local browser storage. History can be turned off for any action. Raw commands and Lua default to off. Saved inputs are plain text on this device. The live feed and drafts are held in memory.

Define action behaviour alongside each game’s `ConsoleAction` using [ConsoleHints](../apps/_console_hints.py). The node supplies categories, icons, default pins, confirmation and history defaults, and optional player input separators. The node still checks access and validates game-specific input. Actions without hints require confirmation and default to no saved history.

## Server logs

Open **Logs** in the Console toolbar. The [drawer](src/lib/workspace/LogsDrawer.svelte) lists the files on the instance, including when the game is stopped. The portal and node both require sudo. Logs may contain private information.

Search by filename or open **History** under a source. Preview shows the last 100 lines, expandable to 500, within a 256 KiB tail. Gzip previews stop at 32 MiB of decompressed data. Full downloads have no preview limit. Download one file directly, or select files across searches for a ZIP. **Download all** includes all accessible files regardless of the filter.

The node resolves file IDs against the app's [registered sources](../apps/_logs.py) on every request. Add game-specific `LogPattern` entries to the game's `game_log_patterns`. Only filenames may use wildcards. The node also checks the configured server log under the game or instance log directory. Symlinks are excluded. [Downloads](../node_api/logs.py) stream through the portal using the file length at the start of the request. If a file disappears or is truncated during ZIP creation, check `incomplete.txt` in the archive.

### Retention

On launch, Yukibot moves the previous nonempty stdout and stderr captures into the instance's `captures` directory, then compresses them in the background. It checks retention after rotation and hourly while the manager runs, including for stopped instances. It removes the oldest archived captures first when either limit is reached. Active files, game logs, crash reports and SteamCMD logs are outside this policy.

Set `logs` in the instance configuration to override these defaults. Both limits must be positive integers.

```json
{
  "logs": {
    "retention_days": 14,
    "retention_bytes": 1073741824,
    "root_only": []
  }
}
```

Use `root_only` to restrict any of `Yukibot`, `Game`, `Mods`, `Updates` or `Crash reports` to root users. For example, `["Crash reports", "Mods"]` hides those sources from sudo users and excludes them from their archives.

## Properties

[PropertiesDrawer](src/lib/workspace/PropertiesDrawer.svelte) loads settings on demand. It retains unsaved changes when closed. The two columns stack on small screens. [PropertyFields](src/lib/workspace/PropertyFields.svelte) uses the shared field grid and selection rows. Add game-specific relay flags to [the control definitions](src/lib/workspace/properties.ts). The server indicates unsupported controls with null.

The [workspace API](../web_api/properties_routes.py) reads current settings and permissions for each operation. The node skips player polling and client-pack scans for these reads. It checks the revision again immediately before writing. A stale edit returns HTTP 412. Discard and reload to use the newer values. A successful save updates the title and points in place. Token changes, instance commands and 7D2D profile migration run independently. Migration requires a reviewed selection and its node revision. Changing the destination, deselecting a save or profile, or starting the server clears the affected replacement consent.

## Live activity

The [workspace contract](../web_api/workspace_shell.py) keeps the four named fields separate from the activity list. The server applies provider visibility rules and converts game time to numeric day and hour. For running instances with a known player count, players appear first. Warnings have priority when space is tight. Remaining readings stay in provider order. **+N** indicates overflow. Select the row for the complete list, including details and available player names. No timers rotate values or move the tabs.

| Example       | Possible live information                                    |
| ------------- | ------------------------------------------------------------ |
| Stopped       | No current readings                                          |
| Minecraft     | Players, world day                                           |
| 7 Days to Die | Players, game day and hour, blood moon warning when reported |
| Factorio      | Players, map age, evolution when available                   |
| Satisfactory  | Players, day, tier and active schematic                      |

## Artwork

Register [banner assets](../resources/artwork/apps) and optional focal positions in [artwork.ts](src/lib/workspace/artwork.ts). Lookup tries `scope/install_profile`, then `scope`, then a subtle instance-colour gradient. The red 7 Days landscape is a static WebP.

All current banners are static. The selector already receives node availability, running state, player count and game clock. Unknown readings stay `null`, distinct from zero players.

### Deferred until after the NiceGUI migration

- **7 Days concept.** Darken the sky at dusk, light windows as players join and turn the moon red when the game reports a blood moon. Keep a static option and text warnings.
- **SVG channels.** Use named CSS variables with defaults in trusted inline SVG, e.g. `fill="var(--moon, #ffe9bc)"`. Svelte can adjust colours and opacity independently.
- **Mixed layers.** Combine SVG with WebP or AVIF landscapes and transparent overlays. Share one crop and focal point. Use alpha for fog, multiply for dusk and screen for lights. Keep text and controls outside the blend group.
- **Standalone authoring tool.** Explore mapping SVG colours or regions to channels, grouping shades, arranging raster layers and previewing states and crops. Export assets and channel definitions. Keep game-specific rules in Yukibot.

## Ideas to revisit

- **Artwork sources.** Prefer instance overrides, then installation profile art, then game art. Fall back to a colour treatment. Let an administrator set the focal point for narrow crops, pick an optional palette from the image or promote an authorised chat screenshot to the banner.
- **Atlas.** Reserve map-driven artwork for adapters with meaningful world data and appropriate map access. An image and coordinates alone are insufficient. Explore cached world views independently of the optional desktop side navigation.
- **Instance switcher.** Use the app icon to open accessible instances with their current status.
- **Personal navigation.** Let users pin or reorder their own tabs. On small screens, keep an all-sections menu next to the scrolling tabs.
- **Blocked starts.** Surface a safe explanation from the admission check, such as a port conflict or insufficient points. The shell currently receives only the blocked state.
