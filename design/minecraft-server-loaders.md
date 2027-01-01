# Minecraft server loaders

The [installer](../README.md#app-installer) sets up new servers. Use [Game update](../README.md#game-update-api) to change or repair a loader build on a managed server.

## Supported releases

Vanilla is available for all listed releases. The table shows the oldest Fabric Loader build that Yukibot offers for each release.

| Minecraft | Minimum Fabric Loader | Forge | NeoForge | Recommended Java |
| --- | --- | --- | --- | --- |
| [26.4.1](https://fabricmc.net/2026/12/08/264.html) | 0.20.1 | — | — | 25 |
| [1.21.11](https://fabricmc.net/2025/12/05/12111.html) | 0.18.1 | — | — | 21 |
| [1.21.1](https://fabricmc.net/2024/05/31/121.html) | 0.15.11 | — | 21.1.x | 21 |
| [1.20.1](https://fabricmc.net/2023/05/25/120.html) | 0.14.19 | [47.x](https://files.minecraftforge.net/net/minecraftforge/forge/index_1.20.1.html) | — | 17 |
| [1.19.2](https://fabricmc.net/2022/06/07/119.html) | 0.14.6 | [43.x](https://files.minecraftforge.net/net/minecraftforge/forge/index_1.19.2.html) | — | 17 |
| 1.18.2 | 0.13.3 | [40.x](https://files.minecraftforge.net/net/minecraftforge/forge/index_1.18.2.html) | — | 17 |
| 1.16.5 | 0.12.12 | [36.2.26 or later in 36.x](https://files.minecraftforge.net/net/minecraftforge/forge/index_1.16.5.html) | — | 8 |
| 1.12.2 | — | [14.23.5.2854–14.23.5.2860](https://files.minecraftforge.net/net/minecraftforge/forge/index_1.12.2.html) | — | 8 |

The first entry follows Mojang's latest stable release. A new release offers Vanilla until a maintainer tests and enables a loader. The other entries stay on the list.

## How the installer selects a build

- Each node lists the available `minecraft_loaders` on each Minecraft release in its [install recipe](../node_api/app_install_models.py). An empty or missing list permits only Vanilla.
- The [software screen](../frontend/src/AppInstaller.svelte) groups releases by software and lists the newest compatible version first. The browser requests builds after the user selects a loader.
- The [request](../apps/_install_types.py) keeps the game version in `branch_id`. An optional `mod_loader` contains the loader and exact build. Vanilla requests omit it.
- [Job status](../node_api/app_install_models.py) includes an optional `minecraft_loader` so reopened install links show the loader icon. Vanilla servers and jobs from older nodes use the Minecraft icon.
- The owning node lists builds for the selected release. The portal rejects incompatible builds and checks that stable builds are in descending version order. The node checks availability at preflight and job submission.
- Sort prerelease numbers numerically for both the picker and downgrade checks. For example, `beta10` follows `beta.2`. Keep the exact build ID for selection and downloads.
- [Fabric Meta](https://meta.fabricmc.net/) marks the recommended build as stable. Include older final builds down to the tested minimum. Newer builds and prereleases require opt-in. Exclude prereleases of the minimum build. If Fabric lists no recommendation, the user must select a build.
- [Forge](../apps/minecraft/loaders/forge.py) matches the [recommended build](https://files.minecraftforge.net/net/minecraftforge/forge/promotions_slim.json) to the [version list](https://files.minecraftforge.net/net/minecraftforge/forge/maven-metadata.json) for each game release. Older finals stay visible. Newer builds and prereleases require opt-in.
- The installer reuses both Forge lists for up to 15 minutes. A missing or invalid recommendation blocks only the affected release. The next request for that release checks both lists again.
- Filter [NeoForge Maven versions](https://maven.neoforged.net/api/maven/versions/releases/net/neoforged/neoforge) by the game version. For Minecraft 1.21.1 the prefix is `21.1.`. Review [the version rules](https://docs.neoforged.net/docs/gettingstarted/versioning/) before adding other releases.

## Installation and startup

[Vanilla](../apps/minecraft/loaders/vanilla.py) launches the verified Mojang server directly. [LoaderInstall](../apps/minecraft/loaders/base.py) limits installer downloads to 32 MiB and verifies the installer checksum. Each publisher controls its additional library downloads. The installer runs in staging with a limited environment. Cancellation and timeout stop the installer process group. Before registration, Yukibot checks the selected loader JARs for corruption and verifies the Mojang JAR again.

| Loader | Required checks | Launch files |
| --- | --- | --- |
| [Fabric](../apps/minecraft/loaders/fabric.py) | Pin the installer and SHA-256 together. Verify each JAR on the launcher's class path. The selected loader must be the first JAR that supplies the main class. | `fabric-server-launch.jar` uses `server.jar`. |
| [Modern Forge and NeoForge](../apps/minecraft/loaders/forge_base.py) | Check the Maven SHA-256, game version, loader build and server path. Compare the installed arguments with the archive. Verify the server and universal JARs and all JARs on the module and class paths. | `user_jvm_args.txt` and the selected build's `unix_args.txt`. |
| [Forge on Java 8](../apps/minecraft/loaders/forge.py) | Check the Maven SHA-256 and installer profile. Match the launcher to the embedded JAR. Verify the entry point and class path. On 1.16.5, also check the patched server and universal JARs. | Launch `forge-<game>-<build>.jar`. The installer uses `minecraft_server.<game>.jar`. |

Forge 1.16.5 and later and NeoForge also load files outside the Java class path. Verify the mapped Minecraft classes and resources listed in the installer profile, plus loader libraries for the selected build.

### Legacy Forge limits

- On 1.16.5, [build 36.2.26](https://maven.minecraftforge.net/net/minecraftforge/forge/1.16.5-36.2.42/forge-1.16.5-36.2.42-changelog.txt) updates ModLauncher to 8.1.3. Build 36.2.25 fails at startup with `ManifestEntryVerifier` on current Java 8.
- On 1.12.2, builds 2851 and 2852 lack a launcher entry point. Build 2854 is the first supported build. Builds 2861–2864 lack a published installer SHA-256.
- For both releases, verify [Mojang's logging configuration](https://www.minecraft.net/en-us/article/important-message--security-vulnerability-java-edition) before removing the GUI appender and its reference. Keep the no-lookup patterns for console and file output.

[Server preparation](../apps/minecraft/installation.py) writes a wrapper that runs the verified Java binary with `exec`, the selected heap and `nogui`. Keep instance paths relative so promotion preserves them.

The node lists eligible Java versions in ascending order. The first version is the recommendation. The installer and update review share the [Java picker](../frontend/src/lib/JavaPicker.svelte). Newer versions show a compatibility warning. Before downloading Java, the node checks the selected major against the verified Mojang release metadata.

The node shares each [Java build](../apps/minecraft/java.py) across servers. Concurrent installations and updates on the same event loop share one download. Each server checks Java with its own heap size.

New servers use `managed_install`. The saved `AppVersion.loader` and `AppVersion.framework` take precedence over old logs and libraries. Older servers with `managed_vanilla` keep runtime detection because their launch scripts may have changed. Both flags restrict access to `server.properties` to Root.

## Loader updates

The [Minecraft updater](../apps/minecraft/updates.py) requires a stopped server with a supported, managed loader. The game version and loader type stay fixed. The installer and updater share the [build picker](../frontend/src/lib/LoaderBuildPicker.svelte) and publisher cache. Before each operation, the node requests fresh loader metadata and checks the reviewed target.

- **Update** installs the selected build. Downgrades require confirmation.
- **Verify / repair** reinstalls the saved build, even when the picker hides previews. If the publisher removes the build, select an available build and use **Update**.
- Both actions keep the saved Java major and heap size unless you select a different Java version. The node can install a newer patch of the same major.
- For older installations, the node reads the managed Java path and heap limit from `run.sh`. If either value is unavailable, the review proposes the recommended Java version or the 4 GiB default. The node saves these settings after a successful operation.

The node prepares a separate runtime. If `run.sh` changes after review, review the update again. The node installs only the files listed by the loader and server preparation steps. It preserves existing `user_jvm_args.txt`, world data, mods, server settings and credentials. It leaves unrelated files and older libraries in place.

The node keeps the previous files until it saves the instance settings. It uses hard links to publish new files. If another process creates a new file at the same path first, the update stops and leaves that file in place.

The [client pack](minecraft-custom-packs.md) includes the loader version in its publication hash. If the build changes, the node saves the new version and marks the pack as changed in the same operation. This also applies when Yukibot detects a new loader build on a manually installed server. Republish the pack to enable downloads. A repair of the same build preserves the current publication status.

If installation or saving fails, the node restores the originals. If restoration fails, it retains the backup and blocks launch. After an interruption, run **Update** successfully to clear the launch block.

## Adding a release or loader

Update the [release rules](../apps/_install_types.py). Use `PINNED_MINECRAFT_RELEASES` for releases that stay on the list. Use `MINECRAFT_LOADERS` for the latest release. Set the version prefix or build limits in `LoaderRange`. The limits determine the number of version components. The default is three.

For a new loader, extend `InstallableLoader`, implement `LoaderInstall` and [register the implementation](../apps/minecraft/loaders/__init__.py). Add an icon to the software screen. Run `pnpm api:generate` in `frontend` after changing the API.

Test the oldest and newest supported builds in a new directory. Move the directory before checking startup. Test a stale selection, failed verification, cancellation, and reload before first start.

- [Quilt](https://quiltmc.org/en/install/server/) uses a launcher JAR. Pin the loader and set the destination explicitly. The CLI creates a nested server directory by default.
- Forge 1.21.1 build 52.1.24 runs a Java compatibility check via a shim JAR. Preserve that check if adding support.
