import { createContext } from 'svelte';
import type { IconName } from './Icon.svelte';
import type { Identity } from './types';
import type { Action } from './workspace/model';

export type PowerButtonSettings = Identity['power_buttons'];
export type PowerButtonTarget = Exclude<keyof PowerButtonSettings, 'home_stop_error'>;
export type PowerButtonStyle = PowerButtonSettings[PowerButtonTarget];

export const [usePowerButtons, providePowerButtons] = createContext<() => PowerButtonSettings>();

export function powerIcon(action: Action | null, style: PowerButtonStyle): IconName {
  if (action === 'kill') return 'disabled';
  if (action === 'stop') return 'stop';
  return action === 'start' && style === 'playback' ? 'play' : 'power';
}

export function powerTone(
  action: Action,
  target: PowerButtonTarget,
  settings: PowerButtonSettings,
) {
  if (action === 'start') return 'positive';
  if (action === 'kill') return 'negative';
  return target === 'home_start_stop' && settings.home_stop_error ? 'negative' : 'warning';
}
