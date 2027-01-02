This is a complete rewrite started by my lifelong companion NaiTechie a.k.a AiviA, and completed by myself, APasz, upon her passing.
Yukibot started out as a way for her to connect with her most cherished people. It became the catalyst for me teaching her the ways of Python and Discord bots

She posted V1 to Github here, https://github.com/Naitechie/Yukibot

## Development

This project now uses [`uv`](https://docs.astral.sh/uv/) for environment and dependency management.

### Setup

The lockfile expects [hikari_editor](https://github.com/APasz/hikari_editor) beside the Yukibot checkout. Clone it into `../hikari_editor` if it is missing.

```bash
cp env.example .env
uv sync --locked
```

`uv` will create `.venv` automatically. The project requires Python `3.14+`.
Set `BOT_PROFILE` in `.env` before running anything. Startup now fails if it is missing.
Set `YUKIBOT_ENV_FILE` in the process environment to select another dotenv file; an empty value disables dotenv loading. The dev launcher follows the same setting, with `--env-file` taking precedence. It merges its selected file once, then disables dotenv loading in its child processes so cleared settings stay cleared.

Importing `config` loads and validates environment settings without starting the process. `main.py` explicitly initialises public address discovery, directories, logging, and local user storage before loading application modules. Other entry points that run the application should call `runtime_startup.initialise_process()` before importing modules that capture runtime configuration. For compatibility, reading a public endpoint from `config` before startup resolves the runtime configuration on demand.
Import identity types from `identity` and authority operations from `authority_service`; they are no longer re-exported from `config`.

#### Windows development

Use PowerShell from the repository root. The Windows x64 setup was tested with Git, uv, Node.js 24 and pnpm 11. After installing the tools, reopen your terminal or VS Code so it picks up the updated PATH. uv selects Python 3.14 from `.python-version` and creates `.venv` without changing the system Python.

```powershell
if (-not (Test-Path -LiteralPath ..\hikari_editor)) {
    git clone https://github.com/APasz/hikari_editor.git ..\hikari_editor
}
uv sync --locked
pnpm --dir frontend install --frozen-lockfile
pnpm --dir frontend build
pnpm --dir frontend test
```

For local checks, create a git-ignored `.env` with the following values. The guild ID is a placeholder. Keep any existing `.env` and use `YUKIBOT_ENV_FILE` to select a separate file if needed. No Discord credentials are needed for these checks.

```dotenv
BOT_PROFILE=yuki
DISCORD_GUILD=123456789012345678
DIR_APP=dev_apps
DIR_TMP=tmp
DIR_OPT=opt
INDEV=true
PUBLIC_BASE_URL=http://127.0.0.1
MOD_WEB_BIND_HOST=127.0.0.1
NODE_API_BIND_HOST=127.0.0.1
```

```powershell
uv run --locked ruff check .
uv run --locked pytest -q checks/app_platform_check.py checks/main_check.py checks/reset_gcmds_check.py checks/config_startup_check.py
uv run --locked pytest -q checks/cache_safety_check.py checks/mod_web_auth_check.py checks/home_frontend_check.py
uv run --locked pytest -q checks/file_utils_check.py -k "atomic_write or access_rules or private_writes or unreadable_permissions"
uv run --locked pytest -q checks/config_check.py::ConfigLoggingTests checks/startup_logging_check.py checks/app_installer_check.py
uv run --locked pytest --collect-only -q
uv run --locked basedpyright --pythonplatform Windows --level error
```

The last command shows outstanding Windows issues. The default BasedPyright target is Linux. For browser checks, install headless Chromium with `uv run --locked playwright install --only-shell chromium`. Voice and music playback use `ffmpeg` on PATH.

### Platform compatibility

The bot and command reset modules can be imported for development without starting logging, looking up the public IP or loading the Discord name cache. Direct bot, Portal and command reset launches on Windows stop before reading application settings. Managed games declare platform support independently. Existing adapters default to Linux/x86_64. Factorio and BeamMP also support Linux/ARM64.

On Windows, private cache directories allow access only to the account running Yukibot, SYSTEM and local Administrators. Yukibot checks the directory owner and access rules before opening a private cache. The rules must cover new files and subdirectories. Yukibot rejects junctions, other reparse points and grants to other accounts.

If the session cache at `.cache/mod_web_sessions` is rejected, set `MOD_WEB_SESSION_CACHE_DIR` to a fresh directory under a trusted, private parent. Avoid junctions and symbolic links anywhere in the path. An environment variable such as `%LOCALAPPDATA%\Yukibot\sessions` is expanded before validation. Yukibot leaves the old permissions and data untouched. A fresh session cache requires users to sign in again.

The atomic file helpers in `_file.py` preserve an existing Windows file's access rules and inheritance setting. Replacing a file does not add grants from its current folder, even if it was moved there. Later folder permission changes still apply if the file had inheritance enabled. Private writes disable inheritance and restrict access to the same accounts as private cache directories. New ordinary files inherit their parent directory's permissions.

On Windows the current logs in `logs/` are hard links to the files in `logs/_user/`. Keep both directories on the same volume with hard link support. No symbolic link privilege is needed for logging.

Adapters declare a non-empty `frozenset[AppPlatform]` through `App.supported_platforms`. Each immutable platform pairs an `AppOperatingSystem` (`LINUX`, `WINDOWS`, `MACOS`) with an `AppArchitecture` (`X86_64`, `ARM64`). Explicit pairs prevent support for Linux/ARM64 and Windows/x86_64 from accidentally enabling Windows/ARM64. These are code declarations, not instance configuration overrides. For example, an adapter verified on Linux/x86_64 and Windows/x86_64 would declare:

```python
from apps._platform import AppArchitecture, AppOperatingSystem, AppPlatform, LINUX_X86_64

supported_platforms = frozenset({
    LINUX_X86_64,
    AppPlatform(AppOperatingSystem.WINDOWS, AppArchitecture.X86_64),
})
```

Checks use the game node's operating system and architecture. `AMD64`, `x64`, and `x86_64` normalise to `X86_64`; `aarch64` and `arm64` normalise to `ARM64`. Unknown systems and architectures fail explicitly, and emulation is not inferred. Unsupported scopes and installation recipes are omitted from discovery. Startup skips their existing instances with a notice and preserves their saved configuration, including enabled flags. Direct creation, loading, and launch attempts are also rejected before adapter construction or process launch.

BeamMP selects an official Linux build for the node’s architecture. It prefers a matching Debian or Ubuntu release, then an older build for the same distribution. Other Linux hosts can use a compatible build. Yukibot checks the file size and SHA-256 digest against the GitHub release data. It then runs `BeamMP-Server --version` in a temporary directory. If a library is missing or the version differs, the node stops the installation before registration.

Factorio derives its supported platforms, native download target, and executable path from one build table. Linux/ARM64 uses the official `linux-arm64` headless release and `bin/arm64/factorio`; Linux/x86_64 retains `linux64` and `bin/x64/factorio`. Server startup, fresh-world generation, updates, and verification use that same selection. Updates download the exact version reported by release metadata and check for the expected binary in staging before changing installed files. Native ARM64 execution still needs a host smoke test; the package layout has been checked against the official archive.

Frontend builds use `uv` to select Python, POSIX ownership imports are deferred until a game needs them, and the dev cluster checks process identity with `psutil`. Archive imports, exports, and Modrinth download metadata share Windows-safe name validation. Generated frontend contracts use consistent LF line endings.

Before removing the startup blocker, the remaining work includes:

- Replacing POSIX FIFO use in `cmd_music.py` for generated audio.
- Handling Windows Portal shutdown signals and dev-cluster process-tree termination.
- Providing platform-specific host reboot and updater behaviour. The updater currently assumes OpenSSH control sockets, optional `sshpass`, and POSIX remote commands; text sent to remote shells also needs explicit LF handling.
- Checking ZIP member names with Windows path separators and closing open files before moving or removing them.
- Handling symbolic links used by game adapters and file operations on Windows accounts without the symlink privilege.
- Verifying startup, shutdown, authentication, cache access, file operations and Portal browser tests on Windows. The locked Python installation, frontend build and Vitest suite have been exercised on Windows x64.

### Run

```bash
uv run python main.py
```

For a runtime-only installation, use `uv sync --locked --no-dev` and `uv run --locked --no-dev python main.py`. Portal and the node API share a Uvicorn runner. Launcher metadata, Minecraft pack exports, Factorio portal lookups and the API tests use `httpx2`.

### Svelte frontend

Home (`/`, also `/mod-web`), Monitoring (`/mod-web/nodes/{node_name}/system`), Sign-in (`/auth/signin`), Network (`/mod-web/network`), Profile (`/profile`), Users (`/users`), About (`/auth/about`), App Installer (`/app-installer`, also `/mod-web/app-installer`), Settings (`/mod-web/settings`), and Mirrors (`/mod-web/mirrors`) use standalone Svelte + TypeScript pages. Portal serves them through FastAPI and Uvicorn. Protected pages use the existing Discord session and ACL. Sign-in and About remain public.

Chat (`/mod-web/nodes/{node_name}/chat/{app_name}`) uses the same Svelte component in its popout and the app's Chat tab. Existing chat aliases redirect to the node-scoped address. The Portal checks the browser session and visitor access before reading or sending, and rechecks access throughout the live stream. Messages use the node relay, shared formatting rules and the account’s clock preference. Minecraft heads take priority over linked Discord avatars. If neither is available, game and system messages use the game icon. All other missing avatars use a cat paw. The chat-only popout fills the window and skips the transfer feed. Scroll back to pause auto-scroll and use **Jump to latest** to catch up. Right-click a message or open **⋮** to copy or reply. Chat pauses its stream when hidden and refreshes history on return. If the message you're replying to has left the room's history, Chat keeps your draft. Cancel the reply or choose another message before sending again.

The left rail shows where each message came from. Game is purple, Discord is blurple, web is teal and system is grey. Event badges distinguish joins, deaths, progression and other notices. Warnings and errors have a subtle background tint. Direct mentions and replies to you are highlighted in gold. Names use Discord role colours where available. Dark colours are brightened for readability and unlinked players get a consistent colour per identity.

Build first, then run `BOT_PROFILE=yuki YUKIBOT_CHAT_BROWSER=1 uv run pytest checks/chat_bridge_check.py checks/discord_relay_check.py checks/chat_frontend_check.py checks/chat_browser_check.py -q` for the relay, API and compiled-browser checks.

App pages (`/mod-web/nodes/{node_name}/mods/{app_name}`) use the standalone [Svelte workspace](frontend/APP_SHELL.md). Opening an app selects the first available tab, usually Mods. Visitors can open the [Mods table](frontend/APP_SHELL.md#mods), [Map](frontend/APP_SHELL.md#map), [Sandbox](frontend/APP_SHELL.md#7-days-to-die-sandbox) and Chat when the game supports them. [Names](frontend/APP_SHELL.md#names) supports Minecraft and 7 Days to Die name lists, including saved 7D2D downloads for visitors. At User level or higher, Console is available for every game. Supported games also offer Settings and a [Saves tab](frontend/APP_SHELL.md#saves) for downloads, reviewed imports and next-start selection. Satisfactory also offers a [shared Blueprints library](frontend/APP_SHELL.md#satisfactory-blueprints) with paired uploads and per-file delete permissions. The [Configs tab](frontend/APP_SHELL.md#configs) provides file browsing, editing and change review for users with read access to a config source. Switching tabs keeps drafts in memory and closes the hidden panel’s stream. Power controls, Properties and profile migration use the existing node permissions. Build first, then run `BOT_PROFILE=yuki YUKIBOT_BROWSER_CHECKS=1 uv run pytest checks/workspace_shell_check.py checks/app_settings_check.py checks/app_properties_ui_check.py checks/mod_workspace_check.py checks/saves_check.py checks/blueprints_check.py checks/names_workspace_check.py checks/name_mods_check.py checks/configs_check.py checks/workspace_browser_check.py -q` for API and browser coverage.

[Console](frontend/APP_SHELL.md#console) shows live output. Filter, pause, copy, download or pop out the feed. Games with console actions also show command controls and responses. Search **All actions** to pin shortcuts. **History** saves inputs in this browser per user and instance. Raw commands and Lua require confirmation every time and are excluded from saved history by default. They still appear in the in-memory feed and any download that includes them.

Sudo and root users can open **Logs** in Console to preview and download full [server logs](frontend/APP_SHELL.md#server-logs) for running or stopped instances. Yukibot compresses previous stdout and stderr captures at launch and keeps up to 14 days or 1 GiB of archived captures per instance by default. Game logs follow the game's own retention policy.

In **Settings → Appearance → App header**, choose **Auto** (default), **Library** or **Compact** for the account. Auto shrinks the illustrated header on scroll. Compact keeps the short header visible, and Library lets the banner scroll away. All three keep the tabs accessible. Select the live readings, node, version, resource points or relay for details. **Properties** opens beside the power controls and preserves the current tab and drafts. Old Properties links open the same drawer.

In **Properties**, link Startup CPU and Startup RAM independently to their running values. Use the link button or clear a startup field to inherit the running value. Matching positive values link on save. An explicit `0` stays independent. **Select all** and **Clear all** affect relay notices only. Select the unsaved count to review or undo individual changes. **Save** applies property edits. **Instance actions** operate separately. See the [app shell design notes](frontend/APP_SHELL.md) for artwork and future ideas.

Home groups apps into connected node panels with sticky headings. Select the Portal bar or a node heading, including its points cells, to open system monitoring. The bars beside the ping show browser latency. Four green bars mean under 100 ms, three green bars mean 100–199 ms, two amber bars mean 200–499 ms and one red bar means 500 ms or more. Dim bars with `-- ms` mean no reading is available. A red slash means the browser probe failed.

Hover over the Portal bar or a node heading to see latency and uptime. You can also focus the link or press and hold it. **Browser to Portal** and **Browser to node** show the same ping as the heading. When Portal serves the dashboard, its tooltip also shows system uptime and Portal uptime.

On a node, **Portal to node** shows the ping from Portal. **Discord** shows how long the bot waits for a heartbeat acknowledgement.

Home and Monitoring send a warm-up request before each HTTP measurement. They time only the second request. Both requests share a four-second limit. The browser measures the time from the start of the request to the first response byte. If a node does not share these times, the browser uses the full request duration. If neither is available, browser delays can affect the reading.

Set `NODE_LATENCY_WARMUP` in `node_api/route_contracts.py` to `False` to time a single request. Network recordings and speed tests always use one request per sample.

Portal checks node health independently. Offline and degraded warnings replace the ping. They show the elapsed time if available. The tooltip shows the exact time and uses your touch placement setting.

CPU and RAM points show free capacity over the total. The row below shows running apps and CPU, RAM and disk usage. Home compares the initial snapshot with the live stream and updates only changed headings and app cards. Changes to list membership or order trigger a fresh snapshot. Usage readings can update independently. Hidden tabs stop browser probes until the dashboard reconnects.

Select anywhere in the app's main row, from its colour strip through the space beside its name, to open the app. Hover, focus or long-press the runtime icon or player count for details. Mods and Chat appear beside the app when available, or below it on narrow screens. The remaining shortcuts follow the workspace tab order in a separate row. Shift-click Map or Chat to open a popout. The `?dev_api=1` option adds developer API links independently.

At User level or higher, use the button below an app’s icon to start or stop it. On Home, select **Stop**, then select the checkmark within five seconds. The workspace and Game Update skip confirmation only if the server reports zero players and lists no names.

Home shares one upstream connection per app node through the Portal's monitors. The Portal itself appears as a link. Last-known apps and point budgets remain visible during outages. Portal keeps local icons private and caches smaller thumbnails of large static images. Missing icons use the bundled SVG, which browsers can cache by content hash. Private, atomic snapshots under `.cache/mod_web_nodes` are bound to node identity and API origin, saved at most every ten seconds and flushed on clean shutdown. Invalid caches are logged and replaced by fresh node data.

Live feeds close in hidden tabs and reconnect when visible. If the browser reports no internet, disconnected feeds check every 30 seconds while visible because a local Portal may still be reachable. **Retry** works immediately and keeps the page open while offline. When connectivity returns, feeds start reconnecting straight away, spaced 150 ms apart. Configuration reads allow 30 seconds. Repeated online failures back off from 2 to 30 seconds, even if each connection delivers one update before dropping.

Home checks access and the viewer's configuration on every stream connection, including the first. If the app list still matches, only usage readings need refreshing. If the stream cannot deliver its first update, Home refreshes the read-only snapshot on each retry. Power controls stay disabled until live updates resume. Transfer progress normally starts from the stream's first snapshot and falls back to a separate read if the stream fails to open.

Existing `?utility=` links, including bookmarks under `/mod-web/legacy-utilities`, redirect to the corresponding Svelte page or dialog. Build first, then run `BOT_PROFILE=yuki YUKIBOT_HOME_BROWSER=1 uv run pytest checks/home_frontend_check.py checks/home_browser_check.py checks/monitor_check.py -q` for API, recovery and compiled-browser checks.

Monitoring opens on one hour of CPU, RAM and storage history. Chart controls reset on a new visit. Each node keeps 24 hours of readings, sampled every ten seconds for the most recent hour, then averaged by minute to six hours and by five minutes thereafter. History is written atomically under `.yukibot/monitoring` every minute and on clean shutdown. During outages the page retains the latest available readings, disables changes and reconnects automatically.

Visitors see Overview. Gaps in history show `No data` at the inspected time. Sudo adds per-core and disk detail, capacity, connectivity and alerts. A negative point balance shows how far the node is overcommitted.

Restarts shows the next scheduled restart in local time and across time zones. Use **Enable schedule** to activate a disabled schedule and **Skip next** to skip one occurrence. Old `?tab=system` links still work. Logs previews structured machine sessions.

Properties and Discord show supported controls with separate Save and Discard actions. Sudo can manage fonts and Discord activity. Select and reorder activity fields to preview the format with sample values. With no fields selected, the preview shows the fallback text. Root controls the Discord refresh interval, disk preferences, capacity, app install policy and per-node warning and critical thresholds (75% and 90% by default).

Build the browser assets with Node.js 22 and pnpm:

```bash
pnpm --dir frontend install --frozen-lockfile
pnpm --dir frontend build
```

Two optional environment variables control the production build. Rebuild after changing either setting.

| Variable | Default | Other values |
| --- | --- | --- |
| `YUKIBOT_ASSET_COMPRESSION` | `both` builds Brotli and gzip variants of JavaScript and CSS when smaller | `gzip` builds only gzip variants. `none` serves the originals. |
| `YUKIBOT_PRELOAD` | `all` hints at the page's static dependencies and initial configuration read | `assets` skips the configuration hint. `none` disables page-specific hints. |

Deploy `frontend/dist/asset-manifest.json` with the build, even when both options are disabled. Portal uses it to ignore stale files left by partial updates. If the manifest is missing or invalid, Portal serves the original files without page-specific hints.

Run `BOT_PROFILE=yuki YUKIBOT_PERFORMANCE_BROWSER=1 uv run pytest -qs checks/dashboard_performance_check.py` after a default build to verify compressed files and measure cold and warm Home loads in Chromium at 64 KiB/s with 200 ms and 600 ms latency.

The build regenerates TypeScript API types and the browser-draft validation schema from `web_api`'s Python contracts. `rupdater.py` checks for pnpm, Node.js, and uv, then installs locked frontend dependencies and builds locally before any deployment. Compiled assets in `frontend/dist` are ignored by Git. Releases bundle the complete local build alongside source files from the committed revision; regular and `--all-tracked` updates also transfer the complete compiled frontend. Build failures stop before committing or contacting a remote. `--check` and `--dry` use existing assets without building. Production serves the static assets and does not need Node.js or pnpm. Missing builds produce a clear 503 page without preventing the rest of the dashboard from starting.

For frontend development, sign in to the local Portal first, then run `pnpm --dir frontend dev` and open `http://127.0.0.1:5173/mod-web/frontend/`. Add `?page=home`, `?page=monitor&node=erin`, `?page=aliases`, `?page=about`, `?page=installer`, `?page=mirrors`, `?page=settings` or `?page=signin` to develop those pages. About and Sign-in also work while signed out. Set `YUKIBOT_BACKEND_URL` when the local Portal is not on `http://127.0.0.1:3180`.

The shared Svelte shell uses a 1,280px content cap with responsive gutters. Layout, panel spacing and control heights are defined in `frontend/src/style.css`. The header pairs `Yukibot / <page title>` with the user's avatar, power level badge and authorised utilities. Hover, focus or press and hold the avatar to see the Discord identity, any distinct display name override and the selected action. Page actions stay below the header. Utilities awaiting migration open their existing dashboard dialogs in a new tab so they do not interrupt a recording.

The first section meets the shared header. Use `page-stack` to separate independent panels and `panel-stack` for spacing inside them. Add `flush-panel` when a heading and its rows should meet the panel edges. Related rows share a single divider. Keep padding around readable content and reuse the existing palette and control heights.

The shell shows hints on hover, keyboard focus or long press. Give icon buttons an `aria-label`. The shell uses it for the hint and shows clipped text in full. Use `data-tooltip` to explain a shortcut or why an action is unavailable. Keep hints short and omit the final full stop. Skip obvious labels. Use `TooltipControl` for structured details.

Click outside a dialog to close it. During an operation or when closing would discard a draft, the border flashes red and the dialog stays open. Set `data-dialog-draft={dirty}` on the editor that owns the draft. Clear it when the edits are saved or undone. Use the dialog's `busy` prop for operations that must also block Close and Escape.

Reuse `panel-heading`, `action-group`, `control-group`, `action-menu` and `save-bar` from the shared stylesheet. Add `equal-actions` to give each action the same width. `field-grid` and `field-cell` provide connected labelled fields with shared hover and keyboard focus states. Pass buttons to the shared `Dialog` through `footerActions` for an equal-width row below the scrolling body. Use `footer` for custom content such as a drawer's status and controls.

Routine selection and status accents use the top edge. Primary and destructive actions use a full outline. Attached-menu triggers show the top accent on hover, then use `data-menu-side` (`north`, `east`, `south`, or `west`) to highlight the opening edge while expanded. Closing restores the top accent if still hovered, or removes it otherwise. Dialog and detached-panel triggers keep the default top accent.

Modal dialogs that contain or can load expandable sections stay at the top of the viewport, with a small gutter, from the moment they open. Expansion grows downwards and scrolls within the dialog instead of moving its top edge. The shared `Dialog` detects native `details` sections; pass `expandable` when sections load asynchronously or use custom disclosure controls so even the loading state starts at the top. Expanded workspace panels follow the same rule. Anchored popovers retain their control-relative positioning; expandable popovers preserve their current top edge, shifting only as far as needed to fit the viewport.

Open **Standard drinks** from Utilities, a pinned action or `/mod-web?utility=standard_drinks`. The direct link opens the dialog over Settings. Guests can use it after sign-in.

- Under **Entry method**, select **Standard drinks** to enter the count on the label. Select **Volume & ABV** to enter the volume and alcohol by volume. Each row keeps both entries. Only the selected entry counts.
- New rows use the input method you last edited. The initial method is **Standard drinks**. The default country is your saved country, or Australia if your country has no definition.
- Select **Total** to change the display country. Select a country name to see its source. Pin a country to keep it in view. To change the order, drag the grip or focus the pin button and press **Alt + ↑/↓**. Pins sync with your account.
- Include mixers in **Final volume (mL)**. For example, enter `330 + 170` for 330 mL of beer and 170 mL of lemonade. Clear this field to use the sum of the volumes. The calculator can add the volumes only if every row uses **Volume & ABV**.
- This browser remembers the input method and display country for each account. Turn on **Remember drinks** to save entries and final volume in this browser. Turn it off to delete the saved entries and stop saving in other tabs. Open tabs keep their current entries.
- **Reset** clears the calculation and restores the default display country. It keeps your pins, input method and memory setting.

The dashboard and Discord share [national definitions](standard_drink_definitions.py) and [Decimal calculations](standard_drinks.py). `GET /api/standard-drinks/config` returns the profile, default unit, definitions and limits. Send `display_unit`, `rows` and an optional `final_volume_millilitres` to `POST /api/standard-drinks/calculate`. Numeric expressions accept `+`, `*`, `x` and `×`.

| Row `kind` | Required fields |
| --- | --- |
| `beverage` | `volume_millilitres`, `alcohol_by_volume_percent` |
| `standard_drinks` | `from_unit`, `amount` |

The response includes each row’s contribution, total grams, country equivalents, final volume and `mix_abv_percent`. Equal decimal bounds indicate a single value. A null amount indicates an unavailable definition. Counts already in the target unit stay exact even for ranges.

Build the frontend first. Then run `BOT_PROFILE=yuki YUKIBOT_SETTINGS_BROWSER=1 uv run pytest checks/standard_drinks*_check.py -q`.

**Settings** has three sections. **Appearance** includes editable colour codes. **Pinned Actions** lets you pin authorised actions in the header. In **Regional**, select your country, time zone, date format and 12-hour or 24-hour clock. Date and time formats apply across the Portal. Discord timestamp previews and log text keep their original formats.

- Click a switch, drag it or press **Space** to change a setting. A tick means on and a cross means off.
- For named choices, click or tap anywhere to cycle through the options. Drag to an option or use the arrow keys to select it directly. The keystone under **Home Stop colour** previews the selected warning or error colour.
- Under **Pinned Actions**, click or tap each tile to cycle through **Not pinned**, **Icon only** and **Pinned** (icon and label). Drag or use the arrow keys to select a state directly. The header preview shows available shortcuts as you edit. The header updates when you save.
- Under **Pinned Actions → Avatar action**, choose what a click or tap opens. The default is **Profile**. You can choose **Home** or any available utility, including calculators and **Log out**, without pinning it. **Tooltip only** keeps the avatar on the current page. If the saved action becomes unavailable, the avatar shows only the tooltip until access returns.
- Select **Save** to apply the complete draft to your account. **Discard** and section resets leave the saved settings unchanged. Existing timestamp defaults stay in place.
- The save bar shows validation errors and conflicts with other tabs. It keeps your draft. If your session expires, sign in again in another tab. If you leave with unsaved changes, the browser asks for confirmation.

Dashboard and legacy `?utility=settings` links redirect before the page loads so **Back** returns to the previous page. The shared palette in `web_api/theme.py` supplies the defaults for saved colours and the generated stylesheet. Settings apply across devices.

Build the frontend first. Then run `BOT_PROFILE=yuki YUKIBOT_SETTINGS_BROWSER=1 uv run pytest checks/user_settings_frontend_check.py -q` for the API and responsive Chromium checks.

Settings remain available to authenticated guests when guest access is enabled. Saves check revisions inside the local storage or authority transaction, and the Currency, Discord Time and Unit converter dialogs preserve unrelated edits in the Settings draft. Local saves and revision-checked authority saves share the same storage-document validation; invalid records stop a checked save before it commits. Remote receipts are validated before updating the cache, and a cache write failure is logged without turning a confirmed authority save into an error. Remote saves require the authority's `/authority/user-settings/mutate-checked` endpoint; update the authority before nodes using revision checks. Older authorities return an explicit upgrade error without receiving a write through the legacy endpoint.

The Settings colour picker supports copyable HEX, RGB, HSL and OKLCH codes, numeric channel editing, keyboard and touch selection, original/default restoration, and contrast checks against an editable background. Its connected controls keep a stable width when Contrast expands, with the ratio in the disclosure header and header/footer actions visible while the body scrolls. The native scrollbar sits outside the panel border when needed; positioning includes its rail so it fits on narrow screens. Colour conversion and sRGB gamut mapping use [Color.js](https://colorjs.io/docs/procedural). Theme colours remain opaque `#RRGGBB`; the shared RGBA model and the reusable picker's `allowAlpha` option support transparency for future consumers.

The shared palette uses purple accent (`#8B5CF6`), green success (`#4FBF8B`), amber warning (`#F59E0B`), red error (`#F87171`), and blue info (`#60A5FA`). Each role can be overridden independently; info does not inherit accent overrides. Account preferences override base colours only; the shared CSS derives text tints, surfaces, borders, and glows for both frontends. Toasts use semantic colours by default, with ongoing operations retaining the accent and explicit accent mode available per preset or notification.

#### Sign-in

Signed-out visitors to protected pages are redirected to `/auth/signin`. Sign-in links and expired-session actions use the same page so the browser-session and **Remember me** choices are consistently available. Signed-in visitors return directly to their requested local destination, including its query parameters. Remote-node sign-ins preserve the node that owns the requested app. Failed or cancelled OAuth attempts retain their validated destination and persistence choice for retry. Python continues to own OAuth state, token exchange, session cookies and access checks; authentication destinations reject external URLs and loops through authentication actions.

Use **Remember me** on a private device to stay signed in for 30 days. In development, **Sign in as…** opens the permission picker. Set **Show API pill on app lists** before choosing a level.

Remote-node badges load independently of sign-in controls and reuse Portal-owned node monitors. Portal itself is omitted. Hidden tabs cancel in-flight status requests and refresh immediately when visible again. Temporary failures back off and leave sign-in usable. Administrator contacts and About/GitHub/build links remain available. `/auth/error` uses the Svelte page for OAuth failures. Missing OAuth configuration shows setup details.

Full-page errors use the standalone Svelte renderer, including framework errors, access denials, unavailable app/chat views, and node failures. The connected layout uses the static [cat illustrations](resources/artwork/cats/README.md), places recovery actions along panel edges, and collapses diagnostics under **Technical details**. Framework errors and offline nodes share the sleeping cat with a disconnected cable. Content is embedded in the original HTTP response, preserving the URL, query parameters, status code and response headers without a configuration request. API errors remain JSON. A readable HTML fallback retains recovery links and expandable details when JavaScript or frontend assets are unavailable. See [the artwork guide](resources/artwork/README.md) for asset locations and future variants.

Standalone pages also include an independent startup recovery view and a Svelte render boundary. Missing entry bundles, failed page imports, startup exceptions, and rendering/effect failures show **Page could not load**, with **Try again**, **Home**, and collapsed browser diagnostics. Retry retains query parameters and fragments. A startup that stalls for 20 seconds exposes recovery controls; if loading subsequently completes, the working page replaces the fallback. The startup guard is inlined into the HTML and needs no application chunks. Expected request/action failures keep their existing notices rather than replacing the page.

Transient node, app and chat failures check the authenticated `/api/status/nodes/{node_name}` endpoint with bounded backoff and reopen the original destination when ready, including its query and fragment. Hidden tabs cancel checks and resume when visible; expired sessions return to sign-in with the original destination. If an automatic reopen returns to the same error within a minute, recovery pauses to prevent a reload loop. **Try again** starts a fresh attempt; successfully opened Svelte pages clear the guard, and old attempts expire for legacy pages. Browsers without session storage retain manual recovery. OAuth failures stay within the existing sign-in workflow.

After building, run error delivery and recovery checks with `BOT_PROFILE=yuki uv run pytest checks/status_pages_check.py -q`. Add `YUKIBOT_STATUS_BROWSER=1` and run `checks/status_pages_browser_check.py` for responsive Chromium, automatic/manual recovery, session expiry, and asset-failure checks. Set `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH` when using an existing Chrome installation.

The [Svelte notification core](frontend/src/lib/notifications/README.md) provides typed messages and operations, registered actions, grouping, bounded queues, developer presets, and account/tab history. Its shared shell host defaults to bottom-center on desktop and phones. Retryable page failures use persistent toasts with Retry actions, clearing after recovery. Expired sessions redirect to sign-in with the return URL; Network flushes its browser recording draft first, and Profile preserves its account-specific editor drafts in session storage for the return visit. Python defines the generated contracts and delivery policies; live backend event transports are not connected yet.

Sign-in omits the shared header branding. Centred node badges show bot avatars and fixed-size status icons; hover, focus, or tap a badge for its status tooltip. The top border uses error colour when down, warning colour for high latency, and info colour while connecting. Latency classifications reuse the dashboard's threshold and shared probe batches.

The compiled-page Chromium checks use temporary local servers and test responsive layouts, native form submissions, persistent sessions, signed-in redirects, failed and delayed requests, hidden tabs and safe error text:

```bash
BOT_PROFILE=yuki YUKIBOT_SIGNIN_BROWSER=1 uv run pytest checks/signin_browser_check.py -q
```

#### Dev Previews

In `INDEV`, sign in as root and open **Utilities → Dev Previews** (`/mod-web/dev/previews`). The hub, preview pages and preview APIs require root access. Signed-out page requests return to the requested preview after sign-in. Outside `INDEV`, preview routes return 404.

- **Chat preview** opens an editable conversation at `/mod-web/dev/chat`.
- **Page notices** uses the actual pages with sample data and isolated requests. Choose a scenario, switch viewport or reset the preview.
- **Toast previews** opens the Svelte notification controls at `/mod-web/dev/notifications`. Old toast bookmarks redirect here.
- **Error pages** groups service, sign-in, frontend and HTTP failures. The selected scenario has a shareable URL. Status previews use the normal error renderer with live recovery disabled. Frontend failures require a server-provided preview document.

In **Chat preview**, **Append scenario** adds a conversation or edge case to the timeline. Select a message or use **Selected event** to edit it in place. You can duplicate, move or delete events. **Undo** restores edits and timeline changes, including a cleared timeline. Reloading clears the session.

Choose **Game icon** to preview the fallback for game and system messages. Select **None** to check the cat paw. Set the first event’s start time and the gap before each later event to test grouping. App lifecycle and progress events include the relay embed by default. Clear **Include relay embed** to see the plain notice. Drag the width slider, enter a pixel width or choose a device preset. **Event inspector** shows the grouping decision, badges, HTML and underlying event.

Append **Chat colours** to compare all four sources and every event badge. **Author colour** simulates a Discord role colour. Clear it to see the fallback. **App colour** controls the relay embed. The preview uses the live chat formatter, grouping rules and Svelte timeline. It never publishes to games, Discord or chat history. The browser loads media from the URLs you enter.

Build the frontend, then run the preview route and Chromium checks:

```bash
BOT_PROFILE=yuki YUKIBOT_PREVIEW_BROWSER=1 uv run pytest checks/preview_check.py checks/preview_browser_check.py checks/notification_check.py checks/notification_browser_check.py -q
```

#### Profile and Users

Visitors can edit their display name, general and app aliases, Steam ID and Minecraft UUID in **Profile**. Old `/aliases` links and pinned actions still work. **Discard changes** restores the saved values. If another edit changes the profile, select **Reload profile** to discard your draft. Clearing an app alias keeps the account ID.

Admins and above can use **Users**. Search by name, alias or account ID. The tab keeps your search, filters and sort order for each signed-in account until you close the tab. **Clear filters** keeps the sort order.

Select a profile to view linked accounts, activity and history. **Open Profile** opens a new tab. Check the name, avatar, access level and Discord ID before you edit the profile. Admins can change lower access levels and write private notes. Sudo can edit lower profiles, review link requests, reset preferences and disable or enable accounts.

To create a manual profile, Sudo and Root users can select **Add user** on **Users**, enter a Discord ID and optional account name, then select **Open draft**. **Save changes** creates the user. **Discard changes** returns to **Users**.

Yuki creates a game-only profile when it sees a new Minecraft UUID or a Steam ID in 7 Days to Die. Save other edits first. To link the player to Discord, enter the ID in **Profile** and save. A pending link request leaves all other edits unsaved. A Sudo or Root user can select **Users → Needs review** and check the player and ID before approval. Reload the profile after approval. A link cannot transfer permissions.

**Disable** keeps the profile and denies access. **Delete** removes the profile and allows rediscovery. **Block** erases the profile and keeps the selected IDs to prevent rediscovery. All linked IDs start selected. Clear any ID that belongs to someone else. **Unblock** releases the IDs. Only Root can delete, block or unblock.

Disabling, deleting or blocking a profile ends its web sessions when each node refreshes permissions. Remote nodes check permissions every minute. If Yuki is offline, nodes keep their last valid permissions. After you enable the account, the user must sign in again. Use the game’s player controls for server bans.

See [Users and Profiles](design/users-and-profiles.md) for data retention and access rules. Build the frontend before running the browser checks.

```bash
BOT_PROFILE=yuki YUKIBOT_ALIASES_BROWSER=1 uv run pytest checks/profiles_check.py checks/aliases_check.py -q
```

#### App Installer

Use **App Installer** with Sudo or Root access. Select a node, game and release. Choose a new folder and review the server settings. Each node checks the request and runs one installation at a time. Yukibot does not support manual installations or imports of existing servers.

Reload the job link to reconnect. Reloading clears unsent changes. The installer pauses checks in hidden tabs and retries temporary failures less often. It stops checking when the job ends or you lose access. The output panel follows new lines while open. It opens automatically if the installation fails.

**BeamMP**

If you update Portal and the game nodes separately, update Portal first. Older Portal versions cannot read BeamMP installation and version data.

The default is the latest stable [server release](https://github.com/BeamMP/BeamMP-Server/releases) for the node’s architecture. You can also select an older stable release with a published SHA-256 checksum. If the lookup fails, retry it before you continue.

Enter an AuthKey from [Keymaster](https://keymaster.beammp.com/) or copy one from another BeamMP instance. [Use each key on only one running server at a time](https://docs.beammp.com/server/create-a-server/).

New servers are private. They use BeamMP defaults and the name and port you select. Copying an AuthKey does not copy other settings. To list the server, turn off **Private** in Settings.

The installer masks the AuthKey. Only Root can read or edit `ServerConfig.toml` in Configs because it contains the key.

**Factorio**

Select **Stable** or **Experimental**. The installer downloads the official Linux headless release. It creates, tests and removes a small world in a separate directory.

- **Create Fresh World** is the default. Add mods and adjust generation settings before the first start. Alternatively, upload and select a save.
- **Latest Save** uses the most recently modified permanent save. If the selected save is missing or no permanent save exists, setup stops. Yukibot keeps [temporary saves](https://forums.factorio.com/viewtopic.php?t=47139) (`tmp.zip` and `*.tmp.zip`) and warns that they can be incomplete.
- Direct connections need no credentials. Public listing requires a username and a token or account password. If both are available, the installer selects the token. You can select the password instead.

Only one Factorio instance can run per scope.

**Minecraft Java Edition**

Select **Minecraft**. Under **Server software**, choose **Vanilla** for a server without mods. For a modpack, choose **Fabric**, **Forge** or **NeoForge** and select the versions that the pack requires. Each option lists the node’s [supported Minecraft releases](design/minecraft-server-loaders.md#supported-releases).

The installer selects the newest compatible **Minecraft version**. The default **Loader version** is the recommended Forge build or the newest stable Fabric or NeoForge build. Use the switch to show additional builds. If there’s no recommended build, turn on the switch and select a build to continue.

**Java version** defaults to the recommended runtime for the Minecraft release. The node manages Java 8, 17, 21 and 25. You can select a newer version if your loader and mods support it. The maximum Java heap defaults to 4 GiB.

Accept the [Minecraft EULA](https://www.minecraft.net/en-us/eula) before you install. The installer does not install mods. Add them and their dependencies in **Mods** before you start the server.

In **Mods**, select **Compatibility issues** to filter the list. Open **Compatibility** in the toolbar to review the affected files. Confirmed server problems block startup. Confirmed client problems block publication if any allowed selection fails. Warnings do not block either action. Admins can override a specific problem for this instance. Review it again if an affected file or the runtime changes.

To use a tested [substitute JAR](design/minecraft-custom-packs.md#dependency-substitutes), open **Mods → Compatibility → Dependency substitutes**. Select the side, requesting JAR, dependency and substitute. Select **Save overrides**. Yukibot uses the substitute only when it cannot confirm a compatible provider.

To offer incompatible client mods, open **Client pack → Configure client pack**. Set each mod to **Alternative** and enter the same choice group name. Select the default mod. Enable **Offer None** to let players skip the group. You can also set **None** as the default. Save the configuration and review [compatibility](design/minecraft-custom-packs.md#compatibility-rules) before you publish.

In **Client pack**, select the mods you want. Yukibot selects their [required dependencies](design/minecraft-custom-packs.md#client-dependencies). **Required by** shows which mods lock a choice. Deselect those mods to restore your previous choice.

Open **Client pack → Changelog and publication → Launcher files** to check Modrinth and CurseForge matches. Review **Different file** and **Unverified** entries first. If a file has no exact match, the pack includes the installed JAR when downloads are allowed. This preserves private and customised builds. See [client pack distribution](design/minecraft-custom-packs.md#client-pack-distribution).

To change or repair a loader, stop the server and open **Update**. Select a build and review the change. Confirm any loader downgrade. **Verify / repair** reinstalls the current build if the publisher still lists it. Both actions keep the Minecraft version, loader type, worlds and mods.

In the review, keep the saved **Java version** or select another one. A [Java change](design/minecraft-custom-packs.md#server-java) expires server compatibility overrides and substitutes. This also applies when Yukibot first detects Java on an older managed server. Check **Mods → Compatibility** before you restart. Republish the client pack if the loader build changes.

For a [custom pack](design/minecraft-custom-packs.md), open **Mods → Client pack → Configure client pack → KubeJS files**. The pack includes files from `client_scripts`, `server_scripts`, `startup_scripts`, `assets` and `data` under `kubejs/` by default. It skips links and `example.js` in script folders.

Review these files before you republish an older pack. Filter by path and clear the checkbox for each file you want to exclude. An exclusion still applies if you remove the file and later restore it at the same path. Save the configuration before you publish.

The game and RCON need different TCP ports. The defaults are 25565 for the game and 25575 for RCON. Keep the RCON port private. You can reuse these ports because only one Minecraft instance can run per node.

The Linux x86-64 node verifies the Mojang server and the required Temurin runtime. It stores Java builds in `DIR_OPT/minecraft-java`. Keep this directory in place. Each server’s `run.sh` uses its verified build.

Check the whitelist in **Settings** before the first start. The server uses the release’s default and creates the world on first start. Online authentication stays enabled.

The node uses `APP_COMM_PASS` for RCON. Only Root can read or edit `server.properties` in **Configs** for new Minecraft installs. Existing instances keep their file permissions.

Open **Settings → Server & Access → Player Access** to manage the whitelist, permanent player bans and operators. Admins can view the lists. Sudo and Root can edit them and change both whitelist switches. See the [workspace guide](frontend/APP_SHELL.md) for live and stopped servers.

**Copy credentials**

Select **Copy from existing instance** and choose an instance of the same game on an accessible node. The source list shows available credential types and Factorio usernames. The server copies the credentials when the installation starts. Later changes do not sync.

The installer excludes secrets from preflight requests, browser responses and job records. It clears entered secrets when the job starts. The new server stores its credentials in its own configuration.

By default, Sudo users can list and copy saved credentials. To also require read access to the source configuration, set the applicable option on the source node and restart it.

| Game | Source node setting |
| --- | --- |
| BeamMP | `BEAMMP_ALLOW_SUDO_CREDENTIAL_COPY=false` |
| Factorio | `FACTORIO_ALLOW_SUDO_CREDENTIAL_COPY=false` |

The source node checks permissions when it lists credentials and again when it copies them. These options do not change Configs permissions.

**7 Days to Die**

Open **Settings → Server & Access → Player Access** to manage the whitelist, timed bans and admins across all saves. Start the server once to create its admin file. Admins can view the lists. Sudo and Root can edit them. [Check the Steam or EOS ID](frontend/APP_SHELL.md#game-settings) before you save.

**Undead Legacy**

Choose **7 Days to Die** and select **Undead Legacy** under **Installation**. Its green icon appears on About, in the installer and on the dashboard. Older nodes and jobs without profile data show the base game icon.

**Browser checks**

With Vite running, use the simulated install APIs to check screen sizes, reloads, cancellation and late responses.

```bash
BOT_PROFILE=yuki YUKIBOT_FRONTEND_URL=http://127.0.0.1:5173/mod-web/frontend/ uv run pytest checks/app_installer_frontend_check.py checks/app_installer_browser_check.py -q
```

#### Mirrors

The Portal-only mirrors page requires User access. Owners see and manage their own mirrors; Admins can manage all mirrors. Linking a repository fetches its default branch and available branches or recent commits before creation. Switching a pinned mirror to **Track branch…** opens a branch picker preselected to the repository's current default branch. Branch tracking and enabling restore the next daily check in the same saved change. Tracking changes take effect on the next manual or scheduled sync.

Creation, sync, pinning, disabling and enabling update the project cards without reloading the page. A failed first sync leaves the saved mirror visible with **Sync now** available for retry. Failed catalogue writes roll back the in-memory changes and leave the previous snapshot available; old snapshots are pruned only after publication commits. Disabling requires confirmation and stops public downloads and scheduled checks. **Enable mirror** restores the saved snapshot and resumes daily checks for branch-tracking mirrors, preserving source and tracking settings. Mirrors without a published snapshot can be enabled and then published with **Sync now**. ComputerCraft setup retains automatic and manual commands and detects whether the published snapshot has a top-level `startup.lua`.

ZIP uploads require an explicit **Publish ZIP** action and stream to temporary storage with the service's archive limit (32 MiB by default). The API checks access before receiving the archive and bounds chunked transfers too. Archive paths share the portable path and layout validation used by other uploads, including Windows drive/device names and conflicting directories. Overlapping mutations on one mirror fail promptly; temporary upload files remain available until publication finishes, including after a disconnected request. Background status refresh pauses in hidden tabs, refreshes on return and backs off after temporary failures. Refresh errors identify stale status and clear after recovery; retries resume normal polling. Git source-mode switches retain the selected references, and changing repository clears the reference cache.

Run the API checks and opt-in compiled-page Chromium checks with temporary mirror storage:

```bash
BOT_PROFILE=yuki uv run pytest checks/mirrors_check.py checks/mirror_service_check.py -q
BOT_PROFILE=yuki YUKIBOT_MIRRORS_BROWSER=1 uv run pytest checks/mirrors_browser_check.py -q
```

#### About

About keeps project credits and links and lists supported applications from Python config. Only the About page footer shows a subtle short-SHA chip when build metadata is available. Hover, focus, or tap it for the full SHA, release version, and deployment time in the browser's local timezone. The optional legacy build SHA also works without a deployment timestamp. In `INDEV`, missing build metadata uses a clearly labelled dummy preview. Signed-out visitors see a sign-in link; signed-in users retain their account and utilities menu. With Vite running, check both states and responsive layouts with:

```bash
BOT_PROFILE=yuki YUKIBOT_FRONTEND_URL=http://127.0.0.1:5173/mod-web/frontend/ uv run pytest checks/about_check.py -q
```

#### Network

Recording controls and the connection timeline share a workspace, with separate speed-test and saved-session tabs. Switching tabs preserves the current recording and notes. Timeline inspection supports pointers, touch and a keyboard-accessible slider; the expanded view preserves the selected time.

Active speed tests show packet flow and a small terminal status line driven by the real connection, latency, download and upload phases. Upload reverses the flow; reduced-motion preferences keep the diagram static. The same activity appears when a recording includes a speed test.

With Vite running, the opt-in browser checks exercise mobile, tablet and desktop layouts using mocked API responses:

```bash
BOT_PROFILE=yuki YUKIBOT_FRONTEND_URL=http://127.0.0.1:5173/mod-web/frontend/ uv run pytest checks/network_frontend_browser_check.py -q
```

Each session records browser HTTP requests, event markers and host CPU and memory readings. Every two seconds, the recorder checks each selected destination unless its previous request is still pending. It skips missed rounds after a browser stall. Recording continues through temporary outages. IndexedDB keeps the latest draft for the signed-in user.

The chart and summary show the time from request start to the first response byte. This includes server processing. If the recording lacks these timestamps, the chart and summary use total request time. Open **Individual probes** to see total time, connection setup, start delay and time after the response. The last interval includes the browser’s response check. Exports store total time in `rtt_ms` and the measured phases in `resource`.

Grey marks indicate browser delays. The default threshold is 100 ms at the start or after the response. A successful request still contributes to the statistics. Set `browser_delay_threshold_ms` in `NETWORK_LIMITS` to change the threshold for new sessions. Background tabs can miss samples.

Select **Portal → node** to show or hide the diamonds. Each diamond marks a Portal reading at its capture time. During recording, Portal shares one batch of probes every two seconds across viewers. Host snapshots arrive every ten seconds and fill gaps in the Portal readings. The dashboard refreshes every 15 seconds.

The recorder estimates the clock difference from the most precise Portal poll. It excludes time spent waiting on Portal. If the poll cannot distinguish the difference from network delay, the chart keeps the original times. Exports preserve the original capture times. To place a Portal reading on the browser clock, subtract `portal_clock_offset_ms` from `captured_at_ms`. Older reports have no correction.

The speed test connects your browser directly to the selected node or Portal. If Portal and a game node share a public hostname, the speed test lists only the game node. Latency probes still measure each service.

The test first measures idle latency for three seconds. It then tests download and upload speeds. Each transfer stops at the first limit it reaches.

| Limit per direction | Default | Other options |
| --- | --- | --- |
| Time | 5 seconds | 10 or 20 seconds |
| Data | 32 MiB | 64, 128, 256 or 512 MiB, or 1 GiB |

With these time limits, a full test takes about 13, 23 or 43 seconds. The suggested speeds leave about a quarter of the data limit unused. Short tests and low limits can understate capacity on fast or distant links.

Results include the selected limits, HTTP transfer rates and median latency when idle and under load. The test counts uploads only after the node acknowledges them. If you cancel the test or hide the tab, the test stops and keeps the partial results.

Turn on **Speed test at start** to run one test when recording starts. The switch is off by default. The recorder uses the destination and limits from **Speed test**. It saves tests that start during a recording and shades the transfer periods on the timeline. A standalone test does not start a recording.

Portal uses `/api/network/bandwidth/transfers` even if `/api/node/*` points to a separate game node. Nodes need the updated bandwidth routes. Transfer credentials last for the idle period and both transfers, plus 10 seconds. The minimum lifetime is 30 seconds. The server discards uploads and reuses a fixed buffer for downloads.

By default, each node allows two speed tests at a time. Each user must wait 60 seconds between test starts on the same node. You can set `max_sessions` and `cooldown_seconds` when you create a `NetworkBandwidthService`. Both values must be positive integers.

The wait starts when the node accepts a test. Cancelling the test keeps the same deadline. A rejected retry does not extend it. You can export the last result until the next test starts.

- **HTTP 429** means the user must wait. If the node sends `Retry-After`, Portal counts down the seconds and closes the warning at zero. The top bar shows the fraction of the wait that remains. It starts full if the node omits `X-Yukibot-Bandwidth-Cooldown-Seconds`.
- **HTTP 409** means all test slots are in use. Try again later.

The game process section lists currently running apps across available nodes. Choose an app before recording to include its process-tree CPU usage, RSS memory, disk I/O rates, threads, uptime, and available player counts. The choice stays fixed for that session and is preserved in drafts, saved reports, and JSON exports. Inspecting the connection timeline also selects the corresponding process observation. CPU uses one logical CPU as 100%, so a multithreaded app can exceed 100%; RSS sums the process tree and can double-count shared pages. CPU and I/O rates need two observations of the same process tree and reset after restarts or tree changes. Missing or inaccessible measurements remain unavailable. Nodes need the updated `/api/node/apps/{app_name}/process` endpoint to supply process telemetry; older reports remain readable.

Players can save and export their own sessions. Admins can also read and compare other players' reports. Saved reports are client-reported evidence, retained in the private `.cache/network_diagnostics` directory for seven days, with limits of 20 per user, 200 total, and a 64 MiB cache. The API caps each submitted report at 2 MiB. Keep this cache persistent across Portal deployments to retain reports.

These HTTP probes do not measure the game's packet loss, trace ISP hops, or measure game simulation health. The first version uses configured nodes as destinations; it does not include an independent external reference endpoint. Portal and Yuki on Wakusei share a physical host and must not be treated as independent network references.

```bash
pnpm --dir frontend test
BOT_PROFILE=yuki uv run pytest checks/network_bandwidth_check.py checks/network_diagnostics_check.py checks/network_diagnostics_adapter_check.py checks/networking_check.py -q
```

### Bot Profiles

`BOT_PROFILE` is required and controls which command groups and services are enabled for a deployment.

- `yuki` is the full bot profile.
- `erin` enables game-control command groups, game chat relay, and `/ops logs`/`/ops restart`.
- `reina` has the same commands and services as `erin`, with its own Discord bot identity. Both use Yuki's shared data authority.
- `portal` runs the FastAPI web portal without starting a Discord gateway bot. It is the standalone dashboard deployment and should be pointed at Yuki's authority endpoint.

Update existing instances before starting Reina so they recognise its profile in the shared bot registry.

### Data Authority

Yuki owns `.yukibot/users.db`. Portal, Erin and Reina use the authenticated authority API. Set `DATA_AUTHORITY_TOKEN` for remote access. Only Yuki opens the SQLite database.

Before upgrading, let pending name changes sync. Stop the other services and start Yuki first. On first startup, Yuki imports `users.json`, `discord_names.json` and `user_settings.json`. It saves copies in `.yukibot/before-users-db/`. Start Portal and check the directory and access levels before restarting Erin and Reina. After import, use **Users** to manage access. Edits to the JSON files no longer apply.

Back up the database while Yuki is stopped. For rollback, stop all services, preserve the database, restore the JSON files and run the previous version. The JSON backups predate later profile edits and blocks. Review permissions and blocks before reopening access.

On restart, Yuki migrates user settings and starts the authority API before initialising or restoring managed game servers. The authenticated health check can pass while a game is still starting. The bot waits for restoration and includes individual launch errors in its startup notice. A fatal startup error or cancellation closes the authority listener.

Sister bots also push a typed bot-metadata snapshot to Yuki through the same authority API. The current snapshot includes per-bot OAuth overrides, and the payload is structured to grow into other sections later such as apps, mods, or feature flags.

### Discord Time

The dashboard and `/misc time` share [timestamp calculations](discord_time.py) and [timezone lookup](timezones.py). The command uses the account's saved timezone, format and rounding unless overridden. A zone or offset in the command applies to that calculation alone. The Svelte dialog rounds durations and leaves exact inputs at whole-second precision.

Open Discord Time from Utilities or `/mod-web/settings?utility=discord_time`. Type a value or use the calendar. Select a preview to copy its Discord code. **Duration** includes 30 minutes, 1, 3, 8 and 12 hours, and 1 day. Changing rounding saves it immediately. Reset restores the saved preferences and starts at the current time.

Select a format name or star to add or remove a favourite. Starred formats appear first in the order you added them. The first star sets the default for `/misc time`. With no stars, the command uses your existing default.

Pasting a date with a zone or offset moves it into **Timezone**, even if the previous zone was invalid. For typed dates, press Enter or leave the field to do the same. Numeric offsets stay fixed. Changing the timezone preserves the clock reading for typed dates and calendar selections. **Now** and Unix timestamps keep their instant. The adjustment buttons preserve this distinction. Only **Save as default** updates the account timezone.

After building the frontend, run `BOT_PROFILE=yuki YUKIBOT_SETTINGS_BROWSER=1 uv run pytest checks/discord_time_api_check.py -q` to check the API and compiled dialog in Chromium.

Use an epoch in seconds, an ISO date and time, `25/12/26 09:00`, or `Australia/Melbourne 09:00 2026-12-25`. A valid eight-digit date such as `20261225` takes precedence over an epoch. Add a leading plus sign to read the same digits as seconds.

For durations, years, months, weeks and days follow the local calendar. Hours, minutes and seconds measure elapsed time. Across daylight saving, `1d` keeps the local hour while `24h` always adds 24 hours. Skipped local times are rejected. For a repeated time, supply one of the two offsets shown in the error.

During import, Yuki converts legacy preferences to version 3 in memory. The original JSON stays unchanged. Each existing pin inherits the old **Icon only** setting. For version 1 files, Yuki also converts timestamp templates to style codes and seeds the old command timezones only where the timezone field is absent. Stored UTC values are preserved. Remote profiles never run the upgrade.

Authenticated guests can load `GET /api/discord-time/config` for their revisioned profile, formats, rounding options and input limit. Use `GET /api/user-settings/timezones` for suggestions. Send `mode` (`exact` or `relative`), `value`, `timezone_name` and optional `rounding_unit` to `POST /api/discord-time/calculate`. The response includes local time, effective timezone, Unix seconds and all nine tokens. The server classifies the input as `wall`, `zoned`, `epoch` or `duration` in `input_kind`. The calendar uses `reference_date` and refreshes at `next_midnight` (Unix seconds) in the effective zone. Reuse the returned `reference` when adjusting a duration's rounding. Changing format requires no calculation. Save preferences separately through `PUT /api/user-settings`.

### Currency

Open **Currency** from Utilities or a pinned header action on any Svelte page. The bookmark `/mod-web?utility=currency` opens it over Settings. The dialog starts with one unit of the saved country’s currency, falling back to AUD.

Pin a row to move it to the top. Drag a pinned currency by its name or grip to reorder it. Hold it near the top or bottom of the list to scroll, or press **Esc** to cancel. With the pin button focused, **Alt + ↑** and **Alt + ↓** move the row one place.

The dialog saves the new order to your account immediately. Choosing a pinned currency as the source hides its row and keeps its place. **Reset** restores the starting amount and source and keeps your pins.

The dashboard and `/misc currency` accept one addition, subtraction or percentage adjustment, such as `10+20%`. Discord accepts a currency code or unambiguous symbol before or after the expression. Both decimal conventions work, including `1,234.50`, `1.234,50`, `1 234,50` and `1’234.50`. For ambiguous inputs like `1,234`, enter `1234` for thousands or `1,2340` for a decimal.

Yuki checks rates on demand once per weekday publication period, starting at 16:10 Brussels time. It tries ECB first and Frankfurter only on failure. It skips external reference requests on weekends. Only Yuki contacts providers. Other instances use the authenticated authority endpoints `GET /authority/currency/reference` and `POST /authority/currency/rate`.

During outages, each profile keeps using its last good sheet. Yuki stores its sheet and refresh attempts in `currency_rates.json`. Remote profiles save their copies under `DATA_AUTHORITY_CACHE_DIR/<profile>/currency_rates.json`, using an existing local sheet on first run. This lets the development cluster share a working directory without overwriting Yuki’s refresh state.

When rates are missing or at least seven days old, use **Fetch quote** in the dialog or set both `to` and `backup: true` on Discord. The optional exchangerate.host key (`EXG_TOKEN`) belongs on Yuki. Everyone shares two backup attempts per UTC day, including failed calls. Yuki stores the count and 24-hour quotes in `.yukibot/currency/fallback.json`. A cached quote works in either direction. Only the currency pair is sent for a unit quote.

The browser loads account defaults, currency definitions and the cached comparison from `GET /api/currency/config`. It calls `POST /api/currency/calculate` on opening only when `refresh_required` is true, then on source or amount changes. Changing the backup target never triggers a calculation. Only `POST /api/currency/quote` can request a backup pair. After building the frontend, run `BOT_PROFILE=yuki YUKIBOT_SETTINGS_BROWSER=1 uv run pytest checks/currency*_check.py -q` for the calculation, API and Chromium checks.

### Unit converter

Open **Unit converter** from Utilities, a pinned header action or `/mod-web?utility=unit_converter`. Choose a category and a source to see all compatible units. Select a row’s name or symbol to make it the source and keep the expression. For example, choosing Mile while converting `1` km gives `1` mi. Select the converted amount to copy its higher-precision value.

Search by name or symbol, filter by measurement system or show only pinned units. Pins appear newest first. Choosing a pinned unit as the source hides its row until you switch back. The dialog remembers the source and pins for each category and uses one display precision across categories. **Reset** returns to Length, restores the starting amount and clears filters. It keeps your saved preferences.

Enter the amount separately from the source unit. The converter accepts signed numbers, scientific notation and expressions up to 256 characters. Multiplication and division come first, so `2 + 3 × 4` gives 14 and `(2 + 3) × 4` gives 20. A percentage immediately after `+` or `-` adjusts the running total. For example, `100 + 20% - 10%` gives 108. Both `50 * 20%` and `50 × 0.2` give 10.

The converter uses [Currency's number conventions](#currency). For ambiguous inputs like `1.234`, use `1234` for thousands or `1.2340` for a decimal. Amounts and intermediate results may be zero or have a magnitude from `1e-300` to `1e300`. The parser rejects division by zero. Temperature conversion is mathematical, including below absolute zero. For zero fuel consumption, distance per volume displays as ∞ and other consumption units stay at zero.

The [catalogue](unit_definitions.py) distinguishes [Australian cooking measures](https://www.islhd.health.nsw.gov.au/sites/default/files/Health_Promotion/Cookbooks/Cooking_terms_and_knife_safety.pdf#page=9) from US and metric measures. An Australian tablespoon holds 20 mL. Fuel economy distinguishes US and UK gallons and uses [reciprocal conversion](https://www.nist.gov/pml/special-publication-811/nist-guide-si-appendix-b-conversion-factors) between mpg and L/100 km.

Authenticated guests can load the catalogue, category defaults, input limits and revisioned profile with `GET /api/units/config`. Send `category`, `source` and `amount` as text and optionally an integer `significant_figures` to `POST /api/units/calculate`. The response contains the evaluated total and all compatible rows in catalogue order.

Calculations use exact fractions and round only for display and copying. Each row has a stable unit code, a display amount (1–20 significant figures, default 8) and an ungrouped `copy_value` (up to 34 significant figures, null for ∞). Finite results outside the input range remain visible and copyable for external use. For example, `1e300` km converts to `1e+303` m.

Calculations never write preferences. Changes to sources, pins and precision save immediately in `values.unit_converter` through the revision-checked `PUT /api/user-settings`.

After building the frontend, run `BOT_PROFILE=yuki YUKIBOT_SETTINGS_BROWSER=1 uv run pytest checks/unit*_check.py -q` for the catalogue, arithmetic, API, preference and Chromium checks.

### Public Address

`PUBLIC_BASE_URL` is the public base users type into a browser or game client to reach the server.

- Use a bare host like `wakusei.apasz.com`, or a full URL like `https://wakusei.apasz.com`.
- Public URLs should use `https` outside `INDEV`; plain `http` is intended only for local development.
- Do not include `/uploads` or any other path.
- Yukibot derives upload links from this base by appending `/uploads/`.
- `config.PUBLIC_IP` is the raw public IP resolved from `https://api.ipify.org`.
- `config.PUBLIC_ADDR` is the host used for game join addresses and defaults to `config.PUBLIC_IP` when `PUBLIC_BASE_URL` is unset.
- The mod web UI uses `MOD_WEB_PUBLIC_BASE_URL` when set, otherwise it reuses the public host from `PUBLIC_BASE_URL` and serves on `MOD_WEB_PORT` (default `3180`).
- `NODE_API_PORT` optionally starts a dedicated node API server for the current bot. When unset, `/api/node` is only served by the mod web process.
- `NODE_API_BIND_HOST` overrides the dedicated node API bind host and defaults to the mod web bind host.
- `NODE_API_PUBLIC_BASE_URL` controls the published public base used for node API links and registry metadata when a dedicated node API server is enabled. If unset, it defaults to the mod web public base.
- `MOD_WEB_BIND_HOST` controls the interface Portal binds to and defaults to `0.0.0.0`.
- `NODE_NAME` identifies the local host in node API tokens and defaults to the active bot profile name.
- `NODE_API_TOKEN_SECRET` signs Node API bearer tokens. It must be an independently generated secret and must not match `DATA_AUTHORITY_TOKEN`; requests fail closed when it is absent outside explicitly unauthenticated development mode.
- `NODE_API_UPLOAD_MAX_BYTES` caps ordinary Node API requests at 1 GiB by default. Mods and Saves each have separate upload limits.
- `NODE_API_SAVE_UPLOAD_MAX_BYTES` caps the combined files in a [Saves upload](frontend/APP_SHELL.md#saves-api) at 8 GiB by default. Allow another 1 MiB for multipart headers at the Portal and node proxies. `NODE_API_SAVE_EXTRACTED_MAX_BYTES` caps expanded ZIP content at 32 GiB by default. Save archives allow up to 150,000 files, 200,000 total entries and a 1000∶1 compression ratio. Allow space in `DIR_TMP` for the upload and the staged save. When the destination is on another filesystem, the node also stages a copy alongside the destination before replacing anything.
- `NODE_API_MOD_UPLOAD_MAX_BYTES` caps the combined files in a mod upload (default: 8 GiB). Requests allow a further 1 MiB for multipart headers. `NODE_API_MOD_EXTRACTED_MAX_BYTES` caps expanded 7D2D mod archives across the entire batch (default: 16 GiB); individual archive members are limited to 4 GiB, with file-count checks and a 1000:1 compression-ratio limit to accommodate sparse prefab data.
- 7D2D uploads accept ZIP, 7z, and single-volume RAR archives, containing a single mod or multiple mod folders, including an optional `Mods` folder and outer wrapper. Single new mods install automatically; bundles and existing mods show a component preview before installation. Existing mods are identified by folder name or native mod identity. Changed `ModInfo.xml` versions are shown and selected for replacement; mods with unchanged or missing versions can be selected to force reinstall. Replacements preserve the installed folder, placement, and dashboard properties. Replacing coremods requires Sudo access; built-in game and managed overhaul components remain protected. Selected components install together, with rollback of files and metadata on failure or cancellation. If rollback itself fails, a `recovery-*` directory is retained under `.yukibot/mod-uploads` for manual recovery and excluded from preview cleanup. API replacements require the component names in both `names` and `replace_names` on the preview's apply endpoint.
- Path-based mod installation also supports RAR. Compressed RAR files need a backend on the game node; install `unrar` for full RAR format support and extraction in one pass, including solid archives. RAR imports reject encryption, links, and split volumes, and enforce path and extraction-size limits. Other games retain their native mod formats (such as Minecraft JARs and Factorio/BeamMP ZIPs).
- Large request bodies spool in `DIR_TMP`; choose a filesystem with sufficient space rather than a small RAM-backed temporary directory. 7D2D archives extract directly from that spool into `.yukibot/mod-uploads` beside the app's `Mods` folder. Staging stays outside mod discovery, requires the same filesystem as `Mods`, and is moved into place without copying asset files again. Cancelled and expired previews are removed; previews expire after 30 minutes, and background cleanup also removes abandoned staging directories after a restart. Only one mod request is received or prepared at a time per node.
- Reverse proxies must allow the mod request size, including multipart overhead (8,590,983,168 bytes with the default settings), and stream uploads to the node so authentication happens before a long transfer. For Caddy, apply a matching `request_body` allowance to `/api/node/apps/*/mods/upload` and `/api/node/apps/*/mods/upload/inspect`; retain the normal limit elsewhere. For nginx, set an adequate `client_max_body_size` and disable `proxy_request_buffering` for these routes. Avoid an absolute transfer timeout; idle and upstream response timeouts must accommodate the connection and archive preparation.
- Unauthenticated node API access is allowed only in `INDEV` or when `ALLOW_UNAUTH_NODE_API=true` is explicitly set.
- `MOD_WEB_DISCORD_CLIENT_ID` and `MOD_WEB_DISCORD_CLIENT_SECRET` enable Discord login for the mod web UI.
- The Discord OAuth redirect defaults to `{MOD_WEB_PUBLIC_BASE_URL}/auth/discord/callback`; override it with `MOD_WEB_AUTH_REDIRECT_URL` only when Discord is configured with a different public callback.
- `MOD_WEB_SESSION_CACHE_DIR` defaults to `.cache/mod_web_sessions`; Portal persists browser sessions and pending OAuth state there so Portal restarts do not force users to sign in again. The cache directory must be private to the service account; group- or world-writable directories are rejected.
- `/mod-web/mirrors` is available only on the standalone Portal profile to `user` access and above. It can publish validated snapshots from public GitHub/GitLab repositories or uploaded ZIP archives; owners manage their own mirrors and `admin` access can manage all of them.
- `MIRROR_STORAGE_DIR` defaults to `mirror_data` on Portal only. It holds the mirror catalogue, immutable upload sources, and the currently published snapshots, so it must be persistent storage on the Portal host. Discord bot profiles neither create this storage nor expose mirror routes.
- ComputerCraft clients fetch a public Portal mirror at `/mirror/v1/projects/<mirror-id>/manifest.json` and `/mirror/v1/projects/<mirror-id>/files/<path>?revision=<manifest-revision>`. Manifest responses revalidate on every check; revision-qualified files are immutable and Portal retains the latest four snapshots for a safe update retry.
- Each published mirror has a **ComputerCraft setup** action with a recommended `wget run` bootstrap command. When its snapshot has a top-level `startup.lua`, it creates a Yukibot-managed root `startup.lua` only when the computer has no existing startup file; on every boot it attempts to update, then starts the mirrored app even if Yukibot is unavailable. The dialog provides a shared dispatcher snippet for integrating with an existing startup.lua instead. The bootstrapper records its managed files under `/.yukibot_mirrors`, only replaces files it installed, and retries once if a snapshot changes during an update.
- Portal checks branch-tracking Git mirrors daily. Initial checks are deterministically staggered across the day, and the Portal scheduler handles one due mirror every 15 seconds. It resolves the branch first and only downloads an archive when the published revision has changed.
- To refresh [Satisfactory blueprint icons](frontend/APP_SHELL.md#local-game-icons), run `dotnet run --file tools/export-blueprint-icons.cs` locally after a game update. The next frontend build includes the exported artwork in the normal deployment archive.
- `rupdater.py --release --restart` commits non-ignored local changes after prompting for a required release message and deploys the resulting local commit. Each target keeps its last activated release in `.yukibot/deployment.json`. Only after its restart and applicable readiness checks succeed does the updater atomically publish the new SHA, optional tag, target, activation time and source paths. Existing schema-v1 manifests need no migration. After smoke-testing, push that exact commit and any tag to GitHub.
- Before writing live files on each target, every update records `.yukibot/deployment.pending.json`. The updater checks that this file still matches the attempt before promoting or clearing it. A successful partial update clears it after dependency sync and any requested restart and readiness checks. It leaves the activated release unchanged.
- If a run stops, targets already activated keep their new release. Updated targets that have yet to finish stay pending, including those still waiting to restart. Fix the failure and rerun `rupdater.py --release --restart` for the affected targets, or repeat the whole rollout. Keep the pending files in place. A retry uses both manifests to remove stale files from the previous release and interrupted attempts after a successful transfer.
- All update modes skip the top-level `checks/` and `work/` directories. Releases still commit changes there locally. Cleanup removes only previously listed files absent from the incoming release. Files created separately on the host stay in place.
- Git ignores the optional training video at `resources/videos/RickRoll.mp4`. The updater compares SHA-256 checksums and sends changed content only to `portal`. A missing local file leaves the remote copy intact. An empty file stops the Portal update.
  For quick playback, use a non-fragmented MP4 with the index at the front. To repackage an H.264/AAC source without re-encoding, run the following from the repository root.

  ```sh
  mkdir -p resources/videos
  ffmpeg -i input.mp4 -c copy -movflags +faststart resources/videos/RickRoll.mp4
  ```
- Updater service restarts restore the managed apps that were running on each node. Add `--no-auto-restart` to leave those apps stopped, for example `rupdater.py --restart --no-auto-restart`. Capturing running apps requires the node API to be available; a failed capture stops before restarting that node.
- `rupdater.py` reads remote targets from ignored `rupdater.targets.json`; copy `rupdater.targets.example.json` to create it and run `chmod 600 rupdater.targets.json`. Use `--targets-file path/to/targets.json` for another configuration. Set `password` to `null` or omit it to authenticate through your SSH agent or configured SSH key. Commands reuse the shared SSH connection and retain the configured authentication method if they need to establish a replacement connection.
- Every updater run writes `logs/rupdater.log` locally, including commands, file lists, build and SSH output, stages, prompts, errors, tracebacks, and the exit status. The previous two runs are kept as `logs/rupdater.1.log` and `logs/rupdater.2.log`. SSH passwords are passed through the environment; environment variables and archive input are not logged.
- VS Code and Konsole show a pinned bottom row with a Braille spinner, stage, target, and elapsed stage time. Long stages turn amber with `SLOW` and log one warning (service restarts after 20 seconds); this flags an unusually long wait. Live build and dependency output scroll above the row alongside update summaries. Commands and per-file deployment lists stay in the log. The footer adjusts to resizing, pauses for release-message input, and restores the terminal on exit, errors, and Ctrl+C. Redirected output uses plain stage messages.
- With no target arguments, the updater updates every configured installation. Pass target names to select a subset, for example `rupdater.py wakusei portal --check`. Names identify installations independently of `BOT_PROFILE`. Use lowercase letters, numbers and hyphens, beginning with a letter. Keep existing names to preserve release metadata identity. The remote `.env` supplies each installation's bot profile.
- Releases archive the recorded Git commit directly. Regular and `--all-tracked` updates snapshot the working tree once. Both partial modes stop before changing remote tools or files if any selected target has a pending update or its activated revision differs from local HEAD. Use `rupdater.py --release --restart` to recover or move between revisions. Installations with neither manifest skip the revision check. All modes that connect to a remote reject empty or malformed manifests and manifests belonging to another target.
- Run one update at a time per installation. Selected names must refer to distinct installations. Remotes need `sha256sum` and `mv` with `-T` support for manifest handling. Allow space for one temporary archive in `.yukibot/` on each target. The updater checks its byte count before extracting files.
- Before transferring application files, the updater checks each SSH account's tools once. It upgrades older `uv` installations to the build machine's version with `uv self update`. This affects all projects sharing the account. Newer versions stay in place. Use `--no-uv-update` to manage `uv` separately. The environment checks still run.
- The updater checks each installation's `.venv` against the archived `pyproject.toml`, `uv.lock` and exact build Python version. It ignores account overrides for the uv project, environment path, working directory and Python selection. If changes are needed, it tests the install in a temporary sibling directory. This requires write access to the parent directory and the adjacent `hikari_editor` checkout. After all targets pass, it transfers files and runs `uv sync --locked --python <build Python version>` in each live directory. A failed preflight can leave tool updates and cached downloads in place. `--check` and `--dry` are local previews and skip remote checks.
- Plan downtime during the rollout. The sync can replace a running service’s virtual environment. Follow the [data authority migration and rollback instructions](#data-authority).
- Each target requires `host`, `user`, `remote_root`, and `restart_command`. Optional `restart_phase` is `first`, `normal` (the default), or `last`: configure Yuki as `first` and Portal as `last`, with other nodes in between. Targets within each phase follow configuration order, regardless of command-line selection order, with a five-second gap between restarts. After restarting an authority host, the updater also waits up to five minutes for its authenticated `/authority/health` endpoint to report readiness and revision-checked settings support. The new process must consume its pending restart marker before a health response is accepted, so an asynchronous restart cannot pass on the old process's health. A process timeout also bounds a stalled network probe. Connection failures, startup errors, and older authorities retry; authentication errors and invalid health responses fail immediately. A failed readiness check stops further restarts and closes the SSH sessions; files already transferred are left in place. The remote runtime configuration identifies authority hosts, so no additional target settings are required. Existing configurations should add the restart phases to Yuki and Portal. Unknown fields, invalid settings, empty target sets, and duplicate JSON keys fail before building or connecting.
- New deployments only need a configuration entry; no fixed target list or complete set of bot profiles is required. Add Reina when her server is provisioned. The updater currently runs on Linux and deploys to POSIX remotes; Windows Server deployment support is a later step.
- The About page and node status pick up the last activated release without a second restart. `MOD_WEB_BUILD_SHA` remains an optional fallback until the first activation.
- Normal sign-ins use a browser-session cookie with a 16-hour server expiry. “Remember me” uses a persistent cookie with a 30-day absolute expiry.
- Mod web browser sessions authenticate as Discord user IDs and use `Access_Control` for permissions. `visitor` access includes chat, mod catalogues and permitted downloads. The wider management tools require `user` or higher.
- `BYPASS_WEB_AUTH=true` skips Discord web auth only when `INDEV` is also set. It is intended for local development and is ignored outside `INDEV`.
- When the standalone portal hosts the web UI, sibling nodes do not need Discord OAuth credentials; the portal reads their Node API with short-lived `NODE_API_TOKEN_SECRET` bearer tokens. Remote downloads are streamed through the portal, so those bearer tokens never enter browser URLs. [Transfer notifications](frontend/APP_SHELL.md#file-transfers) show preparation, byte progress and processing across signed-in pages. “Transfer sent” means Portal finished sending the response. The browser handles saving the file.
- Portal forwards HTTP range requests for download resume. Nodes retain generated downloads for up to 24 hours within a 64-file / 32 GiB cache per service; eviction or a service restart can require a fresh download. Each retry checks current access, and an `If-Range` validator prevents combining different file revisions. Save uploads authenticate before receiving the body, allowing an accepted transfer to outlast its short-lived token.
- Console and chart updates pause on hidden surfaces and wait for browser acknowledgements before sending the latest pending update. Connection logs include reconnect duration, transport, optional browser-reported network estimates, transfer throughput and gaps between upload chunks. Update-volume summaries are logged at most once per minute per live surface, plus a final summary when it closes. These are application observations rather than a bandwidth test.
- Mods with a `download_block_reason` in their mod DB entry are listed in the web UI but excluded from downloads; 7D2D built-in mods are marked this way automatically.
- Mods supplied by Yukibot, such as 7D2D Bag Timers, use the **Yukibot** type and are excluded from client packs by default. Sudo users can change **Client pack** in mod properties. Their detected type and Settings-managed files remain protected.
- In 7D2D 1.4+, choose **Bag Timers** as the source in Settings to see four timers from **Loot & Drops**. These include **Zombie Lootbag Timer**, **Dropped Loot Timer** (spilled container/vehicle storage and Twitch loot), **Player Bag Timer**, and **Item Drop Timer** (brown inventory-drop sacks and other drops using the same creation timer). The dashboard slider starts at **Use default** and offers duration presets up to 24h, or 4h for item drops with additional 1m, 2m, and 5m stops. The numeric input beside the slider accepts any supported positive whole-minute duration. Choosing **Use default** preserves vanilla or overhaul durations. Saved changes require a server restart. Timers advance while their area is loaded. The game's separate drop-count cleanup still applies. Item Drop Timer affects new drops only and accepts up to 17,476 minutes, the native float countdown's safe whole-minute limit. Existing saved sacks retain their remaining time.
- Yukibot stores overrides in `.yukibot/bag-timers.json` and generates the protected, server-only `zzzz_Yukibot_BagTimers` mod after Undead Legacy. The first three timers use XML. Item Drop Timer additionally deploys a bundled DLL using the game's TFP Harmony installation; it reads configuration once at startup and patches the shared drop-creation argument. Returning to default leaves the DLL installed but inactive after restart. Clients need no extra mod, and vanilla dedicated servers can keep EAC enabled. Source, build instructions, and runtime checks are in [bag_timer_mod](apps/sevendays/bag_timer_mod/README.md).
- In Discord, use `/app manage` and select **Settings in Portal** to edit an app's settings in its [workspace](frontend/APP_SHELL.md#game-settings). Apps with a mod catalogue also show **Mods in Portal**. That link opens the [Mods table](frontend/APP_SHELL.md#mods) directly. Use the Portal to create or update instances and run console actions. Discord no longer offers whole-app downloads.
- **Manage Relay** sets the chat channel for the current Discord server. An app can use a custom channel in one server and the default channel in another. Removing an override restores that server's default if one exists. The relay uses one channel per server and up to two servers, with custom channels first.
- A Discord post reaches each linked two-way chat room and each running game that accepts chat. The bridge sends one copy to each paired Discord channel, even when several apps share the pair. One bot handles forwarding between shared defaults. Start a Discord post with `!` to skip the relay.
- Game and web messages stay with the originating app and its linked Discord channels. Web messages also reach that app's running game if it accepts chat. Sharing a Discord channel does not forward these messages to other games.
- In Minecraft worlds with ComputerCraft, edit **HTTP rules** under **HTTP & Proxy** in [workspace Settings](frontend/APP_SHELL.md#game-settings). Earlier rules take priority. Clearing the list saves a marked deny-all rule and leaves the HTTP switch unchanged.
- [Spawn Abundance](apps/sevendays/spawn_abundance.md) adjusts outdoor zombie and animal weights for vanilla and Undead Legacy. Use **Settings → Spawning** to edit entity and family weights, replacements and individual spawners. Define custom family members in `.yukibot/spawn-abundance.json`. A weight of **100%** keeps stock, **0%** suppresses and **200%** doubles the weight. The server-only XML modlet applies to new spawns after restart. POIs, quests, hordes, spawn counts and respawn intervals retain their own rules.
- Minecraft and 7D2D app pages show [Names](frontend/APP_SHELL.md#names) for enabled Villager Names, Eko’s Familiar Foes (Undead Legacy), and Rebirth Light mods. Switch between the mosaic and raw text to edit a group. **Save group** and **Discard** affect only that group. The editor preserves order and duplicate weighting. Raw input accepts commas or newlines, quoted names containing commas, and doubled quotes inside quoted names. Commas become spaces for mods whose native format cannot store them. Eko reloads each client’s local list within about five seconds after installation. Existing assigned names stay unchanged. Villager Names and Rebirth require a restart. Rebirth pools require at least one name. Saves preserve other settings and sibling pools, reject stale drafts, and invalidate the client-pack cache. Existing config read/write permissions apply to the editor. Naming settings and Collective’s shared defaults are left unchanged.
- Apps with `requires_client_name_files` enabled (currently 7D2D) also show **Download ZIP**. Anyone with mod-download access can download the saved native files, even without config read/write access. The ZIP contains only enabled naming mods’ required name/config files under their mod folders. Extract it directly into the client’s `Mods` directory and replace existing files. The matching naming mods must already be installed. Unsaved editor changes are excluded. Minecraft omits this download because its supported naming mod runs on the server.
- Downloadable mods may define `client_pack.policy` as `required` (the default), `optional`, or `alternative`. Optional mods start selected in the client-pack dialog.
- Alternative mods must share a non-empty `client_pack.choice_group`; every group requires at least two mods and exactly one entry with `client_pack.default_choice` set to `true`.
- For local multi-node testing, use `uv run python dev_cluster.py`. It launches Yuki, Erin, and Portal as separate processes with local loopback ports and gives you `start` / `stop` / `restart` controls in one terminal. It requires `YUKI_BOT_TOKEN` (or `BOT_TOKEN`) and `ERIN_BOT_TOKEN`; set `REINA_BOT_TOKEN` to include Reina. The legacy aliases `BOT_TOKEN_ERIN` and `BOT_TOKEN_REINA` are accepted by both the launcher and `reset_gcmds.py`, with the preferred names taking precedence in the launcher. Node API ports default to `8082` for Yuki, `8083` for Erin, and `8084` for Reina; override them with `DEV_CLUSTER_<PROFILE>_NODE_API_PORT`. Each bot supports `<PROFILE>_STARTED_CHANNEL`, falling back to the shared `STARTED_CHANNEL`. Add `--debug` to enable project debug logging for every member.
- The launcher starts Yuki first and waits up to five seconds for its authority service before starting the other members. This also applies to `start all` and `restart all`. If the check fails, the launcher warns and continues. Manual and scheduled restart requests relaunch only the requesting member. Crashes and explicit stops leave it stopped. Each dev member stores its restart markers and pending app restores under `.yukibot/dev-cluster/<profile>/`. Dev bots ignore the shared restore list in `configuration.json`.
- Only one launcher can run at a time, including with `--no-start`. If an interrupted launcher leaves a member running, `status` shows it as unmanaged. Use `start <name>` to replace it. The launcher checks the recorded PID, creation time and process group before signalling it. Stop older launchers before upgrading because their records lack creation times.
- Dev bots share `apps/<scope>/instances.json` and the installation directory. An app installed on one node appears on the others when they reload. Run or edit a shared installation from one node at a time.

All other bot profiles act as clients.

The `portal` profile also acts as a remote client.

- `BOT_TOKEN` is not required for `portal`.
- Set `DATA_AUTHORITY_HOST` to Yuki's public authority host.
- `PUBLIC_BASE_URL` / `MOD_WEB_PUBLIC_BASE_URL` should point at the portal host, not Yuki.
- The portal home page lists remote nodes from the shared bot registry; app and chat pages should be reached through `/mod-web/nodes/{node_name}/...`.
- `NODE_API_PORT` is usually not needed for `portal`.
- Portal accesses its own node API through loopback automatically. This works when Portal and Yuki share a public URL or host: no DNS or reverse-proxy change is needed for Portal's own maintenance page.

- `DATA_AUTHORITY_HOST` is the client-facing base host for the authority API. Prefer a full URL when you know the scheme, for example `https://wakusei.apasz.com`.
- If `DATA_AUTHORITY_HOST` is a bare host and `PUBLIC_BASE_URL` is explicitly set, the authority client inherits that scheme. Otherwise bare hosts default to `https`.
- If `DATA_AUTHORITY_HOST` is omitted in remote mode, an explicit `PUBLIC_BASE_URL` is used instead. The autogenerated fallback `PUBLIC_BASE_URL` is not used for remote authority discovery.
- `DATA_AUTHORITY_PORT` is an optional override for the public authority port.
- `DATA_AUTHORITY_CACHE_DIR` defaults to `.cache/authority`.
- `DATA_AUTHORITY_TIMEOUT_SECONDS` defaults to `2`.
- Remote authority clients require `https` by default. In `INDEV`, Yukibot permits `http` authority endpoints so locally spawned sibling nodes can talk to the loopback authority server.

On Yuki, the public authority endpoint also falls back to `PUBLIC_BASE_URL`, but the server bind address is configured separately.

- `DATA_AUTHORITY_BIND_HOST` and `DATA_AUTHORITY_BIND_PORT` control where the local authority server listens. They default to `127.0.0.1:8081`; the public authority endpoint is separate metadata used by clients.
- If you are fronting Yuki with nginx, point clients at the public URL and proxy `/authority/*` to the local authority server.

### Bot Configuration

- `OAuth` stores the current bot's local guild/user OAuth override URLs.
  Missing keys mean the install type is not supported. Present keys with `null` values mean the URL should be autogenerated.
- `KnownBots` stores structured metadata snapshots reported to Yuki by sister bots.
- `app_installer.allowed_scopes` limits which games you can install on a node. Omit it or use `null` to allow all supported games. Use `[]` to disable installation. To allow specific games, list their scopes, for example `["beammp", "factorio"]`. The node API enforces this policy.
- Each node accepts one app install at a time. Different nodes can install concurrently. The installer shows availability and links to the selected node’s active or most recent install.
- Nodes keep the latest install status and up to 100 sanitised log lines in memory until another install starts or the node restarts. Closing the browser or restarting Portal leaves work on the node running.
- Bulk metadata discovery and apply run per app. Results remain in memory for one hour and belong to the specific instance that produced them.

### Game update API

Open **Update** beside the installed version or **Game update** in Properties. Both Portal and the owning node require Sudo or Root. The [API contracts](web_api/update_routes.py) are under `/api/workspace/{node_name}/{app_name}/update`.

- `GET /catalogue` returns the installed and saved branches, available releases, a revision and the latest attempt. The default (`?refresh=auto`) reuses publisher data for up to three hours. **Refresh** (`?refresh=true`) reuses it for up to 15 minutes. Both windows start at the last successful publisher check. Use `?refresh=false` for local state and progress only. Checks never install anything.
- `POST /start` accepts `action` (`update` or `verify`), `revision`, `expected_branch_id` (saved) and `update_branch_id` (requested). The server must be stopped. The node rechecks releases and returns HTTP 412 for stale reviews. Refresh and review again before resubmitting. Set `confirm_downgrade` only after reviewing a possible downgrade.
- **Update** saves the target after the installation succeeds. If the installed release is unknown or unavailable, run **Update** before **Verify**. See below for confirmed custom Steam installations.

| Provider | What Verify does |
| --- | --- |
| BeamMP | Reinstalls the same server version. Both Update and Verify replace only the executable. |
| Factorio | Reinstalls the latest headless release on the installed channel. The version can change. |
| Minecraft | Reinstalls the saved Fabric, Forge or NeoForge build on a managed server. The publisher must still list the build. |
| SteamCMD | Checks and repairs files on the installed branch. The build can change. |

Each node caches public BeamMP, Factorio and Minecraft releases in memory and shares anonymous Steam listings by Steam app ID. Signed-in Steam listings stay with their installation. A failed check blocks submissions until a successful retry. Opening the drawer still reads the local installation, server state and permissions.

The node owns the job and retains only the latest attempt in memory. Closing the client does not cancel the job. Shared app events carry the action and progress percentage. Detailed output respects the instance’s Root-only log policy.

Before it changes installed files, the node creates `.yukibot-update-pending` in the instance directory. If an operation stops after files may have changed, the marker blocks launches across restarts. Only a successful Update clears a prior failure.

Release checks, failed downloads and rejected archives do not block a healthy server. If the BeamMP executable changes during the download, Yukibot keeps the changed file. Refresh and review the target again.

### SteamCMD update targets

Discovery, fresh installs and updates resolve relative SteamCMD paths and shell scripts from the directory containing the node’s `configuration.json`. Absolute paths stay unchanged. Bare executable names such as `steamcmd` use `PATH`.

The installer accepts anonymous branch listings up to 12 hours old. Starting Update or Verify always requests fresh metadata. Steam installs the current build on the chosen branch. A lower Steam build ID, a switch with incomplete build metadata or an unlisted target requires downgrade confirmation.

Where the game permits it, send `custom_branch=true` for an unlisted target with an optional `beta_password`. Steam must confirm the exact branch in the installed manifest’s `MountedConfig`. A successful Update saves supplied passwords in the instance’s `steam_update.branches` configuration. Protect the instance file and its backups.

For a hidden branch, `custom_verify_available` requires the mounted branch and build to match the last successful custom Update. Send `custom_branch=true` to verify that target. If Verify changes the build, another explicit Update is required before the next hidden-branch Verify. Configuring a branch or password alone never establishes eligibility.

Fresh 7 Days to Die instances offer **Vanilla** and **Undead Legacy** installation profiles. Undead Legacy currently pairs game 2.6 (`v2.6`) with UL 2.7.40. It downloads both pinned official release archives, or accepts an absolute path to a complete ZIP already on the selected node. Existing instances cannot be converted. The regular Steam updater is disabled for this profile while overhaul updating is deferred.

Open **Configs → Platform Config** to edit `platform.cfg`. EOS support ended on 14 December 2026 for game versions before 3.0. For these versions, new installs, Steam updates, verification and Undead Legacy repairs set `crossplatform=NONE`. This includes Alpha branches. Updates to 3.0 or later keep your previous setting. Yukibot does not migrate profiles automatically.

PSN requires EOS. When `crossplatform=NONE`, Yukibot removes stale `PSN` entries from `serverplatforms` on startup without changing player identities or saves. Setup, backend migration and Undead Legacy repair apply the same rule. You can export a client pack before the next start. Export checks the repair in memory and leaves the server file untouched.

If `PSN` is the only platform listed and EOS is disabled, startup and client export stop. Replace `PSN` with the appropriate platform in **Configs → Platform Config**. The editor rejects `PSN` while EOS is off.

The editor warns that changing EOS/Steam identity can make existing characters appear reset until their player saves are migrated. Both vanilla and UL client packs include matching PC platform configuration and setup/profile guidance. Vanilla retains its mod layout with `overrides/platform.cfg`. UL supplies it at the game root. Older clients must also disable EOS. Startup notifications wait for world loading and registration with every enabled server platform. Registration failures report a startup error.

7D2D **Properties → Instance actions → Migrate player profiles** moves EOS/Steam characters, companion map files, player records, land claims and access lists. All saves and the server backend switch are selected by default; individual saves and players can be excluded. Existing native IDs, profile metadata, authentication logs and retained mappings supply account suggestions; unresolved or ambiguous accounts require an explicit destination ID. Review is required, and replacing an existing destination requires explicit consent. Both save-write and platform-config write permissions are required. The server must be stopped; migration excludes startup, updates, repairs, config/save writes and instance deletion. A checked backup is created under `.yukibot/profile-migrations` before changes, failures roll back, and interrupted transactions recover before another launch. EOS destinations remain unavailable on retired game versions.

Undead Legacy migrations also transfer skills and journals in `ulmPlayer.dat` and `ulmPlayer.dat.bak`, including older account/character-name keys. Existing destination UL records require explicit replacement; malformed or unsupported data blocks migration before writes. Skill and journal payloads remain intact. The pinned UL 2.7.40 format is supported; `ulmWorld.dat` has no Steam/EOS account keys and is preserved unchanged.

Already migrated characters appear as **Repair UL data** rows when their retained per-save mapping identifies UL records still using the old account. Review and execute these through the same dialog. The destination is fixed to the recorded identity; repairs leave character files, maps, player/admin XML and UL sections without old source data intact. Conflicting newer destination progression requires explicit replacement, with checked backups and rollback.

The managed server-only **Yukibot Profile Migration** mod transfers stored ownership as game readers load containers, vehicles, drones, turrets, traps, signs and waypoints, including UL trap/power-trigger readers and UL's replacement container reader. Keep it enabled for world areas not yet revisited; custom mod ownership formats may need separate repair. Each migrated save retains `.yukibot-profile-identities.json`, so include that file when copying or exporting saves. Startup regenerates the runtime mapping from these per-save histories. Known identity pairs support reverse migration without retaining two active copies of a character. Runtime build and validation instructions are in [the profile mod README](apps/sevendays/profile_mod/README.md).

The shared 7D2D Settings editor exposes **Enemy Spawning**, **Blood Moon Enemy Count**, **Chunk Reset Time** (`-1` / Disabled prevents resets), and **Persistent Player Profiles**. Enemy spawning and Blood Moon count use separate properties through game 2.6, including Undead Legacy. From 3.0 b259, the [Sandbox tab](frontend/APP_SHELL.md#7-days-to-die-sandbox) shows the last captured rules and lets authorised users save a **Sandbox Code** for the next start. The Undead Legacy group uses the in-game label **Heat Map Screamers**, and its trader mission cooldown is measured in in-game days. Defaults match the pinned UL 2.7.40 runtime: 5 wandering-horde enemies and a 30-day trader mission cooldown; explicitly configured values are preserved.

The 7D2D **Game Time** badge highlights blood-moon warnings and active hordes through the following dawn, using the running server's schedule and daylight setting. Tooltips show the next scheduled blood-moon day as `BMD: 120` until warning time, then `BM Warning` or `BM Active`. Enabled VagrantStorms instances also track random storms and permanent Nomad Clock hordes through the mod's status command, and respect its setting that disables vanilla blood moons. Missing, invalid, or stale horde replies show an unavailable status; the clock disappears after fifteen seconds without a time reply.

The 7D2D **Console** tab includes **Set Blood Moon Day** for an absolute in-game day number, such as `42`. It sends `setgamestat BloodMoonDay <day>`, requests the updated day for the **Game Time** badge, and requires the same access as **Set Time**. Verified builds are game 1.4 b8, game 2.6 b14 (vanilla and Undead Legacy), and game 3.5 b10/b16. Run it before the horde starts. The selected day survives save/load while frequency and range remain unchanged; connected clients' warning visuals may lag behind the server's schedule.

7 Days to Die exposes **Map Rendering** in Settings (`EnableMapRendering` in `serverconfig.xml`). Enabling it also enables **Webdashboard** (`WebDashboardEnabled`): the shipped renderer initialises when the game's web server starts. The settings UI shows a toast explaining the automatic change before saving. Webdashboard stays enabled while Map Rendering is enabled; disabling Map Rendering leaves Webdashboard enabled. Restart the game server after changing these settings, then join and explore to generate tiles. The **Map** API advertises support for 7D2D and reports whether rendering is disabled, a restart is required, or explored tiles have not appeared yet. It discovers usable tiles automatically. It reads the game's shared explored map directly through the authenticated node API, including Undead Legacy's save layout.

Unrendered areas remain blank. The map includes pan, zoom, periodic tile refresh, shared dashboard annotations, and named online-player markers. Click a player or their name to centre the map without changing zoom. The coordinate readout shows the cursor position, or the map centre on touch devices, using north/south and east/west coordinates. Player positions reuse the existing five-second console poll and expire after fifteen seconds without an update; disconnected players disappear on the next successful poll. Positions are hidden when the game or console connection stops, and belong only to the running save.

An open map detects save changes and selects that save's tiles and annotations. Existing rendered tiles remain viewable while the game is stopped, provided Map Rendering remains enabled. The map does not expose the full generated world. The page checks readiness and save selection every fifteen seconds.

Open **Index** to find a player or annotation. Pin the list on desktop or open it as a bottom sheet on mobile. **Fit terrain** frames explored areas and **Go to coordinates** accepts positive north/east and negative south/west values. This browser remembers pinning, label visibility and 45° snapping per user and app, with centre and zoom stored separately for each save.

Choose **Point** or **Line** to draw. Select a saved annotation to change its label or colour, move the point, reshape the line or confirm deletion. Escape cancels a draft. Failed saves retain your work. If someone changed the original, you can discard your draft or save it as a new annotation when you have creation access.

7D2D terrain uses a shared, fifteen-second tile index, restricted to the current viewport. Unexplored tiles make no PNG requests, and only changed tile revisions are downloaded. PNGs and indexes use authenticated private conditional requests; slow, incomplete, or failed replacements keep the last good image. Player, annotation, metadata, and terrain updates run independently, with annotations checked every fifteen seconds. Refreshes reuse existing player markers and unchanged annotations. World selection and Refresh keep the latest request when an update is already running. Leaving the app page cancels pending map requests and background work.

The workspace Map API starts at `/api/workspace/{node_name}/{app_name}/map/manifest`. A ready map exposes only the configured save. Settings, players, tiles, and annotations live under `/worlds/{world_name}` relative to that API. The node rechecks the selected save on each request. Squaremap links remain external.

Visitors can read shared annotations. Users can create them. Only their creator or an admin can edit or delete them, and each change requires the current revision. Annotations live in `.yukibot/map_annotations.json` and follow the world and save names across restores and replacements. The first successful write upgrades existing files. Admins can manage older annotations with no recorded creator.

The [Svelte Map tab](frontend/APP_SHELL.md#map) loads the bundled Leaflet client on first use. Run the client regression tests with `pnpm --dir frontend test src/map`.

The UL profile keeps game, mod, and user data inside the app folder, disables EAC, and includes `start_undead_legacy.sh` for standalone launches after copying the folder. Failed or cancelled installations remove their unfinished app folder; reusable downloads remain in the node's `opt/app-install-downloads` cache for 72 hours after their last use, with hourly expiry cleanup.

Managed UL client packs support Windows and Proton. Extract the ZIP into a matching Windows game installation, beside `7DaysToDie.exe`: it includes the complete managed overhaul and selected add-ons under `Mods/`, the pinned BepInEx/Doorstop runtime at the game root, an optional `Start Undead Legacy.cmd` launcher with EAC disabled, and `README-Undead-Legacy.txt` with installation and Proton instructions. Proton users launch through Steam with `WINEDLLOVERRIDES="winhttp.dll=n,b" %command%` and EAC disabled in the game launcher. Native Linux clients are deferred.

The client runtime uses the official release's configuration defaults and verifies loader binaries against pinned sizes and SHA-256 digests. Server BepInEx settings, logs, caches, saves, and dedicated-server launchers are excluded. Client overrides are placed relative to the game root; Windows-incompatible names and conflicting archive paths are rejected. UL remains protected in mod management, while its files, version, loader, launcher, and instructions participate in client-pack publication hashing. Recorded asset digests are verified during that same hashing pass. Existing UL packs need republishing after this layout change.

### Minecraft RCON setup

In the instance's `server.properties`, set `enable-rcon=true` and set `rcon.password` to the same value as `APP_COMM_PASS` on the Yukibot node. Yukibot uses RCON for console commands and player counts.

Yukibot connects to `localhost` unless the instance specifies `api_host`. It uses `api_port` if set, then `rcon.port` from `server.properties`, then `25575`. If you run several instances on the same host, give each a distinct `rcon.port` and keep any `api_port` override in sync.

### Satisfactory first claim

New Satisfactory servers are claimed from the game client. Use the admin password entered during installation when claiming the server; Yukibot waits for that claim and enables API management automatically afterwards.

If you configure `api_token`, Yukibot checks it by reading server options. A failed check stops the connection. Leave `api_token` unset to use the admin password.

### ETS2 and ATS first setup

Euro Truck Simulator 2 and American Truck Simulator dedicated servers install and update through SteamCMD. New installs enable Steam updates automatically. For existing instances, configure `steam_update` in the instance configuration. Use the game update API to change the target branch. Each Yukibot instance receives an isolated data home and its selected connection port; the query port is the next port number. Permit both TCP and UDP for that pair (the default is 27015/27016).

SCS requires a package pair exported by a matching game client. Enable the developer console, load a map and run `export_server_packages`. The [Saves API](frontend/APP_SHELL.md#saves-api) accepts `server_packages.sii` and `server_packages.dat` together in one upload. Yukibot blocks startup until both non-empty files are present.

For a persistent Steam server identity, create a Steam Game Server Login Token from **Properties → Instance actions → Steam login token**. Tokens must use the game App ID, not the dedicated-server App ID: ETS2 is `227300` (server `1948160`), and ATS is `270880` (server `2239530`).

The **Mods** tab lists mods from `server_packages.sii`, including Workshop links and whether players need each mod. Names may be truncated by the game export. Sudo users can add shared descriptions in **Properties**. To change the package list, update your in-game mod setup, export again, then replace both package files in **Saves**. Optional mods are shown as optional only when **Settings → Optional Mods** (`mods_optioning`) is enabled.

Chat relay is one-way: Yukibot forwards `[MP] [Chat]` entries from `server.log.txt` to the web chat and configured Discord channels. SCS omits the sender's identity, so messages appear under **Unknown player**; name-like prefixes remain part of the message. Standalone built-in quick-reply tokens are translated to English using the replies shared by ETS2 and ATS; unknown tokens and tokens embedded in ordinary text are preserved. Duplicate join/leave chat entries are held for up to 250 ms and suppressed only when immediately followed by the matching player event. Timestamped pairs must also be within 250 ms in game time; unmatched text is forwarded.

The dedicated server has no supported console or RCON interface for sending Discord/web messages or restart announcements into the game. Moderator commands must be entered through an in-game client; see [SCS's dedicated-server documentation](https://modding.scssoft.com/wiki/Documentation/Tools/Dedicated_Server).

### Adding game adapters

Each `apps/<scope>/__init__.py` exports `APP_REGISTRATION`, an
`apps._registry.AppRegistration` containing the adapter class and an
`apps._installation_models.AppInstanceTemplate`. The adapter's `cfg_cls` selects
its configuration model. Discovery uses this explicit export.

Keep default paths, ports, required installation inputs, request validation and
post-install processing in the adapter's template. Steam-backed adapters also
export `STEAM_UPDATE_PRESET` and pass its `build_config` method as the template's
`steam_update_factory`. For native releases, set `native_releases` to an async
discovery function returning `NativeInstallRelease` entries with the default
first. See [BeamMP](apps/beammp/releases.py) for a staged binary install.
New games do not need entries in `App_Manager`.

`apps._admission.AppAdmission` owns start admission and reservations.
`apps._instances.AppInstanceStore` owns instance metadata writes; game settings
use `prepare_instance_config_update` when committing metadata with other files.
The scope directory and JSON entry key determine instance identity. Templates
carry instance settings, and canonical instance IDs take precedence over aliases.

Discord app and voice admin editors dispatch actions by feature family while
keeping their existing enums and session codecs. `voice_speech.SpeechNormaliser`
uses explicit rule snapshots; Discord mention lookup and asynchronous link
resolution remain in `cmd_voice_runtime`. `cmd_voice_synthesis.VoiceTTSSynthesis`
renders WAV audio independently of playback and owns synthesis subprocess cleanup.
The voice service follows one inheritance path through runtime, core, synthesis,
and model ownership. Shared link rendering lives in `voice_links`.

Voice substitution and pronunciation sources accept Unicode and symbols, with
one whitespace-free token per rule. Matching uses canonical Unicode equivalence
and case folding unless a substitution is case-sensitive; accents remain
significant. Saved sources that normalize to the same key are reported as errors.
English remains the default for slang and spoken labels. Fuzzy autocorrection
only considers ASCII words; explicit rules support the full range of scripts.
Long sources remain selectable in the voice editors; slash-command autocomplete
only lists sources that fit Discord's 100-character choice limit.

### Regression Checks

Regression tests live in `checks/` and use the `*_check.py` naming convention.
Run the complete suite with:

```bash
BOT_PROFILE=yuki uv run pytest
```

### Type Checking

```bash
uv run basedpyright
```
