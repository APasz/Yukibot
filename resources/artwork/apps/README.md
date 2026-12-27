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
  "focus": { "x": 0.55, "y": 0.5 },
  "layers": [
    { "source": "layers/coast.webp" },
    { "source": "layers/lanterns.svg", "channel": "glow", "opacity": 0.4 }
  ]
}
```

Use UTF-8 JSON with unique keys. Reject unknown fields and unsupported versions. Required fields are `version`, `width`, `height` and `layers`. Optional `title`, `author` and `licence` are plain text, 1–128 characters each. Omit absent metadata. Keep scripts, URLs to resources, game identifiers, events and playback rules out of the file.

- The first layer is the back. Draw every layer over the previous one using normal source-over compositing. All layers cover the full canvas and share its crop. Use transparent pixels or SVG geometry to position objects.
- `focus` sets the alignment of a cover crop. Both axes run from 0 to 1 and default to 0.5. For example, `x = 0.25` removes one quarter of the excess width from the left and the rest from the right.
- Each source matches `layers/[a-z][a-z0-9_-]{0,47}\.(webp|svg)`. Raster layers must be static WebP with exactly the canvas dimensions. Apply any EXIF rotation or reflection before packaging. Raw JPEG and PNG are import formats only.
- Layer opacity defaults to 1. A channel names an optional opacity override. Use `[a-z][a-z0-9_]{0,47}`. Reuse the same name to control several targets together. An unbound channel keeps each target's authored opacity. Layer and group opacity compose normally.
- Bounds are 1–16 layers, 1–8192 pixels per side, 16,777,216 pixels per canvas and 33,554,432 pixels across all layers. Count vector layers at canvas size.
- The archive and any single member are limited to 16 MiB, with 32 MiB total expanded, 100:1 maximum compression per file, 64 KiB for the manifest and 2 MiB per SVG.

From the directory containing the manifest and layers, run `zip -X ../harbour.ykart manifest.json layers/*`. Use `zip -0` instead on highly compressible files. From the repository root, check a package with `uv run python -c 'import pathlib, ykart, sys; print(ykart.unpack(pathlib.Path(sys.argv[1]).read_bytes()).manifest)' harbour.ykart`.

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

| Slot | Packaged canvas | Direct image import |
| --- | --- | --- |
| Banner | Exactly 5:1, minimum 1280 × 256, ideal 2560 × 512 | Largest centred 5:1 crop without upscaling. A 1920 × 1080 screenshot becomes 1920 × 384. |
| Icon | 256 × 256, one layer without channels | Centre-crop to a square and resize to 256 × 256. |

Direct PNG, JPEG and static WebP imports apply EXIF orientation and produce a single WebP layer. Matching WebP files without EXIF or XMP keep their original bytes. The input must fit the same side and pixel budgets. Direct SVG and packaged art must already match the slot. Video and animated images are unsupported.

Overrides are shared by all viewers of the instance. The node stores the active files as `.yukibot/banner.ykart` and `.yukibot/icon.ykart` under the instance directory.

Each banner remembers its own mappings in `.yukibot/banner.channels/<identity>.json`. Switching banners or resetting to the built-in default keeps those mappings. Upload the same banner again to restore them. Only clearing the active banner’s bindings forgets its mapping. The node keeps no copies of old images.

Identity uses the validated manifest with defaults filled in and the original bytes of each layer in draw order. Repacking the ZIP, changing compression, reordering ZIP entries or reformatting JSON preserves the mappings. Changes to metadata, focus, layer order or image bytes give a banner a separate identity.

### API

Portal uses `/api/workspace/{node_name}/{app_name}/artwork`. The node uses `/api/node/apps/{app_name}/artwork`. Replace `{slot}` with `banner` or `icon`. Visitors can read. Changes require Admin or higher on both hops and same-origin browser requests. Node grants use `artwork:read` and `artwork:write`.

| Method and suffix | Behaviour |
| --- | --- |
| `GET /{slot}` | Return slot, revision, manifest, discovered channels and bindings. An empty slot has revision `none` and a null manifest. |
| `POST /{slot}/upload?revision=…` | Send one file in the multipart field `upload`. Accept `.ykart`, `.svg`, `.webp`, `.png`, `.jpg` and `.jpeg`. |
| `PUT /banner/channels` | Replace the active banner's bindings for this instance. Send an empty list to forget them and restore authored opacities. |
| `GET /{slot}/image` | Render the current image. Empty slots return 404 so clients can use profile, game or generic defaults. Revalidate with `If-None-Match` when live state changes. |
| `DELETE /{slot}?revision=…` | Remove the selected override. |

Use the exact revision from the latest read or successful write. A 412 means the slot changed. Reload and review before retrying. Revisions cover authored content and bindings. The rendered image ETag also accounts for the current signal values.

An unreadable package or mapping returns a slot with `problem` set to `invalid_package` or `invalid_mapping`. Image requests return 409 until repaired. An Admin can use the reported revision to replace or reset damaged artwork, or replace or clear damaged bindings. Linked paths are rejected.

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

### Bundled artwork

Edit the `.ykart` sources. Run `pnpm --dir frontend api:generate` to validate them, refresh the schema and export the sibling WebP fallbacks and focal positions. The current built-in catalogue uses one full-opacity WebP layer per package. Register new fallback imports in [artwork.ts](../../../frontend/src/lib/workspace/artwork.ts). Commit generated outputs with the sources.

The Factorio skyline was extended with the built-in image generator before import. The edit prompt was “Extend this existing banner vertically to a wide 5:1 landscape. Preserve the entire industrial skyline, pylons, cables and amber glow at their current positions across the central horizontal strip. Continue the dark pixel-art sky above and silhouetted foreground below. No text or new subjects.” The 7 Days to Die banner uses its original landscape with a 5:1 crop.
