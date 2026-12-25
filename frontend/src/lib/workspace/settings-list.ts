import type { AppSettingsPageSize } from '../user-settings';

export function settingsPage<T>(items: readonly T[], size: AppSettingsPageSize, page: number) {
  const limit = size === 'all' ? Math.max(1, items.length) : size;
  const last = Math.max(0, Math.ceil(items.length / limit) - 1);
  const start = Math.min(page, last) * limit;
  return { start, limit, rows: last ? items.slice(start, start + limit) : items };
}

/** Collect each rank in adapter order without re-scoring matches in a sort comparator. */
export function byRelevance<T extends { key: string; label: string; extra?: { key: string } }>(
  matches: readonly T[],
  query: string,
): T[] {
  const exact: T[] = [];
  const prefixes: T[] = [];
  const labels: T[] = [];
  const other: T[] = [];
  for (const item of matches) {
    if (item.key.toLowerCase() === query || item.extra?.key.toLowerCase() === query) {
      exact.push(item);
      continue;
    }
    const label = item.label.toLowerCase();
    if (label.startsWith(query)) prefixes.push(item);
    else if (label.includes(query)) labels.push(item);
    else other.push(item);
  }
  return exact.concat(prefixes, labels, other);
}

export function groupRows<T, K extends string>(fields: readonly T[], group: (item: T) => K) {
  const groups = new Map<K, T[]>();
  for (const item of fields) {
    const name = group(item);
    const entries = groups.get(name);
    if (entries) entries.push(item);
    else groups.set(name, [item]);
  }
  return groups;
}
