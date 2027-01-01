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
</script>

<script lang="ts">
  import UpdateProgress from './UpdateProgress.svelte';
  import AppIcon from './AppIcon.svelte';
  import { gameLabel } from './app-icons';
  import AppStateStrip from './AppStateStrip.svelte';
  import Icon from './Icon.svelte';
  import PowerControls from './PowerControls.svelte';
  import TooltipControl from './TooltipControl.svelte';
  import { capabilityGroups, shortcutHref, type HomeApp, type HomeCapability } from './home';
  import { sectionInfo } from './workspace/model';
  import { artworkIcon } from './workspace/api';

  let { app, node, stale }: { app: HomeApp; node: string; stale: boolean } = $props();
  const path = $derived({ node_name: node, app_name: app.name });
  const icon = $derived(app.icon && !stale ? artworkIcon(path, app.icon) : undefined);
  const game = $derived(
    app.scope_label && gameLabel(app.scope_label, app.scope, app.minecraft_loader),
  );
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
        {@const section = sectionInfo[capability.id]}
        <a
          href={capability.href}
          onclick={(event) => navigate(event, capability)}
          data-tooltip={capability.popout_href
            ? section.tooltip + '\nShift-click to open only this panel.'
            : section.tooltip}
        >
          <Icon name={section.icon} />{capability.label}
        </a>
      {/each}
    </nav>
  {/if}
{/snippet}

<article
  class="home-app"
  data-state={app.state}
  data-stale={stale}
  style:--app-color={app.color ?? 'var(--mod-accent)'}
  aria-label={app.title}
>
  <AppStateStrip state={app.state} {stale} orientation="vertical" />
  <div class="home-app-main">
    <div class="home-app-identity">
      <span class="home-art">
        <AppIcon
          scope={app.scope}
          profile={app.install_profile}
          software={app.minecraft_loader}
          override={icon}
          size="fill"
          loading="lazy"
        />
        {#if game}<span class="sr-only">{game}</span>{/if}
      </span>
      <TooltipControl
        class="home-runtime"
        href={app.href}
        label={`${app.title} · ${status}`}
        tooltip={status}
      >
        <Icon name={stateIcons[app.state]} />
      </TooltipControl>
      <div class="home-app-heading">
        <h3><a href={app.href} data-tooltip={game ?? undefined}>{app.title}</a></h3>
        <div class="home-app-meta">
          {#if app.player_label != null}
            {@const playerLabel = `${stale ? 'Last-known players' : 'Players'}: ${app.player_label}`}
            <TooltipControl
              class="home-players"
              href={app.href}
              label={`${app.title} · ${playerLabel}`}
              tooltip={app.players.join(', ') || playerLabel}
            >
              <Icon name="players" />{app.player_label}
            </TooltipControl>
          {/if}
        </div>
      </div>
    </div>
    {@render shortcuts(groups.featured, 'features')}
    {#if app.start_stop}
      <PowerControls
        {path}
        title={app.title}
        runtime={app}
        unavailable={stale}
        updating={!!app.update}
        surface="home"
      />
    {/if}
    {@render shortcuts(groups.secondary, 'capabilities')}
  </div>
  {#if app.update && !stale}<UpdateProgress update={app.update} />{/if}
  {#if app.fault}<p class="home-app-fault">{app.fault}</p>{/if}
  {#if app.api_links.length}
    <nav class="home-api-links" aria-label={`${app.title} developer API`}>
      <span>API</span>
      {#each app.api_links as link (link.id)}<a href={link.href}>{link.label}</a>{/each}
    </nav>
  {/if}
</article>
