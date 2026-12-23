import { ChangeSet, Text } from '@codemirror/state';
import { describe, expect, it } from 'vitest';
import { changes, restoreLine } from './changes';
import {
  checkPath,
  dividerDepth,
  downloadUrl,
  existing,
  firstVisibleFile,
  indexCatalogue,
  newFile,
  tree,
  visibleGroups,
  type Catalogue,
  type Document,
  type Entry,
  type Root,
} from './catalogue';
import { Draft } from './draft.svelte';

const root: Root = {
  id: 'scripts',
  label: 'Server Scripts',
  mode: 'tree',
  can_download: true,
  can_create: true,
  kind: 'mod',
  suffixes: ['.js'],
};
const server: Root = {
  ...root,
  id: 'server',
  label: 'Server',
  mode: 'file',
  kind: 'game',
  can_create: false,
};
function entry(path: string, group = root): Entry {
  return {
    id: 'opaque:' + path,
    kind: group.kind,
    root_id: group.id,
    root_label: group.label,
    relative_path: path,
    modified_at: '2026-12-01T00:00:00Z',
    size_bytes: 15,
    actions: ['read', 'write'],
    disabled: {},
  };
}
const file = entry('a/main.js');
const files = [
  existing(entry('server.properties', server)),
  existing(file),
  existing(entry('a/nested/main.js')),
  existing(entry('test.js')),
];
describe('config catalogue', () => {
  it('only bypasses Files when the editor exposes every available action', () => {
    const only = entry('server.properties', server);
    const catalogue: Catalogue = {
      app_name: 'example',
      app_friendly: 'Example',
      node: 'erin',
      roots: [server],
      configs: [only],
      max_bytes: 1024,
      can_manage_mod_settings: false,
    };
    expect(indexCatalogue(catalogue).direct?.entry).toBe(only);
    expect(
      indexCatalogue({ ...catalogue, configs: [{ ...only, actions: [] }] }).direct,
    ).toBeUndefined();
    expect(indexCatalogue({ ...catalogue, roots: [server, root] }).direct).toBeUndefined();
    expect(indexCatalogue({ ...catalogue, can_manage_mod_settings: true }).direct).toBeUndefined();
  });
  it('groups by root and path, preserving guide continuity only between siblings', () => {
    const view = tree([root, server], files, new Set([files[2]!.key]), '', '');
    expect(view.count).toBe(4);
    expect(view.roots[0]).toMatchObject({ count: 3, bytes: 45, dirty: 1 });
    const [game, mods] = visibleGroups(view.roots, () => true);
    expect(game?.kind).toBe('game');
    expect(mods?.rows.map((r) => [r.item.name, dividerDepth(r.ends)])).toEqual([
      ['Server Scripts', 0],
      ['a', 1],
      ['nested', 2],
      ['main.js', 2],
      ['main.js', 1],
      ['test.js', 0],
    ]);
    expect(visibleGroups(view.roots, () => false)[1]?.rows).toHaveLength(1);
  });
  it('matches ancestor folders, keeps empty create targets, and never merges sources', () => {
    const other = { ...root, id: 'client' };
    expect(tree([root, other], files, new Set(), '', '').roots).toHaveLength(2);
    const match = tree([root, other], files, new Set(), root.id, 'nested/');
    expect(firstVisibleFile(visibleGroups(match.roots, () => true))?.path).toBe('a/nested/main.js');
    expect(match.count).toBe(1);
    expect(tree([root, other], files, new Set(), other.id, 'main').roots).toHaveLength(0);
  });
  it('opens the first visible, readable search match in tree order', () => {
    const flat = existing(entry('a.js'));
    const oversized = existing({ ...entry('nested/large.js'), actions: [] });
    const nested = existing(entry('nested/next.js'));
    const matches = (dirty: ReadonlySet<string>) =>
      tree([root], [flat, oversized, nested], dirty, '', 'js').roots;
    const roots = matches(new Set());
    expect(firstVisibleFile(visibleGroups(roots, () => true))).toBe(nested);
    expect(firstVisibleFile(visibleGroups(roots, (key) => key.endsWith('/')))).toBe(flat);
    expect(firstVisibleFile(visibleGroups(roots, () => false))).toBeUndefined();
    const pending = matches(new Set([oversized.key]));
    expect(firstVisibleFile(visibleGroups(pending, () => true))).toBe(oversized);
  });
  it('checks paths against the selected root and existing drafts', () => {
    expect(checkPath(root, 'new/file.js', files)).toBeUndefined();
    for (const path of [
      '../bad.js',
      'new/file.json',
      '.hidden.js',
      'a/main.js',
      '/bad.js',
      'a//bad.js',
    ])
      expect(checkPath(root, path, files)).toBeTruthy();
    expect(checkPath({ ...root, mode: 'directory' }, 'a/new.js', files)).toBeTruthy();
    expect(checkPath(root, 'new.js', [newFile(root, 'new.js')])).toBeTruthy();
    expect(checkPath(root, 'test.js/nested.js', files)).toMatch(/parent folder/);
    expect(checkPath(root, 'test.js', [newFile(root, 'test.js/nested.js')])).toMatch(/folder/);
  });
  it('keeps opaque IDs out of download paths', () => {
    const instance = { node_name: 'n/1', app_name: 'a b' };
    expect(downloadUrl(instance, root, 'a/a&b.js')).toBe(
      '/api/workspace/n%2F1/a%20b/configs/download?root_id=scripts&relative_path=a%2Fa%26b.js',
    );
    expect(downloadUrl(instance, server, 'file')).toMatch(/\?root_id=server$/);
  });
});

describe('drafts', () => {
  const doc: Document = { file, content: 'x\r\ny\r\n', revision: 'a'.repeat(64) };
  it('preserves edits across refreshed revisions, even when only the destination changed', () => {
    const draft = new Draft(existing(file), doc);
    draft.text = Text.of(['x', 'z', '']);
    draft.refresh({ ...doc, warning: 'Notice' });
    expect(draft.conflict).toBe(false);
    expect(draft.content()).toBe('x\r\nz\r\n');
    draft.refresh({ ...doc, revision: 'b'.repeat(64) });
    expect(draft.conflict).toBe(true);
    expect(draft.content()).toBe('x\r\nz\r\n');
    expect(draft.original.toString()).toBe('x\ny\n');
    expect(() => draft.refresh({ ...doc, file: entry('other.js') })).toThrow(/different/);
  });
  it('refreshes clean files and treats an empty new file as unsaved', () => {
    const draft = new Draft(existing(file), doc);
    draft.refresh({ ...doc, revision: 'c'.repeat(64), content: 'new' });
    expect(draft.content()).toBe('new');
    expect(draft.pending).toBe(false);
    expect(new Draft(newFile(root, 'empty.js')).pending).toBe(true);
  });
});

describe('line review', () => {
  it('pages a large insertion without expanding it into individual edits', () => {
    const text = Text.of(Array<string>(100_001).fill(''));
    const edits = changes(Text.empty, text);
    expect(edits.length).toBe(100_000);
    expect(edits.page(99_998, 80).map((edit) => edit.line)).toEqual([99_999, 100_000]);
  });
  it('can page across hunks and distinguishes adjacent deleted lines', () => {
    const before = Text.of(['a', 'b', 'c', 'unchanged', 'd']);
    const after = Text.of(['a', 'unchanged', 'e']);
    const edits = changes(before, after);
    expect(edits.page(0, 2).map((edit) => edit.savedLine)).toEqual([2, 3]);
    expect(edits.page(1, 2).map((edit) => edit.before)).toEqual(['c', 'd']);
  });
  it.each([
    ['a', 'a\nb'],
    ['a\nb', 'a'],
    ['a\n', 'a'],
    ['', 'x'],
    ['a\nb\nc\n', 'a\nc\n'],
    ['a\nc', 'a\nb\nc'],
    ['a\n\nb', 'a\nb'],
    ['\na', '\n\n\na'],
    ['\nc\na\n\nb', '\nb'],
    ['x\ny', 'a\nb'],
    ['a\nb\nc', 'x\nb\ny'],
  ])('can restore %j from %j', (before, after) => {
    const original = Text.of(before.split('\n'));
    let text = Text.of(after.split('\n'));
    const edits = changes(original, text);
    const rows = edits.page(0, edits.length);
    for (const row of rows.reverse())
      text = ChangeSet.of(restoreLine(text, row), text.length).apply(text);
    expect(text.toString()).toBe(before);
  });
});
