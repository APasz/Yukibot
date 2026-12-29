<script lang="ts">
  import type { RecordingPlot } from './chart';
  import { browserDelayed, milliseconds, probeLabel, probeLatency, sampleTime } from './metrics';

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
  $effect(() => {
    if (offset === null) pinned = false;
  });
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

  function segments(item: (typeof series)[number]): string[] {
    const paths: string[] = [];
    let current = '';
    let previousOffset: number | null = null;
    for (const probe of item.probes) {
      if (
        probe.status !== 'ok' ||
        (previousOffset !== null && probe.offset_ms - previousOffset > 15000)
      ) {
        if (current) paths.push(current);
        current = '';
      }
      if (probe.status === 'ok') {
        current += `${current ? ' L' : 'M'}${x(item.recording.started_at_ms + probe.offset_ms)},${y(probeLatency(probe))}`;
      }
      previousOffset = probe.offset_ms;
    }
    if (current) paths.push(current);
    return paths;
  }
  const geometry = $derived(series.map((item) => ({ ...item, paths: segments(item) })));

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
      {#each geometry as item}
        {#if showPortal}
          {#each item.portal as sample}
            {#if sample.latency_ms != null}
              <path
                class="portal-sample"
                d="M0 -4 L4 0 L0 4 L-4 0 Z"
                transform={`translate(${x(sample.captured_at_ms)},${y(sample.latency_ms)})`}
                stroke={item.colour}
                stroke-width="1.5"
                fill="var(--mod-card)"
                data-tooltip={`Portal → ${item.label} · ${milliseconds(sample.latency_ms)} · ${sampleTime(sample.captured_at_ms)}`}
              />
            {/if}
          {/each}
        {/if}
        {#each item.paths as path}<path
            d={path}
            stroke={item.colour}
            fill="none"
            stroke-width="2"
          />{/each}
        {#each item.probes as probe}
          {@const hint = item.label + ' · ' + probeLabel(probe)}
          {@const position = x(item.recording.started_at_ms + probe.offset_ms)}
          {#if probe.status === 'ok'}
            <circle
              cx={position}
              cy={y(probeLatency(probe))}
              r="2"
              fill={item.colour}
              data-tooltip={hint}
            />
          {:else if probe.status !== 'browser_delayed'}
            <line
              x1={position}
              x2={position}
              y1="17"
              y2="26"
              stroke="var(--mod-red)"
              stroke-width="3"
              data-tooltip={hint}
            />
          {/if}
          {#if browserDelayed(probe, item.recording.browser_delay_threshold_ms)}
            <line
              x1={position}
              x2={position}
              y1="5"
              y2="14"
              stroke="var(--mod-muted)"
              stroke-width="3"
              data-tooltip={`${item.label} · Browser delay`}
            />
          {/if}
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
          class="chart-text">{sampleTime(start + fraction * (end - start))}</text
        >
      {/each}
    </svg>
  </div>
  <div class="timeline-inspector">
    <label
      ><span class="sr-only">Inspect timeline</span>
      <input
        type="range"
        min="0"
        max="1000"
        value={(cursor ?? 1) * 1000}
        aria-valuetext={timestamp === null ? 'Latest sample' : sampleTime(timestamp)}
        oninput={(event) => {
          pinned = true;
          inspect(Number(event.currentTarget.value) / 1000);
        }}
      />
      <span class="caption" aria-hidden="true"
        >{timestamp === null ? 'Point, tap or drag to inspect.' : sampleTime(timestamp)}</span
      >
    </label>
    <button class="text-button" disabled={offset === null} onclick={reset}>Latest</button>
  </div>
</div>
