import { describe, expect, it } from 'vitest';
import { latestProbes, VISIBLE_PROBE_LIMIT } from './probes';
import type { Probe } from './types';

const probes: readonly Probe[] = Object.freeze(
  Array.from({ length: 15000 }, (_, index): Probe => ({
    target_id: index % 2 === 0 ? 'erin' : 'yuki',
    offset_ms: index,
    hidden: false,
    browser_delay_ms: 0,
    status: 'ok',
    rtt_ms: 10,
  })),
);

describe('latest diagnostic probes', () => {
  it.each([null, 'erin', 'yuki', 'missing'])(
    'filters %s before limiting and reverses only the result',
    (targetId) => {
      const matching = probes.filter((probe) => targetId === null || probe.target_id === targetId);
      expect(latestProbes(probes, targetId)).toEqual(
        matching.slice(-VISIBLE_PROBE_LIMIT).reverse(),
      );
      expect(probes[0]?.offset_ms).toBe(0);
      expect(probes.at(-1)?.offset_ms).toBe(14999);
    },
  );

  it('handles empty and short recordings', () => {
    expect(latestProbes([], null)).toEqual([]);
    expect(latestProbes(probes.slice(0, 3), 'erin')).toEqual([probes[2], probes[0]]);
  });

  it('stops reading once the visible rows are collected', () => {
    const recording = [...probes];
    Object.defineProperty(recording, 0, {
      get() {
        throw new Error('Older probes should not be read.');
      },
    });
    expect(latestProbes(recording, 'erin')).toHaveLength(VISIBLE_PROBE_LIMIT);
  });
});
