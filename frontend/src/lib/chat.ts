import type { components } from '../generated/api';
import { validateChatSnapshot } from '../generated/chat-validator';
import { clockFields } from './time';

type Schema = components['schemas'];
export type Configuration = Omit<Schema['ChatConfiguration'], 'snapshot'>;
export type Snapshot = Schema['ChatSnapshot'];
export type Message = Schema['ChatMessage'];

/** Throw synchronously so watchLive can discard a malformed stream. */
export function chatSnapshot(value: unknown): Snapshot {
  if (!validateChatSnapshot(value)) throw new Error('The chat received invalid data.');
  return value;
}

/** The relay may echo a message before its POST response reaches the composer. */
export function appendSent(snapshot: Snapshot, message: Message, limit: number): Snapshot {
  if (snapshot.messages.some((item) => item.id === message.id)) return snapshot;
  const messages = snapshot.messages.slice(Math.max(0, snapshot.messages.length + 1 - limit));
  messages.push(message);
  const first = messages[0];
  if (first?.group_with_previous) messages[0] = { ...first, group_with_previous: false };
  return { ...snapshot, messages };
}

const units: readonly [Intl.RelativeTimeFormatUnit, number][] = [
  ['year', 31536000],
  ['month', 2592000],
  ['day', 86400],
  ['hour', 3600],
  ['minute', 60],
];

export function chatClock(use24Hour: boolean, locale?: string) {
  const time = clockFields(use24Hour);
  const relative = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' });
  const format = (options: Intl.DateTimeFormatOptions) =>
    new Intl.DateTimeFormat(locale, options).format;
  const formats = {
    t: format(time),
    T: format({ ...time, second: '2-digit' }),
    d: format({ dateStyle: 'short' }),
    D: format({ dateStyle: 'long' }),
    f: format({ dateStyle: 'medium', timeStyle: 'short', hourCycle: time.hourCycle }),
    F: format({ dateStyle: 'full', timeStyle: 'short', hourCycle: time.hourCycle }),
  };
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
