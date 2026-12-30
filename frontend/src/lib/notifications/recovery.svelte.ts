import { createContext, onDestroy } from 'svelte';
import { on } from 'svelte/events';
import { fromStore } from 'svelte/store';
import { ApiError, errorMessage } from '../api';
import { truncateMessage } from './contracts';
import { retryNotices } from './retry.svelte';
import { notificationsFor } from './runtime';

/** A skipped read must never turn a later background failure into a manual retry. */
type RecoveryRetry = () => Promise<void> | 'deferred' | undefined;

interface Failure {
  label: string;
  live: boolean;
  message: string;
  status?: number;
  retry: RecoveryRetry;
  retryFailed: boolean;
  onRepeat?: (failure: Failure) => void;
}

const list = new Intl.ListFormat('en');
const [useRecovery, setRecovery] = createContext<ReturnType<typeof recoveryNotices>>();

/** One notification for the page's disconnected streams and outstanding reads. */
function recoveryNotices(owner: () => string | null) {
  const center = $derived(notificationsFor(owner()));
  const notices = retryNotices(() => center, 'recovery');
  const connectionKey = 'connection';
  const snapshot = $derived(fromStore(center));
  const visible = $derived.by(() => {
    const id = notices.id(connectionKey);
    return snapshot.current.visible.some((view) => view.id === id);
  });
  const pending = new Map<symbol, Failure>();

  $effect(() => {
    center;
    const unsubscribe = on(window, 'offline', () => {
      let changed = false;
      for (const item of pending.values()) {
        if (item.retryFailed) {
          item.retryFailed = false;
          changed = true;
        }
      }
      if (changed) update();
    });
    return () => {
      unsubscribe();
      pending.clear();
      notices.clearAll();
    };
  });

  async function retry() {
    let reloading = false;
    const startedOnline = navigator.onLine;
    function repeated(item: Failure) {
      // Offline retries can reach a local Portal, but reloading could strand a draft.
      if (!startedOnline || !navigator.onLine) return;
      if (!item.retryFailed) {
        item.retryFailed = true;
        update();
      } else if (!reloading) {
        reloading = true;
        location.reload();
      }
    }

    async function attempt(item: Failure) {
      if (item.onRepeat) return;
      item.onRepeat = repeated;
      let request: ReturnType<RecoveryRetry>;
      try {
        request = item.retry();
        if (request && request !== 'deferred') await request;
      } finally {
        if (request !== 'deferred') item.onRepeat = undefined;
      }
    }

    await Promise.all([...pending.values()].map(attempt));
  }

  function update(reopen = false) {
    if (!pending.size) return notices.clear(connectionKey);
    const streams = new Set<string>();
    const loads = new Set<string>();
    const details = new Set<string>();
    let warnReload = false;
    for (const { label, live, message, retryFailed } of pending.values()) {
      (live ? streams : loads).add(label);
      if (message.trim()) details.add(message);
      warnReload ||= retryFailed;
    }
    const message = [
      streams.size ? `${list.format(streams)} will reconnect automatically.` : '',
      loads.size ? `Choose Retry to load ${list.format(loads)}.` : '',
      warnReload
        ? 'If Retry fails the same way again, the page will reload. Save your work first.'
        : '',
    ]
      .filter(Boolean)
      .join(' ');
    notices.show(connectionKey, message, retry, {
      reopen,
      title: streams.size ? 'Connection interrupted' : 'Unable to load',
      tone: streams.size ? 'warning' : 'negative',
      details: details.size ? truncateMessage([...details].join('\n')) : null,
    });
  }

  function source(label: string, live: boolean) {
    const key = Symbol(label);
    function clear() {
      if (pending.delete(key)) update();
    }
    function failed(message: string, retry: RecoveryRetry, status?: number) {
      const previous = pending.get(key);
      if (previous?.message === message && previous.status === status) {
        previous.retry = retry;
        const repeated = previous.onRepeat;
        previous.onRepeat = undefined;
        repeated?.(previous);
        return;
      }
      pending.set(key, { label, live, message, status, retry, retryFailed: false });
      // A new load may need manual recovery even if the user dismissed a stream outage.
      update(!live && !previous);
    }
    return { failed, clear };
  }

  return {
    stream(label: string) {
      const notice = source(label, true);
      return { onFailure: notice.failed, onClearFailure: notice.clear };
    },
    load(label: string, retry: RecoveryRetry) {
      const notice = source(label, false);
      let destroyed = false;
      async function retryLocally() {
        if (destroyed) return;
        // An explicit retry starts a new attempt, even after a dismissed failure.
        notice.clear();
        await retry();
      }
      onDestroy(() => {
        destroyed = true;
        notice.clear();
      });
      return {
        failed(cause: unknown) {
          if (!destroyed)
            notice.failed(
              errorMessage(cause),
              retry,
              cause instanceof ApiError ? cause.status : undefined,
            );
        },
        // A dismissed or queued toast must not leave a view without a retry control.
        get fallback() {
          return visible ? undefined : retryLocally;
        },
        clear: notice.clear,
      };
    },
  };
}

export function provideRecovery(owner: () => string | null) {
  return setRecovery(recoveryNotices(owner));
}

export { useRecovery };
