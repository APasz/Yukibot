import type { components } from '../../generated/api';
import { alignedBound, numericError, type StructuredSetting } from './settings';
import { indexByPool, poolId, poolIssues } from './spawn-pools';

type Schemas = components['schemas'];
export type Shape = Schemas['SettingShape'];
export type Data = Schemas['SettingValue-Output'];

export function objectValue(value: Data | undefined): value is Record<string, Data> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

export function sameValue(a: Data | undefined, b: Data | undefined): boolean {
  if (a === b) return true;
  if (Array.isArray(a) && Array.isArray(b))
    return a.length === b.length && a.every((entry, i) => sameValue(entry, b[i]));
  if (!objectValue(a) || !objectValue(b)) return false;
  const keys = Object.keys(a);
  return (
    keys.length === Object.keys(b).length &&
    keys.every((key) => Object.hasOwn(b, key) && sameValue(a[key], b[key]))
  );
}

export function unchanged(before: StructuredSetting, next: StructuredSetting) {
  if (before.renderer === 'spawn-pools' && next.renderer === 'spawn-pools') {
    const rules = indexByPool(before.value);
    return (
      rules.size === next.value.length &&
      next.value.every((rule) => sameValue(rules.get(poolId(rule)), rule))
    );
  }
  if (before.renderer === 'generic' && next.renderer === 'generic')
    return (
      before.present === next.present && (!next.present || sameValue(before.value, next.value))
    );
  throw new Error('The setting renderer changed while editing.');
}

function operation(field: StructuredSetting): Schemas['SettingChange'] {
  const remove = field.renderer === 'spawn-pools' ? !field.value.length : !field.present;
  return remove ? { op: 'remove' } : { op: 'set', value: field.value };
}

export function structuredEdits(
  edits: ReadonlyMap<string, StructuredSetting>,
): Schemas['StructuredEdits'] | undefined {
  if (!edits.size) return;
  return {
    version: 1,
    changes: Object.fromEntries([...edits].map(([key, item]) => [key, operation(item)])),
  };
}

export function structuredError(field: StructuredSetting): string | undefined {
  if (field.renderer === 'spawn-pools') {
    const issue = poolIssues(field).entries().next().value;
    if (issue) return issue.join(' · ');
    return;
  }
  return valueError(field.shape, field.present ? field.value : undefined, field.label);
}

const patterns = new WeakMap<Shape, RegExp | null>();

function matchesPattern(shape: Shape, value: string) {
  if (!shape.pattern) return true;
  let pattern = patterns.get(shape);
  if (pattern === undefined) {
    try {
      pattern = new RegExp(shape.pattern, 'u');
    } catch (error) {
      if (!(error instanceof SyntaxError)) throw error;
      // The node still validates expressions outside JavaScript's regex dialect.
      pattern = null;
    }
    patterns.set(shape, pattern);
  }
  return pattern?.test(value) ?? true;
}

function matchesKind(kind: Shape['kind'], value: Data) {
  switch (kind) {
    case 'str':
      return typeof value === 'string';
    case 'bool':
      return typeof value === 'boolean';
    case 'int':
    case 'float':
      return typeof value === 'number';
    case 'list':
      return Array.isArray(value);
    case 'map':
    case 'object':
      return objectValue(value);
    default:
      return false;
  }
}

/** The node only enables variants with distinct, required string tags. */
export function variantBranch(shape: Shape, value: Data | undefined) {
  const key = shape.discriminator;
  if (!key || !objectValue(value)) return;
  const tag = value[key];
  if (typeof tag !== 'string') return;
  return shape.variants.find((branch) => branch.fields?.[key]?.choices[0] === tag);
}

export function selectVariant(shape: Shape, value: Data, tag: string) {
  const key = shape.discriminator;
  const previous = variantBranch(shape, value);
  const next = key && variantBranch(shape, { [key]: tag });
  if (!previous || !next || !objectValue(value)) throw new Error('Invalid variant selection.');
  const result = startingValue(next);
  if (!objectValue(result)) throw new Error('Expected an object variant.');
  for (const [name, child] of Object.entries(next.fields ?? {})) {
    if (name !== key && Object.hasOwn(value, name) && sameValue(previous.fields?.[name], child))
      result[name] = value[name]!;
  }
  return result;
}

/** Compare unique items independently of object insertion order, including nested maps. */
function itemKey(value: Data): string {
  return JSON.stringify(value, (_, item: Data) =>
    objectValue(item)
      ? Object.fromEntries(
          Object.keys(item)
            .sort()
            .map((key) => [key, item[key]]),
        )
      : item,
  );
}

/** Preserve the schema spelling for numeric choices, e.g. 1.0 or 1e-06. */
export function choiceText(shape: Shape, value: Data) {
  if (typeof value === 'number') return shape.choices.find((choice) => Number(choice) === value);
  const text = String(value);
  return !shape.choices.length || shape.choices.includes(text) ? text : undefined;
}

export function valueError(
  shape: Shape,
  value: Data | undefined,
  path: string,
): string | undefined {
  if (value === undefined) return shape.optional ? undefined : path + ' is required.';
  if (value === null) return shape.nullable ? undefined : path + ' cannot be null.';
  if (shape.kind === 'variant') {
    const branch = variantBranch(shape, value);
    if (!branch || !objectValue(value)) return path + ' needs a valid variant.';
    if (Object.keys(value).some((key) => !Object.hasOwn(branch.fields ?? {}, key)))
      return path + ' has fields outside the selected variant.';
    return valueError(branch, value, path);
  }
  if (!matchesKind(shape.kind, value)) return path + ' has the wrong type.';
  if (shape.choices.length && choiceText(shape, value) === undefined)
    return path + ' needs a valid choice.';
  if (typeof value === 'string' && !matchesPattern(shape, value))
    return path + ' has an invalid format.';
  if (typeof value === 'number') {
    if (!Number.isFinite(value) || (shape.kind === 'int' && !Number.isSafeInteger(value)))
      return path + ' needs a valid number.';
    const issue = numericError(value, shape, shape.minimum, shape.maximum);
    if (issue) return path + ' · ' + issue;
  }
  if (shape.min_length != null || shape.max_length != null) {
    const size =
      typeof value === 'string'
        ? Array.from(value).length
        : Array.isArray(value)
          ? value.length
          : objectValue(value)
            ? Object.keys(value).length
            : 0;
    if (shape.min_length != null && size < shape.min_length)
      return path + ' requires at least ' + shape.min_length + '.';
    if (shape.max_length != null && size > shape.max_length)
      return path + ' allows at most ' + shape.max_length + '.';
  }
  if (Array.isArray(value) && shape.items) {
    const seen = shape.unique ? new Set<string>() : undefined;
    for (const [index, entry] of value.entries()) {
      if (seen) {
        const key = itemKey(entry);
        if (seen.has(key)) return path + ' needs unique items.';
        seen.add(key);
      }
      const location = shape.item_label
        ? shape.item_label + ' ' + (index + 1)
        : path + '[' + index + ']';
      const issue = valueError(shape.items, entry, location);
      if (issue) return issue;
    }
  }
  if (objectValue(value)) {
    for (const [key, child] of Object.entries(shape.fields ?? {})) {
      const issue = valueError(
        child,
        Object.hasOwn(value, key) ? value[key] : undefined,
        path + '.' + key,
      );
      if (issue) return issue;
    }
    if (shape.keys && shape.items) {
      for (const [key, entry] of Object.entries(value)) {
        const issue =
          valueError(shape.keys, key, path) ?? valueError(shape.items, entry, path + '.' + key);
        if (issue) return issue;
      }
    }
  }
}

export function startingValue(shape: Shape): Data {
  const choice = shape.choices[0];
  switch (shape.kind) {
    case 'bool':
      return choice === 'true';
    case 'str':
      return choice ?? '';
    case 'int':
    case 'float':
      return choice !== undefined
        ? Number(choice)
        : Math.max(
            alignedBound(shape.minimum, shape.step, 'min') ?? -Infinity,
            Math.min(0, alignedBound(shape.maximum, shape.step, 'max') ?? Infinity),
          );
    case 'list':
      return [];
    case 'map':
      return {};
    case 'variant': {
      const first = shape.variants[0];
      if (!first || !shape.discriminator) throw new Error('Unsupported variant.');
      return startingValue(first);
    }
    case 'object':
      return Object.fromEntries(
        Object.entries(shape.fields ?? {})
          .filter(([, child]) => !child.optional)
          .map(([key, child]) => [key, startingValue(child)]),
      );
    default:
      throw new Error('Unsupported setting shape.');
  }
}
