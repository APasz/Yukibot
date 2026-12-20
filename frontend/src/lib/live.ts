import { ApiError, errorMessage, sessionExpired } from './api';
import { redirectToSignIn } from './signin';

type LiveOptions = {
  url: URL;
  prepare: (signal: AbortSignal) => Promise<number>;
  receive: (value: unknown, event: string) => void;
  events?: string[];
  onDisconnect: () => void;
  onFailure?: (message: string, retry: () => void) => void;
  onStop: (message: string) => void;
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

  function disconnect() {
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
  }

  function stop(message: string) {
    close();
    options.onStop(message);
  }

  function signOut() {
    stop('Your session has expired.');
    (options.onSignOut ?? redirectToSignIn)();
  }

  function failed(message: string) {
    disconnect();
    if (stopped || paused || document.hidden) return;
    const delay = Math.min(30_000, 2_000 * 2 ** failures);
    if (delay < 30_000) failures++;
    timer = setTimeout(connect, delay);
    options.onFailure?.(message, connect);
  }

  async function connect() {
    if (stopped || paused || document.hidden) return;
    disconnect();
    const controller = new AbortController();
    request = controller;
    try {
      const seconds = await options.prepare(
        AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)]),
      );
      if (controller.signal.aborted) return;
      request = undefined;
      const stream = new EventSource(options.url);
      source = stream;
      const lost = () => {
        if (source === stream) failed('Live updates paused. Showing cached data.');
      };
      const heartbeat = () => {
        if (source !== stream) return;
        clearTimeout(timer);
        timer = setTimeout(lost, seconds * 3000);
      };
      heartbeat();
      stream.addEventListener('heartbeat', heartbeat);
      stream.addEventListener('signed-out', () => {
        if (source === stream) signOut();
      });
      stream.addEventListener('forbidden', () => {
        if (source === stream) stop(options.denied);
      });
      stream.onerror = lost;
      for (const name of options.events ?? ['snapshot']) {
        stream.addEventListener(name, (event) => {
          if (source !== stream || !(event instanceof MessageEvent)) return;
          try {
            options.receive(JSON.parse(event.data), name);
            failures = 0;
            heartbeat();
          } catch (error) {
            failed(errorMessage(error));
          }
        });
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      if (sessionExpired(error)) return signOut();
      if (error instanceof ApiError && [403, 404, 422].includes(error.status))
        return stop(error.message);
      failed(errorMessage(error));
    }
  }

  function visibility() {
    if (document.hidden) disconnect();
    else void connect();
  }
  document.addEventListener('visibilitychange', visibility);
  void connect();
  return {
    retry: connect,
    pause() {
      if (paused || stopped) return;
      paused = true;
      disconnect();
    },
    resume() {
      if (!paused || stopped) return;
      paused = false;
      void connect();
    },
    close,
  };
}
