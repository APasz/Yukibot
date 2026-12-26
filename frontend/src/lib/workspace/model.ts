import type { components } from '../../generated/api';
import type { IconName } from '../Icon.svelte';

type Schemas = components['schemas'];
export type Configuration = Schemas['WorkspaceShell'];
export type Runtime = Schemas['WorkspaceRuntime'];
export type Section = Schemas['WorkspaceSection'];
export type WorkspaceSnapshot = Schemas['WorkspaceSnapshot'];
export type Action = Schemas['WorkspaceAction'];

export const tabIcons = {
  mods: 'package',
  map: 'map',
  sandbox: 'gamepad',
  recipes: 'crafting',
  names: 'tag',
  settings: 'settings',
  generation: 'globe',
  saves: 'save',
  blueprints: 'layout',
  configs: 'document',
  console: 'terminal',
  chat: 'chat',
} as const satisfies Record<Section, IconName>;

const activityIcons: Readonly<Record<string, IconName>> = {
  players: 'players',
  player: 'players',
  day: 'schedule',
  time: 'schedule',
  stage: 'branch',
  map_age: 'history',
};

export function activityIcon(id: string): IconName {
  return Object.hasOwn(activityIcons, id) ? activityIcons[id]! : 'activity';
}

/** Fit higher-priority items first, preserving the source order on screen. */
export function fitItems(
  items: readonly { width: number; priority: boolean; overflowOnly?: boolean }[],
  available: number,
  more: number,
): boolean[] {
  const total = items.reduce((sum, item) => sum + item.width, 0);
  if (total <= available && !items.some((item) => item.overflowOnly)) return items.map(() => true);

  let remaining = available - more;
  const visible = items.map(() => false);
  for (const priority of [true, false]) {
    for (const [index, item] of items.entries()) {
      if (item.overflowOnly || item.priority !== priority || item.width > remaining) continue;
      visible[index] = true;
      remaining -= item.width;
    }
  }
  return visible;
}
