import type { NotificationSnapshot, NotificationView } from './center';

const messagePreviewLength = 180;
const relativeTime = new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' });
const dayFormat = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' });
export const historyDateFormat = new Intl.DateTimeFormat(undefined, {
  dateStyle: 'full',
  timeStyle: 'medium',
});

/** Keep active work accessible even when newer entries fill the recent history window. */
export function historyEntries(
  snapshot: NotificationSnapshot,
): ReadonlyMap<string, NotificationView> {
  const entries = new Map(snapshot.history.map((entry) => [entry.id, entry]));
  for (const entry of snapshot.active) entries.set(entry.id, entry);
  return entries;
}

export function historyMessage(message: string): string {
  const compact = message.replace(/\s+/gu, ' ').trim();
  if (compact.length <= messagePreviewLength) return compact;
  const characters = Array.from(compact);
  return characters.length > messagePreviewLength
    ? `${characters
        .slice(0, messagePreviewLength - 1)
        .join('')
        .trimEnd()}…`
    : compact;
}

export function historyTime(timestamp: number, now: number): string {
  const seconds = Math.max(0, (now - timestamp) / 1000);
  if (seconds < 60) return 'Just now';
  if (seconds < 3600) return relativeTime.format(-Math.floor(seconds / 60), 'minute');
  if (seconds < 86400) return relativeTime.format(-Math.floor(seconds / 3600), 'hour');
  if (seconds < 604800) return relativeTime.format(-Math.floor(seconds / 86400), 'day');
  return dayFormat.format(timestamp);
}

function dayKey(date: Date): string {
  return `${date.getFullYear()}-${date.getMonth()}-${date.getDate()}`;
}

/** Group by arrival day, so later dismissal or operation updates do not move a row. */
export function groupHistory(notifications: readonly NotificationView[], now: number) {
  const today = new Date(now);
  const yesterday = new Date(now);
  yesterday.setDate(yesterday.getDate() - 1);
  const todayKey = dayKey(today);
  const yesterdayKey = dayKey(yesterday);
  const groups = new Map<
    string,
    { key: string; label: string; notifications: NotificationView[] }
  >();
  for (const notification of notifications) {
    const date = new Date(notification.created_at_ms);
    const key = dayKey(date);
    let group = groups.get(key);
    if (!group) {
      group = {
        key,
        label:
          key === todayKey ? 'Today' : key === yesterdayKey ? 'Yesterday' : dayFormat.format(date),
        notifications: [],
      };
      groups.set(key, group);
    }
    group.notifications.push(notification);
  }
  return [...groups.values()];
}

export function historyOrder(notifications: readonly NotificationView[]): string[] {
  return [...notifications]
    .sort((left, right) => right.created_at_ms - left.created_at_ms)
    .map(({ id }) => id);
}
