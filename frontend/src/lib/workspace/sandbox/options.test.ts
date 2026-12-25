import { expect, it } from 'vitest';
import { settingsPage } from '../settings-list';
import { indexOptions, visibleOptions } from './options';

const base = {
  section: 'General',
  key: 'XPMultiplier',
  value_label: '100%',
  value_index: 3,
  default_label: '100%',
  default_index: 3,
};
const items = [
  base,
  { ...base, key: 'DayNightLength', value_index: 5 },
  {
    ...base,
    key: 'BloodMoonWarning',
    section: 'Blood Moon',
    value_label: 'Evening',
    default_label: 'Morning',
  },
  { ...base, key: 'BlockDamage', value_label: '200%', value_index: 6 },
];
const { groups, rows } = indexOptions(items);
const all = { group: null, filter: 'all', order: 'group', search: '' } as const;

it('groups in reply order and distinguishes changes in either index or label', () => {
  expect([...groups.keys()]).toEqual(['General', 'Blood Moon']);
  expect(rows.map((row) => row.label)).toEqual([
    'XP Multiplier',
    'Day Night Length',
    'Block Damage',
    'Blood Moon Warning',
  ]);
  expect(visibleOptions(rows, all)).toBe(rows);
  expect(visibleOptions(rows, { ...all, filter: 'default' })).toEqual([rows[0]]);
  expect(visibleOptions(rows, { ...all, group: 'General', filter: 'different' })).toEqual(
    rows.slice(1, 3),
  );
});

it('matches raw keys, spaced labels and both values without changing the source order', () => {
  for (const search of ['bloodmoonwarning', 'Warning evening', '  MORNING  blood ']) {
    expect(visibleOptions(rows, { ...all, search })).toEqual([rows[3]]);
  }
  expect(visibleOptions(rows, { ...all, order: 'different' })).toEqual([...rows.slice(1), rows[0]]);
  expect(visibleOptions(rows, { ...all, order: 'label' })[0]?.key).toBe('BlockDamage');
  expect(rows[0]?.key).toBe(base.key);
});

it('preserves repeated keys and clamps pages as the number of options changes', () => {
  const repeated = indexOptions(Array.from({ length: 9 }, () => base)).rows;
  expect(repeated[0]).not.toBe(repeated[1]);
  expect(settingsPage(repeated, 8, 4)).toEqual({ start: 8, limit: 8, rows: [repeated[8]] });
  expect(settingsPage(repeated, 'all', 1).rows).toBe(repeated);
  expect(settingsPage([], 8, 1).start).toBe(0);
});
