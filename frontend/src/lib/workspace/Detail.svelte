<script lang="ts">
  import { onDestroy, type Snippet } from 'svelte';
  import { observePopoverPosition } from '../popover';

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
  let stop: (() => void) | undefined;

  function position() {
    const rect = button.getBoundingClientRect();
    const { width, height } = panel.getBoundingClientRect();
    const gutter = 8;
    const root = button.getRootNode() as ShadowRoot;
    const header = root.querySelector<HTMLElement>('[data-pinned-header]');
    const top = activity ? 0 : Math.max(0, header?.getBoundingClientRect().bottom ?? 0);
    if (rect.top < top - 1 || rect.bottom < 0 || rect.top >= innerHeight) {
      panel.hidePopover();
      return;
    }
    const left = rect.left + (rect.width - width) / 2;
    panel.style.left = Math.max(gutter, Math.min(innerWidth - width - gutter, left)) + 'px';
    const below = rect.bottom + 4;
    const y = below + height + gutter <= innerHeight ? below : rect.top - height - 4;
    panel.style.top = Math.max(gutter, Math.min(y, innerHeight - height - gutter)) + 'px';
  }
  function toggle() {
    stop?.();
    open = panel.matches(':popover-open');
    stop = open ? observePopoverPosition(panel, button, position) : undefined;
  }
  onDestroy(() => stop?.());
</script>

<button bind:this={button} popovertarget={id} class:activity class:open {title}>
  <span class="sr-only">{title}</span>
  {@render trigger()}
</button>
<div bind:this={panel} {id} popover="auto" ontoggle={toggle} role="group" aria-label={title}>
  <h3>{title}</h3>
  {@render children()}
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
    position: fixed;
    inset: auto;
    margin: 0;
    padding: 16px 18px;
    min-width: min(300px, 100vw - 16px);
    max-width: min(400px, 100vw - 16px);
    max-height: 70dvh;
    overflow: auto;
    overscroll-behavior: contain;
    color: var(--mod-text);
    background: var(--mod-card-2);
    border: 1px solid var(--mod-border-hot);
    border-top: 2px solid var(--mod-accent);
    box-shadow: 0 12px 60px #000a;
    font-size: 13px;
    white-space: normal;
    text-shadow: none;
  }
  h3 {
    margin: 0 0 12px;
    font-size: 16px;
  }
  [popover] :global(dl) {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr);
    gap: 10px 16px;
    margin: 0;
  }
  [popover] :global(dt) {
    font-size: 11px;
    font-weight: 650;
    color: var(--mod-muted);
    align-self: center;
  }
  [popover] :global(dd) {
    margin: 0;
    text-align: right;
    white-space: pre-line;
    overflow-wrap: anywhere;
  }
  @media (max-width: 800px), (pointer: coarse) {
    button {
      min-height: 44px;
    }
  }
</style>
