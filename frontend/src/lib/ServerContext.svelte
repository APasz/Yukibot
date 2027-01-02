<script lang="ts">
  import { usePortalClock } from './portal-clock';
  import type { Recording } from './types';
  import { milliseconds, sampleTime } from './metrics';
  import {
    contextAt,
    observationIsStale,
    portalProbeAt,
    sampleIsStale,
    type PortalReadings,
  } from './context';
  const clock = usePortalClock();
  let {
    recording,
    portal,
    offset,
  }: { recording: Recording; portal: PortalReadings; offset: number | null } = $props();
  const position = $derived(offset ?? recording.duration_ms);
  const timestamp = $derived(recording.started_at_ms + position);
  const context = $derived(contextAt(recording, position));
  const snapshot = $derived(context?.snapshot);
  const outside = $derived(position < 0 || position > recording.duration_ms);
  const servers = $derived.by(() => {
    const nodes = new Map(snapshot?.nodes.map((node) => [node.target_id, node]));
    const labels = new Map(recording.targets.map((target) => [target.id, target.label]));
    const ids = new Set([...nodes.keys(), ...portal.keys()]);
    return Array.from(ids, (id) => ({
      label: labels.get(id) ?? id,
      node: nodes.get(id),
      readings: portal.get(id),
    }));
  });
  const observations = $derived(
    outside
      ? []
      : servers.flatMap(({ label, node, readings }) => {
          const probe = readings && portalProbeAt(readings, timestamp);
          if (!node && !probe) return [];
          // A host snapshot can include a cached reading from before recording started.
          const raw = node?.portal_probe_captured_at_ms;
          const capture =
            probe?.captured_at_ms ??
            (raw == null ? null : raw - (recording.portal_clock_offset_ms ?? 0));
          const future = capture != null && capture > timestamp;
          return [
            {
              label,
              node,
              capturedAt: future ? null : capture,
              latency: future ? null : probe ? probe.latency_ms : node?.portal_latency_ms,
            },
          ];
        }),
  );
</script>

<div class="section-heading panel-heading">
  <div>
    <h2>Servers</h2>
  </div>
  <span class="muted heading-meta"
    >{context ? `+${(context.offset_ms / 1000).toFixed(0)}s` : 'Waiting for sample'}</span
  >
</div>
{#if observations.length}
  <div class="context-grid">
    {#each observations as { label, node, capturedAt, latency }}
      {@const stale =
        node &&
        context &&
        (observationIsStale(node.captured_at_ms, context, position) ||
          node.availability !== 'online')}
      <article class="context-card">
        <div class="context-title">
          <strong>{label}</strong><span
            class:bad={node?.availability === 'offline'}
            class="status-label"
            >{node?.availability ?? 'No host sample'}{stale ? ' · stale' : ''}</span
          >
        </div>
        <dl>
          <div>
            <dt>CPU</dt>
            <dd>
              {node?.cpu_percent == null ? '—' : `${node.cpu_percent}%`}
            </dd>
          </div>
          <div>
            <dt>Busiest core</dt>
            <dd>
              {node?.cpu_per_core_percent?.length
                ? `${Math.max(...node.cpu_per_core_percent)}%`
                : '—'}
            </dd>
          </div>
          <div>
            <dt>Memory</dt>
            <dd>
              {node?.ram_percent == null ? '—' : `${node.ram_percent}%`}
            </dd>
          </div>
          <div>
            <dt>Portal → node HTTP</dt>
            <dd>
              {milliseconds(latency)}{latency != null &&
              (capturedAt == null || sampleIsStale(capturedAt, timestamp))
                ? ' · stale'
                : ''}
            </dd>
          </div>
        </dl>
        <details class="sample-details">
          <summary>Sample times</summary>
          <small class="muted"
            >Host {sampleTime(node?.captured_at_ms, clock())} · Probe {sampleTime(
              capturedAt,
              clock(),
            )}</small
          >
        </details>
      </article>
    {/each}
  </div>
{:else}
  <p class="empty-state">
    {outside
      ? 'Outside this recording.'
      : context?.error
        ? 'Server sample unavailable.'
        : 'Waiting for server sample.'}
  </p>
{/if}
