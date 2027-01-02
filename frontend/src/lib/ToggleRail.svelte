<script module lang="ts">
  import { on } from 'svelte/events';
  import { DRAG_THRESHOLD_PX } from './gestures';

  const visitorChance = 0.015;

  function targetFor(rail: HTMLElement) {
    const host = rail.parentElement;
    if (host instanceof HTMLButtonElement) return host;
    if (host instanceof HTMLDivElement && host.role === 'radiogroup') return host;
    const input = host instanceof HTMLLabelElement ? host.control : null;
    if (input instanceof HTMLInputElement && input.type === 'checkbox') return input;
    throw new Error('A toggle rail requires a checkbox label, toggle button or radio group.');
  }

  function suppressClick(event: Event) {
    if (!(event instanceof MouseEvent) || !event.detail) return;
    event.preventDefault();
    event.stopImmediatePropagation();
  }
</script>

<script lang="ts">
  import Icon, { type IconName } from './Icon.svelte';

  type Rail =
    | {
        selected: number;
        count: 2 | 3;
        keystone?: string;
        marker?: IconName;
        preview?: number;
        checked?: never;
      }
    | {
        checked: boolean;
        selected?: never;
        count?: never;
        keystone?: never;
        marker?: never;
        preview?: never;
      };

  let { checked, selected, count = 2, keystone, marker, preview = $bindable() }: Rail = $props();
  const current = $derived(selected ?? Number(checked));
  const displayed = $derived(preview ?? current);
  const active = $derived(selected !== undefined || displayed === 1);
  let visitorAt = $state<number>();
  const visitor = $derived(visitorAt === current);

  function visit() {
    // Reset and discard can return to this position without another user activation.
    const position = current;
    return () => {
      if (visitorAt === position) visitorAt = undefined;
    };
  }

  function attachToggle(rail: HTMLElement) {
    const target = targetFor(rail);
    // Button actions can be asynchronous. Only show a visitor once the new state takes effect.
    const button = target instanceof HTMLButtonElement;
    const detachVisitor = on(target, button ? 'click' : 'change', () => {
      const destination = button ? Number(!checked) : current;
      visitorAt = Math.random() < visitorChance ? destination : undefined;
    });
    let gesture: AbortController | undefined;

    const detach = on(target, 'pointerdown', (start) => {
      if (gesture || !start.isPrimary || start.button !== 0) return;
      const control = target instanceof HTMLDivElement ? start.target : target;
      if (!(control instanceof HTMLInputElement || control instanceof HTMLButtonElement)) return;
      if (control.matches(':disabled')) return;
      target.removeEventListener('click', suppressClick, true);
      const { pointerId, clientX, clientY } = start;
      gesture = new AbortController();
      const options = { capture: true, signal: gesture.signal };
      let travel = 0;
      let origin = 0;
      let position = current;

      function clearGesture() {
        gesture?.abort();
        gesture = undefined;
        if (!travel) return;
        preview = undefined;
        rail.style.removeProperty('--drag-position');
      }

      function suppressNextClick() {
        target.addEventListener('click', suppressClick, { capture: true, once: true });
      }

      function cancel() {
        clearGesture();
        // A captured pointer can still generate a click after the window loses focus.
        suppressNextClick();
      }

      function move(event: PointerEvent) {
        if (event.pointerId !== pointerId) return;
        if (event.type === 'pointermove' && !event.buttons) return cancel();
        const dx = event.clientX - clientX;
        if (!travel) {
          const dy = event.clientY - clientY;
          if (Math.abs(dx) < DRAG_THRESHOLD_PX || Math.abs(dy) > Math.abs(dx)) return;
          const bounds = rail.getBoundingClientRect();
          travel = bounds.width / count;
          if (!travel) return;
          // Choices follow the pointer between option centres. Switches drag from their current state.
          origin = selected !== undefined ? bounds.left + travel / 2 : clientX - position * travel;
          // Ordinary presses retain native release-outside cancellation.
          if (event.type === 'pointermove') target.setPointerCapture(pointerId);
        }
        const next = Math.max(0, Math.min(count - 1, (event.clientX - origin) / travel));
        if (next === position) return;
        position = next;
        const index = Math.round(next);
        if (index !== preview) preview = index;
        rail.style.setProperty('--drag-position', String(next));
      }

      function end(event: PointerEvent) {
        if (event.pointerId !== pointerId) return;
        if (event.type === 'lostpointercapture' && event.target !== target) return;
        if (event.type !== 'pointerup') return cancel();
        move(event);
        clearGesture();
        if (!travel) return;

        const index = Math.round(position);
        if (target instanceof HTMLDivElement) {
          const radio = target.getElementsByTagName('input').item(index);
          if (!radio || radio.type !== 'radio') throw new Error(`Missing radio at index ${index}.`);
          if (radio.checked) radio.focus({ preventScroll: true });
          else radio.click();
        } else if (index !== current) {
          // A mouse click will follow on the captured control. Touch drags can omit it.
          if (event.pointerType === 'mouse' && event.target === target) return;
          target.click();
        }
        suppressNextClick();
      }

      window.addEventListener('pointermove', move, options);
      window.addEventListener('pointerup', end, options);
      window.addEventListener('pointercancel', end, options);
      window.addEventListener('lostpointercapture', end, options);
      window.addEventListener('blur', cancel, { signal: gesture.signal });
    });

    return () => {
      gesture?.abort();
      detach();
      detachVisitor();
      target.removeEventListener('click', suppressClick, true);
    };
  }
</script>

<span
  class="toggle-rail"
  class:choice={selected !== undefined}
  class:visiting={visitor}
  class:dragging={preview !== undefined}
  class:active
  style:--rail-position={displayed}
  style:--keystone={keystone}
  aria-hidden="true"
  {@attach attachToggle}
>
  <span class="thumb">
    {#if selected === undefined || marker}
      <span class="mark" class:pin={marker === 'pin'}
        ><Icon name={marker ?? (active ? 'check' : 'close')} /></span
      >
    {:else if !visitor || keystone}
      <span class="stone"></span>
    {/if}
    {#if visitor}
      <svg
        class="cat"
        class:beside={!!keystone}
        viewBox="0 0 32 20"
        shape-rendering="crispEdges"
        {@attach visit}
      >
        <path fill="var(--rail-fill)" d="M4 18V9H6V0H8V2H10V4H12V5H20V4H22V2H24V0H26V9H28V18Z" />
        <path fill="#ffcadf" d="M7 3h1v1h1v1h1v1H7zM25 3h-1v1h-1v1h-1v1h3z" />
        <path fill="#fcf2ff" d="M6 15v-4h2V8h5v1h2v1h2V9h2V8h5v3h2v4h-2v2H8v-2z" />
        <path class="eyes" fill="#191127" d="M10 9h2v4h-2zM20 9h2v4h-2z" />
        <path fill="#191127" d="M15 12h2v2h-2zM13 14h2v1h-2zM17 14h2v1h-2z" />
        <path fill="#ffcadf" d="M7 13h3v1H7zM22 13h3v1h-3z" />
        <path
          fill="var(--mod-accent-text)"
          d="M0 11h5v1H0zM1 14h4v1H1zM27 11h5v1h-5zM27 14h4v1h-4z"
        />
        <path fill="#fcf2ff" stroke="var(--rail-fill)" d="M6 16h5v4H6zM21 16h5v4h-5z" />
      </svg>
    {/if}
  </span>
  <span class="divider"></span>
  {#if count === 3}
    <span class="divider second"></span>
  {/if}
</span>

<style>
  .toggle-rail {
    --slot: calc(100% / var(--rail-count, 2));
    --rail-fill: var(--toggle-inactive, color-mix(in srgb, var(--mod-muted), var(--mod-dim)));
    --active: var(--toggle-accent, var(--mod-accent));
    --ink: var(--mod-text);
    --wash: color-mix(in srgb, var(--rail-fill) 18%, var(--rail-surface));
    position: absolute;
    inset: auto 0 0;
    height: var(--rail-height);
    background: var(--mod-border-hot);
    pointer-events: none;
    clip-path: inset(-32px 0 0);
  }
  .visiting {
    container: toggle / inline-size;
  }
  .choice {
    /* Keep the glow behind both rows of labels. */
    z-index: -1;
  }
  .active {
    --rail-fill: var(--active);
    --ink: var(--mod-accent-text);
  }
  /* Paint the dividers above the fill but below the moving marker. */
  .toggle-rail::before,
  .thumb {
    position: absolute;
    inset: 0 auto 0 0;
    width: var(--slot);
    transform: translateX(calc(var(--drag-position, var(--rail-position)) * 100%));
  }
  .toggle-rail::before {
    content: '';
    background: var(--rail-fill);
    box-shadow: inset 0 2px color-mix(in srgb, var(--rail-fill), white 38%);
  }
  .thumb {
    z-index: 1;
  }
  .choice .thumb::before {
    content: '';
    position: absolute;
    inset: auto 3px 100%;
    height: 32px;
    background: linear-gradient(transparent, var(--wash));
    z-index: -1;
  }
  .divider {
    position: absolute;
    inset: 0 auto 0 var(--slot);
    width: 3px;
    transform: translateX(-50%) skewX(-32deg);
    background: color-mix(in srgb, var(--mod-muted) 75%, var(--mod-dim));
    box-shadow:
      -2px 0 var(--rail-surface),
      2px 0 var(--rail-surface);
  }
  .second {
    left: calc(2 * var(--slot));
  }
  .mark,
  .stone {
    position: absolute;
    bottom: 0;
    left: 50%;
    transform: translateX(-50%);
    width: min(36px, 92%);
    height: 17px;
    display: grid;
    justify-items: center;
    background: var(--rail-surface);
    clip-path: polygon(0 0, 100% 0, 70% 100%, 30% 100%);
    color: var(--ink);
  }
  .mark::before,
  .stone::before {
    content: '';
    position: absolute;
    inset: 0 4px 2px;
    clip-path: inherit;
    background: var(--wash);
  }
  .stone::before {
    inset: 1px 6px 3px;
    background: var(--keystone, var(--rail-fill));
    box-shadow:
      inset 0 2px #ffffff60,
      inset 0 -2px #0002;
  }
  .mark :global(.icon) {
    position: relative;
    width: 14px;
    height: 14px;
    stroke-width: 3.2;
  }
  .choice .mark :global(.icon) {
    stroke-width: 2.4;
    color: var(--toggle-marker, var(--ink));
  }
  .mark.pin :global(.icon) {
    width: 15px;
    height: 15px;
    fill: currentColor;
    stroke-width: 2;
  }
  .thumb .cat {
    position: absolute;
    width: 32px;
    height: 20px;
    bottom: 0;
    left: 50%;
    margin-left: -16px;
  }
  .cat.beside {
    margin-left: 16px;
  }
  .mark + .cat {
    display: none;
  }
  @container toggle (min-width: 76px) {
    .visiting .mark {
      width: 17px;
      margin-left: 9px;
      clip-path: polygon(0 0, 70% 0, 100% 45%, 100% 100%, 0 100%);
    }
    .mark + .cat {
      display: block;
      margin-left: -19px;
      width: 20px;
      height: 17px;
    }
  }
  @media (prefers-reduced-motion: no-preference) {
    .toggle-rail:not(.dragging)::before,
    .toggle-rail:not(.dragging) .thumb {
      transition: transform var(--mod-motion-medium) var(--mod-motion-ease);
    }
    .cat {
      animation: peek 290ms ease-out;
    }
    .eyes {
      transform-origin: 50% 55%;
      animation: blink 160ms 410ms;
    }
  }
  @keyframes peek {
    from {
      transform: translateY(18px);
    }
    65% {
      transform: translateY(-2px);
    }
  }
  @keyframes blink {
    50% {
      transform: scaleY(0.15);
    }
  }
  @media (forced-colors: active) {
    .toggle-rail {
      forced-color-adjust: none;
      background: Canvas;
      --active: Highlight;
      --toggle-marker: CanvasText;
      --toggle-inactive: CanvasText;
      --rail-surface: Canvas;
      --mod-accent-text: CanvasText;
      --mod-text: CanvasText;
      --wash: Canvas;
    }
    .divider {
      background: CanvasText;
    }
    .stone::before {
      background: Highlight;
    }
    .choice .thumb::before {
      background: none;
    }
  }
</style>
