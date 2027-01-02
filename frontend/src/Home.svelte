<script lang="ts">
  import { onMount } from 'svelte';
  import './home.css';
  import { portalClock } from './lib/portal-clock';
  import AppShell from './lib/AppShell.svelte';
  import HomeKonami from './lib/HomeKonami.svelte';
  import HomeNodePanel from './lib/HomeNodePanel.svelte';
  import HomeNodeLink from './lib/HomeNodeLink.svelte';
  import Icon from './lib/Icon.svelte';
  import { api, requireData } from './lib/api';
  import { watchLive } from './lib/live';
  import { validateProbeSettings, type ProbeSettings } from './lib/node-status';
  import { provideRecovery } from './lib/notifications';
  import {
    applyHomePatch,
    checkedHomeSnapshot,
    checkedHomeUsage,
    homeOverview,
    type HomeConfiguration,
    type HomeSnapshot,
  } from './lib/home';

  let identity = $state.raw<HomeConfiguration['identity'] | null>(null);
  let snapshot = $state.raw<HomeSnapshot | null>(null);
  let settings = $state.raw<ProbeSettings | null>(null);
  const nodes = $derived(snapshot?.nodes);
  const usage = $derived(snapshot?.usage);
  let stopReason = $state<string | null>(null);
  let connected = $state(false);
  const recovery = provideRecovery(() => identity?.user_id ?? null);
  let now = $state(Date.now());
  const clock = $derived(portalClock(identity?.date_time));
  const overview = $derived(nodes && homeOverview(nodes, connected, now, clock));
  const refreshAt = $derived(overview?.refreshAt ?? Infinity);
  const accessDenied = 'You no longer have access to the dashboard.';
  const devApi = new URLSearchParams(window.location.search).getAll('dev_api').at(-1);
  const query = { dev_api: devApi };
  const streamUrl = new URL('/api/home/events', window.location.origin);
  if (devApi !== undefined) streamUrl.searchParams.set('dev_api', devApi);

  $effect(() => {
    const deadline = refreshAt;
    if (!Number.isFinite(deadline)) return;
    const timeout = setTimeout(() => (now = Math.max(deadline, Date.now())), deadline - Date.now());
    return () => clearTimeout(timeout);
  });

  onMount(() => {
    let heartbeatSeconds: number | undefined;
    function clearConfiguration() {
      heartbeatSeconds = undefined;
      streamUrl.searchParams.delete('resume');
      streamUrl.searchParams.delete('revision');
      identity = null;
      snapshot = null;
      settings = null;
    }
    function setRevision(name: 'resume' | 'revision', revision: string | undefined) {
      if (revision) streamUrl.searchParams.set(name, revision);
      else streamUrl.searchParams.delete(name);
    }
    const live = watchLive({
      ...recovery.stream('Dashboard'),
      url: streamUrl,
      events: ['snapshot', 'patch', 'usage'],
      denied: accessDenied,
      onReconfigure: clearConfiguration,
      async prepare(signal, requireSnapshot) {
        if (heartbeatSeconds !== undefined && !requireSnapshot && navigator.onLine)
          return heartbeatSeconds;
        const data = requireData(await api.GET('/api/home/config', { params: { query }, signal }), {
          403: accessDenied,
          422: 'The dev_api query parameter is invalid.',
        });
        signal.throwIfAborted();
        validateProbeSettings(data);
        snapshot = checkedHomeSnapshot(data.snapshot);
        now = Date.now();
        // The session can change between the configuration read and the very first stream.
        setRevision('resume', data.configuration_revision);
        setRevision('revision', data.snapshot_revision);
        settings = {
          probe_interval_ms: data.probe_interval_ms,
          probe_timeout_ms: data.probe_timeout_ms,
          probe_warmup: data.probe_warmup,
        };
        identity = data.identity;
        heartbeatSeconds = data.configuration_revision ? data.heartbeat_seconds : undefined;
        return data.heartbeat_seconds;
      },
      receive(value, event, lastEventId) {
        if (!snapshot) throw new Error('Missing dashboard configuration.');
        if (event === 'patch' && !connected) throw new Error('Missing initial dashboard update.');
        if (event === 'usage') {
          snapshot = { nodes: snapshot.nodes, usage: checkedHomeUsage(value) };
        } else {
          snapshot =
            event === 'patch' ? applyHomePatch(snapshot, value) : checkedHomeSnapshot(value);
          // Patches invalidate the previous full list, even if EventSource retains its ID.
          setRevision('revision', event === 'snapshot' ? lastEventId : undefined);
          now = Date.now();
        }
        connected = true;
      },
      onDisconnect() {
        connected = false;
      },
      onStop(message) {
        clearConfiguration();
        stopReason = message;
      },
    });
    return live.close;
  });
</script>

<svelte:head><title>Dashboard · Yukibot</title></svelte:head>

<AppShell {identity} pageTitle="Dashboard" currentPage="/mod-web">
  <div class="home-overview">
    {#if stopReason}<div class="notice error" role="alert">{stopReason}</div>
    {:else if !nodes}<section class="panel" role="status">Loading dashboard…</section>
    {:else if overview && settings}
      <HomeKonami />
      {#snippet counts()}
        <span class="home-count"
          ><Icon name="grid" /><strong
            >{overview.total} {overview.total === 1 ? 'app' : 'apps'}</strong
          >
          {#if overview.healthy && overview.running > 0}<span class="muted">·</span
            >{overview.running} running{/if}
        </span>
        {#if !overview.healthy}
          <span role="status">
            {#if !connected}<Icon name="history" />Paused
            {:else if overview.alerts}<Icon name="alert" />{overview.alerts}
              {overview.alerts === 1 ? 'alert' : 'alerts'}
            {:else}<Icon name="spinner" />Connecting{/if}
          </span>
        {/if}
      {/snippet}
      {#if overview.portal}
        <HomeNodeLink view={overview.portal} {settings} children={counts} />
      {:else}
        <div class="panel home-summary">{@render counts()}</div>
      {/if}
      <div class="home-nodes">
        {#each overview.nodes as view (view.node.name)}
          <HomeNodePanel {view} readings={usage?.[view.node.name]} {settings} />
        {:else}<section class="panel">No application nodes available.</section>{/each}
      </div>
    {/if}
  </div>
</AppShell>
