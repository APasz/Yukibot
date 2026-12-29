import { pause } from './async';
import type { Probe, Target } from './types';

export const VISIBLE_PROBE_LIMIT = 100;

export function latestProbes(probes: readonly Probe[], targetId: string | null): Probe[] {
  const latest: Probe[] = [];
  for (let index = probes.length - 1; index >= 0 && latest.length < VISIBLE_PROBE_LIMIT; index--) {
    const probe = probes[index];
    if (probe && (targetId === null || probe.target_id === targetId)) latest.push(probe);
  }
  return latest;
}

export type ProbeTiming = Pick<Probe, 'target_id' | 'offset_ms' | 'hidden' | 'browser_delay_ms'>;
type ProbeTarget = Pick<Target, 'url' | 'kind'> & { warmup?: boolean };

const browserDelayGraceMs = 1000;
const timingDeliveryLimitMs = 50;
let probeSequence = 0;

/** Local Portal health returns JSON. The public node ping has no response body. */
async function validPing(response: Response, kind: Target['kind']): Promise<boolean> {
  if (response.status === 204) return true;
  if (
    kind === 'portal' &&
    response.status === 200 &&
    response.headers.get('content-type')?.split(';', 1)[0]?.trim().toLowerCase() ===
      'application/json'
  ) {
    const body: unknown = await response.json();
    return typeof body === 'object' && body !== null && 'ok' in body && body.ok === true;
  }
  await response.body?.cancel();
  return false;
}

/** Observe only the timed request, even when the page's resource timing buffer is full. */
function observeRequest(endpoint: string, signal: AbortSignal) {
  let entry: PerformanceEntry | undefined;
  let observer: PerformanceObserver | undefined;
  let waiting: AbortController | undefined;
  if (
    typeof PerformanceObserver !== 'undefined' &&
    PerformanceObserver.supportedEntryTypes?.includes('resource')
  ) {
    observer = new PerformanceObserver((list) => {
      entry ??= list.getEntriesByName(endpoint)[0];
      if (entry) waiting?.abort();
    });
    observer.observe({ entryTypes: ['resource'] });
  }

  return {
    async duration(startedAt: number, receivedAt: number): Promise<number> {
      if (observer) {
        entry ??= observer.takeRecords().find((item) => item.name === endpoint);
        // Fetch can resolve before the browser publishes its resource timing.
        if (!entry) {
          waiting = new AbortController();
          await pause(timingDeliveryLimitMs, AbortSignal.any([signal, waiting.signal]));
        }
      } else {
        entry = performance.getEntriesByName?.(endpoint, 'resource').at(-1);
      }
      if (
        typeof PerformanceResourceTiming !== 'undefined' &&
        entry instanceof PerformanceResourceTiming
      ) {
        // Cross-origin nodes without Timing-Allow-Origin expose only the full resource duration.
        const detailed = entry.requestStart > 0;
        const start = detailed ? entry.requestStart : entry.startTime;
        const end = detailed ? entry.responseStart : entry.responseEnd;
        if (start >= startedAt && end > 0 && end >= start && end <= receivedAt) return end - start;
      }
      return receivedAt - startedAt;
    },
    disconnect: () => observer?.disconnect(),
  };
}

/** A dashboard warm-up shares the sample deadline. Recordings use one request. */
export async function measureProbe(
  target: ProbeTarget,
  timing: ProbeTiming,
  timeoutMs: number,
  signal: AbortSignal,
): Promise<Probe | null> {
  if (signal.aborted) return null;
  const timeout = new AbortController();
  const handle = setTimeout(() => timeout.abort(), timeoutMs);
  const sampleStart = performance.now();
  let measurement: ReturnType<typeof observeRequest> | undefined;
  try {
    const url = new URL(target.url, window.location.origin);
    const requestSignal = AbortSignal.any([signal, timeout.signal]);
    const options: RequestInit = {
      cache: 'no-store',
      credentials: 'omit',
      mode: 'cors',
      redirect: 'error',
      signal: requestSignal,
    };

    let warming = target.warmup;
    for (;;) {
      url.searchParams.set('_diagnostic', `${Date.now()}-${++probeSequence}`);
      const endpoint = url.href;
      if (target.warmup && !warming) measurement = observeRequest(endpoint, requestSignal);
      const startedAt = performance.now();
      const response = await fetch(endpoint, options);
      const receivedAt = performance.now();
      const valid = await validPing(response, target.kind);
      if (signal.aborted) return null;
      const finishedAt = performance.now();
      if (finishedAt - sampleStart > timeoutMs) return { ...timing, status: 'browser_delayed' };
      if (timeout.signal.aborted) return { ...timing, status: 'timeout', http_status: null };
      if (!valid) {
        return response.ok
          ? { ...timing, status: 'network_error', http_status: null }
          : { ...timing, status: 'http_error', http_status: response.status };
      }
      if (warming) {
        warming = false;
        continue;
      }
      const elapsed = measurement
        ? await measurement.duration(startedAt, receivedAt)
        : finishedAt - startedAt;
      return signal.aborted ? null : { ...timing, status: 'ok', rtt_ms: elapsed };
    }
  } catch {
    if (signal.aborted) return null;
    if (performance.now() - sampleStart > timeoutMs + browserDelayGraceMs)
      return { ...timing, status: 'browser_delayed' };
    return {
      ...timing,
      status: timeout.signal.aborted ? 'timeout' : 'network_error',
      http_status: null,
    };
  } finally {
    measurement?.disconnect();
    clearTimeout(handle);
  }
}
