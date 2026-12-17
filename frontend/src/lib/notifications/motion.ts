import { flip, type AnimationConfig } from 'svelte/animate';
import { MediaQuery } from 'svelte/reactivity';

export const reducedMotion = new MediaQuery('(prefers-reduced-motion: reduce)', true);
export const notificationMotion = { enter: 220, exit: 140, reflow: 180 } as const;

export function notificationReflow(
  node: Element,
  { from, to }: { from: DOMRect; to: DOMRect },
): AnimationConfig {
  // Move cards without scaling their text when their content changes height.
  return flip(
    node,
    { from: new DOMRect(from.x, from.y, to.width, to.height), to },
    { duration: reducedMotion.current ? 0 : notificationMotion.reflow },
  );
}
