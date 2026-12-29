import type { NotificationClock } from './center';

export interface Countdown {
  readonly remainingSeconds: number;
  readonly totalSeconds: number;
  readonly format: (remainingSeconds: number) => string;
}

interface CountdownTick {
  readonly message: string;
  readonly remainingMs: number;
}

/** Only mounted cards need second-by-second updates. The center owns expiry. */
export function startCountdown(
  { remainingSeconds, totalSeconds, format }: Countdown,
  clock: NotificationClock,
) {
  if (
    !Number.isSafeInteger(remainingSeconds) ||
    !Number.isSafeInteger(totalSeconds) ||
    remainingSeconds <= 0 ||
    remainingSeconds > totalSeconds
  )
    throw new Error('Countdowns require whole seconds with 0 < remaining ≤ total.');

  const start = clock.now();
  const elapsedMs = () => Math.max(0, Math.floor(clock.now() - start));
  // The protocol allows safe integer seconds even when milliseconds lose precision.
  const secondsLeft = (elapsed: number) => remainingSeconds - Math.floor(elapsed / 1000);
  const timeLeft = (elapsed: number) => Math.max(0, remainingSeconds * 1000 - elapsed);
  return {
    durationMs: totalSeconds * 1000,
    get remainingMs() {
      return timeLeft(elapsedMs());
    },
    get message() {
      return format(Math.max(1, secondsLeft(elapsedMs())));
    },
    subscribe(render: (tick: CountdownTick) => void) {
      let timer: ReturnType<typeof setTimeout> | undefined;
      function tick() {
        const elapsed = elapsedMs();
        const seconds = secondsLeft(elapsed);
        if (seconds <= 0) return;
        render({ message: format(seconds), remainingMs: timeLeft(elapsed) });
        if (seconds > 1) timer = clock.schedule(tick, 1000 - (elapsed % 1000));
      }
      tick();
      return () => {
        if (timer !== undefined) clock.cancel(timer);
      };
    },
  };
}

export type ActiveCountdown = ReturnType<typeof startCountdown>;
