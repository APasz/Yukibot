import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  NotificationCenter,
  type CenterOptions,
  type NotificationClock,
  type NotificationSnapshot,
  type NotificationStorage,
} from './center';
import {
  commonInput,
  parseEvent,
  parseHistory,
  parseIdentifier,
  parseNotification,
} from './contracts';

const clock: NotificationClock = {
  now: () => Date.now(),
  epochMs: () => Date.now(),
  schedule: (callback, delay) => setTimeout(callback, delay),
  cancel: (timer) => clearTimeout(timer),
};
function setup(options: Partial<CenterOptions> = {}) {
  const center = new NotificationCenter({ ownerId: '123', clock, ...options });
  let snapshot: NotificationSnapshot;
  center.subscribe((value) => {
    snapshot = value;
  });
  const detach = center.attach();
  return { center, detach, snapshot: () => snapshot };
}
function memoryStorage(): NotificationStorage {
  const data = new Map<string, string>();
  return {
    getItem: (key) => data.get(key) ?? null,
    setItem: (key, value) => {
      data.set(key, value);
    },
  };
}
function event(revision: number, extra: Record<string, unknown> = {}) {
  return {
    version: 1,
    kind: 'upsert',
    event_id: `event-${revision}`,
    owner_id: '123',
    id: 'backend-task',
    revision,
    resurface: false,
    notification: {
      ...commonInput({}),
      kind: 'operation',
      message: `Revision ${revision}`,
      phase: 'running',
      progress: null,
    },
    ...extra,
  };
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date('2026-12-17T00:00:00Z'));
});
afterEach(() => {
  vi.clearAllTimers();
  vi.useRealTimers();
});

describe('notification delivery', () => {
  it('resolves toast layout independently from lifetime and colour', () => {
    const { center, snapshot } = setup({ settings: { max_visible: 10 } });
    const status = center.notify({ message: 'Transient' });
    const persistent = center.notify({ message: 'Failure', tone: 'negative' });
    const actionable = center.notify({
      message: 'Undo this',
      actions: [{ kind: 'command', id: 'undo', label: 'Undo', dismiss_on_success: false }],
      presentation: { dismissible: true },
    });
    const console = center.notify({
      message: 'A timed Console without actions',
      presentation: { variant: 'console', color: 'semantic' },
    });
    const presentation = (id: string) =>
      snapshot().visible.find((entry) => entry.id === id)?.presentation;
    expect(presentation(status.id)).toMatchObject({
      variant: 'status',
      color: 'semantic',
      dismissible: false,
    });
    expect(presentation(persistent.id)).toMatchObject({
      variant: 'console',
      color: 'semantic',
      timeout_ms: 0,
      dismissible: true,
    });
    expect(presentation(actionable.id)).toMatchObject({
      variant: 'console',
      timeout_ms: 5000,
      dismissible: false,
    });
    expect(presentation(console.id)).toMatchObject({
      variant: 'console',
      color: 'semantic',
      timeout_ms: 5000,
      dismissible: false,
    });
    status.update({ presentation: { timeout_ms: 0 } });
    expect(presentation(status.id)).toMatchObject({ variant: 'console', dismissible: true });
  });

  it('turns a resolved operation into Status and honours presentation presets and overrides', () => {
    const { center, snapshot } = setup();
    const operation = center.operation({ message: 'Working' });
    expect(snapshot().visible[0]?.presentation.variant).toBe('console');
    operation.finish('succeeded', 'Finished');
    expect(snapshot().visible[0]?.presentation).toMatchObject({
      variant: 'status',
      color: 'semantic',
      dismissible: false,
    });
    center.registerPreset('console', { variant: 'console', color: 'semantic' });
    const message = center.notify({ message: 'Preset', preset: 'console' });
    expect(snapshot().visible.find(({ id }) => id === message.id)?.presentation).toMatchObject({
      variant: 'console',
      color: 'semantic',
    });
    message.update({ presentation: { variant: 'status', color: 'accent' } });
    expect(snapshot().visible.find(({ id }) => id === message.id)?.presentation).toMatchObject({
      variant: 'status',
      color: 'accent',
    });
  });

  it('preserves explicit accent presets and overrides through history restoration', () => {
    const storage = memoryStorage();
    const { center, snapshot } = setup({ storage });
    center.registerPreset('branded', { color: 'accent' });
    const branded = center.notify({
      message: 'Branded error',
      tone: 'negative',
      preset: 'branded',
    });
    const semantic = center.notify({
      message: 'Semantic override',
      tone: 'negative',
      preset: 'branded',
      presentation: { color: 'semantic' },
    });
    const colour = (id: string) =>
      snapshot().visible.find((entry) => entry.id === id)?.presentation.color;
    expect(colour(branded.id)).toBe('accent');
    expect(colour(semantic.id)).toBe('semantic');
    center.flushHistory();
    const restored = setup({ storage });
    expect(restored.snapshot().storage_error).toBeNull();
    expect(
      restored.snapshot().history.find((entry) => entry.id === branded.id)?.presentation.color,
    ).toBe('accent');
    expect(
      restored.snapshot().history.find((entry) => entry.id === semantic.id)?.presentation.color,
    ).toBe('semantic');
  });

  it('rejects Status presentations that need an action or persistent delivery', () => {
    const { center } = setup();
    expect(() =>
      center.notify({ message: 'Persistent', presentation: { variant: 'status', timeout_ms: 0 } }),
    ).toThrow('Status notifications must expire');
    expect(() =>
      center.notify({
        message: 'Actionable',
        presentation: { variant: 'status' },
        actions: [{ kind: 'command', id: 'undo', label: 'Undo', dismiss_on_success: false }],
      }),
    ).toThrow('cannot contain actions');
  });

  it('keeps expandable diagnostics in Console rather than a noninteractive Status', () => {
    const { center, snapshot } = setup();
    center.notify({ message: 'More information is available.', details: 'Diagnostic output' });
    expect(snapshot().visible[0]?.presentation.variant).toBe('console');
    expect(() =>
      center.notify({
        message: 'Diagnostics',
        details: 'Diagnostic output',
        presentation: { variant: 'status' },
      }),
    ).toThrow('expandable details');
  });

  it('restarts delivery with a new local sequence even when wall-clock time does not advance', () => {
    const epoch = Date.now();
    const { center, snapshot } = setup({ clock: { ...clock, epochMs: () => epoch } });
    const handle = center.notify({ message: 'Initial' });
    const initialSequence = snapshot().visible[0]!.update_sequence;
    vi.advanceTimersByTime(2000);
    handle.update({ message: 'Updated' });
    expect(snapshot().visible[0]?.updated_at_ms).toBe(epoch);
    expect(snapshot().visible[0]?.update_sequence).toBeGreaterThan(initialSequence);
    expect(snapshot().visible[0]?.remaining_ms).toBe(5000);
    vi.advanceTimersByTime(4999);
    expect(snapshot().visible).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(snapshot().visible).toHaveLength(0);
  });

  it('restores history written before presentation variants and retains new presentation choices', () => {
    const storage = memoryStorage();
    const original = setup({ storage });
    original.center.notify({
      message: 'Stored',
      presentation: { variant: 'console', color: 'semantic' },
    });
    original.center.flushHistory();
    const key = 'yukibot-notifications:v1:account:123';
    const saved = storage.getItem(key);
    if (saved === null) throw new Error('History was not saved.');
    const restored = setup({ storage });
    expect(restored.snapshot().history[0]?.presentation).toMatchObject({
      variant: 'console',
      color: 'semantic',
    });
    const history = parseHistory(JSON.parse(saved));
    storage.setItem(
      key,
      JSON.stringify({
        ...history,
        entries: history.entries.map((entry) => {
          const {
            variant: _variant,
            color: _color,
            ...presentation
          } = entry.notification.presentation;
          return { ...entry, notification: { ...entry.notification, presentation } };
        }),
      }),
    );
    const legacy = setup({ storage });
    expect(legacy.snapshot().storage_error).toBeNull();
    expect(legacy.snapshot().history[0]?.notification.message).toBe('Stored');
    expect(legacy.snapshot().history[0]?.presentation).toMatchObject({
      variant: 'status',
      color: 'semantic',
    });
    storage.setItem(
      key,
      JSON.stringify({
        ...history,
        entries: history.entries.map((entry) => ({
          ...entry,
          notification: {
            ...entry.notification,
            details: 'Previously saved diagnostics',
            presentation: { ...entry.notification.presentation, variant: 'status' },
          },
        })),
      }),
    );
    const diagnostics = setup({ storage });
    expect(diagnostics.snapshot().storage_error).toBeNull();
    expect(diagnostics.snapshot().visible).toHaveLength(0);
    expect(diagnostics.snapshot().history[0]?.notification.details).toBe(
      'Previously saved diagnostics',
    );
    expect(diagnostics.snapshot().history[0]?.presentation.variant).toBe('console');
  });

  it('closes history when its renderer leaves and resumes timing on the next attachment', () => {
    const { center, snapshot, detach } = setup();
    center.notify({ message: 'Resume delivery' });
    vi.advanceTimersByTime(2000);
    center.openHistory();
    detach();
    expect(snapshot().history_open).toBe(false);
    vi.advanceTimersByTime(20_000);
    center.attach();
    expect(snapshot().visible[0]?.remaining_ms).toBe(3000);
    expect(snapshot().visible[0]?.paused).toBe(false);
    vi.advanceTimersByTime(3000);
    expect(snapshot().visible).toHaveLength(0);
  });

  it('pauses delivery while history is open, preserving arrivals and remaining time', () => {
    const { center, snapshot } = setup();
    const first = center.notify({ message: 'First' });
    vi.advanceTimersByTime(2000);
    center.pause(first.id, 'pointer', true);
    center.openHistory();
    center.openHistory();
    const announcement = snapshot().announcement;
    const second = center.notify({ message: 'Second' });
    vi.advanceTimersByTime(60_000);
    expect(snapshot().history_open).toBe(true);
    expect(snapshot().visible.find(({ id }) => id === first.id)?.remaining_ms).toBe(3000);
    expect(snapshot().history.some(({ id }) => id === second.id)).toBe(true);
    expect(snapshot().announcement).toBe(announcement);
    center.closeHistory();
    center.closeHistory();
    expect(snapshot().history_open).toBe(false);
    expect(snapshot().announcement?.text).toBe('Second');
    vi.advanceTimersByTime(3000);
    expect(snapshot().visible.map(({ id }) => id)).toEqual([second.id]);
    vi.advanceTimersByTime(2000);
    expect(snapshot().visible).toHaveLength(0);
  });

  const wait = {
    message: {
      remainingSeconds: 3,
      totalSeconds: 10,
      format: (seconds: number) => `Wait ${seconds}s`,
    },
  };

  it('rejects inconsistent countdowns before scheduling delivery', () => {
    const { center, snapshot } = setup();
    for (const remainingSeconds of [0, 0.5, 11])
      expect(() => center.notify({ message: { ...wait.message, remainingSeconds } })).toThrow(
        'whole seconds',
      );
    expect(() => center.notify({ ...wait, presentation: { timeout_ms: 5000 } })).toThrow(
      'lifetime',
    );
    expect(snapshot().history).toHaveLength(0);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('keeps one countdown in sync with the server wait across delivery pauses', () => {
    const storage = memoryStorage();
    const write = vi.spyOn(storage, 'setItem');
    const { center, snapshot } = setup({ storage });
    const notice = center.notify({ ...wait, tone: 'negative' });
    const announcement = snapshot().announcement;
    vi.advanceTimersByTime(250);
    center.pause(notice.id, 'pointer', true);
    const current = snapshot();
    const render = vi.fn();
    const unsubscribe = current.visible[0]!.countdown!.subscribe(render);
    expect(render).toHaveBeenLastCalledWith({ message: 'Wait 3s', remainingMs: 2750 });
    vi.advanceTimersByTime(750);
    expect(render).toHaveBeenLastCalledWith({ message: 'Wait 2s', remainingMs: 2000 });
    expect(snapshot()).toBe(current);
    expect(snapshot().visible[0]).toMatchObject({
      id: notice.id,
      countdown: { durationMs: 10000, message: 'Wait 2s' },
      paused: false,
      presentation: { dismissible: true },
    });
    expect(snapshot().announcement).toBe(announcement);
    unsubscribe();
    center.openHistory();
    vi.advanceTimersByTime(1000);
    expect(snapshot().history[0]?.countdown?.message).toBe('Wait 1s');
    expect(render).toHaveBeenCalledTimes(2);
    expect(write).toHaveBeenCalledOnce();
    vi.advanceTimersByTime(1000);
    center.closeHistory();
    expect(snapshot().active).toHaveLength(0);
    expect(snapshot().history).toHaveLength(1);
    expect(snapshot().history[0]?.status).toBe('expired');
    center.flushHistory();
    const restored = setup({ storage }).snapshot();
    expect(restored.storage_error).toBeNull();
    expect(restored.history[0]?.notification.message).toBe('Wait 3s');
    expect(restored.history[0]?.countdown).toBeUndefined();
  });

  it('keeps countdown deadlines across metadata updates and wall clock changes', () => {
    const { center, snapshot } = setup({ clock: { ...clock, now: () => performance.now() } });
    const notice = center.notify(wait);
    vi.advanceTimersByTime(1200);
    vi.setSystemTime(Date.now() + 30_000);
    notice.update({ title: 'Server busy' });
    expect(snapshot().visible[0]?.countdown?.message).toBe('Wait 2s');
    vi.advanceTimersByTime(1800);
    expect(snapshot().active).toHaveLength(0);
  });

  it('expires queued waits without waking the whole center for each second', () => {
    const { center, snapshot } = setup({ settings: { max_visible: 1 } });
    center.notify({ message: 'Failure', tone: 'negative' });
    center.notify(wait);
    const current = snapshot();
    vi.advanceTimersByTime(2999);
    expect(snapshot()).toBe(current);
    vi.advanceTimersByTime(1);
    expect(snapshot().queued).toBe(0);
    expect(snapshot().history[0]?.status).toBe('expired');
    expect(snapshot().announcement?.text).toBe('Failure');
  });

  it('keeps long waits precise without overflowing the browser timer', () => {
    const { center, snapshot } = setup();
    const seconds = Number.MAX_SAFE_INTEGER;
    const notice = center.notify({
      message: { ...wait.message, remainingSeconds: seconds, totalSeconds: seconds },
    });
    const current = snapshot();
    const render = vi.fn();
    const unsubscribe = current.visible[0]!.countdown!.subscribe(render);
    vi.advanceTimersByTime(2000);
    expect(render).toHaveBeenCalledTimes(3);
    expect(render).toHaveBeenLastCalledWith(
      expect.objectContaining({ message: `Wait ${seconds - 2}s` }),
    );
    expect(snapshot()).toBe(current);
    unsubscribe();
    notice.dismiss();
    expect(vi.getTimerCount()).toBe(0);
  });

  it('announces the remaining wait when shown and stops ticking on dismissal', () => {
    const { center, snapshot } = setup({ settings: { max_visible: 1 } });
    const blocker = center.notify({ message: 'Failure', tone: 'negative' });
    const notice = center.notify(wait);
    expect(snapshot().queued).toBe(1);
    vi.advanceTimersByTime(2000);
    blocker.dismiss();
    expect(snapshot().announcement?.text).toBe('Wait 1s');
    notice.dismiss();
    expect(snapshot().active).toHaveLength(0);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('uses shared defaults and consumes only visible, unpaused time', () => {
    const { center, snapshot } = setup({ settings: { max_visible: 1 } });
    const first = center.notify({ message: 'First' });
    const second = center.notify({ message: 'Second' });
    expect(snapshot().settings.position).toBe('bottom-center');
    expect(snapshot().queued).toBe(1);
    expect(snapshot().announcement?.text).toBe('First');
    vi.advanceTimersByTime(2000);
    center.pause(first.id, 'pointer', true);
    vi.advanceTimersByTime(10000);
    center.pause(first.id, 'focus', true);
    center.pause(first.id, 'pointer', false);
    vi.advanceTimersByTime(10000);
    expect(snapshot().visible[0]?.remaining_ms).toBe(3000);
    center.pause(first.id, 'focus', false);
    vi.advanceTimersByTime(3000);
    expect(snapshot().visible[0]?.id).toBe(second.id);
    expect(snapshot().announcement?.text).toBe('Second');
    expect(snapshot().visible[0]?.remaining_ms).toBe(5000);
    vi.advanceTimersByTime(5000);
    expect(snapshot().visible).toHaveLength(0);
    expect(snapshot().history.every((entry) => entry.status === 'expired')).toBe(true);
  });

  it('pauses hidden documents and detached renderers without resetting the timer', () => {
    const { center, snapshot, detach } = setup();
    center.notify({ message: 'Pause me' });
    vi.advanceTimersByTime(1000);
    center.pauseAll('hidden', true);
    vi.advanceTimersByTime(20000);
    center.pauseAll('hidden', false);
    expect(snapshot().visible[0]?.remaining_ms).toBe(4000);
    expect(() => center.attach()).toThrow('already has a renderer');
    detach();
    vi.advanceTimersByTime(20000);
    center.attach();
    vi.advanceTimersByTime(3999);
    expect(snapshot().visible).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(snapshot().visible).toHaveLength(0);
  });

  it('does not extend a timeout when history or action registrations change', () => {
    const { center, snapshot } = setup();
    center.notify({ message: 'Five seconds' });
    vi.advanceTimersByTime(2000);
    center.openHistory();
    center.closeHistory();
    vi.advanceTimersByTime(2000);
    center.registerAction('sample', () => {});
    vi.advanceTimersByTime(1000);
    expect(snapshot().visible).toHaveLength(0);
  });

  it('prioritizes urgent notices, bounds the queue, and preserves interrupted display time', () => {
    const { center, snapshot } = setup({ settings: { max_visible: 1, max_queued: 1 } });
    const ordinary = center.notify({ message: 'Ordinary' });
    vi.advanceTimersByTime(2000);
    center.pause(ordinary.id, 'pointer', true);
    center.pause(ordinary.id, 'focus', true);
    const urgent = center.notify({ message: 'Failure', tone: 'negative' });
    expect(snapshot().visible[0]?.id).toBe(urgent.id);
    center.notify({ message: 'Overflow' });
    expect(
      snapshot().history.find((entry) => entry.notification.message === 'Overflow')?.status,
    ).toBe('overflow');
    vi.advanceTimersByTime(10000);
    urgent.dismiss();
    expect(snapshot().visible[0]?.id).toBe(ordinary.id);
    expect(snapshot().visible[0]?.remaining_ms).toBe(3000);
    expect(snapshot().visible[0]?.paused).toBe(false);
    vi.advanceTimersByTime(3000);
    expect(snapshot().visible).toHaveLength(0);
  });

  it('groups matching context and scope while keeping different contexts separate', () => {
    const { center, snapshot } = setup();
    const input = {
      message: 'Connection lost',
      group_key: 'connection',
      context: { node: 'Yuki' },
    };
    const first = center.notify(input);
    vi.advanceTimersByTime(1000);
    expect(center.notify(input).id).toBe(first.id);
    center.notify({ ...input, context: { node: 'Other' } });
    const scoped = center.notify({ ...input, scope: { path: '/mod-web/network', kind: 'page' } });
    expect(center.notify({ ...input, scope: { kind: 'page', path: '/mod-web/network' } }).id).toBe(
      scoped.id,
    );
    expect(snapshot().history).toHaveLength(3);
    expect(snapshot().history.find((entry) => entry.id === first.id)?.occurrences).toBe(2);
    expect(snapshot().visible.find((entry) => entry.id === first.id)?.remaining_ms).toBe(5000);
    center.clearScope({ kind: 'page', path: '/mod-web/network' });
    expect(snapshot().history.filter((entry) => entry.status === 'scope_closed')).toHaveLength(1);
  });

  it('supports presets and validated overrides without accepting invalid states', () => {
    const { center, snapshot } = setup();
    center.registerPreset('custom', { timeout_ms: 10000, density: 'comfortable' });
    center.notify({ message: 'Custom', preset: 'custom', presentation: { timeout_ms: 2000 } });
    expect(snapshot().visible[0]?.presentation).toMatchObject({
      timeout_ms: 2000,
      density: 'comfortable',
    });
    expect(() => center.registerPreset('custom', {})).toThrow('already registered');
    expect(() => center.notify({ message: 'Unknown', preset: 'missing' })).toThrow(
      'Unknown notification preset',
    );
    expect(() =>
      center.notify({ message: 'Trapped', presentation: { timeout_ms: 0, dismissible: false } }),
    ).toThrow('require a dismiss button');
    expect(() => center.configure({ max_visible: 0 })).toThrow('Invalid notification settings');
    expect(() => center.notify({ message: ' ' })).toThrow('Invalid notification');
    center.configure({ density: 'comfortable' });
    const standard = center.notify({ message: 'Standard' });
    expect(snapshot().visible.find((entry) => entry.id === standard.id)?.presentation.density).toBe(
      'comfortable',
    );
    center.configure({ density: 'compact' });
    expect(snapshot().visible.find((entry) => entry.id === standard.id)?.presentation.density).toBe(
      'compact',
    );
  });

  it('defers announcements until a renderer and document are ready', () => {
    const { center, snapshot, detach } = setup();
    detach();
    center.notify({ message: 'Before mounting' });
    expect(snapshot().announcement).toBeNull();
    center.pauseAll('hidden', true);
    center.attach();
    expect(snapshot().announcement).toBeNull();
    center.pauseAll('hidden', false);
    expect(snapshot().announcement?.text).toBe('Before mounting');
  });

  it('keeps renderer and registration cleanup idempotent across replacements', () => {
    const { center, detach, snapshot } = setup();
    detach();
    const nextDetach = center.attach();
    detach();
    expect(() => center.attach()).toThrow('already has a renderer');
    const handler = () => {};
    const unregister = center.registerAction('replaceable', handler);
    unregister();
    const nextUnregister = center.registerAction('replaceable', handler);
    unregister();
    expect(center.canInvoke('replaceable')).toBe(true);
    center.notify({ message: 'Still attached' });
    expect(snapshot().visible[0]?.paused).toBe(false);
    nextUnregister();
    nextDetach();
  });

  it('retains one delivery timer and ordered snapshots during subscriber mutations', () => {
    const { center } = setup();
    let created = false;
    const sizes: number[] = [];
    center.subscribe((snapshot) => {
      if (!created && snapshot.visible.length === 1) {
        created = true;
        center.notify({ message: 'From subscriber' });
      }
    });
    center.subscribe((snapshot) => {
      sizes.push(snapshot.visible.length);
    });
    center.notify({ message: 'Initial' });
    expect(sizes).toEqual([0, 1, 2]);
    expect(vi.getTimerCount()).toBe(1);
  });

  it('does not reapply replaced preset timing when unrelated center settings change', () => {
    const { center, snapshot } = setup();
    center.registerPreset('mutable', { timeout_ms: 10000 });
    center.notify({ message: 'Original timing', preset: 'mutable' });
    vi.advanceTimersByTime(1000);
    center.registerPreset('mutable', { timeout_ms: 0, dismissible: true }, true);
    center.configure({ position: 'top-center', density: 'comfortable' });
    expect(snapshot().visible[0]?.presentation.timeout_ms).toBe(10000);
    expect(snapshot().visible[0]?.remaining_ms).toBe(9000);
  });

  it('keeps repeated subscriptions to the same callback independent', () => {
    const { center } = setup();
    const subscriber = vi.fn();
    const first = center.subscribe(subscriber);
    const second = center.subscribe(subscriber);
    subscriber.mockClear();
    first();
    center.notify({ message: 'Still subscribed' });
    expect(subscriber).toHaveBeenCalledTimes(1);
    second();
  });
});

describe('operations and actions', () => {
  it('updates one operation and keeps dismissal separate from completion', () => {
    const { center, snapshot } = setup();
    const operation = center.operation({ message: 'Working' });
    vi.advanceTimersByTime(30000);
    expect(snapshot().visible).toHaveLength(1);
    operation.update({ progress: { kind: 'determinate', value: 0.5 } });
    expect(snapshot().announcement?.text).toBe('Working');
    operation.dismiss();
    operation.finish('failed', 'Failed after dismissal');
    expect(snapshot().visible).toHaveLength(0);
    expect(snapshot().history).toHaveLength(1);
    expect(snapshot().history[0]).toMatchObject({
      id: operation.id,
      status: 'dismissed',
      notification: { phase: 'failed', progress: null },
    });
    expect(() => center.update(operation.id, { tone: 'info' })).toThrow('determined by its phase');
    const message = center.notify({ message: 'Message' });
    expect(() => center.update(message.id, { progress: null })).toThrow(
      'cannot have operation progress',
    );
  });

  it('starts a completion timeout when a running operation succeeds', () => {
    const { center, snapshot } = setup();
    const operation = center.operation({ message: 'Working', progress: null });
    expect(snapshot().visible[0]?.notification).toMatchObject({ progress: null });
    operation.finish('succeeded', 'Done');
    expect(snapshot().visible[0]?.presentation.timeout_ms).toBe(4000);
    vi.advanceTimersByTime(4000);
    expect(snapshot().visible).toHaveLength(0);
    expect(snapshot().history[0]?.notification.message).toBe('Done');
  });

  it('tracks promise results and preserves the original rejection', async () => {
    const { center, snapshot } = setup();
    const messages = { running: 'Running', succeeded: 'Succeeded', failed: 'Failed' };
    await expect(center.track(Promise.resolve(42), messages)).resolves.toBe(42);
    const error = new Error('Original failure');
    await expect(center.track(Promise.reject(error), messages)).rejects.toBe(error);
    expect(snapshot().history.map((entry) => entry.notification.message)).toEqual(
      expect.arrayContaining(['Succeeded', 'Failed']),
    );
  });

  it('guards duplicate invocations, pauses while busy, and displays action failures', async () => {
    const { center, snapshot } = setup();
    let finish!: () => void;
    const handler = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
    );
    center.registerAction('retry', handler);
    const message = center.notify({
      message: 'Retry',
      actions: [{ kind: 'command', id: 'retry', label: 'Retry', dismiss_on_success: true }],
    });
    const pending = center.invoke(message.id, 'retry');
    await center.invoke(message.id, 'retry');
    expect(handler).toHaveBeenCalledTimes(1);
    expect(snapshot().visible[0]?.busy_actions).toEqual(['retry']);
    vi.advanceTimersByTime(10000);
    expect(snapshot().visible).toHaveLength(1);
    finish();
    await pending;
    expect(snapshot().visible).toHaveLength(0);

    center.registerAction('fail', ({ id }) => {
      center.update(id, { message: 'Updated' });
      throw new Error('Try again');
    });
    const failed = center.notify({
      message: 'Failure',
      actions: [{ kind: 'command', id: 'fail', label: 'Fail', dismiss_on_success: false }],
    });
    await expect(center.invoke(failed.id, 'fail')).rejects.toThrow('Try again');
    expect(snapshot().visible[0]?.action_error).toBe('Try again');
    expect(snapshot().visible[0]?.paused).toBe(false);
    expect(() => center.registerAction('fail', () => {})).toThrow('already registered');
    await expect(center.invoke(failed.id, 'unknown')).rejects.toThrow('unavailable');
  });

  it('rejects a malformed progress sample before changing any counters', () => {
    const { center, snapshot } = setup();
    const task = center.operation({ message: 'Uploading' });
    const other = center.notify({ message: 'Saved' });
    const progress = { kind: 'bytes', transferred: 4, total: 10 } as const;
    expect(() =>
      center.updateProgressBatch([
        { id: task.id, progress },
        { id: other.id, progress },
      ]),
    ).toThrow(/running/);
    center.dismiss(task.id);
    expect(snapshot().history.find((entry) => entry.id === task.id)?.notification).toMatchObject({
      progress: { kind: 'indeterminate' },
    });
  });

  it('ignores a late cancel rejection after a transfer completes', async () => {
    const { center, snapshot } = setup();
    center.registerAction('cancel', async () => {
      throw new Error('Transfer is no longer active.');
    });
    const task = center.operation({
      message: 'Uploading',
      actions: [{ kind: 'command', id: 'cancel', label: 'Cancel', dismiss_on_success: false }],
    });
    const pending = center.invoke(task.id, 'cancel');
    task.update({ message: 'Uploaded', phase: 'succeeded', progress: null, actions: [] });
    expect(snapshot().visible[0]?.paused).toBe(false);
    await expect(pending).rejects.toThrow('no longer active');
    expect(snapshot().visible[0]?.action_error).toBeNull();
  });

  it('preserves an action rejection when its archived card was cleared while running', async () => {
    const { center } = setup();
    let reject!: (error: Error) => void;
    center.registerAction(
      'late',
      () =>
        new Promise<void>((_resolve, failure) => {
          reject = failure;
        }),
    );
    const handle = center.notify({
      message: 'Action',
      actions: [{ kind: 'command', id: 'late', label: 'Run', dismiss_on_success: false }],
    });
    const pending = center.invoke(handle.id, 'late');
    handle.dismiss();
    center.clearHistory();
    const error = new Error('Original action failure');
    reject(error);
    await expect(pending).rejects.toBe(error);
  });

  it('publishes every concurrent action and pauses until all of them settle', async () => {
    const { center, snapshot } = setup();
    let finishFirst!: () => void;
    let finishSecond!: () => void;
    center.registerAction(
      'first',
      () =>
        new Promise<void>((resolve) => {
          finishFirst = resolve;
        }),
    );
    center.registerAction(
      'second',
      () =>
        new Promise<void>((resolve) => {
          finishSecond = resolve;
        }),
    );
    const handle = center.notify({
      message: 'Two actions',
      actions: ['first', 'second'].map((id) => ({
        kind: 'command',
        id,
        label: id,
        dismiss_on_success: false,
      })),
    });
    const first = center.invoke(handle.id, 'first');
    const second = center.invoke(handle.id, 'second');
    expect(snapshot().visible[0]?.busy_actions).toEqual(['first', 'second']);
    vi.advanceTimersByTime(10000);
    finishFirst();
    await first;
    expect(snapshot().visible[0]?.busy_actions).toEqual(['second']);
    expect(snapshot().visible[0]?.paused).toBe(true);
    vi.advanceTimersByTime(10000);
    finishSecond();
    await second;
    expect(snapshot().visible[0]?.paused).toBe(false);
    vi.advanceTimersByTime(4999);
    expect(snapshot().visible).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(snapshot().visible).toHaveLength(0);
  });

  it('keeps a resurfaced notification paused while its action is still running', async () => {
    const { center, snapshot } = setup();
    let finish!: () => void;
    center.registerAction(
      'pending',
      () =>
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
    );
    const handle = center.notify({
      message: 'Action in progress',
      actions: [{ kind: 'command', id: 'pending', label: 'Run', dismiss_on_success: false }],
    });
    const pending = center.invoke(handle.id, 'pending');
    handle.dismiss();
    center.acceptEvent(
      event(1, {
        id: handle.id,
        resurface: true,
        notification: { ...commonInput({}), kind: 'message', tone: 'info', message: 'Resurfaced' },
      }),
    );
    expect(snapshot().visible[0]?.paused).toBe(true);
    vi.advanceTimersByTime(10000);
    expect(snapshot().visible).toHaveLength(1);
    finish();
    await pending;
    vi.advanceTimersByTime(5000);
    expect(snapshot().visible).toHaveLength(0);
  });

  it('tracks settled promises after their dismissed history entries have been cleared', async () => {
    const { center } = setup();
    const messages = { running: 'Running', succeeded: 'Succeeded', failed: 'Failed' };
    let resolve!: (value: number) => void;
    const result = center.track(
      new Promise<number>((done) => {
        resolve = done;
      }),
      messages,
    );
    center.dismissAll();
    center.clearHistory();
    resolve(42);
    await expect(result).resolves.toBe(42);
    let reject!: (error: Error) => void;
    const failed = center.track(
      new Promise<never>((_done, fail) => {
        reject = fail;
      }),
      messages,
    );
    center.dismissAll();
    center.clearHistory();
    const error = new Error('Original task error');
    reject(error);
    await expect(failed).rejects.toBe(error);
  });

  it('does not let an old action dismiss a replacement notification with the same ID', async () => {
    const { center, snapshot } = setup();
    let finish!: () => void;
    center.registerAction(
      'old',
      () =>
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
    );
    const old = center.notify({
      id: 'reused',
      message: 'Old',
      actions: [{ kind: 'command', id: 'old', label: 'Run', dismiss_on_success: true }],
    });
    const pending = center.invoke(old.id, 'old');
    old.dismiss();
    center.clearHistory();
    center.notify({ id: old.id, message: 'Replacement' });
    finish();
    await pending;
    expect(snapshot().visible[0]?.notification.message).toBe('Replacement');
  });

  it('updates action availability in snapshots and validates all tracking text before creating a task', async () => {
    const { center, snapshot } = setup();
    center.notify({
      message: 'Late action',
      actions: [{ kind: 'command', id: 'late', label: 'Run', dismiss_on_success: false }],
    });
    expect(snapshot().visible[0]?.available_actions).toEqual([]);
    const unregister = center.registerAction('late', () => {});
    expect(snapshot().visible[0]?.available_actions).toEqual(['late']);
    unregister();
    expect(snapshot().visible[0]?.available_actions).toEqual([]);
    await expect(
      center.track(Promise.reject(new Error('Task error')), {
        running: 'Running',
        succeeded: ' ',
        failed: 'Failed',
      }),
    ).rejects.toThrow('Invalid notification message');
    expect(snapshot().history).toHaveLength(1);
  });
});

describe('history and backend contracts', () => {
  it('keeps history controls aware of records outside the displayed history limit', () => {
    const { center, snapshot } = setup({ settings: { history_limit: 1, max_visible: 1 } });
    center.notify({ message: 'Archived first' }).dismiss();
    const active = center.notify({ message: 'Active', tone: 'negative' });
    expect(snapshot().history.map((entry) => entry.id)).toEqual([active.id]);
    expect(snapshot().has_archived).toBe(true);
    center.clearHistory();
    expect(snapshot().has_archived).toBe(false);
    center.notify({ message: 'Newer archive' }).dismiss();
    expect(snapshot().history[0]?.status).toBe('dismissed');
    expect(snapshot().visible[0]?.id).toBe(active.id);
    center.dismissAll();
    expect(snapshot().visible).toHaveLength(0);
  });

  it('restores account history without replaying toasts or requiring old custom presets', () => {
    const storage = memoryStorage();
    const original = setup({ storage });
    original.center.registerPreset('old-custom-preset', { timeout_ms: 12000 });
    const handle = original.center.notify({ message: 'Remember me', preset: 'old-custom-preset' });
    original.detach();
    const restored = setup({ storage });
    expect(restored.snapshot().visible).toHaveLength(0);
    expect(restored.snapshot().history[0]).toMatchObject({
      id: handle.id,
      status: 'restored',
      presentation: { timeout_ms: 12000 },
    });
    restored.center.update(handle.id, { message: 'Updated archived message' });
    expect(restored.snapshot().history[0]?.notification.message).toBe('Updated archived message');
    expect(setup({ ownerId: 'other', storage }).snapshot().history).toHaveLength(0);
    restored.center.clearHistory();
    restored.center.flushHistory();
    expect(setup({ storage }).snapshot().history).toHaveLength(0);
  });

  it('bounds history by size and age and exposes storage corruption without breaking delivery', () => {
    const storage = memoryStorage();
    const { center, snapshot } = setup({
      storage,
      settings: { history_limit: 2, history_ttl_ms: 1000 },
    });
    for (let index = 0; index < 4; index++) {
      center.notify({ message: `Message ${index}` }).dismiss();
      vi.advanceTimersByTime(1);
    }
    expect(snapshot().history).toHaveLength(2);
    center.openHistory();
    vi.advanceTimersByTime(1001);
    center.closeHistory();
    expect(snapshot().history).toHaveLength(0);
    const onStorageError = vi.fn();
    const broken = setup({
      storage: {
        getItem: () => '{',
        setItem: () => {
          throw new Error('Quota');
        },
      },
      onStorageError,
    });
    expect(broken.snapshot().storage_error).toBeTruthy();
    broken.center.notify({ message: 'Still works' });
    broken.center.flushHistory();
    expect(broken.snapshot().storage_error).toBe('Quota');
    expect(broken.snapshot().visible).toHaveLength(1);
    expect(onStorageError).toHaveBeenCalled();
  });

  it('validates versions, ownership, URLs, and progress at runtime', () => {
    const { center } = setup();
    expect(() => parseEvent(event(1, { version: 2 }))).toThrow('Invalid notification event');
    expect(() => parseEvent(event(Number.MAX_SAFE_INTEGER + 1))).toThrow(
      'Invalid notification event',
    );
    expect(() => center.acceptEvent(event(1, { owner_id: 'other' }))).toThrow('different owner');
    expect(() =>
      parseNotification({
        ...commonInput({}),
        kind: 'operation',
        message: 'Bad',
        phase: 'running',
        progress: { kind: 'determinate', value: 2 },
      }),
    ).toThrow('Invalid notification');
    expect(() =>
      center.notify({
        message: 'Unsafe',
        actions: [
          { kind: 'link', id: 'link', label: 'Open', url: 'javascript:alert(1)', new_tab: false },
        ],
      }),
    ).toThrow('Invalid notification');
    expect(() =>
      center.notify({
        message: 'Unsafe',
        actions: [
          { kind: 'link', id: 'link', label: 'Open', url: '//external.invalid', new_tab: false },
        ],
      }),
    ).toThrow('Invalid notification');
  });

  it('ignores stale/replayed events and requires an explicit request to resurface dismissed work', () => {
    const { center, snapshot } = setup();
    expect(center.acceptEvent(event(2))).toBe(true);
    expect(center.acceptEvent(event(1))).toBe(false);
    expect(center.acceptEvent(event(3, { event_id: 'event-2' }))).toBe(false);
    center.dismiss('backend-task');
    expect(center.acceptEvent(event(3))).toBe(true);
    expect(snapshot().visible).toHaveLength(0);
    expect(center.acceptEvent(event(4, { resurface: true }))).toBe(true);
    expect(snapshot().visible).toHaveLength(1);
    expect(
      center.acceptEvent({
        version: 1,
        kind: 'dismiss',
        event_id: 'dismiss',
        owner_id: '123',
        id: 'backend-task',
        revision: 5,
      }),
    ).toBe(true);
    expect(snapshot().history[0]?.backend_revision).toBe(5);
    const storage = memoryStorage();
    const stored = setup({ storage });
    stored.center.acceptEvent(event(10));
    stored.detach();
    const restored = setup({ storage });
    expect(restored.center.acceptEvent(event(9))).toBe(false);
    expect(restored.center.acceptEvent(event(11))).toBe(true);
    expect(restored.snapshot().visible).toHaveLength(0);
  });

  it('persists backend dismiss revisions even when an entry is already archived', () => {
    const storage = memoryStorage();
    const { center, snapshot, detach } = setup({ storage });
    center.acceptEvent(event(1));
    center.dismiss('backend-task');
    center.acceptEvent({
      version: 1,
      kind: 'dismiss',
      event_id: 'dismiss-3',
      owner_id: '123',
      id: 'backend-task',
      revision: 3,
    });
    expect(snapshot().history[0]?.backend_revision).toBe(3);
    detach();
    expect(setup({ storage }).center.acceptEvent(event(2, { resurface: true }))).toBe(false);
  });

  it('separates signed-out history from an account named anonymous', () => {
    const storage = memoryStorage();
    const signedOut = setup({ ownerId: null, storage });
    signedOut.center.notify({ message: 'Signed out' });
    signedOut.detach();
    const onStorageError = vi.fn();
    const named = setup({ ownerId: 'anonymous', storage, onStorageError });
    expect(named.snapshot().history).toHaveLength(0);
    expect(onStorageError).not.toHaveBeenCalled();
  });

  it('retains the newest history entry when multiple updates share one clock tick', () => {
    const { center, snapshot } = setup({ settings: { history_limit: 1 } });
    center.notify({ message: 'Older' }).dismiss();
    const latest = center.notify({ message: 'Latest' });
    latest.dismiss();
    expect(snapshot().history.map((entry) => entry.id)).toEqual([latest.id]);
  });

  it('announces a resurfaced notification and changes to its spoken context', () => {
    const { center, snapshot } = setup();
    center.acceptEvent(event(1));
    const firstSequence = snapshot().announcement?.sequence;
    center.dismiss('backend-task');
    center.acceptEvent(event(2, { resurface: true, notification: event(1).notification }));
    expect(snapshot().announcement?.sequence).toBeGreaterThan(firstSequence ?? 0);
    const secondSequence = snapshot().announcement?.sequence;
    center.update('backend-task', { context: { node: 'Other node' } });
    expect(snapshot().announcement?.sequence).toBeGreaterThan(secondSequence ?? 0);
    expect(snapshot().announcement?.text).toContain('Other node');
  });

  it('coalesces progress writes and flushes the latest revision when a renderer leaves', () => {
    const storage = memoryStorage();
    const writes = vi.spyOn(storage, 'setItem');
    const { center, detach } = setup({ storage });
    const operation = center.operation({ message: 'Working' });
    for (let index = 0; index < 50; index++)
      operation.update({ progress: { kind: 'determinate', value: index / 50 } });
    expect(writes).not.toHaveBeenCalled();
    vi.advanceTimersByTime(100);
    expect(writes).toHaveBeenCalledTimes(1);
    operation.finish('succeeded', 'Done');
    detach();
    expect(writes).toHaveBeenCalledTimes(2);
    expect(setup({ storage }).snapshot().history[0]?.notification.message).toBe('Done');
  });

  it('archives old operations from the time they close and rejects trailing newlines in strict strings', () => {
    const { center, snapshot } = setup({ settings: { history_ttl_ms: 1000 } });
    const operation = center.operation({ message: 'Long running' });
    vi.advanceTimersByTime(10000);
    operation.dismiss();
    expect(snapshot().history[0]?.status).toBe('dismissed');
    expect(() => parseIdentifier('id\n')).toThrow('Invalid notification identifier');
    expect(() =>
      center.notify({
        message: 'Link',
        actions: [{ kind: 'link', id: 'open', label: 'Open', url: '/mod-web\n', new_tab: false }],
      }),
    ).toThrow('Invalid notification');
    expect(() =>
      center.notify({ message: 'Scope', scope: { kind: 'page', path: '/mod-web\n' } }),
    ).toThrow('Invalid notification');
    expect(() => parseEvent(event(1, { event_id: 'event\n' }))).toThrow(
      'Invalid notification event',
    );
  });
});
