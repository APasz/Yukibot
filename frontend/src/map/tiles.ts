import type * as Leaflet from 'leaflet';
import type { operations } from '../generated/api';
import limits from '../generated/map-limits.json';
import L from './leaflet';
import { apiUrl, fetchJson, MAP_REQUEST_TIMEOUT_MS } from './api';
import { validateTileIndex } from '../generated/map-validator';
import type { TileIndex, World } from './types';

const tileBuffer = 2;
const tileIndex = (index: number) =>
  Math.max(limits.minTileIndex, Math.min(limits.maxTileIndex, index));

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
type TilePosition = Pick<Leaflet.Point, 'x' | 'y'>;
export type TileRefresh = 'move' | 'revalidate';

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

function contains(area: TileArea, zoom: number, min: TilePosition, max = min): boolean {
  return (
    zoom === area.zoom &&
    min.x >= area.min_x &&
    max.x <= area.max_x &&
    min.y >= area.min_y &&
    max.y <= area.max_y
  );
}

const tileKey = (zoom: number, { x, y }: TilePosition) => `${zoom}/${x}_${y}`;

function validatePage(area: TileArea, index: unknown, etag: string | null): IndexPage {
  if (!validateTileIndex(index) || index.zoom !== area.zoom)
    throw new Error('Tile index is invalid.');
  const revisions = new Map<string, string>();
  for (const tile of index.tiles) {
    if (!tile.revision || !contains(area, index.zoom, tile))
      throw new Error('Tile index is invalid.');
    const key = tileKey(index.zoom, tile);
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
  private pendingRequest: {
    area: TileArea;
    controller: AbortController;
    result: Promise<void>;
  } | null = null;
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
      keepBuffer: tileBuffer,
    });
    this.on('tileunload', (event: Leaflet.TileEvent) => {
      const key = tileKey(event.coords.z, event.coords);
      const tile = this.visible.get(key);
      if (tile?.element === event.tile) {
        tile.ready = null;
        this.cancelImage(tile);
        this.setTileFailed(tile, false);
        this.visible.delete(key);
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
    const key = tileKey(coords.z, coords);
    this.visible.set(key, tile);
    if (!this.lastArea) return element;
    const revision = this.revisions.get(key);
    if (revision) this.updateTile(tile, revision);
    else if (contains(this.lastArea, coords.z, coords)) {
      // Leaflet registers the tile after createTile returns.
      queueMicrotask(() => this.completeTile(tile));
    }
    return element;
  }

  private completeTile(tile: VisibleTile, error?: Error): void {
    if (this.request.signal.aborted || !tile.ready) return;
    const done = tile.ready;
    if (!error) tile.ready = null;
    done(error, tile.element);
  }

  override onRemove(map: Leaflet.Map): this {
    this.request.abort();
    this.cancelRefresh();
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
    const wasHealthy = this.failedTiles === 0;
    tile.failed = failed;
    this.failedTiles += failed ? 1 : -1;
    if (wasHealthy !== (this.failedTiles === 0)) this.reportHealth();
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
    };
    const fail = (message: string) => {
      if (this.request.signal.aborted || tile.pending !== image) return;
      this.cancelImage(tile);
      this.setTileFailed(tile, true);
      this.completeTile(tile, new Error(message));
    };
    image.onerror = () => fail('Map tile could not be loaded.');
    tile.timer = window.setTimeout(fail, MAP_REQUEST_TIMEOUT_MS, 'Map tile request timed out.');
    image.src = apiUrl(
      this.baseUrl,
      `/worlds/${encodeURIComponent(this.world.name)}/tiles/${tile.coords.z}/${tile.coords.x}_${tile.coords.y}.png`,
      { revision },
    );
  }

  get refreshing() {
    return this.pendingRequest !== null;
  }

  cancelRefresh() {
    this.pendingRequest?.controller.abort();
    this.pendingRequest = null;
    this.lastArea = null;
    for (const tile of this.visible.values()) this.cancelImage(tile);
  }

  async refresh(map: Leaflet.Map, reason: TileRefresh = 'revalidate'): Promise<void> {
    const size = map.getSize();
    if (size.x <= 0 || size.y <= 0) return;
    const mapZoom = map.getZoom();
    const zoom = Math.min(this.world.zoom.max, Math.max(0, Math.round(mapZoom)));
    const tileSize = this.getTileSize();
    // Match GridLayer's pixel rounding at native zoom, including overzoom.
    const center = map.project(map.getCenter(), zoom).floor();
    const halfSize = size.multiplyBy(map.getZoomScale(zoom, mapZoom) / 2);
    const min = {
      x: tileIndex(Math.floor((center.x - halfSize.x) / tileSize.x)),
      y: tileIndex(Math.floor((center.y - halfSize.y) / tileSize.y)),
    };
    const max = {
      x: tileIndex(Math.ceil((center.x + halfSize.x) / tileSize.x) - 1),
      y: tileIndex(Math.ceil((center.y + halfSize.y) / tileSize.y) - 1),
    };
    const pending = this.pendingRequest;
    if (pending) {
      if (contains(pending.area, zoom, min, max)) return pending.result;
      pending.controller.abort();
      this.pendingRequest = null;
    }
    // Keep the page URLs (and their ETags) stable while the padding covers the view.
    const covered = this.lastArea && contains(this.lastArea, zoom, min, max) ? this.lastArea : null;
    if (reason === 'move' && covered && !this.failedTiles) {
      if (this.isLoading()) this.refreshVisible(covered);
      return;
    }
    // A sub-tile pan can change the span by one. Trim larger excess on the next poll.
    const maxPadding = tileBuffer * 2 + 1;
    const reuse =
      covered &&
      covered.max_x - covered.min_x <= max.x - min.x + maxPadding &&
      covered.max_y - covered.min_y <= max.y - min.y + maxPadding;
    const area = reuse
      ? covered
      : {
          zoom,
          min_x: tileIndex(min.x - tileBuffer),
          max_x: tileIndex(max.x + tileBuffer),
          min_y: tileIndex(min.y - tileBuffer),
          max_y: tileIndex(max.y + tileBuffer),
        };
    const controller = new AbortController();
    const result = this.loadIndex(area, controller);
    this.pendingRequest = { area, controller, result };
    return result;
  }

  private async loadIndex(area: TileArea, controller: AbortController) {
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
        const result = await fetchJson(url, {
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
        if (next.size === 1) this.revisions = page.revisions;
        else {
          this.revisions = new Map();
          for (const { revisions } of next.values())
            for (const [key, revision] of revisions) this.revisions.set(key, revision);
        }
      }
      const resume = this.lastArea === null;
      this.lastArea = area;
      if (changed || resume || this.failedTiles || this.isLoading()) this.refreshVisible(area);
      this.onBounds(page.bounds);
      this.reportHealth();
    } catch (error) {
      if (!controller.signal.aborted && !this.request.signal.aborted) throw error;
    } finally {
      if (this.pendingRequest?.controller === controller) this.pendingRequest = null;
    }
  }

  private refreshVisible(area: TileArea): void {
    for (const [key, tile] of this.visible) {
      if (!contains(area, tile.coords.z, tile.coords)) {
        // Leaflet can retain previous levels until all their tile callbacks settle.
        this.cancelImage(tile);
        this.setTileFailed(tile, false);
        if (tile.ready) this.completeTile(tile);
        continue;
      }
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
