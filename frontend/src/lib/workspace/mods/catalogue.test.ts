import { expect, it, vi } from 'vitest';
import { offered } from '../api';
import {
  indexCatalogue,
  orderedMods,
  visibleMods,
  selectableRow,
  selectionAllowed,
  workshopUrl,
  policy,
  setPolicy,
  properties,
  override,
  type Row,
} from './catalogue';

function mod(fields: Partial<Row> = {}): Row {
  return {
    id: 'local:YWxwaGE',
    name: 'alpha.jar',
    friendly: 'Alpha',
    title_truncated: false,
    description: 'Detected',
    source: 'local',
    version: '1.0',
    origin: 'Local',
    added: '2026-01-01T00:00:00Z',
    size_bytes: 16,
    mod_type: 'regular',
    placement: 'server_enabled',
    client_required: true,
    client_pack_eligible: true,
    can_change_pack_inclusion: true,
    client_pack: setPolicy('required'),
    download_block_reason: null,
    download_block_label: null,
    notes: null,
    mod_pages: [],
    metadata_overrides: {},
    actions: ['download'],
    disabled: {},
    ...fields,
  };
}

it('finds an affected mod and its optional provider by the compatibility message', () => {
  const consumer = mod();
  const library = mod({ name: 'library.jar', client_pack: setPolicy('optional') });
  const items = indexCatalogue(
    [consumer, library, mod({ name: 'other.jar' }), mod({ source: 'steam_workshop' })],
    [
      {
        id: 'a'.repeat(64),
        kind: 'missing',
        target: 'client',
        status: 'blocked',
        message: 'Alpha requires a library.',
        mods: [consumer.name],
        without: [library.name],
      },
    ],
  );
  expect(visibleMods(items, 'requires', 'compatibility', 'all').map(({ row }) => row)).toEqual([
    consumer,
    library,
  ]);
  expect(visibleMods(items, '', 'compatibility', 'workshop')).toHaveLength(0);
});

it('keeps export positions stable when searching duplicate truncated titles by Workshop ID', () => {
  const items = indexCatalogue(
    ['123', '456'].map((id) =>
      mod({
        id,
        source: 'scs_server_packages',
        friendly: 'Gauges',
        title_truncated: true,
        name: 'package.' + id,
        mod_pages: [
          { name: 'Workshop', url: 'https://steamcommunity.com/sharedfiles/filedetails/?id=' + id },
          { name: 'Project', url: 'https://example.org/' },
        ],
      }),
    ),
  );
  const matches = visibleMods(items, '456', 'all', 'workshop');
  expect(matches).toHaveLength(1);
  expect(matches[0]).toMatchObject({
    position: 2,
    title: 'Gauges…',
    workshop: { id: '456' },
    pages: [{ name: 'Project' }],
  });
  expect(visibleMods(items, '', 'all', 'manual')).toHaveLength(0);
});

it('keeps Workshop IDs searchable and reserves removal for permitted client downloads', () => {
  const id = '18446744073709551615';
  const page = { name: 'Workshop', url: workshopUrl(id) };
  const item = mod({
    name: id,
    source: 'steam_workshop',
    mod_pages: [page],
    actions: ['update_client_required'],
  });
  const client = mod({ ...item, placement: 'client_only', actions: ['delete'] });
  const rows = indexCatalogue([item]);
  expect(visibleMods(rows, id, 'server_enabled', 'all')).toMatchObject([
    { row: item, workshop: { id, page }, pages: [] },
  ]);
  expect(selectableRow(item)).toBe(false);
  expect(selectableRow(client)).toBe(true);
  expect(selectableRow({ ...client, actions: [] })).toBe(false);
});

it('indexes large search fields and timestamps once and only for queries that need them', () => {
  const row = mod();
  const description = vi.fn(() => 'Detects weather');
  const added = vi.fn(() => '2026-04-05T00:00:00Z');
  const items = indexCatalogue([
    {
      ...row,
      get description() {
        return description();
      },
      get added() {
        return added();
      },
    },
    mod({ placement: 'server_disabled' }),
  ]);
  expect(orderedMods(items, 'source')).toBe(items);
  expect(visibleMods(items, '', 'server_enabled', 'all')).toHaveLength(1);
  expect(visibleMods(items, 'weather', 'server_disabled', 'all')).toHaveLength(0);
  expect(description).not.toHaveBeenCalled();
  expect(visibleMods(items, 'weather', 'all', 'all')).toHaveLength(1);
  expect(visibleMods(items, 'detects', 'all', 'all')).toHaveLength(1);
  expect(description).toHaveBeenCalledTimes(1);
  expect(added).not.toHaveBeenCalled();
  expect(orderedMods(items, 'newest')[0]).toBe(items[0]);
  expect(orderedMods(items, 'oldest')[0]).toBe(items[1]);
  expect(added).toHaveBeenCalledTimes(1);
});

it('sorts known sizes first while preserving the original source order', () => {
  const items = indexCatalogue([null, 6, 21].map((size_bytes) => mod({ size_bytes })));
  for (const order of ['largest', 'smallest'] as const) {
    const sizes = visibleMods(orderedMods(items, order), 'ALPHA.JAR', 'all', 'all').map(
      ({ row }) => row.size_bytes,
    );
    expect(sizes).toEqual(order === 'largest' ? [21, 6, null] : [6, 21, null]);
  }
  expect(items[0]?.row.size_bytes).toBeNull();
});

it('filters the effective player policy without changing the saved pack preference', () => {
  const inactive = mod({ placement: 'server_disabled', client_pack_eligible: false });
  const remote = mod({
    source: 'steam_workshop',
    client_pack_eligible: false,
    client_required: false,
  });
  const items = indexCatalogue([inactive, remote, mod()]);
  expect(visibleMods(items, '', 'excluded', 'all').map(({ row }) => row)).toEqual([inactive]);
  expect(visibleMods(items, '', 'required', 'all')).toHaveLength(1);
  expect(visibleMods(items, '', 'optional', 'all').map(({ row }) => row)).toEqual([remote]);
  expect(policy(inactive.client_pack)).toBe('required');
});

it('only enables a bulk action when every selected row permits it', () => {
  const disabled = mod({ actions: [], disabled: { download: 'Unavailable.' } });
  expect(offered(disabled, 'download')).toBe(true);
  expect(selectionAllowed([], 'download')).toBe(false);
  expect(selectionAllowed([mod(), disabled], 'download')).toBe(false);
  expect(selectionAllowed([mod()], 'download')).toBe(true);
});

it('does not freeze detected metadata on an unrelated save', () => {
  const row = mod({ metadata_overrides: { origin: 'Author' } });
  const change = properties(row, 'Alpha', 'Detected');
  expect(change.metadata_overrides).toEqual({
    friendly_name: null,
    description: null,
    origin: 'Author',
  });
  expect(change).not.toHaveProperty('launcher_urls');
  expect(override('  ', 'Custom', 'Custom')).toBeNull();
  expect(override('  Custom  ', 'Detected')).toBe('Custom');
  expect(override('Detected', 'Detected')).toBeNull();
});

it('resets choice fields and derives inclusion when changing a pack policy', () => {
  expect(setPolicy('optional')).toMatchObject({
    default_selected: true,
    choice_group: null,
    default_choice: false,
  });
  expect(setPolicy('excluded')).toMatchObject({
    included_in_client: false,
    policy: 'required',
    default_selected: false,
  });
  expect(policy(setPolicy('excluded'))).toBe('excluded');
});
