import { describe, expect, it } from 'vitest';
import { NotificationCenter, type NotificationView } from './center';
import { groupHistory, historyEntries, historyMessage, historyOrder, historyTime } from './history';

describe('notification history presentation', () => {
  it('includes every active notification without duplicating entries or expanding stored history', () => {
    const center = new NotificationCenter({
      ownerId: 'history-test',
      settings: { history_limit: 1, max_visible: 1 },
    });
    const running = center.operation({ message: 'Still running' });
    const queued = center.notify({ message: 'Queued', tone: 'negative' });
    const archived = center.notify({ message: 'Archived' });
    archived.dismiss();
    const unsubscribe = center.subscribe((snapshot) => {
      expect(snapshot.history).toHaveLength(1);
      expect(snapshot.history[0]?.id).toBe(archived.id);
      expect(snapshot.active.map(({ id }) => id)).toEqual([queued.id, running.id]);
      const entries = historyEntries(snapshot);
      expect([...entries.keys()].sort()).toEqual([running.id, queued.id, archived.id].sort());
      expect(entries.get(queued.id)).toBe(snapshot.visible[0]);
    });
    unsubscribe();
  });

  it('summarizes multiline and Unicode messages without breaking characters', () => {
    expect(historyMessage('  First\n\tsecond  ')).toBe('First second');
    expect(historyMessage('🦊'.repeat(181))).toBe(`${'🦊'.repeat(179)}…`);
    expect(historyMessage('🦊'.repeat(180))).toBe('🦊'.repeat(180));
  });

  it('uses relative arrival times and tolerates clock skew', () => {
    const now = new Date(2026, 11, 17, 12).getTime();
    expect(historyTime(now + 60_000, now)).toBe('Just now');
    expect(historyTime(now - 59_999, now)).toBe('Just now');
    expect(historyTime(now - 60_000, now)).toContain('1 minute');
    expect(historyTime(now - 3_600_000, now)).toContain('1 hour');
    expect(historyTime(now - 86_400_000, now)).toBe(
      new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' }).format(-1, 'day'),
    );
    expect(historyTime(now - 604_800_000, now)).toContain('2026');
  });

  it('orders and groups by arrival date even after later updates', () => {
    const center = new NotificationCenter({ ownerId: 'history-test' });
    let entries: readonly NotificationView[] = [];
    const unsubscribe = center.subscribe((snapshot) => {
      entries = snapshot.history;
    });
    const first = center.notify({ message: 'Yesterday' });
    const second = center.notify({ message: 'Today' });
    const now = new Date(2026, 11, 17, 12).getTime();
    const yesterday = new Date(2026, 11, 16, 23).getTime();
    const rows = entries.map((entry) => ({
      ...entry,
      created_at_ms: entry.id === first.id ? yesterday : now,
      updated_at_ms: entry.id === first.id ? now + 1000 : now,
    }));
    expect(historyOrder(rows)).toEqual([second.id, first.id]);
    const ordered = historyOrder(rows).map((id) => rows.find((entry) => entry.id === id)!);
    const groups = groupHistory(ordered, now);
    expect(groups.map(({ label }) => label)).toEqual(['Today', 'Yesterday']);
    expect(groups[1]?.notifications[0]?.id).toBe(first.id);
    unsubscribe();
  });
});
