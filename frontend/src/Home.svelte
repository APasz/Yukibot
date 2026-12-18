<script lang="ts">
  import { onMount } from 'svelte';
  import './home.css';
  import AppShell from './lib/AppShell.svelte';
  import HomeAppCard from './lib/HomeAppCard.svelte';
  import Icon from './lib/Icon.svelte';
  import { api, ApiError, errorMessage, requireData, sessionExpired } from './lib/api';
  import { redirectToSignIn } from './lib/signin';
  import { notificationsFor, retryNotices } from './lib/notifications';
  import {
    checkedHomeSnapshot,
    pointTone,
    updatedTime,
    type HomeConfiguration,
    type HomeSnapshot,
  } from './lib/home';

  let identity = $state.raw<HomeConfiguration['identity'] | null>(null);
  let snapshot = $state.raw<HomeSnapshot | null>(null);
  let error = $state<string | null>(null);
  let loading = $state(true);
  let connected = $state(false);
  let canReconnect = $state(true);
  const center = $derived(notificationsFor(identity?.user_id ?? null));
  const notices = retryNotices(() => center, 'home');
  const portal = $derived(snapshot?.nodes.find((node) => node.is_portal));
  const nodes = $derived(snapshot?.nodes.filter((node) => !node.is_portal) ?? []);
  const appCount = $derived(nodes.reduce((total, node) => total + node.apps.length, 0));
  let alive = false;
  let source: EventSource | null = null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let requests: AbortController | null = null;
  let failures = 0;
  const accessDenied = 'You no longer have access to the dashboard.';
  const retryBaseMs = 2_000;
  const retryMaximumMs = 30_000;
  const pointMetrics = [
    { label: 'CPU', key: 'cpu_points', icon: 'speed' },
    { label: 'RAM', key: 'ram_points', icon: 'memory' },
  ] as const;
  const devApi = new URLSearchParams(window.location.search).getAll('dev_api').at(-1);
  const query = { dev_api: devApi };
  const streamUrl = new URL('/api/home/events', window.location.origin);
  if (devApi !== undefined) streamUrl.searchParams.set('dev_api', devApi);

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
      snapshot = checkedHomeSnapshot(data.snapshot);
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
      const disconnected = (): void =>
        failed('Live updates disconnected. Showing the last-known state.');
      const watchStream = (): void => {
        if (source !== stream) return;
        clearTimeout(timer);
        // EventSource may stay open indefinitely when a proxy stops forwarding data.
        timer = setTimeout(disconnected, heartbeatMs * missedHeartbeatLimit);
      };
      watchStream();
      stream.addEventListener('heartbeat', watchStream);
      stream.addEventListener('snapshot', (event: MessageEvent<string>) => {
        if (source !== stream) return;
        try {
          snapshot = checkedHomeSnapshot(JSON.parse(event.data));
        } catch (cause) {
          failed(errorMessage(cause));
          return;
        }
        watchStream();
        connected = true;
        failures = 0;
        notices.clear('connection');
      });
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
    {:else if snapshot}
      <div class="panel home-summary">
        <span>{appCount} {appCount === 1 ? 'application' : 'applications'}</span>
        <span class="muted" role="status">{connected ? 'Live' : 'Last-known state'}</span>
        {#if portal}<a href={portal.href}><Icon name="server" />{portal.label}</a>{/if}
      </div>
      <div class="home-nodes">
        {#each nodes as node (node.name)}
          {@const stale = !connected || node.availability !== 'online'}
          {@const headingId = `home-node-${encodeURIComponent(node.name)}`}
          <section
            class="home-node"
            aria-labelledby={headingId}
            data-availability={node.availability}
          >
            <header class="home-node-heading">
              <div class="home-node-title">
                <h2 id={headingId}>
                  <a href={node.href}>
                    {#if node.avatar_href}<img
                        src={node.avatar_href}
                        alt=""
                        loading="lazy"
                        referrerpolicy="no-referrer"
                        onload={(event) => event.currentTarget.removeAttribute('hidden')}
                        onerror={(event) => event.currentTarget.setAttribute('hidden', '')}
                      />{/if}{node.label}
                  </a>
                </h2>
                <span class="home-node-status"
                  >{!connected
                    ? 'Last known: '
                    : ''}{node.availability}{#if !stale && node.latency_ms != null}
                    · {node.latency_ms} ms{/if}</span
                >
              </div>
              <div class="home-points">
                {#each pointMetrics as metric (metric.key)}
                  {@const points = node[metric.key]}
                  {#if points}<span
                      class="home-point"
                      data-tone={pointTone(points.available, points.capacity)}
                      aria-label={`${metric.label} points: ${points.available} available out of ${points.capacity}`}
                    >
                      <Icon name={metric.icon} /><span>{metric.label}</span>
                      <strong>{points.available}/{points.capacity}</strong><span>pts free</span>
                    </span>{/if}
                {/each}
              </div>
            </header>
            {#if stale && node.updated_at}<p class="home-last-updated">
                Last updated <time datetime={node.updated_at}>{updatedTime(node.updated_at)}</time>
              </p>{/if}
            <div class="home-apps">
              {#each node.apps as app (app.name)}<HomeAppCard {app} {stale} />
              {:else}<div class="panel muted">
                  {node.availability === 'online'
                    ? 'No apps are available on this node.'
                    : node.availability === 'connecting'
                      ? 'Connecting to this node…'
                      : 'This node is offline. No previous app state is available.'}
                </div>{/each}
            </div>
          </section>
        {:else}<section class="panel">No application nodes are available.</section>{/each}
      </div>
    {/if}
  </div>
</AppShell>
