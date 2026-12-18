<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import aboutIllustration from '../../resources/svg/web_dash/about.svg?url';
  import type { components } from './generated/api';
  import { signInHref } from './lib/signin';
  import AppShell from './lib/AppShell.svelte';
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

<svelte:head><title>About Yukibot</title></svelte:head>

<AppShell
  identity={configuration?.identity ?? null}
  notificationCenter={notifications}
  deployment={configuration?.deployment ?? null}
  currentPage="/auth/about"
  signInHref={configuration && !configuration.identity ? signInHref('/auth/about') : undefined}
>
  <div class="about-page">
    <div class="about-heading">
      <img src={aboutIllustration} alt="" width="72" height="72" />
      <div>
        <h1>About Yukibot</h1>
        <p>Discord, web, and dedicated game-server operations brought together in one place.</p>
      </div>
      {#if configuration}
        <a class="project-link" href={configuration.repository_url} target="_blank" rel="noopener"
          >GitHub</a
        >
      {/if}
    </div>

    <div class="about-layout">
      <div class="panel about-details">
        <section aria-labelledby="about-purpose">
          <div class="panel-heading"><h2 id="about-purpose">What Yukibot does</h2></div>
          <p>
            Yukibot is a Discord bot and web dashboard for managing dedicated game servers. It
            brings together live status, server controls, updates, mods, configurations, saves, chat
            relay, and game-specific tools. Features vary by game and server.
          </p>
        </section>
        <section aria-labelledby="about-architecture">
          <div class="panel-heading"><h2 id="about-architecture">How it fits together</h2></div>
          <p>
            This portal brings the Discord bots’ nodes into a shared dashboard. Discord handles
            sign-in; account permissions control what each person can view or change.
          </p>
        </section>
        <section aria-labelledby="about-project">
          <div class="panel-heading"><h2 id="about-project">Project</h2></div>
          <p>This project was started by NaiTechie, also known as AiviA, and completed by APasz.</p>
        </section>
      </div>

      <div class="panel about-details" aria-busy={loading}>
        <section aria-labelledby="about-applications">
          <div class="panel-heading"><h2 id="about-applications">Supported applications</h2></div>
          {#if configuration}
            <ul class="about-apps">
              {#each configuration.supported_apps as app}
                <li class="badge">{app}</li>
              {/each}
            </ul>
          {:else if loading}
            <p role="status">Loading applications and deployment…</p>
          {/if}
        </section>
      </div>
    </div>
  </div>
</AppShell>

<style>
  .about-page,
  .about-details {
    display: grid;
    gap: var(--layout-gap);
    align-content: start;
  }
  .about-heading {
    display: flex;
    align-items: center;
    gap: 16px;
  }
  .about-details {
    --panel-heading-space: 0px;
    padding: 0;
    gap: 0;
  }
  .about-heading img {
    flex-shrink: 0;
  }
  .about-heading h1 {
    margin-bottom: 6px;
  }
  .project-link {
    flex-shrink: 0;
    margin-left: auto;
    color: var(--mod-accent-text);
    font-size: 0.8rem;
    font-weight: 700;
  }
  .about-layout {
    display: grid;
    grid-template-columns: minmax(0, 1.4fr) minmax(0, 1fr);
    gap: var(--layout-gap);
    align-items: start;
  }
  section {
    display: grid;
    gap: 8px;
    padding: var(--panel-padding);
  }
  section + section {
    border-top: 1px solid var(--mod-border);
  }
  p {
    color: var(--mod-muted);
    font-size: 0.85rem;
    line-height: 1.65;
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
    white-space: normal;
  }
  @media (max-width: 760px) {
    .about-layout {
      grid-template-columns: minmax(0, 1fr);
    }
    .about-heading {
      flex-wrap: wrap;
      gap: 12px;
    }
    .about-heading > div {
      flex: 1;
      min-width: 180px;
    }
    .about-heading img {
      width: 48px;
      height: 48px;
    }
    .project-link {
      margin-left: 0;
    }
  }
</style>
