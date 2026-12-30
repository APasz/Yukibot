// @vitest-environment jsdom
import { get } from 'svelte/store';
import { expect, it, vi } from 'vitest';
import { validateTransferSnapshot } from '../generated/transfer-validator';
import { api } from './api';
import { NotificationCenter } from './notifications/center';
import * as signin from './signin';
import { stubEventSources } from './test-stream';
import { transferFeed, transferNotice, watchTransfers, type Transfer } from './transfers';

const streams = stubEventSources();

const download: Transfer = {
  id: 'a',
  direction: 'download',
  phase: 'transferring',
  node: 'Node',
  app: 'App',
  label: 'shared.zip',
  progress: { kind: 'bytes', transferred: 8, total: 16 },
  failure: null,
  retry_path: null,
};
const upload: Transfer = { ...download, id: 'b', direction: 'upload' };
const snapshot = (...items: Transfer[]) => ({ owner_id: '42', heartbeat_seconds: 15, items });

it('identifies the file once and names the current transfer stage', () => {
  expect(transferNotice(upload)).toMatchObject({ title: upload.label, message: 'Uploading' });
  expect(transferNotice(download)).toMatchObject({ title: download.label, message: 'Downloading' });
  expect(transferNotice({ ...download, phase: 'failed', failure: 'Disk full' }).message).toBe(
    'Disk full',
  );
});

it('recovers from a missing opening snapshot with an HTTP read and then resumes streaming', async () => {
  vi.useFakeTimers();
  const center = new NotificationCenter({ ownerId: '42' });
  const read = vi.fn(() => Response.json(snapshot(download)));
  const middleware = { onRequest: read };
  api.use(middleware);
  const close = watchTransfers(center);
  try {
    await Promise.resolve();
    streams[0]!.dispatchEvent(
      new MessageEvent('active', { data: JSON.stringify(snapshot(upload)) }),
    );
    expect(get(center).active).toHaveLength(0);
    await vi.advanceTimersByTimeAsync(2000);
    expect(read).toHaveBeenCalledWith(expect.objectContaining({ schemaPath: '/api/transfers' }));
    expect(center.isActive('transfer:a')).toBe(true);
    streams[1]!.snapshot(JSON.stringify(snapshot(download, upload)));
    expect(center.isActive('transfer:b')).toBe(true);
    expect(read).toHaveBeenCalledOnce();
  } finally {
    api.eject(middleware);
    close();
  }
});

it('leaves sign-in recovery to the page when transfer access expires', async () => {
  const center = new NotificationCenter({ ownerId: '42' });
  const other = center.operation({ message: 'Checking settings' });
  transferFeed(center)(snapshot(download));
  const redirect = vi.spyOn(signin, 'redirectToSignIn').mockImplementation(() => {});
  const getSnapshot = vi.spyOn(api, 'GET');
  const close = watchTransfers(center);
  try {
    expect(center.canInvoke('transfer.cancel')).toBe(true);
    await Promise.resolve();
    streams[0]!.snapshot(JSON.stringify(snapshot(download)));
    expect(getSnapshot).not.toHaveBeenCalled();
    streams[0]!.dispatchEvent(new Event('signed-out'));
    expect(center.canInvoke('transfer.cancel')).toBe(false);
    expect(redirect).not.toHaveBeenCalled();
    expect(get(center).active.map((entry) => entry.id)).toEqual([other.id]);
    transferFeed(center)(snapshot(download));
    expect(center.isActive('transfer:a')).toBe(true);
  } finally {
    close();
  }
});

it('publishes concurrent progress once and skips unchanged samples', () => {
  const center = new NotificationCenter({ ownerId: '42' });
  const receive = transferFeed(center);
  receive(snapshot(download, upload));
  const changed = vi.fn();
  const unsubscribe = center.subscribe(changed);
  changed.mockClear();
  const next = snapshot(
    { ...download, progress: { ...download.progress, transferred: 10 } },
    { ...upload, progress: { ...upload.progress, transferred: 12 } },
  );
  receive(next, 'active');
  receive(next, 'active');
  expect(changed).toHaveBeenCalledTimes(1);
  expect(get(center).active).toMatchObject([
    { notification: { progress: { transferred: 10 } } },
    { notification: { progress: { transferred: 12 } } },
  ]);
  unsubscribe();
});

it('validates the full notification context and byte progress before delivery', () => {
  expect(validateTransferSnapshot(snapshot(download))).toBe(true);
  expect(validateTransferSnapshot(snapshot({ ...download, app: 'a'.repeat(257) }))).toBe(false);
  expect(
    validateTransferSnapshot({
      ...snapshot(),
      items: [{ ...download, progress: { transferred: 2, total: 3 } }],
    }),
  ).toBe(false);
});

it('updates live counters without replaying outcomes or writing history on every chunk', () => {
  const storage = { getItem: () => null, setItem: vi.fn() };
  const center = new NotificationCenter({ ownerId: '42', storage });
  const receive = transferFeed(center);
  const done = { ...upload, phase: 'ready' } as const;
  receive(snapshot(download, done));
  center.flushHistory();
  expect(storage.setItem).toHaveBeenCalledTimes(1);
  vi.useFakeTimers();
  try {
    for (const transferred of [9, 10, 11]) {
      receive(snapshot({ ...download, progress: { ...download.progress, transferred } }), 'active');
      vi.advanceTimersByTime(1000);
    }
    expect(storage.setItem).toHaveBeenCalledTimes(1);
  } finally {
    vi.useRealTimers();
  }
  expect(get(center).active[0]?.notification).toMatchObject({ progress: { transferred: 11 } });
  center.flushHistory();
  expect(storage.setItem.mock.calls[1]?.[1]).toContain('"transferred":11');
  receive(snapshot(done, { ...download, phase: 'succeeded' }));
  expect(get(center).history.map((row) => row.id)).toEqual(['transfer:a']);
  expect(() => center.updateProgress('transfer:a', download.progress)).toThrow(/running/);
  center.flushHistory();
});

it('tracks concurrent requests independently, requires ownership and only announces state changes', () => {
  const center = new NotificationCenter({ ownerId: '42' });
  const detach = center.attach();
  const receive = transferFeed(center);
  expect(() => receive({ ...snapshot(download), owner_id: '99' })).toThrow(/account changed/);
  receive(snapshot(download, upload));
  const before = get(center);
  expect(before.active).toHaveLength(2);
  receive(
    snapshot({ ...download, progress: { kind: 'bytes', transferred: 10, total: 16 } }, upload),
  );
  expect(get(center).announcement).toEqual(before.announcement);
  const processing = { ...upload, phase: 'processing' } as const;
  receive(snapshot(download, processing));
  expect(get(center).active.find((row) => row.id === 'transfer:b')?.notification).toMatchObject({
    progress: { kind: 'indeterminate' },
    actions: [],
  });
  center.dismiss('transfer:b');
  receive(
    snapshot(
      { ...download, phase: 'failed', retry_path: '/api/workspace/n/a/logs/archive' },
      { ...upload, phase: 'ready' },
    ),
  );
  expect(get(center).active).toHaveLength(1);
  expect(get(center).active[0]?.notification).toMatchObject({
    phase: 'failed',
    progress: null,
    actions: [{ kind: 'link', label: 'Retry', new_tab: true }],
  });
  expect(get(center).history.find((row) => row.id === 'transfer:b')?.notification).toMatchObject({
    phase: 'succeeded',
    message: 'Ready for review',
    actions: [],
  });
  detach();
});

it('restores only live work and reconciles missed results without replaying completed cards', () => {
  sessionStorage.clear();
  const options = { ownerId: '42', storage: sessionStorage };
  const original = new NotificationCenter(options);
  const done = { ...upload, phase: 'ready' } as const;
  transferFeed(original)(snapshot(download, done));
  original.flushHistory();
  const center = new NotificationCenter(options);
  const receive = transferFeed(center);
  receive(snapshot(download, done));
  expect(get(center).active.map((item) => item.id)).toEqual(['transfer:a']);
  receive(snapshot({ ...download, phase: 'succeeded' }, done));
  expect(get(center).active[0]?.notification).toMatchObject({
    message: 'Transfer sent',
    actions: [],
  });
  center.dismissAll();
  center.clearHistory();
  receive(snapshot({ ...download, phase: 'succeeded' }, done));
  expect(get(center).history).toHaveLength(0);
});

it('shows a resumed download even if the initial snapshot contained only its old failure', () => {
  const center = new NotificationCenter({ ownerId: '42' });
  const receive = transferFeed(center);
  receive(snapshot({ ...download, phase: 'failed' }));
  expect(get(center).active).toHaveLength(0);
  receive(snapshot(download));
  expect(get(center).active.map((item) => item.id)).toEqual(['transfer:a']);
});

it('updates the same card when a resumed download finishes between snapshots', () => {
  const center = new NotificationCenter({ ownerId: '42' });
  const receive = transferFeed(center);
  receive(snapshot(download));
  receive(snapshot({ ...download, phase: 'failed', failure: 'Interrupted.' }));
  expect(get(center).active[0]?.notification.message).toBe('Interrupted.');
  receive(
    snapshot({
      ...download,
      phase: 'succeeded',
      progress: { ...download.progress, transferred: 16 },
    }),
  );
  expect(get(center).active).toHaveLength(1);
  expect(get(center).active[0]?.notification.message).toBe('Transfer sent');
});

it('keeps Unicode filenames, byte progress with no known length, and disables unsafe retries', () => {
  const label = '💾'.repeat(200) + 'ファイル.zip';
  const notice = transferNotice({
    ...upload,
    label,
    progress: { ...upload.progress, total: null },
  });
  expect(notice.title).toMatch(/….*ファイル.zip$/u);
  expect(notice.details).toContain(label);
  expect(notice.progress).toMatchObject({ kind: 'bytes', transferred: 8, total: null });
  expect(transferNotice({ ...upload, phase: 'failed' }).actions).toBeUndefined();
});
