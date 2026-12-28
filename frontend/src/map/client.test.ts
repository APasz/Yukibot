// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import L, { MAP_PANES } from './leaflet';
import type * as Leaflet from 'leaflet';
import { MapPreferences } from './preferences.svelte';
import { MapController } from './client.svelte';
import { formatCoordinates, readView, snapLinePoint, toPoint } from './coordinates';
import type { Annotation, Manifest, PlayerResponse, WorldSettings } from './types';

const path = { node_name: 'erin', app_name: 'sevendays' };
let canvas: HTMLDivElement;
const point: Annotation = {
  annotation_id: 'a'.repeat(32),
  revision: 3,
  shape: 'marker',
  points: [{ x: 0, z: 0 }],
  label: 'Hilltop base',
  color_hex: '#FFCB61',
  created_at_unix_ms: 1,
  created_by_name: 'Finch',
  can_modify: true,
};
const summary = { name: 'save-one', display_name: 'Save one' };
let manifest: Manifest;
const initialSettings: WorldSettings = {
  zoom: { max: 4, initial: 2, extra: 2 },
  center: { x: 0, z: 0 },
  tile_size: 128,
  north_positive: true,
  player_tracker: { update_interval: 5, max_age_seconds: 15 },
  bounds: [
    { x: -1024, z: -1024 },
    { x: 1024, z: 1024 },
  ],
  tiles_update_interval: 15,
};
let settings: WorldSettings;
let players: PlayerResponse;
let annotations: Annotation[];
let controller: MapController;
let annotationDelay: Promise<Response> | null;
let annotationFailure: Error | null;
let mutation: (options: RequestInit) => Promise<Response>;
let fetcher: ReturnType<typeof vi.fn>;
let canvasSize: { width: number; height: number };
let resized: () => void;

function response(payload: unknown): Response {
  return new Response(JSON.stringify(payload));
}
async function settle(): Promise<void> {
  for (let index = 0; index < 30; index++) await Promise.resolve();
}
async function advance(ms: number): Promise<void> {
  await vi.advanceTimersByTimeAsync(ms);
  await settle();
}

beforeEach(() => {
  vi.useFakeTimers();
  localStorage.clear();
  settings = structuredClone(initialSettings);
  canvasSize = { width: 800, height: 600 };
  Object.assign(L.Browser, { canvas: false, svg: true });
  vi.stubGlobal(
    'ResizeObserver',
    class {
      constructor(callback: () => void) {
        resized = callback;
      }
      observe() {}
      disconnect() {}
    },
  );
  vi.spyOn(console, 'error').mockImplementation(() => {});
  canvas = document.body.appendChild(document.createElement('div'));
  Object.defineProperties(canvas, {
    clientWidth: { get: () => canvasSize.width },
    clientHeight: { get: () => canvasSize.height },
  });
  manifest = {
    initial_world_name: summary.name,
    readiness: 'ready',
    worlds: [summary],
  };
  players = {
    players: [{ id: '177', name: 'Zoë <3', x: -100, z: 250 }],
    max_age_seconds: 15,
  };
  annotations = [];
  annotationDelay = null;
  annotationFailure = null;
  mutation = async () => response(point);
  fetcher = vi.fn((url: string, options: RequestInit = {}) => {
    const path = new URL(url, location.origin).pathname;
    if (path === '/mod-web/client-errors/map') return Promise.resolve(response({}));
    if (options.method === 'POST') return mutation(options);
    if (path.endsWith('/manifest')) return Promise.resolve(response(manifest));
    if (path.endsWith('/settings')) return Promise.resolve(response(settings));
    if (path.endsWith('/players')) return Promise.resolve(response(players));
    if (path.endsWith('/annotations')) {
      if (annotationFailure) return Promise.reject(annotationFailure);
      return (
        annotationDelay?.then((result) => result.clone()) ??
        Promise.resolve(response({ can_create: true, annotations }))
      );
    }
    if (path.endsWith('/tiles/index'))
      return Promise.resolve(
        response({
          zoom: Number(new URL(url).searchParams.get('zoom')),
          bounds: settings.bounds,
          tiles: [],
        }),
      );
    return Promise.reject(new Error(`Unexpected request: ${url}`));
  });
  vi.stubGlobal('fetch', fetcher);
});
afterEach(() => {
  controller?.destroy();
  document.body.replaceChildren();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

function tileIndexes(): URL[] {
  return fetcher.mock.calls
    .map(([url]) => new URL(String(url), location.origin))
    .filter(({ pathname }) => pathname.endsWith('/tiles/index'));
}

async function mount(): Promise<void> {
  controller = new MapController(canvas, path, '1');
  controller.setActive(true);
  await settle();
  await advance(150);
}
function mapClick(x: number, z: number): void {
  controller.map.fire('click', {
    latlng: L.latLng(z / 16, x / 16),
    originalEvent: new MouseEvent('click', { detail: 1 }),
  });
}
async function refresh(): Promise<void> {
  controller.refresh();
  await settle();
  await advance(150);
}

async function expectAnnotationReadRecovery(): Promise<void> {
  annotationFailure = new Error('Annotations unavailable');
  await advance(16000);
  expect(controller.status).toBe('Annotations unavailable');
  annotationFailure = null;
  await advance(16000);
  expect(controller.status).toBe('');
}

it('requests terrain immediately on activation and coalesces covered moves until the next poll', async () => {
  controller = new MapController(canvas, path, '1');
  controller.setActive(true);
  await settle();
  expect(tileIndexes()).toHaveLength(1);
  controller.map.panBy([45, 0], { animate: false });
  await advance(200);
  expect(tileIndexes()).toHaveLength(1);
  await advance(15000);
  expect(tileIndexes()).toHaveLength(2);
  controller.setActive(false);
  controller.setActive(true);
  await settle();
  expect(tileIndexes()).toHaveLength(3);
  controller.map.once('zoom', () => controller.map.fire('mouseout'));
  controller.map.zoomIn(1, { animate: false });
  expect(tileIndexes()).toHaveLength(4);
  await advance(200);
  expect(tileIndexes()).toHaveLength(4);
});

it('pauses polling and clears live positions until the panel is active again', async () => {
  await mount();
  controller.setActive(false);
  expect(controller.players).toHaveLength(0);
  fetcher.mockClear();
  await advance(32000);
  expect(fetcher).not.toHaveBeenCalled();
  controller.setActive(true);
  await advance(150);
  expect(controller.players).toEqual(players.players);
});

it('clears loading feedback once ready and keeps a successful refresh quiet', async () => {
  await mount();
  expect(controller.status).toBe('');
  expect(controller.notice).toBe('');
  expect(controller.world?.display_name).toBe(summary.display_name);
  controller.refresh();
  expect(controller.status).toBe('Refreshing map data…');
  await settle();
  expect(controller.status).toBe('');
  expect(controller.notice).toBe('');
});

it('only retries the failed map read and skips an in-flight poll', async () => {
  await mount();
  annotationFailure = new Error('Annotations unavailable');
  await advance(16000);
  expect(controller.readError?.context).toBe('annotations');
  annotationFailure = null;
  fetcher.mockClear();
  const retry = controller.retryRead();
  expect(controller.retryRead()).toBeUndefined();
  await retry;
  expect(controller.readError).toBeUndefined();
  expect(fetcher).toHaveBeenCalledExactlyOnceWith(
    expect.stringMatching(/\/annotations$/),
    expect.anything(),
  );
});

it('preserves a concurrent annotation error when a metadata refresh finishes', async () => {
  await mount();
  const original = fetcher.getMockImplementation()!;
  let release!: (response: Response) => void;
  fetcher.mockImplementation((url, options) => {
    if (String(url).endsWith('/settings'))
      return new Promise<Response>((resolve) => {
        release = resolve;
      });
    if (String(url).endsWith('/annotations'))
      return Promise.reject(new Error('Annotations offline'));
    return original(url, options);
  });
  await advance(1000);
  controller.refresh();
  await advance(14000);
  expect(controller.status).toBe('Annotations offline');
  release(response(settings));
  await settle();
  expect(controller.status).toBe('Annotations offline');
});

it('keeps unresolved errors visible through a manual refresh and successful actions', async () => {
  annotations = [point];
  await mount();
  controller.select(point.annotation_id);
  annotationFailure = new Error('Annotations offline');
  await advance(16000);
  expect(controller.status).toBe('Annotations offline');
  annotationFailure = null;
  let release!: (result: Response) => void;
  annotationDelay = new Promise((resolve) => {
    release = resolve;
  });

  await refresh();
  expect(controller.status).toBe('Annotations offline');
  await controller.deleteSelected();
  expect(controller.status).toBe('Annotations offline');

  release(response({ can_create: true, annotations }));
  await settle();
  expect(controller.status).toBe('');
});

it('preserves the current map on a corrupt manifest or settings response', async () => {
  annotations = [point];
  await mount();
  const world = controller.world;
  manifest.worlds = [summary, summary];
  await refresh();
  expect(controller.status).toBe('Map manifest is invalid.');
  expect(controller.world).toBe(world);
  manifest.worlds = [summary];
  settings.tile_size = 0;
  await refresh();
  expect(controller.status).toBe('Map world settings are invalid.');
  expect(controller.world).toBe(world);
  expect(controller.annotations).toEqual([point]);
});

it('keeps polling the manifest until the map becomes ready', async () => {
  manifest.readiness = 'waiting_for_tiles';
  manifest.initial_world_name = null;
  manifest.worlds = [];
  await mount();
  expect(controller.notice).toContain('Waiting for explored terrain');
  manifest.readiness = 'ready';
  manifest.initial_world_name = summary.name;
  manifest.worlds = [summary];

  await advance(16000);

  expect(controller.notice).toBe('');
  expect(controller.players.map((player) => player.name)).toContain('Zoë <3');
});

it.each(['/manifest', '/settings', '/players', '/annotations', '/tiles/index'])(
  'clears a recovered %s error during automatic polling',
  async (suffix) => {
    await mount();
    const original = fetcher.getMockImplementation()!;
    let offline = true;
    fetcher.mockImplementation((url, options) =>
      offline && new URL(String(url), location.origin).pathname.endsWith(suffix)
        ? Promise.resolve(
            new Response(JSON.stringify({ detail: 'Erin is unavailable' }), { status: 503 }),
          )
        : original(url, options),
    );
    await advance(16000);
    expect(controller.status).toBe('Erin is unavailable');
    offline = false;
    await advance(16000);
    expect(controller.status).toBe('');
    expect(controller.notice).toBe('');
  },
);

it('restores an unresolved player error when annotations recover', async () => {
  settings.player_tracker!.update_interval = 60;
  await mount();
  const original = fetcher.getMockImplementation()!;
  let playersOffline = true;
  let annotationsOffline = true;
  fetcher.mockImplementation((url, options) => {
    if (playersOffline && String(url).endsWith('/players'))
      return Promise.reject(new Error('Players unavailable'));
    if (annotationsOffline && String(url).endsWith('/annotations'))
      return Promise.reject(new Error('Annotations unavailable'));
    return original(url, options);
  });
  await refresh();
  expect(controller.status).toBe('Annotations unavailable');
  annotationsOffline = false;
  await advance(16000);
  expect(controller.status).toBe('Players unavailable');
  playersOffline = false;
  await advance(60000);
  expect(controller.status).toBe('');
});

it('recovers automatically when the initial manifest request fails', async () => {
  const original = fetcher.getMockImplementation()!;
  fetcher.mockImplementationOnce(() => Promise.reject(new Error('Erin is unavailable')));
  await mount();
  expect(controller.status).toBe('Erin is unavailable');
  fetcher.mockImplementation(original);
  await advance(16000);
  expect(controller.status).toBe('');
  expect(controller.players.map((player) => player.name)).toContain('Zoë <3');
});

it.each(['retry', 'cancel'] as const)('keeps a failed save until %s retires it', async (action) => {
  await mount();
  mutation = async () => {
    throw new Error('Could not save point');
  };
  controller.start('marker');
  mapClick(10, 20);
  controller.draft!.label = 'Retry this point';
  expect(controller.go('invalid', '0')).toBe(false);
  void controller.saveDraft();
  await settle();
  expect(controller.navigationError).toContain('Enter valid');
  expect(controller.annotationError).toBe('Could not save point');
  controller.clearNavigationError();
  expect(controller.status).toBe('Could not save point');
  await advance(16000);
  expect(controller.status).toBe('Could not save point');
  expect(controller.draft?.phase).toBe('labeling');
  mutation = async () => response(point);
  if (action === 'retry') void controller.saveDraft();
  else controller.cancelDraft();
  await settle();
  expect(controller.annotationError).toBeUndefined();
  expect(controller.draft).toBeUndefined();
  await expectAnnotationReadRecovery();
});

it.each(['retry', 'switch saves'] as const)(
  'retires a failed deletion after %s',
  async (action) => {
    annotations = [point];
    await mount();
    controller.select(point.annotation_id);
    mutation = async () => {
      throw new Error('Could not delete point');
    };
    await controller.deleteSelected();
    expect(controller.status).toBe('Could not delete point');
    mutation = async () => response(point);
    if (action === 'retry') await controller.deleteSelected();
    else {
      manifest.worlds = [{ ...summary, name: 'save-two' }];
      manifest.initial_world_name = 'save-two';
      await refresh();
    }
    await expectAnnotationReadRecovery();
  },
);

it('updates players and terrain while annotations are stalled, and reuses player markers', async () => {
  let release!: (value: Response) => void;
  annotationDelay = new Promise((resolve) => {
    release = resolve;
  });
  await mount();
  expect(controller.players.map((player) => player.name)).toContain('Zoë <3');
  expect(tileIndexes()).toHaveLength(1);
  const label = document.querySelector('.mod-map-player-label');
  expect(label?.textContent).toBe('Zoë <3');
  players.players[0]!.x = 200;
  await advance(5000);
  expect(document.querySelector('.mod-map-player-label')).toBe(label);
  release(response({ can_create: true, annotations: [] }));
  await settle();
});

it('annotation failures preserve terrain and do not clear fresh players', async () => {
  await mount();
  annotationDelay = Promise.reject(new Error('Annotations offline'));
  await refresh();
  expect(controller.players.map((player) => player.name)).toContain('Zoë <3');
  expect(controller.status).toContain('Annotations offline');
  expect(tileIndexes().length).toBeGreaterThan(1);
});

it('expires disconnected player positions and removes them on an empty successful poll', async () => {
  players.max_age_seconds = 0.2;
  await mount();
  expect(controller.players).toHaveLength(1);
  await advance(51);
  expect(controller.players).toHaveLength(0);
  players.max_age_seconds = 15;
  await refresh();
  expect(controller.players.map((player) => player.name)).toContain('Zoë <3');
  players.players = [];
  await advance(6000);
  expect(controller.players).toHaveLength(0);
});

it('removes departed players from their layer group without retaining old markers', async () => {
  await mount();
  let playersGroup: Leaflet.LayerGroup | undefined;
  controller.map.eachLayer((layer) => {
    if (
      layer instanceof L.LayerGroup &&
      layer.getLayers().some((child) => child instanceof L.CircleMarker)
    )
      playersGroup = layer;
  });
  expect(playersGroup?.getLayers()).toHaveLength(1);
  players.players = [];
  await advance(5000);
  expect(playersGroup?.getLayers()).toHaveLength(0);
});

it('disables tracking for the same world without discarding the view or draft', async () => {
  await mount();
  const center = controller.map.getCenter();
  controller.start('marker');
  mapClick(10, 10);
  controller.draft!.label = 'Keep this draft';
  settings.player_tracker = null;
  await refresh();
  expect(controller.world?.player_tracker).toBeFalsy();
  expect(document.querySelector('.mod-map-player-label')).toBeNull();
  expect(controller.draft?.phase).toBe('labeling');
  expect(controller.draft!.label).toBe('Keep this draft');
  expect(controller.map.getCenter()).toEqual(center);
  const polls = fetcher.mock.calls.filter(([url]) => String(url).endsWith('/players')).length;
  await advance(20000);
  expect(fetcher.mock.calls.filter(([url]) => String(url).endsWith('/players'))).toHaveLength(
    polls,
  );
});

it('keeps the active provider when refreshed world settings fail to load', async () => {
  await mount();
  const original = fetcher.getMockImplementation()!;
  fetcher.mockImplementation((url, options) =>
    String(url).endsWith('/settings')
      ? Promise.reject(new Error('Settings unavailable'))
      : original(url, options),
  );
  await refresh();
  expect(controller.status).toContain('Settings unavailable');
  const indexes = tileIndexes().length;
  await advance(15000);
  expect(tileIndexes().length).toBeGreaterThan(indexes);
});

it('clears an obsolete save even when the replacement settings fail to load', async () => {
  await mount();
  controller.start('marker');
  mapClick(10, 20);
  const next = { ...summary, name: 'save-two', display_name: 'Save two' };
  manifest.worlds = [next];
  manifest.initial_world_name = next.name;
  const original = fetcher.getMockImplementation()!;
  fetcher.mockImplementation((url, options) =>
    String(url).endsWith('/settings')
      ? Promise.reject(new Error('Settings unavailable'))
      : original(url, options),
  );
  await refresh();
  expect(controller.status).toContain('Settings unavailable');
  expect(controller.draft).toBeUndefined();
  expect(controller.world?.player_tracker).toBeFalsy();
  expect(document.querySelector('.mod-map-player-label')).toBeNull();
  expect(controller.world?.name).toBeUndefined();
  expect(controller.canCreate).toBe(false);
  fetcher.mockImplementation(original);
  await refresh();
  expect(controller.world?.name).toBe(next.name);
  expect(controller.status).toBe('');
});

it('restores the selected world when a world switch fails', async () => {
  const next = { ...summary, name: 'save-two', display_name: 'Save two' };
  manifest.worlds = [summary, next];
  await mount();
  const original = fetcher.getMockImplementation()!;
  fetcher.mockImplementation((url, options) =>
    String(url).includes('/worlds/save-two/settings')
      ? Promise.reject(new Error('Settings unavailable'))
      : original(url, options),
  );
  controller.refresh(next.name);
  await settle();
  expect(controller.world?.name).toBe(summary.name);
  expect(controller.status).toContain('Settings unavailable');
  expect(controller.players.map((player) => player.name)).toContain('Zoë <3');
});

it('does not resurrect players when tracking is disabled during a pending poll', async () => {
  await mount();
  const original = fetcher.getMockImplementation()!;
  let release!: (response: Response) => void;
  fetcher.mockImplementation((url, options) =>
    String(url).endsWith('/players')
      ? new Promise<Response>((resolve) => {
          release = resolve;
        })
      : original(url, options),
  );
  await advance(5000);
  settings.player_tracker = null;
  await refresh();
  release(response(players));
  await settle();
  expect(controller.world?.player_tracker).toBeFalsy();
  expect(document.querySelector('.mod-map-player-label')).toBeNull();
});

it('uses the selected world, annotation revision and returned permissions', async () => {
  annotations = [point];
  await mount();
  const id = point.annotation_id;
  controller.select(id);
  await controller.deleteSelected();
  const deletion = fetcher.mock.calls.find(([url]) => String(url).endsWith('/delete'))!;
  expect(new URL(String(deletion[0])).pathname).toBe(
    '/api/workspace/erin/sevendays/map/worlds/save-one/annotations/' + id + '/delete',
  );
  expect(JSON.parse(String(deletion[1].body))).toEqual({ revision: 3 });
  annotationDelay = Promise.resolve(response({ can_create: false, annotations: [] }));
  await refresh();
  expect(controller.canCreate).toBe(false);
});

it('keeps a draft without submitting it when write access is withdrawn', async () => {
  await mount();
  controller.start('marker');
  mapClick(10, 20);
  controller.draft!.label = 'My draft';
  annotationDelay = Promise.resolve(response({ can_create: false, annotations: [] }));
  await refresh();
  expect(controller.canSave).toBe(false);
  void controller.saveDraft();
  await settle();
  expect(fetcher.mock.calls.some(([, options]) => options.method === 'POST')).toBe(false);
  annotationDelay = null;
  await refresh();
  expect(controller.canSave).toBe(true);
  expect(controller.draft!.label).toBe('My draft');
});

it('places player, pin and line labels without measuring their layout on load or zoom', async () => {
  annotations = [
    point,
    {
      ...point,
      annotation_id: 'b'.repeat(32),
      shape: 'polyline',
      points: [
        { x: 0, z: 0 },
        { x: 20, z: 30 },
      ],
    },
  ];
  const width = vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get');
  const height = vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get');
  await mount();
  controller.map.zoomIn(1, { animate: false });
  expect(canvas.querySelectorAll('.leaflet-tooltip-top')).toHaveLength(3);
  for (const read of [width, height])
    expect(
      read.mock.contexts.some(
        (element) =>
          element instanceof HTMLElement && element.classList.contains('leaflet-tooltip'),
      ),
    ).toBe(false);
});

it('keeps one label through focus, selection and repeated mode changes', async () => {
  annotations = [point];
  await mount();
  const pin = canvas.querySelector<HTMLElement>('.map-pin')!;
  const label = canvas.querySelector('.mod-map-annotation-label');
  expect(label?.textContent).toBe(point.label);
  for (let i = 0; i < 3; i++) {
    controller.prefs.update({ labels: 'Selected' });
    controller.updateLabels();
    expect(label?.isConnected).toBe(false);
    pin.focus();
    expect(canvas.querySelector('.map-hint')).toBe(label);
    controller.select(point.annotation_id);
    pin.blur();
    expect(canvas.querySelector('.mod-map-annotation-label.map-selected')).toBe(label);
    controller.select();
    expect(label?.isConnected).toBe(false);

    controller.prefs.update({ labels: 'All' });
    controller.updateLabels();
    pin.focus();
    pin.blur();
    expect(canvas.querySelector('.mod-map-annotation-label')).toBe(label);
  }
  annotations = [];
  await refresh();
  expect(label?.isConnected).toBe(false);
});

it('does not redraw unchanged annotations and treats their labels as text', async () => {
  annotations = [
    {
      annotation_id: point.annotation_id,
      shape: 'marker',
      points: [{ x: 0, z: 0 }],
      label: '<img src=x onerror=alert(1)>',
      color_hex: '#22C55E',
      created_at_unix_ms: 1,
      can_modify: true,
      revision: 1,
      created_by_name: '<script>name</script>',
    },
  ];
  await mount();
  const snapshot = controller.annotations;
  const label = document.querySelector('.mod-map-annotation-label');
  expect(label?.textContent).toBe(annotations[0]!.label);
  expect(label?.querySelector('img')).toBeNull();
  for (let index = 0; index < 5; index++) await refresh();
  expect(document.querySelector('.mod-map-annotation-label')).toBe(label);
  expect(controller.annotations).toBe(snapshot);
});

it('rejects duplicate IDs and malformed shapes without partially replacing the map', async () => {
  annotations = [point];
  await mount();
  const label = document.querySelector('.mod-map-annotation-label');
  const edited = { ...point, revision: 4, label: 'Renamed' };
  for (const invalid of [point, { ...point, annotation_id: 'b'.repeat(32), points: [] }]) {
    annotations = [edited, invalid];
    await refresh();
    expect(controller.status).toContain('invalid');
    expect(controller.annotations).toEqual([point]);
    expect(document.querySelector('.mod-map-annotation-label')).toBe(label);
  }
  annotations = [edited];
  await refresh();
  expect(controller.status).toBe('');
  expect(controller.annotations).toEqual([edited]);
});

it('keeps unchanged player snapshots and labels stable across polls and selection', async () => {
  annotations = [point];
  await mount();
  const snapshot = controller.players;
  const player = document.querySelector('.mod-map-player-label');
  const pin = document.querySelector('.mod-map-annotation-label');
  controller.select(point.annotation_id);
  await refresh();
  expect(controller.players).toBe(snapshot);
  expect(document.querySelector('.mod-map-player-label')).toBe(player);
  expect(document.querySelector('.mod-map-annotation-label')).toBe(pin);
  players.players[0]!.name = 'New name';
  await refresh();
  expect(controller.players[0]?.name).toBe('New name');
  expect(player?.textContent).toBe('New name');
});

it('refreshes a removed annotation immediately and preserves the unsaved edit', async () => {
  annotations = [point];
  await mount();
  controller.select(point.annotation_id);
  controller.edit();
  controller.draft!.label = 'Keep this';
  annotations = [];
  mutation = async () => new Response(JSON.stringify({ detail: 'Removed' }), { status: 404 });
  await controller.saveDraft();
  await settle();
  expect(controller.conflict).toBe(true);
  expect(controller.draft?.label).toBe('Keep this');
  expect(controller.annotations).toEqual([]);
});

it('reconciles restored annotations even when their revision numbers match', async () => {
  annotations = [point];
  await mount();
  controller.select(point.annotation_id);
  controller.edit();
  annotations = [{ ...point, label: 'Restored', points: [{ x: 21, z: 17 }] }];
  await refresh();
  expect(document.querySelector('.mod-map-annotation-label')?.textContent).toBe('Restored');
  expect(controller.selected).toEqual(annotations[0]);
  expect(controller.conflict).toBe(true);
  expect(controller.draft?.label).toBe(point.label);
});

it('has contextual drawing phases, undo and cancellation', async () => {
  await mount();
  controller.start('polyline');
  expect(controller.draft?.shape).toBe('polyline');
  expect(controller.canFinish).toBe(false);
  mapClick(0, 0);
  mapClick(128, 128);
  expect(controller.canFinish).toBe(true);
  controller.undo();
  expect(controller.canFinish).toBe(false);
  mapClick(128, 128);
  controller.changePhase('labeling');
  expect(controller.draft?.phase).toBe('labeling');
  controller.cancelDraft();
  expect(controller.draft).toBeUndefined();
  expect(controller.draft).toBeUndefined();
});

it('keeps overlay backgrounds click-through when Canvas is supported', async () => {
  Object.assign(L.Browser, { canvas: true });
  const context = vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => {
    throw new Error('Interactive overlays must allow clicks through their empty area.');
  });
  await mount();
  controller.start('marker');
  mapClick(0, 0);
  controller.cancelDraft();
  for (const pane of [MAP_PANES.players, MAP_PANES.preview]) {
    const root = controller.map.getPane(pane.name)!.querySelector('svg');
    expect(root?.getAttribute('pointer-events')).toBe('none');
  }
  const pan = vi.spyOn(controller.map, 'panTo').mockReturnValue(controller.map);
  controller.map
    .getPane(MAP_PANES.players.name)!
    .querySelector('path')!
    .dispatchEvent(new MouseEvent('click', { bubbles: true }));
  expect(pan).toHaveBeenCalledOnce();
  expect(context).not.toHaveBeenCalled();
});

it('retains a failed annotation label and draft, and can retry successfully', async () => {
  await mount();
  controller.start('marker');
  mapClick(256, 512);
  controller.draft!.label = 'My base';
  mutation = async () => {
    throw new Error('Save failed');
  };
  void controller.saveDraft();
  await settle();
  expect(controller.draft?.phase).toBe('labeling');
  expect(controller.draft!.label).toBe('My base');
  expect(controller.canSave).toBe(true);
  const saved: unknown[] = [];
  mutation = async (options) => {
    saved.push(JSON.parse(String(options.body)));
    return response(point);
  };
  void controller.saveDraft();
  await settle();
  expect(saved).toEqual([
    expect.objectContaining({
      label: 'My base',
      points: [{ x: 256, z: 512 }],
    }),
  ]);
  expect(controller.draft).toBeUndefined();
});

it('releases saved draft controls while the subsequent annotation read is stalled', async () => {
  await mount();
  controller.start('marker');
  mapClick(10, 20);
  controller.draft!.label = 'Saved';
  let release!: (result: Response) => void;
  annotationDelay = new Promise((resolve) => {
    release = resolve;
  });
  void controller.saveDraft();
  await settle();
  expect(controller.draft).toBeUndefined();
  controller.start('marker');
  mapClick(30, 40);
  expect(controller.draft?.phase).toBe('labeling');
  expect(controller.busy).toBe(false);
  release(response({ can_create: true, annotations: [] }));
  await settle();
});

it('ignores an older annotation read failure after the post-save read succeeds', async () => {
  await mount();
  let reject!: (error: Error) => void;
  annotationDelay = new Promise((_resolve, fail) => {
    reject = fail;
  });
  await advance(16000);
  annotationDelay = null;
  controller.start('marker');
  mapClick(10, 20);
  controller.draft!.label = 'Saved';
  void controller.saveDraft();
  await settle();
  expect(controller.status).toBe('');
  expect(controller.draft).toBeUndefined();
  reject(new Error('Obsolete annotation request failed'));
  await settle();
  expect(controller.status).toBe('');
  expect(fetcher.mock.calls.filter(([url]) => url === '/mod-web/client-errors/map')).toHaveLength(
    0,
  );
});

it('reports a follow-up read failure separately from a successful annotation save', async () => {
  await mount();
  const original = fetcher.getMockImplementation()!;
  fetcher.mockImplementation((url, options) =>
    String(url).endsWith('/annotations') && options?.method !== 'POST'
      ? Promise.reject(new Error('Read unavailable'))
      : original(url, options),
  );
  controller.start('marker');
  mapClick(10, 20);
  controller.draft!.label = 'Saved';
  void controller.saveDraft();
  await settle();
  const reports = fetcher.mock.calls.filter(([url]) => url === '/mod-web/client-errors/map');
  expect(reports).toHaveLength(1);
  expect(JSON.parse(String(reports[0]![1]!.body))).toMatchObject({ context: 'annotations' });
  expect(controller.draft).toBeUndefined();
  expect(controller.annotations).toEqual([point]);
  expect(document.querySelector('.mod-map-annotation-label')?.textContent).toBe(point.label);
});

it('applies confirmed edits and deletions even when the next read fails', async () => {
  annotations = [point];
  await mount();
  controller.select(point.annotation_id);
  controller.edit();
  const edited = { ...point, label: 'Renamed', revision: point.revision + 1 };
  controller.draft!.label = edited.label;
  mutation = async () => response(edited);
  annotationFailure = new Error('Annotations unavailable');
  await controller.saveDraft();
  await settle();
  expect(controller.annotations).toEqual([edited]);
  expect(document.querySelector('.mod-map-annotation-label')?.textContent).toBe(edited.label);
  controller.select(point.annotation_id);
  await controller.deleteSelected();
  await settle();
  expect(controller.annotations).toEqual([]);
  expect(document.querySelector('.mod-map-annotation-label')).toBeNull();
  expect(controller.status).toBe('Annotations unavailable');
});

it('reports store contention during creation without offering a second copy', async () => {
  await mount();
  controller.start('marker');
  mapClick(0, 0);
  controller.draft!.label = point.label;
  mutation = async () => new Response(JSON.stringify({ detail: 'Store changed' }), { status: 412 });
  await controller.saveDraft();
  await settle();
  expect(controller.conflict).toBe(false);
  expect(controller.status).toBe('Store changed');
  expect(controller.draft?.label).toBe(point.label);
});

it('fits the first view to the space left by a pinned index before requesting tiles', async () => {
  settings.bounds = [
    { x: -350, z: -64 },
    { x: 350, z: 64 },
  ];
  controller = new MapController(canvas, path, '1');
  controller.setActive(true);
  canvasSize.width = 500;
  await settle();
  expect(controller.map.getZoom()).toBe(3);
  expect(tileIndexes().map(({ searchParams }) => searchParams.get('zoom'))).toEqual(['3']);

  // Fit closes an unpinned index in the same update.
  const fit = controller.fitExplored();
  canvasSize.width = 800;
  await fit;
  expect(controller.map.getZoom()).toBe(4);
});

it('fits explored terrain once the initially hidden map has a usable size', async () => {
  canvasSize = { width: 0, height: 0 };
  await mount();
  expect(tileIndexes()).toHaveLength(0);
  canvasSize = { width: 800, height: 600 };
  resized();
  await advance(150);
  expect(controller.map.getZoom()).toBe(2);
  expect(controller.map.getCenter().equals(L.latLng(0, 0))).toBe(true);
  expect(tileIndexes()).toHaveLength(1);
});

it('uses the latest player position after a click during zoom, and discards expired focus', async () => {
  await mount();
  const pan = vi.spyOn(controller.map, 'panTo').mockReturnValue(controller.map);
  controller.map.fire('zoomstart');
  controller.focusPlayer('177');
  expect(pan).not.toHaveBeenCalled();
  players.players[0]!.x = 32;
  players.players[0]!.z = 48;
  await advance(5000);
  controller.map.fire('zoomend');
  expect(pan).toHaveBeenLastCalledWith([3, 2]);
  pan.mockClear();
  players.max_age_seconds = 0.1;
  await refresh();
  controller.map.fire('zoomstart');
  controller.focusPlayer('177');
  await advance(1000);
  controller.map.fire('zoomend');
  expect(pan).not.toHaveBeenCalled();
});

it('a late save response cannot reset the next save’s draft', async () => {
  await mount();
  controller.start('marker');
  mapClick(10, 20);
  let release!: (response: Response) => void;
  mutation = () =>
    new Promise((resolve) => {
      release = resolve;
    });
  controller.draft!.label = 'Old world';
  void controller.saveDraft();
  await settle();
  const next = { ...summary, name: 'save-two' };
  manifest.worlds = [next];
  manifest.initial_world_name = next.name;
  await advance(15000);
  controller.start('marker');
  mapClick(30, 40);
  controller.draft!.label = 'Next world';
  release(response({}));
  await settle();
  expect(controller.draft?.phase).toBe('labeling');
  expect(controller.draft!.label).toBe('Next world');
  expect(controller.canSave).toBe(true);
});

it('double-click finishing does not add a duplicate line endpoint', async () => {
  await mount();
  controller.start('polyline');
  mapClick(0, 0);
  mapClick(16, 16);
  mapClick(16, 16);
  controller.map.fire('dblclick');
  controller.draft!.label = 'Line';
  const submitted: unknown[] = [];
  mutation = async (options) => {
    submitted.push(JSON.parse(String(options.body)));
    return response(point);
  };
  void controller.saveDraft();
  await settle();
  expect(submitted).toEqual([
    expect.objectContaining({
      points: [
        { x: 0, z: 0 },
        { x: 16, z: 16 },
      ],
    }),
  ]);
});

it.each(['disabled', 'restart_required', 'waiting_for_tiles'] as const)(
  'automatically recovers from %s without reloading the page',
  async (readiness) => {
    manifest.readiness = readiness;
    manifest.initial_world_name = null;
    manifest.worlds = [];
    await mount();
    expect(controller.notice).not.toBe('');
    expect(controller.status).toBe('');
    expect(controller.canCreate).toBe(false);
    manifest.readiness = 'ready';
    manifest.initial_world_name = summary.name;
    manifest.worlds = [summary];
    await advance(15000);
    expect(controller.world?.display_name).toBe(summary.display_name);
    expect(controller.canCreate).toBe(true);
    expect(controller.players.map((player) => player.name)).toContain('Zoë <3');
    expect(controller.notice).toBe('');
    expect(controller.status).toBe('');
  },
);

it('clears an old world draft and player positions after save selection changes', async () => {
  await mount();
  controller.start('marker');
  mapClick(10, 10);
  const next = { ...summary, name: 'save-two', display_name: 'Save two' };
  manifest.worlds = [next];
  manifest.initial_world_name = next.name;
  players.players = [];
  await advance(15000);
  expect(controller.draft).toBeUndefined();
  expect(controller.players).toHaveLength(0);
  expect(controller.world?.name).toBe(next.name);
});

it('polls the newly selected world immediately after aborting an old player request', async () => {
  await mount();
  const original = fetcher.getMockImplementation()!;
  let delayed = false;
  fetcher.mockImplementation((url, options) => {
    if (String(url).endsWith('/players') && !delayed) {
      delayed = true;
      return new Promise<Response>((_resolve, reject) => {
        options!.signal!.addEventListener('abort', () => reject(options!.signal!.reason));
      });
    }
    return original(url, options);
  });
  await advance(5000);
  const next = { ...summary, name: 'save-two' };
  manifest.worlds = [next];
  manifest.initial_world_name = next.name;
  players.players = [{ name: 'New world player', id: 'new', x: 10, z: 20 }];
  await refresh();
  expect(controller.players.map((player) => player.name)).toContain('New world player');
});

it('supports coordinate navigation and restores a view per save', async () => {
  await mount();
  vi.spyOn(controller.map, 'panTo').mockImplementation((point) =>
    controller.map.setView(point, controller.map.getZoom(), { animate: false }),
  );
  controller.go('-123', '456');
  await advance(500);
  const world = { ...summary, ...settings, scale: 1 / 16 };
  expect(toPoint(world, controller.map.getCenter()).x).toBe(456);
  expect(Math.abs(toPoint(world, controller.map.getCenter()).z + 123)).toBeLessThanOrEqual(2);
  controller.map.setZoom(5);
  const saved = toPoint(world, controller.map.getCenter());
  controller.destroy();
  controller = new MapController(canvas, path, '1');
  controller.setActive(true);
  await settle();
  expect(toPoint(world, controller.map.getCenter())).toEqual(saved);
  expect(controller.map.getZoom()).toBe(5);
  expect(readView('missing', world)).toBeNull();
});

it.each(['', '1e20', '1e13'])(
  'rejects unsafe coordinate navigation %s and unsafe remembered views',
  async (north) => {
    await mount();
    const pan = vi.spyOn(controller.map, 'panTo').mockReturnValue(controller.map);
    controller.go(north, '456');
    expect(pan).not.toHaveBeenCalled();
    expect(controller.status).toContain('Enter valid');
    localStorage.setItem(
      'invalid-view',
      JSON.stringify({ x: Number(north || '1e20'), z: 0, zoom: 4 }),
    );
    expect(readView('invalid-view', controller.world!)).toBeNull();
  },
);

it('removes timers and handlers on destruction', async () => {
  await mount();
  controller.destroy();
  const count = fetcher.mock.calls.length;
  controller.refresh();
  await advance(30000);
  expect(fetcher.mock.calls).toHaveLength(count);
});

it('formats provider coordinates and snaps lines in each direction', () => {
  expect(formatCoordinates({ north_positive: true }, { x: -12.4, z: 34.4 })).toBe('34 N · 12 W');
  expect(formatCoordinates({ north_positive: false }, { x: 12.4, z: 34.4 })).toBe('34 S · 12 E');
  expect(formatCoordinates({ north_positive: true }, { x: -0.1, z: -0.1 })).toBe('0 N · 0 E');
  expect(snapLinePoint({ x: 0, z: 0 }, { x: -3, z: 2 })).toEqual({ x: -3, z: 3 });
});

it('retains a conflicting move and only creates a copy on explicit submission', async () => {
  annotations = [point];
  await mount();
  controller.select(point.annotation_id);
  controller.edit();
  controller.changePhase('drawing');
  mapClick(256, 512);
  controller.setColor('#ABCDEF');
  controller.draft!.label = 'My copy';
  const changes = {
    shape: 'marker',
    label: 'My copy',
    color_hex: '#ABCDEF',
    points: [{ x: 256, z: 512 }],
  };
  mutation = async () =>
    new Response(JSON.stringify({ detail: 'Stale revision' }), { status: 412 });
  await controller.saveDraft();
  await settle();
  const writes = () => fetcher.mock.calls.filter(([, options]) => options.method === 'POST');
  expect(writes()).toHaveLength(1);
  expect(writes()[0]![0]).toContain('/' + point.annotation_id + '/edit');
  expect(JSON.parse(writes()[0]![1].body)).toEqual({ revision: 3, draft: changes });
  expect(controller.conflict).toBe(true);
  expect(controller.draft).toMatchObject(changes);
  expect(controller.selected).toEqual(point);
  mutation = async () => response({ ...point, ...changes, annotation_id: 'b'.repeat(32) });
  await controller.saveDraft();
  expect(writes()).toHaveLength(1);
  await controller.saveDraft('copy');
  expect(writes()).toHaveLength(2);
  expect(writes()[1]![0]).toMatch(/\/annotations$/);
  expect(JSON.parse(writes()[1]![1].body)).toEqual(changes);
  expect(controller.draft).toBeUndefined();
});

it('keeps read-only annotations selectable without offering writes', async () => {
  annotations = [{ ...point, can_modify: false }];
  await mount();
  controller.select(point.annotation_id);
  controller.edit();
  expect(controller.selected?.label).toBe(point.label);
  expect(controller.draft).toBeUndefined();
  await controller.deleteSelected();
  expect(fetcher.mock.calls.some(([, options]) => options.method === 'POST')).toBe(false);
});

it('does not overwrite a newer popout camera when an idle panel closes', async () => {
  await mount();
  await advance(500);
  const key = controller.prefs.key + '.view.' + summary.name;
  const latest = { x: 72, z: 48, zoom: 5 };
  localStorage.setItem(key, JSON.stringify(latest));
  controller.setActive(false);
  controller.destroy();
  expect(readView(key, controller.world!)).toEqual(latest);
});

it('scopes map preferences to account and app and restores a separate camera per save', async () => {
  await mount();
  const preferences = { pinned: true, labels: 'Players', snap: false } as const;
  controller.prefs.update(preferences);
  expect(new MapPreferences('1', path).data).toEqual(preferences);
  expect(new MapPreferences('2', path).data).not.toEqual(preferences);
  expect(new MapPreferences('1', { ...path, app_name: 'other' }).data).not.toEqual(preferences);
  controller.map.setView([3, 4], 5, { animate: false });
  const next = { ...summary, name: 'second' };
  manifest.worlds = [summary, next];
  controller.refresh(next.name);
  await settle();
  expect(controller.map.getZoom()).toBe(2);
  controller.refresh(summary.name);
  await settle();
  expect(controller.map.getZoom()).toBe(5);
  expect(controller.map.getCenter().equals(L.latLng(3, 4))).toBe(true);
});
