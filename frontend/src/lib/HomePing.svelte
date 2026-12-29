<script lang="ts">
  import LatencyBars from './LatencyBars.svelte';
  import type { HomeNode } from './home';
  import { browserPing, formatPing, type ProbeSettings } from './node-status';
  import { measureProbe } from './probes';
  import type { Target } from './types';

  let {
    url: probeUrl,
    kind,
    settings,
    ping = $bindable(browserPing(null)),
  }: {
    url: HomeNode['probe_url'];
    kind: Target['kind'];
    settings: ProbeSettings;
    ping?: ReturnType<typeof browserPing>;
  } = $props();
  // Snapshot replacement must not restart sampling for an unchanged endpoint.
  const url = $derived(probeUrl ?? null);

  $effect(() => {
    ping = browserPing(null);
    if (!url) return;
    const target = { url, kind };
    const mode = settings.probe_warmup ? 'warmup' : 'elapsed';
    const { probe_interval_ms, probe_timeout_ms } = settings;
    const controller = new AbortController();
    const timing = { target_id: url, offset_ms: 0, hidden: false, browser_delay_ms: 0 };
    let timer: ReturnType<typeof setTimeout>;

    async function sample(): Promise<void> {
      const reading = await measureProbe(target, timing, probe_timeout_ms, controller.signal, mode);
      if (controller.signal.aborted) return;
      ping = browserPing(reading);
      timer = setTimeout(sample, probe_interval_ms);
    }

    void sample();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  });
</script>

<span class="home-ping">
  <LatencyBars signal={ping} />
  <span class="reading">
    {#if ping.milliseconds === null}
      <span class="sr-only">Browser latency {ping.failed ? 'check failed' : 'unavailable'}</span>
      <span aria-hidden="true">{formatPing(null)}</span>
    {:else}
      <span class="sr-only">Browser latency </span>{formatPing(ping.milliseconds)}
    {/if}
  </span>
</span>

<style>
  .home-ping {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    color: var(--mod-muted);
  }
  .reading {
    /* Keep headings stable as the reading grows to four digits and a unit. */
    min-inline-size: 7ch;
    white-space: nowrap;
    font-variant-numeric: tabular-nums;
  }
</style>
