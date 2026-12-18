<script lang="ts">
  import { tick } from 'svelte';
  import ColorCode from './ColorCode.svelte';
  import ColorEditor from './ColorEditor.svelte';
  import Icon from './Icon.svelte';
  import { formatColor, requireColor } from './color';
  import { observePopoverPosition } from './popover';

  let {
    id,
    label,
    value,
    disabled = false,
    embedded = false,
    allowAlpha = false,
    resetRevision = 0,
    isDefault,
    onchange,
    onreset,
  }: {
    id: string;
    label: string;
    value: string;
    disabled?: boolean;
    embedded?: boolean;
    allowAlpha?: boolean;
    resetRevision?: number;
    isDefault: boolean;
    onchange: (value: string) => void;
    onreset: () => void;
  } = $props();

  const ids = $props.id();
  const popoverId = `${ids}-popover`;
  let trigger: HTMLButtonElement;
  let popover: HTMLDivElement;
  let open = $state(false);
  let original = $state('');
  let originalIsDefault = $state(false);
  let background = $state('');
  let localResetRevision = $state(0);
  let anchorTopOffset: number | null = null;
  const codeRevision = $derived(resetRevision + localResetRevision);

  function reset(): void {
    localResetRevision += 1;
    onreset();
  }

  function position(): void {
    const viewport = window.visualViewport;
    const width = viewport?.width ?? window.innerWidth;
    const height = viewport?.height ?? window.innerHeight;
    const offsetLeft = viewport?.offsetLeft ?? 0;
    const offsetTop = viewport?.offsetTop ?? 0;
    const gutter = 12;
    popover.style.maxHeight = `${height - gutter * 2}px`;
    popover.style.width = `${Math.min(380, width - gutter * 2)}px`;
    const anchor = trigger.getBoundingClientRect();
    const bounds = popover.getBoundingClientRect();
    const left =
      width <= 520
        ? (width - bounds.width) / 2
        : Math.min(anchor.left - offsetLeft, width - bounds.width - gutter);
    const below = anchor.bottom + 8 - offsetTop;
    const preferredTop =
      anchorTopOffset !== null
        ? anchor.top - offsetTop + anchorTopOffset
        : width <= 520
          ? height - bounds.height - gutter
          : below + bounds.height <= height - gutter
            ? below
            : anchor.top - offsetTop - bounds.height - 8;
    const top = Math.max(gutter, Math.min(preferredTop, height - bounds.height - gutter));
    anchorTopOffset = top - (anchor.top - offsetTop);
    popover.style.left = `${offsetLeft + Math.max(gutter, left)}px`;
    popover.style.top = `${offsetTop + top}px`;
    popover.style.visibility = 'visible';
  }

  $effect(() => {
    if (!open) return;
    return observePopoverPosition(popover, trigger, position);
  });

  $effect(() => {
    if (disabled && open) popover.hidePopover();
  });

  function close(): void {
    popover.hidePopover();
    trigger.focus({ preventScroll: true });
  }
</script>

<div class="color-control" class:embedded>
  <button
    bind:this={trigger}
    type="button"
    class="swatch"
    style:--swatch-color={value}
    aria-label={`Edit ${label}`}
    title={`Edit ${label}`}
    popovertarget={popoverId}
    aria-haspopup="dialog"
    {disabled}
  ></button>
  <ColorCode
    {id}
    {label}
    {value}
    {disabled}
    {allowAlpha}
    compact
    resetRevision={codeRevision}
    onchange={(color) => onchange(formatColor(color))}
  />
  <button
    type="button"
    class="default-color"
    aria-label={`Use default ${label}`}
    title="Use default"
    disabled={disabled || isDefault}
    onclick={reset}><Icon name="refresh" /></button
  >
</div>

<div
  bind:this={popover}
  id={popoverId}
  class="color-popover"
  popover="auto"
  role="dialog"
  aria-label={`${label} picker`}
  onbeforetoggle={(event) => {
    if (event.newState === 'open') {
      popover.style.visibility = 'hidden';
      anchorTopOffset = null;
      original = value;
      originalIsDefault = isDefault;
      background = formatColor(
        requireColor(getComputedStyle(trigger).getPropertyValue('--mod-card').trim()),
      );
      open = true;
      void tick().then(() => {
        if (open) position();
      });
    } else {
      if (popover.contains(document.activeElement)) trigger.focus({ preventScroll: true });
      open = false;
    }
  }}
>
  {#if open}
    <ColorEditor
      {label}
      {value}
      {original}
      {background}
      {allowAlpha}
      {isDefault}
      {onchange}
      resetRevision={codeRevision}
      onreset={reset}
      onrestore={() => {
        localResetRevision += 1;
        if (originalIsDefault) onreset();
        else onchange(original);
      }}
      onclose={close}
    />
  {/if}
</div>

<style>
  .color-control {
    --focus-outline-offset: -3px;
    display: grid;
    grid-template-columns: var(--control-height) minmax(0, 1fr) var(--control-height);
    align-items: stretch;
    border: 1px solid var(--mod-border-hot);
    background: var(--mod-bg);
  }
  .color-control.embedded {
    border: 0;
    background: transparent;
  }
  .swatch {
    width: var(--control-height);
    height: 100%;
    min-height: var(--control-height);
    padding: 0;
    border: 0;
  }
  .swatch,
  .swatch:hover:enabled {
    background:
      linear-gradient(var(--swatch-color), var(--swatch-color)),
      repeating-conic-gradient(#888 0% 25%, #ddd 0% 50%) 0 / 12px 12px;
  }
  .default-color {
    width: var(--control-height);
    padding: 0;
    border: 0;
    border-left: 1px solid var(--mod-border);
    background: transparent;
    color: var(--mod-muted);
  }
  .default-color:hover:enabled {
    border-color: var(--mod-border);
    box-shadow: inset 0 2px var(--mod-accent);
  }
  .default-color :global(.icon) {
    width: 14px;
    height: 14px;
  }
  .color-popover {
    position: fixed;
    inset: auto;
    margin: 0;
    padding: 0;
    width: min(380px, calc(100vw - 24px));
    max-height: calc(100dvh - 24px);
    overflow: visible;
    color: var(--mod-text);
    background: transparent;
    border: 0;
  }
  .color-popover:popover-open {
    display: flex;
    flex-direction: column;
  }
</style>
