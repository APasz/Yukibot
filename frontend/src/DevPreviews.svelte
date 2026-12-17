<script lang="ts">
  import { onMount } from 'svelte';
  import type { components } from './generated/api';
  import AppShell from './lib/AppShell.svelte';
  import Icon from './lib/Icon.svelte';
  import PreviewFrame from './lib/PreviewFrame.svelte';
  import { api, errorMessage, requireData } from './lib/api';
  import { INLINE_PREVIEWS_PATH } from './lib/pages';
  import { notificationsFor, retryNotices } from './lib/notifications';

  let configuration = $state.raw<components['schemas']['DevPreviewConfiguration'] | null>(null);
  let selectedUrl = $state('');
  let phone = $state(false);
  let loading = $state(false);
  const notifications = notificationsFor(null);
  const feedback = retryNotices(() => notifications, 'dev-previews');
  const selected = $derived(configuration?.errors.find((preview) => preview.url === selectedUrl));

  async function load(): Promise<void> {
    loading = true;
    try {
      configuration = requireData(
        await api.GET('/api/dev/previews', { signal: AbortSignal.timeout(15000) }),
      );
      const requested = new URLSearchParams(window.location.search).get('error');
      const initial = requested
        ? configuration.errors.find((preview) => preview.url.endsWith(`/${requested}`))
        : configuration.errors[0];
      if (!initial) throw new Error('The requested error preview is not configured.');
      selectedUrl = initial.url;
      feedback.clear('config');
    } catch (cause) {
      feedback.show('config', errorMessage(cause), load, { title: 'Previews unavailable' });
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    if (!selected) return;
    const url = new URL(window.location.href);
    url.searchParams.set('error', selected.url.split('/').pop() ?? '');
    window.history.replaceState(null, '', url);
  });
  onMount(() => {
    void load();
  });
</script>

<svelte:head><title>Dev Previews · Yukibot</title></svelte:head>
<AppShell identity={null} notificationCenter={notifications}>
  <header class="page-hero">
    <h1>Dev Previews</h1>
    <p class="hero-description">Inspect notices and error states with sample data.</p>
  </header>
  <div class="preview-links">
    <a
      class="panel preview-link"
      href={configuration?.inline_previews_href ?? INLINE_PREVIEWS_PATH}
    >
      <Icon name="activity" />
      <div>
        <h2>Page notices</h2>
        <p class="muted">Inspect inline notices and converted toasts in their actual layouts.</p>
      </div>
      <Icon name="arrow-right" />
    </a>
    {#if configuration}
      <a class="panel preview-link" href={configuration.toast_previews_href}>
        <Icon name="alert" />
        <div>
          <h2>Toast previews</h2>
          <p class="muted">Try Svelte messages, operations, actions, queues, and history.</p>
        </div>
        <Icon name="arrow-right" />
      </a>
    {/if}
  </div>
  <section class="error-previews" aria-labelledby="error-previews-title">
    <div class="section-heading">
      <h2 id="error-previews-title">Error pages</h2>
      {#if configuration}<span class="badge">{configuration.errors.length} scenarios</span>{/if}
    </div>
    {#if configuration && selected}
      <div class="error-controls">
        <label
          >Scenario<select bind:value={selectedUrl}
            >{#each configuration.errors as preview}<option value={preview.url}
                >{preview.label}</option
              >{/each}</select
          ></label
        >
        <label class="check-label"
          ><input type="checkbox" bind:checked={phone} />Phone viewport</label
        >
        <a class="text-button" href={selected.url} target="_blank" rel="noopener"
          >Open page<Icon name="expand" /></a
        >
      </div>
      <PreviewFrame
        title={`${selected.label} error preview`}
        src={`${selected.url}?frame=1`}
        {phone}
      />
    {:else if loading}<p class="muted" role="status">Loading error previews…</p>{/if}
  </section>
  <a class="text-button" href="/auth/signin">Back to Sign-in</a>
</AppShell>

<style>
  .preview-links {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: var(--layout-gap);
  }
  .preview-link {
    display: flex;
    align-items: center;
    gap: 16px;
  }
  .preview-link > div {
    flex: 1;
    min-width: 0;
  }
  .preview-link h2 {
    margin-bottom: 6px;
  }
  .preview-link:hover {
    border-color: var(--mod-accent-border);
  }
  .error-previews {
    display: grid;
    gap: 16px;
  }
  .error-controls {
    display: flex;
    align-items: end;
    gap: 20px;
    flex-wrap: wrap;
  }
  .error-controls > label:first-child {
    flex: 1;
    min-width: 180px;
  }
  .error-controls > .check-label {
    min-height: var(--control-height);
  }
  .error-controls > a {
    margin-left: auto;
  }
  @media (max-width: 600px) {
    .preview-links {
      grid-template-columns: 1fr;
    }
  }
</style>
