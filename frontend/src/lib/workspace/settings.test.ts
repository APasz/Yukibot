import { expect, test } from 'vitest';
import { change, nativeEdits, ScalarDraft } from './settings-draft.svelte';
import {
  fieldScale,
  indexRangeBases,
  initialRange,
  moveEndpoint,
  pairRanges,
  rangeDraft,
  upperScale,
} from './ranges';
import {
  adjacentPreset,
  adjustedLabels,
  booleanChoice,
  defaultValue,
  dependencyNotices,
  displayValue,
  groupedSettings,
  nullSliderStop,
  numericScale,
  durationLabel,
  numericError,
  inactiveConditions,
  initialValue,
  linkedMaximums,
  restoredFields,
  sliderIndex,
  submittedValue,
  submittedValues,
  validationError,
  visibleSettings,
  type Field,
  type Condition,
  type Setting,
  type Settings,
  type Value,
} from './settings';

function changedSettings(items: Field[], edits: ReadonlyMap<string, unknown>, search: string) {
  return visibleSettings(items, {
    search,
    filter: 'changed',
    order: 'group',
    edited: (key) => edits.has(key),
    inactive: () => false,
    invalid: () => false,
  });
}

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

test('defaults retain raw IDs and never expose hidden values', () => {
  const item: Setting = {
    ...slider,
    type_name: 'str',
    uses_slider: false,
    default_text: 'Small',
    hints: { reference: { source: 'maps', strict: true } },
    default_input_value: '0.50',
    strict_choice: true,
    allows_text_input: false,
  };
  expect(defaultValue(item)).toBe('0.50');
  expect(displayValue(item, '0.50')).toBe('Small');
  expect(defaultValue({ ...item, default_input_value: 'missing' })).toBeUndefined();
  expect(defaultValue({ ...item, default_input_value: null })).toBeUndefined();
  expect(defaultValue({ ...item, value_is_hidden: true })).toBeUndefined();
});

test.each([
  { is_sensitive: false, value_is_hidden: true, label: 'Hidden' },
  { is_sensitive: true, value_is_hidden: true, label: 'Secret' },
  { is_sensitive: true, value_is_hidden: false, label: 'Secret' },
])('protects $label settings in the editor', ({ is_sensitive, value_is_hidden, label }) => {
  const item = { ...slider, is_sensitive, value_is_hidden, current_input_value: 'private' };
  expect(displayValue(item, 'private')).toBe(label);
  expect(initialValue(item)).toBe('');
  expect(defaultValue(item)).toBeUndefined();
});

test('reset uses the original numeric choice for a serialised default', () => {
  const item = { ...slider, default_input_value: '0.5' };
  expect(defaultValue(item)).toBe(initialValue(item));
  expect(defaultValue({ ...item, strict_choice: true, uses_slider: false })).toBe('0.50');
});

test('editable choices distinguish the node’s display label from a selected wire value', () => {
  const item: Setting = {
    ...slider,
    type_name: 'str',
    uses_slider: false,
    choices: [
      { label: 'normal', raw_value: 'custom' },
      { label: 'Standard', raw_value: 'normal' },
    ],
    current_input_value: 'normal',
    default_input_value: 'normal',
  };
  expect(initialValue(item)).toBe('custom');
  expect(submittedValue(item, 'Standard')).toBe('normal');
  expect(submittedValue(item, defaultValue(item)!)).toBe('normal');
  expect(submittedValues([item], new Map([[item.key, 'normal']]))).toEqual({ scale: 'normal' });
});

test('numeric scales follow adapter precision, exclusive bounds and missing limits', () => {
  expect(
    numericScale(
      { minimum: '0', maximum: '1', exclusive_minimum: true, step: '0.125', precision: 2 },
      false,
    ),
  ).toEqual({ min: 0.25, max: 1, step: 0.25 });
  expect(numericScale({ minimum: '1', step: '1.5' }, true)).toEqual({
    min: 3,
    max: undefined,
    step: 3,
  });
});

test('linked limits track custom counts while preserving saved and pending values', () => {
  const players: Setting = {
    ...slider,
    type_name: 'int',
    key: 'players',
    min_value: '1',
    current_input_value: '8 players',
    choices: [4, 8].map((n) => ({ raw_value: String(n), label: n + ' players' })),
  };
  const slots: Setting = {
    ...players,
    key: 'slots',
    hints: { max_value_key: players.key },
    min_value: '0',
    input_unit: 'slots',
    choices: [0, 1, 2, 3, 4, 8, 12].map((n) => ({ raw_value: String(n), label: n + ' slots' })),
    current_input_value: '12 slots',
    has_pending_value: true,
    loaded_input_value: '8 slots',
  };
  const settings = new Map([players, slots].map((item) => [item.key, item]));
  const edits = new Map<string, string>();
  const limited = () => linkedMaximums(settings, edits).get(slots.key);
  expect(limited()?.max_value).toBe('8');
  edits.set(players.key, '03');
  const capped = limited()!;
  expect(capped.choices.map((c) => c.raw_value)).toEqual(['0', '1', '2', '3']);
  expect(initialValue(capped)).toBe('12');
  expect(capped.loaded_input_value).toBe('8');
  expect(validationError(capped, '4')).toBe('Enter at most 3.');
  edits.set(players.key, '9');
  expect(limited()?.choices.at(-1)).toEqual({ raw_value: '9', label: '9 slots' });
  edits.set(players.key, '');
  expect(limited()).toBeUndefined();
  expect(slots.current_input_value).toBe('12 slots');
});

test('the named null stop is exactly one step before the minimum', () => {
  expect(nullSliderStop({ min: 0.3, max: 1, step: 0.1 })).toBe(0.2);
  expect(nullSliderStop({ min: -0.1, max: 1, step: 0.2 })).toBe(-0.3);
  expect(nullSliderStop({ min: 1, max: 65535, step: 1 })).toBe(0);
  expect(nullSliderStop({ min: 0, max: 1, step: 'any' })).toBeUndefined();
});

test('group and source are independent and an exact key outranks description matches', () => {
  const first = {
    ...slider,
    group_label: 'Spawns',
    source_label: 'Legacy',
    description: 'Other count',
  };
  const second = { ...first, key: 'count', label: 'Enemies', source_label: 'Overhaul' };
  const last = { ...first, key: 'difficulty', label: 'Difficulty', group_label: 'Gameplay' };
  const fields = [first, last, second];
  const groups = groupedSettings(fields, null);
  expect(groups.get('Spawns')).toEqual([first, second]);
  const rows = [...groups.values()].flat();
  const query = {
    filter: 'all',
    order: 'group',
    search: 'count',
    edited: () => false,
    inactive: () => false,
    invalid: (key: string) => key === 'difficulty',
  } as const;
  expect(visibleSettings(rows, query)).toEqual([second, first, last]);
  const prefix = { ...first, key: 'pool', label: 'Count limit' };
  const contains = { ...last, key: 'night', label: 'Enemy count' };
  expect(visibleSettings([first, contains, second, prefix, last], query)).toEqual([
    second,
    prefix,
    contains,
    first,
    last,
  ]);
  expect([...groupedSettings(fields, 'Overhaul')]).toEqual([['Spawns', [second]]]);
  const legacy = groupedSettings(fields, 'Legacy');
  expect([...legacy.keys()]).toEqual(['Spawns', 'Gameplay']);
  const spawns = legacy.get('Spawns')!;
  expect(spawns).toEqual([first]);
  expect(visibleSettings(spawns, { ...query, search: '' })).toBe(spawns);
  expect(visibleSettings(rows, { ...query, search: 'overhaul enemies' })).toEqual([second]);
  expect(visibleSettings(rows, { ...query, order: 'label' })).toEqual([last, second, first]);
  expect(visibleSettings(rows, { ...query, filter: 'errors' })).toEqual([last]);
});

test('stored reference IDs can outlive a choice and match another choice label', () => {
  const field: Setting = {
    ...slider,
    type_name: 'str',
    uses_slider: false,
    strict_choice: true,
    allows_text_input: false,
    hints: { reference: { source: 'maps', strict: true } },
  };
  expect(initialValue(field)).toBe('Small');
  expect(submittedValue(field, ' id ')).toBe(' id ');
  const suggestions = {
    ...field,
    allows_text_input: true,
    strict_choice: false,
    hints: { reference: { source: 'maps', strict: false } },
  };
  expect(submittedValue(suggestions, initialValue(suggestions))).toBe('Small');
  expect(validationError(suggestions, '  ')).toBe('Value required.');
});

test('a paired range is one searchable field and writes only changed native integers', () => {
  const extra: Setting = {
    ...slider,
    type_name: 'int',
    key: 'jitter',
    label: 'Extra delay',
    min_value: '0',
    max_value: '20',
    current_input_value: '10 h',
    choices: [{ label: '10 h', raw_value: '10' }],
    has_pending_value: true,
  };
  const base: Setting = {
    ...extra,
    key: 'delay',
    label: 'Delay',
    hints: { random_extra_key: extra.key },
    current_input_value: '5',
    max_value: null,
    has_pending_value: false,
  };
  const fields = [extra, base, slider];
  const rangeBases = indexRangeBases(fields);
  const editors = pairRanges(fields, new Map(fields.map((item) => [item.key, item])), rangeBases);
  expect(rangeBases.get(extra.key)).toBe(base.key);
  expect(editors.map((item) => item.key)).toEqual(['delay', 'scale']);
  expect(changedSettings(editors, new Map(), 'jitter')).toEqual([editors[0]]);
  const original = initialRange(base, extra);
  expect(fieldScale({ ...base, extra }).max).toBe(20);
  expect(fieldScale({ ...base, extra, max_value: '64' }).max).toBe(64);
  expect(original.values).toEqual(['5', '15']);
  const changes = (minimum: string, maximum: string) => {
    const draft = rangeDraft(original, [minimum, maximum])!;
    const edits = new Map([[base.key, new ScalarDraft(base, draft)]]);
    return submittedValues(fields, nativeEdits(edits, rangeBases));
  };
  expect(rangeDraft(original, ['5', '15'])).toBeUndefined();
  expect(rangeDraft(original, ['5', '015'])).toBeUndefined();
  expect(rangeDraft(original, ['bad', ''])?.endpointErrors).toEqual([
    'Minimum · Enter a whole number.',
    'Maximum · Value required.',
  ]);
  const stepped = initialRange({ ...base, hints: { ...base.hints, step: '5' } }, extra);
  expect(rangeDraft(stepped, ['5', '17'])?.spread).toBe('12');
  expect(rangeDraft(stepped, ['6', '17'])?.error).toContain('multiples');
  const bounded = initialRange(
    { ...stepped.base, max_value: '27' },
    { ...extra, hints: { step: '2' } },
  );
  expect(upperScale(bounded, { min: 0, max: 25, step: 5 })).toEqual({ min: 1, max: 25, step: 2 });
  expect(upperScale({ ...bounded, values: ['10', '20'] }, { min: 0, max: 25, step: 5 })).toEqual({
    min: 0,
    max: 26,
    step: 2,
  });
  expect(changes('5', '5')).toEqual({ jitter: '0' });
  expect(changes('8', '18')).toEqual({ delay: '8' });
  expect(changes('8', '15')).toEqual({ delay: '8', jitter: '7' });
  expect(changes('9007199254740992', '9007199254740993')).toEqual({
    delay: '9007199254740992',
    jitter: '1',
  });
  for (const invalid of ['', 'x', '1.5', '1e2', '26', '4']) {
    expect(rangeDraft(original, ['5', invalid])?.error).toBeTruthy();
    expect(changes('5', invalid)).toEqual({});
  }
});

test('crossed endpoints follow the active input without rounding or coercing blanks', () => {
  expect(moveEndpoint([0.5, 1.5], 0, 2.25)).toEqual([2.25, 2.25]);
  expect(moveEndpoint([0.5, 1.5], 1, -0.25)).toEqual([-0.25, -0.25]);
  expect(moveEndpoint(['5', '15'], 1, '')).toEqual(['5', '']);
  expect(moveEndpoint(['5', '15'], 1, '20')).toEqual(['5', '20']);
  expect(moveEndpoint(['9007199254740993', '9007199254740994'], 1, '9007199254740992')).toEqual([
    '9007199254740992',
    '9007199254740992',
  ]);
});

test('custom slider values stay off the stops without rounding', () => {
  expect(initialValue(slider)).toBe('0.50');
  expect(sliderIndex(slider, '0.5')).toBe(0);
  expect(sliderIndex(slider, '0.51')).toBe(-1);
  expect(validationError(slider, 'Infinity')).toBeDefined();
  expect(validationError(slider, '0.51')).toBeUndefined();
  expect(adjacentPreset(slider, '0.51', 'higher')).toBe('2.00');
  expect(adjacentPreset(slider, '0.51', 'lower')).toBe('0.50');
  expect(adjacentPreset(slider, '3', 'higher')).toBeUndefined();
  expect(adjacentPreset(slider, '3', 'lower')).toBe('2.00');
  expect(adjacentPreset(slider, '', 'lower')).toBeUndefined();
});

test('custom keyboard steps preserve large integers and the selected preset spelling', () => {
  const item = {
    ...slider,
    type_name: 'int' as const,
    choices: [
      { label: 'Low', raw_value: '9007199254740992' },
      { label: 'High', raw_value: '9007199254740994' },
    ],
  };
  expect(adjacentPreset(item, '9007199254740993', 'lower')).toBe('9007199254740992');
  expect(adjacentPreset(item, '9007199254740993', 'higher')).toBe('9007199254740994');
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
  expect(submittedValue(multiplier, ' -00 ')).toBe('0');
  expect(submittedValue(multiplier, '-1')).toBe('-1');
  expect(submittedValue({ ...multiplier, type_name: 'str' }, '-0')).toBe('-0');
  expect(displayValue(multiplier, '100')).toBe('100%');
  expect(displayValue(multiplier, '137')).toBe('137%');
  expect(
    displayValue({ ...multiplier, choices: [{ label: 'Double', raw_value: '200' }] }, '200'),
  ).toBe('200% · Double');
  expect(
    displayValue(
      {
        ...multiplier,
        hints: { special_values: { '-1': 'Use default' } },
        choices: [{ label: 'Use default', raw_value: '-1' }],
      },
      '-1',
    ),
  ).toBe('Use default');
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
  for (const text of ['0x10', '1e999', '-1e-999', '.', '-1.51', '2.51'])
    expect(validationError(decimal, text)).toBeDefined();
  for (const text of ['-1.5', '.125', '2.5', '1e-2', '0e-999'])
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

test('reactivating a field restores even a blank loaded value and leaves blocked drafts alone', () => {
  const field: Setting = {
    ...slider,
    key: 'name',
    type_name: 'str',
    choices: [],
    uses_slider: false,
    current_input_value: 'Other',
    loaded_input_value: '',
    has_pending_value: true,
  };
  const rule: Condition = {
    source: 'world',
    values: ['fresh'],
    targets: ['name'],
    reason: 'Fresh only',
    on_inactive: 'discard',
  };
  const original = new Map([[field.key, rule]]);
  const fields = [field];
  expect(restoredFields(fields, original, original)).toBe(fields);
  expect(restoredFields(fields, original, new Map())[0]?.current_input_value).toBe('');
  original.set(field.key, { ...rule, on_inactive: 'block' });
  expect(restoredFields(fields, original, new Map())[0]).toBe(field);
  expect(field.current_input_value).toBe('Other');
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
  const fields = [first, { ...other, key: 'independent', swap_group: 'other' }, other];
  const edits = new Map<string, ScalarDraft>();
  change(fields, edits, first, 'desert');
  expect(edits.get('b')?.value).toBe('forest');
  expect(edits.has('independent')).toBe(false);
  expect(changedSettings(fields, edits, 'jen')).toEqual([first]);
  change(fields, edits, other, 'desert');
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
  const fields = [password];
  const edits = new Map<string, ScalarDraft>();
  change(fields, edits, password, '');
  expect(edits.size).toBe(0);
  change(fields, edits, password, '', true);
  const draft = edits.get(password.key)!;
  expect(draft.value).toBe('');
  change(fields, edits, password, ' ');
  expect(edits.get(password.key)).toBe(draft);
  expect(draft.error).toBe('Use Clear on save to remove this value.');
  change(fields, edits, password, 'replacement');
  expect(draft.error).toBeUndefined();
  expect(draft.value).toBe('replacement');
  expect(submittedValue({ ...password, is_sensitive: true }, '  new password  ')).toBe(
    'new password',
  );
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
