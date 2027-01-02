import { isCalendarDate, type PortalClock } from '../portal-clock';

/** Minecraft includes an offset. Seven Days and Factorio supply the server's wall time. */
export function gameTimestamp(raw: string, clock: PortalClock) {
  const iso = raw.replace(' ', 'T').replace(/ ([+-]\d{2})(\d{2})$/, '$1:$2');
  const wallTime = /T\d{2}:\d{2}:\d{2}$/.test(iso);
  const ms = Date.parse(wallTime ? iso + 'Z' : iso);
  if (!Number.isFinite(ms)) return raw;
  if (isCalendarDate(raw)) return clock.date(raw);
  return wallTime ? clock.utc(ms) : clock.withSeconds(ms);
}

export function quantity(count: number, unit: string) {
  return count + ' ' + unit + (count === 1 ? '' : 's');
}
