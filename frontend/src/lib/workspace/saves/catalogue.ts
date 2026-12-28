import type { Snippet } from 'svelte';
import type { components } from '../../../generated/api';
import type { IconName } from '../../Icon.svelte';
import { sameValue } from '../../json';
import { workspaceUrl, type InstancePath } from '../api';
import { quantity } from '../files';
export { formatModified, quantity } from '../files';

type Schema = components['schemas'];
export type Catalogue = Schema['SaveCatalogue'];
export type Row = Schema['SaveRow'];
export type Preview = Schema['SavePreview'];
export type Destination = Preview['suggested'];
export type Change = Exclude<Schema['SaveAction'], 'download'>;
export type Operation = Change | 'apply';
export type Panel = { kind: 'upload' } | { kind: 'details' | 'download'; id: string };
export type Listing = { catalogue: Catalogue; view: ReturnType<typeof groupCatalogue> };
export type Run = (
  action: Operation,
  request: () => Promise<Schema['SaveResult']>,
) => Promise<void>;
type Format = Schema['SaveFormat'];

export interface DialogProps {
  path: InstancePath;
  catalogue: Catalogue;
  blocked: boolean;
  writing: boolean;
  feedback: Snippet;
  close: () => void;
}

interface Entry {
  row: Row;
  terrain?: Row;
  modified: number;
}

interface Group {
  name: string;
  icon: IconName;
  unit: 'save' | 'world' | 'file';
  rows: Row[];
  terrain?: Row;
}

const types = {
  archive: { label: 'Save archive', icon: 'save' },
  world: { label: 'World folder', icon: 'folder' },
  terrain: { label: 'Save data', icon: 'save' },
  packages: { label: 'Server package', icon: 'package' },
  live: { label: 'Live save', icon: 'save' },
} satisfies Record<Format, { label: string; icon: IconName }>;

export function rowType(row: Row, format: Format) {
  return row.kind === 'terrain'
    ? { label: 'Generated terrain', icon: 'mountains' as const }
    : types[format];
}

export function displayName(row: Row) {
  if (row.kind === 'terrain') return 'Terrain';
  const prefix = row.world && row.world + '/';
  return prefix && row.name.startsWith(prefix) ? row.name.slice(prefix.length) : row.name;
}

export function fullName(row: Row) {
  const name = displayName(row);
  return row.world ? row.world + ' / ' + name : name;
}

export function totalSize(rows: readonly Row[]): number | null {
  let size = 0;
  for (const row of rows) {
    if (row.size_bytes === null) return null;
    size += row.size_bytes;
  }
  return size;
}

function archiveGroups(rows: Row[]): Group[] {
  const named: Row[] = [];
  const automatic: Row[] = [];
  const temporary: Row[] = [];
  for (const row of rows) {
    if (row.kind === 'temporary') temporary.push(row);
    else if (row.kind === 'autosave') automatic.push(row);
    else named.push(row);
  }
  const groups: Group[] = [
    {
      name: automatic.length || temporary.length ? 'Named saves' : 'Save archives',
      icon: 'save',
      unit: 'file',
      rows: named,
    },
    { name: 'Autosaves', icon: 'history', unit: 'file', rows: automatic },
    { name: 'Temporary files', icon: 'alert', unit: 'file', rows: temporary },
  ];
  return groups.filter((group) => group.rows.length);
}

function groupRows(format: Format, rows: Row[]): Group[] {
  if (!rows.length) return [];
  switch (format) {
    case 'archive':
      return archiveGroups(rows);
    case 'world':
      return [{ name: 'World folders', icon: 'folder', unit: 'world', rows }];
    case 'packages':
      return [{ name: 'Server packages', icon: 'package', unit: 'file', rows }];
    case 'terrain':
    case 'live': {
      const groups = new Map<string, Group>();
      for (const row of rows) {
        if (!row.world) throw new Error('Missing world or session for ' + row.name);
        let group = groups.get(row.world);
        if (!group) {
          group = {
            name: row.world,
            icon: format === 'terrain' ? 'map' : 'folder',
            unit: 'save',
            rows: [],
          };
          groups.set(row.world, group);
        }
        if (row.kind === 'terrain') {
          if (group.terrain) throw new Error('Duplicate terrain for ' + row.world);
          group.terrain = row;
        } else group.rows.push(row);
      }
      return [...groups.values()];
    }
  }
}

export function reconcileListing(catalogue: Catalogue, previous: Listing | null): Listing {
  if (!previous) return { catalogue, view: groupCatalogue(catalogue) };

  // Permissions can change independently of the storage revision.
  const rows = catalogue.rows.map((row) => {
    const prior = previous.view.byId.get(row.id)?.row;
    return prior && sameValue(prior, row) ? prior : row;
  });
  const prior = previous.catalogue;
  const unchanged =
    rows.length === prior.rows.length && rows.every((row, i) => row === prior.rows[i]);
  const next = { ...catalogue, rows: unchanged ? prior.rows : rows };
  if (unchanged && prior.policy.format === next.policy.format) {
    return sameValue(prior, next) ? previous : { catalogue: next, view: previous.view };
  }
  return { catalogue: next, view: groupCatalogue(next, previous.view.byId) };
}

export function groupCatalogue(
  { rows, policy: { format } }: Catalogue,
  previous?: ReadonlyMap<string, Entry>,
) {
  const unit = format === 'live' ? 'session' : format === 'terrain' ? 'world' : null;
  const byId = new Map<string, Entry>();
  let current: Row | undefined;
  let count = 0;

  function index(row: Row, terrain?: Row): Entry {
    if (byId.has(row.id)) throw new Error('Duplicate save ID for ' + row.name);
    const prior = previous?.get(row.id);
    const entry =
      prior?.row === row && prior.terrain === terrain
        ? prior
        : { row, terrain, modified: Date.parse(row.modified_at) };
    if (!Number.isFinite(entry.modified))
      throw new Error('Invalid modification time for ' + row.name);
    byId.set(row.id, entry);
    if (row.configured && row.kind !== 'terrain') current = row;
    return entry;
  }

  const groups = groupRows(format, rows).map(({ rows: members, ...group }) => {
    if (group.terrain) index(group.terrain);
    const items = members.map((row) => index(row, group.terrain));
    items.sort((a, b) => b.modified - a.modified);
    count += items.length;
    return { ...group, items, size: unit ? null : totalSize(members) };
  });
  return {
    groups,
    byId,
    current,
    single: !unit && groups.length === 1,
    summary: quantity(
      count,
      format === 'world' ? 'world' : format === 'packages' ? 'package' : 'save',
    ),
    grouped: unit && groups.length ? quantity(groups.length, unit) : null,
    size: totalSize(rows),
  };
}

/** Emphasise a single changed character in otherwise identical targets. */
export function difference(row: Row, other?: Row) {
  if (!other || row.world !== other.world) return;
  const left = Array.from(fullName(row));
  const right = Array.from(fullName(other));
  if (left.length !== right.length) return;
  const index = left.findIndex((char, i) => char !== right[i]);
  if (index < 0 || left.slice(index + 1).join('') !== right.slice(index + 1).join('')) return;
  return {
    before: left.slice(0, index).join(''),
    char: left[index],
    after: left.slice(index + 1).join(''),
  };
}

export function downloadUrl(path: InstancePath, row: Row, portable = true) {
  const query = new URLSearchParams({ save_id: row.id });
  if (!portable) query.set('portable', 'false');
  return workspaceUrl(path) + '/saves/download?' + query;
}

export function selectable(row: Row, selectionBlock?: string) {
  return !selectionBlock && !row.configured && row.actions.includes('select');
}
