import { describe, expect, it } from 'vitest';
import { discordClock } from '../time';
import {
  dateText,
  discordCode,
  exactRequest,
  exactValue,
  monthDays,
  moveDay,
  moveMonth,
  wallMilliseconds,
  wallTime,
} from './model';

describe('Discord Time calendar', () => {
  it('covers six Monday-first weeks including adjacent months', () => {
    const december = monthDays('2026-12');
    expect(december).toHaveLength(42);
    expect(december[0]).toBe('2026-11-30');
    expect(december.at(-1)).toBe('2027-01-10');
    expect(monthDays('2027-02')[0]).toBe('2027-02-01');
    expect(monthDays('9999-12').filter(Boolean).at(-1)).toBe('9999-12-31');
  });

  it('clamps the cursor to the last day of a shorter month', () => {
    expect(moveMonth('2024-01-31', 1)).toBe('2024-02-29');
    expect(moveMonth('2026-03-31', -1)).toBe('2026-02-28');
    expect(moveDay('2026-12-31', 1)).toBe('2027-01-01');
    expect(moveMonth('0001-01-01', -1)).toBe('');
    expect(moveDay('9999-12-31', 1)).toBe('');
  });

  it('keeps the resolved clock independent of browser time and historical offsets', () => {
    const clock = discordClock(true, 'en-GB', 'UTC');
    const local = '1800-01-01T23:15:09+09:39:52';
    expect(clock.timestamp(wallMilliseconds(local), 'T')).toBe('23:15:09');
    expect(dateText(wallTime(local))).toBe('01/01/1800 23:15:09');
    expect(dateText(wallTime('2026-12-26T18:00:00+11:00'))).toBe('26/12/2026 18:00');
  });

  it('distinguishes generated epoch values from a typed compact date', () => {
    expect(exactValue('20261225')).toBe('20261225');
    expect(exactValue(20261225)).toBe('+20261225');
    expect(exactValue(-42)).toBe('-42');
  });

  it('resolves pending adjustments in the original zone before applying a new zone', () => {
    const zone = 'Australia/Melbourne';
    const adjustment = { keep: 'wall', zone, epoch: 0 } as const;
    expect(exactRequest(adjustment, 'UTC')).toEqual({
      mode: 'exact',
      timezone_name: zone,
      value: '+0',
    });
    const resolved = { ...adjustment, text: '01/01/1970 10:00' };
    expect(exactRequest(resolved, zone).value).toBe('+0');
    expect(exactRequest(resolved, 'UTC')).toEqual({
      mode: 'exact',
      timezone_name: 'UTC',
      value: resolved.text,
    });
    expect(
      exactRequest({ keep: 'epoch', zone, text: '02/01/1970 10:00' }, 'UTC').timezone_name,
    ).toBe(zone);
  });
});

it('copies only the selected format and rejects missing tokens', () => {
  const tokens = { F: '<t:0:F>', R: '<t:0:R>' };
  expect(discordCode(tokens, 'F')).toBe('<t:0:F>');
  expect(discordCode(tokens, 'R')).toBe('<t:0:R>');
  expect(() => discordCode(tokens, 's')).toThrow('Missing Discord timestamp');
});
