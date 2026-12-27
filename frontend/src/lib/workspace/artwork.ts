import factorio from '../../../../resources/artwork/apps/factorio.webp?url';
import sevendays from '../../../../resources/artwork/apps/sevendays.webp?url';
import positions from '../../generated/banner-positions.json';
import type { Configuration, Runtime } from './model';

export type ArtworkState = Pick<Runtime, 'running' | 'player_count'> & {
  clock: Exclude<Runtime['activity'][number]['value'], string> | null;
  nodeDown: boolean;
};
type Artwork = Readonly<{ src: string; position?: string }>;
type ArtworkSource = Artwork | ((state: ArtworkState) => Artwork | null);
type ArtworkCatalog = ReadonlyMap<string, ArtworkSource>;

// Keep artwork decisions out of the renderer. A static source needs no activity lookup.
const banners: ArtworkCatalog = new Map([
  ['factorio', { src: factorio, position: positions.factorio }],
  ['sevendays', { src: sevendays, position: positions.sevendays }],
]);

export function workspaceArtwork(
  app: Pick<Configuration, 'scope' | 'install_profile'>,
  runtime: Pick<Runtime, 'running' | 'player_count' | 'activity'>,
  nodeDown: boolean,
  catalog: ArtworkCatalog = banners,
): Artwork | null {
  const source = catalog.get(`${app.scope}/${app.install_profile}`) ?? catalog.get(app.scope);
  if (typeof source !== 'function') return source ?? null;
  const clock = runtime.activity.find((item) => typeof item.value !== 'string')?.value;
  return source({
    running: runtime.running,
    player_count: runtime.player_count,
    clock: typeof clock === 'object' ? clock : null,
    nodeDown,
  });
}
