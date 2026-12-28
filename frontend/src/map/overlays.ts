import type * as Leaflet from 'leaflet';
import L, { MAP_PANES } from './leaflet';
import { toLatLng, toPoint } from './coordinates';
import type { Annotation, Coordinate, Draft, World } from './types';

export const defaultColor = '#FFCB61';
const preview = { pane: MAP_PANES.preview.name, interactive: false };
const stroke = { weight: 4, dashArray: '9 6', className: 'map-line' };

const labelOffsets = { player: 9, marker: 28, polyline: 1 } satisfies Record<
  'player' | Annotation['shape'],
  number
>;

/** Keep Leaflet's hover and focus handlers bound once for the lifetime of the layer. */
export class MapLabel extends L.Tooltip {
  private readonly content = document.createElement('span');
  private readonly labelClass: string;

  constructor(
    private readonly layer: Leaflet.Layer,
    kind: keyof typeof labelOffsets,
    color?: string,
  ) {
    super({
      permanent: false,
      direction: 'top',
      className: 'leaflet-tooltip-top map-hint',
      offset: [0, -labelOffsets[kind]],
    });
    this.labelClass = kind === 'player' ? 'mod-map-player-label' : 'mod-map-annotation-label';
    L.DomEvent.disableClickPropagation(this.content);
    this.content.onclick = () => layer.fire('click');
    if (color) this.content.style.borderColor = color;
    layer.bindTooltip(this.setContent(this.content));
  }

  show(text: string, permanent: boolean) {
    if (this.content.textContent !== text) this.content.textContent = text;
    if (this.options.permanent === permanent) return;
    this.options.permanent = permanent;
    if (permanent) {
      this.layer.openTooltip();
      this.getElement()?.classList.replace('map-hint', this.labelClass);
    } else {
      this.layer.closeTooltip();
      this.getElement()?.classList.replace(this.labelClass, 'map-hint');
    }
  }

  override close(): this {
    // Ignore mouseout and blur on permanent labels, but always close on layer removal.
    if (this.options.permanent && this._map?.hasLayer(this.layer)) return this;
    return super.close();
  }

  // CSS centres the label above its anchor without a layout read on every zoom frame.
  protected _setPosition(point: Leaflet.Point): void {
    const element = this.getElement();
    if (element) L.DomUtil.setPosition(element, point.add(this.options.offset ?? [0, 0]));
  }
}

export function annotationLayer(world: World, annotation: Annotation) {
  const options = { pane: MAP_PANES.annotations.name, bubblingMouseEvents: false };
  const point = annotation.points[0];
  if (!point) throw new Error('Annotation has no points.');
  const color = annotation.color_hex;
  if (annotation.shape === 'polyline')
    return L.polyline(
      annotation.points.map((point) => toLatLng(world, point)),
      { ...options, ...stroke, color },
    );
  const pin = document.createElement('span');
  pin.style.backgroundColor = color;
  const marker = L.marker(toLatLng(world, point), {
    ...options,
    icon: L.divIcon({ className: 'map-pin', html: pin, iconSize: [24, 30], iconAnchor: [12, 30] }),
  });
  marker.on('add', () => marker.getElement()?.setAttribute('aria-label', annotation.label));
  return marker;
}

/** Keep the cursor segment separate so pointer moves never redraw the completed line. */
export class DraftLayer {
  private readonly layers = L.layerGroup();
  private readonly guide = L.polyline([], {
    ...preview,
    weight: 2,
    dashArray: '5 5',
    color: 'var(--draft)',
  });
  private readonly line = L.polyline([], { ...preview, ...stroke, color: 'var(--draft)' });
  private readonly vertices: (Leaflet.CircleMarker | Leaflet.Marker)[] = [];
  private readonly pane: HTMLElement;
  private reshaping = false;

  constructor(map: Leaflet.Map) {
    const pane = map.getPane(preview.pane);
    if (!pane) throw new Error('Missing map preview pane.');
    this.pane = pane;
    // Releasing one handle over another sends their shared pane a synthetic click.
    pane.addEventListener('click', (event) => {
      if (event.target === pane) event.stopPropagation();
    });
    this.layers.addTo(map);
  }

  color(value: string) {
    this.pane.style.setProperty('--draft', value);
  }

  clear() {
    this.layers.clearLayers();
    this.vertices.length = 0;
    this.reshaping = false;
  }

  draw(world: World, draft: Draft, move: (index: number, point: Coordinate) => void) {
    const positions = draft.points.map((point) => toLatLng(world, point));
    this.hideGuide();
    const reshaping = draft.phase === 'reshaping';
    if (reshaping !== this.reshaping) {
      this.clear();
      this.reshaping = reshaping;
    }
    this.color(draft.color_hex);
    if (draft.shape === 'polyline') this.line.setLatLngs(positions).addTo(this.layers);
    while (this.vertices.length > positions.length) this.layers.removeLayer(this.vertices.pop()!);
    positions.forEach((position, index) => {
      const vertex = this.vertices[index];
      if (vertex) {
        if (!vertex.getLatLng().equals(position)) vertex.setLatLng(position);
      } else if (reshaping) {
        const marker = L.marker(position, {
          pane: preview.pane,
          draggable: true,
          icon: L.divIcon({ className: 'map-handle', iconSize: [28, 28] }),
        });
        marker.on('add', () => {
          const handle = marker.getElement();
          if (handle) handle.ariaLabel = handle.dataset.tooltip = 'Drag point ' + (index + 1);
        });
        marker.on('dragend', () => move(index, toPoint(world, marker.getLatLng())));
        this.vertices.push(marker.addTo(this.layers));
      } else {
        this.vertices.push(
          L.circleMarker(position, {
            ...preview,
            radius: draft.shape === 'marker' ? 9 : 5,
            fillOpacity: 1,
            weight: 2,
            color: '#15151b',
            fillColor: 'var(--draft)',
            className: 'map-vertex',
          }).addTo(this.layers),
        );
      }
    });
  }

  cursor(world: World, anchor: Coordinate, point: Coordinate) {
    this.guide.setLatLngs([toLatLng(world, anchor), toLatLng(world, point)]).addTo(this.layers);
  }

  hideGuide() {
    this.layers.removeLayer(this.guide);
  }
}
