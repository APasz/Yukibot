import type { components } from '../generated/api';
import { validateHomeSnapshot } from '../generated/home-validator';

export type HomeConfiguration = components['schemas']['HomeConfiguration'];
export type HomeSnapshot = components['schemas']['HomeSnapshot'];
export type HomeApp = components['schemas']['HomeApp'];
export type HomeCapability = components['schemas']['HomeCapability'];

export function checkedHomeSnapshot(value: unknown): HomeSnapshot {
  if (
    !validateHomeSnapshot(value) ||
    value.nodes.some(
      (node) => node.updated_at != null && !Number.isFinite(Date.parse(node.updated_at)),
    )
  ) {
    throw new Error('The dashboard received invalid node state.');
  }
  return value;
}

export function featuredCapabilities(app: HomeApp): HomeCapability[] {
  return app.capabilities
    .filter(
      (capability): capability is HomeCapability & { feature_order: number } =>
        capability.feature_order != null,
    )
    .sort((left, right) => left.feature_order - right.feature_order);
}

export function pointTone(available: number, capacity: number): 'negative' | 'warning' | 'neutral' {
  return available <= 0 ? 'negative' : available * 4 <= capacity ? 'warning' : 'neutral';
}

export function shortcutHref(event: MouseEvent, capability: HomeCapability): string {
  return event.shiftKey && capability.popout_href ? capability.popout_href : capability.href;
}

const updateTimeFormat = new Intl.DateTimeFormat(undefined, {
  dateStyle: 'medium',
  timeStyle: 'short',
});

export function updatedTime(value: string): string {
  return updateTimeFormat.format(new Date(value));
}
