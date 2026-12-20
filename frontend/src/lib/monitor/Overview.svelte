<script lang="ts">
  import { untrack } from 'svelte';
  import Icon from '../Icon.svelte';
  import TooltipControl from '../TooltipControl.svelte';
  import { api } from '../api';
  import { dataSize } from '../metrics';
  import { resource } from '../resource.svelte';
  import {
    appendSample,
    discordStates,
    metrics,
    path,
    percent,
    result,
    type Clock,
    trend,
    metricWarning,
    type ChartOptions,
    type Config,
    type History,
    type Snapshot,
  } from './model';
  import Chart from './Chart.svelte';

  let {
    active,
    clock,
    config,
    snapshot,
    online,
  }: {
    active: boolean;
    clock: Clock;
    config: Config;
    snapshot: Snapshot;
    online: boolean;
  } = $props();
  const data = resource(
    'utilisation history',
    () => active && online,
    async (signal) =>
      result(
        await api.GET('/api/monitor/{node_name}/history', { params: path(config.name), signal }),
      ),
  );
  let chart = $state<ChartOptions>({ hours: 1, hidden: [] });
  let history = $state.raw<History | null>(null);
  const sample = $derived(snapshot.sample);
  const hardware = $derived(snapshot.hardware);
  $effect(() => {
    const initial = data.data;
    if (initial) history = initial;
  });
  $effect(() => {
    const base = data.data;
    if (!active || !base || !sample || !online) return;
    const current = untrack(() => history) ?? base;
    if (
      current === base &&
      (current.samples.at(-1)?.captured_at_epoch_seconds ?? 0) > sample.captured_at_epoch_seconds
    )
      return;
    history = appendSample(current, sample);
  });
  $effect(() => {
    if (!active || !online) return;
    // Reconcile long-lived views with the node's downsampled history.
    const timer = setInterval(data.reload, 60 * 60 * 1000);
    return () => clearInterval(timer);
  });
</script>

<div class="usage-grid">
  {#each metrics as metric}
    {@const value = sample?.[metric.key]}
    {@const change = hardware && history ? trend(history.samples, metric) : null}
    {@const warning = metricWarning(snapshot, config.default_thresholds, metric)}
    <div
      class="usage"
      data-tone={warning?.tone}
      style:--series={metric.color}
      style:--fill={percent(value ?? 0)}
    >
      <div>
        <Icon name={metric.icon} />{metric.label}
        {#if change}<span class="muted" title={'Change over ' + change.minutes + ' minutes'}
            >{change.delta > 0 ? '+' : ''}{change.delta}pp · {change.minutes}m</span
          >{/if}
      </div>
      <div class="warning-slot">
        {#if warning}
          <TooltipControl
            class="metric-warning"
            tooltip={warning.text}
            aboveOnTouch={config.identity.tooltip_above_on_touch_device}
          >
            <Icon name="alert" />
          </TooltipControl>
        {/if}
      </div>
      <strong>{percent(value)}</strong>
      {#if hardware && metric.name === 'ram' && hardware.ram_used_bytes != null && hardware.ram_total_bytes != null}
        <small>{dataSize(hardware.ram_used_bytes)} / {dataSize(hardware.ram_total_bytes)}</small>
      {:else if hardware && metric.name === 'storage' && hardware.storage_free_bytes != null && hardware.storage_total_bytes != null}
        <small
          >{dataSize(hardware.storage_free_bytes)} free / {dataSize(
            hardware.storage_total_bytes,
          )}</small
        >
      {/if}
    </div>
  {/each}
</div>
{#if hardware}
  {#if hardware.portal_latency_ms != null || hardware.discord_state || hardware.discord_latency_ms != null || Object.keys(hardware.scopes).length}
    <div class="signals">
      {#if hardware.portal_latency_ms != null}<span
          data-tone={hardware.high_latency ? 'warning' : undefined}
          >Portal → node <b>{hardware.portal_latency_ms} ms</b></span
        >{/if}
      {#if hardware.discord_state || hardware.discord_latency_ms != null}
        {@const state = hardware.discord_state ? discordStates[hardware.discord_state] : null}
        <span data-tone={state?.tone}
          >Discord <b
            >{state?.label ?? ''}
            {hardware.discord_latency_ms != null ? hardware.discord_latency_ms + ' ms' : ''}</b
          ></span
        >{/if}
      {#each Object.entries(hardware.scopes) as [label, running]}<span
          data-running={running}
          title={running ? 'Running' : 'Installed'}>{label}</span
        >{/each}
    </div>
  {/if}
{/if}
{#if active && history}<Chart bind:chart {history} {clock} />{:else if data.loading}<div
    class="panel muted"
  >
    Loading history…
  </div>{/if}
{#if hardware && hardware.cores.length}
  <details class="panel hardware" open>
    <summary>CPU cores <span>{hardware.cores.length}</span></summary>
    <div class="cores">
      {#each hardware.cores as core, index}
        <div style:--fill={percent(core)}>
          <span>Core {index + 1}</span><strong>{percent(core)}</strong>
        </div>
      {/each}
    </div>
  </details>
{/if}
{#if hardware && hardware.disks.length}
  <details class="panel hardware" open>
    <summary>Storage <span>{hardware.disks.length}</span></summary>
    {#each hardware.disks as disk (disk.mountpoint)}
      <div class="disk" style:--fill={percent(disk.percent)}>
        <strong>{disk.label}</strong><span>{disk.mountpoint}</span>
        <span>{dataSize(disk.free_bytes)} free / {dataSize(disk.total_bytes)}</span>
        <strong>{percent(disk.percent)}</strong>
      </div>
    {/each}
  </details>
{/if}
{#if snapshot.revision || snapshot.version || snapshot.deployed_at}
  <div class="signals">
    <span><Icon name="branch" />Deployment</span>
    {#if snapshot.commit_url}<a
        href={snapshot.commit_url}
        title={snapshot.revision ?? ''}
        target="_blank"
        rel="noopener noreferrer">{snapshot.revision?.slice(0, 7)}</a
      >{/if}
    {#if snapshot.version}<span>{snapshot.version}</span>{/if}
    {#if snapshot.deployed_at}<span>{clock.timestamp(snapshot.deployed_at)}</span>{/if}
  </div>
{/if}

<style>
  .usage-grid,
  .cores {
    display: grid;
    gap: 1px;
    background: var(--mod-border);
    grid-template-columns: repeat(3, minmax(0, 1fr));
    border: 1px solid var(--mod-border);
  }
  .usage,
  .cores > div,
  .disk {
    position: relative;
    background: var(--mod-card);
    padding: 12px 16px 16px;
  }
  .usage:after,
  .cores > div:after,
  .disk:after {
    content: '';
    position: absolute;
    bottom: 0;
    left: 0;
    height: 3px;
    background: var(--series, var(--mod-accent));
    width: var(--fill);
    transition: width var(--mod-motion-medium);
  }
  .usage > div:first-child,
  .signals,
  .signals > * {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 8px;
  }
  .usage > div:first-child {
    padding-right: 24px;
    font-size: 0.85rem;
    font-weight: 700;
  }
  .usage > div:first-child :global(svg) {
    color: var(--series);
  }
  .usage > div:first-child span {
    margin-left: auto;
    font-size: 0.74rem;
  }
  .usage[data-tone='warning'] {
    box-shadow: inset 0 0 0 1px var(--mod-warning);
  }
  .usage[data-tone='negative'] {
    box-shadow: inset 0 0 0 1px var(--mod-negative);
  }
  .warning-slot {
    position: absolute;
    top: 7px;
    right: 8px;
    width: 24px;
    height: 24px;
  }
  .warning-slot :global(.metric-warning) {
    display: grid;
    place-items: center;
    width: 100%;
    height: 100%;
    min-height: 0;
    padding: 0;
    border: 0;
    background: transparent;
    color: var(--mod-warning-text);
    cursor: pointer;
  }
  .usage[data-tone='negative'] .warning-slot :global(.metric-warning) {
    color: var(--mod-negative-text);
  }
  .usage > strong {
    display: inline-block;
    font-size: clamp(1.35rem, 3vw, 2.15rem);
    letter-spacing: -0.03em;
    margin-right: 12px;
  }
  .usage small,
  .signals,
  .hardware span {
    color: var(--mod-muted);
    font-size: 0.79rem;
  }
  .signals {
    gap: 1px;
    border: 1px solid var(--mod-border);
    background: var(--mod-border);
  }
  .signals > * {
    padding: 7px 12px;
    flex: auto;
    background: var(--mod-card);
    min-height: 38px;
  }
  .signals b,
  .signals a {
    color: var(--mod-text);
  }
  .signals a:hover,
  .signals [data-running='true'] {
    color: var(--mod-accent-text);
  }
  .signals [data-tone='negative'] {
    color: var(--mod-negative-text);
    background: var(--mod-negative-dark);
  }
  .signals [data-tone='warning'] {
    color: var(--mod-warning-text);
    background: var(--mod-warning-dark);
  }
  .hardware {
    padding: 0;
  }
  summary {
    font-size: 0.92rem;
    font-weight: 700;
    background: var(--mod-card-2);
    padding: 10px 14px;
    cursor: pointer;
  }
  summary span {
    float: right;
  }
  .cores {
    border: 0;
    border-top: 1px solid var(--mod-border);
    grid-template-columns: repeat(auto-fit, minmax(min(132px, 100%), 1fr));
  }
  .cores > div,
  .disk {
    display: flex;
    gap: 8px;
    align-items: center;
    justify-content: space-between;
    font-size: 0.87rem;
  }
  .disk {
    --series: var(--mod-warning);
    flex-wrap: wrap;
    border-top: 1px solid var(--mod-border);
  }
  .disk span:nth-of-type(1) {
    margin-right: auto;
  }
  @media (max-width: 680px) {
    .usage {
      padding: 9px 8px 12px;
    }
    .usage > div:first-child {
      gap: 4px;
      font-size: 0.75rem;
    }
    .usage > div:first-child span,
    .usage small {
      display: block;
      width: 100%;
      font-size: 0.68rem;
    }
    .usage > strong {
      display: block;
    }
    .disk span:first-of-type {
      width: 100%;
      order: 1;
    }
  }
</style>
