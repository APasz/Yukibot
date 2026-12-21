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
export type Filter = 'all' | 'changed' | 'editable' | 'restricted';

const timingLabels = {
  immediate: 'Live when running',
  restart: 'On restart',
  'new-world': 'New worlds only',
} satisfies Record<Schemas['ApplyTiming'], string>;

export function hintLabels(hints: Hints): string[] {
  const labels: string[] = [];
  if (hints.applies) labels.push(timingLabels[hints.applies]);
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

/** Only the node's input text and editable combos may contain display labels. */
function choiceValue(setting: Setting, text: string): string {
  return setting.choices.find((item) => item.label === text)?.raw_value ?? text;
}

export function submittedValue(setting: Setting, value: Value): string {
  if (typeof value === 'boolean') return booleanChoice(setting, value)?.raw_value ?? String(value);
  if (setting.hints.reference) return value;
  const text = value.trim();
  return setting.allows_text_input && !setting.uses_slider ? choiceValue(setting, text) : text;
}

export function initialValue(setting: Setting): Value {
  if (setting.value_is_hidden) return '';
  if (setting.hints.reference) return setting.current_input_value;
  const raw = choiceValue(setting, setting.current_input_value);
  // Optional game booleans remain unset until the user explicitly picks a value.
  return setting.type_name === 'bool' && raw !== '' ? booleanValue(raw) : raw;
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
  const value = numericValue(setting, input.trim());
  if (value === undefined) return -1;
  return setting.choices.findIndex((item) => numericValue(setting, item.raw_value) === value);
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

/** Smallest increment allowed by both multipleOf and decimal precision. */
export function inputStep({ step, precision }: NumericHints): string | undefined {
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
export function alignedBound(
  shape: NumericHints,
  side: 'min' | 'max',
  step: string | undefined,
): number | undefined {
  const raw = side === 'min' ? shape.minimum : shape.maximum;
  if (raw == null) return;
  const exclusive = side === 'min' ? shape.exclusive_minimum : shape.exclusive_maximum;
  if (!step || Number(step) === 0) return Number(raw);
  const { value, increment, places, remainder } = stepParts(decimal(raw), step);
  let bound = value - remainder;
  const atLimit = exclusive && remainder === 0n;
  if (side === 'min' && (remainder > 0n || atLimit)) bound += increment;
  if (side === 'max' && (remainder < 0n || atLimit)) bound -= increment;
  return Number(bound + 'e' + -places);
}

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
const searchIndex = new WeakMap<Setting | StructuredSetting, string>();

function searchableText(item: ScalarField | StructuredSetting, group: string): string {
  const cached = searchIndex.get(item);
  if (cached !== undefined) return cached;
  const terms = [group, item.label, item.key, item.description];
  if ('extra' in item && item.extra)
    terms.push(item.extra.label, item.extra.key, item.extra.description);
  if ('pools' in item) {
    for (const pool of item.pools) terms.push(pool.biome, pool.group, ...pool.enemies);
  }
  const text = terms.join(' ').toLowerCase();
  searchIndex.set(item, text);
  return text;
}

export function visibleGroups<T extends Setting | StructuredSetting>(
  settings: readonly T[],
  edits: Pick<ReadonlyMap<string, unknown>, 'has'>,
  search: string,
  group: string | null,
  filter: Filter,
  inactive?: ReadonlyMap<string, Condition>,
) {
  const words = search.trim().toLowerCase().split(/\s+/);
  const result = new Map<string, T[]>();
  for (const item of settings) {
    const name = item.group_label ?? 'General';
    if (group !== null && name !== group) continue;
    if (
      filter === 'changed' &&
      !edits.has(item.key) &&
      !('has_pending_value' in item && item.has_pending_value)
    )
      continue;
    if (filter === 'editable' && (!item.can_edit || inactive?.has(item.key))) continue;
    if (filter === 'restricted' && item.can_edit) continue;
    if (search) {
      const text = searchableText(item, name);
      if (!words.every((word) => text.includes(word))) continue;
    }
    const entries = result.get(name);
    if (entries) entries.push(item);
    else result.set(name, [item]);
  }
  return result;
}
