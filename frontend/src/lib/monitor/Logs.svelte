<script lang="ts">
  import { api } from '../api';
  import { resource } from '../resource.svelte';
  import { path, result, logEvent, type Clock } from './model';
  import Icon from '../Icon.svelte';

  let { name, online, clock }: { name: string; online: boolean; clock: Clock } = $props();
  const catalog = resource(
    'machine logs',
    () => online,
    async (signal) =>
      result(await api.GET('/api/monitor/{node_name}/logs', { params: path(name), signal })),
  );
  const categories = $derived([...new Set(catalog.data?.map((item) => item.category))]);
  let category = $state('System');
  let session = $state(0);
  const chosen = $derived(categories.includes(category) ? category : categories[0]);
  const sessions = $derived(catalog.data?.filter((item) => item.category === chosen) ?? []);
  const selected = $derived(sessions.find((item) => item.session === session) ?? sessions[0]);
  let preview = $state('');
  const previewing = $derived(!!preview && selected?.path === preview);
  const tail = resource(
    'log preview',
    () => online && !catalog.loading && !catalog.failed && previewing,
    async (signal) =>
      result(
        await api.GET('/api/monitor/{node_name}/log', {
          params: { ...path(name), query: { path: preview } },
          signal,
        }),
      ),
  );
  const events = $derived(tail.data?.lines.map((line) => logEvent(line, clock)) ?? []);
  let search = $state('');
  const query = $derived(search.trim().toLowerCase());
  const filtered = $derived(
    query ? events.filter((event) => event.text.toLowerCase().includes(query)) : events,
  );
</script>

<section class="panel editor">
  <div class="panel-heading">
    <h2>Machine logs</h2>
    <div class="panel-actions action-group">
      <button disabled={!online || catalog.loading} onclick={catalog.reload}
        ><Icon name="refresh" />Refresh</button
      >
      <button
        class="primary"
        disabled={!online || !selected || catalog.loading || catalog.failed || tail.loading}
        onclick={() => {
          preview = selected?.path ?? '';
          tail.reload();
        }}>Load preview</button
      >
    </div>
  </div>
  {#if selected}
    <div class="field-grid">
      <label class="field-cell"
        ><span class="field-label">Log</span>
        <select
          value={chosen}
          onchange={(e) => {
            category = e.currentTarget.value;
            session = 0;
            preview = '';
          }}
        >
          {#each categories as item}<option>{item}</option>{/each}
        </select>
      </label>
      <label class="field-cell"
        ><span class="field-label">Session</span>
        <select
          value={selected.session}
          onchange={(e) => {
            session = Number(e.currentTarget.value);
            preview = '';
          }}
        >
          {#each sessions as item}<option value={item.session}
              >{item.session ? 'Previous · ' + item.session : 'Current'} · {clock.timestamp(
                item.modified,
              )}</option
            >{/each}
        </select>
      </label>
    </div>
    <div class="row">
      <span>{selected.path}</span><span>{selected.size.toLocaleString()} bytes</span>
    </div>
  {:else}<div class="row">
      {catalog.loading
        ? 'Loading…'
        : catalog.failed
          ? 'Logs unavailable.'
          : 'No structured logs available.'}
    </div>{/if}
</section>
{#if previewing && tail.failed}
  <div class="row muted">Preview unavailable.</div>
{:else if previewing && tail.loading}
  <div class="row">Loading preview…</div>
{:else if previewing && tail.data?.entry.relative_path === preview}
  <section class="panel editor">
    <div class="panel-heading">
      <h2>
        {filtered.length}
        {filtered.length === 1 ? 'event' : 'events'}
        {tail.data.truncated ? '· latest entries only' : ''}
      </h2>
      <input
        type="search"
        aria-label="Filter events"
        placeholder="Filter events"
        bind:value={search}
      />
    </div>
    {#each filtered as event}
      <details data-level={event.level}>
        <summary
          ><b>{event.level}</b> <time data-tooltip={event.timestamp}>{event.time}</time>
          <span>{event.message}</span></summary
        >
        <pre>{event.text}</pre>
      </details>
    {:else}
      <div class="row" role="status">
        {#if events.length}
          No matching events.
          <button onclick={() => (search = '')}>Clear filter</button>
        {:else}
          This log is empty.
        {/if}
      </div>
    {/each}
  </section>
{/if}

<style>
  details {
    border-bottom: 1px solid var(--mod-border);
    font-size: 0.8rem;
  }
  summary {
    padding: 10px 14px;
    cursor: pointer;
    white-space: pre-wrap;
  }
  summary:hover {
    background: var(--mod-accent-wash);
  }
  summary b {
    color: var(--mod-info-text);
    display: inline-block;
    min-width: 80px;
  }
  [data-level='WARNING'] b {
    color: var(--mod-warning-text);
  }
  [data-level='ERROR'] b,
  [data-level='CRITICAL'] b {
    color: var(--mod-negative-text);
  }
  time {
    color: var(--mod-muted);
    margin-right: 12px;
  }
</style>
