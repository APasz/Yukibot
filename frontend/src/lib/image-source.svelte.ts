import { on } from 'svelte/events';

/** Retry failed images on reconnect or a URL change, never on routine snapshots. */
export function imageSource(
  preferred: () => string | null | undefined,
  fallback?: () => string | null,
) {
  const preferredUrl = $derived(preferred() ?? null);
  let primary = $derived(preferredUrl);
  const source = $derived(primary ?? fallback?.() ?? null);
  let visible = $derived(source);

  $effect(() => {
    if (primary === preferredUrl && visible === source) return;
    return on(window, 'online', () => {
      primary = preferredUrl;
      visible = source;
    });
  });

  return {
    get src() {
      return visible;
    },
    failed(event: Event & { currentTarget: Element }) {
      if (event.currentTarget.getAttribute('src') !== visible) return;
      if (primary && primary !== fallback?.()) primary = null;
      else visible = null;
    },
  };
}
