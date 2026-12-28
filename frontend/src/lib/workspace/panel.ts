export function panelLink(section: 'console' | 'map', popout: boolean) {
  const url = new URL(location.href);
  url.searchParams.set('tab', section);
  if (popout) url.searchParams.delete('popout');
  else url.searchParams.set('popout', section);
  return url.href;
}

/** Use the available viewport when native fullscreen is unavailable or denied. */
export async function toggleFullscreen(root: HTMLElement | undefined, expanded: boolean) {
  if (root && document.fullscreenElement === root) {
    await document.exitFullscreen();
    return false;
  }
  if (expanded) return false;
  if (document.fullscreenEnabled && root) {
    try {
      await root.requestFullscreen();
      return document.fullscreenElement === root;
    } catch {
      return true;
    }
  }
  return true;
}

export function sizePanel(element: HTMLElement, expanded: () => boolean) {
  function measure() {
    if (element.offsetWidth && !expanded()) {
      const offset = element.getBoundingClientRect().top + window.scrollY;
      element.style.setProperty('--panel-top', Math.ceil(offset) + 'px');
    }
  }
  // A fast map response can arrive before the first ResizeObserver delivery.
  measure();
  const observer = new ResizeObserver(measure);
  const workspace = element.closest('.app-workspace');
  if (workspace)
    for (const child of workspace.children) {
      if (!child.contains(element)) observer.observe(child);
    }
  observer.observe(element);
  window.addEventListener('resize', measure);
  return {
    destroy() {
      observer.disconnect();
      window.removeEventListener('resize', measure);
    },
  };
}
