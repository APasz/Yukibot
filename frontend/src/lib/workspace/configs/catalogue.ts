import type { components } from '../../../generated/api';
import { workspaceUrl, type InstancePath } from '../api';

type Schema = components['schemas'];
export type Catalogue = Schema['ConfigCatalogue'];
export type Entry = Schema['ConfigEntry'];
export type Root = Schema['ConfigRoot'];
export type Document = Schema['ConfigDocument'];
export type ModSettings = Schema['NodeFactorioModSettings'];
export type FileAction = 'delete' | 'discard' | 'reload';
export const binaryName = 'mod-settings.dat';

export function extension(path: string) {
  return path.slice(Math.max(path.lastIndexOf('/'), path.lastIndexOf('.')) + 1).toLowerCase();
}

export type FileRef = {
  key: string;
  rootId: string;
  path: string;
  entry?: Entry;
};

export function existing(entry: Entry): FileRef {
  return { key: 'file:' + entry.id, rootId: entry.root_id, path: entry.relative_path, entry };
}

export function newFile(root: Root, path: string): FileRef {
  return { key: 'new:' + root.id + '/' + path, rootId: root.id, path };
}

/** A lone readable file can bypass Files only if no folder actions would be hidden. */
export function indexCatalogue(catalogue: Catalogue) {
  const { roots, configs, can_manage_mod_settings } = catalogue;
  const writable = roots.filter((root) => root.can_create);
  const files = configs.map(existing);
  const direct =
    files.length === 1 &&
    !can_manage_mod_settings &&
    !writable.length &&
    !roots.some((root) => root.mode !== 'file' && root.can_download) &&
    files[0]?.entry?.actions.includes('read')
      ? files[0]
      : undefined;
  return {
    catalogue,
    entries: new Map(configs.map((entry) => [entry.id, entry])),
    roots: new Map(roots.map((root) => [root.id, root])),
    writable,
    files,
    direct,
  };
}

export function downloadUrl(path: InstancePath, root: Root, relative?: string) {
  const params = new URLSearchParams({ root_id: root.id });
  if (relative && root.mode !== 'file') params.set('relative_path', relative);
  return workspaceUrl(path) + '/configs/download?' + params;
}

export function checkPath(root: Root, path: string, files: readonly FileRef[]) {
  if (!root.can_create) return 'This folder does not allow new files.';
  if (root.mode !== 'tree' && path.includes('/')) return 'Use a filename without folders.';
  if (path.split('/').some((part) => !part || part.startsWith('.') || /[\\:\x00]/.test(part)))
    return 'Use a relative path without hidden files, empty folders or parent references.';
  const lower = path.toLowerCase();
  if (root.suffixes.length && !root.suffixes.some((suffix) => lower.endsWith(suffix)))
    return 'Use one of these extensions — ' + root.suffixes.join(', ') + '.';
  const prefix = path + '/';
  for (const file of files) {
    if (file.rootId !== root.id) continue;
    if (file.path === path) return 'This file already exists.';
    if (file.path.startsWith(prefix)) return 'A folder already exists at this path.';
    if (path.startsWith(file.path + '/')) return 'A file already occupies a parent folder.';
  }
}

type Leaf = { kind: 'file'; key: string; name: string; file: FileRef; disabled: boolean };
type Folder = {
  kind: 'folder';
  key: string;
  name: string;
  root: Root;
  path: string;
  count: number;
  bytes: number;
  dirty: number;
  folders: Map<string, Folder>;
  files: Leaf[];
};
type Item = Leaf | Folder;
export type Row = {
  item: Item;
  ends: boolean[];
  expanded: boolean;
};
export type Group = { kind: Root['kind']; count: number; rows: Row[] };

export function folderKey(rootId: string, path = '') {
  return 'folder:' + rootId + '/' + path;
}

function folder(root: Root, name = root.label, path = ''): Folder {
  return {
    kind: 'folder',
    key: folderKey(root.id, path),
    root,
    path,
    name,
    count: 0,
    bytes: 0,
    dirty: 0,
    folders: new Map(),
    files: [],
  };
}

/** Index once per filter change. Folder toggles only walk the visible branches. */
export function tree(
  roots: readonly Root[],
  files: readonly FileRef[],
  dirty: ReadonlySet<string>,
  source: string,
  query: string,
) {
  const index = new Map(
    roots.filter((r) => !source || r.id === source).map((r) => [r.id, folder(r)]),
  );
  let count = 0;
  function include(parent: Folder, file: FileRef) {
    parent.count++;
    parent.bytes += file.entry?.size_bytes ?? 0;
    if (dirty.has(file.key)) parent.dirty++;
  }
  for (const file of files) {
    let parent = index.get(file.rootId);
    if (!parent || (query && !(parent.name + '/' + file.path).toLowerCase().includes(query)))
      continue;
    count++;
    const parts = file.path.split('/');
    const label = parts.pop()!;
    include(parent, file);
    for (const segment of parts) {
      let child: Folder | undefined = parent.folders.get(segment);
      if (!child) {
        child = folder(parent.root, segment, parent.path ? parent.path + '/' + segment : segment);
        parent.folders.set(segment, child);
      }
      include(child, file);
      parent = child;
    }
    // A draft can still be copied or discarded when its saved file becomes too large to open.
    const disabled = !!file.entry && !file.entry.actions.includes('read') && !dirty.has(file.key);
    parent.files.push({ kind: 'file', key: file.key, name: label, file, disabled });
  }
  return { roots: [...index.values()].filter((f) => !query || f.count), count };
}

export function firstVisibleFile(groups: readonly Group[]) {
  for (const { rows } of groups) {
    for (const { item } of rows) {
      if (item.kind === 'file' && !item.disabled) return item.file;
    }
  }
}

export function visibleGroups(
  roots: readonly Folder[],
  expanded: (key: string) => boolean,
): Group[] {
  const groups: Group[] = [];
  for (const kind of ['game', 'mod'] as const) {
    const rows: Row[] = [];
    let count = 0;
    function visit(item: Item, ends: boolean[]) {
      const open = item.kind === 'folder' && item.count > 0 && expanded(item.key);
      rows.push({ item, ends, expanded: open });
      if (!open || item.kind !== 'folder') return;
      const children = [...item.folders.values(), ...item.files];
      children.forEach((child, index) => visit(child, [...ends, index === children.length - 1]));
    }
    for (const branch of roots) {
      if (branch.root.kind !== kind) continue;
      count += branch.count;
      if (branch.root.mode === 'file') branch.files.forEach((file) => visit(file, []));
      else visit(branch, []);
    }
    if (rows.length) groups.push({ kind, count, rows });
  }
  return groups;
}

// Only continuing branches need space through the next horizontal divider.
export function dividerDepth(ends: readonly boolean[]) {
  return ends.lastIndexOf(false) + 1;
}
