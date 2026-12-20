/** Kept dependency-free and inlined into HTML so missing application chunks remain recoverable. */
interface FrontendBootController {
  ready(): boolean;
  fail(cause: unknown): string;
  retry(event: MouseEvent): void;
  retryUrl(destination: string): string;
  reopen(destination: string): void;
}

interface Window {
  yukibotBoot?: FrontendBootController;
}

(() => {
  const fallback = document.getElementById('yukibot-fallback');
  const title = fallback?.querySelector('h1');
  const support = fallback?.querySelector<HTMLElement>('[data-support]');
  if (!fallback || !title || !support) throw new Error('The startup recovery view is missing.');
  const originalTitle = title.textContent;
  const originalSupport = support.textContent;
  const detail = fallback.querySelector('pre');
  const originalDetails = detail?.textContent ?? '';
  const sameDocument = (url: URL | HTMLAnchorElement): boolean =>
    url.origin === location.origin &&
    url.pathname === location.pathname &&
    url.search === location.search;
  const retryUrl = (destination: string): string => {
    const url = new URL(destination, location.href);
    if (sameDocument(url) && !url.hash) return location.pathname + location.search + location.hash;
    return destination;
  };
  const reopen = (destination: string): void => {
    const url = new URL(destination, location.href);
    if (!sameDocument(url)) return location.replace(destination);
    // Changing only the fragment scrolls the failed document without requesting it again.
    if (url.href !== location.href) history.replaceState(history.state, '', url);
    location.reload();
  };
  const retry = fallback.querySelector<HTMLAnchorElement>('[data-retry]');
  if (retry) retry.setAttribute('href', retryUrl(retry.getAttribute('href') ?? ''));
  const retryPage = (event: MouseEvent): void => {
    if (
      event.defaultPrevented ||
      event.button !== 0 ||
      event.ctrlKey ||
      event.metaKey ||
      event.shiftKey ||
      event.altKey
    )
      return;
    if (event.currentTarget instanceof HTMLAnchorElement && sameDocument(event.currentTarget)) {
      event.preventDefault();
      reopen(event.currentTarget.href);
    }
  };
  retry?.addEventListener('click', retryPage);
  let phase: 'loading' | 'failed' | 'ready' = 'loading';
  let watchdog: ReturnType<typeof setTimeout>;

  const fail = (cause: unknown): string => {
    const details =
      cause instanceof Error
        ? cause.stack || `${cause.name}: ${cause.message}`
        : typeof cause === 'string'
          ? cause
          : 'An unexpected browser error occurred.';
    clearTimeout(watchdog);
    phase = 'failed';
    title.textContent = originalTitle;
    support.textContent = originalSupport;
    document.title = `${originalTitle} · Yukibot`;
    const application = document.getElementById('app');
    if (application) application.hidden = true;
    if (!fallback.isConnected) {
      if (application) application.before(fallback);
      else document.body.prepend(fallback);
    }
    fallback.hidden = false;
    if (detail) {
      detail.textContent = originalDetails
        ? `${originalDetails}\n\nInterface error:\n${details}`
        : details;
      const disclosure = detail.closest('details');
      if (disclosure) disclosure.hidden = false;
    }
    return details;
  };
  window.yukibotBoot = {
    fail,
    retry: retryPage,
    retryUrl,
    reopen,
    ready: () => {
      const stylesheet = Array.from(
        document.querySelectorAll<HTMLLinkElement>('link[rel="stylesheet"]'),
      ).find((link) => {
        if (link.disabled) return false;
        if (!link.sheet) return true;
        if (new URL(link.href).origin !== location.origin) return false;
        try {
          // Chromium can retain an unreadable sheet after its request fails.
          void link.sheet.cssRules;
          return false;
        } catch {
          return true;
        }
      });
      if (stylesheet) {
        fail(new Error(`Could not load interface stylesheet: ${stylesheet.href}`));
        return false;
      }
      clearTimeout(watchdog);
      phase = 'ready';
      fallback.remove();
      const application = document.getElementById('app');
      if (application) application.hidden = false;
      return true;
    },
  };

  if (!document.getElementById('yukibot-status')) {
    title.textContent = 'Opening Yukibot…';
    support.textContent = 'Please wait while the web interface starts.';
  }
  window.addEventListener(
    'error',
    (event) => {
      if (phase !== 'loading') return;
      const target = event.target;
      if (target instanceof HTMLScriptElement || target instanceof HTMLLinkElement) {
        fail(
          new Error(
            `Could not load interface asset: ${target instanceof HTMLScriptElement ? target.src : target.href}`,
          ),
        );
      } else if (event instanceof ErrorEvent) {
        const cause: unknown = event.error;
        fail(cause ?? event.message);
      }
    },
    true,
  );
  window.addEventListener('unhandledrejection', (event) => {
    if (phase === 'loading') {
      const cause: unknown = event.reason;
      fail(cause);
    }
  });
  watchdog = setTimeout(() => {
    if (phase === 'loading')
      fail(new Error('The web interface did not finish starting within 20 seconds.'));
  }, 20_000);
})();
