<script lang="ts">
  import type { Recording } from './types';
  import { milliseconds, probesByTarget } from './metrics';
  import { seriesColour } from './chart';

  let {
    recordings,
    targetId,
    offset,
    onseek,
  }: {
    recordings: { label: string; recording: Recording }[];
    targetId: string;
    offset: number | null;
    onseek: (offset: number | null) => void;
  } = $props();
  let width = $state(1000);
  let pinned = $state(false);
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
    recordings.flatMap(({ label, recording }, reportIndex) => {
      const grouped = probesByTarget(recording.probes);
      return recording.targets.flatMap((target, targetIndex) =>
        targetId && target.id !== targetId
          ? []
          : [
              {
                label: `${recordings.length > 1 ? `${label} · ` : ''}${target.label}`,
                recording,
                target,
                colour: seriesColour(targetIndex, reportIndex),
                probes: grouped.get(target.id) ?? [],
              },
            ],
      );
    }),
  );
  const ceiling = $derived.by(() => {
    let maximum = 100;
    for (const item of series) {
      for (const probe of item.probes) {
        if (probe.status === 'ok') maximum = Math.max(maximum, probe.rtt_ms);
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
        current += `${current ? ' L' : 'M'}${x(item.recording.started_at_ms + probe.offset_ms)},${y(probe.rtt_ms)}`;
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
    {#if loads.length}<span><i class="bandwidth-key"></i>Speed test load</span>{/if}
  </div>
  <div class="timeline-plot" bind:clientWidth={width}>
    <svg
      class="timeline"
      viewBox={`0 0 ${chartWidth} ${chartHeight}`}
      role="img"
      aria-label="HTTP round-trip latency over time"
      onpointermove={(event) => {
        if (!pinned || event.buttons === 1) seek(event);
      }}
      onpointerdown={(event) => {
        if (!event.isPrimary || event.button !== 0) return;
        seek(event);
        pinned = true;
      }}
    >
      <title
        >HTTP round-trip latency; red marks indicate failed requests, grey marks indicate browser
        scheduling delays.</title
      >
      {#each loads as load}<rect
          x={x(load.start)}
          y={top}
          width={Math.max(1, x(load.end) - x(load.start))}
          height={bottom - top}
          class="bandwidth-load"><title>{load.label}</title></rect
        >{/each}
      {#each ticks as tick}
        <line x1={left} x2={right} y1={tick.position} y2={tick.position} class="chart-grid" />
        <text x={left - 12} y={tick.position + 4} text-anchor="end" class="chart-text"
          >{Math.round(tick.value)}</text
        >
      {/each}
      <text x="18" y="17" class="chart-text">ms</text>
      {#each geometry as item}
        {#each item.paths as path}<path
            d={path}
            stroke={item.colour}
            fill="none"
            stroke-width="2"
          />{/each}
        {#each item.probes as probe}
          {#if probe.status === 'ok'}
            <circle
              cx={x(item.recording.started_at_ms + probe.offset_ms)}
              cy={y(probe.rtt_ms)}
              r="2"
              fill={item.colour}><title>{item.label}: {milliseconds(probe.rtt_ms)}</title></circle
            >
          {:else}
            <line
              x1={x(item.recording.started_at_ms + probe.offset_ms)}
              x2={x(item.recording.started_at_ms + probe.offset_ms)}
              y1="17"
              y2="26"
              stroke={probe.status === 'browser_delayed' ? 'var(--mod-muted)' : 'var(--mod-red)'}
              stroke-width="3"><title>{item.label}: {probe.status}</title></line
            >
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
          opacity="0.5"><title>{marker.label}</title></line
        >
      {/each}
      {#if timestamp !== null && cursor !== null && cursor >= 0 && cursor <= 1}<line
          x1={x(timestamp)}
          x2={x(timestamp)}
          y1="15"
          y2={bottom}
          stroke="var(--mod-text)"
          stroke-dasharray="2 3"
        />{/if}
      {#each fractions as fraction}
        <text
          x={left + fraction * (right - left)}
          y={chartHeight - 10}
          text-anchor="middle"
          class="chart-text"
          >{new Date(start + fraction * (end - start)).toLocaleTimeString([], {
            hour: '2-digit',
            minute: '2-digit',
            second: '2-digit',
          })}</text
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
        aria-valuetext={timestamp === null
          ? 'Latest sample'
          : new Date(timestamp).toLocaleTimeString()}
        oninput={(event) => {
          pinned = true;
          inspect(Number(event.currentTarget.value) / 1000);
        }}
      />
      <span class="caption" aria-hidden="true"
        >{timestamp === null
          ? 'Point, tap or drag to inspect.'
          : new Date(timestamp).toLocaleTimeString()}</span
      >
    </label>
    <button class="text-button" disabled={offset === null} onclick={reset}>Latest</button>
  </div>
</div>
