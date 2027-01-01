# Minecraft custom packs

Use the server instance as the source for the client pack. Keep manual JAR uploads available at every step.

- [x] **1. Mod compatibility**
  - [x] Read [mod declarations](../apps/minecraft/mod_metadata.py) for each loader and mod ID in a JAR. Retain dependency types, sides and version ranges for Fabric, Forge and NeoForge.
  - [x] Check the server and every permitted client selection for missing dependencies, duplicate IDs, conflicts and unsupported versions.
  - [x] Show warnings on the affected rows in **Mods**. Add a filter and a summary in the toolbar.
  - [x] Let admins review and override confirmed problems before startup or publication.
  - [x] Let admins offer **None** in an alternative group and set the default to a mod or **None**.

- [x] **2. Client pack distribution**
  - [x] Include KubeJS client, server and startup scripts, assets and data. Let admins filter paths and exclude individual files.
  - [x] Require publication after a loader build change. Keep the published pack available after a repair of the same build.
  - [x] Verify each launcher file against the installed JAR. Show mismatches before publication.
  - [x] Bundle the local JAR when an exact match is unavailable and download permissions allow it. Test private and customised builds.

- [x] **3. Client dependencies**
  - [x] Select required dependencies when a player selects a mod. Show which mod requires each locked selection.
  - [x] Release a selection when no selected mod requires it. Keep the player's own choices.
  - [x] Support admin overrides for substitute mods. Store each override on the instance.
  - [x] Apply the same rules to the download request and the selection shown in the browser.

- [x] **4. Java selection**
  - [x] Recommend a Java version for each Minecraft release. Offer managed Java 8, 17, 21 and 25 runtimes.
  - [x] Save the selected version on the instance. Preserve it during loader updates and repairs.
  - [x] Show the current and proposed Java versions in the update review.

- [ ] **5. Mod browser and updates (deferred)**
  - [ ] Browse individual mods on Modrinth and CurseForge. Filter releases by the instance's game version and loader.
  - [ ] Show available updates in **Mods**. Review file replacements and dependency changes before installation.

- [ ] **6. Reproducible releases and rollback (deferred)**
  - [ ] Save the runtime versions, JARs, hashes, configuration, scripts and client choices for each release.
  - [ ] Restore a release without replacing world data. Test the restored server and client together.

## Compatibility rules

The [checker](../apps/minecraft/compatibility.py) uses the active loader's declarations. It checks server-enabled mods before launch. Before publication it checks all eligible client mods, including optional mods that are off by default.

- Two alternatives in the same group cannot load together. A dependency needs no lock if the requesting mod provides it, a required mod provides it, or every member of a group that requires a choice provides it.
- If a manual file change breaks a group, **Mods** stays available. Repair the group in **Configure client pack** before publication. If a player selects no files, Modrinth and CurseForge downloads still include the launcher manifest. A generic ZIP requires at least one file.
- The client pack dialog shows the issues that apply to the player's selection. Publication requires a fix or an admin override for every confirmed problem, including problems outside that selection.
- The [version checks](../apps/minecraft/version_ranges.py) support numeric Maven intervals and unions for [Forge](https://docs.minecraftforge.net/en/1.20.x/gettingstarted/modfiles/) and [NeoForge](https://docs.neoforged.net/docs/gettingstarted/modfiles/). They support [Fabric](https://wiki.fabricmc.net/documentation:fabric_mod_json_spec) comparisons, wildcards, caret, tilde and alternative ranges. Unknown versions and unsupported comparisons produce warnings. A recommendation never blocks startup or publication.
- The scanner reads the first level of declared Fabric and JarJar archives in memory. It limits each outer file to 128 embedded JARs and 32 MiB of embedded data. It does not run mod code. If the loader can choose between bundled versions, uncertain problems produce warnings.
- Each override identifies the instance's server or client problem, runtime, and affected installations and file revisions. Changing an unrelated mod leaves the override in effect. Admins can revoke overrides in **Mods → Compatibility**. The node records changes in its audit log.

## Server Java

Use **Java version** to select a runtime during installation. For a managed modded server, use **Update** or **Verify / repair** to change it. The [release table](minecraft-server-loaders.md#supported-releases) lists the recommended versions.

Review **Mods → Compatibility** when Yukibot first detects Java on an older managed server or when you change the Java major version. Both events expire server overrides and substitutes. Returning to a previous Java version does not restore those approvals.

Requirements that depend on an unknown Java patch remain advisory. Client checks do not assume that players use the server's Java version. A Java change alone keeps client approvals and the published pack available.

## Client dependencies

The [selection rules](../apps/minecraft/client_dependencies.py) apply to the pack defaults, the player's choices and each download. The checker uses required client dependencies for the active loader. It excludes known incompatible versions. Yukibot keeps a compatible selection. If no compatible file is selected, it uses the sole compatible file or the single compatible default. If the choice is ambiguous, review it in **Mods → Compatibility**.

- **Required by** lists the mods that need a file. You can switch to another compatible option in the same group. **None** and incompatible options are unavailable while the group is required.
- A dependency can require other files. Each lock lasts until the last mod that needs the file is deselected. The picker then restores the player's choice, including **None**.
- If two mods require different files from one alternative group, the player can select only one of those mods. The node rejects a download that requests both. Admins can publish both options if the defaults are compatible.
- If the defaults conflict, open **Configure client pack**. Change the default for the affected group or clear **Selected by default** for an optional mod. Save the changes before publication.

### Dependency substitutes

In **Mods → Compatibility → Dependency substitutes**, select the side, requesting JAR, required dependency and substitute JAR. Select **Save overrides**. Test the substitute with the loader first. Yukibot checks the pack and selects files. It cannot change the dependencies that the loader enforces.

Each rule applies to one instance, side, requesting JAR, declared mod ID and dependency range. The substitute must be available on that side. Two alternatives in the same group cannot require each other. You cannot replace Java, Minecraft or the loader.

- **Active** means no installed provider has a confirmed match. Yukibot uses the substitute even if it cannot verify another provider’s version. Client selections include the substitute and its required files.
- **Standby** means a confirmed provider is available. The usual selection rules apply. Saving a standby rule or a server rule leaves the published client pack available.
- **Expired** means an affected JAR or the runtime changed, or the rule no longer applies. Normal checks resume. Select **Review** and choose a substitute again, or select **Remove**. Save the changes.

When a substitute resolves a problem, Yukibot removes the override for that problem. If the problem returns, an admin must review it again.

Publish the pack again when its active client rules change. The node checks the same rules before download.

## Client pack distribution

The [launcher checks](../apps/minecraft/pack_export.py) compare the installed JAR with each provider file independently. They cover optional mods and all alternatives. Downloads include only the player's selection.

- Modrinth requires the provider filename, size, SHA-1 and SHA-512. If the provider filename conflicts with another mod, Yukibot uses the installed filename. If the download URL is unreachable at export, Yukibot uses the installed JAR when permitted.
- CurseForge requires verified project and file IDs and a matching SHA-1. Yukibot also compares the size when available. With `CURSEFORGE_API_KEY` set, the node requests missing hashes by [file ID](https://docs.curseforge.com/rest-api/#get-files) during review or publication. It saves the results with the release so downloads work without a key.
- A file with no exact match uses the installed JAR. Yukibot keeps the saved launcher links. If download permissions prohibit bundling, the export fails. Generic ZIP files use local content only.
- If a pack file changes during export, Yukibot discards the archive. Refresh the mod list and review the changes before you publish again.
