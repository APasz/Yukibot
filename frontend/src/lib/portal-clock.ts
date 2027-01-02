import { createContext } from 'svelte';
import { defaultDateTime } from '../generated/date-time';
import type { Identity } from './types';
import { clockFields } from './time';

export type DateTimePreferences = Identity['date_time'];
type Instant = Date | number | string;
type Format = (instant: Instant) => string;

export const isCalendarDate = (value: string) => /^\d{4}-\d{2}-\d{2}$/.test(value);

const numericDate = { year: 'numeric', month: '2-digit', day: '2-digit' } as const;
const datePresets = {
  day_month_name_year: ['en-GB', { year: 'numeric', month: 'short', day: 'numeric' }],
  day_month_year: ['en-GB', numericDate],
  month_day_year: ['en-US', numericDate],
  year_month_day: ['sv-SE', numericDate],
} as const satisfies Record<
  Exclude<DateTimePreferences['date_format'], 'browser'>,
  [string, Intl.DateTimeFormatOptions]
>;

function instantValue(instant: Instant) {
  return typeof instant === 'string' ? Date.parse(instant) : instant;
}

/** Build each formatter only when a page first uses it. */
function formatter(locale: string | undefined, options: Intl.DateTimeFormatOptions): Format {
  let format: Intl.DateTimeFormat['format'] | undefined;
  return (instant) => {
    format ??= new Intl.DateTimeFormat(locale, options).format;
    return format(instantValue(instant));
  };
}

export function dateFormatter(
  preset: DateTimePreferences['date_format'],
  locale?: string,
  timeZone?: 'UTC',
): Format {
  if (preset === 'browser') return formatter(locale, { dateStyle: 'medium', timeZone });
  const [language, date] = datePresets[preset];
  return formatter(language, { ...date, timeZone });
}

/** Presets change only the date. Keep the viewer's language for the clock and zone. */
function createClock(preferences: DateTimePreferences, locale?: string) {
  const { date_format, use_24_hour_time } = preferences;
  const date = dateFormatter(date_format, locale);
  const utcDate = dateFormatter(date_format, locale, 'UTC');
  const fields = clockFields(use_24_hour_time);
  const seconds = { ...fields, second: '2-digit' } as const;
  const options = {
    short: fields,
    medium: seconds,
    long: { ...seconds, timeZoneName: 'short' },
  } as const;
  const times = {
    short: formatter(locale, options.short),
    medium: formatter(locale, options.medium),
    long: formatter(locale, options.long),
  };

  function combined(
    dateStyle: 'short' | 'medium' | 'full',
    timeStyle: keyof typeof times,
    timeZone?: 'UTC',
  ): Format {
    if (date_format === 'browser')
      return formatter(locale, { dateStyle, timeStyle, hourCycle: fields.hourCycle, timeZone });
    const day = timeZone ? utcDate : date;
    const clock = timeZone
      ? formatter(locale, { ...options[timeStyle], timeZone })
      : times[timeStyle];
    return (instant) => {
      const value = instantValue(instant);
      return `${day(value)}, ${clock(value)}`;
    };
  }

  return {
    // ECMAScript parses a date without a time as midnight UTC. Preserve that calendar day.
    date: (value: Instant) =>
      typeof value === 'string' && isCalendarDate(value) ? utcDate(value) : date(value),
    time: times.short,
    timeWithSeconds: times.medium,
    dateTime: combined('medium', 'short'),
    compact: combined('short', 'short'),
    withSeconds: combined('medium', 'medium'),
    utc: combined('medium', 'medium', 'UTC'),
    exact: combined('medium', 'long'),
    detailed: combined('full', 'long'),
    history: combined('full', 'medium'),
  } as const;
}

export type PortalClock = ReturnType<typeof createClock>;

// The shell, page and live updates share a bounded set of clocks without retaining account data.
const localClocks = new Map<string, PortalClock>();
export function portalClock(
  preferences: DateTimePreferences = defaultDateTime,
  locale?: string,
): PortalClock {
  if (locale !== undefined) return createClock(preferences, locale);
  const key = `${preferences.date_format}:${preferences.use_24_hour_time}`;
  let clock = localClocks.get(key);
  if (!clock) {
    clock = createClock(preferences);
    localClocks.set(key, clock);
  }
  return clock;
}

export const defaultClock = portalClock();
export const [usePortalClock, providePortalClock] = createContext<() => PortalClock>();
