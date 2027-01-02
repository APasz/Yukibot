<script lang="ts">
  import { usePortalClock } from './portal-clock';
  import type { RecordingPlot } from './chart';
  import Slider from './Slider.svelte';
  import { probeLatency, sampleTime } from './metrics';
  import { browserTrace, sampleLayer } from './timeline';

  const clock = usePortalClock();
  let {
    recordings,
    offset,
    onseek,
  }: {
    recordings: (RecordingPlot & { label: string })[];
    offset: number | null;
    onseek: (offset: number | null) => void;
  } = $props();
  let width = $state(1000);
  let pinned = $state(false);
  let showPortal = $state(true);
  const chartWidth = $derived(Math.max(240, width));
  const chartHeight = $derived(chartWidth < 600 ? 220 : 260);
  const left = 42;
  const right = $derived(chartWidth - 40);
  const top = 30;
  const bottom = $derived(chartHeight - 36);
  const start = $derived(Math.min(...recordings.map(({ recording }) => recording.started_at_ms)));
  const end = $derived(
    Math.max(
      start + 1000,
      ...recordings.map(({ recording }) => recording.started_at_ms + recording.duration_ms),
    ),
  );
  const series = $derived(
    recordings.flatMap(({ label, recording, series }) =>
      series.map((item) => ({
        ...item,
        recording,
        label: recordings.length > 1 ? `${label} · ${item.target.label}` : item.target.label,
      })),
    ),
  );
  const hasPortal = $derived(
    series.some((item) => item.portal.some((sample) => sample.latency_ms != null)),
  );
  const ceiling = $derived.by(() => {
    let maximum = 100;
    for (const item of series) {
      for (const probe of item.probes) {
        if (probe.status === 'ok') maximum = Math.max(maximum, probeLatency(probe));
      }
      if (showPortal) {
        for (const sample of item.portal) maximum = Math.max(maximum, sample.latency_ms ?? 0);
      }
    }
    return maximum * 1.15;
  });
  const markers = $derived.by(() => {
    const seen = new Set<string>();
    return series.flatMap((item) => {
      if (seen.has(item.recording.id)) return [];
      seen.add(item.recording.id);
      return item.recording.markers.map((marker) => ({
        timestamp: item.recording.started_at_ms + marker.offset_ms,
        label: marker.label,
        colour: item.colour,
      }));
    });
  });
  const timestamp = $derived(
    offset === null ? null : (recordings[0]?.recording.started_at_ms ?? start) + offset,
  );
  const cursor = $derived(timestamp === null ? null : (timestamp - start) / (end - start));
  $effect(() => {
    if (cursor === null) pinned = false;
    // Removing or replacing a comparison can leave the cursor outside the chart.
    else if (cursor < 0 || cursor > 1) reset();
  });
  const scale = { min: 0, max: 1000, step: 1 };
  const reading = $derived(timestamp === null ? null : sampleTime(timestamp, clock()));
  const fractions = $derived(chartWidth < 600 ? [0, 0.5, 1] : [0, 0.25, 0.5, 0.75, 1]);
  const x = (timestamp: number) => left + ((timestamp - start) / (end - start)) * (right - left);
  const loads = $derived(
    recordings.flatMap(({ recording }) =>
      (recording.bandwidth_tests ?? []).flatMap((item) =>
        item.test.phases
          .filter((phase) => phase.phase !== 'idle')
          .map((phase) => ({
            start: recording.started_at_ms + item.offset_ms + phase.offset_ms,
            end: recording.started_at_ms + item.offset_ms + phase.end_ms,
            label: `${item.test.target.label} · ${phase.phase} test`,
          })),
      ),
    ),
  );
  const y = (rtt: number) => bottom - (rtt / ceiling) * (bottom - top);

  function seek(event: PointerEvent): void {
    const bounds =
      event.currentTarget instanceof SVGElement
        ? event.currentTarget.getBoundingClientRect()
        : null;
    if (!bounds || bounds.width === 0) return;
    const fraction = Math.max(
      0,
      Math.min(
        1,
        (((event.clientX - bounds.left) * chartWidth) / bounds.width - left) / (right - left),
      ),
    );
    inspect(fraction);
  }

  function inspect(fraction: number): void {
    onseek(start + fraction * (end - start) - (recordings[0]?.recording.started_at_ms ?? start));
  }

  function reset(): void {
    pinned = false;
    onseek(null);
  }

  const ticks = $derived(
    [0, 1, 2, 3, 4].map((index) => ({
      value: (index / 4) * ceiling,
      position: y((index / 4) * ceiling),
    })),
  );
</script>

<div class="timeline-wrap">
  <div class="chart-legend">
    {#each series as item}<span><i style={`background:${item.colour}`}></i>{item.label}</span
      >{/each}
    <span><i class="failure-key"></i>Failed request</span>
    <span><i class="delay-key"></i>Browser delay</span>
    {#if hasPortal}
      <label class="portal-key">
        <input type="checkbox" bind:checked={showPortal} />
        <i></i>Portal → node
      </label>
    {/if}
    {#if loads.length}<span><i class="bandwidth-key"></i>Speed test load</span>{/if}
  </div>
  <div class="timeline-plot" bind:clientWidth={width}>
    <svg
      class="timeline"
      viewBox={`0 0 ${chartWidth} ${chartHeight}`}
      role="img"
      aria-label="HTTP latency over time"
      onpointermove={(event) => {
        if (!pinned || event.buttons === 1) seek(event);
      }}
      onpointerdown={(event) => {
        if (!event.isPrimary || event.button !== 0) return;
        seek(event);
        pinned = true;
      }}
    >
      <desc
        >Lines show browser latency. Diamonds show Portal probes. Red marks show failed requests.
        Grey marks show browser delays.</desc
      >
      {#each loads as load}<rect
          x={x(load.start)}
          y={top}
          width={Math.max(1, x(load.end) - x(load.start))}
          height={bottom - top}
          class="bandwidth-load"
          data-tooltip={load.label}
        />{/each}
      {#each ticks as tick}
        <line x1={left} x2={right} y1={tick.position} y2={tick.position} class="chart-grid" />
        <text x={left - 12} y={tick.position + 4} text-anchor="end" class="chart-text"
          >{Math.round(tick.value)}</text
        >
      {/each}
      <text x="18" y="17" class="chart-text">ms</text>
      {#each series as item}
        {@const trace = browserTrace(item, x, y)}
        {#if showPortal}
          <g
            stroke={item.colour}
            stroke-width="1.5"
            fill="var(--mod-card)"
            {@attach sampleLayer(() => item, 'portal', x, y, clock())}
          ></g>
        {/if}
        <path d={trace.path} stroke={item.colour} fill="none" stroke-width="2" />
        <g fill={item.colour} {@attach sampleLayer(() => item, 'browser', x, y, clock())}></g>
        {#each trace.ticks as tick}
          <line
            x1={tick.position}
            x2={tick.position}
            y1={tick.delayed ? 5 : 17}
            y2={tick.delayed ? 14 : 26}
            stroke={tick.delayed ? 'var(--mod-muted)' : 'var(--mod-red)'}
            stroke-width="3"
            data-tooltip={tick.hint}
          />
        {/each}
      {/each}
      {#each markers as marker}
        <line
          class="chart-marker"
          x1={x(marker.timestamp)}
          x2={x(marker.timestamp)}
          y1={top}
          y2={bottom}
          stroke={marker.colour}
          stroke-dasharray="3 5"
          opacity="0.5"
          data-tooltip={marker.label}
        />
      {/each}
      {#if timestamp !== null && cursor !== null && cursor >= 0 && cursor <= 1}<line
          x1={x(timestamp)}
          x2={x(timestamp)}
          y1="15"
          y2={bottom}
          stroke="var(--mod-text)"
          stroke-dasharray="2 3"
          pointer-events="none"
        />{/if}
      {#each fractions as fraction}
        <text
          x={left + fraction * (right - left)}
          y={chartHeight - 10}
          text-anchor="middle"
          class="chart-text">{sampleTime(start + fraction * (end - start), clock())}</text
        >
      {/each}
    </svg>
  </div>
  <div class="timeline-inspector">
    <Slider
      label="Inspect timeline"
      {scale}
      value={(cursor ?? 1) * scale.max}
      valueText={reading ?? 'Latest sample'}
      caption={reading ?? 'Point, tap or drag to inspect.'}
      update={(value) => {
        pinned = true;
        inspect(value / scale.max);
      }}
    />
    <button class="text-button" disabled={offset === null} onclick={reset}>Latest</button>
  </div>
</div>
