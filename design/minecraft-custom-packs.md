# Minecraft custom packs

Use the server instance as the source for the client pack. Keep manual JAR uploads available at every step.

- [ ] **1. Mod compatibility**
  - [x] Read [mod declarations](../apps/minecraft/mod_metadata.py) for each loader and mod ID in a JAR. Retain dependency types, sides and version ranges for Fabric, Forge and NeoForge.
  - [ ] Check both the server and the selected client pack for missing dependencies, duplicate IDs, conflicts and unsupported versions.
  - [ ] Show warnings on the affected rows in **Mods**. Add a filter and a summary in the toolbar.
  - [ ] Let admins review and override confirmed problems before startup or publication.

- [ ] **2. Client pack distribution**
  - [x] Include KubeJS client, server and startup scripts, assets and data. Let admins filter paths and exclude individual files.
  - [x] Require publication after a loader build change. Keep the published pack available after a repair of the same build.
  - [ ] Verify each launcher file against the installed JAR. Show mismatches before publication.
  - [ ] Bundle the local JAR when an exact match is unavailable and download permissions allow it. Test private and customised builds.

- [ ] **3. Client dependencies**
  - [ ] Select required dependencies when a player selects a mod. Show which mod requires each locked selection.
  - [ ] Release a selection when no selected mod requires it. Keep the player's own choices.
  - [ ] Support admin overrides for substitute mods. Store each override on the instance.
  - [ ] Apply the same rules to the download request and the selection shown in the browser.

- [ ] **4. Java selection**
  - [ ] Recommend a Java version for each Minecraft release. Offer managed Java 8, 17, 21 and 25 runtimes.
  - [ ] Save the selected version on the instance. Preserve it during loader updates and repairs.
  - [ ] Show the current and proposed Java versions in the update review.

- [ ] **5. Mod browser and updates (deferred)**
  - [ ] Browse individual mods on Modrinth and CurseForge. Filter releases by the instance's game version and loader.
  - [ ] Show available updates in **Mods**. Review file replacements and dependency changes before installation.

- [ ] **6. Reproducible releases and rollback (deferred)**
  - [ ] Save the runtime versions, JARs, hashes, configuration, scripts and client choices for each release.
  - [ ] Restore a release without replacing world data. Test the restored server and client together.
