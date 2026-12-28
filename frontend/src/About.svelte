<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import aiviaAvatar from '../../resources/AiviA/avatar.webp?url';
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
  liveTransfers={!preview}
  deployment={configuration?.deployment ?? null}
  currentPage="/auth/about"
  pageTitle="About"
  signInHref={configuration && !configuration.identity ? signInHref('/auth/about') : undefined}
>
  <div class="page-stack">
    <section class="panel panel-stack about-overview" aria-labelledby="about-purpose">
      <div class="panel-heading"><h2 id="about-purpose">What Yukibot does</h2></div>
      <div class="panel-stack">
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
      </div>
      <img class="about-mascot" src={aboutIllustration} alt="" width="280" height="280" />
    </section>

    <section
      class="panel panel-stack flush-panel"
      aria-labelledby="about-applications"
      aria-busy={loading}
    >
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
        <p class="about-description about-credits">
          <img src={aiviaAvatar} alt="" loading="lazy" decoding="async" />
          <span
            >Started by <strong>NaiTechie</strong> (AiviA)<br />Completed by
            <strong>APasz</strong></span
          >
        </p>
      </section>
    </div>
  </div>
</AppShell>

<style>
  .about-details {
    display: grid;
    gap: var(--layout-gap);
    min-width: 0;
    align-content: start;
  }
  .about-details,
  .about-overview {
    grid-template-columns: minmax(0, 1.4fr) minmax(0, 1fr);
    align-items: start;
  }
  .about-overview .panel-heading {
    grid-column: 1 / -1;
  }
  .about-overview > .panel-stack {
    align-self: center;
  }
  .about-mascot {
    place-self: center;
    width: clamp(160px, 16vw, 210px);
    max-width: 100%;
    height: auto;
  }
  .about-description {
    color: var(--mod-muted);
    font-size: 0.85rem;
    line-height: 1.5;
  }
  .about-credits {
    display: flex;
    align-items: center;
    gap: 10px;
  }
  .about-credits img {
    flex: none;
    align-self: end;
    width: clamp(68px, 7vw, 84px);
    aspect-ratio: 1;
    margin-inline-start: calc(-0.5 * var(--panel-padding));
    margin-block-end: calc(-1 * var(--panel-padding));
  }
  .about-credits strong {
    color: var(--mod-text);
    font-weight: 600;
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
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 1px;
    margin: 0;
    padding: 0;
    list-style: none;
  }
  .about-apps .badge {
    display: grid;
    grid-template-columns: var(--control-height) minmax(0, 1fr);
    min-height: var(--control-height);
    border: 0;
    outline: 1px solid var(--mod-border);
    padding: 0;
    white-space: normal;
  }
  .about-app-label {
    display: flex;
    align-items: center;
    padding: 4px 12px;
  }
  .flush-panel > p {
    padding: var(--panel-padding);
  }
  @media (max-width: 760px) {
    .about-overview,
    .about-apps,
    .about-details {
      grid-template-columns: minmax(0, 1fr);
    }
    .about-mascot {
      grid-row: 2;
      width: 64px;
    }
    .about-capabilities > div {
      grid-template-columns: minmax(0, 1fr);
      gap: 4px;
    }
  }
</style>
