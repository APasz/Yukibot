import type { components } from '../generated/api';
import { validateHomeSnapshot, validateHomeUsage } from '../generated/home-validator';
import { latencySignal, nodeStates, nodeStatus } from './node-status';

export type HomeConfiguration = components['schemas']['HomeConfiguration'];
export type HomeUsage = components['schemas']['HomeUsage'];
export type HomeMetrics = components['schemas']['HomeMetrics'];
export type HomeSnapshot = components['schemas']['HomeSnapshot'];
export type HomeNode = Readonly<components['schemas']['HomeNode']>;
export type HomeApp = components['schemas']['HomeApp'];
export type HomeCapability = components['schemas']['HomeCapability'];

export function checkedHomeUsage(value: unknown): HomeUsage {
  if (!validateHomeUsage(value)) throw new Error('The dashboard received invalid usage data.');
  return value;
}

function invalidTimestamp(value: string | null | undefined): boolean {
  return value != null && !Number.isFinite(Date.parse(value));
}

function hasDuplicateKey<K extends string>(items: readonly Record<K, string>[], key: K): boolean {
  if (items.length < 2) return false;
  const seen = new Set<string>();
  for (const item of items) {
    if (seen.has(item[key])) return true;
    seen.add(item[key]);
  }
  return false;
}

/** Reject invalid keys before they can break a keyed list during Svelte's next render. */
export function checkedHomeSnapshot(value: unknown): HomeSnapshot {
  if (
    !validateHomeSnapshot(value) ||
    hasDuplicateKey(value.nodes, 'name') ||
    value.nodes.some(
      (node) =>
        invalidTimestamp(node.updated_at) ||
        invalidTimestamp(node.degraded_since) ||
        hasDuplicateKey(node.apps, 'name') ||
        node.apps.some(
          (app) => hasDuplicateKey(app.capabilities, 'id') || hasDuplicateKey(app.api_links, 'id'),
        ),
    )
  ) {
    throw new Error('The dashboard received invalid node state.');
  }
  return value;
}

function replaceByName<T extends { name: string }>(
  items: T[],
  changes: T[],
  replace: (item: T, change: T) => T,
): T[] {
  if (!changes.length) return items;
  const pending = new Map<string, T>();
  for (const item of changes) pending.set(item.name, item);
  const result = items.map((item) => {
    const change = pending.get(item.name);
    if (!change) return item;
    pending.delete(item.name);
    return replace(item, change);
  });
  if (pending.size) throw new Error('Dashboard update does not match the current list.');
  return result;
}

/** Patches replace headings and individual cards. Only snapshots can change membership or order. */
export function applyHomePatch(previous: HomeSnapshot, value: unknown): HomeSnapshot {
  const patch = checkedHomeSnapshot(value);
  if (!patch.nodes.length) throw new Error('Empty dashboard update.');
  const nodes = replaceByName(previous.nodes, patch.nodes, (node, change) => {
    if (node.is_portal !== change.is_portal || 'avatar_href' in change)
      throw new Error('Unexpected dashboard node change.');
    return {
      ...change,
      avatar_href: node.avatar_href,
      apps: replaceByName(node.apps, change.apps, (_, app) => app),
    };
  });
  return { nodes, usage: patch.usage ?? previous.usage };
}

export function capabilityGroups(capabilities: readonly HomeCapability[]) {
  const featured: HomeCapability[] = [];
  const secondary: HomeCapability[] = [];
  for (const capability of capabilities) {
    if (capability.featured) featured.push(capability);
    else secondary.push(capability);
  }
  return { featured, secondary };
}

export function shortcutHref(event: MouseEvent, capability: HomeCapability): string {
  return event.shiftKey && capability.popout_href ? capability.popout_href : capability.href;
}

const exactTimeFormat = new Intl.DateTimeFormat(undefined, {
  dateStyle: 'medium',
  timeStyle: 'long',
});
const shortTimeFormat = new Intl.DateTimeFormat(undefined, { timeStyle: 'short' });
const shortDateFormat = new Intl.DateTimeFormat(undefined, {
  dateStyle: 'short',
  timeStyle: 'short',
});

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

const latencyRows = [
  { key: 'latency_ms', label: 'Portal to node' },
  { key: 'discord_latency_ms', label: 'Discord' },
] as const;
const uptimeRows = [
  { key: 'system_uptime', label: 'System uptime', icon: 'schedule' },
  { key: 'bot_uptime', label: 'Bot uptime', icon: 'timer' },
] as const;
type NodeDetail = { label: string; value: string } & (
  { signal: ReturnType<typeof latencySignal> } | { icon?: (typeof uptimeRows)[number]['icon'] }
);

function nodePresentation(node: HomeNode, connected: boolean, now: number) {
  const status = connected ? nodeStatus(node.availability, node.high_latency) : 'cached';
  const state = nodeStates[status];
  const { label, stale } = state;
  const details: NodeDetail[] = [];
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
    for (const { key, label } of latencyRows) {
      const ms = node[key];
      if (ms != null) details.push({ label, value: `${ms} ms`, signal: latencySignal(ms) });
    }
    for (const { key, label, icon } of uptimeRows) {
      const value = node[key];
      if (value) details.push({ label, value, icon });
    }
  }
  const running = node.apps.filter((app) => app.state === 'running');
  return { node, status, ...state, caption, details, refreshAt, running };
}

export type HomeNodeView = ReturnType<typeof nodePresentation>;

// Online headings have no clock-dependent text. Patches retain unchanged node objects.
const onlineViews = new WeakMap<HomeNode, HomeNodeView>();

export function homeOverview(source: readonly HomeNode[], connected: boolean, now = Date.now()) {
  const nodes: HomeNodeView[] = [];
  let portal: HomeNode | undefined;
  let total = 0;
  let running = 0;
  let alerts = 0;
  let connecting = false;
  let refreshAt = Infinity;
  for (const node of source) {
    if (node.is_portal) {
      portal = node;
      continue;
    }
    let view = connected ? onlineViews.get(node) : undefined;
    if (!view) {
      view = nodePresentation(node, connected, now);
      if (view.status === 'online') onlineViews.set(node, view);
    }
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
