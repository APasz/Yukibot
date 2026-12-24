// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { requireData } from './api';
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
  const onFailure = vi.fn();
  const onClearFailure = vi.fn();
  const prepare = vi.fn(async (_signal: AbortSignal) => 10);
  const live = watchLive({
    url: new URL('/events', location.origin),
    initiallyPaused,
    prepare,
    receive,
    onStop,
    onFailure,
    onClearFailure,
    onDisconnect: vi.fn(),
    denied: 'Access denied',
  });
  return { live, prepare, receive, onStop, onFailure, onClearFailure };
}

afterEach(() => {
  streams.length = 0;
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it('does not report a successful HTTP status as an error code for a missing payload', async () => {
  const { live, prepare, onFailure } = setup(true);
  try {
    prepare.mockImplementationOnce(async () => requireData<number>({ response: new Response() }));
    live.resume();
    await Promise.resolve();
    expect(onFailure).toHaveBeenCalledExactlyOnceWith(
      'The server returned an empty response.',
      expect.any(Function),
      undefined,
    );
  } finally {
    live.close();
  }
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

it('refreshes a connected stream only on an explicit request for a new snapshot', async () => {
  const { live, prepare, receive } = setup();
  try {
    await Promise.resolve();
    streams[0]!.snapshot('1');
    await live.retry();
    expect(prepare).toHaveBeenCalledOnce();
    await Promise.all([live.refresh(), live.refresh()]);
    expect(prepare).toHaveBeenCalledTimes(2);
    expect(streams[0]!.close).toHaveBeenCalledOnce();
    streams[0]!.snapshot('2');
    streams[1]!.snapshot('3');
    expect(receive.mock.calls).toEqual([
      [1, 'snapshot'],
      [3, 'snapshot'],
    ]);
  } finally {
    live.close();
  }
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
    expect(onStop).toHaveBeenCalledExactlyOnceWith('Access denied', 403);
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

it('keeps an in-flight reconnect and clears the notice only on a valid update', async () => {
  vi.useFakeTimers();
  const { live, prepare, onFailure, onClearFailure } = setup();
  try {
    await Promise.resolve();
    streams[0]!.snapshot('malformed');
    expect(onFailure).toHaveBeenCalledOnce();
    vi.advanceTimersByTime(2000);
    await live.retry();
    expect(prepare).toHaveBeenCalledTimes(2);
    expect(prepare.mock.calls[1]![0].aborted).toBe(false);
    expect(onClearFailure).not.toHaveBeenCalled();
    await live.retry();
    expect(streams[1]!.close).not.toHaveBeenCalled();
    streams[1]!.snapshot('1');
    expect(onClearFailure).toHaveBeenCalledOnce();
  } finally {
    live.close();
  }
});

it('requires initial data before accepting heartbeats as a sign of health', async () => {
  vi.useFakeTimers();
  const { live, onFailure } = setup();
  try {
    await vi.advanceTimersByTimeAsync(20_000);
    streams[0]!.dispatchEvent(new Event('heartbeat'));
    await vi.advanceTimersByTimeAsync(12_000);
    expect(onFailure).toHaveBeenCalledOnce();
    streams[1]!.snapshot('1');
    await vi.advanceTimersByTimeAsync(20_000);
    streams[1]!.dispatchEvent(new Event('heartbeat'));
    await vi.advanceTimersByTimeAsync(12_000);
    expect(onFailure).toHaveBeenCalledOnce();
  } finally {
    live.close();
  }
});

it('backs off an invalid heartbeat instead of starting an immediate reconnect loop', async () => {
  vi.useFakeTimers();
  const { live, prepare, onFailure } = setup(true);
  try {
    prepare.mockResolvedValueOnce(0);
    live.resume();
    await Promise.resolve();
    expect(streams).toHaveLength(0);
    expect(onFailure).toHaveBeenCalledOnce();
    await vi.advanceTimersByTimeAsync(2000);
    expect(streams).toHaveLength(1);
  } finally {
    live.close();
  }
});
