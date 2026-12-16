<script lang="ts">
  import { onMount } from 'svelte';
  import type { components } from './generated/api';
  import AppShell from './lib/AppShell.svelte';
  import StatusPage from './lib/StatusPage.svelte';
  import { api, errorMessage, requireData } from './lib/api';

  let preview = $state.raw<components['schemas']['ErrorPagePreview'] | null>(null);
  let error = $state<string | null>(null);
  let loading = $state(false);

  async function load(): Promise<void> {
    loading = true;
    error = null;
    try {
      const configuration = requireData(
        await api.GET('/api/dev/previews', { signal: AbortSignal.timeout(15000) }),
      );
      const path = window.location.pathname.replace(/\/+$/, '');
      const selected = configuration.errors.find((entry) => entry.url === path);
      if (!selected) throw new Error('This error preview is not configured.');
      preview = selected;
    } catch (cause) {
      error = errorMessage(cause);
    } finally {
      loading = false;
    }
  }
  onMount(() => {
    void load();
  });
</script>

<svelte:head><title>{preview?.page.title ?? 'Error preview'} · Yukibot</title></svelte:head>
<AppShell identity={null}>
  {#if preview}<StatusPage configuration={preview.page} />{/if}
  {#if error}<div class="notice error" role="alert">
      {error} <button onclick={load} disabled={loading}>Retry</button>
    </div>
  {:else if loading}<p class="muted" role="status">Loading error preview…</p>{/if}
  <a class="text-button" href="/mod-web/dev/previews">Back to Dev Previews</a>
</AppShell>
