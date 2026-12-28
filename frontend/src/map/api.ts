import { validatedData } from '../lib/api';
import { validationMessages } from '../lib/workspace/api';

export const MAP_REQUEST_TIMEOUT_MS = 15000;

interface JsonResult {
  data: unknown;
  etag: string | null;
}

export function apiUrl(
  base: string,
  suffix: string,
  params: Record<string, string | number> = {},
): string {
  const url = new URL(base, window.location.origin);
  url.pathname = `${url.pathname.replace(/\/$/, '')}${suffix}`;
  for (const [key, value] of Object.entries(params)) url.searchParams.set(key, String(value));
  return url.toString();
}

export async function fetchJson(
  url: string,
  options: RequestInit = {},
): Promise<JsonResult | null> {
  const timeout = new AbortController();
  const timer = window.setTimeout(
    () => timeout.abort(new Error('Map request timed out.')),
    MAP_REQUEST_TIMEOUT_MS,
  );
  const signal = options.signal
    ? AbortSignal.any([options.signal, timeout.signal])
    : timeout.signal;
  try {
    const headers = new Headers(options.headers);
    headers.set('Accept', 'application/json');
    const response = await fetch(url, { ...options, headers, signal });
    signal.throwIfAborted();
    if (response.status === 304) {
      if (!headers.has('If-None-Match')) throw new Error('Unexpected unmodified map response.');
      return null;
    }
    if (!response.ok) {
      const error: unknown = await response.json().catch(() => undefined);
      signal.throwIfAborted();
      validatedData({ response, error }, validationMessages);
    }
    const data: unknown = await response.json();
    signal.throwIfAborted();
    return {
      data,
      etag: response.headers.get('ETag'),
    };
  } finally {
    window.clearTimeout(timer);
  }
}

/** Coalesce automatic work and retain the latest explicit selection. */
export class LatestTask {
  private pending: Promise<void> | null = null;
  private queued: (() => Promise<void>) | null = null;
  private cancelled = false;

  get busy() {
    return this.pending !== null;
  }

  run(operation: () => Promise<void>, queue = false): Promise<void> {
    if (this.cancelled) return Promise.resolve();
    if (this.pending) {
      if (queue) this.queued = operation;
      return this.pending;
    }
    const pending = Promise.resolve().then(async () => {
      try {
        let next: (() => Promise<void>) | null = operation;
        let failure: unknown;
        let succeeded = true;
        while (next && !this.cancelled) {
          succeeded = true;
          try {
            await next();
          } catch (error) {
            succeeded = false;
            failure = error;
          }
          next = this.queued;
          this.queued = null;
        }
        if (!succeeded && !this.cancelled) throw failure;
      } finally {
        if (this.pending === pending) this.pending = null;
      }
    });
    this.pending = pending;
    return pending;
  }

  cancel(): void {
    this.cancelled = true;
    this.queued = null;
  }
}
