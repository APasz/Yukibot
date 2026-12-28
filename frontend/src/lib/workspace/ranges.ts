import {
  initialValue,
  integerValue,
  numericScale,
  validationError,
  type EditValues,
  type NumericScale,
  type ScalarField,
  type Setting,
  type Value,
} from './settings';

export const endpointLabels = ['Minimum', 'Maximum'] as const;
export type Endpoints<T> = readonly [T, T];

function numeric(value: string | number) {
  return typeof value === 'number' ? value : integerValue(value.trim());
}

/** Start from the pair at focus so typing 20 over 15 doesn't permanently pull 5 down to 2. */
export function moveEndpoint<T extends string | number>(
  original: Endpoints<T>,
  index: number,
  next: T,
  canMatch?: (value: T) => boolean,
): [T, T] {
  if (index !== 0 && index !== 1) throw new RangeError('Expected an endpoint index.');
  const values: [T, T] = [original[0], original[1]];
  values[index] = next;
  const lower = numeric(values[0]);
  const upper = numeric(values[1]);
  if (
    lower !== undefined &&
    upper !== undefined &&
    lower > upper &&
    (!canMatch || canMatch(next))
  ) {
    values[1 - index] = next;
  }
  return values;
}

export function indexRangeBases(fields: readonly Setting[]): ReadonlyMap<string, string> {
  const rangeBases = new Map<string, string>();
  for (const field of fields) {
    const key = field.hints.random_extra_key;
    if (key) rangeBases.set(key, field.key);
  }
  return rangeBases;
}

export function pairRanges(
  fields: Setting[],
  byKey: ReadonlyMap<string, Setting>,
  rangeBases: ReadonlyMap<string, string>,
): ScalarField[] {
  if (!rangeBases.size) return fields;
  const editors: ScalarField[] = [];
  for (const base of fields) {
    if (rangeBases.has(base.key)) continue;
    const key = base.hints.random_extra_key;
    if (!key) {
      editors.push(base);
      continue;
    }
    const extra = byKey.get(key);
    if (!extra) throw new Error('Missing random extra setting ' + key);
    editors.push({
      ...base,
      extra,
      can_edit: base.can_edit && extra.can_edit,
      has_pending_value: base.has_pending_value || extra.has_pending_value,
    });
  }
  return editors;
}

export type RangeDraft = {
  base: Setting;
  extra: Setting;
  values: Endpoints<string>;
} & (
  | { spread: string; error?: never; endpointErrors?: never }
  | { error: string; endpointErrors?: Endpoints<string | undefined>; spread?: never }
);

export type ScalarEdit = Value | RangeDraft;

export function sameEdit(left: ScalarEdit, right: ScalarEdit) {
  return (
    left === right ||
    (typeof left === 'object' &&
      typeof right === 'object' &&
      left.values[0] === right.values[0] &&
      left.values[1] === right.values[1])
  );
}

export function rangeValues(minimum: string, spread: string): Endpoints<string> {
  return [minimum, String(BigInt(minimum) + BigInt(spread))];
}

export function initialRange(base: Setting, extra: Setting): RangeDraft {
  const minimum = String(initialValue(base));
  const spread = String(initialValue(extra));
  return { base, extra, values: rangeValues(minimum, spread), spread };
}

/** For an open-ended interval, use the largest preset sum only for the track. */
export function fieldScale(item: ScalarField): NumericScale {
  const { extra } = item;
  let maximum = item.max_value;
  if (maximum == null && extra && item.uses_slider && extra.uses_slider) {
    const largest = (field: Setting) =>
      Math.max(...field.choices.map((choice) => Number(choice.raw_value)));
    maximum = String(largest(item) + largest(extra));
  }
  return numericScale(
    { ...item.hints, minimum: item.min_value, maximum },
    item.type_name === 'int',
  );
}

/** The stored step is relative to the minimum for the extra, and to zero for the base. */
export function upperScale({ base, extra, values }: RangeDraft, scale: NumericScale): NumericScale {
  if (scale.min == null || base.max_value == null) return scale;
  const minimum = Number(values[0]);
  const limit = Number(base.max_value);
  if (!Number.isSafeInteger(minimum) || minimum < scale.min || minimum > limit) return scale;
  const step = Number(extra.hints.step ?? 1);
  const spread = Math.min(limit - minimum, Number(extra.max_value ?? Infinity));
  // Keep the part below the minimum available for crossing the handles.
  const min = scale.min + ((minimum - scale.min) % step);
  const max = minimum + spread - (spread % step);
  return min === scale.min && max === scale.max && step === scale.step ? scale : { min, max, step };
}

const boundsOnly = {};

export function rangeDraft(initial: RangeDraft, values: Endpoints<string>): RangeDraft | undefined {
  if (values[0] === initial.values[0] && values[1] === initial.values[1]) return;
  const { base, extra } = initial;
  // The base step applies to the stored minimum. The difference has its own step.
  const lower = validationError(base, values[0]);
  const upper = validationError(base, values[1], boundsOnly);
  const minimum = lower && endpointLabels[0] + ' · ' + lower;
  const maximum = upper && endpointLabels[1] + ' · ' + upper;
  const issue = minimum ?? maximum;
  if (issue) return { base, extra, values, error: issue, endpointErrors: [minimum, maximum] };
  const spread = String(BigInt(values[1]) - BigInt(values[0]));
  if (spread === initial.spread && BigInt(values[0]) === BigInt(initial.values[0])) return;
  const error = validationError(extra, spread);
  if (error) return { base, extra, values, error: 'Extra · ' + error };
  return { base, extra, values, spread };
}

/** Read a single game key so reactive consumers only track their own dependencies. */
export function nativeEdits(
  drafts: ReadonlyMap<string, ScalarEdit>,
  rangeBases: ReadonlyMap<string, string>,
): EditValues {
  return {
    get(key) {
      const owner = rangeBases.get(key);
      const draft = drafts.get(owner ?? key);
      if (typeof draft !== 'object') return draft;
      if (draft.spread === undefined) return;
      const value = owner ? draft.spread : draft.values[0];
      if (value !== initialValue(owner ? draft.extra : draft.base)) return value;
    },
  };
}
