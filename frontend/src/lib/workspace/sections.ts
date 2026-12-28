import type { Configuration, Section } from './model';

export function readTab() {
  return new URLSearchParams(location.search).get('tab')?.trim().toLowerCase();
}

export function selectedSection(tabs: Configuration['tabs'], requested: string | undefined) {
  return tabs.find((tab) => tab.id === requested)?.id ?? tabs[0]?.id;
}

export function canOpenProperties(config: Configuration) {
  return config.properties || config.artwork;
}

export function requestedDrawer(config: Configuration, requested: string | undefined) {
  if (requested === 'properties' && canOpenProperties(config)) return requested;
  if (requested === 'update' && config.updates) return requested;
}

export type PanelLoader<T> = () => Promise<{ default: T }>;

/** Share the in-flight import, including its stylesheet, with the first mounted panel. */
function panel<T>(load: PanelLoader<T>): PanelLoader<T> {
  let loaded: ReturnType<typeof load> | undefined;
  return () => {
    if (!loaded) {
      loaded = load();
      // A preload may fail before DeferredPanel mounts to display its reload action.
      void loaded.catch((error) => console.error('Could not load workspace panel.', error));
    }
    return loaded;
  };
}

export const loadArtwork = panel(() => import('./Artwork.svelte'));
export const drawerLoaders = {
  properties: panel(() => import('./PropertiesDrawer.svelte')),
  update: panel(() => import('./update/UpdateDrawer.svelte')),
};

export const sectionLoaders = {
  mods: panel(() => import('./mods/Mods.svelte')),
  map: panel(() => import('../../map/MapPanel.svelte')),
  sandbox: panel(() => import('./sandbox/Sandbox.svelte')),
  recipes: panel(() => import('./recipes/Recipes.svelte')),
  names: panel(() => import('./names/Names.svelte')),
  settings: panel(() => import('./AppSettings.svelte')),
  generation: panel(() => import('./generation/Generation.svelte')),
  saves: panel(() => import('./saves/Saves.svelte')),
  blueprints: panel(() => import('./blueprints/Blueprints.svelte')),
  configs: panel(() => import('./configs/Configs.svelte')),
  console: panel(() => import('./Console.svelte')),
  chat: panel(() => import('../../Chat.svelte')),
} satisfies Record<Section, PanelLoader<unknown>>;

/** Import code only. Data requests belong to the mounted panel. */
export function preloadWorkspace(
  config: Configuration,
  view: 'artwork' | 'console' | 'map' | null,
) {
  if (view === 'artwork') return void loadArtwork();
  if (view) return void sectionLoaders[view]();
  const requested = readTab();
  const drawer = requestedDrawer(config, requested);
  if (drawer) void drawerLoaders[drawer]();
  const section = selectedSection(config.tabs, requested);
  if (section) void sectionLoaders[section]();
}
