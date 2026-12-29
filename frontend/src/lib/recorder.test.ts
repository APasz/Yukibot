import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { measureProbe, Recorder } from './recorder';
import type { Context, Limits, MonitoredApp, Recording, Target } from './types';

const target: Target = {
  id: 'erin',
  label: 'Erin',
  url: 'https://example.invalid/ping',
  kind: 'node',
};
const timing = { target_id: 'erin', offset_ms: 0, hidden: false, browser_delay_ms: 0 };
const limits: Limits = {
  interval_ms: 2000,
  timeout_ms: 5000,
  context_interval_ms: 10000,
  max_duration_ms: 60000,
  max_targets: 16,
  retention_days: 7,
};

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal('window', { location: { origin: 'https://portal.invalid' } });
  vi.stubGlobal('document', { hidden: false });
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('probe transport', () => {
  it('measures successful requests without sending credentials to a node', async () => {
    const fetch = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal('fetch', fetch);
    const result = await measureProbe(target, timing, 5000, new AbortController().signal);
    expect(result?.status).toBe('ok');
    expect(fetch).toHaveBeenCalledOnce();
    expect(fetch.mock.calls[0]?.[1]).toMatchObject({
      credentials: 'omit',
      cache: 'no-store',
      redirect: 'error',
    });
  });

  const dashboard = { ...target, warmup: true };

  it.each([
    { requestStart: 805, responseStart: 820, startTime: 801, responseEnd: 821, expected: 15 },
    { requestStart: 0, responseStart: 0, startTime: 801, responseEnd: 821, expected: 20 },
    { requestStart: 0, responseStart: 0, startTime: 790, responseEnd: 821, expected: 160 },
    { requestStart: 0, responseStart: 0, startTime: 801, responseEnd: 990, expected: 160 },
    { requestStart: 0, responseStart: 0, expected: 160 },
    { requestStart: 10, responseStart: 20, expected: 160 },
  ])('times only the latest dashboard request with %o', async (entry) => {
    vi.stubGlobal('PerformanceObserver', undefined);
    class ResourceTiming {}
    vi.stubGlobal('PerformanceResourceTiming', ResourceTiming);
    const lookup = vi.fn().mockReturnValue([Object.assign(new ResourceTiming(), entry)]);
    vi.spyOn(performance, 'getEntriesByName').mockImplementation(lookup);
    const fetch = vi.fn(async (_url: string) => {
      vi.advanceTimersByTime(fetch.mock.calls.length === 1 ? 800 : 160);
      return new Response(null, { status: 204 });
    });
    vi.stubGlobal('fetch', fetch);
    const result = await measureProbe(dashboard, timing, 4000, new AbortController().signal);
    expect(result).toMatchObject({ status: 'ok', rtt_ms: entry.expected });
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(fetch.mock.calls[0]?.[0]).not.toEqual(fetch.mock.calls[1]?.[0]);
    expect(lookup).toHaveBeenCalledExactlyOnceWith(fetch.mock.calls[1]?.[0], 'resource');
    expect(vi.getTimerCount()).toBe(0);
  });

  it.each(['queued', 'late', 'missing', 'cancelled'] as const)(
    'handles %s timing data when the resource timing buffer is full',
    async (delivery) => {
      class ResourceTiming {
        constructor(readonly name: string) {}
        requestStart = 805;
        responseStart = 820;
      }
      const controller = new AbortController();
      const records: ResourceTiming[] = [];
      const disconnect = vi.fn();
      let publish: (entry: ResourceTiming) => void;
      class Observer {
        static supportedEntryTypes = ['resource'];
        constructor(notify: (list: { getEntriesByName(name: string): ResourceTiming[] }) => void) {
          publish = (entry) =>
            notify({
              getEntriesByName: (name) => (name === entry.name ? [entry] : []),
            });
        }
        observe = vi.fn();
        takeRecords = () => (delivery === 'queued' ? records : []);
        disconnect = disconnect;
      }
      vi.stubGlobal('PerformanceResourceTiming', ResourceTiming);
      vi.stubGlobal('PerformanceObserver', Observer);
      vi.spyOn(performance, 'getEntriesByName').mockReturnValue([]);
      vi.stubGlobal('fetch', async (url: string) => {
        records.push(new ResourceTiming(url));
        vi.advanceTimersByTime(records.length === 1 ? 800 : 265);
        if (records.length === 2) {
          if (delivery === 'late') setTimeout(() => publish(new ResourceTiming(url)), 5);
          if (delivery === 'cancelled') setTimeout(() => controller.abort(), 5);
        }
        return new Response(null, { status: 204 });
      });
      const result = measureProbe(dashboard, timing, 4000, controller.signal);
      await vi.advanceTimersByTimeAsync(100);
      if (delivery === 'cancelled') expect(await result).toBeNull();
      else
        expect(await result).toMatchObject({
          status: 'ok',
          rtt_ms: delivery === 'missing' ? 265 : 15,
        });
      expect(disconnect).toHaveBeenCalledOnce();
      expect(vi.getTimerCount()).toBe(0);
    },
  );

  it.each([
    ['node', new Response('Sign in')],
    ['node', Response.json({ ok: true })],
    ['portal', new Response('Sign in')],
    ['portal', Response.json({ ok: false })],
    ['portal', Response.json({ ok: true }, { headers: { 'Content-Type': 'application/jsonp' } })],
  ] as const)('stops after an invalid %s warm-up', async (kind, response) => {
    const fetch = vi.fn().mockResolvedValue(response);
    vi.stubGlobal('fetch', fetch);
    const result = await measureProbe(
      { ...dashboard, kind },
      timing,
      4000,
      new AbortController().signal,
    );
    expect(result?.status).toBe('network_error');
    expect(fetch).toHaveBeenCalledOnce();
  });

  it('discards errors if the recording stops while releasing the response', async () => {
    const controller = new AbortController();
    const body = new ReadableStream({ cancel: () => controller.abort() });
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(body, { status: 503 })));
    expect(await measureProbe(target, timing, 4000, controller.signal)).toBeNull();
  });

  it('cancels both requests when the dashboard disconnects', async () => {
    const controller = new AbortController();
    const fetch = vi.fn(async () => {
      controller.abort();
      return new Response(null, { status: 204 });
    });
    vi.stubGlobal('fetch', fetch);
    expect(await measureProbe(dashboard, timing, 4000, controller.signal)).toBeNull();
    expect(fetch).toHaveBeenCalledOnce();
    expect(vi.getTimerCount()).toBe(0);
  });

  it('reports HTTP errors separately from request failures', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(null, { status: 503 })));
    expect(await measureProbe(target, timing, 5000, new AbortController().signal)).toMatchObject({
      status: 'http_error',
      http_status: 503,
    });
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Network unavailable')));
    expect(await measureProbe(target, timing, 5000, new AbortController().signal)).toMatchObject({
      status: 'network_error',
    });
  });

  it('does not count stopping a recording as a network failure', async () => {
    const abort = new AbortController();
    abort.abort();
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new DOMException('Aborted', 'AbortError')));
    expect(await measureProbe(target, timing, 5000, abort.signal)).toBeNull();
  });

  it('shares one deadline and distinguishes timeouts from browser stalls', async () => {
    vi.stubGlobal(
      'fetch',
      vi
        .fn(
          (_url: string, init: RequestInit) =>
            new Promise((_resolve, reject) => {
              init.signal?.addEventListener('abort', () =>
                reject(new DOMException('Aborted', 'AbortError')),
              );
            }),
        )
        .mockImplementationOnce(async () => {
          vi.advanceTimersByTime(800);
          return new Response(null, { status: 204 });
        }),
    );
    const timed = measureProbe(dashboard, timing, 5000, new AbortController().signal);
    await vi.advanceTimersByTimeAsync(4200);
    expect(await timed).toMatchObject({ status: 'timeout' });

    let finish: ((value: Response) => void) | undefined;
    vi.stubGlobal(
      'fetch',
      vi.fn(
        () =>
          new Promise<Response>((resolve) => {
            finish = resolve;
          }),
      ),
    );
    const stalled = measureProbe(target, timing, 5000, new AbortController().signal);
    await vi.advanceTimersByTimeAsync(15000);
    finish?.(new Response(null, { status: 204 }));
    expect(await stalled).toMatchObject({ status: 'browser_delayed' });
  });
});

it('retains observations through outages, records markers, and stops without leaking timers', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Offline')));
  const snapshots: Recording[] = [];
  const stopped = vi.fn();
  const context: Context = { observed_at_ms: 0, nodes: [] };
  const recorder = new Recorder(
    [target],
    'UL',
    limits,
    (recording) => snapshots.push(recording),
    async () => context,
    stopped,
  );
  await vi.advanceTimersByTimeAsync(6000);
  recorder.mark('Container delayed');
  await recorder.stop();
  const final = snapshots.at(-1);
  expect(final?.probes.length).toBeGreaterThanOrEqual(3);
  expect(final?.probes.every((probe) => probe.status === 'network_error')).toBe(true);
  expect(final?.markers[0]?.label).toBe('Container delayed');
  expect(final?.duration_ms).toBe(6000);
  expect(stopped).toHaveBeenCalledOnce();
  expect(vi.getTimerCount()).toBe(0);
});

it('places context at response time and freezes the duration when stopped with a request pending', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Offline')));
  let finishContext: ((context: Context) => void) | undefined;
  const recorder = new Recorder(
    [target],
    'UL',
    limits,
    () => {},
    () =>
      new Promise<Context>((resolve) => {
        finishContext = resolve;
      }),
    () => {},
  );
  await vi.advanceTimersByTimeAsync(3000);
  finishContext?.({ observed_at_ms: Date.now(), nodes: [] });
  await vi.advanceTimersByTimeAsync(10000);
  expect(recorder.recording.contexts[0]?.offset_ms).toBe(3000);
  const stopped = recorder.stop();
  await vi.advanceTimersByTimeAsync(2000);
  finishContext?.({ observed_at_ms: Date.now(), nodes: [] });
  await stopped;
  expect(recorder.recording.duration_ms).toBe(13000);
  expect(recorder.recording.contexts).toHaveLength(1);
  expect(vi.getTimerCount()).toBe(0);
});

it('keeps the monitored app and its process observations with the recording', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(null, { status: 204 })));
  const app: MonitoredApp = {
    target_id: 'erin',
    node_label: 'Erin',
    app_name: 'ul',
    label: 'Undead Legacy',
  };
  const context: Context = {
    observed_at_ms: Date.now(),
    nodes: [],
    app: {
      app,
      player_count: 2,
      player_capacity: 12,
      process: {
        state: 'running',
        captured_at_ms: Date.now(),
        pid: 123,
        cpu_percent: 175.5,
        memory_rss_bytes: 4096,
      },
    },
  };
  const recorder = new Recorder(
    [target],
    'UL',
    limits,
    () => {},
    async () => context,
    () => {},
    app,
  );
  await vi.advanceTimersByTimeAsync(1000);
  await recorder.stop();
  expect(recorder.recording.monitored_app).toEqual(app);
  expect(recorder.recording.contexts[0]?.snapshot?.app?.process.cpu_percent).toBe(175.5);
  expect(recorder.recording.contexts[0]?.snapshot?.app?.player_count).toBe(2);
});
