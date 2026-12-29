// @vitest-environment jsdom
import { beforeEach, expect, it } from 'vitest';
import { emptyEditor, loadEditor, saveEditor, storageKey } from './preferences';
import { newDrink } from './model';

const limits = {
  default_unit: 'AU',
  max_rows: 2,
  max_expression_length: 32,
  definitions: [
    { unit: 'AU', is_convertible: true },
    { unit: 'CH', is_convertible: true },
    { unit: 'BE', is_convertible: false },
  ],
};

beforeEach(() => localStorage.clear());

it('restores both drafts only for the owner and removes entries when disabled', () => {
  const editor = emptyEditor('AU', 'standard_drinks', true);
  const drink = newDrink('CH', 'beverage');
  drink.standard_drinks.amount = '1+2';
  drink.beverage.volume_millilitres = '2×375';
  editor.drafts.push(drink);
  editor.displayUnit = 'CH';
  editor.lastKind = 'beverage';
  editor.finalVolume = '750+100';
  saveEditor('42', editor, 'toggle');
  expect(loadEditor('42', limits)).toEqual(editor);
  expect(loadEditor('7', limits)).toEqual(emptyEditor('AU'));

  editor.remember = false;
  saveEditor('42', editor, 'toggle');
  expect(loadEditor('42', limits)).toEqual({ ...emptyEditor('AU', 'beverage'), displayUnit: 'CH' });
  expect(localStorage.getItem(storageKey('42'))).not.toContain('entries');
  expect(editor.drafts).toHaveLength(2);
});

it('prevents a stale tab from restoring deleted entries or erasing a new opt-in', () => {
  const stale = loadEditor('42', limits);
  const editor = emptyEditor('AU', 'standard_drinks', true);
  editor.finalVolume = '500';
  saveEditor('42', editor, 'toggle');
  stale.displayUnit = 'CH';
  expect(saveEditor('42', stale, 'edit')).toBe(false);
  expect(loadEditor('42', limits)).toEqual(editor);
  saveEditor('42', stale, 'toggle');
  expect(saveEditor('42', editor, 'edit')).toBe(false);
  expect(loadEditor('42', limits)).toEqual(stale);
});

it('checks stored units, discriminants and limits before restoring entries', () => {
  const editor = emptyEditor('AU', 'standard_drinks', true);
  const restore = (draft: unknown) => {
    localStorage.setItem(
      storageKey('42'),
      JSON.stringify({ ...editor, entries: { finalVolume: '', drafts: [draft] } }),
    );
    return loadEditor('42', limits);
  };
  const row = newDrink('AU');
  expect(() => restore({ ...row, kind: 'invalid' })).toThrow();
  expect(() => restore({ ...row, beverage: row.standard_drinks })).toThrow();
  expect(() => restore(newDrink('BE'))).toThrow();
  row.standard_drinks.amount = '1'.repeat(limits.max_expression_length + 1);
  expect(() => restore(row)).toThrow();
  saveEditor('42', editor, 'toggle');
  expect(() => loadEditor('42', { ...limits, max_rows: 0 })).toThrow();
});
