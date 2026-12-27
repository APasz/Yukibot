import { describe, expect, it } from 'vitest';
import { Draft } from './draft.svelte';
import {
  controlError,
  indexForm,
  numberError,
  percent,
  sameRevision,
  sliderPosition,
  sliderValue,
  type Form,
  type Revision,
} from './model';

const revision: Revision = {
  map_settings: 'original',
  map_gen_settings: 'map',
  map_settings_example: 'installed',
};
const range = { minimum: 0, maximum: 6, step: 0.05, default: 1 };
const control = {
  planet: 'Nauvis',
  category: 'resources',
  label: 'Coal',
  configured: true,
  enabled: true,
  values: { frequency: 1.25, size: null, richness: 1 },
} as const;
const form: Form = {
  missing_world_settings: ['pollution.ageing'],
  numbers: {
    seed: {
      group: 'Map',
      label: 'Seed',
      kind: 'integer',
      reset: 'remove',
      value: 123,
      minimum: 0,
      maximum: 4294967295,
      step: 1,
      default: null,
    },
    moisture: {
      group: 'Terrain',
      label: 'Moisture',
      kind: 'scale',
      reset: 'remove',
      value: null,
      expression: 'mod-noise',
      ...range,
    },
    'pollution.ageing': {
      group: 'Pollution',
      label: 'Absorption',
      kind: 'number',
      reset: 'installed',
      value: null,
      ...range,
    },
  },
  toggles: { pollution: { group: 'Pollution', label: 'Pollution', value: true } },
  elevation: 'mod-elevation',
  elevation_choices: { '': 'Normal', 'mod-elevation': 'Modded' },
  controls: {
    coal: control,
    lava: { ...control, planet: 'Vulcanus' },
    water: {
      ...control,
      category: 'terrain',
      planet: 'Gleba',
      enabled: false,
      values: { frequency: 0, size: 0 },
    },
    custom: { ...control, planet: null },
  },
  control_labels: {
    resources: { frequency: 'Frequency', size: 'Size', richness: 'Richness' },
    terrain: { frequency: 'Scale', size: 'Coverage' },
  },
  control_ranges: { frequency: { ...range, minimum: range.step }, size: range, richness: range },
};

it('indexes controls by section without splitting interleaved terrain and cliff rows', () => {
  const index = indexForm({
    ...form,
    controls: {
      ...form.controls,
      cliff: { ...control, category: 'cliffs' },
      trees: { ...control, category: 'terrain' },
    },
  });
  expect(index.rows.get('terrain')?.map(([key]) => key)).toEqual(['water', 'trees', 'cliff']);
  expect(index.rows.get('resources')?.map(([key]) => key)).toEqual(['coal', 'lava', 'custom']);
  expect([...index.planets]).toEqual(['Nauvis', 'Vulcanus', 'Gleba']);
  expect(index.groups.get('advanced')?.map(({ name }) => name)).toEqual(['Pollution']);
});

describe('Generation drafts', () => {
  it.each([0.082, 1 / Math.sqrt(2), Math.sqrt(2)])(
    'keeps the original multiplier %s when its displayed percentage is re-entered',
    (frequency) => {
      const coal = { ...control, values: { ...control.values, frequency } };
      const draft = new Draft({ ...form, controls: { coal } }, revision);
      draft.setValue('coal', 'size', 2);
      draft.setValue('coal', 'frequency', 1.5);
      draft.setValue('coal', 'frequency', percent(frequency) / 100);
      expect(draft.update().controls?.coal).toEqual({ values: { size: 2 } });
    },
  );
  it('sends only real changes, including explicit nulls and normal terrain', () => {
    const draft = new Draft(form, revision);
    draft.setValue('coal', 'size', 1);
    draft.setValue('coal', 'richness', 2);
    draft.setValue('coal', 'richness', 1);
    expect(draft.changes).toEqual([]);
    draft.setNumber('seed', null);
    draft.setToggle('pollution', false);
    expect(draft.dirtyPlanets.size).toBe(0);
    draft.setElevation('');
    draft.setNumber('moisture', null);
    expect(draft.update()).toEqual({
      revision,
      numbers: { seed: null, moisture: null },
      toggles: { pollution: false },
      elevation: '',
    });
    expect(draft.changes.find((c) => c.label === 'Moisture')?.before).toBe('mod-noise');
    expect([...draft.dirtyPlanets]).toEqual(['Nauvis']);
  });
  it('tracks changes across filters and pauses disabled values until re-enabled', () => {
    const draft = new Draft(form, revision);
    draft.setValue('lava', 'size', 2);
    draft.setValue('coal', 'size', 1.5);
    draft.setEnabled('lava', false);
    expect(draft.update().controls).toEqual({
      lava: { enabled: false },
      coal: { values: { size: 1.5 } },
    });
    expect([...draft.dirtyPlanets]).toEqual(['Vulcanus', 'Nauvis']);
    draft.setEnabled('lava', true);
    expect(draft.value('lava', 'size')).toBe(2);
    draft.resetControl('coal');
    expect(draft.update().controls?.coal).toEqual({ values: { frequency: null, richness: null } });
    draft.setValue('lava', 'size', null);
    expect([...draft.dirtyPlanets]).toEqual(['Nauvis']);
  });
  it('repairs legacy zero frequency controls and supports custom and oversized values', () => {
    const draft = new Draft(form, revision);
    draft.setEnabled('water', true);
    expect(draft.value('water', 'frequency')).toBeNull();
    draft.setValue('custom', 'size', 17);
    expect(draft.update().controls).toEqual({
      water: { enabled: true },
      custom: { values: { size: 17 } },
    });
    draft.setValue('custom', 'frequency', 0);
    expect(() => draft.update()).toThrow();
    draft.setValue('custom', 'frequency', 0.01);
    expect(draft.error).toBeUndefined();
  });
  it('keeps edits after repair, removes resolved differences and uses the returned revision', () => {
    const draft = new Draft(form, revision);
    draft.setNumber('pollution.ageing', null);
    expect(draft.update().numbers).toEqual({ 'pollution.ageing': null });
    expect(draft.changes[0]).toMatchObject({ before: 'Missing', after: 'Default (1)' });
    draft.setNumber('seed', 321);
    draft.setValue('lava', 'frequency', 2);
    const updated = { ...revision, map_settings: 'repaired' };
    const repaired = draft.repaired(
      {
        ...form,
        missing_world_settings: [],
        numbers: {
          ...form.numbers,
          'pollution.ageing': { ...form.numbers['pollution.ageing']!, value: 1 },
        },
      },
      updated,
    );
    expect(repaired.update()).toEqual({
      revision: updated,
      numbers: { seed: 321 },
      controls: { lava: { values: { frequency: 2 } } },
    });
    expect(sameRevision(updated, revision)).toBe(false);
    expect(sameRevision(updated, { ...updated, map_settings_example: null })).toBe(false);
  });
  it('rejects invalid edits, unavailable resets and fractional ticks', () => {
    const draft = new Draft(form, revision);
    draft.setNumber('seed', NaN);
    expect(() => draft.update()).toThrow();
    const minutes = {
      ...range,
      kind: 'minutes',
      reset: 'installed',
      group: 'Expansion',
      label: 'Cooldown',
      default: null,
    } as const;
    expect(numberError(minutes, null)).toBeTruthy();
    expect(numberError(minutes, 1 / 3600)).toBeUndefined();
    expect(numberError(minutes, 1 / 7200)).toBeTruthy();
  });
  it('checks limits before rounding to a Factorio float', () => {
    expect(controlError('size', 1e-45)).toBeTruthy();
    expect(controlError('size', 2 ** -149)).toBeUndefined();
    expect(controlError('size', 3.4028235e38)).toBeTruthy();
    expect(controlError('size', 3.4028234e38)).toBeUndefined();
  });
  it.each([0, range.step])('round trips every slider stop from %s to the maximum', (minimum) => {
    const bounds = { ...range, minimum };
    expect(sliderPosition(minimum, bounds)).toBe(0);
    expect(sliderPosition(bounds.default, bounds)).toBe(50);
    expect(sliderPosition(bounds.maximum, bounds)).toBe(100);
    const stepsPerUnit = 1 / bounds.step;
    for (let step = minimum * stepsPerUnit; step <= bounds.maximum * stepsPerUnit; step++) {
      const value = step / stepsPerUnit;
      expect(sliderValue(sliderPosition(value, bounds), bounds)).toBe(value);
    }
  });
});
