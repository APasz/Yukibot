import type { PortalClock } from './portal-clock';
import type { BandwidthPhase, BandwidthTest, Probe } from './types';

export interface ProbeStatistics {
  successful: number;
  failed: number;
  delayed: number;
  median: number | null;
  p95: number | null;
  maximum: number | null;
  variation: number | null;
  longestFailureMs: number | null;
}

export function percentile(values: readonly number[], fraction: number): number | null {
  return percentileOfSorted(
    [...values].sort((a, b) => a - b),
    fraction,
  );
}

function percentileOfSorted(values: readonly number[], fraction: number): number | null {
  return values[Math.max(0, Math.ceil(values.length * fraction) - 1)] ?? null;
}

function medianOfSorted(values: readonly number[]): number | null {
  const middle = Math.floor(values.length / 2);
  const upper = values[middle];
  const lower = values[values.length % 2 === 0 ? middle - 1 : middle];
  return upper === undefined || lower === undefined ? null : (lower + upper) / 2;
}

export function probesByTarget(probes: readonly Probe[]): ReadonlyMap<string, readonly Probe[]> {
  const grouped = new Map<string, Probe[]>();
  for (const probe of probes) {
    const targetProbes = grouped.get(probe.target_id);
    if (targetProbes) targetProbes.push(probe);
    else grouped.set(probe.target_id, [probe]);
  }
  return grouped;
}

/** Older recordings and restricted browsers only have the total fetch time. */
export function probeLatency(probe: Extract<Probe, { status: 'ok' }>): number {
  return probe.resource?.first_byte_ms ?? probe.rtt_ms;
}

export function browserDelayed(probe: Probe, threshold?: number | null): boolean {
  return (
    probe.status === 'browser_delayed' ||
    (threshold != null &&
      (probe.browser_delay_ms >= threshold ||
        (probe.status === 'ok' && (probe.resource?.after_response_ms ?? 0) >= threshold)))
  );
}

export function statistics(
  probes: readonly Probe[],
  delayThreshold?: number | null,
): ProbeStatistics {
  const values: number[] = [];
  let changeTotal = 0;
  let changeCount = 0;
  let previous: number | null = null;
  let failed = 0;
  let delayed = 0;
  let failureStart: number | null = null;
  let longestFailureMs: number | null = null;
  for (const probe of probes) {
    if (browserDelayed(probe, delayThreshold)) delayed += 1;
    if (probe.status === 'browser_delayed') {
      previous = null;
      failureStart = null;
    } else if (probe.status === 'ok') {
      const latency = probeLatency(probe);
      values.push(latency);
      if (previous !== null) {
        changeTotal += Math.abs(latency - previous);
        changeCount += 1;
      }
      previous = latency;
      if (failureStart !== null) {
        longestFailureMs = Math.max(longestFailureMs ?? 0, probe.offset_ms - failureStart);
        failureStart = null;
      }
    } else {
      failed += 1;
      previous = null;
      failureStart ??= probe.offset_ms;
      longestFailureMs = Math.max(longestFailureMs ?? 0, probe.offset_ms - failureStart);
    }
  }
  values.sort((a, b) => a - b);
  return {
    successful: values.length,
    failed,
    delayed,
    median: medianOfSorted(values),
    p95: percentileOfSorted(values, 0.95),
    maximum: values.at(-1) ?? null,
    variation: changeCount ? changeTotal / changeCount : null,
    longestFailureMs,
  };
}

export function milliseconds(value: number | null | undefined): string {
  return value === null || value === undefined ? '—' : `${Math.round(value)} ms`;
}

/** Older reports can contain timestamps outside the browser's date range. */
export function sampleTime(timestamp: number | null | undefined, clock: PortalClock): string {
  if (timestamp == null) return '—';
  try {
    return clock.timeWithSeconds(timestamp);
  } catch (error) {
    if (error instanceof RangeError) return '—';
    throw error;
  }
}

interface BandwidthPhaseStatistics {
  phase: BandwidthPhase;
  mbps: number | null;
  statistics: ProbeStatistics;
}

export function bandwidthStatistics(test: BandwidthTest): BandwidthPhaseStatistics[] {
  return test.phases.map((phase) => ({
    phase,
    mbps:
      phase.phase !== 'idle' && phase.transferred_bytes > 0 && phase.end_ms > phase.offset_ms
        ? (phase.transferred_bytes * 8) / (phase.end_ms - phase.offset_ms) / 1000
        : null,
    statistics: statistics(
      test.probes.filter(
        (probe) =>
          !probe.hidden &&
          probe.offset_ms >= phase.offset_ms &&
          probe.offset_ms + (probe.status === 'ok' ? probe.rtt_ms : 0) < phase.end_ms,
      ),
    ),
  }));
}

export function bytes(value: number | null | undefined): string {
  if (value == null) return '—';
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
  const unit = Math.min(units.length - 1, Math.floor(Math.log2(Math.max(1, value)) / 10));
  return `${(value / 1024 ** unit).toFixed(unit === 0 ? 0 : 1)} ${units[unit]}`;
}

export function dataSize(bytes: number): string {
  const gibibytes = bytes >= 1024 ** 3;
  return `${Number((bytes / 1024 ** (gibibytes ? 3 : 2)).toFixed(1))} ${gibibytes ? 'GiB' : 'MiB'}`;
}

export function bandwidthSpeedGuide(bytes: number, durationMs: number): number {
  // Leave a quarter of the data allowance unused at the suggested speed.
  const payloadMbps = (bytes * 8) / durationMs / 1000;
  return Math.floor((payloadMbps * 0.75) / 10) * 10;
}

export function duration(value: number): string {
  const seconds = Math.floor(value / 1000);
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}

export function probeLabel(probe: Probe): string {
  switch (probe.status) {
    case 'ok':
      return probe.resource?.first_byte_ms == null
        ? `${milliseconds(probe.rtt_ms)} total`
        : `${milliseconds(probeLatency(probe))} to first byte`;
    case 'timeout':
      return 'Request timed out';
    case 'http_error':
      return `HTTP ${probe.http_status}`;
    case 'network_error':
      return 'Request failed (network, TLS or CORS)';
    case 'browser_delayed':
      return 'Browser scheduling delay';
  }
}
