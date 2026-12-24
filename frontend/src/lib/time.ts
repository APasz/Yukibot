import type { components } from '../generated/api';

/** Honour the account's hour cycle without changing the viewer's locale. */
export function clockFields(use24Hour: boolean) {
  return {
    hourCycle: use24Hour ? 'h23' : 'h12',
    hour: use24Hour ? '2-digit' : 'numeric',
    minute: '2-digit',
  } as const;
}

const units: readonly [Intl.RelativeTimeFormatUnit, number][] = [
  ['year', 31536000],
  ['month', 2592000],
  ['day', 86400],
  ['hour', 3600],
  ['minute', 60],
];

export function discordClock(use24Hour: boolean, locale?: string, timeZone?: string) {
  const time = clockFields(use24Hour);
  const relative = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' });
  const format = (options: Intl.DateTimeFormatOptions) =>
    new Intl.DateTimeFormat(locale, { ...options, timeZone }).format;
  const formats = {
    t: format(time),
    T: format({ ...time, second: '2-digit' }),
    d: format({ dateStyle: 'short' }),
    D: format({ dateStyle: 'long' }),
    f: format({ dateStyle: 'long', timeStyle: 'short', hourCycle: time.hourCycle }),
    F: format({ dateStyle: 'full', timeStyle: 'short', hourCycle: time.hourCycle }),
    s: format({ dateStyle: 'short', timeStyle: 'short', hourCycle: time.hourCycle }),
    S: format({ dateStyle: 'short', timeStyle: 'medium', hourCycle: time.hourCycle }),
  } satisfies Record<Exclude<components['schemas']['TimestampStyle'], 'R'>, (ms: number) => string>;
  function timestamp(ms: number, style: string, now = Date.now()) {
    if (style !== 'R')
      return (Object.hasOwn(formats, style) ? formats[style as keyof typeof formats] : formats.f)(
        ms,
      );
    const delta = Math.round((ms - now) / 1000);
    const [unit, size] = units.find(([, size]) => Math.abs(delta) >= size) ?? ['second', 1];
    return relative.format(Math.round(delta / size), unit);
  }
  return { timestamp, message: formats.T };
}
