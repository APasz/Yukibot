import { describe, expect, it } from 'vitest';
import {
  deletion,
  ordered,
  review,
  search,
  indexBlueprint,
  uploader,
  type BlueprintFile,
} from './catalogue';

function file(label: string, mine = false): BlueprintFile {
  return {
    id: 'Shared/' + label,
    relative_path: 'Shared/' + label,
    label,
    size_bytes: 42,
    size_text: '42 B',
    modified_at: '2026-12-15T14:00:00Z',
    uploaded_by_you: mine,
    uploaded_by_display_name: mine ? 'Tester' : 'Alex',
    ownership_conflict: false,
    can_delete: true,
  };
}
const pair = indexBlueprint({
  ...file('Station 10.SBP'),
  session_name: 'Shared',
  delete_requires_sudo: true,
  config_file: file('Station 10.sbpcfg', true),
});
const single = indexBlueprint({
  ...file('Station 2.sbp'),
  session_name: 'Shared',
  delete_requires_sudo: false,
  modified_at: '2026-12-16T10:00:00Z',
});
const rows = [pair, single];

describe('shared blueprint catalogue', () => {
  it('finds either uploader and keeps ownership independent of sudo rights', () => {
    expect(search(rows, 'alex Tester SBPCFG', 'mine')).toEqual([pair]);
    expect(search(rows, '', 'mine')).toEqual([pair]);
    expect(search(rows, '', 'single')).toEqual([single]);
    expect(uploader({ ...single, ownership_conflict: true })).toBe('Ownership conflict');
  });
  it('sorts by natural name, modification or combined size without mutating the response', () => {
    expect(ordered(rows, 'name')).toEqual([single, pair]);
    expect(ordered(rows, 'recent')).toEqual([single, pair]);
    expect(ordered(rows, 'size')).toEqual([pair, single]);
    expect(pair.totalBytes).toBe(84);
    expect(rows).toEqual([pair, single]);
  });
  it('orders the visible names without the extension and compares timestamps as instants', () => {
    const base = indexBlueprint({
      ...file('Station.sbp'),
      session_name: 'Shared',
      delete_requires_sudo: false,
      modified_at: '2026-12-16T00:30:00+11:00',
    });
    expect(ordered([...rows, base], 'name')).toEqual([base, single, pair]);
    expect(ordered([...rows, base], 'reverse')).toEqual([pair, single, base]);
    expect(ordered([base, pair], 'recent')).toEqual([pair, base]);
  });
  it('reviews exact stems with mixed-case extensions in either order', () => {
    const check = (...names: string[]) =>
      review(
        names.map((name) => new File(['a'], name)),
        rows,
      );
    expect(check('Works.SBP')).toBeUndefined();
    expect(check('Works.SBPCFG', 'Works.sbp')).toBeUndefined();
    expect(check('Works.sbp', 'works.sbpcfg')).toContain('Works.sbpcfg');
    expect(check('Station 10.sbp')).toContain('already exists');
    expect(check('Works.sbpcfg')).toBeTruthy();
    expect(check('Works.sbp', 'X.sbp')).toBeTruthy();
    expect(check('Works.sbp', 'X.txt')).toBeTruthy();
    expect(check('Works.sbp', 'Works.sbpcfg', 'Works.sbp')).toBeTruthy();
    expect(check('.hidden.sbp')).toBeTruthy();
  });
  it('reviews precisely the files the chosen delete target covers', () => {
    expect(deletion(pair, 'module').files).toEqual([pair, pair.config_file]);
    expect(deletion(pair, 'config').files).toEqual([pair.config_file]);
    expect(deletion(pair, 'config').target.id).toBe(pair.config_file?.id);
    expect(deletion(single, 'module').files).toEqual([single]);
    expect(() => deletion(single, 'config')).toThrow();
  });
});
