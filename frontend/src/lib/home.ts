import type { components } from '../generated/api';
import { validateHomeSnapshot, validateHomeUsage } from '../generated/home-validator';
import type { IconName } from './Icon.svelte';

export type HomeConfiguration = components['schemas']['HomeConfiguration'];
export type ProbeSettings = Pick<HomeConfiguration, 'probe_interval_ms' | 'probe_timeout_ms'>;
export type HomeUsage = components['schemas']['HomeUsage'];
export type HomeMetrics = components['schemas']['HomeMetrics'];
export type HomeSnapshot = components['schemas']['HomeSnapshot'];
export type HomeNode = components['schemas']['HomeNode'];
export type HomeApp = components['schemas']['HomeApp'];
export type HomeCapability = components['schemas']['HomeCapability'];

export function checkedHomeUsage(value: unknown): HomeUsage {
  if (!validateHomeUsage(value)) throw new Error('The dashboard received invalid usage data.');
  return value;
}

function invalidTimestamp(value: string | null | undefined): boolean {
  return value != null && !Number.isFinite(Date.parse(value));
}

export function checkedHomeSnapshot(value: unknown): HomeSnapshot {
  if (
    !validateHomeSnapshot(value) ||
    value.nodes.some(
      (node) => invalidTimestamp(node.updated_at) || invalidTimestamp(node.degraded_since),
    )
  ) {
    throw new Error('The dashboard received invalid node state.');
  }
  return value;
}

type FeaturedCapability = HomeCapability & { feature_order: number };

function isFeatured(item: HomeCapability): item is FeaturedCapability {
  return item.feature_order != null;
}

export function capabilityGroups(capabilities: readonly HomeCapability[]) {
  const featured: FeaturedCapability[] = [];
  const secondary: HomeCapability[] = [];
  for (const capability of capabilities) {
    if (isFeatured(capability)) featured.push(capability);
    else secondary.push(capability);
  }
  featured.sort((a, b) => a.feature_order - b.feature_order);
  return { featured, secondary };
}

export function pointTone(available: number, capacity: number): 'negative' | 'warning' | 'neutral' {
  return available <= 0 ? 'negative' : available * 4 <= capacity ? 'warning' : 'neutral';
}

export function shortcutHref(event: MouseEvent, capability: HomeCapability): string {
  return event.shiftKey && capability.popout_href ? capability.popout_href : capability.href;
}

type NodeStatus = HomeNode['availability'] | 'degraded' | 'cached';
const nodeStates = {
  online: { icon: 'signal', label: 'Online', stale: false, alert: false },
  offline: { icon: 'close', label: 'Offline', stale: true, alert: true },
  connecting: { icon: 'spinner', label: 'Connecting', stale: true, alert: false },
  degraded: { icon: 'alert', label: 'Degraded', stale: false, alert: true },
  cached: { icon: 'history', label: 'Cached', stale: true, alert: false },
} as const satisfies Record<
  NodeStatus,
  { icon: IconName; label: string; stale: boolean; alert: boolean }
>;

const exactTimeFormat = new Intl.DateTimeFormat(undefined, {
  dateStyle: 'medium',
  timeStyle: 'long',
});
const shortTimeFormat = new Intl.DateTimeFormat(undefined, { timeStyle: 'short' });
const shortDateFormat = new Intl.DateTimeFormat(undefined, {
  dateStyle: 'short',
  timeStyle: 'short',
});

function statusFor(node: HomeNode, connected: boolean): NodeStatus {
  if (!connected) return 'cached';
  if (node.availability !== 'online') return node.availability;
  return node.high_latency ? 'degraded' : 'online';
}

const minuteMs = 60_000;
const hourMs = 60 * minuteMs;
const dayMs = 24 * hourMs;

function alertDuration(since: number, now: number) {
  const elapsed = Math.max(0, now - since);
  const days = Math.floor(elapsed / dayMs);
  const hours = Math.floor((elapsed % dayMs) / hourMs);
  const minutes = Math.floor((elapsed % hourMs) / minuteMs);
  const parts: string[] = [];
  if (days) parts.push(`${days}d`);
  if (hours) parts.push(`${hours}h`);
  if (!days && minutes) parts.push(`${minutes}m`);
  const interval = days ? hourMs : minuteMs;
  return { text: parts.join(' ') || '<1m', refreshAt: now + interval - (elapsed % interval) };
}

function nodePresentation(node: HomeNode, connected: boolean, now: number) {
  const status = statusFor(node, connected);
  const state = nodeStates[status];
  const { label, stale } = state;
  const details: { label: string; value: string }[] = [];
  let caption = status === 'online' ? '' : label;
  let refreshAt = Infinity;
  if (state.alert) {
    const timestamp = status === 'offline' ? node.updated_at : node.degraded_since;
    if (timestamp) {
      const since = Date.parse(timestamp);
      const duration = alertDuration(since, now);
      caption += ` for ${duration.text}`;
      refreshAt = duration.refreshAt;
      details.push({
        label: status === 'offline' ? 'Last seen' : 'Since',
        value: exactTimeFormat.format(since),
      });
    }
  } else if (caption && node.updated_at) {
    const updated = new Date(node.updated_at);
    const format =
      updated.toDateString() === new Date(now).toDateString() ? shortTimeFormat : shortDateFormat;
    caption += ` · ${format.format(updated)}`;
    details.push({ label: 'Last updated', value: exactTimeFormat.format(updated) });
  }
  if (!stale) {
    if (node.latency_ms != null)
      details.push({ label: 'Portal to node', value: `${node.latency_ms} ms` });
    if (node.discord_latency_ms != null)
      details.push({ label: 'Discord', value: `${node.discord_latency_ms} ms` });
    if (node.system_uptime) details.push({ label: 'System uptime', value: node.system_uptime });
    if (node.bot_uptime) details.push({ label: 'Bot uptime', value: node.bot_uptime });
  }
  const running = node.apps.filter((app) => app.state === 'running');
  return { node, status, ...state, caption, details, refreshAt, running };
}

export type HomeNodeView = ReturnType<typeof nodePresentation>;

export function homeOverview(snapshot: HomeSnapshot, connected: boolean, now = Date.now()) {
  const nodes: HomeNodeView[] = [];
  let portal: HomeNode | undefined;
  let total = 0;
  let running = 0;
  let alerts = 0;
  let connecting = false;
  let refreshAt = Infinity;
  for (const node of snapshot.nodes) {
    if (node.is_portal) {
      portal = node;
      continue;
    }
    const view = nodePresentation(node, connected, now);
    nodes.push(view);
    refreshAt = Math.min(refreshAt, view.refreshAt);
    if (view.alert) alerts++;
    if (view.status === 'connecting') connecting = true;
    total += node.apps.length;
    if (!view.stale) running += view.running.length;
  }
  const healthy = connected && !alerts && !connecting;
  return { nodes, total, running, alerts, connecting, healthy, portal, refreshAt };
}
