import { on } from 'svelte/events';

/** Retry failed images on reconnect or a URL change, never on routine snapshots. */
export function imageSource(
  preferred: () => string | null | undefined,
  fallback?: () => string | null,
) {
  const source = $derived(preferred() ?? fallback?.() ?? null);
  let visible = $derived(source);

  $effect(() => {
    if (visible === source) return;
    return on(window, 'online', () => {
      visible = source;
    });
  });

  return {
    get src() {
      return visible;
    },
    failed(event: Event & { currentTarget: Element }) {
      if (event.currentTarget.getAttribute('src') !== visible) return;
      const alternative = fallback?.() ?? null;
      visible = visible === alternative ? null : alternative;
    },
  };
}
