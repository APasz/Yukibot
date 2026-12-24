<script lang="ts">
  import { untrack } from 'svelte';
  import Icon from './Icon.svelte';
  import { observePopoverPosition } from './popover';
  import type { UserSettingsTimezoneOption } from './user-settings';

  let {
    id,
    labelledby,
    describedby,
    value = $bindable(),
    options,
    status,
    disabled = false,
  }: {
    id: string;
    labelledby: string;
    describedby: string;
    value: string;
    options: readonly UserSettingsTimezoneOption[];
    status: 'loading' | 'ready' | 'unavailable';
    disabled?: boolean;
  } = $props();

  const ids = $props.id();
  const listId = `${ids}-suggestions`;
  let control: HTMLDivElement;
  let input: HTMLInputElement;
  let popup: HTMLDivElement;
  let open = $state(false);
  let side = $state<'north' | 'south'>('south');
  let activeIndex = $state(-1);
  const activeId = $derived(open && options[activeIndex] ? `${listId}-${activeIndex}` : undefined);

  function position(): void {
    const viewport = window.visualViewport;
    const left = viewport?.offsetLeft ?? 0;
    const top = viewport?.offsetTop ?? 0;
    const width = viewport?.width ?? window.innerWidth;
    const height = viewport?.height ?? window.innerHeight;
    const gutter = 8;
    const bounds = control.getBoundingClientRect();
    if (bounds.bottom < top + gutter || bounds.top > top + height - gutter) {
      close();
      return;
    }
    // The shell already accounts for the scrollbar. Keep the full control
    // aligned when visible, even if its right edge is inside the usual gutter.
    const inset = bounds.left >= left && bounds.right <= left + width ? 0 : gutter;
    const popupWidth = Math.min(bounds.width, width - inset * 2);
    popup.style.width = `${popupWidth}px`;
    const desiredHeight = Math.min(280, popup.scrollHeight + 2);
    const below = Math.max(0, top + height - gutter - bounds.bottom);
    const above = Math.max(0, bounds.top - top - gutter);
    side = below < desiredHeight && above > below ? 'north' : 'south';
    popup.style.maxHeight = `${Math.min(desiredHeight, side === 'north' ? above : below)}px`;
    popup.style.left = `${Math.max(left + inset, Math.min(bounds.left, left + width - inset - popupWidth))}px`;
    popup.style.top = `${side === 'north' ? bounds.top - popup.getBoundingClientRect().height : bounds.bottom}px`;
  }

  function show(): void {
    if (disabled || open) return;
    activeIndex = -1;
    input.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    popup.showPopover();
    open = true;
    position();
  }

  function close(): void {
    if (open) popup.hidePopover();
    open = false;
    activeIndex = -1;
  }

  function select(option: UserSettingsTimezoneOption): void {
    value = option.value;
    close();
    input.focus({ preventScroll: true });
  }

  function navigate(event: KeyboardEvent): void {
    if (event.isComposing || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (event.altKey && event.key !== 'ArrowDown') return;
    switch (event.key) {
      case 'ArrowDown':
      case 'ArrowUp':
        event.preventDefault();
        show();
        if (!event.altKey && options.length)
          activeIndex =
            event.key === 'ArrowDown'
              ? Math.min(activeIndex + 1, options.length - 1)
              : activeIndex < 0
                ? options.length - 1
                : Math.max(0, activeIndex - 1);
        break;
      case 'Enter': {
        if (!open) return;
        event.preventDefault();
        const option = options[activeIndex];
        if (option) select(option);
        else close();
        break;
      }
      case 'Escape':
        if (!open) return;
        event.preventDefault();
        event.stopPropagation();
        close();
        break;
      case 'Tab':
        close();
        break;
    }
  }

  $effect(() => {
    options;
    status;
    untrack(() => {
      activeIndex = -1;
      popup.scrollTop = 0;
      if (open) position();
    });
  });

  $effect(() => {
    if (disabled) close();
  });

  $effect(() => {
    if (activeId) document.getElementById(activeId)?.scrollIntoView({ block: 'nearest' });
  });

  $effect(() => {
    if (!open) return;
    return observePopoverPosition(popup, control, position);
  });
</script>

<svelte:window
  onpointerdown={(event) => {
    if (
      open &&
      event.target instanceof Node &&
      !control.contains(event.target) &&
      !popup.contains(event.target)
    )
      close();
  }}
/>

<div class="timezone-control" bind:this={control}>
  <input
    bind:this={input}
    {id}
    type="text"
    role="combobox"
    aria-labelledby={labelledby}
    aria-describedby={describedby}
    aria-autocomplete="list"
    aria-controls={listId}
    aria-expanded={open}
    aria-activedescendant={activeId}
    data-menu-side={side}
    bind:value
    {disabled}
    placeholder="UTC"
    maxlength="128"
    autocomplete="off"
    spellcheck="false"
    onclick={show}
    oninput={() => {
      activeIndex = -1;
      show();
    }}
    onkeydown={navigate}
    onblur={(event) => {
      if (!(event.relatedTarget instanceof Node) || !control.contains(event.relatedTarget)) close();
    }}
  />
  <button
    type="button"
    tabindex="-1"
    aria-label="Timezone suggestions"
    aria-controls={listId}
    aria-expanded={open}
    data-menu-side={side}
    {disabled}
    onpointerdown={(event) => event.preventDefault()}
    onclick={() => {
      input.focus({ preventScroll: true });
      if (open) close();
      else show();
    }}><Icon name="chevron-down" /></button
  >
</div>

<div
  bind:this={popup}
  id={listId}
  class="suggestions"
  popover="manual"
  role="listbox"
  aria-label="Timezone suggestions"
  aria-busy={status === 'loading'}
>
  {#each options as option, index (option.value)}
    <button
      id={`${listId}-${index}`}
      type="button"
      role="option"
      tabindex="-1"
      aria-selected={index === activeIndex}
      onpointerdown={(event) => event.preventDefault()}
      onclick={() => select(option)}
    >
      <span>{option.value}</span>
      <span class="option-description"
        >{#if option.timezone_code !== option.value}{option.timezone_code} ·
        {/if}{option.offset_text}{option.location_text ? ` · ${option.location_text}` : ''}</span
      >
    </button>
  {:else}
    <p class="suggestions-status" role="status">
      {status === 'loading'
        ? 'Finding timezones…'
        : status === 'unavailable'
          ? 'Suggestions unavailable. You can still enter a timezone.'
          : 'No matching suggestions. You can still enter a timezone.'}
    </p>
  {/each}
</div>

<style>
  .timezone-control {
    display: grid;
    grid-template-columns: minmax(0, 1fr) var(--control-height);
    min-width: 0;
  }
  .timezone-control > button {
    padding: 0;
    border: 0;
    background: transparent;
    color: var(--mod-muted);
  }
  .timezone-control :global(.icon) {
    width: 14px;
    height: 14px;
  }
  .suggestions {
    position: fixed;
    inset: auto;
    margin: 0;
    padding: 0;
    overflow: auto;
    overscroll-behavior: contain;
    color: var(--mod-text);
    background: var(--mod-card);
    border: 1px solid var(--mod-border-hot);
    box-shadow: 0 8px 24px rgb(0 0 0 / 45%);
  }
  .suggestions > button {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    justify-content: stretch;
    align-items: center;
    gap: 8px;
    width: 100%;
    padding: 8px 12px;
    border: 0;
    border-bottom: 1px solid var(--mod-border);
    background: transparent;
    text-align: start;
    font-size: 0.75rem;
    font-weight: 500;
    white-space: normal;
  }
  .suggestions > button:last-child {
    border-bottom: 0;
  }
  .suggestions > button:hover,
  .suggestions > button[aria-selected='true'] {
    color: var(--mod-accent-text);
    background: var(--mod-accent-wash);
    box-shadow: inset 0 2px var(--mod-accent);
  }
  .option-description,
  .suggestions-status {
    color: var(--mod-muted);
    font-size: 0.7rem;
    font-weight: 400;
  }
  .option-description {
    text-align: end;
  }
  .suggestions-status {
    padding: 12px;
  }
</style>
