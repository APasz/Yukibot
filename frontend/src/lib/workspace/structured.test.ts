import { expect, test } from 'vitest';
import { sameValue } from '../json';
import { portalClock } from '../portal-clock';
import { gameTimestamp } from './files';
import {
  banMinutes,
  changeRole,
  connectedPlayers,
  dayMinutes,
  durationFactor,
  platformPlayer,
  remainingAccess,
  roleCounts,
  undoPlayer,
  whitelistWarning,
  type PlayerAccess,
} from './player-access';
import {
  catalogue,
  editRule,
  editScope,
  rejectedPolicy,
  resolve,
  ruleCount,
  spawnIssue,
  type Pool,
  type PoolsField,
} from './spawn-pools';
import {
  fieldProblems,
  fieldActive,
  positionLabel,
  selectVariant,
  shapeScale,
  startingValue,
  structuredError,
  structuredEdits,
  tupleColour,
  unchanged,
  valueError,
  withEntry,
  type Shape,
} from './structured';
import type { StructuredSetting } from './settings';

test('row edits keep explicit null, omitted keys and source metadata distinct', () => {
  const original = { source_index: 3, limit: 0, enabled: false };
  const unset = withEntry(original, 'limit', undefined);
  expect(unset).toStrictEqual({ source_index: 3, enabled: false });
  expect(withEntry(unset, 'limit', null)).toStrictEqual({ ...original, limit: null });
  expect(original.limit).toBe(0);
});

const base: Shape = {
  kind: 'str',
  optional: false,
  nullable: false,
  choices: [],
  unique: false,
  ordered: true,
  variants: [],
};
const snow: Pool = {
  biome: 'snow',
  group: 'ZombiesAll',
  enemies: ['zombieBoe', 'zombieMoe'],
  spawners: ['night'],
};
const desert: Pool = { ...snow, biome: 'desert' };
const metadata = {
  key: 'example',
  label: 'Example',
  description: 'Test',
  group_label: 'Game',
  permission_level: 'admin',
  can_edit: true,
};
const pools: PoolsField = {
  ...metadata,
  renderer: 'spawn-pools',
  pools: [snow, desert],
  replacements: ['ZombiesNight'],
  shape: { ...base, kind: 'object' },
  families: { locals: ['zombieBoe'] },
  value: {
    version: 2,
    replacement: 'inherit',
    entities: {},
    families: {},
    biomes: {},
    custom_families: { locals: ['zombieBoe'] },
  },
};

const alex = {
  name: 'Alex',
  uuid: '00000000-0000-0000-0000-000000000001',
  avatar: '/alex.png',
  whitelisted: true,
};
const access: PlayerAccess = {
  ...metadata,
  renderer: 'player-access',
  name_pattern: '[A-Za-z0-9_]+',
  players: [alex],
  reason_limit: 160,
  disconnects: [],
  shape: { ...base, kind: 'object' },
  value: { revision: 'original', changes: [], confirmed: [] },
};

test('game timestamps retain server wall times and respect explicit offsets', () => {
  const clock = portalClock({ date_format: 'year_month_day', use_24_hour_time: true }, 'en-US');
  expect(gameTimestamp('2027-03-14 02:30:00', clock)).toBe('2027-03-14, 02:30:00');
  expect(gameTimestamp('2027-01-03', clock)).toBe('2027-01-03');
  expect(gameTimestamp('2027-01-03 00:16:00', clock)).toBe('2027-01-03, 00:16:00');
  expect(gameTimestamp('2027-01-03 00:16:00 +1100', clock)).toBe(
    clock.withSeconds('2027-01-02T13:16:00Z'),
  );
  expect(gameTimestamp('Unknown', clock)).toBe('Unknown');
  expect(gameTimestamp('2027-13-03', clock)).toBe('2027-13-03');
});

test('player edits send only explicit role changes and preserve independent roles', () => {
  const banned = changeRole(access, alex, 'ban', true, { reason: 'Griefing' });
  expect(roleCounts(banned)).toEqual({ whitelist: 1, ban: 1, operator: 0 });
  expect(unchanged(access, changeRole(banned, alex, 'ban', false))).toBe(true);
  expect(structuredError(changeRole(access, alex, 'ban', true, { reason: '@a' }))).toContain(
    'Alex',
  );
  const submitted = structuredEdits(new Map([[access.key, banned]]), ['Alex']);
  expect(submitted?.changes[access.key]).toEqual({
    op: 'set',
    value: {
      revision: 'original',
      confirmed: ['Alex'],
      changes: [{ uuid: alex.uuid, name: 'Alex', role: 'ban', enabled: true, reason: 'Griefing' }],
    },
  });
});

test('a verified rename updates all pending changes without resetting saved roles', () => {
  const draft = changeRole(access, alex, 'ban', true, { reason: 'Griefing' });
  const renamed = { ...alex, name: 'Renamed', whitelisted: false };
  const updated = changeRole(draft, renamed, 'whitelist', false);
  expect(updated.players).toEqual([{ ...alex, name: 'Renamed' }]);
  expect(updated.value.changes.map(({ name }) => name)).toEqual(['Renamed', 'Renamed']);
  expect(roleCounts(updated)).toEqual({ whitelist: 0, ban: 1, operator: 0 });
  const retry = remainingAccess(access, updated);
  expect(retry?.players[0]?.name).toBe('Renamed');
});

test('online status requires an unambiguous username', () => {
  expect(connectedPlayers([alex], ['ALEX'])).toEqual(new Set([alex.uuid]));
  const other = { ...alex, name: 'alex', uuid: '00000000-0000-0000-0000-000000000002' };
  expect(connectedPlayers([alex, other], ['Alex']).size).toBe(0);
});

test('7D2D accepts fractional days only when they resolve to whole minutes', () => {
  expect(banMinutes(1.15, dayMinutes)).toBe(1656);
  expect(banMinutes(0.001, dayMinutes)).toBe(1.44);
  expect(banMinutes(NaN, dayMinutes)).toBeNaN();
  expect(durationFactor(120)).toBe(60);
  expect(durationFactor(125)).toBe(1);
});

const options = {
  id_pattern: '(?:Steam_[0-9]{17}|EOS_[0-9a-fA-F]{32})',
  max_level: 1000,
  max_minutes: 52560000,
  other_whitelist_entries: 0,
  unverified_bans: [],
};
const seven = { ...access, players: [], sevendays: options };
const steam = platformPlayer(seven, '76561198000000003');
const eos = platformPlayer(seven, 'EOS_' + 'A'.repeat(32));

test('7D2D uses platform IDs and counts unmanaged whitelist entries', () => {
  expect(() => platformPlayer(seven, 'EOS_76561198000000003')).toThrow();
  const whitelist = changeRole(seven, steam, 'whitelist', true);
  expect(whitelistWarning(whitelist)).toContain('only whitelisted');
  expect(
    whitelistWarning({ ...whitelist, sevendays: { ...options, other_whitelist_entries: 1 } }),
  ).toBeUndefined();
  const member = { ...steam, whitelisted: true };
  expect(
    whitelistWarning(changeRole({ ...seven, players: [member] }, member, 'whitelist', false)),
  ).toContain('without a whitelist');
});

test('7D2D keeps changed levels and unverified timed bans for review', () => {
  const whitelist = changeRole(seven, steam, 'whitelist', true);
  const draft = changeRole(changeRole(whitelist, steam, 'operator', true), eos, 'ban', true, {
    minutes: 60,
    reason: 'Test',
  });
  expect(draft.value.changes[1]).toMatchObject({ player_id: 'Steam_76561198000000003', level: 0 });
  expect(draft.value.changes[2]).toMatchObject({
    player_id: 'EOS_' + 'a'.repeat(32),
    minutes: 60,
    reason: 'Test',
  });
  expect(structuredError(changeRole(draft, eos, 'ban', true, { minutes: 0 }))).toContain(
    'duration',
  );
  expect(structuredError(changeRole(draft, steam, 'operator', true, { level: 1001 }))).toContain(
    'level',
  );
  const current = {
    ...seven,
    players: [
      { ...steam, whitelisted: true, operator_level: 42 },
      { ...eos, ban: { reason: 'Test', expires: '2030-01-01 12:00:00' } },
    ],
  };
  const retry = remainingAccess(current, draft)!;
  expect(retry.value.changes).toEqual([draft.value.changes[1]]);
  expect(roleCounts(retry).operator).toBe(1);
  const conflict = remainingAccess(
    { ...current, sevendays: { ...options, unverified_bans: ['EOS_' + 'a'.repeat(32)] } },
    draft,
  )!;
  expect(structuredError(conflict)).toContain('different ban');
});

test('a partial 7D2D save uses the latest name for all edits to the same ID', () => {
  const draft = changeRole(seven, steam, 'whitelist', true);
  const joined = { ...steam, name: 'New name' };
  const retry = remainingAccess({ ...seven, players: [joined] }, draft)!;
  const edited = changeRole(retry, joined, 'operator', true);
  expect(edited.value.changes.map((item) => item.name)).toEqual([joined.name, joined.name]);
  const readOnly = remainingAccess({ ...seven, read_only_reason: 'Check players.xml.' }, draft)!;
  expect(readOnly.can_edit).toBe(false);
  expect(readOnly.value.changes).toEqual(draft.value.changes);
});

test('a missing profile cannot restore a removed role after a partial save', () => {
  const draft = changeRole(changeRole(access, alex, 'whitelist', false), alex, 'operator', true);
  const retry = remainingAccess({ ...access, players: [] }, draft);
  expect(retry?.players[0]?.whitelisted).toBe(false);
  expect(retry?.value.changes.map(({ role }) => role)).toEqual(['operator']);
});

test('a different active ban cannot satisfy or silently replace a requested permanent ban', () => {
  const draft = changeRole(access, alex, 'ban', true, { reason: 'Griefing' });
  for (const ban of [
    { expires: '2099-01-01 00:00:00 +0000', reason: 'Griefing' },
    { expires: 'forever', reason: 'Spam' },
  ]) {
    const retry = remainingAccess({ ...access, players: [{ ...alex, ban }] }, draft)!;
    expect(retry.value.changes).toEqual(draft.value.changes);
    expect(roleCounts(retry).ban).toBe(1);
    expect(structuredError(retry)).toContain('different ban');
    const updated = undoPlayer(changeRole(retry, alex, 'operator', true), alex.uuid, 'ban');
    expect(updated.value.changes.map(({ role }) => role)).toEqual(['operator']);
    expect(roleCounts(updated).ban).toBe(1);
  }
});

test('a partially applied player save keeps only outstanding changes on the new revision', () => {
  const next = {
    ...alex,
    uuid: '00000000-0000-0000-0000-000000000002',
    name: 'Pat',
    whitelisted: false,
  };
  const draft = changeRole(changeRole(access, alex, 'whitelist', false), next, 'ban', true, {
    reason: 'Griefing',
  });
  const current = {
    ...access,
    players: [{ ...alex, whitelisted: false }],
    value: { ...access.value, revision: 'after' },
  };
  const retry = remainingAccess(current, draft);
  expect(retry?.players[0]).toMatchObject(next);
  expect(retry?.value).toEqual({
    revision: 'after',
    confirmed: [],
    changes: [{ uuid: next.uuid, name: 'Pat', role: 'ban', enabled: true, reason: 'Griefing' }],
  });
});

test('spawn properties inherit independently across scopes and exact pins override family weights', () => {
  const { root, nodes, memberships } = catalogue(pools.pools, pools.families);
  const leaf = nodes.get('snow/spawners/night')!;
  const group = nodes.get('snow/groups/ZombiesAll')!;
  const base = editRule(pools.value, root.location, 'entities', 'zombieBoe', { percent: 250 });
  const region = editScope(base, nodes.get('snow')!.location, { replacement: 'none' });
  const family = editRule(region, group.location, 'families', 'locals', { percent: 0 });
  const pinned = editRule(family, group.location, 'entities', 'zombieBoe', { percent: 100 });
  expect(resolve(pinned, group, 'entities', 'zombieBoe', memberships)).toMatchObject({
    weight: 100,
    percent: 0,
    source: 'Locals family',
    replacement: 'none',
  });
  expect(resolve(pinned, leaf, 'entities', 'zombieBoe', memberships)).toMatchObject({
    weight: 100,
    source: 'ZombiesAll',
  });
  expect(
    resolve(pinned, nodes.get('desert/spawners/night')!, 'entities', 'zombieBoe', memberships)
      .weight,
  ).toBe(250);
  expect(ruleCount(pinned)).toBe(4);
  expect(editRule(pinned, group.location, 'entities', 'zombieBoe', { percent: null })).toEqual(
    family,
  );
  expect(pinned.custom_families).toBe(pools.value.custom_families);
  expect(spawnIssue({ ...pools, value: pinned })).toBeUndefined();
});

test('clearing an invalid percentage keeps policy until the final override is removed', () => {
  const loc = catalogue(pools.pools, pools.families).nodes.get('snow/spawners/night')!.location;
  const value = editRule(pools.value, loc, 'entities', 'zombieBoe', {
    replacement: 'none',
    percent: NaN,
  });
  expect(structuredError({ ...pools, value })).toContain('whole percentage');
  const policy = editRule(value, loc, 'entities', 'zombieBoe', { percent: null });
  expect(ruleCount(policy)).toBe(1);
  const cleared = editRule(policy, loc, 'entities', 'zombieBoe', { replacement: 'inherit' });
  expect(unchanged(pools, { ...pools, value: cleared })).toBe(true);
});

test('undo keeps explicitly empty scopes and prunes only new branches', () => {
  const { nodes } = catalogue(pools.pools, pools.families);
  const group = nodes.get('snow/groups/ZombiesAll')!.location;
  const spawner = nodes.get('desert/spawners/night')!.location;
  const empty = { replacement: 'inherit', entities: {}, families: {} } as const;
  const saved = {
    ...pools.value,
    biomes: {
      snow: { ...empty, groups: { ZombiesAll: empty }, spawners: {} },
      desert: { ...empty, groups: {}, spawners: {} },
    },
  };
  const first = editScope(saved, group, { replacement: 'none' }, saved);
  const second = editRule(first, spawner, 'entities', 'zombieBoe', { percent: 0 }, saved);
  const third = editScope(second, group, { replacement: 'inherit' }, saved);
  expect(editRule(third, spawner, 'entities', 'zombieBoe', { percent: null }, saved)).toStrictEqual(
    saved,
  );
});

test('replacement errors identify the supplying scope and optional rule', () => {
  expect(rejectedPolicy(['replacement'])).toEqual({ id: 'global' });
  expect(rejectedPolicy(['biomes', 'snow', 'replacement'])).toEqual({ id: 'snow' });
  expect(
    rejectedPolicy(['biomes', 'snow', 'spawners', 'night', 'entities', 'zombieBoe', 'replacement']),
  ).toEqual({
    id: 'snow/spawners/night',
    targets: 'entities',
    name: 'zombieBoe',
  });
  expect(rejectedPolicy(['families', 'locals', 'percent'])).toBeUndefined();
});

test('a removed group or replacement can be cleared without dropping unrelated rules', () => {
  const { root, nodes } = catalogue(pools.pools, pools.families);
  const group = nodes.get('snow/groups/ZombiesAll')!;
  const base = editRule(pools.value, root.location, 'entities', 'zombieBoe', { percent: 50 });
  const policy = editRule(base, root.location, 'entities', 'zombieBoe', {
    replacement: { group: 'Missing' },
  });
  const value = editRule(policy, group.location, 'entities', 'zombieMoe', { percent: 50 });
  const repaired = spawnIssue({ ...pools, value })!.repair!.apply();
  expect(spawnIssue({ ...pools, value: repaired })).toBeUndefined();
  const missing = spawnIssue({ ...pools, value: repaired, pools: [desert] });
  expect(missing?.id).toBe('snow');
  expect(missing?.repair?.apply()).toEqual(base);
  expect(value.biomes?.snow?.groups?.ZombiesAll?.entities?.zombieMoe).toBe(50);
});

test('overlapping family rules report the shared entity only where it spawns', () => {
  const families = { ...pools.families, visitors: ['zombieBoe'] };
  const value = { ...pools.value, families: { locals: 50, visitors: 20 } };
  expect(structuredError({ ...pools, families, value })).toContain('Boe has two family rules');
});

test('no change, removal and explicit null, empty or falsy values stay distinct', () => {
  const edits = new Map<string, StructuredSetting>();
  expect(structuredEdits(edits)).toBeUndefined();
  for (const value of [null, '', false, 0, [], {}, '18446744073709551615']) {
    const field = { ...metadata, renderer: 'generic', shape: base, value, present: true } as const;
    edits.set(field.key, field);
    expect(structuredEdits(edits)?.changes.example).toEqual({ op: 'set', value });
    edits.set(field.key, { ...field, present: false });
    expect(structuredEdits(edits)?.changes.example).toEqual({ op: 'remove' });
  }
});

test('recursive defaults keep optional values absent and validate the edited path', () => {
  const rule: Shape = {
    ...base,
    kind: 'object',
    fields: {
      host: base,
      action: { ...base, choices: ['allow', 'deny'] },
      limit: { ...base, kind: 'int', minimum: '1', optional: true },
    },
  };
  const rules: Shape = { ...base, kind: 'list', items: rule, unique: true };
  const draft = startingValue(rule);
  expect(draft).toEqual({ host: '', action: 'allow' });
  const changed = { host: 'example.test', action: 'deny', limit: 0 };
  expect(valueError(rules, [draft, changed], 'rules')).toContain('rules[1].limit');
  expect(valueError(rules, [draft, draft], 'rules')).toContain('unique');
  expect(valueError(rules, [draft, { action: 'allow', host: '' }], 'rules')).toContain('unique');
  expect(valueError(rules, [{ host: 42, action: 'allow' }], 'rules')).toContain('rules[0].host');
  expect(valueError(rules, { host: 'oops' }, 'rules')).toContain('wrong type');
  expect(startingValue({ ...base, kind: 'int', maximum: '30' })).toBe(0);
  expect(startingValue({ ...base, kind: 'int', maximum: '-1' })).toBe(-1);
  const positive = {
    ...base,
    kind: 'int',
    minimum: '0',
    exclusive_minimum: true,
    maximum: '5',
  } as const;
  expect(startingValue(positive)).toBe(1);
  expect(sameValue([draft, changed], [changed, draft])).toBe(false);
  expect(sameValue(draft, { action: 'allow', host: '' })).toBe(true);
});

test('conditional defaults use typed siblings and distinguish missing from null', () => {
  const shape: Shape = {
    ...base,
    kind: 'object',
    fields: {
      count: { ...base, kind: 'int', minimum: '2' },
      mode: { ...base, choices: ['manual', 'shared', 'auto'] },
      flag: { ...base, kind: 'bool', optional: true, nullable: true },
      note: base,
      extra: { ...base, optional: true },
    },
    conditions: {
      count: { source: 'mode', values: ['manual', 'shared'] },
      note: { source: 'flag', values: [false, null] },
      extra: { source: 'flag', values: [true] },
    },
  };
  expect(startingValue(shape)).toEqual({ mode: 'manual', count: 2 });
  expect(fieldActive(shape, 'note', { flag: 0 })).toBe(false);
  const original = { mode: 'manual', count: 6 };
  const shared = withEntry(original, 'mode', 'shared', shape);
  expect(shared.count).toBe(6);
  const auto = withEntry(shared, 'mode', 'auto', shape);
  expect(auto).toEqual({ mode: 'auto' });
  expect(valueError(shape, auto, 'Rule')).toBeUndefined();
  expect(valueError(shape, { ...auto, count: 6 }, 'Rule')).toContain('Rule.count');
  expect(valueError(shape, { ...auto, flag: false }, 'Rule')).toContain('Rule.note');
  const inherited = withEntry(auto, 'flag', null, shape);
  expect(inherited).toEqual({ mode: 'auto', flag: null, note: '' });
  expect(withEntry(inherited, 'flag', undefined, shape)).toEqual(auto);
  expect(withEntry(inherited, 'flag', true, shape)).toEqual({ mode: 'auto', flag: true });
  expect(withEntry(auto, 'mode', 'manual', shape)).toEqual(startingValue(shape));
  expect(original).toEqual({ mode: 'manual', count: 6 });
});

test('conditional properties with inherited names round-trip as ordinary JSON', () => {
  const name = '__proto__';
  const shape: Shape = {
    ...base,
    kind: 'object',
    fields: { mode: { ...base, choices: ['on', 'off'] }, [name]: { ...base, kind: 'map' } },
    conditions: { [name]: { source: 'mode', values: ['on'] } },
  };
  const draft = withEntry({ mode: 'off' }, 'mode', 'on', shape);
  expect(Object.getPrototypeOf(draft)).toBe(Object.prototype);
  expect(Object.hasOwn(draft, name)).toBe(true);
  expect(JSON.parse(JSON.stringify(draft))).toStrictEqual({ mode: 'on', [name]: {} });
  expect(withEntry(draft, 'mode', 'off', shape)).toStrictEqual({ mode: 'off' });
});

test('switching variants re-evaluates conditions after restoring shared selectors', () => {
  const branch = (mode: string, enabled: boolean): Shape => ({
    ...base,
    kind: 'object',
    fields: {
      mode: { ...base, choices: [mode] },
      enabled: { ...base, kind: 'bool' },
      label: base,
    },
    conditions: { label: { source: 'enabled', values: [enabled] } },
  });
  const shape: Shape = {
    ...base,
    kind: 'variant',
    discriminator: 'mode',
    variants: [branch('a', true), branch('b', false)],
  };
  const changed = selectVariant(shape, { mode: 'a', enabled: true, label: 'old' }, 'b');
  expect(changed).toEqual({ mode: 'b', enabled: true });
  expect(selectVariant(shape, changed, 'a')).toEqual({ mode: 'a', enabled: true, label: '' });
});

test('tuple positions have independent defaults, exact lengths and stable indices', () => {
  const tuple: Shape = {
    ...base,
    kind: 'tuple',
    positions: [
      { label: 'Mode', shape: { ...base, choices: ['auto', 'custom'] } },
      { label: 'Level', shape: { ...base, kind: 'int', minimum: '2' } },
      { shape: { ...base, kind: 'bool', nullable: true } },
    ],
  };
  const draft = startingValue(tuple);
  expect(draft).toEqual(['auto', 2, false]);
  expect(valueError(tuple, draft, 'Options')).toBeUndefined();
  expect(valueError(tuple, ['custom', 2, null], 'Options')).toBeUndefined();
  expect(valueError(tuple, ['auto', 2], 'Options')).toContain('exactly 3');
  expect(valueError(tuple, ['auto', 2, true, 0], 'Options')).toContain('exactly 3');
  expect(valueError(tuple, ['auto', 1, true], 'Options')).toContain('Level');
  expect(valueError(tuple, ['auto', 2, ''], 'Options')).toContain('Item 3');
  expect(valueError(tuple, { Mode: 'auto' }, 'Options')).toContain('wrong type');
  expect(startingValue({ ...tuple, positions: [] })).toEqual([]);
  expect(valueError({ ...tuple, unique: true }, ['auto', 2, false], 'Options')).toBeUndefined();
});

test('only declared ranges require ordered endpoints and label them', () => {
  const shape: Shape = { ...base, kind: 'int', minimum: '2', maximum: '64' };
  const range: Shape = {
    ...base,
    kind: 'tuple',
    is_range: true,
    positions: [{ shape }, { shape }],
  };
  expect(positionLabel(range, 0)).toBe('Minimum');
  expect(positionLabel(range, 1)).toBe('Maximum');
  expect(startingValue(range)).toEqual([2, 2]);
  expect(valueError(range, [2, 2], 'Count')).toBeUndefined();
  expect(valueError(range, [3, 2], 'Count')).toContain('maximum');
  expect(valueError(range, [2, 65], 'Count')).toContain('Maximum');
  expect(valueError({ ...range, is_range: false }, [3, 2], 'XY')).toBeUndefined();
});

test('open numeric intervals exclude their endpoints and start inside the range', () => {
  const channel: Shape = {
    ...base,
    kind: 'float',
    minimum: '0',
    maximum: '1',
    exclusive_minimum: true,
    exclusive_maximum: true,
  };
  expect(startingValue(channel)).toBe(0.5);
  expect(shapeScale(channel)).toEqual({ min: undefined, max: undefined, step: 'any' });
  expect(shapeScale({ ...channel, precision: 2 })).toEqual({ min: 0.01, max: 0.99, step: 0.01 });
  expect(shapeScale({ ...channel, step: '0.25' })).toEqual({ min: 0.25, max: 0.75, step: 0.25 });
  expect(shapeScale({ ...channel, exclusive_minimum: false }).min).toBe(0);
  expect(startingValue({ ...channel, minimum: '10', maximum: '20' })).toBe(15);
  expect(startingValue({ ...channel, step: '0.25' })).toBe(0.25);
  expect(startingValue({ ...channel, precision: 2 })).toBe(0.01);
  expect(startingValue({ ...channel, minimum: '-1', maximum: '0', step: '0.25' })).toBe(-0.25);
  expect(valueError(channel, 0, 'Alpha')).toContain('more than 0');
  expect(valueError(channel, 1, 'Alpha')).toContain('less than 1');
  expect(valueError(channel, 0.75, 'Alpha')).toBeUndefined();
  expect(valueError({ ...channel, special_values: { '0': 'Off' } }, 0, 'Alpha')).toBeUndefined();
});

test('colour previews use declared bounds and never infer colour from coordinates', () => {
  const byte: Shape = { ...base, kind: 'int', minimum: '0', maximum: '255' };
  const rgb: Shape = {
    ...base,
    kind: 'tuple',
    editor: 'colour',
    positions: [{ shape: byte }, { shape: byte }, { shape: byte, label: 'B' }],
  };
  const rgba: Shape = {
    ...rgb,
    positions: [
      ...rgb.positions!,
      { shape: { ...base, kind: 'float', minimum: '-1', maximum: '1' } },
    ],
  };
  expect(positionLabel(rgb, 0)).toBe('Red');
  expect(positionLabel(rgb, 2)).toBe('B');
  expect(tupleColour(rgb, [255, 0, 0])).toBe('color(srgb 1 0 0 / 1)');
  expect(tupleColour(rgba, [0, 255, 0, 0])).toBe('color(srgb 0 1 0 / 0.5)');
  expect(tupleColour(rgba, [0, 255, 0, -1])).toBe('color(srgb 0 1 0 / 0)');
  expect(tupleColour({ ...rgb, editor: 'coordinates' }, [1, 2, 3])).toBeUndefined();
  expect(
    tupleColour(
      {
        ...rgb,
        positions: [{ shape: { ...byte, minimum: null } }, { shape: byte }, { shape: byte }],
      },
      [1, 2, 3],
    ),
  ).toBeUndefined();
  for (const data of [
    [255, 0],
    [255, 0, 0, 1],
    [0, 256, 1],
    [NaN, 0, 0],
    [0, null, 0],
  ]) {
    expect(tupleColour(rgb, data)).toBeUndefined();
  }
});

test('server issues use tuple labels and retain the raw path for focus', () => {
  const tuple: Shape = {
    ...base,
    kind: 'tuple',
    positions: [
      { shape: base, label: 'X' },
      { shape: base, label: 'Y' },
    ],
  };
  const field: StructuredSetting = {
    ...metadata,
    renderer: 'generic',
    present: true,
    value: [['a', 'b']],
    shape: { ...base, kind: 'list', items: tuple, item_label: 'Waypoint' },
  };
  const issues = fieldProblems(
    {
      settings: [],
      conditions: [],
      structured: { version: 1, fields: [field] },
      revision: 'test',
      can_save: true,
      can_reload: true,
      pending_change_count: 0,
    },
    [{ path: ['structured', 'changes', field.key, 'value', 0, 1], message: 'Out of bounds.' }],
    new Map(),
  );
  expect(issues.get(field.key)).toEqual({
    path: [0, 1],
    message: 'Waypoint 1 · Y · Out of bounds.',
  });
});

test('variants retain compatible fields and forget the previous branch on each switch', () => {
  const branch = (mode: string, key: string): Shape => ({
    ...base,
    kind: 'object',
    fields: { mode: { ...base, choices: [mode] }, name: base, [key]: base },
  });
  const shape: Shape = {
    ...base,
    kind: 'variant',
    discriminator: 'mode',
    variants: [branch('existing', 'file'), branch('fresh', 'seed')],
  };
  expect(startingValue(shape)).toEqual({ mode: 'existing', name: '', file: '' });
  const fresh = selectVariant(
    shape,
    { mode: 'existing', name: 'Planet', file: 'one.zip' },
    'fresh',
  );
  expect(fresh).toEqual({ mode: 'fresh', name: 'Planet', seed: '' });
  expect(selectVariant(shape, fresh, 'existing')).toEqual({
    mode: 'existing',
    name: 'Planet',
    file: '',
  });
  expect(valueError(shape, { mode: 'fresh', name: 'Planet' }, 'world')).toContain('world.seed');
  expect(valueError(shape, { mode: 'unknown' }, 'world')).toContain('variant');
  expect(valueError(shape, { ...fresh, file: 'old.zip' }, 'world')).toContain('outside');
  expect(() => selectVariant(shape, { mode: 'unknown' }, 'fresh')).toThrow('Invalid variant');
});

test('variant switches keep compatible row metadata outside the editable controls', () => {
  const branch = (mode: string): Shape => ({
    ...base,
    kind: 'object',
    fields: { mode: { ...base, choices: [mode] } },
    preserved_fields: { source_index: { ...base, kind: 'int', optional: true } },
  });
  const shape: Shape = {
    ...base,
    kind: 'variant',
    discriminator: 'mode',
    variants: [branch('allow'), branch('deny')],
  };
  const initial = { mode: 'deny', source_index: 0 };
  expect(valueError(shape, initial, 'Rule')).toBeUndefined();
  expect(valueError(shape, { ...initial, source_index: 'bad' }, 'Rule')).toContain(
    'Rule.source_index',
  );
  expect(valueError(branch('deny'), { ...initial, unknown: 1 }, 'Rule')).toContain('outside');
  expect(selectVariant(shape, initial, 'allow')).toEqual({ mode: 'allow', source_index: 0 });
  expect(startingValue(shape)).toEqual({ mode: 'allow' });
});

test('compact rows validate hosts using the displayed rule number and allow inherited actions', () => {
  const item: Shape = {
    ...base,
    kind: 'object',
    fields: {
      host: { ...base, pattern: '^\\S+$', min_length: 1 },
      action: { ...base, choices: ['deny', 'allow'], nullable: true, null_label: 'Inherit' },
      port: {
        ...base,
        kind: 'int',
        minimum: '1',
        maximum: '65535',
        keep_on_omit: true,
        nullable: true,
        optional: true,
        null_label: 'Any',
      },
    },
    preserved_fields: {
      source_index: { ...base, kind: 'int', minimum: '0', optional: true, nullable: true },
    },
  };
  const list: Shape = { ...base, kind: 'list', item_label: 'Rule', items: item };
  const valid = { host: 'example.test', action: null, port: null, source_index: 1 };
  expect(startingValue(item)).toEqual({ host: '', action: 'deny', port: null });
  expect(valueError(list, [valid], 'HTTP rules')).toBeUndefined();
  expect(valueError(list, [valid, { ...valid, host: 'bad host' }], 'HTTP rules')).toContain(
    'Rule 2.host',
  );
  expect(valueError(list, [{ ...valid, port: 0 }], 'HTTP rules')).toContain('Rule 1.port');
});

test('new numeric fields start on the zero-based step inside either bound', () => {
  const even: Shape = { ...base, kind: 'int', step: '2' };
  expect(startingValue({ ...even, minimum: '1' })).toBe(2);
  expect(startingValue({ ...even, maximum: '-1' })).toBe(-2);
  const tenth: Shape = { ...base, kind: 'float', step: '1e-1' };
  expect(startingValue({ ...tenth, minimum: '0.3' })).toBe(0.3);
  expect(startingValue({ ...tenth, maximum: '-0.31' })).toBe(-0.4);
  const quarters = { ...tenth, step: '0.25', precision: 1 };
  expect(startingValue({ ...quarters, minimum: '0.1' })).toBe(0.5);
  expect(startingValue({ ...quarters, maximum: '-0.1' })).toBe(-0.5);
});

test('numeric choices retain the schema spelling when read as JSON numbers', () => {
  const shape: Shape = { ...base, kind: 'float', choices: ['1.0', '1e-06'] };
  expect(valueError(shape, startingValue(shape), 'Rate')).toBeUndefined();
  expect(valueError(shape, 0.000001, 'Rate')).toBeUndefined();
  expect(valueError(shape, 2, 'Rate')).toContain('valid choice');
});

test('nested numbers use the same step, precision and special-value checks', () => {
  const shape: Shape = {
    ...base,
    kind: 'float',
    minimum: '0',
    step: '0.05',
    precision: 2,
    special_values: { '-1': 'Disabled' },
  };
  expect(valueError(shape, -1, 'Rate')).toBeUndefined();
  expect(valueError(shape, 0.3, 'Rate')).toBeUndefined();
  expect(valueError(shape, 0.31, 'Rate')).toContain('multiples');
  expect(valueError(shape, 0.301, 'Rate')).toContain('decimal places');
});
