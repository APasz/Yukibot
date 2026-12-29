import type { PortalBatch, PortalProbe, RecordedContext, Recording } from './types';

const MAX_OBSERVATION_AGE_MS = 15000;

/** Bound Portal time minus browser time. Exclude the wait on Portal from the uncertainty. */
export function portalClock(batch: PortalBatch, sentAt: number, receivedAt: number) {
  const lower = batch.sent_at_ms - receivedAt;
  const upper = batch.received_at_ms - sentAt;
  if (
    !Number.isSafeInteger(lower) ||
    !Number.isSafeInteger(upper) ||
    batch.sent_at_ms < batch.received_at_ms ||
    lower > upper
  )
    return null;
  return {
    offset: lower > 0 || upper < 0 ? Math.round((lower + upper) / 2) : 0,
    uncertainty: upper - lower,
  };
}

/** Older reports include only the cached readings in host snapshots. */
function* contextProbes(contexts: readonly RecordedContext[]): Generator<PortalProbe> {
  for (const { snapshot } of contexts) {
    if (!snapshot) continue;
    for (const node of snapshot.nodes) {
      if (node.portal_probe_captured_at_ms == null) continue;
      yield {
        target_id: node.target_id,
        captured_at_ms: node.portal_probe_captured_at_ms,
        latency_ms: node.portal_latency_ms ?? null,
      };
    }
  }
}

export type PortalReadings = ReadonlyMap<string, readonly PortalProbe[]>;

/** Project raw captures onto the browser clock. Host snapshots can fill missed poll results. */
export function portalReadings(recording: Recording): PortalReadings {
  const grouped = new Map<string, PortalProbe[]>();
  const { started_at_ms: start, duration_ms: duration } = recording;
  const offset = recording.portal_clock_offset_ms ?? 0;
  function add(reading: PortalProbe): void {
    const { target_id } = reading;
    const captured_at_ms = reading.captured_at_ms - offset;
    if (captured_at_ms < start || captured_at_ms > start + duration) return;
    const samples = grouped.get(target_id);
    const index = samples ? indexAfterCapture(samples, captured_at_ms) : 0;
    if (samples?.[index - 1]?.captured_at_ms === captured_at_ms) return;
    const sample = offset === 0 ? reading : { ...reading, captured_at_ms };
    if (!samples) grouped.set(target_id, [sample]);
    else if (index === samples.length) samples.push(sample);
    else samples.splice(index, 0, sample);
  }
  for (const reading of recording.portal_probes ?? []) add(reading);
  for (const reading of contextProbes(recording.contexts)) add(reading);
  return grouped;
}

function indexAfterCapture(readings: readonly PortalProbe[], timestamp: number): number {
  if (timestamp >= (readings.at(-1)?.captured_at_ms ?? 0)) return readings.length;
  let low = 0;
  let high = readings.length;
  while (low < high) {
    const mid = Math.floor((low + high) / 2);
    if (readings[mid]!.captured_at_ms <= timestamp) low = mid + 1;
    else high = mid;
  }
  return low;
}

/** Select the last capture at or before the cursor, including an unavailable reading. */
export function portalProbeAt(
  readings: readonly PortalProbe[],
  timestamp: number,
): PortalProbe | undefined {
  return readings[indexAfterCapture(readings, timestamp) - 1];
}

export function sampleIsStale(capturedAt: number, timestamp: number): boolean {
  return timestamp - capturedAt > MAX_OBSERVATION_AGE_MS;
}

export function contextAt(recording: Recording, offset: number): RecordedContext | undefined {
  if (offset < 0 || offset > recording.duration_ms) return undefined;
  for (let index = recording.contexts.length - 1; index >= 0; index -= 1) {
    const item = recording.contexts[index];
    if (item && item.offset_ms <= offset) return item;
  }
  return undefined;
}

export function observationIsStale(
  capturedAt: number | null | undefined,
  context: RecordedContext,
  position: number,
): boolean {
  if (capturedAt == null || !context.snapshot) return true;
  return sampleIsStale(capturedAt, context.snapshot.observed_at_ms + position - context.offset_ms);
}
