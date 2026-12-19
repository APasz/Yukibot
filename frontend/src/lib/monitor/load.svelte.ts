import { errorMessage } from '../api';

/** Cancel obsolete loads when the tab, identity or connection changes. */
export function resource<T>(enabled: () => boolean, fetch: (signal: AbortSignal) => Promise<T>) {
  let data = $state.raw<T | null>(null);
  let error = $state<string | null>(null);
  let loading = $state(false);
  let revision = $state(0);
  $effect(() => {
    revision;
    loading = false;
    if (!enabled()) return;
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30_000)]);
    loading = true;
    error = null;
    fetch(signal)
      .then((value) => {
        if (!controller.signal.aborted) data = value;
      })
      .catch((cause) => {
        if (!controller.signal.aborted) error = errorMessage(cause);
      })
      .finally(() => {
        if (!controller.signal.aborted) loading = false;
      });
    return () => controller.abort();
  });
  return {
    get data() {
      return data;
    },
    get error() {
      return error;
    },
    get loading() {
      return loading;
    },
    reload() {
      revision++;
    },
  };
}
