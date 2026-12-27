<script lang="ts">
  import { observePopoverPosition, positionTooltip, showTooltip } from './popover';
  import { tooltipText } from './tooltips';

  let { id, message, below = false }: { id: string; message: string; below?: boolean } = $props();
  let hint: HTMLDivElement;
  let anchor = $state<HTMLElement>();

  function listen(node: HTMLElement) {
    const input = node.parentElement?.querySelector<HTMLElement>(
      `[aria-describedby~="${CSS.escape(id)}"]`,
    );
    if (!input) throw new Error('Missing control for field error ' + id);
    const trigger = input.closest<HTMLElement>('.selection-row') ?? input;
    const listeners = new AbortController();
    const { signal } = listeners;

    function show() {
      anchor = trigger;
      showTooltip(node);
    }

    input.addEventListener('focus', show, { signal });
    input.addEventListener('blur', () => node.hidePopover(), { signal });
    input.addEventListener('click', show, { signal });
    trigger.addEventListener(
      'pointerenter',
      (event) => {
        if (event.pointerType === 'mouse') show();
      },
      { signal },
    );
    trigger.addEventListener(
      'pointerleave',
      () => {
        if (!input.matches(':focus')) node.hidePopover();
      },
      { signal },
    );
    if (input.matches(':focus')) show();
    return () => listeners.abort();
  }

  $effect(() => {
    const input = anchor;
    if (!input) return;
    const preferBelow = below;
    const entry = hint.closest('.line')?.querySelector('.entry');
    return observePopoverPosition(hint, input, () => {
      // Stacked rows place Saved and Undo directly above the input.
      const stacked =
        entry && entry.getBoundingClientRect().bottom <= input.getBoundingClientRect().top;
      positionTooltip(hint, input, !stacked && !preferBelow);
    });
  });
</script>

<div
  bind:this={hint}
  {id}
  class="tooltip field-error"
  role="alert"
  popover="hint"
  onbeforetoggle={(event) => {
    if (event.newState === 'closed') anchor = undefined;
  }}
  {@attach listen}
>
  {tooltipText(message)}
</div>

<style>
  .field-error {
    color: var(--mod-negative-text);
    border-color: var(--mod-negative-border);
    border-top-color: var(--mod-negative);
  }
  @media (prefers-reduced-motion: no-preference) {
    :popover-open {
      animation: appear 120ms ease-out;
    }
  }
  @keyframes appear {
    from {
      opacity: 0;
      transform: translateY(3px);
    }
  }
</style>
