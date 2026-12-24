import limits from '../generated/map-limits.json';
import type * as L from 'leaflet';
import type { Coordinate, World } from './types';

function isCoordinate(value: unknown): value is Coordinate {
  return (
    value !== null &&
    typeof value === 'object' &&
    'x' in value &&
    'z' in value &&
    typeof value.x === 'number' &&
    typeof value.z === 'number' &&
    Number.isFinite(value.x) &&
    Number.isFinite(value.z) &&
    Math.abs(value.x) <= Number.MAX_SAFE_INTEGER &&
    Math.abs(value.z) <= Number.MAX_SAFE_INTEGER
  );
}

/** At native zoom one world unit corresponds to one tile pixel. */
export function navigable(world: World, point: Coordinate): boolean {
  const x = Math.floor(point.x / world.tile_size);
  const y = Math.floor((world.north_positive ? -point.z : point.z) / world.tile_size);
  return (
    x >= limits.minTileIndex &&
    x <= limits.maxTileIndex &&
    y >= limits.minTileIndex &&
    y <= limits.maxTileIndex
  );
}

export const toLatLng = (world: World, point: Coordinate): L.LatLngTuple => [
  (world.north_positive ? point.z : -point.z) * world.scale,
  point.x * world.scale,
];

export const toPoint = (world: World, point: L.LatLng): Coordinate => ({
  x: point.lng / world.scale,
  z: (world.north_positive ? point.lat : -point.lat) / world.scale,
});

export function formatCoordinates(world: Pick<World, 'north_positive'>, point: Coordinate): string {
  const north = Math.round(world.north_positive ? point.z : -point.z);
  const east = Math.round(point.x);
  return `${Math.abs(north)} ${north < 0 ? 'S' : 'N'} · ${Math.abs(east)} ${east < 0 ? 'W' : 'E'}`;
}

export function snapLinePoint(anchor: Coordinate, point: Coordinate): Coordinate {
  const x = point.x - anchor.x;
  const z = point.z - anchor.z;
  if (Math.abs(x) > Math.abs(z) * 2) return { x: point.x, z: anchor.z };
  if (Math.abs(z) > Math.abs(x) * 2) return { x: anchor.x, z: point.z };
  const diagonal = Math.max(Math.abs(x), Math.abs(z));
  return { x: anchor.x + Math.sign(x) * diagonal, z: anchor.z + Math.sign(z) * diagonal };
}

export interface SavedView extends Coordinate {
  zoom: number;
}

export function readView(key: string, world: World): SavedView | null {
  try {
    const raw: unknown = JSON.parse(localStorage.getItem(key) ?? 'null');
    if (!isCoordinate(raw) || !navigable(world, raw) || !('zoom' in raw)) return null;
    if (
      typeof raw.zoom !== 'number' ||
      !Number.isInteger(raw.zoom) ||
      raw.zoom < 0 ||
      raw.zoom > world.zoom.max + world.zoom.extra
    )
      return null;
    return { x: raw.x, z: raw.z, zoom: raw.zoom };
  } catch {
    return null;
  } // Remembering a view is optional when browser storage is unavailable.
}

export function writeView(key: string, view: SavedView): void {
  try {
    localStorage.setItem(key, JSON.stringify(view));
  } catch {
    /* Storage can be disabled or full. */
  }
}

/** Keep the ruler at a readable 1, 2 or 5 times a power of ten. */
export function scaleBar(world: World, zoom: number, maxWidth = 84) {
  const pixelsPerMetre = world.scale * 2 ** zoom;
  const capacity = maxWidth / pixelsPerMetre;
  const unit = 10 ** Math.floor(Math.log10(capacity));
  const metres = unit * (5 * unit <= capacity ? 5 : 2 * unit <= capacity ? 2 : 1);
  return { metres, width: metres * pixelsPerMetre };
}
