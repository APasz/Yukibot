<script lang="ts">
  import Icon from './Icon.svelte';
  import { DRAG_THRESHOLD_PX, preventImplicitSubmit } from './gestures';

  let {
    name,
    label,
    checkedLabel,
    ariaLabel,
    hint,
    checked = $bindable(),
  }: {
    name: string;
    label: string;
    checkedLabel?: string;
    ariaLabel?: string;
    hint?: string;
    checked: boolean;
  } = $props();

  const id = $props.id();
  let grip: HTMLSpanElement;
  let drag: { pointerId: number; start: number; travel: number; from: number } | undefined;
  let position = $state<number>();
  let suppressClick = false;

  function startDrag(event: PointerEvent & { currentTarget: HTMLInputElement }) {
    if (!event.isPrimary || event.button !== 0 || drag) return;
    const input = event.currentTarget;
    suppressClick = false;
    const travel = input.clientWidth - grip.offsetWidth;
    if (travel <= 0) return;
    input.setPointerCapture(event.pointerId);
    drag = { pointerId: event.pointerId, start: event.clientX, travel, from: Number(checked) };
  }

  function moveDrag(event: PointerEvent) {
    if (event.pointerId !== drag?.pointerId) return;
    const delta = event.clientX - drag.start;
    if (position === undefined && Math.abs(delta) < DRAG_THRESHOLD_PX) return;
    position = Math.max(0, Math.min(1, drag.from + delta / drag.travel));
  }

  function endDrag(event: PointerEvent) {
    if (event.pointerId !== drag?.pointerId) return;
    if (event.type === 'pointerup') {
      moveDrag(event);
      if (position !== undefined) {
        checked = position >= 0.5;
        // A synthesized click after release would reverse the drag.
        suppressClick = true;
      }
    }
    drag = undefined;
    position = undefined;
  }
</script>

<label
  class="latch"
  class:choice={!!checkedLabel}
  class:dragging={position !== undefined}
  style:--position={position ?? Number(checked)}
>
  <input
    type="checkbox"
    {name}
    value="true"
    aria-label={ariaLabel}
    bind:checked
    data-tooltip-id={hint ? id : undefined}
    aria-describedby={hint ? id : undefined}
    onkeydown={(event) => {
      preventImplicitSubmit(event);
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      if (checkedLabel && (event.key === 'ArrowLeft' || event.key === 'ArrowRight')) {
        event.preventDefault();
        checked = event.key === 'ArrowRight';
      }
    }}
    onpointerdown={startDrag}
    onpointermove={moveDrag}
    onpointerup={endDrag}
    onpointercancel={endDrag}
    onlostpointercapture={endDrag}
    onclick={(event) => {
      if (suppressClick && event.detail) event.preventDefault();
    }}
  />
  <span class="latch-label">{checked && checkedLabel ? checkedLabel : label}</span>
  <span class="grip" bind:this={grip}>
    {#if checked && !checkedLabel}<Icon name="check" />{/if}
  </span>
</label>
{#if hint}
  <span class="tooltip" {id} role="tooltip" popover="hint">{hint}</span>
{/if}

<style>
  .latch {
    --grip: var(--latch-grip, 32px);
    position: relative;
    container-type: inline-size;
    place-items: center;
    min-height: 44px;
    min-width: 0;
    border-style: solid;
    border-width: var(--latch-divider, 0 1px 0 0);
    border-color: color-mix(in srgb, var(--mod-muted) 22%, var(--mod-border-hot));
    background: color-mix(in srgb, var(--mod-muted) 5%, var(--mod-card-2));
    color: color-mix(in srgb, var(--mod-text) 50%, var(--mod-muted));
    font-size: inherit;
    user-select: none;
  }
  .latch:has(:checked),
  .latch.choice {
    background: var(--mod-accent-dark);
    border-color: var(--mod-accent-text);
    color: var(--mod-text);
  }
  .latch:has(:focus-visible) {
    outline: 2px solid var(--mod-accent-text);
    outline-offset: -2px;
    z-index: 1;
  }
  .latch input {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    opacity: 0;
    cursor: pointer;
    touch-action: pan-y;
    z-index: 1;
  }
  .latch-label {
    width: calc(100% - var(--grip));
    text-align: center;
    transform: translateX(calc((0.5 - var(--position)) * var(--grip)));
  }
  .grip {
    position: absolute;
    inset: 0 auto 0 0;
    display: grid;
    place-items: center;
    width: var(--grip);
    transform: translateX(calc(var(--position) * (100cqi - var(--grip))));
    background: linear-gradient(90deg, var(--mod-border), var(--mod-border-hot));
    box-shadow: inset -1px 0 var(--mod-dim);
  }
  input:not(:checked) ~ .grip::before,
  .choice .grip::before {
    content: '';
    width: 9px;
    height: 16px;
    background: repeating-linear-gradient(90deg, currentColor 0 1px, transparent 1px 4px);
  }
  input:checked ~ .grip,
  .choice .grip {
    background: linear-gradient(
      100deg,
      var(--mod-accent),
      color-mix(in srgb, var(--mod-accent) 80%, var(--mod-accent-text))
    );
    color: var(--mod-control-foreground);
    box-shadow: inset 1px 0 var(--mod-accent-text);
  }
  .choice input:not(:checked) ~ .grip {
    box-shadow: inset -1px 0 var(--mod-accent-text);
  }
  .latch:hover {
    color: var(--mod-text);
    border-color: var(--mod-accent-text);
  }
  .latch:hover .grip {
    filter: brightness(1.16);
  }
  @media (prefers-reduced-motion: no-preference) {
    .latch:not(.dragging) :is(.grip, .latch-label) {
      transition: transform var(--mod-motion-medium) var(--mod-motion-ease);
    }
  }
  @media (forced-colors: active) {
    .grip {
      border: 1px solid ButtonText;
    }
  }
</style>
