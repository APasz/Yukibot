import type { components } from '../../../generated/api';

export type Schema = components['schemas'];
export type Catalogue = Schema['ModCatalogue'];
export type CompatibilityIssue = Schema['ModCompatibilityIssue'];
export type Row = Schema['ModRow'];
export type Batch = Schema['ModBatch']['action'];
export type PackConfig = Schema['ClientPackConfig'];
export const choiceGroupPattern = /^\S+$/;
export type PackPolicy = PackConfig['policy'] | 'excluded';
export type Edit = Schema['ModEdit']['change'];
export type Operation = Batch | 'download';
export type Editor = 'notes' | 'properties' | 'requirement';
export type RowAction = Operation | Editor | 'versions' | 'review';

export const types = {
  regular: 'Regular',
  coremod: 'Coremod',
  builtin: 'Built-in',
  server: 'Server only',
  client: 'Client',
  yukibot: 'Yukibot',
} satisfies Record<Row['mod_type'], string>;

export const placements = {
  server_enabled: 'Server enabled',
  server_disabled: 'Disabled',
  client_only: 'Client only',
} satisfies Record<Row['placement'], string>;

export const policies = {
  required: 'Required',
  optional: 'Optional',
  alternative: 'Alternative',
  excluded: 'Excluded',
} satisfies Record<PackPolicy, string>;

export const operations = {
  download: 'Download',
  check_update: 'Check updates',
  enable: 'Enable',
  disable: 'Disable',
  delete: 'Delete',
} satisfies Record<Operation, string>;

export const orders = {
  source: 'Source order',
  name: 'Name A–Z',
  reverse: 'Name Z–A',
  largest: 'Largest first',
  smallest: 'Smallest first',
  newest: 'Newest first',
  oldest: 'Oldest first',
};

export type Order = keyof typeof orders;
export type Filter = 'all' | Row['placement'] | PackPolicy | 'notes' | 'blocked' | 'compatibility';
export type Origin = 'all' | Row['source'] | 'workshop' | 'manual';

export function policy(config: PackConfig): PackPolicy {
  return config.included_in_client ? config.policy : 'excluded';
}

export function playerPolicy(row: Row): PackPolicy {
  if (row.source !== 'local') return row.client_required ? 'required' : 'optional';
  return row.client_pack_eligible ? row.client_pack.policy : 'excluded';
}

export function sameFields<T extends object>(a: T, b: T) {
  return (Object.keys(a) as (keyof T)[]).every((key) => a[key] === b[key]);
}

export function setPolicy(value: PackPolicy): PackConfig {
  return {
    included_in_client: value !== 'excluded',
    policy: value === 'excluded' ? 'required' : value,
    choice_group: null,
    default_choice: false,
    allow_none: false,
    default_selected: value === 'optional',
  };
}

const steamHost = 'steamcommunity.com';
const workshopPath = '/sharedfiles/filedetails';

export function workshopUrl(id: string) {
  return `https://${steamHost}${workshopPath}/?id=${encodeURIComponent(id)}`;
}

function workshopPage(row: Row) {
  if (row.source === 'local') return;
  // GMod already supplies the ID as the row name. Exported packages need URL parsing.
  for (const page of row.mod_pages) {
    if (row.source === 'steam_workshop' && page.url === workshopUrl(row.name))
      return { id: row.name, page };
    const url = new URL(page.url);
    if (url.hostname === steamHost && url.pathname.replace(/\/$/, '') === workshopPath) {
      const id = url.searchParams.get('id');
      if (id) return { id, page };
    }
  }
}

export function modTitle(row: Row) {
  return (row.friendly.trim() || row.name) + (row.title_truncated ? '…' : '');
}

/** Cache search and sort keys only when used, for the lifetime of this catalogue. */
export class CatalogueItem {
  readonly title: string;
  readonly workshop: ReturnType<typeof workshopPage>;
  #search?: string;
  #added?: number;

  constructor(
    readonly row: Row,
    readonly position?: number,
    readonly issues?: readonly CompatibilityIssue[],
  ) {
    this.title = modTitle(row);
    this.workshop = workshopPage(row);
  }

  get pages() {
    const pages = this.row.mod_pages;
    const { workshop } = this;
    return workshop ? pages.filter((page) => page !== workshop.page) : pages;
  }

  get added() {
    return (this.#added ??= Date.parse(this.row.added));
  }

  get search() {
    const { row, workshop } = this;
    return (this.#search ??= [
      this.title,
      row.name,
      row.version,
      row.notes,
      row.description,
      this.issues?.map((issue) => issue.message).join(' '),
      workshop?.id !== row.name ? workshop?.id : undefined,
      ...row.mod_pages.map((page) => page.name),
    ]
      .join(' ')
      .toLowerCase());
  }
}

const issueStatuses = { blocked: 'Blocked', warning: 'Warning', overridden: 'Overridden' };

export function issueLabel(issue: CompatibilityIssue) {
  const side = issue.target === 'server' ? 'Server' : 'Client';
  return side + ' · ' + issueStatuses[issue.status];
}

export function indexCatalogue(rows: readonly Row[], issues?: Catalogue['compatibility']) {
  const byFile = new Map<string, CompatibilityIssue[]>();
  for (const issue of issues ?? []) {
    for (const name of [...issue.mods, ...issue.without]) {
      const list = byFile.get(name);
      if (list) list.push(issue);
      else byFile.set(name, [issue]);
    }
  }
  let position = 0;
  return rows.map(
    (row) =>
      new CatalogueItem(
        row,
        row.source === 'scs_server_packages' ? ++position : undefined,
        row.source === 'local' ? byFile.get(row.name) : undefined,
      ),
  );
}

export function matches({ row, workshop, issues }: CatalogueItem, filter: Filter, origin: Origin) {
  if (origin === 'manual' || origin === 'workshop') {
    if ((origin === 'workshop') !== !!workshop) return false;
  } else if (origin !== 'all' && row.source !== origin) return false;
  switch (filter) {
    case 'all':
      return true;
    case 'notes':
      return !!row.notes;
    case 'compatibility':
      return !!issues?.length;
    case 'blocked':
      return !!row.download_block_reason;
    case 'required':
    case 'optional':
    case 'excluded':
    case 'alternative':
      return playerPolicy(row) === filter;
    default:
      return row.placement === filter;
  }
}

const compare = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' }).compare;
export function visibleMods(
  rows: readonly CatalogueItem[],
  query: string,
  filter: Filter,
  origin: Origin,
) {
  const term = query.trim().toLowerCase();
  if (!term && filter === 'all' && origin === 'all') return rows;
  return rows.filter(
    (item) => matches(item, filter, origin) && (!term || item.search.includes(term)),
  );
}

export function orderedMods(rows: readonly CatalogueItem[], order: Order) {
  if (order === 'source') return rows;
  return [...rows].sort((a, b) => {
    switch (order) {
      case 'name':
        return compare(a.title, b.title);
      case 'reverse':
        return compare(b.title, a.title);
      case 'newest':
      case 'oldest':
        return (order === 'newest' ? -1 : 1) * (a.added - b.added);
      case 'smallest':
      case 'largest': {
        const left = a.row.size_bytes,
          right = b.row.size_bytes;
        if (left === null || right === null) return Number(left === null) - Number(right === null);
        return (order === 'smallest' ? 1 : -1) * (left - right);
      }
    }
  });
}

export function selectionAllowed(rows: readonly Row[], action: Operation) {
  return rows.length > 0 && rows.every((row) => row.actions.includes(action));
}

/** Mounted Workshop items can change requirement individually, never via bulk removal. */
export function selectableRow(row: Row) {
  return row.source !== 'steam_workshop' || row.actions.includes('delete');
}

export function summary(rows: readonly Row[]) {
  const counts = { server_enabled: 0, server_disabled: 0, client_only: 0 };
  for (const row of rows) counts[row.placement]++;
  return counts;
}

/** Keep detected values live when a user edits an unrelated field. */
export function override(value: string, displayed: string | null, original: string | null = null) {
  const text = value.trim();
  return text === displayed?.trim() ? original : text || null;
}

export function properties(
  row: Row,
  name: string,
  description: string,
): Schema['ModPropertiesEdit'] {
  const original = row.metadata_overrides;
  return {
    action: 'update_properties',
    mod_type: row.mod_type,
    download_block_reason: row.download_block_reason,
    metadata_overrides: {
      ...original,
      friendly_name: override(name, row.friendly, original.friendly_name),
      description: override(description, row.description, original.description),
    },
  };
}
