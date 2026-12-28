import { getAbortSignal, onDestroy, untrack } from 'svelte';
import { api, ApiError, errorMessage, readSignal } from '../../api';
import { randomId } from '../../id';
import { notificationsFor, truncateMessage, useRecovery } from '../../notifications';
import { updatePath, type InstancePath } from '../api';
import { offlineChangeBlock, type Runtime, type WorkspaceSnapshot } from '../model';
import { result } from '../requests';
import { attemptLabel, type Attempt, type Catalogue, type Command } from './model';

interface Context {
  path: InstancePath;
  userId: string;
  enabled: boolean;
  open: boolean;
  unavailable: boolean;
  runtime: Runtime;
  progress: WorkspaceSnapshot['update'];
  show: () => void;
}

// Portal allows up to 45 seconds for a publisher check.
const publisherTimeout = 60_000;
const pollInterval = 2_000;
const backgroundInterval = 8_000;

export type UpdateSession = ReturnType<typeof gameUpdate>;

/** An operation belongs to the node, so following it outlives the drawer. */
export function gameUpdate(context: Context) {
  let catalogue = $state.raw<Catalogue>();
  let phase = $state<'releases' | 'tracking' | 'result'>('releases');
  let read = $state<'idle' | 'loading' | 'failed' | 'denied'>('idle');
  let submitting = $state(false);
  let recovery = $state(false);
  let outputOpen = $state(false);
  let request = $state(0);
  let manualRefresh = false;
  let lastResult: number | undefined;
  let unregister: (() => void) | undefined;
  let disposed = false;
  const notice = useRecovery().load('Game update', retry);
  const streaming = $derived(!!context.progress);
  const failed = $derived(read === 'failed' || read === 'denied');
  const serverBlock = $derived(offlineChangeBlock(context.runtime.state));
  const idle = $derived(serverBlock === undefined);
  const blocked = $derived(idle && context.runtime.start_stop?.action === null);
  const busy = $derived(submitting || phase === 'tracking' || streaming);
  const canReview = $derived(
    context.enabled &&
      context.open &&
      !context.unavailable &&
      idle &&
      phase === 'releases' &&
      !busy &&
      read === 'idle' &&
      catalogue?.blocked === null,
  );
  const followingOutput = $derived(context.open && streaming && outputOpen);

  function clearResultAction() {
    unregister?.();
    unregister = undefined;
  }

  onDestroy(() => {
    disposed = true;
    clearResultAction();
  });

  function retry() {
    if (!context.enabled || context.unavailable || submitting) return;
    if (read === 'denied') read = 'idle';
    request++;
    return 'deferred' as const;
  }

  function refresh() {
    if (phase === 'tracking' || submitting) return;
    manualRefresh = phase === 'releases';
    catalogue = undefined;
    phase = 'releases';
    retry();
  }

  function notify(attempt: Attempt) {
    const center = notificationsFor(context.userId);
    const id = context.open ? undefined : `update.result.${randomId()}`;
    if (id) {
      unregister = center.registerAction(id, () => {
        phase = 'result';
        context.show();
      });
    }
    center.notify({
      message: `${attemptLabel(attempt)}.`,
      tone: attempt.state === 'succeeded' ? 'positive' : 'negative',
      actions: id ? [{ kind: 'command', id, label: 'View result', dismiss_on_success: true }] : [],
    });
  }

  function receive(data: Catalogue) {
    const { attempt, info } = data;
    catalogue = context.open ? data : undefined;
    recovery = info.recovery_required;
    if (!data.can_view_logs) outputOpen = false;
    if (attempt?.state === 'running') {
      clearResultAction();
      phase = 'tracking';
      return;
    }
    outputOpen = false;
    if (!attempt || attempt.state === 'idle') {
      phase = 'releases';
      clearResultAction();
      return;
    }

    // A local read can beat the shared stream, or return a historical attempt on open.
    const finished = attempt.finished_at_unix_ms ?? attempt.started_at_unix_ms;
    const fresh = finished == null || finished !== lastResult;
    if (fresh) clearResultAction();
    if (phase === 'tracking') {
      phase = context.open ? 'result' : 'releases';
      if (fresh) notify(attempt);
    } else if (phase === 'result' && fresh && lastResult != null) {
      phase = 'releases';
    }
    lastResult = finished ?? undefined;
  }

  $effect(() => {
    if (context.open && context.enabled) return;
    untrack(() => {
      catalogue = undefined;
      manualRefresh = false;
      outputOpen = false;
      read = 'idle';
      notice.clear();
      if (phase === 'result') phase = 'releases';
      if (!context.enabled) {
        clearResultAction();
        phase = 'releases';
        recovery = false;
      }
    });
  });

  $effect(() => {
    const open = context.open;
    const active = streaming;
    const checkGuard = blocked;
    const logs = followingOutput;
    // Re-read local blockers when the server starts or stops, never on percentage changes.
    idle;
    request;
    if (!context.enabled || submitting) return;
    if (context.unavailable) {
      // The shared stream can resume with different access to the running job's output.
      untrack(() => {
        if (catalogue?.attempt?.state === 'running') {
          catalogue = undefined;
          outputOpen = false;
        }
      });
      return;
    }
    const signal = getAbortSignal();
    let timer: ReturnType<typeof setTimeout> | undefined;

    async function load(refresh: boolean | 'auto') {
      if (signal.aborted) return;
      read = 'loading';
      try {
        const data = result(
          await api.GET(`${updatePath}/catalogue`, {
            params: { path: context.path, query: { refresh } },
            signal: readSignal(signal, refresh ? publisherTimeout : undefined),
          }),
        );
        if (signal.aborted) return;
        read = 'idle';
        notice.clear();
        manualRefresh = false;
        receive(data);
      } catch (error) {
        if (signal.aborted) return;
        read = 'failed';
        if (error instanceof ApiError && [401, 403, 404].includes(error.status)) {
          // Drop restricted content and wait for an explicit retry or a new view.
          read = 'denied';
          catalogue = undefined;
          outputOpen = false;
          phase = 'releases';
          recovery = false;
          clearResultAction();
        }
        notice.failed(error);
      }
      // Shared progress is sufficient unless the operator is inspecting private output.
      if (phase === 'tracking' && (!active || logs || read === 'failed'))
        timer = setTimeout(
          () => void load(false),
          open && !document.hidden ? pollInterval : backgroundInterval,
        );
    }

    untrack(() => {
      if (read === 'denied') return;
      if (read === 'loading') read = 'idle';
      if (active) {
        // Shared progress can lag the local result. Only a confirmed attempt supersedes it.
        phase = 'tracking';
        if (!open || (!logs && catalogue?.attempt?.state === 'running' && read !== 'failed'))
          return;
        if (catalogue?.attempt?.state !== 'running') catalogue = undefined;
      }
      // Revalidate a known launch guard on reconnect even if another operator cleared it.
      if (open || phase === 'tracking' || checkGuard || recovery)
        void load(open && phase === 'releases' && !catalogue ? manualRefresh || 'auto' : false);
    });
    return () => clearTimeout(timer);
  });

  async function start(body: Command) {
    if (!canReview || body.revision !== catalogue?.revision)
      throw new Error(
        'The installation is no longer ready. Refresh the releases and review again.',
      );
    submitting = true;
    try {
      result(
        await api.POST(`${updatePath}/start`, {
          params: { path: context.path },
          body,
          signal: AbortSignal.timeout(publisherTimeout),
        }),
      );
      if (disposed || !context.enabled) return;
      clearResultAction();
      catalogue = undefined;
      phase = 'tracking';
    } catch (error) {
      if (disposed || !context.enabled) return;
      // Validation and stale revisions need a correction in the review form.
      if (error instanceof ApiError && [400, 412, 422].includes(error.status)) throw error;
      notificationsFor(context.userId).notify({
        message: truncateMessage(errorMessage(error)),
        tone: 'negative',
      });
    } finally {
      submitting = false;
    }
  }

  return {
    get data() {
      return catalogue;
    },
    get busy() {
      return busy;
    },
    get serverBlock() {
      return serverBlock;
    },
    get canReview() {
      return canReview;
    },
    get submitting() {
      return submitting;
    },
    get failed() {
      return failed;
    },
    get retry() {
      return failed ? notice.fallback : undefined;
    },
    get report() {
      return phase !== 'releases';
    },
    get recovery() {
      return recovery;
    },
    set outputOpen(open: boolean) {
      outputOpen = open;
    },
    refresh,
    start,
  };
}
