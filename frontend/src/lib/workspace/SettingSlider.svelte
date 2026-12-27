<script lang="ts">
  import { endpointLabels } from './ranges';
  import type { NumericScale, PresetDirection } from './settings';

  let {
    label,
    scale,
    value,
    upper,
    upperScale,
    valueText,
    stepCustom,
    disabled = false,
    update,
  }: {
    label: string;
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
  const scales = $derived(dual ? [scale, upperScale ?? scale] : [scale]);
  const domain = $derived.by(() => {
    let start = Infinity;
    let end = -Infinity;
    for (const { min, max, step } of scales) {
      if (
        min == null ||
        max == null ||
        !(min < max) ||
        Math.max(Math.abs(min), Math.abs(max)) > Number.MAX_SAFE_INTEGER ||
        (step !== 'any' && !(step > 0))
      )
        return;
      start = Math.min(start, min);
      end = Math.max(end, max);
    }
    return { start, span: end - start };
  });
  const inputs: HTMLInputElement[] = [];

  function fraction(position: number) {
    if (!domain || !Number.isFinite(position)) return 0;
    return Math.max(0, Math.min(1, (position - domain.start) / domain.span));
  }

  function onScale(position: number, { min, max }: NumericScale) {
    return (
      Number.isFinite(position) &&
      (min == null || position >= min) &&
      (max == null || position <= max)
    );
  }

  // Use a shared hit area for paired handles and touch. Native inputs handle
  // keyboard navigation and snap each handle to its own scale.
  let drag: { pointerId: number; move: (event: PointerEvent) => void } | undefined;

  function startDrag(event: PointerEvent & { currentTarget: HTMLDivElement }) {
    if (
      event.target !== event.currentTarget ||
      !event.isPrimary ||
      event.button !== 0 ||
      !domain ||
      drag
    )
      return;
    const [low, high = low] = inputs;
    if (!low || !high || low.matches(':disabled')) return;
    const track = event.currentTarget;
    const thumb = parseFloat(getComputedStyle(track).getPropertyValue('--thumb'));
    const width = track.clientWidth - thumb;
    if (width <= 0) return;
    event.preventDefault();
    const { start, span } = domain;
    const origin = track.getBoundingClientRect().left + track.clientLeft + thumb / 2;
    const from = low.valueAsNumber;
    const to = high.valueAsNumber;
    const middle = origin + width * fraction((from + to) / 2);
    const { clientX: startX, clientY: startY, pointerId, pointerType } = event;
    // Keep the grab point on the thumb. A track press still jumps to the pointer.
    const lower = startX < middle;
    const center = origin + width * fraction(lower ? from : to);
    const grabbed =
      Math.abs(startX - center) <= thumb / 2 &&
      (lower || upper === undefined ? onScale(value, scale) : onScale(upper, upperScale ?? scale));
    const shared = grabbed && dual && from === to;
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
          if (dy > dx && dy > thumb / 2) return;
          if (type !== 'pointerup' && dx < thumb / 2) return;
        }
        if (shared && x === startX) return;
        selected = (shared ? x < startX : lower) ? low : high;
        selected.focus({ preventScroll: true });
      }
      if (x === lastX || selected.matches(':disabled')) return;
      lastX = x;
      selected.valueAsNumber = start + (span * (x - offset - origin)) / width;
      const index = selected === low ? 0 : 1;
      if (selected.valueAsNumber !== (index ? upper : value)) update(selected.valueAsNumber, index);
    };

    track.setPointerCapture(pointerId);
    drag = { pointerId, move };
    if (pointerType !== 'touch') move(event);
  }

  function moveDrag(event: PointerEvent) {
    if (drag?.pointerId === event.pointerId) drag.move(event);
  }
</script>

<div
  class="track"
  role="presentation"
  class:dual
  class:unavailable={!domain}
  data-tooltip={!domain ? 'Enter an exact value. This setting has no fixed range.' : undefined}
  style:--start={(dual ? fraction(value) : 0) * 100 + '%'}
  style:--end={fraction(upper ?? value) * 100 + '%'}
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
    {@const offScale = !onScale(position, limits)}
    <input
      bind:this={inputs[index]}
      type="range"
      {min}
      {max}
      {step}
      disabled={disabled || !domain}
      style:--offset={domain ? fraction(min!) : 0}
      style:--width={domain ? fraction(max!) - fraction(min!) : 1}
      class:empty={offScale}
      value={Number.isFinite(position) ? position : min}
      aria-label={dual ? label + ' ' + endpointLabels[index] + ' slider' : label}
      aria-valuetext={domain ? valueText : 'No bounded scale'}
      oninput={(event) => update(event.currentTarget.valueAsNumber, index)}
      onclick={(event) => {
        if (offScale) update(event.currentTarget.valueAsNumber, index);
      }}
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
  {/each}
</div>

<style>
  .track {
    --thumb: 14px;
    position: relative;
    display: grid;
    align-items: center;
    flex: 1;
    min-width: 0;
    min-height: var(--control-height);
    background: var(--mod-card-2);
    border: solid var(--mod-border-hot);
    border-width: var(--slider-borders, 1px 0 1px 1px);
    isolation: isolate;
    direction: ltr;
    touch-action: pan-y;
    cursor: pointer;
  }
  .dual {
    border-inline: 0;
  }
  .track::before {
    content: '';
    position: absolute;
    inset-inline: 0;
    height: 4px;
    background: linear-gradient(
      to right,
      var(--mod-border-hot) var(--start),
      var(--mod-accent) var(--start) var(--end),
      var(--mod-border-hot) var(--end)
    );
  }
  input[type='range'] {
    grid-area: 1/1;
    min-width: 0;
    left: calc((100% - var(--thumb)) * var(--offset));
    width: calc(var(--thumb) + (100% - var(--thumb)) * var(--width));
    position: relative;
    appearance: none;
    background: transparent;
    min-height: 0;
    height: 100%;
    cursor: pointer;
    --fill: var(--mod-accent);
  }
  .dual input {
    pointer-events: none;
  }
  @media (any-pointer: coarse) {
    input[type='range'] {
      pointer-events: none;
    }
  }
  .dual input:first-child {
    --fill: var(--mod-bg);
  }
  .dual input:focus-visible {
    z-index: 1;
    --ring: 0 0 0 2px var(--mod-text);
  }
  .track:has(:disabled) {
    cursor: default;
  }
  .track:has(:disabled)::before {
    opacity: 0.5;
  }
  input:disabled {
    cursor: default;
  }
  .unavailable input,
  .empty {
    opacity: 0;
  }
  .track:focus-within {
    outline: 2px solid var(--mod-accent);
    outline-offset: -2px;
  }
  input:focus-visible {
    outline: 0;
  }
  input::-webkit-slider-thumb {
    appearance: none;
    width: var(--thumb);
    height: var(--thumb);
    background: var(--fill);
    box-shadow: var(--ring, none);
    border: 3px solid var(--mod-accent);
    border-radius: 0;
  }
  input::-moz-range-thumb {
    box-sizing: border-box;
    width: var(--thumb);
    height: var(--thumb);
    background: var(--fill);
    box-shadow: var(--ring, none);
    border: 3px solid var(--mod-accent);
    border-radius: 0;
  }
  @media (pointer: coarse) {
    .track {
      --thumb: 18px;
    }
  }
</style>
