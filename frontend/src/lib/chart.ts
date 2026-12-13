const colours = [
  'var(--mod-accent)',
  '#38bdf8',
  'var(--mod-warning)',
  '#e879f9',
  '#34d399',
  '#f4f4f5',
] as const;

export function seriesColour(targetIndex: number, recordingIndex = 0): string {
  const index = recordingIndex * (colours.length / 2) + targetIndex;
  return colours[index % colours.length] ?? colours[0];
}
