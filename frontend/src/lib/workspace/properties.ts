import type { components, paths } from '../../generated/api';
import type { IconName } from '../Icon.svelte';
import type { Runtime } from './model';

type Schemas = components['schemas'];
export type Properties = Schemas['PropertyConfiguration'];
export type Snapshot = Schemas['PropertySnapshot'];
export type Values = Properties['values'];
export type Command = Schemas['InstanceCommand'] | Schemas['SetToken'];
export const workspacePath = '/api/workspace/{node_name}/{app_name}';
export const propertiesPath = `${workspacePath}/properties` as const;
export type InstancePath = paths[typeof propertiesPath]['get']['parameters']['path'];

export const validationMessages = {
  413: 'Request too large.',
  422: 'Invalid input.',
};

export const resources = [
  { label: 'CPU', running: 'running_cpu_points', startup: 'startup_cpu_points' },
  { label: 'RAM', running: 'running_ram_points', startup: 'startup_ram_points' },
] as const;

type ToggleKey = {
  [K in keyof Values]-?: NonNullable<Values[K]> extends boolean ? K : never;
}[keyof Values];
type Toggle = { key: ToggleKey; label: string; icon: IconName };

export function controls(config: Properties, draft = config.values) {
  const notices: Toggle[] = [
    { key: 'lifecycle_notice_started', label: 'Server started', icon: 'power' },
    { key: 'lifecycle_notice_stopped', label: 'Server stopped', icon: 'stop' },
    { key: 'lifecycle_notice_crashed', label: 'Unexpected stop', icon: 'alert' },
    { key: 'relay_notice_player_session', label: 'Join / leave', icon: 'players' },
    { key: 'relay_notice_player_death', label: 'Player death', icon: 'disabled' },
    { key: 'relay_notice_progress', label: config.progress_label || 'Progress', icon: 'activity' },
    {
      key: 'relay_advancements_enabled',
      label: config.advancement_label || 'Advancement',
      icon: 'badge',
    },
  ];
  const relay: Toggle[] = [
    { key: 'factorio_chat_relay_use_shout', label: 'Use /shout for chat relay', icon: 'chat' },
    {
      key: 'rcon_requires_online_players',
      label: 'Require online players for RCON',
      icon: 'terminal',
    },
  ];
  const supported = ({ key }: Toggle) => config.values[key] != null;
  const saved = new Set(config.values.disabled_activity_provider_ids);
  const disabled = new Set(draft.disabled_activity_provider_ids);
  const providers = Object.entries(config.providers).map(([id, label]) => ({
    id,
    label,
    enabled: !disabled.has(id),
    saved: !saved.has(id),
  }));
  return { notices: notices.filter(supported), relay: relay.filter(supported), providers };
}

function equal(a: Values[keyof Values], b: Values[keyof Values]): boolean {
  if (Array.isArray(a) && Array.isArray(b)) {
    const ids = new Set(b);
    return a.length === b.length && a.every((id) => ids.has(id));
  }
  return Object.is(a, b);
}

export function setProvider(draft: Values, id: string, enabled: boolean) {
  const ids = draft.disabled_activity_provider_ids ?? [];
  const wasEnabled = !ids.includes(id);
  if (wasEnabled === enabled) return;
  draft.disabled_activity_provider_ids = enabled
    ? ids.filter((value) => value !== id)
    : [...ids, id];
}

// Apply server normalization only to fields untouched since submission.
export function mergeSaved(draft: Values, sent: Values, saved: Values): Values {
  const merged = { ...draft };
  function merge<K extends keyof Values>(key: K) {
    if (equal(draft[key], sent[key])) merged[key] = saved[key];
  }
  for (const key of Object.keys(sent) as (keyof Values)[]) merge(key);
  return merged;
}

export function changes(config: Properties, draft: Values, groups = controls(config, draft)) {
  const saved = config.values;
  const result: { label: string; before: string; after: string; undo: () => void }[] = [];
  function field<K extends keyof Values>(key: K, label: string, options?: Record<string, string>) {
    if (equal(saved[key], draft[key])) return;
    function display(value: Values[K]) {
      if (typeof value === 'boolean') return value ? 'On' : 'Off';
      if (key.startsWith('startup_') && value == null) return 'Linked';
      if (value == null || value === '' || Number.isNaN(value)) return '—';
      return options?.[String(value)] ?? String(value);
    }
    result.push({
      label,
      before: display(saved[key]),
      after: display(draft[key]),
      undo: () => {
        draft[key] = saved[key];
      },
    });
  }
  field('friendly_name', 'Friendly name');
  field('title_font_preset', 'Title font', config.fonts);
  field('notes', 'Shared notes');
  for (const { label, running, startup } of resources) {
    field(running, `Running ${label}`);
    field(startup, `Startup ${label}`);
  }
  const { notices, relay } = groups;
  for (const { key, label } of notices) field(key, label);
  for (const { key, label } of relay) field(key, label);
  for (const provider of groups.providers) {
    if (provider.saved === provider.enabled) continue;
    result.push({
      label: provider.label,
      before: provider.saved ? 'On' : 'Off',
      after: provider.enabled ? 'On' : 'Off',
      undo: () => setProvider(draft, provider.id, provider.saved),
    });
  }
  return result;
}

export function withProperties(runtime: Runtime, values: Values): Runtime {
  const points = (running: number, startup?: number | null) => ({
    running,
    startup: startup ?? running,
  });
  const disabled = new Set(values.disabled_activity_provider_ids);
  return {
    ...runtime,
    cpu: points(values.running_cpu_points, values.startup_cpu_points),
    ram: points(values.running_ram_points, values.startup_ram_points),
    activity: disabled.size
      ? runtime.activity.filter(
          ({ id }) => (id === 'players' && runtime.player_count != null) || !disabled.has(id),
        )
      : runtime.activity,
  };
}
