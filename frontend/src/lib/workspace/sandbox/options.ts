import type { components } from '../../../generated/api';
import { byRelevance, groupRows } from '../settings-list';

type Option = components['schemas']['SevenDaysSandboxOption'];
export type Filter = 'all' | 'different' | 'default';
export type Order = 'group' | 'label' | 'different';

function displayOption(item: Option) {
  const label = item.key
    .replace(/[_-]+/g, ' ')
    .replace(/([a-z\d])([A-Z])/g, '$1 $2')
    .replace(/([A-Z])([A-Z][a-z])/g, '$1 $2');
  const text = [label, item.key, item.section, item.default_label, item.value_label]
    .join(' ')
    .toLowerCase();
  const different =
    item.value_index !== item.default_index || item.value_label !== item.default_label;
  return { ...item, label, text, different };
}

type Row = ReturnType<typeof displayOption>;

export function indexOptions(options: readonly Option[]) {
  const groups = groupRows(options.map(displayOption), (row) => row.section);
  return { groups, rows: [...groups.values()].flat() };
}

export function visibleOptions(
  rows: readonly Row[],
  {
    search,
    group,
    filter,
    order,
  }: { search: string; group: string | null; filter: Filter; order: Order },
) {
  const query = search.trim().toLowerCase();
  if (!query && group === null && filter === 'all' && order === 'group') return rows;
  const words = query.split(/\s+/);
  const matches = rows.filter(
    (row) =>
      (group === null || group === row.section) &&
      (filter === 'all' || row.different === (filter === 'different')) &&
      (!query || words.every((word) => row.text.includes(word))),
  );
  if (order === 'label') return matches.sort((a, b) => a.label.localeCompare(b.label));
  if (order === 'different')
    return matches.sort((a, b) => Number(b.different) - Number(a.different));
  return query ? byRelevance(matches, query) : matches;
}
