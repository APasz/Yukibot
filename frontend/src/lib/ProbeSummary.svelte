<script lang="ts">
  import type { RecordingPlot } from './chart';
  import { milliseconds, statistics } from './metrics';
  let { plot }: { plot: RecordingPlot } = $props();
  const summaries = $derived(
    plot.series.map(({ target, colour, probes }) => ({
      target,
      colour,
      stats: statistics(probes, plot.recording.browser_delay_threshold_ms),
    })),
  );
</script>

<div class="table-scroll">
  <table>
    <caption class="sr-only">Browser to endpoint HTTP measurements</caption>
    <thead
      ><tr
        ><th>Destination</th><th>Median</th><th><abbr data-tooltip="95th percentile">p95</abbr></th
        ><th>Peak</th><th>Variation</th><th>Failed</th><th>Browser delays</th></tr
      ></thead
    >
    <tbody
      >{#each summaries as { target, colour, stats }}
        <tr
          ><th><span class="node-dot" style:background={colour}></span>{target.label}</th>
          <td>{milliseconds(stats.median)}</td><td>{milliseconds(stats.p95)}</td><td
            >{milliseconds(stats.maximum)}</td
          ><td>{milliseconds(stats.variation)}</td>
          <td class:bad={stats.failed > 0}
            >{stats.failed} <small>/ {stats.successful + stats.failed} requests</small></td
          ><td>{stats.delayed}</td></tr
        >
      {/each}</tbody
    >
  </table>
</div>
