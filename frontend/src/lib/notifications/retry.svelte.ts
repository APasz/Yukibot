import { onDestroy } from 'svelte';
import { randomId } from '../id';
import type { NotificationCenter, NotificationHandle } from './center';
import { truncateMessage, type MessageInput, type NotificationAction } from './contracts';

export type Retry = () => void | Promise<void>;
interface RetryOptions extends Pick<MessageInput, 'title' | 'tone' | 'details'> {
  reopen?: boolean;
  retryLabel?: string;
  link?: Extract<NotificationAction, { kind: 'link' }>;
}

interface RetryNotice {
  center: NotificationCenter;
  handle: NotificationHandle;
  actionId: string;
  retry: Retry;
  unregister: () => void;
}

/** Page-owned recovery actions; repeated failures update one notice until recovery. */
export function retryNotices(center: () => NotificationCenter, namespace: string) {
  const notices = new Map<string, RetryNotice>();
  let destroyed = false;

  function clear(key: string): void {
    const notice = notices.get(key);
    if (!notice) return;
    notice.handle.dismiss();
    notice.unregister();
    notices.delete(key);
  }

  function clearAll(): void {
    for (const key of notices.keys()) clear(key);
  }

  function show(key: string, message: string, retry: Retry, options: RetryOptions = {}): void {
    if (destroyed) return;
    const current = center();
    const { reopen, retryLabel = 'Retry', link, ...content } = options;
    let notice = notices.get(key);
    if (notice && (notice.center !== current || (reopen && !current.isActive(notice.handle.id)))) {
      clear(key);
      notice = undefined;
    }
    if (notice && !current.hasNotification(notice.handle.id)) {
      notice.unregister();
      return;
    }
    const actionId = notice?.actionId ?? `${namespace}.retry.${randomId()}`;
    const input: MessageInput = {
      ...content,
      tone: options.tone ?? 'negative',
      message: truncateMessage(message),
      preset: 'persistent',
      actions: [
        ...(link ? [link] : []),
        { kind: 'command', id: actionId, label: retryLabel, dismiss_on_success: false },
      ],
    };
    if (notice) {
      notice.retry = retry;
      current.notify({ ...input, id: notice.handle.id });
      return;
    }
    const unregister = current.registerAction(actionId, () => notices.get(key)?.retry());
    try {
      notices.set(key, {
        center: current,
        handle: current.notify(input),
        actionId,
        retry,
        unregister,
      });
    } catch (error) {
      unregister();
      throw error;
    }
  }

  onDestroy(() => {
    destroyed = true;
    clearAll();
  });
  return { show, clear, clearAll, id: (key: string) => notices.get(key)?.handle.id };
}
