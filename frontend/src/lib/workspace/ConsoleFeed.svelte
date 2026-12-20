<script lang="ts">
  import { onDestroy } from 'svelte';
  import type { InstancePath } from './api';
  import LogsDrawer from './LogsDrawer.svelte';
  import ConsoleSearch from './ConsoleSearch.svelte';
  import Icon from '../Icon.svelte';
  import Dialog from '../Dialog.svelte';
  import { feedText, type Feed, type Output } from './console';
  import { scrollback, type ConsolePreferences } from './console-preferences.svelte';

  let {
    active,
    hasActions,
    logPath,
    feed,
    connection,
    serverLimit,
    running,
    prefs,
    popout,
    expanded,
    fullscreen,
    clear,
    resetSize,
  }: {
    active: boolean;
    hasActions: boolean;
    logPath?: InstancePath;
    feed: Feed;
    connection: Output['connection'];
    serverLimit: number;
    running: boolean | null;
    prefs: ConsolePreferences;
    popout: boolean;
    expanded: boolean;
    fullscreen: () => void;
    clear: () => void;
    resetSize: () => void;
  } = $props();
  const bottomTolerance = 16;
  const filters = ['All', 'Output', 'Actions'] as const;
  let selectedFilter = $state<(typeof filters)[number]>('All');
  const filter = $derived(hasActions ? selectedFilter : 'All');
  let search = $state('');
  let paused = $state.raw<Feed>();
  let follow = $state(true);
  let readThrough = $state(0);
  let view = $state<HTMLDivElement>();
  let panel = $state<'logs' | 'options'>();
  let copied = $state('');
  let timer: ReturnType<typeof setTimeout> | undefined;
  const status = $derived(paused && connection === 'Live' ? 'Paused' : connection);
  const current = $derived(paused ?? feed);
  const query = $derived(search.trim());
  const pattern = $derived(
    query ? new RegExp('(' + query.replace(/[.*+?^$()|[\]\\]/g, '\\$&') + ')', 'i') : null,
  );
  const visible = $derived(
    filter === 'All' && !pattern
      ? current.rows
      : current.rows.filter(
          (row) =>
            (filter === 'All' || (filter === 'Output') === (row.kind === 'output')) &&
            (!pattern || pattern.test(feedText(row))),
        ),
  );
  const unread = $derived(feed.sequence - (paused?.sequence ?? readThrough));
  const href = $derived.by(() => {
    const url = new URL(location.href);
    url.searchParams.set('tab', 'console');
    if (popout) url.searchParams.delete('popout');
    else url.searchParams.set('popout', 'console');
    return url.href;
  });

  function resetFilters() {
    search = '';
    selectedFilter = 'All';
    follow = true;
  }

  function latest() {
    paused = undefined;
    follow = true;
    readThrough = feed.sequence;
    if (view) view.scrollTop = view.scrollHeight;
  }
  $effect(() => {
    if (!active || (panel === 'logs' && !logPath)) panel = undefined;
    if (!active || !view || !follow || paused) return;
    visible;
    view.scrollTop = view.scrollHeight;
    readThrough = feed.sequence;
  });
  function followResize(element: HTMLElement) {
    let width = 0;
    let height = 0;
    function trackScroll() {
      // Reflow can emit a scroll event before the resize observer runs.
      if (!active || paused || width !== element.clientWidth || height !== element.clientHeight)
        return;
      follow = element.scrollHeight - element.scrollTop - height <= bottomTolerance;
      if (follow) readThrough = feed.sequence;
    }
    const observer = new ResizeObserver(() => {
      width = element.clientWidth;
      height = element.clientHeight;
      if (!active || paused) return;
      if (follow) element.scrollTop = element.scrollHeight;
      else trackScroll();
    });
    observer.observe(element);
    element.addEventListener('scroll', trackScroll);
    return {
      destroy() {
        element.removeEventListener('scroll', trackScroll);
        observer.disconnect();
      },
    };
  }
  onDestroy(() => clearTimeout(timer));

  function text() {
    return visible.map(feedText).join('\n');
  }

  async function copy() {
    const range = window.getSelection();
    const selected =
      range && view?.contains(range.anchorNode) && view.contains(range.focusNode)
        ? range.toString()
        : '';
    try {
      await navigator.clipboard.writeText(selected || text());
      copied = selected ? 'Selection copied' : 'Visible lines copied';
    } catch {
      if (view) range?.selectAllChildren(view);
      copied = 'Press Ctrl or Cmd + C to copy';
    }
    clearTimeout(timer);
    timer = setTimeout(() => (copied = ''), 2200);
  }

  function download() {
    const link = document.createElement('a');
    link.href = URL.createObjectURL(
      new Blob([text() + '\n'], { type: 'text/plain;charset=utf-8' }),
    );
    link.download = 'console-' + new Date().toISOString().replaceAll(':', '-') + '.log';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }
</script>

<div class="toolbar">
  <div class="status">
    <h2>Console</h2>
    <span role="status" data-state={status}><span class="sr-only">Feed </span>{status}</span>
  </div>
  <div class="sources">
    {#if hasActions}
      <div class="action-group filters" role="group" aria-label="Feed source">
        {#each filters as item}
          <button
            aria-pressed={filter === item}
            onclick={() => {
              selectedFilter = item;
              follow = true;
            }}>{item}</button
          >
        {/each}
      </div>
    {/if}
    <ConsoleSearch
      label="Filter console"
      placeholder="Filter lines…"
      bind:value={search}
      count={visible.length}
    />
  </div>
  <div class="action-group tools">
    <button
      aria-label={paused ? 'Resume' : 'Pause'}
      title={paused ? 'Resume feed' : 'Pause feed'}
      class:paused={!!paused}
      onclick={() => {
        if (paused) latest();
        else paused = feed;
      }}
    >
      <Icon name={paused ? 'play' : 'pause'} /><span>{paused ? 'Resume' : 'Pause'}</span>
    </button>
    <button
      title="Copy selection or visible lines"
      aria-label="Copy selection or visible lines"
      disabled={!visible.length}
      onmousedown={(e) => e.preventDefault()}
      onclick={copy}><Icon name="copy" /><span>Copy</span></button
    >
    {#if logPath}
      <button
        title="Server logs"
        aria-label="Logs"
        aria-haspopup="dialog"
        onclick={() => (panel = 'logs')}><Icon name="document" /><span>Logs</span></button
      >
    {/if}
    <button
      title="Output options"
      aria-label="Output options"
      aria-haspopup="dialog"
      onclick={() => (panel = 'options')}><Icon name="settings" /><span>Options</span></button
    >
    <a
      title={popout ? 'Open app' : 'Pop out'}
      aria-label={popout ? 'Open app' : 'Pop out'}
      {href}
      target={popout ? '_self' : '_blank'}
      rel="noopener"
      ><Icon name={popout ? 'server' : 'external'} /><span>{popout ? 'Open app' : 'Pop out'}</span
      ></a
    >
    <button
      title={expanded ? 'Exit fullscreen' : 'Fullscreen'}
      aria-label={expanded ? 'Exit fullscreen' : 'Fullscreen'}
      onclick={fullscreen}
      ><Icon name={expanded ? 'contract' : 'expand'} /><span
        >{expanded ? 'Exit fullscreen' : 'Fullscreen'}</span
      ></button
    >
  </div>
</div>
<div class="transcript">
  <!-- svelte-ignore a11y_no_noninteractive_tabindex (Keyboard users need to scroll the output.) -->
  <div
    class="feed"
    role="region"
    aria-label="Console output"
    bind:this={view}
    use:followResize
    tabindex="0"
  >
    {#each visible as row (row.id)}
      {@const line = feedText(row)}
      <div class={['entry', row.kind, row.tone]}>
        {#if row.kind === 'reply'}<Icon name={row.tone === 'error' ? 'alert' : 'check'} />{/if}
        <span
          >{#if pattern}{#each line.split(pattern) as bit, i}{#if i % 2}<mark>{bit}</mark
                >{:else}{bit}{/if}{/each}{:else}{line}{/if}</span
        >
      </div>
    {:else}
      <div class="empty muted">
        {#if query}
          <Icon name="search" />No matching lines.
        {:else if filter === 'Actions'}
          <Icon name="terminal" />No actions in this session.
        {:else if connection !== 'Live'}
          <Icon name="activity" />{connection === 'Disconnected'
            ? 'Output disconnected.'
            : connection + '…'}
        {:else}
          <Icon name="terminal" />{running ? 'Waiting for output…' : 'No output yet.'}
        {/if}
        {#if query || (filter !== 'All' && current.rows.length)}
          <button onclick={resetFilters}>Clear filters</button>
        {/if}
      </div>
    {/each}
  </div>
  {#if copied}<span class="toast" role="status">{copied}</span>{/if}
</div>
{#if paused ? unread > 0 : !follow}
  <div class="catch-up">
    <span>{paused ? 'Feed paused' : 'Auto-scroll paused'}</span>
    <button onclick={latest}
      ><Icon name="chevrons-down" />{paused ? 'Resume' : 'Jump to latest'}{unread > 0
        ? ' · ' + unread + ' new'
        : ''}</button
    >
  </div>
{/if}

{#if panel === 'logs' && logPath}
  <LogsDrawer path={logPath} close={() => (panel = undefined)} />
{:else if panel === 'options'}
  <Dialog title="Output options" onclose={() => (panel = undefined)} closeOnBackdrop flush>
    <label class="field-cell">
      <span class="field-heading">
        <span class="field-label">Scrollback</span>
        <span class="field-note">{visible.length} visible · {current.rows.length} retained</span>
      </span>
      <select
        aria-label="Scrollback"
        value={prefs.data.limit ?? serverLimit}
        onchange={(event) => {
          const size = Number(event.currentTarget.value);
          prefs.setLimit(scrollback.find((item) => item === size) ?? null);
        }}
      >
        <option value={serverLimit}>{serverLimit} entries · Default</option>
        {#each scrollback as size}<option value={size}>{size} entries</option>{/each}
      </select>
      <span class="field-note"
        >Starts with the latest {serverLimit} server lines. New entries accumulate while connected.</span
      >
    </label>
    <div class="option-actions action-group">
      <button
        onclick={() => {
          resetSize();
          panel = undefined;
        }}><Icon name="undo" />Reset height</button
      >
      <button
        disabled={!visible.length}
        onclick={() => {
          download();
          panel = undefined;
        }}><Icon name="download" />Download visible lines</button
      >
    </div>
    <div class="clear">
      <span>Clearing only affects this view.</span>
      <button
        disabled={!current.rows.length && !feed.rows.length}
        onclick={() => {
          clear();
          latest();
          panel = undefined;
        }}
      >
        <Icon name="close" />Clear local feed
      </button>
    </div>
  </Dialog>
{/if}

<style>
  .toolbar {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr) auto;
    background: var(--mod-border);
    gap: 1px;
    border-bottom: 1px solid var(--mod-border);
    flex: none;
  }
  .status,
  .action-group {
    background: var(--mod-card-2);
    border: 0;
  }
  .status {
    display: flex;
    gap: 12px;
    padding-inline: 12px;
    align-items: center;
    min-width: 0;
  }
  .status h2 {
    font-size: 1rem;
    margin: 0;
  }
  .status [role='status'] {
    display: flex;
    align-items: center;
    gap: 7px;
    color: var(--mod-warning-text);
    font-size: 0.75rem;
  }
  .status [role='status']::before {
    content: '';
    width: 6px;
    height: 6px;
    flex: none;
    background: var(--mod-warning);
  }
  .status [data-state='Live'] {
    color: var(--mod-positive-text);
  }
  .status [data-state='Live']::before {
    background: var(--mod-positive);
  }
  .status [data-state='Disconnected'] {
    color: var(--mod-negative-text);
  }
  .status [data-state='Disconnected']::before {
    background: var(--mod-negative);
  }
  .sources {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: 1px;
  }
  .sources:has(.filters) {
    grid-template-columns: auto minmax(0, 1fr);
  }
  .toolbar .action-group {
    flex-wrap: nowrap;
  }
  .toolbar .action-group > :is(button, a) {
    white-space: nowrap;
    min-height: 44px;
  }
  .filters button {
    color: var(--mod-muted);
    font-weight: 500;
    background: var(--mod-card);
  }
  .filters button[aria-pressed='true'] {
    color: var(--mod-accent-text);
    background: var(--mod-accent-wash);
    box-shadow: inset 0 2px var(--mod-accent);
    font-weight: 700;
  }
  .tools .paused {
    color: var(--mod-warning-text);
    background: var(--mod-warning-surface);
  }
  .transcript {
    position: relative;
    min-height: 8rem;
    flex: 1;
  }
  .feed {
    position: absolute;
    inset: 0;
    overflow: auto;
    padding: 10px 0;
    overscroll-behavior: contain;
    scrollbar-gutter: stable;
    background: var(--mod-bg);
  }
  .entry {
    font: var(--console-font);
    padding: 0 12px;
    min-height: 1lh;
  }
  .entry > span {
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }
  .command {
    margin-top: 0.45rem;
    background: var(--mod-accent-wash);
    color: var(--mod-accent-text);
    border-inline-start: 3px solid var(--mod-accent);
    padding: 4px 9px;
  }
  .reply {
    display: flex;
    align-items: flex-start;
    gap: 8px;
    border-inline-start: 3px solid var(--mod-positive);
    background: var(--mod-card);
    padding: 5px 9px;
    color: var(--mod-positive-text);
    margin-bottom: 0.45rem;
  }
  .reply :global(.icon) {
    margin-top: 2px;
    color: var(--mod-positive);
  }
  .reply.error :global(.icon) {
    color: var(--mod-negative);
  }
  .warning {
    color: var(--mod-warning-text);
  }
  .error {
    color: var(--mod-negative-text);
    border-color: var(--mod-negative);
  }
  mark {
    color: var(--mod-control-foreground);
    background: var(--mod-accent);
  }
  .empty {
    display: grid;
    justify-items: center;
    align-content: center;
    gap: 8px;
    min-height: 100%;
    font-size: 0.85rem;
  }
  .empty :global(.icon) {
    width: 24px;
    height: 24px;
  }
  .toast {
    position: absolute;
    right: 20px;
    top: 8px;
    border: 1px solid var(--mod-border-hot);
    background: var(--mod-card-2);
    padding: 8px 12px;
    font-size: 0.8rem;
  }
  .catch-up,
  .clear {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding-inline-start: 12px;
    border-top: 1px solid var(--mod-border);
    font-size: 0.75rem;
    color: var(--mod-muted);
  }
  .catch-up button,
  .clear button {
    background: transparent;
    border-width: 0 0 0 1px;
  }
  .catch-up {
    color: var(--mod-warning-text);
    background: var(--mod-card-2);
  }
  .catch-up button {
    color: var(--mod-accent-text);
  }
  .option-actions {
    border-width: 1px 0 0;
  }
  .clear button {
    color: var(--mod-negative-text);
  }
  @container (max-width: 1130px) {
    .tools span {
      display: none;
    }
    .tools > :is(button, a) {
      width: 44px;
      padding: 0;
    }
  }
  @container (max-width: 790px) {
    .transcript {
      min-height: 6rem;
    }
    .toolbar {
      grid-template-columns: minmax(0, 1fr) auto;
    }
    .tools {
      grid-area: 1/2;
    }
    .sources {
      grid-column: 1/-1;
    }
    .filters button {
      padding-inline: 9px;
    }
  }
  @container (max-width: 470px) {
    .status h2 {
      display: none;
    }
    .status {
      padding-inline: 8px;
    }
    .tools > :is(button, a) {
      width: 40px;
    }
    .filters button {
      padding-inline: 8px;
    }
  }
  @container (max-width: 350px) {
    .tools > :is(button, a) {
      width: 33px;
    }
    .status {
      padding-inline: 5px;
    }
    .status [role='status'] {
      gap: 4px;
      font-size: 0.69rem;
    }
  }
  @media (max-width: 480px) {
    .option-actions {
      display: grid;
    }
    .option-actions > button + button {
      border-width: 1px 0 0;
    }
  }
</style>
