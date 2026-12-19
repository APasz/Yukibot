<script lang="ts">
  import { onMount } from 'svelte';
  import './home.css';
  import AppShell from './lib/AppShell.svelte';
  import HomeNodePanel from './lib/HomeNodePanel.svelte';
  import HomePing from './lib/HomePing.svelte';
  import Icon from './lib/Icon.svelte';
  import { api, ApiError, errorMessage, requireData, sessionExpired } from './lib/api';
  import { redirectToSignIn } from './lib/signin';
  import { notificationsFor, retryNotices } from './lib/notifications';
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
  let error = $state<string | null>(null);
  let loading = $state(true);
  let connected = $state(false);
  let canReconnect = $state(true);
  const center = $derived(notificationsFor(identity?.user_id ?? null));
  const notices = retryNotices(() => center, 'home');
  let now = $state(Date.now());
  const overview = $derived(snapshot && homeOverview(snapshot, connected, now));
  const refreshAt = $derived(overview?.refreshAt ?? Infinity);
  const aboveOnTouch = $derived(identity?.tooltip_above_on_touch_device ?? true);
  let alive = false;
  let source: EventSource | null = null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let requests: AbortController | null = null;
  let failures = 0;
  const accessDenied = 'You no longer have access to the dashboard.';
  const retryBaseMs = 2_000;
  const retryMaximumMs = 30_000;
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

  function disconnect(): void {
    clearTimeout(timer);
    source?.close();
    source = null;
    requests?.abort();
    requests = null;
    connected = false;
  }

  function stop(message: string): void {
    canReconnect = false;
    notices.clear('connection');
    disconnect();
    identity = null;
    snapshot = null;
    usage = {};
    settings = null;
    loading = false;
    error = message;
  }

  function signOut(): void {
    stop('Your session has expired.');
    redirectToSignIn();
  }

  function schedule(): void {
    if (!alive || !canReconnect || document.hidden) return;
    const delay = Math.min(retryMaximumMs, retryBaseMs * 2 ** failures);
    if (delay < retryMaximumMs) failures++;
    clearTimeout(timer);
    timer = setTimeout(() => void connect(), delay);
  }

  function applySnapshot(value: unknown): void {
    snapshot = checkedHomeSnapshot(value);
    usage = snapshot.usage ?? {};
    now = Date.now();
  }

  async function connect(): Promise<void> {
    disconnect();
    if (!alive || !canReconnect || document.hidden) return;
    const controller = new AbortController();
    requests = controller;
    try {
      const data = requireData(
        await api.GET('/api/home/config', {
          params: { query },
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)]),
        }),
        { 403: accessDenied, 422: 'The dev_api query parameter is invalid.' },
      );
      if (!alive || controller.signal.aborted) return;
      applySnapshot(data.snapshot);
      settings = {
        probe_interval_ms: data.probe_interval_ms,
        probe_timeout_ms: data.probe_timeout_ms,
      };
      identity = data.identity;
      error = null;
      const heartbeatMs = data.heartbeat_seconds * 1_000;
      const missedHeartbeatLimit = 3;
      const stream = new EventSource(streamUrl);
      source = stream;
      const failed = (message: string): void => {
        if (source !== stream) return;
        disconnect();
        notices.show('connection', message, connect, { title: 'Dashboard' });
        schedule();
      };
      const disconnected = (): void => failed('Live updates paused. Showing cached data.');
      const watchStream = (): void => {
        if (source !== stream) return;
        clearTimeout(timer);
        // EventSource may stay open indefinitely when a proxy stops forwarding data.
        timer = setTimeout(disconnected, heartbeatMs * missedHeartbeatLimit);
      };
      watchStream();
      stream.addEventListener('heartbeat', watchStream);
      const receive = (event: MessageEvent<string>): void => {
        if (source !== stream) return;
        try {
          const value: unknown = JSON.parse(event.data);
          if (event.type === 'usage') usage = checkedHomeUsage(value);
          else applySnapshot(value);
        } catch (cause) {
          failed(errorMessage(cause));
          return;
        }
        watchStream();
        connected = true;
        failures = 0;
        notices.clear('connection');
      };
      stream.addEventListener('snapshot', receive);
      stream.addEventListener('usage', receive);
      stream.addEventListener('signed-out', () => {
        if (source === stream) signOut();
      });
      stream.addEventListener('forbidden', () => {
        if (source === stream) stop(accessDenied);
      });
      stream.onerror = disconnected;
    } catch (cause) {
      if (!alive || controller.signal.aborted) return;
      if (sessionExpired(cause)) return signOut();
      if (cause instanceof ApiError && (cause.status === 403 || cause.status === 422)) {
        return stop(cause.message);
      }
      if (identity)
        notices.show('connection', errorMessage(cause), connect, { title: 'Dashboard' });
      else error = errorMessage(cause);
      schedule();
    } finally {
      if (requests === controller) requests = null;
      if (alive && !controller.signal.aborted) loading = false;
    }
  }

  onMount(() => {
    alive = true;
    const visibility = (): void => {
      if (document.hidden) disconnect();
      else void connect();
    };
    document.addEventListener('visibilitychange', visibility);
    void connect();
    return () => {
      alive = false;
      disconnect();
      document.removeEventListener('visibilitychange', visibility);
    };
  });
</script>

<svelte:head><title>Dashboard · Yukibot</title></svelte:head>

<AppShell {identity} pageTitle="Dashboard" currentPage="/mod-web" connectHeader>
  <div class="home-overview">
    {#if error}<div class="notice error" role="alert">
        {error}
        {#if canReconnect}<button onclick={() => void connect()}>Retry</button>{/if}
      </div>{/if}
    {#if loading && !snapshot}<section class="panel" role="status">Loading dashboard…</section>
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
