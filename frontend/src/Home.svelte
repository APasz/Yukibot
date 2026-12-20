<script lang="ts">
  import { onMount } from 'svelte';
  import './home.css';
  import AppShell from './lib/AppShell.svelte';
  import HomeNodePanel from './lib/HomeNodePanel.svelte';
  import HomePing from './lib/HomePing.svelte';
  import Icon from './lib/Icon.svelte';
  import { api, requireData } from './lib/api';
  import { watchLive } from './lib/live';
  import { provideRecovery } from './lib/notifications';
  import {
    checkedHomeSnapshot,
    checkedHomeUsage,
    homeOverview,
    type HomeConfiguration,
    type HomeSnapshot,
    type HomeUsage,
    type ProbeSettings,
  } from './lib/home';

  let identity = $state.raw<HomeConfiguration['identity'] | null>(null);
  let snapshot = $state.raw<HomeSnapshot | null>(null);
  let settings = $state.raw<ProbeSettings | null>(null);
  let usage = $state.raw<HomeUsage>({});
  let stopReason = $state<string | null>(null);
  let connected = $state(false);
  const recovery = provideRecovery(() => identity?.user_id ?? null);
  let now = $state(Date.now());
  const overview = $derived(snapshot && homeOverview(snapshot, connected, now));
  const refreshAt = $derived(overview?.refreshAt ?? Infinity);
  const aboveOnTouch = $derived(identity?.tooltip_above_on_touch_device ?? true);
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

  function applySnapshot(value: unknown): void {
    snapshot = checkedHomeSnapshot(value);
    usage = snapshot.usage ?? {};
    now = Date.now();
  }

  onMount(() => {
    const live = watchLive({
      ...recovery.stream('Dashboard'),
      url: streamUrl,
      events: ['snapshot', 'usage'],
      denied: accessDenied,
      async prepare(signal) {
        const data = requireData(await api.GET('/api/home/config', { params: { query }, signal }), {
          403: accessDenied,
          422: 'The dev_api query parameter is invalid.',
        });
        signal.throwIfAborted();
        applySnapshot(data.snapshot);
        settings = {
          probe_interval_ms: data.probe_interval_ms,
          probe_timeout_ms: data.probe_timeout_ms,
        };
        identity = data.identity;
        return data.heartbeat_seconds;
      },
      receive(value, event) {
        if (event === 'usage') usage = checkedHomeUsage(value);
        else applySnapshot(value);
        connected = true;
      },
      onDisconnect() {
        connected = false;
      },
      onStop(message) {
        identity = null;
        snapshot = null;
        usage = {};
        settings = null;
        stopReason = message;
      },
    });
    return live.close;
  });
</script>

<svelte:head><title>Dashboard · Yukibot</title></svelte:head>

<AppShell {identity} pageTitle="Dashboard" currentPage="/mod-web" connectHeader>
  <div class="home-overview">
    {#if stopReason}<div class="notice error" role="alert">{stopReason}</div>
    {:else if !snapshot}<section class="panel" role="status">Loading dashboard…</section>
    {:else if overview && settings}
      <svelte:element
        this={overview.portal ? 'a' : 'div'}
        class="panel home-summary"
        href={overview.portal?.href}
      >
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
        {#if overview.portal}
          <span class="home-portal"
            ><Icon name="server" />{overview.portal.label}
            <span class="home-portal-latency"
              ><Icon name="signal" />
              <HomePing url={connected ? overview.portal.probe_url : null} {settings} />
            </span>
          </span>
        {/if}
      </svelte:element>
      <div class="home-nodes">
        {#each overview.nodes as view (view.node.name)}
          <HomeNodePanel {view} readings={usage[view.node.name]} {settings} {aboveOnTouch} />
        {:else}<section class="panel">No application nodes available.</section>{/each}
      </div>
    {/if}
  </div>
</AppShell>
