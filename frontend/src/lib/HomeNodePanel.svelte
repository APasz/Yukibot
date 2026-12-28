<script lang="ts" module>
  import type { HomeMetrics, HomeNodeView } from './home';

  const budgets = [
    { label: 'CPU', key: 'cpu_percent', points: 'cpu_points', icon: 'cpu' },
    { label: 'RAM', key: 'ram_percent', points: 'ram_points', icon: 'ram' },
  ] as const;
  const metrics = [...budgets, { label: 'Disk', key: 'storage_percent', icon: 'disk' }] as const;
</script>

<script lang="ts">
  import HomeAppCard from './HomeAppCard.svelte';
  import Icon from './Icon.svelte';
  import HomePing from './HomePing.svelte';
  import LatencyBars from './LatencyBars.svelte';
  import TooltipControl from './TooltipControl.svelte';
  import { pointTone, type ProbeSettings } from './node-status';

  let {
    view,
    readings,
    settings,
  }: {
    view: HomeNodeView;
    readings: HomeMetrics | undefined;
    settings: ProbeSettings;
  } = $props();
  const node = $derived(view.node);
  const name = $derived(node.name);
  const apps = $derived(node.apps);
  const stale = $derived(view.stale);
  const headingId = $derived(`home-node-${encodeURIComponent(name)}`);
  let headingHeight = $state(0);
  const prefix = $derived(stale ? 'Last known · ' : '');
  const runningNames = $derived(view.running.map((app) => app.title).join(', '));
</script>

<section
  class="home-node"
  aria-labelledby={headingId}
  data-availability={view.status}
  style:--home-heading-height={`${headingHeight}px`}
>
  <header class="home-node-heading" bind:offsetHeight={headingHeight}>
    <div class="home-node-bar">
      <h2>
        <TooltipControl class="home-node-title" href={node.href}>
          {#snippet tooltip()}
            <span class="tooltip-details">
              <span class="tooltip-title">
                <strong>{node.label}</strong> <span>{view.label}</span>
              </span>
              {#each view.details as detail (detail.label)}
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
              {/each}
            </span>
          {/snippet}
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
          <span class="home-node-details"
            ><span class="home-node-label" id={headingId} style:color={node.color_hex ?? undefined}
              >{node.label}</span
            >
            <span class="home-node-status">
              {#if view.status === 'online'}
                <HomePing url={node.probe_url} {settings} />
              {:else}
                {#if view.icon}<Icon name={view.icon} />{/if}
                <span>{view.caption}</span>
              {/if}
            </span></span
          >
        </TooltipControl>
      </h2>
      {#if budgets.some(({ points }) => node[points])}
        <div class="home-points">
          {#each budgets as metric (metric.key)}
            {@const points = node[metric.points]}
            {#if points}
              {@const text = `${prefix}${points.available} of ${points.capacity} ${metric.label} points free`}
              <TooltipControl
                class="home-point"
                href={node.href}
                tone={pointTone(points.available, points.capacity)}
                label={`${node.label} · ${text}`}
                tooltip={text}
              >
                <Icon name={metric.icon} /><span>{metric.label}</span>
                <strong>{points.available}/{points.capacity}</strong>
              </TooltipControl>
            {/if}
          {/each}
        </div>
      {/if}
    </div>
    {#if readings || view.running.length}
      <div class="home-stats" data-stale={stale}>
        {#if view.running.length}
          <TooltipControl class="home-running" tooltip={`${prefix}Running · ${runningNames}`}>
            <Icon name="activity" /><span
              >{view.running.length === 1 ? runningNames : `${view.running.length} running`}</span
            >
          </TooltipControl>
        {/if}
        {#if readings}
          <div class="home-usage">
            {#each metrics as metric (metric.key)}
              {@const value = readings[metric.key]}
              {@const text = value == null ? 'Unavailable' : `${value}%`}
              <TooltipControl
                class="home-measure"
                style={`--home-used: ${value ?? 0}%`}
                tooltip={`${prefix}${metric.label} usage · ${text}`}
              >
                <Icon name={metric.icon} />{value == null ? '—' : text}
              </TooltipControl>
            {/each}
          </div>
        {/if}
      </div>
    {/if}
  </header>
  {#each apps as app (app.name)}
    <HomeAppCard {app} node={name} {stale} />
  {:else}
    <p class="home-empty muted">
      {node.availability === 'online'
        ? 'No apps available.'
        : node.availability === 'connecting'
          ? 'Connecting…'
          : 'No cached apps.'}
    </p>
  {/each}
</section>
