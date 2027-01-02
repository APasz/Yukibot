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

  function isChecked(control: HTMLInputElement | HTMLButtonElement): boolean {
    if (control instanceof HTMLInputElement) return control.checked;
    const value = control.ariaChecked ?? control.ariaPressed;
    if (value !== 'true' && value !== 'false') throw new Error('Missing binary toggle state.');
    return value === 'true';
  }

  function suppressClick(event: Event) {
    if (!(event instanceof MouseEvent) || !event.detail) return;
    event.preventDefault();
    event.stopImmediatePropagation();
  }
</script>

<script lang="ts">
  import Icon from './Icon.svelte';

  type Rail =
    | { selected: number; count: 2 | 3; keystone?: string; preview?: number }
    | { selected?: never; count?: never; keystone?: never; preview?: never };

  let { selected, count = 2, keystone, preview = $bindable() }: Rail = $props();
  let visitor = $state(false);

  function attachToggle(rail: HTMLElement) {
    const target = targetFor(rail);
    const detachVisitor = on(
      target,
      target instanceof HTMLButtonElement ? 'click' : 'change',
      () => {
        visitor = Math.random() < visitorChance;
      },
    );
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
      let position = selected ?? Number(isChecked(control));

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
        } else if (Boolean(index) !== isChecked(target)) {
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
  data-preview={preview}
  style:--rail-position={selected}
  style:--keystone={keystone}
  aria-hidden="true"
  {@attach attachToggle}
>
  <span class="thumb">
    {#if selected === undefined}
      <span class="mark"><Icon name="check" /><Icon name="close" /></span>
    {:else if !visitor || keystone}
      <span class="stone"></span>
    {/if}
    {#if visitor}
      <svg class="cat" class:beside={!!keystone} viewBox="0 0 32 20" shape-rendering="crispEdges">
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
    --rail-position: 0;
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
  .choice,
  .toggle-rail[data-preview='1'],
  :global(input:checked) ~ .toggle-rail:not([data-preview]),
  :global(button:is([aria-pressed='true'], [aria-checked='true']))
    > .toggle-rail:not([data-preview]) {
    --rail-position: 1;
    --tick: block;
    --cross: none;
    --rail-fill: var(--active);
    --ink: var(--mod-accent-text);
  }
  .thumb {
    position: absolute;
    inset: 0 auto 0 0;
    width: var(--slot);
    background: var(--rail-fill);
    box-shadow: inset 0 2px color-mix(in srgb, var(--rail-fill), white 38%);
    transform: translateX(calc(var(--drag-position, var(--rail-position)) * 100%));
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
    display: var(--tick, none);
  }
  .mark :global(.icon:last-child) {
    display: var(--cross, block);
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
    .toggle-rail:not([data-preview]) .thumb {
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
