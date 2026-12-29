import { describe, expect, it } from 'vitest';
import { browserPing, latencySignal, pointTone, validateProbeSettings } from './node-status';

describe('Displayed latency', () => {
  it.each([-1, -Infinity, NaN, Infinity, 0.5, 2 ** 53])('rejects invalid milliseconds %s', (ms) => {
    expect(() => latencySignal(ms)).toThrow(RangeError);
  });
});

describe('Browser latency signal', () => {
  const timing = { target_id: 'erin', hidden: false, offset_ms: 0, browser_delay_ms: 0 };

  it.each([-1, -Infinity, NaN, Infinity])('rejects an invalid round trip of %s', (rtt_ms) => {
    expect(() => browserPing({ ...timing, status: 'ok', rtt_ms })).toThrow(RangeError);
  });

  it.each([0, -1, 0.5, NaN, Infinity, 2 ** 31])('rejects an unsafe timer delay of %s', (delay) => {
    const settings = { probe_interval_ms: 15_000, probe_timeout_ms: 4000, probe_warmup: true };
    for (const key of ['probe_interval_ms', 'probe_timeout_ms'] as const) {
      expect(() => validateProbeSettings({ ...settings, [key]: delay })).toThrow(key);
    }
  });

  it.each([
    [0, 1, 4, 'positive'],
    [99.4, 99, 4, 'positive'],
    [99.5, 100, 3, 'positive'],
    [199, 199, 3, 'positive'],
    [200, 200, 2, 'warning'],
    [499, 499, 2, 'warning'],
    [500, 500, 1, 'negative'],
  ] as const)('uses the displayed value for a %f ms probe', (rtt_ms, milliseconds, bars, tone) => {
    expect(browserPing({ ...timing, status: 'ok', rtt_ms })).toEqual({
      milliseconds,
      bars,
      tone,
      failed: false,
    });
  });

  it('dims missing and delayed readings without reporting a failure', () => {
    const missing = { milliseconds: null, bars: 0, tone: 'dim', failed: false };
    expect(browserPing(null)).toEqual(missing);
    expect(browserPing({ ...timing, status: 'browser_delayed' })).toEqual(missing);
  });

  it.each(['timeout', 'http_error', 'network_error'] as const)('crosses out %s', (status) => {
    expect(browserPing({ ...timing, status })).toEqual({
      milliseconds: null,
      bars: 0,
      tone: 'negative',
      failed: true,
    });
  });
});

describe('Node status', () => {
  it('uses point availability, including overcommit, rather than utilisation', () => {
    expect(pointTone(-1, 20)).toBe('negative');
    expect(pointTone(0, 20)).toBe('negative');
    expect(pointTone(5, 20)).toBe('warning');
    expect(pointTone(6, 20)).toBe('neutral');
  });
});
