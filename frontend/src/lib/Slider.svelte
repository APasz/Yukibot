<script lang="ts">
  import { DRAG_THRESHOLD_PX } from './gestures';
  import {
    endpointLabels,
    sliderDomain,
    type NumericScale,
    type PresetDirection,
    type SliderScales,
  } from './slider';

  let {
    id,
    label,
    caption,
    spectrum = false,
    scale,
    value,
    upper,
    upperScale,
    valueText,
    stepCustom,
    disabled = false,
    update,
  }: {
    id?: string;
    label: string;
    caption?: string;
    spectrum?: boolean;
    scale: NumericScale;
    value: number;
    upper?: number;
    upperScale?: NumericScale;
    valueText?: string;
    stepCustom?: (direction: PresetDirection) => void;
    disabled?: boolean;
    update: (value: number, index: number) => void;
  } = $props();

  const dual = $derived(upper !== undefined);
  const scales = $derived<SliderScales>(dual ? [scale, upperScale ?? scale] : [scale]);
  const domain = $derived(sliderDomain(scales));
  const first = $derived(fraction(value, scale));
  const start = $derived(dual ? first : 0);
  const end = $derived(upper === undefined ? first : fraction(upper, upperScale ?? scale));

  function fraction(position: number, { min, max }: NumericScale) {
    if (!domain || min == null || max == null || !(min <= position && position <= max)) return;
    return (position - domain.start) / domain.span;
  }

  // The entire track accepts pointer input. The native ranges handle snapping and keys.
  let drag: { pointerId: number; move: (event: PointerEvent) => void } | undefined;

  function startDrag(event: PointerEvent & { currentTarget: HTMLDivElement }) {
    if (!event.isPrimary || event.button !== 0 || !domain || drag) return;
    const track = event.currentTarget;
    const inputs = track.getElementsByTagName('input');
    const low = inputs[0];
    const high = dual ? inputs[1] : low;
    if (!low || !high) return;
    const lowEnabled = low.matches(':enabled');
    const highEnabled = dual && high.matches(':enabled');
    if (!lowEnabled && !highEnabled) return;
    // The native input spans the grip's travel, including fractional and relative CSS sizes.
    const { left: origin, width } = low.getBoundingClientRect();
    if (width <= 0) return;
    const radius = origin - track.getBoundingClientRect().left - track.clientLeft;
    const { start: minimum, span } = domain;
    const { clientX: startX, clientY: startY, pointerId, pointerType } = event;
    // Exact edits can temporarily cross the grips or fall between native steps.
    const from = origin + width * (first ?? 0);
    const to = origin + width * (end ?? 1);
    const middle = (from + to) / 2;
    const lower = lowEnabled && (!highEnabled || (from > to ? startX > middle : startX < middle));
    const center = lower ? from : to;
    const grabbed = (lower ? first : end) !== undefined && Math.abs(startX - center) <= radius;
    const shared = grabbed && lowEnabled && highEnabled && value === upper;
    const offset = grabbed ? startX - center : 0;
    let lastX = grabbed ? startX : undefined;
    let selected: HTMLInputElement | undefined;

    const move = ({ clientX: x, clientY: y, type }: PointerEvent) => {
      if (!selected) {
        // A finger touching the track may be starting a vertical page scroll.
        // Wait for a clear horizontal drag or a tap before committing an edit.
        if (pointerType === 'touch') {
          const dx = Math.abs(x - startX);
          const dy = Math.abs(y - startY);
          if (dy > dx && dy > DRAG_THRESHOLD_PX) return;
          if (type !== 'pointerup' && dx < DRAG_THRESHOLD_PX) return;
        }
        if (shared && x === startX && type !== 'pointerup') return;
        const moveLower = shared && x !== startX ? x < startX : lower;
        selected = moveLower ? low : high;
        selected.focus({ preventScroll: true });
      }
      if (x === lastX || selected.matches(':disabled')) return;
      lastX = x;
      selected.valueAsNumber = minimum + (span * (x - offset - origin)) / width;
      const next = selected.valueAsNumber;
      const index = selected === low ? 0 : 1;
      if (next !== (index ? upper : value)) update(next, index);
    };

    track.setPointerCapture(pointerId);
    drag = { pointerId, move };
    if (pointerType !== 'touch') move(event);
  }

  function moveDrag(event: PointerEvent) {
    if (drag?.pointerId === event.pointerId) drag.move(event);
  }
</script>

<!-- A direct mouse listener keeps Chromium from redirecting edge taps to adjoining inputs. -->
<div
  class="track control-rail"
  role="presentation"
  class:dual
  class:spectrum
  class:filled={!spectrum && start !== undefined && end !== undefined && end > start}
  class:unavailable={!domain}
  data-tooltip={!domain ? 'Slider unavailable. Enter an exact value.' : undefined}
  style:--start={start}
  style:--end={end}
  onmousedowncapture={(event) => event.preventDefault()}
  onpointerdown={startDrag}
  onpointermove={moveDrag}
  onpointerup={moveDrag}
  onlostpointercapture={(event) => {
    if (drag?.pointerId === event.pointerId) drag = undefined;
  }}
>
  {#each scales as limits, index}
    {@const { min, max, step } = limits}
    {@const position = index === 0 ? value : upper!}
    {@const offScale = (index === 0 ? first : end) === undefined}
    <input
      id={index === 0 ? id : undefined}
      type="range"
      {min}
      {max}
      {step}
      disabled={disabled || !domain || min === max}
      value={Number.isFinite(position) ? position : min}
      aria-label={dual ? label + ' ' + endpointLabels[index] + ' slider' : label}
      aria-valuetext={domain ? valueText : 'Slider unavailable'}
      oninput={(event) => update(event.currentTarget.valueAsNumber, index)}
      onkeydown={(event) => {
        if (!offScale) return;
        if (event.key === 'Home' && min != null) update(min, index);
        else if (event.key === 'End' && max != null) update(max, index);
        else if (stepCustom && (event.key === 'ArrowRight' || event.key === 'ArrowUp'))
          stepCustom('higher');
        else if (stepCustom && (event.key === 'ArrowLeft' || event.key === 'ArrowDown'))
          stepCustom('lower');
        else return;
        event.preventDefault();
      }}
    />
    {#if !offScale}
      <span
        aria-hidden="true"
        class="grip"
        class:rail-marker={!spectrum}
        class:lower={dual && index === 0}
      ></span>
    {/if}
  {/each}
  {#if caption !== undefined}
    <small class="value-caption" aria-hidden={!!valueText}>{caption}</small>
  {/if}
</div>

<style>
  .track {
    --min-grip: 16px;
    --thumb: var(--slider-grip-width, clamp(var(--min-grip), 30%, var(--control-marker-width)));
    --rail: var(--slider-rail-height, var(--control-rail-height));
    --travel: calc(100% - var(--thumb));
    --left: 0px;
    --right: calc(var(--thumb) / 2 + var(--travel) * (1 - var(--end)));
    --highlight: color-mix(in srgb, var(--mod-accent), white 38%);
    --rail-surface: var(--mod-card-2);
    --rail-fill: var(--mod-accent);
    position: relative;
    display: grid;
    align-items: center;
    flex: 1;
    min-width: 0;
    min-height: var(--control-height);
    background:
      linear-gradient(to top, var(--mod-border-hot) var(--rail), transparent var(--rail)),
      var(--mod-card-2);
    border: solid var(--mod-border-hot);
    border-width: var(--slider-borders, 1px);
    overflow: clip;
    isolation: isolate;
    direction: ltr;
    touch-action: pan-y;
    user-select: none;
    cursor: ew-resize;
  }
  .dual {
    --left: calc(var(--thumb) / 2 + var(--travel) * var(--start));
    border-inline: 0;
  }
  .filled::before,
  .filled::after,
  .spectrum::before {
    content: '';
    position: absolute;
    pointer-events: none;
    z-index: -1;
  }
  .filled::before,
  .filled::after {
    inset-inline: var(--left) var(--right);
  }
  .filled::after {
    bottom: 0;
    height: var(--rail);
    background: var(--mod-accent);
    box-shadow: inset 0 2px var(--highlight);
  }
  /* The glow extends one grip outwards and a quarter grip inwards. Keep
     the two masks independent so they can overlap on short intervals. */
  .filled::before {
    --outside: var(--slider-fade-outset, var(--thumb));
    --fade: calc(var(--outside) + var(--thumb) / 4);
    --edge:
      transparent, rgb(0 0 0 / 15%) calc(var(--fade) * 0.25),
      rgb(0 0 0 / 85%) calc(var(--fade) * 0.75), black var(--fade);
    --end-mask: linear-gradient(to left, var(--edge));
    inset-block: 0 var(--rail);
    margin-right: calc(-1 * var(--outside));
    background: linear-gradient(
      to top,
      var(--mod-accent),
      transparent var(--slider-fade-height, 75%)
    );
    opacity: var(--slider-fill-strength, 0.3);
    mask-image: var(--end-mask);
  }
  .dual.filled::before {
    margin-left: calc(-1 * var(--outside));
    mask-image: linear-gradient(to right, var(--edge)), var(--end-mask);
    mask-composite: intersect;
  }
  .spectrum {
    --thumb: var(--slider-grip-width, var(--min-grip));
    --rail: var(--slider-rail-height, 12px);
    --handle: white;
    --hue: hsl(calc(var(--end) * 1turn) 100% 50%);
    /* Align the red stops with the grip centre at either end of its travel. */
    background: linear-gradient(
        to right,
        #f00 calc(var(--thumb) / 2),
        #ff0,
        #0f0,
        #0ff,
        #00f,
        #f0f,
        #f00 calc(100% - var(--thumb) / 2)
      )
      bottom / 100% var(--rail) no-repeat;
    border-width: var(--slider-borders, 0);
  }
  .spectrum::before {
    inset: 0 0 var(--rail);
    background: radial-gradient(
      ellipse var(--slider-glow-radius, 40px) var(--slider-fade-height, 100%) at
        calc(100% - var(--right)) bottom,
      var(--hue),
      transparent
    );
    opacity: var(--slider-fill-strength, 0.4);
  }
  input[type='range'] {
    position: absolute;
    inset: 0 calc(var(--thumb) / 2);
    width: var(--travel);
    height: 100%;
    min-height: 0;
    opacity: 0;
    /* Native range dragging can edit before a vertical touch scroll is detected. */
    pointer-events: none;
  }
  .grip {
    left: calc(100% - var(--right));
    translate: -50% 0;
    width: var(--thumb);
    pointer-events: none;
  }
  .lower {
    left: var(--left);
  }
  /* Narrow only the visible markers, keeping drag travel and hit areas stable. */
  @supports (width: abs(1px)) {
    .dual .grip {
      --span: calc(var(--travel) * abs(var(--end, 1) - var(--start, 0)));
      width: min(var(--thumb), max(var(--min-grip), var(--span) * 0.75));
    }
  }
  .rail-marker {
    scale: 1 -1;
    color: var(--mod-accent-text);
  }
  .rail-marker::after {
    content: '';
    position: absolute;
    inset: 3px auto auto calc(50% - 3px);
    height: 8px;
    width: 6px;
    box-sizing: border-box;
    border-inline: 2px solid;
  }
  .spectrum .grip {
    position: absolute;
    bottom: 0;
    height: var(--rail);
    background: var(--handle);
    border-inline: 2px solid var(--mod-bg);
  }
  .spectrum .grip::before {
    content: '';
    position: absolute;
    inset: 2px;
    background: var(--hue);
  }
  .spectrum .grip::after {
    content: '';
    position: absolute;
    inset: auto 0 100%;
    height: 6px;
    clip-path: polygon(0 100%, 50% 0, 100% 100%);
    background: var(--handle);
  }
  .value-caption {
    margin-bottom: var(--control-marker-height);
    padding: 1px 5px;
    min-width: 0;
    text-align: center;
    font-size: 0.75rem;
    font-weight: 650;
    line-height: 1.25;
    font-variant-numeric: tabular-nums;
    pointer-events: none;
  }
  .track:not(:has(input:enabled)) {
    cursor: default;
    opacity: 0.65;
  }
  .track:has(input:focus-visible) {
    outline: 2px solid var(--highlight);
    outline-offset: -2px;
  }
  input:focus-visible + .grip {
    --handle: var(--mod-text);
    --wash: var(--mod-accent-text);
    color: var(--mod-bg);
    z-index: 1;
  }
  .spectrum input:focus-visible + .grip {
    box-shadow: 0 0 0 2px var(--mod-text);
  }
  @media (forced-colors: active) {
    .track {
      forced-color-adjust: none;
      --mod-bg: Canvas;
      --mod-card-2: Canvas;
      --mod-border-hot: GrayText;
      --mod-accent: Highlight;
      --mod-text: CanvasText;
      --mod-accent-text: CanvasText;
      --wash: Canvas;
      --highlight: Highlight;
      --handle: CanvasText;
      color: CanvasText;
    }
    .filled::before,
    .spectrum::before {
      display: none;
    }
  }
</style>
