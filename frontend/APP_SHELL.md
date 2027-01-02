# App shell design notes

## Current behaviour

[Workspace](src/Workspace.svelte) loads as a standalone page in the shared Svelte shell. The [Portal routes](../web_api/workspace_routes.py) redirect legacy app addresses to the node-scoped URL and preserve the query string. The workspace loads the app’s settings and capabilities once per connection. Runtime changes, node availability and live app update progress arrive over a shared event stream. The Portal rechecks the session and access level before sending updates.

The workspace requests `/events?progress_events=true`. Each connection starts with a full `snapshot`. While the runtime and node availability stay unchanged, `progress` events carry only the update label and percentage. Completion sends a full snapshot. Clients that omit the query parameter continue to receive full snapshots for all changes.

Workspace links use the exact app ID, including letter case. Friendly names, process names and directory aliases return a 404 in Portal. Use Home to reopen the instance and update old bookmarks. Direct node API clients and Discord commands can still use aliases.

Choose **App header** under **Settings → Appearance**. The preference applies to the whole account and does not require permission to edit an instance.

| Mode           | At the top         | While scrolling                                                                                    |
| -------------- | ------------------ | -------------------------------------------------------------------------------------------------- |
| Auto (default) | Library            | Collapses smoothly into the pinned compact header. Reduced motion switches directly between sizes. |
| Library        | Full illustration  | The banner scrolls away. Tabs stay pinned.                                                         |
| Compact        | Short illustration | Identity, live activity and tabs stay pinned.                                                      |

All modes scroll the information strip and controls away. The expanded desktop banner targets a 6.25:1 display ratio. Its height is the workspace width divided by 6.25, rounded to the nearest pixel and clamped to 176–260 px. The default 1280 px workspace gives 205 px of artwork. Compact desktop stays at 70 px. At viewport widths up to 700 px the expanded and compact heights remain 158 and 74 px. The 10 px app colour strip sits above these heights.

Auto clips the illustration as it scrolls so the document height stays constant. The default icon follows the installation profile. When Minecraft detects a mod loader, the header shows its icon and name, such as **Minecraft · NeoForge**. The server name, title style and custom icon stay unchanged.

The [app colour strip](src/lib/AppStateStrip.svelte) above the banner shares its patterns with Home. A bright line pulses along the centre while the app runs. Chevrons move out from the centre while starting and back in while stopping. The strip is solid at 60% opacity when stopped and dashed when disabled. Wide diagonal stripes indicate a crash or unexpected exit. Reduced motion keeps the bright centre and chevrons visible without animation.

If the browser disconnects, the node goes offline or app updates stop, the strip keeps its last pattern at 25% opacity. Animation stops until a fresh reading arrives. If only the app stream disconnects, the workspace keeps the power controls and clears the player count and names.

Click or tap **Node**, **Version**, **Resources**, **Relay** or the live readings for details. Hover or focus shows a short hint. Version takes the remaining width after sizing the node, resource and relay cells within their limits. Long values truncate in the strip and remain available in the popovers. The strip uses a 32 px minimum height on desktop and 44 px for touch or small screens. Its left edge mixes 7% of the node colour into the surface, using the same role colour and cached fallback as Home. Without a node colour it stays neutral. CPU and RAM show startup costs in parentheses when they differ from running costs. Unknown data, unsupported capabilities and measured zeroes have distinct displays.

Home and the workspace share [power controls](src/lib/PowerControls.svelte). Home places an icon-only button directly below the game icon, even on cards without shortcuts. The workspace button fills the space beside Properties and Kill. Unavailable actions are grey. The server controls permissions. Old `?tab=properties` links open the drawer over the default tab.

In **Settings → Appearance**, choose a style for **Home Start/Stop**, **App Start/Stop** and **App Kill**. Each defaults to **Classic**. Select a sample to play the animation once. This does not send a command or save your changes.

Start uses the positive colour. Kill uses the error colour. Stop uses the warning colour by default. On Home, you can switch Stop and its confirmation message to the error colour. The App header and Game Update still use the warning colour for Stop.

On Home, select **Stop**. Check the player count. If the count is unavailable, the button shows a warning. Hover or press and hold to see available player names. Select the checkmark within five seconds to confirm. A rapid double-click counts as one click. Press **Esc** or click elsewhere to cancel.

The workspace and Game Update skip this confirmation only when the server reports zero players and lists no names. Only the workspace offers **Kill**. It always asks for confirmation.

Start and Stop keep their icon and colour while a request is pending. Kill remains available whenever the node permits it, even during a normal shutdown. A confirmed Kill takes priority over any earlier request.

After acceptance, the controls wait up to three seconds for the live state to change. This prevents duplicate clicks while the node catches up and allows a retry if no change arrives. A rejected request immediately restores the latest live state.

A soft highlight moves outwards during startup and inwards during shutdown. Reduced motion disables the sweep and colour transitions. Set `--power-sweep-duration` and `--power-sweep-opacity` on the [workspace](src/WorkspaceShell.svelte) to tune the effect.

## Sections

Home shortcuts and workspace tabs share icons and hints from [`sectionInfo`](src/lib/workspace/model.ts).

Tabs meet the control strip or update status above and the active panel below. The shell measures the tab row as it resizes. Use `--below-tabs` for controls pinned directly beneath it and `--panel-scroll-margin` for scroll targets that need a small gap.

[Home and the workspace](../web_dash/workspace.py) show tabs in the order **Mods → Map → Sandbox → Recipes → Names → Settings → Generation → Saves → Blueprints → Configs → Console → Chat**. Home groups featured shortcuts (Mods and Chat) beside the app title or below it on narrow screens. Both groups keep the workspace order. The first available tab opens when `?tab=` is missing or unavailable. Apps without sections still show their header and authorised controls.

Visitors can open Mods, Map, Sandbox, Recipes and Chat on supported games. Settings, Saves and Blueprints require User level and game support. Names appears for users who can read a supported name list or download the saved 7D2D ZIP. Configs follows the lowest read level reported by the node for that app. Console is available for every game at User level or higher, including games without console actions.

Switch sections with the tabs, arrow keys or browser history. Only the visible panel subscribes to its live feed. Returning to a panel refreshes its data and preserves drafts. Leaving the page clears drafts.

While waiting for the first snapshot, the [workspace](src/Workspace.svelte) can preload code for the selected section and any authorised drawer in the URL. Hovering over Properties or focusing its button also loads its code. Properties reads instance data only when opened. You can dismiss either drawer while it loads. If the download fails, the drawer offers a page reload.

If the app cannot open, the [workspace](src/Workspace.svelte) shows the shared [error page](src/lib/StatusPage.svelte) with the node and app name. Once a snapshot is available, reconnecting leaves the workspace and drafts in place. Losing access clears the workspace.

Live connections retry automatically. One dismissible [notification](src/lib/notifications/README.md#recovery) covers node outages, the workspace, active tab and open dialogs. Game Update, Sandbox, Names, Configs, Blueprints and Saves expose local retry controls when the failed read’s toast is dismissed or queued. **Retry** reconnects interrupted streams and retries failed loads. If the same error returns, save your work before clicking **Retry** again. A second matching failure reloads the current page. Automatic reconnects never trigger this reload. **Details** shows the underlying errors. Closing a dialog or switching tabs removes its pending retry. Commands, chat messages, saves and **Discard & reload** always require a separate action.

To add a section, declare its ID in [WorkspaceSection](../web_api/workspace_shell.py). Report any new capability in [build_property_entry](../node_api/service.py) so both the live app list and the properties-only response include it. Insert the tab and its access rule in [\_TAB_RULES](../web_dash/workspace.py) at the desired position. Set `featured=True` for a prominent Home shortcut. Only register sections with a working panel.

Add its icon and hint to [sectionInfo](src/lib/workspace/model.ts), its import to [sectionLoaders](src/lib/workspace/sections.ts) and its rendering snippet to [panels](src/WorkspaceShell.svelte). Pass the registered loader to [DeferredPanel](src/lib/workspace/DeferredPanel.svelte) and use [livePanel](src/lib/live-panel.svelte.ts) for panel streams. Run `pnpm build` in `frontend` to regenerate the API types and check the mappings.

## File transfers

The shared notification area shows uploads and downloads for the signed-in account across dashboard pages, tabs and devices. Each HTTP request uses one of three slots, including requests containing several files. This covers mods, packs, saves, configs, blueprints, names, logs and mirror ZIP uploads. Browser-generated exports, background assets and bandwidth tests are excluded.

- Transfers lasting at least half a second show one card each. Known sizes show bytes and a percentage. Unknown sizes show bytes and an animated bar. Failed transfers stay visible until dismissed.
- **Cancel** stops preparation or streaming. Once Portal has received the upload, processing can commit changes and cancellation is disabled. A preview releases its slot as soon as it is ready for review.
- Dismissing a card leaves the request running. Keep the uploading page open. Other pages can show its progress but cannot take over sending its files.
- **Retry** opens an eligible same-origin GET download in a new tab so an error response cannot replace the current page. Selected mod archives can automatically resume once against the same version. For an upload, check the original form and resubmit there. If the connection failed during processing, check the current server state first. If a mirror ZIP was received but publication failed, retry publication from Mirrors.
- Successful results expire from the toast stack. **Transfer sent** means Portal finished sending the response. Check the browser for the saved file.

The [Portal tracker](../web_api/transfers.py) runs in memory on one Portal process. [Transfer routes](../web_api/transfer_routes.py) serve the current account at `GET /api/transfers`, stream snapshots at `GET /api/transfers/events` and check ownership and origin for `POST /api/transfers/{transfer_id}/cancel`. Each delivery rechecks the session. Short-lived results let a reconnecting tab reconcile missed completions. Restarting Portal clears this state.

The stream sends a full `snapshot` on connection and when a new result is available. Between snapshots, `active` events carry only current requests. Portal groups byte updates across the account every 200 ms and reports phase changes immediately. The page handles sign-in recovery so an expired transfer session cannot interrupt an editor.

## Map

The [Map panel](src/map/MapPanel.svelte) loads on first use at `?tab=map`. **Pop out** opens the same panel at `?popout=map`. Shift-click the Home shortcut to open it directly. Only apps with an internal map provider advertise this tab. Public Squaremap links remain external.

The configured 7D2D save supplies the title, explored terrain and shared annotations. Rendering status explains when to enable Map Rendering, restart or explore. Changing saves clears the old overlays and draft. Switching tabs keeps the draft intact.

The map requests terrain as soon as the view is ready. Small pans and resizes reuse the tile index while it covers the visible area. The map rechecks for changes every 15 seconds and pauses polling while hidden or disconnected.

Open **Index** to centre a player, point or line. Pin it beside the terrain on desktop. On mobile the list opens from the bottom. **Map options** controls labels and 45° snapping. These preferences and pinning stay in browser storage per user, node and app. Camera position and zoom are also scoped to the save. Annotation drafts stay in memory.

Choose **Point** and place it, or choose **Line** and add vertices before pressing **Finish**. Set the label and colour, then **Save**. To edit an annotation you own, select it and choose **Edit**. **Move** replaces a point. **Reshape** lets you drag vertices, extend the line and undo its last point. The server supplies creation and modification permissions. Saves and deletions use the revision you selected. A conflict preserves the draft for **Save as new** or **Discard**.

Run `pnpm --dir frontend test src/map` for client regressions. After building, run `BOT_PROFILE=yuki YUKIBOT_BROWSER_CHECKS=1 uv run pytest checks/workspace_browser_check.py -k workspace_map` to exercise the compiled panel against a temporary rendered save.

## 7 Days to Die Sandbox

The [Sandbox tab](src/lib/workspace/sandbox/Sandbox.svelte) loads on first use at `?tab=sandbox`. The table compares captured options with game defaults and uses the App Settings page size. Search by name, raw key, group or value. Expand a row for its key and indices. The options are read-only.

**Refresh** requests the running server’s options once. The tab checks for a completed capture while visible and stops checking after 15 seconds. Switching tabs or reconnecting reloads the saved capture without sending another command.

**Next start** is the only structured editor for Sandbox Code. Paste a code or choose **Use captured code**, then **Save code**. Unsaved drafts survive tab switches. Save or discard Settings edits first. If the saved code changes elsewhere, **Discard & reload** replaces your draft only after the latest value loads successfully.

### Sandbox API

The [workspace routes](../web_api/workspace_routes.py) use the node’s `supports_sevendays_sandbox_options` capability from game 3.0 b259 onwards. All paths below are relative to `/api/workspace/{node_name}/{app_name}`.

- Visitors can read `GET /sandbox` while the game is running or stopped. A null `snapshot` means no capture is available. Show `load_error` when present. A snapshot with an empty `options` array is a completed reply and retains its timestamp.
- For a manual refresh, send the returned `refresh` command to `POST /console` when the command is available and the server is running. This requires User access. Success acknowledges the request. The [node](../node_api/sandbox_routes.py) publishes a new `generated_at` only after receiving and saving the complete reply.
- Users can read the configured code with `GET /sandbox/code`. Check `can_edit` and `settings_pending` before sending `code` and the unchanged `revision` to `POST /sandbox/code`. HTTP 412 requires an explicit discard and reload.
- Saving updates only the `SandboxCode` property in `serverconfig.xml` and returns the saved code and revision together. The running game and last capture stay unchanged.

## Configs

The [Configs panel](src/lib/workspace/configs/Configs.svelte) loads on first use at `?tab=configs`. **Files** groups game and mod sources. Search matches source labels and relative paths and opens matching branches. Press Enter to open the first available file in the visible tree. Clearing the search restores the previous tree. A lone file opens in **Edit** when there are no other folder actions.

**New file** starts an in-memory draft. No file is created until you save it. Switch files or tabs freely. Downloads include only saved content. Leaving the page clears drafts.

**Review** compares the saved and draft versions and lets you restore individual lines. You can undo a restoration in the editor. Use **Compare** for a full side-by-side view. On narrow screens, open **Compare** from **File actions** and switch between **Saved** and **Draft**.

If the file or its destination has changed, compare the latest version and explicitly accept it as the base before saving again. **Discard & reload** replaces the draft only after a successful read. If you keep typing during the read, the editor preserves those edits.

Save or discard local Settings edits before writing, creating or deleting configs. The same rule applies to Factorio binary uploads and resets. While a write is in progress, Settings and next-start selection wait for it to finish. Returning to Settings reloads the node's values.

The editor loads CodeMirror and [Flat Black](src/lib/workspace/configs/flat-black.ts) on demand. Register new highlighters in [languages.ts](src/lib/workspace/configs/languages.ts). The node owns syntax validation. **File actions** controls font size, tab width and wrapping. Only those preferences persist locally per account.

## Configs API

The Configs tab uses the [Portal routes](../web_api/config_routes.py) under `/api/workspace/{node_name}/{app_name}/configs`. The [node](../node_api/configs.py) checks access on every request. Editing is available while the game runs.

1. Load `GET /catalogue`. Use each root's creation and download flags and each file's `actions` and `disabled` reasons. Treat IDs and revisions as opaque.
2. Open `GET /file?file_id=…`. Retain the returned `revision` with the draft and show any `warning` or `write_notice`.
3. Send `id`, `revision` and `content` to `POST /write`. Use the returned revision for the next edit. `POST /delete` takes only `id` and `revision`. A 412 means the contents or destination changed. Keep the draft and ask the user to review the latest file. `POST /create` takes `root_id`, `relative_path` and optional `content` and never replaces an existing file.
4. Refresh the catalogue after a change. A new Minecraft world can change the destination of a file with the same ID. Invalidate any cached Settings view while preserving unsaved edits. A 409 can indicate a storage operation in progress or an unresolved Settings conflict.
5. Use `GET /download?root_id=…` for a single-file root or directory ZIP. Include `relative_path` to download one file from a directory. Factorio's binary file has separate `/mod-settings` routes for state, download, upload and reset. Check `can_manage_mod_settings` first.

A successful raw save can include `settings_warning`. The node keeps the file and blocks structured edits for that app if Settings cannot load it, including values outside the editor's limits. Correct the file in Configs or add support for the new values to restore Settings.

Factorio shares its two map files with [Generation](#factorio-generation). Saving either file in Configs invalidates a draft or preview based on the old revision.

Launch refreshes changed values from disk without writing Settings back or applying drafts. Game-specific checks and required updates still run. For example, 7 Days to Die updates its managed paths, port and anti-cheat settings only when needed.

[Game adapters](../apps/_config_files.py) declare file, directory or recursive roots. Syntax defaults to the [extension mapping](../apps/_config_syntax.py). Set `syntax` to a `ConfigSyntax` value or a path-based resolver for exceptions. Use `ConfigSyntax.TEXT` for custom formats and `content_validator` for game rules. The validator runs after syntax checks on both create and write. Settings adapters declare additional dependencies through `uses_config_file`. An adapter can use `config_access_roots` to skip dynamic discovery in app listings when its fixed roots determine availability and minimum access.

## Factorio Generation

The [Generation tab](src/lib/workspace/generation/Generation.svelte) opens at `?tab=generation` for Factorio users with Sudo access. Changes affect the next fresh world. Resources, Terrain and Enemy share a planet filter. **All planets** includes custom controls. Amber diamonds track edits across categories and pages. Advanced holds global settings. **Review changes** shows the current draft against the saved values.

The control list uses the **App settings page size** preference at every screen width. Changing **Rows per page** in Generation affects only the open editor.

Missing world settings trigger a dismissible notification above the action bar. For a missing checkbox setting, the editor shows the value the installed example would supply. **Preview repair** is also available under Advanced. Applying a repair keeps the draft, using the repaired files as its new baseline. Import and sync replace both files and clear the draft only after confirmation. Previews show changed lines and let you expand the full text of either file.

All [workspace API](../web_api/generation_routes.py) routes below are relative to `/api/workspace/{node_name}/{app_name}/factorio/generation`.

- `GET` returns a form, availability flags and one `revision` covering both map files and the installed `map-settings.example.json`. Keep the revision intact. A `load_error` replaces the form and revision. Keep any draft until a successful retry lets you compare its revision and Space Age status.
- `POST` takes that revision and only the changed entries in `numbers`, `toggles`, `controls` or `elevation`. Use the keys and choices from the form. An empty elevation selects normal terrain. Omitted fields keep their stored values, including mod data and named sizes.
- The [node](../apps/factorio/generation.py) converts minutes to whole ticks and terrain scale to inverse frequency. A named terrain expression appears in `expression` with a null numeric value. Preserve it until the user edits that field.
- A number's `reset` field describes what sending null does. With `remove`, the node deletes the key. For example, `{"numbers": {"seed": null}}` restores a random seed. With `installed`, the node writes the installed example's value. If the example lacks a default, enter an explicit number.
- Each control lists its supported fields in `values`. Use `control_labels` and `control_ranges` for labels and sliders. A null planet identifies a custom control. Send `{"values": {"size": 2}}` to edit one field or use null to clear it. Disabling sets size to zero and preserves positive frequency and richness. Zero frequency can break world creation.

### Preview and apply

| Action                  | Request                                                                                                                                                  |
| ----------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Repair missing settings | When `form.missing_world_settings` contains keys, send `revision` to `POST /repair`. The preview fills only missing settings from the installed example. |
| Import                  | Send `revision` and `map_exchange_string` to `POST /map-exchange-string`. Imports work with a running server or an available offline parser.             |
| Sync                    | When `running_world_mapgen_available` is true, send `revision` to `POST /running-world` to preview the cached game snapshot.                             |

Show the exact `before` and `after` text for both files. Exchange imports and sync can remove custom settings. On explicit confirmation, send only `preview_id` and the original `revision` to `POST /apply`. The node writes the reviewed text without querying the game again. Discarding a preview needs no request. After any save, use the returned form and revision and refresh open Configs views without losing drafts.

Previews are single-use and bound to the actor and instance. Check `expires_at`. HTTP 410 requires another preview, including after eviction or a node restart. HTTP 412 indicates a revision mismatch. Keep drafts for review and reload before trying again. HTTP 409 can indicate a busy installation, a closed player gate or an unavailable snapshot.

### Map exchange and offline play

When `map_exchange_available` is true, use `GET /map-exchange-string` on demand to export. Yuki Bridge 1.3.0 supplies the game's exchange string and decoded settings in one snapshot. Export and sync use the game string, falling back to the Nauvis surface string on older snapshots. Surface strings can differ in cliff and autoplace settings. Cached export, sync and matching imports with decoded settings need no live commands. An unchanged save may need its first player to join before the Bridge publishes a snapshot.

Even read-only RCON commands can advance an auto-paused world. The online-player gate applies to all live Generation commands. When the gate is closed or the game is stopped, uncached imports use the installed Factorio binary with a private temporary configuration, parser mod and disposable world. Check `offline_parser_available`. Export needs a snapshot or a running server that allows live commands.

If HTTP 428 requests consent for an older server, warn that console Lua can disable achievements on the active save. Only after explicit consent, send `{"allow_disabling_achievements": true}` to `POST /map-exchange-string/export` for export, or include that flag in the import or sync preview request. Consent applies to a single request and never overrides the player gate. Applying a file replacement still needs separate confirmation.

## Saves

The [Saves panel](src/lib/workspace/saves/Saves.svelte) loads on first use at `?tab=saves`. Saves appear newest first within each world, session or file group. The [catalogue view](src/lib/workspace/saves/catalogue.ts) uses the game’s save format and row kinds. Factorio identifies numbered autosaves and temporary archives on the node. Generated terrain appears in its world header and counts once towards storage. Live saves omit unknown sizes.

Returning to Saves fetches a fresh catalogue. Refresh reuses unchanged rows and checks permissions even when the storage revision stays the same. Direct download links stay disabled until the refresh succeeds. The browser can defer layout for offscreen rows while keeping the full list available to keyboard users and browser search.

Select a row to compare the proposed next start with the current one. **Apply change** updates Settings. Local Settings drafts and pending edits on the node must be resolved first. Open **Manage** for details, the available actions and reasons for disabled actions. Downloads stream directly to the browser. When terrain is available, choose whether to include it before downloading.

**Upload** loads its editor on demand and inspects files before showing a destination and any replacements. Changing the world folder resets replacement consent. Closing the review discards the preview. An expired preview or a changed revision requires a fresh upload.

## Saves API

The panel uses the [Portal routes](../web_api/save_routes.py) under `/api/workspace/{node_name}/{app_name}/saves` and their [generated types](src/generated/api.d.ts).

1. Load `GET /catalogue`. Use each row's opaque `id`, `actions` and `disabled` reasons. Display `warning` when present, including on downloadable files. The catalogue reports the game policy, upload limits and revision. Satisfactory distinguishes a stopped server, an unavailable API and a ready session with no saves.
2. Send one multipart `upload` field per file to `POST /upload`. A successful inspection supersedes the same actor's previous preview for that instance. A preview expires after 30 minutes or when the node restarts.
3. Review `suggested` and the destination against a catalogue with the same revision. Send `revision`, `destination` and the exact existing IDs confirmed by the user in `replace_ids` to `POST /upload/{upload_id}/apply`. Include the destination's `kind`. On HTTP 400, 409 or 422, correct the destination or replacement consent on the same preview. HTTP 412 retires the preview. Resolve the reported issue and upload again. To cancel, use `POST /upload/{upload_id}/discard`.
4. Send the current `id` and `revision` to `POST /select` for **Use on next start** or `POST /delete` for permanent deletion. Selection uses the corresponding Settings field permission. Resolve pending Settings edits first. A configured save cannot be deleted until another target is selected. The same protection covers terrain selected for fresh characters. Refresh both views after selection. On HTTP 412 reload the catalogue and review the change again.
5. Use `GET /download?save_id=…` with a URL-encoded ID. Running games permit downloads unless their policy opts out. Live downloads can reflect writes during the transfer. Filesystem mutations require a stopped server.

| Game          | Import and download rules                                                                                                                                                                                                                                                                                                                                                                       |
| ------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Minecraft     | Supply a ZIP with a non-empty `level.dat` at the archive root or inside one enclosing folder. The archive stem suggests an editable folder, including nested paths. Only an explicitly selected existing world can be replaced.                                                                                                                                                                 |
| Factorio      | Upload a permanent save ZIP with `level.dat` or `level-init.dat` at the root or inside one enclosing folder. The archive stays intact. Latest Save uses the newest permanent file by modification time. The catalogue flags `tmp.zip` and `*.tmp.zip` as potentially incomplete. They remain downloadable and startup leaves them in place. New imports and selections require permanent names. |
| 7 Days to Die | Import save data, generated terrain or both into new destinations. Set `reuse_terrain` only for a combined import with matching terrain. Save downloads include generated terrain when available. Set `portable=false` to omit it. Both modes preserve `Saves/<world>/<save>` and profile identity history.                                                                                     |
| ETS2 and ATS  | Submit both exported server package files together. Confirm every existing file that the pair will replace.                                                                                                                                                                                                                                                                                     |
| Satisfactory  | Upload a `.sav` to a running server. The game API identifies files by name, so ambiguous cross-session names disable download and deletion.                                                                                                                                                                                                                                                     |

Filesystem imports stage the complete change before moving originals. The node records the target identities in `.yukibot-save-import.json` in the instance directory. Each original stays beside its destination under a hidden `.yukibot-rollback-*` name until the whole group commits. Startup rolls back interrupted imports after checking every group member. If a file is unexpected or missing, launch and writes stay blocked. Preserve the journal and temporary files, check the node log and resolve the discrepancy before retrying recovery. Downloads remain available for inspection.

The recovery journal is temporary and covers process interruptions. Successful replacements and explicit deletions are permanent. Keep independent backups for disk failures and accidental changes.

Satisfactory uses the game's live API and has no filesystem rollback. If the server loses the response to an upload, refresh the catalogue before uploading again. The node retires the preview because the game may have accepted the file.

## Satisfactory Blueprints

The [Blueprints tab](src/lib/workspace/blueprints/Blueprints.svelte) opens at `?tab=blueprints`. Search by name, filename or uploader. Filter by pairing or **My uploads** and sort by name, date or total file size. Select a tile to inspect its files and permissions beside the grid or in a dialog on narrow screens. Uploads and deletions affect every linked session.

### Local game icons

Run the [icon exporter](../tools/export-blueprint-icons.cs) from the repository root on a build machine with the .NET 10 SDK and Satisfactory installed. Run it again after game updates. It defaults to the Steam client under `~/.steam/steam/steamapps/common/Satisfactory`. To use another library, append `-- "/path/to/Satisfactory"` to the command.

```sh
dotnet run --file tools/export-blueprint-icons.cs
```

The exporter reads the base game's icon library and writes WebP thumbnails to the ignored `resources/blueprint-icons/` directory. Vite fingerprints them and deduplicates identical images. The next normal `rupdater.py` run builds and archives the frontend, including the thumbnails. Production needs neither the client nor .NET. Preview runs (`--dry` or `--check`) use the existing build. Run `pnpm --dir frontend build` first to preview a changed pack.

A build without the pack uses the blueprint cats. Individual icons also fall back for missing or unsupported configs, other icon libraries, unavailable textures and image load errors. The file status always reflects whether a config exists.

### Satisfactory Blueprints API

The [Portal routes](../web_api/blueprint_routes.py) require User access and a Satisfactory instance. Use the [generated contracts](src/generated/api.d.ts) under `/api/workspace/{node_name}/{app_name}/blueprints`.

- `GET` returns one row per module. The optional `config_file` has its own ID, uploader and `can_delete` flag. The module's `can_delete` covers the whole pair. Each file reports `uploaded_by_you` independently of delete rights. The node sets `delete_requires_sudo` when there is no single known owner for the selection. The optional module-level `icon` contains the base-game ID and sRGB colour. The node reads a bounded config header and caches the result by file version.
- `POST /upload` streams one `.sbp` and an optional matching `.sbpcfg` as repeated multipart `upload` fields in either order. Stems must match exactly. Extension case is ignored. Existing files return HTTP 409.
- `POST /delete` accepts the selected file's `id` and the module's `revision` in JSON. Selecting a module removes its matching config too. Selecting a config leaves the module in place. The revision covers both filenames and file versions. If either changes, the node returns HTTP 412 and the tab reloads for fresh confirmation. Legacy requests without a revision retain their permission checks. Reload the list after either mutation.

Instances sharing the game directory share the `blueprints-shared/Shared` folder and `blueprints-shared/ownership.json`. During setup the [storage service](../apps/satisfactory/blueprints.py) imports existing per-instance ownership logs once and links session directories to the shared folder. It retains the old logs. If the shared index goes missing after setup, restore it from backup. Conflicting file contents stop migration and appear in the node log.

Conflicting ownership records set `ownership_conflict` on the affected file. Files with conflicting or unknown owners stay visible and require sudo to delete. Ownership follows each file's device, inode, size and modification time. A change to any of these makes the owner unknown. The node checks these fields again during deletion.

Storage requires file hard links and directory symlinks. The node serialises changes and recovers interrupted operations at setup or before the next write. Keep independent backups for disk failures.

## Minecraft Recipes

Open [Recipes](src/lib/workspace/recipes/Recipes.svelte) with `?tab=recipes`. Visitors can search the recipe book, inspect saved recipes and browse the item inventory. **Grid** saves columns, rows and slot size to the current account. Each dimension can follow the available space automatically. Small screens use automatic sizing and leave desktop preferences intact.

Choose **New recipe** or open a saved entry. The highlighted action above the inventory tells you what clicking an item will do. Click a slot to target it, click a selected ingredient again to clear it, or drag between slots to swap them. **Item ID** accepts namespaced items even before the first registry snapshot. **Use tag** accepts ingredient tags with or without a leading `#`.

**Review** shows the exact ingredients and output, cooking options or removal conditions before saving. If another editor changes the book, **Resolve changes** offers to keep the draft against the latest entry with the same unique managed ID. Without a unique match, the draft can only be kept as a new entry. Both paths require another review and explicit save.

### Minecraft Recipes API

The workspace configuration includes the account’s `recipe_grid` so the inventory requests only the visible page of textures on first load. Opening **Grid** loads the full settings profile for revision-checked writes. If another session changed the account, **Reload settings** refreshes the grid independently of the recipe draft.

The [workspace routes](../web_api/recipe_routes.py) use `/api/workspace/{node_name}/{app_name}/minecraft/recipes`. The node reports `supports_minecraft_recipes` for Minecraft with KubeJS enabled.

- Visitors can `GET` the ordered `book.mutations`, `revision`, detected add-ons, unification mode and permissions. Use `can_edit` for add and replace, which require sudo and a linked Minecraft username. Deleting an entry requires sudo (`can_delete`).
- `POST` one [edit](../apps/_recipe_models.py) with `expected_revision`. Use `action: "add"` with a mutation, `"replace"` with its original zero-based index and a mutation, or `"delete"` with just the index. A mutation of kind `"remove"` installs a KubeJS removal filter. Deleting that entry removes the filter.
- On HTTP 412, preserve the draft, reload and ask the user to review the target. Never reuse a stale index. On success use the returned book and revision, even when a client-pack tracking warning is present.
- Load `GET /items` separately. A null `snapshot` means the registry has yet to be generated. A null `block_item_ids` means classification is unavailable. Use `GET /item-icon?item_id=…` for visible items. Missing textures return SVG placeholders.

The [node](../apps/minecraft/recipes.py) preserves existing managed IDs and assigns IDs only when adding a recipe or editing an ID-less entry. A removal filter’s `filter.id` identifies the recipe it targets.

The revision tracks `.yukibot/recipes.json`. Saving also repairs a missing or outdated `kubejs/server_scripts/yuki_recipes.js`, even if the revision stays the same. When both files change, the node stages them together and rolls back a failed replacement. Only a change to an included script marks the client pack dirty. Saving does not reload a running game.

## Names

Open [Names](src/lib/workspace/names/Names.svelte) with `?tab=names`. The tab opens in **Mosaic**. The group rail becomes a picker on smaller screens. A single group opens directly. Each group has its own draft and save action.

Each mosaic page fits as many names as the available space allows. Resizing keeps the first visible name in view. The counter beside the arrows shows the visible range and total.

**Add** appends one name. Select individual occurrences and choose **Remove** to delete them. Filtering, sorting and paging leave the saved order intact. **Remove** includes selected names hidden by a filter or on another page. Repeated names carry extra weight.

**Raw text** accepts one name per line or a comma-separated list. Quote names containing commas and double a quote inside a quoted name. When the editor has at least 680 pixels available, the live mosaic shows each name once with its count. Select a name to locate it in the text. Select it again to find the next occurrence. On narrower screens, switch back to **Mosaic** to check the draft.

**Refresh names** checks for external edits. A conflict blocks saving that group. Open **Review changes** to compare the latest saved list with your draft. **Keep draft** accepts the displayed revision for further editing. **Save group** then replaces the entire group. **Discard draft** uses the latest saved list instead.

If a file becomes unreadable or one provider disappears while others remain, you can copy or discard the unsaved text and retry the group. Losing read access clears the drafts.

### Names API

The [Portal routes](../web_api/name_routes.py) use `/api/workspace/{node_name}/{app_name}/names`. The node advertises `supports_names` when an enabled mod matches a [registered provider](../apps/_name_files.py).

- `GET` returns `can_read`, `can_write`, `groups` and an optional `download_filename`. A viewer without config read access receives an empty list. Each loaded group has its own revision and editing rules. A group with `load_error` has no editable contents. HTTP 404 means the provider is unavailable.
- `PUT /{group_id}` requires config write access. Submit the full ordered `names` list and its `expected_revision`. Repeated entries have weight. Replace just this draft with the returned names and revision, including when the response carries a client-pack tracking `warning`. HTTP 409 means the saved names changed. Keep the draft for review.
- `GET /download` uses mod download access independently of editor permissions. For 7 Days to Die it serves a resumable ZIP of saved native files. Extract it into the client's Mods directory with matching mods installed. Minecraft has no name archive.

Villager Names and Rebirth Light convert commas within an entry to spaces. Rebirth Light shares one XML file across four groups. Each group requires at least one name when saving. If an external edit empties a group, the editor still opens it for repair and the ZIP includes the saved XML unchanged. Eko accepts commas and reserves lines starting with `#` for comments. Read the [group rules](../apps/_names.py) from each response so the editor can support new providers without matching mod IDs.

## Mods

The [Mods panel](src/lib/workspace/mods/Mods.svelte) loads on first use and opens at `?tab=mods` for instances with a mod catalogue. It uses the App Settings row count as its initial page size. Tables and copied lists default to source order. Search, filtering and sorting run locally. Selection spans pages and **Select page** only changes the visible page. Expand a row to see descriptions, notes, filenames, project links and permitted actions. Downloads and Workshop links stay on the right, including on phones.

Editors and dialogs load their code on first use. You can close them while they load. The table builds search text and date sort keys on demand for each catalogue revision. With **All rows** selected, the browser can skip laying out offscreen rows while keeping them available for keyboard navigation and search.

The toolbar moves actions to **⋯** as space decreases. Games with client packs show **Client pack** when it fits. If only private packs are available, use **⋯ → Packs**. Use **Install** to select a source supported by the instance.

ETS2 and ATS preserve export order across searches and filters. Workshop IDs are searchable and visible in expanded rows. A truncated export title ends in an ellipsis. Sudo users can edit descriptions in **Properties** even for built-ins and Workshop or exported packages. The node shares these annotations across instances of the same game and leaves the source files unchanged. Clear an override to restore the detected description.

The [Mods routes](../web_api/mod_routes.py) are available under `/api/workspace/{node_name}/{app_name}/mods`. Use the generated API types for requests and [the shared models](../apps/_mod_workspace.py) for the field definitions.

- Load `GET /catalogue` and subscribe to `/events?known=<revision>` while visible. Pass the current revision in `?known=` on subsequent reads. A snapshot with a null catalogue keeps the previous rows. A null progress value ends the progress display.
- Key rows by opaque ID. Show `actions` and the reasons in `disabled`. Send the reviewed revision with edits, batches, archive selections, pack configuration and publication. On HTTP 412 reload and ask the operator to review the changes. A batch checks the whole selection first and returns an outcome for each attempted item.
- Send files as repeated multipart `upload` fields. A failed installation rolls back the whole upload. For supported bundles, use `?inspect=true` and apply or discard the preview on the same node. Replacements must be explicit. If a 7D2D upload and an installed folder have different game IDs, remove the old mod first.
- Resume an archive with the original selection and revision, `Range` and the original ETag in `If-Range`. The original owner can finish a retained download after a mod is blocked, provided they still have download access.
- Use `GET /list` for formatted mod lists and `GET /pack` for release notes and published file previews.
- The table shows effective pack eligibility. Properties retains each saved policy even while a mod is disabled. Use `can_change_pack_inclusion` to gate inclusion changes. Save client-pack settings with `PUT /pack`. Visitors can download raw mods and published client packs. Server and admin packs require sudo. Downloading never publishes.
- Publication covers every eligible mod, including optional files, alternative groups and their default selections. Republish existing packs with choices once after the upgrade. The publisher controls whether Minecraft packs may include `options.txt` and `servers.dat`. Players can omit either file. Files the publisher excludes stay out of downloads and previews.

The first local scan assigns IDs to existing JSONL records. An external rename preserves an installation only when a stored game ID matches exactly one old and one new entry in that scan. Operator names, descriptions, classification and links are shared within the game on one node. Stop every instance using the mod before changing its type or download block. Notes, placement and client-pack choices stay with each installation.

### Client pack changelogs

Open **Client pack → Changelog and publication**. **Save draft** shares the manual notes with other admins. **Save configuration and draft** saves edited notes first, so the draft survives a failed configuration update. If another admin has saved changes, review their text and choose **Load shared draft** or **Keep my edits** before trying again. If the catalogue changes, you can still save your draft. Reopen the dialog to review the latest mods before publishing.

The preview shows the release notes for the saved configuration. **Include automatic changes** adds concise entries for mods and name lists. A release can contain just these entries. If the preview exceeds the limit, shorten the notes or turn off automatic changes for this publication. **Publish pack** saves your edits first. Failed publications retain the shared draft.

Admins share one manual draft per node and instance. Portal stores it under the existing session cache in `client_pack_drafts`. Draft edits do not change the pack or its catalogue revision.

- `GET /pack` returns the draft to admins only. A null draft revision means no saved notes. Saving an empty draft creates a revision.
- `PUT /pack/draft` accepts the last draft revision and the manual changelog. Keep the returned revision for the next save or publish. Both operations return HTTP 409 with the current draft in `detail` if the draft changed. A string in `detail` explains a pack error.
- `POST /pack/preview` takes the catalogue revision, manual changelog and `include_automatic`. The node compares the default selection with the last published snapshot and merges changed name lists. Disabled, unchanged and unavailable states stay separate from the text.
- `POST /publish` takes the catalogue revision, draft revision and `include_automatic`. Portal reads the reviewed draft. The node recomputes the notes from the publication snapshots and requires a non-empty result within `changelog_limit`. Only a successful publication clears the matching draft. A later edit survives.

### Garry's Mod Workshop

In **Mods**, the Workshop header links to the collection and counts mounted items and required downloads separately. Sudo users can **Set collection** by ID or Steam link and toggle **Auto-update on start**. Both settings apply on the next server start. **Edit collection → Clear → Disable collection** keeps the client download list intact.

Use **Add item** to require a download by ID or link. **Client IDs** edits the full ordered list, including required collection items. Paste IDs separated by commas, spaces or line breaks and review the counts before saving. Expand a mounted item to change its **Player requirement**. **Select page** and **Remove** apply only to client-only items. During a Steam outage, the warning stays visible and saved IDs remain editable.

#### API

Use the existing Mods catalogue and event stream. The Steam Workshop source includes `workshop` even before a collection is configured. Show its `collection_id`, optional `collection_title`, `auto_update`, `server_mounted_count` and ordered `client_content_ids`. Treat IDs as strings. The client count is the length of that list. A mounted item can also be required for clients.

Gate source edits on `can_manage_workshop` (sudo). Send the current `revision` and exactly one change to `PUT /workshop`.

| Field                | Effect                                                                  |
| -------------------- | ----------------------------------------------------------------------- |
| `collection_id`      | Select a collection by ID or Steam link. Send `null` to disable it.     |
| `auto_update`        | Set the boolean launch flag for the next server start.                  |
| `item_reference`     | Add one client download by ID or Steam link.                            |
| `client_content_ids` | Replace the ordered list with unique item IDs. An empty list clears it. |

Use `PUT /edit` with `update_client_required` for mounted rows. Use `POST /batch` with `delete` for client-only rows. A batch removes the selected client entries in one save. These operations update the local download manifest without changing the Steam collection. The collection root cannot be a client download.

On success, show the returned message and use the next catalogue snapshot. HTTP 412 means the reviewed catalogue changed. Reload before retrying. Writes work offline. Keep explicit client IDs editable during an outage, show the source warning, and only display cached membership for the selected collection. Manual refresh uses `POST /sources/steam_workshop/refresh` and leaves the manifest untouched.

### Minecraft launcher metadata

Open **Properties → Launcher metadata** on an editable local mod. Both tabs share the same draft and Save button. **Detect** fills gaps. **Find pages** and **Match files** let you review projects and releases separately. **Set file** accepts a release URL or CurseForge IDs. Preview manual entries before saving. **Clear** removes a provider's file metadata on save. **Reset files** drops the pending file changes and keeps the editable page links.

Use **Launcher metadata** in the Mods toolbar to scan all eligible files, or select mods first to limit the scan. Exact matches start selected. Filtering and paging preserve the selection. Check each proposed type change separately. Closing the dialog leaves the job running. Reopen it to see the latest result or cancel a job. A previous scan can cover more than your current selection.

Provider warnings appear in a toast. Expand the affected provider in the review to see the details again. The dashboard announces a job outcome once when it sees the job finish. Reopening a completed job shows the result without repeating the toast. **Retry** is available for reading saved links and checking job status. Validation and expired reviews stay beside the controls.

The [metadata API](../apps/_launcher_models.py) uses same-origin POST requests under `/mods/minecraft/metadata`. It requires the instance's Properties permission (sudo). The node keeps provider credentials, download URLs and file hashes private.

- Send `id` and `revision` to `/preview`. Use `inspect` for saved links and CurseForge availability, `pages` to search for missing projects, `files` to match releases from project pages, or `fetch` to resolve file links or refresh saved ones. The default `detect` combines these steps to fill gaps. Limit lookup to specific `providers` or supply draft `mod_pages`. Without a CurseForge key, an explicit project and file ID pair can still be saved unverified.
- Show candidates, match reasons and `provider_errors` alongside the proposed links. Multiple confident project matches, possible matches alone, multiple releases and filename-only matches require a choice. Failed providers retain saved metadata. Only `clear` removes a provider's metadata. Project links are edited separately.
- To change one provider in a pending preview, send its `base_preview_id` and the `providers` to update with `fetch` or `detect`. Omitted providers retain their reviewed files and clears without another lookup. The original expiry still applies. Without a base preview, omitted providers keep saved data.
- Save a changed preview using `launcher_preview_id` on the usual `update_properties` edit. The node rechecks the installation and applies the reviewed result without calling providers again. A preview is single-use, bound to the editor, instance, row and revision, and expires after 15 minutes. A type suggestion requires an explicit edit. The direct `launcher_urls` edit also reports partial failures in the result message.
- Start a bulk scan with `/discover`, the catalogue `revision` and optional `ids`. Omitting IDs scans eligible local files with missing metadata and skips directories. Poll `/job` with the returned `job_id` while visible. Send `{}` when reopening to resume the active or latest job. Any authorised editor on the instance can review, apply or cancel it. One bulk job runs per instance. The node retains up to 32 completed jobs per instance for one hour in memory. Restarting the node discards reviews and previews.
- Send the discovery's `job_id` as `discovery_id` to `/apply` with your current revision and selected exact-match `ids`. Include only explicitly approved suggestions marked `can_apply_type` in `type_ids`. The node fills missing data and rejects changed installations even with a fresh revision. Conflicting edits to shared settings must be resolved before applying a batch. On HTTP 412, reload and review again.
- Send `job_id` to `/cancel` and continue polling until the job finishes. During apply, `staged` counts prepared rows out of `total`. Only a successful result confirms saved changes. Failure or cancellation rolls back the entire selection, including file moves. Refresh the catalogue after completion.

### Factorio mod installation and updates

On the Mods tab, select **Install**. Enter one Mod Portal link or choose one or more ZIP files. Stop the server before uploading files. Select one ZIP per mod. You can cancel an upload before installation. The node checks dependencies across the whole selection. Review each install, update, replacement or downgrade before you select **Apply changes**. The node installs all selected files and any required downloads together.

For an installed mod, expand its row and select **Versions**. **Download** stays on the closed row. The drawer uses the same Release, Review and Result steps as the game update drawer.

Use **Check updates** for the catalogue, or select specific rows to check. Up to four checks can run concurrently. The tab that starts the check shows each mod in request order for at least 100 ms. If the checks finish first, the tab finishes displaying the names before it shows the results. Other sessions show the active mod reported by the node.

A toast shows the totals for the latest check. Checking selected mods keeps the results for other rows. Select **Needs review** in the mod filter to show updates, dependency changes, blocked changes and failed checks. Expand a row to read any warnings and request a new preview. A new catalogue revision clears the results.

Yukibot is independent of Wube Software. Wube does not endorse it. To follow the [Factorio HTTP API usage guidelines](https://wiki.factorio.com/Factorio_HTTP_API_usage_guidelines), each process spaces Mod Portal requests at least 500 ms apart, including metadata lookups and download starts. HTTP 429 and 503 responses pause new requests for 30 seconds. Repeated failures double the pause up to five minutes. A longer `Retry-After` takes precedence. The node caches public release metadata for up to 60 seconds and checks local files and permissions again for each preview.

Use the [Mods API](../web_api/mod_routes.py) with User access. All paths below are relative to `/api/workspace/{node_name}/{app_name}/mods`. Send the catalogue `revision` with each Factorio request. Portal downloads require a Factorio username and token in `server-settings.json` on the node.

1. Show **Install** when `can_use_mod_portal` is true, even for an empty catalogue. For a link, set `target` to `{"url":"https://mods.factorio.com/mod/example"}`. For an installed mod, send `{"id":"<catalogue row ID>"}`. Use only rows that allow `check_update`.
2. For a link or installed mod, send `POST /factorio/versions` to list compatible releases. Never preselect a downgrade. For ZIP files, send one multipart `POST /upload?inspect=true` and set `target` to `{"upload_id":"<returned ID>"}`. Reuse this ID for dependency edits. Discard unused files with `POST /upload/{upload_id}/discard`.
3. Send `POST /factorio/preview` with the target. For a Portal release, omit `version` to select the highest compatible version or specify the exact release to downgrade. For ZIP files, omit `version`. Each file specifies its own version. The node never downgrades dependencies automatically.
4. Show `plan.root`, `plan.additional_roots`, `plan.dependencies` and each `required_by` constraint. The node keeps enabled dependencies that meet all requirements and checks their installed dependencies. Disabled dependencies stay disabled. The node checks [optional version constraints and conflicts](https://lua-api.factorio.com/latest/auxiliary/mod-structure.html#Dependency) against the proposed releases. It does not install optional mods. A coremod replacement requires Sudo access, including a replacement in the dependency list.
5. To skip a required dependency, request a new preview with its Factorio ID in `skip`. Keep the selected Portal release in `version` when you edit the dependencies. Set `prune_skips` to true to remove skips that no longer apply. Use the returned plan for the next edit. Never skip a selected mod. The node cannot verify substitutes.
6. Show `plan.warning`. Ask the operator to confirm skipped dependencies and new conflicts separately. Each entry in `plan.conflicts` identifies the changed mod and a requirement that the change would break for another enabled mod. Existing conflicts do not require confirmation. Clear both confirmations after each change to the selection.
7. If `preview_id` is null, disable Apply. Show `plan.blocked` if present. Stop the server and request a new preview before making changes.
8. Send `POST /factorio/apply` with the reviewed `revision` and `preview_id`. Set `acknowledge_skipped` and `acknowledge_conflicts` to true only for the warnings the operator confirmed. The node checks both before downloading. A preview is valid for one operator and instance for up to 15 minutes. Request a new preview after a failed installation or HTTP 412.

For individual and bulk checks, send `POST /batch` with `action: "check_update"` and the row IDs. Results follow the request order. Inspect each successful `update` plan for blocked changes, conflicts and missing dependencies, even if the root mod is current. Checks can run while the server is active. They do not authorise an installation.

## Switches and selection rows

Choose the control by what the user decides. A stored boolean can represent either an on/off setting or two modes.

- **On or off** — Use [EdgeLatch](src/lib/EdgeLatch.svelte) with `bind:checked` and a stable, affirmative label such as **Remember me**. A tick means on and a cross means off. Press **Space** to toggle it.
- **Two or three named modes** — Use [ChoiceLatch](src/lib/ChoiceLatch.svelte). Click or tap anywhere to cycle through the options and wrap to the first. Drag to a segment or use the arrow keys to select a mode directly. The native radio buttons share one tab stop.
- **Four or more options** — Use a dropdown. Also use a dropdown if the labels cannot fit side by side at the smallest supported width.

Pass a fixed tuple of labels in `options`. With two choices, bind `checked` to a boolean. The left option maps to `false` and the right to `true`. With three choices, bind `value` to one of the three labels, as in [Map labels](src/map/MapPanel.svelte). The keystone uses the accent colour by default. Pass one CSS colour per option in `keystones` for a live drag preview, as in [Home Stop colour](src/Settings.svelte).

For a compact grid like [Pinned Actions](src/lib/PinnedActions.svelte), pass a `summary` snippet to show the current choice and a tuple of `markers` to put a state icon in the notch. Keep the option labels for the native radios. The preview uses the draft pins. After saving, the header reads `icon_only` from each authorised pinned utility.

For a toolbar toggle, put [ToggleRail](src/lib/ToggleRail.svelte) directly inside the existing button. Pass the same boolean to the rail’s `checked` prop and the button’s `aria-pressed` attribute. For `role="switch"`, use `aria-checked`. Keep the action in the button’s click handler. A drag that changes the value uses the same handler once. Custom checkbox layouts can put `<ToggleRail {checked} />` after the input inside `<label class="latch">`.

The Recess design shares the slider’s 10px rail height and uses 3px diagonal dividers. Override `--toggle-rail-height`, `--toggle-accent` or `--toggle-inactive` on a container. A pixel cat has a 1.5% chance of appearing on each toggle interaction that changes the selection. The [Factorio generation editor](src/lib/workspace/generation/Generation.svelte) keeps its native amber checkboxes.

Use a native checkbox and [SelectionLabel](src/lib/SelectionLabel.svelte) together inside `<label class="selection-row">` for selectable rows. The shared styles handle focus, disabled and checked states, and hide the native box when the checkmark is present. Pass the main label as `text` and optional details as children. Keep independent actions outside the label, as in [Server logs](src/lib/workspace/LogsDrawer.svelte).

## Game settings

[Settings](src/lib/workspace/AppSettings.svelte) shows saved values alongside editable drafts. Search by label, key, group, source or description. **By group** shows a heading for each topic when results span multiple groups, repeating the heading at the top of a new page. Searching ranks exact key matches first and hides headings. You can also sort by name or source.

**Source** selects the base game or a mod. **Settings group** filters by topic across the selected sources. Changing source keeps the chosen group if it still applies and otherwise clears it. Each dropdown appears only when there are multiple choices.

The table starts with 32 rows per page. Set the account default in Settings → Appearance or change the row count for the current workspace in the table footer. Changing the row count keeps the first setting from the previous page in view. Switching pages and tabs preserves edits in memory.

The table sets `--control-height` to 36px for wide layouts with a fine pointer and 44px for touch or stacked layouts. At a table width of 640px or less, the setting and draft stack into an 88px row. These minimum heights exclude the divider. [SettingRow](src/lib/workspace/SettingRow.svelte) lets wrapping content size the row even offscreen so jumps land on the requested setting.

The shared [Slider](src/lib/Slider.svelte) uses a 10px rail along the bottom edge. Preset names and time conversions sit above the rail and leave the full track available for dragging. The accent fades upwards and out past each grip. The chat preview width, network timeline and optional colour opacity control use the same component.

The colour picker's hue slider uses the `spectrum` variant. Its 12px rail shows the full spectrum. The grip window and radial glow show the selected hue even at zero saturation or brightness. Changing opacity preserves the hue, including the distinction between 0° and 360°.

Override `--slider-grip-width`, `--slider-rail-height` and `--slider-borders` on a containing element to fit the layout. The pointer follows the rendered grip width. Use `--slider-fill-strength` and `--slider-fade-height` for both styles, `--slider-fade-outset` for Wide fade and `--slider-glow-radius` for Local glow.

The Portal requests settings directly from the node, which checks the instance ID and settings access. Search, filtering and paging use the returned snapshot. **Player Access**, **Spawn Abundance** and **ComputerCraft HTTP rules** each open in a dedicated editor. Select **All settings** to return to the table. Your filters, page and unsaved edits stay in place. **Save** applies the full Settings draft. The browser loads each editor on first use, including when you select **Review invalid settings**.

Click the setting name, an ordinary saved value or space around the controls to open details. **Reset to** stages the adapter default as a draft. The row’s Undo restores the value from before local edits. The connected cells along the bottom show the key, group, source, edit permission and when the change applies. Hover, focus or tap a cell for its label.

Adapters set `privacy=Privacy.hidden(Power_Level.admin)` for values such as the Factorio username or `privacy=Privacy.secret(Power_Level.user)` for a join password. The level controls reveal access independently of editing. **Saved** shows two groups of four decorative glyphs for hidden values and **REDACTED** for secrets. Hover or focus shows the tracking frame. Reduced motion disables scanning.

Under **Settings → Appearance → Hidden value style**, each account can preview and save **Single Stroke**, **Spliced Type** or **Segments** (the default). The glyphs are independent of the saved value and its length. Each scan changes one glyph per group, visiting every position over four scans.

Activate the mask or eye to request the saved value. The node checks reveal access and the settings revision against one snapshot. Pending edits stay separate. The value disappears after five seconds, on Escape, when focus leaves the control or when you switch tabs.

Settings list and edit responses omit `revealed_value_text`, including on the node and browser proxy. Direct node clients can POST the setting `key` and list `revision` to `/apps/{app_name}/settings/reveal` under the node API prefix with the settings read scope and an authorised actor. The response contains `app_name`, `key`, `revision` and `value`.

Adapters can set `source_label` on a scalar or structured field independently of its group. The default is **Base game**. For example, **Spawning** brings together the base game’s population limits, Undead Legacy’s Heat Map Screamers and Spawn Abundance rules. The node supplies `default_input_value` for editable, non-sensitive scalar settings with visible values. The table only offers Reset when it has a valid default for the entire control.

**Changed** shows local edits and your pending node settings. **Discard** only removes browser edits. **Save all** also writes your existing pending changes on the node. **Reload** reads from disk and clears both sets of changes after confirmation. A stale revision blocks writes. **Discard & load latest** fetches current values without reloading the node from disk.

Numeric inputs have a companion slider. Focusing a slider preserves the exact value.

- **Presets** follow the adapter’s order. Strict presets accept only listed values. Other presets allow custom values within the declared limits. From a custom value, press **Right** or **Up** for the next higher preset. Press **Left** or **Down** for the next lower preset. If there is no preset in that direction, the value stays the same.
- **Bounds** and step determine the available positions on other sliders. If a bound is missing, enter the exact value. A decimal field with an exclusive bound also needs a step or precision to define a valid endpoint.
- **Ranges** use two grips on one track. Drag one grip past the other to move both. Reverse direction to move only the grip you hold. When you type a value, each keystroke uses the range from the start of the edit. This prevents partial numbers from permanently moving the other endpoint.

Set `input_unit` on the adapter to show units in **Saved**. The numeric input accepts plain numbers. A validation error briefly shakes the field and opens a message beside it without resizing the row. Reduced motion disables the animation. Escape dismisses the message. Hover over the field or focus it again to see the error.

Long choice lists support search by label or raw value. Use `ChoiceSpec.discovered` for installed maps and saves. It disambiguates labels that match another label or stored value. Hidden values stay unchanged unless you enter a replacement or select **Clear on save**.

File-backed settings apply on restart by default. Adapters override that timing for live changes and settings used only to generate new worlds. Live changes depend on a running, reachable game. Timing describes the game's behaviour and never triggers a restart.

Use [SettingHints](../apps/_setting_metadata.py) on a scalar spec or pass the same fields in the `x-settings` JSON Schema extension for a structured value. `step` is a positive decimal string and follows JSON Schema `multipleOf`, measured from zero. `precision` limits decimal places in the parsed number. Named `special_values` map numeric strings to labels and bypass range, step and precision checks. They supply their own scalar choices and require distinct labels without surrounding whitespace. An optional `editor` name suggests presentation. For example, `duration` adds a readable conversion for integer seconds or minutes. Unknown names keep the ordinary controls for that shape.

In Discord, open `/app manage`, select an app and choose **Settings in Portal**. The link opens that instance's workspace. The Portal checks your access before showing the editor.

Recent inputs belong to each user and instance while the node keeps the instance loaded. Sensitive and hidden fields never record recent inputs or include values in confirmations.

Adapters declare which selector values activate a field in `conditions`. Inactive fields stay visible with a reason. Switching away from a fresh world discards only the local edits that no longer apply. Minecraft accepts nested world folders inside the instance. Changing **Level Name** preserves ComputerCraft edits and blocks a mixed save. Undo the level change or discard the conflicting edits to continue. For visible, non-sensitive pending fields, the node sends the loaded input separately from the pending value. When a fresh-world field becomes editable again, it starts from the loaded value. Fields in a shared `swap_group` exchange choices, even across search results.

The versioned `structured` section carries typed values alongside the original scalar settings. A save sends only edited keys. An empty string, an explicit null and an unset field are distinct. Use `x-null-label` to name the null option, such as **Inherit**. The [recursive editor](src/lib/workspace/StructuredInput.svelte) handles objects, lists, fixed-length tuples, maps and variants with distinct required string tags. Switching variants keeps compatible shared fields. Unknown shapes and ambiguous or unrecognised variants remain read-only. Use strings for large identifiers. The node validates each edit against its projected schema, including map keys, required fields, choices and uniqueness. Use `x-preserve` for non-secret row metadata that needs validation without an editor control. Compatible metadata follows the row when switching variants. Use `x-keep-on-omit` on an optional, nullable member when omission retains the saved value. The editor then offers an explicit null to clear it and hides **Unset**. The adapter checks game-specific constraints on the combined draft and writes it in one transaction.

7 Days to Die uses vanilla or Undead Legacy slider presets for the installed profile. Reserved Slots follows Max Players, including unsaved edits. Changing either count requires Reserved Slots to be at or below Max Players. Existing mismatches still allow unrelated edits. Admin Slots remain additional.

Satisfactory stores autosave intervals in seconds. Zero disables automatic saves. Advanced settings stay read-only until the save reports Creative Mode enabled. **Creative Mode permanently disables achievements for that save.** If you enable it in-game, use **Reload** on the running server to refresh Settings.

Yukibot sends only the advanced rules you edit. Offline edits are queued for startup. Before sending any rules, Yukibot checks Creative Mode on the live save and uses the key format the server returns. On 1.2.6 the server can ignore a reset to phase 0 or switching No Power off. Yukibot keeps the values the server reports and logs a warning.

For vanilla and managed Undead Legacy, select **Spawning → Spawn Abundance → Edit spawn rules**. Choose a scope and edit **Entities** or **Families**. Use **Rule matrix** to compare a spawner with its group, biome and global settings. Select a cell to edit the rule. If the replacement group has no eligible members, the editor marks the affected scope. Changes to the installed spawn XML invalidate the revision. See [Spawn Abundance](../apps/sevendays/spawn_abundance.md) for weights and replacements.

**Minecraft → Server & Access → Player Access** shows the whitelist, player bans and operators. Admins can select **View players**. Sudo and Root can select **Manage players** and change **Whitelist** and **Enforce Whitelist**. Player lists are read-only when `online-mode=false`.

**All players** includes cached profiles, known connected players and entries in the three lists. Search by name or UUID. To add a player or update a renamed account, select **Add player**, enter the current Minecraft username and select **Verify name**. Check the UUID, select the access you want, then save Settings. New bans are permanent. The reason is optional. A ban does not change whitelist or operator access.

While stopped, the node saves the changed lists with the other settings, even before first start. While running, Minecraft applies bans first and pardons last. Review any disconnection warning before you confirm. If a command fails, earlier changes stay in effect. Check the remaining edits before saving again. If a different ban is active, select **Undo ban edit** to keep it. Use **Console** for immediate actions.

**7 Days to Die → Server & Access → Player Access** manages the whitelist, timed bans and admins for all saves on the instance. Admins can select **View players**. Sudo and Root can select **Manage players** to edit the lists. If the admin file is missing, start the server and reload Settings.

Search by name or ID. To add a player, enter a 17-digit Steam ID or a 32-character EOS ID. The `Steam_` and `EOS_` prefixes are optional. Check the ID before you save. Yukibot checks the format only. Each ID has separate access, even when both IDs belong to the same player. Group rules, other platforms and command permissions stay in the file.

- Adding the first whitelist entry restricts joining. Removing the last entry reopens joining. A warning replaces the counts until you save or undo the change.
- Bans default to one day. Set a duration and an optional reason. The expiry uses server time.
- Use the slider or enter an exact admin level. Level **0** gives full access. Level **1000** gives standard player access.

Select **Save** to apply your edits. On a stopped server, Yukibot updates the admin file with the other settings. On a running server, review any disconnection warning. Yukibot checks each command against the saved file. If a command fails or a rule changes during the save, review the remaining edits before you save again.

If a migration was interrupted, open **Migrate player profiles** to recover the files. Then reload Settings.

Player Access and profile migration use `AdminFileName` in `serverconfig.xml`. Use an XML filename in the server’s `Saves` folder. The default is `serveradmin.xml`. If you change the filename while the server runs, restart it to use the new file.

**ComputerCraft → HTTP rules** uses the generic ordered list editor. Users with sudo access can add, remove and move rules in the current world. Earlier matches take priority. Clearing the port selects **Any** and removes the saved port restriction and **Inherit** leaves the action to subsequent matches. New rows start at **deny**. Other rule options move with their original TOML table. Save a world change and reload settings before editing its rules.

Clearing the list writes a single `*` deny rule with a Yukibot marker on its action. The editor shows **No rules · All destinations denied** only for an empty list or that exact placeholder. If the marker is removed, the rule becomes visible. Adding the first rule replaces the placeholder. The HTTP Enabled switch stays independent.

A rejected save keeps the draft. **Review invalid settings** clears filters that hide errors and opens the relevant page and editor and focuses the first invalid control. The node returns validation issues with a message and a location. Scalar paths start with `["values", key]`. Structured paths start with `["structured", "changes", key, "value"]`, followed by property names and zero-based list or tuple indices. A dotted key occupies one segment. Related fields can share a message. The next edit clears these snapshot-specific errors and the next save checks the full draft again.

The Portal and node must both support the revision-checked settings endpoint. The revision covers loaded values, available choices and your pending changes. The node checks related fields together after applying swaps and forced values to a private draft. The save bar names fields the node adjusted. Rejected edits never enter the node's pending settings or recent inputs.

If a settings file changes outside Yukibot, **Save** keeps your edits and asks you to **Reload** from disk. Copy any changes you want to keep before reloading. A file rewritten with identical contents does not require a reload.

Adapters implement `_load()` and commit through `_write_settings_files()`. Include every file rewritten from loaded values in `scalar_files`. For files merged at save time, validate the values being replaced against their loaded versions and leave unrelated entries untouched.

### Conditional object fields

Add `x-conditions` to an object's JSON Schema or its Pydantic `json_schema_extra`. Each key names a property in that object. Its rule compares one independent scalar sibling with one or more typed values.

```json
{
  "type": "object",
  "properties": {
    "mode": { "type": "string", "enum": ["automatic", "manual", "shared"] },
    "count": { "type": "integer", "minimum": 1 }
  },
  "required": ["mode", "count"],
  "x-conditions": {
    "count": { "source": "mode", "values": ["manual", "shared"] }
  }
}
```

The editor reads `shape.conditions` separately for each object, including rows and variant branches. Here, changing to **automatic** removes `count` from the draft. Changing back initializes it to 1. Moving between **manual** and **shared** keeps the current count. Optional properties stay absent until set.

An omitted selector never matches. Explicit `null` matches only a listed `null` on a nullable selector. Booleans, numbers and strings are distinct. Selectors must be editable, unconditional siblings. Targets cannot use `x-preserve` or `x-keep-on-omit`. The node rejects submitted inactive properties and requires active properties listed in `required`. Adapters should accept omission of inactive properties when validating and writing the resulting object. Incompatible stored layouts stay read-only.

### Dynamic references

Use `SettingHints.for_reference("items")` on a string spec for an exact ID or `SettingHints.for_reference("players", strict=False)` for suggestions. The latter still applies the field's ordinary constraints. Structured strings use the same `reference` metadata, including list elements, tuple positions and map keys.

```python
from typing import Annotated

from pydantic import BaseModel, Field

ItemId = Annotated[str, Field(json_schema_extra={"x-settings": {"reference": {"source": "items"}}})]


class Rewards(BaseModel):
    counts: dict[ItemId, int]
```

Read `hints.reference` on a scalar or `reference` on a nested shape. Send the owning setting key and the declared source to `POST /api/workspace/{node_name}/{app_name}/settings/references`. The node checks the field's edit permission. Registering a source alone gives no browsing access. A request for Minecraft worlds looks like this.

```json
{ "key": "level-name", "source": "worlds", "search": "sky", "offset": 0, "limit": 25 }
```

Search matches part of the label or ID without regard to case. The response holds `choices` with `label` and `raw_value`, plus `has_more`. Reference fields use the raw ID for both `current_input_value` and submission. Advance the offset by the number returned. The default limit is 25 and the maximum is 100. Each request reads the current catalogue, so restart pagination after a change.

| Adapter                          | Source              | Contents                                                                            |
| -------------------------------- | ------------------- | ----------------------------------------------------------------------------------- |
| BeamMP                           | `maps`              | Built-in levels and maps from client ZIPs                                           |
| Factorio and 7 Days to Die       | `saves`             | Existing save selectors, including fresh-world actions                              |
| Garry's Mod                      | `maps`, `gamemodes` | Loose BSP files and gamemode folders. Workshop names can still be entered manually. |
| Minecraft                        | `worlds`, `items`   | Top-level folders with `level.dat` and the KubeJS item registry                     |
| 7 Days to Die                    | `items`, `factions` | Base definitions in `Data/Config/items.xml` and `npc.xml` before mod patches        |
| Apps with the corresponding data | `mods`, `players`   | Source-qualified managed mod IDs and connected player names                         |

To add a source, call `settings.register_reference_source("vehicles", provider)` on the instance's `App_Settings`. The provider returns an ordered mapping of exact string IDs to display labels. Use `file_reference_source` for an index that refreshes when its file changes.

For inline map and save choices, pass `discover_choices` to `StringSettingSpec`. It returns a `ChoiceSpec` with the same strictness as the field. Search runs discovery on a worker, so the callback must leave live settings and conditions untouched. The next settings snapshot refreshes the editor's choices and includes them in its revision. A field's inline choices take precedence over a provider with the same source name.

On-demand catalogues stay out of the settings response and revision. The node checks changed strict IDs and pending values against current data before writing. Unchanged IDs at the same location survive removal from the catalogue. Moving a list entry to a new index or switching variant counts as an edit. An unavailable catalogue blocks strict edits and leaves unrelated settings usable.

### Numeric ranges

Declare a fixed pair with [`MinMax`](../apps/_structured_settings.py). It projects to a two-position tuple with `x-range: true`. Constraints on the inner type apply to both endpoints. An ordinary two-number tuple keeps independent positions.

```python
from typing import Annotated

from pydantic import BaseModel, Field

from apps._structured_settings import MinMax


class Encounter(BaseModel):
    count: MinMax[Annotated[int, Field(ge=2, le=64)]]
    delay: MinMax[Annotated[float, Field(ge=0, multiple_of=0.5)]] = Field(
        json_schema_extra={"x-unit": "seconds"},
    )
```

Editing **Minimum** above **Maximum** moves the maximum up to match. Lowering the maximum past the minimum does the reverse. Equal endpoints give a fixed value. The node rejects reversed pairs submitted directly and identifies the maximum in the error path.

For integer settings capped by another visible integer, set `SettingHints(max_value_key="…")` on the dependent field. The editor uses the source's current draft to limit presets and exact input. The node checks the final values together.

For existing integer settings stored as a base plus a random extra, set `SettingHints(random_extra_key="…")` on the base. Both settings need exact integer input, matching groups, units, edit permissions and activation conditions. The extra starts at zero. The editor uses the base limits for both endpoints and validates the difference against the extra setting. If the base has no upper limit and both fields have presets, the track ends at the sum of the largest presets. Exact values can still exceed that endpoint. The adapter enforces any combined limit when validating the full draft.

The [Undead Legacy settings](../apps/sevendays/overhaul_settings.py) pair wandering horde size and frequency this way. A range of 5–15 previews a base of 5 and an extra of 10. Changing the minimum to 8 saves 8 and 7. Search finds either key, Undo restores both values and the API still accepts the original scalar keys.

### Fixed-length tuples

Fixed-length tuples travel as JSON arrays. Specify each position with `tuple[float, float, float]` or use a `NamedTuple` for labels. Each position keeps its own schema, including nested values and nullability. Mark the entire tuple optional to allow unsetting it. A tuple with the wrong length stays read-only. Variable-length `tuple[T, ...]` values remain lists.

To opt into a preview swatch, set `x-settings.editor` to `colour` on a three- or four-channel tuple in RGB or RGBA order. The swatch scales each channel using its declared bounds. Both the editor and the node enforce strict limits such as `gt` and `lt`. Missing bounds or invalid channels hide the preview. Editing and saving always use the original units. For example, this marker pairs XYZ coordinates with byte RGB and fractional alpha.

```python
from typing import Annotated, NamedTuple

from pydantic import BaseModel, Field


class Coordinates(NamedTuple):
    x: float
    y: float
    z: float


Byte = Annotated[int, Field(ge=0, le=255)]
Alpha = Annotated[float, Field(ge=0, le=1)]


class Marker(BaseModel):
    position: Coordinates
    tint: tuple[Byte, Byte, Byte, Alpha] = Field(json_schema_extra={"x-settings": {"editor": "colour"}})
```

Pass `Marker.model_json_schema()` to `project_setting_schema` and `marker.model_dump(mode="json")` as the field value. A position's JSON Schema `title` overrides the default channel name or item number. Use `Field(title="…")` on a position to customise it.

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

## Game update

On supported instances, Sudo and Root can open **Update** beside the version or **Game update** in Properties. A `?tab=update` link opens the same [drawer](src/lib/workspace/update/UpdateDrawer.svelte). Returning to Properties preserves its draft.

Opening the drawer uses the node’s three-hour release cache. Refresh uses a 15-minute window. Checked shows when the publisher last responded successfully. Progress reads stay local to the node. Review compares installed and saved values with the proposed release. Verify always targets the installed branch. A changed revision requires a fresh review. The [node](../README.md#game-update-api) owns the operation and decides whether launch is blocked after a failed installation.

The [workspace session](src/lib/workspace/update/session.svelte.ts) uses shared progress and sends one completion toast for each observed result. With a live progress stream it polls private output only while the log is expanded. **View result** opens the latest attempt when the drawer was closed. Opening a past attempt does not repeat the notification.

## Properties

Admins see only **Artwork** in the drawer. Sudo and Root also have the full settings and instance controls. The workspace checks these permissions separately and only requests the Properties API when settings are available.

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

The [YKArt v1 guide](../resources/artwork/apps/README.md) covers the package, SVG channels, image importer and per-instance API. The frontend build exports static WebP fallbacks and focal positions from the bundled packages. [artwork.ts](src/lib/workspace/artwork.ts) tries `scope/install_profile`, then `scope`, then a subtle instance-colour gradient.

Home cards show the instance icon. The workspace header shows both the icon and banner. The browser loads only active overrides. Missing or failed images fall back to the bundled defaults. Standalone images use centred focus. Packaged banners keep the author's focus for cover alignment.

**Properties → Artwork** opens the [artwork manager](src/lib/workspace/Artwork.svelte) in a new tab at `/mod-web/nodes/{node_name}/artwork/{app_name}` so the workspace keeps its drafts. Admins and higher can replace or reset each slot independently and bind banner channels to live signals. Each write checks the slot revision. Changes from other Admins refresh idle slots. If you have a draft, the manager keeps it visible and blocks saving until you discard and reload. A signal change refreshes just the preview.

The browser checks the upload limit from [the generated import rules](src/generated/artwork-import.json). The node validates dimensions after EXIF orientation. The standalone editor will own cropping, resizing and focal-point selection. Canvas and layer credits are plain metadata. Never request their URLs.

The header and preview share [Banner.svelte](src/lib/workspace/Banner.svelte). The [client renderer](../resources/artwork/apps/README.md#client-side-rendering) caches layers by digest and applies resolved opacity values from the workspace stream. The node distinguishes an unknown player count from zero. Set `--artwork-fade` to customise the transition duration.

### Future artwork ideas

- **7 Days concept.** Darken the sky at dusk, light windows as players join and turn the moon red when the game reports a blood moon. Keep a static option and text warnings.
- **Colour and blending.** Extend opacity channels with colour controls and blend modes for fog, dusk and lights. Keep text and controls outside the blend group.
- **Standalone authoring tool.** Explore mapping SVG colours or regions to channels, grouping shades, arranging raster layers and previewing states and crops. Export a portable canvas with its credits and named channels.

## Ideas to revisit

- **Atlas.** Reserve map-driven artwork for adapters with meaningful world data and appropriate map access. An image and coordinates alone are insufficient. Explore cached world views independently of the optional desktop side navigation.
- **Instance switcher.** Use the app icon to open accessible instances with their current status.
- **Personal navigation.** Let users pin or reorder their own tabs. On small screens, keep an all-sections menu next to the scrolling tabs.
- **Blocked starts.** Surface a safe explanation from the admission check, such as a port conflict or insufficient points. The shell currently receives only the blocked state.
