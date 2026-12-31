# Minecraft server loaders

The [installer](../README.md#app-installer) sets up new servers. Existing servers keep their launch scripts and loader versions.

## Supported releases

Vanilla is available for all listed releases. The table shows the oldest Fabric Loader build that Yukibot offers for each release.

| Minecraft | Minimum Fabric Loader | NeoForge | Java |
| --- | --- | --- | --- |
| [26.4.1](https://fabricmc.net/2026/12/08/264.html) | 0.20.1 | — | 25 |
| [1.21.11](https://fabricmc.net/2025/12/05/12111.html) | 0.18.1 | — | 21 |
| [1.21.1](https://fabricmc.net/2024/05/31/121.html) | 0.15.11 | 21.1.x | 21 |
| [1.20.1](https://fabricmc.net/2023/05/25/120.html) | 0.14.19 | — | 17 |
| [1.19.2](https://fabricmc.net/2022/06/07/119.html) | 0.14.6 | — | 17 |
| 1.18.2 | 0.13.3 | — | 17 |
| 1.16.5 | 0.12.12 | — | 8 |
| 1.12.2 | — | — | 8 |

The first entry follows Mojang's latest stable release. A new release offers Vanilla until a maintainer tests and enables a loader. The other entries stay on the list.

## How the installer selects a build

- Each node lists the available `minecraft_loaders` on each Minecraft release in its [install recipe](../node_api/app_install_models.py). An empty or missing list permits only Vanilla.
- The [software screen](../frontend/src/lib/MinecraftSoftware.svelte) groups releases by software and lists the newest compatible version first. The browser requests loader builds only after the user selects Fabric or NeoForge.
- The [request](../apps/_install_types.py) keeps the game version in `branch_id`. An optional `mod_loader` contains the loader and exact build. Vanilla requests omit it.
- The owning node lists builds for the selected release. The portal rejects incompatible builds and checks that stable builds are in descending version order. The node checks availability at preflight and job submission.
- [Fabric Meta](https://meta.fabricmc.net/) marks the recommended build as stable. Include older final builds down to the tested minimum. Treat newer builds and versions with a prerelease suffix as previews. Exclude previews of the minimum build.
- Filter [NeoForge Maven versions](https://maven.neoforged.net/api/maven/versions/releases/net/neoforged/neoforge) by the game version. For Minecraft 1.21.1 the prefix is `21.1.`. Review [the version rules](https://docs.neoforged.net/docs/gettingstarted/versioning/) before adding other releases.

## Installation and startup

[Vanilla](../apps/minecraft/loaders/vanilla.py) launches the verified Mojang server directly. [LoaderInstall](../apps/minecraft/loaders/base.py) limits installer downloads to 32 MiB and verifies the installer checksum. Each publisher controls its additional library downloads. The installer runs in staging with a limited environment. Cancellation and timeout stop the installer process group. Before registration, Yukibot checks the selected loader JARs for corruption and verifies the Mojang JAR again.

| Loader | Required checks | Launch files |
| --- | --- | --- |
| [Fabric](../apps/minecraft/loaders/fabric.py) | Pin the installer and SHA-256 together. Verify each JAR on the launcher's class path. Check that the selected loader contains the main class. | `fabric-server-launch.jar` uses `server.jar`. |
| [NeoForge](../apps/minecraft/loaders/neoforge.py) | Check the Maven SHA-256, game version, loader build and server path in the installer profile. Compare the installed arguments with the archive. | `user_jvm_args.txt` and the selected build's `unix_args.txt`. |

[Server preparation](../apps/minecraft/installation.py) writes a wrapper that runs the verified Java binary with `exec`, the selected heap and `nogui`. Keep instance paths relative so promotion preserves them.

New servers use `managed_install`. The saved `AppVersion.loader` and `AppVersion.framework` take precedence over old logs and libraries. Older servers with `managed_vanilla` keep runtime detection because their launch scripts may have changed. Both flags restrict access to `server.properties` to Root.

## Adding a release or loader

Update the [release rules](../apps/_install_types.py). Use `PINNED_MINECRAFT_RELEASES` for releases that stay on the list. Use `MINECRAFT_LOADERS` for the latest release. Set the minimum build or version prefix in `LoaderRange`.

For a new loader, extend `InstallableLoader`, implement `LoaderInstall` and [register the implementation](../apps/minecraft/loaders/__init__.py). Add a description and icon to the software screen. Run `pnpm api:generate` in `frontend` after changing the API.

Test the oldest and newest supported builds in a new directory. Move the directory before checking startup. Test a stale selection, failed verification, cancellation, and reload before first start.

- [Quilt](https://quiltmc.org/en/install/server/) uses a launcher JAR. Pin the loader and set the destination explicitly. The CLI creates a nested server directory by default.
- [Modern Forge](https://forums.minecraftforge.net/topic/125488-rules-and-frequently-asked-questions-faq/) uses argument files. The inspected 1.21.1 build 52.1.24 also runs a Java compatibility check via a shim JAR. Preserve that check. Forge 1.16.5 requires a different layout.
