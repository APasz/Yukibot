<script lang="ts">
  import { onMount } from 'svelte';
  import {
    validateUpdateProgress,
    validateWorkspaceSnapshot,
  } from './generated/workspace-validator';
  import AppShell from './lib/AppShell.svelte';
  import StatusPage from './lib/StatusPage.svelte';
  import { api, ApiError, validatedData } from './lib/api';
  import { watchLive } from './lib/live';
  import { provideRecovery } from './lib/notifications';
  import { failurePage, type PageFailure } from './lib/page-failure';
  import { appSegments } from './lib/pages';
  import { validationMessages, workspacePath, workspaceEvents } from './lib/workspace/api';
  import type { Configuration, WorkspaceSnapshot } from './lib/workspace/model';
  import { loadArtwork, preloadWorkspace } from './lib/workspace/sections';
  import MapTab from './map/MapTab.svelte';
  import ConsoleTab from './lib/workspace/ConsoleTab.svelte';
  import WorkspaceShell from './WorkspaceShell.svelte';
  import DeferredPanel from './lib/workspace/DeferredPanel.svelte';

  const requested = new URLSearchParams(location.search).get('popout');
  const popout = requested === 'console' || requested === 'map' ? requested : null;
  const popoutLabel = popout === 'map' ? 'Map' : 'Console';
  const segments = appSegments(location.pathname);
  if (!segments || segments.page === 'chat') throw new Error('The app address is invalid.');
  const artwork = segments.page === 'artwork';
  const path = { node_name: segments.node_name, app_name: segments.app_name };
  let config = $state.raw<Configuration>();
  let snapshot = $state.raw<WorkspaceSnapshot>();
  // Each full snapshot supersedes progress events from the previous state.
  let progress = $derived(snapshot?.update);
  let connected = $state(false);
  let failure = $state.raw<PageFailure>();
  const recovery = provideRecovery(() => config?.identity.user_id ?? null);
  const app = recovery.stream('App');
  const node = recovery.stream(`Node ${path.node_name}`);
  const pageError = $derived(
    failure && !snapshot ? failurePage(failure, path.node_name + ' / ' + path.app_name) : null,
  );

  const waiting = $derived(!snapshot);
  $effect(() => {
    if (!waiting || !config) return;
    const instance = config;
    // Give EventSource a full frame to take a socket before panel imports compete on HTTP/1.
    let frame = requestAnimationFrame(() => {
      frame = requestAnimationFrame(() => preloadWorkspace(instance, artwork ? 'artwork' : popout));
    });
    return () => cancelAnimationFrame(frame);
  });

  onMount(() => {
    const url = workspaceEvents(path);
    url.searchParams.set('progress_events', 'true');
    const live = watchLive({
      url,
      events: ['snapshot', 'progress'],
      denied: 'Your access to this app has changed. Reload to check access.',
      async prepare(signal) {
        const data = validatedData(
          await api.GET(`${workspacePath}/config`, { params: { path }, signal }),
          validationMessages,
        );
        signal.throwIfAborted();
        if (artwork && !data.artwork) throw new ApiError(403, 'Artwork requires Admin access.');
        if (!artwork && popout && !data.tabs.some((tab) => tab.id === popout))
          throw new ApiError(403, `${popoutLabel} is unavailable for this app.`);
        if (config?.identity.user_id !== data.identity.user_id) snapshot = undefined;
        config = data;
        return data.heartbeat_seconds;
      },
      receive(value, event) {
        if (event === 'progress') {
          if (!connected || !snapshot || !validateUpdateProgress(value))
            throw new Error('Invalid app update progress.');
          progress = value;
          return;
        }
        if (!validateWorkspaceSnapshot(value)) throw new Error('Invalid app status update.');
        snapshot = value;
        if (value.node_down)
          node.onFailure('Node unavailable. Waiting to reconnect…', live.refresh);
        else node.onClearFailure();
        connected = true;
        failure = undefined;
      },
      onDisconnect() {
        connected = false;
      },
      onFailure(message, retry, status) {
        if (snapshot) app.onFailure(message, retry, status);
        else failure = { message, status, retrying: true };
      },
      onClearFailure: app.onClearFailure,
      onStop(message, status) {
        node.onClearFailure();
        snapshot = undefined;
        config = undefined;
        failure = { message, status, retrying: false };
      },
    });
    return live.close;
  });
</script>

<svelte:head>
  <title>{artwork ? 'Artwork · ' : ''}{pageError?.title ?? config?.title ?? 'App'} · Yukibot</title>
</svelte:head>

<AppShell
  identity={config?.identity ?? null}
  pageTitle={pageError
    ? undefined
    : artwork
      ? 'Artwork'
      : popout
        ? (config?.title ?? popoutLabel)
        : 'App'}
  currentPage={location.pathname}
>
  {#if pageError}
    <StatusPage configuration={pageError} recovery={failure?.retrying ? 'waiting' : undefined} />
  {:else if config && snapshot}
    {#key config.identity.user_id}
      {#if artwork}
        {@const instance = config}
        {@const live = snapshot}
        <DeferredPanel active label="Artwork" load={loadArtwork}>
          {#snippet children(Artwork)}
            <Artwork
              {path}
              config={instance}
              runtime={live.runtime}
              unavailable={!connected || live.node_down}
            />
          {/snippet}
        </DeferredPanel>
      {:else if popout === 'map'}
        <MapTab
          {path}
          unavailable={snapshot.node_down || !connected}
          userId={config.identity.user_id}
          active
          popout
        />
      {:else if popout === 'console'}
        <ConsoleTab
          {path}
          runtime={snapshot.runtime}
          unavailable={snapshot.node_down || !connected}
          logs={config.logs}
          userId={config.identity.user_id}
          active
          popout
        />
      {:else}
        <WorkspaceShell
          initial={config}
          runtime={snapshot.runtime}
          nodeDown={snapshot.node_down}
          {progress}
          {path}
          {connected}
        />
      {/if}
    {/key}
  {:else}
    <section class="panel" role="status">Loading app…</section>
  {/if}
</AppShell>
