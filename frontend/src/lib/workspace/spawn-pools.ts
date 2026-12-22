import type { components } from '../../generated/api';

type Schemas = components['schemas'];
export type Pool = Schemas['OutdoorPool'];
export type Rule = Schemas['SpawnPoolRule'];
export type PoolsField = Schemas['SpawnPoolsField'];

export function poolId(pool: Pick<Pool, 'biome' | 'group'>) {
  return pool.biome + '/' + pool.group;
}

// Edits replace the rules array, sharing the installed pools and saved rules until reload.
function cachedIndex<T, Index extends object>(build: (items: readonly T[]) => Index) {
  const cache = new WeakMap<readonly T[], Index>();
  return (items: readonly T[]): Index => {
    const existing = cache.get(items);
    if (existing) return existing;
    const index = build(items);
    cache.set(items, index);
    return index;
  };
}

function poolIndex<T extends Pool | Rule>(items: readonly T[]): ReadonlyMap<string, T> {
  const index = new Map<string, T>();
  for (const item of items) index.set(poolId(item), item);
  return index;
}

export const installedPools = cachedIndex(poolIndex<Pool>);
export const rulesByPool = cachedIndex(poolIndex<Rule>);
export const catalogueNames = cachedIndex(
  (names: readonly string[]): ReadonlySet<string> => new Set(names),
);
type PoolIssue = { kind: 'catalogue' | 'share'; message: string };
const problems = new WeakMap<PoolsField, ReadonlyMap<string, PoolIssue>>();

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

export function enemyOverride(rule: Rule | undefined, enemy: string) {
  return rule && Object.hasOwn(rule.enemies, enemy) ? rule.enemies[enemy] : undefined;
}

export function setEnemy(rules: Rule[], pool: Pool, enemy: string, percent?: number) {
  const index = ruleIndex(rules, pool);
  if (Object.is(enemyOverride(rules[index], enemy), percent)) return rules;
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

export const shareScale = { min: 0, max: 100, step: 1 } as const;

export function shareError(enemy: string, percent: number) {
  if (!Number.isInteger(percent) || percent < shareScale.min || percent > shareScale.max)
    return `${enemy} needs a whole percentage from ${shareScale.min} to ${shareScale.max}.`;
}

function ruleIssue(field: PoolsField, rule: Rule, pool?: Pool): PoolIssue | undefined {
  if (!pool) return { kind: 'catalogue', message: 'Pool no longer installed.' };
  if (rule.replacement_group && !catalogueNames(field.replacements).has(rule.replacement_group))
    return { kind: 'catalogue', message: 'Unknown replacement ' + rule.replacement_group + '.' };
  const enemies = catalogueNames(pool.enemies);
  for (const [enemy, percent] of Object.entries(rule.enemies)) {
    if (!enemies.has(enemy)) return { kind: 'catalogue', message: 'Unknown enemy ' + enemy + '.' };
    const message = shareError(enemy, percent);
    if (message) return { kind: 'share', message };
  }
}

/** An installed mod can change while explicit rules still refer to the old catalogue. */
export function poolIssues(field: PoolsField): ReadonlyMap<string, PoolIssue> {
  const existing = problems.get(field);
  if (existing) return existing;
  const issues = new Map<string, PoolIssue>();
  problems.set(field, issues);
  if (!field.value.length) return issues;
  const pools = installedPools(field.pools);
  for (const rule of field.value) {
    const id = poolId(rule);
    const issue = ruleIssue(field, rule, pools.get(id));
    if (issue) issues.set(id, issue);
  }
  return issues;
}
