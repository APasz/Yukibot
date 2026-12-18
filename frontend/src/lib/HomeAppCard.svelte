<script lang="ts" module>
  import type { IconName } from './Icon.svelte';

  const featureIcons: Readonly<Record<string, IconName>> = {
    mods: 'package',
    chat: 'chat',
    map: 'map',
  };
</script>

<script lang="ts">
  import Icon from './Icon.svelte';
  import { featuredCapabilities, shortcutHref, type HomeApp, type HomeCapability } from './home';
  let { app, stale }: { app: HomeApp; stale: boolean } = $props();
  const features = $derived(featuredCapabilities(app));
  function navigate(event: MouseEvent, capability: HomeCapability): void {
    const href = shortcutHref(event, capability);
    if (href !== capability.href) {
      event.preventDefault();
      window.open(href, '_blank', 'noopener');
    }
  }
</script>

{#snippet shortcut(capability: HomeCapability, featured: boolean)}
  <a
    href={capability.href}
    onclick={(event) => navigate(event, capability)}
    title={capability.popout_href ? 'Shift-click opens the chat popout.' : undefined}
  >
    {#if featured}<Icon name={featureIcons[capability.id] ?? 'folder'} />{/if}{capability.label}
  </a>
{/snippet}

<article
  class="home-app"
  data-state={app.state}
  data-stale={stale}
  style:--home-app-color={app.color ?? 'var(--mod-accent)'}
  aria-label={app.title}
>
  <span class="home-state-strip" aria-hidden="true"></span>
  <div class="home-app-main">
    <div class="home-app-identity">
      <div class="home-app-heading">
        <h3><a href={app.href}>{app.title}</a></h3>
        {#if app.player_label != null}<span
            class="home-chip"
            title={app.players.join(', ') || undefined}
            aria-label={`${stale ? 'Last-known players' : 'Players'}: ${app.player_label}`}
            ><Icon name="players" />{app.player_label}</span
          >{/if}
        <span class="home-chip home-runtime" title={app.fault ?? undefined}>
          {stale ? 'Last known: ' : ''}{app.state_label}
        </span>
      </div>
      {#if app.scope || app.join_address}<p class="home-app-meta">
          {#if app.scope_label}<span>{app.scope_label}</span>{/if}
          {#if app.join_address}<span>{app.join_address}</span>{/if}
        </p>{/if}
      {#if app.fault}<p class="home-app-fault">{app.fault}</p>{/if}
      {#if app.api_links.length}<nav
          class="home-api-links"
          aria-label={`${app.title} developer API`}
        >
          <span>API</span>{#each app.api_links as link (link.id)}<a href={link.href}>{link.label}</a
            >{/each}
        </nav>{/if}
    </div>
    {#if features.length}<nav class="home-features" aria-label={`${app.title} features`}>
        {#each features as capability (capability.id)}
          {@render shortcut(capability, true)}
        {/each}
      </nav>{/if}
  </div>
  {#if app.capabilities.length}<nav
      class="home-capabilities"
      aria-label={`${app.title} capabilities`}
    >
      {#each app.capabilities as capability (capability.id)}
        {@render shortcut(capability, false)}
      {/each}
    </nav>{/if}
</article>
