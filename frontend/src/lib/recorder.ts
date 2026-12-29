import type {
  BandwidthEndpoint,
  BandwidthLimits,
  BandwidthTest,
  Context,
  Limits,
  MonitoredApp,
  PortalBatch,
  Probe,
  Recording,
  Target,
} from './types';
import { pause, readSignal } from './async';
import { portalClock } from './context';
import { measureProbe, type ProbeTiming } from './probes';
import { releaseUnusedGrant, runBandwidthTest, type BandwidthProgress } from './bandwidth';

export interface RecorderOptions {
  targets: Target[];
  title: string;
  limits: Limits;
  monitoredApp?: MonitoredApp | null;
  onChange: (recording: Recording) => void;
  onStop: () => void;
  loadContext: (signal: AbortSignal) => Promise<Context>;
  loadPortal: (signal: AbortSignal, afterMs?: number) => Promise<PortalBatch>;
}

export class Recorder {
  private readonly abort = new AbortController();
  private readonly startedAt = performance.now();
  private readonly tasks: Promise<void>[];
  private readonly stopTimer: ReturnType<typeof setTimeout>;
  private stopping: Promise<void> | undefined;
  private stoppedAt: number | undefined;
  private pendingFrame: number | undefined;
  private bandwidthActive = false;
  private clockUncertainty = Infinity;
  readonly recording: Recording;

  constructor(private readonly options: RecorderOptions) {
    const { targets, title, limits, monitoredApp = null } = options;
    this.recording = {
      schema_version: 1,
      id: crypto.randomUUID(),
      started_at_ms: Date.now(),
      duration_ms: 0,
      browser_delay_threshold_ms: limits.browser_delay_threshold_ms,
      title,
      notes: '',
      targets,
      probes: [],
      portal_probes: [],
      contexts: [],
      markers: [],
      monitored_app: monitoredApp,
      bandwidth_tests: [],
    };
    this.tasks = [this.sampleTargets(), this.sampleContext()];
    this.stopTimer = setTimeout(() => {
      void this.stop();
    }, limits.max_duration_ms);
    this.publish();
  }

  get signal(): AbortSignal {
    return this.abort.signal;
  }

  requireBandwidthCapacity(limits: BandwidthLimits): void {
    if (this.signal.aborted) throw new Error('The recording has stopped.');
    if (this.bandwidthActive) throw new Error('A speed test is already running.');
    if ((this.recording.bandwidth_tests?.length ?? 0) >= limits.max_tests_per_recording) {
      throw new Error('This recording has reached its speed test limit.');
    }
  }

  async measureBandwidth(
    target: Target,
    endpoint: BandwidthEndpoint,
    signal: AbortSignal,
    onProgress: (progress: BandwidthProgress) => void,
  ): Promise<BandwidthTest> {
    try {
      this.requireBandwidthCapacity(endpoint.grant.limits);
    } catch (error) {
      await releaseUnusedGrant(target, endpoint);
      throw error;
    }
    const tests = (this.recording.bandwidth_tests ??= []);
    this.bandwidthActive = true;
    const offset = this.elapsed();
    const task = runBandwidthTest({
      target,
      endpoint,
      signal: AbortSignal.any([signal, this.signal]),
      now: () => this.elapsed(),
      timeoutMs: this.options.limits.timeout_ms,
      onProgress,
    })
      .then((test) => {
        tests.push({ offset_ms: offset, test });
        this.publish();
        return test;
      })
      .finally(() => {
        this.bandwidthActive = false;
      });
    this.tasks.push(
      task.then(
        () => {},
        () => {},
      ),
    );
    return task;
  }

  private elapsed(): number {
    return (
      this.stoppedAt ??
      Math.min(this.options.limits.max_duration_ms, Math.round(performance.now() - this.startedAt))
    );
  }

  private publish(): void {
    if (this.pendingFrame !== undefined) {
      cancelAnimationFrame(this.pendingFrame);
      this.pendingFrame = undefined;
    }
    const recording = this.recording;
    recording.duration_ms = this.elapsed();
    // Measurements are immutable. Only the collections change between snapshots.
    this.options.onChange({
      ...recording,
      probes: recording.probes.slice(),
      portal_probes: recording.portal_probes?.slice(),
      contexts: recording.contexts.slice(),
      markers: recording.markers.slice(),
      bandwidth_tests: recording.bandwidth_tests?.slice(),
    });
  }

  /** Redraw once for responses that arrive in the same frame. Hidden tabs can suspend frames. */
  private publishSample(): void {
    if (document.hidden || typeof requestAnimationFrame === 'undefined') {
      this.publish();
    } else {
      this.pendingFrame ??= requestAnimationFrame(() => {
        this.pendingFrame = undefined;
        this.publish();
      });
    }
  }

  mark(label: string): void {
    if (this.abort.signal.aborted) throw new Error('The recording has stopped.');
    if (this.recording.markers.length >= 100)
      throw new Error('This recording already has 100 event markers.');
    this.recording.markers.push({
      offset_ms: this.elapsed(),
      label: label.trim() || 'Interaction delayed',
    });
    this.publish();
  }

  /** Only outstanding requests from earlier rounds can arrive out of order. */
  private addProbe(probe: Probe): void {
    const { probes } = this.recording;
    let index = probes.length;
    while (index > 0 && probes[index - 1]!.offset_ms > probe.offset_ms) index--;
    if (index === probes.length) probes.push(probe);
    else probes.splice(index, 0, probe);
  }

  /** Anchor all destinations to the same clock. Never overlap a slow request or replay missed ticks. */
  private async sampleTargets(): Promise<void> {
    const { interval_ms: interval, max_duration_ms: duration } = this.options.limits;
    const pending = new Map<Target, Promise<void>>();
    const nodes = new Set(
      this.recording.targets.filter((target) => target.kind === 'node').map((target) => target.id),
    );
    const captures = new Map<string, number>();
    let portal: Promise<void> | undefined;
    let scheduled = 0;
    while (!this.signal.aborted && scheduled < duration) {
      const offset = this.elapsed();
      if (offset >= duration) break;
      const delay = Math.max(0, offset - scheduled);
      const hidden = document.hidden;
      for (const target of this.recording.targets) {
        if (pending.has(target)) continue;
        const timing: ProbeTiming = {
          target_id: target.id,
          offset_ms: offset,
          hidden,
          browser_delay_ms: delay,
        };
        if (delay >= interval) {
          this.addProbe({ ...timing, status: 'browser_delayed' });
          continue;
        }
        const job = measureProbe(
          target,
          timing,
          this.options.limits.timeout_ms,
          this.signal,
          'recording',
        ).then((probe) => {
          pending.delete(target);
          if (probe && !this.signal.aborted) {
            this.addProbe(probe);
            this.publishSample();
          }
        });
        pending.set(target, job);
      }
      if (delay >= interval) this.publishSample();
      else if (nodes.size && !portal) {
        portal = this.samplePortal(nodes, captures).finally(() => {
          portal = undefined;
        });
      }
      scheduled = Math.max(scheduled + interval, (Math.floor(offset / interval) + 1) * interval);
      await pause(
        Math.max(0, Math.ceil(this.startedAt + scheduled - performance.now())),
        this.signal,
      );
    }
    await Promise.all([...pending.values(), portal]);
  }

  private async samplePortal(
    nodes: ReadonlySet<string>,
    captures: Map<string, number>,
  ): Promise<void> {
    const after = captures.size ? Math.max(...captures.values()) : undefined;
    const sentAt = this.recording.started_at_ms + this.elapsed();
    let batch: PortalBatch;
    try {
      // An early poll can wait up to one extra interval for the shared batch.
      batch = await this.options.loadPortal(
        readSignal(this.signal, this.options.limits.timeout_ms + this.options.limits.interval_ms),
        after,
      );
    } catch {
      // Missing Portal readings leave a gap. Browser probes continue through an outage.
      return;
    }
    if (this.signal.aborted) return;
    const clock = portalClock(batch, sentAt, this.recording.started_at_ms + this.elapsed());
    const previousOffset = this.recording.portal_clock_offset_ms;
    if (clock && clock.uncertainty < this.clockUncertainty) {
      this.clockUncertainty = clock.uncertainty;
      this.recording.portal_clock_offset_ms = clock.offset;
    }
    const samples = (this.recording.portal_probes ??= []);
    const before = samples.length;
    for (const reading of batch.probes) {
      if (reading.captured_at_ms <= (captures.get(reading.target_id) ?? -1)) continue;
      // Advance the batch cursor even when the last node to reply was not selected.
      captures.set(reading.target_id, reading.captured_at_ms);
      if (nodes.has(reading.target_id)) samples.push(reading);
    }
    if (samples.length !== before || this.recording.portal_clock_offset_ms !== previousOffset)
      this.publishSample();
  }

  private async sampleContext(): Promise<void> {
    while (!this.abort.signal.aborted && this.elapsed() < this.options.limits.max_duration_ms) {
      try {
        const snapshot = await this.options.loadContext(
          readSignal(this.signal, this.options.limits.timeout_ms),
        );
        if (!this.abort.signal.aborted)
          this.recording.contexts.push({ offset_ms: this.elapsed(), snapshot, error: null });
      } catch {
        if (!this.abort.signal.aborted)
          this.recording.contexts.push({
            offset_ms: this.elapsed(),
            snapshot: null,
            error: 'unavailable',
          });
      }
      if (!this.abort.signal.aborted) this.publishSample();
      await pause(this.options.limits.context_interval_ms, this.abort.signal);
    }
  }

  stop(): Promise<void> {
    return (this.stopping ??= this.finish());
  }

  private async finish(): Promise<void> {
    this.stoppedAt = this.elapsed();
    clearTimeout(this.stopTimer);
    this.abort.abort();
    await Promise.all(this.tasks);
    this.publish();
    this.options.onStop();
  }
}
