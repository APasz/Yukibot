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

export function plotRecording(recording: Recording, targetId: string, recordingIndex = 0) {
  const portal = portalReadings(recording);
  const grouped = probesByTarget(recording.probes);
  const series = recording.targets.flatMap((target, index) => {
    if (targetId && target.id !== targetId) return [];
    return [
      {
        target,
        colour: seriesColour(index, recordingIndex),
        probes: grouped.get(target.id) ?? [],
        portal: target.kind === 'node' ? (portal.get(target.id) ?? []) : [],
      },
    ];
  });
  return { recording, portal, series };
}

export type RecordingPlot = ReturnType<typeof plotRecording>;
