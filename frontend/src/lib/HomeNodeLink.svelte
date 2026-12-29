<script lang="ts">
  import type { Snippet } from 'svelte';
  import HomePing from './HomePing.svelte';
  import Icon from './Icon.svelte';
  import LatencyBars from './LatencyBars.svelte';
  import TooltipControl from './TooltipControl.svelte';
  import type { HomeNodeView, NodeDetail } from './home';
  import { browserPing, formatPing, type ProbeSettings } from './node-status';

  let {
    view,
    settings,
    headingId,
    children,
  }: {
    view: HomeNodeView;
    settings: ProbeSettings;
    headingId?: string;
    children?: Snippet;
  } = $props();

  const node = $derived(view.node);
  const portal = $derived(node.is_portal);
  const online = $derived(view.status === 'online');
  let ping = $state.raw(browserPing(null));
</script>

{#snippet row(detail: NodeDetail)}
  <span class="tooltip-row">
    <span>{detail.label}</span>
    <span class="home-node-reading">
      <strong>{detail.value}</strong>
      {#if 'signal' in detail}
        <LatencyBars signal={detail.signal} />
      {:else if detail.icon}
        <Icon name={detail.icon} />
      {/if}
    </span>
  </span>
{/snippet}

{#snippet status()}
  {#if online}
    <HomePing kind={portal ? 'portal' : 'node'} url={node.probe_url} {settings} bind:ping />
  {:else if !portal}
    {#if view.icon}<Icon name={view.icon} />{/if}
    <span>{view.caption}</span>
  {/if}
{/snippet}

<TooltipControl class={portal ? 'panel home-summary' : 'home-node-title'} href={node.href}>
  {#snippet tooltip()}
    <span class="tooltip-details">
      <span class="tooltip-title" data-availability={view.status}>
        <strong>{node.label}</strong> <span>{view.label}</span>
      </span>
      {#if online}
        {@render row({
          label: portal ? 'Browser to Portal' : 'Browser to node',
          value: formatPing(ping.milliseconds),
          signal: ping,
        })}
      {/if}
      {#each view.details as detail (detail.label)}
        {@render row(detail)}
      {/each}
    </span>
  {/snippet}
  {#if portal}
    {@render children?.()}
    <span class="home-portal" data-tooltip-anchor
      ><Icon name="server" />{node.label} {@render status()}</span
    >
  {:else}
    {#if node.avatar_href}
      <img
        src={node.avatar_href}
        alt=""
        loading="lazy"
        referrerpolicy="no-referrer"
        onload={(event) => event.currentTarget.removeAttribute('hidden')}
        onerror={(event) => event.currentTarget.setAttribute('hidden', '')}
      />
    {/if}
    <span class="home-node-details">
      <span class="home-node-label" id={headingId} style:color={node.color_hex ?? undefined}
        >{node.label}</span
      >
      <span class="home-node-status">{@render status()}</span>
    </span>
  {/if}
</TooltipControl>
