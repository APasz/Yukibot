import { DRAG_THRESHOLD_PX } from './gestures';

const SCROLL_EDGE_PX = 24;
const SCROLL_PX_PER_SECOND = 240;

type RowDragOptions = {
  viewport: Element | null;
  count: number;
  preview: (index: number | undefined) => void;
  finish: (index?: number) => void;
};

/** Track a drag within the first `count` rows of one table section. */
export function trackRowDrag(
  start: PointerEvent & { currentTarget: HTMLTableRowElement },
  { viewport, count, preview, finish }: RowDragOptions,
): () => void {
  const { currentTarget: row, pointerId, clientY: startY } = start;
  const section = row.parentElement;
  const indices = new Map<Element, number>();
  let first: Element | undefined;
  let last: Element | undefined;
  for (const child of section?.children ?? []) {
    if (child.hasAttribute('data-row-detail')) continue;
    first ??= child;
    last = child;
    indices.set(child, indices.size);
    if (indices.size === count) break;
  }
  if (!first || !last || indices.size !== count || !indices.has(row))
    throw new RangeError('Drag must start within the movable rows.');

  const listeners = new AbortController();
  const { signal } = listeners;
  let pointer: PointerEvent = start;
  let dragging = false;
  let frame = 0;
  let lastTime = 0;

  function target({ clientX, clientY }: PointerEvent) {
    if (!dragging && Math.abs(clientY - startY) < DRAG_THRESHOLD_PX) return;
    dragging = true;
    // Capture routes events to the starting row even outside the table.
    const hit = document.elementFromPoint(clientX, clientY)?.closest('tr');
    const targetRow = hit?.hasAttribute('data-row-detail') ? hit.previousElementSibling : hit;
    return targetRow ? indices.get(targetRow) : undefined;
  }

  const update = (time: number) => {
    frame = 0;
    const over = target(pointer);
    preview(over);
    if (over === undefined || !viewport || viewport.scrollHeight <= viewport.clientHeight) return;

    const { top, bottom } = viewport.getBoundingClientRect();
    const y = pointer.clientY;
    const elapsed = (time - lastTime) / 1000;
    const step = Math.min(SCROLL_EDGE_PX, Math.max(1, Math.round(elapsed * SCROLL_PX_PER_SECOND)));
    lastTime = time;
    // Stop as soon as the first or last movable row is fully visible.
    if (y < top + SCROLL_EDGE_PX) {
      const remaining = top - first.getBoundingClientRect().top;
      if (remaining > 0) viewport.scrollTop -= Math.min(remaining, step);
    } else if (y > bottom - SCROLL_EDGE_PX) {
      const remaining = last.getBoundingClientRect().bottom - bottom;
      if (remaining > 0) viewport.scrollTop += Math.min(remaining, step);
    }
  };

  function schedule() {
    if (!frame) frame = requestAnimationFrame(update);
  }

  function move(event: PointerEvent) {
    if (event.pointerId !== pointerId) return;
    pointer = event;
    if (!frame) lastTime = performance.now();
    schedule();
  }

  function end(event?: PointerEvent) {
    if (signal.aborted || (event && event.pointerId !== pointerId)) return;
    listeners.abort();
    cancelAnimationFrame(frame);
    if (row.hasPointerCapture(pointerId)) row.releasePointerCapture(pointerId);
    finish(event?.type === 'pointerup' ? target(event) : undefined);
  }

  const cancel = () => end();
  start.preventDefault();
  row.setPointerCapture(pointerId);
  row.addEventListener('pointermove', move, { signal });
  row.addEventListener('pointerup', end, { signal });
  row.addEventListener('pointercancel', end, { signal });
  row.addEventListener('lostpointercapture', end, { signal });
  viewport?.addEventListener('scroll', schedule, { signal });
  window.addEventListener('blur', cancel, { signal });
  window.addEventListener(
    'keydown',
    (event) => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      cancel();
    },
    { signal },
  );
  return cancel;
}
