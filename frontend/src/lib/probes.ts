import { pause } from './async';
import type { Probe, ResourceTiming, Target } from './types';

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
type ProbeTarget = Pick<Target, 'url' | 'kind'>;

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

const timedRequests = new Map<string, (entry: PerformanceEntry) => void>();
let resourceObserver: PerformanceObserver | undefined;

function deliverTimings(entries: readonly PerformanceEntry[]) {
  for (const entry of entries) timedRequests.get(entry.name)?.(entry);
}

/** Share one observer across concurrent destinations, even when the timing buffer is full. */
function observeRequest(endpoint: string, signal: AbortSignal, mode: 'warmup' | 'recording') {
  let entry: PerformanceEntry | undefined;
  let waiting: AbortController | undefined;
  function disconnect(): void {
    timedRequests.delete(endpoint);
    if (timedRequests.size) return;
    try {
      resourceObserver?.disconnect();
    } catch {
      // A restricted timing API must never change the HTTP result.
    }
    resourceObserver = undefined;
  }

  try {
    if (
      !resourceObserver &&
      typeof PerformanceObserver !== 'undefined' &&
      PerformanceObserver.supportedEntryTypes?.includes('resource')
    ) {
      resourceObserver = new PerformanceObserver((list) => deliverTimings(list.getEntries()));
      resourceObserver.observe({ entryTypes: ['resource'] });
    }
    if (resourceObserver)
      timedRequests.set(endpoint, (reading) => {
        entry ??= reading;
        waiting?.abort();
      });
  } catch {
    // Some browsers expose the observer but block resource observation.
    disconnect();
  }

  return {
    disconnect,
    async read(startedAt: number, receivedAt: number, finishedAt: number) {
      let rtt_ms = (mode === 'warmup' ? receivedAt : finishedAt) - startedAt;
      let resource: ResourceTiming | undefined;
      try {
        if (resourceObserver && timedRequests.has(endpoint)) {
          // Draining the queue for one response must also deliver its siblings' entries.
          if (!entry) deliverTimings(resourceObserver.takeRecords());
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
          if (mode === 'warmup') {
            const latency =
              entry.requestStart === 0
                ? phaseDuration(entry.startTime, entry.responseEnd, startedAt, receivedAt)
                : phaseDuration(entry.requestStart, entry.responseStart, startedAt, receivedAt);
            rtt_ms = latency ?? rtt_ms;
          } else {
            resource = resourceTiming(entry, startedAt, receivedAt, finishedAt);
          }
        }
      } catch {
        // Keep elapsed time if the browser blocks access to a timing entry.
      }
      return { rtt_ms, resource };
    },
  };
}

/** A zero start means that the browser hid the phase. Reject out-of-window values. */
function phaseDuration(
  start: number,
  end: number,
  earliest: number,
  latest: number,
): number | null {
  return start > 0 && start >= earliest && end >= start && end <= latest ? end - start : null;
}

function resourceTiming(
  entry: PerformanceResourceTiming,
  startedAt: number,
  receivedAt: number,
  finishedAt: number,
): ResourceTiming | undefined {
  const { requestStart, responseStart, connectStart, connectEnd, responseEnd } = entry;
  const firstByte = phaseDuration(requestStart, responseStart, startedAt, receivedAt);
  const connect =
    firstByte === null ? null : phaseDuration(connectStart, connectEnd, startedAt, requestStart);
  const afterResponse = phaseDuration(
    responseEnd,
    finishedAt,
    firstByte === null ? startedAt : responseStart,
    finishedAt,
  );
  if (firstByte === null && afterResponse === null) return undefined;
  return { first_byte_ms: firstByte, connect_ms: connect, after_response_ms: afterResponse };
}

/** A dashboard warm-up shares the sample deadline. Recordings use one request. */
export async function measureProbe(
  target: ProbeTarget,
  timing: ProbeTiming,
  timeoutMs: number,
  signal: AbortSignal,
  mode: 'elapsed' | 'warmup' | 'recording' = 'elapsed',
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

    let warming = mode === 'warmup';
    for (;;) {
      url.searchParams.set('_diagnostic', `${Date.now()}-${++probeSequence}`);
      const endpoint = url.href;
      if (!warming && mode !== 'elapsed')
        measurement = observeRequest(endpoint, requestSignal, mode);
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
      if (!measurement) return { ...timing, status: 'ok', rtt_ms: finishedAt - startedAt };
      const result = await measurement.read(startedAt, receivedAt, finishedAt);
      return signal.aborted ? null : { ...timing, status: 'ok', ...result };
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
