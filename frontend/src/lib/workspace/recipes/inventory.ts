import type { components } from '../../../generated/api';
import { grid as bounds } from '../../../generated/recipe-limits.json';
import type { UserSettings } from '../../user-settings';

export type Registry = components['schemas']['ItemRegistry'];
export type Grid = UserSettings['recipe_grid'];
export const autoGrid: Grid = { columns: null, rows: null, slot_size: null };
export const filters = ['All', 'Items', 'Blocks'] as const;
export type Filter = (typeof filters)[number];

const touchMinimum = 44;
const preferredSize = 48;
const mobileRows = 4;
const minimumShelfHeight = 286;

const gridLabels = { columns: 'Columns', rows: 'Rows', slot_size: 'Slot size' } satisfies Record<
  keyof Grid,
  string
>;
export const fields = (Object.keys(gridLabels) as (keyof Grid)[]).map((key) => {
  const { minimum, maximum } = bounds[key];
  return {
    key,
    label: gridLabels[key],
    options: Array.from({ length: maximum - minimum + 1 }, (_, i) => minimum + i),
  };
});

export function layout(
  width: number,
  height: number,
  settings: Grid,
  mobile: boolean,
  coarse: boolean,
) {
  const grid = mobile ? autoGrid : settings;
  const minimum = coarse || mobile ? touchMinimum : bounds.slot_size.minimum;
  const available = Math.max(width, minimum);
  const preferred = grid.slot_size
    ? Math.floor(available / grid.slot_size)
    : Math.round(available / preferredSize);
  const columns = Math.max(
    1,
    Math.min(bounds.columns.maximum, Math.floor(available / minimum), grid.columns ?? preferred),
  );
  const slot_size = Math.min(
    available / columns,
    Math.max(minimum, grid.slot_size ?? bounds.slot_size.maximum),
  );
  const preferredRows = Math.round(Math.max(height, minimumShelfHeight) / slot_size);
  const rows = grid.rows ?? (mobile ? mobileRows : Math.min(bounds.rows.maximum, preferredRows));
  const fitted =
    (grid.columns !== null && grid.columns !== columns) ||
    (grid.slot_size !== null && grid.slot_size !== slot_size);
  return { columns, rows, slot_size, fitted, size: columns * rows };
}

export function indexRegistry(registry: Registry) {
  const ids = registry.item_ids;
  const blocks = registry.block_item_ids ? new Set(registry.block_item_ids) : null;
  const namespaces = new Set<string>();
  for (const id of ids) namespaces.add(id.slice(0, id.indexOf(':')));
  return { ids, blocks, mods: [...namespaces] };
}
export type Index = ReturnType<typeof indexRegistry>;

export function filtered(index: Index, query: string, mod: string, filter: Filter) {
  const needle = query.trim().toLowerCase().replace(/\s+/g, '_');
  const prefix = mod && mod + ':';
  if (!needle && !prefix && filter === 'All') return index.ids;
  return index.ids.filter(
    (id) =>
      (!prefix || id.startsWith(prefix)) &&
      (filter === 'All' || !index.blocks || index.blocks.has(id) === (filter === 'Blocks')) &&
      (!needle || id.includes(needle)),
  );
}
