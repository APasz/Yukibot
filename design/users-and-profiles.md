# Users and Profiles

Yuki owns each profile and gives it a stable internal ID. Someone can appear in the directory before we know their Discord ID. Discord remains the way to sign in and exercise Yukibot permissions.

## What an admin sees

**Users** opens a searchable directory. Search by display name, alias or exact account ID. Filter by permission level, registered or unregistered, manual, unresolved, game-only, disabled or blocked. Keep these filters independent. A manually added visitor can also be registered and unresolved.

Select a row to open a drawer. Keep the search, filters and selected row when returning from **Open Profile**.

- Show the avatar, names, linked identities, permission level and activity timestamps first.
- Offer the permitted access changes and **Open Profile**. Show why an action is unavailable when the target's level prevents it.
- Put private notes, previous names and aliases, and administrative history below the summary.
- Separate settings resets, merge, disable, delete and block from routine edits. Preview the affected records and require confirmation.

**Profile** replaces [Aliases](../frontend/src/Aliases.svelte). Keep the existing display name, aliases, game identifiers, drafts and save conflict handling. Preserve old links, including links with a Discord user ID, and existing pinned actions. Accent colour, timezone and country stay in Settings. Keep administrative data out of the personal profile response.

## Permissions

| Minimum level | Actions |
| --- | --- |
| Visitor | Edit own profile |
| Admin | Browse Users, view activity and audit history, manage notes and change lower-level permissions |
| Sudo | Edit other profiles, reset individual settings or all preferences, merge, disable and re-enable |
| Root | Delete, block and unblock |

Preserve the [existing hierarchy](../_security.py) and manual visitor grant. Check the actor and target again at commit time. Prevent self-administration and changes to peers or superiors. Check both targets for a merge. Admins can inspect a profile without gaining edit access to its aliases or account IDs.

## Discovery and linking

1. A player joins a managed server. Use a reliable account ID observed by the adapter, such as a [Minecraft UUID](../apps/minecraft/__init__.py) or [Steam ID from a 7 Days to Die player snapshot](../apps/sevendays/map.py). A name, session key or server entity ID alone is insufficient.
2. Look up the normalised provider and identifier. Reuse the matching profile, skip blocked identities, or create a game-only profile with no privileges. Multiple observations of the same identity must produce one profile, even across nodes.
3. A Discord user later adds that game ID in Profile. If it already belongs to the same profile, the operation is harmless. If it belongs to another Discord user, retain the existing conflict check. An authorised editor can clear the old link and paste the ID into the new profile.
4. If the ID belongs to a game-only profile, create a link request. Sudo or Root must confirm the match. An approval merges the game profile into the Discord profile. A rejection leaves both profiles unchanged. Yuki cannot merge two Discord logins.

Use a single matching rule for the web editor, Discord commands and game events. Never merge on a name match. A game identity cannot grant a Discord role. For a reviewed merge, show conflicts before committing, retain the destination's permissions and settings, preserve history and combine the earliest and latest timestamps. Keep game save migration separate.

## Account lifecycle

| Action | Effect |
| --- | --- |
| Disable | Retain the profile and permissions. Deny Yukibot access until re-enabled. |
| Delete | Remove the profile, links, preferences, notes and grants. A fresh observation can create a new unprivileged profile. |
| Block | Erase the profile and retain only selected IDs to deny access and prevent rediscovery. Root can exclude incorrect links before confirming. Unblocking releases the IDs. |

Apply restrictions to active sessions and Discord commands. The game server manages bans separately. Delayed writes from before a deletion, block or merge must never restore old access or profile data.

## Minimum data

- Record first seen, last seen, last successful web login and last game activity. Leave unknown timestamps blank. Cache refreshes, imports and server restarts do not count as user activity.
- Coalesce repeated observations. Keep timestamps only, without session logs, playtime, command counts or voice statistics.
- Keep alias and name changes separately from activity. Record administrative changes with actor, target, time, action and relevant changed values. Avoid copying private note text or whole settings documents into the audit log. Keep a minimal administrative record of deletion. Yuki retains the Discord ID, a cutoff time for delayed updates and a session counter. Disabling, blocking or deleting a profile invalidates existing logins when each node refreshes permissions. Re-enabling access requires a new login. Migration backups and existing logs have separate retention. Voice and online tracking data remain outside this database.

## Implementation

- [x] **Storage and migration.** Create `.yukibot/users.db` on Yuki. Import the union of Discord IDs in `users.json`, `discord_names.json` and `user_settings.json`. Preserve users present in only one source. Reuse existing parsers and validators. Back up the sources and import them in a transaction. Verify repeat startup and rollback against temporary data.
- [x] **Authority.** Route reads and writes through Yuki. Keep Portal, Erin and Reina on the [authority API](../authority_service.py). Preserve revision checks and address queued name mutations before cutover. Commit administrative changes and their audit entries together. Keep private fields out of general snapshots.
- [x] **Profile and Users.** Preserve existing links, introduce the directory and drawer, then add permission controls, notes, history and lifecycle actions. Test permission boundaries through the API and key workflows in Chromium.
- [x] **Discovery.** Connect activity timestamps and game observations. Test concurrent joins, changed names, missing IDs, conflicting accounts, stale events and rediscovery after deletion or blocking.

Deferred work includes per-instance overrides, temporary grants, profile cosmetics and migrating voice or online tracking data.
