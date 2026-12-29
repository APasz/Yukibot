# Shared slider previews

Open [Slider directions](01-directions.html) in a browser. The picker below the examples switches designs and carries your draft values across. Drag a handle, use the arrow keys or edit a number. Undo restores the saved value for that row. The preview works offline and never changes app settings.

| Example | Control |
| --- | --- |
| Max Players | Single |
| XP Multiplier | Single with a preset label |
| Horde Size | Double |
| Raid Interval | Double with a time conversion for each end, shown as a concept |

## First round

Chisel, Flush, Calipers, Tiles, Studio, Flood, Elastic, Waveform, Circuit, High Tide, Catwalk and First Contact.

Flush left the full track available between the numeric inputs by moving notation above the rail. Flood explored filling the space above the selected span with colour.

## Adopted design

The [shared slider](../../frontend/src/lib/Slider.svelte) combines these ideas in **Wide fade**. The fill fades upwards and extends softly past each grip. **Local glow** is the hue picker variant, with a radial glow centred on the grip and a window showing the selected hue. Opacity uses Wide fade.

See also the [shared toggle previews](../toggles/README.md).
