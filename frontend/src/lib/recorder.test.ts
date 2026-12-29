import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { measureProbe } from './probes';
import { Recorder, type RecorderOptions } from './recorder';
import type {
  Context,
  Limits,
  MonitoredApp,
  PortalBatch,
  PortalProbe,
  Recording,
  Target,
} from './types';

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
  browser_delay_threshold_ms: 100,
  max_duration_ms: 60000,
  max_targets: 16,
  retention_days: 7,
};

function portalBatch(probes: PortalProbe[] = [], timestamp = Date.now()): PortalBatch {
  return { received_at_ms: timestamp, sent_at_ms: timestamp, probes };
}

const options: RecorderOptions = {
  targets: [target],
  title: 'UL',
  limits,
  onChange: () => {},
  onStop: () => {},
  loadContext: async () => ({ observed_at_ms: Date.now(), nodes: [] }),
  loadPortal: async () => portalBatch(),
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

function mockTiming(entry: Partial<PerformanceResourceTiming>) {
  class ResourceEntry implements PerformanceEntry {
    entryType = 'resource';
    name = target.url;
    duration = 0;
    startTime = 0;
    toJSON() {
      return entry;
    }
  }
  vi.stubGlobal('PerformanceObserver', undefined);
  vi.stubGlobal('PerformanceResourceTiming', ResourceEntry);
  return vi
    .spyOn(performance, 'getEntriesByName')
    .mockReturnValue([Object.assign(new ResourceEntry(), entry)]);
}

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

  it.each([
    {
      entry: {
        connectStart: 2,
        connectEnd: 12,
        requestStart: 15,
        responseStart: 42,
        responseEnd: 50,
      },
      resource: { connect_ms: 10, first_byte_ms: 27, after_response_ms: 150 },
    },
    {
      entry: { requestStart: 0, responseStart: 0, responseEnd: 44 },
      resource: { connect_ms: null, first_byte_ms: null, after_response_ms: 156 },
    },
    {
      entry: { requestStart: 10, responseStart: 10, responseEnd: 205 },
      resource: { connect_ms: null, first_byte_ms: 0, after_response_ms: null },
    },
    { entry: { requestStart: 15, responseStart: 12, responseEnd: 205 }, resource: undefined },
  ])('records one request with available browser phases: $entry', async ({ entry, resource }) => {
    mockTiming(entry);
    const fetch = vi.fn(async () => {
      vi.advanceTimersByTime(200);
      return new Response(null, { status: 204 });
    });
    vi.stubGlobal('fetch', fetch);
    const result = await measureProbe(
      target,
      timing,
      5000,
      new AbortController().signal,
      'recording',
    );
    expect(result).toEqual({ ...timing, status: 'ok', rtt_ms: 200, resource });
    expect(fetch).toHaveBeenCalledOnce();
    expect(vi.getTimerCount()).toBe(0);
  });

  it.each([
    { requestStart: 805, responseStart: 820, startTime: 801, responseEnd: 821, expected: 15 },
    { requestStart: 0, responseStart: 0, startTime: 801, responseEnd: 821, expected: 20 },
    { requestStart: 0, responseStart: 0, startTime: 790, responseEnd: 821, expected: 160 },
    { requestStart: 0, responseStart: 0, startTime: 801, responseEnd: 990, expected: 160 },
    { requestStart: 0, responseStart: 0, expected: 160 },
    { requestStart: 10, responseStart: 20, expected: 160 },
  ])('times only the latest dashboard request with %o', async (entry) => {
    const lookup = mockTiming(entry);
    const fetch = vi.fn(async (_url: string) => {
      vi.advanceTimersByTime(fetch.mock.calls.length === 1 ? 800 : 160);
      return new Response(null, { status: 204 });
    });
    vi.stubGlobal('fetch', fetch);
    const result = await measureProbe(target, timing, 4000, new AbortController().signal, 'warmup');
    expect(result).toMatchObject({ status: 'ok', rtt_ms: entry.expected });
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(fetch.mock.calls[0]?.[0]).not.toEqual(fetch.mock.calls[1]?.[0]);
    expect(lookup).toHaveBeenCalledExactlyOnceWith(fetch.mock.calls[1]?.[0], 'resource');
    expect(vi.getTimerCount()).toBe(0);
  });

  it.each(['observe', 'takeRecords', 'lookup', 'disconnect'] as const)(
    'keeps the HTTP result when %s fails',
    async (failure) => {
      const blocked = () => {
        throw new Error('Timing unavailable');
      };
      const disconnect = vi.fn(failure === 'disconnect' ? blocked : () => {});
      class Observer {
        static supportedEntryTypes = ['resource'];
        observe = failure === 'observe' ? blocked : vi.fn();
        takeRecords = blocked;
        disconnect = disconnect;
      }
      vi.stubGlobal('PerformanceObserver', failure === 'lookup' ? undefined : Observer);
      vi.spyOn(performance, 'getEntriesByName').mockImplementation(blocked);
      vi.stubGlobal('fetch', async () => {
        vi.advanceTimersByTime(120);
        return new Response(null, { status: 204 });
      });
      const result = await measureProbe(
        target,
        timing,
        5000,
        new AbortController().signal,
        'recording',
      );
      expect(result).toMatchObject({ status: 'ok', rtt_ms: 120 });
      expect(disconnect).toHaveBeenCalledTimes(failure === 'lookup' ? 0 : 1);
      expect(vi.getTimerCount()).toBe(0);
    },
  );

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
        constructor(notify: (list: { getEntries(): ResourceTiming[] }) => void) {
          publish = (entry) => notify({ getEntries: () => [entry] });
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
      const result = measureProbe(target, timing, 4000, controller.signal, 'warmup');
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

  it('routes concurrent timings by URL and drains the shared queue once', async () => {
    class Timing {
      constructor(
        readonly name: string,
        readonly requestStart: number,
        readonly responseStart: number,
      ) {}
    }
    const records: Timing[] = [];
    const observe = vi.fn();
    const disconnect = vi.fn();
    const takeRecords = vi.fn(() => records.splice(0));
    vi.stubGlobal('PerformanceResourceTiming', Timing);
    vi.stubGlobal(
      'PerformanceObserver',
      class {
        static supportedEntryTypes = ['resource'];
        observe = observe;
        disconnect = disconnect;
        takeRecords = takeRecords;
      },
    );
    const signal = new AbortController().signal;
    vi.stubGlobal('fetch', async (url: string) => {
      const start = performance.now() + 1;
      records.unshift(new Timing(url, start, start + (url.includes('/other') ? 7 : 3)));
      vi.advanceTimersByTime(10);
      return new Response(null, { status: 204 });
    });
    const probes = await Promise.all(
      [target.url, '/other'].map((url) =>
        measureProbe({ ...target, url }, timing, 5000, signal, 'recording'),
      ),
    );
    expect(probes).toMatchObject([
      { resource: { first_byte_ms: 3 } },
      { resource: { first_byte_ms: 7 } },
    ]);
    expect(observe).toHaveBeenCalledOnce();
    expect(takeRecords).toHaveBeenCalledOnce();
    expect(disconnect).toHaveBeenCalledOnce();
  });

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
      { ...target, kind },
      timing,
      4000,
      new AbortController().signal,
      'warmup',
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
    expect(await measureProbe(target, timing, 4000, controller.signal, 'warmup')).toBeNull();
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
    const timed = measureProbe(target, timing, 5000, new AbortController().signal, 'warmup');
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

it('batches simultaneous samples, preserves published drafts and flushes on stop', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Offline')));
  vi.stubGlobal('requestAnimationFrame', (draw: FrameRequestCallback) =>
    setTimeout(() => draw(performance.now()), 16),
  );
  vi.stubGlobal('cancelAnimationFrame', clearTimeout);
  const snapshots: Recording[] = [];
  const recorder = new Recorder({
    ...options,
    targets: [target, { ...target, id: 'yuki' }],
    loadPortal: async () =>
      portalBatch([{ target_id: 'erin', captured_at_ms: Date.now(), latency_ms: 3 }]),
    onChange: (recording) => snapshots.push(recording),
  });
  await vi.advanceTimersByTimeAsync(2001);
  expect(snapshots).toHaveLength(2);
  await recorder.stop();
  expect(snapshots).toHaveLength(3);
  expect(snapshots.map(({ probes }) => probes.length)).toEqual([0, 2, 4]);
  expect(snapshots.map(({ portal_probes }) => portal_probes?.length)).toEqual([0, 1, 2]);
  expect(snapshots.map(({ contexts }) => contexts.length)).toEqual([0, 1, 1]);
  expect(vi.getTimerCount()).toBe(0);
});

it('retains observations through outages, records markers, and stops without leaking timers', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Offline')));
  const snapshots: Recording[] = [];
  const stopped = vi.fn();
  const recorder = new Recorder({
    ...options,
    onChange: (recording) => snapshots.push(recording),
    onStop: stopped,
  });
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
  const recorder = new Recorder({
    ...options,
    loadContext: () =>
      new Promise<Context>((resolve) => {
        finishContext = resolve;
      }),
  });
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
  const recorder = new Recorder({
    ...options,
    monitoredApp: app,
    loadContext: async () => context,
  });
  await vi.advanceTimersByTimeAsync(1000);
  await recorder.stop();
  expect(recorder.recording.monitored_app).toEqual(app);
  expect(recorder.recording.contexts[0]?.snapshot?.app?.process.cpu_percent).toBe(175.5);
  expect(recorder.recording.contexts[0]?.snapshot?.app?.player_count).toBe(2);
});

it('uses fixed rounds and skips only the destination still in flight', async () => {
  const starts: [string, number][] = [];
  vi.stubGlobal('fetch', (url: string) => {
    const path = new URL(url).pathname;
    starts.push([path, performance.now()]);
    const latency = path === '/slow' ? 2400 : 120;
    return new Promise<Response>((resolve) => {
      setTimeout(() => resolve(new Response(null, { status: 204 })), latency);
    });
  });
  const recorder = new Recorder({
    ...options,
    targets: [target, { ...target, id: 'slow', url: '/slow' }],
  });
  await vi.advanceTimersByTimeAsync(6700);
  await recorder.stop();
  expect(starts).toEqual([
    ['/ping', 0],
    ['/slow', 0],
    ['/ping', 2000],
    ['/ping', 4000],
    ['/slow', 4000],
    ['/ping', 6000],
  ]);
  expect(recorder.recording.probes.every((probe) => probe.browser_delay_ms === 0)).toBe(true);
  expect(recorder.recording.probes.map((probe) => probe.offset_ms)).toEqual([
    0, 0, 2000, 4000, 4000, 6000,
  ]);
  expect(vi.getTimerCount()).toBe(0);
});

it('flags a late start and skips missed ticks without replaying them', async () => {
  const fetch = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
  vi.stubGlobal('fetch', fetch);
  const clock = vi.fn(() => 0);
  vi.stubGlobal('PerformanceObserver', undefined);
  vi.stubGlobal('performance', { now: clock });
  const recorder = new Recorder(options);
  await vi.advanceTimersByTimeAsync(100);
  clock.mockReturnValue(2300);
  await vi.advanceTimersByTimeAsync(1900);
  expect(recorder.recording.probes.at(-1)).toMatchObject({
    status: 'ok',
    offset_ms: 2300,
    browser_delay_ms: 300,
  });
  clock.mockReturnValue(9500);
  await vi.advanceTimersByTimeAsync(1700);
  expect(recorder.recording.probes.at(-1)).toMatchObject({
    status: 'browser_delayed',
    offset_ms: 9500,
    browser_delay_ms: 5500,
  });
  expect(fetch).toHaveBeenCalledTimes(2);
  clock.mockReturnValue(10000);
  await vi.advanceTimersByTimeAsync(500);
  expect(fetch).toHaveBeenCalledTimes(3);
  expect(recorder.recording.probes.at(-1)).toMatchObject({ offset_ms: 10000, browser_delay_ms: 0 });
  await recorder.stop();
  expect(vi.getTimerCount()).toBe(0);
});

it('records unique Portal captures only for selected nodes and recovers from outages', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(null, { status: 204 })));
  const sample = { target_id: target.id, captured_at_ms: Date.now(), latency_ms: 3 };
  const other = { ...sample, target_id: 'other', captured_at_ms: sample.captured_at_ms + 5 };
  const later = { ...sample, captured_at_ms: sample.captured_at_ms + 6000 };
  const loadPortal = vi
    .fn<RecorderOptions['loadPortal']>()
    .mockResolvedValueOnce(portalBatch([sample, other]))
    .mockResolvedValueOnce(portalBatch([sample], Date.now() + 2000))
    .mockRejectedValueOnce(new Error('Offline'))
    .mockResolvedValueOnce(portalBatch([later], later.captured_at_ms));
  const loadContext = vi.fn(options.loadContext);
  const recorder = new Recorder({ ...options, loadPortal, loadContext });
  await vi.advanceTimersByTimeAsync(6100);
  await recorder.stop();
  expect(recorder.recording.portal_probes).toEqual([sample, later]);
  expect(loadPortal.mock.calls.map(([, after]) => after)).toEqual([
    undefined,
    other.captured_at_ms,
    other.captured_at_ms,
    other.captured_at_ms,
  ]);
  expect(loadContext).toHaveBeenCalledOnce();
  expect(recorder.recording.probes).toHaveLength(4);
  expect(vi.getTimerCount()).toBe(0);
});

it('uses the most precise poll to align clocks and keeps raw captures and cursors', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Offline')));
  const start = Date.now();
  const samples: PortalProbe[] = [];
  const loadPortal = vi.fn<RecorderOptions['loadPortal']>(async () => {
    const sentAt = Date.now();
    const precise = samples.length === 1;
    const received = sentAt + 60000 + (precise ? 10 : 300);
    const captured = received + (precise ? 1000 : 0);
    const sample = { target_id: target.id, captured_at_ms: captured, latency_ms: 3 };
    samples.push(sample);
    await new Promise((resolve) => setTimeout(resolve, precise ? 1020 : 400));
    return { received_at_ms: received, sent_at_ms: captured, probes: [sample] };
  });
  const recorder = new Recorder({ ...options, loadPortal });
  await vi.advanceTimersByTimeAsync(4500);
  await recorder.stop();
  expect(recorder.recording.portal_clock_offset_ms).toBe(60000);
  expect(recorder.recording.portal_probes).toEqual(samples);
  expect(loadPortal.mock.calls.map(([, after]) => after)).toEqual([
    undefined,
    start + 60300,
    start + 63010,
  ]);
});

it('keeps browser rounds running during a slow Portal poll and discards its result on stop', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Offline')));
  const loadPortal = vi.fn<RecorderOptions['loadPortal']>(
    (signal) =>
      new Promise((resolve) => {
        signal.addEventListener(
          'abort',
          () =>
            resolve(
              portalBatch([{ target_id: target.id, captured_at_ms: Date.now(), latency_ms: 3 }]),
            ),
          { once: true },
        );
      }),
  );
  const recorder = new Recorder({ ...options, loadPortal });
  await vi.advanceTimersByTimeAsync(4100);
  await recorder.stop();
  expect(loadPortal).toHaveBeenCalledOnce();
  expect(recorder.recording.probes).toHaveLength(3);
  expect(recorder.recording.portal_probes).toEqual([]);
  expect(recorder.recording.portal_clock_offset_ms).toBeUndefined();
  expect(vi.getTimerCount()).toBe(0);
});

it('does not request node measurements for a Portal-only recording', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(null, { status: 204 })));
  const loadPortal = vi.fn(options.loadPortal);
  const recorder = new Recorder({
    ...options,
    targets: [{ ...target, kind: 'portal' }],
    loadPortal,
  });
  await vi.advanceTimersByTimeAsync(2100);
  await recorder.stop();
  expect(loadPortal).not.toHaveBeenCalled();
});
