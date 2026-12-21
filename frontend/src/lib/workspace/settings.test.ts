import { expect, test } from 'vitest';
import {
  adjustedLabels,
  booleanChoice,
  change,
  dependencyNotices,
  durationLabel,
  numericError,
  inactiveConditions,
  initialValue,
  sliderIndex,
  submittedValue,
  validationError,
  visibleGroups,
  type Setting,
  type Settings,
  type Value,
} from './settings';

const slider: Setting = {
  hints: {},
  key: 'scale',
  label: 'Scale',
  type_name: 'float',
  description: 'Size multiplier',
  current_input_value: 'Small',
  default_text: 'Small',
  can_edit: true,
  permission_level: 'User',
  choices: [
    { label: 'Small', raw_value: '0.50' },
    { label: 'Large', raw_value: '2.00' },
  ],
  uses_slider: true,
  strict_choice: false,
  allows_text_input: true,
  min_value: null,
  max_value: null,
  max_length: null,
  is_sensitive: false,
  allows_blank_input: false,
  paragraph: false,
  can_reveal_hidden_text: false,
  value_is_hidden: false,
  has_pending_value: false,
  group_id: null,
  group_label: null,
  input_unit: null,
  forced_states: [],
  recent_inputs: [],
};

test('custom slider values stay off the stops without rounding', () => {
  expect(initialValue(slider)).toBe('0.50');
  expect(sliderIndex(slider, '0.5')).toBe(0);
  expect(sliderIndex(slider, '0.51')).toBe(-1);
  expect(validationError(slider, 'Infinity')).toBeDefined();
  expect(validationError(slider, '0.51')).toBeUndefined();
});

test('integer stops are ordered presets, not limits or rounded approximations', () => {
  const multiplier: Setting = {
    ...slider,
    type_name: 'int',
    min_value: '0',
    input_unit: '%',
    current_input_value: '100%',
    choices: [
      { label: '100%', raw_value: '100' },
      { label: '300%', raw_value: '300' },
    ],
  };
  expect(initialValue(multiplier)).toBe('100');
  for (const value of ['137', '1000']) {
    expect(sliderIndex(multiplier, value)).toBe(-1);
    expect(submittedValue(multiplier, value)).toBe(value);
    expect(validationError(multiplier, value)).toBeUndefined();
  }
  expect(validationError(multiplier, '-1')).toBeDefined();
  expect(
    validationError({ ...multiplier, strict_choice: true, allows_text_input: false }, '137'),
  ).toBeDefined();
  expect(validationError({ ...multiplier, max_value: '300' }, '301')).toBeDefined();
  expect(sliderIndex(multiplier, '1e2')).toBe(-1);
  const huge = {
    ...multiplier,
    max_value: '9007199254740992',
    choices: [{ label: 'Max', raw_value: '9007199254740992' }],
  };
  expect(sliderIndex(huge, '9007199254740993')).toBe(-1);
  expect(validationError(huge, '9007199254740993')).toBeDefined();
});

test('raw boolean, strict and editable choices keep their own wire values', () => {
  const visibility: Setting = {
    ...slider,
    uses_slider: false,
    type_name: 'bool',
    current_input_value: 'Public',
    strict_choice: true,
    allows_text_input: false,
    choices: [
      { label: 'Private', raw_value: 'false' },
      { label: 'Public', raw_value: 'true' },
    ],
  };
  expect(initialValue(visibility)).toBe(true);
  const optional = { ...visibility, current_input_value: '' };
  expect(initialValue(optional)).toBe('');
  expect(submittedValue(optional, false)).toBe('false');
  expect(booleanChoice(visibility, false)?.label).toBe('Private');
  expect(submittedValue(visibility, true)).toBe('true');
  const listing: Setting = {
    ...visibility,
    type_name: 'int',
    choices: [{ label: 'Public', raw_value: '2' }],
  };
  expect(initialValue(listing)).toBe('2');
  expect(validationError(listing, '3')).toBeDefined();
  const limit = {
    ...listing,
    strict_choice: false,
    allows_text_input: true,
    choices: [{ label: 'Unlimited', raw_value: '-1' }],
  };
  expect(submittedValue(limit, 'Unlimited')).toBe('-1');
  expect(submittedValue(limit, '7')).toBe('7');
});

test('numeric and text checks agree with the node on precision, bounds and Unicode', () => {
  const decimal = { ...slider, min_value: '-1.5', max_value: '2.5' };
  for (const text of ['0x10', '1e999', '.', '-1.51', '2.51'])
    expect(validationError(decimal, text)).toBeDefined();
  for (const text of ['-1.5', '.125', '2.5', '1e-2'])
    expect(validationError(decimal, text)).toBeUndefined();
  const message: Setting = {
    ...slider,
    uses_slider: false,
    type_name: 'str',
    choices: [],
    max_length: 2,
  };
  expect(validationError(message, '🌱🌱')).toBeUndefined();
  expect(validationError(message, '🌱🌱🌱')).toBeDefined();
  expect(validationError(message, ' ')).toBeDefined();
});

test('forced-state notices use canonical values and omit confidential fields', () => {
  const choices = [
    { label: 'On', raw_value: 'true' },
    { label: 'Off', raw_value: 'false' },
  ];
  const source: Setting = {
    ...slider,
    key: 'map',
    label: 'Map',
    uses_slider: false,
    type_name: 'bool',
    choices,
    current_input_value: 'Off',
    forced_states: [{ when_value: 'true', setting_key: 'web', value: 'true' }],
  };
  const target = { ...source, key: 'web', label: 'Web', forced_states: [] };
  const settings = new Map([
    [source.key, source],
    [target.key, target],
  ]);
  const edits = new Map([['map', true]]);
  expect(dependencyNotices(settings, edits)).toEqual([
    'Map requires Web. Saving will set it to On.',
  ]);
  settings.set(target.key, { ...target, is_sensitive: true });
  expect(dependencyNotices(settings, edits)).toEqual([]);
  expect(edits.size).toBe(1);
});

test('save feedback reports related changes without reporting formatting differences or secrets', () => {
  const dashboard: Setting = {
    ...slider,
    key: 'dashboard',
    label: 'Dashboard',
    uses_slider: false,
    type_name: 'bool',
    choices: [],
    current_input_value: 'false',
  };
  const secret = { ...slider, key: 'token', is_sensitive: true };
  const before = new Map([slider, dashboard, secret].map((item) => [item.key, item]));
  expect(
    adjustedLabels(before, new Map([[slider.key, '2.0']]), [
      { ...slider, current_input_value: 'Large' },
      { ...dashboard, current_input_value: 'true' },
      { ...secret, current_input_value: 'private' },
    ]),
  ).toEqual(['Dashboard']);
});

test('conditions use canonical values even when the selector shows a label', () => {
  const selector: Setting = {
    ...slider,
    type_name: 'str',
    uses_slider: false,
    strict_choice: true,
    allows_text_input: false,
    choices: [
      { label: 'Fresh World', raw_value: 'fresh' },
      { label: 'Latest Save', raw_value: 'latest' },
    ],
    current_input_value: 'Latest Save',
  };
  const conditions: Settings['conditions'] = [
    {
      source: selector.key,
      values: ['fresh'],
      targets: ['name', 'size'],
      reason: 'Choose Fresh World.',
      on_inactive: 'discard',
    },
  ];
  const fields = new Map([[selector.key, selector]]);
  const edits = new Map<string, Value>();
  expect([...inactiveConditions(conditions, fields, edits).keys()]).toEqual(['name', 'size']);
  edits.set(selector.key, 'fresh');
  expect(inactiveConditions(conditions, fields, edits).size).toBe(0);
});

test('numeric selectors match canonical values without rounding or equating invalid inputs', () => {
  const conditions: Settings['conditions'] = [
    {
      source: 'scale',
      values: ['0.5'],
      targets: ['mode'],
      reason: 'Choose Small.',
      on_inactive: 'discard',
    },
  ];
  const settings = new Map([[slider.key, slider]]);
  const edits = new Map<string, Value>();
  const inactive = () => inactiveConditions(conditions, settings, edits).has('mode');
  expect(inactive()).toBe(false);
  edits.set('scale', '5e-1');
  expect(inactive()).toBe(false);
  edits.set('scale', '0.50001');
  expect(inactive()).toBe(true);
  edits.set('scale', '');
  expect(inactive()).toBe(true);
});

test('trader selections swap even when the other trader is filtered out', () => {
  const trader = {
    ...slider,
    swap_group: 'traders',
    uses_slider: false,
    strict_choice: true,
    allows_text_input: false,
    type_name: 'str' as const,
    choices: [
      { label: 'Forest', raw_value: 'forest' },
      { label: 'Desert', raw_value: 'desert' },
    ],
  };
  const first = { ...trader, key: 'a', label: 'Jen', current_input_value: 'Forest' };
  const other = { ...trader, key: 'b', label: 'Bob', current_input_value: 'Desert' };
  const config: Settings = {
    settings: [first, { ...other, key: 'independent', swap_group: 'other' }, other],
    conditions: [],
    revision: 'test',
    structured: null,
    can_save: true,
    can_reload: true,
    pending_change_count: 0,
  };
  const edits = new Map<string, Value>();
  change(config, edits, first, 'desert');
  expect(edits.get('b')).toBe('forest');
  expect(edits.has('independent')).toBe(false);
  expect(visibleGroups(config.settings, edits, 'jen', null, 'changed').get('General')).toEqual([
    first,
  ]);
  change(config, edits, other, 'desert');
  expect(edits.size).toBe(0);
});

test('a blank masked field only clears a saved value on explicit request', () => {
  const password: Setting = {
    ...slider,
    type_name: 'str',
    choices: [],
    uses_slider: false,
    value_is_hidden: true,
    current_input_value: '',
    allows_blank_input: true,
  };
  const config: Settings = {
    settings: [password],
    conditions: [],
    revision: 'test',
    structured: null,
    can_save: true,
    can_reload: true,
    pending_change_count: 0,
  };
  const edits = new Map<string, Value>();
  change(config, edits, password, '');
  expect(edits.size).toBe(0);
  change(config, edits, password, '', true);
  expect(edits.get(password.key)).toBe('');
});

test('numeric constraints support exact decimal steps, precision and out-of-range presets', () => {
  const hints = { step: '0.05', precision: 2, special_values: { '-1': 'Unlimited' } };
  const field = { ...slider, hints, min_value: '0' };
  for (const text of ['0.30', '3e-1', '0', '-1', '1.25'])
    expect(validationError(field, text)).toBeUndefined();
  expect(validationError(field, '0.31')).toContain('multiples');
  expect(validationError(field, '0.301')).toContain('decimal places');
  expect(validationError(field, '-2')).toContain('at least');
  expect(numericError(1e-7, { step: '5e-8' })).toBeUndefined();
  expect(numericError(1e-7, { precision: 6 })).toContain('decimal places');
  expect(numericError(9007199254740993n, { step: '2' })).toContain('multiples');
});

test('duration hints retain exact input and unknown editors use the normal control', () => {
  const field: Setting = {
    ...slider,
    type_name: 'int',
    hints: { editor: 'duration' },
    input_unit: 'minutes',
  };
  expect(durationLabel(field, '90')).toBe('1h 30m');
  expect(durationLabel({ ...field, input_unit: 'seconds' }, '90')).toBe('1m 30s');
  expect(durationLabel(field, '-1')).toBeUndefined();
  expect(durationLabel({ ...field, hints: { editor: 'unknown' } }, '90')).toBeUndefined();
});
