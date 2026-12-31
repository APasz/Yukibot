# Minecraft server loaders

The [installer](../README.md#app-installer) supports new Fabric and NeoForge servers on Minecraft 1.21.1. Existing servers keep their scripts. Loader changes, updates and modpack imports are separate operations.

## How the installer selects a build

- The [request](../apps/_install_types.py) keeps the game version in `branch_id`. An optional `mod_loader` contains the loader and exact build. Vanilla requests omit it.
- The owning node lists builds for the selected loader. It checks the choice at preflight and job submission. An outage at one publisher leaves other choices available.
- [Fabric Meta](https://meta.fabricmc.net/) includes old releases. Use [0.15.11](https://www.fabricmc.net/2024/05/31/121.html) as the minimum. Fabric marks the recommended build as stable. Include older final builds for packs that require them. Treat newer builds and versions with a prerelease suffix as previews.
- Filter [NeoForge Maven versions](https://maven.neoforged.net/api/maven/versions/releases/net/neoforged/neoforge) by the game version. For Minecraft 1.21.1 the prefix is `21.1.`. Review [the version rules](https://docs.neoforged.net/docs/gettingstarted/versioning/) before adding other releases.

## Installation and startup

[LoaderInstall](../apps/minecraft/loaders.py) limits installer downloads to 32 MiB and verifies the installer checksum. Each publisher controls its additional library downloads. The installer runs in staging with a limited environment. Cancellation and timeout stop the installer process group. Before registration, Yukibot checks the selected loader JARs for corruption and verifies the Mojang JAR again.

| Loader | Required checks | Launch files |
| --- | --- | --- |
| Fabric | Pin the installer and SHA-256 together. Check that the launcher names the selected library and that the library contains the main class. | `fabric-server-launch.jar` uses `server.jar`. |
| NeoForge | Check the Maven SHA-256, game version, loader build and server path in the installer profile. Compare the installed arguments with the archive. | `user_jvm_args.txt` and the selected build's `unix_args.txt`. |

[Server preparation](../apps/minecraft/installation.py) writes a wrapper that runs the verified Java binary with `exec`, the selected heap and `nogui`. Keep instance paths relative so promotion preserves them.

New servers use `managed_install`. The saved `AppVersion.loader` and `AppVersion.framework` take precedence over old logs and libraries. Older servers with `managed_vanilla` keep runtime detection because their launch scripts may have changed. Both flags restrict access to `server.properties` to Root.

## Adding another loader

Extend `InstallableLoader`, discovery and `LoaderInstall`. Regenerate the frontend contracts. Test the oldest and newest supported builds in a new directory. Move the directory before checking startup. Test a stale selection, failed verification, cancellation, and reload before first start.

- [Quilt](https://quiltmc.org/en/install/server/) uses a launcher JAR. Pin the loader and set the destination explicitly. The CLI creates a nested server directory by default.
- [Modern Forge](https://forums.minecraftforge.net/topic/125488-rules-and-frequently-asked-questions-faq/) uses argument files. The inspected 1.21.1 build 52.1.24 also runs a Java compatibility check via a shim JAR. Preserve that check. Forge 1.16.5 requires a different layout.
