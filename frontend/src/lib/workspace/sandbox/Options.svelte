<script lang="ts">
  import { tick, untrack } from 'svelte';
  import type { components } from '../../../generated/api';
  import Icon from '../../Icon.svelte';
  import type { AppSettingsPageSize } from '../../user-settings';
  import SettingsToolbar from '../SettingsToolbar.svelte';
  import SettingsPages from '../SettingsPages.svelte';
  import { settingsPage } from '../settings-list';
  import { indexOptions, visibleOptions, type Filter, type Order } from './options';

  let {
    options,
    defaultPageSize,
  }: {
    options: components['schemas']['SevenDaysSandboxOption'][];
    defaultPageSize: AppSettingsPageSize;
  } = $props();
  const id = $props.id();
  let table: HTMLDivElement;
  let search = $state('');
  let group = $state<string | null>(null);
  let filter = $state<Filter>('all');
  let order = $state<Order>('group');
  let page = $state(0);
  let pageSize = $state(untrack(() => defaultPageSize));
  const { groups, rows } = $derived(indexOptions(options));
  let expanded = $state.raw<(typeof rows)[number]>();
  const visible = $derived(visibleOptions(rows, { search, group, filter, order }));
  const different = $derived(visible.reduce((n, row) => n + Number(row.different), 0));
  const { start, limit, rows: pageRows } = $derived(settingsPage(visible, pageSize, page));

  $effect(() => {
    if (group !== null && !groups.has(group)) group = null;
  });

  function resetPage() {
    page = 0;
    expanded = undefined;
  }

  function clear() {
    search = '';
    group = null;
    filter = 'all';
    resetPage();
  }

  async function showRow(index: number) {
    page = Math.floor(index / limit);
    await tick();
    const row = table.querySelectorAll('button[aria-expanded]')[index - start];
    if (!(row instanceof HTMLButtonElement)) return;
    (index === start ? table : row).scrollIntoView({ block: 'start' });
    row.focus({ preventScroll: true });
  }
</script>

<section aria-label="Captured sandbox settings">
  <SettingsToolbar
    {search}
    onsearch={(value) => {
      search = value;
      resetPage();
    }}
    {groups}
    bind:group
    {resetPage}
  >
    <select aria-label="Filter settings" bind:value={filter} onchange={resetPage}>
      <option value="all">All settings</option>
      <option value="different">Non-default</option>
      <option value="default">Default only</option>
    </select>
    <select aria-label="Order" bind:value={order} onchange={resetPage}>
      <option value="group">By group</option>
      <option value="label">Name A–Z</option>
      <option value="different">Non-default first</option>
    </select>
  </SettingsToolbar>
  <div class="table" bind:this={table}>
    <div class="line heading" aria-hidden="true">
      <span>Setting</span><span class="group">Group</span><span>Default</span><span>Captured</span>
    </div>
    {#each pageRows as item (item)}
      {@const open = expanded === item}
      <button
        class="line entry"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        onclick={() => (expanded = open ? undefined : item)}
      >
        <span class="name"><Icon name="chevron-down" />{item.label}</span>
        <span class="group">{item.section}</span>
        <span class="default"><span class="sr-only">Default </span>{item.default_label}</span>
        <span class:different={item.different}
          ><span class="sr-only">Captured </span>{item.value_label}</span
        >
      </button>
      {#if open}
        <div class="details" {id}>
          <code>{item.key}</code>
          <span><Icon name="folder" />{item.section}</span>
          <span>Default index {item.default_index}</span>
          <span>Captured index {item.value_index}</span>
        </div>
      {/if}
    {:else}
      <div class="empty" role="status">
        No matching settings. <button onclick={clear}>Clear filters</button>
      </div>
    {/each}
    <SettingsPages total={visible.length} {start} {limit} bind:pageSize onpage={showRow}>
      <span class="count different">{different} non-default</span>
    </SettingsPages>
  </div>
</section>

<style>
  section {
    min-width: 0;
    container: sandbox / inline-size;
  }
  .table {
    --focus-outline-offset: -2px;
    background: var(--mod-card);
    border: 1px solid var(--mod-border);
    border-top: 0;
    overflow-wrap: anywhere;
    font-variant-numeric: tabular-nums;
  }
  .table,
  .entry {
    scroll-margin-block: calc(var(--pinned) + 64px) 100px;
  }
  .line {
    display: grid;
    grid-template-columns: minmax(0, 1.5fr) repeat(3, minmax(0, 1fr));
    align-items: center;
    gap: 12px;
    padding: 5px 10px;
    text-align: left;
  }
  .heading,
  .details {
    background: var(--mod-card-2);
    color: var(--mod-muted);
    font-size: 0.76rem;
  }
  .heading {
    font-weight: 650;
    padding-block: 8px;
  }
  .heading span:first-child {
    padding-left: 24px;
  }
  .entry {
    width: 100%;
    background: transparent;
    border-width: 1px 0 0;
    border-color: var(--mod-border);
    font-weight: 500;
    white-space: normal;
  }
  .entry[aria-expanded='true'] {
    background: var(--mod-accent-wash);
  }
  .name {
    display: flex;
    align-items: center;
    gap: 8px;
    font-weight: 650;
  }
  .group,
  .default,
  .name :global(svg),
  .count {
    color: var(--mod-muted);
  }
  .group,
  .count {
    font-size: 0.76rem;
  }
  [aria-expanded='false'] .name :global(svg) {
    transform: rotate(-90deg);
  }
  [aria-expanded='true'] .name,
  .entry .different,
  .details code {
    color: var(--mod-accent-text);
  }
  .entry .different {
    font-weight: 700;
  }
  .different::after {
    content: '';
    display: inline-block;
    width: 5px;
    height: 5px;
    margin: 0 0 2px 7px;
    transform: rotate(45deg);
    background: var(--mod-accent);
  }
  .count {
    padding: 5px 10px;
  }
  .details {
    display: flex;
    flex-wrap: wrap;
    gap: 1px;
    border-top: 1px solid var(--mod-border);
    background: var(--mod-border);
  }
  .details > * {
    flex: auto;
    display: flex;
    align-items: center;
    gap: 6px;
    min-width: 0;
    padding: 9px 12px;
    background: var(--mod-card-2);
  }
  .empty {
    padding: 12px;
    font-size: 0.85rem;
  }
  @media (pointer: fine) and (min-width: 721px) {
    .table {
      --control-height: 32px;
    }
  }
  @container sandbox (max-width:640px) {
    .group {
      display: none;
    }
    .line {
      grid-template-columns: minmax(0, 1.5fr) repeat(2, minmax(0, 1fr));
      gap: 5px;
      padding-inline: 6px;
      font-size: 0.75rem;
    }
    .count {
      order: 1;
      flex-basis: 100%;
      text-align: right;
    }
    .name {
      gap: 3px;
    }
    .heading span:first-child {
      padding-left: 19px;
    }
  }
</style>
