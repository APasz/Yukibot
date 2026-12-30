import type { components } from '../generated/api';
import { maxTimerMs } from './async';
import type { IconName } from './Icon.svelte';
import type { Probe } from './types';

type Availability = components['schemas']['HomeAvailability'];
type NodeStatus = Availability | 'degraded' | 'cached';
export const nodeStates = {
  online: { icon: null, label: 'Online', stale: false, alert: false },
  offline: { icon: 'close', label: 'Offline', stale: true, alert: true },
  connecting: { icon: 'spinner', label: 'Connecting', stale: true, alert: false },
  degraded: { icon: 'alert', label: 'Degraded', stale: false, alert: true },
  cached: { icon: 'history', label: 'Cached', stale: true, alert: false },
} as const satisfies Record<
  NodeStatus,
  { icon: IconName | null; label: string; stale: boolean; alert: boolean }
>;

export function nodeStatus(availability: Availability, degraded: boolean) {
  return availability === 'online' && degraded ? 'degraded' : availability;
}

const systemUptime = { key: 'system_uptime', label: 'System uptime', icon: 'schedule' } as const;
const botUptime = { key: 'bot_uptime', label: 'Bot uptime', icon: 'timer' } as const;
const nodeUptimes = [systemUptime, botUptime] as const;
const portalUptimes = [systemUptime, { ...botUptime, label: 'Portal uptime' }] as const;

export function uptimeRows(portal: boolean) {
  return portal ? portalUptimes : nodeUptimes;
}

export function pointTone(available: number, capacity: number): 'negative' | 'warning' | 'neutral' {
  return available <= 0 ? 'negative' : available * 4 <= capacity ? 'warning' : 'neutral';
}

const probeDelays = ['probe_interval_ms', 'probe_timeout_ms'] as const;
export type ProbeSettings = Pick<
  components['schemas']['HomeConfiguration'],
  (typeof probeDelays)[number] | 'probe_warmup'
>;

/** Browsers can schedule an invalid or overflowing delay as an immediate callback. */
export function validateProbeSettings(settings: ProbeSettings): void {
  if (typeof settings.probe_warmup !== 'boolean')
    throw new TypeError('Invalid browser probe setting: probe_warmup');
  for (const key of probeDelays) {
    const delay = settings[key];
    if (!Number.isInteger(delay) || delay <= 0 || delay > maxTimerMs)
      throw new RangeError(`Invalid browser probe setting: ${key}`);
  }
}

type MeasuredSignal = {
  bars: 1 | 2 | 3 | 4;
  tone: 'positive' | 'warning' | 'negative';
  failed?: false;
};
const pingBands = [
  { belowMs: 100, bars: 4, tone: 'positive' },
  { belowMs: 200, bars: 3, tone: 'positive' },
  { belowMs: 500, bars: 2, tone: 'warning' },
  { belowMs: Infinity, bars: 1, tone: 'negative' },
] as const satisfies readonly (MeasuredSignal & { belowMs: number })[];
const missingPing = { milliseconds: null, bars: 0, tone: 'dim', failed: false } as const;
const failedPing = { ...missingPing, tone: 'negative', failed: true } as const;

export type LatencySignal = MeasuredSignal | typeof missingPing | typeof failedPing;

export function formatPing(milliseconds: number | null): string {
  return `${milliseconds ?? '--'} ms`;
}

/** Use the displayed latency so the bars always agree with the reading, including 0 ms. */
export function latencySignal(milliseconds: number): Readonly<MeasuredSignal> {
  if (!Number.isSafeInteger(milliseconds) || milliseconds < 0)
    throw new RangeError(`Invalid latency: ${milliseconds} ms`);
  for (const band of pingBands) {
    if (milliseconds < band.belowMs) return band;
  }
  throw new Error('Missing latency band.');
}

/** Classify the displayed browser round trip independently of Portal's node health. */
export function browserPing(probe: Probe | null) {
  if (!probe || probe.status === 'browser_delayed') return missingPing;
  if (probe.status !== 'ok') return failedPing;
  if (!Number.isFinite(probe.rtt_ms) || probe.rtt_ms < 0)
    throw new RangeError(`Invalid browser round trip: ${probe.rtt_ms} ms`);
  const milliseconds = Math.max(1, Math.round(probe.rtt_ms));
  const { bars, tone } = latencySignal(milliseconds);
  return { milliseconds, bars, tone, failed: false } as const;
}
