<script lang="ts">
  import {
    chartRanges,
    historyGap,
    metrics,
    nearestSample,
    percent,
    type Clock,
    type History,
    type Sample,
    type ChartOptions,
  } from './model';

  let {
    history,
    clock,
    chart = $bindable(),
  }: { history: History; clock: Clock; chart: ChartOptions } = $props();
  const hours = $derived(chart.hours);
  const hidden = $derived(chart.hidden);
  let width = $state(800);
  let cursor = $state<number | null>(null);
  const end = $derived(history.samples.at(-1)?.captured_at_epoch_seconds ?? 0);
  const seconds = $derived(Math.min(hours * 3600, history.retention_seconds));
  const start = $derived(end - seconds);
  const samples = $derived(history.samples.filter((s) => s.captured_at_epoch_seconds >= start));
  const ticks = $derived(width < 540 ? 2 : 6);
  const x = (time: number) => ((time - start) * width) / seconds;
  const position = $derived(cursor == null ? end : Math.min(end, Math.max(start, cursor)));
  const selected = $derived(cursor == null ? samples.at(-1) : nearestSample(samples, position));
  const inspected = $derived(selected?.captured_at_epoch_seconds ?? position);
  const caption = $derived(
    clock.timestamp(inspected) + ' · ' + (selected ? selected.interval_seconds + 's' : 'No data'),
  );
  const series = $derived(
    metrics
      .filter((metric) => !hidden.includes(metric.name))
      .map((metric) => {
        let commands = '';
        let previous: Sample | undefined;
        for (const sample of samples) {
          const value = sample[metric.key];
          if (value == null) {
            previous = undefined;
            continue;
          }
          const time = sample.captured_at_epoch_seconds;
          const move = !previous || historyGap(previous, sample);
          commands += (move ? 'M' : 'L') + x(time).toFixed(1) + ' ' + (200 - 2 * value);
          previous = sample;
        }
        return { metric, commands };
      }),
  );
</script>

<section class="panel chart">
  <div class="panel-heading">
    <h2>Utilisation history</h2>
    <div class="panel-actions action-group">
      {#each chartRanges.filter((range) => range === 1 || range * 3600 <= history.retention_seconds) as range}
        <button
          aria-pressed={hours === range}
          onclick={() => {
            chart.hours = range;
            cursor = null;
          }}>{range}h</button
        >
      {/each}
    </div>
  </div>
  {#if samples.length}
    <div class="legend">
      <div class="metrics">
        {#each metrics as metric}
          {@const enabled = !hidden.includes(metric.name)}
          <button
            style:--series={metric.color}
            aria-pressed={enabled}
            disabled={enabled && series.length === 1}
            onclick={() =>
              (chart.hidden = enabled
                ? [...hidden, metric.name]
                : hidden.filter((name) => name !== metric.name))}
          >
            {metric.label} <strong>{percent(selected?.[metric.key])}</strong>
          </button>
        {/each}
      </div>
      <time>{caption}</time>
    </div>
    <div class="plot" bind:clientWidth={width}>
      {#each [0, 25, 50, 75, 100] as tick}
        <div class="guide" style:bottom={tick + '%'}><span>{tick}%</span></div>
      {/each}
      <svg width="100%" height="200" aria-label="Percentage usage over time" role="img">
        {#each series as item}
          <path
            d={item.commands}
            stroke={item.metric.color}
            stroke-width="2"
            stroke-linejoin="round"
            fill="none"
          />
        {/each}
        <line
          x1={x(inspected)}
          x2={x(inspected)}
          y1="0"
          y2="200"
          stroke="var(--mod-muted)"
          stroke-dasharray="3 3"
        />
        {#if selected}
          {#each series as { metric }}
            {@const reading = selected[metric.key]}
            {#if reading != null}<circle
                cx={x(inspected)}
                cy={200 - 2 * reading}
                r="3"
                fill={metric.color}
              />{/if}
          {/each}
        {/if}
      </svg>
      <input
        type="range"
        min={start}
        max={end}
        value={position}
        aria-label="Inspect utilisation history"
        aria-valuetext={selected
          ? caption +
            ' ' +
            series
              .map(({ metric }) => metric.label + ' ' + percent(selected?.[metric.key]))
              .join(' ')
          : caption}
        oninput={(e) => (cursor = e.currentTarget.valueAsNumber)}
        onpointermove={(e) => {
          if (e.pointerType === 'mouse')
            cursor =
              start +
              (seconds * (e.clientX - e.currentTarget.getBoundingClientRect().left)) / width;
        }}
        onpointerleave={(e) => {
          if (e.pointerType === 'mouse') cursor = null;
        }}
        onblur={() => (cursor = null)}
      />
      <div class="axis">
        {#each Array(ticks + 1) as _, i}<span
            >{clock.shortTime((start + (seconds * i) / ticks) * 1000)}</span
          >{/each}
      </div>
    </div>
  {:else}<p class="muted">Collecting telemetry…</p>{/if}
</section>

<style>
  .chart {
    --panel-heading-space: 0px;
    --time-width: 15rem;
    container-type: inline-size;
  }
  .chart .panel-actions {
    width: var(--time-width);
  }
  .chart .panel-actions button {
    flex: 1 1 0;
    white-space: nowrap;
  }
  .chart button[aria-pressed='true'],
  .chart .panel-actions button:hover:enabled {
    box-shadow: none;
    background-image: linear-gradient(var(--series, var(--mod-accent)) 0 0);
    background-size: 100% 2px;
    background-repeat: no-repeat;
  }
  .chart button[aria-pressed='true'] {
    color: var(--mod-text);
  }
  .chart button[aria-pressed='false'] {
    color: var(--mod-muted);
  }
  .legend {
    margin: 0 calc(-1 * var(--panel-padding));
    border-bottom: 1px solid var(--mod-border);
  }
  .metrics {
    display: grid;
    grid-auto-flow: column;
    grid-auto-columns: minmax(0, 1fr);
  }
  .legend button {
    border: 0;
    background: transparent;
    min-width: 0;
    padding: 6px;
    gap: 6px;
  }
  .legend button + button {
    border-inline-start: 1px solid var(--mod-border);
  }
  .legend button:disabled {
    opacity: 1;
  }
  .legend button[aria-pressed='false'] {
    text-decoration: line-through;
  }
  .legend button:before {
    content: '';
    background: var(--series);
    height: 8px;
    width: 8px;
    border-radius: 50%;
  }
  time {
    display: grid;
    place-items: center;
    font-size: 0.76rem;
    color: var(--mod-muted);
    padding: 6px 12px;
  }
  .plot {
    margin: 26px 6px 32px 38px;
    height: 200px;
    position: relative;
    font-size: 0.71rem;
    color: var(--mod-muted);
  }
  .plot svg {
    overflow: visible;
    position: relative;
  }
  .guide {
    position: absolute;
    inset-inline: 0;
    border-bottom: 1px solid var(--mod-border);
  }
  .guide span {
    white-space: nowrap;
    position: absolute;
    right: calc(100% + 8px);
    transform: translateY(-50%);
  }
  .axis {
    display: flex;
    justify-content: space-between;
    position: absolute;
    inset: calc(100% + 8px) 0 auto;
  }
  .plot input {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    opacity: 0;
    cursor: crosshair;
    margin: 0;
  }
  .plot:focus-within {
    outline: 1px solid var(--mod-accent);
  }
  @container (width > 37rem) {
    .legend,
    .panel-heading {
      display: grid;
      grid-template-columns: minmax(0, 1fr) var(--time-width);
    }
    .panel-heading .panel-actions {
      margin-inline-start: 0;
    }
    time {
      border-inline-start: 1px solid var(--mod-border);
    }
  }
  @container (max-width: 37rem) {
    .legend time {
      border-top: 1px solid var(--mod-border);
    }
  }
  @container (max-width: 25rem) {
    .legend button {
      font-size: 0.7rem;
      padding-inline: 2px;
      gap: 4px;
    }
  }
</style>
