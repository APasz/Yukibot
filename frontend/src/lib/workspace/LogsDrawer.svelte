<script lang="ts">
  import { getAbortSignal } from 'svelte';
  import { SvelteSet } from 'svelte/reactivity';
  import type { components } from '../../generated/api';
  import { api, errorMessage, sessionExpired, validatedData } from '../api';
  import { bytes } from '../metrics';
  import { redirectToSignIn } from '../signin';
  import Dialog from '../Dialog.svelte';
  import Icon from '../Icon.svelte';
  import SelectionLabel from '../SelectionLabel.svelte';
  import ConsoleSearch from './ConsoleSearch.svelte';
  import { logsPath, validationMessages, workspaceUrl, type InstancePath } from './api';

  type LogInfo = components['schemas']['LogInfo'];
  type LogGroup = { current: LogInfo[]; history: LogInfo[] };
  type Preview = components['schemas']['LogPreview'];

  let { path, close }: { path: InstancePath; close: () => void } = $props();
  const base = $derived(workspaceUrl(path) + '/logs');
  const date = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });
  const selected = new SvelteSet<string>();
  const openHistory = new SvelteSet<LogInfo['source']>();
  let files = $state.raw<LogInfo[]>([]);
  let search = $state('');
  let revision = $state(0);
  let loading = $state(true);
  let error = $state('');
  let current = $state.raw<LogInfo>();
  let preview = $state.raw<Preview>();
  let previewError = $state('');
  let expanded = $state(false);

  const query = $derived(search.trim().toLowerCase());
  const groups = $derived.by(() => {
    const result = new Map<LogInfo['source'], LogGroup>();
    for (const file of files) {
      if (query && !file.name.toLowerCase().includes(query)) continue;
      let group = result.get(file.source);
      if (!group) {
        group = { current: [], history: [] };
        result.set(file.source, group);
      }
      (file.historical ? group.history : group.current).push(file);
    }
    return result;
  });
  const selection = $derived(files.filter((file) => selected.has(file.id)));
  const total = $derived(
    (selection.length ? selection : files).reduce((sum, file) => sum + file.size, 0),
  );

  $effect(() => {
    revision;
    void refresh(getAbortSignal());
  });

  async function refresh(signal: AbortSignal) {
    loading = true;
    error = '';
    try {
      const result = await api.GET(logsPath, { params: { path }, signal });
      if (signal.aborted) return;
      files = validatedData(result, validationMessages).files;
      const available = new Set(files.map((file) => file.id));
      for (const id of selected) if (!available.has(id)) selected.delete(id);
    } catch (cause) {
      if (signal.aborted) return;
      if (sessionExpired(cause)) redirectToSignIn();
      files = [];
      selected.clear();
      error = errorMessage(cause);
    } finally {
      if (!signal.aborted) loading = false;
    }
  }

  $effect(() => {
    if (current) void loadPreview(current.id, expanded, getAbortSignal());
  });

  async function loadPreview(log_id: string, expanded: boolean, signal: AbortSignal) {
    preview = undefined;
    previewError = '';
    try {
      const result = await api.GET(`${logsPath}/{log_id}/preview`, {
        params: { path: { ...path, log_id }, query: { expanded } },
        signal,
      });
      if (!signal.aborted) preview = validatedData(result, validationMessages);
    } catch (cause) {
      if (signal.aborted) return;
      if (sessionExpired(cause)) redirectToSignIn();
      previewError = errorMessage(cause);
    }
  }
</script>

{#snippet download(file: LogInfo)}
  <a
    href={`${base}/${file.id}/download`}
    download
    aria-label={'Download ' + file.name}
    title="Download full file"><Icon name="download" /></a
  >
{/snippet}

{#snippet row(file: LogInfo)}
  <div class="log">
    <label class="selection-row">
      <input
        type="checkbox"
        aria-label={'Select ' + file.name}
        checked={selected.has(file.id)}
        onchange={(event) =>
          event.currentTarget.checked ? selected.add(file.id) : selected.delete(file.id)}
      />
      <SelectionLabel text={file.name}>
        <span class="metadata">
          {#if file.active}<span class="active">Active</span>{/if}
          {bytes(file.size)} · {date.format(file.modified * 1000)}
        </span>
      </SelectionLabel>
    </label>
    <div class="action-group">
      <button
        aria-haspopup="dialog"
        aria-label={'Preview ' + file.name}
        title="Preview"
        onclick={() => {
          expanded = false;
          current = file;
        }}><Icon name="eye" /></button
      >
      {@render download(file)}
    </div>
  </div>
{/snippet}

<Dialog title="Server logs" layout="drawer" onclose={close} closeOnBackdrop flush>
  {#snippet headerActions()}
    <button
      aria-label="Refresh logs"
      title="Refresh logs"
      disabled={loading}
      onclick={() => revision++}><Icon name={loading ? 'spinner' : 'refresh'} /></button
    >
  {/snippet}
  <div class="search">
    <ConsoleSearch bind:value={search} label="Search logs" placeholder="Find a log file…" />
  </div>
  {#if error}
    <div class="notice error" role="alert">{error}</div>
  {:else if loading && !files.length}
    <p role="status">Loading logs…</p>
  {:else}
    {#each groups as [source, { current: entries, history }] (source)}
      <h3>{source}<span>{entries.length + history.length}</span></h3>
      {#each entries as file (file.id)}
        {@render row(file)}
      {/each}
      {#if history.length}
        <details
          open={!!query}
          ontoggle={(event) =>
            event.currentTarget.open ? openHistory.add(source) : openHistory.delete(source)}
        >
          <summary>History · {history.length}</summary>
          {#if openHistory.has(source)}
            {#each history as file (file.id)}{@render row(file)}{/each}
          {/if}
        </details>
      {/if}
    {:else}
      <p class="muted">
        {query ? 'No matching logs.' : 'No logs are available for this instance.'}
      </p>
    {/each}
  {/if}
  {#snippet footer()}
    <div class="footer">
      <p>Logs may contain private information. Review files before sharing.</p>
      <div class="summary">
        <span role="status">
          {selection.length
            ? selection.length + ' selected'
            : files.length === 1
              ? '1 file'
              : files.length + ' files'} · {bytes(total)}
        </span>
        {#if selection.length}
          <button onclick={() => selected.clear()}>Clear selection</button>
        {/if}
      </div>
      <form
        class="action-group"
        method="post"
        target="_blank"
        rel="noopener"
        action={base + '/archive'}
      >
        {#each selection as item (item.id)}<input type="hidden" name="ids" value={item.id} />{/each}
        <button type="submit" class="primary" disabled={loading || !selection.length}
          ><Icon name="download" />Download selected</button
        >
        {#if !loading && files.length}<a href={base + '/archive'} download
            ><Icon name="download" />Download all</a
          >{:else}<button type="button" disabled><Icon name="download" />Download all</button>{/if}
      </form>
    </div>
  {/snippet}
</Dialog>

{#if current}
  {@const file = current}
  <Dialog title={current.name} onclose={() => (current = undefined)} closeOnBackdrop flush>
    {#snippet headerActions()}{@render download(file)}{/snippet}
    {#if previewError}
      <div class="notice error" role="alert">{previewError}</div>
    {:else if preview}
      <div class="summary">
        <span
          >{preview.truncated ? 'Last ' : ''}{preview.lines.length} lines · {bytes(
            current.size,
          )}</span
        >
        {#if preview.truncated && !expanded}<button onclick={() => (expanded = true)}
            >Show more</button
          >{/if}
      </div>
      {#if preview.lines.length}
        <pre>{preview.lines.join('\n')}</pre>
      {:else}<p class="muted">This file is empty.</p>{/if}
    {:else}
      <p role="status">Loading preview…</p>
    {/if}
  </Dialog>
{/if}

<style>
  .search {
    display: grid;
    position: sticky;
    top: 0;
    z-index: 1;
    border-bottom: 1px solid var(--mod-border);
  }
  h3,
  .summary {
    display: flex;
    align-items: center;
    justify-content: space-between;
    background: var(--mod-card-2);
    min-height: var(--control-height);
    font-size: 0.85rem;
    padding-inline: 14px;
    margin: 0;
    border-bottom: 1px solid var(--mod-border);
  }
  h3 span,
  .metadata,
  .summary,
  summary,
  p {
    color: var(--mod-muted);
    font-size: 0.75rem;
    font-weight: 400;
  }
  summary,
  p {
    padding: 12px 14px;
  }
  summary {
    cursor: pointer;
    border-bottom: 1px solid var(--mod-border);
  }
  summary:hover {
    background: var(--mod-accent-wash);
  }
  .log {
    display: flex;
    border-bottom: 1px solid var(--mod-border);
  }
  .selection-row {
    flex: 1;
    padding: 10px 14px;
    min-width: 0;
    overflow-wrap: anywhere;
    font-size: 0.85rem;
  }
  .metadata {
    margin-top: 4px;
  }
  .active::before {
    content: '';
    display: inline-block;
    width: 6px;
    height: 6px;
    margin: 0 6px 2px 0;
    background: var(--mod-positive);
  }
  .active {
    color: var(--mod-positive-text);
    margin-inline-end: 6px;
  }
  .log .action-group {
    flex: none;
    border-width: 0 0 0 1px;
    flex-wrap: nowrap;
  }
  .log button,
  a {
    min-width: 44px;
  }
  .footer p {
    border-bottom: 1px solid var(--mod-border);
    padding-block: 8px;
  }
  .footer {
    border-top: 1px solid var(--mod-border);
    flex: none;
  }
  .summary {
    padding-inline-end: 0;
  }
  .summary button {
    border-width: 0 0 0 1px;
    color: var(--mod-accent-text);
  }
  form {
    border: 0;
    flex-wrap: nowrap;
  }
  pre {
    margin: 0;
    padding: 12px;
    background: var(--mod-bg);
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    font: var(--console-font, 0.84rem/1.55 ui-monospace, monospace);
  }
</style>
