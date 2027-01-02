import type { PortalClock } from './portal-clock';
import { sampleIsStale } from './context';
import { browserDelayed, milliseconds, probeLabel, probeLatency, sampleTime } from './metrics';
import type { PortalProbe, Probe, Recording } from './types';

type Series = {
  recording: Pick<Recording, 'started_at_ms' | 'browser_delay_threshold_ms'>;
  probes: readonly Probe[];
  portal: readonly PortalProbe[];
  label: string;
};
type Coordinate = (value: number) => number;

export function browserTrace({ probes, recording, label }: Series, x: Coordinate, y: Coordinate) {
  const ticks: { position: number; delayed: boolean; hint: string }[] = [];
  let path = '';
  let previous: number | undefined;
  for (const probe of probes) {
    const position = x(recording.started_at_ms + probe.offset_ms);
    if (probe.status === 'ok') {
      const connect = previous !== undefined && !sampleIsStale(previous, probe.offset_ms);
      path += `${connect ? ' L' : 'M'}${position},${y(probeLatency(probe))}`;
      previous = probe.offset_ms;
    } else {
      previous = undefined;
      if (probe.status !== 'browser_delayed')
        ticks.push({ position, delayed: false, hint: label + ' · ' + probeLabel(probe) });
    }
    if (browserDelayed(probe, recording.browser_delay_threshold_ms))
      ticks.push({ position, delayed: true, hint: label + ' · Browser delay' });
  }
  return { path, ticks };
}

/** One attachment per layer keeps each sample hoverable without a reactive graph per point. */
export function sampleLayer(
  read: () => Series,
  source: 'browser' | 'portal',
  x: Coordinate,
  y: Coordinate,
  clock: PortalClock,
) {
  const previous: (Probe | PortalProbe)[] = [];
  let label: string | undefined;
  return (group: SVGGElement) => {
    const series = read();
    const samples = source === 'portal' ? series.portal : series.probes;
    let point = group.firstElementChild;
    let index = 0;
    for (const sample of samples) {
      const last = previous[index];
      if ('captured_at_ms' in sample) {
        if (sample.latency_ms == null) continue;
        if (!point) {
          point = document.createElementNS('http://www.w3.org/2000/svg', 'path');
          point.setAttribute('class', 'portal-sample');
          point.setAttribute('d', 'M0 -4 L4 0 L0 4 L-4 0 Z');
          group.append(point);
        }
        point.setAttribute(
          'transform',
          `translate(${x(sample.captured_at_ms)},${y(sample.latency_ms)})`,
        );
        if (
          label !== series.label ||
          !last ||
          !('captured_at_ms' in last) ||
          last.captured_at_ms !== sample.captured_at_ms ||
          last.latency_ms !== sample.latency_ms
        ) {
          point.setAttribute(
            'data-tooltip',
            `Portal → ${series.label} · ${milliseconds(sample.latency_ms)} · ${sampleTime(sample.captured_at_ms, clock)}`,
          );
        }
      } else {
        if (sample.status !== 'ok') continue;
        if (!point) {
          point = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
          point.setAttribute('r', '2');
          group.append(point);
        }
        point.setAttribute('cx', String(x(series.recording.started_at_ms + sample.offset_ms)));
        point.setAttribute('cy', String(y(probeLatency(sample))));
        if (label !== series.label || last !== sample)
          point.setAttribute('data-tooltip', series.label + ' · ' + probeLabel(sample));
      }
      previous[index++] = sample;
      point = point.nextElementSibling;
    }
    while (point) {
      const unused = point;
      point = unused.nextElementSibling;
      unused.remove();
    }
    previous.length = index;
    label = series.label;
  };
}
