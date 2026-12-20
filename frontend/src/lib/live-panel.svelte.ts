import { onDestroy, untrack } from 'svelte';
import { ApiError } from './api';
import { watchLive } from './live';

export function requirePanelViewer(expected: string, actual: string) {
  if (expected !== actual) throw new ApiError(403, 'Account changed. Reload this page.');
}

/** Keep drafts mounted and release the stream while the panel is hidden. */
export function livePanel(active: () => boolean, options: Parameters<typeof watchLive>[0]) {
  const stream = watchLive({ ...options, initiallyPaused: true });
  $effect(() => {
    untrack(active() ? stream.resume : stream.pause);
  });
  onDestroy(stream.close);
  return stream;
}
