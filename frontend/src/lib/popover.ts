/** Keep an open popover anchored without reacting to scrolling inside it. */
export function observePopoverPosition(
  popover: HTMLElement,
  anchor: Element,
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
  // A native beforetoggle handler can mount content before the popover has a measurable box.
  if (popover.matches(':popover-open')) position();
  else schedule();
  return () => {
    cancelAnimationFrame(frame);
    observer.disconnect();
    window.removeEventListener('resize', schedule);
    window.removeEventListener('scroll', onScroll, true);
    window.visualViewport?.removeEventListener('resize', schedule);
    window.visualViewport?.removeEventListener('scroll', schedule);
  };
}

export function showTooltip(hint: HTMLElement): void {
  // Older engines map unknown popover modes to manual, which loses Escape dismissal.
  if (hint.popover === 'manual') hint.popover = 'auto';
  hint.showPopover();
  hint.scrollTop = 0;
}

/** Clamp the hint to the visible viewport. Only scrollable hints need to capture pointer input. */
export function positionTooltip(hint: HTMLElement, trigger: Element, above = true): void {
  const gap = 6;
  const viewport = window.visualViewport;
  const left = viewport?.offsetLeft ?? 0;
  const top = viewport?.offsetTop ?? 0;
  // The visual viewport can include the reserved scrollbar gutter.
  const width = Math.min(
    viewport?.width ?? innerWidth,
    document.documentElement.getBoundingClientRect().width - left,
  );
  const height = viewport?.height ?? innerHeight;
  const bounds = trigger.getBoundingClientRect();
  if (
    bounds.bottom <= top ||
    bounds.top >= top + height ||
    bounds.right <= left ||
    bounds.left >= left + width
  ) {
    hint.hidePopover();
    return;
  }
  const availableAbove = bounds.top - top - 2 * gap;
  const availableBelow = top + height - bounds.bottom - 2 * gap;
  hint.style.maxWidth = `min(26rem, ${width - 2 * gap}px)`;
  const desired = hint.scrollHeight + hint.offsetHeight - hint.clientHeight;
  const useTop = above
    ? availableAbove >= Math.min(desired, availableBelow)
    : availableBelow < Math.min(desired, availableAbove);
  hint.style.maxHeight = `${Math.max(0, useTop ? availableAbove : availableBelow)}px`;
  const scrollable = hint.scrollHeight > hint.clientHeight;
  hint.style.pointerEvents = scrollable ? 'auto' : '';
  const centered = bounds.left + (bounds.width - hint.offsetWidth) / 2;
  const rightLimit = left + width - hint.offsetWidth - gap;
  hint.style.left = `${Math.max(left + gap, Math.min(centered, rightLimit))}px`;
  hint.style.top = `${useTop ? bounds.top - hint.offsetHeight - gap : bounds.bottom + gap}px`;
}

export function positionPanel(
  panel: HTMLElement,
  button: HTMLElement,
  alignment: 'activity' | 'center' | 'end',
) {
  const rect = button.getBoundingClientRect();
  const { width, height } = panel.getBoundingClientRect();
  const gutter = 8;
  const header = document.querySelector<HTMLElement>('[data-pinned-header]');
  const top =
    alignment === 'activity' ? 0 : Math.max(0, header?.getBoundingClientRect().bottom ?? 0);
  if (rect.bottom <= top || rect.top >= innerHeight) {
    panel.hidePopover();
    return;
  }
  const left = alignment === 'end' ? rect.right - width : rect.left + (rect.width - width) / 2;
  panel.style.left = Math.max(gutter, Math.min(innerWidth - width - gutter, left)) + 'px';
  const below = rect.bottom + 4;
  const y = below + height + gutter <= innerHeight ? below : rect.top - height - 4;
  panel.style.top = Math.max(gutter, Math.min(y, innerHeight - height - gutter)) + 'px';
}
