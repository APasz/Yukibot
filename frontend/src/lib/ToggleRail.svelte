<script module lang="ts">
  import { on } from 'svelte/events';
  import { DRAG_THRESHOLD_PX } from './gestures';

  type Toggle = HTMLInputElement | HTMLButtonElement;

  function controlFor(rail: HTMLElement): Toggle {
    const host = rail.parentElement;
    if (host instanceof HTMLButtonElement) return host;
    const input = host instanceof HTMLLabelElement ? host.control : null;
    if (input instanceof HTMLInputElement && input.type === 'checkbox') return input;
    throw new Error('A toggle rail requires a checkbox label or toggle button.');
  }

  function isChecked(control: Toggle): boolean {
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

  function attachDrag(rail: HTMLElement) {
    const control = controlFor(rail);
    let gesture: AbortController | undefined;

    const detach = on(control, 'pointerdown', (start) => {
      if (gesture || !start.isPrimary || start.button !== 0 || control.matches(':disabled')) return;
      control.removeEventListener('click', suppressClick, true);
      const from = Number(isChecked(control));
      const { pointerId, clientX, clientY } = start;
      gesture = new AbortController();
      const options = { capture: true, signal: gesture.signal };
      let travel = 0;
      let position = from;

      function clearGesture() {
        gesture?.abort();
        gesture = undefined;
        if (!travel) return;
        rail.classList.remove('dragging');
        rail.style.removeProperty('--rail-position');
      }

      function suppressNextClick() {
        control.addEventListener('click', suppressClick, { capture: true, once: true });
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
          travel = rail.getBoundingClientRect().width / 2;
          if (!travel) return;
          // Ordinary presses retain native release-outside cancellation.
          if (event.type === 'pointermove') control.setPointerCapture(pointerId);
          rail.classList.add('dragging');
        }
        const next = Math.max(0, Math.min(1, from + dx / travel));
        if (next === position) return;
        position = next;
        rail.style.setProperty('--rail-position', String(next));
      }

      function end(event: PointerEvent) {
        if (event.pointerId !== pointerId) return;
        if (event.type === 'lostpointercapture' && event.target !== control) return;
        if (event.type !== 'pointerup') return cancel();
        move(event);
        clearGesture();
        if (!travel) return;

        const checked = position >= 0.5;
        if (checked !== isChecked(control)) {
          // A mouse click will follow on the captured control. Touch drags can omit it.
          if (event.pointerType === 'mouse' && event.target === control) return;
          control.click();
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
      control.removeEventListener('click', suppressClick, true);
    };
  }
</script>

<script lang="ts">
  import Icon from './Icon.svelte';

  let { choice = false }: { choice?: boolean } = $props();
</script>

<span class="toggle-rail" class:choice aria-hidden="true" {@attach attachDrag}>
  <span class="thumb"></span>
  {#if !choice}<span class="mark"><Icon name="check" /></span>{/if}
</span>

<style>
  .toggle-rail {
    --rail-position: 0;
    --rail-fill: var(--toggle-inactive, color-mix(in srgb, var(--mod-muted), var(--mod-dim)));
    --rail-active: var(--toggle-accent, var(--mod-accent));
    position: absolute;
    inset: auto 0 0;
    height: var(--rail-height);
    background: var(--mod-border-hot);
    pointer-events: none;
    overflow: hidden;
  }
  :global(input:checked) ~ .toggle-rail,
  :global(button:is([aria-pressed='true'], [aria-checked='true'])) > .toggle-rail {
    --rail-position: 1;
    --rail-fill: var(--rail-active);
    --rail-mark: var(--rail-active);
    --rail-outline: 1px var(--toggle-outline, var(--mod-accent-text));
    --rail-tick: block;
  }
  .thumb {
    position: absolute;
    inset: 0 auto 0 0;
    width: 50%;
    background: var(--rail-fill);
    transform: translateX(calc(var(--rail-position) * 100%));
  }
  .choice {
    --rail-fill: var(--rail-active);
  }
  .choice .thumb {
    left: calc(-0.5 * var(--rail-height));
    width: calc(50% + 0.5 * var(--rail-height));
    transform: translateX(calc(var(--rail-position) * 100%)) skewX(-40deg);
  }
  .choice::after {
    content: '';
    position: absolute;
    inset: 0 auto 0 50%;
    width: 3px;
    background: var(--rail-surface);
    transform: translateX(-50%) skewX(-40deg);
  }
  .mark {
    position: absolute;
    inset: 0 auto 0 50%;
    transform: translateX(-50%);
    width: var(--rail-height);
    background: var(--rail-mark, var(--rail-surface));
    box-shadow: inset 0 0 0 var(--rail-outline, 2px var(--rail-fill));
    color: var(--toggle-check, var(--mod-control-foreground));
  }
  .mark :global(.icon) {
    width: 100%;
    height: 100%;
    display: var(--rail-tick, none);
    stroke-width: 3.2;
  }
  @media (prefers-reduced-motion: no-preference) {
    .toggle-rail:not(.dragging) .thumb {
      transition: transform var(--mod-motion-medium) var(--mod-motion-ease);
    }
  }
  @media (forced-colors: active) {
    .toggle-rail {
      forced-color-adjust: none;
      background: Canvas;
      --rail-active: Highlight;
      --toggle-outline: HighlightText;
      --toggle-inactive: CanvasText;
      --rail-surface: Canvas;
    }
    .mark {
      color: HighlightText;
    }
  }
</style>
