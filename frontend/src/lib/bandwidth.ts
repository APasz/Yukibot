import { pause } from './async';
import type { Countdown } from './notifications';
import { measureProbe } from './probes';
import type { BandwidthEndpoint, BandwidthPhase, BandwidthTest, Probe, Target } from './types';

const transferOptions = {
  credentials: 'omit',
  cache: 'no-store',
  redirect: 'error',
  mode: 'cors',
} as const satisfies RequestInit;
const finishTimeoutMs = 1_500;
const maxHeaderDigits = String(Number.MAX_SAFE_INTEGER).length;

export const bandwidthSessionErrors = {
  409: 'The server is busy with other speed tests. Try again later.',
  422: 'The server does not support these test limits. Refresh the page and try again.',
  429: 'Wait before you test this server again.',
  503: 'Speed test unavailable. Try again later.',
} as const;

function positiveSeconds(value: string | null): number | null {
  if (!value || value.length > maxHeaderDigits || !/^\d+$/.test(value)) return null;
  const seconds = Number(value);
  return Number.isSafeInteger(seconds) && seconds > 0 ? seconds : null;
}

export function bandwidthCooldown(response: Response): Countdown | null {
  if (response.status !== 429) return null;
  const remainingSeconds = positiveSeconds(response.headers.get('Retry-After'));
  if (remainingSeconds === null) return null;
  const totalSeconds = positiveSeconds(
    response.headers.get('X-Yukibot-Bandwidth-Cooldown-Seconds'),
  );
  return {
    remainingSeconds,
    totalSeconds: Math.max(remainingSeconds, totalSeconds ?? 0),
    format: (remaining) =>
      `Wait ${remaining} ${remaining === 1 ? 'second' : 'seconds'} before you test this server again.`,
  };
}

export interface BandwidthProgress {
  phase: BandwidthPhase['phase'] | 'connecting';
  transferred_bytes: number;
}

interface TestOptions {
  target: Target;
  endpoint: BandwidthEndpoint;
  signal: AbortSignal;
  now?: () => number;
  timeoutMs: number;
  onProgress: (progress: BandwidthProgress) => void;
}

function transferConnection(target: Target, endpoint: BandwidthEndpoint) {
  if (target.id !== endpoint.target_id)
    throw new Error('The speed test server does not match the selected server.');
  const base = new URL(`${endpoint.url.replace(/\/$/, '')}/`, window.location.origin);
  const headers = { Authorization: `Bearer ${endpoint.grant.token}` };
  async function finish(): Promise<void> {
    // The transfer may be cancelled. Use a separate deadline and let unreachable grants expire.
    await fetch(new URL('finish', base), {
      ...transferOptions,
      method: 'POST',
      headers,
      signal: AbortSignal.timeout(finishTimeoutMs),
    }).catch(() => {});
  }
  return { base, headers, finish };
}

export async function releaseUnusedGrant(
  target: Target,
  endpoint: BandwidthEndpoint,
): Promise<void> {
  await transferConnection(target, endpoint).finish();
}

export async function runBandwidthTest({
  target,
  endpoint,
  signal,
  now: clock = () => performance.now(),
  timeoutMs,
  onProgress,
}: TestOptions): Promise<BandwidthTest> {
  const { base, headers, finish } = transferConnection(target, endpoint);
  const startedAt = Date.now();
  const clockStart = clock();
  const now = () => Math.max(0, Math.round(clock() - clockStart));
  const { limits } = endpoint.grant;
  const visibility = new AbortController();
  const onVisibility = () => {
    if (document.hidden) visibility.abort();
  };
  document.addEventListener('visibilitychange', onVisibility);
  onVisibility();
  const external = AbortSignal.any([signal, visibility.signal]);
  const phases: BandwidthPhase[] = [];
  const probes: Probe[] = [];
  const sampling = new AbortController();
  const samplingSignal = AbortSignal.any([external, sampling.signal]);
  const samples = (async () => {
    while (!samplingSignal.aborted && probes.length < 100) {
      const probe = await measureProbe(
        target,
        {
          target_id: target.id,
          offset_ms: now(),
          hidden: false,
          browser_delay_ms: 0,
        },
        timeoutMs,
        samplingSignal,
      );
      if (probe) probes.push(probe);
      await pause(limits.probe_interval_ms, samplingSignal);
    }
  })();
  let failure: string | null = null;
  let payload: Uint8Array<ArrayBuffer> | undefined;

  async function transfer(phase: 'download' | 'upload'): Promise<BandwidthPhase> {
    const offset = now();
    const deadline = new AbortController();
    const failed = new AbortController();
    const combined = AbortSignal.any([external, deadline.signal, failed.signal]);
    let reserved = 0;
    let transferred = 0;
    let lastProgress = -Infinity;
    onProgress({ phase, transferred_bytes: 0 });

    function progress(count: number): void {
      transferred += count;
      const timestamp = performance.now();
      if (timestamp - lastProgress >= 100) {
        lastProgress = timestamp;
        onProgress({ phase, transferred_bytes: transferred });
      }
    }

    async function download(size: number): Promise<void> {
      const url = new URL('download', base);
      url.searchParams.set('size', String(size));
      url.searchParams.set('_diagnostic', crypto.randomUUID());
      const response = await fetch(url, {
        ...transferOptions,
        headers,
        signal: combined,
      });
      if (!response.ok) throw new Error(`Download failed (HTTP ${response.status}).`);
      const encoding = response.headers.get('Content-Encoding');
      if (encoding !== null && encoding !== 'identity')
        throw new Error('The test response was compressed.');
      if (!response.body) throw new Error('Download stream unavailable.');
      const length = response.headers.get('Content-Length');
      if (length !== null && Number(length) !== size)
        throw new Error('The server returned an unexpected download size.');
      const reader = response.body.getReader();
      let received = 0;
      try {
        while (!combined.aborted) {
          const chunk = await reader.read();
          if (chunk.done || combined.aborted) break;
          received += chunk.value.byteLength;
          if (received > size) throw new Error('Download exceeded the requested size.');
          progress(chunk.value.byteLength);
        }
        if (!combined.aborted && received !== size) throw new Error('Download ended early.');
      } finally {
        await reader.cancel().catch(() => {});
        reader.releaseLock();
      }
    }

    async function upload(size: number): Promise<void> {
      if (!payload) {
        const bytes = new Uint8Array(limits.max_request_bytes);
        for (let offset = 0; offset < bytes.length; offset += 65536) {
          crypto.getRandomValues(bytes.subarray(offset, offset + 65536));
        }
        payload = bytes;
      }
      const response = await fetch(new URL('upload', base), {
        ...transferOptions,
        method: 'POST',
        headers: { ...headers, 'Content-Type': 'application/octet-stream' },
        body: payload.subarray(0, size),
        signal: combined,
      });
      if (!response.ok) throw new Error(`Upload failed (HTTP ${response.status}).`);
      const receipt: unknown = await response.json();
      if (
        !receipt ||
        typeof receipt !== 'object' ||
        !('received_bytes' in receipt) ||
        receipt.received_bytes !== size
      ) {
        throw new Error('Upload was not acknowledged by the node.');
      }
      if (!combined.aborted) progress(size);
    }

    async function worker(): Promise<void> {
      let size = Math.min(128 * 1024, limits.max_request_bytes);
      while (!combined.aborted && reserved < limits.max_bytes_per_direction) {
        const count = Math.min(size, limits.max_bytes_per_direction - reserved);
        reserved += count;
        const started = performance.now();
        try {
          if (phase === 'download') await download(count);
          else await upload(count);
        } catch (error) {
          if (!combined.aborted) {
            const message = error instanceof Error ? error.message.trim() : '';
            failure = message.slice(0, 200) || 'Transfer failed.';
            failed.abort();
          }
          return;
        }
        const elapsed = Math.max(1, performance.now() - started);
        size = Math.max(
          1,
          Math.min(limits.max_request_bytes, Math.round(count * Math.min(4, 1000 / elapsed))),
        );
      }
    }

    const timer = setTimeout(() => deadline.abort(), limits.transfer_duration_ms);
    try {
      await Promise.all(Array.from({ length: limits.parallel_requests }, worker));
    } finally {
      clearTimeout(timer);
    }
    onProgress({ phase, transferred_bytes: transferred });
    return {
      phase,
      offset_ms: offset,
      end_ms: now(),
      transferred_bytes: transferred,
      ended_by: failure
        ? 'error'
        : external.aborted
          ? 'cancelled'
          : deadline.signal.aborted
            ? 'duration'
            : 'byte_limit',
    };
  }

  try {
    const offset = now();
    onProgress({ phase: 'idle', transferred_bytes: 0 });
    await pause(limits.idle_duration_ms, external);
    phases.push({
      phase: 'idle',
      offset_ms: offset,
      end_ms: now(),
      transferred_bytes: 0,
      ended_by: external.aborted ? 'cancelled' : 'duration',
    });
    for (const phase of ['download', 'upload'] as const) {
      if (external.aborted || failure) break;
      phases.push(await transfer(phase));
    }
    const state = failure ? 'failed' : external.aborted ? 'cancelled' : 'completed';
    const last = phases.at(-1);
    if (last && state !== 'completed') last.ended_by = state === 'failed' ? 'error' : 'cancelled';
    return {
      target,
      max_bytes_per_direction: limits.max_bytes_per_direction,
      transfer_duration_ms: limits.transfer_duration_ms,
      started_at_ms: startedAt,
      duration_ms: now(),
      probes,
      phases,
      state,
      error: failure,
    };
  } finally {
    sampling.abort();
    document.removeEventListener('visibilitychange', onVisibility);
    await Promise.all([samples, finish()]);
  }
}
