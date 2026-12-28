<script lang="ts">
  import type { Snippet } from 'svelte';
  import { observePopoverPosition, positionPanel } from '../popover';

  let {
    title,
    trigger,
    children,
    activity = false,
  }: {
    title: string;
    trigger: Snippet;
    children: Snippet;
    activity?: boolean;
  } = $props();
  const id = $props.id();
  let button: HTMLButtonElement;
  let panel: HTMLDivElement;
  let open = $state(false);
  $effect(() => {
    if (!open) return;
    return observePopoverPosition(panel, button, () =>
      positionPanel(panel, button, activity ? 'activity' : 'center'),
    );
  });
</script>

<button
  bind:this={button}
  popovertarget={id}
  class:activity
  class:open
  data-tooltip={open ? undefined : title}
>
  <span class="sr-only">{title}</span>
  {@render trigger()}
</button>
<div
  bind:this={panel}
  {id}
  class="tooltip"
  popover="auto"
  onbeforetoggle={(event) => (open = event.newState === 'open')}
  role="group"
  aria-label={title}
>
  {#if open}
    <h3 class="tooltip-title">{title}</h3>
    {@render children()}
  {/if}
</div>

<style>
  button {
    min-width: 0;
    min-height: 32px;
    border: none;
    border-right: 1px solid var(--mod-border);
    border-top: 1px solid var(--mod-border-hot);
    background: transparent;
    padding: 0;
    gap: 0;
    font-variant-numeric: tabular-nums;
  }
  button:focus-visible {
    outline-offset: -2px;
  }
  button.open,
  button:enabled:hover {
    background: var(--mod-accent-surface);
    border-top-color: var(--mod-accent);
  }
  button.activity {
    width: max-content;
    max-width: 100%;
    min-height: 36px;
    border: none;
    justify-content: start;
  }
  button.activity:is(:hover, .open) {
    background: transparent;
    color: var(--mod-accent-text);
  }
  [popover] {
    max-width: min(26rem, 100vw - 16px);
    max-height: 70dvh;
    white-space: normal;
  }
  @media (max-width: 800px), (pointer: coarse) {
    button {
      min-height: 44px;
    }
  }
</style>
