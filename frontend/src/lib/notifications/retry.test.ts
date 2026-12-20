import { afterEach, describe, expect, it, vi } from 'vitest';
import { NotificationCenter, type NotificationSnapshot } from './center';
import { retryNotices } from './retry.svelte';

const { cleanups } = vi.hoisted(() => ({ cleanups: [] as (() => void)[] }));
vi.mock('svelte', () => ({ onDestroy: (cleanup: () => void) => cleanups.push(cleanup) }));
afterEach(() => {
  vi.unstubAllGlobals();
  for (const cleanup of cleanups.splice(0)) cleanup();
});

function setup(ownerId = '42') {
  const center = new NotificationCenter({ ownerId });
  let snapshot!: NotificationSnapshot;
  center.subscribe((value) => {
    snapshot = value;
  });
  const feedback = retryNotices(() => center, 'test');
  return { center, feedback, snapshot: () => snapshot };
}

describe('page recovery notices', () => {
  it('supports HTTP hosts where crypto.randomUUID is unavailable', async () => {
    vi.stubGlobal('crypto', { getRandomValues: crypto.getRandomValues.bind(crypto) });
    const { center, feedback, snapshot } = setup();
    const retry = vi.fn();
    feedback.show('load', 'Offline', retry);
    const first = snapshot().visible[0]!;
    await center.invoke(first.id, first.notification.actions[0]!.id);
    expect(retry).toHaveBeenCalledOnce();
  });

  it('keeps one persistent notice through failed retries and clears it on recovery', async () => {
    const { center, feedback, snapshot } = setup();
    const retry = vi.fn(async () => {
      feedback.show('load', 'Still unavailable', retry);
    });
    feedback.show('load', 'Unavailable', retry);
    const first = snapshot().visible[0]!;
    const actionId = first.notification.actions[0]!.id;
    expect(first.presentation).toMatchObject({ timeout_ms: 0, dismissible: true });
    await center.invoke(first.id, actionId);
    expect(retry).toHaveBeenCalledOnce();
    expect(snapshot().visible[0]?.id).toBe(first.id);
    expect(snapshot().visible[0]?.notification.message).toBe('Still unavailable');
    feedback.show('load', 'Still unavailable', () => feedback.clear('load'));
    await center.invoke(first.id, actionId);
    expect(snapshot().visible).toHaveLength(0);
    expect(center.canInvoke(actionId)).toBe(false);
  });

  it('does not recreate polling notices after their dismissed history is cleared', () => {
    const { center, feedback, snapshot } = setup();
    feedback.show('poll', 'Unavailable', () => {});
    const first = snapshot().visible[0]!;
    center.dismiss(first.id);
    center.clearHistory();
    expect(center.hasNotification(first.id)).toBe(false);
    feedback.show('poll', 'Still unavailable', () => {});
    expect(snapshot().visible).toHaveLength(0);
    expect(center.canInvoke(first.notification.actions[0]!.id)).toBe(false);
    feedback.clear('poll');
    feedback.show('poll', 'New failure after recovery', () => {});
    expect(snapshot().visible).toHaveLength(1);
  });

  it('leaves previous recovery commands disabled when a new failure uses the same key', () => {
    const { center, feedback, snapshot } = setup();
    feedback.show('load', 'First failure', () => {});
    const firstAction = snapshot().visible[0]!.notification.actions[0]!.id;
    feedback.clear('load');
    feedback.show('load', 'Later failure', () => {});
    const nextAction = snapshot().visible[0]!.notification.actions[0]!.id;
    expect(nextAction).not.toBe(firstAction);
    expect(center.canInvoke(firstAction)).toBe(false);
    expect(center.canInvoke(nextAction)).toBe(true);
  });

  it('does not replay a dismissed polling error until it recovers and fails again', () => {
    const { center, feedback, snapshot } = setup();
    feedback.show('poll', 'Unavailable', () => {});
    const id = snapshot().visible[0]!.id;
    center.dismiss(id);
    feedback.show('poll', 'Still unavailable', () => {});
    expect(snapshot().visible).toHaveLength(0);
    feedback.clear('poll');
    feedback.show('poll', 'A new failure', () => {});
    expect(snapshot().visible[0]?.id).not.toBe(id);
  });

  it('only reopens a dismissed notice when a new request needs attention', () => {
    const { center, feedback, snapshot } = setup();
    const retry = vi.fn();
    feedback.show('connection', 'Offline', retry);
    const first = snapshot().visible[0]!;
    feedback.show('connection', 'Cannot load properties', retry, { reopen: true });
    expect(snapshot().visible[0]?.id).toBe(first.id);
    center.dismiss(first.id);
    feedback.show('connection', 'Still offline', retry);
    expect(snapshot().visible).toHaveLength(0);
    feedback.show('connection', 'Cannot load logs', retry, { reopen: true });
    expect(snapshot().visible).toHaveLength(1);
    expect(snapshot().visible[0]?.id).not.toBe(first.id);
    expect(center.canInvoke(first.notification.actions[0]!.id)).toBe(false);
  });

  it('retires notices and actions when the account changes or page is destroyed', () => {
    const first = setup();
    const second = setup('7');
    let center = first.center;
    const feedback = retryNotices(() => center, 'page');
    feedback.show('load', 'Unavailable', () => {});
    const firstAction = first.snapshot().visible[0]!.notification.actions[0]!.id;
    center = second.center;
    feedback.show('load', 'Other account', () => {});
    const secondAction = second.snapshot().visible[0]!.notification.actions[0]!.id;
    expect(first.center.canInvoke(firstAction)).toBe(false);
    expect(second.center.canInvoke(secondAction)).toBe(true);
    cleanups.at(-1)!();
    expect(second.center.canInvoke(secondAction)).toBe(false);
    feedback.show('load', 'Late response after destruction', () => {});
    expect(second.snapshot().visible).toHaveLength(0);
  });
});
