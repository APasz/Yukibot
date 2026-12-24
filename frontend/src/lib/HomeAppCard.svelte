<script lang="ts" module>
  import type { IconName } from './Icon.svelte';

  const stateIcons: Record<HomeApp['state'], IconName> = {
    running: 'activity',
    starting: 'chevrons-up',
    stopping: 'chevrons-down',
    stopped: 'stop',
    disabled: 'disabled',
    crashed: 'alert',
  };
  const capabilityIcons = new Map<string, IconName>([
    ['mods', 'package'],
    ['chat', 'chat'],
    ['map', 'map'],
    ['saves', 'folder'],
    ['configs', 'document'],
    ['settings', 'settings'],
    ['update', 'refresh'],
    ['console', 'terminal'],
    ['blueprints', 'layout'],
  ]);
</script>

<script lang="ts">
  import UpdateProgress from './UpdateProgress.svelte';
  import AppIcon from './AppIcon.svelte';
  import Icon from './Icon.svelte';
  import TooltipControl from './TooltipControl.svelte';
  import { capabilityGroups, shortcutHref, type HomeApp, type HomeCapability } from './home';

  let { app, stale, aboveOnTouch }: { app: HomeApp; stale: boolean; aboveOnTouch: boolean } =
    $props();
  const groups = $derived(capabilityGroups(app.capabilities));
  const status = $derived(stale ? `Last known · ${app.state_label}` : app.state_label);

  function navigate(event: MouseEvent, capability: HomeCapability): void {
    const href = shortcutHref(event, capability);
    if (href !== capability.href) {
      event.preventDefault();
      window.open(href, '_blank', 'noopener');
    }
  }
</script>

{#snippet shortcuts(items: HomeCapability[], kind: 'features' | 'capabilities')}
  {#if items.length}
    <nav class={`home-${kind}`} aria-label={`${app.title} ${kind}`}>
      {#each items as capability (capability.id)}
        <a
          href={capability.href}
          onclick={(event) => navigate(event, capability)}
          title={capability.popout_href
            ? `Shift-click opens the ${capability.label.toLowerCase()} popout.`
            : undefined}
        >
          <Icon name={capabilityIcons.get(capability.id) ?? 'folder'} />{capability.label}
        </a>
      {/each}
    </nav>
  {/if}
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
      <span class="home-art">
        <AppIcon scope={app.scope} profile={app.install_profile} size="fill" />
        {#if app.scope_label}<span class="sr-only">{app.scope_label}</span>{/if}
      </span>
      <TooltipControl
        class="home-runtime"
        href={app.href}
        label={`${app.title} · ${status}`}
        tooltip={status}
        {aboveOnTouch}
      >
        <Icon name={stateIcons[app.state]} />
      </TooltipControl>
      <div class="home-app-heading">
        <h3><a href={app.href} title={app.scope_label ?? undefined}>{app.title}</a></h3>
        <div class="home-app-meta">
          {#if app.player_label != null}
            {@const playerLabel = `${stale ? 'Last-known players' : 'Players'}: ${app.player_label}`}
            <TooltipControl
              class="home-players"
              href={app.href}
              label={`${app.title} · ${playerLabel}`}
              tooltip={app.players.join(', ') || playerLabel}
              {aboveOnTouch}
            >
              <Icon name="players" />{app.player_label}
            </TooltipControl>
          {/if}
        </div>
      </div>
    </div>
    {@render shortcuts(groups.featured, 'features')}
  </div>
  {#if app.update && !stale}<UpdateProgress update={app.update} />{/if}
  {#if app.fault}<p class="home-app-fault">{app.fault}</p>{/if}
  {#if app.api_links.length}
    <nav class="home-api-links" aria-label={`${app.title} developer API`}>
      <span>API</span>
      {#each app.api_links as link (link.id)}<a href={link.href}>{link.label}</a>{/each}
    </nav>
  {/if}
  {@render shortcuts(groups.secondary, 'capabilities')}
</article>
