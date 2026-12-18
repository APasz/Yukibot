/** Keep an open popover anchored without reacting to scrolling inside it. */
export function observePopoverPosition(
  popover: HTMLElement,
  anchor: HTMLElement,
  position: () => void,
): () => void {
  let frame = 0;
  const schedule = (): void => {
    if (!frame)
      frame = requestAnimationFrame(() => {
        frame = 0;
        position();
      });
  };
  const onScroll = (event: Event): void => {
    if (event.target instanceof Node && popover.contains(event.target)) return;
    schedule();
  };
  const observer = new ResizeObserver(schedule);
  observer.observe(popover);
  observer.observe(anchor);
  window.addEventListener('resize', schedule);
  window.addEventListener('scroll', onScroll, { capture: true, passive: true });
  window.visualViewport?.addEventListener('resize', schedule);
  window.visualViewport?.addEventListener('scroll', schedule);
  position();
  return () => {
    cancelAnimationFrame(frame);
    observer.disconnect();
    window.removeEventListener('resize', schedule);
    window.removeEventListener('scroll', onScroll, true);
    window.visualViewport?.removeEventListener('resize', schedule);
    window.visualViewport?.removeEventListener('scroll', schedule);
  };
}
