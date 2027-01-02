// @vitest-environment jsdom
import { expect, it } from 'vitest';
import { defaultClock } from './portal-clock';
import { sampleTime } from './metrics';
import { browserTrace, sampleLayer } from './timeline';
import type { Probe } from './types';

const timing = { target_id: 'erin', browser_delay_ms: 0, hidden: false };
const recording = { started_at_ms: 1000, browser_delay_threshold_ms: 100 };
const success = { ...timing, offset_ms: 0, status: 'ok', rtt_ms: 64 } as const;
const identity = (value: number) => value;

it('breaks traces at missing readings and long gaps, keeping delay and failure marks', () => {
  const probes: Probe[] = [
    success,
    {
      ...success,
      offset_ms: 2000,
      resource: { first_byte_ms: 12, connect_ms: null, after_response_ms: null },
    },
    { ...timing, offset_ms: 4000, status: 'timeout', browser_delay_ms: 120 },
    { ...success, offset_ms: 6000 },
    { ...success, offset_ms: 24000 },
    { ...timing, offset_ms: 26000, status: 'browser_delayed' },
    { ...success, offset_ms: 28000 },
  ];
  expect(
    browserTrace({ probes, recording, portal: [], label: 'Erin' }, identity, identity),
  ).toEqual({
    path: 'M1000,64 L3000,12M7000,64M25000,64M29000,64',
    ticks: [
      { position: 5000, delayed: false, hint: 'Erin · Request timed out' },
      { position: 5000, delayed: true, hint: 'Erin · Browser delay' },
      { position: 27000, delayed: true, hint: 'Erin · Browser delay' },
    ],
  });
});

it('reuses SVG points while resizing, relabels comparisons and drops superseded readings', () => {
  const group = () => document.createElementNS('http://www.w3.org/2000/svg', 'g');
  const browser = group();
  const portal = group();
  const sample = { target_id: 'erin', captured_at_ms: 2000, latency_ms: 7 };
  let series = {
    recording,
    label: 'Erin',
    probes: [success, { ...success, offset_ms: 2000 }],
    portal: [{ ...sample, latency_ms: null }, sample],
  };
  let scale = 1;
  const x = (time: number) => time * scale;
  const circles = sampleLayer(() => series, 'browser', x, identity, defaultClock);
  const diamonds = sampleLayer(() => series, 'portal', x, identity, defaultClock);
  circles(browser);
  diamonds(portal);
  const first = browser.firstElementChild;
  const diamond = portal.firstElementChild;
  expect(browser.childElementCount).toBe(2);
  expect(portal.childElementCount).toBe(1);
  expect(diamond?.getAttribute('data-tooltip')).toBe(
    'Portal → Erin · 7 ms · ' + sampleTime(2000, defaultClock),
  );
  scale = 2;
  series = {
    ...series,
    label: 'A · Erin',
    probes: [success],
    portal: [{ ...sample, latency_ms: 9 }],
  };
  circles(browser);
  diamonds(portal);
  expect(browser.firstElementChild).toBe(first);
  expect(browser.childElementCount).toBe(1);
  expect(first?.getAttribute('cx')).toBe('2000');
  expect(first?.getAttribute('data-tooltip')).toBe('A · Erin · 64 ms total');
  expect(portal.firstElementChild).toBe(diamond);
  expect(diamond?.getAttribute('transform')).toBe('translate(4000,9)');
  expect(diamond?.getAttribute('data-tooltip')).toBe(
    'Portal → A · Erin · 9 ms · ' + sampleTime(2000, defaultClock),
  );
  series = { ...series, portal: [] };
  diamonds(portal);
  expect(portal.childElementCount).toBe(0);
});
