# App artwork

Local artwork for every built-in app adapter. Images retain the respective
publishers' and projects' branding. Steam icons are the original 32px app icons;
BeamMP uses the 64px frame from its official favicon, and Minecraft uses Mojang's
sample resource-pack icon.

| Scope | Source |
| --- | --- |
| `ats` | [American Truck Simulator on Steam](https://store.steampowered.com/app/270880/) · [image](https://shared.fastly.steamstatic.com/community_assets/images/apps/270880/2aec8af4b4b23cb6054d9aea06194621cdd66945.jpg) |
| `beammp` | [BeamMP](https://beammp.com/) · [favicon](https://beammp.com/favicon.ico) |
| `ets` | [Euro Truck Simulator 2 on Steam](https://store.steampowered.com/app/227300/) · [image](https://shared.fastly.steamstatic.com/community_assets/images/apps/227300/adc18a4fc9adc0330144b76d61cbda68bb2394a0.jpg) |
| `factorio` | [Factorio on Steam](https://store.steampowered.com/app/427520/) · [image](https://shared.fastly.steamstatic.com/community_assets/images/apps/427520/267f5a89f36ab287e600a4e7d4e73d3d11f0fd7d.jpg) |
| `gmod` | [Garry's Mod on Steam](https://store.steampowered.com/app/4000/) · [image](https://shared.akamai.steamstatic.com/community_assets/images/apps/4000/68078a0db9730232d72798ff40edda3fa38c512c.jpg) |
| `minecraft` | [Mojang's Bedrock samples](https://github.com/Mojang/bedrock-samples/blob/main/resource_pack/pack_icon.png) |
| `satisfactory` | [Satisfactory on Steam](https://store.steampowered.com/app/526870/) · [image](https://shared.fastly.steamstatic.com/community_assets/images/apps/526870/ee3406fe5ec813b1987ad67e37e5cd6fb4f620e6.jpg) |
| `sevendays` | [7 Days to Die on Steam](https://store.steampowered.com/app/251570/) · [image](https://shared.fastly.steamstatic.com/community_assets/images/apps/251570/f6515dd177b2992aebcb563151fbe836a600f364.jpg) |

Svelte callers use `AppIcon` with an app scope and an optional `small`, `medium`,
or `large` size. `frontend/src/lib/app-icons.ts` owns scope-to-asset lookup.
Unrecognised scopes and image-load failures use a generic app symbol. Add artwork
and its lookup entry when adding an app adapter.
