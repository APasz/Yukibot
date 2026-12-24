import type { components } from '../generated/api';

export type Coordinate = components['schemas']['MapCoordinate'];
export type Manifest = components['schemas']['MapManifest'];
export type Annotation = components['schemas']['MapAnnotation'];
export type AnnotationDraft = components['schemas']['MapAnnotationDraft'];
export type WorldSettings = components['schemas']['MapWorldSettings'];
export type TileIndex = components['schemas']['MapTileIndexResponse'];
export type World = Manifest['worlds'][number] & WorldSettings & { scale: number };
export type Player = components['schemas']['MapPlayer'];
export type PlayerResponse = components['schemas']['MapPlayerList'];

export type Edit = components['schemas']['MapAnnotationEdit'];
export type Selection = components['schemas']['MapAnnotationSelection'];

export interface Draft extends AnnotationDraft {
  original: Annotation | null;
  phase: 'drawing' | 'reshaping' | 'labeling';
}
