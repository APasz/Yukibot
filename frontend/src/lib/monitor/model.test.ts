// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import { defaultDateTime } from '../../generated/date-time';
import {
  appendSample,
  logEvent,
  metrics,
  monitorClock,
  monitorStatus,
  nodeName,
  nearestSample,
  requestedTab,
  serializeDraft,
  trend,
  metricWarning,
  startStatus,
  type History,
  type Draft,
  type Sample,
  type Snapshot,
} from './model';

function sample(time: number, cpu = 50): Sample {
  return {
    captured_at_epoch_seconds: time,
    interval_seconds: 10,
    cpu_percent: cpu,
    ram_percent: 75,
    storage_percent: null,
  };
}

describe('Monitoring', () => {
  it('prioritises availability over latency and Discord warnings', () => {
    const slow = { high_latency: true, discord_state: null };
    expect(monitorStatus('offline', slow)).toBe('offline');
    expect(monitorStatus('connecting', slow)).toBe('connecting');
    expect(monitorStatus('online', slow)).toBe('degraded');
    expect(monitorStatus('online', null)).toBe('online');
  });

  it.each([
    ['starting', 'online'],
    ['commands_ready', 'online'],
    ['ready', 'online'],
    ['degraded', 'degraded'],
    ['gateway_degraded', 'degraded'],
    ['failed', 'degraded'],
  ] as const)('shows the correct status for Discord %s', (discord_state, expected) => {
    expect(monitorStatus('online', { high_latency: false, discord_state })).toBe(expected);
  });

  it('ignores the order of install permissions without rewriting the draft', () => {
    const draft: Draft = { section: 'installs', enabled: true, scopes: ['minecraft', 'factorio'] };
    expect(serializeDraft(draft)).toBe(
      serializeDraft({ ...draft, scopes: ['factorio', 'minecraft'] }),
    );
    expect(serializeDraft(draft)).not.toBe(serializeDraft({ ...draft, scopes: ['minecraft'] }));
    expect(draft.scopes).toEqual(['minecraft', 'factorio']);
  });
  it('resolves old links and quoted node names without reading production identities from the query', () => {
    expect(nodeName({ pathname: '/mod-web/nodes/node%20A/system/', search: '?node=B' })).toBe(
      'node A',
    );
    expect(requestedTab('?tab=system')).toBe('restarts');
    expect(requestedTab('?tab=operations&operation_id=job')).toBe('overview');
    expect(requestedTab('?tab=invalid')).toBe('overview');
  });
  it('keeps the latest reading per interval, expires old samples and handles clock resets', () => {
    let history: History = { retention_seconds: 60, sample_interval_seconds: 10, samples: [] };
    for (let t = 100; t <= 130; t += 2) history = appendSample(history, sample(t));
    expect(history.samples.map((s) => s.captured_at_epoch_seconds)).toEqual([108, 118, 128, 130]);
    history = appendSample(history, sample(190));
    expect(history.samples).toEqual([sample(130), sample(190)]);
    expect(appendSample(history, sample(5)).samples).toEqual([sample(5)]);
  });
  it('does not borrow readings across gaps or outside the sampled range', () => {
    const samples = [sample(10), sample(20), sample(370)];
    expect(nearestSample([], 10)).toBeUndefined();
    expect(
      [0, 10, 15, 16, 24, 220, 369, 900].map(
        (time) => nearestSample(samples, time)?.captured_at_epoch_seconds,
      ),
    ).toEqual([undefined, 10, 10, 20, 20, undefined, 370, undefined]);
  });
  it('uses the plotted resolution at downsampling boundaries', () => {
    const coarse = { ...sample(300), interval_seconds: 300 };
    const medium = { ...sample(600), interval_seconds: 60 };
    const samples = [coarse, medium, sample(680), sample(900)];
    expect(nearestSample(samples, 500)).toBe(medium);
    expect(nearestSample(samples, 660)).toBe(samples[2]);
    expect(nearestSample(samples, 750)).toBeUndefined();
  });

  it('ignores unavailable and short trends and uses percentage points', () => {
    expect(trend([sample(0), sample(59)], metrics[0])).toBeNull();
    const samples = [
      sample(0, 18),
      ...Array.from({ length: 48 }, (_, i) => sample(541 + 10 * i)),
      sample(1021, 39),
    ];
    expect(trend(samples, metrics[0])).toEqual({ delta: -11, minutes: 8 });
    expect(trend(samples, metrics[2])).toBeNull();
  });
  it('only shows a trend for the latest continuous run of values for that metric', () => {
    const samples = [sample(0), sample(480, 22), sample(500, 31), sample(520, 25)];
    expect(trend(samples, metrics[0])).toBeNull();
    samples.push(sample(540, 35));
    expect(trend(samples, metrics[0])).toEqual({ delta: 13, minutes: 1 });
    samples[2]!.cpu_percent = null;
    expect(trend(samples, metrics[0])).toBeNull();
    expect(trend(samples, metrics[1])).toEqual({ delta: 0, minutes: 1 });
  });
  it('distinguishes missing start data from a clear or blocked node', () => {
    expect(startStatus(undefined).text).toBe('Start status unavailable');
    expect(startStatus([]).text).toBe('No starts blocked');
    expect(startStatus(['survival', 'lobby'])).toEqual({
      text: 'Start blocked · survival, lobby',
      icon: 'alert',
      tone: 'warning',
    });
  });
  it('combines threshold and capacity warnings for each metric using the highest severity', () => {
    const standard = { warning: 75, critical: 90 };
    const defaults = { cpu: standard, ram: standard, storage: standard };
    const snapshot: Snapshot = {
      sample: sample(0),
      availability: 'online',
      version: null,
      revision: null,
      commit_url: null,
      deployed_at: null,
      hardware: {
        thresholds: { ...defaults, cpu: { warning: 45, critical: 50 } },
        blocked: ['survival'],
        cores: [],
        disks: [],
        ram_used_bytes: null,
        ram_total_bytes: null,
        storage_free_bytes: null,
        storage_total_bytes: null,
        system_uptime: null,
        bot_uptime: null,
        cpu_points: { available: 1, capacity: 8 },
        ram_points: { available: -1, capacity: 24 },
        scopes: {},
        portal_latency_ms: null,
        discord_latency_ms: null,
        discord_state: null,
        high_latency: false,
      },
    };
    expect(metricWarning(snapshot, defaults, metrics[0])).toEqual({
      text: 'CPU at 50% · Critical threshold 50%\n1 CPU point free',
      tone: 'negative',
    });
    expect(metricWarning(snapshot, defaults, metrics[1])).toEqual({
      text: 'RAM at 75% · Warning threshold 75%\nRAM overcommitted by 1 point',
      tone: 'negative',
    });
    expect(metricWarning(snapshot, defaults, metrics[2])).toBeNull();
    snapshot.hardware!.cpu_points = { available: -2, capacity: 8 };
    expect(metricWarning(snapshot, defaults, metrics[0])).toEqual({
      text: 'CPU at 50% · Critical threshold 50%\nCPU overcommitted by 2 points',
      tone: 'negative',
    });
    snapshot.hardware!.thresholds = null;
    snapshot.hardware!.cpu_points = null;
    expect(metricWarning(snapshot, defaults, metrics[0])).toBeNull();
    expect(metricWarning(snapshot, defaults, metrics[1])?.text).toContain('Warning threshold 75%');
    snapshot.sample!.storage_percent = 90;
    expect(metricWarning(snapshot, defaults, metrics[2])).toEqual({
      text: 'Storage at 90% · Critical threshold 90%',
      tone: 'negative',
    });
    snapshot.sample!.ram_percent = null;
    expect(metricWarning(snapshot, defaults, metrics[1])).toEqual({
      text: 'RAM overcommitted by 1 point',
      tone: 'negative',
    });
    expect(metricWarning({ ...snapshot, hardware: null }, defaults, metrics[0])).toBeNull();
  });
  it('respects the chosen hour cycle, including noon and midnight', () => {
    const clock12 = monitorClock({ ...defaultDateTime, use_24_hour_time: false }, 'en-GB');
    const clock24 = monitorClock(defaultDateTime, 'en-US');
    for (const [hour, twelve, twentyFour] of [
      [0, '12:30 AM', '00:30'],
      [12, '12:30 PM', '12:30'],
      [14, '2:30 PM', '14:30'],
    ] as const) {
      const local = new Date(2026, 0, 1, hour, 30);
      const utc = Date.UTC(2026, 0, 1, hour, 30) / 1000;
      for (const [clock, expected] of [
        [clock12, twelve],
        [clock24, twentyFour],
      ] as const) {
        expect(clock.shortTime(local).toUpperCase().replace(/\s/g, ' ')).toBe(expected);
        expect(clock.inZone(utc, 'UTC').toUpperCase().replace(/\s/g, ' ')).toContain(expected);
        expect(clock.timestamp(local.getTime() / 1000)).toContain(expected.split(' ')[0]);
        expect(clock.timestampMs(local.getTime())).toBe(clock.timestamp(local.getTime() / 1000));
      }
    }
  });

  it('keeps raw lines and renders timestamped log events as text', () => {
    const clock = monitorClock(defaultDateTime);
    expect(logEvent('not json', clock)).toMatchObject({ level: 'RAW', text: 'not json' });
    const line = {
      timestamp: '2026-01-01T10:30:00Z',
      level: 'warn',
      message: '<b>warning</b>',
      context: { user: 42 },
    };
    const event = logEvent(JSON.stringify(line), clock);
    expect(event).toMatchObject({
      level: 'WARN',
      message: line.message,
      time: clock.logTime(new Date(line.timestamp)),
    });
    expect(JSON.parse(event.text)).toEqual(line);
  });
});
