/** Keep a live feed pinned through reflow until the reader scrolls back. */
export function observeFeedScroll(
  view: HTMLElement,
  options: {
    content?: HTMLElement;
    bottomTolerance: number;
    following: () => boolean;
    onFollow: (following: boolean) => void;
  },
): () => void {
  let width = 0;
  let height = 0;

  function trackScroll() {
    // Reflow can emit a scroll event before the resize observer runs.
    if (width !== view.clientWidth || height !== view.clientHeight) return;
    options.onFollow(view.scrollHeight - height - view.scrollTop <= options.bottomTolerance);
  }

  const observer = new ResizeObserver(() => {
    width = view.clientWidth;
    height = view.clientHeight;
    if (options.following()) view.scrollTop = view.scrollHeight;
    else trackScroll();
  });
  observer.observe(view);
  if (options.content) observer.observe(options.content);
  view.addEventListener('scroll', trackScroll);
  return () => {
    view.removeEventListener('scroll', trackScroll);
    observer.disconnect();
  };
}
