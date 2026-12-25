import { SvelteMap } from 'svelte/reactivity';
import {
  controlError,
  indexForm,
  numberError,
  numberLabel,
  onNauvis,
  percent,
  type Control,
  type Edit,
  type Form,
  type Revision,
  type Update,
} from './model';

export interface Change {
  label: string;
  before: string;
  after: string;
  planet?: string | null;
  error?: string;
}

const toggleLabel = (value: boolean) => (value ? 'On' : 'Off');
const multiplier = (value: number | null) =>
  value === null ? 'Default' : Number.isFinite(value) ? percent(value) + '%' : 'Invalid';

function initialValue(control: Control, field: string) {
  const value = control.values[field] ?? null;
  // On re-enable the node clears legacy zeroes, including a zero frequency.
  return !control.enabled && value === 0 ? null : value;
}

/** Store only edits. An explicit null resets a field, while omission preserves its raw file text. */
export class Draft {
  readonly index;
  readonly numbers = new SvelteMap<string, number | null>();
  readonly toggles = new SvelteMap<string, boolean>();
  readonly controls = new SvelteMap<string, Edit>();
  private readonly paused = new Map<string, Edit>();
  elevation = $state<string>();

  constructor(
    readonly form: Form,
    readonly revision: Revision,
  ) {
    this.index = indexForm(form);
  }

  number(key: string) {
    return this.numbers.has(key) ? this.numbers.get(key)! : (this.form.numbers[key]!.value ?? null);
  }

  setNumber(key: string, value: number | null) {
    const spec = this.form.numbers[key]!;
    const effective = value === null && spec.reset === 'installed' ? spec.default : value;
    if (spec.expression == null && (spec.value ?? null) === effective) this.numbers.delete(key);
    else this.numbers.set(key, value);
  }

  setToggle(key: string, value: boolean) {
    if (this.form.toggles[key]!.value === value) this.toggles.delete(key);
    else this.toggles.set(key, value);
  }

  setElevation(value: string) {
    this.elevation = this.form.elevation === value ? undefined : value;
  }

  enabled(key: string) {
    return this.controls.get(key)?.enabled ?? this.form.controls[key]!.enabled;
  }

  value(key: string, field: string) {
    const values = this.controls.get(key)?.values;
    if (values && Object.hasOwn(values, field)) return values[field]!;
    const row = this.form.controls[key]!;
    return this.enabled(key) ? initialValue(row, field) : (row.values[field] ?? null);
  }

  setEnabled(key: string, enabled: boolean) {
    if (this.enabled(key) === enabled) return;
    // A disabled control cannot send values. Keep them locally if the user toggles it back.
    const current = this.controls.get(key);
    if (!enabled && current?.values) this.paused.set(key, current);
    const resume = this.paused.get(key);
    if (enabled && resume) {
      this.controls.set(key, resume);
      this.paused.delete(key);
      return;
    }
    if (enabled === this.form.controls[key]!.enabled) this.controls.delete(key);
    else this.controls.set(key, { enabled });
  }

  setValue(key: string, field: string, value: number | null) {
    if (!this.enabled(key)) throw new Error('Enable the control before editing it.');
    const control = this.form.controls[key]!;
    const saved = initialValue(control, field);
    // Percent conversion can lose precision, especially for named sizes such as "big" (√2).
    const original = saved ?? this.form.control_ranges[field]!.default;
    if (original !== null && value !== null && percent(value) === percent(original)) value = saved;
    if (Object.is(value, this.value(key, field))) return;
    const values = { ...this.controls.get(key)?.values };
    if (value === saved) delete values[field];
    else values[field] = value;
    this.setValues(key, values);
  }

  private setValues(key: string, values: NonNullable<Edit['values']>) {
    const enabled = this.form.controls[key]!.enabled;
    const changed = Object.keys(values).length > 0;
    if (!changed && enabled) this.controls.delete(key);
    else
      this.controls.set(key, {
        ...(enabled ? {} : { enabled: true }),
        ...(changed ? { values } : {}),
      });
  }

  resetControl(key: string) {
    this.paused.delete(key);
    const row = this.form.controls[key]!;
    const fields = Object.keys(row.values).filter((field) => initialValue(row, field) !== null);
    this.setValues(key, Object.fromEntries(fields.map((field) => [field, null])));
  }

  changes = $derived.by(() => {
    const changes: Change[] = [];
    for (const [key, value] of this.numbers) {
      const spec = this.form.numbers[key]!;
      changes.push({
        label: spec.label,
        before: this.form.missing_world_settings.includes(key)
          ? 'Missing'
          : numberLabel(key, spec, spec.value ?? null, spec.expression),
        after: numberLabel(key, spec, value),
        error: numberError(spec, value),
        planet: onNauvis(key, spec) ? 'Nauvis' : undefined,
      });
    }
    for (const [key, value] of this.toggles) {
      const spec = this.form.toggles[key]!;
      changes.push({
        label: spec.label,
        before: this.form.missing_world_settings.includes(key)
          ? 'Missing'
          : toggleLabel(spec.value),
        after: toggleLabel(value),
      });
    }
    if (this.elevation !== undefined) {
      const choices = this.form.elevation_choices;
      changes.push({
        label: 'Elevation',
        before: choices[this.form.elevation]!,
        after: choices[this.elevation]!,
        planet: 'Nauvis',
      });
    }
    for (const [key, edit] of this.controls) {
      const row = this.form.controls[key]!;
      const { planet, label } = row;
      if (edit.enabled != null)
        changes.push({
          label,
          planet,
          before: toggleLabel(row.enabled),
          after: toggleLabel(edit.enabled),
        });
      for (const [field, value] of Object.entries(edit.values ?? {})) {
        changes.push({
          label: label + ' · ' + this.form.control_labels[row.category]![field],
          planet,
          before: multiplier(row.values[field] ?? null),
          after: multiplier(value),
          error: controlError(field, value),
        });
      }
    }
    return changes;
  });

  dirtyPlanets = $derived.by(() => {
    const names = new Set<string | null>();
    for (const { planet } of this.changes) if (planet !== undefined) names.add(planet);
    return names;
  });

  error = $derived(this.changes.find((change) => change.error));

  update(): Update {
    if (this.error || !this.changes.length) throw new Error('Expected valid changes.');
    return {
      revision: this.revision,
      ...(this.elevation === undefined ? {} : { elevation: this.elevation }),
      ...(this.numbers.size ? { numbers: Object.fromEntries(this.numbers) } : {}),
      ...(this.toggles.size ? { toggles: Object.fromEntries(this.toggles) } : {}),
      ...(this.controls.size ? { controls: Object.fromEntries(this.controls) } : {}),
    };
  }

  /** Repair only fills missing world settings. Recompare edits against the returned defaults. */
  repaired(form: Form, revision: Revision) {
    const next = new Draft(form, revision);
    for (const [key, value] of this.numbers) next.setNumber(key, value);
    for (const [key, value] of this.toggles) next.setToggle(key, value);
    if (this.elevation !== undefined) next.setElevation(this.elevation);
    for (const [key, edit] of this.controls) next.controls.set(key, edit);
    for (const [key, edit] of this.paused) next.paused.set(key, edit);
    return next;
  }
}
