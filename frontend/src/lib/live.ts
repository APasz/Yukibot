import { ApiError, errorMessage, sessionExpired } from './api';
import { redirectToSignIn } from './signin';

type LiveOptions = {
  url: URL;
  prepare: (signal: AbortSignal) => Promise<number>;
  receive: (value: unknown, event: string) => void;
  events?: string[];
  onDisconnect: () => void;
  onFailure?: (message: string, retry: () => Promise<void>, status?: number) => void;
  onClearFailure?: () => void;
  onStop: (message: string, status: number) => void;
  onSignOut?: () => void;
  initiallyPaused?: boolean;
  denied: string;
};

/** Own one visible-tab stream. Every retry bootstraps a fresh, authorised snapshot. */
export function watchLive(options: LiveOptions) {
  let stopped = false;
  let paused = options.initiallyPaused ?? false;
  let source: EventSource | undefined;
  let request: AbortController | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let failures = 0;
  let resolveRetry: (() => void) | undefined;

  function finishRetry() {
    resolveRetry?.();
    resolveRetry = undefined;
  }

  function clearFailure() {
    if (!failures) return;
    failures = 0;
    options.onClearFailure?.();
  }

  function disconnect() {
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

  function failed(message: string, status?: number) {
    disconnect();
    if (stopped || paused || document.hidden) return;
    const delay = Math.min(30_000, 2_000 * 2 ** failures);
    if (delay < 30_000) failures++;
    timer = setTimeout(connect, delay);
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

  async function connect(manual = false) {
    if (stopped || paused || document.hidden || request) return;
    disconnect();
    const controller = new AbortController();
    request = controller;
    try {
      const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)]);
      const seconds = await options.prepare(signal);
      signal.throwIfAborted();
      if (!Number.isFinite(seconds) || seconds <= 0)
        throw new Error('Invalid live update interval.');
      request = undefined;
      const stream = new EventSource(options.url);
      source = stream;
      const lost = () => {
        if (source === stream) failed('The connection to live updates was interrupted.');
      };
      const heartbeat = () => {
        if (source !== stream) return;
        clearTimeout(timer);
        timer = setTimeout(lost, seconds * 3000);
      };
      heartbeat();
      stream.addEventListener('signed-out', () => {
        if (source === stream) signOut();
      });
      stream.addEventListener('forbidden', () => {
        if (source === stream) stop(options.denied, 403);
      });
      stream.onerror = lost;
      let received = false;
      for (const name of options.events ?? ['snapshot']) {
        stream.addEventListener(name, (event) => {
          if (source !== stream || !(event instanceof MessageEvent)) return;
          try {
            options.receive(JSON.parse(event.data), name);
            // Heartbeats alone must never keep an empty view loading indefinitely.
            if (!received) {
              stream.addEventListener('heartbeat', heartbeat);
              received = true;
              finishRetry();
            }
            clearFailure();
            heartbeat();
          } catch (error) {
            handleFailure(error);
          }
        });
      }
      // Opening EventSource doesn't guarantee the first update will be usable.
      if (manual) {
        return new Promise<void>((resolve) => {
          resolveRetry = resolve;
        });
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      handleFailure(error);
    }
  }

  function visibility() {
    if (document.hidden) disconnect();
    else void connect();
  }
  document.addEventListener('visibilitychange', visibility);
  void connect();
  return {
    retry,
    // A connected stream may be reporting an offline node. Request a fresh snapshot.
    refresh: () => connect(true),
    pause() {
      if (paused || stopped) return;
      paused = true;
      disconnect();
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
