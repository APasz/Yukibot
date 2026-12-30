export const readTimeoutMs = 30_000;
export const maxTimerMs = 2 ** 31 - 1;

/** Bound a read without treating an expired deadline as a cancelled view. */
export function readSignal(lifetime?: AbortSignal, timeoutMs = readTimeoutMs): AbortSignal {
  const deadline = AbortSignal.timeout(timeoutMs);
  return lifetime ? AbortSignal.any([lifetime, deadline]) : deadline;
}

export function pause(milliseconds: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const finish = () => {
      clearTimeout(handle);
      signal.removeEventListener('abort', finish);
      resolve();
    };
    const handle = setTimeout(finish, milliseconds);
    signal.addEventListener('abort', finish, { once: true });
    if (signal.aborted) finish();
  });
}

export function waitForVisible(signal: AbortSignal): Promise<void> {
  if (!document.hidden || signal.aborted) return Promise.resolve();
  return new Promise((resolve) => {
    const finish = () => {
      document.removeEventListener('visibilitychange', onVisibilityChange);
      signal.removeEventListener('abort', finish);
      resolve();
    };
    const onVisibilityChange = () => {
      if (!document.hidden) finish();
    };
    document.addEventListener('visibilitychange', onVisibilityChange);
    signal.addEventListener('abort', finish, { once: true });
    if (signal.aborted) finish();
  });
}
