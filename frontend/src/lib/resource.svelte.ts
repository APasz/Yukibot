import { getAbortSignal } from 'svelte';
import { ApiError, readSignal } from './api';
import { useRecovery } from './notifications';

/** Cancel obsolete loads when the tab, identity or connection changes. */
export function resource<T>(
  label: string,
  enabled: () => boolean,
  fetch: (signal: AbortSignal) => Promise<T>,
) {
  let data = $state.raw<T | null>(null);
  let failed = $state(false);
  let loading = $state(false);
  let lifetime: AbortSignal | undefined;
  const notice = useRecovery().load(label, reload);

  function reload() {
    if (lifetime && !lifetime.aborted && !loading && enabled()) return load(lifetime);
  }

  async function load(view: AbortSignal) {
    loading = true;
    failed = false;
    try {
      const value = await fetch(readSignal(view));
      if (view.aborted) return;
      data = value;
      notice.clear();
    } catch (cause) {
      if (view.aborted) return;
      if (cause instanceof ApiError && [401, 403, 404].includes(cause.status)) data = null;
      failed = true;
      notice.failed(cause);
    } finally {
      if (!view.aborted) loading = false;
    }
  }

  $effect(() => {
    if (!enabled()) {
      loading = false;
      failed = false;
      notice.clear();
      return;
    }
    lifetime = getAbortSignal();
    void load(lifetime);
  });
  return {
    get data() {
      return data;
    },
    get failed() {
      return failed;
    },
    get retry() {
      return failed ? notice.fallback : undefined;
    },
    get loading() {
      return loading;
    },
    reload,
  };
}
