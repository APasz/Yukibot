<script lang="ts">
  import { onMount } from 'svelte';
  import { validateWorkspaceSnapshot } from './generated/workspace-validator';
  import AppShell from './lib/AppShell.svelte';
  import StatusPage from './lib/StatusPage.svelte';
  import { api, ApiError, validatedData } from './lib/api';
  import { watchLive } from './lib/live';
  import { provideRecovery } from './lib/notifications';
  import { failurePage, type PageFailure } from './lib/page-failure';
  import { appSegments } from './lib/pages';
  import { validationMessages, workspacePath, workspaceEvents } from './lib/workspace/api';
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
  let failure = $state.raw<PageFailure>();
  const recovery = provideRecovery(() => config?.identity.user_id ?? null);
  const app = recovery.stream('App');
  const node = recovery.stream(`Node ${path.node_name}`);
  const pageError = $derived(
    failure && !snapshot ? failurePage(failure, path.node_name + ' / ' + path.app_name) : null,
  );

  onMount(() => {
    const live = watchLive({
      url: workspaceEvents(path),
      denied: 'Your access to this app has changed. Reload to check access.',
      async prepare(signal) {
        const data = validatedData(
          await api.GET(`${workspacePath}/config`, { params: { path }, signal }),
          validationMessages,
        );
        signal.throwIfAborted();
        if (popout && !data.tabs.some((tab) => tab.id === 'console'))
          throw new ApiError(403, 'Console is unavailable for this app.');
        if (config?.identity.user_id !== data.identity.user_id) snapshot = undefined;
        config = data;
        return data.heartbeat_seconds;
      },
      receive(value) {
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
        if (snapshot) app.onFailure(message, retry);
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

<svelte:head><title>{pageError?.title ?? config?.title ?? 'App'} · Yukibot</title></svelte:head>

<AppShell
  identity={config?.identity ?? null}
  pageTitle={pageError ? undefined : popout ? (config?.title ?? 'Console') : 'App'}
  connectHeader={!popout || !!pageError}
  currentPage={location.pathname}
>
  {#if pageError}
    <StatusPage configuration={pageError} recovery={failure?.retrying ? 'waiting' : undefined} />
  {:else if config && snapshot}
    {#key config.identity.user_id}
      {#if popout}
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
        <WorkspaceShell initial={config} {snapshot} {path} {connected} />
      {/if}
    {/key}
  {:else}
    <section class="panel" role="status">Loading app…</section>
  {/if}
</AppShell>
