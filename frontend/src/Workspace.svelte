<script lang="ts">
  import { onMount } from 'svelte';
  import { validateWorkspaceSnapshot } from './generated/workspace-validator';
  import AppShell from './lib/AppShell.svelte';
  import { api, validatedData } from './lib/api';
  import { watchLive } from './lib/live';
  import { appSegments } from './lib/pages';
  import { workspacePath, workspaceEvents } from './lib/workspace/api';
  import type { Configuration, WorkspaceSnapshot } from './lib/workspace/model';
  import Console from './lib/workspace/Console.svelte';
  import WorkspaceShell from './WorkspaceShell.svelte';

  const popout = new URLSearchParams(location.search).get('popout') === 'console';
  const segments = appSegments(location.pathname);
  if (segments?.page !== 'workspace') throw new Error('The app address is invalid.');
  const path = { node_name: segments.node_name, app_name: segments.app_name };
  let config = $state.raw<Configuration>();
  let snapshot = $state.raw<WorkspaceSnapshot>();
  let connected = $state(false);
  let error = $state('');
  let live: ReturnType<typeof watchLive>;

  onMount(() => {
    live = watchLive({
      url: workspaceEvents(path),
      denied: 'Your access to this app has changed. Reload to check access.',
      async prepare(signal) {
        const data = validatedData(
          await api.GET(`${workspacePath}/config`, { params: { path }, signal }),
          {},
        );
        signal.throwIfAborted();
        if (config?.identity.user_id !== data.identity.user_id) snapshot = undefined;
        config = data;
        return data.heartbeat_seconds;
      },
      receive(value) {
        if (!validateWorkspaceSnapshot(value)) throw new Error('Invalid app status update.');
        snapshot = value;
        connected = true;
        error = '';
      },
      onDisconnect() {
        connected = false;
      },
      onFailure(message) {
        error = message;
      },
      onStop(message) {
        snapshot = undefined;
        config = undefined;
        error = message;
      },
    });
    return live.close;
  });
</script>

<svelte:head><title>{config?.title ?? 'App'} · Yukibot</title></svelte:head>

<AppShell
  identity={config?.identity ?? null}
  pageTitle={popout ? (config?.title ?? 'Console') : 'App'}
  currentPage={location.pathname}
>
  {#if error}
    <div class="notice error" role="alert">
      {error}
      {#if config}<button onclick={() => live.retry()}>Retry</button>
      {:else}<button onclick={() => location.reload()}>Reload</button>{/if}
    </div>
  {/if}
  {#if config && snapshot}
    {#key config.identity.user_id}
      {#if popout}
        {#if config.tabs.some((tab) => tab.id === 'console')}
          <Console
            {path}
            runtime={snapshot.runtime}
            unavailable={snapshot.node_down || !connected}
            logs={config.logs}
            userId={config.identity.user_id}
            active
            popout
          />
        {:else}
          <p class="notice error" role="alert">Console is unavailable for this app.</p>
        {/if}
      {:else}
        <WorkspaceShell initial={config} {snapshot} {path} {connected} />
      {/if}
    {/key}
  {:else if !error}
    <section class="panel" role="status">Loading app…</section>
  {/if}
</AppShell>
