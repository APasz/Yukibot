<script lang="ts">
  import { onMount } from 'svelte';
  import type { components } from './generated/api';
  import AppShell from './lib/AppShell.svelte';
  import StatusPage from './lib/StatusPage.svelte';
  import { api, errorMessage, requireData } from './lib/api';
  import { notificationsFor, retryNotices } from './lib/notifications';

  let preview = $state.raw<components['schemas']['ErrorPagePreview'] | null>(null);
  const notifications = notificationsFor(null);
  const feedback = retryNotices(() => notifications, 'error-preview');
  let loading = $state(false);

  async function load(): Promise<void> {
    loading = true;
    try {
      const configuration = requireData(
        await api.GET('/api/dev/previews', { signal: AbortSignal.timeout(15000) }),
      );
      const path = window.location.pathname.replace(/\/+$/, '');
      const selected = configuration.errors.find((entry) => entry.url === path);
      if (!selected) throw new Error('This error preview is not configured.');
      preview = selected;
      feedback.clear('config');
    } catch (cause) {
      feedback.show('config', errorMessage(cause), load, { title: 'Error preview unavailable' });
    } finally {
      loading = false;
    }
  }
  onMount(() => {
    void load();
  });
</script>

<svelte:head><title>{preview?.page.title ?? 'Error preview'} · Yukibot</title></svelte:head>
<AppShell identity={null} notificationCenter={notifications}>
  {#if preview}<StatusPage configuration={preview.page} />{/if}
  {#if loading}<p class="muted" role="status">Loading error preview…</p>{/if}
  <a class="text-button" href="/mod-web/dev/previews">Back to Dev Previews</a>
</AppShell>
