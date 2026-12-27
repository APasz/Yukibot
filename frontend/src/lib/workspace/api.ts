import type { components, paths } from '../../generated/api';

export const workspacePath = '/api/workspace/{node_name}/{app_name}';
export const updatePath = `${workspacePath}/update` as const;
export const propertiesPath = `${workspacePath}/properties` as const;
export const artworkPath = `${workspacePath}/artwork` as const;
export type ArtworkSlot = components['schemas']['ArtworkSlot'];
export const settingsPath = `${workspacePath}/settings` as const;
export const sandboxPath = `${workspacePath}/sandbox` as const;
export const namesPath = `${workspacePath}/names` as const;
export const recipesSuffix = '/minecraft/recipes';
export const recipesPath = `${workspacePath}${recipesSuffix}` as const;
export const modsPath = `${workspacePath}/mods` as const;
export const metadataPath = `${modsPath}/minecraft/metadata` as const;
export const savesPath = `${workspacePath}/saves` as const;
export const blueprintsPath = `${workspacePath}/blueprints` as const;
export const configsPath = `${workspacePath}/configs` as const;
export const generationPath = `${workspacePath}/factorio/generation` as const;
export const logsPath = `${workspacePath}/logs` as const;
export const consolePath = `${workspacePath}/console` as const;
export type InstancePath = paths[typeof propertiesPath]['get']['parameters']['path'];

export function workspaceUrl(path: InstancePath) {
  return workspacePath
    .replace('{node_name}', () => encodeURIComponent(path.node_name))
    .replace('{app_name}', () => encodeURIComponent(path.app_name));
}

export function workspaceEvents(path: InstancePath, section: '' | '/console' | '/mods' = '') {
  return new URL(`${workspaceUrl(path)}${section}/events`, location.origin);
}

export function artworkLayer(path: InstancePath, slot: ArtworkSlot, digest: string) {
  return `${workspaceUrl(path)}/artwork/${slot}/layers/${encodeURIComponent(digest)}`;
}

export function artworkIcon(path: InstancePath, icon: components['schemas']['IconImage']) {
  return { src: artworkLayer(path, 'icon', icon.digest), opacity: icon.opacity };
}

export function appPage(path: InstancePath, section: 'mods' | 'artwork') {
  return `/mod-web/nodes/${encodeURIComponent(path.node_name)}/${section}/${encodeURIComponent(path.app_name)}`;
}

export const validationMessages = {
  413: 'Request too large.',
  422: 'Invalid input.',
};

/** Hidden actions have neither a grant nor a reason for being disabled. */
export function offered<A extends string>(
  row: { actions: readonly A[]; disabled: Partial<Record<A, string>> },
  action: NoInfer<A>,
) {
  return row.actions.includes(action) || !!row.disabled[action];
}
