<script lang="ts">
  import type { HomeNode, ProbeSettings } from './home';
  import { measureProbe } from './probes';

  let { url: probeUrl, settings }: { url: HomeNode['probe_url']; settings: ProbeSettings } =
    $props();
  // Snapshot replacement must not restart sampling for an unchanged endpoint.
  const url = $derived(probeUrl ?? null);
  let milliseconds = $state<number | null>(null);

  $effect(() => {
    milliseconds = null;
    if (!url) return;
    const target = { url };
    const { probe_interval_ms, probe_timeout_ms } = settings;
    const controller = new AbortController();
    const timing = { target_id: url, offset_ms: 0, hidden: false, browser_delay_ms: 0 };
    let timer: ReturnType<typeof setTimeout>;

    async function sample(): Promise<void> {
      const reading = await measureProbe(target, timing, probe_timeout_ms, controller.signal);
      if (controller.signal.aborted) return;
      milliseconds = reading?.status === 'ok' ? Math.max(1, Math.round(reading.rtt_ms)) : null;
      timer = setTimeout(sample, probe_interval_ms);
    }

    void sample();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  });
</script>

<span class="home-ping"><span class="sr-only">Browser latency </span>{milliseconds ?? '--'} ms</span
>
