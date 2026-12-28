import { describe, expect, it } from 'vitest';
import {
  difference,
  displayName,
  fullName,
  groupCatalogue,
  reconcileListing,
  type Catalogue,
  type Preview,
  type Row,
} from './catalogue';
import { canReuseTerrain, reviewImport } from './imports';

function save(name: string, options: Partial<Row> = {}): Row {
  return {
    id: name,
    name,
    kind: 'save',
    size_bytes: 1,
    world: null,
    modified_at: '2026-08-11T00:00:00Z',
    configured: false,
    actions: ['download'],
    disabled: {},
    ...options,
  };
}

function catalogue(format: Catalogue['policy']['format'], rows: Row[]): Catalogue {
  return {
    rows,
    policy: {
      format,
      extensions: [],
      filenames: [],
      download_while_running: true,
      can_delete: true,
    },
    revision: 'a'.repeat(64),
    status: 'ready',
    running: false,
    upload_allowed: false,
    upload_disabled: null,
    max_upload_bytes: 1024,
    max_extracted_bytes: 2048,
  };
}

describe('save groups', () => {
  it('reuses unchanged saves and applies permission changes at the same revision', () => {
    const current = save('Base.zip', { configured: true });
    const other = save('Other.zip', { actions: ['download', 'select'] });
    const initial = reconcileListing(catalogue('archive', [current, other]), null);
    const refresh = structuredClone(initial.catalogue);
    expect(reconcileListing(refresh, initial)).toBe(initial);

    const restricted = save(other.name, { disabled: { select: 'Pending edits' } });
    refresh.rows[1] = restricted;
    const updated = reconcileListing(refresh, initial);
    expect(updated.view.current).toBe(current);
    expect(updated.catalogue.rows[0]).toBe(current);
    expect(updated.view.byId.get(current.id)).toBe(initial.view.byId.get(current.id));
    expect(updated.view.byId.get(other.id)?.row).toBe(restricted);
    expect(initial.view.byId.get(other.id)?.row).toBe(other);
  });

  it('keeps metadata fresh without regrouping identical rows', () => {
    const initial = reconcileListing(catalogue('archive', [save('Base.zip')]), null);
    const next = structuredClone(initial.catalogue);
    next.upload_allowed = true;
    const updated = reconcileListing(next, initial);
    expect(updated.catalogue.upload_allowed).toBe(true);
    expect(updated.view).toBe(initial.view);
    const world = reconcileListing(catalogue('world', next.rows), updated);
    expect(world.view.groups[0]?.name).toBe('World folders');
  });

  it('updates companion terrain even when the save itself is unchanged', () => {
    const world = 'Moon';
    const terrain = save(world, { world, kind: 'terrain' });
    const base = save('Base', { world });
    const initial = reconcileListing(catalogue('terrain', [terrain, base]), null);
    const changed = { ...terrain, size_bytes: 42 };
    const { view } = reconcileListing(catalogue('terrain', [changed, { ...base }]), initial);
    expect(view.groups[0]?.terrain).toBe(changed);
    expect(view.byId.get(base.id)?.terrain).toBe(changed);
    expect(view.size).toBe(43);
  });

  it('uses archive roles independently of warnings and sorts by instant', () => {
    const older = save('_autosave1.zip', {
      kind: 'autosave',
      modified_at: '2026-08-11T01:00:00+10:00',
    });
    const newer = save('_AUTOSAVE2.ZIP', { kind: 'autosave', configured: true });
    const named = save('autosave1.zip', { warning: 'Check this file.' });
    const partial = save('base.tmp.zip', { kind: 'temporary' });
    const custom = save('_autosave-final.zip');
    const { groups, size, summary, current } = groupCatalogue(
      catalogue('archive', [older, partial, named, newer, custom]),
    );
    expect(groups.map(({ name, items }) => [name, items.map(({ row }) => row)])).toEqual([
      ['Named saves', [named, custom]],
      ['Autosaves', [newer, older]],
      ['Temporary files', [partial]],
    ]);
    expect(current).toBe(newer);
    expect(summary).toBe('5 saves');
    expect(size).toBe(5);
  });

  it('counts terrain once and distinguishes the configured save from protected terrain', () => {
    const terrain = save('Moon', { world: 'Moon', kind: 'terrain', configured: true });
    const current = save('Base', { world: 'Moon', configured: true });
    const other = save('Base', { world: 'Earth', id: 'other' });
    const view = groupCatalogue(catalogue('terrain', [terrain, current, other]));
    expect(view.current).toBe(current);
    expect(view.groups[0]?.terrain).toBe(terrain);
    expect(view.byId.get(current.id)?.terrain).toBe(terrain);
    expect(view.byId.get(other.id)?.terrain).toBeUndefined();
    expect(view.groups[0]?.items).toEqual([view.byId.get(current.id)]);
    expect(view.size).toBe(3);
    expect(view.summary).toBe('2 saves');
    expect(view.grouped).toBe('2 worlds');
    expect(fullName(other)).toBe('Earth / Base');
  });

  it('preserves session identity and unknown live sizes', () => {
    const live = save('A/B/base.sav', { world: 'A/B', size_bytes: null });
    expect(displayName(live)).toBe('base.sav');
    expect(fullName(live)).toBe('A/B / base.sav');
    const view = groupCatalogue(catalogue('live', [live]));
    expect(view.grouped).toBe('1 session');
    expect(view.size).toBeNull();
    expect(view.single).toBe(false);
  });

  it('keeps nested world names intact and orders without mutating the response', () => {
    const older = save('A/B', { modified_at: '2025-01-01T00:00:00Z' });
    const newer = save('C');
    const input = catalogue('world', [older, newer]);
    const view = groupCatalogue(input);
    expect(view.single).toBe(true);
    expect(view.groups[0]?.items.map(({ row }) => row)).toEqual([newer, older]);
    expect(input.rows).toEqual([older, newer]);
    expect(displayName(older)).toBe('A/B');
  });

  it('keeps terrain accessible without counting it as a save', () => {
    const terrain = save('Moon', { world: 'Moon', kind: 'terrain' });
    const view = groupCatalogue(catalogue('terrain', [terrain]));
    expect(view.byId.get(terrain.id)?.row).toBe(terrain);
    expect(view.groups[0]?.items).toHaveLength(0);
    expect(view.grouped).toBe('1 world');
    expect(view.summary).toBe('0 saves');
  });

  it('rejects ambiguous identifiers across groups', () => {
    const rows = [save('Main', { world: 'Moon' }), save('Main', { world: 'Earth' })];
    expect(() => groupCatalogue(catalogue('terrain', rows))).toThrow('Duplicate save ID');
  });

  it('rejects invalid timestamps before rendering a partial catalogue', () => {
    const invalid = save('Main', { modified_at: 'invalid' });
    expect(() => groupCatalogue(catalogue('world', [invalid]))).toThrow(
      'Invalid modification time',
    );
  });

  it('highlights just one changed character within the same world', () => {
    const first = save('MyMeaton', { world: 'Moon' });
    expect(difference(first, save('MyMeeton', { world: 'Moon' }))).toEqual({
      before: 'Moon / MyMe',
      char: 'a',
      after: 'ton',
    });
    expect(difference(first, save('MyMeeton', { world: 'Earth' }))).toBeUndefined();
    expect(difference(first, save('MyMeaton2', { world: 'Moon' }))).toBeUndefined();
  });
});

describe('reviewed imports', () => {
  function preview(...filenames: string[]): Preview {
    return {
      upload_id: 'b'.repeat(32),
      revision: 'a'.repeat(64),
      filenames,
      suggested: { kind: 'files' },
      includes_save: true,
      includes_terrain: false,
      matching_terrain: false,
      expires_at: '2026-08-11T00:30:00Z',
    };
  }

  it('requires both matching package IDs, independently of upload order', () => {
    const config = save('config.sii', { kind: 'package', id: 'one' });
    const data = save('data.dat', { kind: 'package', id: 'two' });
    const pair = preview(data.name, config.name);
    expect(reviewImport([config, data], pair, pair.suggested).replacements).toEqual([config, data]);
  });

  it('rejects ambiguous live replacements across sessions', () => {
    const a = save('North/a.sav', { world: 'North' });
    const b = save('South/a.sav', { world: 'South' });
    const file = preview('a.sav');
    expect(reviewImport([a], file, file.suggested).replacements).toEqual([a]);
    const review = reviewImport([a, b], file, file.suggested);
    expect(review.replacements).toEqual([]);
    expect(review.conflict).toContain('multiple sessions');
  });

  it('only offers reuse for matching combined terrain and never replaces 7D2D data', () => {
    const world = 'Moon';
    const rows = [save(world, { world, kind: 'terrain' }), save('Main', { world })];
    const destination = { kind: 'terrain', world, save: 'Base', reuse_terrain: false } as const;
    const staged = { ...preview('base.zip'), suggested: destination, includes_terrain: true };
    expect(reviewImport(rows, staged, destination).conflict).toContain('cannot be replaced');
    const matched = { ...staged, matching_terrain: true };
    expect(canReuseTerrain(matched)).toBe(true);
    expect(canReuseTerrain({ ...matched, includes_save: false })).toBe(false);
    expect(reviewImport(rows, matched, destination)).toEqual({ replacements: [] });
    expect(reviewImport(rows, matched, { ...destination, save: 'Main' }).conflict).toContain(
      'save already exists',
    );
  });
});
