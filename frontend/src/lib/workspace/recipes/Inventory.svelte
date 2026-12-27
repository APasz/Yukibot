<script lang="ts">
  import ErrorToast from '../../notifications/ErrorToast.svelte';
  import { untrack } from 'svelte';
  import { MediaQuery } from 'svelte/reactivity';
  import chest from '../../../../../resources/artwork/minecraft/chest.png?url';
  import { api } from '../../api';
  import Icon from '../../Icon.svelte';
  import { resource } from '../../resource.svelte';
  import { recipesPath, type InstancePath } from '../api';
  import { result } from '../requests';
  import Item, { useItemIcons } from './Item.svelte';
  import {
    autoGrid,
    fields,
    filtered,
    filters,
    indexRegistry,
    layout,
    type Filter,
    type Grid,
  } from './inventory';
  import { gridPreferences } from './preferences.svelte';
  import { crafting, groups, label, nextSlot, type Draft, type Target } from './model';

  let {
    path,
    userId,
    initialGrid,
    active,
    enabled,
    editable,
    draft,
    target = $bindable(),
    onpick,
    onstart,
    benchWidth,
    contentHeight,
  }: {
    path: InstancePath;
    userId: string;
    initialGrid: Grid;
    active: boolean;
    enabled: boolean;
    editable: boolean;
    draft: Draft;
    target: Target;
    onpick: (id: string) => void;
    onstart: (event: DragEvent, id: string) => void;
    benchWidth: number;
    contentHeight: number;
  } = $props();

  const systemId = $props.id();
  const icons = useItemIcons();
  const coarse = new MediaQuery('(pointer: coarse)');
  const mobile = $derived(benchWidth < 650 || (coarse.current && benchWidth < 940));
  let expanded = $state(false);
  const prefs = gridPreferences(
    () => active && !mobile && expanded,
    untrack(() => userId),
    () => initialGrid,
  );
  const registry = resource(
    'Minecraft item registry',
    () => enabled,
    async (signal) => {
      const response = await api.GET(`${recipesPath}/items`, { params: { path }, signal });
      signal.throwIfAborted();
      const data = result(response);
      if (data.app_name !== path.app_name) throw new Error('Unexpected item registry.');
      // Retry failed images on refresh without reloading healthy textures.
      icons.revision++;
      return data.snapshot ? indexRegistry(data.snapshot) : null;
    },
  );

  const searchDelay = 120;
  let search = $state('');
  let query = $state('');
  let mod = $state('');
  let filter = $state<Filter>('All');
  let offset = $state(0);
  let inspected = $state('');
  let selected = $state('');
  let width = $state(0);
  let toolsHeight = $state(0);
  let bandHeight = $state(0);
  const searching = $derived(query !== search);
  // Every intermediate page would otherwise request a fresh set of textures from the node.
  $effect(() => {
    if (!searching) return;
    if (!search) return applySearch();
    const timer = setTimeout(applySearch, searchDelay);
    return () => clearTimeout(timer);
  });

  function applySearch() {
    query = search;
    offset = 0;
    inspected = '';
  }
  const index = $derived(registry.data);
  const activeMod = $derived(index?.mods.includes(mod) ? mod : '');
  const category = $derived(index?.blocks ? filter : 'All');
  const matches = $derived(index ? filtered(index, query, activeMod, category) : []);
  const grid = $derived(
    layout(width, contentHeight - bandHeight - toolsHeight, prefs.grid, mobile, coarse.current),
  );
  // The editor grows as ingredients are added. Keep the first visible item in place.
  const start = $derived(
    offset < matches.length ? offset : Math.max(0, matches.length - grid.size),
  );
  const items = $derived(matches.slice(start, start + grid.size));
  const counts = $derived(
    new Map(
      groups(crafting(draft.kind) ? draft.cells : [draft.input])
        .filter((row) => row.cell.kind === 'item')
        .map((row) => [row.cell.id, row.slots.length]),
    ),
  );
  const remove = $derived(draft.kind === 'remove');
  const slot = $derived(typeof target === 'number' && crafting(draft.kind) ? target : null);
  const action = $derived.by(() => {
    if (!crafting(draft.kind)) return 'Set input';
    if (slot !== null) return (draft.cells[slot] ? 'Replace' : 'Fill') + ' slot ' + (slot + 1);
    return nextSlot(draft) < 0 ? 'Grid full' : 'Add ingredient';
  });
  const displayed = $derived(inspected || selected || (remove ? '' : draft.output));
  function change(key: keyof Grid, value: number | null) {
    prefs.update({ ...prefs.grid, [key]: value });
  }
  function select(id: string) {
    selected = id;
    if (editable) onpick(id);
  }
</script>

<svelte:window
  onbeforeunload={(e) => {
    if (prefs.pending) e.preventDefault();
  }}
/>
<section class="inventory" aria-label="Item inventory" bind:clientWidth={width}>
  <header class="bar" bind:offsetHeight={bandHeight}>
    <h2>
      <img src={chest} alt="" />Inventory {#if index}<small
          >{index.ids.length.toLocaleString()}</small
        >{/if}
    </h2>
    {#if editable}
      <div class="target" role="group" aria-label="Inventory click action">
        <small>On click</small>
        <button
          aria-pressed={target !== 'output'}
          data-tooltip={slot !== null ? 'Cancel slot selection' : 'Use an item as an ingredient'}
          onclick={() => (target = null)}
          ><Icon name={slot !== null ? 'close' : 'plus'} />{action}</button
        >
        <button
          aria-pressed={target === 'output'}
          data-tooltip="Choose the output from the inventory"
          onclick={() => (target = 'output')}><Icon name="arrow-right" />Set output</button
        >
      </div>
    {/if}
    {#if !mobile}
      <button
        class="grid-toggle"
        aria-label="Grid settings"
        aria-expanded={expanded}
        aria-controls={systemId}
        onclick={() => (expanded = !expanded)}><Icon name="settings" /><span>Grid</span></button
      >
    {/if}
  </header>
  {#if !mobile}
    <div
      class="settings"
      role="group"
      aria-label="Inventory grid settings"
      id={systemId}
      hidden={!expanded}
    >
      {#each fields as field (field.key)}
        {@const key = field.key}
        <label
          >{field.label}
          <select
            disabled={prefs.disabled}
            value={prefs.grid[key] ?? ''}
            onchange={(e) =>
              change(key, e.currentTarget.value ? Number(e.currentTarget.value) : null)}
          >
            <option value=""
              >Auto {prefs.grid[key] === null ? '(' + Math.round(grid[key]) + ')' : ''}</option
            >
            {#each field.options as n}<option value={n}
                >{n}{key === 'slot_size' ? ' px' : ''}</option
              >{/each}
          </select>
        </label>
      {/each}
      <div class="applied">
        <output
          >{prefs.pending
            ? 'Saving…'
            : grid.columns +
              ' × ' +
              grid.rows +
              ' · ' +
              Math.round(grid.slot_size) +
              ' px' +
              (grid.fitted ? ' (fit)' : '')}</output
        >
        <button disabled={prefs.disabled} onclick={() => prefs.update(autoGrid)}
          ><Icon name="undo" />Reset</button
        >
      </div>
    </div>
    {#if expanded && prefs.retry}<button onclick={prefs.retry}>Retry grid settings</button>{/if}
    {#if prefs.failure}
      <ErrorToast
        title="Grid settings"
        message={'Grid settings were not saved. ' + prefs.failure}
        retryLabel={!expanded || prefs.conflict ? 'Reload settings' : 'Retry'}
        retry={() => {
          if (!expanded) expanded = true;
          else if (prefs.conflict) return prefs.reload();
          else prefs.update(prefs.grid);
        }}
      />
    {/if}
  {/if}
  <div class="tools bar" bind:offsetHeight={toolsHeight}>
    <label class="find"
      ><Icon name="search" /><input
        type="search"
        placeholder="Search items…"
        aria-label="Search items"
        bind:value={search}
        onkeydown={(event) => {
          if (event.key === 'Enter') applySearch();
        }}
      /></label
    >
    <select
      aria-label="Mod"
      value={activeMod}
      onchange={(e) => {
        mod = e.currentTarget.value;
        offset = 0;
      }}
    >
      <option value="">All mods</option>
      {#each index?.mods ?? [] as name}<option value={name}>{name}</option>{/each}
    </select>
    {#if index?.blocks}
      <div class="filters">
        {#each filters as kind}
          <button
            aria-pressed={category === kind}
            onclick={() => {
              filter = kind;
              offset = 0;
            }}>{kind}</button
          >
        {/each}
      </div>
    {/if}
  </div>
  <div
    class="shelf"
    style:--square={grid.slot_size + 'px'}
    style:--columns={grid.columns}
    style:--rows={grid.rows}
    inert={searching}
    aria-busy={registry.loading || searching}
  >
    {#if items.length}
      <div class="tiles">
        {#each items as id (id)}
          {@const count = remove ? undefined : counts.get(id)}
          <button
            class="tile"
            class:selected={!editable && selected === id}
            aria-label={id}
            data-tooltip={id +
              (editable ? ' · ' + (target === 'output' ? 'Set output' : action) : '')}
            draggable={editable && !remove}
            ondragstart={(event) => onstart(event, id)}
            onclick={() => select(id)}
            onpointerenter={() => (inspected = id)}
            onpointerleave={() => (inspected = '')}
            onfocus={() => (inspected = id)}
            onblur={() => (inspected = '')}
          >
            <span class="item"><Item cell={{ kind: 'item', id }} /></span>
            {#if count}<span class="quantity">{count}</span>
            {:else if !remove && id === draft.output}<span class="made"
                ><Icon name="arrow-right" /></span
              >{/if}
          </button>
        {/each}
        {#each Array(grid.size - items.length) as _}<span class="tile"></span>{/each}
      </div>
    {:else}
      <div class="empty">
        {#if registry.loading}Loading items…
        {:else if registry.failed}Item registry unavailable.
        {:else if !index}No registry snapshot yet. Start Minecraft with KubeJS to generate it.
        {:else}No matching items.{/if}
      </div>
    {/if}
  </div>
  <footer class="bar">
    <div class="inspector" class:inspecting={!!selected}>
      {#if displayed}
        <span class="thumb"><Item cell={{ kind: 'item', id: displayed }} /></span>
        <div data-tooltip={displayed}><b>{label(displayed)}</b><code>{displayed}</code></div>
      {/if}
    </div>
    <small role="status"
      >{items.length
        ? (start + 1).toLocaleString() +
          '–' +
          (start + items.length).toLocaleString() +
          ' of ' +
          matches.length.toLocaleString()
        : '0 results'}</small
    >
    <button
      aria-label="Refresh items"
      disabled={!enabled || registry.loading}
      onclick={registry.reload}><Icon name="refresh" spin={registry.loading} /></button
    >
    <button
      aria-label="Previous items"
      disabled={searching || !start}
      onclick={() => (offset = Math.max(0, start - grid.size))}><Icon name="arrow-left" /></button
    >
    <button
      aria-label="Next items"
      disabled={searching || start + grid.size >= matches.length}
      onclick={() => (offset = start + grid.size)}><Icon name="arrow-right" /></button
    >
  </footer>
</section>

<style>
  .inventory {
    container: inventory / inline-size;
    display: flex;
    flex-direction: column;
    min-width: 0;
  }
  .target,
  .filters,
  .find,
  .inspector {
    display: flex;
    align-items: stretch;
  }
  .bar small {
    margin-inline: 9px;
    align-self: center;
    white-space: nowrap;
  }
  .grid-toggle[aria-expanded='true'] {
    color: var(--mod-accent-text);
    background: var(--mod-accent-surface);
  }
  .settings:not([hidden]) {
    display: flex;
    flex-wrap: wrap;
    border-bottom: var(--rule);
    background: var(--mod-card-2);
  }
  .settings label,
  .applied {
    display: grid;
    padding: 5px 8px;
    color: var(--mod-muted);
    font-size: 0.7rem;
    gap: 2px;
    flex: 1;
    min-width: 90px;
  }
  .settings label {
    border-right: var(--rule);
  }
  .settings select,
  .settings button {
    min-height: 28px;
    padding: 2px 4px;
    font-size: 0.75rem;
  }
  .applied {
    flex: none;
    align-items: center;
    text-align: center;
  }
  .tools.bar {
    background: var(--mod-card);
  }
  .find {
    align-items: center;
    flex: 1;
    min-width: 0;
    padding-left: 10px;
    background: var(--mod-bg);
    color: var(--mod-muted);
  }
  .find input {
    border: 0;
    min-height: 100%;
    padding: 4px 8px;
    font-size: 0.8rem;
  }
  .tools select {
    flex: 0 1 30%;
  }
  .shelf {
    display: grid;
    place-items: center;
    flex: 1;
    overflow: clip;
    min-height: calc(var(--rows) * var(--square));
  }
  .tiles {
    display: grid;
    grid-template-columns: repeat(var(--columns), var(--square));
    grid-auto-rows: var(--square);
  }
  .tile {
    position: relative;
    display: grid;
    place-items: center;
    min-width: 0;
    min-height: 0;
    padding: 0;
    border: 0;
    background: var(--slot);
    box-shadow:
      inset 1px 1px var(--mod-bg),
      inset -1px -1px var(--mod-border);
  }
  .tile:hover:enabled,
  .tile.selected {
    background: var(--mod-accent-panel);
    box-shadow: inset 0 0 0 1px var(--mod-accent-text);
  }
  .item {
    position: absolute;
    inset: 12%;
    display: grid;
    place-items: center;
  }
  .made {
    position: absolute;
    bottom: 2px;
    right: 2px;
    display: flex;
    font-size: 13px;
    background: var(--mod-accent-surface);
    color: var(--mod-accent-text);
  }
  .empty {
    padding: 12px;
    text-align: center;
    color: var(--mod-muted);
    font-size: 0.83rem;
  }
  .inspector {
    align-items: center;
    flex: 1;
    min-width: 0;
    gap: 7px;
    padding: 2px 9px;
    font-size: 0.76rem;
  }
  .inspector div {
    min-width: 0;
  }
  .inspector b,
  .inspector code {
    display: block;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .inspector code {
    font-size: 0.7rem;
    color: var(--mod-muted);
  }
  @container inventory (width < 580px) {
    .target small,
    .inspector code {
      display: none;
    }
  }
  @container inventory (width < 510px) {
    header small,
    .grid-toggle span {
      display: none;
    }
    .applied {
      flex: 1 0 100%;
      display: flex;
      justify-content: space-between;
      border-top: var(--rule);
    }
    .settings label:last-of-type {
      border: 0;
    }
    .settings label {
      padding: 5px;
    }
  }
  @container inventory (width < 458px) {
    .target :global(.icon) {
      display: none;
    }
    .tools:has(.filters) {
      flex-wrap: wrap;
    }
    .tools:has(.filters) .find {
      flex-basis: 100%;
      min-height: var(--control-height);
      border-bottom: var(--rule);
    }
    .tools:has(.filters) select {
      flex-basis: 40%;
      border: 0;
    }
    .filters {
      flex: 1;
    }
    .filters button {
      flex: 1;
    }
    .inspector:not(.inspecting) {
      display: none;
    }
    .inspector.inspecting {
      flex-basis: 100%;
      border-bottom: var(--rule);
      min-height: var(--control-height);
    }
    .inspector.inspecting code {
      display: block;
      overflow-wrap: anywhere;
      white-space: normal;
    }
    footer {
      flex-wrap: wrap;
    }
    footer small {
      flex: 1;
    }
  }
  @container inventory (width < 365px) {
    header h2 img {
      display: none;
    }
    .target button {
      font-size: 0.71rem;
      padding-inline: 5px;
    }
  }
  @container inventory (width < 300px) {
    header.bar {
      flex-wrap: wrap;
    }
    header h2 {
      min-height: var(--control-height);
    }
    .target {
      flex-basis: 100%;
      border-top: var(--rule);
    }
    .target button {
      flex: 1;
    }
  }
  @media (pointer: coarse) {
    .settings select,
    .settings button {
      min-height: 44px;
    }
    .find input,
    .settings select {
      font-size: 1rem;
    }
  }
</style>
