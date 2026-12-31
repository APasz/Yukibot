import { sameValue } from '../json';
import type { components } from '../../generated/api';

type Schemas = components['schemas'];
export type Pool = Schemas['OutdoorPool'];
export type PoolsField = Schemas['SpawnPoolsField'];
export type Config = Schemas['SpawnConfig'];
export type Policy = Schemas['Policy'];
type Rule = Schemas['Rule'];
type Scope = Schemas['Scope'];
type Biome = Pool['biome'];
type Location =
  | { kind: 'global' }
  | { kind: 'biome'; biome: Biome }
  | { kind: 'groups' | 'spawners'; biome: Biome; name: string };
export type Targets = 'entities' | 'families';
export type Node = {
  location: Location;
  id: string;
  title: string;
  parents: Node[];
  entities: string[];
  families: string[];
};

const empty: Scope = { replacement: 'inherit', entities: {}, families: {} };
const inherited: Rule = { percent: null, replacement: 'inherit' };
export const weightScale = { min: 0, max: 200, step: 1 } as const;

export function weightError(enemy: string, percent: number) {
  if (!Number.isSafeInteger(percent) || percent < weightScale.min)
    return enemy + ' needs a whole percentage of zero or more.';
}

export function displayName(name: string) {
  return name
    .replace(/^zombie(?=[A-Z])/, '')
    .replace(/([a-z])([A-Z])/g, '$1 $2')
    .replaceAll('_', ' ')
    .replace(/^./, (c) => c.toUpperCase());
}

function scopeId(loc: Location) {
  if (loc.kind === 'global') return 'global';
  if (loc.kind === 'biome') return loc.biome;
  return [loc.biome, loc.kind, loc.name].join('/');
}

function lookup<T>(values: Record<string, T> | undefined, key: string) {
  return values && Object.hasOwn(values, key) ? values[key] : undefined;
}

/** Only the installed catalogue determines the tree and membership, independent of the draft. */
export function catalogue(pools: Pool[], families: PoolsField['families']) {
  const memberships = new Map<string, string[]>();
  for (const [family, members] of Object.entries(families)) {
    for (const member of members) {
      const names = memberships.get(member) ?? [];
      names.push(family);
      memberships.set(member, names);
    }
  }
  const nodes = new Map<string, Node>();
  function append(location: Location, title: string, groups: Pool[], parent?: Node) {
    // A spawner always uses the same catalogue as its group.
    const shared = location.kind === 'spawners' ? parent : undefined;
    const entities = shared?.entities ?? [...new Set(groups.flatMap((pool) => pool.enemies))];
    const node: Node = {
      location,
      id: scopeId(location),
      title,
      parents: parent ? [...parent.parents, parent] : [],
      entities,
      families: shared?.families ?? [
        ...new Set(entities.flatMap((name) => memberships.get(name) ?? [])),
      ],
    };
    nodes.set(node.id, node);
    return node;
  }
  const root = append({ kind: 'global' }, 'All biomes', pools);
  for (const biome of new Set(pools.map((pool) => pool.biome))) {
    const groups = pools.filter((pool) => pool.biome === biome);
    const region = append({ kind: 'biome', biome }, displayName(biome), groups, root);
    for (const pool of groups) {
      const group = append({ kind: 'groups', biome, name: pool.group }, pool.group, [pool], region);
      for (const name of pool.spawners)
        append({ kind: 'spawners', biome, name }, name, [pool], group);
    }
  }
  return { root, nodes, memberships, families };
}

export function scopeAt(config: Config, loc: Location): Scope {
  if (loc.kind === 'global') return config;
  const biome = config.biomes?.[loc.biome];
  if (loc.kind === 'biome') return biome ?? empty;
  return lookup(biome?.[loc.kind], loc.name) ?? empty;
}

// Drafts only replace the edited branch. Reuse counts and membership indexes for the rest.
const counts = new WeakMap<Scope, number>();
export function localCount(scope: Scope) {
  const known = counts.get(scope);
  if (known !== undefined) return known;
  const count =
    Object.keys(scope.entities ?? {}).length +
    Object.keys(scope.families ?? {}).length +
    Number(scope.replacement !== 'inherit');
  counts.set(scope, count);
  return count;
}

const indexes = new WeakMap<string[], ReadonlySet<string>>();
function contains(items: string[], value: string) {
  let index = indexes.get(items);
  if (!index) {
    index = new Set(items);
    indexes.set(items, index);
  }
  return index.has(value);
}

function* scopes(config: Config): Generator<[Location, Scope]> {
  yield [{ kind: 'global' }, config];
  for (const biome of Object.keys(config.biomes ?? {}) as Biome[]) {
    const region = config.biomes![biome]!;
    yield [{ kind: 'biome', biome }, region];
    for (const kind of ['groups', 'spawners'] as const)
      for (const [name, scope] of Object.entries(region[kind] ?? {}))
        yield [{ kind, biome, name }, scope];
  }
}

export function ruleCount(config: Config) {
  let count = 0;
  for (const [, scope] of scopes(config)) count += localCount(scope);
  return count;
}

function replace<T>(source: Record<string, T> | undefined, name: string, value?: T) {
  if (value !== undefined) return { ...source, [name]: value };
  const next = { ...source };
  delete next[name];
  return next;
}

function hasRules(region: Schemas['BiomeRules']) {
  return (
    localCount(region) ||
    Object.keys(region.groups ?? {}).length ||
    Object.keys(region.spawners ?? {}).length
  );
}

export function editScope(
  config: Config,
  loc: Location,
  patch: Partial<Scope>,
  saved?: Config,
): Config {
  if (loc.kind === 'global') return { ...config, ...patch };
  const original = saved?.biomes?.[loc.biome];
  const region = { groups: {}, spawners: {}, ...empty, ...config.biomes?.[loc.biome] };
  if (loc.kind === 'biome') Object.assign(region, patch);
  else {
    const scope = { ...scopeAt(config, loc), ...patch };
    // Only prune empty branches that were not already empty in the saved config.
    const before = lookup(original?.[loc.kind], loc.name);
    const keep = localCount(scope) || (before && !localCount(before));
    region[loc.kind] = replace(region[loc.kind], loc.name, keep ? scope : undefined);
  }
  const keep = hasRules(region) || (original && !hasRules(original));
  return { ...config, biomes: replace(config.biomes, loc.biome, keep ? region : undefined) };
}

export function adjustment(scope: Scope, targets: Targets, name: string): Rule {
  const value = lookup(scope[targets], name);
  return typeof value === 'number'
    ? { percent: value, replacement: 'inherit' }
    : (value ?? inherited);
}

export function editRule(
  config: Config,
  loc: Location,
  targets: Targets,
  name: string,
  patch: Partial<Rule>,
  saved?: Config,
) {
  const scope = scopeAt(config, loc);
  const previous = adjustment(scope, targets, name);
  const rule = { ...previous, ...patch };
  if (
    Object.is(previous.percent ?? null, rule.percent ?? null) &&
    sameValue(previous.replacement, rule.replacement)
  )
    return config;
  const original = saved && lookup(scopeAt(saved, loc)[targets], name);
  // Keep the saved spelling of a percentage so undo clears the draft.
  let value: Schemas['Adjustment'] | undefined;
  if (rule.replacement !== 'inherit') value = rule;
  else if (rule.percent != null)
    value =
      typeof original === 'object' && original.replacement === 'inherit'
        ? { ...original, percent: rule.percent }
        : rule.percent;
  return editScope(config, loc, { [targets]: replace(scope[targets], name, value) }, saved);
}

/** Skip only the selected rule. A same-scope family still supplies inherited values. */
export function resolve(
  config: Config,
  node: Node,
  targets: Targets,
  name: string,
  memberships: Map<string, string[]>,
) {
  let percent = 100,
    source = 'Stock',
    replacement: Policy = 'inherit';
  function apply(rule: Rule, label: string) {
    if (rule.percent != null) {
      percent = rule.percent;
      source = label;
    }
    if (rule.replacement !== 'inherit') replacement = rule.replacement;
  }
  const families = targets === 'entities' ? memberships.get(name) : undefined;
  function inherit(level: Node) {
    const scope = scopeAt(config, level.location);
    if (scope.replacement !== 'inherit') replacement = scope.replacement;
    if (families) {
      for (const family of families) {
        const member = adjustment(scope, 'families', family);
        if (member !== inherited) apply(member, displayName(family) + ' family');
      }
    }
    return adjustment(scope, targets, name);
  }
  for (const parent of node.parents) apply(inherit(parent), parent.title);
  const rule = inherit(node);
  return { rule, percent, source, replacement, weight: rule.percent ?? percent };
}

/** Server paths follow the config, where spawners and groups are siblings. */
export function rejectedPolicy(
  path?: readonly (string | number)[],
): { id: string; targets?: Targets; name?: string } | undefined {
  if (path?.at(-1) !== 'replacement') return;
  const offset = path[0] !== 'biomes' ? 0 : path[2] === 'groups' || path[2] === 'spawners' ? 4 : 2;
  const id = offset ? path.slice(1, offset).join('/') : 'global';
  const targets = path[offset];
  const name = path[offset + 1];
  if ((targets === 'entities' || targets === 'families') && typeof name === 'string')
    return { id, targets, name };
  return { id };
}

type SpawnIssue = {
  id: string;
  message: string;
  targets?: Targets;
  repair?: { label: string; apply: () => Config };
};

const trees = new WeakMap<Pool[], ReturnType<typeof catalogue>>();
export function installedTree(field: PoolsField) {
  let tree = trees.get(field.pools);
  if (!tree || tree.families !== field.families) {
    tree = catalogue(field.pools, field.families);
    trees.set(field.pools, tree);
  }
  return tree;
}

function removeScope(config: Config, location: Location) {
  if (location.kind === 'biome')
    return { ...config, biomes: replace(config.biomes, location.biome) };
  return editScope(config, location, empty);
}

function missingGroup(field: PoolsField, policy: Policy) {
  if (typeof policy === 'object' && !contains(field.replacements, policy.group))
    return 'Unknown replacement group ' + policy.group + '.';
}

/** A saved selector can outlive the installed group, spawner or entity it refers to. */
const issues = new WeakMap<PoolsField, SpawnIssue | null>();
export function spawnIssue(field: PoolsField) {
  const cached = issues.get(field);
  if (cached !== undefined) return cached ?? undefined;
  const issue = firstIssue(field);
  issues.set(field, issue ?? null);
  return issue;
}

function firstIssue(field: PoolsField): SpawnIssue | undefined {
  for (const [location, scope] of scopes(field.value)) {
    if (location.kind === 'global' && !localCount(scope)) continue;
    const id = scopeId(location);
    const node = installedTree(field).nodes.get(id);
    if (!node)
      return {
        id,
        message: id + ' is no longer installed.',
        repair: { label: 'Remove scope', apply: () => removeScope(field.value, location) },
      };
    const missing = missingGroup(field, scope.replacement);
    if (missing)
      return {
        id,
        message: node.title + ' · ' + missing,
        repair: {
          label: 'Inherit replacement',
          apply: () => editScope(field.value, location, { replacement: 'inherit' }),
        },
      };
    for (const targets of ['entities', 'families'] as const) {
      if (!scope[targets]) continue;
      const members = targets === 'families' ? new Set<string>() : undefined;
      for (const [name, value] of Object.entries(scope[targets])) {
        if (!contains(node[targets], name)) {
          const noun = targets === 'entities' ? 'entity' : 'family';
          return {
            id,
            targets,
            message: node.title + ' · Unknown ' + noun + ' ' + name + '.',
            repair: {
              label: 'Remove rule',
              apply: () =>
                editRule(field.value, location, targets, name, {
                  replacement: 'inherit',
                  percent: null,
                }),
            },
          };
        }
        if (typeof value !== 'number') {
          const missing = missingGroup(field, value.replacement);
          if (missing)
            return {
              id,
              targets,
              message: displayName(name) + ' · ' + missing,
              repair: {
                label: 'Inherit replacement',
                apply: () =>
                  editRule(field.value, location, targets, name, { replacement: 'inherit' }),
              },
            };
        }
        if (members) {
          for (const member of field.families[name]!) {
            if (!contains(node.entities, member)) continue;
            if (members.has(member))
              return {
                id,
                targets,
                message:
                  node.title +
                  ' · ' +
                  displayName(member) +
                  ' has two family rules. Remove one rule.',
              };
            members.add(member);
          }
        }
        const percent = typeof value === 'number' ? value : value.percent;
        if (percent == null) continue;
        const problem = weightError(displayName(name), percent);
        if (problem) return { id, targets, message: problem };
      }
    }
  }
}

export const policies = {
  inherit: 'Inherit',
  redistribute: 'Redistribute',
  standard: 'Standard zombies',
  none: 'No spawn',
} satisfies Record<Extract<Policy, string>, string>;
export function policyName(value: Policy) {
  return typeof value === 'string' ? policies[value] : value.group;
}
