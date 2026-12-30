import { get } from 'svelte/store';
import type { components } from '../generated/api';
import { validateTransferSnapshot } from '../generated/transfer-validator';
import { api, ApiError, validatedData } from './api';
import { watchLive } from './live';
import type { NotificationCenter, NotificationView, ProgressUpdate } from './notifications/center';
import type { OperationInput, OperationNotification } from './notifications/contracts';
import { textLimits } from './notifications/contracts';
import { historyEntries } from './notifications/history';

export type Transfer = components['schemas']['TransferStatus'];
type Snapshot = components['schemas']['TransferSnapshot'];
const prefix = 'transfer:';
const cancelCommand = 'transfer.cancel';
const filenameSuffixLength = 24;
const phases = {
  preparing: 'running',
  transferring: 'running',
  processing: 'running',
  ready: 'succeeded',
  succeeded: 'succeeded',
  failed: 'failed',
  cancelled: 'cancelled',
} satisfies Record<Transfer['phase'], OperationNotification['phase']>;

function message(item: Transfer): string {
  const upload = item.direction === 'upload';
  switch (item.phase) {
    case 'preparing':
      return upload ? 'Preparing upload' : 'Preparing download';
    case 'transferring':
      return upload ? 'Uploading' : 'Downloading';
    case 'processing':
      return 'Processing upload';
    case 'ready':
      return 'Ready for review';
    case 'succeeded':
      return upload ? 'Uploaded' : 'Transfer sent';
    case 'failed':
      return item.failure ?? (upload ? 'Upload failed' : 'Download failed');
    case 'cancelled':
      return upload ? 'Upload cancelled' : 'Download cancelled';
  }
}

export function transferNotice(item: Transfer, cancel = cancelCommand): OperationInput {
  const title = Array.from(item.label);
  const limit = textLimits.title;
  const running = phases[item.phase] === 'running';
  const notice: OperationInput = {
    id: prefix + item.id,
    context: { node: item.node, app: item.app, operation_id: item.id },
    title:
      title.length > limit
        ? title.slice(0, limit - filenameSuffixLength - 1).join('') +
          '…' +
          title.slice(-filenameSuffixLength).join('')
        : item.label,
    message: message(item),
    phase: phases[item.phase],
    progress:
      item.phase === 'transferring' ? item.progress : running ? { kind: 'indeterminate' } : null,
  };
  if (title.length > limit) notice.details = item.label;
  if (item.phase === 'transferring' || item.phase === 'preparing')
    notice.actions = [{ kind: 'command', id: cancel, label: 'Cancel', dismiss_on_success: false }];
  if (item.phase === 'failed' && item.retry_path)
    notice.actions = [
      { kind: 'link', id: 'transfer.retry', url: item.retry_path, label: 'Retry', new_tab: true },
    ];
  return notice;
}

function runningTransfer(entry: NotificationView): boolean {
  return (
    entry.id.startsWith(prefix) &&
    entry.notification.kind === 'operation' &&
    entry.notification.phase === 'running'
  );
}

/** Update only changed cards. Retained results reconcile missed completions without replaying history. */
export function transferFeed(center: NotificationCenter) {
  const running = new Set<string>();
  for (const entry of historyEntries(get(center)).values()) {
    if (runningTransfer(entry)) running.add(entry.id.slice(prefix.length));
  }
  let previous: Map<string, Transfer> | undefined;
  return (snapshot: Snapshot, event: 'snapshot' | 'active' = 'snapshot') => {
    if (snapshot.owner_id !== center.ownerId) throw new ApiError(403, 'Transfer account changed.');
    // Active-only deliveries omit unchanged results. A full snapshot bounds the retained map.
    const current = new Map<string, Transfer>();
    const updates: ProgressUpdate[] = [];
    if (event === 'active' && previous) {
      for (const [id, item] of previous) {
        if (!running.has(id)) current.set(id, item);
      }
    }
    for (const item of snapshot.items) {
      const { id } = item;
      current.set(id, item);
      const last = previous?.get(id);
      const active = phases[item.phase] === 'running';
      if (!previous && !active && !running.has(id)) continue;
      if (
        last?.phase === item.phase &&
        last.label === item.label &&
        last.failure === item.failure &&
        last.retry_path === item.retry_path
      ) {
        if (
          item.phase === 'transferring' &&
          (last.progress.transferred !== item.progress.transferred ||
            last.progress.total !== item.progress.total)
        )
          updates.push({ id: prefix + id, progress: item.progress });
        continue;
      }
      const resumed = active && last?.phase === 'failed';
      if (!last || resumed || center.hasNotification(prefix + id))
        center.operation(transferNotice(item), { resumeRestored: true });
      if (active) running.add(id);
      else running.delete(id);
    }
    for (const id of running) {
      if (current.has(id)) continue;
      if (center.hasNotification(prefix + id))
        center.update(prefix + id, {
          phase: 'failed',
          message: 'The transfer result is no longer available.',
          progress: null,
          actions: [],
        });
      running.delete(id);
    }
    // A phase change above can evict an archived card while handling this snapshot.
    if (updates.length)
      center.updateProgressBatch(updates.filter(({ id }) => center.hasNotification(id)));
    previous = current;
  };
}

export function watchTransfers(center: NotificationCenter) {
  const reconcile = transferFeed(center);
  let initialized = false;
  function receive(value: unknown, event = 'snapshot') {
    if (event === 'active' && !initialized) throw new Error('Missing initial transfer snapshot.');
    if ((event !== 'active' && event !== 'snapshot') || !validateTransferSnapshot(value))
      throw new Error('Invalid transfer snapshot.');
    reconcile(value, event);
    initialized = true;
    return value.heartbeat_seconds;
  }
  const unregister = center.registerAction(cancelCommand, async ({ notification }) => {
    const transferId = notification.context.operation_id;
    if (!transferId) throw new Error('Missing transfer ID.');
    const reply = await api.POST('/api/transfers/{transfer_id}/cancel', {
      params: { path: { transfer_id: transferId } },
    });
    if (!reply.response.ok) validatedData(reply);
  });
  const live = watchLive({
    url: new URL('/api/transfers/events', location.origin),
    events: ['snapshot', 'active'],
    denied: 'Transfer access changed.',
    async prepare(signal, requireSnapshot) {
      // Subscribing already emits the full account snapshot. A failed stream
      // falls back to HTTP for progress and explicit authorization errors.
      if (!requireSnapshot) return null;
      const snapshot = validatedData(await api.GET('/api/transfers', { signal }));
      signal.throwIfAborted();
      return receive(snapshot);
    },
    receive,
    onDisconnect() {
      initialized = false;
    },
    // The page owns sign-in recovery. Redirecting here would discard unsaved editor drafts.
    onSignOut() {},
    onStop() {
      unregister();
      for (const entry of get(center).active) {
        if (runningTransfer(entry)) center.suspend(entry.id);
      }
    },
  });
  return () => {
    live.close();
    unregister();
  };
}
