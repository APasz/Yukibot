import type { components } from '../../generated/api';
import type { UserSettings } from '../user-settings';

type Schemas = components['schemas'];
export type Configuration = Schemas['DiscordTimeConfiguration'];
export type Calculation = Schemas['DiscordTimeRequest'];
export type Result = Schemas['DiscordTimeResult'];
export type Style = Schemas['TimestampStyle'];
export type Preferences = UserSettings['timestamp'];
export type WallTime = { day: string; clock: string };
export type ExactInput =
  | string
  | number
  | { keep: 'wall'; zone: string; epoch: number; text?: string }
  | { keep: 'epoch'; zone: string; text: string };

export const durations = [
  { label: '30 min', value: '30m' },
  { label: '1 hour', value: '1h' },
  { label: '3 hours', value: '3h' },
  { label: '8 hours', value: '8h' },
  { label: '12 hours', value: '12h' },
  { label: '1 day', value: '1d' },
] as const;

export function exactValue(input: string | number): string {
  // A sign distinguishes generated Unix seconds from eight-digit calendar dates.
  return typeof input === 'number' && input >= 0 ? '+' + input : String(input);
}

export function exactRequest(input: ExactInput, zone: string): Calculation {
  let value: string | number;
  if (typeof input !== 'object') value = input;
  else if (input.keep === 'wall' && input.text && input.zone !== zone) value = input.text;
  else {
    // Resolve the adjustment in its original zone even if the user has already changed it.
    zone = input.zone;
    value = input.keep === 'wall' ? input.epoch : input.text;
  }
  return { mode: 'exact', value: exactValue(value), timezone_name: zone };
}

export function wallTime(localTime: string): WallTime {
  const clock = localTime.slice(11, 19);
  return { day: localTime.slice(0, 10), clock: clock.endsWith(':00') ? clock.slice(0, 5) : clock };
}

export function dateText({ day, clock }: WallTime): string {
  return day.split('-').reverse().join('/') + ' ' + clock;
}

// UTC here is a calendar coordinate. Only the API resolves a wall time to an instant.
export function wallMilliseconds(localTime: string): number {
  return Date.parse(localTime.slice(0, 19) + 'Z');
}

function calendarDay(date: Date): string {
  const year = date.getUTCFullYear();
  return year >= 1 && year <= 9999 ? date.toISOString().slice(0, 10) : '';
}

export function moveDay(day: string, days: number): string {
  const date = new Date(day);
  date.setUTCDate(date.getUTCDate() + days);
  return calendarDay(date);
}

export function moveMonth(day: string, months: number): string {
  const date = new Date(day);
  const desired = date.getUTCDate();
  date.setUTCMonth(date.getUTCMonth() + months + 1, 0);
  date.setUTCDate(Math.min(desired, date.getUTCDate()));
  return calendarDay(date);
}

export function monthDays(month: string): string[] {
  const date = new Date(month + '-01');
  date.setUTCDate(1 - ((date.getUTCDay() + 6) % 7));
  return Array.from({ length: 42 }, () => {
    const day = calendarDay(date);
    date.setUTCDate(date.getUTCDate() + 1);
    return day;
  });
}

export function discordCode(tokens: Result['tokens'], style: Style): string {
  const token = tokens[style];
  if (!token) throw new Error(`Missing Discord timestamp for format ${style}.`);
  return token;
}
