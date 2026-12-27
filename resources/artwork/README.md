# Yukibot artwork

Keep artwork organised by its role rather than its file format.

| Folder | Purpose |
| --- | --- |
| [cats](cats/README.md) | Yukibot's mascot illustrations, compact faces, perches, cable scenes, optional animation, preview and generator |
| [apps](apps) | App banners. Register game or installation profile art in the [workspace artwork catalogue](../../frontend/src/lib/workspace/artwork.ts). |
| avatars | User avatar fallback SVG template and its PNG reference; account-specific accents are applied by `web_dash/avatars.py` |
| minecraft | Default skin head SVG template and recipe toolbar art. Skin textures remain in `resources/minecraft_default_skins`. |
| factorio | Generation planet and resource sprites from Factorio and Space Age by Wube Software. The first square of each PNG contains the full-size icon. |

The recipe headings and stack counts use [Minecraft Regular](minecraft/minecraft-regular.ttf)
by [DjDCH](https://djdch.com), based on the design by Notch, distributed
unchanged under [CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/).

Publisher-provided app branding lives in [resources/app-icons](../app-icons/README.md).
Local power-level avatar overrides remain in `resources/icon`.

The application uses the static files in `cats/pages`. `web_api/status_content.py`
loads status illustrations, and `frontend/src/About.svelte` imports the About
illustration. Offline nodes share `cats/pages/framework_error.svg`; do not add a
duplicate node-offline asset.

Use [the cat preview](cats/preview.html) to browse the variants. The sign-in page
uses the interactive perch from `cats/live` through [the Svelte attachment](../../frontend/src/lib/resident.ts).
Toolbar and action glyphs remain in `frontend/src/lib/Icon.svelte`.
