// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { watchLive } from './live';

class Stream extends EventTarget {
  close = vi.fn();

  constructor() {
    super();
    streams.push(this);
  }

  snapshot(data: string) {
    this.dispatchEvent(new MessageEvent('snapshot', { data }));
  }
}

const streams: Stream[] = [];

function setup(initiallyPaused = false) {
  vi.stubGlobal('EventSource', Stream);
  const receive = vi.fn();
  const onStop = vi.fn();
  const prepare = vi.fn(async (_signal: AbortSignal) => 10);
  const live = watchLive({
    url: new URL('/events', location.origin),
    initiallyPaused,
    prepare,
    receive,
    onStop,
    onDisconnect: vi.fn(),
    denied: 'Access denied',
  });
  return { live, prepare, receive, onStop };
}

afterEach(() => {
  streams.length = 0;
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it('does no work while hidden and cancels a superseded bootstrap', async () => {
  const { live, prepare } = setup(true);
  try {
    expect(prepare).not.toHaveBeenCalled();
    live.resume();
    live.pause();
    expect(prepare.mock.calls[0]?.[0].aborted).toBe(true);
    live.resume();
    live.resume();
    await Promise.resolve();
    expect(prepare).toHaveBeenCalledTimes(2);
    expect(streams).toHaveLength(1);
  } finally {
    live.close();
  }
  expect(streams[0]?.close).toHaveBeenCalledOnce();
});

it('ignores stale events and never reconnects after losing access', async () => {
  const { live, receive, onStop, prepare } = setup();
  try {
    await Promise.resolve();
    live.pause();
    live.resume();
    await Promise.resolve();
    streams[0]!.snapshot('1');
    streams[1]!.snapshot('2');
    expect(receive).toHaveBeenCalledExactlyOnceWith(2, 'snapshot');
    streams[1]!.dispatchEvent(new Event('forbidden'));
    expect(onStop).toHaveBeenCalledExactlyOnceWith('Access denied');
    expect(streams[1]?.close).toHaveBeenCalledOnce();
    await live.retry();
    expect(prepare).toHaveBeenCalledTimes(2);
  } finally {
    live.close();
  }
});

it('cancels scheduled retries when the workspace tab closes', async () => {
  vi.useFakeTimers();
  const { live, prepare, receive } = setup();
  await Promise.resolve();
  streams[0]!.snapshot('malformed');
  expect(receive).not.toHaveBeenCalled();
  expect(streams[0]?.close).toHaveBeenCalledOnce();
  live.close();
  await vi.advanceTimersByTimeAsync(60_000);
  expect(prepare).toHaveBeenCalledOnce();
});
