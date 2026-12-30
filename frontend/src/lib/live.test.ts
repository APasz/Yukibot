// @vitest-environment jsdom
import { expect, it, vi } from 'vitest';
import { ApiError, requireData } from './api';
import { readTimeoutMs } from './async';
import { watchLive } from './live';
import { stubEventSources } from './test-stream';

const streams = stubEventSources();

function setOnline(online: boolean) {
  vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(online);
  window.dispatchEvent(new Event(online ? 'online' : 'offline'));
}

function setup(initiallyPaused = false) {
  const receive = vi.fn();
  const onStop = vi.fn();
  const onFailure = vi.fn();
  const onClearFailure = vi.fn();
  const onReconfigure = vi.fn();
  const prepare = vi.fn(
    async (_signal: AbortSignal, _requireSnapshot: boolean): Promise<number | null> => 10,
  );
  const live = watchLive({
    url: new URL('/events', location.origin),
    initiallyPaused,
    prepare,
    receive,
    onStop,
    onFailure,
    onClearFailure,
    onReconfigure,
    onDisconnect: vi.fn(),
    denied: 'Access denied',
  });
  return { live, prepare, receive, onStop, onFailure, onClearFailure, onReconfigure };
}

it('cancels a pending read offline and replaces its scheduled check once on return', async () => {
  vi.useFakeTimers();
  const { live, prepare, onFailure, onClearFailure } = setup();
  try {
    setOnline(false);
    expect(prepare.mock.calls[0]![0].aborted).toBe(true);
    await vi.advanceTimersByTimeAsync(29_999);
    expect(streams).toHaveLength(0);
    expect(prepare).toHaveBeenCalledOnce();
    expect(onFailure).toHaveBeenCalledOnce();
    setOnline(true);
    setOnline(true);
    await Promise.resolve();
    setOnline(true);
    await vi.advanceTimersByTimeAsync(1);
    expect(prepare).toHaveBeenCalledTimes(2);
    expect(onClearFailure).not.toHaveBeenCalled();
    streams[0]!.snapshot('1');
    expect(onClearFailure).toHaveBeenCalledOnce();
  } finally {
    live.close();
  }
  setOnline(true);
  expect(prepare).toHaveBeenCalledTimes(2);
});

it('checks offline every 30 seconds and accepts a working local stream', async () => {
  vi.useFakeTimers();
  const { live, prepare, onClearFailure } = setup();
  try {
    await Promise.resolve();
    streams[0]!.onerror!();
    setOnline(false);
    prepare.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    for (const count of [1, 2]) {
      await vi.advanceTimersByTimeAsync(29_999);
      expect(prepare).toHaveBeenCalledTimes(count);
      await vi.advanceTimersByTimeAsync(1);
      expect(prepare).toHaveBeenCalledTimes(count + 1);
    }
    streams[1]!.snapshot('1');
    expect(onClearFailure).toHaveBeenCalledOnce();
    setOnline(true);
    expect(prepare).toHaveBeenCalledTimes(3);
    expect(streams[1]!.close).not.toHaveBeenCalled();
  } finally {
    live.close();
  }
});

it('staggers automatic reconnects and cancels queued starts when closed', async () => {
  vi.useFakeTimers();
  const home = setup();
  const transfers = setup();
  try {
    setOnline(false);
    setOnline(true);
    setOnline(true);
    await Promise.resolve();
    expect(home.prepare).toHaveBeenCalledTimes(2);
    expect(transfers.prepare).toHaveBeenCalledOnce();
    await vi.advanceTimersByTimeAsync(500);
    expect(transfers.prepare).toHaveBeenCalledTimes(2);
    setOnline(false);
    setOnline(true);
    transfers.live.close();
    await vi.advanceTimersByTimeAsync(500);
    expect(transfers.prepare).toHaveBeenCalledTimes(2);
  } finally {
    home.live.close();
    transfers.live.close();
  }
});

it('discards obsolete configuration immediately and backs off repeated rejections', async () => {
  vi.useFakeTimers();
  const { live, prepare, onReconfigure } = setup();
  try {
    await Promise.resolve();
    streams[0]!.dispatchEvent(new Event('reconfigure'));
    expect(onReconfigure).toHaveBeenCalledOnce();
    expect(prepare).toHaveBeenLastCalledWith(expect.any(AbortSignal), true);
    await Promise.resolve();
    streams[1]!.dispatchEvent(new Event('reconfigure'));
    expect(prepare).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(2000);
    expect(prepare).toHaveBeenCalledTimes(3);
  } finally {
    live.close();
  }
});

it('accepts stream bootstrap metadata and forces a read after a failed opening', async () => {
  vi.useFakeTimers();
  const { live, prepare, receive, onFailure } = setup(true);
  try {
    prepare.mockResolvedValue(null);
    receive.mockReturnValue(5);
    live.resume();
    await Promise.resolve();
    streams[0]!.snapshot('1');
    expect(onFailure).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(15_000 + 2_000);
    expect(prepare).toHaveBeenLastCalledWith(expect.any(AbortSignal), false);
    streams[1]!.onerror!();
    await vi.advanceTimersByTimeAsync(4_000);
    expect(prepare).toHaveBeenLastCalledWith(expect.any(AbortSignal), true);
    streams[2]!.snapshot('2');
    streams[2]!.onerror!();
    await vi.advanceTimersByTimeAsync(8_000);
    expect(prepare).toHaveBeenLastCalledWith(expect.any(AbortSignal), false);
  } finally {
    live.close();
  }
});

it('allows an explicit local retry while offline and respects hidden and paused panels', async () => {
  vi.useFakeTimers();
  setOnline(false);
  const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false);
  const { live, prepare, onFailure, receive } = setup(true);
  try {
    prepare.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    live.resume();
    await Promise.resolve();
    expect(onFailure).toHaveBeenCalledOnce();
    const retry = live.retry();
    await Promise.resolve();
    streams[0]!.snapshot('1');
    await retry;
    hidden.mockReturnValue(true);
    document.dispatchEvent(new Event('visibilitychange'));
    expect(streams[0]!.close).toHaveBeenCalledOnce();
    streams[0]!.snapshot('2');
    expect(receive).toHaveBeenCalledOnce();
    await vi.advanceTimersByTimeAsync(60_000);
    setOnline(true);
    expect(prepare).toHaveBeenCalledTimes(2);
    live.pause();
    hidden.mockReturnValue(false);
    document.dispatchEvent(new Event('visibilitychange'));
    setOnline(false);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(prepare).toHaveBeenCalledTimes(2);
    live.resume();
    expect(prepare).toHaveBeenCalledTimes(3);
  } finally {
    live.close();
  }
});

it('gives a slow first snapshot a full read window, then enforces the heartbeat deadline', async () => {
  vi.useFakeTimers();
  const { live, prepare, onFailure } = setup(true);
  try {
    prepare.mockResolvedValueOnce(5);
    live.resume();
    await vi.advanceTimersByTimeAsync(readTimeoutMs - 1);
    expect(onFailure).not.toHaveBeenCalled();
    streams[0]!.snapshot('1');
    await vi.advanceTimersByTimeAsync(15_000);
    expect(onFailure).toHaveBeenCalledOnce();
  } finally {
    live.close();
  }
});

it('extends the same deadline during a burst and honours a shorter heartbeat', async () => {
  vi.useFakeTimers();
  const { live, receive, onFailure } = setup();
  try {
    await Promise.resolve();
    const stream = streams[0]!;
    stream.snapshot('1');
    const schedule = vi.spyOn(globalThis, 'setTimeout');
    for (let i = 0; i < 100; i++) {
      vi.advanceTimersByTime(100);
      stream.snapshot('2');
    }
    expect(schedule).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(21_000);
    expect(onFailure).not.toHaveBeenCalled();
    receive.mockReturnValueOnce(1);
    stream.snapshot('3');
    await vi.advanceTimersByTimeAsync(2_999);
    expect(onFailure).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(onFailure).toHaveBeenCalledOnce();
  } finally {
    live.close();
  }
});

it('backs off repeated short connections until updates span a heartbeat interval', async () => {
  vi.useFakeTimers();
  const { live, prepare } = setup();
  try {
    await Promise.resolve();
    for (const delay of [2000, 4000, 8000, 16_000, 30_000, 30_000]) {
      const count = streams.length;
      const stream = streams.at(-1)!;
      stream.snapshot('1');
      stream.onerror!();
      await vi.advanceTimersByTimeAsync(delay - 1);
      expect(prepare).toHaveBeenCalledTimes(count);
      await vi.advanceTimersByTimeAsync(1);
      expect(streams).toHaveLength(count + 1);
    }
    const stable = streams.at(-1)!;
    stable.snapshot('1');
    await vi.advanceTimersByTimeAsync(10_000);
    stable.dispatchEvent(new Event('heartbeat'));
    stable.onerror!();
    await vi.advanceTimersByTimeAsync(2000);
    expect(streams.at(-1)).not.toBe(stable);
  } finally {
    live.close();
  }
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

it('replaces a suspended stream on visibility restoration and ignores stale updates', async () => {
  const { live, receive } = setup();
  try {
    await Promise.resolve();
    document.dispatchEvent(new Event('visibilitychange'));
    expect(streams[0]!.close).toHaveBeenCalledOnce();
    await Promise.resolve();
    streams[0]!.snapshot('1');
    streams[1]!.snapshot('2');
    expect(receive).toHaveBeenCalledExactlyOnceWith(2, 'snapshot', '');
  } finally {
    live.close();
  }
});

it('refreshes a connected stream only on an explicit request for a new snapshot', async () => {
  const { live, prepare, receive } = setup();
  try {
    await Promise.resolve();
    streams[0]!.snapshot('1');
    await live.retry();
    expect(prepare).toHaveBeenCalledOnce();
    const refresh = live.refresh();
    await live.refresh();
    expect(prepare).toHaveBeenCalledTimes(2);
    expect(streams[0]!.close).toHaveBeenCalledOnce();
    streams[0]!.snapshot('2');
    streams[1]!.snapshot('3');
    await refresh;
    expect(receive.mock.calls).toEqual([
      [1, 'snapshot', ''],
      [3, 'snapshot', ''],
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
    expect(receive).toHaveBeenCalledExactlyOnceWith(2, 'snapshot', '');
    streams[1]!.dispatchEvent(new Event('forbidden'));
    expect(onStop).toHaveBeenCalledExactlyOnceWith('Access denied', 403);
    expect(streams[1]?.close).toHaveBeenCalledOnce();
    await live.retry();
    expect(prepare).toHaveBeenCalledTimes(2);
  } finally {
    live.close();
  }
});

it('stops a stream when the incoming snapshot belongs to another account', async () => {
  const { live, receive, onStop, onFailure, prepare } = setup();
  try {
    await Promise.resolve();
    receive.mockImplementationOnce(() => {
      throw new ApiError(403, 'Account changed.');
    });
    streams[0]!.snapshot('{}');
    expect(streams[0]!.close).toHaveBeenCalledOnce();
    expect(onStop).toHaveBeenCalledExactlyOnceWith('Account changed.', 403);
    expect(onFailure).not.toHaveBeenCalled();
    await live.retry();
    expect(prepare).toHaveBeenCalledOnce();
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

it('keeps manual recovery busy through the first update and releases it on pause', async () => {
  const { live, onFailure } = setup();
  try {
    await Promise.resolve();
    streams[0]!.snapshot('malformed');
    const finished = vi.fn();
    const first = live.retry().then(finished);
    await Promise.resolve();
    streams[1]!.dispatchEvent(new Event('heartbeat'));
    await Promise.resolve();
    expect(finished).not.toHaveBeenCalled();
    streams[1]!.snapshot('malformed');
    await first;
    expect(onFailure).toHaveBeenCalledTimes(2);
    const second = live.retry().then(finished);
    await Promise.resolve();
    live.pause();
    await second;
    expect(finished).toHaveBeenCalledTimes(2);
    expect(onFailure).toHaveBeenCalledTimes(2);
  } finally {
    live.close();
  }
});

it.each([0, Number.NaN, 1_000_000])(
  'backs off an invalid heartbeat of %s seconds',
  async (seconds) => {
    vi.useFakeTimers();
    const { live, prepare, onFailure } = setup(true);
    try {
      prepare.mockResolvedValueOnce(seconds);
      live.resume();
      await Promise.resolve();
      expect(streams).toHaveLength(0);
      expect(onFailure).toHaveBeenCalledOnce();
      await vi.advanceTimersByTimeAsync(2000);
      expect(streams).toHaveLength(1);
    } finally {
      live.close();
    }
  },
);
