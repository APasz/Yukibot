<script lang="ts">
  import { onMount } from 'svelte';
  import AppShell from './lib/AppShell.svelte';
  import StatusPage from './lib/StatusPage.svelte';
  import { readStatusDocument } from './lib/page-failure';
  import { monitorRecovery, type RecoveryState } from './lib/status';
  import { signInHref } from './lib/signin';

  const configuration = readStatusDocument(document);
  const page = configuration.page;
  let recovery = $state<RecoveryState>('waiting');

  onMount(() => {
    const lifetime = new AbortController();
    if (page.recovery_url && page.retry_url && !configuration.preview_href) {
      const recoveryUrl = page.recovery_url;
      const retryUrl = page.retry_url;
      void monitorRecovery({
        signal: lifetime.signal,
        check: async (signal) => {
          const response = await fetch(recoveryUrl, {
            signal,
            credentials: 'same-origin',
            cache: 'no-store',
            headers: { Accept: 'application/json' },
          });
          if (response.status === 401) return 'expired';
          if (response.status === 403 || response.status === 404) return 'forbidden';
          if (!response.ok) return 'waiting';
          const result: unknown = await response.json();
          if (
            typeof result !== 'object' ||
            result === null ||
            !('ready' in result) ||
            typeof result.ready !== 'boolean'
          )
            throw new Error('The recovery response is invalid.');
          return result.ready ? 'ready' : 'waiting';
        },
        onstate: (state) => (recovery = state),
        onready: () => window.yukibotBoot?.reopen(retryUrl),
        onexpired: () => window.location.replace(signInHref(retryUrl)),
      });
    }
    return () => lifetime.abort();
  });
</script>

<svelte:head><title>{page.title} · Yukibot</title></svelte:head>
<AppShell identity={configuration.identity ?? null} deployment={configuration.deployment ?? null}>
  <StatusPage
    configuration={page}
    recovery={page.recovery_url ? recovery : undefined}
    preview={Boolean(configuration.preview_href)}
  />
  {#if configuration.preview_href && window.self === window.top}
    <a class="text-button" href={configuration.preview_href}>Back to Dev Previews</a>
  {/if}
</AppShell>
