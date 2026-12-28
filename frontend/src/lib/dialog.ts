function onBackdrop(dialog: HTMLDialogElement, event: MouseEvent): boolean {
  if (event.composedPath()[0] !== dialog) return false;
  const bounds = dialog.getBoundingClientRect();
  return (
    event.clientX < bounds.left ||
    event.clientX > bounds.right ||
    event.clientY < bounds.top ||
    event.clientY > bounds.bottom
  );
}

/** Only dismiss a click that starts and ends outside. Local editors mark drafts lost on close. */
export function dismissOnBackdrop(
  dialog: HTMLDialogElement,
  dismiss: () => void = () => dialog.close(),
): () => void {
  let pressed = false;
  const listeners = new AbortController();
  const { signal } = listeners;
  dialog.addEventListener(
    'pointerdown',
    (event) => {
      pressed = event.isPrimary && event.button === 0 && onBackdrop(dialog, event);
    },
    { signal },
  );
  dialog.addEventListener(
    'pointercancel',
    () => {
      pressed = false;
    },
    { signal },
  );
  dialog.addEventListener(
    'click',
    (event) => {
      const outside = pressed && onBackdrop(dialog, event);
      pressed = false;
      if (!outside) return;
      if (dialog.ariaBusy !== 'true' && !dialog.querySelector('[data-dialog-draft="true"]')) {
        dismiss();
        return;
      }
      const highlight = {
        borderColor: 'var(--mod-negative)',
        boxShadow: '0 0 0 1px var(--mod-negative)',
      };
      const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
      dialog.animate([highlight, reduced ? highlight : {}], { duration: 420, easing: 'ease-in' });
    },
    { signal },
  );
  return () => listeners.abort();
}
