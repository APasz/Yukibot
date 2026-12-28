<script lang="ts">
  import ErrorToast from '../lib/notifications/ErrorToast.svelte';
  import { onMount, untrack } from 'svelte';
  import '../../../resources/vendor/leaflet/leaflet.css';
  import Icon from '../lib/Icon.svelte';
  import { useRecovery } from '../lib/notifications';
  import { errorMessage } from '../lib/api';
  import { panelLink, sizePanel, toggleFullscreen } from '../lib/workspace/panel';
  import MapEditor from './MapEditor.svelte';
  import MapIndex from './MapIndex.svelte';
  import type { Props } from './MapTab.svelte';
  import { MapController } from './client.svelte';
  import { scaleBar } from './coordinates';
  import { labelModes } from './preferences.svelte';

  let { path, userId, unavailable, active, popout = false, openSettings }: Props = $props();
  let root: HTMLElement;
  let canvas: HTMLDivElement;
  let client = $state.raw<MapController>();
  let width = $state(0);
  let expanded = $state(false);
  let hidden = $state(document.hidden);
  let startupError = $state('');
  let drawer = $state<'index' | 'coordinates' | 'options'>();
  let north = $state('');
  let east = $state('');
  let northInput = $state<HTMLInputElement>();
  const recovery = useRecovery().stream('Map');
  const visible = $derived(active && !hidden && !unavailable);
  const readError = $derived(visible && client?.readError);
  const world = $derived(client?.world);
  const prefs = $derived(client?.prefs);
  const labels = $derived(prefs?.data.labels);
  const narrow = $derived(width < 720);
  const pinned = $derived(!narrow && !!prefs?.data.pinned);
  const indexOpen = $derived(!!world && (pinned || drawer === 'index'));
  const scale = $derived(world && client ? scaleBar(world, client.zoom) : null);

  onMount(() => {
    try {
      const view = new MapController(canvas, path, userId);
      client = view;
      return () => {
        recovery.onClearFailure();
        view.destroy();
      };
    } catch (error) {
      startupError = errorMessage(error);
    }
  });
  $effect(() => {
    const view = client;
    const enabled = visible;
    untrack(() => view?.setActive(enabled));
  });
  $effect(() => {
    const error = readError;
    if (error)
      untrack(() =>
        recovery.onFailure(`Map ${error.context} — ${error.message}`, retry, error.status),
      );
    else untrack(recovery.onClearFailure);
  });
  $effect(() => {
    if (drawer === 'coordinates') northInput?.focus({ preventScroll: true });
    else client?.clearNavigationError();
  });
  $effect(() => {
    const view = client;
    if (view && labels) untrack(() => view.updateLabels());
  });
  $effect(() => {
    if (!world || !active) drawer = undefined;
    if (!active && expanded) void exitFullscreen();
  });

  function retry() {
    if (visible) return client?.retryRead();
  }

  async function exitFullscreen() {
    expanded = await toggleFullscreen(root, true);
  }

  async function showSettings() {
    if (expanded) await exitFullscreen();
    openSettings?.();
  }

  function togglePin() {
    prefs?.update({ pinned: !pinned });
    drawer = pinned ? undefined : 'index';
  }

  function closeIndex() {
    if (pinned) prefs?.update({ pinned: false });
    drawer = undefined;
  }
  function escape(event: KeyboardEvent) {
    if (
      !active ||
      event.key !== 'Escape' ||
      event.defaultPrevented ||
      document.querySelector('dialog[open], :popover-open:not([popover="manual"])')
    )
      return;
    if (drawer) drawer = undefined;
    else if (client?.draft) client.cancelDraft();
    else if (client?.selected) client.select();
    else if (!document.fullscreenElement && expanded) expanded = false;
    else return;
    event.preventDefault();
  }
</script>

<svelte:document
  onvisibilitychange={() => (hidden = document.hidden)}
  onfullscreenchange={() => (expanded = document.fullscreenElement === root)}
/>
<svelte:window
  onkeydown={escape}
  onstorage={(event) => {
    if (prefs && (event.key === prefs.key || event.key === null)) {
      prefs.reload();
    }
  }}
/>

<section
  class="map"
  aria-label="World map"
  class:expanded
  bind:this={root}
  bind:clientWidth={width}
  use:sizePanel={() => expanded}
>
  <header class="panel-heading">
    <div class="title">
      <Icon name="map" />
      {#if client?.manifest && client.manifest.worlds.length > 1}
        <select
          aria-label="Map world"
          value={world?.name}
          disabled={!!client.draft || client.busy || unavailable}
          onchange={(event) => {
            client?.refresh(event.currentTarget.value);
            event.currentTarget.value = world?.name ?? '';
          }}
        >
          {#each client.manifest.worlds as item (item.name)}
            <option value={item.name}>{item.display_name}</option>
          {/each}
        </select>
      {:else}
        <strong data-tooltip={world?.display_name}>{world?.display_name ?? 'Map'}</strong>
      {/if}
    </div>
    <div class="action-group panel-actions">
      {#if world && client}
        <button
          aria-label="Map index"
          aria-expanded={indexOpen}
          onclick={() => {
            if (indexOpen) closeIndex();
            else drawer = 'index';
          }}
        >
          <Icon name="players" /><span>Index</span>{#if world.player_tracker}<small
              >{client.players.length}</small
            >{/if}
        </button>
        <button
          aria-label="Fit terrain"
          onclick={() => {
            drawer = undefined;
            void client?.fitExplored();
          }}
        >
          <Icon name="fit" /><span>Fit terrain</span>
        </button>
        <button
          aria-label="Go to coordinates"
          aria-expanded={drawer === 'coordinates'}
          onclick={() => (drawer = drawer === 'coordinates' ? undefined : 'coordinates')}
        >
          <Icon name="crosshair" /><span>Go to coordinates</span>
        </button>
      {/if}
      <button
        aria-label="Map options"
        aria-expanded={drawer === 'options'}
        onclick={() => (drawer = drawer === 'options' ? undefined : 'options')}
        ><Icon name="settings" /></button
      >
      <a
        aria-label={popout ? 'Open app' : 'Pop out'}
        href={panelLink('map', popout)}
        target={popout ? '_self' : '_blank'}
        rel="noopener"
      >
        <Icon name={popout ? 'server' : 'external'} />
      </a>
      <button
        aria-label={expanded ? 'Exit fullscreen' : 'Fullscreen'}
        onclick={async () => (expanded = await toggleFullscreen(root, expanded))}
        ><Icon name={expanded ? 'contract' : 'expand'} /></button
      >
    </div>
  </header>

  {#if drawer === 'coordinates'}
    <form
      class="tray"
      oninput={() => client?.clearNavigationError()}
      onsubmit={(event) => {
        event.preventDefault();
        if (client?.go(north, east)) drawer = undefined;
      }}
    >
      <label class="field-cell"
        ><span class="field-label">North (+) / South (−)</span>
        <input
          bind:this={northInput}
          bind:value={north}
          required
          placeholder="-123"
          autocomplete="off"
        />
      </label>
      <label class="field-cell"
        ><span class="field-label">East (+) / West (−)</span>
        <input bind:value={east} required placeholder="456" autocomplete="off" />
      </label>
      <div class="action-group">
        <button type="button" onclick={() => (drawer = undefined)}>Cancel</button>
        <button class="primary"><Icon name="crosshair" />Go</button>
      </div>
    </form>
  {:else if drawer === 'options' && client && prefs}
    <div class="tray">
      <div class="action-group" role="group" aria-label="Labels">
        <strong>Labels</strong>
        {#each labelModes as mode}
          <button
            aria-pressed={prefs.data.labels === mode}
            onclick={() => prefs?.update({ labels: mode })}>{mode}</button
          >
        {/each}
      </div>
      <div class="action-group">
        <label class="selection-row">
          <input
            type="checkbox"
            checked={prefs.data.snap}
            onchange={(event) => prefs?.update({ snap: event.currentTarget.checked })}
          />
          45° snap
        </label>
        <button
          disabled={unavailable}
          onclick={() => {
            client?.refresh();
            drawer = undefined;
          }}><Icon name="refresh" />Refresh</button
        >
      </div>
    </div>
  {/if}

  {#if prefs?.warning}<ErrorToast title="Map" message={prefs.warning} tone="warning" />{/if}
  {#if visible && client?.navigationError}
    <ErrorToast title="Map" message={client.navigationError} />
  {/if}
  {#if visible && client?.annotationError}
    <ErrorToast title="Map" message={client.annotationError} />
  {/if}
  {#if unavailable || startupError || (!client?.error && (client?.status || (world && client?.notice)))}
    <div class="feedback" class:error={unavailable || startupError} role="status">
      {unavailable
        ? 'Node unavailable. Waiting to reconnect…'
        : startupError || client?.status || client?.notice}
      {#if startupError}
        <button onclick={() => location.reload()}>Reload</button>
      {/if}
    </div>
  {/if}

  <div class="body">
    {#if client && indexOpen}<MapIndex
        {client}
        {narrow}
        {pinned}
        {togglePin}
        close={closeIndex}
      />{/if}
    <div class="terrain">
      <div
        class="canvas"
        class:drawing={!!client?.draft && client.draft.phase !== 'labeling'}
        class:editing={!!client?.draft}
        bind:this={canvas}
        role="region"
        aria-label="Terrain"
      ></div>
      {#if client && world}
        <div class="zoom action-group">
          <button
            aria-label="Zoom in"
            disabled={client.zoom >= world.zoom.max + world.zoom.extra}
            onclick={() => client?.map.zoomIn()}><Icon name="plus" /></button
          >
          <button
            aria-label="Zoom out"
            disabled={client.zoom <= 0}
            onclick={() => client?.map.zoomOut()}><Icon name="minus" /></button
          >
        </div>
        <div class="north" aria-hidden="true">N</div>
        <div class="coordinates"><Icon name="crosshair" />{client.coordinates}</div>
        {#if scale}<div class="scale" style:width={scale.width + 'px'}>{scale.metres} m</div>{/if}
        {#if client.canCreate && !client.draft && !client.selected}
          <div class="tools action-group">
            <button
              aria-pressed="true"
              onclick={() => {
                drawer = undefined;
                canvas.focus();
              }}><Icon name="hand" />Pan</button
            >
            <button
              disabled={unavailable}
              onclick={() => {
                drawer = undefined;
                client?.start('marker');
              }}><Icon name="location" />Point</button
            >
            <button
              disabled={unavailable}
              onclick={() => {
                drawer = undefined;
                client?.start('polyline');
              }}><Icon name="route" />Line</button
            >
          </div>
        {/if}
      {:else if client?.notice}
        <div class="readiness">
          <Icon name="mountains" />
          <p>{client.notice}</p>
          <div class="action-group">
            {#if client.manifest?.readiness === 'disabled' && openSettings}
              <button class="primary" onclick={showSettings}
                ><Icon name="settings" />Open Settings</button
              >
            {/if}
            <button disabled={unavailable} onclick={() => client?.refresh()}
              ><Icon name="refresh" />Check again</button
            >
          </div>
        </div>
      {/if}
    </div>
  </div>
  {#if client && (client.draft || client.selected)}
    {#key client.selected?.annotation_id}
      <MapEditor {client} {unavailable} />
    {/key}
  {/if}
</section>

<style>
  .map {
    --focus-outline-offset: -3px;
    display: flex;
    flex-direction: column;
    container-type: inline-size;
    height: calc(100dvh - var(--panel-top, 0px) - var(--layout-gap));
    min-height: min(70dvh, 24rem);
    border: 1px solid var(--mod-border);
    background: var(--mod-card);
    min-width: 0;
  }
  .map:has(.tray) {
    min-height: min(85dvh, 32rem);
  }
  .map.expanded {
    position: fixed;
    inset: 0;
    z-index: 100;
    height: 100dvh;
    min-height: 0;
    overflow: auto;
  }
  .panel-heading {
    margin: 0;
    flex: none;
  }
  .panel-heading .title {
    display: flex;
    align-items: center;
    gap: 10px;
    padding-block: 0;
    min-height: var(--control-height);
  }
  .title :global(svg),
  .coordinates :global(svg),
  small {
    color: var(--mod-muted);
  }
  .title strong {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: 0.92rem;
  }
  .title select {
    background: transparent;
    border: 0;
    font-weight: 700;
  }
  .action-group [aria-pressed='true'],
  .action-group [aria-expanded='true'] {
    background: var(--mod-accent-surface);
    color: var(--mod-accent-text);
    box-shadow: inset 0 2px var(--mod-accent);
  }
  small {
    font:
      0.75rem ui-monospace,
      monospace;
  }
  .tray {
    display: flex;
    flex-wrap: wrap;
    gap: 1px;
    background: var(--mod-border);
    border-bottom: 1px solid var(--mod-border);
  }
  .tray > * {
    flex: 1;
  }
  .tray > .field-cell {
    flex: 1 1 8rem;
  }
  .tray .action-group {
    border: 0;
    background: var(--mod-card);
    flex: 1 0 auto;
  }
  .tray strong {
    align-self: center;
    padding: 0 12px;
    font-size: 0.75rem;
  }
  .tray .selection-row {
    flex: 1;
    justify-content: center;
  }
  .feedback {
    display: flex;
    gap: 12px;
    align-items: center;
    justify-content: center;
    padding: 6px 12px;
    font-size: 0.82rem;
    color: var(--mod-warning-text);
    background: var(--mod-warning-surface);
  }
  .feedback.error {
    background: var(--mod-negative-surface);
    color: var(--mod-negative-text);
  }
  .body {
    flex: 1;
    position: relative;
    display: flex;
    min-height: 12rem;
  }
  .terrain {
    position: relative;
    flex: 1;
    min-width: 0;
    container-type: inline-size;
    isolation: isolate;
    --gutter: 12px;
  }
  .canvas {
    position: absolute;
    inset: 0;
    z-index: 0;
    font: inherit;
    background-color: var(--mod-card-2);
    background-image:
      linear-gradient(#ffffff05 1px, transparent 1px),
      linear-gradient(90deg, #ffffff05 1px, transparent 1px);
    background-size: 44px 44px;
  }
  .readiness {
    position: absolute;
    inset: 0;
    display: flex;
    flex-direction: column;
    justify-content: safe center;
    align-items: center;
    text-align: center;
    padding: 16px;
    overflow: auto;
    background: var(--mod-card-2);
  }
  .readiness p {
    max-width: 47ch;
    font-size: 0.9rem;
  }
  .readiness > :global(svg) {
    width: 32px;
    height: 32px;
    color: var(--mod-accent-text);
  }
  .zoom,
  .tools,
  .coordinates {
    position: absolute;
    background: var(--mod-card);
    box-shadow: 0 2px 12px #0007;
  }
  .zoom {
    top: var(--gutter);
    left: var(--gutter);
    flex-direction: column;
  }
  .zoom button {
    width: var(--control-height);
    padding: 0;
    border: 0;
  }
  .zoom button + button {
    border-top: 1px solid var(--mod-border);
  }
  .north,
  .scale {
    position: absolute;
    right: var(--gutter);
    text-align: center;
    color: white;
    filter: drop-shadow(0 1px 2px black) drop-shadow(0 0 2px black);
    pointer-events: none;
    font-weight: 800;
  }
  .north {
    top: var(--gutter);
    width: 26px;
    font-size: 0.8rem;
  }
  .north::after {
    content: '';
    display: block;
    height: 21px;
    background: linear-gradient(90deg, #fff 50%, #b8bcc5 50%);
    clip-path: polygon(50% 0, 82% 100%, 50% 77%, 18% 100%);
  }
  .scale {
    bottom: calc(var(--gutter) + 5px);
    font:
      700 0.72rem/1 ui-monospace,
      monospace;
    white-space: nowrap;
    display: flex;
    justify-content: center;
    padding-bottom: 8px;
  }
  .scale::after {
    content: '';
    position: absolute;
    inset: auto 0 0;
    height: 6px;
    border: solid white;
    border-width: 0 2px 2px;
  }
  .tools {
    left: 50%;
    transform: translateX(-50%);
    bottom: var(--gutter);
    flex-wrap: nowrap;
  }
  .tools button {
    min-width: 5.5rem;
  }
  .coordinates {
    bottom: var(--gutter);
    left: var(--gutter);
    display: flex;
    align-items: center;
    gap: 8px;
    border: 1px solid var(--mod-border-hot);
    padding: 8px 11px;
    font:
      600 0.72rem ui-monospace,
      monospace;
    pointer-events: none;
  }
  @container (width < 900px) {
    .panel-actions button span {
      display: none;
    }
    .panel-actions :is(button, a) {
      padding-inline: 9px;
      min-width: var(--control-height);
    }
  }
  @container (width < 590px) {
    .panel-heading .title {
      flex-basis: 100%;
      border-bottom: 1px solid var(--mod-border);
    }
    .panel-heading .panel-actions {
      flex: 1 1 100%;
      border: 0;
      flex-wrap: nowrap;
    }
    .terrain {
      --gutter: 8px;
    }
    .tools button {
      min-width: 4.6rem;
      padding-inline: 8px;
    }
    .terrain:has(.tools) :is(.coordinates, .scale) {
      bottom: calc(var(--gutter) + var(--control-height) + 10px);
    }
    .coordinates {
      padding: 5px 7px;
    }
  }

  .canvas.drawing {
    cursor: crosshair;
  }
  .canvas.editing :global(.leaflet-interactive:not(.map-handle)) {
    pointer-events: none;
  }
  .canvas.editing
    :global(
      :is(
        .leaflet-tooltip-pane,
        .leaflet-yukibot-map-players-pane,
        .leaflet-yukibot-map-annotations-pane
      )
    ) {
    opacity: 0.45;
  }
  .canvas :global(.leaflet-tile img) {
    display: block;
    image-rendering: pixelated;
  }
  .canvas :global(.leaflet-tooltip-top) {
    translate: -50% -100%;
  }
  .canvas :global(.leaflet-tooltip:not(.map-hint)) {
    font:
      700 0.75rem/1.3 system-ui,
      sans-serif;
    background: var(--mod-card);
    color: var(--mod-text);
    border: 0;
    border-radius: 0;
    padding: 0;
    box-shadow: 0 1px 6px #0007;
  }
  .canvas :global(.leaflet-tooltip::before) {
    display: none;
  }
  .canvas:not(.editing) :global(.leaflet-tooltip span) {
    pointer-events: auto;
    cursor: pointer;
  }
  .canvas :global(.leaflet-tooltip:not(.map-hint) span) {
    display: block;
    max-width: 16rem;
    overflow: hidden;
    text-overflow: ellipsis;
    padding: 3px 7px;
    border-bottom: 2px solid;
  }
  .canvas :global(.mod-map-player-label) {
    background: #061914;
    color: #94ffda;
  }
  .canvas :global(.mod-map-player-label span) {
    border: 1px solid #4af2b4;
  }
  .canvas :global(.map-player),
  .canvas :global(.map-vertex) {
    filter: drop-shadow(0 0 2px white) drop-shadow(0 1px 2px black);
  }
  .canvas :global(.map-pin span) {
    display: block;
    width: 23px;
    height: 23px;
    border-radius: 50% 50% 50% 2px;
    border: 2px solid #111118;
    transform: rotate(-45deg);
    box-shadow: -2px 2px 4px #0009;
  }
  .canvas :global(.map-pin span::after) {
    content: '';
    position: absolute;
    inset: 5px;
    border-radius: 50%;
    background: #101014;
  }
  .canvas :global(.map-line) {
    filter: drop-shadow(0 0 1px black) drop-shadow(0 1px 1px black);
  }
  .canvas :global(.map-handle::before) {
    content: '';
    display: block;
    margin: 7px;
    width: 14px;
    height: 14px;
    border: 3px solid var(--draft);
    box-sizing: border-box;
    border-radius: 50%;
    background: white;
    box-shadow: 0 1px 4px black;
  }
  .canvas :global(.map-selected) {
    filter: drop-shadow(0 0 3px white);
  }
  .canvas :global(.leaflet-tooltip.map-selected) {
    outline: 2px solid white;
    outline-offset: 2px;
  }
</style>
