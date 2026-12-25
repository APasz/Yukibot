import type { components } from '../../../generated/api';
import type { IconName } from '../../Icon.svelte';
import { groupRows } from '../settings-list';

type Schema = components['schemas'];
export type State = Schema['GenerationState'];
export type Form = Schema['GenerationForm'];
export type Revision = Schema['FactorioGenerationRevision'];
export type Preview = Schema['GenerationPreview'];
export type Source = Preview['source'];
export type Update = Schema['GenerationUpdate'];
export type Control = Schema['GenerationControl'];
export type Edit = Schema['GenerationControlEdit'];
export type Range = Schema['GenerationRange'];
export type NumberSpec = Schema['GenerationNumber'];
export type Category = Control['category'];
export type Section = Exclude<Category, 'cliffs'> | 'advanced';

export const sections = [
  { id: 'resources', label: 'Resources', icon: 'package' },
  { id: 'terrain', label: 'Terrain', icon: 'mountains' },
  { id: 'enemy', label: 'Enemy', icon: 'skull' },
  { id: 'advanced', label: 'Advanced', icon: 'settings' },
] as const satisfies readonly { id: Section; label: string; icon: IconName }[];

export const previewTitles = {
  repair: 'Repair world settings',
  exchange: 'Map exchange preview',
  'running-world': 'Sync from running world',
} satisfies Record<Source, string>;

export const files = [
  { key: 'map_gen_settings', name: 'map-gen-settings.json' },
  { key: 'map_settings', name: 'map-settings.json' },
] as const satisfies readonly { key: keyof Preview['before']; name: string }[];

export function unchanged(preview: Preview) {
  return files.every(({ key }) => preview.before[key] === preview.after[key]);
}

export function sameRevision(a: Revision, b: Revision) {
  return (
    a.map_gen_settings === b.map_gen_settings &&
    a.map_settings === b.map_settings &&
    a.map_settings_example === b.map_settings_example
  );
}

export function sectionOf(category: Category): Section {
  return category === 'cliffs' ? 'terrain' : category;
}

export function settingSection(group: string): Section {
  switch (group) {
    case 'Terrain':
      return 'terrain';
    case 'Enemy':
    case 'Expansion':
    case 'Evolution':
      return 'enemy';
    default:
      return 'advanced';
  }
}

export function onNauvis(key: string, spec: NumberSpec) {
  return key === 'starting_area' || spec.group === 'Terrain';
}

export function canReset(spec: NumberSpec) {
  return spec.reset === 'remove' || spec.default !== null;
}

export function numberError(spec: NumberSpec, value: number | null) {
  if (value === null)
    return canReset(spec) ? undefined : 'Enter a value. No installed default is available.';
  if (!Number.isFinite(value)) return 'Enter a number.';
  if (value < spec.minimum || value > spec.maximum)
    return 'Enter a value between ' + spec.minimum + ' and ' + spec.maximum + '.';
  if (spec.kind === 'integer' && !Number.isInteger(value)) return 'Enter a whole number.';
  if (spec.kind === 'minutes') {
    const ticks = value * 3600;
    if (Math.abs(ticks - Math.round(ticks)) > 1e-6)
      return 'Use whole Factorio ticks (3,600 per minute).';
  }
}

export function percent(value: number) {
  return Number((value * 100).toPrecision(15));
}

/** Leave partially typed numbers and explicit spellings of an implicit default intact. */
export function showNumber(value: number | null, implicit?: number | null) {
  return (input: HTMLInputElement) => {
    const current = readNumber(input);
    if (Object.is(current, value)) return;
    if (input.matches(':focus') && (current ?? implicit) === (value ?? implicit)) return;
    input.value = value !== null && Number.isFinite(value) ? String(value) : '';
  };
}

/** Invalid, partially typed input must never become a request to reset the field. */
export function readNumber(input: HTMLInputElement, divisor = 1): number | null {
  return input.value === '' && !input.validity.badInput ? null : input.valueAsNumber / divisor;
}

/** A suggested increment must not make exact values between steps invalid. */
export function stepNumber(
  event: KeyboardEvent & { currentTarget: HTMLInputElement },
  value: number | null,
  range: Range,
  maximum = range.maximum,
): number | undefined {
  const slider = event.currentTarget.type === 'range';
  const up = event.key === 'ArrowUp' || (slider && event.key === 'ArrowRight');
  const down = event.key === 'ArrowDown' || (slider && event.key === 'ArrowLeft');
  if (!up && !down) return;
  event.preventDefault();
  const base = value !== null && Number.isFinite(value) ? value : (range.default ?? 0);
  if ((up && base >= maximum) || (down && base <= range.minimum)) return;
  const next = Number((base + (up ? range.step : -range.step)).toPrecision(15));
  return Math.max(range.minimum, Math.min(maximum, next));
}

export function controlError(field: string, value: number | null) {
  if (value === null) return;
  if (!Number.isFinite(value)) return 'Enter a number.';
  if (value < 0) return 'Enter a non-negative value.';
  // Factorio accepts non-zero multipliers from the smallest subnormal to the largest float32.
  if (value !== 0 && (value < 2 ** -149 || value > 2 ** 128 - 2 ** 104))
    return 'Outside Factorio’s numeric range.';
  if (value === 0 && field !== 'richness') return 'Enter a positive value or disable the control.';
}

/** Keep the normal multiplier at the midpoint and reserve the upper half for larger values. */
export function sliderPosition(value: number, range: Range) {
  const middle = range.default ?? 1;
  if (!Number.isFinite(value)) return 50;
  return value <= middle
    ? Math.max(0, (50 * (value - range.minimum)) / (middle - range.minimum))
    : Math.min(100, 50 + (50 * Math.log(value / middle)) / Math.log(range.maximum / middle));
}

export function sliderValue(position: number, range: Range) {
  const middle = range.default ?? 1;
  const raw =
    position <= 50
      ? range.minimum + ((middle - range.minimum) * position) / 50
      : middle * (range.maximum / middle) ** ((position - 50) / 50);
  const snapped = Number((Math.round(raw / range.step) * range.step).toPrecision(12));
  return Math.max(range.minimum, Math.min(range.maximum, snapped));
}

export function numberLabel(
  key: string,
  spec: NumberSpec,
  value: number | null,
  expression?: string | null,
): string {
  if (expression != null) return expression;
  if (value === null) {
    if (key === 'seed') return 'Random';
    return spec.default === null
      ? 'Unset'
      : 'Default (' + numberLabel(key, spec, spec.default) + ')';
  }
  if (!Number.isFinite(value)) return 'Invalid';
  if ((key === 'width' || key === 'height') && value === 0) return 'Unlimited';
  return String(value) + (spec.kind === 'minutes' ? ' min' : '');
}

export function indexForm(form: Form) {
  const controls = Object.entries(form.controls);
  const planets = [
    ...new Set(controls.flatMap(([, row]) => (row.planet === null ? [] : [row.planet]))),
  ];
  const toggles = groupRows(Object.entries(form.toggles), ([, spec]) => spec.group);
  const numbers = groupRows(
    Object.entries(form.numbers).filter(([key]) => key !== 'seed'),
    ([, spec]) => spec.group,
  );
  const groups = [...new Set([...toggles.keys(), ...numbers.keys()])].map((name) => ({
    name,
    section: settingSection(name),
    numbers: numbers.get(name) ?? [],
    toggles: toggles.get(name) ?? [],
  }));
  // Group before pagination so cliffs stay in the same order at every page size.
  const categories = groupRows(controls, ([, row]) => row.category);
  return { controls: [...categories.values()].flat(), planets, groups };
}
