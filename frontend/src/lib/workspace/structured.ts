import type { components } from '../../generated/api';
import type { ValidationIssue } from '../api';
import { numericScale, numericError, type Settings, type StructuredSetting } from './settings';
import { endpointLabels } from './ranges';
import { poolId, poolIssues, rulesByPool } from './spawn-pools';

type Schemas = components['schemas'];
export type Shape = Schemas['SettingShape'];
export type Data = Schemas['SettingValue-Output'];

export function objectValue(value: Data | undefined): value is Record<string, Data> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

export function fieldActive(shape: Shape, name: string, entries: Record<string, Data>) {
  if (!shape.conditions || !Object.hasOwn(shape.conditions, name)) return true;
  const rule = shape.conditions[name]!;
  if (!Object.hasOwn(entries, rule.source)) return false;
  const selector = entries[rule.source];
  return rule.values.some((v) => v === selector);
}

/** JSON member names such as __proto__ must always create an own data property. */
function setMember(draft: Record<string, Data>, name: string, value: Data) {
  Object.defineProperty(draft, name, {
    value,
    enumerable: true,
    writable: true,
    configurable: true,
  });
}

/** Operate on a fresh draft after its independent selectors have settled. */
function applyConditions(shape: Shape, draft: Record<string, Data>) {
  if (!shape.conditions) return draft;
  for (const name of Object.keys(shape.conditions)) {
    if (!fieldActive(shape, name, draft)) {
      delete draft[name];
    } else if (!Object.hasOwn(draft, name)) {
      const field = shape.fields![name]!;
      if (!field.optional) setMember(draft, name, startingValue(field));
    }
  }
  return draft;
}

/** Object members can be absent. Only an explicit null should create a null member. */
export function withEntry(
  entries: Record<string, Data>,
  name: string,
  next: Data | undefined,
  shape?: Shape,
) {
  const copy = next === undefined ? { ...entries } : { ...entries, [name]: next };
  if (next === undefined) delete copy[name];
  return shape ? applyConditions(shape, copy) : copy;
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
    if (before.value.length !== next.value.length) return false;
    const rules = rulesByPool(before.value);
    return next.value.every((rule) => sameValue(rules.get(poolId(rule)), rule));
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

// Editing another row leaves this immutable draft and its validation result intact.
const formErrors = new WeakMap<StructuredSetting, string | undefined>();

export function structuredError(field: StructuredSetting): string | undefined {
  if (field.renderer === 'spawn-pools') {
    const issue = poolIssues(field).entries().next().value;
    if (issue) return issue[0] + ' · ' + issue[1].message;
    return;
  }
  if (!formErrors.has(field))
    formErrors.set(
      field,
      valueError(field.shape, field.present ? field.value : undefined, field.label),
    );
  return formErrors.get(field);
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
    case 'tuple':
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
  for (const group of ['fields', 'preserved_fields'] as const) {
    for (const [name, child] of Object.entries(next[group] ?? {})) {
      if (name !== key && Object.hasOwn(value, name) && sameValue(previous[group]?.[name], child))
        setMember(result, name, value[name]!);
    }
  }
  return applyConditions(next, result);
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

const colourChannels = ['Red', 'Green', 'Blue', 'Alpha'];

function colourTuple(shape: Shape) {
  return (
    shape.editor === 'colour' && (shape.positions?.length === 3 || shape.positions?.length === 4)
  );
}

export function numericPair(values: Data[]): values is [number, number] {
  return values.length === 2 && typeof values[0] === 'number' && typeof values[1] === 'number';
}

export function shapeScale(shape: Shape) {
  return numericScale(shape, shape.kind === 'int');
}

export function positionLabel(shape: Shape, index: number) {
  return (
    shape.positions?.[index]?.label ??
    (shape.is_range ? endpointLabels[index] : undefined) ??
    (colourTuple(shape) ? colourChannels[index] : undefined) ??
    'Item ' + (index + 1)
  );
}

/** Keep the wire path intact for focus, using the draft's labels for display. */
export function fieldProblems(
  config: Settings,
  issues: readonly ValidationIssue[],
  drafts: ReadonlyMap<string, StructuredSetting>,
): Map<string, ValidationIssue> {
  const problems = new Map<string, ValidationIssue>();
  for (const { path, message } of issues) {
    const [section, name, key, operation, ...parts] = path;
    if (
      section === 'values' &&
      typeof name === 'string' &&
      config.settings.some((item) => item.key === name)
    ) {
      problems.set(name, { path: [], message });
    } else if (
      section === 'structured' &&
      name === 'changes' &&
      typeof key === 'string' &&
      operation === 'value'
    ) {
      const field = drafts.get(key) ?? config.structured?.fields.find((item) => item.key === key);
      if (!field) continue;
      let shape: Shape | undefined = field.shape;
      let value = field.renderer === 'generic' ? field.value : undefined;
      const location = parts
        .map((part) => {
          if (shape?.kind === 'variant') shape = variantBranch(shape, value);
          if (typeof part === 'number') {
            const title = shape?.positions
              ? positionLabel(shape, part)
              : (shape?.item_label ?? 'Row') + ' ' + (part + 1);
            shape = shape?.positions?.[part]?.shape ?? shape?.items ?? undefined;
            value = Array.isArray(value) ? value[part] : undefined;
            return title;
          }
          shape = shape?.fields?.[part] ?? shape?.items ?? undefined;
          value = objectValue(value) ? value[part] : undefined;
          return part;
        })
        .join(' · ');
      problems.set(key, { path: parts, message: location ? location + ' · ' + message : message });
    }
  }
  return problems;
}

/** Convert only the preview. Stored channels retain their individual units and precision. */
export function tupleColour(shape: Shape, values: Data[]): string | undefined {
  const { positions } = shape;
  if (!colourTuple(shape) || !positions || values.length !== positions.length) return;
  const channels: number[] = [];
  for (const [index, { shape: channel }] of positions.entries()) {
    const value = values[index];
    if (
      (channel.kind !== 'int' && channel.kind !== 'float') ||
      channel.minimum == null ||
      channel.maximum == null ||
      typeof value !== 'number'
    )
      return;
    const low = Number(channel.minimum);
    const high = Number(channel.maximum);
    const span = high - low;
    if (
      !Number.isFinite(span) ||
      span <= 0 ||
      value < low ||
      value > high ||
      valueError(channel, value, '')
    )
      return;
    channels.push((value - low) / span);
  }
  const [red, green, blue, alpha = 1] = channels;
  return `color(srgb ${red} ${green} ${blue} / ${alpha})`;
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
    if (!branch) return path + ' needs a valid variant.';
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
    const issue = numericError(value, shape);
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
  if (Array.isArray(value)) {
    const { positions } = shape;
    if (shape.kind === 'tuple') {
      if (!positions) return path + ' needs position schemas.';
      if (value.length !== positions.length)
        return path + ' requires exactly ' + positions.length + ' entries.';
    }
    const seen = shape.unique ? new Set<string>() : undefined;
    for (const [index, entry] of value.entries()) {
      if (seen) {
        const key = itemKey(entry);
        if (seen.has(key)) return path + ' needs unique items.';
        seen.add(key);
      }
      const child = positions?.[index]?.shape ?? shape.items;
      if (!child) return path + ' needs an item schema.';
      const location = positions
        ? path + ' · ' + positionLabel(shape, index)
        : shape.item_label
          ? shape.item_label + ' ' + (index + 1)
          : path + '[' + index + ']';
      const issue = valueError(child, entry, location);
      if (issue) return issue;
    }
    if (shape.is_range && numericPair(value) && value[0] > value[1])
      return path + ' maximum must be at least its minimum.';
  }
  if (objectValue(value)) {
    if (shape.kind === 'object') {
      for (const members of [shape.fields, shape.preserved_fields]) {
        if (!members) continue;
        for (const [key, child] of Object.entries(members)) {
          if (!fieldActive(shape, key, value)) {
            if (Object.hasOwn(value, key)) return path + '.' + key + ' is unavailable.';
            continue;
          }
          const issue = valueError(
            child,
            Object.hasOwn(value, key) ? value[key] : undefined,
            path + '.' + key,
          );
          if (issue) return issue;
        }
      }
      for (const key of Object.keys(value)) {
        if (
          !Object.hasOwn(shape.fields ?? {}, key) &&
          !Object.hasOwn(shape.preserved_fields ?? {}, key)
        )
          return path + ' has fields outside the selected layout.';
      }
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
    case 'float': {
      if (choice !== undefined) return Number(choice);
      const scale = shapeScale(shape);
      const minimum = scale.min ?? Number(shape.minimum ?? -Infinity);
      const maximum = scale.max ?? Number(shape.maximum ?? Infinity);
      const start = Math.max(minimum, Math.min(0, maximum));
      if (
        (shape.exclusive_minimum && start === Number(shape.minimum)) ||
        (shape.exclusive_maximum && start === Number(shape.maximum))
      ) {
        // An open interval without a step has no first value.
        if (!Number.isFinite(maximum)) return minimum + 1;
        if (!Number.isFinite(minimum)) return maximum - 1;
        return minimum / 2 + maximum / 2;
      }
      return start;
    }
    case 'tuple':
      if (!shape.positions) throw new Error('Missing tuple positions.');
      return shape.positions.map(({ shape }) => startingValue(shape));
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
      return applyConditions(
        shape,
        Object.fromEntries(
          Object.entries(shape.fields ?? {})
            .filter(
              ([key, child]) =>
                (!child.optional || child.keep_on_omit) &&
                !(shape.conditions && Object.hasOwn(shape.conditions, key)),
            )
            .map(([key, child]) => [key, child.keep_on_omit ? null : startingValue(child)]),
        ),
      );
    default:
      throw new Error('Unsupported setting shape.');
  }
}
