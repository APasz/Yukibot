import type { components } from '../../../generated/api';

type Schemas = components['schemas'];
export type Blueprint = ReturnType<typeof indexBlueprint>;
export type BlueprintFile = Schemas['NodeBlueprintFileEntry'];
export type Mutation = Schemas['NodeBlueprintMutationResult'];
export type Selection = Schemas['BlueprintSelection'];
export type Filter = 'all' | 'paired' | 'single' | 'mine';
export type Order = 'recent' | 'name' | 'reverse' | 'size';
export type Part = 'module' | 'config';

export const pageSize = 12;
const names = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });
const moduleExtension = '.sbp';
const configExtension = '.sbpcfg';
export const extensions = [moduleExtension, configExtension].join(',');

export function filePart(file: File): Part | undefined {
  const name = file.name.toLowerCase();
  if (name.endsWith(moduleExtension)) return 'module';
  if (name.endsWith(configExtension)) return 'config';
}

export function indexBlueprint(row: Schemas['NodeBlueprintEntry']) {
  const config = row.config_file;
  return {
    ...row,
    title: row.label.slice(0, -moduleExtension.length),
    totalBytes: row.size_bytes + (config?.size_bytes ?? 0),
    modified: Date.parse(row.modified_at),
    searchText: [
      row.label,
      config?.label,
      row.uploaded_by_display_name,
      config?.uploaded_by_display_name,
    ]
      .join(' ')
      .toLowerCase(),
  };
}

export function uploader(file: BlueprintFile) {
  if (file.ownership_conflict) return 'Ownership conflict';
  if (file.uploaded_by_you) return 'Uploaded by you';
  return file.uploaded_by_display_name
    ? 'Uploaded by ' + file.uploaded_by_display_name
    : 'Uploader unknown';
}

const compare: Record<Order, (a: Blueprint, b: Blueprint) => number> = {
  recent: (a, b) => b.modified - a.modified,
  name: (a, b) => names.compare(a.title, b.title),
  reverse: (a, b) => names.compare(b.title, a.title),
  size: (a, b) => b.totalBytes - a.totalBytes,
};

export function ordered(rows: readonly Blueprint[], order: Order) {
  return [...rows].sort(compare[order]);
}

export function search(rows: readonly Blueprint[], query: string, filter: Filter) {
  const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (filter === 'all' && !terms.length) return rows;
  return rows.filter((row) => {
    const config = row.config_file;
    if (
      (filter === 'paired' && !config) ||
      (filter === 'single' && config) ||
      (filter === 'mine' && !row.uploaded_by_you && !config?.uploaded_by_you)
    )
      return false;
    return terms.every((term) => row.searchText.includes(term));
  });
}

/** The node validates names and collisions again under the shared storage lock. */
export function review(files: readonly File[], rows: readonly Blueprint[]) {
  if (!files.length) return;
  if (files.length > 2) return 'Choose up to two files.';
  const module = files.find((file) => filePart(file) === 'module');
  const config = files.find((file) => filePart(file) === 'config');
  if (!module) return 'Choose a .sbp module to upload.';
  if (files.length !== (config ? 2 : 1))
    return 'Choose one module and at most one matching config.';
  const stem = module.name.slice(0, -moduleExtension.length);
  if (!stem || /^[\s.]|[ .]$|['<>:"|?*\\/\x00-\x1f]/.test(stem))
    return 'Check the module filename.';
  if (config && config.name.slice(0, -configExtension.length) !== stem)
    return 'The config must be named ' + stem + configExtension + '.';
  if (rows.some((row) => row.title === stem))
    return 'A blueprint named ' + stem + ' already exists.';
}

export function deletion(row: Blueprint, part: Part) {
  const config = row.config_file;
  if (part === 'config') {
    if (!config) throw new Error('This blueprint has no config.');
    return {
      target: config,
      files: [config],
      label: 'Delete config',
      title: 'Delete config only?',
    };
  }
  return {
    target: row,
    files: config ? [row, config] : [row],
    label: config ? 'Delete both files' : 'Delete module',
    title: 'Delete blueprint?',
  };
}
