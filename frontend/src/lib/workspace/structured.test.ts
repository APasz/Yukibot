import { expect, test } from 'vitest';
import {
  poolIssues,
  replaceRule,
  indexByPool,
  poolId,
  setEnemy,
  type Pool,
  type PoolsField,
} from './spawn-pools';
import {
  sameValue,
  selectVariant,
  startingValue,
  structuredError,
  structuredEdits,
  unchanged,
  valueError,
  type Shape,
} from './structured';
import type { StructuredSetting } from './settings';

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

test('a pool keeps explicit no-spawn until the last enemy inherits', () => {
  const saved = setEnemy([], snow, 'zombieBoe', 100);
  const rule = saved[0]!;
  expect(rule.replacement_group).toBe('ZombiesNight');
  expect(setEnemy(saved, desert, 'zombieBoe')).toEqual(saved);
  expect(setEnemy(saved, snow, 'zombieMoe')).toEqual(saved);
  const noSpawn = replaceRule(saved, { ...rule, replacement_group: null });
  const both = setEnemy(noSpawn, snow, 'zombieMoe', 0);
  const second = setEnemy(both, desert, 'zombieMoe', 70);
  const rules = indexByPool(second);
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
  expect(issues.get('snow/ZombiesAll')).toContain('zombieBoe');
  expect(issues.get('desert/ZombiesAll')).toContain('no longer installed');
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
  expect(sameValue([draft, changed], [changed, draft])).toBe(false);
  expect(sameValue(draft, { action: 'allow', host: '' })).toBe(true);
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
        nullable: true,
        optional: true,
        null_label: 'Any',
      },
    },
  };
  const list: Shape = { ...base, kind: 'list', item_label: 'Rule', items: item };
  const valid = { host: 'example.test', action: null, port: null, source_index: 1 };
  expect(startingValue(item)).toEqual({ host: '', action: 'deny' });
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
