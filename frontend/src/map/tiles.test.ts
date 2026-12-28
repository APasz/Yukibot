// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import L from './leaflet';
import type * as Leaflet from 'leaflet';
import limits from '../generated/map-limits.json';
import { MapTileLayer } from './tiles';
import type { TileIndex, World } from './types';

const world: World = {
  name: 'save-one',
  display_name: 'Save one',
  scale: 1 / 16,
  zoom: { max: 4, initial: 4, extra: 2 },
  center: { x: 0, z: 0 },
  tile_size: 128,
  bounds: null,
  north_positive: true,
  player_tracker: null,
  tiles_update_interval: 15,
};
let map: Leaflet.Map;
let images: HTMLImageElement[];
let index: TileIndex;
let unchanged = false;
let fail = false;
let requests: { url: string; options: RequestInit }[];

beforeEach(() => {
  images = [];
  requests = [];
  unchanged = fail = false;
  index = { zoom: 4, bounds: null, tiles: [{ x: 0, y: 0, revision: 'one' }] };
  const canvas = document.createElement('div');
  document.body.append(canvas);
  Object.defineProperties(canvas, { clientWidth: { value: 800 }, clientHeight: { value: 600 } });
  map = L.map(canvas, { crs: L.CRS.Simple, zoomAnimation: false, fadeAnimation: false }).setView(
    [0, 0],
    4,
  );
  vi.stubGlobal('Image', function () {
    const image = document.createElement('img');
    images.push(image);
    return image;
  });
  vi.stubGlobal(
    'fetch',
    vi.fn((url: string, options: RequestInit) => {
      requests.push({ url, options });
      if (fail) return Promise.reject(new Error('Index unavailable'));
      return Promise.resolve(
        unchanged
          ? new Response(null, { status: 304 })
          : new Response(JSON.stringify(index), { headers: { ETag: '"index-one"' } }),
      );
    }),
  );
});
afterEach(() => {
  map.remove();
  document.body.replaceChildren();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function layer() {
  const health = vi.fn();
  const layer = new MapTileLayer('/map', world, vi.fn(), health).addTo(map);
  return { layer, health };
}

it('requests only a bounded viewport index and skips every unexplored image', async () => {
  const { layer: tiles } = layer();
  await tiles.refresh(map);
  expect(requests).toHaveLength(1);
  expect(new URL(requests[0]!.url).pathname).toBe('/map/worlds/save-one/tiles/index');
  expect(images).toHaveLength(1);
  expect(images[0]!.src).toContain('/tiles/4/0_0.png?revision=one');
  expect(new URL(requests[0]!.url).searchParams.get('zoom')).toBe('4');
});

it('uses the padded index on small pans and revalidates on a poll or larger move', async () => {
  const { layer: tiles } = layer();
  index.tiles = [{ x: 4, y: 0, revision: 'edge' }];
  await tiles.refresh(map);
  expect(images).toHaveLength(0);

  map.panBy([world.tile_size, 0], { animate: false });
  await tiles.refresh(map, 'move');
  expect(requests).toHaveLength(1);
  expect(images[0]!.src).toContain('/tiles/4/4_0.png?revision=edge');
  images[0]!.dispatchEvent(new Event('load'));
  expect(tiles.isLoading()).toBe(false);

  unchanged = true;
  await tiles.refresh(map);
  expect(requests).toHaveLength(2);
  expect(requests[1]!.url).toBe(requests[0]!.url);
  expect(new Headers(requests[1]!.options.headers).get('If-None-Match')).toBe('"index-one"');
  expect(images).toHaveLength(1);
  unchanged = false;
  map.panBy([world.tile_size * 3, 0], { animate: false });
  await tiles.refresh(map, 'move');
  expect(requests).toHaveLength(3);
  expect(tiles.isLoading()).toBe(false);
});

it('shares a pending index on a small pan and cancels a trip outside the loaded area', async () => {
  const { layer: tiles } = layer();
  index.tiles = [];
  const first = tiles.refresh(map);
  map.panBy([world.tile_size, 0], { animate: false });
  await Promise.all([first, tiles.refresh(map, 'move')]);
  expect(requests).toHaveLength(1);
  expect(tiles.isLoading()).toBe(false);

  map.panBy([1400, 0], { animate: false });
  const away = tiles.refresh(map, 'move');
  map.panBy([-1400, 0], { animate: false });
  await Promise.all([away, tiles.refresh(map, 'move')]);
  expect(requests).toHaveLength(2);
  expect(requests[1]!.options.signal?.aborted).toBe(true);
  expect(tiles.refreshing).toBe(false);
  expect(tiles.isLoading()).toBe(false);
});

it('reports health for the index and when the first or last image failure changes it', async () => {
  const { layer: tiles, health } = layer();
  index.tiles.push({ x: 1, y: 0, revision: 'one' }, { x: 2, y: 0, revision: 'one' });
  await tiles.refresh(map);
  images[0]!.dispatchEvent(new Event('load'));
  images[1]!.dispatchEvent(new Event('error'));
  images[2]!.dispatchEvent(new Event('error'));
  expect(health.mock.calls).toEqual([[false], [true]]);
  unchanged = true;
  await tiles.refresh(map, 'move');
  health.mockClear();
  images[3]!.dispatchEvent(new Event('load'));
  expect(health).not.toHaveBeenCalled();
  images[4]!.dispatchEvent(new Event('load'));
  expect(health.mock.calls).toEqual([[false]]);
});

it('releases unfinished tiles when the viewport changes before the first index', async () => {
  const { layer: tiles } = layer();
  map.panBy([1400, 0], { animate: false });
  index.tiles = [];
  await tiles.refresh(map);
  expect(tiles.isLoading()).toBe(false);
});

it('stops pending images while inactive and resumes them even on a 304', async () => {
  vi.useFakeTimers();
  const { layer: tiles, health } = layer();
  await tiles.refresh(map);
  const stale = images[0]!;
  tiles.cancelRefresh();
  expect(stale.hasAttribute('src')).toBe(false);
  stale.dispatchEvent(new Event('load'));
  await vi.advanceTimersByTimeAsync(16000);
  expect(stale.isConnected).toBe(false);
  expect(health).not.toHaveBeenCalledWith(true);
  unchanged = true;
  await tiles.refresh(map);
  expect(images).toHaveLength(2);
  images[1]!.dispatchEvent(new Event('load'));
  expect(tiles.isLoading()).toBe(false);
});

it('shares a pending request for the same viewport and cancels it on a pan', async () => {
  const { layer: tiles } = layer();
  const signals: AbortSignal[] = [];
  vi.stubGlobal(
    'fetch',
    (_url: string, options: RequestInit) =>
      new Promise((_resolve, reject) => {
        const signal = options.signal!;
        signals.push(signal);
        signal.addEventListener('abort', () => reject(signal.reason));
      }),
  );
  const first = tiles.refresh(map);
  const same = tiles.refresh(map);
  expect(signals).toHaveLength(1);
  expect(signals[0]!.aborted).toBe(false);
  map.panBy([1024, 0], { animate: false });
  const moved = tiles.refresh(map);
  expect(signals).toHaveLength(2);
  expect(signals[0]!.aborted).toBe(true);
  tiles.cancelRefresh();
  await Promise.all([first, same, moved]);
});

it('keeps the padded viewport within the supported tile range', async () => {
  const { layer: tiles } = layer();
  const scale = world.scale * world.tile_size;
  map.setView([-limits.maxTileIndex * scale, limits.minTileIndex * scale], 4, { animate: false });
  index.tiles = [];
  await Promise.all([tiles.refresh(map), tiles.refresh(map, 'move')]);
  await tiles.refresh(map, 'move');
  expect(requests).toHaveLength(1);
  expect(tiles.isLoading()).toBe(false);
  const params = new URL(requests.at(-1)!.url).searchParams;
  expect(Number(params.get('min_x'))).toBe(limits.minTileIndex);
  expect(Number(params.get('max_y'))).toBe(limits.maxTileIndex);
});

it('does not allocate or download tiles for unchanged indexes', async () => {
  const { layer: tiles } = layer();
  await tiles.refresh(map);
  const image = images[0]!;
  image.dispatchEvent(new Event('load'));
  unchanged = true;
  for (let index = 0; index < 20; index++) await tiles.refresh(map);
  expect(images).toHaveLength(1);
  expect(new Headers(requests.at(-1)!.options.headers).get('If-None-Match')).toBe('"index-one"');
  expect(image.isConnected).toBe(true);
});

it('splits a large viewport into disjoint bounded pages and revalidates each one', async () => {
  const tiles = new MapTileLayer(
    '/map',
    { ...world, tile_size: limits.minTileSize },
    vi.fn(),
    vi.fn(),
  );
  const size = L.point(2048, 1080);
  vi.spyOn(map, 'getSize').mockReturnValue(size);
  index.tiles = [];
  await tiles.refresh(map);
  const count = requests.length;
  expect(count).toBeGreaterThan(1);
  const covered = new Set<string>();
  let total = 0;
  for (const { url } of requests) {
    const params = new URL(url).searchParams;
    const minX = Number(params.get('min_x'));
    const maxX = Number(params.get('max_x'));
    const minY = Number(params.get('min_y'));
    const maxY = Number(params.get('max_y'));
    const area = (maxX - minX + 1) * (maxY - minY + 1);
    expect(area).toBeLessThanOrEqual(limits.maxViewportTiles);
    total += area;
    for (let x = minX; x <= maxX; x++) for (let y = minY; y <= maxY; y++) covered.add(`${x}_${y}`);
  }
  expect(covered.size).toBe(total);
  expect(covered.has('0_0')).toBe(true);
  expect(total).toBeGreaterThanOrEqual((size.x * size.y) / limits.minTileSize ** 2);
  unchanged = true;
  await tiles.refresh(map);
  expect(requests).toHaveLength(count * 2);
  for (const { options } of requests.slice(count))
    expect(new Headers(options.headers).get('If-None-Match')).toBe('"index-one"');

  vi.mocked(map.getSize).mockReturnValue(L.point(320, 480));
  await tiles.refresh(map, 'move');
  expect(requests).toHaveLength(count * 2);
  unchanged = false;
  requests.length = 0;
  await tiles.refresh(map);
  expect(requests).toHaveLength(1);
  expect(new Headers(requests[0]!.options.headers).has('If-None-Match')).toBe(false);
});

it.each(['pending', 'failed'])(
  'discards a %s replacement when the original revision returns',
  async (state) => {
    const { layer: tiles, health } = layer();
    await tiles.refresh(map);
    const good = images[0]!;
    good.dispatchEvent(new Event('load'));
    index.tiles[0]!.revision = 'two';
    await tiles.refresh(map);
    const late = images[1]!;
    if (state === 'failed') late.dispatchEvent(new Event('error'));
    index.tiles[0]!.revision = 'one';
    await tiles.refresh(map);
    late.dispatchEvent(new Event('load'));
    expect(images).toHaveLength(2);
    expect(good.isConnected).toBe(true);
    expect(late.isConnected).toBe(false);
    expect(health).toHaveBeenLastCalledWith(false);
  },
);

it('waits for indexed images before completing Leaflet tile loading', async () => {
  vi.useFakeTimers();
  const { layer: tiles } = layer();
  await tiles.refresh(map);
  const good = images[0]!;
  await vi.advanceTimersByTimeAsync(40);
  expect(tiles.isLoading()).toBe(true);
  expect(good.isConnected).toBe(false);
  good.dispatchEvent(new Event('load'));
  expect(tiles.isLoading()).toBe(false);
  expect(good.isConnected).toBe(true);
  expect(good.parentElement?.classList.contains('leaflet-tile-loaded')).toBe(true);
});

it('makes a tile visible when its initial image fails and a retry succeeds', async () => {
  const { layer: tiles } = layer();
  await tiles.refresh(map);
  images[0]!.dispatchEvent(new Event('error'));
  await tiles.refresh(map);
  const good = images.at(-1)!;
  good.dispatchEvent(new Event('load'));
  expect(good.parentElement?.classList.contains('leaflet-tile-loaded')).toBe(true);
});

it('rejects an invalid index atomically and keeps its last valid revalidation state', async () => {
  const { layer: tiles } = layer();
  await tiles.refresh(map);
  const good = images[0]!;
  good.dispatchEvent(new Event('load'));
  index.tiles = [
    { x: 0, y: 0, revision: 'two' },
    { x: 0.5, y: 0, revision: 'invalid' },
  ];
  await expect(tiles.refresh(map)).rejects.toThrow('Tile index is invalid');
  unchanged = true;
  await tiles.refresh(map);
  expect(images).toHaveLength(1);
  expect(good.isConnected).toBe(true);
  expect(tiles.isLoading()).toBe(false);
});

it('retains the good tile through image failure, timeout, and index failure, then retries', async () => {
  vi.useFakeTimers();
  const { layer: tiles, health } = layer();
  await tiles.refresh(map);
  const good = images[0]!;
  good.dispatchEvent(new Event('load'));
  index.tiles[0]!.revision = 'two';
  await tiles.refresh(map);
  expect(good.isConnected).toBe(true);
  images[1]!.dispatchEvent(new Event('error'));
  expect(good.isConnected).toBe(true);
  expect(health).toHaveBeenLastCalledWith(true);
  await tiles.refresh(map);
  await vi.advanceTimersByTimeAsync(15000);
  expect(good.isConnected).toBe(true);
  fail = true;
  await expect(tiles.refresh(map)).rejects.toThrow('Index unavailable');
  expect(good.isConnected).toBe(true);
  fail = false;
  await tiles.refresh(map);
  const replacement = images.at(-1)!;
  replacement.dispatchEvent(new Event('load'));
  expect(good.isConnected).toBe(false);
  expect(replacement.isConnected).toBe(true);
  expect(health).toHaveBeenLastCalledWith(false);
});

it('drops removed tiles and ignores image completions after the layer is removed', async () => {
  const { layer: tiles } = layer();
  await tiles.refresh(map);
  const image = images[0]!;
  index.tiles = [];
  await tiles.refresh(map);
  image.dispatchEvent(new Event('load'));
  expect(image.isConnected).toBe(false);
  index.tiles = [{ x: 0, y: 0, revision: 'two' }];
  await tiles.refresh(map);
  const late = images.at(-1)!;
  tiles.remove();
  late.dispatchEvent(new Event('load'));
  expect(late.isConnected).toBe(false);
});

it('overzoom uses the native tile level and aborts superseded viewport requests', async () => {
  const { layer: tiles } = layer();
  map.setZoom(6);
  await tiles.refresh(map);
  expect(new URL(requests.at(-1)!.url).searchParams.get('zoom')).toBe('4');
  let oldSignal!: AbortSignal;
  vi.stubGlobal(
    'fetch',
    vi.fn(
      (_url: string, options: RequestInit) =>
        new Promise((_resolve, reject) => {
          oldSignal = options.signal!;
          oldSignal.addEventListener('abort', () => reject(oldSignal.reason));
        }),
    ),
  );
  const pending = tiles.refresh(map);
  tiles.remove();
  await pending;
  expect(oldSignal.aborted).toBe(true);
});
