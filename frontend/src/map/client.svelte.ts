import { tick } from 'svelte';
import { SvelteMap } from 'svelte/reactivity';
import { ApiError, errorMessage, sessionExpired } from '../lib/api';
import { redirectToSignIn } from '../lib/signin';
import { workspaceUrl, type InstancePath } from '../lib/workspace/api';
import { MapPreferences } from './preferences.svelte';
import { annotationLayer, defaultColor, DraftLayer, MapLabel } from './overlays';

import type * as Leaflet from 'leaflet';
import limits from '../generated/map-limits.json';
import {
  validateAnnotation,
  validateAnnotations,
  validateManifest,
  validatePlayers,
  validateWorldSettings,
} from '../generated/map-validator';
import L, { MAP_PANES } from './leaflet';
import { apiUrl, fetchJson, LatestTask } from './api';
import {
  formatCoordinates,
  navigable,
  readView,
  snapLinePoint,
  toLatLng,
  toPoint,
  writeView,
} from './coordinates';
import { MapTileLayer, type TileRefresh } from './tiles';
import type {
  Annotation,
  AnnotationDraft,
  Draft,
  Edit,
  Manifest,
  Player,
  Selection,
  World,
} from './types';

const refreshMs = 15_000;
const panDelayMs = 120;
const readinessMessages: Record<Manifest['readiness'], string> = {
  ready: '',
  disabled: 'Map Rendering is disabled. Enable it in Settings, then restart the game server.',
  restart_required:
    'Restart the game server to apply Map Rendering. Then join and explore to generate tiles.',
  waiting_for_tiles:
    'Waiting for explored terrain. Join the running server and explore to generate tiles. This page checks automatically.',
};

interface PlayerMarker {
  player: Player;
  marker: Leaflet.CircleMarker;
  label: MapLabel;
}
type Poll = 'metadata' | 'players' | 'annotations';
type FailureContext = Poll | 'terrain' | 'save-annotation' | 'delete-annotation' | 'navigation';

interface MapFailure {
  context: FailureContext;
  message: string;
  status?: number;
}

interface AnnotationMarker {
  annotation: Annotation;
  layer: Leaflet.Marker | Leaflet.Polyline;
  label: MapLabel;
}

type AnnotationChange =
  | { action: 'create'; body: AnnotationDraft }
  | { action: 'edit'; id: string; body: Edit }
  | { action: 'delete'; id: string; body: Selection };

function validShape({ shape, points }: Annotation) {
  return shape === 'marker' ? points.length === 1 : points.length >= 2;
}

function sameOverlay(a: Annotation, b: Annotation): boolean {
  return (
    a === b ||
    (a.shape === b.shape &&
      a.label === b.label &&
      a.color_hex === b.color_hex &&
      a.points.length === b.points.length &&
      a.points.every(({ x, z }, index) => x === b.points[index]?.x && z === b.points[index]?.z))
  );
}

/** Own one Leaflet instance and its requests for the lifetime of a mounted panel. */
export class MapController {
  readonly map: Leaflet.Map;
  readonly prefs: MapPreferences;
  private readonly mapApiUrl: string;
  private readonly preview: DraftLayer;
  private readonly failures = new SvelteMap<FailureContext, MapFailure>();
  private readonly annotationMarkers = new Map<string, AnnotationMarker>();
  private readonly playersLayer = L.layerGroup();
  private readonly annotationsLayer = L.layerGroup();
  private readonly playerMarkers = new Map<string, PlayerMarker>();
  private readonly resize: ResizeObserver;
  private timer: number | null = null;
  private reads = new AbortController();
  private worldLifetime = new AbortController();
  private readonly polls = {
    metadata: { task: new LatestTask(), read: () => this.bootstrap() },
    players: { task: new LatestTask(), read: () => this.refreshPlayers() },
    annotations: { task: new LatestTask(), read: () => this.refreshAnnotations() },
  };
  private tileLayer: MapTileLayer | null = null;
  private revision = 0;
  private active = false;
  private terrainFailed = $state(false);
  private refreshing = $state(false);
  private selectedId = $state<string>();
  private annotationRequest = 0;
  manifest = $state.raw<Manifest>();
  world = $state.raw<World>();
  players = $state.raw<Player[]>([]);
  annotations = $state.raw<Annotation[]>([]);
  canCreate = $state(false);
  coordinates = $state('');
  zoom = $state(0);
  draft = $state<Draft>();
  busy = $state(false);
  conflict = $state(false);
  selected = $derived(
    this.selectedId
      ? this.annotations.find((item) => item.annotation_id === this.selectedId)
      : undefined,
  );
  canModifyDraft = $derived(
    this.draft?.original && !this.conflict ? !!this.selected?.can_modify : this.canCreate,
  );
  get navigationError() {
    return this.failures.get('navigation')?.message;
  }
  get annotationError() {
    return (this.failures.get('save-annotation') ?? this.failures.get('delete-annotation'))
      ?.message;
  }
  get readError() {
    return (
      this.failures.get('metadata') ??
      this.failures.get('terrain') ??
      this.failures.get('players') ??
      this.failures.get('annotations')
    );
  }
  get error() {
    return this.failures.size ? Array.from(this.failures.values()).at(-1)?.message : undefined;
  }
  get status() {
    return (
      this.error ??
      (this.refreshing ? 'Refreshing map data…' : !this.manifest ? 'Loading map…' : '')
    );
  }
  notice = $derived(
    this.manifest && this.manifest.readiness !== 'ready'
      ? readinessMessages[this.manifest.readiness]
      : this.terrainFailed
        ? 'Some terrain tiles could not be updated. Retrying automatically.'
        : '',
  );
  canFinish = $derived(
    !!this.draft && this.draft.points.length >= (this.draft.shape === 'marker' ? 1 : 2),
  );
  canSave = $derived(
    this.canFinish && !this.busy && !!this.draft?.label.trim() && this.canModifyDraft,
  );
  private playersExpireAt: number | null = null;
  private expiryTimer: number | null = null;
  private pendingFocus: string | null = null;
  private zooming = false;
  private lastMetadata = -Infinity;
  private lastPlayers = -Infinity;
  private lastAnnotations = -Infinity;
  private lastTiles = -Infinity;
  private tileTimer: number | null = null;
  private viewTimer: number | null = null;
  private destroyed = false;
  private pendingFit = false;
  private readonly errorReports = new Map<string, number>();

  constructor(
    canvas: HTMLElement,
    private readonly path: InstancePath,
    userId: string,
  ) {
    this.prefs = new MapPreferences(userId, path);
    this.mapApiUrl = workspaceUrl(path) + '/map';
    this.map = L.map(canvas, {
      zoomControl: false,
      crs: L.CRS.Simple,
      center: [0, 0],
      zoom: 0,
      minZoom: 0,
      maxZoom: limits.maxZoom,
      attributionControl: false,
      doubleClickZoom: false,
      preferCanvas: false,
    });
    for (const pane of Object.values(MAP_PANES)) {
      this.map.createPane(pane.name).style.zIndex = String(pane.zIndex);
    }
    this.playersLayer.addTo(this.map);
    this.annotationsLayer.addTo(this.map);
    this.preview = new DraftLayer(this.map);
    this.bindMap();
    this.resize = new ResizeObserver(() => this.resizeMap());
    this.resize.observe(canvas);
  }

  private resizeMap() {
    if (!this.active) return;
    this.map.invalidateSize({ animate: false });
    const world = this.world;
    if (!this.pendingFit || !world) return;
    const size = this.map.getSize();
    if (size.x <= 0 || size.y <= 0) return;
    this.pendingFit = false;
    if (world.bounds)
      this.map.fitBounds(
        world.bounds.map((point) => toLatLng(world, point)) as Leaflet.LatLngBoundsLiteral,
        { padding: [24, 24], maxZoom: world.zoom.max, animate: false },
      );
    else this.map.setView(toLatLng(world, world.center), world.zoom.initial);
  }

  async fitExplored() {
    if (!this.world) return;
    this.pendingFit = true;
    // Closing the index can change the available width before ResizeObserver runs.
    await tick();
    this.resizeMap();
  }

  setActive(active: boolean) {
    if (this.destroyed || active === this.active) return;
    if (!active) this.flushView();
    this.active = active;
    if (active) {
      this.reads = new AbortController();
      this.resizeMap();
      this.tick(true);
      this.timer = window.setInterval(() => this.tick(), 1000);
    } else {
      this.reads.abort();
      this.tileLayer?.cancelRefresh();
      this.cancelTimers();
      this.clearPlayers();
    }
  }

  private cancelTimers() {
    if (this.timer !== null) window.clearInterval(this.timer);
    if (this.tileTimer !== null) window.clearTimeout(this.tileTimer);
    this.timer = this.tileTimer = null;
  }

  private get signal() {
    return AbortSignal.any([this.reads.signal, this.worldLifetime.signal]);
  }
  private isCurrent(revision: number): boolean {
    return !this.destroyed && revision === this.revision;
  }
  private url(suffix: string): string {
    return apiUrl(this.mapApiUrl, suffix);
  }
  private worldUrl(world: string, suffix: string): string {
    return this.url(`/worlds/${encodeURIComponent(world)}/${suffix}`);
  }
  private recovered(context: FailureContext) {
    this.failures.delete(context);
  }

  private setFailure(context: FailureContext, message: string, status?: number) {
    this.failures.delete(context);
    this.failures.set(context, { context, message, status });
  }

  private failure(error: unknown, context: FailureContext, revision = this.revision) {
    if (!this.isCurrent(revision) || (error instanceof DOMException && error.name === 'AbortError'))
      return;
    if (sessionExpired(error)) return redirectToSignIn();
    const message = errorMessage(error);
    this.setFailure(context, message, error instanceof ApiError ? error.status : undefined);
    if (error instanceof ApiError && error.status < 500) return;
    const key = `${context}:${message}`;
    const now = performance.now();
    if (now - (this.errorReports.get(key) ?? -Infinity) < 30000) return;
    if (this.errorReports.size >= 32) this.errorReports.clear();
    this.errorReports.set(key, now);
    console.error('[mod-map]', context, error);
    void fetch('/mod-web/client-errors/map', {
      method: 'POST',
      keepalive: true,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        context,
        message,
        stack: error instanceof Error ? error.stack : null,
        page_path: window.location.pathname,
        app_name: this.path.app_name,
        node_name: this.path.node_name,
        map_api_url: this.mapApiUrl,
      }),
    }).catch(() => {});
  }

  refresh(name = this.world?.name) {
    if (!this.active) return;
    this.refreshing = true;
    void this.polls.metadata.task
      .run(() => this.bootstrap(name, true), true)
      .catch((error) => this.failure(error, 'metadata'))
      .finally(() => {
        this.refreshing = false;
      });
  }

  /** Retry only the failed read. A poll already in flight is still an automatic attempt. */
  retryRead() {
    if (!this.active) return;
    const context = this.readError?.context;
    switch (context) {
      case 'metadata':
      case 'players':
      case 'annotations':
        return this.poll(context);
      case 'terrain':
        if (!this.tileLayer?.refreshing) return this.refreshTiles();
    }
  }

  private poll(context: Poll, force = false) {
    const { task, read } = this.polls[context];
    if (task.busy && !force) return;
    // The manifest itself can replace the current world.
    const revision = context === 'metadata' ? undefined : this.revision;
    return task.run(read, force).catch((error) => this.failure(error, context, revision));
  }

  private tick(force = false, refreshMetadata = true) {
    if (!this.active) return;
    if (this.pendingFit) this.resizeMap();
    const now = performance.now();
    if (refreshMetadata && (force || now - this.lastMetadata >= refreshMs)) {
      this.lastMetadata = now;
      void this.poll('metadata', force);
    }
    if (!this.world) return;
    if (
      this.world.player_tracker &&
      (force || now - this.lastPlayers >= this.world.player_tracker.update_interval * 1000)
    ) {
      this.lastPlayers = now;
      void this.poll('players', force);
    }
    if (force || now - this.lastAnnotations >= refreshMs) {
      this.lastAnnotations = now;
      void this.poll('annotations', force);
    }
    if (force || now - this.lastTiles >= this.world.tiles_update_interval * 1000) {
      this.lastTiles = now;
      void this.refreshTiles();
    }
  }

  private async bootstrap(worldName = this.world?.name, force = false) {
    if (!this.active) return;
    const signal = this.reads.signal;
    const result = await fetchJson(this.url('/manifest'), {
      signal,
    });
    if (!result || signal.aborted) return;
    const manifest = result.data;
    if (!validateManifest(manifest)) throw new Error('Map manifest is invalid.');
    const names = new Set(manifest.worlds.map(({ name }) => name));
    if (
      manifest.readiness === 'ready'
        ? names.size !== manifest.worlds.length || !names.has(manifest.initial_world_name ?? '')
        : names.size !== 0 || manifest.initial_world_name !== null
    )
      throw new Error('Map manifest is invalid.');
    this.lastMetadata = performance.now();
    if (manifest.readiness !== 'ready' || (this.world && !names.has(this.world.name))) {
      this.manifest = manifest;
      if (this.world) this.clearWorld();
      this.recovered('metadata');
      if (manifest.readiness !== 'ready') return;
    }
    const summary =
      manifest.worlds.find((world) => world.name === worldName) ??
      manifest.worlds.find((world) => world.name === manifest.initial_world_name);
    if (!summary) throw new Error('Map manifest is missing its initial world.');
    const settings = await fetchJson(this.worldUrl(summary.name, 'settings'), {
      signal,
    });
    if (!settings || signal.aborted) return;
    const data = settings.data;
    if (!validateWorldSettings(data) || data.zoom.initial > data.zoom.max + data.zoom.extra)
      throw new Error('Map world settings are invalid.');
    const world: World = {
      ...summary,
      ...data,
      scale: 1 / 2 ** data.zoom.max,
    };
    const changed =
      !this.world ||
      this.world.name !== world.name ||
      this.world.zoom.max !== world.zoom.max ||
      this.world.zoom.extra !== world.zoom.extra ||
      this.world.tile_size !== world.tile_size ||
      this.world.north_positive !== world.north_positive;
    const trackingChanged = Boolean(this.world?.player_tracker) !== Boolean(world.player_tracker);
    this.manifest = manifest;
    if (changed) {
      if (this.world) this.clearWorld();
      this.world = world;
      const revision = this.revision;
      // The pinned index and loading message change the space available for the first view.
      await tick();
      if (!this.isCurrent(revision)) return;
      this.map.setMaxZoom(world.zoom.max + world.zoom.extra);
      this.map.setMinZoom(0);
      const saved = readView(this.viewKey(), world);
      this.pendingFit = !saved && !!world.bounds;
      this.resizeMap();
      if (saved) this.map.setView(toLatLng(world, saved), saved.zoom, { animate: false });
      else if (!world.bounds)
        this.map.setView(toLatLng(world, world.center), world.zoom.initial, { animate: false });
      this.tileLayer = new MapTileLayer(
        this.mapApiUrl,
        world,
        (bounds) => {
          if (this.isCurrent(revision) && this.world) {
            this.world.bounds = bounds;
            this.recovered('terrain');
          }
        },
        (failed) => {
          if (!this.isCurrent(revision)) return;
          this.terrainFailed = failed;
        },
      ).addTo(this.map);
    } else this.world = world;
    if (trackingChanged) {
      this.lastPlayers = -Infinity;
      if (!world.player_tracker) {
        this.clearPlayers();
        this.recovered('players');
      }
    }
    this.coordinatesAt();
    this.recovered('metadata');
    if (changed || force) this.tick(true, false);
    else if (trackingChanged) this.tick(false, false);
  }

  private clearWorld(): void {
    this.flushView();
    this.worldLifetime.abort();
    this.worldLifetime = new AbortController();
    this.revision++;
    this.failures.clear();
    this.tileLayer?.remove();
    this.tileLayer = null;
    this.annotationsLayer.clearLayers();
    this.clearPlayers();
    this.annotationMarkers.clear();
    this.annotations = [];
    this.selectedId = undefined;
    this.canCreate = this.busy = this.terrainFailed = this.pendingFit = false;
    this.cancelDraft();
    this.world = undefined;
    this.coordinates = '';
  }

  private clearPlayers(): void {
    this.playersLayer.clearLayers();
    this.playerMarkers.clear();
    if (this.expiryTimer !== null) window.clearTimeout(this.expiryTimer);
    this.expiryTimer = this.playersExpireAt = null;
    this.pendingFocus = null;
    if (this.players.length) this.players = [];
  }

  private async refreshPlayers(): Promise<void> {
    const world = this.world;
    if (!this.active || !world?.player_tracker) {
      this.clearPlayers();
      this.recovered('players');
      return;
    }
    const revision = this.revision;
    const requestedAt = performance.now();
    try {
      const result = await fetchJson(this.worldUrl(world.name, 'players'), {
        signal: this.signal,
      });
      if (!result || !this.isCurrent(revision) || !this.world?.player_tracker) return;
      if (!validatePlayers(result.data)) throw new Error('Player positions are invalid.');
      const { players, max_age_seconds: maxAge } = result.data;
      const expires = requestedAt + Math.min(maxAge, world.player_tracker.max_age_seconds) * 1000;
      if (performance.now() >= expires) {
        this.clearPlayers();
        this.recovered('players');
        return;
      }
      const keys = new Set<string>();
      for (const { id } of players) {
        if (keys.has(id)) throw new Error('Player positions contain duplicate IDs.');
        keys.add(id);
      }
      let changed = this.players.length !== players.length;
      for (const [index, player] of players.entries()) {
        const key = player.id;
        changed ||= this.players[index]?.id !== key;
        let entry = this.playerMarkers.get(key);
        if (!entry) {
          const marker = L.circleMarker(toLatLng(world, player), {
            radius: 8,
            color: '#10151c',
            className: 'map-player',
            fillColor: '#4af2b4',
            fillOpacity: 0.95,
            weight: 2,
            bubblingMouseEvents: false,
            pane: MAP_PANES.players.name,
          }).addTo(this.playersLayer);
          entry = { player, marker, label: new MapLabel(marker, 'player') };
          this.playerMarkers.set(key, entry);
          this.labelPlayer(entry);
          marker.on('click', () => this.focusPlayer(key));
        } else {
          const moved = entry.player.x !== player.x || entry.player.z !== player.z;
          const renamed = entry.player.name !== player.name;
          if (!moved && !renamed) {
            players[index] = entry.player;
            continue;
          }
          changed = true;
          if (moved) entry.marker.setLatLng(toLatLng(world, player));
          entry.player = player;
          if (renamed) this.labelPlayer(entry);
        }
      }
      for (const [key, entry] of this.playerMarkers)
        if (!keys.has(key)) {
          this.playersLayer.removeLayer(entry.marker);
          this.playerMarkers.delete(key);
        }
      if (this.expiryTimer !== null) window.clearTimeout(this.expiryTimer);
      this.playersExpireAt = expires;
      this.expiryTimer = window.setTimeout(() => this.clearPlayers(), expires - performance.now());
      if (changed) this.players = players;
      this.recovered('players');
    } catch (error) {
      if (this.isCurrent(revision)) this.clearPlayers();
      throw error;
    }
  }

  focusPlayer(key: string): void {
    if (this.playersExpireAt !== null && performance.now() >= this.playersExpireAt) {
      this.clearPlayers();
      return;
    }
    if (!this.world || this.destroyed) return;
    if (this.zooming) {
      this.pendingFocus = key;
      return;
    }
    const player = this.playerMarkers.get(key)?.player;
    if (player) {
      this.map.panTo(toLatLng(this.world, player));
      this.select();
    }
  }

  private async refreshAnnotations(): Promise<void> {
    const revision = this.revision;
    const world = this.world;
    if (!world || !this.active) return;
    const request = ++this.annotationRequest;
    const result = await fetchJson(this.worldUrl(world.name, 'annotations'), {
      signal: this.signal,
    }).catch((error: unknown) => {
      if (request === this.annotationRequest) throw error;
      return null;
    });
    if (!result || !this.isCurrent(revision) || request !== this.annotationRequest) return;
    if (!validateAnnotations(result.data)) throw new Error('Map annotations are invalid.');
    const { annotations, can_create } = result.data;
    this.publishAnnotations(world, annotations);
    this.canCreate = can_create;
    this.recovered('annotations');
  }

  private publishAnnotations(world: World, next: Annotation[]) {
    const ids = new Set<string>();
    for (const annotation of next) {
      if (!validShape(annotation) || ids.has(annotation.annotation_id))
        throw new Error('Map annotations are invalid.');
      ids.add(annotation.annotation_id);
    }
    for (const [index, annotation] of next.entries()) {
      const id = annotation.annotation_id;
      const old = this.annotationMarkers.get(id);
      if (old && sameOverlay(old.annotation, annotation)) {
        const previous = old.annotation;
        if (
          previous.revision === annotation.revision &&
          previous.can_modify === annotation.can_modify &&
          previous.created_at_unix_ms === annotation.created_at_unix_ms &&
          previous.created_by_name === annotation.created_by_name
        )
          next[index] = previous;
        else old.annotation = annotation;
        continue;
      }
      const layer = annotationLayer(world, annotation);
      if (old) this.annotationsLayer.removeLayer(old.layer);
      layer.on('click', () => {
        if (!this.draft) this.select(id);
      });
      layer.addTo(this.annotationsLayer);
      const entry = {
        annotation,
        layer,
        label: new MapLabel(layer, annotation.shape, annotation.color_hex),
      };
      this.annotationMarkers.set(id, entry);
      this.labelAnnotation(entry);
    }
    for (const [id, entry] of this.annotationMarkers) {
      if (ids.has(id)) continue;
      this.annotationsLayer.removeLayer(entry.layer);
      this.annotationMarkers.delete(id);
    }
    if (
      next.length === this.annotations.length &&
      next.every((item, i) => item === this.annotations[i])
    )
      return;
    this.annotations = next;
    if (this.selectedId && !ids.has(this.selectedId) && !this.draft) {
      this.selectedId = undefined;
      this.recovered('delete-annotation');
    }
    const original = this.draft?.original;
    if (
      original &&
      (!this.selected ||
        original.revision !== this.selected.revision ||
        !sameOverlay(original, this.selected))
    )
      this.conflict = true;
  }

  private labelPlayer({ label, player }: PlayerMarker) {
    label.show(player.name, this.prefs.data.labels !== 'Selected');
  }

  private labelAnnotation({ layer, label, annotation }: AnnotationMarker) {
    const selected = this.selectedId === annotation.annotation_id;
    label.show(annotation.label, selected || this.prefs.data.labels === 'All');
    for (const element of [layer.getElement(), label.getElement()])
      element?.classList.toggle('map-selected', selected);
  }

  updateLabels() {
    for (const marker of this.annotationMarkers.values()) this.labelAnnotation(marker);
    for (const marker of this.playerMarkers.values()) this.labelPlayer(marker);
  }

  select(id?: string, focus = false) {
    if (this.busy || this.draft) return;
    const entry = id && this.annotationMarkers.get(id);
    if (this.selectedId !== id) {
      this.recovered('delete-annotation');
      const previous = this.selectedId && this.annotationMarkers.get(this.selectedId);
      this.selectedId = id;
      if (previous) this.labelAnnotation(previous);
      if (entry) this.labelAnnotation(entry);
    }
    if (!entry) return;
    if (focus && this.world) {
      if (entry.layer instanceof L.Marker)
        this.map.panTo(entry.layer.getLatLng(), { animate: false });
      else
        this.map.fitBounds(entry.layer.getBounds(), {
          animate: false,
          padding: [48, 48],
          maxZoom: this.world.zoom.max,
        });
    }
  }

  private refreshTiles(reason: TileRefresh = 'revalidate') {
    if (this.tileTimer !== null) window.clearTimeout(this.tileTimer);
    this.tileTimer = null;
    const revision = this.revision;
    const refresh = this.failures.has('terrain') ? 'revalidate' : reason;
    return this.tileLayer?.refresh(this.map, refresh).catch((error) => {
      if (!this.isCurrent(revision)) return;
      this.terrainFailed = true;
      this.failure(error, 'terrain', revision);
    });
  }

  private schedulePan(): void {
    if (this.tileTimer !== null) window.clearTimeout(this.tileTimer);
    const revision = this.revision;
    this.tileTimer = window.setTimeout(() => {
      this.tileTimer = null;
      if (!this.active || !this.world || !this.isCurrent(revision)) return;
      void this.refreshTiles('move');
    }, panDelayMs);
  }

  private viewKey(): string {
    return `${this.prefs.key}.view.${this.world?.name}`;
  }
  private flushView(): void {
    if (this.viewTimer === null) return;
    window.clearTimeout(this.viewTimer);
    this.viewTimer = null;
    if (this.world && !this.pendingFit && this.active)
      writeView(this.viewKey(), {
        ...toPoint(this.world, this.map.getCenter()),
        zoom: this.map.getZoom(),
      });
  }
  private coordinatesAt(latlng?: Leaflet.LatLng) {
    if (this.world)
      this.coordinates = formatCoordinates(
        this.world,
        toPoint(this.world, latlng ?? this.map.getCenter()),
      );
  }

  clearNavigationError() {
    this.recovered('navigation');
  }

  go(north: string, east: string) {
    const world = this.world;
    if (!world) return false;
    const point = { x: Number(east), z: Number(north) * (world.north_positive ? 1 : -1) };
    if (!north.trim() || !east.trim() || !navigable(world, point)) {
      this.setFailure('navigation', 'Enter valid north/east coordinates.');
      return false;
    }
    this.recovered('navigation');
    this.map.panTo(toLatLng(world, point));
    return true;
  }

  start(shape: Draft['shape']) {
    if (!this.canCreate || this.busy || this.draft) return;
    this.select();
    this.draft = {
      shape,
      label: '',
      color_hex: defaultColor,
      points: [],
      original: null,
      phase: 'drawing',
    };
  }

  edit() {
    const original = this.selected;
    if (!original?.can_modify || this.draft || this.busy) return;
    const { shape, label, color_hex, points } = original;
    this.draft = { shape, label, color_hex, points: [...points], original, phase: 'labeling' };
    this.draw();
  }

  cancelDraft() {
    if (this.busy) return;
    this.preview.clear();
    this.draft = undefined;
    this.conflict = false;
    this.recovered('save-annotation');
    this.select();
  }

  changePhase(phase: Draft['phase']) {
    if (!this.draft || this.busy || (phase === 'labeling' && !this.canFinish)) return;
    this.draft.phase = phase;
    this.draw();
  }

  undo() {
    if (!this.draft || this.draft.phase === 'labeling' || this.busy) return;
    this.draft.points.pop();
    this.draw();
  }

  setColor(color: string) {
    if (!this.draft || this.busy) return;
    this.draft.color_hex = color;
    this.preview.color(color);
  }

  private draw() {
    const draft = this.draft;
    if (!this.world || !draft) return;
    this.preview.draw(this.world, draft, (index, point) => {
      if (this.draft !== draft || this.busy) return;
      const previous = draft.points[index - 1];
      draft.points[index] =
        previous && this.prefs.data.snap ? snapLinePoint(previous, point) : point;
      this.draw();
    });
  }

  async saveDraft(mode: 'save' | 'copy' = 'save') {
    const draft = this.draft;
    if (
      !draft ||
      !this.canSave ||
      draft.phase !== 'labeling' ||
      this.conflict !== (mode === 'copy')
    )
      return;
    const { shape, color_hex, points } = draft;
    const label = draft.label.trim();
    if (label.length > limits.maxAnnotationLabel) {
      this.setFailure(
        'save-annotation',
        `Label must be at most ${limits.maxAnnotationLabel} characters.`,
      );
      return;
    }
    const data: AnnotationDraft = { shape, color_hex, points, label };
    const original = draft.original;
    if (original && mode === 'save')
      await this.mutate({
        action: 'edit',
        id: original.annotation_id,
        body: { revision: original.revision, draft: data },
      });
    else await this.mutate({ action: 'create', body: data });
  }

  async deleteSelected() {
    if (this.draft || !this.selected?.can_modify) return;
    const { annotation_id: id, revision } = this.selected;
    await this.mutate({ action: 'delete', id, body: { revision } });
  }

  private async mutate(change: AnnotationChange) {
    const world = this.world;
    if (!this.active || this.busy || !world) return;
    const context = change.action === 'delete' ? 'delete-annotation' : 'save-annotation';
    const suffix =
      change.action === 'create' ? '' : `/${encodeURIComponent(change.id)}/${change.action}`;
    const revision = this.revision;
    this.recovered(context);
    this.busy = true;
    try {
      const result = await fetchJson(this.worldUrl(world.name, 'annotations' + suffix), {
        method: 'POST',
        signal: this.worldLifetime.signal,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(change.body),
      });
      if (!this.isCurrent(revision)) return;
      const saved = result?.data;
      if (
        !validateAnnotation(saved) ||
        !validShape(saved) ||
        (change.action !== 'create' && saved.annotation_id !== change.id)
      )
        throw new Error('Map annotation response is invalid.');
      this.busy = false;
      this.cancelDraft();
      // A successful write is authoritative even when the following read is unavailable.
      const next = this.annotations.slice();
      const index = next.findIndex((item) => item.annotation_id === saved.annotation_id);
      if (change.action === 'delete') {
        if (index !== -1) next.splice(index, 1);
      } else if (index === -1) next.push(saved);
      else if (next[index]!.revision <= saved.revision) next[index] = saved;
      this.publishAnnotations(world, next);
    } catch (error) {
      if (!this.isCurrent(revision)) return;
      this.busy = false;
      const status = error instanceof ApiError ? error.status : undefined;
      if (change.action === 'edit' && (status === 412 || status === 404)) {
        this.conflict = true;
      } else this.failure(error, context, revision);
      if (status !== 412 && status !== 404 && status !== 403) return;
    }
    void this.refreshAnnotations().catch((error) => this.failure(error, 'annotations', revision));
  }

  private bindMap() {
    this.map.on('click', (event: Leaflet.LeafletMouseEvent) => {
      if (!this.draft) return this.select();
      if (
        !this.world ||
        this.busy ||
        this.draft.phase === 'labeling' ||
        event.originalEvent.detail > 1
      )
        return;
      const point = toPoint(this.world, event.latlng);
      const { points, shape } = this.draft;
      if (shape === 'marker') {
        this.draft.points = [point];
        this.changePhase('labeling');
        return;
      }
      const anchor = points.at(-1);
      const next = anchor && this.prefs.data.snap ? snapLinePoint(anchor, point) : point;
      if (
        (anchor && anchor.x === next.x && anchor.z === next.z) ||
        points.length >= limits.maxAnnotationPoints
      )
        return;
      points.push(next);
      this.draw();
    });
    this.map.on('mousemove', (event: Leaflet.LeafletMouseEvent) => {
      this.coordinatesAt(event.latlng);
      const draft = this.draft;
      if (
        !this.world ||
        !draft ||
        draft.phase === 'labeling' ||
        draft.shape !== 'polyline' ||
        draft.points.length >= limits.maxAnnotationPoints
      )
        return;
      const anchor = draft.points.at(-1);
      if (!anchor) return;
      const raw = toPoint(this.world, event.latlng);
      this.preview.cursor(
        this.world,
        anchor,
        this.prefs.data.snap ? snapLinePoint(anchor, raw) : raw,
      );
    });
    this.map.on('dblclick', () => {
      if (this.draft?.shape === 'polyline') this.changePhase('labeling');
    });
    this.map.on('contextmenu', (event: Leaflet.LeafletMouseEvent) => {
      if (!this.draft) return;
      event.originalEvent.preventDefault();
      this.cancelDraft();
    });
    this.map.on('zoomstart', () => {
      this.zooming = true;
    });
    this.map.on('zoomend', () => {
      this.zooming = false;
      const key = this.pendingFocus;
      this.pendingFocus = null;
      if (key) this.focusPlayer(key);
    });
    this.map.on('moveend', () => {
      const zoom = this.map.getZoom();
      const zoomed = this.zoom !== zoom;
      this.zoom = zoom;
      if (!this.active || !this.world) return;
      this.coordinatesAt();
      if (this.tileLayer) {
        if (zoomed) void this.refreshTiles('move');
        else this.schedulePan();
      }
      if (this.viewTimer !== null) window.clearTimeout(this.viewTimer);
      this.viewTimer = window.setTimeout(() => this.flushView(), 250);
    });
    this.map.on('mouseout', () => {
      this.coordinatesAt();
      this.preview.hideGuide();
    });
  }
  destroy(): void {
    if (this.destroyed) return;
    this.flushView();
    this.destroyed = true;
    this.reads.abort();
    this.worldLifetime.abort();
    for (const { task } of Object.values(this.polls)) task.cancel();
    this.resize.disconnect();
    this.cancelTimers();
    this.clearPlayers();
    this.active = false;
    this.map.remove();
  }
}
