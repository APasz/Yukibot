import { describe, expect, it } from 'vitest';
import { dateFormats, defaultDateTime } from '../generated/date-time';
import { portalClock, type DateTimePreferences } from './portal-clock';
import { discordClock } from './time';

const afternoon = new Date(2027, 0, 3, 14, 16, 5);
const expected = {
  browser: 'Jan 3, 2027',
  day_month_name_year: '3 Jan 2027',
  day_month_year: '03/01/2027',
  month_day_year: '01/03/2027',
  year_month_day: '2027-01-03',
} satisfies Record<DateTimePreferences['date_format'], string>;

describe('Portal dates and times', () => {
  it('reuses browser formatters when live data refreshes the account', () => {
    const clock = portalClock(defaultDateTime);
    expect(portalClock({ ...defaultDateTime })).toBe(clock);
    expect(portalClock({ ...defaultDateTime, use_24_hour_time: false })).not.toBe(clock);
    expect(portalClock({ ...defaultDateTime, date_format: 'month_day_year' })).not.toBe(clock);
  });

  it('uses the same hour and minute padding for local and UTC times', () => {
    const clock = portalClock({ date_format: 'year_month_day', use_24_hour_time: false }, 'en-GB');
    expect(clock.utc(Date.UTC(2027, 0, 3, 2, 16))).toBe(
      clock.withSeconds(new Date(2027, 0, 3, 2, 16)),
    );
  });

  it.each(dateFormats)('uses %s with either hour cycle', (date_format) => {
    for (const use_24_hour_time of [true, false]) {
      const clock = portalClock({ date_format, use_24_hour_time }, 'en-US');
      const date = expected[date_format];
      const time = use_24_hour_time ? '14:16' : '2:16 PM';
      expect(clock.date(afternoon)).toBe(date);
      expect(clock.date('2027-01-03')).toBe(date);
      expect(clock.time(afternoon).replace(/\s/g, ' ')).toBe(time);
      expect(clock.dateTime(afternoon.getTime()).replace(/\s/g, ' ')).toBe(`${date}, ${time}`);
      expect(clock.withSeconds(afternoon.toISOString())).toContain(
        use_24_hour_time ? '14:16:05' : '2:16:05',
      );
      if (date_format !== 'browser') {
        for (const format of [
          clock.compact,
          clock.withSeconds,
          clock.history,
          clock.detailed,
          clock.exact,
        ])
          expect(format(afternoon)).toContain(date);
      }
    }
  });

  it('keeps browser dates local and forces the selected hour cycle at midnight', () => {
    const midnight = new Date(2027, 0, 3);
    const clock = portalClock(defaultDateTime, 'en-US');
    expect(clock.dateTime(midnight)).toBe('Jan 3, 2027, 00:00');
    expect(portalClock(defaultDateTime, 'en-GB').date(midnight)).toBe('3 Jan 2027');
    const twelve = portalClock({ ...defaultDateTime, use_24_hour_time: false }, 'en-GB');
    expect(twelve.dateTime(midnight)).toMatch(/12:00\sam/i);
    expect(twelve.dateTime(new Date(2027, 0, 3, 12))).toMatch(/12:00\spm/i);
  });

  it('keeps Discord timestamp styles independent of Portal date preferences', () => {
    const portal = portalClock({ ...defaultDateTime, date_format: 'year_month_day' }, 'en-US');
    expect(portal.date(afternoon)).toBe('2027-01-03');
    expect(discordClock(true, 'en-US').timestamp(afternoon.getTime(), 'D')).toBe('January 3, 2027');
  });
});
