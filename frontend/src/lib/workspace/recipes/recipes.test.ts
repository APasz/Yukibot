import { describe, expect, it } from 'vitest';
import { autoGrid, filtered, indexRegistry, layout } from './inventory';
import {
  capacity,
  draftFor,
  fingerprint,
  groups,
  matchEntry,
  mutation,
  normalize,
  parseCell,
  place,
  problem,
  setKind,
  validId,
  type Recipe,
} from './model';

const iron = parseCell('minecraft:iron_ingot');
const tag = parseCell('#forge:ingots/iron');
const output = { item: 'custom:plate', count: 2 };

describe('recipe drafts', () => {
  it('only follows an unambiguous managed ID after a book revision changes', () => {
    const entry: Recipe = { kind: 'stonecutting', ingredient: { ...iron, count: 1 }, output };
    const saved = { ...entry, id: 'yukibot:alex/plate' };
    expect(matchEntry([entry, saved], saved.id)).toBe(1);
    expect(matchEntry([saved, saved], saved.id)).toBeNull();
    expect(matchEntry([entry], saved.id)).toBeNull();
    expect(matchEntry([entry], null)).toBeNull();
    const draft = draftFor(entry);
    const before = fingerprint(draft);
    setKind(draft, 'shaped');
    setKind(draft, 'stonecutting');
    expect(fingerprint(draft)).toBe(before);
  });
  it('groups shapeless slots by kind and ID without submitting a managed ID', () => {
    const draft = draftFor({
      kind: 'shapeless',
      id: 'yukibot:alex/plate',
      output,
      ingredients: [{ ...iron, count: 2 }],
    });
    place(draft, null, { ...iron, kind: 'tag' });
    expect(groups(draft.cells).map((row) => row.slots)).toEqual([[0, 1], [2]]);
    expect(mutation(draft)).toEqual({
      kind: 'shapeless',
      output,
      ingredients: [
        { ...iron, count: 2 },
        { ...iron, kind: 'tag', count: 1 },
      ],
    });
    draft.cells.fill(iron);
    expect(() => place(draft, null, tag)).toThrow(/full/);
    place(draft, capacity - 1, tag);
    expect(draft.cells.at(-1)).toEqual(tag);
    expect(() => place(draft, 'output', tag)).toThrow(/item/);
  });
  it('trims only empty borders and maps repeated shaped symbols to one key', () => {
    const draft = draftFor();
    draft.output = output.item;
    setKind(draft, 'shaped');
    place(draft, 1, iron);
    place(draft, 7, iron);
    place(draft, 8, tag);
    const shaped = mutation(draft);
    expect(shaped).toMatchObject({
      pattern: ['A ', '  ', 'AB'],
      key: { A: { ...iron, count: 1 }, B: { ...tag, count: 1 } },
    });
    expect(mutation(draftFor(shaped))).toEqual(shaped);
  });
  it('preserves explicit zeroes and omits unrelated options across single-input kinds', () => {
    const single = { ingredient: { ...tag, count: 1 }, output };
    const draft = draftFor({ kind: 'smelting', ...single, experience: 0, cooking_time_ticks: 0 });
    for (const kind of ['blasting', 'campfire_cooking', 'smoking'] as const) {
      setKind(draft, kind);
      expect(mutation(draft)).toEqual({ kind, ...single, experience: 0, cooking_time_ticks: 0 });
    }
    draft.ticks = 1.5;
    expect(problem(draft)).toMatch(/whole number/);
    setKind(draft, 'stonecutting');
    expect(mutation(draft)).toEqual({ kind: 'stonecutting', ...single });
    setKind(draft, 'shapeless');
    expect(draft.cells[0]).toEqual(tag);
  });
  it('requires a removal condition and distinguishes the target from a managed ID', () => {
    const entry: Recipe = {
      kind: 'remove',
      filter: {
        id: 'minecraft:anvil',
        mod: null,
        recipe_type: 'shaped',
        input: { ...tag, count: 1 },
        output: null,
      },
    };
    expect(mutation(draftFor({ ...entry, id: 'yukibot:alex/remove/anvil' }))).toEqual(entry);
    const d = draftFor();
    setKind(d, 'remove');
    expect(() => mutation(d)).toThrow(/condition/);
    place(d, null, tag);
    place(d, 'output', iron);
    expect(mutation(d)).toMatchObject({
      filter: { input: { ...tag, count: 1 }, output: { ...iron, count: 1 } },
    });
    place(d, null, null);
    place(d, 'output', null);
    expect(() => mutation(d)).toThrow(/condition/);
    d.filter.recipe_type = 'custom:press';
    expect(problem(d)).toBeNull();
    d.filter.input = '#iron';
    expect(problem(d)).toMatch(/namespaced/);
  });
  it('allows unregistered namespaced items and rejects invalid resource paths', () => {
    expect(validId(normalize('  Mod:unlisted/new_ore '))).toBe(true);
    for (const id of ['missing', 'x:', 'x:/iron', 'x:a/../b', '..:x', 'x:y:z', '#m:i', 'x:a//b'])
      expect(validId(id)).toBe(false);
  });
});

describe('item inventory', () => {
  it('filters by namespace, path and block membership including early snapshots', () => {
    const ids = ['a:iron_block', 'a:iron_ingot', 'b:iron_ingot'];
    const registry = { schema_version: 1, item_ids: ids };
    const index = indexRegistry({ ...registry, block_item_ids: ['a:iron_block'] });
    expect(index.mods).toEqual(['a', 'b']);
    expect(filtered(index, '', '', 'All')).toBe(ids);
    expect(filtered(index, 'Iron Ingot', 'a', 'Items')).toEqual(['a:iron_ingot']);
    expect(filtered(index, 'iron', '', 'Blocks')).toEqual(['a:iron_block']);
    expect(indexRegistry(registry).blocks).toBeNull();
    expect(filtered(indexRegistry({ ...registry, block_item_ids: [] }), '', '', 'Blocks')).toEqual(
      [],
    );
  });
  it('fits desktop dimensions to the available width and ignores stored settings on mobile', () => {
    const custom = { columns: 12, rows: 7, slot_size: 48 };
    expect(layout(640, 320, custom, false, false)).toMatchObject({
      ...custom,
      fitted: false,
      size: 84,
    });
    expect(layout(320, 320, custom, false, false)).toMatchObject({ columns: 11, fitted: true });
    expect(layout(320, 320, custom, true, true)).toEqual(layout(320, 320, autoGrid, true, true));
    for (const width of [280, 330, 558, 900, 1920]) {
      const grid = layout(width, 320, autoGrid, false, false);
      expect(Math.round(grid.columns * grid.slot_size)).toBeLessThanOrEqual(width);
      expect(grid.size).toBeLessThanOrEqual(24 * 14);
    }
  });
});
