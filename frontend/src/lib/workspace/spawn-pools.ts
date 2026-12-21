import type { components } from '../../generated/api';

type Schemas = components['schemas'];
export type Pool = Schemas['OutdoorPool'];
export type Rule = Schemas['SpawnPoolRule'];
export type PoolsField = Schemas['SpawnPoolsField'];

export function poolId(pool: Pick<Pool, 'biome' | 'group'>) {
  return pool.biome + '/' + pool.group;
}

export function indexByPool<T extends Pool | Rule>(items: readonly T[]): ReadonlyMap<string, T> {
  const index = new Map<string, T>();
  for (const item of items) index.set(poolId(item), item);
  return index;
}

// Edits replace the draft but share the installed catalogue until the next snapshot.
const catalogues = new WeakMap<readonly Pool[], ReadonlyMap<string, Pool>>();
const problems = new WeakMap<PoolsField, ReadonlyMap<string, string>>();

export function installedPools(pools: readonly Pool[]) {
  const existing = catalogues.get(pools);
  if (existing) return existing;
  const index = indexByPool(pools);
  catalogues.set(pools, index);
  return index;
}

function ruleIndex(rules: readonly Rule[], pool: Pool | Rule) {
  return rules.findIndex((rule) => rule.biome === pool.biome && rule.group === pool.group);
}

function writeRule(rules: readonly Rule[], next: Rule, index: number): Rule[] {
  const updated = [...rules];
  if (Object.keys(next.enemies).length) updated[index < 0 ? updated.length : index] = next;
  else if (index >= 0) updated.splice(index, 1);
  return updated;
}

export function replaceRule(rules: readonly Rule[], next: Rule): Rule[] {
  return writeRule(rules, next, ruleIndex(rules, next));
}

export function setEnemy(rules: readonly Rule[], pool: Pool, enemy: string, percent?: number) {
  const index = ruleIndex(rules, pool);
  const current: Rule = rules[index] ?? {
    biome: pool.biome,
    group: pool.group,
    replacement_group: pool.replacement ?? null,
    enemies: {},
  };
  const enemies =
    percent === undefined ? { ...current.enemies } : { ...current.enemies, [enemy]: percent };
  if (percent === undefined) delete enemies[enemy];
  return writeRule(rules, { ...current, enemies }, index);
}

export function validShare(value: number) {
  return Number.isInteger(value) && value >= 0 && value <= 100;
}

/** An installed mod can change while explicit rules still refer to the old catalogue. */
export function poolIssues(field: PoolsField): ReadonlyMap<string, string> {
  const existing = problems.get(field);
  if (existing) return existing;
  const issues = new Map<string, string>();
  problems.set(field, issues);
  if (!field.value.length) return issues;
  const pools = installedPools(field.pools);
  for (const rule of field.value) {
    const id = poolId(rule);
    const pool = pools.get(id);
    if (!pool) issues.set(id, 'Pool no longer installed.');
    else if (rule.replacement_group && !field.replacements.includes(rule.replacement_group))
      issues.set(id, 'Unknown replacement ' + rule.replacement_group + '.');
    else {
      for (const [enemy, percent] of Object.entries(rule.enemies)) {
        if (!pool.enemies.includes(enemy)) issues.set(id, 'Unknown enemy ' + enemy + '.');
        else if (!validShare(percent))
          issues.set(id, enemy + ' needs a whole percentage from 0 to 100.');
        if (issues.has(id)) break;
      }
    }
  }
  return issues;
}
