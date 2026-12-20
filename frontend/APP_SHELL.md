# App shell design notes

## Current behaviour

Svelte mounts inside the existing NiceGUI page. This keeps the editors, dialogs and their drafts in the same document. If the bundle is unavailable the existing page remains usable.

Choose **App header** under **Settings → Appearance**. The preference applies to the whole account and does not require permission to edit an instance.

| Mode | At the top | While scrolling |
| --- | --- | --- |
| Auto (default) | Library | Collapses smoothly into the pinned compact header. Reduced motion switches directly between sizes. |
| Library | Full illustration | The banner scrolls away. Tabs stay pinned. |
| Compact | Short illustration | Identity, live activity and tabs stay pinned. |

All modes scroll the information strip and controls away. Auto crops a fixed-height banner so scrolling cannot change the height of the document. The icon follows the installation profile, and the instance retains its own title font and colour.

**Node**, **Version**, **Resources** and **Relay** open detailed popovers. The strip uses a 32 px minimum height on desktop and 44 px for touch or small screens. Its left edge mixes 7% of the node colour into the surface, using the same role colour and cached fallback as Home. Without a node colour it stays neutral. CPU and RAM show startup costs in parentheses when they differ from running costs. Unknown data, unsupported capabilities and measured zeroes have distinct displays.

The power control takes the remaining space beside fixed-width Properties and Kill buttons. Permissions come from the server. Kill requires confirmation in Svelte. Properties opens the existing editor in a right-hand drawer, full width on phones. Closing and reopening it preserves edits. Old `?tab=properties` links open the drawer over the default tab.

## Live activity

The [workspace contract](../web_api/workspace_shell.py) keeps the four named fields separate from the activity list. The server applies provider visibility rules and converts game time to numeric day and hour. For running instances with a known player count, players appear first. Warnings have priority when space is tight. Remaining readings stay in provider order. **+N** indicates overflow. Select the row for the complete list, including details and available player names. No timers rotate values or move the tabs.

| Example | Possible live information |
| --- | --- |
| Stopped | No current readings |
| Minecraft | Players, world day |
| 7 Days to Die | Players, game day and hour, blood moon warning when reported |
| Factorio | Players, map age, evolution when available |
| Satisfactory | Players, day, tier and active schematic |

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
