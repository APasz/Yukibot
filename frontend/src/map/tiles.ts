import type * as Leaflet from 'leaflet';
import type { operations } from '../generated/api';
import limits from '../generated/map-limits.json';
import L from './leaflet';
import { apiUrl, fetchJson, MAP_REQUEST_TIMEOUT_MS } from './api';
import { isBounds } from './coordinates';
import type { TileIndex, World } from './types';

interface VisibleTile {
  element: HTMLElement;
  coords: Leaflet.Coords;
  revision: string | null;
  pending: HTMLImageElement | null;
  desiredRevision: string | null;
  failed: boolean;
  timer: number | null;
  ready: Leaflet.DoneCallback | null;
}

type TileArea = operations['workspace_map_index']['parameters']['query'];
type TilePosition = Pick<Leaflet.Coords, 'x' | 'y' | 'z'>;

interface IndexPage {
  etag: string | null;
  revisions: Map<string, string>;
  bounds: TileIndex['bounds'];
}

function* pages(area: TileArea): Generator<TileArea> {
  const width = Math.min(area.max_x - area.min_x + 1, limits.maxViewportTiles);
  const height = Math.floor(limits.maxViewportTiles / width);
  for (let x = area.min_x; x <= area.max_x; x += width) {
    for (let y = area.min_y; y <= area.max_y; y += height) {
      yield {
        zoom: area.zoom,
        min_x: x,
        max_x: Math.min(area.max_x, x + width - 1),
        min_y: y,
        max_y: Math.min(area.max_y, y + height - 1),
      };
    }
  }
}

function contains(area: TileArea, coords: TilePosition): boolean {
  return (
    coords.z === area.zoom &&
    coords.x >= area.min_x &&
    coords.x <= area.max_x &&
    coords.y >= area.min_y &&
    coords.y <= area.max_y
  );
}

const tileKey = (coords: TilePosition) => `${coords.z}/${coords.x}_${coords.y}`;

function validatePage(area: TileArea, index: TileIndex, etag: string | null): IndexPage {
  if (
    index.zoom !== area.zoom ||
    !Array.isArray(index.tiles) ||
    (index.bounds !== null && !isBounds(index.bounds))
  )
    throw new Error('Tile index is invalid.');
  const revisions = new Map<string, string>();
  for (const tile of index.tiles) {
    if (
      !tile ||
      !Number.isInteger(tile.x) ||
      !Number.isInteger(tile.y) ||
      typeof tile.revision !== 'string' ||
      !tile.revision
    )
      throw new Error('Tile index is invalid.');
    const coords = { x: tile.x, y: tile.y, z: index.zoom };
    if (!contains(area, coords)) throw new Error('Tile index is invalid.');
    const key = tileKey(coords);
    if (revisions.has(key)) throw new Error('Tile index contains duplicate tiles.');
    revisions.set(key, tile.revision);
  }
  return { revisions, bounds: index.bounds, etag };
}

/** Keep each last good image until its revision's replacement has loaded. */
export class MapTileLayer extends L.GridLayer {
  private readonly visible = new Map<string, VisibleTile>();
  private revisions = new Map<string, string>();
  private readonly request = new AbortController();
  private failedTiles = 0;
  private pendingRequest: AbortController | null = null;
  private lastArea: TileArea | null = null;
  private indexPages = new Map<string, IndexPage>();

  constructor(
    private readonly baseUrl: string,
    private readonly world: World,
    private readonly onBounds: (bounds: TileIndex['bounds']) => void,
    private readonly onHealth: (failed: boolean) => void,
  ) {
    super({
      tileSize: world.tile_size,
      minZoom: 0,
      maxNativeZoom: world.zoom.max,
      maxZoom: world.zoom.max + world.zoom.extra,
      noWrap: true,
      updateWhenZooming: false,
      keepBuffer: 2,
    });
    this.on('tileunload', (event: Leaflet.TileEvent) => {
      const key = tileKey(event.coords);
      const tile = this.visible.get(key);
      if (tile?.element === event.tile) {
        this.cancelImage(tile);
        this.setTileFailed(tile, false);
        this.visible.delete(key);
        this.reportHealth();
      }
    });
  }

  override createTile(coords: Leaflet.Coords, done: Leaflet.DoneCallback): HTMLElement {
    const element = document.createElement('div');
    const tile: VisibleTile = {
      element,
      coords,
      revision: null,
      pending: null,
      desiredRevision: null,
      failed: false,
      timer: null,
      ready: done,
    };
    const key = tileKey(coords);
    this.visible.set(key, tile);
    const revision = this.revisions.get(key);
    if (revision) this.updateTile(tile, revision);
    else if (this.lastArea && contains(this.lastArea, coords)) {
      // Leaflet registers the tile after createTile returns.
      queueMicrotask(() => this.completeTile(tile));
    }
    return element;
  }

  private completeTile(tile: VisibleTile, error?: Error): void {
    if (this.request.signal.aborted || this.visible.get(tileKey(tile.coords)) !== tile) return;
    const done = tile.ready;
    if (!error) tile.ready = null;
    done?.(error, tile.element);
  }

  override onRemove(map: Leaflet.Map): this {
    this.request.abort();
    this.pendingRequest?.abort();
    for (const tile of this.visible.values()) this.cancelImage(tile);
    this.visible.clear();
    this.failedTiles = 0;
    return super.onRemove(map);
  }

  private cancelImage(tile: VisibleTile): void {
    if (tile.timer !== null) {
      window.clearTimeout(tile.timer);
      tile.timer = null;
    }
    if (!tile.pending) return;
    tile.pending.onload = tile.pending.onerror = null;
    tile.pending.removeAttribute('src');
    tile.pending = null;
    tile.desiredRevision = null;
  }

  private reportHealth(): void {
    if (!this.request.signal.aborted) this.onHealth(this.failedTiles > 0);
  }

  private setTileFailed(tile: VisibleTile, failed: boolean): void {
    if (tile.failed === failed) return;
    tile.failed = failed;
    this.failedTiles += failed ? 1 : -1;
  }

  private updateTile(tile: VisibleTile, revision: string): void {
    if (revision === tile.desiredRevision) return;
    this.cancelImage(tile);
    if (revision === tile.revision) {
      this.setTileFailed(tile, false);
      return;
    }
    const image = new Image();
    tile.pending = image;
    tile.desiredRevision = revision;
    image.alt = '';
    image.style.width = image.style.height = '100%';
    image.onload = () => {
      if (this.request.signal.aborted || tile.pending !== image) return;
      tile.element.replaceChildren(image);
      tile.revision = revision;
      if (tile.timer !== null) window.clearTimeout(tile.timer);
      tile.timer = null;
      tile.pending = null;
      tile.desiredRevision = null;
      image.onload = image.onerror = null;
      this.setTileFailed(tile, false);
      this.completeTile(tile);
      this.reportHealth();
    };
    image.onerror = () => {
      if (this.request.signal.aborted || tile.pending !== image) return;
      this.cancelImage(tile);
      this.setTileFailed(tile, true);
      this.completeTile(tile, new Error('Map tile could not be loaded.'));
      this.reportHealth();
    };
    tile.timer = window.setTimeout(() => {
      this.cancelImage(tile);
      this.setTileFailed(tile, true);
      this.completeTile(tile, new Error('Map tile request timed out.'));
      this.reportHealth();
    }, MAP_REQUEST_TIMEOUT_MS);
    image.src = apiUrl(
      this.baseUrl,
      `/worlds/${encodeURIComponent(this.world.name)}/tiles/${tile.coords.z}/${tile.coords.x}_${tile.coords.y}.png`,
      { revision },
    );
  }

  async refresh(map: Leaflet.Map): Promise<void> {
    const zoom = Math.min(this.world.zoom.max, Math.max(0, Math.round(map.getZoom())));
    const tileSize = this.getTileSize();
    const center = map.project(map.getCenter(), zoom);
    const halfSize = map.getSize().multiplyBy(map.getZoomScale(zoom, map.getZoom()) / 2);
    const bounds = L.bounds(center.subtract(halfSize), center.add(halfSize));
    if (!bounds.min || !bounds.max) return;
    const area = {
      zoom,
      min_x: Math.floor(bounds.min.x / tileSize.x) - 2,
      max_x: Math.floor((bounds.max.x - 1) / tileSize.x) + 2,
      min_y: Math.floor(bounds.min.y / tileSize.y) - 2,
      max_y: Math.floor((bounds.max.y - 1) / tileSize.y) + 2,
    };
    this.pendingRequest?.abort();
    const controller = new AbortController();
    this.pendingRequest = controller;
    try {
      const signal = AbortSignal.any([this.request.signal, controller.signal]);
      const next = new Map<string, IndexPage>();
      let changed = false;
      let page: IndexPage | undefined;
      for (const range of pages(area)) {
        const url = apiUrl(
          this.baseUrl,
          `/worlds/${encodeURIComponent(this.world.name)}/tiles/index`,
          range,
        );
        const cached = this.indexPages.get(url);
        const result = await fetchJson<TileIndex>(url, {
          signal,
          headers: cached?.etag ? { 'If-None-Match': cached.etag } : {},
        });
        if (signal.aborted) return;
        page = result ? validatePage(range, result.data, result.etag) : cached;
        if (!page) throw new Error('Tile index response is missing.');
        if (result) changed = true;
        next.set(url, page);
      }
      if (!page) return;
      // Publish only after every page has passed validation.
      changed ||= next.size !== this.indexPages.size;
      if (changed) {
        this.indexPages = next;
        this.lastArea = area;
        if (next.size === 1) this.revisions = page.revisions;
        else {
          this.revisions = new Map();
          for (const { revisions } of next.values())
            for (const [key, revision] of revisions) this.revisions.set(key, revision);
        }
      }
      if (changed || this.failedTiles) this.refreshVisible(area);
      this.onBounds(page.bounds);
      this.reportHealth();
    } catch (error) {
      if (!controller.signal.aborted && !this.request.signal.aborted) throw error;
    } finally {
      if (this.pendingRequest === controller) this.pendingRequest = null;
    }
  }

  private refreshVisible(area: TileArea): void {
    for (const [key, tile] of this.visible) {
      if (!contains(area, tile.coords)) continue;
      const revision = this.revisions.get(key);
      if (revision) {
        this.updateTile(tile, revision);
      } else {
        this.cancelImage(tile);
        if (tile.revision) tile.element.replaceChildren();
        tile.revision = null;
        this.setTileFailed(tile, false);
        if (tile.ready) this.completeTile(tile);
      }
    }
  }
}
