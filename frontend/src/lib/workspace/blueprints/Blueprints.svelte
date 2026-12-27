<script lang="ts">
  import ErrorToast from '../../notifications/ErrorToast.svelte';
  import { untrack } from 'svelte';
  import { MediaQuery } from 'svelte/reactivity';
  import { api, errorMessage } from '../../api';
  import Dialog from '../../Dialog.svelte';
  import Icon from '../../Icon.svelte';
  import { bytes } from '../../metrics';
  import { notificationsFor, truncateMessage } from '../../notifications';
  import { resource } from '../../resource.svelte';
  import { blueprintsPath, type InstancePath } from '../api';
  import { quantity } from '../files';
  import { multipartUpload, result } from '../requests';
  import {
    search,
    ordered,
    indexBlueprint,
    pageSize,
    type Blueprint,
    type Mutation,
    type Order,
    type Filter,
    type Selection,
  } from './catalogue';
  import Tiles from './Tiles.svelte';
  import Details from './Details.svelte';
  import Upload from './Upload.svelte';

  let {
    path,
    active,
    unavailable,
    userId,
  }: {
    path: InstancePath;
    active: boolean;
    unavailable: boolean;
    userId: string;
  } = $props();

  const center = untrack(() => notificationsFor(userId));
  const narrow = new MediaQuery('(max-width:850px)');
  let query = $state('');
  let filter = $state<Filter>('all');
  let order = $state<Order>('recent');
  let offset = $state(0);
  let selectedId = $state<string>();
  let inspecting = $state(false);
  let files = $state.raw<readonly File[]>();
  const uploading = $derived(files !== undefined);
  let writing = $state(false);
  let error = $state('');

  const listing = resource(
    'blueprints',
    () => active && !unavailable && !writing,
    async (signal) => {
      const catalogue = result(await api.GET(blueprintsPath, { params: { path }, signal }));
      return catalogue.blueprints.map(indexBlueprint);
    },
  );
  const busy = $derived(!active || unavailable || writing || listing.loading);
  const blocked = $derived(busy || listing.failed);
  const rows = $derived(listing.data ?? []);
  const configs = $derived(rows.reduce((count, row) => (row.config_file ? count + 1 : count), 0));
  const total = $derived(rows.reduce((sum, row) => sum + row.totalBytes, 0));
  const sorted = $derived(ordered(rows, order));
  const filtered = $derived(search(sorted, query, filter));
  const shown = $derived(filtered.slice(offset, offset + pageSize));
  const selected = $derived(
    shown.find((row) => row.id === selectedId) ?? (narrow.current ? undefined : shown[0]),
  );

  function resetScroll(panel: HTMLElement) {
    void (files ?? selected);
    panel.scrollTop = 0;
  }

  $effect(() => {
    if (offset && offset >= filtered.length)
      offset = Math.max(0, Math.ceil(filtered.length / pageSize) - 1) * pageSize;
    if (!active || !narrow.current || !selected) inspecting = false;
  });

  function clear() {
    offset = 0;
    query = '';
    filter = 'all';
  }

  function close() {
    inspecting = false;
    files = undefined;
    error = '';
  }

  function choose(row: Blueprint) {
    if (writing) return;
    close();
    selectedId = row.id;
    inspecting = narrow.current;
  }

  function stage(next: readonly File[]) {
    files = next;
    error = '';
  }

  async function mutate(request: () => Promise<Mutation>) {
    if (blocked) return;
    writing = true;
    error = '';
    try {
      const response = await request();
      if (uploading) {
        clear();
        order = 'recent';
        selectedId = response.blueprint.id;
      }
      close();
      center.notify({ message: truncateMessage(response.message), tone: 'positive' });
    } catch (cause) {
      error = errorMessage(cause);
    } finally {
      writing = false;
    }
  }

  function submit() {
    if (!files?.length) return;
    const upload = multipartUpload(files);
    void mutate(async () =>
      result(await api.POST(`${blueprintsPath}/upload`, { params: { path }, ...upload })),
    );
  }

  function remove(body: Selection) {
    inspecting = false;
    void mutate(async () =>
      result(await api.POST(`${blueprintsPath}/delete`, { params: { path }, body })),
    );
  }
</script>

{#snippet feedback()}
  {#if listing.retry}<button onclick={listing.retry}>Retry catalogue</button>{/if}
  {#if error}<ErrorToast title="Blueprints" message={error} />{/if}
{/snippet}

{#snippet upload(files: readonly File[])}
  <Upload {rows} {files} change={stage} {writing} {blocked} {submit} {close} {feedback} />
{/snippet}

<div class="blueprints" aria-busy={writing || listing.loading}>
  {#if !uploading || !listing.data}{@render feedback()}{/if}
  {#if listing.data}
    <div class="toolbar">
      <div class="summary">
        <h2><Icon name="folder" />Shared blueprints</h2>
        <span
          >{quantity(rows.length, 'module')} · {quantity(configs, 'config')} · {bytes(total)}</span
        >
      </div>
      <div class="action-group">
        <button
          aria-label="Refresh catalogue"
          disabled={busy}
          onclick={() => {
            error = '';
            void listing.reload();
          }}
        >
          <Icon name={listing.loading ? 'spinner' : 'refresh'} spin={listing.loading} />Refresh
        </button>
        <button class="primary" disabled={blocked || uploading} onclick={() => stage([])}
          ><Icon name="upload" />Upload</button
        >
      </div>
    </div>

    <div class="filters">
      <label
        ><Icon name="search" /><input
          type="search"
          aria-label="Search blueprints"
          placeholder="Search blueprints, files or uploaders"
          bind:value={query}
          oninput={() => (offset = 0)}
        /></label
      >
      <select aria-label="Filter blueprints" bind:value={filter} onchange={() => (offset = 0)}>
        <option value="all">All blueprints</option>
        <option value="paired">With config ({configs})</option>
        <option value="single">Module only ({rows.length - configs})</option>
        <option value="mine">My uploads</option>
      </select>
      <select aria-label="Sort blueprints" bind:value={order} onchange={() => (offset = 0)}>
        <option value="recent">Newest first</option>
        <option value="name">Name A–Z</option>
        <option value="reverse">Name Z–A</option>
        <option value="size">Largest first</option>
      </select>
    </div>

    <div class="library" class:narrow={narrow.current}>
      {#if filtered.length}
        <Tiles
          {shown}
          count={filtered.length}
          selected={uploading ? undefined : selected}
          bind:offset
          {choose}
        />
      {:else}
        <div class="empty">
          {#if rows.length}
            <Icon name="search" />
            <h3>No matching blueprints</h3>
            <button onclick={clear}>Clear filters</button>
          {:else}
            <Icon name="folder" />
            <h3>No blueprints yet</h3>
            <span>Upload a .sbp module to start the shared library.</span>
          {/if}
        </div>
      {/if}
      {#if active}
        {#if narrow.current}
          {#if files}
            <Dialog title="Upload blueprint" flush busy={writing} onclose={close}
              >{@render upload(files)}</Dialog
            >
          {:else if inspecting && selected}
            <Dialog title="Blueprint details" flush onclose={close}>
              <Details row={selected} {blocked} {remove} />
            </Dialog>
          {/if}
        {:else if uploading || selected}
          <aside {@attach resetScroll}>
            {#if files}
              <div class="upload-heading">
                <h3>Upload blueprint</h3>
                <button aria-label="Close upload" disabled={writing} onclick={close}
                  ><Icon name="close" /></button
                >
              </div>
              {@render upload(files)}
            {:else if selected}
              <Details row={selected} {blocked} {remove} />
            {/if}
          </aside>
        {/if}
      {/if}
    </div>
  {:else if listing.loading}
    <p class="panel muted" role="status">Loading blueprints…</p>
  {/if}
</div>

<style>
  .blueprints {
    --control-height: 44px;
    --toolbar-columns: minmax(0, 1fr) repeat(2, minmax(150px, 200px));
    --focus-outline-offset: -2px;
    --grid-line: color-mix(in srgb, var(--mod-text) 4%, transparent);
    --blueprint-grid:
      linear-gradient(90deg, var(--grid-line) 1px, transparent 1px),
      linear-gradient(var(--grid-line) 1px, transparent 1px);
    display: grid;
    grid-template-columns: minmax(0, 1fr);
  }
  .toolbar,
  .filters,
  aside,
  .empty {
    border: 1px solid var(--mod-border);
    background: var(--mod-card);
  }
  .summary,
  h2,
  .upload-heading,
  .filters label {
    display: flex;
    align-items: center;
  }
  .toolbar {
    min-height: 52px;
    border-bottom: 0;
  }
  .toolbar,
  .filters {
    display: grid;
    grid-template-columns: var(--toolbar-columns);
  }
  .summary {
    flex-wrap: wrap;
    gap: 4px 18px;
    padding: 10px 12px;
  }
  .summary span {
    color: var(--mod-muted);
    font-size: 13px;
  }
  h2,
  h3 {
    font-size: 16px;
    margin: 0;
    gap: 10px;
  }
  h2 :global(.icon) {
    color: var(--mod-accent-text);
  }
  .action-group {
    display: grid;
    grid-column: 2 / -1;
    grid-template-columns: subgrid;
    border: 0;
  }
  .action-group button {
    gap: 8px;
    font-size: 13px;
  }
  .filters label {
    gap: 0;
    padding-left: 12px;
    min-width: 0;
  }
  .filters label:focus-within,
  select:focus {
    outline: 2px solid var(--mod-accent);
    outline-offset: -2px;
  }
  input:focus {
    outline: none;
  }
  input,
  select {
    background: var(--mod-card);
    border: 0;
    font-weight: 450;
  }
  .action-group button:first-child,
  select {
    border-left: 1px solid var(--mod-border);
  }
  .library {
    margin-top: var(--layout-gap);
    display: grid;
    grid-template-columns: minmax(0, 1.85fr) minmax(346px, 1fr);
    align-items: start;
    gap: var(--layout-gap);
  }
  .library.narrow {
    grid-template-columns: minmax(0, 1fr);
  }
  .empty {
    display: grid;
    justify-items: center;
    text-align: center;
    color: var(--mod-muted);
    gap: 12px;
    padding: 52px 10px;
  }
  aside {
    min-width: 0;
    position: sticky;
    top: var(--panel-scroll-margin);
    max-height: calc(100dvh - var(--panel-scroll-margin) - var(--layout-gap));
    overflow-y: auto;
  }
  .upload-heading {
    justify-content: space-between;
    padding-left: 16px;
    background: var(--mod-card-2);
    border-bottom: 1px solid var(--mod-border);
  }
  .upload-heading button {
    border-width: 0 0 0 1px;
  }
  @media (max-width: 700px) {
    .blueprints {
      --toolbar-columns: repeat(2, minmax(0, 1fr));
    }
    .summary,
    .filters label {
      grid-column: 1/-1;
      border-bottom: 1px solid var(--mod-border);
    }
    .action-group button:first-child,
    select:first-of-type {
      border-left: 0;
    }
    .action-group {
      grid-column: 1 / -1;
    }
  }
</style>
