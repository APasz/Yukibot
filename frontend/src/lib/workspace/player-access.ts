import type { components } from '../../generated/api';
import type { NumericPresets } from './settings';

type Schemas = components['schemas'];
export type PlayerAccess = Schemas['PlayerAccessField'];
export type Player = PlayerAccess['players'][number];
export type Role = Schemas['PlayerRole'];
export type Change = PlayerAccess['value']['changes'][number];
type Details = Pick<Schemas['SevenDaysChange'], 'level' | 'minutes'> & { reason?: string };

const sharedRoles = [
  { key: 'whitelist', label: 'Whitelist', flag: 'Whitelisted' },
  { key: 'ban', label: 'Bans', flag: 'Banned' },
] as const;
const roles = [...sharedRoles, { key: 'operator', label: 'Operators', flag: 'Operator' }] as const;
const adminRoles = [...sharedRoles, { key: 'operator', label: 'Admins', flag: 'Admin' }] as const;
export const accessRoles = (field: PlayerAccess) => (field.sevendays ? adminRoles : roles);

export function adminLevels(max: number): NumericPresets {
  const levels = [0, 1, 2, 3, 10, 100, 500].filter((level) => level < max);
  levels.push(max);
  return {
    label: 'Admin level',
    type_name: 'int',
    input_unit: null,
    choices: levels.map((level) => {
      const label = String(level);
      return { label, raw_value: label };
    }),
  };
}

export const dayMinutes = 24 * 60;
export const durationUnits = [
  { label: 'Weeks', factor: 7 * dayMinutes },
  { label: 'Days', factor: dayMinutes },
  { label: 'Hours', factor: 60 },
  { label: 'Minutes', factor: 1 },
] as const;

/** Ignore floating-point error without rounding a partial minute into a valid ban. */
export function banMinutes(amount: number, factor: number) {
  const minutes = amount * factor;
  const whole = Math.round(minutes);
  return Math.abs(minutes - whole) <= Math.abs(minutes) * Number.EPSILON ? whole : minutes;
}

export function durationFactor(minutes: number) {
  return durationUnits.find(({ factor }) => minutes % factor === 0)?.factor ?? 1;
}

export function playerId(player: Player | Change) {
  return 'uuid' in player ? player.uuid : player.player_id;
}

export function platformPlayer(field: PlayerAccess, text: string): Player {
  if (!field.sevendays) throw new Error('This server does not use Steam or EOS IDs.');
  const pattern = new RegExp('^' + field.sevendays.id_pattern + '$');
  const id = text
    .trim()
    .replace(/^(steam|eos)_/i, '')
    .toLowerCase();
  const candidate = ['Steam_' + id, 'EOS_' + id].find((value) => pattern.test(value));
  if (!candidate || (text.includes('_') && text.trim().toLowerCase() !== candidate.toLowerCase()))
    throw new Error('Enter a 17-digit Steam ID or a 32-character EOS ID.');
  return (
    roster(field.players).byId.get(candidate) ?? {
      name: candidate,
      player_id: candidate,
      whitelisted: false,
    }
  );
}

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
    const id = playerId(change);
    const current = byPlayer.get(id);
    if (current) current[change.role] = change;
    else byPlayer.set(id, { [change.role]: change });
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
    const id = playerId(player);
    byId.set(id, player);
    const name = player.name.toLowerCase();
    byName.set(name, byName.has(name) ? null : id);
    for (const { key } of roles) if (member(player, key)) counts[key]++;
  }
  saved = { counts, byId, byName };
  rosters.set(players, saved);
  return saved;
}

/** The live count supplies names, which can match more than one account. */
export function connectedPlayers(players: Player[], online: readonly string[]) {
  const { byName } = roster(players);
  const connected = new Set<string>();
  for (const name of online) {
    const id = byName.get(name.toLowerCase());
    if (id) connected.add(id);
  }
  return connected;
}

export function roleCounts(field: PlayerAccess) {
  const saved = roster(field.players);
  const counts = { ...saved.counts };
  for (const change of field.value.changes) {
    const player = saved.byId.get(playerId(change));
    if (player && member(player, change.role) === change.enabled) continue;
    counts[change.role] += change.enabled ? 1 : -1;
  }
  return counts;
}

export function whitelistWarning(field: PlayerAccess) {
  if (!field.sevendays || field.sevendays.other_whitelist_entries) return;
  const before = roster(field.players).counts.whitelist;
  const after = roleCounts(field).whitelist;
  if (!before && after) return 'On save, only whitelisted players and admins can join.';
  if (before && !after) return 'On save, players can join without a whitelist.';
}

/** Keep the native membership when a lookup supplies a new display name. */
export function verifiedPlayer(field: PlayerAccess, profile: Player): PlayerAccess {
  const id = playerId(profile);
  const saved = roster(field.players).byId.get(id);
  if (saved?.name === profile.name) return field;
  const players = saved
    ? field.players.map((row) => (row === saved ? { ...row, name: profile.name } : row))
    : [profile, ...field.players];
  const changes = field.value.changes.map((item) =>
    playerId(item) === id ? { ...item, name: profile.name } : item,
  );
  return { ...field, players, value: { ...field.value, changes } };
}

export function accessSummary(field: PlayerAccess) {
  const { whitelist, ban, operator } = roleCounts(field);
  const role = field.sevendays ? 'admin' : 'operator';
  return `${whitelist} whitelisted · ${ban} banned · ${operator} ${role}${operator === 1 ? '' : 's'}`;
}

export function changeRole(
  field: PlayerAccess,
  player: Player,
  role: Role,
  enabled: boolean,
  details: Details = {},
): PlayerAccess {
  const id = playerId(player);
  const current = verifiedPlayer(field, player);
  const saved = roster(field.players).byId.get(id) ?? player;
  const changes = current.value.changes.filter(
    (item) => playerId(item) !== id || item.role !== role,
  );
  const base = { name: player.name, role, enabled, reason: details.reason ?? '' };
  if ('player_id' in player) {
    const level =
      role === 'operator' && enabled ? (details.level ?? saved.operator_level ?? 0) : undefined;
    const minutes = role === 'ban' && enabled ? (details.minutes ?? dayMinutes) : undefined;
    if (enabled !== member(saved, role) || (level != null && level !== saved.operator_level))
      changes.push({ ...base, player_id: id, level, minutes });
  } else if (enabled !== member(saved, role)) changes.push({ ...base, uuid: id });
  return { ...current, value: { ...current.value, changes } };
}

export function undoPlayer(field: PlayerAccess, id: string, role?: Role): PlayerAccess {
  const changes = field.value.changes.filter(
    (change) => playerId(change) !== id || (role && change.role !== role),
  );
  return { ...field, value: { ...field.value, changes } };
}

/** Reconcile the draft against the final lists, including changes after command verification. */
export function remainingAccess(current: PlayerAccess, draft: PlayerAccess) {
  if (current.unavailable || current.read_only_reason)
    return {
      ...draft,
      can_edit: false,
      read_only_reason: current.unavailable ?? current.read_only_reason,
    };
  const { byId } = roster(current.players);
  const unverified = new Set(current.sevendays?.unverified_bans);
  const remaining = draft.value.changes.filter((change) => {
    const id = playerId(change);
    const player = byId.get(id);
    if ('level' in change && change.level != null) return player?.operator_level !== change.level;
    if (change.role === 'ban' && change.enabled && player?.ban) {
      const reason = change.reason.trim();
      return (
        (current.sevendays ? unverified.has(id) : player.ban.expires !== 'forever') ||
        (!!reason && player.ban.reason !== reason)
      );
    }
    return (player ? member(player, change.role) : false) !== change.enabled;
  });
  if (!remaining.length) return;
  // On 7D2D the node supplies display names. A Minecraft lookup can be newer than the saved list.
  const changes = current.sevendays
    ? remaining.map((change) => {
        const name = byId.get(playerId(change))?.name;
        return name && name !== change.name ? { ...change, name } : change;
      })
    : remaining;
  const names = new Map(changes.map((item) => [playerId(item), item.name]));
  const missing = draft.players
    .filter((player) => names.has(playerId(player)) && !byId.has(playerId(player)))
    .map((player) => ({ ...player, whitelisted: false, operator_level: null, ban: null }));
  const players = current.sevendays
    ? current.players
    : current.players.map((player) => {
        const name = names.get(playerId(player));
        return name && name !== player.name ? { ...player, name } : player;
      });
  return {
    ...current,
    players: missing.length ? [...missing, ...players] : players,
    value: { ...current.value, changes },
  };
}

export function playerIssue(field: PlayerAccess) {
  const { byId } = roster(field.players);
  const options = field.sevendays;
  for (const change of field.value.changes) {
    if (!change.enabled) continue;
    if (options && 'player_id' in change) {
      const { level, minutes } = change;
      if (
        change.role === 'operator' &&
        (level == null || !Number.isInteger(level) || level < 0 || level > options.max_level)
      )
        return {
          change,
          control: 'level',
          message: `Enter an admin level from 0 to ${options.max_level}.`,
        };
      if (
        change.role === 'ban' &&
        (minutes == null ||
          !Number.isInteger(minutes) ||
          minutes < 1 ||
          minutes > options.max_minutes)
      )
        return {
          change,
          control: 'minutes',
          message: `Enter a duration from 1 to ${options.max_minutes.toLocaleString()} whole minutes.`,
        };
    }
    if (change.role !== 'ban') continue;
    if (byId.get(playerId(change))?.ban)
      return {
        change,
        control: 'reason',
        message: 'A different ban is active. Review the ban and undo this edit.',
      };
    if (options ? /["\p{Cc}\uFFFE\uFFFF]/u.test(change.reason) : /[@\p{Cc}]/u.test(change.reason))
      return {
        change,
        control: 'reason',
        message: options
          ? 'Remove double quotes and control characters from the ban reason.'
          : 'Remove @ and control characters from the ban reason.',
      };
  }
}
