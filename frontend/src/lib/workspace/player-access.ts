import type { components } from '../../generated/api';

type Schemas = components['schemas'];
export type PlayerAccess = Schemas['PlayerAccessField'];
export type Player = Schemas['AccessPlayer'];
export type Role = Schemas['PlayerRole'];
export type Change = Schemas['PlayerChange'];

export const roles = [
  { key: 'whitelist', label: 'Whitelist', flag: 'Whitelisted' },
  { key: 'ban', label: 'Bans', flag: 'Banned' },
  { key: 'operator', label: 'Operators', flag: 'Operator' },
] as const;

export function member(player: Player, role: Role) {
  switch (role) {
    case 'whitelist':
      return player.whitelisted;
    case 'ban':
      return !!player.ban;
    case 'operator':
      return player.operator_level != null;
  }
}

export function indexedChanges(changes: Change[]) {
  const byPlayer = new Map<string, Partial<Record<Role, Change>>>();
  for (const change of changes) {
    const current = byPlayer.get(change.uuid);
    if (current) current[change.role] = change;
    else byPlayer.set(change.uuid, { [change.role]: change });
  }
  return byPlayer;
}

type Roster = {
  counts: Record<Role, number>;
  byId: Map<string, Player>;
  byName: Map<string, string | null>;
};

const rosters = new WeakMap<Player[], Roster>();

function roster(players: Player[]) {
  let saved = rosters.get(players);
  if (saved) return saved;
  const counts = { whitelist: 0, ban: 0, operator: 0 };
  const byId = new Map<string, Player>();
  const byName = new Map<string, string | null>();
  for (const player of players) {
    byId.set(player.uuid, player);
    const name = player.name.toLowerCase();
    byName.set(name, byName.has(name) ? null : player.uuid);
    for (const { key } of roles) if (member(player, key)) counts[key]++;
  }
  saved = { counts, byId, byName };
  rosters.set(players, saved);
  return saved;
}

/** A recycled username can occur under two UUIDs. The live count only supplies names. */
export function connectedPlayers(players: Player[], online: readonly string[]) {
  const { byName } = roster(players);
  const connected = new Set<string>();
  for (const name of online) {
    const uuid = byName.get(name.toLowerCase());
    if (uuid) connected.add(uuid);
  }
  return connected;
}

export function roleCounts(field: PlayerAccess) {
  const saved = roster(field.players);
  const counts = { ...saved.counts };
  for (const change of field.value.changes) {
    const player = saved.byId.get(change.uuid);
    if (player && member(player, change.role) === change.enabled) continue;
    counts[change.role] += change.enabled ? 1 : -1;
  }
  return counts;
}

/** A lookup verifies identity. Role membership always comes from the native lists. */
export function verifiedPlayer(field: PlayerAccess, profile: Player): PlayerAccess {
  const { uuid, name } = profile;
  const saved = roster(field.players).byId.get(uuid);
  if (saved?.name === name) return field;
  const players = saved
    ? field.players.map((row) => (row === saved ? { ...row, name } : row))
    : [profile, ...field.players];
  const changes = field.value.changes.map((item) =>
    item.uuid === uuid ? { ...item, name } : item,
  );
  return { ...field, players, value: { ...field.value, changes } };
}

export function accessSummary(field: PlayerAccess) {
  const { whitelist, ban, operator } = roleCounts(field);
  return `${whitelist} whitelisted · ${ban} banned · ${operator} operator${operator === 1 ? '' : 's'}`;
}

export function changeRole(
  field: PlayerAccess,
  player: Player,
  role: Role,
  enabled: boolean,
  reason = '',
): PlayerAccess {
  const { uuid, name } = player;
  const current = verifiedPlayer(field, player);
  const saved = roster(field.players).byId.get(uuid) ?? player;
  const changes = current.value.changes.filter((item) => item.uuid !== uuid || item.role !== role);
  if (enabled !== member(saved, role)) changes.push({ uuid, name, role, enabled, reason });
  return { ...current, value: { ...current.value, changes } };
}

export function undoPlayer(field: PlayerAccess, uuid: string, role?: Role): PlayerAccess {
  const changes = field.value.changes.filter(
    (change) => change.uuid !== uuid || (role && change.role !== role),
  );
  return { ...field, value: { ...field.value, changes } };
}

/** A failed live save returns the actual lists after the last command. */
export function remainingAccess(current: PlayerAccess, draft: PlayerAccess) {
  if (current.unavailable) return draft;
  const { byId } = roster(current.players);
  const changes = draft.value.changes.filter((change) => {
    const player = byId.get(change.uuid);
    if (change.role === 'ban' && change.enabled && player?.ban) {
      const reason = change.reason.trim();
      return player.ban.expires !== 'forever' || (!!reason && player.ban.reason !== reason);
    }
    return (player ? member(player, change.role) : false) !== change.enabled;
  });
  if (!changes.length) return;
  const names = new Map(changes.map(({ uuid, name }) => [uuid, name]));
  const missing = draft.players
    .filter(({ uuid }) => names.has(uuid) && !byId.has(uuid))
    .map((player) => ({ ...player, whitelisted: false, operator_level: null, ban: null }));
  const players = current.players.map((player) => {
    const name = names.get(player.uuid);
    return name && name !== player.name ? { ...player, name } : player;
  });
  return {
    ...current,
    players: [...missing, ...players],
    value: { ...current.value, changes },
  };
}

export function playerIssue(field: PlayerAccess) {
  const { byId } = roster(field.players);
  for (const change of field.value.changes) {
    if (change.role !== 'ban' || !change.enabled) continue;
    if (byId.get(change.uuid)?.ban)
      return { change, message: 'A different ban is active. Review the ban and undo this edit.' };
    if (/[@\p{Cc}]/u.test(change.reason))
      return { change, message: 'Remove @ and control characters from the ban reason.' };
  }
}
