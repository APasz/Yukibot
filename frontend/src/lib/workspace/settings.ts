import { byRelevance, groupRows } from './settings-list';
import type { ScalarEdit } from './ranges';
import type { components } from '../../generated/api';

type Schemas = components['schemas'];
type Hints = Schemas['SettingHints'];
type NumericHints = Hints &
  Pick<Schemas['SettingShape'], 'minimum' | 'maximum' | 'exclusive_minimum' | 'exclusive_maximum'>;

export type Settings = Schemas['AppSettings'];
export type Setting = Schemas['AppSetting'];
export type ScalarField = Setting & { extra?: Setting };
export type StructuredSetting = Schemas['StructuredSetting'];
export type Condition = Schemas['SettingCondition'];
export type Value = string | boolean;
export type EditValues = Pick<ReadonlyMap<string, Value>, 'get'>;
export type Field = ScalarField | StructuredSetting;
export type Dependency = { reason: string; label: string; show: () => void };
export type Filter = 'all' | 'changed' | 'editable' | 'restricted' | 'errors';
export type Order = 'group' | 'label' | 'source';

export const settingGroup = (item: Field) => item.group_label ?? 'General';
export const settingSource = (item: Field) => item.source_label ?? 'Base game';

export const timingLabels = {
  immediate: 'Live when running',
  restart: 'On restart',
  'new-world': 'New worlds only',
} satisfies Record<Schemas['ApplyTiming'], string>;

export function hintLabels(item: Field): string[] {
  const hints = 'shape' in item ? item.shape : item.hints;
  const labels: string[] = [];
  if ('type_name' in item) {
    if (item.min_value !== null) labels.push('Min · ' + item.min_value);
    if (item.max_value !== null) labels.push('Max · ' + item.max_value);
    if (item.extra?.max_value != null) labels.push('Max extra · ' + item.extra.max_value);
    if (item.max_length !== null) labels.push('Limit · ' + item.max_length + ' characters');
  }
  if (hints.step) labels.push('Step · ' + hints.step);
  if (hints.precision != null) labels.push('Decimal places · up to ' + hints.precision);
  for (const [raw, label] of Object.entries(hints.special_values ?? {}))
    labels.push(label + ' · ' + raw);
  return labels;
}

export function durationLabel(item: Setting, text: string): string | undefined {
  if (item.hints.editor !== 'duration' || item.type_name !== 'int' || !/^\d+$/.test(text)) return;
  const unit = item.input_unit === 'seconds' ? 1 : item.input_unit === 'minutes' ? 60 : 0;
  const seconds = Number(text) * unit;
  if (!Number.isSafeInteger(seconds) || seconds < 60 * unit || !unit) return;
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor(seconds / 60) % 60;
  const rest = seconds % 60;
  return [hours && hours + 'h', minutes && minutes + 'm', rest && rest + 's']
    .filter(Boolean)
    .join(' ');
}

function booleanValue(raw: string): boolean {
  switch (raw.toLowerCase()) {
    case 'true':
    case '1':
    case 'yes':
    case 'on':
      return true;
    case 'false':
    case '0':
    case 'no':
    case 'off':
      return false;
    default:
      throw new Error('Invalid boolean setting value.');
  }
}

export function booleanChoice(setting: Setting, value: boolean) {
  return setting.choices.find((choice) => booleanValue(choice.raw_value) === value);
}

function valueForLabel(setting: Setting, text: string): string {
  return setting.choices.find((item) => item.label === text)?.raw_value ?? text;
}

export function submittedValue(setting: Setting, value: Value): string {
  if (typeof value === 'boolean') return booleanChoice(setting, value)?.raw_value ?? String(value);
  if (setting.hints.reference) return value;
  const text = value.trim();
  // BigInt treats -0 as zero, but unsigned integer adapters require digits only.
  if (setting.type_name === 'int' && setting.min_value === '0' && /^-0+$/.test(text))
    return setting.choices.some((choice) => choice.raw_value === text) ? text : '0';
  if (!setting.allows_text_input || setting.uses_slider || !setting.choices.length) return text;
  // Match ChoiceSpec.normalise_input. A stored value takes priority over a colliding label.
  return setting.choices.some((choice) => choice.raw_value === text)
    ? text
    : valueForLabel(setting, text);
}

export function initialValue(setting: Setting, input = setting.current_input_value): Value {
  if (setting.value_is_hidden) return '';
  if (setting.hints.reference) return input;
  const raw = valueForLabel(setting, input);
  // Optional game booleans remain unset until the user explicitly picks a value.
  return setting.type_name === 'bool' && raw !== '' ? booleanValue(raw) : raw;
}

export function defaultValue(item: Setting): Value | undefined {
  const raw = item.default_input_value;
  if (raw == null || item.is_sensitive || item.value_is_hidden || !item.can_edit) return;
  // The node serialises numeric defaults independently of the preset's spelling.
  const numeric = item.type_name === 'int' || item.type_name === 'float';
  const choice = numeric && item.choices.length ? item.choices[sliderIndex(item, raw)] : undefined;
  const value = item.type_name === 'bool' ? booleanValue(raw) : (choice?.raw_value ?? raw);
  return validationError(item, value) ? undefined : value;
}

export function displayValue(item: Setting, value: Value) {
  if (item.is_sensitive || item.value_is_hidden) return 'Hidden';
  if (typeof value === 'boolean')
    return booleanChoice(item, value)?.label ?? (value ? 'Enabled' : 'Disabled');
  const choice = item.choices.find((option) => option.raw_value === value);
  if (choice && item.uses_slider && item.input_unit && !item.hints.special_values?.[value]) {
    const amount = withUnit(value, item.input_unit);
    return namedPreset(choice, item.input_unit) ? amount + ' · ' + choice.label : amount;
  }
  if (choice) return choice.label;
  if (!value) return item.allows_blank_input ? 'Blank' : 'Unset';
  return withUnit(value, item.input_unit);
}

export function withUnit(value: string, unit: string | null) {
  return unit ? value + (unit === '%' ? '' : ' ') + unit : value;
}

export function namedPreset({ label, raw_value }: Setting['choices'][number], unit: string | null) {
  return label !== raw_value && label !== withUnit(raw_value, unit);
}

export function integerValue(text: string) {
  return /^-?\d+$/.test(text) ? BigInt(text) : undefined;
}

function numericValue(setting: Setting, text: string): bigint | number | undefined {
  if (setting.type_name === 'int') return integerValue(text);
  if (!/^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(text)) return;
  const value = Number(text);
  return Number.isFinite(value) ? value : undefined;
}

export function sliderIndex(setting: Setting, input: string): number {
  const raw = input.trim();
  const value = numericValue(setting, raw);
  if (value === undefined) return -1;
  // Selecting a stop sends its exact spelling. Parse other stops only for custom numeric input.
  const exact = setting.choices.findIndex((item) => item.raw_value === raw);
  if (exact >= 0) return exact;
  return setting.choices.findIndex((item) => numericValue(setting, item.raw_value) === value);
}

export type PresetDirection = 'higher' | 'lower';

/** Enter the presets from a custom amount without rounding it or assuming a uniform step. */
export function adjacentPreset(setting: Setting, input: string, direction: PresetDirection) {
  const value = numericValue(setting, input.trim());
  if (value === undefined) return;
  let nearest: number | bigint | undefined;
  let result: string | undefined;
  for (const choice of setting.choices) {
    const stop = numericValue(setting, choice.raw_value);
    if (stop === undefined) throw new Error('Invalid numeric preset for ' + setting.label);
    const closer =
      direction === 'higher'
        ? stop > value && (nearest === undefined || stop < nearest)
        : stop < value && (nearest === undefined || stop > nearest);
    if (closer) {
      nearest = stop;
      result = choice.raw_value;
    }
  }
  return result;
}

export function validationError(
  setting: Setting,
  value: Value,
  hints = setting.hints,
): string | undefined {
  if (typeof value === 'boolean') return;
  const raw = submittedValue(setting, value);
  if (setting.value_is_hidden && setting.allows_blank_input && value && !raw)
    return 'Use Clear on save to remove this value.';
  if (!raw.trim()) return setting.allows_blank_input ? undefined : 'Value required.';
  if (setting.strict_choice) {
    const valid = setting.uses_slider
      ? sliderIndex(setting, raw) >= 0
      : setting.choices.some((item) => item.raw_value === raw);
    if (!valid) return 'Choose one of the available options.';
  }
  if (setting.max_length !== null && Array.from(raw).length > setting.max_length)
    return `Enter at most ${setting.max_length} characters.`;
  if (setting.type_name !== 'int' && setting.type_name !== 'float') return;
  const number = numericValue(setting, raw);
  if (number === undefined)
    return setting.type_name === 'int' ? 'Enter a whole number.' : 'Enter a finite number.';
  return numericError(number, hints, setting.min_value, setting.max_value);
}

/** Scale decimal coefficients to integers to avoid binary remainders such as 0.3 % 0.1. */
function decimal(text: string) {
  const [mantissa = '', exponent = '0'] = text.toLowerCase().split('e');
  const [whole = '', fraction = ''] = mantissa.split('.');
  return { coefficient: BigInt(whole + fraction), places: fraction.length - Number(exponent) };
}

function stepParts(amount: ReturnType<typeof decimal>, rawStep: string) {
  const step = decimal(rawStep);
  const places = Math.max(amount.places, step.places);
  const scaled = (part: ReturnType<typeof decimal>) =>
    part.coefficient * 10n ** BigInt(places - part.places);
  const increment = scaled(step);
  const value = scaled(amount);
  return { value, increment, places, remainder: value % increment };
}

function fromScaled(value: bigint, places: number) {
  return Number(value + 'e' + -places);
}

/** Reserve the stop before the minimum for a named null, without binary subtraction drift. */
export function nullSliderStop({ min, step }: NumericScale): number | undefined {
  if (min == null || !Number.isFinite(min) || step === 'any' || !Number.isFinite(step) || step <= 0)
    return;
  const { value, increment, places } = stepParts(decimal(String(min)), String(step));
  const stop = fromScaled(value - increment, places);
  return stop < min ? stop : undefined;
}

/** Smallest increment allowed by both multipleOf and decimal precision. */
function inputStep({ step, precision }: NumericHints): string | undefined {
  if (precision == null) return step ?? undefined;
  if (!step) return '1e-' + precision;
  const { coefficient, places } = decimal(step);
  if (places <= precision) return step;

  // Express both increments in the same decimal units and take their least common multiple.
  let divisor = coefficient;
  let remainder = 10n ** BigInt(places - precision);
  while (remainder) [divisor, remainder] = [remainder, divisor % remainder];
  return coefficient / divisor + 'e-' + precision;
}

/** HTML steps start at min. JSON Schema multipleOf always starts at zero. */
function alignedBound(
  shape: NumericHints,
  side: 'min' | 'max',
  step: string | undefined,
): number | undefined {
  const raw = side === 'min' ? shape.minimum : shape.maximum;
  if (raw == null) return;
  const exclusive = side === 'min' ? shape.exclusive_minimum : shape.exclusive_maximum;
  // A continuous open end has no legal first/last stop for the slider.
  if (!step || Number(step) === 0) return exclusive ? undefined : Number(raw);
  const { value, increment, places, remainder } = stepParts(decimal(raw), step);
  let bound = value - remainder;
  const atLimit = exclusive && remainder === 0n;
  if (side === 'min' && (remainder > 0n || atLimit)) bound += increment;
  if (side === 'max' && (remainder < 0n || atLimit)) bound -= increment;
  return fromScaled(bound, places);
}

/** The exact input and the slider share the same legal endpoints and increment. */
export function numericScale(hints: NumericHints, integer: boolean): NumericScale {
  const step = inputStep(integer ? { step: hints.step, precision: 0 } : hints);
  return {
    min: alignedBound(hints, 'min', step),
    max: alignedBound(hints, 'max', step),
    step: step ? Number(step) : 'any',
  };
}

export type NumericScale = {
  min: number | undefined;
  max: number | undefined;
  step: number | 'any';
};

export function numericError(
  value: number | bigint,
  hints: NumericHints,
  minimum = hints.minimum,
  maximum = hints.maximum,
): string | undefined {
  const parse = typeof value === 'bigint' ? BigInt : Number;
  if (hints.special_values && Object.keys(hints.special_values).some((raw) => parse(raw) === value))
    return;
  if (hints.exclusive_minimum && minimum != null && value <= parse(minimum))
    return 'Enter more than ' + minimum + '.';
  if (hints.exclusive_maximum && maximum != null && value >= parse(maximum))
    return 'Enter less than ' + maximum + '.';
  if (minimum != null && value < parse(minimum)) return 'Enter at least ' + minimum + '.';
  if (maximum != null && value > parse(maximum)) return 'Enter at most ' + maximum + '.';
  if (!hints.step && hints.precision == null) return;
  const amount = decimal(String(value));
  if (hints.precision != null && amount.places > hints.precision)
    return 'Use at most ' + hints.precision + ' decimal places.';
  if (hints.step && stepParts(amount, hints.step).remainder)
    return 'Use multiples of ' + hints.step + '.';
}

export function change(
  config: Settings,
  edits: Map<string, ScalarEdit>,
  setting: Setting,
  next: ScalarEdit | undefined,
  clear = false,
): void {
  if (!setting.can_edit) throw new Error(`${setting.label} is read-only.`);
  function set(field: Setting, value: ScalarEdit | undefined) {
    if (
      value === undefined ||
      (typeof value !== 'object' && value === initialValue(field) && !clear)
    )
      edits.delete(field.key);
    else edits.set(field.key, value);
  }
  if (setting.swap_group) {
    const previous = edits.get(setting.key) ?? initialValue(setting);
    const other = config.settings.find(
      (item) =>
        item.key !== setting.key &&
        item.swap_group === setting.swap_group &&
        (edits.get(item.key) ?? initialValue(item)) === next,
    );
    if (other) set(other, previous);
  }
  set(setting, next);
}

export function submittedValues(
  fields: readonly Setting[],
  edits: EditValues,
): Record<string, string> {
  const values: Record<string, string> = Object.create(null);
  for (const field of fields) {
    const input = edits.get(field.key);
    if (input !== undefined) values[field.key] = submittedValue(field, input);
  }
  return values;
}

function currentInput(item: Setting, edits: EditValues) {
  const value = edits.get(item.key);
  if (value === undefined) return String(initialValue(item));
  return typeof value === 'boolean' ? String(value) : submittedValue(item, value);
}

/** Resolve against the original choices so a removed stop still has its exact value. */
export function linkedMaximums(settings: ReadonlyMap<string, Setting>, edits: EditValues) {
  const limits = new Map<string, Setting>();
  for (const item of settings.values()) {
    const key = item.hints.max_value_key;
    if (!key) continue;
    const source = settings.get(key);
    if (!source) throw new Error('Unknown maximum source ' + key);
    const input = currentInput(source, edits);
    if (validationError(source, input)) continue;
    const maximum = BigInt(input);
    if (item.max_value != null && maximum >= BigInt(item.max_value)) continue;
    const raw = String(maximum);
    const choices = item.choices.filter((choice) => BigInt(choice.raw_value) <= maximum);
    if (
      item.uses_slider &&
      !item.strict_choice &&
      !choices.some((c) => BigInt(c.raw_value) === maximum)
    )
      choices.push({ raw_value: raw, label: withUnit(raw, item.input_unit) });
    limits.set(item.key, {
      ...item,
      max_value: raw,
      choices,
      current_input_value: String(initialValue(item)),
      loaded_input_value:
        item.loaded_input_value == null
          ? item.loaded_input_value
          : String(initialValue(item, item.loaded_input_value)),
    });
  }
  return limits;
}

/** Numeric preset spellings can differ from the canonical value sent by the adapter. */
function sameInput(item: Setting, left: string, right: string) {
  if (left === right) return true;
  if (item.type_name !== 'int' && item.type_name !== 'float') return false;
  const value = numericValue(item, left);
  return value !== undefined && value === numericValue(item, right);
}

export function inactiveConditions(
  conditions: readonly Condition[],
  settings: ReadonlyMap<string, Setting>,
  edits: EditValues,
) {
  const inactive = new Map<string, Condition>();
  for (const rule of conditions) {
    const source = settings.get(rule.source);
    if (!source) throw new Error('Unknown setting selector ' + rule.source);
    const input = currentInput(source, edits);
    if (!rule.values.some((value) => sameInput(source, input, value))) {
      for (const key of rule.targets) inactive.set(key, rule);
    }
  }
  return inactive;
}

/** An inactive field can be showing a value derived from a pending selector on the node. */
export function restoredFields(
  fields: Setting[],
  original: ReadonlyMap<string, Condition> | undefined,
  inactive: ReadonlyMap<string, Condition>,
): Setting[] {
  if (
    !original?.size ||
    [...original].every(([key, rule]) => rule.on_inactive !== 'discard' || inactive.has(key))
  )
    return fields;
  return fields.map((field) =>
    field.loaded_input_value != null &&
    original.get(field.key)?.on_inactive === 'discard' &&
    !inactive.has(field.key)
      ? { ...field, current_input_value: field.loaded_input_value }
      : field,
  );
}

export function discardEdits(
  keys: Iterable<string>,
  edits: Map<string, ScalarEdit>,
  nested: Map<string, StructuredSetting>,
) {
  for (const key of keys) {
    edits.delete(key);
    nested.delete(key);
  }
}

/** Preview forced values without turning them into independent edits. The node applies the rules. */
export function dependencyNotices(settings: ReadonlyMap<string, Setting>, edits: EditValues) {
  const notices: string[] = [];
  for (const source of settings.values()) {
    if (source.value_is_hidden || source.is_sensitive) continue;
    for (const rule of source.forced_states) {
      if (edits.get(source.key) === undefined && edits.get(rule.setting_key) === undefined)
        continue;
      if (!sameInput(source, currentInput(source, edits), rule.when_value)) continue;
      const target = settings.get(rule.setting_key);
      if (
        !target ||
        target.value_is_hidden ||
        target.is_sensitive ||
        sameInput(target, currentInput(target, edits), rule.value)
      )
        continue;
      const label =
        target.choices.find((choice) => choice.raw_value === rule.value)?.label ?? rule.value;
      notices.push(`${source.label} requires ${target.label}. Saving will set it to ${label}.`);
    }
  }
  return notices;
}

/** Compare the returned settings with the intended draft, including edits to dependent fields. */
export function adjustedLabels(
  previous: ReadonlyMap<string, Setting>,
  edits: EditValues,
  saved: readonly Setting[],
): string[] {
  const labels: string[] = [];
  for (const item of saved) {
    const before = previous.get(item.key);
    if (
      !before ||
      before.is_sensitive ||
      before.value_is_hidden ||
      item.is_sensitive ||
      item.value_is_hidden
    )
      continue;
    const edit = edits.get(item.key);
    if (edit === undefined && item.current_input_value === before.current_input_value) continue;
    const intended = submittedValue(before, edit ?? initialValue(before));
    const actual = submittedValue(item, initialValue(item));
    if (!sameInput(item, intended, actual)) labels.push(item.label);
  }
  return labels;
}

// Snapshots are immutable. A pool catalogue can contain thousands of enemy names.
const searchIndex = new WeakMap<Field, string>();

function searchableText(item: Field): string {
  const cached = searchIndex.get(item);
  if (cached !== undefined) return cached;
  const terms = [settingGroup(item), settingSource(item), item.label, item.key, item.description];
  if ('extra' in item && item.extra)
    terms.push(item.extra.label, item.extra.key, item.extra.description);
  if ('pools' in item) {
    for (const pool of item.pools) terms.push(pool.biome, pool.group, ...pool.enemies);
  }
  const text = terms.join(' ').toLowerCase();
  searchIndex.set(item, text);
  return text;
}

export function visibleSettings(
  fields: readonly Field[],
  options: {
    search: string;
    group: string | null;
    source: string | null;
    filter: Filter;
    order: Order;
    edited: (key: string) => boolean;
    inactive: (key: string) => boolean;
    invalid: (key: string) => boolean;
  },
) {
  const { group, source, filter, order } = options;
  const query = options.search.trim().toLowerCase();
  if (!query && group === null && source === null && filter === 'all' && order === 'group')
    return fields;
  const words = query.split(/\s+/);
  const results = fields.filter((item) => {
    if (group !== null && settingGroup(item) !== group) return false;
    if (source !== null && settingSource(item) !== source) return false;
    if (
      filter === 'changed' &&
      !options.edited(item.key) &&
      !('has_pending_value' in item && item.has_pending_value)
    )
      return false;
    if (filter === 'errors' && !options.invalid(item.key)) return false;
    if (filter === 'editable' && (!item.can_edit || options.inactive(item.key))) return false;
    if (filter === 'restricted' && item.can_edit) return false;
    if (!query) return true;
    const text = searchableText(item);
    return words.every((word) => text.includes(word));
  });
  if (query && order === 'group' && results.length > 1) return byRelevance(results, query);
  if (order === 'label') results.sort((a, b) => a.label.localeCompare(b.label));
  if (order === 'source') results.sort((a, b) => settingSource(a).localeCompare(settingSource(b)));
  return results;
}

export function groupedSettings(fields: readonly Field[]) {
  return groupRows(fields, settingGroup);
}
