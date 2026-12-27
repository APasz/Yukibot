<script lang="ts">
  import type { HomeNode } from './home';
  import { browserPing, type ProbeSettings } from './node-status';
  import { measureProbe } from './probes';

  let { url: probeUrl, settings }: { url: HomeNode['probe_url']; settings: ProbeSettings } =
    $props();
  // Snapshot replacement must not restart sampling for an unchanged endpoint.
  const url = $derived(probeUrl ?? null);
  let ping = $state.raw(browserPing(null));

  $effect(() => {
    ping = browserPing(null);
    if (!url) return;
    const target = { url };
    const { probe_interval_ms, probe_timeout_ms } = settings;
    const controller = new AbortController();
    const timing = { target_id: url, offset_ms: 0, hidden: false, browser_delay_ms: 0 };
    let timer: ReturnType<typeof setTimeout>;

    async function sample(): Promise<void> {
      const reading = await measureProbe(target, timing, probe_timeout_ms, controller.signal);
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
  <svg
    class="icon"
    viewBox="0 0 24 24"
    stroke={`var(--mod-${ping.tone})`}
    stroke-width="2"
    stroke-linecap="square"
    aria-hidden="true"
  >
    {#each ['M4 20v-3', 'M9 20v-7', 'M14 20V9', 'M19 20V5'] as d, index}
      <path {d} class:inactive={index >= ping.bars} />
    {/each}
    {#if ping.failed}<path d="M3 3 21 21" />{/if}
  </svg>
  <span class="reading">
    {#if ping.milliseconds === null}
      <span class="sr-only">Browser latency {ping.failed ? 'check failed' : 'unavailable'}</span>
      <span aria-hidden="true">-- ms</span>
    {:else}
      <span class="sr-only">Browser latency </span>{ping.milliseconds} ms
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
  .inactive {
    stroke: var(--mod-dim);
    stroke-opacity: 0.6;
  }
  @media (prefers-reduced-motion: no-preference) {
    path {
      transition:
        stroke var(--mod-motion-fast),
        stroke-opacity var(--mod-motion-fast);
    }
  }
</style>
