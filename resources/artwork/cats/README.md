# Yukibot · The resident cat

Open [preview.html](preview.html) to browse the set. The preview works locally, with no installation or external requests. Click a pose to save its SVG. The notification and connection controls are simulations.

## Choosing an SVG

| Folder | Files | Canvas | Use |
| --- | ---: | --- | --- |
| pages | 6 | 80 × 80 | Active About, error and offline-node illustrations |
| states | 10 | 80 × 80 | Extra page artwork, including cable scenes and maintenance |
| blueprints | 4 | 80 × 80 | Satisfactory blueprint thumbnails and details |
| faces | 6 | 80 × 80 | Simplified heads for 24–40 px slots |
| perches | 6 | 240 × 160 | Paws on a dialog or toast, with the star from About |
| cable | 6 | 360 × 180 | Sleep, suspicion, repair, alibi, recovery and sabotage |
| animated | 6 | Mixed | Standalone CSS motion with static fallback |

The application reads the six static files in **pages** directly. `web_api/status_content.py` loads error illustrations, and `frontend/src/About.svelte` imports `pages/about.svg`. Offline nodes share the sleeping cat in `pages/framework_error.svg`. Keep these files here rather than copying them into another asset directory. The Blueprints tab uses `blueprints/blueprint_compact.svg` on tiles and `blueprints/blueprint.svg` in the inspector when a game icon is unavailable. The upside-down and unavailable poses are optional alternatives.

The page SVGs retain the 80 × 80 viewBox, `mod-status-figure-svg` class and `aria-hidden="true"`. Use the neighbouring message to explain the status. For an image next to that text, set `alt=""`. Use full illustrations for page-sized slots and **faces** for compact slots; expressions are clearer at 32–40 px than at 24 px.

All SVGs use transparent, self-contained vector geometry. They contain no scripts or external references. Perch and cable files use a clip ID specific to each pose. Use image elements if you repeat the same file, or prefix its IDs and references when inlining multiple copies. Each `data-part` label identifies a group such as the paws, face or hard hat. The extra styles in **animated** use scoped CSS and honour reduced motion. A static viewer shows the first frame.

## On a dialog

The head stops at the rim and the paws extend below it. Position the image on a container with visible overflow. Allow room above the dialog and about 24 px between the rim and the first line of text.

```html
<div class="dialog">
  <img class="resident" src="perches/idle.svg" alt="">
  <!-- Dialog content -->
</div>
```

```css
.dialog { position: relative; overflow: visible; }
.resident {
  position: absolute;
  top: 0;
  left: 50%;
  width: min(224px, 100%);
  transform: translate(-50%, -82.5%);
  pointer-events: none;
}
```

For **cable**, use a width up to 360 px and translate vertically by `-83.333333%`. If the dialog clips its content, place the image in a positioned wrapper around the dialog.

## The occasional repair

The plain framework SVG is always the sleeping pose. A host chooses whether to show the alternate artwork. Roll just once when an incident starts, then reuse the choice if the page redraws.

```js
const repair = Math.random() < 0.05;
const image = repair ? 'animated/framework_repair.svg' : 'pages/framework_error.svg';
```

For a still repair scene, use `states/framework_repair.svg`. The other square variants include the crooked hat in `states/framework_caught.svg` and the restored connection in `states/framework_online.svg`.

## Optional interactions

For ear flicks, pats, star theft and the cable gag, add **live** to a page. The controller uses the same vector drawing functions as the files. Use a positioned host with visible overflow just as for the static perch.

```html
<link rel="stylesheet" href="live/cats.css">
<script src="live/art.js"></script>
<script src="live/cats.js"></script>
<script>
  const cat = YukibotCats.mount(document.querySelector('.dialog'));
  // cat.setAsleep(true) or cat.setAsleep(false)
  // cat.pat() or cat.nudge()
  // cat.destroy() before removing a persistent host
</script>
```

For the cable scene, use a dedicated host. The controller rolls when mounted offline and on transitions from online to offline. Reuse the same instance for the same incident.

```js
const cat = YukibotCats.mount(document.querySelector('.connection'), {
  scene: 'cable',
  online: false,
  repairChance: 0.05
});
cat.setOnline(true); // Call when the real connection recovers.
```

The plug triggers a repair attempt while offline. Pat the cat mid-repair to catch it. The cat never calls your services or changes a real connection. Only the example opts into simulated unplugging with `allowUnplug: true`. Both hit areas are ordinary keyboard-accessible buttons. Set `patLabel` and `propLabel` for localisation. Use `idle: false` to disable idle motion, or set `--yb-left` and `--yb-width` on the host for positioning. Keep the paws away from actionable controls. Use `destroy()` to end a cameo with the toast.

## Edit the artwork

The shared palette and shapes in **live/art.js**, together with the compositions in **source/build.cjs**, are the source of truth. Change these sources rather than editing generated SVGs.

From the repository root, run:

```sh
node resources/artwork/cats/source/build.cjs
pnpm --dir frontend build
```

The first command regenerates all 44 SVGs and the preview index, overwriting manual SVG edits. It requires no third-party packages. The frontend build refreshes the bundled About illustration and the generated browser-failure illustration. Commit source changes and regenerated assets together.
