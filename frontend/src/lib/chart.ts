import { portalReadings } from './context';
import { probesByTarget } from './metrics';
import type { Recording } from './types';

const colours = [
  'var(--mod-accent)',
  '#38bdf8',
  'var(--mod-warning)',
  '#e879f9',
  '#34d399',
  '#f4f4f5',
] as const;

function seriesColour(targetIndex: number, recordingIndex: number): string {
  const index = recordingIndex * (colours.length / 2) + targetIndex;
  return colours[index % colours.length] ?? colours[0];
}

export function plotRecording(recording: Recording, recordingIndex = 0) {
  const portal = portalReadings(recording);
  const grouped = probesByTarget(recording.probes);
  const series = recording.targets.map((target, index) => ({
    target,
    colour: seriesColour(index, recordingIndex),
    probes: grouped.get(target.id) ?? [],
    portal: target.kind === 'node' ? (portal.get(target.id) ?? []) : [],
  }));
  return { recording, portal, series };
}

export type RecordingPlot = ReturnType<typeof plotRecording>;

/** Changing the destination only filters series. Keep the full server context. */
export function selectTarget(plot: RecordingPlot, id: string): RecordingPlot {
  return id ? { ...plot, series: plot.series.filter(({ target }) => target.id === id) } : plot;
}
