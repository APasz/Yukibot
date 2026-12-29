export const endpointLabels = ['Minimum', 'Maximum'] as const;
export type PresetDirection = 'higher' | 'lower';
export type NumericScale = {
  readonly min: number | undefined;
  readonly max: number | undefined;
  readonly step: number | 'any';
};
export type SliderScales = readonly [NumericScale] | readonly [NumericScale, NumericScale];

/** Handles share a track but snap independently to their own native input limits. */
export function sliderDomain(scales: SliderScales) {
  let start = Infinity;
  let end = -Infinity;
  for (const { min, max, step } of scales) {
    if (
      min == null ||
      max == null ||
      !(Number.MIN_SAFE_INTEGER <= min && min <= max && max <= Number.MAX_SAFE_INTEGER) ||
      (step !== 'any' && (!Number.isFinite(step) || step <= 0))
    )
      return;
    start = Math.min(start, min);
    end = Math.max(end, max);
  }
  // A fixed endpoint can still anchor a range whose other endpoint moves.
  if (start < end) return { start, span: end - start };
}
