<script lang="ts">
  import { onMount } from 'svelte';
  import type { components } from './generated/api';
  import AppShell from './lib/AppShell.svelte';
  import Icon, { type IconName } from './lib/Icon.svelte';
  import PreviewFrame from './lib/PreviewFrame.svelte';
  import PreviewHeader from './lib/PreviewHeader.svelte';
  import { api, errorMessage, requireData, sessionExpired } from './lib/api';
  import { notificationsFor, retryNotices } from './lib/notifications';
  import { DEV_PREVIEWS_PATH } from './lib/pages';
  import { redirectToSignIn } from './lib/signin';

  type Configuration = components['schemas']['DevPreviewConfiguration'];
  type Preview = components['schemas']['ErrorPreview'];
  const groups = {
    status: 'Pages and services',
    signin: 'Sign-in',
    frontend: 'Frontend failures',
    http: 'HTTP status codes',
  } satisfies Record<Preview['kind'], string>;
  const requested = new URLSearchParams(window.location.search).get('error');
  const notifications = notificationsFor(null);
  const feedback = retryNotices(() => notifications, 'dev-previews');
  let configuration = $state.raw<Configuration>();
  let selectedUrl = $state('');
  let phone = $state(false);
  let loading = $state(true);
  const selected = $derived(configuration?.errors.find((preview) => preview.url === selectedUrl));

  async function load() {
    loading = true;
    try {
      configuration = requireData(
        await api.GET('/api/dev/previews', { signal: AbortSignal.timeout(15000) }),
      );
      if (requested !== null) {
        const initial = requested
          ? configuration.errors.find((preview) => preview.url.endsWith('/' + requested))
          : configuration.errors[0];
        selectedUrl = initial?.url ?? '';
      }
      feedback.clear('config');
    } catch (cause) {
      if (sessionExpired(cause)) redirectToSignIn();
      else feedback.show('config', errorMessage(cause), load, { title: 'Previews unavailable' });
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

{#snippet tool(href: string, icon: IconName, title: string, description: string)}
  <a class="panel tool" {href} aria-label={title}>
    <span class="symbol"><Icon name={icon} /></span>
    <div>
      <h2>{title}</h2>
      <p class="hero-description">{description}</p>
    </div>
    <Icon name="arrow-right" />
  </a>
{/snippet}

<AppShell identity={null} notificationCenter={notifications}>
  {#if requested === null}
    <PreviewHeader
      hub
      title="Dev Previews"
      description="Test Yukibot with sample data. These tools are available only to root in INDEV."
    />
  {:else}
    <PreviewHeader
      title="Error pages"
      description="Check how the browser handles failed requests, sign-in errors and startup failures."
    />
  {/if}

  {#if loading}
    <p class="muted" role="status">Loading previews…</p>
  {:else if configuration}
    {#if requested === null}
      <nav class="tools" aria-label="Preview tools">
        {@render tool(
          configuration.chat_previews_href,
          'chat',
          'Chat preview',
          'Edit conversations, game events and system notices in a private timeline.',
        )}
        {@render tool(
          configuration.inline_previews_href,
          'monitor',
          'Page notices',
          'View notices in context and switch between desktop and phone layouts.',
        )}
        {@render tool(
          configuration.toast_previews_href,
          'activity',
          'Toast previews',
          'Test notification styles, actions, progress and history.',
        )}
        {@render tool(
          DEV_PREVIEWS_PATH + '?error',
          'alert',
          'Error pages',
          'Explore ' +
            configuration.errors.length +
            ' error scenarios for pages, services, sign-in and the frontend.',
        )}
      </nav>
    {:else}
      <section class="panel controls" aria-label="Error preview">
        <label
          >Scenario
          <select bind:value={selectedUrl}>
            {#if !selected}<option value="" disabled>Choose a scenario</option>{/if}
            {#each Object.entries(groups) as [kind, label]}
              <optgroup {label}>
                {#each configuration.errors.filter((preview) => preview.kind === kind) as preview}
                  <option value={preview.url}>{preview.label}</option>
                {/each}
              </optgroup>
            {/each}
          </select>
        </label>
        <label class="check-label"
          ><input type="checkbox" bind:checked={phone} />Phone viewport</label
        >
        {#if selected}
          <div class="action-group">
            <a href={selected.url} target="_blank" rel="noopener">Open page<Icon name="expand" /></a
            >
          </div>
        {/if}
      </section>
      {#if selected}
        <PreviewFrame
          title={selected.label + ' error preview'}
          src={selected.url + '?frame=1'}
          {phone}
        />
      {:else}
        <p class="notice warning" role="alert">Unknown error preview. Select another scenario.</p>
      {/if}
    {/if}
  {/if}
</AppShell>

<style>
  .tools {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: var(--layout-gap);
  }
  .tool {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr) auto;
    align-items: center;
    gap: 1rem;
    padding: clamp(1rem, 2vw, 1.5rem);
  }
  .symbol {
    display: grid;
    place-items: center;
    align-self: start;
    width: 2.75rem;
    height: 2.75rem;
    background: var(--mod-accent-surface);
    color: var(--mod-accent-text);
  }
  .symbol :global(svg) {
    width: 1.4rem;
    height: 1.4rem;
  }
  .tool:hover,
  .tool:focus-visible {
    background: var(--mod-accent-wash);
    border-color: var(--mod-accent-border);
  }
  .controls {
    display: flex;
    align-items: end;
    gap: 0.75rem;
    flex-wrap: wrap;
  }
  .controls > label:first-child {
    display: grid;
    gap: 0.4rem;
    flex: 1 1 18rem;
    min-width: 0;
    color: var(--mod-muted);
    font-size: 0.8rem;
  }
  .check-label {
    min-height: var(--control-height);
  }
  @media (max-width: 760px) {
    .tools {
      grid-template-columns: minmax(0, 1fr);
    }
    .controls {
      justify-content: space-between;
    }
  }
  @media (max-width: 480px) {
    .tool {
      gap: 0.75rem;
      padding: 0.8rem;
    }
    .symbol {
      width: 2rem;
      height: 2rem;
    }
  }
</style>
