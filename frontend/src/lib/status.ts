import type { components } from '../generated/api';
import { pause, waitForVisible } from './async';

export type StatusDocument = components['schemas']['StatusPageDocument'];
export type RecoveryState = 'waiting' | 'checking' | 'paused' | 'recovered';
export type RecoveryResult = 'waiting' | 'ready' | 'expired' | 'forbidden';
const RECOVERY_ATTEMPT_KEY = 'yukibot:status-recovery';
const RECOVERY_ATTEMPT_LIFETIME_MS = 60_000;
type RecoveryAttempt = { destination: string; expiresAt: number };

function recoveryDestination(): string {
  return location.origin + location.pathname + location.search;
}

export function clearRecoveryAttempt(): void {
  try {
    sessionStorage.removeItem(RECOVERY_ATTEMPT_KEY);
  } catch {
    // Recovery stays manual when the browser cannot retain a reload-loop guard.
  }
}

function automaticRecoveryAllowed(): boolean {
  try {
    const stored = sessionStorage.getItem(RECOVERY_ATTEMPT_KEY);
    if (stored === null) return true;
    sessionStorage.removeItem(RECOVERY_ATTEMPT_KEY);
    const attempt: unknown = JSON.parse(stored);
    if (
      typeof attempt !== 'object' ||
      attempt === null ||
      !('destination' in attempt) ||
      typeof attempt.destination !== 'string' ||
      !('expiresAt' in attempt) ||
      typeof attempt.expiresAt !== 'number' ||
      !Number.isFinite(attempt.expiresAt)
    )
      return false;
    // Legacy success pages cannot clear Svelte state; a later outage must start fresh.
    return attempt.destination !== recoveryDestination() || attempt.expiresAt <= Date.now();
  } catch {
    return false;
  }
}

function recordRecoveryAttempt(): boolean {
  try {
    const attempt: RecoveryAttempt = {
      destination: recoveryDestination(),
      expiresAt: Date.now() + RECOVERY_ATTEMPT_LIFETIME_MS,
    };
    sessionStorage.setItem(RECOVERY_ATTEMPT_KEY, JSON.stringify(attempt));
    return true;
  } catch {
    return false;
  }
}

export async function monitorRecovery(options: {
  signal: AbortSignal;
  check: (signal: AbortSignal) => Promise<RecoveryResult>;
  onstate: (state: RecoveryState) => void;
  onready: () => void;
  onexpired: () => void;
}): Promise<void> {
  const { signal, check, onstate, onready, onexpired } = options;
  if (signal.aborted) return;
  if (!automaticRecoveryAllowed()) {
    onstate('paused');
    return;
  }
  const initialDelay = 2_000;
  const maximumDelay = 30_000;
  let delay = initialDelay;
  while (!signal.aborted) {
    await waitForVisible(signal);
    if (signal.aborted) return;
    if (document.hidden) continue;
    const visible = new AbortController();
    const onVisibilityChange = (): void => {
      if (document.hidden) visible.abort();
    };
    document.addEventListener('visibilitychange', onVisibilityChange);
    const active = AbortSignal.any([signal, visible.signal]);
    try {
      onstate('checking');
      let result: RecoveryResult;
      try {
        result = await check(AbortSignal.any([active, AbortSignal.timeout(10_000)]));
      } catch {
        result = 'waiting';
      }
      if (active.aborted) continue;
      if (result === 'ready') {
        if (!recordRecoveryAttempt()) {
          onstate('paused');
          return;
        }
        onstate('recovered');
        onready();
        return;
      }
      if (result === 'expired') {
        onexpired();
        return;
      }
      if (result === 'forbidden') {
        onstate('paused');
        return;
      }
      onstate('waiting');
      await pause(delay, active);
      delay = Math.min(delay * 2, maximumDelay);
    } finally {
      document.removeEventListener('visibilitychange', onVisibilityChange);
      if (visible.signal.aborted) delay = initialDelay;
    }
  }
}
