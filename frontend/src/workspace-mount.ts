import { unmount, type mount } from 'svelte';
import baseCss from './style.css?inline';

type Mounted = { dispose: () => void; retained: () => boolean };
const shadowCss = baseCss.replaceAll(':root', ':host') + '\n:host { display: block; width: 100%; }';
const mounted = new Map<HTMLElement, Mounted>();
let recheck: ReturnType<typeof setTimeout> | undefined;

function collectRemoved(): void {
  let retainedDetached = false;
  for (const [host, entry] of mounted) {
    if (host.isConnected) continue;
    if (entry.retained()) {
      retainedDetached = true;
      continue;
    }
    mounted.delete(host);
    entry.dispose();
  }
  if (!mounted.size) removalObserver.disconnect();
  if (retainedDetached && recheck === undefined) {
    recheck = setTimeout(() => {
      recheck = undefined;
      collectRemoved();
    }, 5000);
  }
}

const removalObserver = new MutationObserver((mutations) => {
  if (!mutations.some((mutation) => mutation.removedNodes.length)) return;
  collectRemoved();
});

export function disposeOnRemoval(
  host: HTMLElement,
  instance: ReturnType<typeof mount>,
  cleanup = (): void => {},
  retained = (): boolean => false,
): void {
  if (!mounted.size) removalObserver.observe(document, { childList: true, subtree: true });
  mounted.set(host, {
    retained,
    dispose: () => {
      cleanup();
      void unmount(instance);
    },
  });
  if (!host.isConnected) collectRemoved();
}

export async function prepare(
  host: HTMLElement,
  stylesheets: readonly string[],
): Promise<ShadowRoot> {
  const root = host.attachShadow({ mode: 'open' });
  const base = document.createElement('style');
  base.textContent = shadowCss;
  root.append(base);
  await Promise.all(
    stylesheets.map(
      (href) =>
        new Promise<void>((resolve, reject) => {
          const link = document.createElement('link');
          link.rel = 'stylesheet';
          link.href = href;
          link.onload = () => resolve();
          link.onerror = () => reject(new Error(`Could not load workspace stylesheet: ${href}`));
          root.append(link);
          if (!document.head.querySelector(`link[data-workspace-css="${CSS.escape(href)}"]`)) {
            const global = document.createElement('link');
            global.rel = 'stylesheet';
            global.href = href;
            global.dataset.workspaceCss = href;
            document.head.append(global);
          }
        }),
    ),
  );
  return root;
}
