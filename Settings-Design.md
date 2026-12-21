# Yukibot app settings for Svelte

Design reference for [Yukibot b2eb6bcc](https://github.com/APasz/Yukibot/commit/b2eb6bcc1985260c0d2a9e50409908c99ff87bff). The proposed additions below cover server and mod settings. The account preferences page and the instance Properties drawer are separate.

## 1. Value types

Keep the four scalar specs. Add four containers whose children can use any supported type. Give each field a stable identifier scoped to the app or mod, even when several mods use the same display name.

| Shape | Meaning | Useful editors |
| --- | --- | --- |
| Boolean | On or off, with labels supplied by the adapter | Switch, checkbox, two labelled buttons |
| Integer | Whole number, optionally signed and bounded | Stepper, exact numeric input, preset slider, labelled choice |
| Float | Fractional number with stated precision or step where applicable | Decimal input, continuous or preset slider |
| String | Text, identifiers, references and opaque values | Single line, paragraph, masked input, searchable picker |
| Object | Fixed named fields, each with its own schema | Subform, compact row, min/max pair, XYZ coordinates |
| Tuple | Fixed positions, each with its own schema | XYZ coordinates, RGB or RGBA channels with a preview swatch, numeric ranges |
| List of T | Repeated items with optional ordering, uniqueness and length constraints | Chips, multiple selection, reorderable rows, table |
| Map of K to V | Unique keys chosen at edit time, each with its own value | Key/value rows, sparse overrides, weight table |

An object has known field names. A map lets the user choose the names. A list can contain objects or further lists. An unordered unique list covers sets. Fixed tuples use JSON Schema `prefixItems` with an exact length. See the [adapter example](frontend/APP_SHELL.md#fixed-length-tuples) for labels and mixed channel ranges. For an adapter that stores a bitmask, expose the known flags as a multi-select and preserve unrecognised bits on write.

Support **optional** fields, **nullable** values and **variants** alongside those eight shapes. A variant selects one valid layout, such as “existing save” or “new world with seed and size”. Add a discriminator when the branches need different fields. A group such as Undead Legacy organises the screen and need not introduce another object into the saved data.

Use a [numeric range](frontend/APP_SHELL.md#numeric-ranges) for a minimum and maximum. Crossing an endpoint moves the other endpoint to match. Equal values give a fixed count or delay. For games that store a base and random extra, show those values beneath the two inputs and keep the original keys on save.

## 2. Reproduce current behaviour

The [shared specs](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/apps/_settings.py#L165-L470) define parsing and validation. [Setting](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/apps/_settings.py#L471-L538) adds per-field metadata. The [existing editor](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/web_dash/editors.py#L4603-L4637) chooses a control in the following order.

| First matching condition | Render | Round-trip example |
| --- | --- | --- |
| `uses_slider` | Ordered preset stops. Allow exact input if `allows_text_input`. | [Bag Timers](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/apps/sevendays/bag_timers.py#L40-L55) shows “1h” for 60 minutes and “Use default” for −1. |
| `type_name == "bool"` | Switch using the supplied true/false labels | Factorio “Public” maps to `true`. |
| Choices with `strict_choice` | Single select, searchable for long lists | 7D2D “Public” maps to `2`. BeamMP discovers [maps from mods](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/apps/beammp/__init__.py#L284-L342). |
| Choices with free input | Editable combo or presets beside typed input | [Daily quest limit](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/apps/sevendays/__init__.py#L2542-L2554) accepts “Unlimited” (−1) or a non-negative integer. |
| Remaining fields | Integer, decimal, single-line or paragraph input | [ETS2 and ATS](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/apps/_scs_truck_simulator.py#L1254-L1329) limit descriptions to 63 characters and welcome messages to 127. |

Apply visibility, sensitivity, reveal access, edit access, blank handling, recent values, defaults and pending state separately. An untouched hidden password must survive a save. Clearing it requires an explicit edit. A disabled control can still have a readable value. Only offer choices and history supplied for the current user and instance.

**Keep secrets out of notifications.** The [node update message](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/node_api/app_operations.py#L173-L184) calls [display_value](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/apps/_settings.py#L271-L278), which can include the submitted password or token. Omit the value for sensitive or hidden fields before sending the response. Show a neutral confirmation in Svelte.

**Presets and limits are independent.** Preserve preset order and raw values. A slider position is an index into the choices. The [7D2D multiplier tests](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/checks/settings_check.py#L950-L979) accept 137 and 1000 even though the presets end at 300. A custom value should survive switching between input modes. A strict slider accepts only its stops.

## 3. Use Spawn Abundance as the first nested editor

The [two current integer settings](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/apps/sevendays/spawn_abundance.py#L105-L151) cover Chuck and Rancher. Each allows 0–100% in whole numbers, presets of 0, 10, 25, 50, 75 and 100, and a default of 100. The [save code](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/apps/sevendays/__init__.py#L2972-L2990) reads the existing pool rules and preserves them. Editing those rules requires an API change.

A valid example of the [configuration shape](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/apps/sevendays/spawn_abundance.py#L44-L93) is

```json
{
  "abundance": { "ChuckAbundance": 25 },
  "pools": [
    {
      "biome": "snow",
      "group": "ZombiesSnowNight",
      "replacement_group": "ZombiesNight",
      "enemies": { "zombieChuckFeral": 100 }
    }
  ]
}
```

Here the feral variant retains its original share in that night pool. Other Chuck variants there retain 25% of their original shares. The day pool has no explicit override.

| Field | UI behaviour |
| --- | --- |
| `pools` | Add or remove rules. Enforce one row per (biome, group) pair. |
| `biome` | Select one of the five declared biome IDs. |
| `group` | Offer outdoor groups used by the selected biome. |
| `replacement_group` | Offer stock pools and “No spawn”. An omitted or null replacement directs removed weight to no spawn. This applies to the merged pool rule. |
| `enemies` | A non-empty map. Choose an enemy from that pool, excluding `none`. Enter a retained percentage for each selected enemy. Values do not have to add up to 100. |

The node should provide the installed game's valid groups and enemies. Recheck dependent choices when a parent selection changes. Flag incompatible entries before discarding them. Leave [merging and weighting](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/apps/sevendays/spawn_abundance.py#L239-L306) to Python.

**Three different edits** matter when the family value is 25%.

| Edit for the feral variant | Outcome in this pool |
| --- | --- |
| Remove override | Follows the family at 25%. Remove the rule if this was its last enemy. |
| Set 0% | Suppresses that variant. |
| Set 100% | Pins its original share even if the family slider changes later. |

The [regression test](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/checks/sevendays_spawn_abundance_check.py#L342-L362) covers the last case. Normalising every value equal to its default would lose user intent.

## 4. Extend the contract in stages

1. **Port existing controls.** Translate [NodeSettingEntry](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/node_api/settings.py#L71-L145) once into the Svelte field model. Separate the displayed label from the raw value. The current input may be a label such as `100%`. The [write request](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/node_api/settings.py#L20-L23) takes a string. Keep local edits separate from pending node drafts, persisted settings and the state of the running game.
2. **Publish constraints and hints.** Add numeric bounds, signedness, precision or step, text limits, units, special values, option sources, scope and when an edit takes effect. Let adapters select optional renderers for colours, durations, resource IDs, paths, coordinates and key combinations. Give unknown renderers a generic editor for the known shape. Keep unsupported data intact and read-only if its shape is unknown.
3. **Add structured reads and writes.** Keep existing scalar requests compatible. Support a versioned structured payload for lists, objects and maps, with errors pointing to the failing field. Distinguish no change, set, and remove. Where supported, setting null, an empty string, false or zero is an explicit edit. Keep identifiers and large numeric seeds lossless.
4. **Validate related edits together.** Have the node validate the final draft before committing. For example, [horde size plus random range](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/apps/sevendays/__init__.py#L2875-L2885) must stay at or below 64. Changing 50 + 10 to 60 + 4 is valid, but applying 60 first would temporarily produce 70. Handle [trader swaps and world selection](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/apps/sevendays/__init__.py#L2731-L2782) and [forced values](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/apps/_settings.py#L821-L878) on the node. Return affected fields so the UI can explain changes.

For Pydantic-backed settings, start with [model_json_schema()](https://docs.pydantic.dev/latest/concepts/json_schema/) and project the supported subset into the field model. Spawn Abundance already yields the biome enum, nested properties, array entries, nullable replacement and integer bounds. The game catalogue, custom validators and meaning of an omitted override still need adapter support.

## 5. Check breadth with two more cases

- [ComputerCraft HTTP rules](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/apps/minecraft/__init__.py#L2924-L2974) currently expose two numbered host/action pairs. An ordered list of objects would let the adapter represent more rules while preserving priority.
- [Garry’s Mod Workshop IDs](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/apps/gmod/__init__.py#L660-L691) already have a tuple-backed spec. A list of strings would suit that data if exposed. The existing [show_in_settings=False](https://github.com/APasz/Yukibot/blob/b2eb6bcc1985260c0d2a9e50409908c99ff87bff/apps/gmod/__init__.py#L733-L768) keeps it off the ordinary Settings tab.

For wider coverage, [Factorio](https://lua-api.factorio.com/latest/classes/LuaModSettingPrototype.html) is a useful test for colour and startup, global or per-user scope. [NeoForge](https://docs.neoforged.net/docs/misc/config/) exercises ranges, enums and validated lists. [BepInEx](https://docs.bepinex.dev/v5.4.16/api/BepInEx.Configuration.KeyboardShortcut.html) illustrates a key plus modifiers. Add specialised editors when an adapter needs them.
