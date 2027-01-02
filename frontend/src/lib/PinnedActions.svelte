<script lang="ts">
  import { tick } from 'svelte';
  import ChoiceLatch from './ChoiceLatch.svelte';
  import Icon from './Icon.svelte';
  import type { UserSettings, UserSettingsConfiguration } from './user-settings';

  type Pins = UserSettings['user_plate']['pins'];
  type Action = Pins[number]['action'];
  const modes = ['Not pinned', 'Icon only', 'Pinned'] as const;
  type Mode = (typeof modes)[number];
  const markers = ['close', 'icon-only', 'pin'] as const;

  let {
    actions,
    available,
    pins = $bindable(),
  }: {
    actions: UserSettingsConfiguration['actions'];
    available: UserSettingsConfiguration['avatar_actions'];
    pins: Pins;
  } = $props();

  let strip: HTMLDivElement;
  const selection = $derived(new Map(pins.map((pin) => [pin.action, pin])));
  const destinations = $derived(new Set(available.map((option) => option.value)));
  const preview = $derived(
    actions.filter(({ value }) => destinations.has(value) && selection.has(value)),
  );

  function modeFor(action: Action): Mode {
    const pin = selection.get(action);
    return !pin ? 'Not pinned' : pin.icon_only ? 'Icon only' : 'Pinned';
  }

  async function setMode(action: Action, mode: Mode) {
    const pin = selection.get(action);
    if (mode === 'Not pinned') {
      if (pin) pins.splice(pins.indexOf(pin), 1);
      return;
    }
    const iconOnly = mode === 'Icon only';
    if (pin) pin.icon_only = iconOnly;
    else pins.push({ action, icon_only: iconOnly });

    // Reveal the edited pin without scrolling the page away from the control.
    await tick();
    const shortcut = strip?.querySelector<HTMLElement>(`[data-action="${action}"]`);
    if (!shortcut) return;
    const left = shortcut.offsetLeft;
    const right = left + shortcut.offsetWidth;
    if (left < strip.scrollLeft) strip.scrollLeft = left;
    else if (right > strip.scrollLeft + strip.clientWidth)
      strip.scrollLeft = right - strip.clientWidth;
  }
</script>

<div class="pin-panel">
  <div class="header-preview" role="group" aria-label="Header preview">
    <span class="preview-title"><Icon name="layout" /> Header preview</span>
    <div class="links" bind:this={strip}>
      {#each preview as option (option.value)}
        {@const iconOnly = selection.get(option.value)?.icon_only}
        <span
          class="shortcut"
          class:mini={iconOnly}
          data-action={option.value}
          role={iconOnly ? 'img' : undefined}
          aria-label={iconOnly ? option.label : undefined}
          data-tooltip={iconOnly ? option.label : undefined}
        >
          <Icon name={option.icon} />
          {#if !iconOnly}{option.label}{/if}
        </span>
      {:else}
        <span class="empty">No pinned actions</span>
      {/each}
    </div>
    <span class="menu"><Icon name="menu" /></span>
  </div>
  <div class="action-grid">
    {#each actions as option (option.value)}
      <ChoiceLatch
        label={option.label}
        options={modes}
        {markers}
        bind:value={() => modeFor(option.value), (mode) => setMode(option.value, mode)}
      >
        {#snippet summary(mode)}
          <div
            class="pin-summary"
            class:off={mode === 'Not pinned'}
            class:mini={mode === 'Icon only'}
            class:full={mode === 'Pinned'}
            aria-hidden="true"
          >
            <span class="action"><Icon name={option.icon} />{option.label}</span>
            <span class="status">{mode}</span>
          </div>
        {/snippet}
      </ChoiceLatch>
    {/each}
  </div>
</div>

<style>
  .pin-panel {
    container-type: inline-size;
    min-width: 0;
    font-size: 0.75rem;
  }
  .header-preview,
  .links,
  .shortcut,
  .menu,
  .preview-title,
  .empty,
  .pin-summary,
  .action {
    display: flex;
    align-items: center;
    gap: 7px;
  }
  .header-preview,
  .links {
    gap: 1px;
    align-items: stretch;
    background: var(--mod-card);
  }
  .header-preview {
    height: max(44px, 2.75rem);
    white-space: nowrap;
    border-bottom: 1px solid var(--mod-border);
  }
  .links {
    position: relative;
    overflow-x: auto;
    min-width: 0;
  }
  .preview-title,
  .empty,
  .menu {
    color: var(--mod-muted);
    padding-inline: 10px;
  }
  .preview-title {
    margin-right: auto;
    font-size: 0.66rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.075em;
  }
  .shortcut,
  .menu {
    flex: none;
    min-width: 44px;
    padding-inline: 10px;
    justify-content: center;
    background: var(--mod-card-2);
    font-weight: 600;
  }
  .shortcut :global(.icon),
  .action :global(.icon),
  .status {
    color: var(--mod-accent-text);
  }
  .action-grid {
    --latch-font-size: 0.75rem;
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 1px;
    background: var(--mod-border);
  }
  .action-grid::after {
    content: '';
    background: repeating-linear-gradient(118deg, var(--mod-card) 0 5px, var(--mod-card-2) 5px 6px);
  }
  .action-grid :global(.latch):has(.off) {
    --toggle-accent: color-mix(in srgb, var(--mod-muted) 80%, var(--mod-dim));
    --toggle-marker: var(--mod-text);
  }
  .action-grid :global(.latch):has(.mini):not(:hover) {
    --rail-surface: color-mix(in srgb, var(--mod-accent) 7%, var(--mod-card-2));
  }
  .action-grid :global(.latch):has(.full):not(:hover) {
    --rail-surface: color-mix(in srgb, var(--mod-accent) 13%, var(--mod-card-2));
  }
  .pin-summary {
    justify-content: space-between;
    gap: 3px;
    padding-inline: 7px;
    font-weight: 650;
  }
  .action {
    text-align: left;
    gap: 5px;
  }
  .off .action {
    font-weight: 500;
  }
  .off .action :global(.icon),
  .off .status {
    color: var(--mod-muted);
  }
  .status {
    font-size: 0.72rem;
    flex: none;
  }
  @container (max-width: 35rem) {
    .action-grid {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
    .preview-title {
      display: none;
    }
    .links {
      flex: 1;
    }
    .shortcut {
      min-width: 38px;
      padding-inline: 6px;
      gap: 5px;
    }
    .pin-summary {
      flex-direction: column;
      gap: 4px;
      padding: 4px;
    }
    .action {
      text-align: center;
      gap: 4px;
    }
  }
  @container (max-width: 23rem) {
    .menu {
      display: none;
    }
    .shortcut:not(.mini) {
      flex: 1 0 auto;
    }
  }
</style>
