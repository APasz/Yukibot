<script lang="ts">
  import { untrack } from 'svelte';
  import { validateConsoleOutput } from '../../generated/console-validator';
  import { api, validatedData } from '../api';
  import { livePanel, requirePanelViewer } from '../live-panel.svelte';
  import { useRecovery } from '../notifications';
  import { consolePath, workspaceEvents, validationMessages, type InstancePath } from './api';
  import {
    addAction,
    emptyFeed,
    receiveOutput,
    type Catalog,
    type FeedEntry,
    type Output,
  } from './console';
  import { ConsolePreferences } from './console-preferences.svelte';
  import ConsoleFeed from './ConsoleFeed.svelte';
  import ConsoleActions from './ConsoleActions.svelte';
  import type { Runtime } from './model';

  let {
    path,
    runtime,
    active,
    unavailable,
    userId,
    logs,
    popout = false,
  }: {
    path: InstancePath;
    runtime: Runtime;
    active: boolean;
    unavailable: boolean;
    userId: string;
    logs: boolean;
    popout?: boolean;
  } = $props();

  const prefs = untrack(() => new ConsolePreferences(userId, path));
  let catalog = $state.raw<Catalog>();
  let feed = $state.raw(emptyFeed);
  let stopReason = $state('');
  let connection = $state<Output['connection']>('Connecting');
  let subscribed = $state(false);
  let firstFrame = true;
  let root = $state<HTMLElement>();
  let expanded = $state(false);
  const limit = $derived(prefs.data.limit ?? catalog?.max_lines);

  livePanel(() => active, {
    ...useRecovery().stream('Console'),
    url: untrack(() => workspaceEvents(path, '/console')),
    denied: 'You no longer have access to this console.',
    async prepare(signal) {
      const data = validatedData(
        await api.GET(consolePath, { params: { path }, signal }),
        validationMessages,
      );
      signal.throwIfAborted();
      requirePanelViewer(userId, data.user_id);
      catalog = data;
      firstFrame = true;
      subscribed = true;
      connection = 'Connecting';
      return data.heartbeat_seconds;
    },
    receive(update) {
      if (!catalog || !limit || !validateConsoleOutput(update))
        throw new Error('Invalid console output.');
      connection = update.connection;
      feed = receiveOutput(feed, update, catalog.max_lines, limit, firstFrame);
      if (update.running !== null) firstFrame = false;
    },
    onDisconnect() {
      subscribed = false;
      connection = 'Reconnecting';
    },
    onStop(message) {
      catalog = undefined;
      feed = emptyFeed;
      stopReason = message;
      expanded = false;
    },
  });

  function append(kind: 'command' | 'reply', text: string, tone: FeedEntry['tone'] = 'normal') {
    if (catalog && limit) feed = addAction(feed, limit, kind, text, tone);
  }

  $effect(() => {
    if (limit && feed.rows.length > limit) feed = { ...feed, rows: feed.rows.slice(-limit) };
  });

  function sizePanel(element: HTMLElement) {
    function measure() {
      if (element.offsetWidth && !expanded) {
        const offset = element.getBoundingClientRect().top + window.scrollY;
        element.style.setProperty('--console-top', Math.ceil(offset) + 'px');
      }
    }
    const observer = new ResizeObserver(measure);
    const workspace = element.closest('.app-workspace');
    if (workspace)
      for (const child of workspace.children) {
        if (!child.contains(element)) observer.observe(child);
      }
    observer.observe(element);
    window.addEventListener('resize', measure);
    return {
      destroy() {
        observer.disconnect();
        window.removeEventListener('resize', measure);
      },
    };
  }

  async function fullscreen() {
    if (document.fullscreenElement) await document.exitFullscreen();
    else if (expanded) expanded = false;
    else if (document.fullscreenEnabled && root) {
      try {
        await root.requestFullscreen();
      } catch {
        expanded = true;
      }
    } else expanded = true;
  }
</script>

<svelte:document
  onfullscreenchange={() => (expanded = !!root && document.fullscreenElement === root)}
/>
<svelte:window
  onstorage={(event) => {
    if (event.key === prefs.key || event.key === null) prefs.reload();
  }}
  onkeydown={(event) => {
    if (
      event.key === 'Escape' &&
      !document.fullscreenElement &&
      !(event.target instanceof Element && event.target.closest('dialog'))
    )
      expanded = false;
  }}
/>

{#if catalog}
  {@const hasActions = catalog.actions.length > 0}
  <section aria-label="Console" class="console" class:expanded bind:this={root} use:sizePanel>
    {#if prefs.warning}<div class="notice error" role="alert">{prefs.warning}</div>{/if}
    <ConsoleFeed
      logPath={logs ? path : undefined}
      {active}
      {hasActions}
      {feed}
      {connection}
      {prefs}
      {popout}
      {expanded}
      {fullscreen}
      serverLimit={catalog.max_lines}
      running={runtime.running}
      clear={() => (feed = { ...feed, rows: [] })}
      resetSize={() => root?.style.removeProperty('height')}
    />
    {#if hasActions}
      <ConsoleActions
        {path}
        {runtime}
        {active}
        {prefs}
        {append}
        actions={catalog.actions}
        disabled={unavailable || !subscribed}
      />
    {/if}
  </section>
{:else if stopReason}
  <div class="notice error" role="alert">{stopReason}</div>
{:else}
  <section class="panel" role="status">Loading console…</section>
{/if}

<style>
  .console {
    display: flex;
    flex-direction: column;
    min-width: 0;
    min-height: min-content;
    height: calc(100dvh - var(--console-top, 0px) - var(--layout-gap));
    border: 1px solid var(--mod-border);
    background: var(--mod-card);
    resize: vertical;
    overflow: auto;
    container-type: inline-size;
    --focus-outline-offset: -3px;
    --console-font: 0.84rem/1.55 ui-monospace, monospace;
  }
  .console.expanded {
    position: fixed;
    inset: 0;
    z-index: 100;
    height: 100dvh !important;
    min-height: 0;
    resize: none;
  }
</style>
