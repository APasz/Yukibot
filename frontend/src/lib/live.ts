import { ApiError, errorMessage, sessionExpired } from './api';
import { maxTimerMs, readSignal, readTimeoutMs } from './async';
import { redirectToSignIn } from './signin';

const initialDelayMs = 2_000;
const maximumDelayMs = 30_000;
const missedHeartbeatLimit = 3;
const reconnectSpacingMs = 150;
// Reserve staggered starts only for automatic retries in this document.
const reconnects = new Map<() => void, number>();

function heartbeatInterval(seconds: number): number {
  const ms = seconds * 1000;
  if (!Number.isFinite(seconds) || ms < 1 || ms * missedHeartbeatLimit > maxTimerMs)
    throw new Error('Invalid live update interval.');
  return ms;
}

type LiveOptions = {
  url: URL;
  // A stream that supplies its own initial snapshot can return null and
  // establish its heartbeat on the first frame. Failed openings force a read.
  prepare: (signal: AbortSignal, requireSnapshot: boolean) => Promise<number | null>;
  receive: (value: unknown, event: string, lastEventId: string) => void | number;
  events?: string[];
  onReconfigure?: () => void;
  onDisconnect: () => void;
  onFailure?: (message: string, retry: () => Promise<void>, status?: number) => void;
  onClearFailure?: () => void;
  onStop: (message: string, status: number) => void;
  onSignOut?: () => void;
  initiallyPaused?: boolean;
  denied: string;
};

/** Own one visible-tab stream, including its bootstrap, deadlines and retry lifetime. */
export function watchLive(options: LiveOptions) {
  let stopped = false;
  let paused = options.initiallyPaused ?? false;
  let source: EventSource | undefined;
  let request: AbortController | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let retryDelayMs = initialDelayMs;
  let interrupted = false;
  let requireSnapshot = false;
  let resolveRetry: (() => void) | undefined;

  function finishRetry() {
    resolveRetry?.();
    resolveRetry = undefined;
  }

  function clearFailure() {
    if (!interrupted) return;
    interrupted = false;
    options.onClearFailure?.();
  }

  function disconnect() {
    reconnects.delete(reconnect);
    finishRetry();
    clearTimeout(timer);
    source?.close();
    source = undefined;
    request?.abort();
    request = undefined;
    options.onDisconnect();
  }

  function close() {
    if (stopped) return;
    stopped = true;
    document.removeEventListener('visibilitychange', visibility);
    window.removeEventListener('online', connectivity);
    window.removeEventListener('offline', connectivity);
    disconnect();
    clearFailure();
  }

  function stop(message: string, status: number) {
    close();
    options.onStop(message, status);
  }

  function signOut() {
    stop('Your session has expired.', 401);
    (options.onSignOut ?? redirectToSignIn)();
  }

  function reconnect() {
    if (stopped || paused || document.hidden || request || source) return;
    clearTimeout(timer);
    const now = performance.now();
    let start = now;
    for (const [other, reserved] of reconnects) {
      if (other !== reconnect) start = Math.max(start, reserved + reconnectSpacingMs);
    }
    reconnects.set(reconnect, start);
    if (start > now) timer = setTimeout(() => void connect(), start - now);
    else void connect();
  }

  function failed(message: string, status?: number) {
    disconnect();
    if (stopped || paused || document.hidden) return;
    interrupted = true;
    // A local Portal can remain reachable even when the browser reports no internet.
    const online = navigator.onLine;
    timer = setTimeout(reconnect, online ? retryDelayMs : maximumDelayMs);
    if (online) retryDelayMs = Math.min(maximumDelayMs, retryDelayMs * 2);
    options.onFailure?.(message, retry, status);
  }

  function retry() {
    return source ? Promise.resolve() : connect(true);
  }

  function handleFailure(error: unknown) {
    if (sessionExpired(error)) return signOut();
    const status = error instanceof ApiError ? error.status : undefined;
    if (status === 403 || status === 404 || status === 422)
      return stop(errorMessage(error), status);
    failed(errorMessage(error), status);
  }

  function listen(stream: EventSource, intervalMs: number | undefined) {
    let firstUpdateAt: number | undefined;
    const lost = () => {
      if (source !== stream) return;
      requireSnapshot = firstUpdateAt === undefined;
      failed('The connection to live updates was interrupted.');
    };
    // High-frequency progress updates extend a deadline without allocating a timer per frame.
    let deadline = 0;
    const checkDeadline = () => {
      if (source !== stream) return;
      const remaining = deadline - performance.now();
      if (remaining <= 0) lost();
      else timer = setTimeout(checkDeadline, Math.ceil(remaining));
    };
    const expectUpdate = (now: number, waitMs: number) => {
      const next = now + waitMs;
      if (!deadline || next < deadline) {
        clearTimeout(timer);
        timer = setTimeout(checkDeadline, Math.ceil(waitMs));
      }
      deadline = next;
    };
    const heartbeat = () => {
      if (source !== stream || intervalMs === undefined) return;
      const now = performance.now();
      // A feed that repeatedly drops just after its first frame still needs backoff.
      if (firstUpdateAt !== undefined && now - firstUpdateAt >= intervalMs)
        retryDelayMs = initialDelayMs;
      expectUpdate(now, intervalMs * missedHeartbeatLimit);
    };
    // Allow for connection setup and a large initial snapshot on short-interval feeds.
    expectUpdate(
      performance.now(),
      Math.max(readTimeoutMs, (intervalMs ?? 0) * missedHeartbeatLimit),
    );
    const { onReconfigure } = options;
    if (onReconfigure) {
      stream.addEventListener('reconfigure', () => {
        if (source !== stream) return;
        onReconfigure();
        if (requireSnapshot) return failed('The live configuration changed.');
        // Drop a stale account immediately. Bound repeated rejections by the usual backoff.
        requireSnapshot = true;
        disconnect();
        void connect();
      });
    }
    stream.addEventListener('signed-out', () => {
      if (source === stream) signOut();
    });
    stream.addEventListener('forbidden', () => {
      if (source === stream) stop(options.denied, 403);
    });
    stream.onerror = lost;
    for (const name of options.events ?? ['snapshot']) {
      stream.addEventListener(name, (event) => {
        if (source !== stream || !(event instanceof MessageEvent)) return;
        try {
          const reported = options.receive(JSON.parse(event.data), name, event.lastEventId);
          if (reported !== undefined) intervalMs = heartbeatInterval(reported);
          if (intervalMs === undefined) throw new Error('Missing live update interval.');
          // Heartbeats alone must never keep an empty view loading indefinitely.
          if (firstUpdateAt === undefined) {
            requireSnapshot = false;
            reconnects.delete(reconnect);
            stream.addEventListener('heartbeat', heartbeat);
            firstUpdateAt = performance.now();
            finishRetry();
          }
          clearFailure();
          heartbeat();
        } catch (error) {
          requireSnapshot = true;
          handleFailure(error);
        }
      });
    }
  }

  async function connect(manual = false) {
    if (stopped || paused || document.hidden || request) return;
    if (manual) disconnect();
    const controller = new AbortController();
    request = controller;
    try {
      const signal = readSignal(controller.signal);
      const seconds = await options.prepare(signal, requireSnapshot || manual);
      signal.throwIfAborted();
      const intervalMs = seconds === null ? undefined : heartbeatInterval(seconds);
      request = undefined;
      const stream = new EventSource(options.url);
      source = stream;
      listen(stream, intervalMs);
      // Opening EventSource doesn't guarantee the first update will be usable.
      if (manual) {
        return new Promise<void>((resolve) => {
          resolveRetry = resolve;
        });
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      requireSnapshot = true;
      handleFailure(error);
    }
  }

  function visibility() {
    // A restored tab may still hold an EventSource from before it was suspended.
    if (document.hidden || source) disconnect();
    if (!document.hidden) reconnect();
  }

  function connectivity() {
    if (paused || stopped || document.hidden) return;
    if (!navigator.onLine) failed('The browser is offline.');
    else if (!source && !reconnects.has(reconnect)) reconnect();
  }

  document.addEventListener('visibilitychange', visibility);
  window.addEventListener('offline', connectivity);
  window.addEventListener('online', connectivity);
  void connect();
  return {
    retry,
    // A connected stream may be reporting an offline node. Request a fresh snapshot.
    refresh: () => connect(true),
    pause() {
      if (paused || stopped) return;
      paused = true;
      disconnect();
      retryDelayMs = initialDelayMs;
      clearFailure();
    },
    resume() {
      if (!paused || stopped) return;
      paused = false;
      void connect();
    },
    close,
  };
}
