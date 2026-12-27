# YKArt v1

A `.ykart` file is one self-contained canvas. An author describes the layers and names parts of the picture. The host chooses where to display it and what the names mean. The same file can work on two installations with different rules.

For a single image, start with [the SVG example](example.svg). The Yukibot upload endpoint packages it automatically. For a layered canvas, use the [manifest schema](../../../frontend/src/generated/ykart-v1.schema.json) and [reference implementation](../../../ykart.py). The schema describes JSON structure. The reader also checks the archive, images and relationships between fields.

## Package

Use a ZIP with `manifest.json` at the root. Store or Deflate each file. No wrapper folder, links, encryption, extra files, duplicate names, traversal or alternative spellings of paths. An explicit empty `layers/` directory entry is optional. Each source must be used exactly once.

```text
harbour.ykart
├── manifest.json
└── layers/
    ├── coast.webp
    └── lanterns.svg
```

```json
{
  "version": 1,
  "width": 2560,
  "height": 512,
  "title": "Harbour at dusk",
  "author": "Casey",
  "source_url": "https://example.org/harbour",
  "licence": "CC BY 4.0",
  "licence_url": "https://creativecommons.org/licenses/by/4.0/",
  "modification_notes": "Combined the coast illustration with a new lighting layer.",
  "focus": { "x": 0.55, "y": 0.5 },
  "layers": [
    {
      "source": "layers/coast.webp",
      "attribution": {
        "title": "North coast",
        "author": "Sam",
        "source_url": "https://example.org/coast",
        "licence": "CC BY 4.0",
        "modification_notes": "Cropped and adjusted the sky colours."
      }
    },
    { "source": "layers/lanterns.svg", "channel": "glow", "opacity": 0.4 }
  ]
}
```

Use UTF-8 JSON with unique keys. Reject unknown fields and unsupported versions. Required fields are `version`, `width`, `height` and `layers`. Keep scripts, external resources, game identifiers, events and playback rules out of the file.

- The first layer is the back. Draw every layer over the previous one using normal source-over compositing. All layers cover the full canvas and share its crop. Use transparent pixels or SVG geometry to position objects.
- `focus` sets the alignment of a cover crop. Both axes run from 0 to 1 and default to 0.5. For example, `x = 0.25` removes one quarter of the excess width from the left and the rest from the right.
- Each source matches `layers/[a-z][a-z0-9_-]{0,47}\.(webp|svg)`. Raster layers must be static WebP with exactly the canvas dimensions. Apply any EXIF rotation or reflection before packaging. Raw JPEG and PNG are import formats only.
- Layer opacity defaults to 1. A channel names an optional opacity override. Use `[a-z][a-z0-9_]{0,47}`. Reuse the same name to control several targets together. An unbound channel keeps each target's authored opacity. Layer and group opacity compose normally.
- Bounds are 1–16 layers, 1–8192 pixels per side, 16,777,216 pixels per canvas and 33,554,432 pixels across all layers. Count vector layers at canvas size.
- The archive and any single member are limited to 16 MiB, with 32 MiB total expanded, 100:1 maximum compression per file, 64 KiB for the manifest and 2 MiB per SVG.

From the directory containing the manifest and layers, run `zip -X ../harbour.ykart manifest.json layers/*`. Use `zip -0` instead on highly compressible files. From the repository root, check a package with `uv run python -c 'import pathlib, ykart, sys; print(ykart.unpack(pathlib.Path(sys.argv[1]).read_bytes()).manifest)' harbour.ykart`.

## Attribution

The manifest credits the whole work. A layer can also carry an `attribution` object crediting its source independently. Both accept the same optional fields. Omit any that do not apply.

| Field | Value |
| --- | --- |
| `title`, `author`, `licence` | Single-line plain text, 1–128 characters each. |
| `source_url`, `licence_url` | Absolute HTTP or HTTPS URL without credentials, up to 2048 characters each. |
| `modification_notes` | Plain text describing edits, 1–2048 characters. Tabs and line breaks are allowed. |

Treat URLs as inert text. Preserve their spelling and never fetch, preview, embed or execute them. Only a layer's local `source` supplies image data. Credits have no effect on rendering.

The 64 KiB limit counts the entire UTF-8 manifest, including credits and whitespace. The reference writer omits default values and uses compact JSON.

## SVG profile

Use an SVG root in the standard namespace with a zero-origin integer viewBox. Omit width and height or set them to the same pixel counts without units. Put `data-yk-channel` on a group or individual shape. This example works as a standalone banner.

```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 256">
  <rect width="1280" height="256" fill="#171424"/>
  <g data-yk-channel="lights" opacity="0.15" fill="#ffd891">
    <rect x="710" y="120" width="12" height="18"/>
    <rect x="732" y="120" width="12" height="18"/>
  </g>
</svg>
```

The allowed elements are `svg` at the root, `g`, `path`, `rect`, `circle`, `ellipse`, `line`, `polyline`, `polygon`, `defs`, `linearGradient`, `radialGradient` and `stop`. Use geometry, transforms, fill, stroke, opacity and gradient presentation attributes from the [reader's allowlist](../../../ykart.py). Paints support `none`, three- or six-digit hex colours and `url(#id)` referencing a declared local gradient. IDs must be unique within a layer. Limit each SVG to 10,000 elements and 32 levels including the root.

Convert text to paths. Remove editor metadata and stylesheets. No DTD, processing instructions other than the XML declaration, embedded images, external resources, event handlers, custom CSS, scripts or animation.

## Yukibot profile

### Managing artwork

Open **Properties → Artwork** in the instance workspace as Admin, Sudo or Root. The page opens in a new tab. Admins below Sudo see only the Artwork button in Properties.

Choose **Upload** or **Replace** and confirm **Install**. The browser checks the 16 MiB file limit before starting the transfer. Home shows the icon on the existing app card. The workspace shows both the banner and icon. **Reset** restores the selected slot's default for everyone on the instance. Expand **Credits** to read any canvas and layer attribution. URLs are plain text.

For a banner with named channels, choose an unbound channel and select **Bind**. Pick **Running** or **Occupied**, set the off and on opacities, then choose **Save channels**. Unbind all channels and choose **Clear bindings** to forget this banner's mappings. If another Admin saves first, discard and reload to review the current version.

### Import requirements

| Slot | Required dimensions for packages and direct imports |
| --- | --- |
| Banner | Exactly 5:1, minimum 1280 × 256, ideal 2560 × 512. |
| Icon | Exactly 256 × 256, one layer without channels. |

Direct PNG, JPEG and static WebP imports apply EXIF orientation before checking slot dimensions. They produce one WebP layer. Matching WebP files without EXIF or XMP keep their original bytes. For 16-bit greyscale PNGs, Yukibot matches any transparent sample at full precision and scales tones to WebP's 8-bit range.

The same side and pixel budgets apply to direct imports. Direct SVG imports use the viewBox dimensions. Video and animated images are unsupported.

Yukibot never crops or resizes uploads. A 1920 × 1080 screenshot is rejected. Prepare a 1920 × 384 banner before uploading it. A dimension mismatch returns HTTP 422 with the required and received dimensions and leaves the current artwork intact.

Direct imports use centred focus. Packages retain their authored `focus`. The future standalone editor will handle focal-point selection, cropping, resizing and other image edits. A viewer can use the focus to align a cover image without changing any layer.

Overrides are shared by all viewers of the instance. The node stores the active files as `.yukibot/banner.ykart` and `.yukibot/icon.ykart` under the instance directory.

Each banner remembers its own mappings in `.yukibot/banner.channels/<identity>.json`. Switching banners or resetting to the built-in default keeps those mappings. Upload the same banner again to restore them. Only clearing the active banner’s bindings forgets its mapping. The node keeps no copies of old images.

Identity uses the validated manifest with defaults filled in and the original bytes of each layer in draw order. Repacking the ZIP, changing compression, reordering ZIP entries or reformatting JSON preserves the mappings. Changes to metadata, focus, layer order or image bytes give a banner a separate identity.

### API

Portal uses `/api/workspace/{node_name}/{app_name}/artwork`. The node uses `/api/node/apps/{app_name}/artwork`. Replace `{slot}` with `banner` or `icon`. Visitors can read. Changes require Admin or higher on both hops and same-origin browser requests. Node grants use `artwork:read` and `artwork:write`.

| Method and suffix | Behaviour |
| --- | --- |
| `GET /{slot}` | Return the slot, revision, canvas identity, manifest, layer digests in draw order, discovered channels and bindings. An empty slot has revision `none`, null identity and manifest, and no digests. |
| `POST /{slot}/upload?revision=…` | Send one file in the multipart field `upload`. Accept `.ykart`, `.svg`, `.webp`, `.png`, `.jpg` and `.jpeg`. |
| `PUT /banner/channels` | Replace the active banner's bindings for this instance. Send an empty list to forget them and restore authored opacities. |
| `GET /{slot}/layers/{digest}` | Return a validated WebP or sanitised SVG layer. A matching `If-None-Match` returns 304. A digest absent from the installed slot returns 404. |
| `DELETE /{slot}?revision=…` | Remove the selected override. |

Use the exact revision from the latest read or successful write. A 412 means the slot changed. Reload and review before retrying. The revision covers both authored content and bindings. Editing bindings preserves the canvas identity.

Each `digests[i]` is the SHA-256 of the bytes served for `manifest.layers[i]`, including any SVG sanitisation. The layer ETag is the quoted digest. Responses use `Cache-Control: private, no-cache` so the browser can store the bytes and revalidate them on later visits. Both hops check access before a 304. The node checks that the layer still belongs to this instance and slot.

An unreadable package or mapping returns a slot with `problem` set to `invalid_package` or `invalid_mapping`. Layer requests return 409 until repaired. An Admin can use the reported revision to replace or reset damaged artwork, or replace or clear damaged bindings. Linked paths are rejected.

For example, upload [example.svg](example.svg) and send the following body to `PUT /banner/channels`, substituting the returned revision.

```json
{
  "revision": "<revision>",
  "bindings": [
    { "channel": "beacon", "signal": "running" },
    { "channel": "lights", "signal": "occupied", "off": 0.12, "on": 1 }
  ]
}
```

Bind up to 128 distinct names. `off` and `on` are opacity values from 0 to 1, defaulting to 0 and 1. Swap them to invert a signal. `running` follows the server. `occupied` is off when stopped or empty, on when at least one player is present and uses the authored opacity when a running server has no count. Static artwork never requests runtime data.

### Client-side rendering

Home and the workspace receive `icon` with its edit revision, single-layer digest and opacity. They can display the icon without a separate manifest request. The workspace stream also carries `banner.identity`, `banner.revision` and `banner.values`. Each slot is null when no usable override exists.

The node resolves bindings against the current readings. For example, `{"lights": 0}` hides every target named `lights`. Omitting `lights` restores each target's own authored opacity. Neither binding edits nor live updates require another image download.

The [banner renderer](../../../frontend/src/lib/workspace/Banner.svelte) reads the manifest when the canvas identity changes. It reuses matching layers from the displayed canvas and prepares missing layers in parallel. For a replacement with saved bindings, the preview waits for live values from the matching revision before showing the new stack. A failed or superseded load cancels outstanding downloads.

All layers share one cover crop. The slot's `inline_svg_sources` lists SVG sources with channels on individual groups or shapes. Each gets its own shadow root so local gradient IDs remain independent. All other layers use native images, including SVG layers controlled only by a layer opacity.

Channel changes fade over 250 ms. Set the CSS custom property `--artwork-fade` on an ancestor to change the duration. Reduced motion disables the fade.

### Bundled artwork

Edit the `.ykart` sources. Run `pnpm --dir frontend api:generate` to validate them, refresh the schema and export the sibling WebP fallbacks and focal positions. The current built-in catalogue uses one full-opacity WebP layer per package. Register new fallback imports in [artwork.ts](../../../frontend/src/lib/workspace/artwork.ts). Commit generated outputs with the sources.

The Factorio skyline was extended with the built-in image generator before import. The edit prompt was “Extend this existing banner vertically to a wide 5:1 landscape. Preserve the entire industrial skyline, pylons, cables and amber glow at their current positions across the central horizontal strip. Continue the dark pixel-art sky above and silhouetted foreground below. No text or new subjects.” The 7 Days to Die banner uses its original landscape with a 5:1 crop.
