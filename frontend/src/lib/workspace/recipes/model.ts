import type { components, operations } from '../../../generated/api';
import { side, capacity, maxStack } from '../../../generated/recipe-limits.json';

type Schema = components['schemas'];
export type Recipe = Schema['RecipeMutation'];
export type Kind = Recipe['kind'];
export type State = Schema['RecipeState'];
export type Edit =
  operations['workspace_save_recipe']['requestBody']['content']['application/json'];
export type Slot = number | 'output';
/** A null target chooses the next available ingredient slot. */
export type Target = Slot | null;
export type Cell = Pick<Schema['RecipeIngredient'], 'kind' | 'id'>;
export type Filter = Record<keyof Schema['RemovalFilter'], string>;

export const kinds = {
  shapeless: 'Shapeless',
  shaped: 'Shaped',
  smelting: 'Smelting',
  blasting: 'Blasting',
  smoking: 'Smoking',
  campfire_cooking: 'Campfire cooking',
  stonecutting: 'Stonecutting',
  remove: 'Removal filter',
} satisfies Record<Kind, string>;
export const filterLabels = {
  id: 'Recipe ID',
  input: 'Input item or tag',
  output: 'Output item or tag',
  recipe_type: 'Match recipe type',
  mod: 'Mod ID',
} satisfies Record<keyof Filter, string>;
export const filterKeys = Object.keys(filterLabels) as (keyof Filter)[];
export const recipeKinds = Object.keys(kinds) as Kind[];
export { side, capacity, maxStack };
export const crafting = (kind: Kind) => kind === 'shaped' || kind === 'shapeless';
export const cooking = (kind: Kind) =>
  !crafting(kind) && kind !== 'stonecutting' && kind !== 'remove';

export type Draft = {
  kind: Kind;
  cells: (Cell | null)[];
  input: Cell | null;
  output: string;
  count: number;
  experience: number | undefined;
  ticks: number | undefined;
  filter: Filter;
};

export function token(cell: Cell) {
  return (cell.kind === 'tag' ? '#' : '') + cell.id;
}
export function parseCell(value: string): Cell {
  const tag = value.startsWith('#');
  return { kind: tag ? 'tag' : 'item', id: tag ? value.slice(1) : value };
}
export function label(id: string) {
  return (id.split(':')[1] ?? id).replaceAll('_', ' ').replace(/\b[a-z]/g, (c) => c.toUpperCase());
}
export function title(entry: Recipe) {
  if (entry.kind !== 'remove') return label(entry.output.item);
  const { id, output, input, recipe_type, mod } = entry.filter;
  const target = id ?? (output ? token(output) : input ? token(input) : (recipe_type ?? mod));
  return 'Remove · ' + target;
}

/** Only a unique managed ID can identify an entry across book revisions. */
export function matchEntry(entries: readonly Recipe[], id: string | null | undefined) {
  if (!id) return null;
  let match: number | null = null;
  for (const [index, entry] of entries.entries()) {
    if (entry.id !== id) continue;
    if (match !== null) return null;
    match = index;
  }
  return match;
}

export function draftFor(entry?: Recipe): Draft {
  const draft: Draft = {
    kind: entry?.kind ?? 'shapeless',
    cells: Array<Cell | null>(capacity).fill(null),
    input: null,
    output: '',
    count: 1,
    experience: undefined,
    ticks: undefined,
    filter: { id: '', input: '', output: '', mod: '', recipe_type: '' },
  };
  if (!entry) return draft;
  if (entry.kind === 'remove') {
    const f = entry.filter;
    draft.filter = {
      id: f.id ?? '',
      input: f.input ? token(f.input) : '',
      output: f.output ? token(f.output) : '',
      mod: f.mod ?? '',
      recipe_type: f.recipe_type ?? '',
    };
    return draft;
  }
  draft.output = entry.output.item;
  draft.count = entry.output.count;
  if (entry.kind === 'shapeless') {
    let slot = 0;
    for (const { count, kind, id } of entry.ingredients) {
      for (let i = 0; i < count; i++) draft.cells[slot++] = { kind, id };
    }
  } else if (entry.kind === 'shaped') {
    entry.pattern.forEach((row, y) =>
      Array.from(row).forEach((key, x) => {
        if (key === ' ') return;
        const cell = entry.key[key];
        if (!cell) throw new Error('Missing ingredient for pattern symbol ' + key);
        draft.cells[y * side + x] = { kind: cell.kind, id: cell.id };
      }),
    );
  } else {
    draft.input = { kind: entry.ingredient.kind, id: entry.ingredient.id };
    if (entry.kind !== 'stonecutting') {
      draft.experience = entry.experience ?? undefined;
      draft.ticks = entry.cooking_time_ticks ?? undefined;
    }
  }
  return draft;
}

/** Ignore fields retained for switching back to a different recipe type. */
export function fingerprint(d: Draft) {
  const { kind, output, count, cells, input, experience, ticks, filter } = d;
  if (kind === 'remove') return JSON.stringify({ kind, filter });
  if (crafting(kind)) return JSON.stringify({ kind, output, count, cells });
  if (kind === 'stonecutting') return JSON.stringify({ kind, output, count, input });
  return JSON.stringify({ kind, output, count, input, experience, ticks });
}

export function setKind(d: Draft, kind: Kind) {
  if (crafting(kind) && !d.cells.some(Boolean) && d.input) d.cells[0] = d.input;
  if (!crafting(kind) && kind !== 'remove' && !d.input) d.input = d.cells.find(Boolean) ?? null;
  d.kind = kind;
}

export function groups(cells: readonly (Cell | null)[]) {
  const rows = new Map<string, { cell: Cell; slots: [number, ...number[]] }>();
  cells.forEach((cell, i) => {
    if (!cell) return;
    const key = token(cell);
    const row = rows.get(key);
    if (row) row.slots.push(i);
    else rows.set(key, { cell, slots: [i] });
  });
  return [...rows.values()];
}

export function nextSlot(d: Draft) {
  return crafting(d.kind) ? d.cells.indexOf(null) : 0;
}
export function place(d: Draft, target: Target, cell: Cell | null) {
  if (d.kind === 'remove') {
    d.filter[target === 'output' ? 'output' : 'input'] = cell ? token(cell) : '';
  } else if (target === 'output') {
    if (cell?.kind === 'tag') throw new Error('The recipe output must be an item.');
    d.output = cell?.id ?? '';
  } else if (!crafting(d.kind)) {
    d.input = cell;
  } else {
    const slot = target ?? nextSlot(d);
    if (slot === -1 && target === null)
      throw new Error('The crafting grid is full. Select a slot to replace.');
    if (!Number.isInteger(slot) || slot < 0 || slot >= capacity)
      throw new Error('Invalid crafting slot.');
    d.cells[slot] = cell;
  }
}

const namespace = (s: string) => /^[a-z0-9_.-]+$/.test(s) && s !== '.' && s !== '..';
export function validId(id: string) {
  const colon = id.indexOf(':');
  return (
    colon > 0 &&
    namespace(id.slice(0, colon)) &&
    id
      .slice(colon + 1)
      .split('/')
      .every(namespace)
  );
}
export function normalize(value: string) {
  return value.trim().toLowerCase();
}

export function problem(d: Draft): string | null {
  if (d.kind === 'remove') {
    const { id, mod, input, output, recipe_type } = d.filter;
    if (!filterKeys.some((key) => d.filter[key])) return 'Set at least one removal condition.';
    if (id && !validId(id)) return 'Enter a namespaced recipe ID.';
    if (mod && !namespace(mod)) return 'Enter a mod ID without a colon.';
    if (
      recipe_type &&
      !(Object.hasOwn(kinds, recipe_type) && recipe_type !== 'remove') &&
      !validId(recipe_type)
    )
      return 'Choose a recipe type or enter a namespaced type ID.';
    for (const value of [input, output])
      if (value && !validId(parseCell(value).id)) return 'Enter a namespaced item or tag ID.';
    return null;
  }
  if (!validId(d.output)) return 'Choose an output item.';
  if (!Number.isInteger(d.count) || d.count < 1 || d.count > maxStack)
    return 'Check the output quantity.';
  if (crafting(d.kind) ? !d.cells.some(Boolean) : !d.input)
    return 'Choose at least one ingredient.';
  if (cooking(d.kind)) {
    if (d.experience !== undefined && (!Number.isFinite(d.experience) || d.experience < 0))
      return 'Experience must be zero or more.';
    if (d.ticks !== undefined && (!Number.isSafeInteger(d.ticks) || d.ticks < 0))
      return 'Cooking time must be a whole number of ticks, zero or more.';
  }
  return null;
}

function shaped(cells: Draft['cells']) {
  const key: Schema['ShapedRecipe']['key'] = {};
  const pattern = Array<string>(capacity).fill(' ');
  let left = side,
    top = side,
    right = 0,
    bottom = 0;
  for (const [i, { cell, slots }] of groups(cells).entries()) {
    const symbol = String.fromCharCode('A'.charCodeAt(0) + i);
    key[symbol] = { ...cell, count: 1 };
    for (const slot of slots) {
      const x = slot % side;
      const y = Math.floor(slot / side);
      left = Math.min(left, x);
      right = Math.max(right, x);
      top = Math.min(top, y);
      bottom = Math.max(bottom, y);
      pattern[slot] = symbol;
    }
  }
  const rows: string[] = [];
  for (let y = top; y <= bottom; y++)
    rows.push(pattern.slice(y * side + left, y * side + right + 1).join(''));
  return { pattern: rows, key };
}

/** Managed IDs are assigned or retained by the node. The filter ID is independent. */
export function mutation(d: Draft): Recipe {
  const error = problem(d);
  if (error) throw new Error(error);
  const kind = d.kind;
  if (kind === 'remove') {
    const { id, input, output, mod, recipe_type } = d.filter;
    return {
      kind,
      filter: {
        id: id || null,
        mod: mod || null,
        recipe_type: recipe_type || null,
        input: input ? { ...parseCell(input), count: 1 } : null,
        output: output ? { ...parseCell(output), count: 1 } : null,
      },
    };
  }
  const output = { item: d.output, count: d.count };
  if (kind === 'shapeless')
    return {
      kind,
      output,
      ingredients: groups(d.cells).map(({ cell, slots }) => ({ ...cell, count: slots.length })),
    };
  if (kind === 'shaped') return { kind, output, ...shaped(d.cells) };
  if (!d.input) throw new Error('Missing ingredient.');
  const ingredient = { ...d.input, count: 1 };
  if (kind === 'stonecutting') return { kind, output, ingredient };
  return {
    kind,
    output,
    ingredient,
    experience: d.experience ?? null,
    cooking_time_ticks: d.ticks ?? null,
  };
}
