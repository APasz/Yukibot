import { describe, expect, it } from 'vitest';
import { filterUnits, groupBySystem, updateCategory, type Preferences, type Unit } from './model';

const units: Unit[] = [
  { code: 'us_cup', name: 'US cup', symbol: 'cup', system: 'us_customary' },
  { code: 'au_cup', name: 'Australian cup', symbol: 'cup', system: 'australian' },
  { code: 'us_tbsp', name: 'US tablespoon', symbol: 'tbsp', system: 'us_customary' },
];

describe('unit comparisons', () => {
  it('keeps the catalogue order within each system', () => {
    expect([...groupBySystem(units)]).toEqual([
      ['us_customary', [units[0], units[2]]],
      ['australian', [units[1]]],
    ]);
  });

  it('combines name or symbol search with system and pin filters', () => {
    expect(filterUnits(units, '  ', '', undefined)).toBe(units);
    expect(filterUnits(units, ' CUP ', 'australian', undefined)).toEqual([units[1]]);
    expect(filterUnits(units, 'Tbsp', '', undefined)).toEqual([units[2]]);
    expect(filterUnits(units, 'cup', '', ['us_cup', 'us_tbsp'])).toEqual([units[0]]);
    expect(filterUnits(units, '', '', [])).toEqual([]);
  });

  it('updates only the chosen preference, retaining hidden pins and the saved snapshot', () => {
    const initial: Preferences = { significant_figures: 4, categories: [] };
    const pinned = updateCategory(initial, 'volume', { pinned: ['au_cup', 'us_cup'] });
    const both = updateCategory(pinned, 'length', { source: 'km' });
    const changed = updateCategory(both, 'volume', { source: 'au_cup' });
    expect(initial.categories).toEqual([]);
    expect(pinned.categories).toEqual([
      { category: 'volume', source: null, pinned: ['au_cup', 'us_cup'] },
    ]);
    expect(changed).toEqual({
      significant_figures: 4,
      categories: [
        { category: 'volume', source: 'au_cup', pinned: ['au_cup', 'us_cup'] },
        { category: 'length', source: 'km', pinned: [] },
      ],
    });
  });
});
