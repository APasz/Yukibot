import { expect, test } from 'vitest';
import { sameValue } from '../json';
import {
  changeRole,
  connectedPlayers,
  remainingAccess,
  roleCounts,
  undoPlayer,
  type PlayerAccess,
} from './player-access';
import {
  poolIssues,
  replaceRule,
  rulesByPool,
  poolId,
  setEnemy,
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
  family_enemies: [],
  replacement: 'ZombiesNight',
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
  shape: { ...base, kind: 'list', ordered: false, optional: true },
  value: [],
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

test('player edits send only explicit role changes and preserve independent roles', () => {
  const banned = changeRole(access, alex, 'ban', true, 'Griefing');
  expect(roleCounts(banned)).toEqual({ whitelist: 1, ban: 1, operator: 0 });
  expect(unchanged(access, changeRole(banned, alex, 'ban', false))).toBe(true);
  expect(structuredError(changeRole(access, alex, 'ban', true, '@a'))).toContain('Alex');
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
  const draft = changeRole(access, alex, 'ban', true, 'Griefing');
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

test('a missing profile cannot restore a removed role after a partial save', () => {
  const draft = changeRole(changeRole(access, alex, 'whitelist', false), alex, 'operator', true);
  const retry = remainingAccess({ ...access, players: [] }, draft);
  expect(retry?.players[0]?.whitelisted).toBe(false);
  expect(retry?.value.changes.map(({ role }) => role)).toEqual(['operator']);
});

test('a different active ban cannot satisfy or silently replace a requested permanent ban', () => {
  const draft = changeRole(access, alex, 'ban', true, 'Griefing');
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
  const draft = changeRole(
    changeRole(access, alex, 'whitelist', false),
    next,
    'ban',
    true,
    'Griefing',
  );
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

test('a pool keeps explicit no-spawn until the last enemy inherits', () => {
  const saved = setEnemy([], snow, 'zombieBoe', 100);
  const rule = saved[0]!;
  expect(rule.replacement_group).toBe('ZombiesNight');
  expect(setEnemy(saved, desert, 'zombieBoe')).toBe(saved);
  expect(setEnemy(saved, snow, 'zombieMoe')).toBe(saved);
  expect(setEnemy(saved, snow, 'zombieBoe', 100)).toBe(saved);
  const noSpawn = replaceRule(saved, { ...rule, replacement_group: null });
  const both = setEnemy(noSpawn, snow, 'zombieMoe', 0);
  const second = setEnemy(both, desert, 'zombieMoe', 70);
  const rules = rulesByPool(second);
  expect(rulesByPool(second)).toBe(rules);
  expect(rules.get(poolId(snow))).toEqual({
    ...rule,
    replacement_group: null,
    enemies: { zombieBoe: 100, zombieMoe: 0 },
  });
  const firstRemoved = setEnemy(second, snow, 'zombieBoe');
  expect(firstRemoved[0]?.enemies).toEqual({ zombieMoe: 0 });
  const lastRemoved = setEnemy(firstRemoved, snow, 'zombieMoe');
  expect(lastRemoved).toEqual([rules.get(poolId(desert))]);
  expect(unchanged({ ...pools, value: second }, { ...pools, value: [...second].reverse() })).toBe(
    true,
  );
  expect(saved[0]?.enemies).toEqual({ zombieBoe: 100 });
});

test('changed installations flag incompatible rules without changing them', () => {
  const value = setEnemy(setEnemy([], snow, 'zombieBoe', 0), desert, 'zombieMoe', 25);
  const issues = poolIssues({ ...pools, pools: [{ ...snow, enemies: ['zombieMoe'] }], value });
  expect(issues.get('snow/ZombiesAll')?.message).toContain('zombieBoe');
  expect(issues.get('desert/ZombiesAll')?.message).toContain('no longer installed');
  expect(issues.get('snow/ZombiesAll')?.kind).toBe('catalogue');
  const invalid = setEnemy([], snow, 'zombieBoe', 101);
  expect(poolIssues({ ...pools, value: invalid }).get('snow/ZombiesAll')?.kind).toBe('share');
  expect(structuredError({ ...pools, pools: [snow], value })).toContain('desert/ZombiesAll');
  expect(setEnemy(value, snow, 'zombieBoe')).toEqual([value[1]]);
  expect(poolIssues({ ...pools, value }).size).toBe(0);
  expect(poolIssues({ ...pools, replacements: [], value }).size).toBe(2);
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
