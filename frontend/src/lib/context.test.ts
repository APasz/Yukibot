import { describe, expect, it } from 'vitest';
import { plotRecording, selectTarget } from './chart';
import {
  contextAt,
  observationIsStale,
  portalClock,
  portalProbeAt,
  portalReadings,
} from './context';
import type { RecordedContext, Recording } from './types';

const context: RecordedContext = {
  offset_ms: 5000,
  snapshot: { observed_at_ms: 100000, nodes: [] },
  error: null,
};
const recording: Recording = {
  schema_version: 1,
  id: '4e01b892-56cc-488e-919c-79cf8134d9b0',
  started_at_ms: 0,
  duration_ms: 60000,
  title: 'UL',
  notes: '',
  targets: [{ id: 'erin', label: 'Erin', url: '/ping', kind: 'node' }],
  probes: [],
  contexts: [context, { offset_ms: 30000, snapshot: null, error: 'unavailable' }],
  markers: [],
};

describe('server context timing', () => {
  it('filters plotted series without regrouping samples or losing other host readings', () => {
    const plot = plotRecording({
      ...recording,
      targets: [...recording.targets, { id: 'yuki', label: 'Yuki', url: '/yuki', kind: 'node' }],
      portal_probes: [{ target_id: 'erin', captured_at_ms: 1000, latency_ms: 12 }],
    });
    const filtered = selectTarget(plot, 'yuki');
    expect(filtered.series).toHaveLength(1);
    expect(filtered.series[0]).toBe(plot.series[1]);
    expect(filtered.portal).toBe(plot.portal);
    expect(filtered.portal.get('erin')?.[0]?.latency_ms).toBe(12);
    expect(selectTarget(plot, 'missing').series).toEqual([]);
    expect(selectTarget(plot, '')).toBe(plot);
  });

  it.each([
    [15010, 17010, 5000],
    [5010, 7010, -5000],
    [10015, 12015, 0],
  ])(
    'excludes server work and corrects only measurable clock differences (%i, %i)',
    (received_at_ms, sent_at_ms, offset) => {
      expect(portalClock({ received_at_ms, sent_at_ms, probes: [] }, 10000, 12020)).toEqual({
        offset,
        uncertainty: 20,
      });
    },
  );

  it.each([
    [2000, 1000],
    [1000, 1200],
  ])('ignores inconsistent poll timestamps (%i, %i)', (received_at_ms, sent_at_ms) => {
    expect(portalClock({ received_at_ms, sent_at_ms, probes: [] }, 1000, 1100)).toBeNull();
  });

  it('uses unique capture times from older snapshots and ignores samples outside the recording', () => {
    const item: RecordedContext = {
      offset_ms: 10000,
      snapshot: {
        observed_at_ms: 10000,
        nodes: [
          {
            target_id: 'erin',
            availability: 'online',
            portal_probe_captured_at_ms: 7000,
            portal_latency_ms: 5,
            cpu_per_core_percent: [],
          },
        ],
      },
    };
    const reports = portalReadings({
      ...recording,
      contexts: [item, { ...item, offset_ms: 20000 }],
    });
    expect(reports.get('erin')).toEqual([
      { target_id: 'erin', captured_at_ms: 7000, latency_ms: 5 },
    ]);
    expect(portalReadings({ ...recording, started_at_ms: 8000, contexts: [item] }).size).toBe(0);
    const sample = { target_id: 'erin', captured_at_ms: 9000, latency_ms: 7 };
    const shifted = { ...recording, contexts: [item], portal_clock_offset_ms: 5000 };
    const raw = [sample, { ...sample, captured_at_ms: 66000 }];
    expect(portalReadings({ ...shifted, portal_probes: raw }).get('erin')).toEqual([
      { target_id: 'erin', captured_at_ms: 2000, latency_ms: 5 },
      { ...sample, captured_at_ms: 4000 },
    ]);
    expect(sample.captured_at_ms).toBe(9000);
    const missing = { ...sample, captured_at_ms: 7000, latency_ms: null };
    expect(portalReadings({ ...shifted, portal_probes: [missing] }).get('erin')).toEqual([
      { ...missing, captured_at_ms: 2000 },
    ]);
  });

  it('uses dedicated readings at the cursor and preserves missing results', () => {
    const first = { target_id: 'erin', captured_at_ms: 5000, latency_ms: 5 };
    const unavailable = { ...first, captured_at_ms: 7000, latency_ms: null };
    const samples =
      portalReadings({
        ...recording,
        portal_probes: [first, unavailable, { ...first, captured_at_ms: 61000 }],
      }).get('erin') ?? [];
    expect(samples).toEqual([first, unavailable]);
    expect(portalProbeAt(samples, 4999)).toBeUndefined();
    expect(portalProbeAt(samples, 5000)).toBe(first);
    expect(portalProbeAt(samples, 6999)).toBe(first);
    expect(portalProbeAt(samples, 7000)).toBe(unavailable);
    expect(portalProbeAt(samples, 9000)).toBe(unavailable);
  });
  it('does not show later samples, recovered metrics across a failed sample, or data outside the recording', () => {
    expect(contextAt(recording, 0)).toBeUndefined();
    expect(contextAt(recording, 4999)).toBeUndefined();
    expect(contextAt(recording, 5000)).toBe(context);
    expect(contextAt(recording, 30000)?.error).toBe('unavailable');
    expect(contextAt(recording, -1)).toBeUndefined();
    expect(contextAt(recording, 60001)).toBeUndefined();
  });

  it('ages host and portal measurements from their capture time, including gaps after the context sample', () => {
    expect(observationIsStale(95000, context, 5000)).toBe(false);
    expect(observationIsStale(95000, context, 16000)).toBe(true);
    expect(observationIsStale(80000, context, 5000)).toBe(true);
    expect(observationIsStale(null, context, 5000)).toBe(true);
  });
});
