# App artwork

Local artwork for built-in app adapters and installation profiles. Steam images
are the original 32px app icons. BeamMP and Undead Legacy use the 64px frames
from their official favicons. Minecraft uses Mojang's sample resource-pack icon.

| Scope or profile | Source |
| --- | --- |
| `ats` | [American Truck Simulator on Steam](https://store.steampowered.com/app/270880/) · [image](https://shared.fastly.steamstatic.com/community_assets/images/apps/270880/2aec8af4b4b23cb6054d9aea06194621cdd66945.jpg) |
| `beammp` | [BeamMP](https://beammp.com/) · [favicon](https://beammp.com/favicon.ico) |
| `ets` | [Euro Truck Simulator 2 on Steam](https://store.steampowered.com/app/227300/) · [image](https://shared.fastly.steamstatic.com/community_assets/images/apps/227300/adc18a4fc9adc0330144b76d61cbda68bb2394a0.jpg) |
| `factorio` | [Factorio on Steam](https://store.steampowered.com/app/427520/) · [image](https://shared.fastly.steamstatic.com/community_assets/images/apps/427520/267f5a89f36ab287e600a4e7d4e73d3d11f0fd7d.jpg) |
| `gmod` | [Garry's Mod on Steam](https://store.steampowered.com/app/4000/) · [image](https://shared.akamai.steamstatic.com/community_assets/images/apps/4000/68078a0db9730232d72798ff40edda3fa38c512c.jpg) |
| `minecraft` | [Mojang's Bedrock samples](https://github.com/Mojang/bedrock-samples/blob/main/resource_pack/pack_icon.png) |
| `satisfactory` | [Satisfactory on Steam](https://store.steampowered.com/app/526870/) · [image](https://shared.fastly.steamstatic.com/community_assets/images/apps/526870/ee3406fe5ec813b1987ad67e37e5cd6fb4f620e6.jpg) |
| `sevendays` | [7 Days to Die on Steam](https://store.steampowered.com/app/251570/) · [image](https://shared.fastly.steamstatic.com/community_assets/images/apps/251570/f6515dd177b2992aebcb563151fbe836a600f364.jpg) |
| `undead_legacy` | [Undead Legacy](https://ul.subquake.com/) · [favicon](https://ul.subquake.com/images/favicon.ico) |

Home and the workspace use the Minecraft icon for Vanilla and servers with no detected loader.
Chat uses the same artwork as a fallback for game and system messages. Loader changes update
all three views. The installer only offers loaders supported by the selected node and release.
The bundled Fabric logo omits the original file’s EXIF data and timestamp.

| Server software | Source |
| --- | --- |
| Fabric | [Fabric logo](https://fabricmc.net/assets/logo.png) |
| Forge | [Forge touch icon](https://files.minecraftforge.net/static/images/apple-touch-icon.png) |
| NeoForge | [NeoForged project icon](https://neoforged.net/img/authors/neoforged.png) |
| Quilt | [Quilt project icon](https://quiltmc.org/favicon/android-chrome-192x192.png) |
| Legacy Fabric | [Legacy Fabric logo](https://legacyfabric.net/res/img/logo.png) |

Svelte callers use `AppIcon` with an app scope, optional installation profile or
Minecraft `software`, and a size of `small`, `medium`, `large` or `fill`. Artwork lookup lives in
`frontend/src/lib/app-icons.ts`.
Custom icons take precedence. If a custom icon fails to load, the current built-in
icon appears until the URL changes or the browser reconnects. Missing or broken
built-in icons use a generic app symbol. Add artwork and its lookup entry when
adding an app adapter.
