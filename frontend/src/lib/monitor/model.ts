import type { components } from '../../generated/api';
import { validatedData } from '../api';
import { redirectToSignIn } from '../signin';
import { monitorNodeSegment } from '../pages';
import { nodeStatus, pointTone } from '../node-status';
import { clockFields } from '../time';

export type Schema = components['schemas'];
export type Config = Schema['MonitorConfig'];
export type Snapshot = Schema['MonitorSnapshot'];
export type Sample = Schema['NodeSystemSample'];
export type History = Schema['NodeSystemHistory'];
export type Capabilities = Schema['NodeSystemCapabilities'];
export type Draft = Schema['MonitorEdit'];
export type Section = Draft['section'];
export type Tab = 'overview' | 'restarts' | 'properties' | 'discord' | 'logs';

/** App permissions are unordered. Discord activity order is part of the saved value. */
export function serializeDraft(draft: Draft) {
  return JSON.stringify(
    draft.section === 'installs' ? { ...draft, scopes: [...draft.scopes].sort() } : draft,
  );
}

export function nodeName(location: Pick<Location, 'pathname' | 'search'>) {
  const segment = monitorNodeSegment(location.pathname);
  return segment
    ? decodeURIComponent(segment)
    : (new URLSearchParams(location.search).get('node') ?? 'portal');
}

export function requestedTab(search: string): Tab {
  const value = new URLSearchParams(search).get('tab')?.trim().toLowerCase();
  switch (value) {
    case 'system':
      return 'restarts';
    case 'restarts':
    case 'discord':
    case 'properties':
    case 'logs':
      return value;
    default:
      return 'overview';
  }
}

export function propertySections(
  config: Config,
  capabilities: Capabilities,
  hardware: Snapshot['hardware'],
): Section[] {
  const result: Section[] = [];
  if (config.root) {
    if (hardware?.thresholds) result.push('thresholds');
    if (capabilities.supports_node_capacity) result.push('capacity');
    if (capabilities.supports_app_installer_settings) result.push('installs');
    if (capabilities.supports_node_disk_settings) result.push('disks');
  }
  if (capabilities.supports_node_font_sources) result.push('fonts');
  return result;
}

export function result<T>(response: { data?: T; error?: unknown; response: Response }): T {
  if (response.response.status === 401) redirectToSignIn();
  return validatedData(response, {
    404: 'This node or resource is unavailable.',
    422: 'Check the submitted values.',
    413: 'The submitted settings are too large.',
  });
}

export const path = (node_name: string) => ({ path: { node_name } });
export function eventsUrl(name: string) {
  const url = new URL(
    '/api/monitor/' + encodeURIComponent(name) + '/events',
    window.location.origin,
  );
  return url;
}
export const metrics = [
  { name: 'cpu', key: 'cpu_percent', label: 'CPU', icon: 'cpu', color: 'var(--mod-accent)' },
  { name: 'ram', key: 'ram_percent', label: 'RAM', icon: 'ram', color: 'var(--mod-info)' },
  {
    name: 'storage',
    key: 'storage_percent',
    label: 'Storage',
    icon: 'disk',
    color: 'var(--mod-warning)',
  },
] as const;
export type Metric = (typeof metrics)[number];

export const chartRanges = [1, 6, 12, 24] as const;
export type ChartOptions = {
  hours: (typeof chartRanges)[number];
  hidden: Metric['name'][];
};

/** Allow for sampling jitter and transitions between history resolutions. */
export function historyGap(before: Sample, after: Sample) {
  return (
    after.captured_at_epoch_seconds - before.captured_at_epoch_seconds >
    2 * Math.max(before.interval_seconds, after.interval_seconds)
  );
}

/** Snap to the closest plotted reading, never across a break in the series. */
export function nearestSample(samples: readonly Sample[], time: number): Sample | undefined {
  let left = 0;
  let right = samples.length;
  while (left < right) {
    const middle = (left + right) >>> 1;
    if (samples[middle]!.captured_at_epoch_seconds < time) left = middle + 1;
    else right = middle;
  }
  const before = samples[left - 1];
  const after = samples[left];
  const since = before ? time - before.captured_at_epoch_seconds : Infinity;
  const until = after ? after.captured_at_epoch_seconds - time : Infinity;
  const nearest = since <= until ? before : after;
  if (before && after && !historyGap(before, after)) return nearest;
  if (nearest && Math.min(since, until) <= nearest.interval_seconds / 2) return nearest;
}

export function percent(value: number | null | undefined) {
  return value == null ? '—' : value + '%';
}

export type Clock = ReturnType<typeof monitorClock>;

/** Use the viewer's hour cycle without overriding their locale or the selected anchor zone. */
export function monitorClock(use24Hour: boolean, locale?: string) {
  const time = clockFields(use24Hour);
  const withSeconds = { ...time, second: '2-digit' } as const;
  const dateTime = new Intl.DateTimeFormat(locale, {
    ...withSeconds,
    year: 'numeric',
    month: 'numeric',
    day: 'numeric',
  });
  const zones = new Map<string, Intl.DateTimeFormat>();
  return {
    use24Hour,
    shortTime: new Intl.DateTimeFormat(locale, time).format,
    logTime: new Intl.DateTimeFormat(locale, withSeconds).format,
    timestampMs: dateTime.format,
    timestamp(seconds: number | null | undefined) {
      return seconds == null ? '—' : dateTime.format(seconds * 1000);
    },
    inZone(seconds: number, timeZone: string) {
      let format = zones.get(timeZone);
      if (!format) {
        format = new Intl.DateTimeFormat(locale, {
          ...time,
          timeZone,
          weekday: 'short',
          timeZoneName: 'short',
        });
        zones.set(timeZone, format);
      }
      return format.format(seconds * 1000);
    },
  };
}

export const discordStates = {
  starting: { label: 'starting', tone: 'warning' },
  commands_ready: { label: 'commands ready', tone: undefined },
  ready: { label: 'ready', tone: undefined },
  degraded: { label: 'degraded', tone: 'warning' },
  gateway_degraded: { label: 'gateway degraded', tone: 'warning' },
  failed: { label: 'failed', tone: 'negative' },
} as const satisfies Record<
  Schema['DiscordServiceState'],
  { label: string; tone: 'negative' | 'warning' | undefined }
>;

export function monitorStatus(
  availability: Snapshot['availability'],
  hardware: Pick<Schema['MonitorHardware'], 'discord_state' | 'high_latency'> | null | undefined,
) {
  const discord = hardware?.discord_state;
  const warning = discord != null && discord !== 'starting' && discordStates[discord].tone != null;
  return nodeStatus(availability, hardware?.high_latency || warning);
}

export function startStatus(blocked: readonly string[] | undefined) {
  if (!blocked) return { text: 'Start status unavailable', icon: 'info', tone: 'neutral' } as const;
  if (!blocked.length)
    return { text: 'No starts blocked', icon: 'check', tone: 'neutral' } as const;
  return { text: 'Start blocked · ' + blocked.join(', '), icon: 'alert', tone: 'warning' } as const;
}

export function metricWarning(
  snapshot: Snapshot,
  defaults: Schema['NodeThresholds'],
  metric: Metric,
) {
  const hardware = snapshot.hardware;
  if (!hardware) return null;
  const messages: string[] = [];
  let tone: 'warning' | 'negative' = 'warning';
  const value = snapshot.sample?.[metric.key];
  const thresholds = (hardware.thresholds ?? defaults)[metric.name];
  if (value != null && value >= thresholds.warning) {
    const critical = value >= thresholds.critical;
    if (critical) tone = 'negative';
    messages.push(
      `${metric.label} at ${percent(value)} · ${critical ? 'Critical' : 'Warning'} threshold ${percent(critical ? thresholds.critical : thresholds.warning)}`,
    );
  }
  const points =
    metric.name === 'storage'
      ? null
      : hardware[metric.name === 'cpu' ? 'cpu_points' : 'ram_points'];
  if (points) {
    const pointSeverity = pointTone(points.available, points.capacity);
    if (pointSeverity !== 'neutral') {
      if (pointSeverity === 'negative') tone = 'negative';
      const count = Math.abs(points.available);
      const unit = count === 1 ? 'point' : 'points';
      messages.push(
        points.available < 0
          ? `${metric.label} overcommitted by ${count} ${unit}`
          : `${count} ${metric.label} ${unit} free`,
      );
    }
  }
  return messages.length ? { text: messages.join('\n'), tone } : null;
}

export function appendSample(history: History, sample: Sample): History {
  const time = sample.captured_at_epoch_seconds;
  const last = history.samples.at(-1);
  if (last && last.captured_at_epoch_seconds > time) return { ...history, samples: [sample] };
  const interval = history.sample_interval_seconds;
  const bucket = (item: Sample) => Math.floor(item.captured_at_epoch_seconds / interval);
  const end =
    last && bucket(last) === bucket(sample) ? history.samples.length - 1 : history.samples.length;
  let start = 0;
  while (
    start < end &&
    history.samples[start]!.captured_at_epoch_seconds < time - history.retention_seconds
  )
    start++;
  if (
    last &&
    last.captured_at_epoch_seconds === time &&
    metrics.every(({ key }) => last[key] === sample[key])
  )
    return history;
  const samples = history.samples.slice(start, end);
  samples.push(sample);
  return { ...history, samples };
}

export function trend(samples: readonly Sample[], metric: Metric) {
  const latest = samples.at(-1);
  const value = latest?.[metric.key];
  if (!latest || value == null) return null;
  let first = latest;
  const cutoff = latest.captured_at_epoch_seconds - 600;
  for (let i = samples.length - 2; i >= 0; i--) {
    const item = samples[i]!;
    if (
      item.captured_at_epoch_seconds < cutoff ||
      item[metric.key] == null ||
      historyGap(item, first)
    )
      break;
    first = item;
  }
  const before = first[metric.key];
  if (before == null || latest.captured_at_epoch_seconds - first.captured_at_epoch_seconds < 60)
    return null;
  return {
    delta: value - before,
    minutes: Math.round((latest.captured_at_epoch_seconds - first.captured_at_epoch_seconds) / 60),
  };
}

export function logEvent(line: string, clock: Clock) {
  const raw = { level: 'RAW', timestamp: '', time: '—', message: line, text: line };
  let event: unknown;
  try {
    event = JSON.parse(line);
  } catch {
    return raw;
  }
  if (!event || typeof event !== 'object' || Array.isArray(event)) return raw;
  const timestamp =
    'timestamp' in event && typeof event.timestamp === 'string' ? event.timestamp : '';
  const date = new Date(timestamp);
  return {
    timestamp,
    time: Number.isFinite(date.valueOf()) ? clock.logTime(date) : '—',
    level: 'level' in event && typeof event.level === 'string' ? event.level.toUpperCase() : 'INFO',
    message: 'message' in event && typeof event.message === 'string' ? event.message : 'No message',
    text: JSON.stringify(event, null, 2),
  };
}
