<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import aboutIllustration from '../../resources/artwork/cats/pages/about.svg?url';
  import type { components } from './generated/api';
  import { signInHref } from './lib/signin';
  import AppShell from './lib/AppShell.svelte';
  import AppIcon from './lib/AppIcon.svelte';
  import Icon from './lib/Icon.svelte';
  import { api, errorMessage, requireData } from './lib/api';
  import { notificationsFor, retryNotices } from './lib/notifications';
  import type { AboutPreview } from './lib/notice-previews';

  let { preview: initialPreview }: { preview?: AboutPreview } = $props();
  const preview = untrack(() => initialPreview);
  let configuration = $state.raw<components['schemas']['AboutConfiguration'] | null>(
    preview?.configuration ?? null,
  );
  let loading = $state(!preview);
  const notifications = $derived(notificationsFor(configuration?.identity?.user_id ?? null));
  const feedback = retryNotices(() => notifications, 'about');

  async function load(): Promise<void> {
    loading = true;
    try {
      configuration = requireData(
        await api.GET('/api/about/config', { signal: AbortSignal.timeout(15_000) }),
      );
      feedback.clear('config');
    } catch (cause) {
      feedback.show('config', errorMessage(cause), load, {
        title: 'About information unavailable',
      });
    } finally {
      loading = false;
    }
  }

  onMount(() => {
    if (preview?.error)
      feedback.show('config', preview.error, load, { title: 'About information unavailable' });
    if (!preview) void load();
  });
</script>

<svelte:head><title>About · Yukibot</title></svelte:head>

<AppShell
  identity={configuration?.identity ?? null}
  notificationCenter={notifications}
  deployment={configuration?.deployment ?? null}
  currentPage="/auth/about"
  pageTitle="About"
  signInHref={configuration && !configuration.identity ? signInHref('/auth/about') : undefined}
>
  <div class="about-page">
    <div class="about-overview">
      <section class="panel panel-stack" aria-labelledby="about-purpose">
        <div class="panel-heading"><h2 id="about-purpose">What Yukibot does</h2></div>
        <p class="about-description">
          A Discord bot and web dashboard for managing dedicated game servers.
        </p>
        <dl class="about-capabilities">
          <div>
            <dt>Live operations</dt>
            <dd>Track status, control servers, and relay chat.</dd>
          </div>
          <div>
            <dt>Server upkeep</dt>
            <dd>Manage updates, mods, configurations, and saves.</dd>
          </div>
          <div>
            <dt>Game tools</dt>
            <dd>Use game-specific tools. Features vary by game and server.</dd>
          </div>
        </dl>
      </section>
      <img class="about-mascot" src={aboutIllustration} alt="" width="280" height="280" />
    </div>

    <section class="panel panel-stack" aria-labelledby="about-applications" aria-busy={loading}>
      <div class="panel-heading"><h2 id="about-applications">Supported applications</h2></div>
      {#if configuration}
        <ul class="about-apps">
          {#each configuration.supported_apps as app (`${app.scope}:${app.install_profile}`)}
            <li class="badge">
              <AppIcon scope={app.scope} profile={app.install_profile} size="fill" /><span
                class="about-app-label">{app.label}</span
              >
            </li>
          {/each}
        </ul>
      {:else if loading}
        <p class="muted" role="status">Loading applications and deployment…</p>
      {/if}
    </section>

    <div class="about-details">
      <section class="panel panel-stack" aria-labelledby="about-architecture">
        <div class="panel-heading"><h2 id="about-architecture">How it fits together</h2></div>
        <p class="about-description">
          This portal brings the Discord bots’ nodes into a shared dashboard. Discord handles
          sign-in; account permissions control what each person can view or change.
        </p>
      </section>
      <section class="panel panel-stack" aria-labelledby="about-project">
        <div class="panel-heading">
          <h2 id="about-project">Project</h2>
          {#if configuration}
            <div class="panel-actions action-group">
              <a href={configuration.repository_url} target="_blank" rel="noopener"
                ><Icon name="branch" />GitHub</a
              >
            </div>
          {/if}
        </div>
        <p class="about-description">
          This project was started by NaiTechie, also known as AiviA, and completed by APasz.
        </p>
      </section>
    </div>
  </div>
</AppShell>

<style>
  .about-page,
  .about-overview,
  .about-details {
    display: grid;
    gap: var(--layout-gap);
    min-width: 0;
    align-content: start;
  }
  .about-page {
    --panel-padding: 12px;
    padding-bottom: 12px;
  }
  .about-overview,
  .about-details {
    grid-template-columns: minmax(0, 1.4fr) minmax(0, 1fr);
    align-items: start;
  }
  .about-overview {
    align-items: center;
  }
  .about-mascot {
    justify-self: center;
    width: clamp(240px, 24vw, 320px);
    max-width: 100%;
    height: auto;
  }
  .about-description {
    color: var(--mod-muted);
    font-size: 0.85rem;
    line-height: 1.5;
  }
  .about-capabilities {
    display: block;
    margin: 0;
    font-size: 0.8rem;
  }
  .about-capabilities > div {
    display: grid;
    grid-template-columns: 8rem minmax(0, 1fr);
    gap: 8px;
    padding: 10px 0;
    border-top: 1px solid var(--mod-border);
  }
  .about-capabilities > div:last-child {
    padding-bottom: 0;
  }
  .about-capabilities dt {
    margin: 0;
    color: var(--mod-text);
    font-size: inherit;
    font-weight: 600;
  }
  .about-capabilities dd {
    margin: 0;
    color: var(--mod-muted);
    font-size: inherit;
  }
  .about-apps {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    margin: 0;
    padding: 0;
    list-style: none;
  }
  .about-apps .badge {
    display: inline-grid;
    grid-template-columns: 2rem minmax(0, 1fr);
    min-height: calc(2rem + 2px);
    max-width: 100%;
    padding: 0;
    white-space: normal;
  }
  .about-app-label {
    display: flex;
    align-items: center;
    padding: 4px 8px;
  }
  @media (max-width: 760px) {
    .about-overview,
    .about-details {
      grid-template-columns: minmax(0, 1fr);
    }
    .about-mascot {
      grid-row: 1;
      width: 64px;
    }
    .about-capabilities > div {
      grid-template-columns: minmax(0, 1fr);
      gap: 4px;
    }
  }
</style>
