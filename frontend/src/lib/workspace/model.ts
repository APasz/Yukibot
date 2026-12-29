import type { components } from '../../generated/api';
import type { IconName } from '../Icon.svelte';

type Schemas = components['schemas'];
export type Configuration = Schemas['WorkspaceShell'];
export type Runtime = Schemas['WorkspaceRuntime'];
export type Section = Schemas['WorkspaceSection'];
export type WorkspaceSnapshot = Schemas['WorkspaceSnapshot'];
export type Action = Schemas['PowerAction'] | Schemas['KillControl']['action'];
export type PlayerStatus = Pick<Runtime, 'players'> & Partial<Pick<Runtime, 'player_count'>>;
export type PowerRuntime = PlayerStatus &
  Pick<Runtime, 'state' | 'start_stop'> &
  Partial<Pick<Runtime, 'kill'>>;

/** Names can arrive without a count. Only an explicit zero with no names means empty. */
export function connectedPlayerCount({ players, player_count }: PlayerStatus): number | null {
  return players.length ? Math.max(player_count ?? 0, players.length) : (player_count ?? null);
}

/** A process can be absent while the node is still starting or stopping it. */
export function offlineChangeBlock(state: Runtime['state']): string | undefined {
  switch (state) {
    case 'stopped':
    case 'disabled':
    case 'crashed':
      return;
    case 'running':
      return 'Stop the server before making changes.';
    case 'starting':
      return 'Wait for startup to finish, then stop the server.';
    case 'stopping':
      return 'Waiting for the server to stop…';
    case null:
      return 'App status unavailable.';
  }
}

export const sectionInfo = {
  mods: { icon: 'package', tooltip: 'View installed mods.' },
  map: { icon: 'map', tooltip: 'View the world map and markers.' },
  sandbox: { icon: 'gamepad', tooltip: 'Compare sandbox settings with the game defaults.' },
  recipes: { icon: 'crafting', tooltip: 'View crafting recipes and ingredients.' },
  names: { icon: 'tag', tooltip: 'View the name lists for this game.' },
  settings: { icon: 'settings', tooltip: 'View game settings and saved values.' },
  generation: { icon: 'globe', tooltip: 'View settings for new worlds.' },
  saves: { icon: 'save', tooltip: 'View saved worlds and backups.' },
  blueprints: { icon: 'layout', tooltip: 'Browse shared blueprints.' },
  configs: { icon: 'document', tooltip: 'Browse configuration files.' },
  console: { icon: 'terminal', tooltip: 'View live server output.' },
  chat: { icon: 'chat', tooltip: 'View messages from linked chats.' },
} as const satisfies Record<Section, { icon: IconName; tooltip: string }>;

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
