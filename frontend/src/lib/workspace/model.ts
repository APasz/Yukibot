import type { components } from '../../generated/api';
import type { IconName } from '../Icon.svelte';

type Schemas = components['schemas'];
export type Configuration = Schemas['WorkspaceShell'];
export type Runtime = Schemas['WorkspaceRuntime'];
export type Section = Schemas['WorkspaceSection'];
export type WorkspaceSnapshot = Schemas['WorkspaceSnapshot'];
export type Action = Schemas['WorkspaceAction'];

const icons: Readonly<Record<string, IconName>> = {
  mods: 'package',
  update: 'download',
  configs: 'document',
  settings: 'settings',
  map: 'map',
  saves: 'save',
  names: 'badge',
  sandbox: 'gamepad',
  console: 'terminal',
  chat: 'chat',
  recipes: 'document',
  generation: 'settings',
  blueprints: 'layout',
  players: 'players',
  player: 'players',
  day: 'schedule',
  time: 'schedule',
  stage: 'branch',
  map_age: 'history',
};

export function workspaceIcon(key: string, fallback: IconName): IconName {
  return Object.hasOwn(icons, key) ? icons[key]! : fallback;
}

/** Preserve provider order on screen, giving warnings first claim on space. */
export function visibleReadings(
  readings: readonly { width: number; urgent: boolean }[],
  available: number,
  more: number,
): boolean[] {
  const total = readings.reduce((sum, item) => sum + item.width, 0);
  if (total <= available) return readings.map(() => true);

  let remaining = available - more;
  const visible = readings.map(() => false);
  for (const priority of [true, false]) {
    for (const [index, item] of readings.entries()) {
      if (item.urgent !== priority || item.width > remaining) continue;
      visible[index] = true;
      remaining -= item.width;
    }
  }
  return visible;
}
